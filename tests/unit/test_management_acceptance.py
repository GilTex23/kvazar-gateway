import ipaddress
import json
import os
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.kvazar_agent import (
    config,
    dhcpv4,
    gateway,
    local_dns,
    management,
    management_cli,
    management_journal,
    netplan_host,
    operations,
    runtime,
)
from agent.kvazar_agent.gateway import GatewayNetwork, LanEnrollment
from agent.kvazar_agent.management import Controller
from agent.kvazar_agent.management_cli import uuid7
from agent.kvazar_agent.management_journal import (
    DAY,
    KEY_SKEW,
    APIError,
    Journal,
    generation,
    timestamp,
)
from agent.kvazar_agent.model import GatewayError, Object, canonical, empty_state, obj, strict_json
from agent.kvazar_agent.operations import run_worker
from agent.kvazar_agent.registry import catalog
from agent.kvazar_agent.runtime import Runtime, XrayConfigRejected
from agent.kvazar_agent.subscription import Reply, new_subscription

MODE = {
    "target": "GATEWAY",
    "enrollment": {
        "interface": "lan0",
        "client_ipv4": "192.0.2.10",
        "client_mac": "02:00:00:00:00:10",
    },
}
RULE = {
    "name": "Synthetic",
    "kind": "domain",
    "value": "example.invalid",
    "action": "BLOCK",
    "enabled": True,
}


class FixtureGateway:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.current = "TEST"
        self.admitted = False

    def mode(self) -> str:
        return self.current

    def read(self) -> tuple[str, SimpleNamespace | None]:
        return self.current, None

    def preview(self, interface: str, client: str, mac: str) -> SimpleNamespace:
        return SimpleNamespace(interface=interface, client=client, mac=mac)

    def preview_lan(self, interface: str, upstream: str) -> SimpleNamespace:
        return SimpleNamespace(interface=interface, upstream=upstream)

    def protection(self, ready: bool) -> str:
        if self.current != "GATEWAY":
            return "off"
        if self.admitted:
            return "intercepting" if ready else "unverified"
        return "guarded"

    def open(self) -> None:
        self.admitted = True

    def closed(self) -> bool:
        return not self.admitted

    def close(self) -> None:
        self.admitted = False

    def check_environment(self) -> None:
        pass

    def clear(self, *, direct: bool = False) -> None:
        self.admitted = False
        self.current = "DIRECT" if direct else "TEST"


class Host(Runtime):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self.gateway = FixtureGateway(path / "gateway.json")  # type: ignore[assignment]
        self.candidate = b'{"test":"candidate"}'
        self.staged_candidate: bytes | None = None
        self.process = False
        self.unverified = False
        self.launches: list[bytes] = []
        self.fail: str | None = None
        self.resume_at_launch: Callable[[], None] | None = None

    def approved(
        self,
        *,
        validate: bool = False,
        staged: bool = False,
        transparent: bool = False,
        lan_dns: str | None = None,
        provenance: list[Object] | None = None,
        paused: bool | None = None,
    ) -> bytes:
        return self.staged_candidate if staged and self.staged_candidate else self.candidate

    def validate(self, data: bytes, release: Path = Path(".")) -> None:
        if self.fail == "validation":
            self.fail = None
            raise GatewayError("Private validation failure")

    def verified_stopped(self) -> bool:
        return not self.unverified and not self.process and not self.active.exists()

    def active_service(self) -> bool:
        return self.process

    def ready_now(self) -> bool:
        return self.process and not self.unverified

    def management_start(
        self, data: bytes, boundary: Callable[[str], None], approved: Callable[[], bytes | None]
    ) -> None:
        boundary("LAUNCH")
        self.active.write_bytes(data)
        if self.fail == "start":
            self.fail = None
            raise GatewayError("Private service failure")
        self.process = True
        self.launches.append(data)
        if self.resume_at_launch:
            self.resume_at_launch()
        if self.fail == "health":
            self.fail = None
            raise runtime.RuntimeUnavailable("READINESS_FAILED")
        if approved() != data:
            raise GatewayError("Private approval failure")
        boundary("OPEN_ADMISSION")
        self.gateway.admitted = self.gateway.mode() == "GATEWAY"  # type: ignore[attr-defined]
        self.verified.write_bytes(data)

    def management_stop(self) -> None:
        self.gateway.admitted = False  # type: ignore[attr-defined]
        self.process = False
        self.active.unlink(missing_ok=True)

    def enable_gateway(
        self,
        interface: str,
        client: str,
        mac: str | None,
        *,
        boundary: Callable[[str], None] | None = None,
    ) -> None:
        if boundary is not None:
            boundary("GATEWAY_INSTALL_CLOSED_GUARD")
        self.gateway.current = "GATEWAY"  # type: ignore[attr-defined]

    def registered(self) -> bool:
        return True

    def remove_file(self, path: Path) -> None:
        path.unlink(missing_ok=True)


class Scenario(Controller):
    def __init__(self, host: Host) -> None:
        super().__init__(host, Journal(host.path / "management"))
        self.host = host
        self.source = host.path / "source.json"
        if not self.source.exists():
            self.source.write_bytes(canonical(empty_state()))
        with self.journal.transaction() as db:
            db.execute("UPDATE meta SET initialized=1 WHERE id=1")

    def worker(self, request: Object) -> object:
        result = run_worker(request, self.source)
        if request["command"] == "management-selection" and request.get("persist"):
            self.host.staged_candidate = canonical(obj(result)["config"])
        if request["command"] in {"commit", "discard"}:
            if request["command"] == "commit" and self.host.staged_candidate is not None:
                self.host.candidate = self.host.staged_candidate
            self.host.staged_candidate = None
        if request["command"] == "management-rules" and self.host.process:
            obj(result)["config"] = strict_json(self.host.candidate.decode())
        return result

    def enqueue(self, method: str, **params: object) -> str:
        params.setdefault("idempotency_key", uuid7())
        if method != "runtime.stop":
            params.setdefault("expected_revision", self.revision())
        result = self.submit(1001, method, params)
        assert isinstance(result, dict)
        return str(result["operation_id"])

    def execute_next(self) -> Object:
        entry = self.journal.work()
        assert entry is not None
        self.execute(entry)
        return self.journal.operation(entry["id"])

    def gateway_mode(self) -> FixtureGateway:
        assert isinstance(self.host.gateway, FixtureGateway)
        return self.host.gateway


@pytest.fixture
def scenario(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Scenario:
    # All worker writes stay in the temporary fixture. Windows cannot fsync a directory.
    monkeypatch.setattr(local_dns, "DIRECTORY", tmp_path)
    monkeypatch.setattr(operations, "POLICY", tmp_path / "endpoint-policy.toml")
    monkeypatch.setattr(management, "POLICY", tmp_path / "endpoint-policy.toml")
    monkeypatch.setattr(management, "proxy_restart_interval", lambda: 0)
    if os.name == "nt":
        monkeypatch.setattr("agent.kvazar_agent.operations.sync_directory", lambda _: None)
        monkeypatch.setattr("agent.kvazar_agent.model.sync_directory", lambda _: None)
        monkeypatch.setattr(os, "fchmod", lambda *_: None, raising=False)
    return Scenario(Host(tmp_path))


@pytest.mark.parametrize("proxy", ["running", "stopped", "paused"])
@pytest.mark.parametrize("failure", [False, True])
def test_catalog_switch_keeps_or_restores_selection_and_proxy_intent(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, proxy: str, failure: bool
) -> None:
    from test_gateway_core import profile

    synthetic = ipaddress.ip_network("192.0.2.0/24")
    monkeypatch.setattr(config, "public_unicast", lambda address: address in synthetic)
    monkeypatch.setattr(operations, "interface_networks", lambda: ())
    # A fixture enrollment with a DNS listener lets the real adapter build a paused configuration.
    host = scenario.host
    gateway_mode = scenario.gateway_mode()
    if proxy == "paused":
        lan = LanEnrollment(
            "eth0", "198.51.100.2", "198.51.100.1", "198.51.100.0/24", "a" * 32, None, {}, True
        )
        gateway_mode.current = "GATEWAY"
        monkeypatch.setattr(gateway_mode, "read", lambda: ("GATEWAY", lan))
        monkeypatch.setattr(config, "build", lambda *args, **kwargs: {"paused": kwargs["paused"]})
        # effective_configuration imports build directly.
        monkeypatch.setattr(operations, "build", config.build)
        host.pause_intent.write_bytes(b"paused\n")
    now = int(time.time())
    state = empty_state()
    feed = new_subscription(None, "https://subscription.example.invalid/", "generic", 3600, 60)
    feed.update(raw=json.dumps([profile("192.0.2.10"), profile("192.0.2.11")]), authorized_at=now)
    state["subscriptions"]["fixture"] = feed
    old, new = catalog(state, now)
    state["connection"].update(mode="PROVIDER_PROFILE", sources=["fixture"], profile=old.id)
    scenario.source.write_bytes(canonical(state))
    old_config = host.candidate
    if proxy != "stopped":
        host.active.write_bytes(old_config)
        host.verified.write_bytes(old_config)
        host.process = True
        gateway_mode.admitted = proxy == "paused"
        with scenario.journal.transaction() as db:
            db.execute("UPDATE meta SET generation=?", (generation(old_config),))
    if failure:
        host.fail = "validation" if proxy == "stopped" else "health"
    scenario.enqueue(
        "connection.switch",
        selection={
            "mode": "MANUAL",
            "subscription_id": "fixture",
            "profile_id": new.id,
            "endpoint_id": new.endpoints[0].id,
        },
    )
    receipt = scenario.execute_next()
    assert receipt["state"] == ("FAILED" if failure else "SUCCEEDED")
    assert scenario.snapshot()["selection"]["profile"] == (old.id if failure else new.id)
    assert host.process == (proxy != "stopped")
    assert host.vpn_paused() == (proxy == "paused")
    if failure and proxy != "stopped":
        assert receipt["recovery"] == "PREVIOUS_APPROVED"
        assert host.current_bytes() == old_config


def test_artifact_health_failure_preserves_run_and_pause_for_bundle_rollback(
    scenario: Scenario,
) -> None:
    host = scenario.host
    gateway_mode = scenario.gateway_mode()
    gateway_mode.current = "GATEWAY"
    host.pause_intent.write_bytes(b"paused\n")
    host.verified.write_bytes(host.candidate)
    with scenario.journal.transaction() as db:
        db.execute("UPDATE meta SET generation=?", (generation(host.candidate),))

    host.fail = "health"
    assert scenario.reconcile(preserve_intent=True) == "stopped"
    assert not host.process and gateway_mode.protection(False) == "guarded"
    assert scenario.journal.snapshot()["generation"] == generation(host.candidate)
    assert host.vpn_paused()
    assert scenario.reconcile() == "ready"
    assert host.process and host.vpn_paused()


@pytest.fixture
def scheduled_refresh(scenario: Scenario, monkeypatch: pytest.MonkeyPatch) -> Callable[[], Object]:
    from test_gateway_core import profile, seeded

    state = seeded(profile(), "PROVIDER_PROFILE")
    state["subscriptions"]["fixture"].update(interval=600, next_refresh=101, status="ready")
    scenario.source.write_bytes(canonical(state))
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 101))
    monkeypatch.setattr(operations, "interface_networks", tuple)
    monkeypatch.setattr(config, "public_unicast", lambda address: str(address) == "192.0.2.10")
    monkeypatch.setattr(runtime, "worker", scenario.worker)
    monkeypatch.setattr(scenario.host, "approved", Runtime.approved.__get__(scenario.host))
    monkeypatch.setattr(scenario.host, "require_units_for_mutation", lambda: None)
    monkeypatch.setattr(scenario.host, "recover_artifact", lambda: False)
    monkeypatch.setattr(management_cli, "Controller", lambda _: scenario)
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    return lambda: obj(
        management_cli.dispatch_managed(scenario.host, {"command": "tick"}, lambda *_: None)
    )


@pytest.mark.parametrize(
    "reply_kind", ["changed", "unchanged", "temporary", "empty", "unsafe", "failed"]
)
def test_scheduled_refresh_only_reloads_a_new_approved_configuration(
    scenario: Scenario,
    scheduled_refresh: Callable[[], Object],
    monkeypatch: pytest.MonkeyPatch,
    reply_kind: str,
) -> None:
    from test_gateway_core import profile

    previous = scenario.host.current_bytes()
    refreshed = profile("127.0.0.2") if reply_kind == "unsafe" else profile()
    if reply_kind in {"changed", "failed"}:
        refreshed["routing"]["rules"][0]["domain"] = ["domain:updated.example.invalid"]
    if reply_kind == "failed":
        scenario.host.fail = "health"
    body = "[]" if reply_kind == "empty" else json.dumps(refreshed)
    reply = Reply(
        503 if reply_kind == "temporary" else 200, {"content-type": "application/json"}, body
    )
    monkeypatch.setattr(operations, "fetch", lambda *_: reply)

    result = scheduled_refresh()
    assert result["refreshed"] == "fixture"
    assert scheduled_refresh()["refreshed"] is None
    if reply_kind in {"empty", "unsafe", "failed"}:
        assert result["runtime"] == "stopped"
        assert scenario.host.verified_stopped()
        assert len(scenario.host.launches) == (2 if reply_kind == "failed" else 1)
    else:
        assert result["runtime"] == "ready"
        assert scenario.host.process
        assert len(scenario.host.launches) == (2 if reply_kind == "changed" else 1)
        assert (scenario.host.current_bytes() != previous) is (reply_kind == "changed")
    if reply_kind == "failed":
        assert scenario.journal.snapshot()["generation"] == generation(previous)
        later = time.monotonic() + 31
        monkeypatch.setattr(
            management, "time", SimpleNamespace(time=time.time, monotonic=lambda: later)
        )
        assert scheduled_refresh()["runtime"] == "ready"
        assert scenario.host.current_bytes() != previous
        assert scenario.incident().data["outcome"] == "RECOVERED"
        assert len(scenario.host.launches) == 3
    assert scenario.journal.snapshot()["generation"] == generation(scenario.host.current_bytes())


@pytest.mark.parametrize("interruption", ["before-commit", "after-commit", "stop"])
def test_scheduled_refresh_recovers_the_committed_snapshot_or_honors_stop(
    scenario: Scenario,
    scheduled_refresh: Callable[[], Object],
    monkeypatch: pytest.MonkeyPatch,
    interruption: str,
) -> None:
    from test_gateway_core import profile

    previous = scenario.host.current_bytes()
    refreshed = profile()
    refreshed["routing"]["rules"][0]["domain"] = ["domain:updated.example.invalid"]
    reply = Reply(200, {"content-type": "application/json"}, json.dumps(refreshed))
    monkeypatch.setattr(operations, "fetch", lambda *_: reply)
    original = scenario.worker

    class Interrupted(BaseException):
        pass

    def interrupt(request: Object) -> object:
        if request["command"] != "commit":
            return original(request)
        if interruption != "before-commit":
            original(request)
        if interruption == "stop":
            scenario.enqueue("runtime.stop")
        raise Interrupted

    with monkeypatch.context() as patch:
        patch.setattr(scenario, "worker", interrupt)
        with pytest.raises(Interrupted):
            scheduled_refresh()
    assert scenario.host.verified_stopped()
    if interruption == "stop":
        assert scenario.execute_next()["state"] == "SUCCEEDED"
        assert scenario.reconcile() == "stopped"
        assert len(scenario.host.launches) == 1
    else:
        assert scenario.reconcile() == "ready"
        assert len(scenario.host.launches) == 2
        assert (scenario.host.current_bytes() == previous) is (interruption == "before-commit")
        assert scenario.journal.snapshot()["generation"] == generation(
            scenario.host.current_bytes()
        )


@pytest.mark.parametrize("mode", ["TEST", "GATEWAY", "paused", "stopped", "DIRECT"])
def test_tick_restarts_only_an_eligible_running_proxy(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    scenario.gateway_mode().current = {"paused": "GATEWAY", "stopped": "TEST"}.get(mode, mode)
    if mode not in {"stopped", "DIRECT"}:
        scenario.enqueue("runtime.start")
        assert scenario.execute_next()["state"] == "SUCCEEDED"
    if mode == "paused":
        scenario.host.pause_intent.write_bytes(b"paused\n")
    elapsed = 86_399
    monkeypatch.setattr(scenario.host, "restart_due", lambda interval: elapsed >= interval)
    monkeypatch.setattr(scenario.host, "require_units_for_mutation", lambda: None)
    monkeypatch.setattr(scenario.host, "recover_artifact", lambda: False)
    monkeypatch.setattr(management_cli, "Controller", lambda _: scenario)
    scenario.enqueue("runtime.maintenance.set", restart_interval_seconds=86_400)
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    request = {"command": "tick"}
    eligible = mode in {"TEST", "GATEWAY"}
    assert obj(management_cli.dispatch_managed(scenario.host, request, lambda *_: None))[
        "runtime"
    ] == ("ready" if eligible or mode == "paused" else "stopped")
    elapsed += 1
    result = obj(management_cli.dispatch_managed(scenario.host, request, lambda *_: None))
    assert (result["runtime"] == "restarted") is eligible
    assert len(scenario.host.launches) == (2 if eligible else int(mode == "paused"))
    assert scenario.host.vpn_paused() is (mode == "paused")


def test_daily_restart_uses_two_slots_and_claims_each_durably(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    midnight = int(datetime.fromisoformat("2026-12-12T00:00:00+00:00").timestamp())
    now = midnight - 60
    uptime = 60 * 60.0
    monkeypatch.setattr(
        management, "time", SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
    )
    monkeypatch.setattr(scenario.host, "xray_uptime", lambda: uptime)
    monkeypatch.setattr(scenario.host, "require_units_for_mutation", lambda: None)
    monkeypatch.setattr(scenario.host, "recover_artifact", lambda: False)
    monkeypatch.setattr(management_cli, "Controller", lambda _: scenario)
    scenario.enqueue(
        "runtime.maintenance.set",
        daily_schedule={"timezone": "UTC", "times": ["15:00", "00:00"]},
    )
    assert scenario.execute_next()["result"]["daily_schedule"]["times"] == ["00:00", "15:00"]
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    revision = scenario.revision()
    assert scenario.maintenance()["next_restart_at"] == timestamp(midnight)

    def tick() -> str:
        return str(
            obj(
                management_cli.dispatch_managed(scenario.host, {"command": "tick"}, lambda *_: None)
            )["runtime"]
        )

    now = midnight + 15
    assert tick() == "restarted"
    assert not Scenario(scenario.host).scheduled_restart_due()
    assert scenario.maintenance()["next_restart_at"] == timestamp(midnight + 15 * 3600)
    now = midnight + 15 * 3600 + 10
    assert tick() == "restarted"
    assert tick() == "ready"
    assert scenario.revision() == revision
    assert len(scenario.host.launches) == 3

    now = midnight + 86400 + 301
    assert tick() == "ready"
    now = midnight + 86400 + 15 * 3600 + 40
    uptime = 10.0
    assert tick() == "ready"
    assert len(scenario.host.launches) == 3


def test_verified_lan_dns_routing_sources_and_safe_conditions(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_gateway_core import profile, seeded

    original = profile()
    original["dns"] = {
        "tag": "dns-module",
        "servers": [
            {
                "address": "https://192.0.2.10/dns-query",
                "domains": ["geosite:test"],
                "skipFallback": True,
            },
            {"address": "https://192.0.2.53/dns-query"},
        ],
    }
    original["routing"]["balancers"] = [{"tag": "auto", "selector": ["vpn"]}]
    sensitive = "synthetic-credential@example.invalid"
    original["routing"]["rules"] += [
        {
            "type": "field",
            "inboundTag": ["dns-module"],
            "ip": ["192.0.2.10"],
            "outboundTag": "direct",
        },
        {"type": "field", "inboundTag": ["dns-module"], "balancerTag": "auto"},
        {
            "type": "field",
            "domain": [
                "geosite:test",
                "domain:other.example",
                "full:more.example",
                "domain:extra.example",
            ],
            "ip": ["geoip:private", "198.51.100.0/24"],
            "port": "443,8000-8005",
            "protocol": ["tls", "http"],
            "user": [sensitive],
            "outboundTag": "direct",
        },
    ]
    state = seeded(original, "PROVIDER_PROFILE")
    subscription = state["subscriptions"]["fixture"]
    subscription.update(interval=600, status="ok", next_refresh=500)
    own_id = "1" * 24
    state["overrides"] = [
        {**RULE, "id": own_id, "kind": "exact-domain", "value": "example.org", "action": "PROXY"}
    ]
    scenario.source.write_bytes(canonical(state))
    lan = LanEnrollment(
        "lan0",
        "198.51.100.2",
        "198.51.100.1",
        "198.51.100.0/24",
        "0" * 32,
        None,
        {},
        dns_guard=True,
    )
    network = scenario.gateway_mode()
    network.current = "GATEWAY"
    monkeypatch.setattr(network, "read", lambda: ("GATEWAY", lan))
    monkeypatch.setattr(
        config, "public_unicast", lambda address: str(address) in {"192.0.2.10", "192.0.2.53"}
    )
    monkeypatch.setattr("agent.kvazar_agent.local_dns.records", dict)
    monkeypatch.setattr(operations, "interface_networks", tuple)
    monkeypatch.setattr(operations, "policy_settings", dict)
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 101))
    monkeypatch.setattr(management, "interfaces", lambda: (None, None))
    monkeypatch.setattr(management, "locked", nullcontext)
    monkeypatch.setattr(runtime, "worker", scenario.worker)
    monkeypatch.setattr(scenario.host, "approved", Runtime.approved.__get__(scenario.host))

    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    active = strict_json(scenario.host.active.read_text(encoding="utf-8"))
    rules = active["routing"]["rules"]
    assert any(item["tag"] == config.LAN_DNS for item in active["inbounds"])
    assert rules[5] == {"type": "field", "domain": ["full:example.org"], "balancerTag": "auto"}
    assert rules[6:] == original["routing"]["rules"]
    assert active == config.build(state, {}, now=101, transparent=True, lan_dns=lan.address)

    def effective() -> list[Object]:
        return [
            obj(item) for item in obj(scenario.read("routing.view", {"view": "effective"}))["items"]
        ]

    rows = effective()
    assert [row["order"] for row in rows] == list(range(1, len(rules) + 1))
    assert [row["origin"] for row in rows] == ["SYSTEM"] * 5 + ["LOCAL"] + ["PROVIDER"] * 4
    assert [(row["rule_id"], row["target"]) for row in rows[5:7]] == [
        (own_id, "BALANCER"),
        (None, "DIRECT"),
    ]
    assert {row["generation_id"] for row in rows} == {scenario.journal.snapshot()["generation"]}
    provider = obj(
        scenario.read(
            "routing.view", {"view": "source", "profile_id": state["connection"]["profile"]}
        )
    )["items"]
    assert [row["origin"] for row in provider] == ["PROVIDER"] * 4
    assert (
        provider[-1]["conditions"]
        == rows[-1]["conditions"]
        == [
            {
                "kind": "domain",
                "values": ["geosite:test", "domain:other.example", "full:more.example"],
                "remaining": 1,
            },
            {"kind": "ip", "values": ["geoip:private", "198.51.100.0/24"], "remaining": 0},
            {"kind": "port", "values": ["443", "8000-8005"], "remaining": 0},
            {"kind": "protocol", "values": ["tls", "http"], "remaining": 0},
        ]
    )
    assert provider[-1]["reason_code"] == rows[-1]["reason_code"] == "OPAQUE_CONDITION"
    assert sensitive.encode() not in canonical([provider, rows])
    assert b"dns-query" not in canonical([provider, rows])

    scenario.routing_provenance.write_bytes(canonical({"generation": "0" * 64, "origins": []}))
    assert effective() == []
    assert scenario.reconcile() == "ready"
    assert effective() == rows
    scenario.host.verified.unlink()
    assert effective() == []


def test_dhcp_apply_cannot_consume_a_mode_plan(scenario: Scenario) -> None:
    context = "synthetic_session"
    scenario.enqueue("mode.prepare", target="DIRECT", session_context=context)
    plan = scenario.execute_next()["result"]["plan_id"]
    with pytest.raises(APIError) as error:
        scenario.enqueue("network.apply", plan_id=plan, confirm=True, session_context=context)
    assert error.value.error["code"] == "CONFIRMATION_REQUIRED"
    scenario.enqueue("mode.set", plan_id=plan, confirm="DIRECT", session_context=context)
    assert scenario.execute_next()["state"] == "SUCCEEDED"


def test_dhcp_hostname_responses_follow_mac_across_ip_reassignment(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    named_mac = "02:00:00:00:00:ab"
    other_mac = "02:00:00:00:00:cd"
    first_ip, second_ip, moved_ip = "192.0.2.100", "192.0.2.101", "192.0.2.102"
    enrollment = LanEnrollment(
        "lan0",
        "192.0.2.2",
        "192.0.2.1",
        "192.0.2.0/24",
        "a" * 32,
        None,
        {named_mac: first_ip},
    )
    lan = GatewayNetwork(scenario.host.path)
    scenario.host.gateway = lan
    monkeypatch.setattr(lan, "read", lambda: ("GATEWAY", enrollment))
    monkeypatch.setattr(lan, "protection", lambda _ready: "guarded")
    neighbors = [
        {"lladdr": named_mac, "dst": first_ip, "state": ["REACHABLE"]},
        {"lladdr": other_mac, "dst": second_ip, "state": ["REACHABLE"]},
    ]
    monkeypatch.setattr(gateway, "rows", lambda *_args: neighbors)
    monkeypatch.setattr(management, "nft_inventory", lambda: [])
    monkeypatch.setattr(management, "verified_table", lambda *_args: None)
    monkeypatch.setattr(dhcpv4.DHCP, "enrollment", lambda _self: enrollment)
    monkeypatch.setattr(dhcpv4.DHCP, "active", lambda _self: True)
    monkeypatch.setattr(dhcpv4, "safe_path", lambda *_args, **_kwargs: None)
    dhcp = dhcpv4.DHCP(scenario.host)
    dhcp.path.mkdir()
    settings = dhcpv4.Settings("lan0", first_ip, "192.0.2.120", ["192.0.2.53"], 600, {})
    dhcp.settings.write_bytes(canonical(asdict(settings)))
    dhcp.config.write_text(settings.render(enrollment, dhcp.leases), encoding="utf-8")
    expires = int(time.time()) + 600

    def named_row(ipv4: str, name: str = "lab-tablet", deadline: int = expires) -> str:
        return f"{deadline} {named_mac.upper()} {ipv4} {name} 01:02:00:00:00:00:ab\n"

    dhcp.leases.write_text(
        named_row(first_ip)
        + f"{expires} {other_mac} {second_ip} * *\n"
        + f"{expires} 02:00:00:00:00:ef 192.0.2.110  01:02:00:00:00:00:ef\n"
        + named_row("192.0.2.200", "expired-name", expires - 1200)
        + named_row("198.51.100.100", "outside-lan"),
        encoding="utf-8",
    )

    leases = obj(scenario.read("dhcpv4.get", {}))["leases"]["value"]
    assert leases == [
        {"mac": named_mac, "ipv4": first_ip, "expires_at_unix": expires, "hostname": "lab-tablet"},
        {"mac": other_mac, "ipv4": second_ip, "expires_at_unix": expires},
        {"mac": "02:00:00:00:00:ef", "ipv4": "192.0.2.110", "expires_at_unix": expires},
    ]

    def devices() -> dict[str, Object]:
        return {device["mac"]: device for device in obj(scenario.read("devices.list", {}))["items"]}

    initial = devices()
    assert initial[named_mac]["hostname"] == "lab-tablet"
    assert initial[named_mac]["name"] == "LAN device" and "hostname" not in initial[other_mac]
    neighbors[0]["dst"], neighbors[1]["dst"] = moved_ip, first_ip
    dhcp.leases.write_text(
        named_row(moved_ip) + f"{expires} {other_mac} {first_ip} * *\n",
        encoding="utf-8",
    )
    changed = devices()
    assert changed[named_mac]["device_id"] == initial[named_mac]["device_id"]
    assert changed[named_mac]["hostname"] == "lab-tablet"
    assert (
        changed[named_mac]["ipv4"] == moved_ip
        and changed[named_mac]["requested_policy"] == "DIRECT"
    )
    assert changed[other_mac]["ipv4"] == first_ip and "hostname" not in changed[other_mac]

    # A name beyond the lease page limit still participates in uniqueness checks.
    dhcp.leases.write_text(
        named_row(moved_ip)
        + f"{expires} {other_mac} {first_ip} * *\n" * 256
        + named_row(second_ip, "another-name"),
        encoding="utf-8",
    )
    assert obj(scenario.read("dhcpv4.get", {}))["leases_truncated"]
    assert "hostname" not in devices()[named_mac]
    dhcp.leases.write_text(named_row(moved_ip), encoding="utf-8")
    enrollment = replace(enrollment, interface="lan1")
    assert "hostname" not in devices()[named_mac]


def test_dhcp_enable_requires_explicit_router_confirmation(scenario: Scenario) -> None:
    with pytest.raises(APIError) as error:
        scenario.enqueue(
            "network.prepare",
            session_context="synthetic_session",
            change={
                "kind": "DHCPV4",
                "action": "ENABLE",
                "router_dhcp_disabled": False,
            },
        )
    assert error.value.error == {
        "code": "CONFIRMATION_REQUIRED",
        "details": {"resource_id": "dhcpv4", "reason_code": "CONFIRM_ROUTER_DHCP_DISABLED"},
    }
    assert scenario.journal.work() is None


def test_dhcp_receipt_keeps_start_and_rollback_failures(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrollment = LanEnrollment("lan0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    settings = dhcpv4.Settings("lan0", "192.0.2.100", "192.0.2.120", ["192.0.2.53"], 600, {})
    monkeypatch.setattr(scenario.host.gateway, "read", lambda: ("GATEWAY", enrollment))
    monkeypatch.setattr(dhcpv4.DHCP, "enrollment", lambda _self: enrollment)
    monkeypatch.setattr(dhcpv4.DHCP, "saved", lambda _self: settings)
    monkeypatch.setattr(dhcpv4.DHCP, "active", lambda _self: False)
    monkeypatch.setattr(
        netplan_host.Preparation, "require_static_for_dhcp", lambda _self, _interface: None
    )
    monkeypatch.setattr(dhcpv4, "DNSMASQ", str(scenario.source))
    monkeypatch.setattr(dhcpv4, "check_conflicts", lambda _interface: None)

    def fail(_self: dhcpv4.DHCP, _settings: dhcpv4.Settings, *, confirmed: bool) -> Object:
        assert confirmed
        raise dhcpv4.DHCPServiceError(
            "DHCPV4_LISTENER_UNVERIFIED",
            "Internal test details",
            rollback_reason_code="DHCPV4_UNIT_RESTORE_FAILED",
        )

    monkeypatch.setattr(dhcpv4.DHCP, "enable", fail)
    context = "synthetic_session"
    scenario.enqueue(
        "network.prepare",
        session_context=context,
        change={"kind": "DHCPV4", "action": "ENABLE", "router_dhcp_disabled": True},
    )
    plan = scenario.execute_next()["result"]
    scenario.enqueue(
        "network.apply", plan_id=plan["plan_id"], confirm=True, session_context=context
    )
    result = scenario.execute_next()
    assert result["state"] == "FAILED"
    assert result["error"] == {
        "code": "APPLY_FAILED",
        "details": {
            "resource_id": "dhcpv4",
            "reason_code": "DHCPV4_LISTENER_UNVERIFIED",
            "rollback_reason_code": "DHCPV4_UNIT_RESTORE_FAILED",
        },
    }


def test_host_preparation_admission_keeps_session_binding_and_idempotency(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = "synthetic_session"
    values = {
        "interface": "end0",
        "address": "192.0.2.2",
        "prefix": 24,
        "gateway": "192.0.2.1",
        "dns": ["192.0.2.53"],
        "pool_start": "192.0.2.100",
        "pool_end": "192.0.2.120",
    }
    calls: list[str] = []

    def queue(
        _self: netplan_host.Preparation,
        plan: Object,
        operation: str,
        *,
        boundary: Callable[[], None],
    ) -> Object:
        boundary()
        assert plan["values"] == values
        calls.append(operation)
        return {"state": "QUEUED"}

    monkeypatch.setattr(netplan_host.Preparation, "plan", lambda _self, v: {"values": v})
    monkeypatch.setattr(netplan_host.Preparation, "queue", queue)
    scenario.enqueue(
        "network.prepare",
        session_context=context,
        change={"kind": "DHCPV4_HOST", "action": "PREPARE", "values": values},
    )
    result = scenario.execute_next()["result"]
    assert result["change"] == {"kind": "DHCPV4_HOST", "action": "PREPARE", "values": values}
    assert not calls
    with pytest.raises(APIError):
        scenario.enqueue(
            "network.apply",
            plan_id=result["plan_id"],
            confirm=True,
            session_context="other_session",
        )
    args = {
        "plan_id": result["plan_id"],
        "confirm": True,
        "session_context": context,
        "idempotency_key": uuid7(),
        "expected_revision": result["expected_revision"],
    }
    operation = scenario.enqueue("network.apply", **args)
    assert scenario.execute_next()["result"] == {"host_preparation_state": "QUEUED"}
    assert scenario.enqueue("network.apply", **args) == operation
    assert calls == [operation]
    with pytest.raises(APIError) as error:
        scenario.enqueue(
            "network.prepare",
            session_context=context,
            change={"kind": "DHCPV4_HOST", "action": "RESTORE", "router_dhcp_restored": False},
        )
    assert error.value.error["details"]["reason_code"] == "RESTORE_ROUTER_DHCP_FIRST"


@pytest.mark.parametrize("failure", ["validation", "start", "health"])
@pytest.mark.parametrize("mode", ["TEST", "GATEWAY"])
def test_01_idle_start_failure_never_retries(scenario: Scenario, failure: str, mode: str) -> None:
    scenario.gateway_mode().current = mode
    scenario.host.fail = failure
    job = scenario.enqueue("runtime.start")
    receipt = scenario.execute_next()
    assert receipt["state"] == "FAILED"
    assert receipt["error"]["code"] == (
        "VALIDATION_FAILED" if failure == "validation" else "APPLY_FAILED"
    )
    assert scenario.journal.snapshot()["generation"] is None
    assert scenario.host.verified_stopped()
    starts = list(scenario.host.launches)
    reboot = Scenario(scenario.host)
    reboot.recover()
    assert reboot.reconcile() == "stopped"
    assert reboot.host.launches == starts
    assert reboot.journal.operation(job)["state"] == "FAILED"
    assert reboot.runtime_receipt(None)["protection"]["value"] == (
        "GUARDED" if mode == "GATEWAY" else "OFF"
    )
    reboot.enqueue("runtime.start")
    assert reboot.execute_next()["state"] == "SUCCEEDED"


@pytest.mark.parametrize("unverified", [False, True])
def test_02_interrupted_start_is_cleaned(scenario: Scenario, unverified: bool) -> None:
    class Crash(BaseException):
        pass

    def crash() -> None:
        raise Crash

    scenario.host.resume_at_launch = crash
    job = scenario.enqueue("runtime.start")
    with pytest.raises(Crash):
        scenario.execute_next()
    assert scenario.host.process and scenario.journal.snapshot()["generation"] is None
    scenario.host.unverified = unverified
    reboot = Scenario(scenario.host)
    reboot.recover()
    receipt = reboot.journal.operation(job)
    assert receipt["state"] == ("UNKNOWN" if unverified else "FAILED")
    assert receipt["error"]["code"] == ("RECOVERY_REQUIRED" if unverified else "START_INTERRUPTED")
    assert reboot.journal.snapshot()["generation"] is None
    assert len(reboot.host.launches) == 1
    if unverified:
        with pytest.raises(APIError, match="RECOVERY_REQUIRED"):
            reboot.enqueue("runtime.start")


def test_03_lost_start_reply_returns_original_receipt(scenario: Scenario) -> None:
    params = {"expected_revision": scenario.revision(), "idempotency_key": uuid7()}
    job = scenario.enqueue("runtime.start", **params)
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    assert Scenario(scenario.host).enqueue("runtime.start", **params) == job
    assert len(scenario.host.launches) == 1
    assert scenario.journal.snapshot()["generation"] == generation(scenario.host.candidate)


@pytest.mark.parametrize("revoked", [False, True])
def test_04_restart_restores_only_committed_approved_generation(
    scenario: Scenario, revoked: bool
) -> None:
    scenario.enqueue("runtime.start")
    scenario.execute_next()
    if revoked:
        scenario.host.candidate = b'{"test":"changed"}'
    scenario.host.fail = "health"
    scenario.enqueue("runtime.restart")
    receipt = scenario.execute_next()
    assert receipt["state"] == "FAILED"
    assert receipt["recovery"] == ("NONE" if revoked else "PREVIOUS_APPROVED")
    assert len(scenario.host.launches) == (2 if revoked else 3)
    assert (scenario.journal.snapshot()["generation"] is None) is revoked


def test_05_stop_fence_survives_saturation_and_restart(scenario: Scenario) -> None:
    scenario.journal.ordinary = 9
    running = scenario.enqueue("runtime.start")
    original = scenario.journal.work()
    assert original is not None
    earlier = [scenario.enqueue("runtime.start") for _ in range(8)]
    with pytest.raises(APIError, match="NATIVE_BUSY") as busy:
        scenario.enqueue("runtime.start")
    assert busy.value.error["retry_after_ms"] == 1000
    stop_key = uuid7()

    class Crash(BaseException):
        pass

    def admit_and_crash() -> None:
        stop = scenario.enqueue("runtime.stop", idempotency_key=stop_key)
        assert scenario.enqueue("runtime.stop", idempotency_key=stop_key) == stop
        with pytest.raises(APIError, match="STOP_PENDING") as rejected:
            scenario.enqueue("runtime.stop")
        assert rejected.value.error["details"]["operation_id"] == stop
        raise Crash

    scenario.host.resume_at_launch = admit_and_crash
    with pytest.raises(Crash):
        scenario.execute(original)
    reboot = Scenario(scenario.host)
    reboot.recover()
    assert reboot.journal.operation(running)["state"] in {"FAILED", "SUPERSEDED"}
    assert all(reboot.journal.operation(job)["state"] == "SUPERSEDED" for job in earlier)
    assert reboot.execute_next()["operation"] == "runtime.stop"
    stop = reboot.enqueue("runtime.stop", idempotency_key=stop_key)
    assert reboot.journal.operation(stop)["state"] == "SUCCEEDED"
    assert reboot.host.verified_stopped()
    assert len(reboot.host.launches) == 1


def test_06_retained_stop_receipt_blocks_new_launch_until_expiry(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    finished = 1_800_000_000.0
    now = finished
    monkeypatch.setattr(management_journal, "time", SimpleNamespace(time=lambda: now))
    monkeypatch.setattr(management_cli, "time", SimpleNamespace(time_ns=lambda: int(now * 10**9)))
    scenario.journal.stops = 1
    key = uuid7()
    stop = scenario.enqueue("runtime.stop", idempotency_key=key)
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    expiry = finished + DAY + KEY_SKEW
    now = finished + DAY
    for method in ("runtime.start", "runtime.restart", "runtime.stop"):
        with pytest.raises(APIError, match="STOP_RESERVE_EXHAUSTED") as exhausted:
            scenario.enqueue(method)
        assert exhausted.value.error == {
            "code": "STOP_RESERVE_EXHAUSTED",
            "details": {"retry_at": timestamp(expiry + 0.001)},
            "retry_after_ms": KEY_SKEW * 1000 + 1,
        }
    now = expiry
    with pytest.raises(APIError, match="STOP_RESERVE_EXHAUSTED") as exhausted:
        scenario.enqueue("runtime.start")
    assert exhausted.value.error["retry_after_ms"] == 1
    assert scenario.enqueue("runtime.stop", idempotency_key=key) == stop
    assert scenario.journal.operation(stop)["state"] == "SUCCEEDED"
    now = expiry + 0.001
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    with pytest.raises(APIError, match="NOT_FOUND"):
        scenario.journal.operation(stop)
    with pytest.raises(APIError, match="IDEMPOTENCY_WINDOW_EXPIRED"):
        scenario.enqueue("runtime.stop", idempotency_key=key)


def test_upgrade_keeps_eight_stop_receipts_and_restores_start(scenario: Scenario) -> None:
    scenario.journal.stops = 8
    retained = {}
    for _ in range(8):
        key = uuid7()
        stop = scenario.enqueue("runtime.stop", idempotency_key=key)
        receipt = scenario.execute_next()
        assert receipt["state"] == "SUCCEEDED"
        assert receipt["operation_id"] == stop
        retained[key] = receipt
    with pytest.raises(APIError, match="STOP_RESERVE_EXHAUSTED"):
        scenario.enqueue("runtime.start")

    upgraded = Scenario(scenario.host)
    upgraded.journal.ordinary = 9
    start = upgraded.enqueue("runtime.start")
    assert upgraded.execute_next()["state"] == "SUCCEEDED"
    assert upgraded.journal.operation(start)["state"] == "SUCCEEDED"
    assert upgraded.host.ready_now()

    change = {"action": "ADD", "rule": RULE}
    queued = [upgraded.enqueue("routing.validate", change=change) for _ in range(8)]
    with pytest.raises(APIError, match="NATIVE_BUSY"):
        upgraded.enqueue("routing.validate", change=change)
    stop = upgraded.enqueue("runtime.stop")
    assert upgraded.execute_next()["operation_id"] == stop
    assert upgraded.journal.operation(stop)["state"] == "SUCCEEDED"
    assert upgraded.host.verified_stopped()
    assert all(upgraded.journal.operation(job)["state"] == "PENDING" for job in queued)
    for key, receipt in retained.items():
        job = upgraded.enqueue("runtime.stop", idempotency_key=key)
        assert upgraded.journal.operation(job) == receipt


@pytest.mark.parametrize("busy", ["active", "starting", "unverified"])
def test_07_enroll_requires_verified_stopped_twice(scenario: Scenario, busy: str) -> None:
    context = "synthetic_context"
    if busy == "starting":
        start = scenario.enqueue("runtime.start")
    scenario.host.process = busy == "active"
    scenario.host.unverified = busy == "unverified"
    scenario.enqueue("mode.prepare", **MODE, session_context=context)
    if busy == "starting":
        # Execute the plan before the durable pending launch to exercise the recheck.
        with scenario.journal.transaction() as db:
            entry = db.execute("SELECT * FROM jobs WHERE method='mode.prepare'").fetchone()
        scenario.execute(entry)
        assert scenario.journal.operation(entry["id"])["error"]["code"] == "RUNTIME_NOT_STOPPED"
        with scenario.journal.transaction() as db:
            db.execute("UPDATE jobs SET state='SUPERSEDED' WHERE id=?", (start,))
    else:
        assert scenario.execute_next()["error"]["code"] == "RUNTIME_NOT_STOPPED"
    scenario.host.process = scenario.host.unverified = False
    scenario.enqueue("mode.prepare", **MODE, session_context=context)
    plan = scenario.execute_next()["result"]
    scenario.enqueue(
        "mode.set", plan_id=plan["plan_id"], confirm="GATEWAY", session_context=context
    )
    scenario.host.unverified = True
    assert scenario.execute_next()["error"]["code"] == "RUNTIME_NOT_STOPPED"
    assert scenario.gateway_mode().mode() == "TEST"
    scenario.host.unverified = False
    scenario.enqueue("mode.prepare", **MODE, session_context=context)
    plan = scenario.execute_next()["result"]
    scenario.enqueue(
        "mode.set", plan_id=plan["plan_id"], confirm="GATEWAY", session_context=context
    )
    assert scenario.execute_next()["result"]["protection"]["value"] == "GUARDED"
    assert scenario.host.verified_stopped() and not scenario.gateway_mode().admitted
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["result"]["protection"]["value"] == "INTERCEPTING"


@pytest.mark.parametrize(
    ("output", "reason"),
    [
        (
            b"Failed to start: main: failed to create server > app/router: duplicate ruleTag fixture",
            "XRAY_DUPLICATE_RULE_TAG",
        ),
        (b"Private failure at https://fixture.example.invalid", "XRAY_CONFIG_REJECTED"),
    ],
)
def test_lan_plan_stores_only_sanitized_xray_failure(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, output: bytes, reason: str
) -> None:
    def reject(_: bytes) -> None:
        raise XrayConfigRejected(output)

    monkeypatch.setattr(scenario.host, "validate", reject)
    scenario.enqueue(
        "mode.prepare",
        target="GATEWAY",
        lan_gateway={"interface": "lan0", "upstream_ipv4": "192.0.2.1"},
        session_context="synthetic_context",
    )
    receipt = scenario.execute_next()
    assert receipt["state"] == "FAILED"
    assert receipt["error"] == {"code": "VALIDATION_FAILED", "details": {"reason_code": reason}}
    with scenario.journal.transaction(write=False) as db:
        assert db.execute("SELECT 1 FROM plans").fetchone() is None
    assert scenario.gateway_mode().mode() == "TEST"


def test_09_routing_import_is_independently_validated_and_atomic(scenario: Scenario) -> None:
    def change(rule: Object) -> Object:
        return {"action": "IMPORT_REPLACE", "format_version": 1, "rules": [rule]}

    stale = scenario.revision()
    scenario.enqueue("routing.update", change=change(RULE))
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    committed = scenario.source.read_bytes()
    new = {**RULE, "name": "Replacement", "value": "replacement.invalid"}
    scenario.enqueue("routing.validate", change=change(new))
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    scenario.enqueue("routing.update", change=change({**new, "kind": "ip", "value": "invalid"}))
    assert scenario.execute_next()["error"]["code"] == "VALIDATION_FAILED"
    assert scenario.source.read_bytes() == committed
    with pytest.raises(APIError, match="REVISION_CONFLICT"):
        scenario.enqueue("routing.update", change=change(new), expected_revision=stale)
    assert scenario.source.read_bytes() == committed
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    scenario.host.fail = "health"
    scenario.enqueue("routing.update", change=change(new))
    assert scenario.execute_next()["recovery"] == "PREVIOUS_APPROVED"
    assert scenario.source.read_bytes() == committed


def test_subscription_command_stages_only_outside_the_journal(scenario: Scenario) -> None:
    url = "https://subscription.example.invalid/path"
    secret = "synthetic-only-bearer"
    job = scenario.enqueue(
        "subscriptions.create",
        url=url,
        provider="generic",
        credential={"action": "REPLACE", "token": secret},
    )
    for protected in (url, secret):
        assert protected.encode() not in scenario.journal.path.read_bytes()
        assert protected.encode() in scenario.journal.secret_input.read_bytes()
    result = scenario.execute_next()
    assert result["state"] == "SUCCEEDED", result
    identifier = result["result"]["subscription_id"]
    assert not scenario.journal.secret_input.exists()
    public = scenario.submit(1001, "subscriptions.list", {})
    assert isinstance(public, dict)
    assert public["items"][0]["subscription_id"] == identifier
    assert (
        url not in str(public)
        and secret not in str(public)
        and secret not in str(scenario.journal.operation(job))
    )


@pytest.mark.parametrize("method", ["runtime.start", "runtime.stop", "runtime.restart"])
def test_unregistered_runtime_has_no_admission_receipt(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    monkeypatch.setattr(scenario.host, "registered", lambda: False)
    with pytest.raises(APIError, match="CAPABILITY_UNAVAILABLE") as rejected:
        scenario.enqueue(method)
    assert rejected.value.error["details"]["reason_code"] == "HOST_SETUP_REQUIRED"
    assert not scenario.pending() and scenario.journal.snapshot()["recovery"] == 0
    caps = scenario.submit(1001, "capabilities.list", {})
    assert isinstance(caps, list)
    cap = next(entry for entry in caps if entry["id"] == method)
    assert cap["availability"] == "UNAVAILABLE" and cap["reason_code"] == "HOST_SETUP_REQUIRED"


def test_recovery_recognizes_commit_after_entitlement_expiry(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = 100
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: clock))
    data = empty_state()
    sub = new_subscription(None, "https://subscription.example.invalid/", "generic", 3600, 60)
    sub.update(raw="[]", authorized_at=100, status="ready")
    data["subscriptions"]["fixture"] = sub
    scenario.source.write_bytes(canonical(data))
    assert scenario.snapshot()["subscriptions"][0]["usable"]

    class PowerLoss(BaseException):
        pass

    worker = scenario.worker

    def interrupt_commit(request: Object) -> object:
        result = worker(request)
        if request["command"] == "commit":
            raise PowerLoss
        return result

    monkeypatch.setattr(scenario, "worker", interrupt_commit)
    job = scenario.enqueue("routing.update", change={"action": "ADD", "rule": RULE})
    with pytest.raises(PowerLoss):
        scenario.execute_next()
    assert scenario.snapshot()["rules"]
    old_material = scenario.snapshot()["material"]
    committed = scenario.commit_id()
    clock = 161
    reboot = Scenario(scenario.host)
    assert reboot.snapshot()["material"] != old_material
    assert reboot.commit_id() == committed
    reboot.recover()
    assert reboot.journal.operation(job)["state"] == "SUCCEEDED"


def test_slow_mode_validation_cannot_publish_plan(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0.0
    monkeypatch.setattr("agent.kvazar_agent.management.time.monotonic", lambda: now)

    def validate(_: bytes) -> None:
        nonlocal now
        now = 31.0

    monkeypatch.setattr(scenario.host, "validate", validate)
    scenario.enqueue("mode.prepare", **MODE, session_context="fixture")
    assert scenario.execute_next()["error"]["code"] == "OUTCOME_UNKNOWN"
    with scenario.journal.transaction(write=False) as db:
        assert db.execute("SELECT id FROM plans").fetchone() is None


@pytest.mark.parametrize("accept_stop", [False, True])
def test_direct_waits_at_safe_boundary_before_releasing_guard(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    accept_stop: bool,
) -> None:
    now = 0.0
    network = scenario.gateway_mode()
    network.current = "GATEWAY"
    monkeypatch.setattr("agent.kvazar_agent.management.time.monotonic", lambda: now)
    scenario.enqueue("mode.prepare", target="DIRECT", session_context="fixture")
    plan = scenario.execute_next()["result"]
    scenario.enqueue(
        "mode.set", plan_id=plan["plan_id"], confirm="DIRECT", session_context="fixture"
    )
    stop_id = None
    quiesce = scenario.host.management_stop

    def finish_phase() -> None:
        nonlocal now, stop_id
        quiesce()
        if accept_stop and stop_id is None:
            stop_id = scenario.enqueue("runtime.stop")
        now = 181.0

    monkeypatch.setattr(scenario.host, "management_stop", finish_phase)
    receipt = scenario.execute_next()
    assert receipt["error"]["code"] == ("SUPERSEDED" if accept_stop else "OUTCOME_UNKNOWN")
    assert network.mode() == "GATEWAY" and network.protection(False) == "guarded"
    if accept_stop:
        assert scenario.execute_next()["operation_id"] == stop_id


@pytest.mark.parametrize("accept_stop", [False, True])
def test_resource_prepare_yields_before_commit(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    accept_stop: bool,
) -> None:
    now = 0.0
    stop_id = None
    monkeypatch.setattr("agent.kvazar_agent.management.time.monotonic", lambda: now)
    worker = scenario.worker

    def slow_worker(request: Object) -> object:
        nonlocal now, stop_id
        result = worker(request)
        if request["command"] == "subscription":
            if accept_stop:
                stop_id = scenario.enqueue("runtime.stop")
                assert scenario.journal.operation(stop_id)["state"] == "PENDING"
            now = 181.0
        return result

    monkeypatch.setattr(scenario, "worker", slow_worker)
    scenario.enqueue("subscriptions.create", url="https://subscription.example.invalid/")
    scenario.enqueue("routing.update", change={"action": "ADD", "rule": RULE})
    receipt = scenario.execute_next()
    assert receipt["error"]["code"] == ("SUPERSEDED" if accept_stop else "OUTCOME_UNKNOWN")
    assert scenario.snapshot()["subscriptions"] == []
    assert not scenario.source.with_name(".gateway-next.json").exists()
    if accept_stop:
        assert scenario.execute_next()["operation_id"] == stop_id


def test_incompatible_gateway_is_not_ready_and_reconcile_closes_admission(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    network = scenario.gateway_mode()
    network.current = "GATEWAY"
    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"

    def conflict() -> None:
        raise GatewayError("Conflicting host nftables hook")

    monkeypatch.setattr(network, "check_environment", conflict)
    monkeypatch.setattr(network, "protection", lambda _: "unverified")
    status = scenario.status()
    assert (
        status["runtime"]["value"] == "DEGRADED" and status["protection"]["value"] == "UNVERIFIED"
    )
    assert scenario.reconcile() == "unverified"
    assert not network.admitted and scenario.host.verified_stopped()
