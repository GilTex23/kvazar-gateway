"""Install or remove the independent observer from a verified checkout."""

import argparse
import os
import stat
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.kvazar_agent.runtime import APP, UNITS_DIR, Runtime, locked  # noqa: E402

SERVICE = "kvazar-gateway-watchdog.service"
TIMER = "kvazar-gateway-watchdog.timer"
NAMES = (SERVICE, TIMER)


def systemctl(*args: str) -> str:
    return subprocess.check_output(
        ("/usr/bin/systemctl", *args),
        cwd="/",
        env={"PATH": "/usr/sbin:/usr/bin"},
        timeout=40,
        text=True,
        encoding="utf-8",
    ).strip()


def manage(install: bool, directory: Path = UNITS_DIR) -> None:
    templates = {name: (ROOT / "deploy/watchdog" / name).read_bytes() for name in NAMES}
    existing = set()
    for name in NAMES:
        path = directory / name
        if path.exists(follow_symlinks=False):
            info = path.lstat()
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid
                or info.st_nlink != 1
                or info.st_mode & 0o022
                or path.read_bytes() != templates[name]
            ):
                raise RuntimeError("Unexpected watchdog unit, refusing to replace or remove it")
            existing.add(name)
        fragment = systemctl("show", "-p", "FragmentPath", "--value", name)
        if (
            fragment
            and fragment != str(path)
            or systemctl("show", "-p", "DropInPaths", "--value", name)
        ):
            raise RuntimeError("Unexpected watchdog override or fragment")

    if not install:
        if TIMER in existing:
            systemctl("disable", "--now", TIMER)
        if SERVICE in existing:
            systemctl("stop", SERVICE)
        for name in existing:
            (directory / name).unlink()
        systemctl("daemon-reload")
        return

    Runtime().units_safe()
    subprocess.run(
        (
            str(APP / "venv/bin/python"),
            "-IBc",
            "from kvazar_agent.runtime import Runtime; Runtime.watch_controller",
        ),
        check=True,
        timeout=10,
    )
    created = []
    try:
        for name in NAMES:
            if name in existing:
                continue
            with (directory / name).open("xb") as stream:
                created.append(directory / name)
                os.fchmod(stream.fileno(), 0o644)
                stream.write(templates[name])
                stream.flush()
                os.fsync(stream.fileno())
        systemctl("daemon-reload")
        for name in NAMES:
            if systemctl("show", "-p", "FragmentPath", "--value", name) != str(
                directory / name
            ) or systemctl("show", "-p", "DropInPaths", "--value", name):
                raise RuntimeError("Unexpected installed watchdog unit")
        systemctl("enable", "--now", TIMER)
        systemctl("is-active", "--quiet", TIMER)
    except Exception:
        if directory / TIMER in created:
            systemctl("disable", "--now", TIMER)
        for path in created:
            path.unlink(missing_ok=True)
        systemctl("daemon-reload")
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "remove"))
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("Run from the root-owned verified release checkout as administrator")
    with locked():
        manage(args.action == "install")


if __name__ == "__main__":
    main()
