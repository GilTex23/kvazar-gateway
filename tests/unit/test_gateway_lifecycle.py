import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent import operations, runtime
from agent.kvazar_agent.model import GatewayError, Object, empty_state
from agent.kvazar_agent.subscription import entitlement_usable


@pytest.mark.parametrize("still_approved", [True, False])
def test_activation_failure_restores_only_the_still_approved_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, still_approved: bool
) -> None:
    controller = runtime.Runtime(tmp_path)
    previous, candidate = b"previous", b"candidate"
    controller.active.write_bytes(previous)
    controller.verified.write_bytes(previous)
    selected = previous if still_approved else candidate
    starts: list[bytes] = []

    def control(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        if args == ("start", runtime.XRAY):
            starts.append(controller.active.read_bytes())
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    def health() -> None:
        if len(starts) == 1:
            raise GatewayError("Synthetic readiness failure")

    def atomic(path: Path, data: bytes, mode: int = 0o600, gid: int | None = None) -> None:
        path.write_bytes(data)

    monkeypatch.setitem(
        sys.modules, "grp", SimpleNamespace(getgrnam=lambda _: SimpleNamespace(gr_gid=40))
    )
    monkeypatch.setattr(runtime, "atomic", atomic)
    monkeypatch.setattr(runtime, "sync_directory", lambda _: None)
    monkeypatch.setattr(controller, "units_safe", lambda: None)
    monkeypatch.setattr(controller, "registered", lambda: True)
    monkeypatch.setattr(controller, "approved", lambda: selected)
    monkeypatch.setattr(controller, "recover_state", lambda: None)
    monkeypatch.setattr(controller, "mutate", lambda _: None)
    monkeypatch.setattr(controller, "validate", lambda _: None)
    monkeypatch.setattr(controller, "control", control)
    monkeypatch.setattr(controller, "health", health)

    if still_approved:
        with pytest.raises(GatewayError, match="verified configuration was restored"):
            controller.apply(force=True)
        assert starts == [previous, previous]
        assert controller.active.read_bytes() == previous
    else:
        with pytest.raises(GatewayError, match="listeners were stopped"):
            controller.apply(force=True)
        assert starts == [candidate]
        assert not controller.active.exists()
    assert controller.verified.read_bytes() == previous


def test_invalidating_policy_is_stopped_before_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = runtime.Runtime(tmp_path)
    controller.active.write_bytes(b"currently approved")
    calls: list[str] = []

    def worker(request: Object) -> object:
        command = request["command"]
        calls.append(command)
        if command == "subscription":
            return {"result": {"status": "denied"}, "prepared": True}
        if command == "plan":
            raise GatewayError("Subscription no longer authorizes the profile")
        if command == "commit":
            assert not controller.active.exists()
            raise InterruptedError("Controller interrupted during durable commit")
        pytest.fail("Unexpected worker request")

    monkeypatch.setattr(runtime, "worker", worker)
    monkeypatch.setattr(controller, "registered", lambda: True)
    monkeypatch.setattr(controller, "stop", lambda: controller.active.unlink())
    with pytest.raises(InterruptedError):
        controller.mutate({"command": "subscription", "action": "refresh", "id": "fixture"})
    assert calls == ["subscription", "plan", "commit"]


def test_stop_persists_intent_before_requesting_systemd_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    controller = runtime.Runtime()
    monkeypatch.setattr(cli, "worker", lambda _: order.append("persist"))
    monkeypatch.setattr(controller, "recover_state", lambda: None)
    monkeypatch.setattr(controller, "stop", lambda: order.append("stop"))

    cli.dispatch(controller, {"command": "stop"})

    assert order == ["persist", "stop"]


def test_observed_expiry_cannot_be_revived_by_clock_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = empty_state()
    state["subscriptions"]["fixture"] = {
        "provider": "generic",
        "enabled": True,
        "authorized_at": 100,
        "expires": None,
        "cache": 60,
        "raw": '{"outbounds": [{"protocol":"freedom"}]}',
    }
    monkeypatch.setattr(operations, "load_state", lambda _: state)
    monkeypatch.setattr(operations, "save_state", lambda *_: None)
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 160))

    operations.run_worker({"command": "expire"}, tmp_path / "gateway.json")

    assert not entitlement_usable(state["subscriptions"]["fixture"], 105)


def test_authorization_expiring_during_validation_prevents_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    controller = runtime.Runtime(tmp_path)
    plans = iter((b"candidate", None))
    commands: list[tuple[str, ...]] = []

    def control(*args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
        commands.append(args)
        return subprocess.CompletedProcess(args, 0, stdout=b"")

    monkeypatch.setitem(
        sys.modules, "grp", SimpleNamespace(getgrnam=lambda _: SimpleNamespace(gr_gid=40))
    )
    monkeypatch.setattr(runtime, "atomic", lambda path, payload, *_: path.write_bytes(payload))
    monkeypatch.setattr(controller, "health", lambda: None)
    monkeypatch.setattr(controller, "units_safe", lambda: None)
    monkeypatch.setattr(controller, "recover_state", lambda: None)
    monkeypatch.setattr(controller, "mutate", lambda _: None)
    monkeypatch.setattr(controller, "approved", lambda: next(plans))
    monkeypatch.setattr(controller, "validate", lambda _: None)
    monkeypatch.setattr(controller, "control", control)
    monkeypatch.setattr(controller, "active_service", lambda: False)

    with pytest.raises(GatewayError, match="Authorization changed"):
        controller.apply()

    assert ("start", runtime.XRAY) not in commands
    assert not controller.active.exists()
