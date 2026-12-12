"""Start and stop the installed Compose project without the deployment checkout."""

import ipaddress
import json
import re
import socket
import stat
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DOCKER = ("/usr/bin/docker", "--host", "unix:///run/docker.sock")
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
API_SOCKET = Path("/run/kvazar-gateway/api/control.sock")
API_PEER = Path("/etc/kvazar-gateway/api-peer-uid")
REQUEST_ID = "web-readiness"
REPLY_LIMIT = 128 * 1024
READY_SECONDS = 60
STOP = ("stop", "--timeout", "10", "nginx", "backend")


def command(*args: str, timeout: float = 10) -> str:
    result = subprocess.run(
        args, check=False, capture_output=True, encoding="utf-8", timeout=timeout, env=ENV
    )
    if result.returncode:
        raise RuntimeError(f"Command failed: {args[0]} {args[1]}")
    return result.stdout


def project_command(directory: Path, name: str) -> tuple[str, ...]:
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]*", name) is None:
        raise ValueError("Invalid Compose project name")
    return (
        *DOCKER,
        "compose",
        "--project-name",
        name,
        "--env-file",
        "/dev/null",
        "-f",
        str(directory / "compose.json"),
    )


def deployment_settings(config: dict[str, Any]) -> tuple[str, int, int]:
    address = ipaddress.IPv4Address(
        config["services"]["nginx"]["environment"]["KVAZAR_WEB_BIND_ADDRESS"]
    )
    if address.is_unspecified or address.is_loopback or address.is_multicast:
        raise ValueError("The web bind address must be a specific LAN IPv4 address")
    identity = config["services"]["backend"]["user"]
    if not re.fullmatch(r"[1-9][0-9]{0,9}:[1-9][0-9]{0,9}", identity):
        raise ValueError("Compose must use a numeric, non-root Management API UID and GID")
    uid, gid = (int(value) for value in identity.split(":"))
    if max(uid, gid) >= 2**32 - 1:
        raise ValueError("Invalid Management API UID or GID")
    return str(address), uid, gid


def endpoints(config: dict[str, Any]) -> tuple[tuple[str, str, str], ...]:
    services = config["services"]
    backend, nginx = (services[name]["environment"] for name in ("backend", "nginx"))
    address = str(ipaddress.IPv4Address(nginx["KVAZAR_WEB_BIND_ADDRESS"]))
    port, http = (nginx.get(f"KVAZAR_WEB_{scheme}_PORT", "") for scheme in ("HTTPS", "HTTP"))
    for candidate in (port, http):
        if not isinstance(candidate, str) or (
            candidate
            and (not re.fullmatch(r"[1-9][0-9]{0,4}", candidate) or int(candidate) > 65535)
        ):
            raise ValueError("Invalid panel listener port")
    if port == http:
        raise ValueError("Configure distinct panel listener ports or disable one listener")
    if backend.get("KVAZAR_WEB_HTTP_PORT", "") != http or (
        http and backend.get("KVAZAR_WEB_BIND_ADDRESS") != address
    ):
        raise ValueError("Panel HTTP listener and backend origin disagree")
    http_endpoint: tuple[tuple[str, str, str], ...] = ()
    if http:
        authority = address if http == "80" else f"{address}:{http}"
        http_endpoint = ((f"http://{authority}", authority, f"{address}:{http}:{address}"),)
    if not port:
        if any(backend.get(f"KVAZAR_WEB_{field}") for field in ("ORIGIN", "IP_ORIGIN")):
            raise ValueError("Clear the HTTPS origins when the HTTPS listener is disabled")
        return http_endpoint
    suffix = "" if port == "443" else f":{port}"
    origin, authority = backend["KVAZAR_WEB_ORIGIN"], nginx["KVAZAR_WEB_AUTHORITY"]
    host = urlsplit(origin).hostname
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if not host or len(host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})*", host):
        raise ValueError("Invalid panel HTTPS hostname")
    if authority != f"{host}{suffix}" or origin != f"https://{authority}":
        raise ValueError("Panel HTTPS origin, exact authority and listener port disagree")
    last = host.rsplit(".", 1)[-1]
    if re.fullmatch(r"(?:[0-9]+|0x[0-9a-f]+)", last) and host != address:
        raise ValueError("The panel origin IP must match the LAN bind address")
    alternate = backend.get("KVAZAR_WEB_IP_ORIGIN", "")
    alternate_authority = nginx.get("KVAZAR_WEB_IP_AUTHORITY", authority)
    if not alternate:
        if alternate_authority != authority:
            raise ValueError("The panel IPv4 authority is missing its HTTPS origin")
        return ((origin, authority, f"{host}:{port}:{address}"),) + http_endpoint
    if alternate_authority != f"{address}{suffix}" or alternate != f"https://{alternate_authority}":
        raise ValueError("The panel IPv4 endpoint must use the LAN bind address and listener port")
    return (
        tuple(
            dict.fromkeys(
                (
                    (origin, authority, f"{host}:{port}:{address}"),
                    (alternate, alternate_authority, f"{address}:{port}:{address}"),
                )
            )
        )
        + http_endpoint
    )


def probe_socket() -> None:
    request = {
        "version": 1,
        "request_id": REQUEST_ID,
        "operation": "capabilities.list",
        "params": {},
    }
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(4)
        conn.connect(str(API_SOCKET))
        conn.sendall(json.dumps(request).encode("utf-8") + b"\n")
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as response:
            data = response.readline(REPLY_LIMIT + 2)
    if not data.endswith(b"\n") or len(data) > REPLY_LIMIT + 1:
        raise RuntimeError("Invalid Management API readiness response")
    reply = json.loads(data)
    if (
        not isinstance(reply, dict)
        or reply.keys() != {"version", "request_id", "result"}
        or type(reply["version"]) is not int
        or reply["version"] != 1
        or reply["request_id"] != REQUEST_ID
        or not isinstance(reply["result"], list)
    ):
        raise RuntimeError("Management API readiness probe was rejected")


def verify_socket(directory: Path, uid: int, gid: int, timeout: float) -> None:
    peer = API_PEER.lstat()
    if (
        not stat.S_ISREG(peer.st_mode)
        or peer.st_uid != 0
        or peer.st_nlink != 1
        or stat.S_IMODE(peer.st_mode) != 0o600
        or API_PEER.read_bytes() != f"{uid}\n".encode("ascii")
    ):
        raise RuntimeError("The native Management API peer does not match Compose")
    endpoint = API_SOCKET.lstat()
    if (
        not stat.S_ISSOCK(endpoint.st_mode)
        or (endpoint.st_uid, endpoint.st_gid) != (0, gid)
        or stat.S_IMODE(endpoint.st_mode) != 0o660
    ):
        raise RuntimeError("The Management API socket has unexpected ownership or mode")
    probe = subprocess.run(
        (sys.executable, "-I", "-B", "-", "probe"),
        input=(directory / "web_runtime.py").read_bytes(),
        user=uid,
        group=gid,
        extra_groups=[],
        env=ENV,
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    if probe.returncode:
        raise RuntimeError("The Management API rejected the configured backend identity")


def wait_ready(directory: Path, address: str, uid: int, gid: int) -> None:
    deadline = time.monotonic() + READY_SECONDS

    def time_left() -> float:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return min(5, remaining)

    while True:
        stage = "local Docker daemon"
        try:
            options = (
                json.loads(
                    command(
                        *DOCKER,
                        "info",
                        "--format",
                        "{{json .SecurityOptions}}",
                        timeout=time_left(),
                    )
                )
                or []
            )
            if {"name=rootless", "name=userns"}.intersection(options):
                raise ValueError("Managed web requires rootful Docker without UID remapping")
            stage = "configured LAN IPv4 address"
            links = json.loads(
                command("/usr/sbin/ip", "-j", "-4", "address", "show", "up", timeout=time_left())
            )
            if not any(
                item["local"] == address for link in links for item in link.get("addr_info", [])
            ):
                raise RuntimeError("The IPv4 address is not assigned to an up interface")
            stage = "native Management API socket"
            verify_socket(directory, uid, gid, time_left())
            return
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(1, remaining))
            if remaining <= 0 or time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out waiting for {stage}") from error


def run(action: str, directory: Path) -> None:
    config = json.loads((directory / "compose.json").read_text(encoding="utf-8"))
    compose = project_command(directory, config["name"])
    if action == "stop":
        command(*compose, *STOP, timeout=35)
        return
    endpoints(config)
    wait_ready(directory, *deployment_settings(config))
    try:
        command(
            *compose,
            "up",
            "-d",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "20",
            "backend",
            "nginx",
            timeout=75,
        )
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        with suppress(OSError, RuntimeError, subprocess.TimeoutExpired):
            command(*compose, *STOP, timeout=35)
        raise


def main() -> int:
    try:
        (action,) = sys.argv[1:]
        if action == "probe":
            probe_socket()
        elif action in {"start", "stop"}:
            run(action, Path(__file__).parent)
        else:
            raise ValueError("Unknown web lifecycle action")
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Kvazar web: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
