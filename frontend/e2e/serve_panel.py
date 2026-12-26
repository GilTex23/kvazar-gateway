"""Loopback HTTPS fixture with real authentication, native state and receipt handling."""

import ipaddress
import json
import os
import socket
import sys
import threading
import time
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import uvicorn
from starlette.types import Message, Receive, Scope, Send

from agent.kvazar_agent import config, local_dns, management, operations
from agent.kvazar_agent.management_journal import APIError as NativeError
from agent.kvazar_agent.management_socket import collect_metrics
from agent.kvazar_agent.subscription import Reply
from backend.app import create_app
from backend.auth import Auth
from backend.protocol import APIError
from tests.unit.test_gateway_core import profile
from tests.unit.test_management_acceptance import FixtureGateway, Host, Scenario

CLIENT = "192.0.2.24"
MAC = "02:00:00:00:00:24"


class PanelGateway(FixtureGateway):
    def read(self) -> tuple[str, SimpleNamespace | None]:
        client = self.preview("lan0", CLIENT, MAC) if self.current == "GATEWAY" else None
        return self.current, client


def main(work: Path, assets: Path) -> None:
    native = work / "native"
    native.mkdir()
    host = Host(native)
    host.gateway = PanelGateway(native / "gateway.json")  # type: ignore[assignment]
    with ExitStack() as stack:
        dns_fixture: dict[str, dict[str, str]] = {
            local_dns.PANEL: {"panel.example.invalid": "192.0.2.2"}
        }
        stack.enter_context(
            patch.object(local_dns, "load", lambda file: dict(dns_fixture.get(file, {})))
        )
        stack.enter_context(
            patch.object(
                local_dns, "store", lambda file, records: dns_fixture.update({file: dict(records)})
            )
        )
        if os.name == "nt":
            stack.enter_context(patch.object(operations, "sync_directory", lambda _: None))
            stack.enter_context(patch("agent.kvazar_agent.model.sync_directory", lambda _: None))
            stack.enter_context(patch.object(os, "fchmod", lambda *_: None, create=True))
        stack.enter_context(
            patch.object(
                management,
                "interfaces",
                lambda: (
                    [{"name": "lan0", "up": True, "cidrs": ["192.0.2.2/24"]}],
                    {"interface": "lan0", "address": "192.0.2.1"},
                ),
            )
        )
        stack.enter_context(patch.object(operations, "policy_settings", lambda: {}))
        stack.enter_context(patch.object(management, "proxy_restart_interval", lambda: 0))
        stack.enter_context(
            patch.object(
                operations, "interface_networks", lambda: (ipaddress.ip_network("192.0.2.0/24"),)
            )
        )
        sample = profile("198.51.100.10")
        sample["remarks"] = "Example profile"
        alternate = profile("198.51.100.11")
        alternate["remarks"] = "\U0001f1e9\U0001f1ea Fixture Germany"
        reply = Reply(200, {"content-type": "application/json"}, json.dumps([sample, alternate]))
        stack.enter_context(patch.object(operations, "fetch", lambda *_: reply))
        stack.enter_context(
            patch.object(
                config,
                "public_unicast",
                lambda address: address in ipaddress.ip_network("198.51.100.0/24"),
            )
        )
        stack.enter_context(patch.object(management.dhcpv4.DHCP, "active", return_value=False))
        stack.enter_context(
            patch.object(management.netplan_host.Preparation, "supported", return_value=False)
        )
        scenario = Scenario(host)
        measurements = scenario.measurements
        stack.enter_context(patch.object(measurements, "default_interface", lambda: "lan0"))
        stack.enter_context(
            patch.object(measurements, "link", lambda _: (5, int(time.monotonic()) * 4_000, 1_000))
        )
        stack.enter_context(
            patch.object(
                measurements,
                "cpu_times",
                lambda: (int(time.monotonic()) * 100, int(time.monotonic()) * 75),
            )
        )
        stack.enter_context(
            patch.object(
                measurements,
                "memory",
                lambda: {"used_bytes": "268435456", "total_bytes": "1073741824"},
            )
        )
        stack.enter_context(patch.object(host, "verify_identities", lambda: None))
        stack.enter_context(
            patch.object(host, "xray_uptime", lambda: 60.0 if host.process else None)
        )
        stack.enter_context(patch.object(operations, "resolve_host", lambda _: ["198.51.100.40"]))
        stack.enter_context(
            patch.object(
                management,
                "measure_endpoint",
                lambda plan, method: {
                    "endpoint_id": plan["endpoint_id"],
                    "method": method,
                    "status": "OK" if "address" in plan else "UNAVAILABLE",
                    "latency_ms": {
                        "198.51.100.10": 70.0,
                        "198.51.100.11": 12.5,
                    }.get(plan.get("address")),
                    "reason_code": plan.get("reason_code"),
                },
            )
        )
        auth = Auth(work / "auth.sqlite3")
        token = auth.issue("bootstrap")
        stopped = threading.Event()
        release_start = threading.Event()
        release_start.set()
        hold_start = threading.Event()

        def wait_at_start() -> None:
            if hold_start.is_set():
                hold_start.clear()
                release_start.wait(timeout=12)

        host.resume_at_launch = wait_at_start

        def work_jobs() -> None:
            while not stopped.wait(0.06):
                if entry := scenario.journal.work():
                    scenario.execute(entry)

        def commands() -> None:
            for line in sys.stdin:
                match line.strip():
                    case "link-down":
                        scenario.incident().fault("NO_CARRIER", "WAIT_NETWORK")
                        host.pause_intent.write_bytes(b"paused\n")
                        stack.enter_context(
                            patch.object(
                                host,
                                "controller_health",
                                return_value={
                                    "controller": "DEGRADED",
                                    "observer": "OVERDUE",
                                    "last_completion": None,
                                    "panel_service": "ACTIVE",
                                },
                            )
                        )
                    case "hold-next-start":
                        release_start.clear()
                        hold_start.set()
                    case "release-start":
                        release_start.set()
                    case "fail-next-switch":
                        host.fail = "health"
                    case (
                        "expire-setup"
                        | "reissue-setup"
                        | "recover"
                        | "expire-sessions"
                        | "elapse-auth-window" as command
                    ):
                        if command == "expire-setup":
                            with auth.db() as db:
                                db.execute("UPDATE credential SET expires=?", (time.time() - 1,))
                        elif command == "expire-sessions":
                            with auth.db() as db:
                                db.execute("UPDATE sessions SET idle=?", (time.time() - 1,))
                        elif command == "elapse-auth-window":
                            with auth.db() as db:
                                db.execute('UPDATE attempts SET "at"=0')
                        else:
                            print(
                                json.dumps(
                                    {
                                        "token": auth.issue(
                                            "recovery" if command == "recover" else "bootstrap"
                                        )
                                    }
                                ),
                                flush=True,
                            )
                            continue
                    case _:
                        continue
                print(json.dumps({"done": True}), flush=True)

        def transport(
            _path: Path, _request: str, method: str, params: dict[str, object], _mutate: bool
        ) -> object:
            try:
                return scenario.submit(1001, method, params)
            except NativeError as error:
                detail = error.error
                raise APIError(
                    detail["code"],
                    details=detail.get("details"),
                    retry_after_ms=detail.get("retry_after_ms"),
                ) from None

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
            origin = f"https://127.0.0.1:{port}"
            app = create_app(
                f"https://localhost:{port}",
                work / "auth.sqlite3",
                trusted_proxy="127.0.0.1",
                ip_origin=origin,
                lan_cidr="127.0.0.1/32",
                transport=transport,
                frontend_dir=assets,
            )

            async def through_fixture_proxy(scope: Scope, receive: Receive, send: Send) -> None:
                if scope["type"] != "http":
                    await app(scope, receive, send)
                    return
                headers = [
                    (key, value)
                    for key, value in scope["headers"]
                    if key not in {b"x-forwarded-proto", b"x-kvazar-client"}
                ]
                scheme = scope["scheme"].encode("ascii")
                forwarded = [(b"x-forwarded-proto", scheme), (b"x-kvazar-client", b"127.0.0.1")]
                request = {**scope, "scheme": "http", "headers": [*headers, *forwarded]}

                async def observe(message: Message) -> None:
                    if (
                        message["type"] == "http.response.start"
                        and scope["path"] == "/api/v1/auth/login"
                    ):
                        values = dict(headers)
                        message = {
                            **message,
                            "headers": [
                                *message["headers"],
                                (b"x-fixture-origin", values.get(b"origin", b"(missing)")),
                                (b"x-fixture-authority", values.get(b"host", b"(missing)")),
                                (b"x-fixture-forwarded-proto", scheme),
                                (b"x-fixture-lan-client", b"127.0.0.1"),
                            ],
                        }
                    await send(message)

                await app(request, receive, observe)

            class Server(uvicorn.Server):
                async def startup(self, sockets: list[socket.socket] | None = None) -> None:
                    await super().startup(sockets)
                    if self.started:
                        print(json.dumps({"origin": origin, "token": token}), flush=True)

            threads = (
                threading.Thread(target=work_jobs, daemon=True),
                threading.Thread(target=commands, daemon=True),
                threading.Thread(target=collect_metrics, args=(scenario,), daemon=True),
            )
            for thread in threads:
                thread.start()
            server = Server(
                uvicorn.Config(
                    through_fixture_proxy,
                    access_log=False,
                    proxy_headers=False,
                    log_level="warning",
                    ssl_certfile=str(work / "panel.pem"),
                    ssl_keyfile=str(work / "panel.key"),
                )
            )
            try:
                server.run(sockets=[listener])
            finally:
                stopped.set()
                release_start.set()
                threads[0].join(timeout=5)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
