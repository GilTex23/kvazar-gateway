import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agent.kvazar_agent import dhcpv4
from agent.kvazar_agent import netplan_host as host
from agent.kvazar_agent.gateway import IP, LanEnrollment
from agent.kvazar_agent.model import GatewayError, Object
from agent.kvazar_agent.runtime import DHCPV4, NETPLAN_BOOT, NETPLAN_TIMER, Runtime

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="Native Netplan file ownership and fsync"
)

PREPARE = "1" * 32
COMMIT = "2" * 32
RESTORE = "3" * 32


@pytest.fixture
def trial(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    config: Object = {
        "network": {
            "version": 2,
            "ethernets": {
                "end0": {
                    "dhcp4": True,
                    "dhcp6": True,
                    "accept-ra": True,
                    "addresses": ["2001:db8:1::2/64"],
                    "routes": [{"to": "::/0", "via": "2001:db8:1::1"}],
                    "nameservers": {"addresses": ["2001:db8:1::53"]},
                },
                "end1": {"dhcp4": True},
            },
        },
    }
    initial = {
        "interface": "end0",
        "address": "192.0.2.2",
        "prefix": 24,
        "gateway": "192.0.2.1",
        "dns": ["192.0.2.53", "2001:db8:1::53"],
        "dynamic": True,
    }
    installed = tmp_path / "dnsmasq"
    overlay = tmp_path / "kvazar.yaml"
    calls: list[tuple[str, ...]] = []
    signals = SimpleNamespace(
        boot="before",
        now=100.0,
        link=initial,
        invalid=False,
        networkd=True,
        dhcp_ready=True,
        serving=False,
    )
    runtime = Runtime(tmp_path)
    prep = host.Preparation(runtime, overlay)

    def effective() -> Object:
        merged = copy.deepcopy(config)
        if overlay.exists():
            override = json.loads(overlay.read_bytes())["network"]["ethernets"]["end0"]
            link = merged["network"]["ethernets"]["end0"]
            link["dhcp4"] = False
            for key in ("addresses", "routes"):
                link[key].extend(override[key])
            link["nameservers"]["addresses"].extend(override["nameservers"]["addresses"])
            link["addresses"].sort(key=lambda address: ":" in address)
            link["nameservers"]["addresses"].sort(key=lambda address: ":" in address)
        return merged

    def check(*args: str, **_options: object) -> bytes:
        calls.append(args)
        if args[-1] == "dnsmasq-base":
            installed.touch()
        if args == (host.NETPLAN, "apply"):
            signals.link = copy.deepcopy(initial)
            if overlay.exists():
                signals.link["dynamic"] = False
                if signals.invalid:
                    signals.link["dns"] = ["192.0.2.99"]
        return b""

    def systemctl(*args: str, **_options: object) -> SimpleNamespace:
        calls.append(args)
        inactive = args[0] == "is-active" and (
            (args[-1] == DHCPV4 and not signals.serving)
            or (args[-1] == "systemd-networkd.service" and not signals.networkd)
        )
        if args == ("enable", "--now", DHCPV4):
            signals.serving = True
        return SimpleNamespace(returncode=3 if inactive else 0, stdout=b"74\n")

    def link(_interface: str | None = None, *, require_dhcp: bool = False) -> Object:
        if require_dhcp and not signals.dhcp_ready:
            raise GatewayError("DHCPv4 lease, default route or link DNS is unverified")
        return dict(signals.link)

    monkeypatch.setattr(host, "OWNER_UID", tmp_path.stat().st_uid)
    monkeypatch.setattr(dhcpv4, "DNSMASQ", str(installed))
    monkeypatch.setattr(host, "boot_id", lambda: signals.boot)
    monkeypatch.setattr(
        host,
        "time",
        SimpleNamespace(
            time=lambda: signals.now,
            monotonic=lambda: signals.now,
            sleep=lambda _delay: None,
        ),
    )
    monkeypatch.setattr(host, "netplan", effective)
    monkeypatch.setattr(host, "read_link", link)
    monkeypatch.setattr(host, "checked", check)
    monkeypatch.setattr(prep, "supported", lambda: True)
    monkeypatch.setattr(runtime, "control", systemctl)
    monkeypatch.setattr(runtime, "managed_unit", lambda _unit: True)
    monkeypatch.setattr(runtime, "loaded_unit_owned", lambda _unit: True)
    monkeypatch.setattr(runtime.gateway, "read", lambda: ("TEST", None))
    values = {**host.proposal(initial), "pool_start": "192.0.2.100", "pool_end": "192.0.2.120"}
    return SimpleNamespace(
        prep=prep,
        overlay=overlay,
        values=values,
        config=config,
        calls=calls,
        signals=signals,
        effective=effective,
        installed=installed,
    )


def test_dry_run_and_rejected_pool_leave_system_intact(trial: Any) -> None:
    assert trial.prep.status("end0")["current"]["dynamic"]
    plan = trial.prep.plan(trial.values)
    assert plan["current"]["address"] == "192.0.2.2"
    assert plan["values"]["dns"] == ["192.0.2.53"]
    with pytest.raises(GatewayError, match="DHCP pool"):
        trial.prep.plan({**trial.values, "pool_start": "192.0.2.1"})
    assert not trial.prep.path.exists()
    assert not trial.overlay.exists()
    assert not trial.installed.exists()
    assert all(call[0] == "is-active" for call in trial.calls)


def test_link_readback_uses_ethernet_metadata_and_keeps_ipv6_dns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ip(*args: str) -> list[Object]:
        if args == (IP, "-j", "-4", "route", "show", "default"):
            return [{"gateway": "192.0.2.1", "dev": "end0", "protocol": "dhcp"}]
        assert args == (IP, "-j", "address", "show", "dev", "end0")
        return [
            {
                "link_type": "ether",
                "flags": ["UP", "LOWER_UP"],
                "addr_info": [
                    {"family": "inet6", "scope": "global", "local": "2001:db8::2", "prefixlen": 64},
                    {"family": "inet", "scope": "global", "local": "192.0.2.2", "prefixlen": 24},
                ],
            }
        ]

    monkeypatch.setattr(host, "rows", ip)
    monkeypatch.setattr(host, "checked", lambda *_: b"Link 2 (end0): 192.0.2.53 2001:db8::53\n")
    assert host.read_link() == {
        "interface": "end0",
        "address": "192.0.2.2",
        "prefix": 24,
        "gateway": "192.0.2.1",
        "dns": ["192.0.2.53", "2001:db8::53"],
        "dynamic": True,
    }


@pytest.mark.parametrize("missing", ["lease", "route", "carrier", "dns", "self_dns", None])
def test_recovery_requires_live_lease_route_and_dns(
    monkeypatch: pytest.MonkeyPatch, missing: str | None
) -> None:
    def ip(*args: str) -> list[Object]:
        if "route" in args:
            return [] if missing == "route" else [{"gateway": "192.0.2.1", "dev": "end0"}]
        return [
            {
                "link_type": "ether",
                "flags": [] if missing == "carrier" else ["UP", "LOWER_UP"],
                "addr_info": [
                    {
                        "family": "inet",
                        "scope": "global",
                        "local": "192.0.2.2",
                        "prefixlen": 24,
                        "dynamic": missing != "lease",
                        "valid_life_time": 300,
                    }
                ],
            }
        ]

    monkeypatch.setattr(host, "rows", ip)
    monkeypatch.setattr(
        host,
        "checked",
        lambda *_: (
            b"Link 2 (end0):\n"
            if missing == "dns"
            else b"Link 2 (end0): 192.0.2.2\n"
            if missing == "self_dns"
            else b"Link 2 (end0): 192.0.2.53\n"
        ),
    )
    if missing:
        with pytest.raises(GatewayError):
            host.read_link("end0", require_dhcp=True)
    else:
        assert host.read_link("end0", require_dhcp=True)["address"] == "192.0.2.2"


def apply_candidate(trial: Any) -> None:
    plan = trial.prep.plan(trial.values)
    assert trial.prep.queue(plan, PREPARE)["state"] == "QUEUED"
    assert trial.calls.index(("enable", NETPLAN_BOOT)) < trial.calls.index(
        ("is-active", "--quiet", NETPLAN_TIMER)
    )
    assert trial.prep.queue(plan, PREPARE)["state"] == "QUEUED"
    trial.prep.service()


def test_explicit_commit_preserves_ipv6_and_survives_reboot(trial: Any) -> None:
    apply_candidate(trial)
    assert trial.installed.exists()
    assert trial.prep.read()["state"] == "AWAITING_CONFIRMATION"
    with pytest.raises(dhcpv4.DHCPHostPreparationRequired):
        trial.prep.require_static_for_dhcp("end0")
    merged = trial.effective()["network"]["ethernets"]
    baseline = trial.config["network"]["ethernets"]
    assert merged["end1"] == baseline["end1"]
    assert merged["end0"]["dhcp6"] and merged["end0"]["accept-ra"]
    assert merged["end0"]["addresses"] == ["192.0.2.2/24", *baseline["end0"]["addresses"]]
    assert merged["end0"]["routes"][0] == baseline["end0"]["routes"][0]
    assert merged["end0"]["nameservers"]["addresses"] == ["192.0.2.53", "2001:db8:1::53"]
    assert trial.calls.count((host.NETPLAN, "apply")) == 1
    assert trial.prep.confirm(COMMIT)["state"] == "COMMITTED"
    trial.prep.require_static_for_dhcp("end0")
    trial.signals.boot = "after"
    trial.prep.service(boot=True)
    assert trial.overlay.exists()
    assert trial.prep.read()["state"] == "COMMITTED"


def test_external_host_only_permanent_lease_and_cutover(
    trial: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    trial.values = {k: v for k, v in trial.values.items() if not k.startswith("pool_")}
    trial.signals.link["dynamic"] = False
    lan = LanEnrollment("end0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    monkeypatch.setattr(trial.prep.runtime.gateway, "read", lambda: ("GATEWAY", lan))
    monkeypatch.setattr(trial.prep.runtime.gateway, "check_environment", lambda: None)
    assert trial.prep.host_path(lan)["reasons"] == ["HOST_USES_DHCP"]
    trial.signals.link["gateway"] = trial.signals.link["address"]
    trial.signals.link["dns"] = ["192.0.2.2"]
    assert trial.prep.host_path(lan)["reasons"] == [
        "HOST_USES_DHCP",
        "SELF_GATEWAY",
        "SELF_DNS",
        "UPSTREAM_UNVERIFIED",
    ]
    trial.signals.link.update(gateway="192.0.2.1", dns=["192.0.2.53", "2001:db8:1::53"])
    apply_candidate(trial)
    assert not trial.prep.host_path(lan)["cutover_allowed"]
    assert not trial.installed.exists() and not trial.signals.serving
    trial.prep.confirm(COMMIT)
    trial.signals.boot = "after"
    trial.prep.service(boot=True)
    assert trial.prep.host_path(lan)["cutover_allowed"]
    trial.prep.restore(RESTORE)
    trial.prep.service()
    assert trial.prep.read()["state"] == "ROLLED_BACK"
    assert not trial.prep.host_path(lan)["cutover_allowed"]


def test_failed_readback_rolls_back(trial: Any) -> None:
    trial.signals.invalid = True
    apply_candidate(trial)
    assert trial.calls.count((host.NETPLAN, "apply")) == 2
    assert trial.prep.read()["state"] == "ROLLED_BACK"
    assert trial.prep.read()["error"] == "HOST_STATIC_VALIDATION_FAILED"
    assert trial.effective() == trial.config


def test_no_confirmation_rolls_back_and_can_retry(trial: Any) -> None:
    apply_candidate(trial)
    trial.signals.now += host.CONFIRM_SECONDS + 1
    with pytest.raises(GatewayError, match="confirmation window"):
        trial.prep.confirm(COMMIT)
    trial.prep.service()
    assert trial.prep.read()["state"] == "ROLLED_BACK"
    assert not trial.overlay.exists()
    assert trial.prep.queue(trial.prep.plan(trial.values), PREPARE)["state"] == "ROLLED_BACK"
    trial.prep.queue(trial.prep.plan(trial.values), RESTORE)
    trial.prep.service()
    assert trial.prep.read()["state"] == "AWAITING_CONFIRMATION"
    assert sum(call[-1] == "dnsmasq-base" for call in trial.calls) == 1


def test_successful_apply_without_a_lease_waits_without_reapplying(trial: Any) -> None:
    apply_candidate(trial)
    trial.signals.dhcp_ready = False
    trial.signals.now += host.CONFIRM_SECONDS + 1
    trial.prep.service()
    assert not trial.overlay.exists()
    assert trial.prep.status("end0")["state"] == "VERIFYING_RECOVERY"
    assert trial.prep.status("end0")["error"] == "HOST_RECOVERY_UNVERIFIED"
    trial.prep.service()
    assert trial.calls.count((host.NETPLAN, "apply")) == 2
    trial.signals.dhcp_ready = True
    trial.prep.service()
    assert trial.prep.status("end0")["state"] == "ROLLED_BACK"
    assert trial.prep.status("end0")["error"] is None


def test_unconfirmed_reboot_restores_before_networkd_and_waits_for_dhcp(trial: Any) -> None:
    apply_candidate(trial)
    trial.signals.boot = "after"
    trial.signals.networkd = False
    trial.signals.dhcp_ready = False
    trial.prep.service(boot=True)
    assert trial.calls[-1] == (host.NETPLAN, "generate")
    assert trial.prep.read()["state"] == "VERIFYING_RECOVERY"
    assert trial.effective() == trial.config
    trial.prep.service()
    assert trial.prep.read()["state"] == "VERIFYING_RECOVERY"
    trial.signals.networkd = True
    trial.prep.service()
    assert trial.prep.read()["state"] == "VERIFYING_RECOVERY"
    trial.signals.dhcp_ready = True
    trial.prep.service()
    assert trial.prep.read()["state"] == "ROLLED_BACK"
    assert trial.calls.count((host.NETPLAN, "generate")) == 1
    assert trial.calls.count((host.NETPLAN, "apply")) == 1


def test_legacy_rollback_status_requires_current_evidence(trial: Any) -> None:
    trial.prep.save({"values": trial.values}, "ROLLED_BACK")
    trial.signals.dhcp_ready = False
    assert trial.prep.status("end0")["state"] == "VERIFYING_RECOVERY"
    assert trial.prep.read()["state"] == "ROLLED_BACK"  # Status is read-only.
    trial.signals.dhcp_ready = True
    trial.prep.service()
    assert trial.prep.read()["recovery_verified"] is True
    assert trial.prep.status("end0")["state"] == "ROLLED_BACK"


def test_enable_dhcp_on_manual_static_ipv4_without_netplan_mutation(
    trial: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trial.signals.link = {**trial.signals.link, "dynamic": False}
    trial.config["network"]["ethernets"]["end0"]["dhcp4"] = False
    trial.installed.touch()
    before = copy.deepcopy(trial.config)
    enrollment = LanEnrollment("end0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {})
    monkeypatch.setattr(host.Preparation, "supported", lambda _self: True)
    monkeypatch.setattr(trial.prep.runtime, "require_units_for_mutation", lambda: None)
    monkeypatch.setattr(dhcpv4.DHCP, "enrollment", lambda _self: enrollment)
    monkeypatch.setattr(dhcpv4, "safe_path", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(dhcpv4, "invoke", lambda *_args: SimpleNamespace(returncode=0))
    group = b"/system.slice/kvazar-gateway-dhcpv4.service"
    monkeypatch.setattr(
        trial.prep.runtime,
        "unit_properties",
        lambda *_args: {
            b"ActiveState": b"active",
            b"MainPID": b"74",
            b"ControlGroup": group,
            b"ExecMainStatus": b"0",
        },
    )
    monkeypatch.setattr(dhcpv4, "command", lambda *_args: b"cgroup:" + group + b"\n")
    conflicts: list[str] = []
    monkeypatch.setattr(dhcpv4, "check_conflicts", conflicts.append)
    settings = dhcpv4.Settings("end0", "192.0.2.100", "192.0.2.120", ["192.0.2.53"], 600, {})
    assert dhcpv4.DHCP(trial.prep.runtime).enable(settings, confirmed=True) == {
        "enabled": True,
        "active": True,
    }
    assert conflicts == ["end0"]
    assert not trial.overlay.exists()
    assert not trial.prep.path.exists()
    assert trial.effective() == before
    assert not any(call[0] == host.NETPLAN for call in trial.calls)


def test_rollback_leaves_an_unowned_overlay_intact(trial: Any) -> None:
    apply_candidate(trial)
    trial.overlay.write_text("external change", encoding="utf-8")
    trial.signals.now += host.CONFIRM_SECONDS + 1
    with pytest.raises(GatewayError, match="ownership or content"):
        trial.prep.service()
    assert trial.overlay.read_text(encoding="utf-8") == "external change"
    assert trial.prep.read()["error"] == "HOST_ROLLBACK_FAILED"


def test_interrupted_overlay_publication_is_recovered(trial: Any) -> None:
    data = trial.prep.queue(trial.prep.plan(trial.values), PREPARE)
    trial.prep.save(data, "APPLYING")
    pending = trial.prep.staging_path(data)
    pending.write_bytes(trial.prep.overlay_bytes(trial.values))
    pending.chmod(0o600)
    os.link(pending, trial.overlay)
    trial.prep.service()
    assert not pending.exists()
    assert not trial.overlay.exists()
    assert trial.prep.read()["state"] == "ROLLED_BACK"
