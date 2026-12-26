"""Exercise the RC1 native installer offline with a disposable main branch on Linux."""

import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = "v1.0.0-rc.1"


def git(path: Path, *args: str) -> bytes:
    return subprocess.check_output(
        ["/usr/bin/git", "-c", f"safe.directory={path}", "-C", str(path), *args],
        env={"PATH": "/usr/bin:/bin", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )


def fixture(root: Path) -> None:
    old = root / "rc1"
    old.mkdir()
    with (root / "base.tar").open("wb") as stream:
        stream.write(git(ROOT, "archive", "--format=tar", BASE))
    with tarfile.open(root / "base.tar") as archive:
        archive.extractall(old, filter="data")
    origin = root / "origin"
    shutil.copytree(old, origin)
    git(origin, "init", "-q", "-b", "main")

    def commit(label: str) -> str:
        git(origin, "add", "-A")
        git(
            origin,
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            label,
        )
        return git(origin, "rev-parse", "HEAD").decode("ascii").strip()

    commit("RC1")
    for folder in ("agent", "scripts", "deploy", "backend"):
        shutil.rmtree(origin / folder)
        for raw in git(ROOT, "ls-files", "-z", "--", folder).split(b"\0"):
            if not raw:
                continue
            name = raw.decode("utf-8")
            if (ROOT / name).is_file():
                (origin / name).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(ROOT / name, origin / name)
    target = commit("Candidate native inputs")
    git(origin, "tag", "v1.0.0-rc.2")
    # Import the old controller before loading any project module.
    sys.path.insert(0, str(old))
    from scripts.kvazar_install import native, storage, update_runtime, update_source
    from scripts.kvazar_install.artifacts import InstallError

    assert Path(native.__file__).resolve().is_relative_to(old)
    storage.OWNER_UID = os.geteuid()
    clone = root / "clone"
    clone.mkdir()
    # Only the transport is local. RC1 still checks ancestry and the requested revision.
    assert update_source.resolve(clone, str(origin), "main", target) == target
    stable = root / "stable"
    stable.mkdir()
    try:
        update_source.resolve(stable, str(origin), "stable", None)
    except InstallError as exc:
        assert "stable version" in str(exc)
    else:
        raise AssertionError("RC1 unexpectedly chose a prerelease via stable")
    candidate = root / "candidate"
    update_source.archive(clone, target, candidate)
    assert update_source.formats(candidate) == update_source.formats(old)
    paths = native.Paths(runtime=root / "runtime")
    paths.runtime.mkdir()
    store = paths.app
    store.prepare()
    baseline = store.stage(lambda directory: native.prepare_app(directory, native.app_inputs(old)))
    store.select(baseline, None)
    staged = update_runtime.stage_native(paths, baseline, candidate)
    for selected, previous, observer in ((staged, baseline, True), (baseline, staged, False)):
        store.select(selected, previous)
        assert store.selected() == (selected, previous)
        native.read_app(selected, require_current=True)
        subprocess.run(
            [
                str(store.path / "selection/current/venv/bin/python"),
                "-IBc",
                "from kvazar_agent.management import Controller; from kvazar_agent.runtime import Runtime; "
                f"assert hasattr(Runtime,'watch_controller') is {observer}",
            ],
            check=True,
            cwd=root,
        )
    print("RC1 full SHA, format digests, native staging, selection and rollback passed")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="kvazar-rc2-") as directory:
        fixture(Path(directory))
