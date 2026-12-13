import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import host
from .artifacts import (
    VERSION_PATTERN,
    Artifact,
    InstallError,
    download_verified,
    extract_xray,
    file_sha256,
)
from .storage import (
    OWNER_FILE,
    OWNER_TEXT,
    Store,
    check_hwid,
    check_owned_dir,
    check_removal,
    ensure_owned_dir,
    finish_removal,
    prepare_hwid,
    present,
    read_json,
    read_small,
    removal_directory,
    remove_tree,
    stage_removal,
    sync_dir,
    verify_path,
    write_atomic,
)

ACCOUNTS = ("kvazar-agent", "kvazar-xray")
COMMENT = "Kvazar Gateway managed service account"
CORE_FILES = {"xray": "xray", "geoip": "geoip.dat", "geosite": "geosite.dat"}
API_UNITS = ("kvazar-gateway-api.socket", "kvazar-gateway-api.service")
API_TMPFILES = "kvazar-gateway-api.conf"
APP_FILES = ("artifacts.toml", "venv/bin/python", *(f"units/{unit}" for unit in host.UNITS))
SITE = "venv/lib/python3.13/site-packages"
AGENT_MODULES = (
    "__init__.py",
    "__main__.py",
    "config.py",
    "dhcpv4.py",
    "gateway.py",
    "local_dns.py",
    "management.py",
    "management_cli.py",
    "management_journal.py",
    "management_schema.py",
    "management_socket.py",
    "management_worker.py",
    "model.py",
    "netplan_host.py",
    "operations.py",
    "registry.py",
    "runtime.py",
    "subscription.py",
)
SHARED_INSTALLER = ("__init__.py", "artifacts.py", "host.py", "native.py", "storage.py")
AGENT_FILES = (
    *(f"{SITE}/kvazar_agent/{name}" for name in AGENT_MODULES),
    f"{SITE}/scripts/__init__.py",
    *(f"{SITE}/scripts/kvazar_install/{name}" for name in SHARED_INSTALLER),
)
LAUNCHER = "venv/bin/kvazar-gateway"
API_FILES = tuple(f"units/{name}" for name in (*API_UNITS, API_TMPFILES))
NATIVE_FILES = (*APP_FILES, *AGENT_FILES, LAUNCHER, *API_FILES)
LOCAL_DNS_FILE = f"{SITE}/kvazar_agent/local_dns.py"
PRE_LOCAL_DNS_AGENT_FILES = tuple(name for name in AGENT_FILES if name != LOCAL_DNS_FILE)
PRE_LOCAL_DNS_FILES = (*APP_FILES, *PRE_LOCAL_DNS_AGENT_FILES, LAUNCHER, *API_FILES)
MAX_NATIVE_INPUT = 64 * 1024
MAX_PYTHON_INPUT = 128 * 1024
GEO_INTERVAL = 86_400
GEO_RETRY_INTERVAL = 300
GEO_STATUS = "geoassets-check.json"


@dataclass(frozen=True)
class Paths:
    runtime: Path = Path("/opt/kvazar-gateway-runtime")
    config: Path = Path("/etc/kvazar-gateway")
    state: Path = Path("/var/lib/kvazar-gateway")
    volatile: Path = Path("/run/kvazar-gateway")

    @property
    def managed(self) -> dict[Path, int]:
        return {self.runtime: 0o755, self.volatile: 0o755, self.state: 0o755, self.config: 0o750}

    @property
    def app(self) -> Store:
        return Store(self.runtime / "app")

    @property
    def core(self) -> Store:
        return Store(self.runtime / "xray")


def update_observation(paths: Paths) -> dict[str, Any]:
    """Expose revision and bounded event metadata without publishing the updater log."""
    state = paths.config / "app-deployment.json"
    if not present(state):
        return {
            "current_revision": None,
            "previous_revision": None,
            "pending_revision": None,
            "availability": None,
            "history": [],
        }
    selected = read_json(state, mode=0o600)
    revision_pattern = r"(?:[a-f0-9]{40}|[a-f0-9]{64})"

    def revision(key: str) -> str | None:
        release = selected.get(key)
        if release is None and key != "current":
            return None
        value = release.get("revision") if isinstance(release, dict) else None
        if not isinstance(value, str) or not re.fullmatch(revision_pattern, value):
            raise InstallError("Invalid coordinated release revision")
        return value

    installed = revision("current")
    log = paths.config / "app-update.log"
    history: list[dict[str, Any]] = []
    checked = None
    before_channel_change = False
    if present(log):
        verify_path(log, mode=0o600)
        with os.fdopen(os.open(log, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
            size = os.fstat(stream.fileno()).st_size
            stream.seek(max(0, size - 64 * 1024))
            lines = stream.read(64 * 1024).splitlines()
        if size > 64 * 1024:
            lines = lines[1:]
        for line in reversed(lines):
            try:
                row = json.loads(line)
                result, at = row["result"], row["time_unix"]
                old, target = row["old_revision"], row["new_revision"]
                if (
                    type(at) is not int
                    or not 0 < at <= int(time.time()) + 60
                    or not isinstance(old, str)
                    or not re.fullmatch(revision_pattern, old)
                    or not isinstance(target, str)
                    or not re.fullmatch(revision_pattern, target)
                ):
                    continue
                if result == "channel_selected":
                    before_channel_change = True
                if (
                    not before_channel_change
                    and result in {"checked", "up_to_date"}
                    and old == installed
                    and checked is None
                ):
                    checked = {
                        "time_unix": at,
                        "available": old != target,
                        "target_revision": target,
                    }
                if (
                    result
                    in {
                        "updated",
                        "rolled_back",
                        "restored",
                        "recovered",
                        "failed",
                        "recovery_required",
                    }
                    and len(history) < 20
                ):
                    history.append(
                        {
                            "result": result,
                            "time_unix": at,
                            "old_revision": old,
                            "new_revision": target,
                        }
                    )
            except (ValueError, KeyError, TypeError, UnicodeError):
                continue
    return {
        "current_revision": installed,
        "previous_revision": revision("previous"),
        "pending_revision": revision("pending"),
        "availability": checked,
        "history": history,
    }


@dataclass(frozen=True)
class Identity:
    uid: int
    gid: int


def account_exists(name: str) -> tuple[bool, bool]:
    import grp
    import pwd

    try:
        pwd.getpwnam(name)
        user = True
    except KeyError:
        user = False
    try:
        grp.getgrnam(name)
        group = True
    except KeyError:
        group = False
    return user, group


def account_identity(name: str) -> Identity:
    import grp
    import pwd

    try:
        user = pwd.getpwnam(name)
        group = grp.getgrnam(name)
        canonical_user = pwd.getpwuid(user.pw_uid).pw_name
        canonical_group = grp.getgrgid(group.gr_gid).gr_name
    except KeyError:
        raise InstallError(f"Managed identity {name} is incomplete") from None
    if (
        user.pw_uid == 0
        or user.pw_gid == 0
        or user.pw_gid != group.gr_gid
        or user.pw_gecos != COMMENT
        or user.pw_dir != "/nonexistent"
        or user.pw_shell != "/usr/sbin/nologin"
        or canonical_user != name
        or canonical_group != name
        or any(entry.pw_uid == user.pw_uid and entry.pw_name != name for entry in pwd.getpwall())
        or not isolated_group(name, group.gr_gid, group.gr_mem)
        or set(os.getgrouplist(name, group.gr_gid)) != {group.gr_gid}
    ):
        raise InstallError(f"Existing account {name} does not match the Kvazar service identity")
    status, password = host.query("/usr/bin/passwd", "-S", name)
    if status != 0 or len(password.split()) < 2 or password.split()[1] != "L":
        raise InstallError(f"Service account {name} must have a locked password")
    return Identity(user.pw_uid, group.gr_gid)


def isolated_group(name: str, gid: int, members: list[str]) -> bool:
    import grp
    import pwd

    return (
        gid != 0
        and not members
        and not any(entry.gr_gid == gid and entry.gr_name != name for entry in grp.getgrall())
        and not any(entry.pw_gid == gid and entry.pw_name != name for entry in pwd.getpwall())
    )


def check_accounts(config: Path) -> dict[str, object]:
    path = config / "install-accounts.json"
    records = read_json(path, mode=0o600) if present(path) else {}
    if set(records) - set(ACCOUNTS):
        raise InstallError("Unexpected Kvazar account records")
    for name in ACCOUNTS:
        user, group = account_exists(name)
        if name not in records:
            if user or group:
                raise InstallError(
                    f"Account or group already exists outside Kvazar ownership: {name}"
                )
        elif records[name] == "creating" and (user, group) == (False, False):
            continue
        elif not user or not group:
            raise InstallError(f"Managed account or group is incomplete: {name}")
        else:
            identity = asdict(account_identity(name))
            if records[name] not in ("creating", identity):
                raise InstallError(f"Managed account UID or GID changed: {name}")
    return records


def prepare_accounts(config: Path) -> dict[str, Identity]:
    path = config / "install-accounts.json"
    records = check_accounts(config)
    identities = {}
    for name in ACCOUNTS:
        if name not in records:
            records[name] = "creating"
            write_atomic(path, json.dumps(records) + "\n", replace=present(path))
        if account_exists(name) == (False, False):
            code, _ = host.query(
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
                name,
                timeout=30,
            )
            if code != 0:
                raise InstallError(
                    f"Could not create service account {name}. Inspect and rerun install."
                )
        identity = account_identity(name)
        identities[name] = identity
        if records[name] != asdict(identity):
            records[name] = asdict(identity)
            write_atomic(path, json.dumps(records) + "\n", replace=True)
    return identities


def purge_accounts(config: Path) -> None:
    import grp

    path = config / "install-accounts.json"
    if not present(path):
        return
    records = read_json(path, mode=0o600)
    if set(records) - set(ACCOUNTS):
        raise InstallError("Unexpected Kvazar account records")
    # Persist the fact that the checked account may disappear before the next retry.
    for name in ACCOUNTS:
        if name not in records:
            continue
        user, group = account_exists(name)
        record = records[name]
        if record == "creating" and not user and not group:
            del records[name]
            write_atomic(path, json.dumps(records) + "\n", replace=True)
            continue
        if isinstance(record, dict) and set(record) == {"removing"}:
            identity = record["removing"]
        else:
            identity = asdict(account_identity(name))
            if record not in ("creating", identity):
                raise InstallError(f"Managed account UID or GID changed: {name}")
            records[name] = {"removing": identity}
            write_atomic(path, json.dumps(records) + "\n", replace=True)
        if user:
            if identity != asdict(account_identity(name)):
                raise InstallError(f"Managed account UID or GID changed: {name}")
            if host.query("/usr/sbin/userdel", name, timeout=30)[0] != 0:
                raise InstallError(f"Could not remove the managed service account {name}")
        if account_exists(name)[1]:
            existing = grp.getgrnam(name)
            if (
                not isinstance(identity, dict)
                or type(identity.get("gid")) is not int
                or identity.get("gid") != existing.gr_gid
                or not isolated_group(name, existing.gr_gid, existing.gr_mem)
            ):
                raise InstallError(f"Managed group changed: {name}")
            if host.query("/usr/sbin/groupdel", name, timeout=30)[0] != 0:
                raise InstallError(f"Could not remove the managed group {name}")
        del records[name]
        write_atomic(path, json.dumps(records) + "\n", replace=True)


def check_managed_root(path: Path, mode: int) -> None:
    for parent in reversed(path.parents):
        verify_path(parent, directory=True)
    if present(path):
        check_owned_dir(path, mode)


def safe_roots(paths: Paths) -> None:
    for path, mode in paths.managed.items():
        check_managed_root(path, mode)


def check_api_runtime(paths: Paths, gid: int) -> None:
    check_managed_root(paths.volatile, 0o755)
    check_owned_dir(paths.volatile, 0o755, gid=0)
    verify_path(paths.volatile / "api", directory=True, mode=0o750, gid=gid)


def prepare_api_runtime(paths: Paths, gid: int) -> None:
    # Called under the native lock. The package's tmpfiles rule is run
    # explicitly, after the parent has been created and verified.
    safe_roots(paths)
    ensure_owned_dir(paths.volatile, 0o755, gid=0)
    child = paths.volatile / "api"
    if present(child):
        check_api_runtime(paths, gid)
        return
    recipe = paths.app.path / "selection" / "current" / "units" / API_TMPFILES
    verify_path(recipe, mode=0o644)
    if host.query("/usr/bin/systemd-tmpfiles", "--create", str(recipe))[0]:
        raise InstallError("Could not provision the Management API socket directory")
    check_api_runtime(paths, gid)


def repair_api_runtime(paths: Paths, gid: int) -> None:
    # This migration is only for the API-only tree created by the old tmpfiles
    # rule. Keep the mounted directory and any listening socket in place.
    for path, mode in paths.managed.items():
        if path != paths.volatile:
            check_managed_root(path, mode)
    for parent in reversed(paths.volatile.parents):
        verify_path(parent, directory=True)
    marker = paths.volatile / OWNER_FILE
    if present(marker):
        check_api_runtime(paths, gid)
        return
    verify_path(paths.volatile, directory=True, mode=0o755, gid=0)
    if {entry.name for entry in paths.volatile.iterdir()} != {"api"}:
        raise InstallError("Unexpected entries in the unmarked Kvazar runtime directory")
    child = paths.volatile / "api"
    verify_path(child, directory=True, mode=0o750, gid=gid)
    for entry in child.iterdir():
        info = entry.lstat()
        if (
            entry.name != "control.sock"
            or not stat.S_ISSOCK(info.st_mode)
            or info.st_uid != 0
            or info.st_gid != gid
            or stat.S_IMODE(info.st_mode) != 0o660
            or info.st_nlink != 1
        ):
            raise InstallError("Unexpected entries in the legacy Management API socket directory")
    write_atomic(marker, OWNER_TEXT, 0o644, gid=0)
    check_api_runtime(paths, gid)


def prepare_host(paths: Paths) -> None:
    ensure_owned_dir(paths.config, 0o750)
    identities = prepare_accounts(paths.config)
    agent = identities["kvazar-agent"]
    xray = identities["kvazar-xray"]
    if paths.config.stat().st_gid not in (0, agent.gid):
        raise InstallError("Unexpected group on the Kvazar configuration directory")
    if paths.config.stat().st_gid != agent.gid:
        os.chown(paths.config, 0, agent.gid)
        sync_dir(paths.config)
    prepare_hwid(paths.config / "hwid", agent.gid)
    mode = paths.config / "install-mode"
    if not present(mode):
        write_atomic(mode, "TEST\n", 0o644)
    ensure_owned_dir(paths.runtime, 0o755)
    ensure_owned_dir(paths.state, 0o755)
    ensure_owned_dir(paths.volatile, 0o755)
    ensure_owned_dir(paths.state / "xray", 0o750, xray.gid)
    data = paths.state / "agent"
    if not present(data):
        temporary = Path(tempfile.mkdtemp(prefix=".kvazar-agent-", dir=paths.state))
        try:
            os.chown(temporary, agent.uid, agent.gid)
            temporary.chmod(0o700)
            sync_dir(temporary)
            temporary.rename(data)
            sync_dir(paths.state)
        finally:
            if temporary.exists():
                remove_tree(temporary)
    verify_path(data, directory=True, mode=0o700, uid=agent.uid, gid=agent.gid)
    paths.app.prepare()
    paths.core.prepare()


def remove_installation(paths: Paths, *, purge: bool) -> None:
    safe_roots(paths)
    targets = [paths.runtime, paths.volatile]
    if not purge and any(present(removal_directory(path)) for path in (paths.state, paths.config)):
        raise InstallError("A purge is incomplete. Resume with uninstall.sh --purge.")
    if purge:
        targets = [paths.config, *targets, paths.state]
    for target in targets:
        check_removal(target, paths.managed[target])
    if purge:
        print(
            "WARNING: Purge permanently removes Kvazar settings, HWID, and working data.",
            flush=True,
        )
    for target in targets:
        stage_removal(target)
    for target in targets:
        if target != paths.config:
            finish_removal(target)
    if purge:
        config = removal_directory(paths.config) / "tree"
        if present(config):
            verify_path(config, directory=True, mode=0o750)
            purge_accounts(config)
        finish_removal(paths.config)


@dataclass(frozen=True)
class InstalledCore:
    directory: Path
    artifacts: dict[str, Artifact]


def verify_inventory(directory: Path, index: object, files: dict[str, str]) -> None:
    if not isinstance(index, dict) or set(index) != set(files):
        raise InstallError("Invalid installed file inventory")
    for name, relative in files.items():
        file = directory / relative
        for parent in file.parents:
            if parent == directory:
                break
            verify_path(parent, directory=True)
        verify_path(file, mode=0o755 if name in {"xray", "venv/bin/python", LAUNCHER} else 0o644)
        if file_sha256(file) != index[name]:
            raise InstallError(f"Managed artifact integrity failed: {name}")


def read_core(directory: Path, arch: str) -> InstalledCore:
    record = read_json(directory / "release.json", mode=0o644)
    if record.get("arch") != arch:
        raise InstallError("Installed Xray architecture does not match the host")
    verify_inventory(directory, record.get("files"), CORE_FILES)
    raw = record.get("artifacts")
    if not isinstance(raw, dict) or set(raw) != set(CORE_FILES):
        raise InstallError("Invalid installed artifact metadata")
    artifacts = {}
    for name, asset in raw.items():
        if not isinstance(asset, dict):
            raise InstallError("Invalid installed artifact metadata")
        version, url, digest = (asset.get(key) for key in ("version", "url", "sha256"))
        if (
            not isinstance(version, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", version)
            or (name == "xray" and not re.fullmatch(VERSION_PATTERN, version))
            or not isinstance(url, str)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[a-f0-9]{64}", digest)
        ):
            raise InstallError("Invalid installed artifact metadata")
        artifacts[name] = Artifact(version, url, digest)
    return InstalledCore(directory, artifacts)


def fetch_xray(artifact: Artifact, target: Path, arch: str) -> None:
    with tempfile.TemporaryDirectory(prefix=".download-", dir=target.parent) as temp:
        archive = Path(temp) / "xray.zip"
        download_verified(artifact, archive)
        extract_xray(archive, target, arch)


def prepare_core(
    directory: Path,
    arch: str,
    artifacts: dict[str, Artifact],
    prior: InstalledCore | None,
    download: Callable[[Artifact, Path], None],
    xray_download: Callable[[Artifact, Path, str], None],
    smoke: Callable[[Path], None],
) -> None:
    digests = {}
    for name, filename in CORE_FILES.items():
        target = directory / filename
        asset = artifacts[name]
        if prior is not None and prior.artifacts[name] == asset:
            shutil.copyfile(prior.directory / filename, target)
        elif name == "xray":
            xray_download(asset, target, arch)
        else:
            download(asset, target)
        target.chmod(0o755 if name == "xray" else 0o644)
        digests[name] = file_sha256(target)
    record = {
        "arch": arch,
        "artifacts": {name: asdict(value) for name, value in artifacts.items()},
        "files": digests,
    }
    write_atomic(directory / "release.json", json.dumps(record) + "\n", 0o644)
    directory.chmod(0o755)
    smoke(directory / "xray")


def smoke_xray(binary: Path, version: str) -> None:
    code, output = host.query(
        "/usr/sbin/runuser", "-u", "kvazar-xray", "--", str(binary), "version", timeout=15
    )
    if code != 0 or not output.startswith(f"Xray {version} "):
        raise InstallError("Staged Xray failed the unprivileged version smoke check")


def geo_observation(state: Path, now: int | None = None) -> dict[str, Any]:
    now = int(time.time()) if now is None else now
    try:
        record = read_json(state / GEO_STATUS, mode=0o600)
        checked = record.get("checked_at")
        result = record.get("result")
        if (
            type(checked) is not int
            or checked <= 0
            or result
            not in {
                "CHECKING",
                "UPDATED",
                "UNCHANGED",
                "UPSTREAM_ERROR",
                "INVALID_CHECKSUM",
                "ACTIVATION_FAILED",
                "RECOVERY_REQUIRED",
                "DEFERRED",
            }
        ):
            raise InstallError("Invalid GeoAssets status")
        if result == "CHECKING" and now - checked >= GEO_RETRY_INTERVAL:
            result = "INTERRUPTED"
        target = record.get("target_version")
        return {
            "checked_at": checked,
            "result": result,
            "target_version": target
            if isinstance(target, str) and re.fullmatch(r"[0-9]{12}", target)
            else None,
        }
    except (OSError, InstallError, TypeError):
        return {"checked_at": None, "result": "NEVER", "target_version": None}


def geo_due(state: Path, now: int) -> bool:
    record = geo_observation(state, now)
    checked = record["checked_at"]
    if not isinstance(checked, int):
        return True
    interval = (
        GEO_RETRY_INTERVAL if record["result"] in {"DEFERRED", "INTERRUPTED"} else GEO_INTERVAL
    )
    return now < checked or now - checked >= interval


def schedule_geo(state: Path) -> None:
    if not geo_due(state, int(time.time())):
        return
    # The existing refresh timer also runs after an app upgrade from an older controller.
    host.query(
        "/usr/bin/systemd-run",
        "--quiet",
        "--no-block",
        "--collect",
        "--unit=kvazar-gateway-geoassets",
        "--property=Type=oneshot",
        "--property=TimeoutStartSec=180",
        "--property=UMask=0077",
        "--property=NoNewPrivileges=yes",
        "--property=ProtectSystem=strict",
        "--property=ProtectHome=yes",
        "--property=PrivateTmp=yes",
        "--property=PrivateDevices=yes",
        "--property=ProtectKernelModules=yes",
        "--property=ProtectControlGroups=yes",
        "--property=CapabilityBoundingSet=CAP_SETUID CAP_SETGID CAP_CHOWN CAP_DAC_OVERRIDE CAP_NET_ADMIN",
        "--property=RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6 AF_NETLINK",
        "--property=ReadWritePaths=/opt/kvazar-gateway-runtime/xray /var/lib/kvazar-gateway/agent /var/lib/kvazar-gateway/xray /run",
        "/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/python",
        "-I",
        "-B",
        "-m",
        "kvazar_agent",
        "_geo-update",
    )


def app_inputs(repo: Path) -> dict[str, Path]:
    manifest = repo / "deploy/manifests/artifacts.toml"
    units = repo / "deploy/systemd"
    paths = {"artifacts.toml": manifest, **{f"units/{name}": units / name for name in host.UNITS}}
    paths.update({name: units / Path(name).name for name in API_FILES})
    paths.update(
        {
            f"{SITE}/kvazar_agent/{name}": repo / "agent/kvazar_agent" / name
            for name in AGENT_MODULES
        }
    )
    paths[f"{SITE}/scripts/__init__.py"] = repo / "scripts/__init__.py"
    paths.update(
        {
            f"{SITE}/scripts/kvazar_install/{name}": repo / "scripts/kvazar_install" / name
            for name in SHARED_INSTALLER
        }
    )
    for name, source in paths.items():
        if source.resolve() != source:
            raise InstallError(f"Installer input must be a regular checkout file: {source}")
        verify_path(source)
        limit = MAX_PYTHON_INPUT if name.startswith(f"{SITE}/") else MAX_NATIVE_INPUT
        size = source.stat().st_size
        if size > limit:
            raise InstallError(
                f"Installer input exceeds the allowed size: {source} ({size} bytes, limit {limit})"
            )
    return paths


def prepare_app(directory: Path, sources: dict[str, Path]) -> None:
    units = directory / "units"
    units.mkdir()
    units.chmod(0o755)
    digests = {}
    host.create_venv(directory / "venv")
    for name, source in sources.items():
        target = directory / name
        if not target.parent.exists():
            target.parent.mkdir(parents=True)
            for parent in target.parents:
                if parent == directory or parent.stat().st_mode & 0o005:
                    break
                parent.chmod(0o755)
        shutil.copyfile(source, target)
        target.chmod(0o644)
        digests[name] = file_sha256(target)
    python = directory / "venv/bin/python"
    python.chmod(0o755)
    digests["venv/bin/python"] = file_sha256(python)
    if any(name.startswith(SITE) for name in sources):
        launcher = directory / LAUNCHER
        launcher.write_text(
            "#!/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/python -IB\n"
            "from kvazar_agent.__main__ import main\n"
            "raise SystemExit(main())\n",
            encoding="utf-8",
            newline="\n",
        )
        launcher.chmod(0o755)
        digests[LAUNCHER] = file_sha256(launcher)
    with tempfile.TemporaryDirectory(prefix=".verify-units-", dir=directory) as temporary:
        verification = Path(temporary)
        for name in (*host.UNITS, *(name for name in API_UNITS if f"units/{name}" in sources)):
            template = (units / name).read_text(encoding="utf-8")
            candidate = template.replace(
                "/opt/kvazar-gateway-runtime/app/selection/current/", f"{directory}/"
            )
            (verification / name).write_text(candidate, encoding="utf-8", newline="\n")
        if all(f"units/{name}" in sources for name in API_UNITS):
            host.verify_units(verification, extra=API_UNITS)
        else:
            host.verify_units(verification)
    write_atomic(directory / "release.json", json.dumps({"files": digests}) + "\n", 0o644)


def read_app(directory: Path, *, require_current: bool = False) -> dict[str, object]:
    record = read_json(directory / "release.json", mode=0o644)
    entries = record.get("files")
    if require_current or present(directory / LOCAL_DNS_FILE):
        verify_inventory(directory, entries, {name: name for name in NATIVE_FILES})
        return record
    # Historical inventories describe releases from before local_dns.py was packaged.
    legacy_units = {
        "units/kvazar-gateway-guard.service",
        "units/kvazar-gateway-xray-transparent.service",
    }
    lan_files = {
        "units/kvazar-gateway-lan-forwarding.service",
        "units/kvazar-gateway-dhcpv4.service",
        f"{SITE}/kvazar_agent/dhcpv4.py",
    }
    prior_app = tuple(name for name in APP_FILES if name not in lan_files)
    legacy_app = tuple(name for name in prior_app if name not in legacy_units)
    stage5_agent = tuple(
        name
        for name in PRE_LOCAL_DNS_AGENT_FILES
        if "/management" not in name and name not in lan_files
    )
    legacy_native = (
        *legacy_app,
        *(name for name in stage5_agent if not name.endswith("/gateway.py")),
        LAUNCHER,
    )
    inventories: tuple[tuple[str, ...], ...] = (
        legacy_app,
        legacy_native,
        prior_app,
        APP_FILES,
        (*prior_app, *stage5_agent, LAUNCHER),
        (*APP_FILES, *stage5_agent, LAUNCHER),
        tuple(name for name in PRE_LOCAL_DNS_FILES if name not in lan_files),
        PRE_LOCAL_DNS_FILES,
    )
    netplan_files = {
        "units/kvazar-gateway-netplan.service",
        "units/kvazar-gateway-netplan.timer",
        "units/kvazar-gateway-netplan-boot.service",
        f"{SITE}/kvazar_agent/netplan_host.py",
    }
    inventories += tuple(
        tuple(name for name in files if name not in netplan_files) for files in inventories
    )
    expected = next(
        (
            files
            for files in inventories
            if isinstance(entries, dict) and set(files) == set(entries)
        ),
        NATIVE_FILES,
    )
    verify_inventory(directory, entries, {name: name for name in expected})
    return record


def validate_mutation(
    paths: Paths,
    *,
    check_config: bool = True,
    allow_removal: bool = False,
    owned_units: dict[str, Path] | None = None,
) -> None:
    safe_roots(paths)
    if not allow_removal and any(present(removal_directory(path)) for path in paths.managed):
        raise InstallError("Native removal is incomplete. Resume the last uninstall operation.")
    conflicts = host.unit_conflicts(owned_units) if owned_units else host.unit_conflicts()
    if conflicts:
        raise InstallError(
            "Conflicting registered systemd unit or override: " + ", ".join(conflicts)
        )
    data = paths.state / "xray"
    if present(data):
        check_owned_dir(data, 0o750)
    if check_config and present(data / "active.json"):
        raise InstallError(
            "An active Xray configuration exists. Live updates require stage 3 checks."
        )


def refuse_running_runtime(paths: Paths) -> None:
    for process in Path("/proc").iterdir():
        if not process.name.isdecimal():
            continue
        try:
            binary = os.readlink(process / "exe").removesuffix(" (deleted)")
        except (FileNotFoundError, PermissionError, ProcessLookupError):
            continue
        if Path(binary).is_relative_to(paths.runtime):
            raise InstallError(
                "A Kvazar runtime process is running. Stop it before changing the runtime."
            )


def validate_hwid_if_present(config: Path) -> None:
    hwid = config / "hwid"
    if present(hwid):
        check_hwid(hwid, account_identity("kvazar-agent").gid)


def service_paths_ready(paths: Paths, *, allow_partial: bool = False) -> bool:
    if any(account_exists(name) != (True, True) for name in ACCOUNTS):
        return False
    agent, xray = (account_identity(name) for name in ACCOUNTS)
    config_gid = paths.config.stat().st_gid
    if config_gid != agent.gid and not (allow_partial and config_gid == 0):
        raise InstallError("Unexpected group on the Kvazar configuration directory")
    ready = True
    data = paths.state / "agent"
    if present(data):
        verify_path(data, directory=True, mode=0o700, uid=agent.uid, gid=agent.gid)
    else:
        ready = False
    xray_data = paths.state / "xray"
    if present(xray_data):
        check_owned_dir(xray_data, 0o750, xray.gid)
    else:
        ready = False
    return ready


def install_mode(config: Path) -> str | None:
    path = config / "install-mode"
    if not present(path):
        return None
    verify_path(path, mode=0o644)
    mode = read_small(path, 16).strip()
    if mode not in {"TEST", "GATEWAY", "DIRECT"}:
        raise InstallError("Invalid install mode")
    return mode


def trim_history(store: Store) -> None:
    try:
        store.prune()
    except (OSError, InstallError):
        print(f"Warning: The release is selected, but old files remain in {store.path}.")
