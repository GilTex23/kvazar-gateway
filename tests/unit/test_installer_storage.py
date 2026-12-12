import os
from pathlib import Path

import pytest

from scripts.kvazar_install import storage
from scripts.kvazar_install.artifacts import InstallError
from scripts.kvazar_install.storage import Store, ensure_owned_dir, prepare_hwid

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX ownership and symlinks")


@pytest.fixture(autouse=True)
def temporary_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "OWNER_UID", os.geteuid())


def test_hwid_is_created_once_and_corrupt_identity_is_preserved(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    hwid = tmp_path / "hwid"
    prepare_hwid(hwid)
    original = hwid.read_text(encoding="utf-8")
    assert len(original.strip()) == 64
    assert hwid.stat().st_mode & 0o777 == 0o600

    prepare_hwid(hwid)
    assert hwid.read_text(encoding="utf-8") == original
    assert original.strip() not in capsys.readouterr().out

    hwid.write_text("invalid secret", encoding="utf-8")
    with pytest.raises(InstallError, match="HWID") as error:
        prepare_hwid(hwid)
    assert "invalid secret" not in str(error.value)
    assert hwid.read_text(encoding="utf-8") == "invalid secret"


def test_hwid_rejects_symlink(tmp_path: Path) -> None:
    other = tmp_path / "original"
    other.write_text("user data", encoding="utf-8")
    hwid = tmp_path / "hwid"
    hwid.symlink_to(other)

    with pytest.raises(InstallError):
        prepare_hwid(hwid)
    assert other.read_text(encoding="utf-8") == "user data"


def test_hwid_is_reusable_after_process_stops_at_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hwid = tmp_path / "hwid"
    pid = os.fork()
    if pid == 0:
        link = os.link
        replace = Path.replace

        def link_then_exit(source: Path, target: Path, *, follow_symlinks: bool) -> None:
            link(source, target, follow_symlinks=follow_symlinks)
            os._exit(73)

        def replace_then_exit(source: Path, target: Path) -> Path:
            replace(source, target)
            os._exit(73)

        monkeypatch.setattr(os, "link", link_then_exit)
        monkeypatch.setattr(Path, "replace", replace_then_exit)
        try:
            prepare_hwid(hwid)
        finally:
            os._exit(74)

    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 73
    original = hwid.read_bytes()
    prepare_hwid(hwid)
    assert hwid.stat().st_nlink == 1
    assert hwid.read_bytes() == original


def test_unowned_directories_are_never_adopted(tmp_path: Path) -> None:
    other = tmp_path / "existing"
    other.mkdir()
    (other / "settings").write_text("user data", encoding="utf-8")

    with pytest.raises(InstallError, match="ownership"):
        ensure_owned_dir(other, 0o700)
    assert (other / "settings").read_text(encoding="utf-8") == "user data"


def test_failed_staging_and_rollback_preserve_the_active_release(tmp_path: Path) -> None:
    store = Store(tmp_path / "store")
    store.prepare()

    def stage(release: Path) -> None:
        (release / "payload").write_text("ready", encoding="utf-8")

    def interrupted(release: Path) -> None:
        stage(release)
        raise InstallError("synthetic start failure")

    first = store.publish(stage)
    with pytest.raises(InstallError, match="synthetic"):
        store.publish(interrupted)
    assert store.selected() == (first, None)

    second = store.publish(stage)
    assert store.selected() == (second, first)
    store.select(first, second)
    assert store.selected() == (first, second)


def test_selection_rejects_symlink_outside_the_store(tmp_path: Path) -> None:
    store = Store(tmp_path / "store")
    store.prepare()
    (store.path / "selection").symlink_to(tmp_path, target_is_directory=True)

    with pytest.raises(InstallError):
        store.selected()


@pytest.mark.parametrize("before_switch", [True, False])
def test_process_exit_at_switch_preserves_a_complete_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before_switch: bool
) -> None:
    store = Store(tmp_path / "store")
    store.prepare()

    def stage(release: Path, payload: str) -> None:
        (release / "payload").write_text(payload, encoding="utf-8")

    first = store.publish(lambda release: stage(release, "first"))
    pid = os.fork()
    if pid == 0:
        replace = Path.replace

        def stop_at_pointer(source: Path, target: Path) -> Path:
            if target == store.pointer and before_switch:
                os._exit(73)
            result = replace(source, target)
            if target == store.pointer:
                os._exit(73)
            return result

        monkeypatch.setattr(Path, "replace", stop_at_pointer)
        try:
            store.publish(lambda release: stage(release, "second"))
        finally:
            os._exit(74)

    assert os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 73
    current, previous = store.selected()
    assert current is not None
    if before_switch:
        assert (current, previous) == (first, None)
        assert (current / "payload").read_text(encoding="utf-8") == "first"
    else:
        assert previous == first
        assert (current / "payload").read_text(encoding="utf-8") == "second"
        assert (previous / "payload").read_text(encoding="utf-8") == "first"


def test_read_only_probe_retries_when_concurrent_pruning_removes_snapshot(tmp_path: Path) -> None:
    store = Store(tmp_path / "store")
    store.prepare()

    def publish(payload: str) -> Path:
        def stage(release: Path) -> None:
            (release / "payload").write_text(payload, encoding="utf-8")

        return store.publish(stage)

    first = publish("first")
    publish("second")

    def inspect(release: Path) -> str:
        if release == first:
            publish("third")
            store.prune()
        return (release / "payload").read_text(encoding="utf-8")

    assert store.inspect(inspect) == ("third", "second")
