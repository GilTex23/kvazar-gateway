"""Exercise an installed RC1 controller in a disposable, offline Linux VM."""

import os
import runpy
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
BASE = "v1.0.0-rc.1"
ORIGIN = "https://git.example.invalid/kvazar.git"


def git(path: Path, *args: str) -> str:
    return subprocess.check_output(
        ["/usr/bin/git", "-C", str(path), *args],
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
        text=True,
    ).strip()


def journal(python: Path, directory: Path, phase: str) -> None:
    subprocess.run(
        [
            str(python),
            "-IBc",
            """
import json, sys, time, uuid
from dataclasses import asdict
from pathlib import Path
from kvazar_agent.dhcpv4 import DHCP, Settings
from kvazar_agent.management import Controller
from kvazar_agent.model import canonical, empty_state, load_state, save_state
from kvazar_agent.runtime import Runtime
from kvazar_agent.subscription import new_subscription
root, phase = Path(sys.argv[1]), sys.argv[2]
assert hasattr(Runtime, 'watch_controller') == (phase in {'new','again'})
runtime = Runtime(root/'xray')
runtime.path.mkdir(exist_ok=True)
controller = Controller(runtime)
journal = controller.journal
native = root/'agent/gateway.json'
dns = root/'agent/lan-dns-hosts.json'
dhcp = DHCP(runtime)
settings = Settings('lan0','192.0.2.10','192.0.2.30',['192.0.2.2'],3600,
                    {'02:00:00:00:00:03':'192.0.2.3'})
if phase == 'old':
    native.parent.mkdir()
    state = empty_state()
    state['subscriptions']['fixture'] = new_subscription(
        None, 'https://subscription.example.invalid/', 'generic', 3600, 60)
    state['connection'].update(mode='PROVIDER_PROFILE',sources=['fixture'],profile='fixture')
    state['overrides'] = [dict(id='a'*24,name='Fixture',kind='domain',
                               value='example.invalid',enabled=True,action='BLOCK')]
    save_state(native,state)
    dns.write_bytes(canonical({'printer.example.invalid':'192.0.2.3'}))
    dhcp.path.mkdir()
    dhcp.intent.write_bytes(canonical(asdict(settings)))
    dhcp.leases.write_bytes(b'0 02:00:00:00:00:03 192.0.2.3 printer *')
    runtime.pause_intent.write_bytes(b'paused'+bytes([10]))
    with journal.transaction() as db:
        db.execute('INSERT INTO proxy_maintenance VALUES (1,3600)')
        db.execute('INSERT INTO proxy_calendar VALUES (1,?,?,?)', ('UTC', b'["04:00"]', 12345))
if phase == 'new':
    controller.incident().fault('NO_CARRIER')
    assert controller.incident().data['outcome'] == 'PENDING'
if phase == 'rollback':
    assert journal.snapshot()['fence'] == 0
    key = uuid.UUID(int=(int(time.time()*1000)<<80))
    journal.admit(1001, 'runtime.stop', {'idempotency_key':str(key)}, 'fixture')
    with journal.transaction() as db:
        assert db.execute('SELECT count(*) FROM service_recovery').fetchone()[0] == 1
        db.execute('UPDATE proxy_maintenance SET restart_interval_seconds=7200')
if phase == 'again':
    assert journal.snapshot()['fence'] == 1 and not controller.incident().data
state = load_state(native)
assert state['connection']['sources']==['fixture'] and state['connection']['profile']=='fixture'
assert 'fixture' in state['subscriptions'] and state['overrides'][0]['action']=='BLOCK'
assert json.loads(dns.read_bytes())=={'printer.example.invalid':'192.0.2.3'}
assert Settings(**json.loads(dhcp.intent.read_bytes())) == settings
assert b'192.0.2.3 printer' in dhcp.leases.read_bytes() and runtime.vpn_paused()
with journal.transaction(write=False) as db:
    assert db.execute('PRAGMA integrity_check').fetchone()[0]=='ok'
    assert db.execute('SELECT consumed_at FROM proxy_calendar').fetchone()[0]==12345
    assert db.execute('SELECT restart_interval_seconds FROM proxy_maintenance').fetchone()[0] == (
        3600 if phase in {'old','new'} else 7200)
""",
            str(directory),
            phase,
        ],
        check=True,
    )


def gateway_health(_runtime: object) -> tuple[str, bytes, bytes]:
    if sys.argv[1:] != ["--stage5"]:
        return "GATEWAY", b"42", b"43"
    # The Stage 5 supervisor owns the actual processes in the isolated LAN.
    print("GATEWAY_HEALTH", flush=True)
    mode, xray, dhcp = input().split()
    assert mode == "GATEWAY" and int(xray) > 0 and int(dhcp) > 0
    return mode, xray.encode(), dhcp.encode()


def fixture(root: Path, stack: ExitStack) -> None:
    old = root / "rc1"
    old.mkdir()
    base = git(ROOT, "rev-parse", BASE + "^{commit}")
    target = git(ROOT, "rev-parse", "HEAD")
    assert base != target and git(ROOT, "merge-base", base, target) == base
    origin = root / "origin"
    git(root, "init", "--bare", "--quiet", "-b", "main", str(origin))
    # No commits. All synthetic refs are private to this temporary bare repository.
    git(
        origin,
        "fetch",
        "-q",
        "--no-tags",
        str(ROOT),
        target + ":refs/heads/main",
        base + ":refs/tags/" + BASE,
    )
    subprocess.run(
        [
            sys.executable,
            "-IBc",
            """
import sys, tarfile, subprocess, io, os
from pathlib import Path
old, repo, base, runtime = sys.argv[1:]
data = subprocess.check_output(['git', '-C', repo, 'archive', base])
with tarfile.open(fileobj=io.BytesIO(data)) as tar:
    tar.extractall(old, filter='data')
sys.path.insert(0,old)
from scripts.kvazar_install.managed_update import install_controller, Paths
from scripts.kvazar_install import storage
from scripts.kvazar_install.storage import ensure_owned_dir
storage.OWNER_UID = os.geteuid()
ensure_owned_dir(Path(runtime),0o755)
install_controller(Path(old), Paths(runtime=Path(runtime)))
""",
            str(old),
            str(origin),
            base,
            str(root / "runtime"),
        ],
        check=True,
    )
    controller = root / "runtime/update-controller"
    sys.path.insert(0, str(controller))
    from scripts.kvazar_install import (
        api,
        host,
        native,
        storage,
        update_runtime,
        update_source,
        web,
    )
    from scripts.kvazar_install import managed_update as update
    from scripts.kvazar_install.artifacts import InstallError

    assert Path(update.__file__).is_relative_to(controller)
    helper = runpy.run_path(str(ROOT / "scripts/migrate_rc1.py"))
    helper["verify_controller"](controller)
    assert helper["RC1"] == base and helper["update"] is update
    migrate = helper["migrate"]
    if os.geteuid():
        # Hosted CI cannot own /opt. Rooted guests exercise the real parent checks.
        storage.OWNER_UID = os.geteuid()
        stack.enter_context(patch.object(update, "safe_roots"))
        stack.enter_context(patch.dict(migrate.__globals__, safe_roots=update.safe_roots))
    paths = native.Paths(root / "runtime", root / "config", root / "state", root / "run")
    for path, mode in paths.managed.items():
        storage.ensure_owned_dir(path, mode)
    manager = update.Update(paths)
    manager.web = storage.Store(root / "web")
    for store in (manager.app, manager.web):
        store.prepare()

    # Real Git transport in the guest, confined to a temporary local origin.
    stack.enter_context(
        patch.dict(
            update_source.GIT_ENV,
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": f"url.{origin}.insteadOf",
                "GIT_CONFIG_VALUE_0": ORIGIN,
            },
        )
    )
    stack.enter_context(patch.object(host, "verify_units"))
    stack.enter_context(patch.object(web, "WEB_LOCK", root / "web.lock"))
    stack.enter_context(patch.object(update, "locked", lambda: update.lock(root / "native.lock")))
    for method in (
        "check_images",
        "units_ready",
        "managed_links",
        "stopped_provisioning",
        "candidate_runtime",
    ):
        stack.enter_context(patch.object(update_runtime, method))
    stack.enter_context(patch.object(update_runtime, "gateway_health", gateway_health))
    panel = stack.enter_context(patch.object(update_runtime, "panel_health", return_value="READY"))
    stack.enter_context(patch.object(web, "systemctl"))
    stack.enter_context(patch.object(api, "systemctl"))

    def stage_web(current: Path, source: Path, *, ca: Path | None) -> Path:
        assert ca == root / "ca"
        for name in ("deploy/systemd/" + web.UNIT, "deploy/compose/compose.yml"):
            assert (source / name).read_bytes() == (old / name).read_bytes()

        def copy(path: Path) -> None:
            shutil.copyfile(current / "settings", path / "settings")

        return manager.web.stage(copy)

    stack.enter_context(patch.object(update_runtime, "stage_web", stage_web))
    initial = manager.app.stage(lambda path: native.prepare_app(path, native.app_inputs(old)))

    def panel_files(path: Path) -> None:
        (path / "settings").write_text("https://panel.example.invalid:8443", encoding="utf-8")

    initial_web = manager.web.stage(panel_files)
    manager.app.select(initial, None)
    manager.web.select(initial_web, None)
    original = update.Release(base, initial.name, initial_web.name)
    update.save(manager.state, asdict(update.Selection(original)))
    settings = {
        "channel": "main",
        "source": ORIGIN,
        "formats": update_source.formats(old),
        "ca": str(root / "ca"),
    }
    update.save(manager.settings, settings)
    before = manager.state.read_bytes()
    config = manager.settings.read_bytes()
    python = manager.app.pointer / "current/venv/bin/python"
    journal(python, paths.state, "old")
    preserved = {
        path: path.read_bytes()
        for path in paths.state.rglob("*")
        if path.is_file() and "management" not in path.parts
    }

    def unchanged() -> None:
        assert all(path.read_bytes() == data for path, data in preserved.items())

    def refuse(action: str, approved: str = target) -> None:
        try:
            migrate(manager, action, approved)
        except InstallError:
            return
        raise AssertionError(f"Unexpected success for {action}")

    with update.lock(root / "update.lock"):
        try:
            with update.lock(root / "update.lock"):
                raise AssertionError("A second deployment acquired the lock")
        except InstallError as error:
            assert "Another deployment" in str(error)
        explicit = root / "explicit"
        explicit.mkdir()
        assert update_source.resolve(explicit, ORIGIN, "main", target) == target
        refuse("prepare")
        assert manager.settings.read_bytes() == config
        git(origin, "update-ref", "refs/tags/v1.0.0", target)
        git(origin, "update-ref", "refs/tags/v1.0.1", base)
        refuse("prepare")
        git(origin, "update-ref", "-d", "refs/tags/v1.0.1")
        refuse("prepare", base)
        assert manager.settings.read_bytes() == config
        migrate(manager, "prepare", target)
        stable = manager.settings.read_bytes()
        assert update.load(manager.settings) == {**settings, "channel": "stable"}
        migrate(manager, "prepare", target)
        assert manager.settings.read_bytes() == stable
        migrate(manager, "restore-main")
        assert manager.settings.read_bytes() == config
        migrate(manager, "prepare", target)
        assert manager.state.read_bytes() == before
        manager.run("check", None)
        git(origin, "update-ref", "refs/tags/v1.0.0", base)
        refuse("apply")
        assert manager.state.read_bytes() == before and manager.settings.read_bytes() == stable
        git(origin, "update-ref", "refs/tags/v1.0.0", target)
        panel.side_effect = ["READY", InstallError("Synthetic health failure"), "READY"]
        refuse("apply")
        assert manager.state.read_bytes() == before and panel.call_count == 3
        unchanged()
        panel.side_effect = None
        with patch.object(manager.web, "select", side_effect=InterruptedErrorForTest):
            try:
                migrate(manager, "apply", target)
            except InterruptedErrorForTest:
                pass
            else:
                raise AssertionError("Expected interruption between selectors")
        assert update.Selection.read(manager.state).pending is not None
        pending = manager.state.read_bytes()
        refuse("prepare")
        refuse("restore-main")
        refuse("apply")
        try:
            manager.run("check", None)
        except InstallError as error:
            assert "interrupted" in str(error)
        else:
            raise AssertionError("Check accepted an interrupted switch")
        panel.side_effect = InstallError("Synthetic recovery failure")
        try:
            manager.run("rollback", None)
        except InstallError as error:
            assert "Synthetic recovery failure" in str(error)
        else:
            raise AssertionError("Unverified recovery was accepted")
        assert manager.state.read_bytes() == pending
        panel.side_effect = None
        manager.run("rollback", None)
        assert manager.state.read_bytes() == before
        manager.check_selection(update.Selection.read(manager.state))
        unchanged()
        migrate(manager, "apply", target)
        after = update.Selection.read(manager.state)
        assert (
            after.current.revision == target
            and after.previous == original
            and after.pending is None
        )
        manager.check_selection(after)
        unchanged()
        journal(python, paths.state, "new")
        migrate(manager, "apply", target)
        assert update.Selection.read(manager.state) == after
        origin.rename(root / "disconnected")
        manager.run("rollback", None)
        rolled = update.Selection.read(manager.state)
        assert rolled.current == original and rolled.previous == after.current
        manager.check_selection(rolled)
        unchanged()
        journal(python, paths.state, "rollback")
        (root / "disconnected").rename(origin)
        # Already-stable RC1, with no channel change and the stock no-ref command.
        manager.run("check", None)
        manager.run("update", None)
        final = update.Selection.read(manager.state)
        assert final.current.revision == target and final.previous == original
        manager.check_selection(final)
        unchanged()
        journal(python, paths.state, "again")
        helper["verify_controller"](controller)
        assert manager.settings.read_bytes() == stable
        assert (manager.web.pointer / "current/settings").read_bytes() == (
            initial_web / "settings"
        ).read_bytes()
        print(
            "PASS RC1 stable migration, failure, interruption, offline rollback and reapplication"
        )


class InterruptedErrorForTest(BaseException):
    """Simulate process loss outside the controller's handled errors."""


if __name__ == "__main__":
    if not __debug__ or (not os.geteuid() and os.environ.get("KVAZAR_DISPOSABLE_VM") != "yes"):
        sys.exit(
            "Enable assertions. Root runs require a disposable VM and KVAZAR_DISPOSABLE_VM=yes"
        )
    with (
        tempfile.TemporaryDirectory(
            dir="/opt" if not os.geteuid() else None, prefix="rc1-test-"
        ) as directory,
        ExitStack() as stack,
    ):
        fixture(Path(directory), stack)
