import os
import subprocess
import sys
from argparse import Namespace
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent import gateway, runtime
from agent.kvazar_agent.model import GatewayError, Object
from scripts.kvazar_install import __main__ as installer
from scripts.kvazar_install import host

ROOT = Path(__file__).resolve().parents[2]
SCENARIO = ROOT / "tests/integration/stage5_gateway.py"
ENROLLMENT = gateway.Enrollment("eth0", "192.0.2.3", "02:00:00:00:00:03", "192.0.2.0/24", "a" * 32)


def inventory() -> list[Object]:
    scope = {"family": "inet", "table": gateway.TABLE}
    return [
        {"table": {"family": "inet", "name": gateway.TABLE, "handle": 1}},
        {"set": {**scope, "name": f"owner_{ENROLLMENT.token}", "type": "ipv4_addr"}},
        {"set": {**scope, "name": "ready", "type": "ipv4_addr", "elem": [ENROLLMENT.client]}},
    ]


@pytest.mark.parametrize("action", ["close", "open", "boot_guard", "clear"])
@pytest.mark.parametrize("conflict", ["owner", "structure", "entries", "missing_fingerprint"])
def test_guard_mutations_preserve_unverified_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, conflict: str
) -> None:
    network = gateway.GatewayNetwork(tmp_path)
    live = inventory()
    enrolled = replace(ENROLLMENT, fingerprint=gateway.table_fingerprint(live))
    if conflict == "owner":
        live[1]["set"]["name"] = "foreign"
    elif conflict == "structure":
        live[2]["set"]["type"] = "ipv6_addr"
    elif conflict == "entries":
        live[2]["set"]["elem"] = ["192.0.2.4"]
    else:
        enrolled = ENROLLMENT
    command = Mock()
    write = Mock()
    policy = Mock(return_value=(True, True))
    monkeypatch.setattr(network, "read", lambda: ("GATEWAY", enrolled))
    monkeypatch.setattr(network, "save", write)
    monkeypatch.setattr(gateway, "nft_inventory", lambda: live)
    monkeypatch.setattr(gateway, "command", command)
    monkeypatch.setattr(gateway, "policy_entries", policy)
    network.path.write_text("fixture", encoding="utf-8")

    with pytest.raises(GatewayError, match="GATEWAY nftables"):
        getattr(network, action)()

    command.assert_not_called()
    write.assert_not_called()
    policy.assert_not_called()
    assert network.path.read_text(encoding="utf-8") == "fixture"


@pytest.mark.parametrize("xray_active", [False, True])
def test_dormant_table_is_never_reported_as_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, xray_active: bool
) -> None:
    network = gateway.GatewayNetwork(tmp_path)
    live = inventory()
    armed_fingerprint = gateway.table_fingerprint(live)
    live[0]["table"]["flags"] = "dormant"
    dormant_fingerprint = gateway.table_fingerprint(live)
    enrolled = replace(ENROLLMENT, fingerprint=dormant_fingerprint)
    monkeypatch.setattr(network, "read", lambda: ("GATEWAY", enrolled))
    monkeypatch.setattr(gateway, "nft_inventory", lambda: live)
    monkeypatch.setattr(gateway, "policy_entries", Mock(return_value=(True, True)))
    command = Mock()
    monkeypatch.setattr(gateway, "command", command)

    assert network.protection(xray_active) == "unverified"
    with pytest.raises(GatewayError, match="GATEWAY nftables"):
        network.close()
    command.assert_not_called()
    assert dormant_fingerprint != armed_fingerprint


def test_expected_ready_remains_mutable_without_changing_the_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = gateway.GatewayNetwork(tmp_path)
    live = inventory()
    enrolled = replace(ENROLLMENT, fingerprint=gateway.table_fingerprint(live))
    live[0]["table"]["handle"] = 2
    live[2]["set"].pop("elem")
    monkeypatch.setattr(network, "read", lambda: ("GATEWAY", enrolled))
    monkeypatch.setattr(gateway, "nft_inventory", lambda: live)
    monkeypatch.setattr(network, "verify_environment", lambda *_: (True, True))
    command = Mock()
    monkeypatch.setattr(gateway, "command", command)

    assert network.protection(False) == "guarded"
    network.close()
    command.assert_called_once_with(gateway.NFT, "flush", "set", "inet", gateway.TABLE, "ready")


def test_direct_selects_one_observed_ipv4_for_a_shared_mac(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = gateway.GatewayNetwork(tmp_path)
    mac = "02:00:00:00:00:10"
    first, second = "192.0.2.10", "192.0.2.11"
    enrollment = gateway.LanEnrollment(
        "eth0", "192.0.2.2", "192.0.2.1", "192.0.2.0/24", "a" * 32, None, {}
    )
    neighbors = [{"dst": ip, "lladdr": mac, "state": ["REACHABLE"]} for ip in (first, second)]
    monkeypatch.setattr(gateway, "rows", lambda *_: neighbors)
    monkeypatch.setattr(gateway, "forwarding", lambda _: True)
    monkeypatch.setattr(network, "read", lambda: ("GATEWAY", enrollment))
    monkeypatch.setattr(gateway, "nft_inventory", list)
    monkeypatch.setattr(network, "verify_environment", Mock())
    publish, save = Mock(), Mock()
    monkeypatch.setattr(network, "publish_direct", publish)
    monkeypatch.setattr(network, "save", save)

    device = network.devices(enrollment)[0]
    assert device["ipv4"] is None
    assert device["observed_ipv4"] == [first, second]
    with pytest.raises(GatewayError, match="observed MAC"):
        network.set_device_policy(device["device_id"], "DIRECT")
    with pytest.raises(GatewayError, match="observed MAC"):
        network.set_device_policy(device["device_id"], "DIRECT", "192.0.2.12")
    save.assert_not_called()
    network.set_device_policy(device["device_id"], "DIRECT", second)
    chosen = replace(enrollment, direct={mac: second})
    save.assert_called_once_with(chosen)
    assert gateway.direct_elements(chosen) == ([{"concat": [mac, second]}], [second])
    assert publish.call_args.args == (chosen,)


@pytest.mark.parametrize(
    "args",
    [
        Namespace(command="doctor"),
        Namespace(command="install", check=True, dry_run=False),
        Namespace(command="install", check=False, dry_run=True),
    ],
)
def test_installer_diagnostics_leave_guard_untouched_on_unit_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: Namespace
) -> None:
    controller = runtime.Runtime(tmp_path)
    close = Mock()
    monkeypatch.setattr(controller.gateway, "close", close)
    monkeypatch.setattr(controller, "registered", lambda: True)
    monkeypatch.setattr(controller, "loaded_unit_owned", lambda _: False)
    paths = SimpleNamespace(
        managed={},
        state=tmp_path,
        config=tmp_path / "absent",
        core=SimpleNamespace(inspect=lambda _: (None, None)),
        app=SimpleNamespace(inspect=lambda _: (tmp_path, None)),
    )
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(installer, "Paths", lambda: paths)
    monkeypatch.setattr(installer, "Runtime", lambda *args: controller)
    monkeypatch.setattr(installer, "GLOBAL_XRAY", ())
    monkeypatch.setattr(installer, "check_accounts", Mock())
    monkeypatch.setattr(installer, "service_paths_ready", Mock(return_value=True))
    monkeypatch.setattr(installer, "install_mode", lambda _: "TEST")
    monkeypatch.setattr(installer, "probe", lambda *_: (True, True, []))
    monkeypatch.setattr(
        installer, "app_inputs", lambda _: {"artifacts.toml": installer.MANIFEST_PATH}
    )
    monkeypatch.setattr(host, "inspect_platform", lambda: "arm64")
    monkeypatch.setattr(host, "unit_conflicts", lambda _: [])

    assert installer.run(args) == 1
    close.assert_not_called()


def test_native_start_closes_guard_on_unit_mismatch_under_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = runtime.Runtime(tmp_path)
    events: list[str] = []

    @contextmanager
    def lock() -> Iterator[None]:
        events.append("lock")
        try:
            yield
        finally:
            events.append("unlock")

    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(cli, "locked", lock)
    monkeypatch.setattr(cli, "Runtime", lambda: controller)
    monkeypatch.setattr(controller, "registered", lambda: True)
    monkeypatch.setattr(controller, "loaded_unit_owned", lambda _: False)
    monkeypatch.setattr(controller, "active_service", lambda: False)
    monkeypatch.setattr(controller.gateway, "close", lambda: events.append("close"))

    assert cli.main(["start"]) == 1
    assert events == ["lock", "close", "unlock"]


@pytest.mark.parametrize("reason", ["opt-in", "network namespace", "mount namespace"])
def test_scenario_rejects_missing_isolation_before_running_commands(
    reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    namespace: Object = {"__name__": "stage5_fixture", "__file__": str(SCENARIO)}
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace())
    exec(compile(SCENARIO.read_text(encoding="utf-8"), str(SCENARIO), "exec"), namespace)
    monkeypatch.setenv("KVAZAR_STAGE5_DISPOSABLE", "no" if reason == "opt-in" else "yes")
    monkeypatch.setattr(os, "geteuid", lambda: 0, raising=False)
    monkeypatch.setattr(
        os,
        "readlink",
        lambda path: (
            "shared"
            if path.endswith("/net")
            and reason == "network namespace"
            or path.endswith("/mnt")
            and reason == "mount namespace"
            else path
        ),
    )
    run = Mock(side_effect=AssertionError("command invoked without isolation"))
    namespace["run"] = run

    with pytest.raises(SystemExit, match=reason):
        namespace["verify"](Path("fixture-xray"))
    run.assert_not_called()


@pytest.mark.parametrize("optimization", ["flag", "environment"])
def test_optimized_scenario_exits_before_running_commands(optimization: str) -> None:
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONOPTIMIZE", None)
    options = ["-O"] if optimization == "flag" else []
    if optimization == "environment":
        env["PYTHONOPTIMIZE"] = "1"
    result = subprocess.run(
        [
            sys.executable,
            *options,
            "-c",
            """
import runpy, subprocess, sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
sys.modules['grp'] = SimpleNamespace()
scenario = runpy.run_path(sys.argv[1])
subprocess.check_output = Mock(side_effect=AssertionError('unexpected command'))
scenario['verify'](Path('fixture-xray'))
""",
            str(SCENARIO),
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode != 0
    assert "without Python optimization" in result.stderr
    assert "unexpected command" not in result.stderr
