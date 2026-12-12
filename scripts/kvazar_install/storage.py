import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from collections.abc import Callable
from pathlib import Path

from .artifacts import InstallError

OWNER_FILE = ".kvazar-managed"
OWNER_TEXT = "kvazar-gateway stage-2 schema-1\n"
RELEASE_NAME = r"[0-9a-f]{24}"
OWNER_UID = 0
type Selection = tuple[Path | None, Path | None]


def present(path: Path) -> bool:
    return path.exists(follow_symlinks=False)


def verify_path(
    path: Path,
    *,
    directory: bool = False,
    mode: int | None = None,
    gid: int | None = None,
    uid: int | None = None,
) -> None:
    info = path.lstat()
    owner = OWNER_UID if uid is None else uid
    expected_type = stat.S_ISDIR if directory else stat.S_ISREG
    permissions = stat.S_IMODE(info.st_mode)
    if (
        not expected_type(info.st_mode)
        or info.st_uid != owner
        or (not directory and info.st_nlink != 1)
        or (gid is not None and info.st_gid != gid)
        or permissions & 0o7022
        or (mode is not None and permissions != mode)
    ):
        raise InstallError(f"Unexpected ownership, permissions, or file type at {path}")


def sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_atomic(
    path: Path, text: str, mode: int = 0o600, gid: int | None = None, *, replace: bool = False
) -> None:
    fd, tmpname = tempfile.mkstemp(prefix=".kvazar-", dir=path.parent)
    temporary = Path(tmpname)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as output:
            if gid is not None:
                os.fchown(output.fileno(), -1, gid)
            os.fchmod(output.fileno(), mode)
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        if replace:
            verify_path(path, mode=mode, gid=gid)
        elif present(path):
            raise InstallError(f"Refusing to overwrite an existing file at {path}")
        # Managed parents are protected and their writers hold the native lock.
        temporary.replace(path)
        sync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def read_small(path: Path, limit: int = 64 * 1024) -> str:
    with path.open(encoding="utf-8", newline="") as source:
        data = source.read(limit + 1)
    if len(data) > limit:
        raise InstallError(f"Unexpected file size at {path}")
    return data


def check_owned_dir(path: Path, mode: int, gid: int | None = None) -> None:
    verify_path(path, directory=True, mode=mode, gid=gid)
    marker = path / OWNER_FILE
    if not present(marker):
        raise InstallError(f"Missing Kvazar ownership marker at {path}")
    verify_path(marker, mode=0o644)
    if read_small(marker, 128) != OWNER_TEXT:
        raise InstallError(f"Unrecognized Kvazar ownership marker at {path}")


def ensure_owned_dir(path: Path, mode: int, gid: int | None = None) -> None:
    if present(path):
        check_owned_dir(path, mode, gid)
        return
    temporary = Path(tempfile.mkdtemp(prefix=".kvazar-", dir=path.parent))
    try:
        write_atomic(temporary / OWNER_FILE, OWNER_TEXT, 0o644)
        if gid is not None:
            os.chown(temporary, -1, gid)
        temporary.chmod(mode)
        sync_dir(temporary)
        temporary.rename(path)
        sync_dir(path.parent)
    finally:
        if temporary.exists():
            remove_tree(temporary)


def check_hwid(path: Path, gid: int | None = None) -> None:
    verify_path(path, mode=0o640 if gid is not None else 0o600, gid=gid)
    try:
        valid = re.fullmatch(r"[a-fA-F0-9]{64}\n?", read_small(path, 65)) is not None
    except (UnicodeError, InstallError):
        valid = False
    if not valid:
        raise InstallError("Stored HWID has an invalid format. Restore the original identity.")


def prepare_hwid(path: Path, gid: int | None = None) -> None:
    if not present(path):
        write_atomic(path, secrets.token_hex(32) + "\n", 0o640 if gid is not None else 0o600, gid)
    check_hwid(path, gid)


def read_json(path: Path, *, mode: int) -> dict[str, object]:
    verify_path(path, mode=mode)
    try:
        payload = json.loads(read_small(path))
    except (ValueError, UnicodeError):
        raise InstallError(f"Invalid managed metadata at {path}") from None
    if not isinstance(payload, dict) or not all(isinstance(key, str) for key in payload):
        raise InstallError(f"Invalid managed metadata at {path}")
    return payload


def assert_no_mounts(path: Path) -> None:
    mount_list = Path("/proc/self/mountinfo").read_text(encoding="utf-8")
    for row in mount_list.splitlines():
        point = re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), row.split()[4])
        if Path(point).is_relative_to(path):
            raise InstallError(f"Refusing to remove a mount or a tree with mounts at {path}")


def remove_tree(path: Path) -> None:
    assert_no_mounts(path)
    if not shutil.rmtree.avoids_symlink_attacks:
        raise InstallError("The host Python does not provide safe directory removal")
    shutil.rmtree(path)
    sync_dir(path.parent)


def removal_directory(path: Path) -> Path:
    return path.with_name(f".{path.name}.kvazar-removal")


def check_removal(path: Path, mode: int) -> None:
    pending = removal_directory(path)
    if present(pending):
        verify_path(pending, directory=True, mode=0o700)
        assert_no_mounts(pending)
        if present(pending / OWNER_FILE):
            check_owned_dir(pending, 0o700)
        elif present(path) or any(pending.iterdir()):
            raise InstallError(f"Unexpected contents at {pending}")
    if present(path):
        check_owned_dir(path, mode)
        assert_no_mounts(path)
        if present(pending / "tree"):
            raise InstallError(f"Both the installed and pending removal trees exist at {path}")


def stage_removal(path: Path) -> Path:
    pending = removal_directory(path)
    tree = pending / "tree"
    if present(path):
        ensure_owned_dir(pending, 0o700)
        path.rename(tree)
        sync_dir(pending)
        sync_dir(path.parent)
    return tree


def finish_removal(path: Path) -> None:
    pending = removal_directory(path)
    if not present(pending):
        return
    tree = pending / "tree"
    if present(tree):
        verify_path(tree, directory=True)
        remove_tree(tree)
    (pending / OWNER_FILE).unlink(missing_ok=True)
    pending.rmdir()
    sync_dir(pending.parent)


def sync_release(path: Path) -> None:
    for parent, _, files in os.walk(path, topdown=False, followlinks=False):
        directory = Path(parent)
        for name in files:
            child = directory / name
            if not child.is_symlink():
                with child.open("rb") as stream:
                    os.fsync(stream.fileno())
        sync_dir(directory)


class Store:
    """Release directories are immutable once selected. One link publishes both references."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.releases = path / "releases"
        self.selections = path / "selections"
        self.pointer = path / "selection"

    def prepare(self) -> None:
        ensure_owned_dir(self.path, 0o755)
        for directory in (self.releases, self.selections):
            ensure_owned_dir(directory, 0o755)

    def _read_link(self, path: Path, pattern: str) -> str:
        if not path.is_symlink() or path.lstat().st_uid != OWNER_UID:
            raise InstallError(f"Unexpected release reference at {path}")
        match = re.fullmatch(pattern, os.readlink(path))
        if match is None:
            raise InstallError(f"Invalid release reference at {path}")
        return match[1]

    def _selection(self) -> Path | None:
        if not present(self.path):
            return None
        check_owned_dir(self.path, 0o755)
        for directory in (self.releases, self.selections):
            if present(directory):
                check_owned_dir(directory, 0o755)
            elif present(self.pointer):
                raise InstallError(f"Missing release storage at {directory}")
        if not present(self.pointer):
            return None
        selected = self.selections / self._read_link(self.pointer, f"selections/({RELEASE_NAME})")
        verify_path(selected, directory=True, mode=0o755)
        return selected

    def selected(self, *, allow_invalid_current: bool = False) -> Selection:
        selected = self._selection()
        if selected is None:
            return None, None
        try:
            current = self._release(selected / "current")
        except (InstallError, FileNotFoundError):
            if not allow_invalid_current:
                raise
            current = None
        old = selected / "previous"
        return current, self._release(old) if present(old) else None

    def _pointer_identity(self) -> tuple[int, int] | None:
        try:
            info = self.pointer.lstat()
        except FileNotFoundError:
            return None
        return info.st_ino, info.st_ctime_ns

    def inspect[T](self, read: Callable[[Path], T]) -> tuple[T | None, T | None]:
        for _ in range(3):
            identity = self._pointer_identity()
            try:
                current, previous = self.selected()
                return (
                    read(current) if current is not None else None,
                    read(previous) if previous is not None else None,
                )
            except (InstallError, OSError):
                if self._pointer_identity() == identity:
                    raise
        raise InstallError("Native selection changed during inspection. Retry the diagnostic.")

    def _release(self, link: Path) -> Path:
        release = self.releases / self._read_link(link, rf"\.\./\.\./releases/({RELEASE_NAME})")
        verify_path(release, directory=True, mode=0o755)
        return release

    def select(self, current: Path, previous: Path | None) -> None:
        for release in (current, previous):
            if release is not None:
                if release.parent != self.releases or not re.fullmatch(RELEASE_NAME, release.name):
                    raise InstallError("Invalid release path")
                verify_path(release, directory=True, mode=0o755)
        identity = secrets.token_hex(12)
        selected = self.selections / identity
        temporary = self.path / f".selection-{identity}"
        selected.mkdir(mode=0o700)
        try:
            (selected / "current").symlink_to(f"../../releases/{current.name}")
            if previous is not None:
                (selected / "previous").symlink_to(f"../../releases/{previous.name}")
            selected.chmod(0o755)
            sync_dir(selected)
            sync_dir(self.selections)
            temporary.symlink_to(f"selections/{identity}")
            temporary.replace(self.pointer)
            sync_dir(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def stage(self, stage: Callable[[Path], None]) -> Path:
        release = self.releases / secrets.token_hex(12)
        release.mkdir(mode=0o700)
        staged = False
        try:
            stage(release)
            release.chmod(0o755)
            sync_release(release)
            sync_dir(self.releases)
            staged = True
        finally:
            if not staged:
                remove_tree(release)
        return release

    def publish(self, stage: Callable[[Path], None]) -> Path:
        previous, _ = self.selected()
        release = self.stage(stage)
        self.select(release, previous)
        return release

    def prune(self) -> None:
        selected = self._selection()
        keep = set(self.selected())
        for directory, retained in ((self.selections, {selected}), (self.releases, keep)):
            for entry in directory.iterdir():
                if entry not in retained and re.fullmatch(RELEASE_NAME, entry.name):
                    verify_path(entry, directory=True)
                    remove_tree(entry)
        for entry in self.path.iterdir():
            if re.fullmatch(f"\\.selection-{RELEASE_NAME}", entry.name):
                self._read_link(entry, f"selections/({RELEASE_NAME})")
                entry.unlink()
        sync_dir(self.path)
