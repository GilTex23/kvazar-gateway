"""Coordinated native and web app selection while the data plane remains active."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from agent.kvazar_agent.model import GatewayError
from agent.kvazar_agent.runtime import Runtime, locked

from . import api, host, update_runtime, update_source, web
from .artifacts import InstallError, file_sha256
from .native import API_UNITS, Paths, app_inputs, read_app, read_core, safe_roots
from .storage import (
    RELEASE_NAME,
    Store,
    ensure_owned_dir,
    present,
    read_small,
    verify_path,
    write_atomic,
)

ROOT = Path(__file__).resolve().parents[2]
CLI = Path("/usr/local/bin/kvazar-gateway")
UPDATE_LOCK = Path("/run/kvazar-gateway-update.lock")
DEFAULT_CA = Path("/etc/kvazar-web/tls/panel-ca.crt")
ERRORS = (
    InstallError,
    GatewayError,
    RuntimeError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    subprocess.SubprocessError,
    sqlite3.Error,
)


@contextmanager
def lock(path: Path) -> Iterator[None]:
    import fcntl

    verify_path(path.parent, directory=True)
    with os.fdopen(os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600), "r+b") as handle:
        verify_path(path, mode=0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise InstallError(f"Another deployment operation holds {path.name}") from None
        yield


def save(path: Path, value: object) -> None:
    write_atomic(path, json.dumps(value, sort_keys=True) + "\n", replace=present(path))


def load(path: Path) -> dict[str, Any]:
    verify_path(path, mode=0o600)
    result: dict[str, Any] = json.loads(read_small(path))
    return result


@dataclass(frozen=True)
class Release:
    revision: str
    app: str
    web: str

    def __post_init__(self) -> None:
        if not re.fullmatch(update_source.REVISION, self.revision) or not all(
            re.fullmatch(RELEASE_NAME, name) for name in (self.app, self.web)
        ):
            raise InstallError("Invalid coordinated release record")


@dataclass(frozen=True)
class Selection:
    current: Release
    previous: Release | None = None
    pending: Release | None = None

    @classmethod
    def read(cls, path: Path) -> "Selection":
        data = load(path)
        return cls(
            Release(**data["current"]),
            Release(**data["previous"]) if data["previous"] else None,
            Release(**data["pending"]) if data["pending"] else None,
        )


class Update:
    def __init__(self, paths: Paths) -> None:
        self.paths = paths
        self.app = paths.app
        self.web = Store(web.WEB_ROOT / "deployment")
        self.runtime = Runtime(paths.state / "xray")
        self.state = paths.config / "app-deployment.json"
        self.settings = paths.config / "app-update-source.json"
        self.log = paths.config / "app-update.log"
        self.target_revision: str | None = None

    def report(self, result: str, old: str, new: str, **fields: object) -> None:
        row = json.dumps(
            {
                "result": result,
                "old_revision": old,
                "new_revision": new,
                "time_unix": int(time.time()),
                **fields,
            },
            ensure_ascii=True,
        )
        with os.fdopen(
            os.open(self.log, os.O_CREAT | os.O_NOFOLLOW | os.O_APPEND | os.O_WRONLY, 0o600),
            "a",
            encoding="utf-8",
        ) as handle:
            verify_path(self.log, mode=0o600)
            handle.write(row + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        print(row, flush=True)

    def check_selection(self, state: Selection) -> None:
        native, _ = self.app.selected()
        panel, _ = self.web.selected()
        if (
            native != self.app.releases / state.current.app
            or panel != self.web.releases / state.current.web
        ):
            raise InstallError(
                "The installed selections changed outside the managed update workflow"
            )

    def check_release(self, release: Release, *, require_current: bool = False) -> None:
        read_app(self.app.releases / release.app, require_current=require_current)
        update_runtime.check_images(self.web.releases / release.web)

    def activate(
        self, release: Release, previous: Release | None, ca: Path | None, *, preflight: bool = True
    ) -> str:
        # ExecStop must read the old web selection. Xray and DHCP are never restarted here.
        update_runtime.managed_links(self.paths)
        web.systemctl("stop", web.UNIT)
        api.systemctl("stop", *API_UNITS)
        if preflight:
            update_runtime.stopped_provisioning(self.runtime)
        self.app.select(
            self.app.releases / release.app, self.app.releases / previous.app if previous else None
        )
        self.web.select(
            self.web.releases / release.web, self.web.releases / previous.web if previous else None
        )
        api.systemctl("daemon-reload")
        api.systemctl("start", API_UNITS[0])
        web.systemctl("start", web.UNIT)
        return update_runtime.panel_health(self.web.releases / release.web, ca)

    def restore(self, state: Selection, ca: Path | None) -> None:
        assert state.pending is not None
        self.check_release(state.current)
        if (state.pending.revision, state.pending.app) == (
            state.current.revision,
            state.current.app,
        ):
            from .panel_address import activate

            activate(self, Selection(state.current, state.previous), ca)
            return
        # A previous interruption may have moved a selector before the manager reloaded.
        api.systemctl("daemon-reload")
        self.activate(state.current, state.previous, ca, preflight=False)
        update_runtime.gateway_health(self.runtime)
        save(self.state, asdict(Selection(state.current, state.previous)))

    def switch(self, state: Selection, target: Release, ca: Path | None, *, action: str) -> None:
        with locked(), lock(web.WEB_LOCK):
            self.check_selection(state)
            updating = action == "updated"
            self.check_release(target, require_current=updating)
            if updating:
                self.check_release(state.current)
            update_runtime.units_ready(self.paths, self.runtime, management_up=updating)
            update_runtime.stopped_provisioning(self.runtime)
            evidence = update_runtime.gateway_health(self.runtime)
            update_runtime.candidate_runtime(self.runtime, self.app.releases / target.app)
            panel_state = (
                update_runtime.panel_health(self.web.releases / state.current.web, ca)
                if updating
                else None
            )
            self.report("switching", state.current.revision, target.revision)
            journal = Selection(state.current, state.previous, target)
            save(self.state, asdict(journal))
            started = time.monotonic()
            try:
                new_panel_state = self.activate(target, state.current, ca)
                if panel_state is not None and new_panel_state != panel_state:
                    raise InstallError("The panel setup state changed during the update")
                if update_runtime.gateway_health(self.runtime) != evidence:
                    raise InstallError(
                        "The running gateway or DHCPv4 process changed during the update"
                    )
                save(self.state, asdict(Selection(target, state.current)))
            except ERRORS as error:
                try:
                    self.restore(journal, ca)
                except ERRORS:
                    self.report(
                        "recovery_required",
                        state.current.revision,
                        target.revision,
                        action="Retry sudo kvazar-gateway rollback to recover the previous deployment",
                    )
                    raise InstallError(
                        "Could not verify recovery; the update journal is retained"
                    ) from error
                self.report(
                    "restored",
                    state.current.revision,
                    target.revision,
                    installed_revision=state.current.revision,
                    reason=str(error),
                    management_seconds=round(time.monotonic() - started, 3),
                )
                raise InstallError("Update failed; the previous deployment is verified") from error
            self.report(
                action,
                state.current.revision,
                target.revision,
                installed_revision=target.revision,
                gateway_mode=evidence[0],
                xray_process_preserved=True,
                dhcp_process_preserved=True,
                management_seconds=round(time.monotonic() - started, 3),
                action="None",
            )

    def run(self, action: str, ref: str | None, *, set_channel: str | None = None) -> None:
        safe_roots(self.paths)
        selected = LoadSettings(self.settings)
        state = Selection.read(self.state)
        if action == "show-channel":
            print(selected.channel)
            return
        if state.pending:
            if action == "check" or set_channel is not None:
                raise InstallError(
                    "Recover the interrupted deployment before checking or changing channels"
                )
            with locked(), lock(web.WEB_LOCK):
                self.restore(state, selected.ca)
            self.report(
                "recovered",
                state.current.revision,
                state.pending.revision,
                installed_revision=state.current.revision,
                action="None",
            )
            return
        self.check_selection(state)
        if action == "rollback":
            if state.previous is None:
                raise InstallError("There is no previous coordinated app and web release")
            self.target_revision = state.previous.revision
            self.switch(state, state.previous, selected.ca, action="rolled_back")
            return
        with tempfile.TemporaryDirectory(prefix="candidate-", dir=self.paths.runtime) as temporary:
            work = Path(temporary)
            git_repo = work / "git"
            git_repo.mkdir()
            channel = selected.channel if set_channel is None else set_channel
            target = update_source.resolve(
                git_repo, selected.source, channel, ref, ssh_config=selected.ssh_config
            )
            self.target_revision = target
            if len(target) != len(state.current.revision):
                raise InstallError(
                    "The trusted origin and installed revision use different Git object formats"
                )
            needs_explicit_ref = (
                ref is None
                and target != state.current.revision
                and not update_source.is_ancestor(git_repo, state.current.revision, target)
            )
            if set_channel is not None:
                if channel != selected.channel:
                    save(self.settings, {**selected.data, "channel": channel})
                self.report(
                    "channel_selected",
                    state.current.revision,
                    target,
                    channel=channel,
                    installed_revision=state.current.revision,
                    fast_forward=not needs_explicit_ref,
                )
                return
            if needs_explicit_ref:
                raise InstallError(
                    f"The {channel} channel is not a fast-forward from the installed revision. "
                    f"Review {target} and select an explicit version"
                )
            if action == "check":
                self.report(
                    "checked",
                    state.current.revision,
                    target,
                    channel=channel,
                    installed_revision=state.current.revision,
                )
                return
            if target == state.current.revision:
                self.check_release(state.current)
                self.report("up_to_date", target, target, installed_revision=target, action="None")
                return
            self.report("preparing", state.current.revision, target)
            source = work / "source"
            source.mkdir()
            update_source.archive(git_repo, target, source)
            formats = update_source.formats(source)
            changes = sorted(
                name
                for name in formats.keys() | selected.formats.keys()
                if not update_source.compatible_format(
                    name, selected.formats.get(name), formats.get(name)
                )
            )
            if changes:
                raise InstallError(
                    "The release changes a persistent format outside the live-update compatibility contract: "
                    + ", ".join(changes)
                )
            self.check_release(state.current)
            native = update_runtime.stage_native(
                self.paths, self.app.releases / state.current.app, source
            )
            with lock(web.WEB_LOCK):
                self.check_selection(state)
                # The build runs before holding the native lock or stopping a service.
                new_web = update_runtime.stage_web(
                    self.web.releases / state.current.web, source, ca=selected.ca
                )
            self.switch(
                state, Release(target, native.name, new_web.name), selected.ca, action="updated"
            )
        # Keep both verified selections and their images. The legacy pruner is an explicit maintenance operation.


class LoadSettings:
    def __init__(self, path: Path) -> None:
        data = load(path)
        self.data = data
        self.source = update_source.trusted_origin(data["source"])
        self.channel = data["channel"]
        if self.channel not in update_source.CHANNELS:
            raise InstallError("Unknown trusted update channel")
        self.ca = Path(data["ca"]) if data["ca"] is not None else None
        if self.ca is not None and not self.ca.is_absolute():
            raise InstallError("The panel CA must be an absolute path")
        self.formats = data["formats"]
        self.ssh_config = Path(data["ssh_config"]) if "ssh_config" in data else None


def install_cli(repository: Path) -> None:
    verify_path(CLI.parent, directory=True)
    script = repository / "scripts/kvazar-gateway.sh"
    verify_path(script)
    desired = read_small(script)
    if present(CLI):
        verify_path(CLI, mode=0o755)
        if read_small(CLI) != desired:
            raise InstallError(
                "A different command already exists at /usr/local/bin/kvazar-gateway"
            )
        return
    write_atomic(CLI, desired, mode=0o755)


def install_controller(repository: Path, paths: Paths) -> None:
    target = paths.runtime / "update-controller"
    ensure_owned_dir(target, 0o755)
    files = [
        *sorted((repository / "scripts/kvazar_install").glob("*.py")),
        *sorted((repository / "agent/kvazar_agent").glob("*.py")),
        repository / "scripts/__init__.py",
        repository / "deploy/compose/web_runtime.py",
    ]
    for source in files:
        verify_path(source)
        out = target / source.relative_to(repository)
        out.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        write_atomic(out, read_small(source, 128 * 1024), mode=0o644, replace=present(out))


def configured_origin(repository: Path, source: str | None) -> str:
    checkout = (repository / ".git").is_dir()
    if checkout:
        verify_path(repository / ".git", directory=True)
        verify_path(repository / ".git/config")
    return update_source.trusted_origin(
        source or (update_source.git(repository, "remote", "get-url", "origin") if checkout else "")
    )


def adopt(
    repository: Path,
    installed_ref: str | None,
    source: str | None,
    channel: str,
    ca: Path | None,
    *,
    ssh_config: Path | None = None,
) -> None:
    paths = Paths()
    safe_roots(paths)
    if ca is not None and not ca.is_absolute():
        raise InstallError("The panel CA must be an absolute path")
    manager = Update(paths)
    if present(manager.state):
        raise InstallError("The managed update workflow is already adopted on this host")
    origin = configured_origin(repository, source)
    ssh_config = update_source.ssh_config_for(origin, ssh_config)
    checkout = (repository / ".git").is_dir()
    if checkout:
        revision = update_source.revision(repository, installed_ref or "HEAD")
    elif installed_ref and re.fullmatch(update_source.REVISION, installed_ref):
        revision = installed_ref
    else:
        raise InstallError(
            "For a trusted release tree, provide --installed-ref with its full commit ID"
        )
    with tempfile.TemporaryDirectory(prefix="adoption-", dir=paths.runtime) as temporary:
        baseline = Path(temporary) / "baseline" if checkout else repository
        if checkout:
            baseline.mkdir()
            update_source.archive(repository, revision, baseline)
        with lock(UPDATE_LOCK), locked(), lock(web.WEB_LOCK):
            current, _ = manager.app.selected()
            panel, _ = manager.web.selected()
            if current is None or panel is None:
                raise InstallError("Install the native app and enable managed web before adoption")
            inventory = read_app(current)["files"]
            if not isinstance(inventory, dict) or any(
                file_sha256(path) != inventory.get(name)
                for name, path in app_inputs(baseline).items()
            ):
                raise InstallError(
                    "The installed native files do not match the declared baseline revision"
                )
            read_core(paths.core.selected()[0] or paths.core.path, host.inspect_platform())
            update_runtime.units_ready(paths, manager.runtime)
            update_runtime.gateway_health(manager.runtime)
            update_runtime.check_images(panel)
            update_runtime.panel_health(panel, ca)
            install_controller(repository, paths)
            install_cli(repository)
            settings: dict[str, object] = {
                "source": origin,
                "channel": channel,
                "ca": str(ca) if ca is not None else None,
                "formats": update_source.formats(baseline),
            }
            if ssh_config is not None:
                settings["ssh_config"] = str(ssh_config)
            save(manager.settings, settings)
            save(manager.state, asdict(Selection(Release(revision, current.name, panel.name))))
            manager.report(
                "adopted", revision, revision, installed_revision=revision, action="None"
            )


def repair_update_ssh(repository: Path, ssh_config: Path) -> None:
    paths = Paths()
    safe_roots(paths)
    with lock(UPDATE_LOCK):
        manager = Update(paths)
        if not present(manager.state):
            raise InstallError(
                "Adopt the managed update workflow before repairing its SSH settings"
            )
        state = Selection.read(manager.state)
        settings = load(manager.settings)
        origin = update_source.trusted_origin(settings["source"])
        update_source.ssh_config_for(origin, ssh_config)
        install_controller(repository, paths)
        install_cli(repository)
        settings["ssh_config"] = str(ssh_config)
        save(manager.settings, settings)
        revision = state.current.revision
        manager.report(
            "ssh_configured",
            revision,
            revision,
            installed_revision=None if state.pending else revision,
            action="Run sudo kvazar-gateway update",
        )


def refresh_controller(repository: Path) -> None:
    paths = Paths()
    safe_roots(paths)
    with lock(UPDATE_LOCK):
        Selection.read(Update(paths).state)
        install_controller(repository, paths)
        install_cli(repository)
    print("Managed update controller refreshed")


def main() -> int:
    parser = argparse.ArgumentParser(prog="kvazar-gateway", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    update = commands.add_parser("update", allow_abbrev=False)
    options = update.add_mutually_exclusive_group()
    options.add_argument("ref", nargs="?")
    options.add_argument("--check", action="store_true")
    options.add_argument("--show-channel", action="store_true", help="Print the saved channel")
    options.add_argument(
        "--set-channel",
        choices=update_source.CHANNELS,
        help="Verify and save the update channel without deploying a release",
    )
    commands.add_parser("rollback")
    commands.add_parser("refresh-controller")
    address = commands.add_parser("panel-address")
    address.add_argument("--env-file", type=Path, required=True)
    address.add_argument("--certificate", type=Path)
    address.add_argument("--private-key", type=Path)
    address.add_argument("--rotation")
    rotation = commands.add_parser("prepare-panel-ca")
    rotation.add_argument("--ca", type=Path)
    commands.add_parser("rollback-panel-address")
    for command in ("backup", "restore-backup"):
        commands.add_parser(command).add_argument("path", type=Path)
    adoption = commands.add_parser("adopt")
    adoption.add_argument("--installed-ref")
    adoption.add_argument("--update-source")
    adoption.add_argument("--channel", choices=update_source.CHANNELS, default="main")
    adoption.add_argument("--ca", type=Path, default=DEFAULT_CA)
    adoption.add_argument("--ssh-config", type=Path)
    repair = commands.add_parser("repair-ssh")
    repair.add_argument("--ssh-config", type=Path, required=True)
    args = parser.parse_args()
    try:
        if os.geteuid():
            raise InstallError("Run this operation with sudo")
        host.inspect_platform()
        if args.command == "adopt":
            adopt(
                ROOT,
                args.installed_ref,
                args.update_source,
                args.channel,
                args.ca,
                ssh_config=args.ssh_config,
            )
        elif args.command == "repair-ssh":
            repair_update_ssh(ROOT, args.ssh_config)
        elif args.command == "refresh-controller":
            refresh_controller(ROOT)
        elif args.command == "panel-address":
            from .panel_address import apply

            apply(args.env_file, args.rotation, args.certificate, args.private_key)
        elif args.command == "prepare-panel-ca":
            from .panel_address import prepare_ca

            prepare_ca(args.ca)
        elif args.command == "rollback-panel-address":
            from .panel_address import rollback

            rollback()
        elif args.command in {"backup", "restore-backup"}:
            from .backup import run

            run(args.command, args.path)
        else:
            with lock(UPDATE_LOCK):
                manager = Update(Paths())
                try:
                    if args.command == "rollback":
                        manager.run("rollback", None)
                    elif args.show_channel:
                        manager.run("show-channel", None)
                    else:
                        action = "check" if args.check else "update"
                        manager.run(action, args.ref, set_channel=args.set_channel)
                except ERRORS as error:
                    if present(manager.state):
                        status = Selection.read(manager.state)
                        manager.report(
                            "failed",
                            status.current.revision,
                            status.pending.revision
                            if status.pending
                            else manager.target_revision or status.current.revision,
                            installed_revision=None if status.pending else status.current.revision,
                            reason=str(error),
                        )
                    raise
    except ERRORS as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0
