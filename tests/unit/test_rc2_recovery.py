"""Controller regressions with no host or network mutations."""

import os
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_management_acceptance import Scenario

from agent.kvazar_agent import (
    config,
    dhcpv4,
    gateway,
    management,
    management_cli,
    netplan_host,
    runtime,
)
from agent.kvazar_agent.model import GatewayError, Object, obj
from scripts import watchdog

pytest_plugins = ["test_management_acceptance"]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    value = SimpleNamespace(now=1798171200.0)
    monkeypatch.setattr(
        management,
        "time",
        SimpleNamespace(time=lambda: value.now, monotonic=lambda: value.now - 1798100000),
    )
    return value


def tick(c: Scenario, mp: pytest.MonkeyPatch) -> str:
    mp.setattr(c.host, "recover_artifact", lambda: False)
    mp.setattr(c.host, "require_units_for_mutation", lambda: None)
    mp.setattr(management_cli, "Controller", lambda _: c)
    return str(
        obj(management_cli.dispatch_managed(c.host, {"command": "tick"}, lambda *_: None))[
            "runtime"
        ]
    )


def started(c: Scenario) -> None:
    c.gateway_mode().current = "GATEWAY"
    c.enqueue("runtime.start")
    assert c.execute_next()["state"] == "SUCCEEDED"


@pytest.mark.parametrize("paused", [True, False])
@pytest.mark.parametrize("stop", [True, False])
def test_link_loss_survives_controller_recreation(
    scenario: Scenario,
    clock: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    paused: bool,
    stop: bool,
) -> None:
    c = scenario
    started(c)
    if paused:
        c.host.pause_intent.write_bytes(b"paused\n")
    network = c.gateway_mode()
    with monkeypatch.context() as mp:
        mp.setattr(
            network, "check_environment", Mock(side_effect=gateway.LinkUnavailable("NO_CARRIER"))
        )
        for _ in range(4):
            tick(c, mp)
            assert not network.admitted and not c.host.process
            assert c.journal.snapshot()["generation"]
            assert c.host.vpn_paused() == paused
            assert c.status()["recovery"]["value"]["phase"] == "WAIT_NETWORK"
            clock.now += 30
    if stop:
        c.enqueue("runtime.stop")
    clock.now += 12
    reboot = Scenario(c.host)
    tick(reboot, monkeypatch)
    assert c.host.process is not stop and network.admitted is not stop
    assert c.host.vpn_paused() == (paused and not stop)
    assert len(c.host.launches) == (1 if stop else 2)


def test_failed_daily_restart_recovers_in_a_later_tick(
    scenario: Scenario, clock: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    clock.now -= 60
    import time

    schedule = {"timezone": "UTC", "times": [time.strftime("%H:%M", time.gmtime(clock.now + 60))]}
    c.enqueue("runtime.maintenance.set", daily_schedule=schedule)
    c.execute_next()
    started(c)
    monkeypatch.setattr(c.host, "xray_uptime", lambda: 3600.0)
    c.host.fail = "health"
    clock.now += 60
    tick(c, monkeypatch)
    assert len(c.host.launches) == 2 and not c.host.process
    assert c.journal.snapshot()["generation"]
    assert c.status()["recovery"]["value"]["attempts"] == 1
    tick(c, monkeypatch)
    assert len(c.host.launches) == 2
    clock.now += 126
    assert tick(Scenario(c.host), monkeypatch) == "ready"
    assert c.status()["recovery"]["value"]["outcome"] == "RECOVERED"
    c.enqueue("runtime.maintenance.set", daily_schedule=schedule)
    c.execute_next()
    tick(c, monkeypatch)
    assert len(c.host.launches) == 3


def test_no_retry_storm_and_no_replay_after_stop(
    scenario: Scenario, clock: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    started(c)
    c.host.process = False
    for _ in range(28):
        c.host.fail = "health"
        tick(Scenario(c.host), monkeypatch)
        clock.now += 30
    assert len(c.host.launches) == 6
    assert c.status()["recovery"]["value"]["phase"] == "NEEDS_OPERATOR"
    c.enqueue("runtime.stop")
    clock.now += 950
    c.host.fail = None
    tick(Scenario(c.host), monkeypatch)
    assert not c.host.process and not c.journal.snapshot()["generation"]


def test_no_carrier_is_transient_but_wrong_router_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    link: Object = {
        "link_type": "ether",
        "address": "02:00:00:00:00:03",
        "flags": ["UP", "NO-CARRIER"],
        "addr_info": [{"family": "inet", "scope": "global", "local": "192.0.2.2", "prefixlen": 24}],
    }
    route: Object = {"gateway": "192.0.2.1", "dev": "lan0", "flags": ["linkdown"]}
    monkeypatch.setattr(gateway, "rows", lambda *a: [route if "route" in a else link])
    with pytest.raises(gateway.LinkUnavailable):
        gateway.lan_interface("lan0", "192.0.2.1")
    link["flags"] = ["UP", "LOWER_UP"]
    route.update(gateway="192.0.2.2", flags=[])
    with pytest.raises(GatewayError) as failure:
        gateway.lan_interface("lan0", "192.0.2.1")
    assert not isinstance(failure.value, gateway.LinkUnavailable)


@pytest.mark.parametrize("sustained", [False, True])
def test_local_dns_requires_two_samples(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, clock: SimpleNamespace, sustained: bool
) -> None:
    c = scenario
    started(c)
    probe = Mock(return_value=False)
    monkeypatch.setattr(c.host, "check_lan_dns", probe)
    tick(c, monkeypatch)
    assert c.host.process and c.gateway_mode().closed()
    assert c.incident().data["reason"] == "LAN_DNS_UNREADY"
    clock.now += 30
    probe.return_value = not sustained
    tick(c, monkeypatch)
    assert c.gateway_mode().admitted and c.host.process
    assert len(c.host.launches) == (2 if sustained else 1)
    assert c.incident().data["outcome"] == "RECOVERED"


def test_reboot_budget_and_test_mode(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, clock: SimpleNamespace
) -> None:
    c = scenario
    c.enqueue("runtime.start")
    c.execute_next()
    c.host.process = False
    c.host.fail = "health"
    tick(c, monkeypatch)
    assert len(c.host.launches) == 2
    c.boot = "next"
    for seconds in (0, 15, 14):
        clock.now += seconds
        tick(c, monkeypatch)
        assert not c.host.process
    clock.now += 1
    assert tick(c, monkeypatch) == "ready" and len(c.host.launches) == 3
    assert c.gateway_mode().current == "TEST"


def test_failed_explicit_restart_preserves_only_existing_intent(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    started(c)
    with monkeypatch.context() as mp:
        mp.setattr(
            c.gateway_mode(),
            "check_environment",
            Mock(side_effect=gateway.LinkUnavailable("NO_ROUTE")),
        )
        c.enqueue("runtime.restart")
        assert c.execute_next()["state"] == "FAILED"
        assert not c.host.process and c.journal.snapshot()["generation"]
    assert tick(c, monkeypatch) == "ready"


def test_maintenance_still_enforces_approval(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    started(c)
    c.host.process = False
    monkeypatch.setattr(netplan_host.Preparation, "read", lambda _: {"state": "VERIFYING_RECOVERY"})
    assert tick(c, monkeypatch) == "maintenance"
    assert c.journal.snapshot()["generation"] and c.gateway_mode().closed()
    c.host.candidate = b'{"test":"revoked"}'
    tick(c, monkeypatch)
    assert not c.journal.snapshot()["generation"] and not c.host.process
    assert c.incident().data["phase"] == "NEEDS_OPERATOR"


@pytest.mark.parametrize(
    "timer,enabled,service,expected",
    [
        (b"inactive", b"enabled", b"inactive", runtime.TIMER),
        (b"active", b"enabled", b"failed", runtime.REFRESH),
        (b"inactive", b"disabled", b"inactive", None),
        (b"inactive", b"masked", b"inactive", None),
        (b"inactive", b"enabled", b"activating", None),
    ],
)
def test_independent_observer(
    scenario: Scenario,
    monkeypatch: pytest.MonkeyPatch,
    timer: bytes,
    enabled: bytes,
    service: bytes,
    expected: str | None,
) -> None:
    host = scenario.host
    monkeypatch.setattr(host, "units_safe", lambda: None)
    monkeypatch.setattr(host, "registered", lambda: True)
    control = Mock()
    monkeypatch.setattr(host, "control", control)
    monkeypatch.setattr(
        host,
        "unit_properties",
        lambda name, *keys: (
            {b"ActiveState": timer, b"UnitFileState": enabled}
            if name == runtime.TIMER
            else {b"ActiveState": service}
        ),
    )
    now = SimpleNamespace(monotonic=lambda: 1000.0)
    monkeypatch.setattr(runtime, "time", now)
    host.mark_tick()
    assert host.controller_health()["controller"] == "RUNNING"
    now.monotonic = lambda: 1200.0
    assert host.controller_health()["controller"] == "DEGRADED"
    host.pending.touch()
    host.watch_controller()
    control.assert_not_called()
    host.pending.unlink()
    host.watch_controller()
    host.watch_controller()
    if expected:
        control.assert_called_once_with("start", "--no-block", expected)
    else:
        control.assert_not_called()
    if service == b"activating":
        assert host.controller_health()["observer"] == "STALLED"


def test_dhcp_conflict_blocks_relaunch(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, clock: SimpleNamespace
) -> None:
    c = scenario
    service = dhcpv4.DHCP(c.host)
    service.path.mkdir()
    service.intent.touch()
    monkeypatch.setattr(dhcpv4.DHCP, "active", lambda _: False)
    service.conflict.touch()
    control = Mock()
    monkeypatch.setattr(c.host, "control", control)
    for _ in range(3):
        c.supervise_dhcp()
        clock.now += 950
    control.assert_not_called()
    assert c.incident("DHCP").data["reason"] == "DHCP_CONFLICT"


def test_probe_accepts_only_exact_local_rule() -> None:
    lan = gateway.LanEnrollment(
        "end0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {}, True
    )
    rule = {**gateway.probe_rule(lan), "handle": 42}
    assert gateway.probe_handle([{"rule": rule}], lan) == 42
    rule["expr"].pop(0)
    assert gateway.probe_handle([{"rule": rule}], lan) is None


def test_stop_after_recovery_launch_prevents_admission(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    started(c)
    c.host.process = False

    def stop() -> None:
        c.enqueue("runtime.stop")

    c.host.resume_at_launch = stop
    with pytest.raises(GatewayError, match="STOP_PENDING|SUPERSEDED"):
        tick(c, monkeypatch)
    assert c.gateway_mode().closed() and not c.host.process
    assert tick(Scenario(c.host), monkeypatch) == "stopped"
    assert not c.journal.snapshot()["generation"] and len(c.host.launches) == 2


def test_exit_immediately_after_launch_does_not_clear_intent(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, clock: SimpleNamespace
) -> None:
    c = scenario
    started(c)
    c.host.process = False
    c.host.resume_at_launch = lambda: setattr(c.host, "process", False)
    tick(c, monkeypatch)
    assert c.gateway_mode().closed() and c.journal.snapshot()["generation"]
    assert c.incident().data["reason"] == "READINESS_FAILED"
    c.host.resume_at_launch = None
    clock.now += 30
    assert tick(c, monkeypatch) == "ready"


def test_interrupted_restart_during_slow_boot(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = scenario
    started(c)
    job = c.enqueue("runtime.restart")
    assert c.journal.work() is not None
    with monkeypatch.context() as mp:
        mp.setattr(
            c.gateway_mode(),
            "check_environment",
            Mock(side_effect=gateway.LinkUnavailable("NO_ADDRESS")),
        )
        Scenario(c.host).recover()
    assert c.journal.operation(job)["error"]["code"] == "START_INTERRUPTED"
    assert c.journal.snapshot()["generation"] and c.gateway_mode().closed()
    assert tick(Scenario(c.host), monkeypatch) == "ready"


@pytest.mark.parametrize("enabled", [False, True])
def test_forwarding_needs_enabled_unit_and_next_tick_readback(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    c = scenario
    lan = gateway.LanEnrollment(
        "end0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {}, True
    )
    monkeypatch.setattr(c.gateway_mode(), "read", lambda: ("GATEWAY", lan))
    monkeypatch.setattr(management, "forwarding", lambda _: False)
    monkeypatch.setattr(management, "nft_inventory", list)
    monkeypatch.setattr(management, "verified_table", lambda *_: {})
    monkeypatch.setattr(
        c.host,
        "unit_properties",
        lambda *_: {
            b"UnitFileState": b"enabled" if enabled else b"disabled",
            b"ActiveState": b"failed",
        },
    )
    control = Mock()
    monkeypatch.setattr(c.host, "control", control)
    c.supervise_forwarding()
    c.supervise_forwarding()
    if enabled:
        control.assert_called_once_with("start", "--no-block", runtime.LAN_FORWARDING)
        monkeypatch.setattr(management, "forwarding", lambda _: True)
        c.supervise_forwarding()
        assert c.recovery_view(False)["forwarding"]["outcome"] == "RECOVERED"
    else:
        control.assert_not_called()


@pytest.mark.parametrize("enabled", [b"enabled", b"linked", b"disabled"])
def test_dhcp_recovery_waits_for_local_dns(
    scenario: Scenario, monkeypatch: pytest.MonkeyPatch, enabled: bytes
) -> None:
    c = scenario
    service = dhcpv4.DHCP(c.host)
    service.path.mkdir()
    service.intent.touch()
    monkeypatch.setattr(c.host, "unit_properties", lambda *_: {b"UnitFileState": enabled})
    monkeypatch.setattr(dhcpv4.DHCP, "active", lambda _: False)
    monkeypatch.setattr(dhcpv4.DHCP, "enrollment", Mock())
    monkeypatch.setattr(dhcpv4.DHCP, "intent_settings", Mock())
    monkeypatch.setattr(dhcpv4.DHCP, "wait_for_listener", Mock())
    dns = Mock(side_effect=dhcpv4.LANResolverUnavailable())
    monkeypatch.setattr(dhcpv4.DHCP, "require_lan_dns", dns)
    control = Mock()
    monkeypatch.setattr(c.host, "control", control)
    c.supervise_dhcp()
    control.assert_not_called()
    dns.side_effect = None
    c.supervise_dhcp()
    if enabled == b"enabled":
        control.assert_called_once_with("start", runtime.DHCPV4)
        assert c.incident("DHCP").data["outcome"] == "RECOVERED"
    else:
        control.assert_not_called()


def test_resolver_temporary_failure_is_distinct_from_denial() -> None:
    with pytest.raises(config.ResolverUnavailable):
        config.checked_addresses(
            "node.example.invalid", Mock(side_effect=socket.gaierror(socket.EAI_AGAIN, "fixture"))
        )
    with pytest.raises(GatewayError) as rejected:
        config.checked_addresses("node.example.invalid", lambda _: ["127.0.0.1"])
    assert not isinstance(rejected.value, config.ResolverUnavailable)


@pytest.mark.skipif(
    os.name != "posix" or getattr(os, "geteuid", lambda: 1)() != 0,
    reason="Root-owned disposable units",
)
def test_observer_install_remove_and_partial_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def ctl(*args: str) -> str:
        calls.append(args)
        if args[0] == "show" and args[2] == "FragmentPath" and (tmp_path / args[-1]).exists():
            return str(tmp_path / args[-1])
        return ""

    monkeypatch.setattr(watchdog, "systemctl", ctl)
    monkeypatch.setattr(runtime.Runtime, "units_safe", Mock())
    monkeypatch.setattr(subprocess, "run", Mock())
    watchdog.manage(True, tmp_path)
    watchdog.manage(True, tmp_path)
    assert ("enable", "--now", watchdog.TIMER) in calls
    watchdog.manage(False, tmp_path)
    assert not list(tmp_path.iterdir())

    def fail(*args: str) -> str:
        if args[0] == "enable":
            raise RuntimeError("Injected failure")
        return ctl(*args)

    monkeypatch.setattr(watchdog, "systemctl", fail)
    with pytest.raises(RuntimeError, match="Injected failure"):
        watchdog.manage(True, tmp_path)
    assert not list(tmp_path.iterdir())
    alien = tmp_path / watchdog.TIMER
    alien.write_bytes(b"unknown")
    with pytest.raises(RuntimeError, match="Unexpected"):
        watchdog.manage(False, tmp_path)
    assert alien.read_bytes() == b"unknown"
