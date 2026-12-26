import contextlib
import hashlib
import ipaddress
import os
import re
import secrets
import socket
import ssl
import stat
import struct
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from datetime import time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import LAN_DNS, LAN_DNS_PORT, PORTS
from .gateway import PORT as TRANSPARENT_PORT
from .gateway import GatewayNetwork, LanEnrollment, LinkUnavailable, command
from .model import GatewayError, Object, atomic, canonical, obj, strict_json, sync_directory

ROOT = Path("/opt/kvazar-gateway-runtime")
APP = ROOT / "app/selection/current"
CORE = ROOT / "xray/selection/current"
DATA = Path("/var/lib/kvazar-gateway/xray")
UNITS_DIR = Path("/etc/systemd/system")
LOCK = Path("/run/kvazar-gateway-native.lock")
PROBE_WORK = Path("/run/kvazar-gateway")
PROBE_TIMEOUT = 4
PROXY_MAINTENANCE = Path("/etc/kvazar-gateway/proxy-maintenance.toml")
MIN_PROXY_RESTART_INTERVAL = 300
MAX_PROXY_RESTART_INTERVAL = 30 * 86400
MAX_DAILY_TIMES = 24
SCHEDULE_GRACE_SECONDS = 300
XRAY = "kvazar-gateway-xray.service"
AGENT = "kvazar-gateway-agent.service"
REFRESH = "kvazar-gateway-refresh.service"
TIMER = "kvazar-gateway-refresh.timer"
TRANSPARENT_XRAY = "kvazar-gateway-xray-transparent.service"
BOOT_GUARD = "kvazar-gateway-guard.service"
LAN_FORWARDING = "kvazar-gateway-lan-forwarding.service"
DHCPV4 = "kvazar-gateway-dhcpv4.service"
NETPLAN_SERVICE = "kvazar-gateway-netplan.service"
NETPLAN_TIMER = "kvazar-gateway-netplan.timer"
NETPLAN_BOOT = "kvazar-gateway-netplan-boot.service"
UNITS = (
    XRAY,
    AGENT,
    REFRESH,
    TIMER,
    TRANSPARENT_XRAY,
    BOOT_GUARD,
    LAN_FORWARDING,
    DHCPV4,
    NETPLAN_SERVICE,
    NETPLAN_TIMER,
    NETPLAN_BOOT,
)
PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
CONFIG_LIMIT = 4 * 1024**2


@dataclass(frozen=True)
class DailySchedule:
    timezone: str
    times: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.timezone != "UTC" and not re.fullmatch(
            r"[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)+", self.timezone
        ):
            raise ValueError("Invalid timezone")
        if (
            not 1 <= len(self.times) <= MAX_DAILY_TIMES
            or len(set(self.times)) != len(self.times)
            or any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", t) for t in self.times)
        ):
            raise ValueError("Invalid restart times")

    def zone(self) -> tzinfo:
        return UTC if self.timezone == "UTC" else ZoneInfo(self.timezone)

    def slots(self, now: float) -> list[int]:
        zone = self.zone()
        today = datetime.fromtimestamp(now, zone).date()
        slots = []
        for offset in (-1, 0, 1, 2):
            date = today + timedelta(days=offset)
            for value in self.times:
                local = datetime.combine(date, clock_time.fromisoformat(value), zone)
                slot = int(local.timestamp())
                # Skip nonexistent local times and use the first occurrence of a repeated time.
                if datetime.fromtimestamp(slot, zone) == local:
                    slots.append(slot)
        return sorted(slots)


def proxy_restart_interval() -> int:
    try:
        info = PROXY_MAINTENANCE.lstat()
    except FileNotFoundError:
        return 0
    try:
        if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
            raise GatewayError("Proxy maintenance settings must be a protected root-owned file")
        with PROXY_MAINTENANCE.open("rb") as stream:
            data = stream.read(4097)
        if len(data) > 4096:
            raise GatewayError("Proxy maintenance settings exceed the size limit")
        settings = tomllib.loads(data.decode("utf-8"))
    except (OSError, UnicodeError, tomllib.TOMLDecodeError):
        raise GatewayError("Invalid proxy maintenance settings") from None
    interval = settings.get("restart_interval_seconds", 0)
    if settings.keys() - {"restart_interval_seconds"} or type(interval) is not int:
        raise GatewayError("Invalid proxy maintenance settings")
    if interval != 0 and not MIN_PROXY_RESTART_INTERVAL <= interval <= MAX_PROXY_RESTART_INTERVAL:
        raise GatewayError("Proxy restart interval must be zero or between 300 and 2592000 seconds")
    return interval


def configured_lan_dns(data: bytes | None) -> str | None:
    if data is None:
        return None
    config = obj(strict_json(data.decode("utf-8")))
    return next(
        (str(row["listen"]) for row in config.get("inbounds", []) if row.get("tag") == LAN_DNS),
        None,
    )


class RuntimeUnavailable(GatewayError):
    """Retryable failure after launching a validated candidate."""


class NativeLockBusy(GatewayError):
    """Another native mutation is advancing."""


class XrayConfigRejected(GatewayError):
    def __init__(self, output: bytes) -> None:
        prefix = b"Failed to start: main: failed to create server > app/router: duplicate ruleTag "
        if any(line.startswith(prefix) for line in output.splitlines()):
            self.reason_code = "XRAY_DUPLICATE_RULE_TAG"
            super().__init__("Xray rejected a duplicate routing rule tag")
        else:
            self.reason_code = "XRAY_CONFIG_REJECTED"
            super().__init__("Xray rejected the candidate configuration")


@contextlib.contextmanager
def locked(*, blocking: bool = False) -> Iterator[None]:
    import fcntl

    parent = LOCK.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid or parent.st_mode & 0o022:
        raise GatewayError("Unsafe native lock directory")
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        metadata = os.fstat(fd)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid
            or metadata.st_nlink != 1
            or stat.S_IMODE(metadata.st_mode) != 0o600
        ):
            raise GatewayError("Unsafe native lock")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise NativeLockBusy("Another native operation holds the lock") from None
        yield
    finally:
        os.close(fd)


def invoke(
    *args: str,
    user: str | None = None,
    payload: bytes | None = None,
    timeout: int = 20,
    assets: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    environment = {"PATH": PATH, "LC_ALL": "C.UTF-8"}
    if assets is not None:
        environment["XRAY_LOCATION_ASSET"] = str(assets)
    try:
        return subprocess.run(
            args,
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env=environment,
            timeout=timeout,
            check=False,
            user=user,
            group=user,
            extra_groups=[] if user else None,
        )
    except OSError as error:
        raise GatewayError(
            f"Native {Path(args[0]).name} could not start (errno {error.errno})"
        ) from None
    except subprocess.SubprocessError:
        raise GatewayError("A native operation exceeded its time limit") from None


def worker(request: Object) -> object:
    routing_plan = request.get("command") == "plan" and request.get("routing_provenance") is True
    completed = invoke(
        str(APP / "venv/bin/python"),
        "-I",
        "-B",
        "-m",
        "kvazar_agent",
        "_worker",
        user="kvazar-agent",
        payload=canonical(request),
        timeout=19,
    )
    limit = 2 * CONFIG_LIMIT if routing_plan else CONFIG_LIMIT
    if completed.returncode not in {0, 1} or len(completed.stdout) > limit:
        raise GatewayError("Native worker failed")
    result = obj(strict_json(completed.stdout.decode("utf-8")))
    if completed.returncode:
        if result.get("reason") == "HOST_DNS_UNAVAILABLE":
            raise LinkUnavailable("HOST_DNS_UNAVAILABLE")
        raise GatewayError(str(result.get("error", "Native worker failed"))[:768])
    response = result.get("result")
    if routing_plan and isinstance(response, dict):
        config_response = {
            key: value for key, value in response.items() if key != "routing_provenance"
        }
        if len(canonical({"result": config_response})) > CONFIG_LIMIT:
            raise GatewayError("Native worker failed")
    return response


def owned_unit(root: Path, name: str) -> bool:
    path = root / name
    return path.is_symlink() and path.readlink() == APP / "units" / name


class Runtime:
    def __init__(self, path: Path = DATA) -> None:
        self.path = path
        self.active = path / "active.json"
        self.verified = path / "last-good.json"
        self.pause_intent = path / "vpn-paused"
        self.pending = path / "artifact-pending.json"
        self.gateway = GatewayNetwork(path)

    @property
    def heartbeat(self) -> Path:
        return (Path("/run") if self.path == DATA else self.path) / "kvazar-gateway-recovery.json"

    def read_heartbeat(self) -> Object:
        try:
            return obj(strict_json(self.heartbeat.read_text(encoding="utf-8")))
        except (OSError, ValueError, GatewayError):
            return {}

    def mark_tick(self, *, completed: bool = False) -> None:
        data = self.read_heartbeat()
        if completed:
            data.update(finished=time.monotonic(), last_completion=datetime.now(UTC).isoformat())
            try:
                data["panel_service"] = (
                    "ACTIVE"
                    if self.unit_properties("kvazar-gateway-web.service", "ActiveState")[
                        b"ActiveState"
                    ]
                    == b"active"
                    else "INACTIVE"
                )
            except (OSError, GatewayError):
                data["panel_service"] = "UNKNOWN"
        else:
            data.update(started=time.monotonic())
        atomic(self.heartbeat, canonical(data))

    def controller_health(self) -> Object:
        data = self.read_heartbeat()
        now = time.monotonic()
        running = data.get("started", 0) > data.get("finished", 0)
        state = "UNKNOWN"
        if running:
            state = "DEGRADED" if now - data["started"] > 180 else "RUNNING"
        elif "finished" in data:
            state = "DEGRADED" if now - data["finished"] > 90 else "READY"
        return {
            "controller": state,
            "last_completion": data.get("last_completion"),
            "panel_service": data.get("panel_service", "UNKNOWN"),
            "observer": data.get("observer")
            if now - data.get("observed", -1000) < 150
            else "UNKNOWN",
        }

    def watch_controller(self) -> None:
        # Called only by the independent observer with the native lock held.
        from .netplan_host import PENDING, Preparation

        if (
            not self.registered()
            or self.pending.exists()
            or Preparation(self).read()["state"] in PENDING
        ):
            return
        self.units_safe()
        data = self.read_heartbeat()
        now = time.monotonic()
        timer = self.unit_properties(TIMER, "ActiveState", "UnitFileState")
        service = self.unit_properties(REFRESH, "ActiveState")[b"ActiveState"]
        state = "READY"
        if timer[b"UnitFileState"] != b"enabled":
            state = "DISABLED"
        elif service in {b"active", b"activating", b"deactivating"}:
            state = "STALLED" if self.controller_health()["controller"] == "DEGRADED" else "RUNNING"
        elif timer[b"ActiveState"] != b"active" or now - data.get("finished", 0) > 90:
            state = "OVERDUE"
            if now - data.get("wake", -300) >= 300:
                data["wake"] = now
                atomic(self.heartbeat, canonical(data))
                self.control(
                    "start", "--no-block", TIMER if timer[b"ActiveState"] != b"active" else REFRESH
                )
        data.update(observer=state, observed=now)
        atomic(self.heartbeat, canonical(data))

    def xray_unit(self) -> str:
        return TRANSPARENT_XRAY if self.gateway.mode() == "GATEWAY" else XRAY

    def enable_gateway(
        self,
        interface: str,
        client: str,
        mac: str | None,
        *,
        boundary: Callable[[str], None] | None = None,
    ) -> None:
        self.require_units_for_mutation()
        self.recover_state()
        self.recover_artifact()
        if (
            self.active.exists()
            or any(
                self.control("is-active", "--quiet", name, check=False).returncode == 0
                for name in (XRAY, TRANSPARENT_XRAY)
            )
            or obj(worker({"command": "status"}))["running_requested"]
        ):
            raise GatewayError("Stop the current runtime before enrolling a GATEWAY client")
        enrollment = (
            self.gateway.preview_lan(interface, client)
            if mac is None
            else self.gateway.preview(interface, client, mac)
        )
        if boundary is not None:
            boundary("GATEWAY_VALIDATE_CANDIDATE")
        data = self.approved(
            validate=True,
            transparent=True,
            lan_dns=enrollment.address
            if isinstance(enrollment, LanEnrollment) and enrollment.dns_guard
            else None,
        )
        if data is None:
            raise GatewayError("Select and validate a VPN profile before enabling GATEWAY")
        self.validate(data)
        if boundary is not None:
            boundary("GATEWAY_INSTALL_CLOSED_GUARD")
        self.control("enable", BOOT_GUARD)
        self.gateway.enroll(enrollment)

    def enable_lan_forwarding(self) -> None:
        self.require_units_for_mutation()
        # ExecStart serializes on the same lock. Enable persistence, apply the
        # checked setting here, then let systemd track the service asynchronously.
        self.control("enable", LAN_FORWARDING)
        self.gateway.set_forwarding(True)
        self.control("start", "--no-block", LAN_FORWARDING)

    def control(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        result = invoke("/usr/bin/systemctl", *args, timeout=40)
        if check and result.returncode:
            raise GatewayError("Systemd rejected the requested Kvazar operation")
        return result

    def observe_unit(self, name: str, *args: str) -> bytes:
        result = invoke("/usr/bin/systemctl", "show", *args, name, timeout=1)
        if result.returncode:
            raise GatewayError("Systemd observation failed")
        return result.stdout

    def unit_properties(self, name: str, *keys: str) -> dict[bytes, bytes]:
        args = tuple(f"--property={key}" for key in keys)
        output = self.observe_unit(name, *args)
        properties = dict(line.split(b"=", 1) for line in output.splitlines() if b"=" in line)
        if properties.keys() != {key.encode() for key in keys}:
            raise GatewayError("Incomplete systemd unit status")
        return properties

    def registered(self) -> bool:
        return all(owned_unit(UNITS_DIR, name) for name in UNITS)

    def loaded_unit_owned(self, name: str) -> bool:
        result = self.control("show", "-p", "FragmentPath", "-p", "DropInPaths", name, check=False)
        properties = dict(
            line.split("=", 1) for line in result.stdout.decode("utf-8").splitlines() if "=" in line
        )
        loaded = properties.get("FragmentPath")
        return bool(
            loaded
            and Path(loaded).resolve() == (APP / "units" / name).resolve()
            and not properties.get("DropInPaths")
        )

    def units_safe(self) -> None:
        if not self.registered():
            raise GatewayError("Register the Kvazar systemd units first")
        for name in UNITS:
            if not self.loaded_unit_owned(name):
                raise GatewayError("Unexpected Kvazar unit or systemd override")

    def require_units_for_mutation(self) -> None:
        # Mutating entry points already hold the native lock.
        try:
            self.units_safe()
        except GatewayError:
            self.gateway.close()
            raise

    def register(self) -> None:
        self.verify_identities()
        self.control("daemon-reload")
        for name in UNITS:
            dest, source = UNITS_DIR / name, APP / "units" / name
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise GatewayError("Unsafe installed unit template")
            if dest.exists(follow_symlinks=False) and not owned_unit(UNITS_DIR, name):
                raise GatewayError("Conflicting systemd unit")
            found = self.control(
                "show", "-p", "FragmentPath", "-p", "DropInPaths", name, check=False
            ).stdout.decode("utf-8")
            if any(
                line.startswith("DropInPaths=") and line != "DropInPaths="
                for line in found.splitlines()
            ):
                raise GatewayError("Conflicting systemd override")
            paths = [
                line.partition("=")[2]
                for line in found.splitlines()
                if line.startswith("FragmentPath=")
            ]
            if not owned_unit(UNITS_DIR, name) and any(paths):
                raise GatewayError("Conflicting registered systemd unit")
        for name in UNITS:
            if not owned_unit(UNITS_DIR, name):
                (UNITS_DIR / name).symlink_to(APP / "units" / name)
        self.control("daemon-reload")
        self.require_units_for_mutation()
        self.control("start", AGENT)
        self.control("enable", "--now", TIMER)

    def optional_unit_absent(self, name: str) -> bool:
        if name not in {LAN_FORWARDING, DHCPV4}:
            raise GatewayError("Invalid optional Kvazar unit")
        if (UNITS_DIR / name).exists(follow_symlinks=False):
            return False
        properties = self.unit_properties(
            name, "LoadState", "ActiveState", "MainPID", "FragmentPath", "DropInPaths"
        )
        return (
            properties[b"LoadState"] == b"not-found"
            and properties[b"ActiveState"] in {b"inactive", b"failed"}
            and properties[b"MainPID"] == b"0"
            and not properties[b"FragmentPath"]
            and not properties[b"DropInPaths"]
        )

    def register_optional_unit(self, name: str) -> None:
        if name not in {LAN_FORWARDING, DHCPV4}:
            raise GatewayError("Invalid optional Kvazar unit")
        dest, source = UNITS_DIR / name, APP / "units" / name
        if not dest.exists(follow_symlinks=False):
            if not self.optional_unit_absent(name):
                raise GatewayError("Conflicting optional Kvazar unit or override")
            info = source.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
                raise GatewayError("Unsafe installed optional unit template")
            # Ask the host manager to link the unit even when this caller's /etc is read-only.
            self.control("link", str(source))
        if not self.managed_unit(name) or not self.loaded_unit_owned(name):
            raise GatewayError("Conflicting optional Kvazar unit")

    def unregister(self) -> None:
        from .netplan_host import PENDING, Preparation

        if Preparation(self).read()["state"] in PENDING:
            raise GatewayError(
                "Complete or roll back the host IPv4 preparation before unregistering"
            )
        owned = {name for name in UNITS if self.managed_unit(name)}
        if (self.path / "dhcpv4" / "intent.json").exists(follow_symlinks=False):
            raise GatewayError("Disable Kvazar DHCPv4 before unregistering the native services")
        for name in (TIMER, REFRESH):
            if name in owned:
                self.control("stop", name)
        for name in (NETPLAN_TIMER, NETPLAN_BOOT):
            if name in owned:
                self.control("disable", "--now", name)
        self.stop()
        self.gateway.clear()
        if AGENT in owned:
            self.control("stop", AGENT)
        if TIMER in owned:
            self.control("disable", TIMER)
        if BOOT_GUARD in owned:
            self.control("disable", BOOT_GUARD)
        for name in (LAN_FORWARDING, DHCPV4):
            if name in owned:
                self.control("disable", name)
        enabled_timer = UNITS_DIR / "timers.target.wants" / TIMER
        if (
            enabled_timer.is_symlink()
            and enabled_timer.resolve() == (APP / "units" / TIMER).resolve()
        ):
            parent = enabled_timer.parent.lstat()
            if not stat.S_ISDIR(parent.st_mode) or parent.st_uid or parent.st_mode & 0o022:
                raise GatewayError("Unsafe systemd timer enablement directory")
            self.remove_file(enabled_timer)
        for name in UNITS:
            if owned_unit(UNITS_DIR, name):
                (UNITS_DIR / name).unlink()
        self.control("daemon-reload")

    def active_service(self) -> bool:
        return self.control("is-active", "--quiet", self.xray_unit(), check=False).returncode == 0

    def xray_uptime(self) -> float | None:
        properties = self.unit_properties(
            self.xray_unit(), "ActiveState", "ExecMainStartTimestampMonotonic"
        )
        started = properties[b"ExecMainStartTimestampMonotonic"]
        now = time.monotonic_ns() // 1000
        if properties[b"ActiveState"] == b"active" and started.isdigit():
            start = int(started)
            if 0 < start <= now:
                return (now - start) / 1_000_000
        return None

    def restart_due(self, interval: int) -> bool:
        uptime = self.xray_uptime()
        return uptime is not None and uptime >= interval

    def quiesce(self) -> None:
        try:
            self.gateway.close()
        finally:
            self.control("stop", self.xray_unit())

    def stop(self) -> None:
        try:
            self.gateway.close()
        finally:
            name = self.xray_unit()
            if self.managed_unit(name):
                self.control("stop", name)
            self.remove_file(self.active)

    def managed_unit(self, name: str) -> bool:
        if owned_unit(UNITS_DIR, name):
            if not self.loaded_unit_owned(name):
                raise GatewayError("Unexpected Kvazar unit or systemd override")
            return True
        return not (UNITS_DIR / name).exists(follow_symlinks=False) and self.loaded_unit_owned(name)

    def verified_stopped(self) -> bool:
        if self.active.exists():
            return False
        try:
            for name in (XRAY, TRANSPARENT_XRAY):
                if not self.managed_unit(name):
                    return False
                state = self.observe_unit(name, "-p", "ActiveState", "-p", "MainPID").splitlines()
                if set(state) != {b"ActiveState=inactive", b"MainPID=0"}:
                    return False
            return not any(
                command("/usr/bin/ss", "-OH", "-ltnu", f"sport = :{port}").strip()
                for port in (*PORTS.values(), TRANSPARENT_PORT)
            )
        except (OSError, GatewayError):
            return False

    def management_start(
        self, data: bytes, boundary: Callable[[str], None], approved: Callable[[], bytes | None]
    ) -> None:
        import grp

        self.require_units_for_mutation()
        self.validate(data)
        boundary("ARM_GUARD")
        self.gateway.arm()
        self.quiesce()
        if approved() != data:
            raise GatewayError("The launch candidate is no longer approved")
        atomic(self.active, data, 0o640, grp.getgrnam("kvazar-xray").gr_gid)
        self.gateway.check_environment()
        boundary("LAUNCH")
        try:
            self.control("start", self.xray_unit())
            self.health()
        except (GatewayError, OSError):
            raise RuntimeUnavailable("XRAY_START_FAILED") from None
        if not self.check_lan_dns(data):
            raise RuntimeUnavailable("LAN_DNS_UNREADY")
        if approved() != data:
            raise GatewayError("The running candidate is no longer approved")
        boundary("OPEN_ADMISSION")
        self.gateway.open()
        try:
            ready = self.ready_now()
        except (OSError, GatewayError):
            ready = False
        if not ready or (
            self.gateway.mode() == "GATEWAY" and self.gateway.protection(True) != "intercepting"
        ):
            raise RuntimeUnavailable("EARLY_EXIT")
        atomic(self.verified, data)

    def management_stop(self) -> None:
        try:
            self.gateway.close()
        finally:
            for name in (XRAY, TRANSPARENT_XRAY):
                if self.managed_unit(name):
                    self.control("stop", name)
                    if self.observe_unit(name, "-p", "ActiveState", "--value").strip() == b"failed":
                        self.control("reset-failed", name)
            self.remove_file(self.active)

    def ready_now(self) -> bool:
        name = self.xray_unit()
        if not self.managed_unit(name):
            return False
        before = self.observe_unit(name, "-p", "MainPID", "--value").strip()
        if not before.isdigit() or before == b"0":
            return False
        for port in PORTS.values():
            with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                pass
        if name == TRANSPARENT_XRAY:
            sockets = command(
                "/usr/bin/ss",
                "-OH",
                "-ltnu",
                "--inet-sockopt",
                f"sport = :{TRANSPARENT_PORT}",
            )
            for protocol in (b"tcp ", b"udp "):
                if not any(
                    row.startswith(protocol)
                    and f"127.0.0.1:{TRANSPARENT_PORT}".encode() in row.split()
                    and b"transparent" in row.split()
                    for row in sockets.splitlines()
                ):
                    return False
        dns = configured_lan_dns(self.current_bytes())
        if dns is not None and not self.dns_bound(dns):
            return False
        return before == self.observe_unit(name, "-p", "MainPID", "--value").strip()

    def remove_file(self, path: Path) -> None:
        try:
            path.unlink()
        except FileNotFoundError:
            return
        sync_directory(path.parent)

    def verify_identities(self) -> None:
        from scripts.kvazar_install.artifacts import InstallError
        from scripts.kvazar_install.native import ACCOUNTS, Paths, check_accounts, safe_roots

        try:
            paths = Paths()
            safe_roots(paths)
            records = check_accounts(paths.config)
            if any(not isinstance(records.get(name), dict) for name in ACCOUNTS):
                raise GatewayError("Missing installed Kvazar service identities")
        except InstallError as error:
            raise GatewayError(str(error)) from None

    def validate(self, data: bytes, release: Path = CORE) -> None:
        import grp

        self.verify_identities()
        if len(data) > CONFIG_LIMIT:
            raise GatewayError("Effective configuration exceeds the size limit")
        metadata = obj(strict_json((release / "release.json").read_text(encoding="utf-8")))
        version = str(metadata["artifacts"]["xray"]["version"]).split("-", 1)[0].split(".")
        if tuple(int(part) for part in version) < (26, 11, 9):
            raise GatewayError("Active TEST configuration requires Xray 26.11.9 or newer")
        if not self.path.is_dir() or self.path.is_symlink():
            raise GatewayError("Missing protected Xray state directory")
        info = self.path.lstat()
        group = grp.getgrnam("kvazar-xray").gr_gid
        if info.st_uid or info.st_gid != group or stat.S_IMODE(info.st_mode) != 0o750:
            raise GatewayError("Unsafe Xray state directory")
        fd, name = tempfile.mkstemp(prefix=".candidate-", suffix=".json", dir=self.path)
        try:
            with os.fdopen(fd, "wb") as stream:
                os.fchown(stream.fileno(), 0, group)
                os.fchmod(stream.fileno(), 0o640)
                stream.write(data)
            result = invoke(
                str(release / "xray"),
                "run",
                "-test",
                "-config",
                name,
                user="kvazar-xray",
                assets=release,
            )
            if result.returncode:
                raise XrayConfigRejected(result.stdout)
        finally:
            Path(name).unlink(missing_ok=True)

    def health(self) -> None:
        name = self.xray_unit()
        dns = configured_lan_dns(self.current_bytes())
        end = time.monotonic() + 10
        while time.monotonic() < end:
            try:
                for port in PORTS.values():
                    with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                        pass
                first = self.control("show", "--property=MainPID", "--value", name).stdout.strip()
                if name == TRANSPARENT_XRAY:
                    sockets = command(
                        "/usr/bin/ss",
                        "-OH",
                        "-ltnu",
                        "--inet-sockopt",
                        f"sport = :{TRANSPARENT_PORT}",
                    )
                    if not all(
                        any(
                            row.startswith(protocol)
                            and f"127.0.0.1:{TRANSPARENT_PORT}".encode() in row.split()
                            and b"transparent" in row.split()
                            for row in sockets.splitlines()
                        )
                        for protocol in (b"tcp ", b"udp ")
                    ):
                        time.sleep(0.2)
                        continue
                time.sleep(0.25)
                second = self.control("show", "--property=MainPID", "--value", name).stdout.strip()
                if (
                    first.isdigit()
                    and first != b"0"
                    and first == second
                    and self.active_service()
                    and (dns is None or self.dns_bound(dns))
                ):
                    return
            except OSError:
                time.sleep(0.2)
        raise GatewayError("Xray did not pass listener readiness")

    def check_lan_dns(self, data: bytes) -> bool:
        address = configured_lan_dns(data)
        if address is None:
            return True
        if not self.dns_bound(address):
            return False
        # The managed DNS outbound returns NOTIMP locally for unsupported
        # query types. No recursive lookup or external dependency is involved.
        with self.gateway.dns_probe(address):
            try:
                for kind in (socket.SOCK_DGRAM, socket.SOCK_STREAM):
                    query = (
                        secrets.token_bytes(2)
                        + struct.pack("!5H", 256, 1, 0, 0, 0)
                        + b"\x10"
                        + secrets.token_hex(8).encode("ascii")
                        + b"\x07invalid\x00"
                        + struct.pack("!HH", 16, 1)
                    )
                    with socket.socket(socket.AF_INET, kind) as sock:
                        sock.settimeout(0.6)
                        sock.bind((address, 0))
                        sock.connect((address, LAN_DNS_PORT))
                        if kind == socket.SOCK_STREAM:
                            sock.sendall(struct.pack("!H", len(query)) + query)
                            with sock.makefile("rb") as stream:
                                size = int.from_bytes(stream.read(2), "big")
                                if not 12 <= size <= 512:
                                    return False
                                response = stream.read(size)
                                if len(response) != size:
                                    return False
                        else:
                            sock.sendall(query)
                            response = sock.recv(512)
                        if (
                            len(response) < 12
                            or response[:2] != query[:2]
                            or not response[2] & 128
                            or response[3] & 15 != 4
                        ):
                            return False
            except OSError:
                return False
        return True

    def dns_bound(self, address: str) -> bool:
        sockets = command("/usr/bin/ss", "-H", "-ltnu", f"sport = :{LAN_DNS_PORT}")
        target = f"{address}:{LAN_DNS_PORT}".encode()
        protocols = {
            fields[0]
            for line in sockets.splitlines()
            if len(fields := line.split()) >= 5 and fields[4] == target
        }
        return {b"tcp", b"udp"} <= protocols

    def lan_dns_ready(self, enrollment: LanEnrollment, data: bytes | None) -> bool:
        return (
            enrollment.dns_guard
            and configured_lan_dns(data) == enrollment.address
            and data == self.verified_bytes()
            and self.ready_now()
            and self.gateway.protection(True) == "intercepting"
            and self.dns_bound(enrollment.address)
            and data == self.current_bytes()
        )

    def vpn_paused(self) -> bool:
        try:
            with self.pause_intent.open("rb") as stream:
                if stream.read(8) != b"paused\n":
                    raise GatewayError("Invalid VPN pause intent")
                return True
        except FileNotFoundError:
            return False

    def approved(
        self,
        *,
        validate: bool = False,
        staged: bool = False,
        transparent: bool = False,
        lan_dns: str | None = None,
        provenance: list[Object] | None = None,
        paused: bool | None = None,
    ) -> bytes | None:
        mode, enrollment = self.gateway.read()
        if mode == "DIRECT" and not transparent:
            return None
        if isinstance(enrollment, LanEnrollment) and enrollment.dns_guard:
            lan_dns = enrollment.address
        response = obj(
            worker(
                {
                    "command": "plan",
                    "validate": validate,
                    "staged": staged,
                    "transparent": transparent or mode == "GATEWAY",
                    "lan_dns": lan_dns,
                    "routing_provenance": provenance is not None,
                    "paused": self.vpn_paused() if paused is None else paused,
                }
            )
        )
        if provenance is not None:
            provenance[:] = response.get("routing_provenance", [])
        return canonical(response["config"]) if response.get("running") else None

    def commit_prepared(self) -> None:
        current = self.current_bytes()
        if current is not None or (self.registered() and self.active_service()):
            try:
                candidate = self.approved(staged=True)
            except GatewayError:
                candidate = None
            if candidate is None or candidate != current:
                self.stop()
        worker({"command": "commit"})

    def recover_state(self) -> None:
        if obj(worker({"command": "prepared"})).get("prepared"):
            self.commit_prepared()

    def mutate(self, request: Object) -> object:
        response = obj(worker({**request, "prepare": True}))
        if response["prepared"]:
            self.commit_prepared()
        return response["result"]

    def approve_before_start(self, data: bytes) -> None:
        try:
            self.mutate({"command": "expire"})
            if self.approved() == data:
                return
        except GatewayError:
            pass
        self.stop()
        raise GatewayError("Authorization changed or became unavailable before admitting traffic")

    def admit_gateway(self, data: bytes) -> None:
        if self.xray_unit() == TRANSPARENT_XRAY:
            self.approve_before_start(data)
            self.gateway.open()

    def current_bytes(self) -> bytes | None:
        try:
            with self.active.open("rb") as stream:
                return stream.read(CONFIG_LIMIT + 1)
        except FileNotFoundError:
            return None

    def verified_bytes(self) -> bytes | None:
        try:
            with self.verified.open("rb") as stream:
                result = stream.read(CONFIG_LIMIT + 1)
            return result if len(result) <= CONFIG_LIMIT else None
        except FileNotFoundError:
            return None

    def apply(self, *, force: bool = False) -> str:
        import grp

        self.require_units_for_mutation()
        try:
            self.gateway.arm()
            self.recover_state()
            self.mutate({"command": "expire"})
            desired = self.approved()
        except GatewayError:
            self.stop()
            raise
        if desired is None:
            self.stop()
            return "stopped"
        current = self.current_bytes()
        if not force and desired == current == self.verified_bytes() and self.active_service():
            if self.xray_unit() == TRANSPARENT_XRAY:
                try:
                    self.health()
                    self.admit_gateway(desired)
                except (OSError, GatewayError):
                    self.stop()
                    raise
            return "ready"
        if current is not None and current != desired:
            self.stop()
        self.validate(desired)
        self.quiesce()
        self.approve_before_start(desired)
        try:
            atomic(self.active, desired, 0o640, grp.getgrnam("kvazar-xray").gr_gid)
            self.control("start", self.xray_unit())
            self.health()
            self.admit_gateway(desired)
        except (OSError, GatewayError):
            self.stop()
            # A previous config can be used only when it is still the freshly approved config.
            if current is not None and current == self.verified_bytes() == self.approved():
                self.validate(current)
                self.approve_before_start(current)
                atomic(self.active, current, 0o640, grp.getgrnam("kvazar-xray").gr_gid)
                try:
                    self.control("start", self.xray_unit())
                    self.health()
                    self.admit_gateway(current)
                except (OSError, GatewayError):
                    self.stop()
                    raise GatewayError("Xray activation and recovery failed") from None
                raise GatewayError(
                    "Xray activation failed. The verified configuration was restored."
                ) from None
            raise GatewayError("Xray activation failed. Proxy listeners were stopped.") from None
        atomic(self.verified, desired)
        return "ready"

    def validate_artifact(self, release: Path) -> None:
        self.units_safe()
        data = self.approved(validate=self.has_managed_run_intent())
        if data is None or data != self.current_bytes() or data != self.verified_bytes():
            self.stop()
            raise GatewayError("Reconcile the current configuration before a live artifact change")
        self.validate(data, release)

    def begin_artifact(self, current: Path, previous: Path | None) -> None:
        atomic(
            self.pending,
            canonical({"current": current.name, "previous": previous.name if previous else None}),
        )
        self.quiesce()

    def finish_artifact(self) -> None:
        self.reconcile_artifact(preserve_intent=True)
        self.remove_file(self.pending)

    def has_managed_run_intent(self) -> bool:
        journal_path = self.path / "management"
        if not (journal_path / "operations.sqlite3").is_file():
            return False
        from .management_journal import Journal

        return Journal(journal_path, initialize=False).snapshot()["generation"] is not None

    def reconcile_artifact(self, *, preserve_intent: bool = False) -> None:
        if not (self.path / "management/operations.sqlite3").is_file():
            self.apply(force=True)
            return
        from .management import Controller
        from .management_journal import APIError

        try:
            wanted = self.has_managed_run_intent()
            outcome = Controller(self).reconcile(preserve_intent=preserve_intent)
            if wanted and outcome != "ready":
                raise GatewayError(
                    "The verified runtime could not resume after the artifact change"
                )
        except APIError as error:
            raise GatewayError(error.error["code"]) from None

    def recover_artifact(self) -> bool:
        if not self.pending.exists():
            return False
        from scripts.kvazar_install.artifacts import InstallError
        from scripts.kvazar_install.host import inspect_platform
        from scripts.kvazar_install.native import Paths, read_core

        self.require_units_for_mutation()
        info = self.pending.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 512
        ):
            raise GatewayError("Invalid pending artifact transaction")
        record = obj(strict_json(self.pending.read_text(encoding="utf-8")))
        for key in ("current", "previous"):
            value = record[key]
            if (value is not None or key == "current") and (
                not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{24}", value)
            ):
                raise GatewayError("Invalid pending artifact reference")
        store = Paths().core
        current = store.releases / record["current"]
        previous = store.releases / record["previous"] if record["previous"] else None
        self.quiesce()
        try:
            read_core(current, inspect_platform())
            store.select(current, previous)
        except (InstallError, OSError):
            self.remove_file(self.active)
            raise GatewayError("Could not verify the previous artifact generation") from None
        self.remove_file(self.pending)
        self.reconcile_artifact()
        return True

    def inspect(self) -> Object:
        result = obj(worker({"command": "status"}))
        current = self.current_bytes()
        result["registered"] = self.registered()
        result["operating_mode"] = self.gateway.mode()
        result["xray_active"] = self.registered() and self.active_service()
        result["client_protection"] = self.gateway.protection(result["xray_active"])
        result["configuration_sha256"] = hashlib.sha256(current).hexdigest() if current else None
        return result


def probe_timeout(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def icmp_latency(address: str, deadline: float) -> float:
    ip = ipaddress.ip_address(address)
    v4 = ip.version == 4
    family = socket.AF_INET if v4 else socket.AF_INET6
    protocol = socket.IPPROTO_ICMP if v4 else socket.IPPROTO_ICMPV6
    nonce = secrets.token_bytes(12)
    identifier = secrets.randbits(16)
    packet = struct.pack("!BBHHH", 8 if v4 else 128, 0, 0, identifier, 1) + nonce
    if v4:
        checksum = sum(struct.unpack("!10H", packet))
        checksum = (checksum & 0xFFFF) + (checksum >> 16)
        checksum = (checksum & 0xFFFF) + (checksum >> 16)
        packet = packet[:2] + struct.pack("!H", checksum ^ 0xFFFF) + packet[4:]
    with socket.socket(family, socket.SOCK_RAW, protocol) as conn:
        conn.connect((address, 0))
        started = time.monotonic()
        conn.send(packet)
        while True:
            conn.settimeout(probe_timeout(deadline))
            echo = conn.recv(512)
            if v4:
                echo = echo[(echo[0] & 15) * 4 :] if echo else b""
            if (
                len(echo) >= 20
                and echo[:2] == (b"\x00\x00" if v4 else b"\x81\x00")
                and echo[4:20] == packet[4:]
            ):
                return (time.monotonic() - started) * 1000


def tcp_latency(address: str, port: int, deadline: float) -> float:
    family = socket.AF_INET if ipaddress.ip_address(address).version == 4 else socket.AF_INET6
    with socket.socket(family, socket.SOCK_STREAM) as conn:
        conn.settimeout(probe_timeout(deadline))
        started = time.monotonic()
        conn.connect((address, port))
        return (time.monotonic() - started) * 1000


def https_latency(conn: socket.socket, target: Object, method: str, deadline: float) -> float:
    context = ssl.create_default_context()
    conn.settimeout(probe_timeout(deadline))
    started = time.monotonic()
    with context.wrap_socket(conn, server_hostname=target["host"]) as tls:
        host = target["host"] if target["port"] == 443 else f"{target['host']}:{target['port']}"
        tls.settimeout(probe_timeout(deadline))
        tls.sendall(
            f"{method} {target['path']} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n".encode(
                "ascii"
            )
        )
        response = bytearray()
        while b"\n" not in response and len(response) < 4096:
            tls.settimeout(probe_timeout(deadline))
            chunk = tls.recv(256)
            if not chunk:
                break
            response.extend(chunk)
        if not re.fullmatch(
            rb"HTTP/1\.[01] 2[0-9]{2}(?: [^\r\n]*)?\r", response.split(b"\n", 1)[0]
        ):
            raise OSError("HTTPS probe did not return success")
        return (time.monotonic() - started) * 1000


def proxied_latency(outbound: Object, target: Object, method: str, deadline: float) -> float:
    import grp

    with tempfile.TemporaryDirectory(prefix="probe-", dir=PROBE_WORK) as temporary:
        work = Path(temporary)
        group = grp.getgrnam("kvazar-xray").gr_gid
        os.chown(work, -1, group)
        work.chmod(0o770)
        listener = work / "tunnel"
        config = work / "probe.json"
        atomic(
            config,
            canonical(
                {
                    "log": {"loglevel": "none"},
                    "inbounds": [
                        {
                            "listen": str(listener),
                            "protocol": "dokodemo-door",
                            "settings": {
                                "address": target["address"],
                                "port": target["port"],
                                "network": "tcp",
                            },
                        }
                    ],
                    "outbounds": [outbound],
                }
            ),
            0o640,
            group,
        )
        release = CORE.resolve(strict=True)
        with subprocess.Popen(
            [str(release / "xray"), "run", "-config", str(config)],
            cwd="/",
            env={"PATH": PATH, "LC_ALL": "C.UTF-8", "XRAY_LOCATION_ASSET": str(release)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            user="kvazar-xray",
            group="kvazar-xray",
            extra_groups=[],
        ) as process:
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                    while True:
                        if process.poll() is not None:
                            raise OSError("Probe Xray process exited")
                        conn.settimeout(probe_timeout(deadline))
                        try:
                            conn.connect(str(listener))
                            break
                        except (FileNotFoundError, ConnectionRefusedError):
                            time.sleep(min(0.025, probe_timeout(deadline)))
                    return https_latency(conn, target, method, deadline)
            finally:
                if process.poll() is None:
                    process.kill()


def measure_endpoint(plan: Object, method: str) -> Object:
    result: Object = {"endpoint_id": plan["endpoint_id"], "method": method, "latency_ms": None}
    reason = plan.get("reason_code")
    if reason is None:
        try:
            deadline = time.monotonic() + PROBE_TIMEOUT
            if method == "ICMP":
                latency = icmp_latency(plan["address"], deadline)
            elif method == "TCP":
                latency = tcp_latency(plan["address"], plan["port"], deadline)
            else:
                latency = proxied_latency(plan["outbound"], plan["target"], method[6:], deadline)
            return {**result, "status": "OK", "reason_code": None, "latency_ms": round(latency, 1)}
        except TimeoutError:
            return {**result, "status": "TIMEOUT", "reason_code": None}
        except (OSError, GatewayError, KeyError):
            reason = "PROBE_FAILED"
    return {**result, "status": "UNAVAILABLE", "reason_code": reason}


def update_geo() -> str:
    import json
    import shutil

    from scripts.kvazar_install import host
    from scripts.kvazar_install.artifacts import (
        Artifact,
        ChecksumError,
        InstallError,
        download_verified,
        file_sha256,
        official_geo_pair,
    )
    from scripts.kvazar_install.native import (
        CORE_FILES,
        GEO_STATUS,
        InstalledCore,
        Paths,
        fetch_xray,
        geo_due,
        prepare_core,
        read_core,
        safe_roots,
        smoke_xray,
        trim_history,
    )
    from scripts.kvazar_install.storage import present, write_atomic

    paths = Paths()

    safe_roots(paths)
    runtime = Runtime(paths.state / "xray")
    now = int(time.time())
    if not geo_due(runtime.path, now):
        return "UNCHANGED"
    arch = host.inspect_platform()
    status = runtime.path / GEO_STATUS
    target: str | None = None

    def report(result: str) -> str:
        data = {"checked_at": now, "result": result, "target_version": target}
        write_atomic(status, json.dumps(data) + "\n", 0o600, replace=present(status))
        return result

    def selected() -> tuple[InstalledCore, Path | None]:
        current, previous = paths.core.selected()
        if current is None:
            raise InstallError("Select an installed artifact bundle first")
        return read_core(current, arch), previous

    def needs_update(current: InstalledCore, pair: dict[str, Artifact]) -> bool:
        if any(current.artifacts[name].version > pair[name].version for name in pair):
            return False
        # A known release tag is immutable. Fail closed if its content is replaced.
        for name, asset in pair.items():
            saved = current.artifacts[name]
            if saved.version == asset.version and saved != asset:
                raise ChecksumError("An installed GeoAssets release changed upstream")
        return any(current.artifacts[name] != asset for name, asset in pair.items())

    report("CHECKING")
    try:
        pair = official_geo_pair()
        target = pair["geoip"].version
        with locked():
            if not needs_update(selected()[0], pair):
                return report("UNCHANGED")
        with tempfile.TemporaryDirectory(prefix="geoassets-", dir=paths.volatile) as temporary:
            staged = Path(temporary)
            for name, asset in pair.items():
                download_verified(asset, staged / CORE_FILES[name])
            with locked():
                try:
                    runtime.require_units_for_mutation()
                    runtime.recover_artifact()
                except (GatewayError, InstallError, OSError):
                    return report(
                        "RECOVERY_REQUIRED" if runtime.pending.exists() else "ACTIVATION_FAILED"
                    )
                current, previous = selected()
                if not needs_update(current, pair):
                    return report("UNCHANGED")
                artifacts = {**current.artifacts, **pair}

                def copy_staged(asset: Artifact, destination: Path) -> None:
                    shutil.copyfile(staged / destination.name, destination)
                    if file_sha256(destination) != asset.sha256:
                        raise ChecksumError("Staged GeoAssets checksum changed")

                def prepare(directory: Path) -> None:
                    prepare_core(
                        directory,
                        arch,
                        artifacts,
                        current,
                        copy_staged,
                        fetch_xray,
                        lambda binary: smoke_xray(binary, artifacts["xray"].version),
                    )

                try:
                    release = paths.core.stage(prepare)
                    if runtime.current_bytes() is not None:
                        runtime.validate_artifact(release)
                        runtime.begin_artifact(current.directory, previous)
                    paths.core.select(release, current.directory)
                    if runtime.pending.exists():
                        runtime.finish_artifact()
                except ChecksumError:
                    raise
                except (GatewayError, InstallError, OSError):
                    try:
                        runtime.recover_artifact()
                    except (GatewayError, InstallError, OSError):
                        return report("RECOVERY_REQUIRED")
                    trim_history(paths.core)
                    return report("ACTIVATION_FAILED")
                trim_history(paths.core)
                return report("UPDATED")
    except NativeLockBusy:
        return report("DEFERRED")
    except ChecksumError:
        return report("INVALID_CHECKSUM")
    except (OSError, InstallError):
        return report("UPSTREAM_ERROR")
