"""Portable private state. Deployment selections and network intent stay host-local."""

import os
import re
import sqlite3
import tempfile
from pathlib import Path

from agent.kvazar_agent import local_dns
from agent.kvazar_agent.model import (
    MAX_STATE,
    Object,
    canonical,
    empty_state,
    load_state,
    obj,
    strict_json,
)
from agent.kvazar_agent.runtime import Runtime, locked
from deploy.compose import web_runtime

from . import native, update_runtime, web
from .artifacts import InstallError
from .managed_update import UPDATE_LOCK, lock
from .storage import Store, present, read_small, sync_dir, verify_path, write_atomic

MAX_BACKUP = MAX_STATE + 128 * 1024
WEB_DB = Path("/var/lib/kvazar-web/auth.sqlite3")


def protected_backup_path(path: Path) -> Path:
    if not path.is_absolute() or ".." in path.parts:
        raise InstallError("Use an absolute backup path in a root-owned directory")
    for parent in path.parents:
        verify_path(parent, directory=True)
    return path


def validate(value: object) -> Object:
    data = obj(value)
    if data.keys() != {"format", "state", "hwid", "local_dns", "admin"} or data["format"] != 1:
        raise InstallError("Unsupported backup format")
    state = obj(data["state"])
    if (
        state.keys() != empty_state().keys()
        or state["schema"] != 1
        or state["running"] is not False
        or len(canonical(state)) > MAX_STATE
    ):
        raise InstallError("Invalid stopped state in the backup")
    if not isinstance(data["hwid"], str) or not re.fullmatch(r"[a-fA-F0-9]{64}", data["hwid"]):
        raise InstallError("Invalid subscription identity in the backup")
    data["local_dns"] = local_dns.entries(data["local_dns"])
    admin = data["admin"]
    if admin is not None and (
        not isinstance(admin, list)
        or len(admin) != 2
        or not all(isinstance(item, str) for item in admin)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}", admin[0])
        or not re.fullmatch(
            r"\$argon2id\$v=19\$m=65536,t=3,p=1\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}", admin[1]
        )
    ):
        raise InstallError("Invalid administrator verifier in the backup")
    return data


def capture(state: Path, hwid: Path, db: Path, records: dict[str, str]) -> Object:
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=6) as connection:
        admin = connection.execute("SELECT username, hash FROM admin WHERE id=1").fetchone()
    return validate(
        {
            "format": 1,
            "state": {**load_state(state), "running": False},
            "hwid": read_small(hwid, 256).strip(),
            "local_dns": records,
            "admin": list(admin) if admin is not None else None,
        }
    )


def install_state(path: Path, data: Object, uid: int, gid: int) -> None:
    fd, name = tempfile.mkstemp(prefix=".restore-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchown(stream.fileno(), uid, gid)
            stream.write(canonical(data))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        sync_dir(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def restore_data(
    data: Object,
    state: Path,
    hwid: Path,
    db: Path,
    uid: int,
    gid: int,
    existing_dns: dict[str, str],
    managed_dns: dict[str, str],
) -> None:
    existing_state = load_state(state)
    if existing_state not in (empty_state(), data["state"]) or existing_dns not in (
        {},
        data["local_dns"],
    ):
        raise InstallError(
            "Restore requires a fresh native instance or a retry with the same backup"
        )
    if set(managed_dns) & data["local_dns"].keys():
        raise InstallError(
            "A local DNS backup record conflicts with the destination panel hostname"
        )
    with sqlite3.connect(db.as_uri() + "?mode=rw", uri=True, timeout=6) as connection:
        if connection.execute("PRAGMA journal_mode").fetchone() != ("delete",):
            raise InstallError("Restore requires the standard web database journal mode")
        connection.execute("BEGIN IMMEDIATE")
        connection.execute("PRAGMA trusted_schema = OFF")
        admin = connection.execute("SELECT username, hash FROM admin WHERE id=1").fetchone()
        if admin is not None and list(admin) != data["admin"]:
            raise InstallError("Restore requires a fresh web administrator database")
        if existing_state != data["state"]:
            install_state(state, data["state"], uid, gid)
        if read_small(hwid, 256).strip() != data["hwid"]:
            write_atomic(hwid, data["hwid"] + "\n", 0o640, gid=gid, replace=True)
        if existing_dns != data["local_dns"]:
            local_dns.store(local_dns.USER, data["local_dns"])
        if data["admin"] is not None:
            if admin is None:
                connection.execute(
                    "INSERT INTO admin(id,username,hash) VALUES (1,?,?)", data["admin"]
                )
            for table in ("sessions", "credential", "attempts"):
                connection.execute(f"DELETE FROM {table}")


def verify_stopped_web() -> None:
    selected, _ = Store(web.WEB_ROOT / "deployment").selected()
    if selected is None:
        raise InstallError("Install the managed panel before restoring")
    state = web_runtime.command(
        "/usr/bin/systemctl",
        "show",
        "-p",
        "ActiveState",
        "--value",
        web.UNIT,
    )
    if state.strip() != "inactive":
        raise InstallError("Stop the managed web service before restoring")
    config = update_runtime.compose_config(selected)
    if web_runtime.command(
        *web_runtime.project_command(selected, config["name"]),
        "ps",
        "-q",
        "--status",
        "running",
        "backend",
        "nginx",
    ).strip():
        raise InstallError("Stop the managed Compose containers before restoring")


def run(action: str, backup: Path) -> None:
    import pwd

    paths = native.Paths()
    native.safe_roots(paths)
    backup = protected_backup_path(backup)
    agent = native.account_identity("kvazar-agent")
    api = pwd.getpwnam("kvazar-api")
    state, hwid = paths.state / "agent/gateway.json", paths.config / "hwid"
    with lock(UPDATE_LOCK), locked(), lock(web.WEB_LOCK):
        verify_path(state.parent, directory=True, mode=0o700, uid=agent.uid, gid=agent.gid)
        if present(state):
            verify_path(state, mode=0o600, uid=agent.uid, gid=agent.gid)
        verify_path(hwid, mode=0o640, gid=agent.gid)
        verify_path(WEB_DB.parent, directory=True, mode=0o700, uid=api.pw_uid, gid=api.pw_gid)
        verify_path(WEB_DB, mode=0o600, uid=api.pw_uid, gid=api.pw_gid)
        records = local_dns.load(local_dns.USER)
        if action == "backup":
            encoded = canonical(capture(state, hwid, WEB_DB, records))
            if len(encoded) > MAX_BACKUP:
                raise InstallError("Portable backup exceeds the supported size")
            write_atomic(backup, encoded.decode("utf-8"))
            print("Created private Kvazar backup")
            return
        verify_path(backup, mode=0o600)
        data = validate(strict_json(read_small(backup, MAX_BACKUP)))
        runtime = Runtime(paths.state / "xray")
        update_runtime.stopped_provisioning(runtime)
        if runtime.gateway.mode() != "TEST" or not runtime.verified_stopped():
            raise InstallError("Restore requires a verified stopped TEST runtime")
        verify_stopped_web()
        restore_data(
            data,
            state,
            hwid,
            WEB_DB,
            agent.uid,
            agent.gid,
            records,
            local_dns.load(local_dns.PANEL),
        )
        print(
            "Restored portable Kvazar state. Start the managed panel and review the TEST configuration."
        )
