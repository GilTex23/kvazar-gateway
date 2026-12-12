import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import host
from .artifacts import InstallError
from .native import (
    API_TMPFILES,
    API_UNITS,
    COMMENT,
    Identity,
    Paths,
    account_exists,
    account_identity,
    check_managed_root,
    prepare_api_runtime,
    read_app,
    repair_api_runtime,
    safe_roots,
)
from .storage import present, read_json, read_small, verify_path, write_atomic

ACCOUNT = "kvazar-api"
UNIT_DIR = Path("/etc/systemd/system")
TMPFILES_DIR = Path("/etc/tmpfiles.d")


def managed_identity(config: Path) -> Identity:
    record = config / "api-account.json"
    if present(record):
        stored = read_json(record, mode=0o600)
        identity = account_identity(ACCOUNT)
        if stored != asdict(identity):
            raise InstallError("The Management API UID or GID changed")
    else:
        if any(account_exists(ACCOUNT)) or present(config / "api-peer-uid"):
            raise InstallError(
                "The Management API account or group already exists outside Kvazar ownership"
            )
        status, _ = host.query(
            "/usr/sbin/useradd",
            "--system",
            "--user-group",
            "--no-create-home",
            "--home-dir",
            "/nonexistent",
            "--shell",
            "/usr/sbin/nologin",
            "--comment",
            COMMENT,
            ACCOUNT,
            timeout=30,
        )
        if status:
            raise InstallError("Could not create the dedicated Management API identity")
        identity = account_identity(ACCOUNT)
        write_atomic(record, json.dumps(asdict(identity)) + "\n")
    overflow = int(read_small(Path("/proc/sys/kernel/overflowuid"), 32))
    if identity.uid in {65534, overflow}:
        raise InstallError("The Management API cannot use an overflow UID")
    return identity


def systemctl(*args: str) -> None:
    if host.query("/usr/bin/systemctl", *args, timeout=40)[0]:
        raise InstallError("systemd rejected the Management API operation")


def verify_loaded(name: str, template: Path, *, allow_missing: bool) -> None:
    code, output = host.query(
        "/usr/bin/systemctl",
        "show",
        "--all",
        "-p",
        "LoadState",
        "-p",
        "FragmentPath",
        "-p",
        "DropInPaths",
        name,
    )
    fields = dict(line.split("=", 1) for line in output.splitlines() if "=" in line)
    if (
        fields.get("DropInPaths")
        or not {"LoadState", "FragmentPath", "DropInPaths"} <= fields.keys()
    ):
        raise InstallError(f"Unexpected effective systemd configuration for {name}")
    if allow_missing and fields["LoadState"] == "not-found" and not fields["FragmentPath"]:
        return
    if code or fields["LoadState"] != "loaded" or not fields["FragmentPath"]:
        raise InstallError(f"Cannot verify the loaded Management API unit {name}")
    if Path(fields["FragmentPath"]).resolve() != template.resolve():
        raise InstallError(f"Unexpected systemd unit {name}")


def configure(action: str, paths: Paths) -> None:
    if action == "repair-runtime":
        check_managed_root(paths.config, 0o750)
    else:
        safe_roots(paths)
    current = paths.app.path / "selection" / "current"
    sources = current / "units"
    links = {UNIT_DIR / unit: sources / unit for unit in API_UNITS}
    tmpfiles = TMPFILES_DIR / API_TMPFILES
    for path, target in {**links, tmpfiles: sources / API_TMPFILES}.items():
        if present(path) and (
            not path.is_symlink() or path.lstat().st_uid != 0 or path.readlink() != target
        ):
            raise InstallError(f"Conflicting Management API deployment file {path}")
    systemctl("daemon-reload")
    for name in API_UNITS:
        verify_loaded(name, sources / name, allow_missing=not present(UNIT_DIR / name))

    socket_unit, service_unit = API_UNITS
    peer = paths.config / "api-peer-uid"
    if action == "disable":
        if present(UNIT_DIR / socket_unit):
            systemctl("disable", "--now", socket_unit)
        if present(UNIT_DIR / service_unit):
            systemctl("stop", service_unit)
        for path in links:
            path.unlink(missing_ok=True)
        tmpfiles.unlink(missing_ok=True)
        if present(peer):
            verify_path(peer, mode=0o600)
            peer.unlink()
        systemctl("daemon-reload")
        return

    selected, _ = paths.app.selected()
    if selected is None:
        raise InstallError("Install the native app before enabling its socket")
    inventory = read_app(selected)["files"]
    if not isinstance(inventory, dict) or any(
        f"units/{name}" not in inventory for name in (*API_UNITS, API_TMPFILES)
    ):
        raise InstallError("The selected app does not contain the Management API units")
    if action == "repair-runtime":
        if not present(tmpfiles) or not all(present(path) for path in links):
            raise InstallError(
                "Repair requires the installed legacy Management API socket and tmpfiles rule"
            )
        if not present(paths.config / "api-account.json") or not present(peer):
            raise InstallError("Repair requires a provisioned Management API identity")
        identity = managed_identity(paths.config)
        verify_path(peer, mode=0o600)
        if read_small(peer, 32) != f"{identity.uid}\n":
            raise InstallError("The configured Management API UID does not match its owner")
        repair_api_runtime(paths, identity.gid)
        print("Native ownership verified for the Management API runtime directory.")
        return

    socket_template = sources / socket_unit
    if not any(
        line.startswith("ExecStartPre=") and line.endswith(" -m kvazar_agent _prepare-api-runtime")
        for line in read_small(socket_template).splitlines()
    ):
        raise InstallError(
            "Update the selected native app before enabling this Management API socket"
        )
    identity = managed_identity(paths.config)
    if present(peer):
        verify_path(peer, mode=0o600)
        if read_small(peer, 32) != f"{identity.uid}\n":
            raise InstallError("The configured Management API UID does not match its owner")
    prepare_api_runtime(paths, identity.gid)
    # Older releases installed this leaf-only rule globally. Run the recipe
    # only after native initialization, including at the next boot.
    tmpfiles.unlink(missing_ok=True)
    for path, target in links.items():
        if not present(path):
            path.symlink_to(target)
    systemctl("daemon-reload")
    for name in API_UNITS:
        verify_loaded(name, sources / name, allow_missing=False)
    if not present(peer):
        write_atomic(peer, f"{identity.uid}\n")
    systemctl("enable", "--now", socket_unit)
    print(f"KVAZAR_API_UID={identity.uid}\nKVAZAR_API_GID={identity.gid}")


def main() -> int:
    try:
        configure(sys.argv[1], Paths())
    except (InstallError, OSError, UnicodeError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0
