import os
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent import dhcpv4, runtime
from agent.kvazar_agent.config import LAN_DNS
from agent.kvazar_agent.gateway import LanEnrollment
from agent.kvazar_agent.model import GatewayError, canonical
from agent.kvazar_agent.netplan_host import Preparation
from agent.kvazar_agent.runtime import DHCPV4, Runtime


def test_dhcp_configuration_stays_on_the_enrolled_lan(tmp_path: Path) -> None:
    enrollment = LanEnrollment("lan0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    settings = dhcpv4.Settings(
        "lan0",
        "192.0.2.100",
        "192.0.2.199",
        ["198.51.100.10"],
        600,
        {"02:00:00:00:00:03": "192.0.2.3"},
    )
    rendered = settings.render(enrollment, tmp_path / "leases")
    assert "port=0\n" in rendered
    assert "dhcp-option=option:router,192.0.2.2\n" in rendered
    assert "dhcp-option=option:dns-server,198.51.100.10\n" in rendered
    assert "dhcp-host=02:00:00:00:00:03,192.0.2.3\n" in rendered
    local = replace(settings, dns=[enrollment.address]).render(enrollment, tmp_path / "leases")
    assert "dhcp-option=option:router,192.0.2.2\n" in local
    assert "dhcp-option=option:dns-server,192.0.2.2\n" in local
    assert "port=0\n" in local
    for changed in (
        replace(settings, interface="other0"),
        replace(settings, start="192.0.2.1"),
        replace(settings, end="198.51.100.10"),
        replace(settings, start="192.0.2.2"),
        replace(settings, reservations={"02:00:00:00:00:03": "192.0.2.2"}),
        replace(settings, dns=["127.0.0.1"]),
        replace(settings, lease_seconds=0),
        replace(settings, reservations={"02:00:00:00:00:03": "192.0.2.2"}),
    ):
        with pytest.raises(GatewayError):
            changed.render(enrollment, tmp_path / "leases")


def test_dhcp_requires_explicit_handoff_before_any_mutation(tmp_path: Path) -> None:
    runtime = Mock(path=tmp_path)
    service = dhcpv4.DHCP(runtime)
    assert not service.intent.exists()
    with pytest.raises(GatewayError, match="router-dhcp-disabled"):
        service.enable(Mock(), confirmed=False)
    assert runtime.mock_calls == []
    assert not service.path.exists()


def test_dhcp_rejects_an_existing_local_server(monkeypatch: pytest.MonkeyPatch) -> None:
    command = Mock(return_value=b"bound UDP:67")
    monkeypatch.setattr(dhcpv4, "command", command)
    with pytest.raises(GatewayError, match="local UDP port 67"):
        dhcpv4.check_conflicts("lan0")
    command.assert_called_once()


def test_enable_with_unavailable_lan_dns_leaves_dhcp_stopped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    enrollment = LanEnrollment("lan0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    runtime = Mock(spec=Runtime, path=tmp_path)
    runtime.lan_dns_ready.return_value = False
    settings = dhcpv4.Settings("lan0", "192.0.2.100", "192.0.2.120", [enrollment.address], 600, {})
    service = dhcpv4.DHCP(runtime)
    fixture = tmp_path / "dnsmasq"
    fixture.touch()
    monkeypatch.setattr(Preparation, "require_static_for_dhcp", lambda _self, _interface: None)
    monkeypatch.setattr(dhcpv4, "DNSMASQ", str(fixture))
    monkeypatch.setattr(service, "enrollment", lambda: enrollment)
    monkeypatch.setattr(service, "active", lambda: False)
    with pytest.raises(dhcpv4.LANResolverUnavailable):
        service.enable(settings, confirmed=True)
    runtime.control.assert_not_called()
    assert not service.path.exists()


@pytest.mark.skipif(os.name != "posix", reason="Native root service exit status")
def test_boot_waits_for_local_dns_and_reuses_the_saved_options(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enrollment = LanEnrollment(
        "lan0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {}, dns_guard=True
    )
    runtime = Runtime(tmp_path)
    service = dhcpv4.DHCP(runtime)
    settings = dhcpv4.Settings("lan0", "192.0.2.100", "192.0.2.120", [enrollment.address], 600, {})
    service.path.mkdir()
    config = canonical({"inbounds": [{"tag": LAN_DNS, "listen": enrollment.address}]})
    runtime.active.write_bytes(config)
    runtime.verified.write_bytes(config)
    dns_bound = Mock(return_value=False)
    launch = Mock()
    conflicts = Mock()
    monkeypatch.setattr(runtime, "ready_now", lambda: True)
    monkeypatch.setattr(runtime, "dns_bound", dns_bound)
    monkeypatch.setattr(runtime.gateway, "protection", lambda _active: "intercepting")
    monkeypatch.setattr(cli, "Runtime", lambda: runtime)
    monkeypatch.setattr(dhcpv4.DHCP, "enrollment", lambda _self: enrollment)
    monkeypatch.setattr(dhcpv4, "safe_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dhcpv4, "check_conflicts", conflicts)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "execv", launch)

    def save(settings: dhcpv4.Settings) -> None:
        from dataclasses import asdict

        service.intent.write_bytes(canonical(asdict(settings)))
        service.config.write_text(settings.render(enrollment, service.leases), encoding="utf-8")

    save(settings)
    intent, rendered = service.intent.read_bytes(), service.config.read_bytes()
    assert cli.main(["_dhcpv4-check"]) == 0
    assert cli.main(["_dhcpv4-serve"]) == os.EX_UNAVAILABLE
    launch.assert_not_called()
    assert service.intent.read_bytes() == intent and service.config.read_bytes() == rendered
    assert cli.main(["_dhcpv4-check"]) == 0
    dns_bound.return_value = True
    assert cli.main(["_dhcpv4-serve"]) == 0
    launch.assert_called_once()
    assert service.intent.read_bytes() == intent and service.config.read_bytes() == rendered
    assert conflicts.call_args_list == [(("lan0",), {}), (("lan0",), {})]

    save(replace(settings, dns=["198.51.100.10"]))
    dns_bound.return_value = False
    dns_bound.reset_mock()
    assert cli.main(["_dhcpv4-serve"]) == 0
    assert launch.call_count == 2
    dns_bound.assert_not_called()


@pytest.fixture
def activation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    if os.name != "posix":
        pytest.skip("Native unit symlinks and filesystem durability")
    units = tmp_path / "system"
    app = tmp_path / "app"
    source = app / "units" / DHCPV4
    source.parent.mkdir(parents=True)
    source.touch()
    units.mkdir()
    link = units / DHCPV4
    link.symlink_to(source)
    binary = tmp_path / "dnsmasq"
    binary.touch()
    host = Runtime(tmp_path)
    service = dhcpv4.DHCP(host)
    enrollment = LanEnrollment("lan0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    settings = dhcpv4.Settings("lan0", "192.0.2.100", "192.0.2.120", [enrollment.address], 600, {})
    group = b"/system.slice/" + DHCPV4.encode()
    calls: list[str] = []
    signals = SimpleNamespace(running=False, listener=b"", attribution=group, deny_link=False)
    lstat = Path.lstat

    def installed_source(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
        info = lstat(path, *args, **kwargs)
        if path != source:
            return info
        fields = list(info)
        fields[4] = 0
        return os.stat_result(fields)

    def control(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        action = args[0]
        calls.append(action)
        if action == "enable":
            assert service.intent.exists() and link.readlink() == source
            signals.running = True
            signals.listener = b"UNCONN 0 0 0.0.0.0:67 0.0.0.0:* cgroup:" + signals.attribution
        elif action == "stop":
            assert link.readlink() == source
            signals.running = False
            signals.listener = b""
        elif action == "disable":
            assert not service.intent.exists() and not signals.running
            link.unlink()
        elif action == "link":
            assert args == ("link", str(source))
            if signals.deny_link:
                raise GatewayError("Test systemd rejected the link")
            link.symlink_to(source)
        return subprocess.CompletedProcess(
            args, int(action == "is-active" and not signals.running), b""
        )

    def observe(name: str, *args: str) -> bytes:
        assert name == DHCPV4
        properties = {
            "ActiveState": b"active" if signals.running else b"inactive",
            "MainPID": b"42" if signals.running else b"0",
            "ControlGroup": group if signals.running else b"",
            "ExecMainStatus": b"0",
            "LoadState": b"loaded" if link.exists() else b"not-found",
            "FragmentPath": os.fsencode(source) if link.exists() else b"",
            "DropInPaths": b"",
        }
        return b"\n".join(
            os.fsencode(key) + b"=" + properties[key]
            for arg in args
            if (key := arg.removeprefix("--property="))
        )

    monkeypatch.setattr(Runtime, "require_units_for_mutation", lambda _self: None)
    monkeypatch.setattr(host, "control", control)
    monkeypatch.setattr(host, "observe_unit", observe)
    monkeypatch.setattr(
        host, "loaded_unit_owned", lambda _name: link.is_symlink() and link.readlink() == source
    )
    monkeypatch.setattr(runtime, "UNITS_DIR", units)
    monkeypatch.setattr(runtime, "APP", app)
    monkeypatch.setattr(Path, "lstat", installed_source)
    monkeypatch.setattr(Preparation, "require_static_for_dhcp", lambda _self, _interface: None)
    monkeypatch.setattr(dhcpv4, "DNSMASQ", str(binary))
    monkeypatch.setattr(service, "enrollment", lambda: enrollment)
    monkeypatch.setattr(host, "lan_dns_ready", lambda *_args: True)
    monkeypatch.setattr(dhcpv4, "safe_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dhcpv4, "invoke", lambda *_args: SimpleNamespace(returncode=0))
    monkeypatch.setattr(dhcpv4, "check_conflicts", lambda _interface: None)
    monkeypatch.setattr(dhcpv4, "server_sockets", lambda *_args: signals.listener)
    monkeypatch.setattr(dhcpv4, "time", SimpleNamespace(sleep=lambda _delay: None))
    return SimpleNamespace(
        service=service,
        settings=settings,
        enrollment=enrollment,
        group=group,
        signals=signals,
        calls=calls,
        link=link,
        source=source,
    )


def test_activation_accepts_cgroup_evidence_without_process_details(activation: Any) -> None:
    assert activation.service.enable(activation.settings, confirmed=True) == {
        "enabled": True,
        "active": True,
    }
    assert b"pid=" not in activation.signals.listener and activation.signals.running
    assert "stop" not in activation.calls


@pytest.mark.parametrize("relink_fails", [False, True])
def test_activation_rollback_preserves_listener_failure_when_disable_unlinks_unit(
    activation: Any, relink_fails: bool
) -> None:
    activation.signals.attribution = b"/system.slice/unverified-fixture.service"
    activation.signals.deny_link = relink_fails
    with pytest.raises(dhcpv4.DHCPServiceError) as failure:
        activation.service.enable(activation.settings, confirmed=True)
    assert failure.value.reason_code == "DHCPV4_LISTENER_UNVERIFIED"
    assert failure.value.rollback_reason_code == (
        "DHCPV4_UNIT_RESTORE_FAILED" if relink_fails else None
    )
    assert activation.calls[-4:] == ["enable", "stop", "disable", "link"]
    assert activation.service.status() == {"enabled": False, "active": False}
    assert activation.service.saved() == activation.settings
    assert activation.link.is_symlink() != relink_fails


@pytest.mark.parametrize("conflict", [None, "listener", "unit"])
def test_disable_recovers_missing_unit_only_when_quiet(
    activation: Any, conflict: str | None
) -> None:
    service = activation.service
    service.configure(activation.settings)
    service.intent.write_bytes(service.settings.read_bytes())
    activation.link.unlink()
    activation.calls.clear()
    if conflict == "unit":
        activation.link.write_text("[Service]\n", encoding="utf-8")
    if conflict == "listener":
        activation.signals.listener = b"UNCONN 0 0 0.0.0.0:67 0.0.0.0:*"
    if conflict:
        with pytest.raises(dhcpv4.DHCPServiceError) as failure:
            service.disable()
        assert failure.value.reason_code == (
            "DHCPV4_UNIT_CONFLICT" if conflict == "unit" else "DHCPV4_SHUTDOWN_UNVERIFIED"
        )
        assert service.intent.exists() and not activation.calls
    else:
        assert service.disable() == {"enabled": False, "active": False}
        assert not service.intent.exists() and service.saved() == activation.settings
        assert activation.link.readlink() == activation.source
        assert activation.calls == ["link", "disable", "link"]
