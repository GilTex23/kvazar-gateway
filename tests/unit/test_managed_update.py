import os
import shutil
import subprocess
import sys
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from test_update_https import (  # noqa: F401
    ADDRESS,
    NAME,
    certificates,
    configure_https,
    https_deployment,
    real_panel_probe,
    serve_panel,
    tls_panel,
)

from deploy.compose import web_runtime
from scripts import migrate_rc1
from scripts.kvazar_install import (
    api,
    host,
    panel_address,
    storage,
    update_runtime,
    update_source,
    web,
)
from scripts.kvazar_install import managed_update as update
from scripts.kvazar_install.artifacts import InstallError, file_sha256
from scripts.kvazar_install.native import Paths, update_observation

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX Git, release selectors and fsync")
real_panel_health = update_runtime.panel_health


def test_optional_routing_provenance_keeps_the_worker_format_compatible() -> None:
    name = "agent/kvazar_agent/operations.py"
    previous = "afaebfb8260450554a9328ba7e56a43259f4f7491271a3e2ebd14f4414da2da9"
    candidate = file_sha256(Path(__file__).resolve().parents[2] / name)
    assert update_source.compatible_format(name, previous, candidate)
    assert not update_source.compatible_format(name, previous, "0" * 64)


def test_subscription_reload_keeps_older_journals_compatible() -> None:
    name = "agent/kvazar_agent/management_journal.py"
    previous = "f6fd7213f17089a8b2c17105715df5e3e2544852c008437a87514b2d27360f8f"
    candidate = file_sha256(Path(__file__).resolve().parents[2] / name)
    assert update_source.compatible_format(name, previous, candidate)
    assert update_source.compatible_format(name, candidate, previous)
    assert not update_source.compatible_format(name, previous, "0" * 64)


@pytest.mark.parametrize("legacy_entrypoint", [False, True], ids=["missing", "null"])
def test_legacy_https_layout_can_gain_explicit_listener_launcher(legacy_entrypoint: bool) -> None:
    address = "192.0.2.2"
    origin = f"https://{address}:8443"
    old: dict[str, Any] = {
        "services": {
            "backend": {
                "environment": {"KVAZAR_WEB_ORIGIN": origin},
                "volumes": [{"source": "/var/lib/kvazar-web", "target": "/var/lib/kvazar-web"}],
            },
            "nginx": {
                "network_mode": "host",
                "environment": {
                    "KVAZAR_WEB_BIND_ADDRESS": address,
                    "KVAZAR_WEB_HTTPS_PORT": "8443",
                    "KVAZAR_WEB_AUTHORITY": f"{address}:8443",
                    "NGINX_ENVSUBST_FILTER": "legacy",
                },
                "volumes": [{"source": "/old/template", "target": web.TEMPLATE}],
            },
        }
    }
    if legacy_entrypoint:
        old["services"]["nginx"]["entrypoint"] = None
    new = deepcopy(old)
    backend, nginx = (new["services"][name] for name in ("backend", "nginx"))
    backend["environment"].update(KVAZAR_WEB_BIND_ADDRESS=address, KVAZAR_WEB_HTTP_PORT="")
    nginx["environment"].update(KVAZAR_WEB_HTTP_PORT="", NGINX_ENVSUBST_FILTER="configurable")
    nginx["entrypoint"] = list(web.NGINX_ENTRYPOINT)
    nginx["volumes"] = [
        {"source": "/new/template", "target": web.TEMPLATE},
        {"source": "/new/nginx-listeners.sh", "target": web.LISTENERS},
    ]

    layout = update_runtime.compose_layout(old)
    assert update_runtime.compose_layout(new) == layout
    assert web_runtime.endpoints(new) == web_runtime.endpoints(old)

    for fields in ([], ["/bin/sh", "/unexpected.sh"]):
        unsafe = deepcopy(new)
        unsafe["services"]["nginx"]["entrypoint"] = fields
        assert update_runtime.compose_layout(unsafe) != layout

    changed = deepcopy(new)
    changed["services"]["backend"]["volumes"][0]["source"] = "/another/database"
    assert update_runtime.compose_layout(changed) != layout
    changed = deepcopy(new)
    changed["services"]["nginx"]["network_mode"] = "bridge"
    assert update_runtime.compose_layout(changed) != layout

    backend["environment"]["KVAZAR_WEB_HTTP_PORT"] = "8080"
    nginx["environment"]["KVAZAR_WEB_HTTP_PORT"] = "8080"
    assert update_runtime.compose_layout(new) == layout
    assert web_runtime.endpoints(new) != web_runtime.endpoints(old)


def test_trusted_channel_and_explicit_version_use_exact_commits(tmp_path: Path) -> None:
    if not shutil.which("git"):
        pytest.skip("Git is required for the local trusted-origin fixture")
    origin = tmp_path / "origin"
    origin.mkdir()

    def git(*args: str) -> str:
        return subprocess.check_output(
            (
                "git",
                "-C",
                str(origin),
                "-c",
                "user.name=Fixture",
                "-c",
                "user.email=fixture@example.invalid",
                *args,
            ),
            text=True,
        ).strip()

    git("init", "--initial-branch=main")
    source = origin / "version"
    source.write_text("first\n", encoding="utf-8")
    git("add", "version")
    git("commit", "-m", "First")
    old = git("rev-parse", "HEAD")
    git("tag", "v1.0.0")
    source.write_text("second\n", encoding="utf-8")
    git("commit", "-am", "Second")
    new = git("rev-parse", "HEAD")
    git("tag", "v2.0.0-rc")
    git("checkout", "-b", "dev", old)
    source.write_text("unreviewed\n", encoding="utf-8")
    git("commit", "-am", "Unreviewed")
    development = git("rev-parse", "HEAD")
    git("tag", "v3.0.0")

    def resolve(name: str, channel: str, ref: str | None = None) -> str:
        check = tmp_path / name
        check.mkdir()
        return update_source.resolve(check, str(origin), channel, ref)

    assert resolve("main", "main") == new
    assert resolve("stable", "stable") == old
    assert resolve("explicit-tag", "main", "v1.0.0") == old
    assert resolve("explicit-sha", "main", old) == old
    assert resolve("dev", "dev") == development
    assert resolve("dev-ref", "dev", "origin/dev") == development
    assert resolve("dev-sha", "dev", development) == development
    assert resolve("dev-base", "dev", old) == old
    with pytest.raises(InstallError, match="origin/dev"):
        resolve("dev-stable", "dev", "v3.0.0")
    with pytest.raises(InstallError, match="origin/main"):
        resolve("wrong-channel", "main", "origin/dev")
    with pytest.raises(InstallError, match="outside the origin/dev"):
        resolve("main-only", "dev", new)
    with pytest.raises(InstallError, match="outside the origin/main"):
        resolve("dev-only", "main", development)
    with pytest.raises(InstallError, match="outside protected"):
        resolve("outside", "main", "v3.0.0")
    assert source.read_text(encoding="utf-8") == "unreviewed\n"
    extracted = tmp_path / "source"
    extracted.mkdir()
    update_source.archive(tmp_path / "main", new, extracted)
    assert (extracted / "version").read_text(encoding="utf-8") == "second\n"


@pytest.fixture
def deployment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[update.Update, update.Selection, update.Release, list[str], Path]:
    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    paths = Paths(tmp_path / "runtime", tmp_path / "config", tmp_path / "state", tmp_path / "run")
    for path in (paths.runtime, paths.config):
        path.mkdir()
    manager = update.Update(paths)
    manager.web = storage.Store(tmp_path / "web")
    for store in (manager.app, manager.web):
        store.prepare()

    def release(commit: str) -> update.Release:
        def stage(path: Path) -> None:
            (path / "fixture").write_text(commit, encoding="utf-8")

        native = manager.app.stage(stage)
        web = manager.web.stage(stage)
        return update.Release(commit * 40, native.name, web.name)

    state = update.Selection(release("a"))
    target = release("b")
    manager.app.select(manager.app.releases / state.current.app, None)
    manager.web.select(manager.web.releases / state.current.web, None)
    update.save(manager.state, asdict(state))
    ca = tmp_path / "ca"
    ca.touch()
    update.save(
        manager.settings,
        {
            "source": "https://example.invalid/fixture.git",
            "channel": "main",
            "ca": str(ca),
            "formats": {},
        },
    )
    calls: list[str] = []
    monkeypatch.setattr(update, "locked", nullcontext)
    monkeypatch.setattr(update, "lock", lambda _path: nullcontext())
    monkeypatch.setattr(update, "safe_roots", lambda _paths: None)
    monkeypatch.setattr(manager, "check_release", lambda _release, **_kwargs: None)
    monkeypatch.setattr(update_runtime, "units_ready", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(update_runtime, "managed_links", lambda *_args: None)
    monkeypatch.setattr(update_runtime, "stopped_provisioning", lambda _runtime: None)
    monkeypatch.setattr(update_runtime, "candidate_runtime", lambda *_args: None)
    monkeypatch.setattr(
        update_runtime, "gateway_health", lambda _runtime: ("GATEWAY", b"42", b"43")
    )
    monkeypatch.setattr(update_runtime, "panel_health", lambda _release, _ca: "READY")
    monkeypatch.setattr(web, "systemctl", lambda *args: calls.append(" ".join(args)))
    monkeypatch.setattr(api, "systemctl", lambda *args: calls.append(" ".join(args)))
    return manager, state, target, calls, ca


@pytest.mark.parametrize("channel", ["main", "stable"])
def test_rc1_prepare_and_undo_preserve_settings_and_previous_release(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    channel: str,
) -> None:
    manager, state, target, calls, _ = deployment
    monkeypatch.setattr(migrate_rc1, "RC1", state.current.revision)
    monkeypatch.setattr(migrate_rc1, "safe_roots", lambda _paths: None)
    previous = update.Selection(state.current, target)
    update.save(manager.state, asdict(previous))
    settings = {
        **update.load(manager.settings),
        "channel": channel,
        "source": "git@example.invalid:project/app.git",
        "ssh_config": "/root/.ssh/fixture.conf",
        "formats": {"fixture": "a" * 64},
        "extra": {"value": "preserved"},
    }
    update.save(manager.settings, settings)
    original = manager.settings.read_bytes()
    receipt = manager.settings.with_name("rc1-channel.json")
    migrate_rc1.migrate(manager, "status")
    output = capsys.readouterr().out
    assert channel in output and "example.invalid" not in output and "fixture" not in output

    def resolve(
        repo: Path, source: str, selected: str, ref: str | None, *, ssh_config: Path
    ) -> str:
        assert source == settings["source"] and ssh_config == Path("/root/.ssh/fixture.conf")
        assert selected == "stable" and ref is None
        return target.revision

    monkeypatch.setattr(update_source, "resolve", resolve)
    monkeypatch.setattr(update_source, "revision", lambda repo, ref: target.revision)
    monkeypatch.setattr(update_source, "git", lambda *args, **kwargs: state.current.revision)
    migrate_rc1.migrate(manager, "prepare", target.revision)
    assert update.load(manager.settings) == {**settings, "channel": "stable"}
    assert manager.settings.stat().st_mode & 0o777 == 0o600
    if channel == "main":
        assert receipt.stat().st_mode & 0o777 == 0o600
        update.save(manager.settings, {**settings, "channel": "stable", "extra": False})
        with pytest.raises(InstallError):
            migrate_rc1.migrate(manager, "restore-main")
        update.save(manager.settings, {**settings, "channel": "stable"})
        migrate_rc1.migrate(manager, "restore-main")
    else:
        with pytest.raises(InstallError):
            migrate_rc1.migrate(manager, "restore-main")
    assert not receipt.exists()
    assert manager.settings.read_bytes() == original
    assert update.Selection.read(manager.state) == previous and not calls


@pytest.mark.parametrize(
    "fault", ["tag", "ancestry", "channel", "pending", "revision", "moved", "format"]
)
def test_rc1_migration_refuses_before_mutation(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    fault: str,
) -> None:
    manager, state, target, calls, _ = deployment
    base = state.current.revision
    monkeypatch.setattr(migrate_rc1, "RC1", base if fault != "revision" else "0" * 40)
    monkeypatch.setattr(migrate_rc1, "safe_roots", lambda _paths: None)
    if fault == "pending":
        update.save(manager.state, asdict(update.Selection(state.current, pending=target)))
    if fault in {"channel", "moved"}:
        update.save(
            manager.settings,
            {**update.load(manager.settings), "channel": "dev" if fault == "channel" else "stable"},
        )
    current = manager.settings.read_bytes(), manager.state.read_bytes()
    approved = target.revision if fault != "format" else "b" * 64

    def resolve(*args: object, **kwargs: object) -> str:
        return "c" * 40 if fault == "moved" else approved

    monkeypatch.setattr(update_source, "resolve", resolve)
    monkeypatch.setattr(
        update_source, "revision", lambda repo, ref: base if fault == "tag" else approved
    )
    monkeypatch.setattr(
        update_source, "git", lambda *args, **kwargs: "" if fault == "ancestry" else base
    )
    monkeypatch.setattr(update_source, "archive", lambda *args: pytest.fail("Unexpected staging"))
    with pytest.raises(InstallError):
        migrate_rc1.migrate(manager, "apply" if fault == "moved" else "prepare", approved)
    assert update_source.resolve is resolve
    assert (manager.settings.read_bytes(), manager.state.read_bytes()) == current
    assert not manager.settings.with_name("rc1-channel.json").exists() and not calls


def test_rc1_rejects_modified_controller(tmp_path: Path) -> None:
    (tmp_path / "unexpected.py").touch()
    with pytest.raises(SystemExit, match="original RC1"):
        migrate_rc1.verify_controller(tmp_path)


def test_live_switch_and_rollback_restart_only_the_management_stack(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
) -> None:
    manager, state, target, calls, ca = deployment
    manager.switch(state, target, ca, action="updated")
    assert manager.app.selected()[0] == manager.app.releases / target.app
    assert manager.web.selected()[0] == manager.web.releases / target.web
    assert calls == [
        "stop kvazar-gateway-web.service",
        "stop kvazar-gateway-api.socket kvazar-gateway-api.service",
        "daemon-reload",
        "start kvazar-gateway-api.socket",
        "start kvazar-gateway-web.service",
    ]
    assert update.Selection.read(manager.state) == update.Selection(target, state.current)
    manager.run("rollback", None)
    assert update.Selection.read(manager.state) == update.Selection(state.current, target)


def test_update_check_leaves_both_selections_and_redacts_history(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, installed, target, system_changes, _ = deployment
    revision = installed.current.revision
    monkeypatch.setattr(update_source, "resolve", lambda *_args, **_kwargs: target.revision)
    monkeypatch.setattr(update_source, "git", lambda *_args, **_kwargs: revision)
    manager.report("failed", revision, target.revision, reason="synthetic private diagnostic")
    manager.run("check", None)
    report = update_observation(manager.paths)
    assert report["current_revision"] == revision
    assert report["availability"]["target_revision"] == target.revision
    assert report["availability"]["available"] is True
    assert report["history"][0]["result"] == "failed"
    assert "private diagnostic" not in repr(report)
    assert system_changes == []
    assert update.Selection.read(manager.state) == installed


def test_channel_cli_changes_only_settings_then_updates_and_rolls_back(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manager, installed, target, calls, _ca = deployment
    settings = update.load(manager.settings)
    settings["ssh_config"] = "/root/.ssh/fixture.conf"
    settings["source"] = "git@example.invalid:project/app.git"
    update.save(manager.settings, settings)
    monkeypatch.setattr(update, "Update", lambda _paths: manager)
    monkeypatch.setattr(host, "inspect_platform", lambda: None)
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def cli(*args: str) -> int:
        monkeypatch.setattr(sys, "argv", ["kvazar-gateway", *args])
        return update.main()

    def resolve(
        _repo: Path, source: str, channel: str, ref: str | None, *, ssh_config: Path | None
    ) -> str:
        assert source == settings["source"]
        assert ssh_config == Path(settings["ssh_config"])
        if channel == "stable":
            raise InstallError("No stable tag")
        return target.revision if channel == "dev" else installed.current.revision

    monkeypatch.setattr(update_source, "resolve", resolve)
    monkeypatch.setattr(update_source, "is_ancestor", lambda *_args: True)
    monkeypatch.setattr(update_source, "archive", lambda *_args: None)
    monkeypatch.setattr(update_source, "formats", lambda _repo: {})
    monkeypatch.setattr(
        update_runtime, "stage_native", lambda *_args: manager.app.releases / target.app
    )
    monkeypatch.setattr(
        update_runtime, "stage_web", lambda *_args, **_kw: manager.web.releases / target.web
    )

    assert cli("update", "--show-channel") == 0
    assert capsys.readouterr().out.strip() == "main"
    for args in (("--check", "--set-channel", "dev"), ("--set-channel", "dev", target.revision)):
        with pytest.raises(SystemExit) as error:
            cli("update", *args)
        assert error.value.code == 2
    assert cli("update", "--check") == 0
    assert update_observation(manager.paths)["availability"]["available"] is False
    assert cli("update", "--set-channel", "stable") == 1
    assert update.load(manager.settings) == settings
    assert cli("update", "--set-channel", "dev") == 0
    assert update.load(manager.settings) == {**settings, "channel": "dev"}
    assert update_observation(manager.paths)["availability"] is None
    assert cli("update", "--check") == 0
    assert update_observation(manager.paths)["availability"]["target_revision"] == target.revision
    assert update.Selection.read(manager.state) == installed
    assert calls == []
    assert cli("update") == 0
    assert update.Selection.read(manager.state) == update.Selection(target, installed.current)
    assert cli("rollback") == 0
    assert update.Selection.read(manager.state) == update.Selection(installed.current, target)
    assert update.LoadSettings(manager.settings).channel == "dev"


def test_channel_change_rejects_pending_and_requires_explicit_divergent_target(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, installed, target, calls, _ca = deployment
    update.save(manager.state, asdict(update.Selection(installed.current, pending=target)))
    with pytest.raises(InstallError, match="interrupted"):
        manager.run("update", None, set_channel="dev")
    assert update.LoadSettings(manager.settings).channel == "main"
    assert update.Selection.read(manager.state).pending == target
    update.save(manager.state, asdict(installed))
    monkeypatch.setattr(update_source, "resolve", lambda *_args, **_kw: target.revision)
    monkeypatch.setattr(update_source, "is_ancestor", lambda *_args: False)
    manager.run("update", None, set_channel="dev")
    with pytest.raises(InstallError, match="fast-forward"):
        manager.run("update", None)
    assert calls == []
    assert update.Selection.read(manager.state) == installed


def test_panel_address_failure_and_later_update_keep_paired_history(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, candidate, calls, ca = deployment
    updated = manager.web.stage(lambda _path: None)
    address = update.Release(state.current.revision, state.current.app, updated.name)
    approved: list[str] = []
    reject = True

    def health(release: Path, _ca: Path) -> str:
        if release.name == address.web and reject:
            raise InstallError("Synthetic HTTPS failure")
        return "READY"

    monkeypatch.setattr(update_runtime, "panel_health", health)
    monkeypatch.setattr(update_runtime, "compose_config", lambda path: {"fixture": path.name})
    monkeypatch.setattr(
        panel_address, "sync_dns", lambda _, config: approved.append(config["fixture"])
    )
    with pytest.raises(InstallError, match="previous endpoint was verified"):
        panel_address.switch(manager, state, address, ca)
    assert update.Selection.read(manager.state) == state and approved == [state.current.web]
    assert calls == ([f"stop {web.UNIT}", "daemon-reload", f"start {web.UNIT}"] * 2)
    reject = False
    panel_address.switch(manager, state, address, ca)
    changed = update.Selection(address, state.previous)
    assert update.Selection.read(manager.state) == changed
    manager.switch(changed, candidate, ca, action="updated")
    assert update.Selection.read(manager.state) == update.Selection(candidate, address)
    manager.run("rollback", None)
    assert update.Selection.read(manager.state) == update.Selection(address, candidate)


@pytest.mark.parametrize("with_ssh", [False, True])
def test_adopt_update_and_rollback_verify_the_hostname_over_tls(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    https_deployment: dict[str, Any],  # noqa: F811
    tls_panel: tuple[int, Path, list[str | None], list[tuple[str, str]]],  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_ssh: bool,
) -> None:
    manager, state, target, _calls, _old_ca = deployment
    port, ca, names, requests = tls_panel
    authority = f"{NAME}:{port}"
    configure_https(https_deployment, authority, port)
    monkeypatch.setattr(update_runtime, "panel_health", real_panel_health)
    manager.state.unlink()
    monkeypatch.setattr(update, "Paths", lambda: manager.paths)
    monkeypatch.setattr(update, "Update", lambda _paths: manager)
    monkeypatch.setattr(update, "app_inputs", lambda _source: {})
    monkeypatch.setattr(update, "read_app", lambda _path: {"files": {}})
    monkeypatch.setattr(update, "read_core", lambda *_: None)
    monkeypatch.setattr(update, "install_controller", lambda *_: None)
    monkeypatch.setattr(update, "install_cli", lambda *_: None)
    monkeypatch.setattr(host, "inspect_platform", lambda: "debian")
    monkeypatch.setattr(update_runtime, "check_images", lambda _panel: None)
    monkeypatch.setattr(update_source, "formats", lambda _baseline: {})
    source = (
        "git@example.invalid:fixture.git" if with_ssh else "https://example.invalid/fixture.git"
    )
    ssh_config = tmp_path / "fixture.conf" if with_ssh else None
    if ssh_config is not None:
        ssh_config.touch(mode=0o600)

        def verify(path: Path, *, directory: bool = False) -> None:
            if path.is_relative_to(tmp_path):
                storage.verify_path(path, directory=directory)

        monkeypatch.setattr(update_source, "verify_path", verify)
    update.adopt(tmp_path, state.current.revision, source, "main", ca, ssh_config=ssh_config)
    assert update.LoadSettings(manager.settings).ssh_config == ssh_config
    assert update.Selection.read(manager.state) == state
    manager.switch(state, target, ca, action="updated")
    assert update.Selection.read(manager.state) == update.Selection(target, state.current)
    manager.run("rollback", None)
    assert update.Selection.read(manager.state) == update.Selection(state.current, target)
    assert names == [NAME] * 8
    assert requests == [("/api/v1/auth/setup", authority), ("/", authority)] * 4


def test_http_only_update_and_rollback_without_ca(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    https_deployment: dict[str, Any],  # noqa: F811
    real_panel_probe: None,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, calls, ca = deployment
    settings = update.LoadSettings(manager.settings)
    ca.unlink()
    update.save(
        manager.settings,
        {"source": settings.source, "channel": settings.channel, "ca": None, "formats": {}},
    )
    monkeypatch.setattr(update_runtime, "panel_health", real_panel_health)
    monkeypatch.setattr(update_source, "resolve", lambda *_args, **_kwargs: target.revision)
    monkeypatch.setattr(update_source, "git", lambda *_args, **_kwargs: state.current.revision)
    monkeypatch.setattr(update_source, "archive", lambda *_args: None)
    monkeypatch.setattr(update_source, "formats", lambda _source: {})
    monkeypatch.setattr(
        update_runtime, "stage_native", lambda *_args: manager.app.releases / target.app
    )

    def stage_web(_current: Path, _source: Path, *, ca: Path | None) -> Path:
        assert ca is None and not calls
        return manager.web.releases / target.web

    monkeypatch.setattr(update_runtime, "stage_web", stage_web)
    with serve_panel(0, None) as (port, names, requests):
        for service in ("backend", "nginx"):
            https_deployment["services"][service]["environment"].update(
                KVAZAR_WEB_BIND_ADDRESS=ADDRESS, KVAZAR_WEB_HTTP_PORT=str(port)
            )
        manager.run("update", None)
        assert update.Selection.read(manager.state) == update.Selection(target, state.current)
        manager.run("rollback", None)
        assert update.Selection.read(manager.state) == update.Selection(state.current, target)
    assert names == []
    assert requests == [("/api/v1/auth/setup", f"{ADDRESS}:{port}"), ("/", f"{ADDRESS}:{port}")] * 3
    assert not any("dnsmasq" in call or "xray" in call for call in calls)


def test_unhealthy_panel_restores_both_selections_and_clears_the_journal(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, _calls, ca = deployment

    def health(release: Path, _ca: Path) -> str:
        if release.name == target.web:
            raise InstallError("Synthetic panel health check failed")
        return "READY"

    monkeypatch.setattr(update_runtime, "panel_health", health)
    with pytest.raises(InstallError, match="previous deployment is verified"):
        manager.switch(state, target, ca, action="updated")
    assert update.Selection.read(manager.state) == state
    manager.check_selection(state)
    assert "Synthetic panel health check failed" in manager.log.read_text(encoding="utf-8")


def test_rollback_does_not_depend_on_the_current_panel_responding(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, _calls, ca = deployment
    manager.switch(state, target, ca, action="updated")

    def health(release: Path, _ca: Path) -> str:
        assert release.name == state.current.web
        return "READY"

    monkeypatch.setattr(update_runtime, "panel_health", health)
    manager.run("rollback", None)
    assert update.Selection.read(manager.state).current == state.current


def test_repeat_run_already_current_and_interrupted_recovery(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, calls, _ca = deployment
    monkeypatch.setattr(update_source, "resolve", lambda *_args, **_kw: state.current.revision)
    manager.run("update", None)
    assert calls == []
    assert "up_to_date" in manager.log.read_text(encoding="utf-8")
    update.save(manager.state, asdict(update.Selection(state.current, pending=target)))
    manager.app.select(manager.app.releases / target.app, manager.app.releases / state.current.app)
    manager.run("rollback", None)
    manager.check_selection(state)
    assert update.Selection.read(manager.state) == state


def test_explicit_update_stages_both_releases_before_switch(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, calls, _ca = deployment

    def select(
        _repo: Path, _source: str, _channel: str, ref: str | None, *, ssh_config: Path | None
    ) -> str:
        assert ref == "v2.0.0"
        assert ssh_config is None
        return target.revision

    def stage_web(_current: Path, _source: Path, *, ca: Path | None = None) -> Path:
        assert calls == []
        manager.check_selection(state)
        return manager.web.releases / target.web

    monkeypatch.setattr(update_source, "resolve", select)
    monkeypatch.setattr(update_source, "archive", lambda *_args: None)
    monkeypatch.setattr(update_source, "formats", lambda _repo: {})
    monkeypatch.setattr(
        update_runtime, "stage_native", lambda *_args: manager.app.releases / target.app
    )
    monkeypatch.setattr(update_runtime, "stage_web", stage_web)
    manager.run("update", "v2.0.0")
    assert update.Selection.read(manager.state) == update.Selection(target, state.current)


def test_incompatible_state_format_never_stops_management(
    deployment: tuple[update.Update, update.Selection, update.Release, list[str], Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager, state, target, calls, _ca = deployment
    monkeypatch.setattr(update_source, "resolve", lambda *_args, **_kw: target.revision)
    monkeypatch.setattr(update_source, "archive", lambda *_args: None)
    monkeypatch.setattr(update_source, "formats", lambda _repo: {"schema": "changed"})
    with pytest.raises(InstallError, match="persistent format"):
        manager.run("update", "v2.0.0")
    assert calls == []
    assert update.Selection.read(manager.state) == state


def test_ssh_config_requires_protected_file_and_ancestors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    directory = tmp_path / "ssh fixture"
    directory.mkdir(mode=0o700)
    config = directory / "private.conf"
    config.touch(mode=0o600)
    source = "git@example.invalid:project/app.git"

    def verify(path: Path, *, directory: bool = False) -> None:
        if path.is_relative_to(tmp_path):
            storage.verify_path(path, directory=directory)

    monkeypatch.setattr(update_source, "verify_path", verify)
    assert update_source.ssh_config_for(source, config) == config
    with pytest.raises(InstallError, match="requires a trusted SSH Git origin"):
        update_source.ssh_config_for("https://example.invalid/app.git", config)
    with pytest.raises(InstallError, match="absolute, normalized"):
        update_source.ssh_config_for(source, Path("private.conf"))
    with pytest.raises(InstallError, match="absolute, normalized"):
        update_source.ssh_config_for(source, directory / ".." / "private.conf")
    link = directory / "alias.conf"
    link.symlink_to(config)
    with pytest.raises(InstallError, match="root-owned, protected"):
        update_source.ssh_config_for(source, link)
    directory.chmod(0o770)
    with pytest.raises(InstallError, match="root-owned, protected"):
        update_source.ssh_config_for(source, config)


@pytest.mark.parametrize(
    ("diagnostic", "category"),
    [
        (b"fixture@example.invalid: Permission denied (publickey).", "SSH authentication"),
        (b"Host key verification failed. fixture@example.invalid", "SSH host-key verification"),
        (b"fatal: mismatched algorithms: client sha1; server sha256", "Git object-format"),
    ],
)
def test_transport_diagnostics_do_not_repeat_git_or_ssh_output(
    diagnostic: bytes, category: str
) -> None:
    error = str(update_source.git_error("fetch", diagnostic + b" /synthetic/private/key"))
    assert error.startswith(category)
    assert "example.invalid" not in error and "synthetic" not in error
