"""Run from the checkout in an empty private mount and network namespace."""

import contextlib
import grp
import hashlib
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent import (
    config,
    dhcpv4,
    gateway,
    local_dns,
    management_socket,
    operations,
    runtime,
)
from agent.kvazar_agent.management import Controller as Management
from agent.kvazar_agent.management_cli import uuid7
from agent.kvazar_agent.management_journal import APIError
from agent.kvazar_agent.model import (
    GatewayError,
    Object,
    digest,
    empty_state,
    load_state,
    obj,
    save_state,
)
from agent.kvazar_agent.registry import catalog
from backend.protocol import native_call
from scripts.kvazar_install import api as installer_api
from scripts.kvazar_install import host as installer_host
from scripts.kvazar_install import (
    managed_update,
    native,
    storage,
    update_runtime,
    update_source,
    web,
)
from scripts.kvazar_install.artifacts import InstallError

LAN, CLIENT, OTHER = "192.0.2.2", "192.0.2.3", "192.0.2.4"
WAN, UPSTREAM = "198.51.100.10", "192.0.2.1"
WAN_DIRECT = "198.51.100.12"
DNS_FIXTURE_PORT = 5300
WAN6 = "2001:db8:20::10"
CLIENT_MAC = "02:00:00:00:00:03"
HOST_PORT, ECHO_PORT = 18081, 18080
NS_LAN, NS_CLIENT, NS_OTHER = "fixture-lan", "fixture-client", "fixture-other"
BIN_IP = "/usr/sbin/ip"


def run(*args: str) -> bytes:
    return subprocess.check_output(args, timeout=20)


def forwarding(enabled: bool) -> None:
    Path("/proc/sys/net/ipv4/ip_forward").write_text(f"{int(enabled)}\n", encoding="utf-8")
    for interface in ("all", "lan0"):
        path = Path(f"/proc/sys/net/ipv4/conf/{interface}/send_redirects")
        path.write_text("0\n", encoding="utf-8")


def topology() -> None:
    run("mount", "-t", "tmpfs", "-o", "mode=0755", "tmpfs", "/run")
    run(BIN_IP, "link", "set", "lo", "up")
    for namespace in (NS_LAN, NS_CLIENT, NS_OTHER):
        run(BIN_IP, "netns", "add", namespace)
        run(BIN_IP, "-n", namespace, "link", "set", "lo", "up")
    run(BIN_IP, "-n", NS_LAN, "link", "add", "switch0", "type", "bridge")
    for interface, peer, namespace, address, mac in (
        ("lan0", "edge0", "", LAN, "02:00:00:00:00:02"),
        ("client0", "edge1", NS_CLIENT, CLIENT, CLIENT_MAC),
        ("other0", "edge2", NS_OTHER, OTHER, "02:00:00:00:00:04"),
    ):
        run(BIN_IP, "link", "add", interface, "type", "veth", "peer", "name", peer)
        run(BIN_IP, "link", "set", peer, "netns", NS_LAN)
        run(BIN_IP, "-n", NS_LAN, "link", "set", peer, "master", "switch0")
        run(BIN_IP, "-n", NS_LAN, "link", "set", peer, "up")
        prefix: tuple[str, ...] = (BIN_IP,)
        if namespace:
            run(BIN_IP, "link", "set", interface, "netns", namespace)
            prefix = (BIN_IP, "-n", namespace)
        run(*prefix, "link", "set", "dev", interface, "address", mac, "up")
        run(*prefix, "addr", "add", f"{address}/24", "dev", interface)
        run(
            *prefix,
            "-6",
            "addr",
            "add",
            f"2001:db8:10::{address[-1]}/64",
            "dev",
            interface,
            "nodad",
        )
        if namespace:
            run(*prefix, "route", "add", "default", "via", LAN)
            run(*prefix, "-6", "route", "add", "default", "via", "2001:db8:10::2")
    run(BIN_IP, "-n", NS_LAN, "link", "set", "switch0", "up")
    run(BIN_IP, "-n", NS_LAN, "addr", "add", f"{UPSTREAM}/24", "dev", "switch0")
    run(BIN_IP, "-n", NS_LAN, "addr", "add", f"{WAN}/32", "dev", "lo")
    run(BIN_IP, "route", "add", f"{WAN}/32", "via", UPSTREAM)
    run(BIN_IP, "-n", NS_LAN, "-6", "addr", "add", "2001:db8:10::1/64", "dev", "switch0", "nodad")
    run(BIN_IP, "-n", NS_LAN, "-6", "addr", "add", f"{WAN6}/128", "dev", "lo", "nodad")
    run(BIN_IP, "-6", "route", "add", f"{WAN6}/128", "via", "2001:db8:10::1")
    forwarding(False)


def echo(address: str, port: int) -> None:
    import selectors

    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(family) as tcp, socket.socket(family, socket.SOCK_DGRAM) as udp:
        tcp.bind((address, port))
        udp.bind((address, port))
        tcp.listen()
        with selectors.DefaultSelector() as selector:
            for listener in (tcp, udp):
                selector.register(listener, selectors.EVENT_READ)
            print("READY", flush=True)
            while True:
                for event, _ in selector.select():
                    if event.fileobj is tcp:
                        conn, peer = tcp.accept()
                        with conn:
                            if conn.recv(32):
                                conn.sendall(peer[0].encode())
                    else:
                        payload, peer = udp.recvfrom(32)
                        if payload:
                            udp.sendto(peer[0].encode(), peer)


def probe(address: str, port: int, transport: str) -> None:
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(
        family, socket.SOCK_STREAM if transport == "tcp" else socket.SOCK_DGRAM
    ) as sock:
        sock.settimeout(1.0)
        try:
            sock.connect((address, port))
            sock.sendall(b"fixture")
            print(sock.recv(64).decode() or "blocked")
        except OSError:
            print("blocked")


def dns_echo(address: str, source: str) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((address, DNS_FIXTURE_PORT))
        print("READY", flush=True)
        while True:
            query, peer = sock.recvfrom(1024)
            if len(query) < 17:
                continue
            end = 12
            while query[end]:
                end += query[end] + 1
            reply = query[:2] + struct.pack("!5H", 0x8180, 1, 1, 0, 0) + query[12 : end + 5]
            answer = "203.0.113.12" if address == WAN_DIRECT else "203.0.113.10"
            if peer[0] != source:
                answer = "203.0.113.254"
            reply += struct.pack("!HHHIH4s", 0xC00C, 1, 1, 0, 4, socket.inet_aton(answer))
            sock.sendto(reply, peer)


def dns_query(name: str, protocol: str, resolver: str = LAN) -> None:
    query = struct.pack("!6H", 123, 0x0100, 1, 0, 0, 0)
    query += b"".join(bytes([len(part)]) + part.encode("ascii") for part in name.split("."))
    query += b"\x00\x00\x01\x00\x01"
    with socket.socket(
        socket.AF_INET, socket.SOCK_STREAM if protocol == "tcp" else socket.SOCK_DGRAM
    ) as sock:
        sock.settimeout(3)
        try:
            sock.connect((resolver, 53))
            if protocol == "tcp":
                sock.sendall(struct.pack("!H", len(query)) + query)
                with sock.makefile("rb") as stream:
                    length = stream.read(2)
                    reply = stream.read(struct.unpack("!H", length)[0]) if length else b""
            else:
                sock.sendall(query)
                reply = sock.recv(1024)
        except OSError:
            reply = b""
    answer_count = struct.unpack_from("!H", reply, 6)[0] if len(reply) >= 12 else 0
    print(socket.inet_ntoa(reply[-4:]) if answer_count == 1 else "blocked")


def scoped(*args: str, ns: str = "") -> tuple[str, ...]:
    prefix = (BIN_IP, "netns", "exec", ns) if ns else ()
    return (*prefix, sys.executable, __file__, *args)


def expect_dns(
    name: str, protocol: str, answer: str, resolver: str = LAN, ns: str = NS_CLIENT
) -> None:
    actual = run(*scoped("dns-query", name, protocol, resolver, ns=ns)).decode().strip()
    assert actual == answer, (name, protocol, actual, answer)


@contextlib.contextmanager
def listener(address: str, port: int, ns: str = "") -> Iterator[None]:
    with subprocess.Popen(
        scoped("echo", address, str(port), ns=ns), stdout=subprocess.PIPE
    ) as proc:
        try:
            assert proc.stdout is not None and proc.stdout.readline() == b"READY\n"
            yield
        finally:
            proc.terminate()
            proc.wait(timeout=5)


@contextlib.contextmanager
def dns_listener(address: str, source: str) -> Iterator[None]:
    with subprocess.Popen(
        scoped("dns-echo", address, source, ns=NS_LAN), stdout=subprocess.PIPE
    ) as proc:
        try:
            assert proc.stdout is not None and proc.stdout.readline() == b"READY\n"
            yield
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def expect(address: str, port: int, source: str, ns: str = NS_CLIENT) -> None:
    for protocol in ("tcp", "udp"):
        result = run(*scoped("probe", address, str(port), protocol, ns=ns)).decode().strip()
        assert result == source, (address, port, protocol, ns, result, source)


def enrollment_conflict(controller: runtime.Runtime, message: str) -> None:
    try:
        controller.enable_gateway("lan0", CLIENT, CLIENT_MAC)
    except GatewayError as error:
        assert message in str(error)
    else:
        raise AssertionError(f"Expected GATEWAY enrollment conflict: {message}")
    assert controller.gateway.mode() == "TEST"


def candidate() -> Object:
    state = empty_state()
    now = int(time.time())
    profile = {
        "outbounds": [
            {
                "tag": "vpn",
                "protocol": "vless",
                "settings": {
                    "address": WAN,
                    "port": 443,
                    "encryption": "none",
                    "id": "00000000-0000-4000-8000-000000000001",
                },
                "streamSettings": {"security": "tls", "tlsSettings": {"serverName": "vpn.example"}},
            }
        ],
    }
    state["subscriptions"]["fixture"] = {
        "url": "https://subscription.example.invalid/fixture",
        "enabled": True,
        "raw": json.dumps(profile),
        "authorized_at": now,
        "expires": None,
        "cache": 600,
    }
    state["connection"].update(
        mode="PROVIDER_PROFILE", sources=["fixture"], profile=catalog(state, now)[0].id
    )
    state["overrides"] = [{"enabled": True, "kind": "ip", "value": WAN, "action": "DIRECT"}]
    return state


class Controller(runtime.Runtime):
    def __init__(self, path: Path, binary: str) -> None:
        super().__init__(path)
        self.binary = binary
        self.process: subprocess.Popen[bytes] | None = None
        self.action: list[str] = []

    def as_xray(self, *args: str) -> tuple[str, ...]:
        return (
            "/usr/bin/setpriv",
            "--reuid=65534",
            "--regid=65534",
            "--clear-groups",
            "--inh-caps=-all,+net_raw,+net_bind_service",
            "--ambient-caps=-all,+net_raw,+net_bind_service",
            "--bounding-set=-all,+net_raw,+net_bind_service",
            "--no-new-privs",
            self.binary,
            *args,
        )

    def validate(self, data: bytes, release: Path = runtime.CORE) -> None:
        path = self.path / "candidate.json"
        path.write_bytes(data)
        os.chown(path, 0, 65534)
        path.chmod(0o640)
        run(*self.as_xray("run", "-test", "-config", str(path)))
        path.unlink()

    def control(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        op = args[0]
        running = self.process is not None and self.process.poll() is None
        if args[-1] == runtime.LAN_FORWARDING:
            return subprocess.CompletedProcess(args, 0, b"")
        if args[-1] == runtime.DHCPV4:
            return subprocess.CompletedProcess(args, 3, b"")
        if op == "is-active":
            return subprocess.CompletedProcess(args, 0 if running else 3, b"")
        if op == "show":
            assert self.process is not None
            return subprocess.CompletedProcess(args, 0, str(self.process.pid).encode())
        if op == "stop" and self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=5)
            self.process = None
        if op == "start":
            assert args[1] == self.xray_unit()
            self.process = subprocess.Popen(self.as_xray("run", "-config", str(self.active)))
        self.action.append(op)
        return subprocess.CompletedProcess(args, 0, b"")

    def units_safe(self) -> None:
        pass

    def registered(self) -> bool:
        return True

    def managed_unit(self, name: str) -> bool:
        return name in runtime.UNITS

    def observe_unit(self, name: str, *args: str) -> bytes:
        running = (
            self.process is not None and self.process.poll() is None and name == self.xray_unit()
        )
        pid = str(self.process.pid).encode() if running and self.process is not None else b"0"
        if "--value" in args:
            return pid
        return b"MainPID=" + pid + b"\nActiveState=" + (b"active" if running else b"inactive")


def verify_api_first(controller: Controller) -> None:
    base = Path("/run/kvazar-api-first-fixture")
    base.mkdir(mode=0o755)
    paths = native.Paths(
        base / "app-root", base / "config", base / "state", Path("/run/kvazar-gateway")
    )
    storage.ensure_owned_dir(paths.runtime, 0o755)
    recipe = paths.app.path / "selection" / "current" / "units" / native.API_TMPFILES
    recipe.parent.mkdir(parents=True)
    recipe.write_text("d /run/kvazar-gateway/api 0750 root 65534 -\n", encoding="utf-8")
    recipe.chmod(0o644)
    socket_path = paths.volatile / "api" / "control.sock"
    marker = paths.volatile / storage.OWNER_FILE
    validate = controller.validate

    def verify_and_validate(data: bytes) -> None:
        # Keep the installed path checks active and inject only the NSS records.
        controller.verify_identities()
        validate(data)

    with (
        patch.object(native, "Paths", return_value=paths),
        patch.object(native, "check_accounts", return_value={name: {} for name in native.ACCOUNTS}),
        patch.object(management_socket, "allowed_uid", return_value=65533),
        patch.object(controller, "validate", side_effect=verify_and_validate),
        socket.socket(socket.AF_UNIX) as listener,
    ):
        assert not paths.volatile.exists()
        assert cli.main(["_prepare-api-runtime"]) == 0
        storage.check_owned_dir(paths.volatile, 0o755, gid=0)
        with runtime.locked():
            assert cli.main(["_prepare-api-runtime"]) == 0

        listener.bind(str(socket_path))
        os.chown(socket_path, 0, 65534)
        socket_path.chmod(0o660)
        listener.listen(1)
        listener.settimeout(4)
        management = Management(controller)
        management.initialize()
        pid = os.fork()
        if pid == 0:
            try:
                os.setgroups([])
                os.setgid(65534)
                os.setuid(65533)
                result = native_call(socket_path, "api-first", "capabilities.list", {}, False)
                success = any(
                    item["id"] == "runtime.start" and item["availability"] == "AVAILABLE"
                    for item in result
                )
                os._exit(0 if success else 1)
            except Exception:
                os._exit(1)
        conn, _ = listener.accept()
        management_socket.connection(conn, management, 65533)
        assert os.waitpid(pid, 0)[1] == 0

        assert cli.dispatch(controller, {"command": "validate"}) == {"configuration": "valid"}
        start = obj(
            management.submit(
                65533,
                "runtime.start",
                {
                    "expected_revision": management.revision(),
                    "idempotency_key": uuid7(),
                },
            )
        )["operation_id"]
        entry = management.journal.work()
        assert entry is not None and entry["id"] == start
        management.execute(entry)
        assert management.journal.operation(start)["state"] == "SUCCEEDED"
        assert controller.xray_unit() == runtime.XRAY
        for port in config.PORTS.values():
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                pass
        management.stop()

        # Reproduce the legacy layout with a live socket, then repair it in place.
        marker.unlink()
        inode = socket_path.stat().st_ino
        unrelated = paths.volatile / "unrelated-fixture"
        unrelated.touch()
        try:
            with runtime.locked():
                native.repair_api_runtime(paths, 65534)
        except InstallError as error:
            assert "Unexpected entries" in str(error)
        else:
            raise AssertionError("Unexpected content must block legacy migration")
        assert not marker.exists() and unrelated.exists()
        unrelated.unlink()
        with runtime.locked():
            native.repair_api_runtime(paths, 65534)
        assert socket_path.stat().st_ino == inode
        assert cli.dispatch(controller, {"command": "validate"}) == {"configuration": "valid"}

    print("Stage 6 API-first runtime setup, TEST validation and Start, and in-place repair passed.")


def verify_management(controller: Controller) -> None:
    management = Management(controller)
    management.initialize()

    def submit(method: str, **params: object) -> Object:
        params["idempotency_key"] = uuid7()
        if method != "runtime.stop":
            params["expected_revision"] = management.revision()
        job = obj(management.submit(1001, method, params))["operation_id"]
        entry = management.journal.work()
        assert entry is not None and entry["id"] == job
        management.execute(entry)
        return management.journal.operation(job)

    context = "synthetic_session"
    enrollment = {"interface": "lan0", "client_ipv4": CLIENT, "client_mac": CLIENT_MAC}
    run(BIN_IP, "-n", NS_CLIENT, "route", "replace", "default", "via", LAN)

    # Model a Docker NAT prerouting hook before enrollment and after Xray is ready.
    def install_foreign_hook() -> None:
        run(gateway.NFT, "add", "table", "ip", "docker_fixture")
        run(
            gateway.NFT,
            "add",
            "chain",
            "ip",
            "docker_fixture",
            "prerouting",
            "{ type nat hook prerouting priority dstnat; }",
        )

    def remove_foreign_hook() -> None:
        run(gateway.NFT, "delete", "table", "ip", "docker_fixture")

    install_foreign_hook()
    rejected = submit(
        "mode.prepare", target="GATEWAY", enrollment=enrollment, session_context=context
    )
    assert rejected["error"]["code"] == "NETWORK_CONFLICT", rejected
    assert controller.gateway.mode() == "TEST"
    remove_foreign_hook()
    plan = submit("mode.prepare", target="GATEWAY", enrollment=enrollment, session_context=context)
    assert plan["state"] == "SUCCEEDED", plan
    ready = submit(
        "mode.set", plan_id=plan["result"]["plan_id"], confirm="GATEWAY", session_context=context
    )
    assert ready["result"]["protection"]["value"] == "GUARDED", ready
    expect(WAN, ECHO_PORT, "blocked")
    assert controller.verified_stopped()
    health = controller.health

    def fail_after_readiness() -> None:
        health()
        raise GatewayError("Synthetic failure after Xray started")

    with patch.object(controller, "health", fail_after_readiness):
        failure = submit("runtime.start")
    assert failure["state"] == "FAILED", failure
    recovered = Management(controller)
    recovered.recover()
    assert recovered.reconcile() == "stopped"
    assert recovered.journal.snapshot()["generation"] is None
    expect(WAN, ECHO_PORT, "blocked")
    start = submit("runtime.start")
    assert start["result"]["protection"]["value"] == "INTERCEPTING", start
    expect(WAN, ECHO_PORT, LAN)
    expect(WAN, 53, LAN)
    install_foreign_hook()
    assert controller.gateway.protection(True) == "unverified"
    assert management.reconcile() == "unverified" and controller.verified_stopped()
    assert controller.gateway.protection(False) == "unverified"
    assert b"docker_fixture" in run(gateway.NFT, "-j", "list", "ruleset")
    expect(WAN, ECHO_PORT, "blocked")
    remove_foreign_hook()
    assert management.reconcile() == "stopped"
    assert controller.gateway.protection(False) == "guarded"
    assert submit("runtime.start")["result"]["protection"]["value"] == "INTERCEPTING"
    stop = submit("runtime.stop")
    assert stop["result"]["protection"]["value"] == "GUARDED", stop
    Management(controller).recover()
    assert Management(controller).reconcile() == "stopped"
    expect(WAN, ECHO_PORT, "blocked")
    plan = submit("mode.prepare", target="DIRECT", session_context=context)
    direct = submit(
        "mode.set", plan_id=plan["result"]["plan_id"], confirm="DIRECT", session_context=context
    )
    assert direct["result"]["client_route_action"] == "RESTORE_UPSTREAM", direct
    assert gateway.policy_entries(strict=True) == (False, False)
    run(BIN_IP, "-n", NS_CLIENT, "route", "replace", "default", "via", UPSTREAM)
    expect(WAN, ECHO_PORT, CLIENT)
    print(
        "Stage 6 journal-driven GATEWAY enrollment, Start, guarded Stop, recovery and DIRECT passed."
    )


def wait_for_switch() -> None:
    # Carrier on the host can return before the simulated switch port forwards.
    for _ in range(100):
        port = json.loads(run(BIN_IP, "-n", NS_LAN, "-j", "-d", "link", "show", "dev", "edge0"))[0]
        if (
            port["operstate"] == "UP"
            and port["linkinfo"]["info_slave_data"]["state"] == "forwarding"
        ):
            return
        time.sleep(0.1)
    raise AssertionError("The fixture switch did not restore its LAN port")


def verify_link_recovery(controller: Controller, management: Management, vpn_egress: str) -> None:
    def link(state: str) -> None:
        run(BIN_IP, "-n", NS_LAN, "link", "set", "edge0", state)

    def verify_clients() -> None:
        expect(WAN, ECHO_PORT, vpn_egress)
        expect(WAN, ECHO_PORT, LAN, NS_OTHER)
        expect(LAN, HOST_PORT, CLIENT)
        for protocol in ("udp", "tcp"):
            expect_dns("panel.example.invalid", protocol, LAN)

    for scheduled in (False, True):
        started = time.monotonic()
        if scheduled:

            def failed_health() -> None:
                link("down")
                assert controller.process is not None
                controller.process.kill()
                controller.process.wait(timeout=5)
                raise GatewayError("Injected link interruption")

            with (
                patch.object(management, "scheduled_restart_due", return_value=True),
                patch.object(controller, "health", failed_health),
            ):
                management.tick({"command": "tick"})
        else:
            link("down")
            management.tick({"command": "tick"})
        assert controller.gateway.closed() and controller.verified_stopped()
        assert management.journal.snapshot()["generation"]
        link("up")
        wait_for_switch()
        expect(WAN, ECHO_PORT, "blocked")
        expect(WAN, ECHO_PORT, LAN, NS_OTHER)
        if scheduled:
            time.sleep(max(0, started + 33 - time.monotonic()))
        fresh = Management(controller)
        assert fresh.tick({"command": "tick"})["runtime"] == "ready", fresh.recovery_view(False)
        incident = fresh.recovery_view(True)
        assert incident["outcome"] == "RECOVERED"
        print(
            f"Link recovery scheduled={scheduled} elapsed={time.monotonic() - started:.1f}s attempts={incident['attempts']} reason={incident['reason']}"
        )
        verify_clients()


def verify_lan(controller: Controller, state: Object) -> None:
    vpn_egress = "198.51.100.11"
    run(BIN_IP, "-n", NS_LAN, "addr", "add", f"{vpn_egress}/32", "dev", "lo")
    run(BIN_IP, "-n", NS_LAN, "addr", "add", f"{WAN_DIRECT}/32", "dev", "lo")
    run(BIN_IP, "route", "add", "default", "via", UPSTREAM, "dev", "lan0")
    run(BIN_IP, "-n", NS_CLIENT, "route", "replace", "default", "via", LAN)
    expect(LAN, HOST_PORT, CLIENT)
    expect(LAN, HOST_PORT, OTHER, NS_OTHER)
    route = run(BIN_IP, "-n", NS_OTHER, "route", "show", "default")
    cert, key = controller.path / "peer.crt", controller.path / "peer.key"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=vpn.example",
            "-addext",
            "subjectAltName=DNS:vpn.example",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
    )
    profile = json.loads(state["subscriptions"]["fixture"]["raw"])
    outbound = profile["outbounds"][0]
    outbound["streamSettings"]["tlsSettings"]["pinnedPeerCertSha256"] = hashlib.sha256(
        ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="utf-8"))
    ).hexdigest()
    profile["outbounds"].append({"tag": "provider-block", "protocol": "blackhole"})
    block_rule = {
        "type": "field",
        "domain": ["domain:telemetry.example.invalid"],
        "outboundTag": "provider-block",
        "ruleTag": "fixture-telemetry-block",
    }
    profile["outbounds"].append({"tag": "provider-direct", "protocol": "freedom"})
    direct_rule = {"type": "field", "ip": [WAN_DIRECT], "outboundTag": "provider-direct"}
    profile["routing"] = {
        "rules": [block_rule, direct_rule],
        "balancers": [{"tag": "auto", "selector": ["vpn"], "strategy": {"type": "random"}}],
    }
    # Give the balancer an observatory without probing its data-plane candidate.
    profile["outbounds"].append(
        {**outbound, "tag": "monitor-fixture", "settings": {**outbound["settings"], "port": 444}}
    )
    profile["observatory"] = {
        "subjectSelector": ["monitor-fixture"],
        "probeURL": "https://probe.example.invalid/generate_204",
    }
    profile["dns"] = {
        "disableCache": True,
        "tag": "dns-module",
        "servers": [
            {
                "address": WAN_DIRECT,
                "port": DNS_FIXTURE_PORT,
                "domains": ["domain:direct.example.invalid"],
                "skipFallback": True,
            },
            {"address": WAN, "port": DNS_FIXTURE_PORT, "timeoutMs": 800},
        ],
    }
    dns_rules = [
        {
            "type": "field",
            "inboundTag": ["dns-module"],
            "ip": [f"{WAN_DIRECT}/32"],
            "outboundTag": "provider-direct",
        },
        {"type": "field", "inboundTag": ["dns-module"], "balancerTag": "auto"},
    ]
    profile["routing"]["rules"].extend(dns_rules)
    identity = outbound["settings"]["id"]
    state["subscriptions"]["fixture"]["raw"] = json.dumps(profile)
    state["connection"]["profile"] = catalog(state, int(time.time()))[0].id
    state["overrides"] = []
    peer = controller.path / "peer.json"
    peer.write_text(
        json.dumps(
            {
                "inbounds": [
                    {
                        "listen": WAN,
                        "port": 443,
                        "protocol": "vless",
                        "settings": {"clients": [{"id": identity}], "decryption": "none"},
                        "streamSettings": {
                            "security": "tls",
                            "tlsSettings": {
                                "certificates": [
                                    {"certificateFile": str(cert), "keyFile": str(key)}
                                ]
                            },
                        },
                    }
                ],
                "outbounds": [
                    {
                        "protocol": "freedom",
                        "sendThrough": vpn_egress,
                        "settings": {
                            "finalRules": [
                                {
                                    "action": "allow",
                                    "network": "tcp,udp",
                                    "ip": [WAN, WAN_DIRECT],
                                    "port": str(ECHO_PORT),
                                },
                                {
                                    "action": "allow",
                                    "network": "udp",
                                    "ip": [WAN],
                                    "port": str(DNS_FIXTURE_PORT),
                                },
                                {"action": "block"},
                            ]
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    sysctl = Path("/proc/sys/net/ipv4/conf/lan0/forwarding")
    with (
        patch.object(local_dns, "DIRECTORY", controller.path),
        listener(WAN_DIRECT, ECHO_PORT, NS_LAN),
        dns_listener(WAN_DIRECT, LAN),
        dns_listener(WAN, vpn_egress),
        subprocess.Popen(
            (BIN_IP, "netns", "exec", NS_LAN, controller.binary, "run", "-config", str(peer))
        ) as server,
    ):
        try:
            management = Management(controller)
            management.initialize()

            def submit(method: str, **params: object) -> Object:
                params["idempotency_key"] = uuid7()
                if method != "runtime.stop":
                    params["expected_revision"] = management.revision()
                job = obj(management.submit(1001, method, params))["operation_id"]
                entry = management.journal.work()
                assert entry is not None and entry["id"] == job
                management.execute(entry)
                receipt = management.journal.operation(job)
                assert receipt["state"] == "SUCCEEDED", receipt
                return receipt

            context = "lan_fixture"
            mode_before = controller.gateway.mode()
            plan = submit(
                "mode.prepare",
                target="GATEWAY",
                session_context=context,
                lan_gateway={"interface": "lan0", "upstream_ipv4": UPSTREAM},
            )
            generated = controller.approved(validate=True, transparent=True)
            assert generated is not None
            rules = json.loads(generated)["routing"]["rules"]
            assert rules[-4:] == [block_rule, direct_rule, *dns_rules]
            assert json.loads(generated)["outbounds"][0]["tag"] == "vpn"
            assert not gateway.forwarding("lan0")
            assert controller.gateway.mode() == mode_before
            submit(
                "mode.set",
                plan_id=plan["result"]["plan_id"],
                confirm="GATEWAY",
                session_context=context,
            )
            assert not gateway.forwarding("all")
            summary = obj(management.read("network.get", {}))["lan_gateway"]
            assert summary["gateway_ipv4"] == LAN and summary["forwarding"]["value"] == "ENABLED"
            devices = obj(management.read("devices.list", {}))["items"]
            identifier = next(device["device_id"] for device in devices if device["ipv4"] == OTHER)
            assert all(device["requested_policy"] == "ROUTING_RULES" for device in devices)
            expect(WAN, ECHO_PORT, "blocked")
            expect(WAN_DIRECT, ECHO_PORT, "blocked")
            expect(WAN, ECHO_PORT, "blocked", NS_OTHER)
            submit("devices.set_policy", device_id=identifier, policy="DIRECT")
            expect(WAN, ECHO_PORT, LAN, NS_OTHER)
            local_dns.store(local_dns.PANEL, {"panel.example.invalid": LAN})
            submit("dns.replace", records={"printer.example.invalid": LAN})
            submit("runtime.start")
            status = obj(management.read("network.get", {}))["lan_gateway"]["dns_listener"]
            assert status["value"] == {"address": LAN, "port": 53}, status
            for protocol in ("udp", "tcp"):
                for domain, answer in (
                    ("direct.example.invalid", "203.0.113.12"),
                    ("remote.example.invalid", "203.0.113.10"),
                    ("panel.example.invalid", LAN),
                    ("printer.example.invalid", LAN),
                ):
                    expect_dns(domain, protocol, answer)
            submit("dns.replace", records={"printer.example.invalid": UPSTREAM})
            expect_dns("printer.example.invalid", "tcp", UPSTREAM)
            submit("dns.replace", records={})
            expect_dns("printer.example.invalid", "udp", "203.0.113.10")
            verify_link_recovery(controller, management, vpn_egress)
            inherited = next(
                device
                for device in obj(management.read("devices.list", {}))["items"]
                if device["ipv4"] == CLIENT
            )
            assert inherited["effective_policy"]["value"] == "ROUTING_RULES"
            expect(WAN, ECHO_PORT, vpn_egress)
            expect(WAN_DIRECT, ECHO_PORT, LAN)
            rule = {
                "name": "Fixture PROXY",
                "kind": "ip",
                "value": WAN_DIRECT,
                "action": "PROXY",
                "enabled": True,
            }
            added = submit("routing.update", change={"action": "ADD", "rule": rule})
            expect(WAN_DIRECT, ECHO_PORT, vpn_egress)
            local_rule = added["result"]["rule_ids"][0]
            submit("routing.update", change={"action": "REMOVE", "rule_id": local_rule})
            expect(WAN_DIRECT, ECHO_PORT, LAN)
            expect(WAN, ECHO_PORT, vpn_egress)
            expect(WAN, ECHO_PORT, LAN, NS_OTHER)
            try:
                management.submit(
                    1001,
                    "devices.set_policy",
                    {
                        "device_id": identifier,
                        "policy": "VPN_ONLY",
                        "idempotency_key": uuid7(),
                        "expected_revision": management.revision(),
                    },
                )
            except APIError as error:
                assert error.error == {
                    "code": "CAPABILITY_UNAVAILABLE",
                    "details": {
                        "capability_id": "devices.policy.vpn_only",
                        "reason_code": "NATIVE_GAP",
                    },
                }
            else:
                raise AssertionError("Expected strict VPN_ONLY to be unavailable")
            submit("devices.set_policy", device_id=identifier, policy="ROUTING_RULES")
            expect(WAN, ECHO_PORT, vpn_egress, NS_OTHER)
            paused = submit("runtime.pause", confirm=True)
            assert paused["result"]["vpn_paused"] is True
            for namespace in (NS_CLIENT, NS_OTHER):
                expect(WAN, ECHO_PORT, LAN, namespace)
            for protocol in ("udp", "tcp"):
                for namespace in (NS_CLIENT, NS_OTHER):
                    expect_dns("panel.example.invalid", protocol, LAN, ns=namespace)
            resumed = submit("runtime.resume", confirm=True)
            assert resumed["result"]["vpn_paused"] is False
            for namespace in (NS_CLIENT, NS_OTHER):
                expect(WAN, ECHO_PORT, vpn_egress, namespace)
            submit("runtime.pause", confirm=True)
            assert controller.process is not None
            controller.process.kill()
            controller.process.wait(timeout=5)
            for namespace in (NS_CLIENT, NS_OTHER):
                expect(WAN, ECHO_PORT, "blocked", namespace)
            submit("runtime.stop")
            assert not controller.vpn_paused()
            submit("runtime.start")
            print(
                "Two LAN clients recovered VPN after explicit pause; proxy loss during pause did not release the guard."
            )
            submit("devices.set_policy", device_id=identifier, policy="DIRECT")
            expect(WAN, ECHO_PORT, LAN, NS_OTHER)
            other_mac = next(
                device["mac"] for device in devices if device["device_id"] == identifier
            )
            ambiguous = "192.0.2.5"
            run(
                BIN_IP,
                "neigh",
                "replace",
                ambiguous,
                "lladdr",
                other_mac,
                "dev",
                "lan0",
                "nud",
                "permanent",
            )
            try:
                waiting = next(
                    device
                    for device in obj(management.read("devices.list", {}))["items"]
                    if device["device_id"] == identifier
                )
                assert waiting["requested_policy"] == "DIRECT"
                # A second address cannot inherit or invalidate the selected pair.
                assert waiting["direct_ipv4"] == OTHER
                assert set(waiting["observed_ipv4"]) == {OTHER, ambiguous}
                assert waiting["effective_policy"]["value"] == "DIRECT"
                run(BIN_IP, "neigh", "del", OTHER, "dev", "lan0")
                waiting = next(
                    device
                    for device in obj(management.read("devices.list", {}))["items"]
                    if device["device_id"] == identifier
                )
                assert waiting["effective_policy"]["value"] != "DIRECT"
                assert waiting["effective_policy_reason_code"] == "DEVICE_BINDING_UNVERIFIED"
            finally:
                run(BIN_IP, "neigh", "del", ambiguous, "dev", "lan0")
            assert run(BIN_IP, "-n", NS_OTHER, "route", "show", "default") == route
            v6_forwarding = Path("/proc/sys/net/ipv6/conf/all/forwarding")
            v6_forwarding.write_text("1\n", encoding="utf-8")
            try:
                expect(WAN6, ECHO_PORT, "blocked")
            finally:
                v6_forwarding.write_text("0\n", encoding="utf-8")
            assert controller.process is not None
            server.terminate()
            server.wait(timeout=5)
            for protocol in ("udp", "tcp"):
                expect_dns("uncached.remote.example.invalid", protocol, "blocked")
                expect_dns("uncached.direct.example.invalid", protocol, "203.0.113.12")
            print("Shared-tag DNS kept DIRECT and VPN paths separate over UDP and TCP.")
            controller.process.kill()
            controller.process.wait(timeout=5)
            expect(WAN, ECHO_PORT, "blocked")
            expect(WAN_DIRECT, ECHO_PORT, "blocked")
            stopped = submit("runtime.stop")
            assert stopped["result"]["protection"]["value"] == "GUARDED"
            assert (
                obj(management.read("network.get", {}))["lan_gateway"]["dns_listener"]["state"]
                == "UNOBSERVED"
            )
            expect(WAN, ECHO_PORT, "blocked")
            expect(WAN_DIRECT, ECHO_PORT, "blocked")
            expect(WAN, ECHO_PORT, LAN, NS_OTHER)
            if fixture := os.environ.get("KVAZAR_DHCPV4_FIXTURE"):
                # The earlier loss check stopped the synthetic VPN peer. Restore it for the
                # automatic-DNS client so the resolver test also covers working VPN egress.
                with subprocess.Popen(
                    (
                        BIN_IP,
                        "netns",
                        "exec",
                        NS_LAN,
                        controller.binary,
                        "run",
                        "-config",
                        str(peer),
                    )
                ) as restored:
                    try:
                        verify_dhcpv4(controller, fixture, state)
                    finally:
                        restored.terminate()
                        restored.wait(timeout=5)
            for ns in (NS_CLIENT, NS_OTHER):
                run(BIN_IP, "-n", ns, "route", "replace", "default", "via", UPSTREAM)
            plan = submit(
                "mode.prepare", target="DIRECT", upstream_restored=True, session_context=context
            )
            submit(
                "mode.set",
                plan_id=plan["result"]["plan_id"],
                confirm="DIRECT",
                session_context=context,
            )
            assert not gateway.forwarding("lan0") and gateway.policy_entries(strict=True) == (
                False,
                False,
            )
            plan = submit("mode.prepare", target="TEST", session_context=context)
            submit(
                "mode.set",
                plan_id=plan["result"]["plan_id"],
                confirm="TEST",
                session_context=context,
            )
        finally:
            server.terminate()
            server.wait(timeout=5)
            sysctl.write_text("0\n", encoding="utf-8")
            controller.stop()
            controller.gateway.clear(direct=True)
    print(
        "LAN TCP/UDP provider DIRECT, local PROXY, VPN fallback, device policies and guarded Stop passed."
    )


def dhcp_client(interface: str, hostname: str = "") -> None:
    mac = json.loads(run(BIN_IP, "-j", "link", "show", "dev", interface))[0]["address"]
    name = hostname.encode("ascii")
    name_option = bytes([12, len(name)]) + name if name else b""
    transaction = int.from_bytes(os.urandom(4), "big")
    with socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0800)) as packet:
        packet.bind((interface, 0x0800))
        packet.settimeout(8)

        def exchange(request: bytes, reply_type: int) -> tuple[bytes, dict[int, bytes]]:
            packet.send(
                dhcpv4.client_frame(
                    bytes.fromhex(mac.replace(":", "")), transaction, request + name_option
                )
            )
            while True:
                frame = packet.recv(2048)
                if not dhcpv4.server_reply(frame):
                    continue
                offset = 14 + (frame[14] & 15) * 4 + 8
                data = frame[offset:]
                if struct.unpack_from("!I", data, 4)[0] != transaction:
                    continue
                options = {}
                cursor = 240
                while cursor < len(data):
                    kind = data[cursor]
                    cursor += 1
                    if kind == 255:
                        break
                    if kind:
                        size = data[cursor]
                        cursor += 1
                        options[kind] = data[cursor : cursor + size]
                        cursor += size
                if options.get(53) == bytes([reply_type]):
                    return data[16:20], options

        address, offered = exchange(dhcpv4.DISCOVER, 2)
        leased, confirmed = exchange(
            b"\x35\x01\x03\x32\x04" + address + b"\x36\x04" + offered[54], 5
        )
        assert leased == address
        print(
            json.dumps(
                {
                    "address": socket.inet_ntoa(address),
                    "router": socket.inet_ntoa(confirmed[3]),
                    "dns": socket.inet_ntoa(confirmed[6]),
                    "lease": struct.unpack("!I", confirmed[51])[0],
                }
            )
        )


def verify_rc1_migration(controller: Controller, state: dhcpv4.DHCP) -> None:
    """Supply real LAN health to a separate process running the frozen RC1 code."""
    initial = update_runtime.gateway_health(controller)
    leases = state.active_leases(state.enrollment())[0]
    samples = 0
    with subprocess.Popen(
        (sys.executable, "-IB", str(Path(__file__).with_name("rc1_upgrade.py")), "--stage5"),
        env={**os.environ, "KVAZAR_DISPOSABLE_VM": "yes"},
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as migration:
        assert migration.stdout and migration.stdin
        try:
            for line in migration.stdout:
                if line.strip() != "GATEWAY_HEALTH":
                    continue
                mode, xray, dhcp = update_runtime.gateway_health(controller)
                assert (mode, xray, dhcp) == initial
                assert state.active_leases(state.enrollment())[0] == leases
                expect(WAN, ECHO_PORT, "198.51.100.11")
                expect(WAN_DIRECT, ECHO_PORT, LAN)
                for protocol in ("udp", "tcp"):
                    expect_dns("panel.example.invalid", protocol, LAN)
                print(mode, xray.decode(), dhcp.decode(), file=migration.stdin, flush=True)
                samples += 1
            assert migration.wait(timeout=10) == 0 and samples >= 8
        finally:
            if migration.poll() is None:
                migration.kill()
    assert update_runtime.gateway_health(controller) == initial
    print(f"RC1 stable migration passed {samples} live LAN checks with unchanged Xray/DHCP PIDs.")


def verify_live_app_switch(controller: Controller, state: dhcpv4.DHCP) -> None:
    # Keep real Xray and dnsmasq running. Substitute only the systemd/Compose management operations.
    root = controller.path / "update-fixture"
    root.mkdir()
    paths = native.Paths(runtime=root / "runtime", config=root / "config")
    paths.runtime.mkdir()
    paths.config.mkdir()
    manager = managed_update.Update(paths)
    manager.runtime = controller
    manager.web = storage.Store(root / "web")
    for store in (manager.app, manager.web):
        store.prepare()

    def stage(revision: str) -> managed_update.Release:
        def write(path: Path) -> None:
            (path / "fixture").write_text(revision, encoding="utf-8")

        app = manager.app.stage(write)
        panel = manager.web.stage(write)
        return managed_update.Release(revision * 40, app.name, panel.name)

    baseline = managed_update.Selection(stage("a"))
    target = stage("b")
    manager.app.select(manager.app.releases / baseline.current.app, None)
    manager.web.select(manager.web.releases / baseline.current.web, None)
    managed_update.save(manager.state, asdict(baseline))
    leases_before = state.active_leases(state.enrollment())[0]
    original = next(row for row in leases_before if row["ipv4"] == OTHER)
    selected_client = "02:00:00:00:00:44"
    assert all(row["mac"] != selected_client for row in leases_before)
    before = update_runtime.gateway_health(controller)
    assert before[0] == "GATEWAY" and all(pid != b"0" for pid in before[1:])
    probes: list[str] = []

    def management_web(action: str, _unit: str) -> None:
        expect(WAN_DIRECT, ECHO_PORT, LAN)
        probes.append(action)

    with (
        patch.object(managed_update, "locked", contextlib.nullcontext),
        patch.object(managed_update, "lock", side_effect=lambda _path: contextlib.nullcontext()),
        patch.object(manager, "check_release"),
        patch.object(update_runtime, "units_ready"),
        patch.object(update_runtime, "managed_links"),
        patch.object(update_runtime, "stopped_provisioning"),
        patch.object(update_runtime, "candidate_runtime"),
        patch.object(update_runtime, "panel_health", return_value="READY"),
        patch.object(web, "systemctl", side_effect=management_web),
        patch.object(installer_api, "systemctl") as api_calls,
    ):
        manager.switch(baseline, target, root / "synthetic-ca", action="updated")
        assert managed_update.Selection.read(manager.state).current == target
        assert probes == ["stop", "start"] and api_calls.call_count == 3
        assert update_runtime.gateway_health(controller) == before
        manager.switch(
            managed_update.Selection(target, baseline.current),
            baseline.current,
            root / "synthetic-ca",
            action="rolled_back",
        )
        assert managed_update.Selection.read(manager.state).current == baseline.current
        assert probes == ["stop", "start", "stop", "start"] and api_calls.call_count == 6
    assert update_runtime.gateway_health(controller) == before
    assert original in state.active_leases(state.enrollment())[0]
    run(BIN_IP, "-n", NS_CLIENT, "link", "set", "client0", "address", selected_client)
    try:
        result = json.loads(run(*scoped("dhcp-client", "client0", ns=NS_CLIENT)))
        assert result["router"] == result["dns"] == LAN and result["lease"] == 600, result
        assert "192.0.2.120" <= result["address"] <= "192.0.2.125", result
    finally:
        run(BIN_IP, "-n", NS_CLIENT, "link", "set", "client0", "address", CLIENT_MAC)
    print(
        "Live update and rollback with fixture management preserved Xray/DHCP and an existing lease; a fresh lease advertised Kvazar for Options 3 and 6."
    )


def verify_inventory_upgrade(controller: Controller, gateway_state: Object, origin: Path) -> None:
    # Use the exact operator-reported commits from the isolated local Git mirror.
    old_revision = "cd4a3d48581d669e9c943700e3445c1c749bde8f063d9c491c92ed183bc62e80"
    new_revision = "f5b66f3815cc9ead9536a5111cd280288e301697a882ab32c3be27147e9593d3"
    repository = Path(__file__).resolve().parents[2]
    root = controller.path / "inventory-upgrade"
    root.mkdir()
    paths = native.Paths(runtime=root / "runtime", config=root / "config")
    paths.runtime.mkdir()
    paths.config.mkdir()
    baseline_source = root / "baseline"
    baseline_source.mkdir()
    update_source.archive(origin, old_revision, baseline_source)
    panel_root = root / "web"
    panel_root.mkdir()
    cli_path = root / "kvazar-gateway"
    baseline_cli = baseline_source / "scripts/kvazar-gateway.sh"
    cli_path.write_bytes(baseline_cli.read_bytes())
    cli_path.chmod(0o755)
    synthetic = root / "synthetic-agent.json"
    save_state(synthetic, gateway_state)

    def install_baseline(directory: Path) -> None:
        run(
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
import sys
from pathlib import Path
src, destination, runtime, config = map(Path, sys.argv[1:])
sys.path.insert(0, str(src))
from scripts.kvazar_install import managed_update, native
# The namespace fixture does not install systemd units or the absolute runtime paths.
native.host.verify_units = lambda *args, **kwargs: None
native.prepare_app(destination, native.app_inputs(src))
managed_update.install_controller(src, native.Paths(runtime=runtime, config=config))
""",
            str(baseline_source),
            str(directory),
            str(paths.runtime),
            str(paths.config),
        )

    def staged_worker(
        python: str, *args: str, user: str, timeout: int, payload: bytes
    ) -> subprocess.CompletedProcess[bytes]:
        assert args == ("-I", "-B", "-m", "kvazar_agent", "_worker") and user == "kvazar-agent"
        return subprocess.run(
            (
                python,
                "-I",
                "-B",
                "-c",
                """
import importlib.util, json, sys, time
from pathlib import Path
from kvazar_agent import config, operations
from kvazar_agent.model import load_state
state_path = Path(sys.argv[1])
config.public_unicast = lambda address: str(address) in {'198.51.100.10', '198.51.100.12'}
if importlib.util.find_spec('kvazar_agent.local_dns'):
    from kvazar_agent import local_dns
    local_dns.DIRECTORY = state_path.parent
request = json.load(sys.stdin)
effective = operations.effective_configuration(load_state(state_path), int(time.time()),
    transparent=request['transparent'], lan_dns=request.get('lan_dns'))
print(json.dumps({'result': {'config': effective}}))
""",
                str(synthetic),
            ),
            input=payload,
            capture_output=True,
            timeout=timeout,
            check=False,
        )

    resolve = update_source.resolve
    transport = "https://source.example.invalid/kvazar.git"

    def resolve_fixture(
        repo: Path, source: str, channel: str, ref: str | None, *, ssh_config: Path | None
    ) -> str:
        assert source == transport and ssh_config is None
        return resolve(repo, str(origin), channel, ref)

    before = update_runtime.gateway_health(controller)
    probes: list[str] = []

    def management_web(action: str, unit: str) -> None:
        assert unit == web.UNIT
        assert update_runtime.gateway_health(controller) == before
        expect(WAN_DIRECT, ECHO_PORT, LAN)
        probes.append(action)

    with (
        patch.object(managed_update, "Paths", return_value=paths),
        patch.object(managed_update, "safe_roots"),
        patch.object(managed_update, "CLI", cli_path),
        patch.object(managed_update, "UPDATE_LOCK", root / "update.lock"),
        patch.object(web, "WEB_ROOT", panel_root),
        patch.object(web, "WEB_LOCK", root / "web.lock"),
        patch.object(installer_host, "verify_units"),
        patch.object(update_source, "resolve", side_effect=resolve_fixture),
        patch.object(update_runtime, "units_ready"),
        patch.object(update_runtime, "managed_links"),
        patch.object(update_runtime, "check_images"),
        patch.object(update_runtime, "invoke", side_effect=staged_worker),
        patch.object(update_runtime, "panel_health", return_value="READY"),
        patch.object(web, "systemctl", side_effect=management_web),
        patch.object(installer_api, "systemctl"),
    ):
        manager = managed_update.Update(paths)
        manager.runtime = controller
        manager.app.prepare()
        manager.web.prepare()
        old = manager.app.publish(install_baseline)
        panel = manager.web.publish(lambda _: None)
        original = managed_update.Release(old_revision, old.name, panel.name)
        managed_update.save(manager.state, asdict(managed_update.Selection(original)))
        ca = root / "fixture-ca"
        ca.touch()
        managed_update.save(
            manager.settings,
            {
                "source": transport,
                "channel": "main",
                "ca": str(ca),
                "formats": update_source.formats(baseline_source),
            },
        )
        run(
            str(old / "venv/bin/python"),
            "-I",
            "-B",
            "-c",
            "from pathlib import Path; import sys; from scripts.kvazar_install.native import read_app; read_app(Path(sys.argv[1]))",
            str(old),
        )
        assert before[0] == "GATEWAY" and all(pid != b"0" for pid in before[1:])
        managed_update.refresh_controller(repository)
        copied = paths.runtime / "update-controller"
        run(
            sys.executable,
            "-I",
            "-B",
            "-c",
            "from pathlib import Path; import sys; sys.path.insert(0, sys.argv[1]); from scripts.kvazar_install.native import read_app; read_app(Path(sys.argv[2]))",
            str(copied),
            str(old),
        )

        stripped = root / "stripped-candidate"
        stripped.mkdir()
        update_source.archive(origin, new_revision, stripped)
        (stripped / "agent/kvazar_agent/local_dns.py").unlink()
        try:
            update_runtime.stage_native(paths, old, stripped)
        except FileNotFoundError as error:
            assert error.filename and error.filename.endswith("/local_dns.py")
        else:
            raise AssertionError("Staging accepted a candidate missing local_dns.py")

        with patch.object(
            update_runtime,
            "stage_web",
            side_effect=lambda *args, **kwargs: manager.web.stage(lambda _: None),
        ):
            artifact = old / "artifacts.toml"
            saved = artifact.read_bytes()
            artifact.write_bytes(saved + b"\n# Synthetic digest failure\n")
            try:
                manager.run("update", None)
            except InstallError as error:
                assert "Managed artifact integrity failed: artifacts.toml" in str(error)
            else:
                raise AssertionError("Update accepted a changed installed digest")
            finally:
                artifact.write_bytes(saved)
            assert not probes and manager.app.selected() == (old, None)

            manager.run("update", None)
            updated = managed_update.Selection.read(manager.state)
            assert updated.current.revision == new_revision and updated.previous == original
            native.read_app(manager.app.releases / updated.current.app, require_current=True)
            assert update_runtime.gateway_health(controller) == before
            manager.run("rollback", None)
            assert managed_update.Selection.read(manager.state) == managed_update.Selection(
                original, updated.current
            )
            assert manager.app.selected()[0] == old
            assert update_runtime.gateway_health(controller) == before
            assert probes == ["stop", "start", "stop", "start"]
    print(
        "cd4a3d4 VENV and controller refreshed, f5b66f3 selected and cd4a3d4 restored with the same Xray/DHCP PIDs."
    )


def verify_dhcpv4(controller: Controller, fixture: str, gateway_state: Object) -> None:
    server_conf = controller.path / "router-dhcp.conf"
    server_conf.write_text(
        "port=0\nuser=root\ninterface=switch0\nbind-interfaces\nlog-facility=-\n"
        "dhcp-range=192.0.2.100,192.0.2.110,255.255.255.0,600s\n"
        f"dhcp-leasefile={controller.path / 'router.leases'}\n",
        encoding="utf-8",
    )
    with subprocess.Popen(
        (
            BIN_IP,
            "netns",
            "exec",
            NS_LAN,
            fixture,
            "--keep-in-foreground",
            f"--conf-file={server_conf}",
        )
    ) as router:
        try:
            for _ in range(20):
                assert router.poll() is None
                if run(BIN_IP, "netns", "exec", NS_LAN, "/usr/bin/ss", "-H", "-lun", "sport = :67"):
                    break
                time.sleep(0.1)
            else:
                raise AssertionError("Competing DHCP server did not bind")
            try:
                dhcpv4.check_conflicts("lan0")
            except GatewayError as error:
                assert "another server" in str(error), error
            else:
                raise AssertionError("A real competing DHCP server was not detected")
        finally:
            router.terminate()
            router.wait(timeout=5)

    state = dhcpv4.DHCP(controller)
    settings = dhcpv4.Settings(
        "lan0", "192.0.2.120", "192.0.2.125", [WAN], 600, {"02:00:00:00:00:04": OTHER}
    )
    process: subprocess.Popen[bytes] | None = None
    original = controller.control
    observe_original = controller.observe_unit

    def control(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        nonlocal process
        if args[-1] != runtime.DHCPV4:
            return original(*args, check=check)
        if args[0] in ("enable", "start"):
            state.check()
            process = subprocess.Popen(
                (fixture, "--keep-in-foreground", f"--conf-file={state.config}")
            )
        if args[0] == "stop" and process is not None:
            process.terminate()
            process.wait(5)
            process = None
        if args[0] == "is-active":
            return subprocess.CompletedProcess(
                args, 0 if process and process.poll() is None else 3, b""
            )
        if args[0] == "show" and process:
            return subprocess.CompletedProcess(args, 0, str(process.pid).encode())
        return subprocess.CompletedProcess(args, 0, b"")

    def observe(name: str, *args: str) -> bytes:
        if name != runtime.DHCPV4:
            return observe_original(name, *args)
        pid = process.pid if process is not None and process.poll() is None else 0
        group = (
            Path(f"/proc/{pid}/cgroup").read_bytes().split(b"0::", 1)[1].splitlines()[0]
            if pid
            else b""
        )
        properties = {
            "ActiveState": b"active" if pid else b"inactive",
            "MainPID": str(pid).encode(),
            "ControlGroup": group,
            "UnitFileState": b"enabled" if state.intent.exists() else b"disabled",
            "ExecMainStatus": b"0",
        }
        return b"\n".join(
            key.encode() + b"=" + properties[key]
            for arg in args
            if (key := arg.removeprefix("--property="))
        )

    with (
        patch.object(dhcpv4, "DNSMASQ", fixture),
        patch.object(controller, "control", control),
        patch.object(controller, "observe_unit", observe),
        patch.object(controller, "loaded_unit_owned", return_value=True),
        patch.object(controller, "register_optional_unit"),
    ):
        management = Management(controller)
        context = "dhcpv4_fixture"

        def network_operation(
            method: str, *, reason_code: str | None = None, **params: object
        ) -> Object:
            if method.startswith("network."):
                params["session_context"] = context
            if method != "runtime.stop":
                params["expected_revision"] = management.revision()
            identifier = obj(
                management.submit(
                    1001,
                    method,
                    {
                        **params,
                        "idempotency_key": uuid7(),
                    },
                )
            )["operation_id"]
            entry = management.journal.work()
            assert entry is not None and entry["id"] == identifier
            management.execute(entry)
            result = management.journal.operation(identifier)
            if reason_code:
                assert result["state"] == "FAILED", result
                assert result["error"]["details"]["reason_code"] == reason_code, result
                return {}
            assert result["state"] == "SUCCEEDED", result
            return obj(result["result"])

        def change(action: str, **params: object) -> Object:
            plan = network_operation(
                "network.prepare", change={"kind": "DHCPV4", "action": action, **params}
            )
            return network_operation("network.apply", plan_id=plan["plan_id"], confirm=True)

        try:
            assert obj(management.read("dhcpv4.get", {}))["enabled"] is False
            saved = change("CONFIGURE", settings=asdict(settings))
            assert saved["active"] is False and saved["configuration"] == asdict(settings)
            enabled = change("ENABLE", router_dhcp_disabled=True)
            assert enabled["enabled"] and enabled["active"]
            result = json.loads(
                run(*scoped("dhcp-client", "other0", "fixture-tablet", ns=NS_OTHER))
            )
            assert result == {"address": OTHER, "router": LAN, "dns": WAN, "lease": 600}, result
            dynamic = json.loads(run(*scoped("dhcp-client", "client0", ns=NS_CLIENT)))
            assert "192.0.2.120" <= dynamic["address"] <= "192.0.2.125", dynamic
            for _ in range(20):
                leases = obj(management.read("dhcpv4.get", {}))["leases"]
                if {lease["ipv4"] for lease in (leases["value"] or [])} == {
                    OTHER,
                    dynamic["address"],
                }:
                    break
                time.sleep(0.1)
            else:
                raise AssertionError((leases, oct(state.leases.stat().st_mode)))
            leased = {lease["ipv4"]: lease for lease in leases["value"]}
            assert leased[OTHER]["hostname"] == "fixture-tablet"
            assert "hostname" not in leased[dynamic["address"]]
            devices = {
                item["mac"]: item for item in obj(management.read("devices.list", {}))["items"]
            }
            assert devices[leased[OTHER]["mac"]]["hostname"] == "fixture-tablet"
            assert "hostname" not in devices[leased[dynamic["address"]]["mac"]]
            expect(WAN, ECHO_PORT, "blocked")
            expect(WAN, ECHO_PORT, LAN, NS_OTHER)
            try:
                controller.gateway.clear(direct=True)
            except GatewayError as error:
                assert "Disable Kvazar DHCPv4" in str(error), error
            else:
                raise AssertionError("DHCPv4 did not block guard removal")
            disabled = change("DISABLE")
            assert not disabled["enabled"] and not disabled["active"]
            assert disabled["configuration"] == asdict(settings)

            local = {**asdict(settings), "dns": [LAN]}
            assert change("CONFIGURE", settings=local)["configuration"] == local
            network_operation(
                "network.prepare",
                change={"kind": "DHCPV4", "action": "ENABLE", "router_dhcp_disabled": True},
                reason_code="DHCPV4_LAN_DNS_UNAVAILABLE",
            )
            assert not state.intent.exists() and not state.active()
            source_mirror = os.environ.get("KVAZAR_UPDATE_INVENTORY_MIRROR")
            if source_mirror:
                # The installed pre-local-DNS generation never had this optional record.
                local_dns.store(local_dns.PANEL, {})
            network_operation("runtime.start")
            try:
                enabled = change("ENABLE", router_dhcp_disabled=True)
                assert enabled["active"] and enabled["configuration"]["dns"] == [LAN]
                result = json.loads(run(*scoped("dhcp-client", "other0", ns=NS_OTHER)))
                assert result == {"address": OTHER, "router": LAN, "dns": LAN, "lease": 600}
                for protocol in ("udp", "tcp"):
                    if not source_mirror:
                        expect_dns("panel.example.invalid", protocol, LAN, result["dns"], NS_OTHER)
                    expect_dns(
                        "direct.example.invalid", protocol, "203.0.113.12", result["dns"], NS_OTHER
                    )
                    expect_dns(
                        "remote.example.invalid", protocol, "203.0.113.10", result["dns"], NS_OTHER
                    )
                dhcp_pid = update_runtime.gateway_health(controller)[2]
                leases = state.active_leases(state.enrollment())[0]
                run(BIN_IP, "-n", NS_LAN, "link", "set", "edge0", "down")
                management.tick({"command": "tick"})
                assert controller.gateway.closed()
                run(BIN_IP, "-n", NS_LAN, "link", "set", "edge0", "up")
                assert Management(controller).tick({"command": "tick"})["runtime"] == "ready"
                assert update_runtime.gateway_health(controller)[2] == dhcp_pid
                assert state.active_leases(state.enrollment())[0] == leases
                wait_for_switch()
                expect_dns("panel.example.invalid", "udp", LAN, result["dns"], NS_OTHER)
                renewed = json.loads(run(*scoped("dhcp-client", "other0", ns=NS_OTHER)))
                assert renewed == result
                fresh_lease = json.loads(run(*scoped("dhcp-client", "client0", ns=NS_CLIENT)))
                assert fresh_lease["dns"] == LAN and fresh_lease["router"] == LAN
                leases = state.active_leases(state.enrollment())[0]
                network_operation("runtime.pause", confirm=True)
                expect_dns("panel.example.invalid", "udp", LAN, result["dns"], NS_OTHER)
                assert update_runtime.gateway_health(controller)[2] == dhcp_pid
                assert state.active_leases(state.enrollment())[0] == leases
                network_operation("runtime.resume", confirm=True)
                assert update_runtime.gateway_health(controller)[2] == dhcp_pid
                if source_mirror:
                    verify_inventory_upgrade(controller, gateway_state, Path(source_mirror))
                if os.environ.get("KVAZAR_RC1_UPGRADE") == "yes":
                    verify_rc1_migration(controller, state)
                verify_live_app_switch(controller, state)
                # A dead DHCP process must recover independently of a healthy Xray.
                before = update_runtime.gateway_health(controller)
                control("stop", runtime.DHCPV4)
                assert not state.active() and state.intent.is_file()
                recovered = Management(controller)
                assert recovered.tick({"command": "tick"})["runtime"] == "ready"
                after = update_runtime.gateway_health(controller)
                assert after[:2] == before[:2] and after[2] not in {b"0", before[2]}
                assert recovered.incident("DHCP").data["outcome"] == "RECOVERED"
                assert json.loads(run(*scoped("dhcp-client", "other0", ns=NS_OTHER))) == result
                change("DISABLE")
            finally:
                network_operation("runtime.stop")
        finally:
            if state.active() or state.intent.exists():
                state.disable()
    print("DHCPv4 conflict detection, lease pool, reservation, Options 3/6 and shutdown passed.")


def require_isolated() -> None:
    if not __debug__:
        raise SystemExit("Run this scenario without Python optimization")
    if os.geteuid() != 0 or os.environ.get("KVAZAR_STAGE5_DISPOSABLE") != "yes":
        raise SystemExit("Run as root with explicit opt-in via KVAZAR_STAGE5_DISPOSABLE=yes")
    for kind, label in (("net", "network namespace"), ("mnt", "mount namespace")):
        if os.readlink(f"/proc/self/ns/{kind}") == os.readlink(f"/proc/1/ns/{kind}"):
            raise SystemExit(f"A private {label} is required")


def verify(binary: Path, *, lan_only: bool = False) -> None:
    require_isolated()
    if [row["ifname"] for row in json.loads(run(BIN_IP, "-j", "link"))] != ["lo"]:
        raise SystemExit("Run in an empty network namespace with only loopback")
    if b"Xray 26.11.9 " not in run(str(binary), "version"):
        raise SystemExit("A verified Xray 26.11.9 binary is required")
    run("mount", "--make-rprivate", "/")
    topology()
    state = candidate()

    def worker(request: Object) -> object:
        op = request["command"]
        if op == "management-rules":
            save_state(path / "agent.json", state)
        if op in {"management-rules", "management-commit-id", "commit", "discard"} or (
            op == "plan" and request.get("staged")
        ):
            result = operations.run_worker(request, path / "agent.json")
            if op == "commit":
                state.update(load_state(path / "agent.json"))
            return result
        if op == "tick":
            return {"prepared": False, "result": {"refreshed": None}}
        if op in {"prepared", "expire"}:
            return {"prepared": False, "result": {}}
        if op in {"start", "stop"}:
            state["running"] = op == "start"
        if op == "management-snapshot":
            return {
                "material": digest([state["connection"], state["overrides"]]),
                "running": state["running"],
            }
        if op == "plan":
            if not (state["running"] or request["validate"]):
                return {"running": False}
            return {
                "running": True,
                "config": operations.effective_configuration(
                    state,
                    int(time.time()),
                    transparent=request["transparent"],
                    lan_dns=request.get("lan_dns"),
                    paused=request.get("paused", False),
                ),
            }
        return {"running_requested": state["running"]}

    with (
        tempfile.TemporaryDirectory(prefix="kvazar-stage5-", dir="/var/tmp") as directory,
        listener(WAN, ECHO_PORT, NS_LAN),
        listener(WAN6, ECHO_PORT, NS_LAN),
        listener(WAN, 53, NS_LAN),
        listener(LAN, HOST_PORT),
        patch.object(runtime, "worker", worker),
        patch.object(cli, "worker", worker),
        patch("agent.kvazar_agent.management.worker", worker),
        patch.object(
            runtime,
            "command",
            lambda *args: gateway.command(
                "/usr/bin/setpriv",
                "--bounding-set=-all,+setuid,+setgid,+chown,+dac_override,+net_admin",
                *args,
            ),
        ),
        patch.object(config, "public_unicast", lambda value: str(value) in {WAN, WAN_DIRECT}),
        patch.object(grp, "getgrnam", return_value=grp.getgrgid(65534)),
    ):
        path = Path(directory)
        path.chmod(0o755)
        xray = Path(shutil.copyfile(binary, path / "xray"))
        xray.chmod(0o755)
        controller = Controller(path, str(xray))
        if lan_only:
            verify_lan(controller, state)
            return
        verify_api_first(controller)
        before_routes = run(BIN_IP, "-N", "-j", "-4", "route", "show", "table", "all")
        before_rules = run(BIN_IP, "-N", "-j", "-4", "rule", "show")
        run(gateway.NFT, "add", "table", "inet", "unrelated_fixture")
        before_nft = run(gateway.NFT, "-j", "-a", "list", "ruleset")
        try:
            run(
                gateway.NFT,
                "add",
                "chain",
                "inet",
                "unrelated_fixture",
                "conflict",
                "{ type filter hook prerouting priority -150; }",
            )
            enrollment_conflict(controller, "Conflicting host nftables")
            run(gateway.NFT, "delete", "chain", "inet", "unrelated_fixture", "conflict")
            run(BIN_IP, "-4", "rule", "add", "pref", gateway.RULE_PRIORITY, "table", "main")
            enrollment_conflict(controller, "Conflicting IPv4 policy routing rules")
            run(BIN_IP, "-4", "rule", "del", "pref", gateway.RULE_PRIORITY, "table", "main")
            run(
                BIN_IP,
                "-4",
                "route",
                "add",
                "198.51.100.11/32",
                "dev",
                "lo",
                "table",
                gateway.ROUTE_TABLE,
            )
            enrollment_conflict(controller, "Conflicting IPv4 GATEWAY route table")
            run(
                BIN_IP,
                "-4",
                "route",
                "del",
                "198.51.100.11/32",
                "dev",
                "lo",
                "table",
                gateway.ROUTE_TABLE,
            )
            with listener("127.0.0.1", gateway.PORT):
                enrollment_conflict(controller, "Conflicting transparent listener port")
            assert gateway.policy_entries(strict=True) == (False, False)

            controller.enable_gateway("lan0", CLIENT, CLIENT_MAC)
            assert controller.gateway.mode() == "GATEWAY"
            expect(WAN, ECHO_PORT, "blocked")

            health = controller.health

            def revoke_at_readiness() -> None:
                health()
                state["subscriptions"]["fixture"]["enabled"] = False

            with patch.object(controller, "health", revoke_at_readiness):
                try:
                    cli.dispatch(controller, {"command": "start"})
                except GatewayError as error:
                    assert "listeners were stopped" in str(error)
                else:
                    raise AssertionError("Expected the revoked profile to fail activation")
            assert controller.gateway.protection(controller.active_service()) == "guarded"
            expect(WAN, ECHO_PORT, "blocked")
            state["subscriptions"]["fixture"]["enabled"] = True

            assert cli.dispatch(controller, {"command": "start"}) == {"runtime": "ready"}
            assert controller.gateway.protection(True) == "intercepting"
            expect(WAN, ECHO_PORT, LAN)
            expect(WAN, 53, LAN)
            expect(LAN, HOST_PORT, CLIENT)
            expect(WAN, ECHO_PORT, LAN, ns="")  # control-plane traffic never enters capture
            forwarding(True)
            gateway.policy_rule("del")
            expect(WAN, ECHO_PORT, OTHER, ns=NS_OTHER)
            expect(WAN, ECHO_PORT, "blocked")
            forwarding(False)
            assert cli.dispatch(controller, {"command": "start"}) == {"runtime": "ready"}
            expect(WAN, ECHO_PORT, LAN)
            assert controller.process is not None
            controller.process.kill()
            controller.process.wait(timeout=5)

            forwarding(True)
            Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("1\n", encoding="utf-8")
            expect(WAN, ECHO_PORT, OTHER, ns=NS_OTHER)
            expect(WAN6, ECHO_PORT, "2001:db8:10::4", ns=NS_OTHER)
            expect(WAN, ECHO_PORT, "blocked")
            expect(WAN6, ECHO_PORT, "blocked")
            expect(WAN, 53, "blocked")
            expect(LAN, HOST_PORT, CLIENT)
            expect(WAN, ECHO_PORT, LAN, ns="")
            Path("/proc/sys/net/ipv6/conf/all/forwarding").write_text("0\n", encoding="utf-8")
            forwarding(False)
            assert cli.dispatch(controller, {"command": "start"}) == {"runtime": "ready"}
            expect(WAN, ECHO_PORT, LAN)
            cli.dispatch(controller, {"command": "stop"})
            expect(WAN, ECHO_PORT, "blocked")

            run(gateway.NFT, "add", "element", "inet", gateway.TABLE, "ready", "{", OTHER, "}")
            conflict = run(gateway.NFT, "-j", "-a", "list", "ruleset")
            try:
                controller.gateway.close()
            except GatewayError as error:
                assert "unexpected entries" in str(error)
            else:
                raise AssertionError("Expected the foreign ready entry to block mutation")
            assert run(gateway.NFT, "-j", "-a", "list", "ruleset") == conflict

            run(gateway.NFT, "add", "table", "inet", gateway.TABLE, "{ flags dormant; }")
            assert controller.gateway.protection(False) == "unverified"
            # Simulate the volatile kernel state disappearing on boot, then run the boot guard.
            run(gateway.NFT, "delete", "table", "inet", gateway.TABLE)
            gateway.policy_rule("del")
            gateway.policy_route("del")
            controller.gateway.boot_guard()
            assert gateway.policy_entries(strict=True) == (False, False)
            expect(WAN, ECHO_PORT, "blocked")

            cli.dispatch(controller, {"command": "gateway", "action": "direct"})
            assert controller.gateway.mode() == "DIRECT"
            assert run(gateway.NFT, "-j", "-a", "list", "ruleset") == before_nft
            assert run(BIN_IP, "-N", "-j", "-4", "route", "show", "table", "all") == before_routes
            assert run(BIN_IP, "-N", "-j", "-4", "rule", "show") == before_rules
            assert Path("/proc/sys/net/ipv4/ip_forward").read_text(encoding="utf-8").strip() == "0"
            run(BIN_IP, "-n", NS_CLIENT, "route", "replace", "default", "via", UPSTREAM)
            expect(WAN, ECHO_PORT, CLIENT)
            controller.enable_gateway("lan0", CLIENT, CLIENT_MAC)
            with patch.object(runtime, "UNITS_DIR", path / "units"):
                assert cli.dispatch(controller, {"command": "unregister"}) == {"registered": False}
            assert controller.gateway.mode() == "TEST"
            assert run(gateway.NFT, "-j", "-a", "list", "ruleset") == before_nft
            assert gateway.policy_entries(strict=True) == (False, False)
            verify_management(controller)
            verify_lan(controller, state)
            assert run(gateway.NFT, "-j", "-a", "list", "ruleset") == before_nft
        finally:
            controller.stop()
            controller.gateway.clear()
    print("Stage 5 synthetic TCP/UDP interception, loss, boot guard and rollback passed.")


if __name__ == "__main__":
    if sys.argv[1] in {"dns-echo", "dns-query"}:
        require_isolated()
        (dns_echo if sys.argv[1] == "dns-echo" else dns_query)(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "dhcp-client":
        require_isolated()
        dhcp_client(*sys.argv[2:])
    elif sys.argv[1] in {"echo", "probe"}:
        args = sys.argv[2], int(sys.argv[3])
        if sys.argv[1] == "echo":
            echo(*args)
        else:
            probe(*args, sys.argv[4])
    else:
        verify(Path(sys.argv[1]).resolve(), lan_only=sys.argv[2:] == ["--lan-only"])
