import contextlib
import os
import re
import socket
import sqlite3
import stat
import struct
import threading
import time
import uuid
from dataclasses import asdict
from pathlib import Path

from .management import Controller
from .management_journal import APIError
from .management_schema import BODY_LIMIT, REPLY_LIMIT, fields, string
from .model import GatewayError, canonical, strict_json
from .runtime import Runtime, locked

PEER_FILE = Path("/etc/kvazar-gateway/api-peer-uid")
ADDRESS = "/run/kvazar-gateway/api/control.sock"


def allowed_uid(path: Path = PEER_FILE) -> int:
    from scripts.kvazar_install.artifacts import InstallError
    from scripts.kvazar_install.native import account_identity
    from scripts.kvazar_install.storage import read_json

    overflow = int(Path("/proc/sys/kernel/overflowuid").read_text(encoding="utf-8").strip())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        raw = stream.read(20)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != 0
        or info.st_nlink != 1
        or stat.S_IMODE(info.st_mode) != 0o600
        or not re.fullmatch(rb"[1-9][0-9]{0,9}\n?", raw)
        or not 1 <= int(raw) < 2**32 - 1
        or int(raw) == 65534
        or int(raw) == overflow
    ):
        raise GatewayError("Invalid native API service identity")
    try:
        identity = account_identity("kvazar-api")
        owner = read_json(path.with_name("api-account.json"), mode=0o600)
        if owner != asdict(identity) or identity.uid != int(raw):
            raise GatewayError("Invalid native API service identity")
    except InstallError:
        raise GatewayError("Invalid native API service identity") from None
    return identity.uid


def prepare_runtime_directory() -> int:
    import grp

    from scripts.kvazar_install.artifacts import InstallError
    from scripts.kvazar_install.native import Paths, check_api_runtime, prepare_api_runtime
    from scripts.kvazar_install.storage import present

    if os.geteuid() != 0:
        raise GatewayError("The Management API socket setup requires root")
    try:
        paths = Paths()
        allowed_uid(paths.config / "api-peer-uid")
        gid = grp.getgrnam("kvazar-api").gr_gid
        if present(paths.volatile / "api"):
            # The installer starts the socket while holding the same native lock.
            check_api_runtime(paths, gid)
        else:
            with locked(blocking=True):
                prepare_api_runtime(paths, gid)
    except InstallError as error:
        raise GatewayError(str(error)) from None
    return 0


def authorized(conn: socket.socket, uid: int) -> bool:
    credentials = getattr(socket, "SO_PEERCRED", None)
    if credentials is None or uid in {0, 65534, 2**32 - 1}:
        return False
    try:
        pid, peer, _group = struct.unpack(
            "=iII", conn.getsockopt(socket.SOL_SOCKET, credentials, 12)
        )
        return bool(pid > 0 and peer == uid)
    except (OSError, struct.error):
        return False


def receive(conn: socket.socket, deadline: float, limit: int = BODY_LIMIT) -> object:
    data = bytearray()
    while True:
        conn.settimeout(max(0.001, deadline - time.monotonic()))
        chunk = conn.recv(min(8192, limit + 2 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
        if len(data) > limit + 1:
            raise APIError("BODY_TOO_LARGE")
        if time.monotonic() >= deadline:
            raise TimeoutError
    if data.count(b"\n") != 1 or not data.endswith(b"\n"):
        raise APIError("INVALID_REQUEST")
    try:
        return strict_json(data[:-1].decode("utf-8"))
    except (UnicodeError, GatewayError):
        raise APIError("INVALID_REQUEST") from None


def connection(conn: socket.socket, controller: Controller, uid: int) -> None:
    with conn:
        if not authorized(conn, uid):
            return
        deadline = time.monotonic() + 5
        request_id = str(uuid.uuid4())
        try:
            request = fields(
                receive(conn, deadline),
                {"version", "request_id", "operation", "params"},
                set(),
                "request",
            )
            request_id = string(request["request_id"], "request_id", 64)
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", request_id):
                raise APIError("INVALID_REQUEST")
            if type(request["version"]) is not int or request["version"] != 1:
                raise APIError("VERSION_UNSUPPORTED")
            operation = string(request["operation"], "operation", 64)
            result = controller.submit(uid, operation, request["params"])
            reply = canonical({"version": 1, "request_id": request_id, "result": result})
            if len(reply) > REPLY_LIMIT:
                raise APIError("RESPONSE_TOO_LARGE")
        except APIError as error:
            reply = canonical({"version": 1, "request_id": request_id, "error": error.error})
        except (sqlite3.Error, GatewayError, OSError, ValueError, TypeError, KeyError):
            reply = canonical(
                {"version": 1, "request_id": request_id, "error": {"code": "NATIVE_UNAVAILABLE"}}
            )
        if time.monotonic() < deadline:
            conn.settimeout(max(0.001, deadline - time.monotonic()))
            with contextlib.suppress(OSError):
                conn.sendall(reply + b"\n")


def run() -> int:
    if (
        os.geteuid() != 0
        or os.environ.get("LISTEN_PID") != str(os.getpid())
        or os.environ.get("LISTEN_FDS") != "1"
    ):
        raise GatewayError("The native API requires its systemd socket")
    uid = allowed_uid()
    with socket.socket(fileno=3) as listener:
        if listener.family != socket.AF_UNIX or listener.getsockname() != ADDRESS:
            raise GatewayError("Unexpected systemd socket")
        controller = Controller(Runtime())
        threading.Thread(target=collect_metrics, args=(controller,), daemon=True).start()
        capacity = threading.BoundedSemaphore(8)
        threading.Thread(target=execute_jobs, args=(controller,), daemon=True).start()
        while True:
            capacity.acquire()
            try:
                conn, _ = listener.accept()
            except BaseException:
                capacity.release()
                raise

            def serve(peer: socket.socket) -> None:
                try:
                    connection(peer, controller, uid)
                finally:
                    capacity.release()

            threading.Thread(target=serve, args=(conn,), daemon=True).start()
    return 0


def collect_metrics(controller: Controller) -> None:
    while True:
        started = time.monotonic()
        controller.capture_metrics()
        time.sleep(max(0, started + controller.measurements.INTERVAL - time.monotonic()))


def execute_jobs(controller: Controller) -> None:
    while True:
        try:
            if not controller.journal.snapshot()["initialized"] or controller.pending():
                with locked():
                    controller.recover()
                    entry = controller.journal.work()
                    if entry is not None:
                        controller.execute(entry)
        except (GatewayError, APIError, sqlite3.Error, OSError):
            # Keep socket polling available when an external native owner holds the lock.
            pass
        time.sleep(0.1)
