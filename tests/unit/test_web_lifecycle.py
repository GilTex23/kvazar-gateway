import json
import os
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from deploy.compose import web_runtime as runtime
from scripts.kvazar_install import storage, web
from scripts.kvazar_install.artifacts import InstallError


def settings(source: Path, address: str = "192.0.2.2") -> dict[str, Any]:
    return {
        "name": "existing-kvazar",
        "services": {
            "backend": {
                "user": "12345:12346",
                "build": {"context": "fixture"},
                "environment": {"KVAZAR_WEB_ORIGIN": f"https://{address}:8443"},
            },
            "nginx": {
                "image": "nginx@example.invalid",
                "environment": {
                    "KVAZAR_WEB_BIND_ADDRESS": address,
                    "FILTER": "test$$",
                    "KVAZAR_WEB_AUTHORITY": f"{address}:8443",
                    "KVAZAR_WEB_HTTPS_PORT": "8443",
                },
                "volumes": [
                    {"source": str(source / "nginx.conf.template"), "target": web.TEMPLATE},
                    {"source": web.TLS, "target": web.TLS},
                ],
            },
        },
    }


@pytest.mark.parametrize("blocked", ["docker", "address", "socket", None])
def test_compose_starts_only_after_all_dependencies(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    blocked: str | None,
) -> None:
    (tmp_path / "compose.json").write_text(json.dumps(settings(tmp_path)), encoding="utf-8")
    events: list[str] = []

    def command(*args: str, timeout: float) -> str:
        if "info" in args:
            events.append("docker")
            return '["name=userns"]' if blocked == "docker" else '["name=seccomp"]'
        if args[0] == "/usr/sbin/ip":
            events.append("address")
            address = "192.0.2.3" if blocked == "address" else "192.0.2.2"
            return json.dumps([{"addr_info": [{"local": address}]}])
        assert args == (
            *runtime.project_command(tmp_path, "existing-kvazar"),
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
        )
        events.append("up")
        return ""

    def peer(directory: Path, uid: int, gid: int, timeout: float) -> None:
        assert (directory, uid, gid) == (tmp_path, 12345, 12346)
        events.append("socket")
        if blocked == "socket":
            raise RuntimeError("rejected")

    monkeypatch.setattr(runtime, "command", command)
    monkeypatch.setattr(runtime, "verify_socket", peer)
    monkeypatch.setattr(time, "sleep", lambda _: None)
    if blocked == "docker":
        with pytest.raises(ValueError, match="without UID remapping"):
            runtime.run("start", tmp_path)
        assert events == ["docker"]
    elif blocked is not None:
        clock = iter([0, 0, 0, *([0] if blocked == "socket" else []), runtime.READY_SECONDS])
        monkeypatch.setattr(time, "monotonic", lambda: next(clock))
        with pytest.raises(RuntimeError, match="Timed out waiting for"):
            runtime.run("start", tmp_path)
        assert events == (
            ["docker", "address", "socket"] if blocked == "socket" else ["docker", "address"]
        )
    else:
        runtime.run("start", tmp_path)
        assert events == ["docker", "address", "socket", "up"]


def test_socket_probe_checks_ownership_and_runs_after_dropping_groups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    peer = Mock()
    peer.lstat.return_value = SimpleNamespace(st_mode=0o100600, st_uid=0, st_nlink=1)
    peer.read_bytes.return_value = b"12345\n"
    endpoint = Mock()
    endpoint.lstat.return_value = SimpleNamespace(st_mode=0o140660, st_uid=0, st_gid=12346)
    monkeypatch.setattr(runtime, "API_PEER", peer)
    monkeypatch.setattr(runtime, "API_SOCKET", endpoint)
    (tmp_path / "web_runtime.py").write_bytes(b"fixture runner")
    process = Mock(return_value=subprocess.CompletedProcess([], 0))
    monkeypatch.setattr(subprocess, "run", process)
    runtime.verify_socket(tmp_path, 12345, 12346, 4)
    assert process.call_args.kwargs["user"] == 12345
    assert process.call_args.kwargs["group"] == 12346
    assert process.call_args.kwargs["extra_groups"] == []
    assert process.call_args.kwargs["input"] == b"fixture runner"
    peer.read_bytes.return_value = b"12344\n"
    process.reset_mock()
    with pytest.raises(RuntimeError, match="peer does not match"):
        runtime.verify_socket(tmp_path, 12345, 12346, 4)
    process.assert_not_called()


@pytest.mark.skipif(os.name != "posix", reason="Disposable Unix socket")
@pytest.mark.parametrize("accepted", [True, False])
def test_socket_probe_requires_a_correlated_success_reply(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    accepted: bool,
) -> None:
    endpoint = tmp_path / "s"
    monkeypatch.setattr(runtime, "API_SOCKET", endpoint)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(endpoint))
        listener.listen(1)
        listener.settimeout(4)

        def respond() -> None:
            conn, _ = listener.accept()
            with conn, conn.makefile("rb") as stream:
                conn.settimeout(4)
                request = json.loads(stream.read())
                assert request == {
                    "version": 1,
                    "request_id": runtime.REQUEST_ID,
                    "operation": "capabilities.list",
                    "params": {},
                }
                reply: dict[str, Any] = {"version": 1, "request_id": request["request_id"]}
                if accepted:
                    reply["result"] = []
                else:
                    reply["error"] = {"code": "NATIVE_UNAVAILABLE"}
                conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")

        with ThreadPoolExecutor() as pool:
            response = pool.submit(respond)
            if accepted:
                runtime.probe_socket()
            else:
                with pytest.raises(RuntimeError, match="readiness probe was rejected"):
                    runtime.probe_socket()
            response.result()


def test_stop_only_stops_the_installed_compose_services(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "compose.json").write_text(json.dumps(settings(tmp_path)), encoding="utf-8")
    command = Mock()
    monkeypatch.setattr(runtime, "command", command)
    runtime.run("stop", tmp_path)
    command.assert_called_once_with(
        *runtime.project_command(tmp_path, "existing-kvazar"), *runtime.STOP, timeout=35
    )


def test_missing_local_image_cannot_publish_deployment(monkeypatch: pytest.MonkeyPatch) -> None:
    command = Mock(side_effect=RuntimeError("image not found"))
    monkeypatch.setattr(runtime, "command", command)
    with pytest.raises(InstallError, match="Cannot inspect the local backend image"):
        web.freeze_images(settings(Path("/example")))
    assert command.call_count == 1
    assert command.call_args.args[-1] == "existing-kvazar-backend"


@pytest.mark.skipif(os.name != "posix", reason="POSIX release selection and systemd links")
def test_upgrade_and_rollback_keep_project_tls_and_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    web_root = tmp_path / "web"
    tls = web_root / "tls"
    tls.mkdir(parents=True)
    certificate = tls / "cert.pem"
    database = tmp_path / "web.sqlite"
    certificate.write_bytes(b"fixture certificate")
    database.write_bytes(b"fixture data")
    units = tmp_path / "units"
    units.mkdir()
    deploy = tmp_path / "deploy"
    source = deploy / "compose"
    target_units = deploy / "systemd"
    source.mkdir(parents=True)
    target_units.mkdir()
    for path in (
        source / ".env",
        source / "nginx.conf.template",
        source / "web_runtime.py",
        target_units / web.UNIT,
    ):
        path.write_text("fixture\n", encoding="utf-8")
    store = storage.Store(web_root / "deployment")
    selected = store.pointer / "current"
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())
    monkeypatch.setattr(web, "OWNER_UID", os.geteuid())
    monkeypatch.setattr(web, "WEB_ROOT", web_root)
    monkeypatch.setattr(web, "UNIT_DIR", units)
    monkeypatch.setattr(web, "verify_loaded", Mock())
    config = settings(source)
    image_missing = False

    def command(*args: str, timeout: float = 10) -> str:
        if "--format" in args and "config" in args:
            return json.dumps(config)
        if "inspect" in args:
            image = args[-1]
            if image_missing:
                raise RuntimeError("image not found")
            if image.startswith("kvazar-web-local/"):
                return "sha256:" + image.rpartition(":")[2]
            return "sha256:" + ("a" if image.endswith("backend") else "b") * 64
        return ""

    def selection() -> dict[str, Any]:
        parsed: dict[str, Any] = json.loads((selected / "compose.json").read_text(encoding="utf-8"))
        return parsed

    stopped: list[str] = []

    def stop_snapshot(operation: str, *_args: str) -> None:
        if operation == "stop":
            stopped.append(
                selection()["services"]["nginx"]["environment"]["KVAZAR_WEB_BIND_ADDRESS"]
            )

    systemctl = Mock(side_effect=stop_snapshot)
    monkeypatch.setattr(runtime, "command", command)
    monkeypatch.setattr(web, "systemctl", systemctl)
    web.configure("enable", tmp_path)
    first = selection()
    assert first["services"]["backend"]["image"] == "kvazar-web-local/backend:" + "a" * 64
    assert "build" not in first["services"]["backend"]
    assert first["services"]["nginx"]["environment"]["FILTER"] == "test$$"
    assert (units / web.UNIT).readlink() == selected / web.UNIT
    config = settings(source, "192.0.2.4")
    web.configure("enable", tmp_path)
    assert selection()["name"] == first["name"]
    assert selection() != first
    image_missing = True
    with pytest.raises(InstallError, match="Cannot inspect the local backend image"):
        web.configure("rollback", tmp_path)
    assert stopped == ["192.0.2.2"]
    image_missing = False
    web.configure("rollback", tmp_path)
    assert selection() == first
    assert stopped == ["192.0.2.2", "192.0.2.4"]
    config["name"] = "foreign-project"
    with pytest.raises(InstallError, match="existing Compose project name"):
        web.configure("enable", tmp_path)
    web.configure("disable", tmp_path)
    assert systemctl.call_args == call("disable", "--now", web.UNIT)
    assert certificate.read_bytes() == b"fixture certificate"
    assert database.read_bytes() == b"fixture data"
