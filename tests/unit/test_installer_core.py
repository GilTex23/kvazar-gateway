import hashlib
import json
import os
import time
from argparse import Namespace
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest

from agent.kvazar_agent import runtime
from agent.kvazar_agent.model import GatewayError
from scripts.kvazar_install import __main__ as installer
from scripts.kvazar_install import artifacts, host, native, storage
from scripts.kvazar_install.artifacts import Artifact, ChecksumError, InstallError, file_sha256
from scripts.kvazar_install.native import InstalledCore, prepare_core, read_core
from scripts.kvazar_install.storage import Store

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and symlinks")


@pytest.mark.parametrize(
    ("relative", "limit"),
    [
        ("agent/kvazar_agent/management.py", 131_072),
        ("deploy/systemd/kvazar-gateway-agent.service", 65_536),
    ],
)
def test_native_input_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, relative: str, limit: int
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())
    for source in native.app_inputs(installer.REPO).values():
        fixture = tmp_path / source.relative_to(installer.REPO)
        fixture.parent.mkdir(parents=True, exist_ok=True)
        fixture.write_bytes(b"\n")

    target = tmp_path / relative
    target.write_bytes(b"\n" * limit)
    assert target in native.app_inputs(tmp_path).values()

    target.write_bytes(b"\n" * (limit + 1))
    with pytest.raises(InstallError, match="Installer input exceeds the allowed size") as exc:
        native.app_inputs(tmp_path)
    assert str(target) in str(exc.value)
    assert f"({limit + 1} bytes, limit {limit})" in str(exc.value)


def test_update_preflight_checks_sources_without_inspecting_runtime(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(host, "inspect_platform", lambda: "arm64")
    paths = Mock(side_effect=AssertionError("Preflight attempted to inspect runtime state"))
    inputs = Mock(return_value={"artifacts.toml": installer.MANIFEST_PATH})
    monkeypatch.setattr(installer, "Paths", paths)
    monkeypatch.setattr(installer, "app_inputs", inputs)

    assert installer.run(Namespace(command="update", check=True, rollback=False)) == 0
    inputs.assert_called_once_with(installer.REPO)
    paths.assert_not_called()
    assert "Native update inputs validated" in capsys.readouterr().out


def test_native_inventory_distinguishes_legacy_releases_from_staged_candidates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())
    python_files = {"venv/bin/python", native.LAUNCHER}
    files = {}
    for name in native.NATIVE_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Synthetic installed file\n", encoding="utf-8")
        path.chmod(0o755 if name in python_files else 0o644)
        files[name] = file_sha256(path)

    record = tmp_path / "release.json"

    def inventory(digests: dict[str, str]) -> None:
        storage.write_atomic(
            record, json.dumps({"files": digests}), mode=0o644, replace=record.exists()
        )

    inventory(files)
    assert native.read_app(tmp_path, require_current=True)["files"] == files
    dns = tmp_path / native.LOCAL_DNS_FILE
    dns.unlink()
    with pytest.raises(FileNotFoundError):
        native.read_app(tmp_path, require_current=True)

    legacy = {key: value for key, value in files.items() if key != native.LOCAL_DNS_FILE}
    inventory(legacy)
    assert native.read_app(tmp_path)["files"] == legacy
    with pytest.raises(InstallError, match="Invalid installed file inventory"):
        native.read_app(tmp_path, require_current=True)

    dns.write_text("Unindexed DNS module\n", encoding="utf-8")
    with pytest.raises(InstallError, match="Invalid installed file inventory"):
        native.read_app(tmp_path)
    dns.unlink()
    (tmp_path / "artifacts.toml").write_text("Changed file\n", encoding="utf-8")
    with pytest.raises(InstallError, match="Managed artifact integrity failed: artifacts.toml"):
        native.read_app(tmp_path)


def test_core_health_failure_keeps_selection_and_rollback_restores_version(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())
    store = Store(tmp_path / "core")
    store.prepare()

    def stage(artifact: Artifact, target: Path) -> None:
        target.write_bytes(artifact.version.encode("utf-8"))

    def stage_xray(artifact: Artifact, target: Path, _: str) -> None:
        stage(artifact, target)

    def smoke(binary: Path) -> None:
        if binary.read_bytes() == b"26.1.2":
            raise InstallError("synthetic smoke failure")

    files = ("xray", "geoip", "geosite")
    first = {name: Artifact("26.1.1", "fixture", "a" * 64) for name in files}
    second = {**first, "xray": Artifact("26.1.2", "fixture", "b" * 64)}
    original = store.publish(
        lambda path: prepare_core(path, "amd64", first, None, stage, stage_xray, smoke)
    )
    saved = read_core(original, "amd64")
    assert saved.artifacts["xray"].version == "26.1.1"

    with pytest.raises(InstallError, match="synthetic"):
        store.publish(
            lambda path: prepare_core(path, "amd64", second, saved, stage, stage_xray, smoke)
        )
    assert store.selected() == (original, None)

    installed = store.publish(
        lambda path: prepare_core(path, "amd64", second, saved, stage, stage_xray, lambda _: None)
    )
    assert isinstance(read_core(installed, "amd64"), InstalledCore)
    assert store.selected() == (installed, original)
    store.select(original, installed)
    assert read_core(original, "amd64").artifacts["xray"].version == "26.1.1"


@pytest.mark.parametrize(
    "outcome",
    [
        "UPDATED",
        "UNCHANGED",
        "UPSTREAM_ERROR",
        "INVALID_CHECKSUM",
        "ACTIVATION_FAILED",
    ],
)
def test_automatic_geo_update_keeps_a_verified_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    paths = native.Paths(
        runtime=tmp_path / "runtime", volatile=tmp_path / "run", state=tmp_path / "state"
    )
    paths.volatile.mkdir()
    paths.runtime.mkdir(mode=0o755)
    state = paths.state / "xray"
    state.mkdir(parents=True)
    paths.core.prepare()
    binary = Artifact("26.11.9", "synthetic", "a" * 64)

    def geo_pair(version: str) -> dict[str, Artifact]:
        return {
            name: Artifact(version, "synthetic", hashlib.sha256(version.encode()).hexdigest())
            for name in ("geoip", "geosite")
        }

    def copy(artifact: Artifact, target: Path) -> None:
        target.write_bytes(artifact.version.encode())

    prior_pair = geo_pair("202612072205")
    old = paths.core.publish(
        lambda folder: prepare_core(
            folder,
            "amd64",
            {"xray": binary, **prior_pair},
            None,
            copy,
            lambda value, target, _arch: copy(value, target),
            lambda _binary: None,
        )
    )
    next_pair = geo_pair("202612082205")
    active = Mock(spec=runtime.Runtime)
    active.path = state
    active.pending = state / "synthetic-pending"
    active.current_bytes.return_value = b"fixture"

    def catalog() -> dict[str, Artifact]:
        if outcome == "UPSTREAM_ERROR":
            raise InstallError("synthetic feed failure")
        return prior_pair if outcome == "UNCHANGED" else next_pair

    def download(artifact: Artifact, target: Path) -> None:
        if outcome == "INVALID_CHECKSUM" and target.name == "geosite.dat":
            raise ChecksumError("synthetic invalid checksum")
        copy(artifact, target)

    def stage(release: Path) -> None:
        assert read_core(release, "amd64").artifacts == {"xray": binary, **next_pair}
        assert paths.core.selected() == (old, None)

    def start(prior: Path, previous: Path | None) -> None:
        assert prior == old and previous is None
        active.pending.touch()

    def finish() -> None:
        current, previous = paths.core.selected()
        assert current is not None and previous == old
        assert read_core(current, "amd64").artifacts == {"xray": binary, **next_pair}
        if outcome == "ACTIVATION_FAILED":
            raise GatewayError("synthetic Xray health failure")
        active.pending.unlink()

    def recover() -> None:
        if active.pending.exists():
            paths.core.select(old, None)
            active.pending.unlink()

    active.validate_artifact.side_effect = stage
    active.begin_artifact.side_effect = start
    active.finish_artifact.side_effect = finish
    active.recover_artifact.side_effect = recover
    monkeypatch.setattr(runtime, "Runtime", lambda _path: active)
    monkeypatch.setattr(runtime, "locked", nullcontext)
    monkeypatch.setattr(native, "Paths", lambda: paths)
    monkeypatch.setattr(native, "safe_roots", lambda _paths: None)
    monkeypatch.setattr(native, "smoke_xray", lambda *_: None)
    monkeypatch.setattr(host, "inspect_platform", lambda: "amd64")
    monkeypatch.setattr(artifacts, "official_geo_pair", catalog)
    monkeypatch.setattr(artifacts, "download_verified", download)
    assert runtime.update_geo() == outcome
    assert native.geo_observation(state)["result"] == outcome
    assert not native.geo_due(state, int(time.time()))
    current, previous = paths.core.selected()
    assert current is not None
    installed = read_core(current, "amd64").artifacts
    assert installed == {"xray": binary, **(next_pair if outcome == "UPDATED" else prior_pair)}
    assert previous == (old if outcome == "UPDATED" else None)
