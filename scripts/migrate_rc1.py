"""One-shot administrator tool for the original managed RC1 controller."""

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

CONTROLLER = Path("/opt/kvazar-gateway-runtime/update-controller")
RC1 = "65c8b76a4b1762f30425555d92aa4ef64ac9c3b5"
TAG = "v1.0.0"
CONTROLLER_DIGEST = "ee5e9e0b40d41a435ef865be299c386c6c70e1eecd56cf3fbbd9161adb046ecf"


def verify_controller(directory: Path) -> None:
    """Fingerprint the Python inventory copied by RC1 install_controller."""
    digest = hashlib.sha256()
    for path in sorted(directory.rglob("*.py")):
        digest.update(path.relative_to(directory).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    if digest.hexdigest() != CONTROLLER_DIGEST:
        raise SystemExit("Expected the original RC1 controller. No settings changed.")


if __name__ == "__main__":
    if os.geteuid() or not sys.flags.isolated or not sys.dont_write_bytecode:
        sys.exit("Run the reviewed tool as root with /usr/bin/python3 -IB")
    verify_controller(CONTROLLER)
    # Use the same protected controller as /usr/local/bin/kvazar-gateway.
    sys.path.insert(0, str(CONTROLLER))

from scripts.kvazar_install import host  # noqa: E402
from scripts.kvazar_install import managed_update as update  # noqa: E402
from scripts.kvazar_install import update_source as source  # noqa: E402
from scripts.kvazar_install.artifacts import InstallError  # noqa: E402
from scripts.kvazar_install.native import Paths, safe_roots  # noqa: E402


def verify_target(repo: Path, target: str, approved: str) -> None:
    if (
        target != approved
        or target == RC1
        or not re.fullmatch("[0-9a-f]{40}", approved)
        or source.revision(repo, f"refs/tags/{TAG}") != approved
        or source.git(repo, "merge-base", RC1, target, check=False) != RC1
    ):
        raise InstallError("Expected the approved v1.0.0 on the RC1 history")


def fingerprint(settings: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def migrate(manager: update.Update, action: str, approved: str = "") -> None:
    """Caller holds RC1's deployment lock for the entire operation."""
    safe_roots(manager.paths)
    state = update.Selection.read(manager.state)
    settings = update.load(manager.settings)
    selected = update.LoadSettings(manager.settings)
    if selected.channel not in {"main", "stable"}:
        raise InstallError("Unexpected RC1 channel")
    if action == "status":
        print(
            json.dumps(
                {
                    "channel": selected.channel,
                    "revision": state.current.revision,
                    "pending": state.pending is not None,
                }
            )
        )
        return
    if state.pending:
        raise InstallError("Recover the interrupted deployment with kvazar-gateway rollback")
    manager.check_selection(state)
    if state.current.revision != RC1 and not (
        action == "apply" and state.current.revision == approved
    ):
        raise InstallError("Expected a managed RC1 installation")

    receipt = manager.settings.with_name("rc1-channel.json")
    if action == "restore-main":
        if (
            selected.channel != "stable"
            or not receipt.is_file()
            or update.load(receipt)
            != {
                "previous": "main",
                "stable_digest": fingerprint(settings),
            }
        ):
            raise InstallError("No matching channel change to undo")
        update.save(manager.settings, {**settings, "channel": "main"})
        receipt.unlink()
        print("Restored main. The installed pair is unchanged.")
        return

    if action == "prepare":
        with tempfile.TemporaryDirectory(dir=manager.paths.runtime) as working:
            repo = Path(working)
            target = source.resolve(
                repo, selected.source, "stable", None, ssh_config=selected.ssh_config
            )
            verify_target(repo, target, approved)
        if selected.channel == "main":
            stable = {**settings, "channel": "stable"}
            # Write the undo record first. A retry is safe on either side of the rename.
            update.save(receipt, {"previous": "main", "stable_digest": fingerprint(stable)})
            update.save(manager.settings, stable)
        print(f"Verified stable {TAG} at {approved}. The installed pair is unchanged.")
        return

    if action != "apply" or selected.channel != "stable":
        raise InstallError("Prepare the stable channel first")

    # RC1 resolves again during update. Check that very clone before it can
    # supply build inputs. The installed controller has no expected-SHA option.
    resolve = source.resolve

    def pinned(
        repo: Path, source: str, channel: str, target: str | None, *, ssh_config: Path | None = None
    ) -> str:
        if channel != "stable" or target is not None:
            raise InstallError("Automatic stable selection required")
        revision = resolve(repo, source, channel, target, ssh_config=ssh_config)
        verify_target(repo, revision, approved)
        return revision

    source.resolve = pinned
    try:
        manager.run("update", None)
    finally:
        source.resolve = resolve


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("status", "restore-main", "prepare", "apply"):
        command = actions.add_parser(name, allow_abbrev=False)
        if name in {"prepare", "apply"}:
            command.add_argument("approved", help="Independently reviewed full v1.0.0 commit ID")
    args = parser.parse_args()
    try:
        for module in (update, source):
            if (
                not module.__file__
                or Path(module.__file__).resolve().parent != CONTROLLER / "scripts/kvazar_install"
            ):
                raise InstallError("Expected the installed controller")
        host.inspect_platform()
        with update.lock(update.UPDATE_LOCK):
            verify_controller(CONTROLLER)
            migrate(update.Update(Paths()), args.action, getattr(args, "approved", ""))
    except update.ERRORS as error:
        print(
            str(error)
            if isinstance(error, InstallError)
            else "Cannot verify the managed deployment",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
