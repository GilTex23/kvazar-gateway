"""Clean-host native and web setup for the dedicated LAN deployment."""

import argparse
import ipaddress
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from agent.kvazar_agent import local_dns
from deploy.compose.web_runtime import DOCKER, endpoints

from . import host
from .artifacts import InstallError
from .native import NATIVE_FILES, Paths, read_app
from .panel_tls import issue, make_ca, verify_tls
from .storage import present, read_small, sync_dir, verify_path, write_atomic
from .update_source import CHANNELS

ROOT = Path(__file__).resolve().parents[2]
WEB = Path("/etc/kvazar-web")
DOCKER_CONFIG = Path("/etc/docker/daemon.json")
WEB_DB = Path("/var/lib/kvazar-web")
LAUNCHER = Path("/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway")
PACKAGES = (
    "nftables",
    "dnsmasq-base",
    "openssl",
    "curl",
    "git",
    "openssh-client",
    "docker.io",
    "docker-cli",
    "docker-compose",
    "docker-buildx",
)
PROJECT = "kvazar"
PANEL_CHECK_ATTEMPTS = 25


def run(*args: str, phase: str, timeout: int = 45) -> str:
    result = subprocess.run(
        args,
        check=False,
        cwd=ROOT,
        capture_output=True,
        env={"PATH": host.PATH, "LC_ALL": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive"},
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if result.returncode:
        # Child output can include setup material. Keep failures at phase granularity.
        raise InstallError(f"Panel install failed during {phase} (exit {result.returncode})")
    return result.stdout.strip()


def directory(path: Path, mode: int = 0o755) -> None:
    verify_path(path.parent, directory=True)
    if not present(path):
        path.mkdir(mode=mode)
        path.chmod(mode)
    verify_path(path, directory=True)


def write_once(path: Path, text: str, mode: int = 0o600) -> None:
    if present(path):
        verify_path(path)
        if read_small(path) != text:
            raise InstallError(f"Existing configuration differs at {path}")
    else:
        write_atomic(path, text, mode)


def lan_address(interface: str) -> ipaddress.IPv4Interface:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", interface) or interface == "lo":
        raise InstallError("Select one LAN interface")
    links: list[dict[str, Any]] = json.loads(
        run(
            "/usr/sbin/ip",
            "-j",
            "-4",
            "address",
            "show",
            "dev",
            interface,
            phase="LAN address check",
        )
    )
    addresses = [
        ipaddress.IPv4Interface(f"{row['local']}/{row['prefixlen']}")
        for link in links
        if "UP" in link.get("flags", [])
        for row in link.get("addr_info", [])
        if row.get("scope") == "global"
    ]
    if (
        len(addresses) != 1
        or addresses[0].network.prefixlen >= 31
        or addresses[0].ip.is_loopback
        or addresses[0].ip.is_global
        or addresses[0].ip.is_multicast
    ):
        raise InstallError(
            "The LAN interface must be up with one stable IPv4 address and a usable subnet"
        )
    return addresses[0]


def bridge_subnet(routes: list[dict[str, Any]]) -> ipaddress.IPv4Network:
    networks = [
        ipaddress.IPv4Network(row["dst"], strict=False)
        for row in routes
        if row.get("dst") and row["dst"] != "default"
    ]
    for candidate in ipaddress.IPv4Network("172.31.240.0/20").subnets(new_prefix=28):
        if all(not candidate.overlaps(network) for network in networks):
            return candidate
    raise InstallError("No non-overlapping private panel subnet is available")


def tls(address: ipaddress.IPv4Address, hostname: str | None = None) -> Path:
    tls_path, signer = WEB / "tls", WEB / "signing"
    ca = tls_path / "panel-ca.crt"
    if present(tls_path):
        verify_tls(tls_path, ca, str(address), hostname)
        return ca
    with tempfile.TemporaryDirectory(prefix=".panel-tls-", dir=WEB) as name:
        work = Path(name)
        if not present(signer):
            make_ca(work / "signer")
            (work / "signer").rename(signer)
            sync_dir(WEB)
        issue(work / "tls", signer, str(address), hostname)
        (work / "tls").rename(tls_path)
        sync_dir(WEB)
    return ca


def wait_for_panel(
    origin: str, ca: Path | None, *, authority: str | None = None, resolve: str | None = None
) -> str:
    curl: tuple[str, ...] = (
        "/usr/bin/curl",
        "--disable",
        "-fsS",
        "--noproxy",
        "*",
        "--max-time",
        "4",
    )
    scheme = "HTTPS" if origin.startswith("https:") else "HTTP"
    if scheme == "HTTPS":
        if ca is None:
            raise InstallError("No trusted CA is available for the HTTPS listener")
        curl += ("--cacert", str(ca))
    if authority is not None:
        curl += ("--header", f"Host: {authority}")
    if resolve is not None:
        curl += ("--resolve", resolve)
    for attempt in range(PANEL_CHECK_ATTEMPTS):
        try:
            response = json.loads(
                run(*curl, f"{origin}/api/v1/auth/setup", phase=f"panel {scheme} readiness")
            )
            state = response.get("state") if isinstance(response, dict) else None
            if isinstance(state, str) and state in ("UNINITIALIZED", "READY", "RECOVERY_PENDING"):
                run(*curl, "--output", "/dev/null", f"{origin}/", phase="trusted panel page")
                return state
        except (InstallError, json.JSONDecodeError):
            pass
        if attempt + 1 < PANEL_CHECK_ATTEMPTS:
            time.sleep(1)
    detail = " with the installed certificate" if scheme == "HTTPS" else ""
    raise InstallError(f"Managed {scheme} did not return a valid setup state{detail}")


def install_panel(
    interface: str,
    port: int | None,
    installed_ref: str | None = None,
    update_source: str | None = None,
    channel: str = "main",
    ssh_config: Path | None = None,
    hostname: str | None = None,
    http_port: int | None = None,
) -> None:
    from .managed_update import Update, adopt, configured_origin
    from .update_source import ssh_config_for

    started = time.monotonic()
    if not (ROOT / ".git").is_dir() and not (installed_ref and update_source):
        raise InstallError(
            "For a trusted release tree, provide --installed-ref and --update-source"
        )
    if ssh_config is not None:
        ssh_config_for(configured_origin(ROOT, update_source), ssh_config)
    host.inspect_platform()
    if not host.systemd_ready():
        raise InstallError("systemd must be running as PID 1")
    host.install_packages(
        [
            package
            for package in ("iproute2", "ca-certificates")
            if not host.package_installed(package)
        ]
    )
    lan = lan_address(interface)
    hostname = local_dns.hostname(hostname) if hostname else None
    suffix = "" if port == 443 else f":{port}"
    ip_authority = f"{lan.ip}{suffix}" if port is not None else ""
    authority = f"{hostname or lan.ip}{suffix}" if port is not None else ""
    origin = f"https://{authority}" if authority else ""
    ip_origin = f"https://{ip_authority}" if ip_authority else ""
    http_authority = str(lan.ip) if http_port == 80 else f"{lan.ip}:{http_port}"
    if http_port is not None:
        print(
            "HTTP sends passwords, setup tokens and session data in cleartext. Use only a trusted LAN.",
            flush=True,
        )
    compose = ROOT / "deploy/compose"
    env_file = compose / ".env"
    record = WEB / "panel-install.json"
    if not present(record) and (
        present(WEB) or present(WEB_DB) or present(env_file) or present(Paths().runtime)
    ):
        raise InstallError(
            "Panel setup requires a clean host or a retry of the same panel installation"
        )
    if read_small(Path("/proc/sys/net/ipv4/ip_forward"), 8).strip() != "0":
        raise InstallError("The dedicated Docker host requires global IPv4 forwarding off")
    if not present(record):
        for selected_port in (port, http_port):
            if selected_port is not None and run(
                "/usr/bin/ss", "-H", "-ltn", f"sport = :{selected_port}", phase="panel port check"
            ):
                raise InstallError(
                    f"The selected panel port {selected_port} already has a listener"
                )
    profile = (compose / "docker-gateway.json").read_text(encoding="utf-8")
    if present(DOCKER_CONFIG):
        verify_path(DOCKER_CONFIG)
        if json.loads(read_small(DOCKER_CONFIG)) != json.loads(profile):
            raise InstallError("An unrelated Docker daemon configuration already exists")
    elif Path("/run/docker.sock").exists() or Path("/var/lib/docker").exists():
        raise InstallError(
            "An unmanaged Docker installation exists. Use the existing deployment procedure"
        )
    directory(WEB)
    install_record = {"interface": interface, "origin": origin}
    if http_port is not None:
        install_record["http_origin"] = f"http://{http_authority}"
    write_once(record, json.dumps(install_record, sort_keys=True) + "\n")
    directory(DOCKER_CONFIG.parent)
    if not present(DOCKER_CONFIG):
        write_atomic(DOCKER_CONFIG, profile, 0o644)
    print("Preparing the dedicated Docker host and DHCPv4 dependencies", flush=True)
    host.install_packages([package for package in PACKAGES if not host.package_installed(package)])
    run("/usr/bin/systemctl", "enable", "--now", "docker.service", phase="Docker activation")
    for row in run(
        *DOCKER,
        "ps",
        "-a",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.project"}}',
        phase="Docker ownership check",
    ).splitlines():
        if row.partition(" ")[2] != PROJECT:
            raise InstallError("The dedicated Docker host already contains another workload")
    print("Preparing the native runtime and Management API socket", flush=True)
    paths = Paths()
    selected, _ = paths.app.selected()
    if selected is None:
        run("/bin/bash", str(ROOT / "install.sh"), phase="native installation", timeout=900)
        selected, _ = paths.app.selected()
    inventory = read_app(selected)["files"] if selected is not None else None
    if not isinstance(inventory, dict) or set(inventory) != set(NATIVE_FILES):
        raise InstallError("The selected native app does not match the panel installer inventory")
    run(str(LAUNCHER), "register", phase="native registration", timeout=120)
    run(
        "/bin/bash",
        str(ROOT / "scripts/management-socket.sh"),
        "enable",
        phase="Management API socket",
        timeout=120,
    )
    import pwd

    account = pwd.getpwnam("kvazar-api")
    if not present(WEB_DB):
        directory(WEB_DB, 0o700)
    info = WEB_DB.lstat()
    if (
        stat.S_ISDIR(info.st_mode)
        and (info.st_uid, info.st_gid) == (0, 0)
        and not any(WEB_DB.iterdir())
    ):
        os.chown(WEB_DB, account.pw_uid, account.pw_gid, follow_symlinks=False)
    verify_path(WEB_DB, directory=True, mode=0o700, uid=account.pw_uid, gid=account.pw_gid)
    ca = tls(lan.ip, hostname) if port is not None else None
    if hostname and port is not None:
        local_dns.store(local_dns.PANEL, {hostname: str(lan.ip)})
    routes = json.loads(
        run(
            "/usr/sbin/ip",
            "-j",
            "-4",
            "route",
            "show",
            "table",
            "all",
            phase="private bridge preflight",
        )
    )
    if present(env_file):
        verify_path(env_file)
        saved = dict(line.split("=", 1) for line in read_small(env_file).splitlines())
        subnet = ipaddress.IPv4Network(saved["KVAZAR_WEB_API_SUBNET"])
    else:
        subnet = bridge_subnet(routes)
    proxy, backend = subnet.network_address + 1, subnet.network_address + 2
    options = {
        "COMPOSE_PROJECT_NAME": PROJECT,
        "KVAZAR_API_UID": account.pw_uid,
        "KVAZAR_API_GID": account.pw_gid,
        "KVAZAR_WEB_ORIGIN": origin,
        "KVAZAR_WEB_AUTHORITY": authority,
        "KVAZAR_WEB_HOSTNAME": hostname or "",
        "KVAZAR_WEB_IP_AUTHORITY": ip_authority,
        "KVAZAR_WEB_IP_ORIGIN": ip_origin,
        "KVAZAR_WEB_BIND_ADDRESS": lan.ip,
        "KVAZAR_WEB_HTTPS_PORT": port or "",
        "KVAZAR_WEB_HTTP_PORT": http_port or "",
        "KVAZAR_WEB_LAN_CIDR": lan.network,
        "KVAZAR_WEB_API_SUBNET": subnet,
        "KVAZAR_WEB_PROXY_IP": proxy,
        "KVAZAR_WEB_BACKEND_IP": backend,
    }
    if (
        http_port is None
        and present(env_file)
        and "KVAZAR_WEB_HTTP_PORT=" not in read_small(env_file)
    ):
        # A retry of an older HTTPS-only installation keeps the original environment file.
        del options["KVAZAR_WEB_HTTP_PORT"]
    write_once(env_file, "".join(f"{key}={value}\n" for key, value in options.items()))
    print("Building the pinned panel image and starting the management listeners", flush=True)
    command = (*DOCKER, "compose", "--env-file", str(env_file), "-f", str(compose / "compose.yml"))
    run(*command, "build", "backend", phase="panel image build", timeout=1200)
    run(*command, "pull", "nginx", phase="pinned Nginx image", timeout=300)
    run(
        "/bin/bash",
        str(ROOT / "scripts/management-web.sh"),
        "enable",
        phase="managed web startup",
        timeout=240,
    )
    inspected = {
        "services": {
            name: {"environment": {key: str(value) for key, value in options.items()}}
            for name in ("nginx", "backend")
        }
    }
    listeners = endpoints(inspected)
    states = {
        wait_for_panel(url, ca, authority=host, resolve=resolve) for url, host, resolve in listeners
    }
    if len(states) != 1:
        raise InstallError("Panel listeners reported different setup states")
    state = states.pop()
    if not present(Update(paths).state):
        adopt(ROOT, installed_ref, update_source, channel, ca, ssh_config=ssh_config)
    for url, _, _ in listeners:
        print(f"Panel: {url}")
    if ca is not None:
        print(f"Trust the CA copied from the host over SSH: {ca}")
    if state == "UNINITIALIZED":
        # This token goes to the invoking administrator's terminal only.
        token = run(
            *command,
            "exec",
            "-T",
            "backend",
            "python",
            "-m",
            "backend.web_auth",
            "bootstrap-issue",
            phase="administrator bootstrap",
        )
        print(f"Single-use setup token: {token}")
    else:
        print(f"Panel setup state: {state}")
    print(
        f"Host setup elapsed: {int(time.monotonic() - started)} seconds. Continue setup in the browser."
    )


def main() -> int:
    import fcntl

    parser = argparse.ArgumentParser(
        description="Install Kvazar and its trusted LAN panel on a clean host", allow_abbrev=False
    )
    parser.add_argument("--interface", required=True)
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--listeners", choices=("http", "https", "both"), default="https")
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--installed-ref")
    parser.add_argument("--update-source")
    parser.add_argument("--channel", choices=CHANNELS, default="main")
    parser.add_argument("--ssh-config", type=Path)
    parser.add_argument("--hostname")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if not 1 <= args.http_port <= 65535 or (
        args.listeners == "both" and args.http_port == args.port
    ):
        parser.error(
            "--http-port must be between 1 and 65535 and distinct from the enabled HTTPS port"
        )
    try:
        lock_path = Path("/run/kvazar-panel-install.lock")
        verify_path(lock_path.parent, directory=True)
        with os.fdopen(
            os.open(lock_path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600), "r+b"
        ) as lock:
            verify_path(lock_path, mode=0o600)
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            install_panel(
                args.interface,
                args.port if args.listeners != "http" else None,
                args.installed_ref,
                args.update_source,
                args.channel,
                args.ssh_config,
                args.hostname,
                args.http_port if args.listeners != "https" else None,
            )
    except BlockingIOError:
        print("Error: another panel install is in progress", file=sys.stderr)
        return 1
    except (
        InstallError,
        OSError,
        subprocess.TimeoutExpired,
        ValueError,
        TypeError,
        KeyError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0
