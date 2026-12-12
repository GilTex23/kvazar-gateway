import json
import os
from pathlib import Path

import pytest

from scripts.kvazar_install import host, native, storage
from scripts.kvazar_install.__main__ import update_app
from scripts.kvazar_install.artifacts import InstallError, file_sha256

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX service identities and files")


@pytest.fixture
def paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> native.Paths:
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())
    return native.Paths(*(tmp_path / name for name in ("runtime", "config", "state", "volatile")))


@pytest.mark.parametrize("conflict", ["supplementary group", "duplicate UID", "duplicate GID"])
def test_managed_identity_must_be_isolated(conflict: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import grp
    import pwd

    name = "kvazar-xray"
    user = pwd.struct_passwd(
        (name, "x", 801, 802, native.COMMENT, "/nonexistent", "/usr/sbin/nologin")
    )
    group = grp.struct_group((name, "x", 802, []))
    users = [user]
    groups = [group]
    memberships = [802]
    if conflict == "supplementary group":
        memberships.append(803)
    elif conflict == "duplicate UID":
        users.append(pwd.struct_passwd(("other", "x", 801, 803, "", "/nonexistent", "/bin/false")))
    else:
        groups.append(grp.struct_group(("other", "x", 802, [])))
    monkeypatch.setattr(pwd, "getpwnam", lambda _: user)
    monkeypatch.setattr(pwd, "getpwuid", lambda _: user)
    monkeypatch.setattr(pwd, "getpwall", lambda: users)
    monkeypatch.setattr(grp, "getgrnam", lambda _: group)
    monkeypatch.setattr(grp, "getgrgid", lambda _: group)
    monkeypatch.setattr(grp, "getgrall", lambda: groups)
    monkeypatch.setattr(os, "getgrouplist", lambda *_: memberships)
    monkeypatch.setattr(host, "query", lambda *_: (0, f"{name} L"))

    with pytest.raises(InstallError, match=name):
        native.account_identity(name)


def test_uninstall_can_resume_after_interrupted_file_removal(
    paths: native.Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage.ensure_owned_dir(paths.runtime, 0o755)
    (paths.runtime / "payload").touch()
    storage.ensure_owned_dir(paths.config, 0o750)
    (paths.config / "settings").write_text("preserved\n", encoding="utf-8")

    def check_test_roots(paths: native.Paths) -> None:
        for path, mode in paths.managed.items():
            if storage.present(path):
                storage.check_owned_dir(path, mode)

    monkeypatch.setattr(native, "safe_roots", check_test_roots)

    def interrupted(path: Path) -> None:
        (path / storage.OWNER_FILE).unlink()
        raise InterruptedError("interrupted during directory removal")

    with monkeypatch.context() as fault:
        fault.setattr(native, "remove_tree", interrupted)
        fault.setattr(storage, "remove_tree", interrupted)
        with pytest.raises(InterruptedError):
            native.remove_installation(paths, purge=False)

    native.remove_installation(paths, purge=False)
    assert not paths.runtime.exists()
    assert (paths.config / "settings").read_text(encoding="utf-8") == "preserved\n"


def test_purge_protects_private_data_before_releasing_account_ids(
    paths: native.Paths, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage.ensure_owned_dir(paths.config, 0o750)
    storage.ensure_owned_dir(paths.state, 0o755)
    (paths.config / "settings").touch()
    monkeypatch.setattr(native, "safe_roots", lambda _: None)

    def purge_accounts(config: Path) -> None:
        assert not paths.config.exists()
        assert not paths.state.exists()
        assert (config / "settings").exists()
        assert config.parent.stat().st_mode & 0o777 == 0o700

    monkeypatch.setattr(native, "purge_accounts", purge_accounts)
    native.remove_installation(paths, purge=True)
    assert not paths.config.exists()
    assert not paths.state.exists()


def test_app_rollback_restores_verified_predecessor_when_current_is_corrupt(
    paths: native.Paths,
) -> None:
    storage.ensure_owned_dir(paths.runtime, 0o755)
    paths.app.prepare()

    def stage(release: Path) -> None:
        digests = {}
        for name in native.APP_FILES:
            target = release / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"valid inventory")
            target.chmod(0o755 if name == "venv/bin/python" else 0o644)
            digests[name] = file_sha256(target)
        storage.write_atomic(release / "release.json", json.dumps({"files": digests}), 0o644)

    previous = paths.app.publish(stage)
    current = paths.app.publish(stage)
    (current / "artifacts.toml").write_bytes(b"corrupt")

    update_app(paths, rollback=True)

    assert paths.app.selected() == (previous, None)
    assert not current.exists()
