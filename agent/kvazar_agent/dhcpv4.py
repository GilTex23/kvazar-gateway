"""Optional DHCPv4 deployment using an isolated dnsmasq configuration."""

import ipaddress
import os
import secrets
import socket
import stat
import struct
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .gateway import IP, LanEnrollment, command, nft_inventory, rows, valid_mac, verified_table
from .model import GatewayError, Object, atomic, canonical, obj, strict_json, sync_directory
from .runtime import DHCPV4, Runtime, invoke

DNSMASQ = "/usr/sbin/dnsmasq"
COOKIE = b"\x63\x82\x53\x63"
DISCOVER = b"\x35\x01\x01"


class DHCPHostPreparationRequired(GatewayError):
    pass


class DHCPConflict(GatewayError):
    pass


class LANResolverUnavailable(GatewayError):
    def __init__(self) -> None:
        super().__init__("The Kvazar LAN DNS listener is not ready on the enrolled address")


class DHCPServiceError(GatewayError):
    def __init__(
        self, reason_code: str, message: str, *, rollback_reason_code: str | None = None
    ) -> None:
        super().__init__(message)
        self.reason_code = reason_code
        self.rollback_reason_code = rollback_reason_code


@dataclass(frozen=True)
class Settings:
    interface: str
    start: str
    end: str
    dns: list[str]
    lease_seconds: int
    reservations: dict[str, str]

    def render(self, enrollment: LanEnrollment, leases: Path) -> str:
        if (
            self.interface != enrollment.interface
            or type(self.lease_seconds) is not int
            or not 120 <= self.lease_seconds <= 604800
            or not isinstance(self.dns, list)
            or not 1 <= len(self.dns) <= 3
            or not isinstance(self.reservations, dict)
            or len(self.reservations) > 256
        ):
            raise GatewayError("Invalid DHCPv4 interface, DNS, lease duration or reservation count")
        network = ipaddress.IPv4Network(enrollment.lan)
        router = ipaddress.IPv4Address(enrollment.address)
        upstream = ipaddress.IPv4Address(enrollment.upstream)
        first, last = map(ipaddress.IPv4Address, (self.start, self.end))
        dns = [ipaddress.IPv4Address(address) for address in self.dns]
        reserved = [ipaddress.IPv4Address(address) for address in self.reservations.values()]
        unavailable = {network.network_address, network.broadcast_address, router, upstream}
        if (
            not 0 <= int(last) - int(first) < 4096
            or any(
                address not in network or address in unavailable
                for address in [first, last, *reserved]
            )
            or any(first <= address <= last for address in unavailable)
            or any(not valid_mac(mac) for mac in self.reservations)
            or len(set(reserved)) != len(reserved)
            or any(
                address.is_unspecified or address.is_loopback or address.is_multicast
                for address in dns
            )
        ):
            raise GatewayError("Invalid DHCPv4 pool, reservations or DNS address")
        return (
            "\n".join(
                [
                    "port=0",
                    "no-resolv",
                    "no-hosts",
                    "bind-interfaces",
                    "quiet-dhcp",
                    "log-facility=-",
                    "user=root",
                    "group=root",
                    f"interface={self.interface}",
                    f"dhcp-range={first},{last},{network.netmask},{self.lease_seconds}s",
                    f"dhcp-option=option:router,{router}",
                    "dhcp-option=option:dns-server," + ",".join(map(str, dns)),
                    f"dhcp-leasefile={leases}",
                    *(
                        f"dhcp-host={mac},{address}"
                        for mac, address in sorted(self.reservations.items())
                    ),
                ]
            )
            + "\n"
        )


def client_frame(mac: bytes, transaction: int, options: bytes) -> bytes:
    payload = bytearray(236)
    struct.pack_into("!BBBBIHH", payload, 0, 1, 1, 6, 0, transaction, 0, 0x8000)
    payload[28:34] = mac
    data = (bytes(payload) + COOKIE + options + b"\x37\x03\x01\x03\x06\xff").ljust(300, b"\0")
    udp = struct.pack("!HHHH", 68, 67, 8 + len(data), 0)
    ip = struct.pack(
        "!BBHHHBBH4s4s", 0x45, 0, 20 + len(udp) + len(data), 0, 0, 64, 17, 0, b"\0" * 4, b"\xff" * 4
    )
    checksum = sum(struct.unpack("!10H", ip))
    checksum = (checksum & 0xFFFF) + (checksum >> 16)
    ip = ip[:10] + struct.pack("!H", (~checksum) & 0xFFFF) + ip[12:]
    return b"\xff" * 6 + mac + b"\x08\x00" + ip + udp + data


def server_reply(frame: bytes) -> bool:
    if len(frame) < 282 or frame[12:14] != b"\x08\x00" or frame[14] >> 4 != 4 or frame[23] != 17:
        return False
    offset = 14 + (frame[14] & 15) * 4
    if offset < 34 or len(frame) < offset + 248:
        return False
    source, destination, length, _ = struct.unpack_from("!HHHH", frame, offset)
    if (source, destination) != (67, 68) or not 248 <= length <= len(frame) - offset:
        return False
    payload = frame[offset + 8 : offset + length]
    if payload[0] != 2 or payload[236:240] != COOKIE:
        return False
    index = 240
    while index < len(payload):
        kind = payload[index]
        index += 1
        if kind == 255:
            return False
        if kind == 0:
            continue
        if index + 1 >= len(payload) or index + 1 + payload[index] > len(payload):
            return False
        size = payload[index]
        index += 1
        if kind == 53 and size == 1 and payload[index] in {2, 5, 6}:
            return True
        index += size
    return False


def server_sockets(*options: str) -> bytes:
    return command("/usr/bin/ss", "-H", "-lun", *options, "sport = :67")


def check_conflicts(interface: str) -> None:
    if server_sockets():
        raise DHCPConflict("DHCPv4 conflict: local UDP port 67 is occupied")
    interfaces = rows(IP, "-j", "link", "show", "dev", interface)
    mac = interfaces[0].get("address", "").lower() if len(interfaces) == 1 else ""
    if not valid_mac(mac):
        raise GatewayError("DHCPv4 requires a valid Ethernet interface address")
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800)) as packet:
        packet.bind((interface, 0x0800))
        for _ in range(3):
            packet.send(
                client_frame(bytes.fromhex(mac.replace(":", "")), secrets.randbits(32), DISCOVER)
            )
            until = time.monotonic() + 2
            while (remaining := until - time.monotonic()) > 0:
                packet.settimeout(remaining)
                try:
                    frame = packet.recv(2048)
                except TimeoutError:
                    break
                if server_reply(frame):
                    raise DHCPConflict("DHCPv4 conflict: another server responded on the LAN")


def safe_path(path: Path, *, directory: bool = False, lease_file: bool = False) -> None:
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not kind(info.st_mode)
        or info.st_uid != 0
        or stat.S_IMODE(info.st_mode)
        not in ({0o700} if directory else {0o600, 0o644} if lease_file else {0o600})
        or (not directory and info.st_nlink != 1)
    ):
        raise GatewayError("Unexpected DHCPv4 state ownership or permissions")


class DHCP:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime
        self.path = runtime.path / "dhcpv4"
        self.config = self.path / "dnsmasq.conf"
        self.intent = self.path / "intent.json"
        self.settings = self.path / "settings.json"
        self.leases = self.path / "dhcp.leases"
        self.conflict = self.path / "conflict"

    def enrollment(self) -> LanEnrollment:
        _, enrollment = self.runtime.gateway.read()
        if not isinstance(enrollment, LanEnrollment):
            raise GatewayError("DHCPv4 requires a configured LAN GATEWAY")
        inventory = nft_inventory()
        self.runtime.gateway.verify_environment(enrollment, inventory)
        if verified_table(inventory, enrollment) is None:
            raise GatewayError("DHCPv4 requires the verified LAN GATEWAY guard")
        return enrollment

    def intent_settings(self) -> Settings:
        safe_path(self.intent)
        return Settings(**obj(strict_json(self.intent.read_text(encoding="utf-8"))))

    def require_lan_dns(self, settings: Settings, enrollment: LanEnrollment) -> None:
        if enrollment.address not in settings.dns:
            return
        try:
            if self.runtime.lan_dns_ready(enrollment, self.runtime.current_bytes()):
                return
        except (GatewayError, OSError):
            pass
        raise LANResolverUnavailable()

    def check(self) -> None:
        safe_path(self.config)
        enrollment = self.enrollment()
        safe_path(self.path, directory=True)
        if self.leases.exists(follow_symlinks=False):
            safe_path(self.leases, lease_file=True)
        settings = self.intent_settings()
        if self.config.read_text(encoding="utf-8") != settings.render(enrollment, self.leases):
            raise GatewayError("DHCPv4 configuration does not match the saved intent")
        try:
            check_conflicts(settings.interface)
        except DHCPConflict:
            atomic(self.conflict, b"conflict\n")
            raise
        self.conflict.unlink(missing_ok=True)

    def saved(self) -> Settings | None:
        for path in (self.intent, self.settings):
            if path.exists(follow_symlinks=False):
                safe_path(self.path, directory=True)
                safe_path(path)
                if path.stat().st_size > 32 * 1024:
                    raise GatewayError("DHCPv4 settings exceed the size limit")
                return Settings(**obj(strict_json(path.read_text(encoding="utf-8"))))
        return None

    def configure(self, settings: Settings) -> None:
        if self.intent.exists(follow_symlinks=False) or self.active():
            raise GatewayError("Disable Kvazar DHCPv4 before editing its configuration")
        settings.render(self.enrollment(), self.leases)
        self.path.mkdir(mode=0o700, exist_ok=True)
        safe_path(self.path, directory=True)
        if self.settings.exists(follow_symlinks=False):
            safe_path(self.settings)
        atomic(self.settings, canonical(asdict(settings)))

    def active_leases(
        self, enrollment: LanEnrollment, *, limit: int | None = 256
    ) -> tuple[list[Object], bool]:
        if not self.leases.exists(follow_symlinks=False):
            return [], False
        safe_path(self.path, directory=True)
        safe_path(self.leases, lease_file=True)
        if self.leases.stat().st_size > 1024 * 1024:
            raise GatewayError("DHCPv4 lease file exceeds the read limit")
        now = int(time.time())
        network = ipaddress.IPv4Network(enrollment.lan)
        leases: list[Object] = []
        with self.leases.open(encoding="utf-8", errors="replace") as source:
            for line in source:
                expiration, mac, ipv4, hostname, client_id, *_ = [
                    *line.split(maxsplit=4),
                    "",
                    "",
                    "",
                    "",
                    "",
                ]
                mac = mac.lower()
                if (
                    not expiration.isascii()
                    or not expiration.isdecimal()
                    or len(expiration) > 10
                    or not valid_mac(mac)
                ):
                    continue
                try:
                    address = ipaddress.IPv4Address(ipv4)
                except ValueError:
                    continue
                if address in network and int(expiration) > now:
                    lease = {"mac": mac, "ipv4": ipv4, "expires_at_unix": int(expiration)}
                    # The fifth column distinguishes a hostname from a client ID on an incomplete row.
                    if (
                        client_id
                        and hostname != "*"
                        and 0 < len(hostname) <= 253
                        and hostname.isprintable()
                        and len(canonical(hostname)) <= 255
                    ):
                        lease["hostname"] = hostname
                    leases.append(lease)
        if limit is None:
            return leases, False
        return leases[:limit], len(leases) > limit

    def device_leases(self, enrollment: LanEnrollment) -> list[Object]:
        if not self.config.exists(follow_symlinks=False):
            return []
        safe_path(self.path, directory=True)
        safe_path(self.config)
        # A saved DHCP draft can change while stopped. Use the config that belongs to the lease file.
        with self.config.open(encoding="utf-8") as source:
            config = source.read(32 * 1024 + 1)
        if len(config) > 32 * 1024 or not {
            f"interface={enrollment.interface}",
            f"dhcp-option=option:router,{enrollment.address}",
            f"dhcp-leasefile={self.leases}",
        } <= set(config.splitlines()):
            return []
        leases, _ = self.active_leases(enrollment, limit=None)
        return leases

    def serve(self) -> None:
        self.require_lan_dns(self.intent_settings(), self.enrollment())
        os.execv(DNSMASQ, [DNSMASQ, "--keep-in-foreground", f"--conf-file={self.config}"])

    def wait_for_listener(self) -> bytes:
        socket_seen = False
        for _ in range(25):
            try:
                status = self.runtime.unit_properties(
                    DHCPV4, "ActiveState", "MainPID", "ControlGroup", "ExecMainStatus"
                )
                listeners = server_sockets("-4", "--cgroup")
            except (OSError, GatewayError):
                raise DHCPServiceError(
                    "DHCPV4_LISTENER_UNVERIFIED", "Could not observe the DHCPv4 service and socket"
                ) from None
            socket_seen |= bool(listeners)
            pid, group = status[b"MainPID"], status[b"ControlGroup"]
            if (
                status[b"ActiveState"] == b"active"
                and pid.isdigit()
                and int(pid) > 0
                and group.startswith(b"/")
                and any(b"cgroup:" + group in row.split() for row in listeners.splitlines())
            ):
                return pid
            if status[b"ExecMainStatus"] == b"75" and status[b"ActiveState"] == b"activating":
                raise LANResolverUnavailable()
            if status[b"ActiveState"] in {b"inactive", b"failed"}:
                break
            time.sleep(0.2)
        if socket_seen:
            raise DHCPServiceError(
                "DHCPV4_LISTENER_UNVERIFIED",
                "UDP port 67 is bound but ownership by the DHCPv4 unit could not be verified",
            )
        raise DHCPServiceError(
            "DHCPV4_LISTENER_NOT_BOUND", "The DHCPv4 unit did not bind UDP port 67"
        )

    def enable(self, settings: Settings, *, confirmed: bool) -> Object:
        from .netplan_host import Preparation

        if not confirmed:
            raise GatewayError(
                "Disable the existing server and confirm with --router-dhcp-disabled"
            )
        self.runtime.require_units_for_mutation()
        enrollment = self.enrollment()
        Preparation(self.runtime).require_static_for_dhcp(enrollment.interface)
        if not Path(DNSMASQ).is_file():
            raise GatewayError("Install the optional Debian dnsmasq-base package first")
        if self.intent.exists(follow_symlinks=False) or self.active():
            raise GatewayError("Disable Kvazar DHCPv4 before replacing its configuration")
        rendered = settings.render(enrollment, self.leases)
        self.require_lan_dns(settings, enrollment)
        self.configure(settings)
        if self.config.exists(follow_symlinks=False):
            safe_path(self.config)
        if self.leases.exists(follow_symlinks=False):
            safe_path(self.leases, lease_file=True)
        else:
            atomic(self.leases, b"")
        atomic(self.config, rendered.encode("utf-8"))
        if invoke(DNSMASQ, "--test", f"--conf-file={self.config}").returncode:
            raise GatewayError("dnsmasq rejected the DHCPv4 configuration")
        check_conflicts(settings.interface)
        self.require_lan_dns(settings, enrollment)
        self.conflict.unlink(missing_ok=True)
        atomic(self.intent, canonical(asdict(settings)))
        try:
            try:
                self.runtime.control("enable", "--now", DHCPV4)
            except (OSError, GatewayError):
                raise DHCPServiceError(
                    "DHCPV4_UNIT_START_FAILED", "Systemd could not enable and start the DHCPv4 unit"
                ) from None
            self.wait_for_listener()
        except (DHCPServiceError, LANResolverUnavailable) as failure:
            try:
                self.disable()
            except DHCPServiceError as rollback:
                reason = (
                    failure.reason_code
                    if isinstance(failure, DHCPServiceError)
                    else "DHCPV4_LAN_DNS_UNAVAILABLE"
                )
                raise DHCPServiceError(
                    reason,
                    f"{failure}. Rollback: {rollback}",
                    rollback_reason_code=rollback.reason_code,
                ) from None
            raise
        return {"enabled": True, "active": True}

    def active(self) -> bool:
        return self.runtime.control("is-active", "--quiet", DHCPV4, check=False).returncode == 0

    def status(self) -> Object:
        return {"enabled": self.intent.is_file(), "active": self.active()}

    def disable(self) -> Object:
        try:
            owned = self.runtime.managed_unit(DHCPV4) and self.runtime.loaded_unit_owned(DHCPV4)
            missing = not owned and self.runtime.optional_unit_absent(DHCPV4)
        except (OSError, GatewayError):
            owned = missing = False
        if not (owned or missing):
            raise DHCPServiceError(
                "DHCPV4_UNIT_CONFLICT", "The Kvazar DHCPv4 systemd unit is not verified"
            )
        try:
            if self.intent.exists(follow_symlinks=False):
                safe_path(self.path, directory=True)
                safe_path(self.intent)
            if owned:
                self.runtime.control("stop", DHCPV4)
                stopped = self.runtime.unit_properties(DHCPV4, "ActiveState", "MainPID")
                if (
                    stopped[b"ActiveState"] not in {b"inactive", b"failed"}
                    or stopped[b"MainPID"] != b"0"
                ):
                    raise GatewayError("DHCPv4 unit is still running")
            if server_sockets():
                raise GatewayError("UDP port 67 is still in use")
        except (OSError, GatewayError):
            raise DHCPServiceError(
                "DHCPV4_SHUTDOWN_UNVERIFIED",
                "Could not verify that DHCPv4 is stopped and UDP port 67 is free",
            ) from None
        # A stopped unit with no intent cannot restart even if systemd removes its link.
        try:
            if missing:
                self.runtime.register_optional_unit(DHCPV4)
            if self.intent.exists(follow_symlinks=False):
                safe_path(self.intent)
                self.intent.unlink()
                self.conflict.unlink(missing_ok=True)
                sync_directory(self.path)
            self.runtime.control("disable", DHCPV4)
            self.runtime.register_optional_unit(DHCPV4)
        except (OSError, GatewayError):
            raise DHCPServiceError(
                "DHCPV4_UNIT_RESTORE_FAILED",
                "Could not clear the DHCPv4 intent and restore the stopped unit registration",
            ) from None
        return {"enabled": False, "active": False}
