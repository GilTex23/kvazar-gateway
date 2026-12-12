import contextlib
import hashlib
import hmac
import math
import secrets
import sqlite3
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from .model import Object, atomic, canonical, strict_json

DAY = 86400
KEY_SKEW = 120
STOP_RECEIPTS = 16
LAUNCH = ("runtime.start", "runtime.restart")
TERMINAL = ("SUCCEEDED", "FAILED", "SUPERSEDED", "UNKNOWN")


class APIError(Exception):
    def __init__(self, code: str, *, retry_after_ms: int | None = None, **details: str) -> None:
        super().__init__(code)
        self.error: Object = {"code": code}
        if details:
            self.error["details"] = details
        if retry_after_ms is None and code == "NATIVE_BUSY":
            retry_after_ms = 1000
        if retry_after_ms is not None:
            self.error["retry_after_ms"] = retry_after_ms


def timestamp(value: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if value is None else value, UTC).isoformat()


def json_value(value: str | bytes) -> Any:
    return strict_json(value.decode() if isinstance(value, bytes) else value)


class Journal:
    def __init__(
        self,
        directory: Path,
        *,
        ordinary: int = 512,
        stops: int = STOP_RECEIPTS,
        initialize: bool = True,
    ) -> None:
        self.directory = directory
        self.path = directory / "operations.sqlite3"
        self.secret_input = directory / "subscription-input.json"
        self.ordinary = ordinary
        self.stops = stops
        if not initialize:
            return
        directory.mkdir(mode=0o700, exist_ok=True)
        with self.transaction() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS meta (
                    id INTEGER PRIMARY KEY CHECK(id=1), digest_key BLOB NOT NULL,
                    fence INTEGER NOT NULL DEFAULT 0, generation TEXT, recovery INTEGER NOT NULL DEFAULT 0,
                    initialized INTEGER NOT NULL DEFAULT 0, controller_phase TEXT
                )
                """)
            db.execute(
                "INSERT OR IGNORE INTO meta(id,digest_key) VALUES (1,?)", (secrets.token_bytes(32),)
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS subscription_reload (
                    id INTEGER PRIMARY KEY CHECK(id=1), commit_id TEXT NOT NULL,
                    generation TEXT NOT NULL, fence INTEGER NOT NULL
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proxy_maintenance (
                    id INTEGER PRIMARY KEY CHECK(id=1), restart_interval_seconds INTEGER NOT NULL
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proxy_calendar (
                    id INTEGER PRIMARY KEY CHECK(id=1), timezone TEXT NOT NULL, times BLOB NOT NULL,
                    consumed_at INTEGER NOT NULL
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS jobs (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL, method TEXT NOT NULL,
                    params BLOB NOT NULL, state TEXT NOT NULL, submitted REAL NOT NULL, started REAL,
                    finished REAL, revision TEXT, result BLOB, error BLOB, recovery TEXT NOT NULL,
                    fence INTEGER NOT NULL, expires REAL, checkpoint BLOB, phase TEXT
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS requests (
                    uid INTEGER NOT NULL, key TEXT NOT NULL, digest BLOB NOT NULL,
                    job TEXT NOT NULL REFERENCES jobs(id), stop INTEGER NOT NULL,
                    PRIMARY KEY(uid,key)
                )
                """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS plans (
                    id TEXT PRIMARY KEY, uid INTEGER NOT NULL, context TEXT NOT NULL,
                    revision TEXT NOT NULL, target BLOB NOT NULL, expires REAL NOT NULL
                )
                """)

    @contextlib.contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=1)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def snapshot(self) -> sqlite3.Row:
        with self.transaction(write=False) as db:
            return self.meta(db)

    def receipt(self, uid: int, method: str, params: Object) -> str | None:
        with self.transaction(write=False) as db:
            previous = db.execute(
                """
                SELECT digest,job FROM requests JOIN jobs ON requests.job=jobs.id
                WHERE uid=? AND key=? AND (finished IS NULL OR finished>=?)
                """,
                (uid, params["idempotency_key"], time.time() - DAY - KEY_SKEW),
            ).fetchone()
            if previous is None:
                return None
            semantic = {
                k: v for k, v in params.items() if k not in {"idempotency_key", "session_context"}
            }
            digest = hmac.digest(
                self.meta(db)["digest_key"], canonical([method, semantic]), "sha256"
            )
            if not hmac.compare_digest(previous["digest"], digest):
                raise APIError("IDEMPOTENCY_MISMATCH")
            return str(previous["job"])

    @staticmethod
    def meta(db: sqlite3.Connection) -> sqlite3.Row:
        return cast(sqlite3.Row, db.execute("SELECT * FROM meta WHERE id=1").fetchone())

    @staticmethod
    def outstanding_stop(db: sqlite3.Connection) -> sqlite3.Row | None:
        return cast(
            sqlite3.Row | None,
            db.execute("""
            SELECT id FROM jobs WHERE method='runtime.stop' AND state IN ('PENDING','RUNNING')
            """).fetchone(),
        )

    @staticmethod
    def reserved(db: sqlite3.Connection) -> bool:
        return (
            db.execute("""
            SELECT 1 FROM jobs WHERE method='mode.set' AND state IN ('PENDING','RUNNING')
            AND expires IS NOT NULL AND json_extract(params,'$.target.mode')='DIRECT'
            """).fetchone()
            is not None
        )

    def check_launch(self, db: sqlite3.Connection, *, job: str | None = None) -> int:
        now = time.time()
        self.prune(db, now)
        stop = self.outstanding_stop(db)
        if stop:
            raise APIError("STOP_PENDING", operation_id=stop["id"])
        if self.reserved(db):
            raise APIError("NATIVE_BUSY")
        meta = self.meta(db)
        if meta["recovery"]:
            raise APIError("RECOVERY_REQUIRED")
        self.require_stop_reserve(db, now)
        if job is not None:
            fence = db.execute("SELECT fence FROM jobs WHERE id=?", (job,)).fetchone()
            if fence is None or fence["fence"] != meta["fence"]:
                raise APIError("SUPERSEDED")
        return int(meta["fence"])

    @staticmethod
    def count(db: sqlite3.Connection, stop: bool) -> int:
        return int(db.execute("SELECT count(*) FROM requests WHERE stop=?", (stop,)).fetchone()[0])

    def require_stop_reserve(self, db: sqlite3.Connection, now: float) -> None:
        excess = self.count(db, True) - self.stops
        if excess < 0:
            return
        released = db.execute(
            """
            SELECT finished FROM requests JOIN jobs ON requests.job=jobs.id
            WHERE stop=1 AND finished IS NOT NULL ORDER BY finished LIMIT 1 OFFSET ?
            """,
            (excess,),
        ).fetchone()
        if released is None:
            raise APIError("STOP_RESERVE_EXHAUSTED")
        # The cutoff is exclusive. Use the first whole millisecond after it.
        retry_at_ms = math.floor((released["finished"] + DAY + KEY_SKEW) * 1000) + 1
        raise APIError(
            "STOP_RESERVE_EXHAUSTED",
            retry_after_ms=retry_at_ms - math.floor(now * 1000),
            retry_at=timestamp(retry_at_ms / 1000),
        )

    @staticmethod
    def prune(db: sqlite3.Connection, now: float) -> None:
        cutoff = now - DAY - KEY_SKEW
        db.execute(
            "DELETE FROM requests WHERE job IN (SELECT id FROM jobs WHERE finished<?)", (cutoff,)
        )
        db.execute("DELETE FROM jobs WHERE finished<?", (cutoff,))
        db.execute("DELETE FROM plans WHERE expires<?", (now - DAY,))

    def admit(self, uid: int, method: str, params: Object, revision: str) -> str:
        now = time.time()
        key = params["idempotency_key"]
        semantic = {
            k: v for k, v in params.items() if k not in {"idempotency_key", "session_context"}
        }
        with self.transaction() as db:
            self.prune(db, now)
            meta = self.meta(db)
            digest = hmac.digest(meta["digest_key"], canonical([method, semantic]), "sha256")
            previous = db.execute(
                "SELECT digest,job FROM requests WHERE uid=? AND key=?", (uid, key)
            ).fetchone()
            if previous:
                if not hmac.compare_digest(previous["digest"], digest):
                    raise APIError("IDEMPOTENCY_MISMATCH")
                return str(previous["job"])
            key_time = (uuid.UUID(key).int >> 80) / 1000
            if key_time < now - DAY or key_time > now + KEY_SKEW:
                raise APIError("IDEMPOTENCY_WINDOW_EXPIRED")
            stop = method == "runtime.stop"
            if stop:
                if active := self.outstanding_stop(db):
                    raise APIError("STOP_PENDING", operation_id=active["id"])
                self.require_stop_reserve(db, now)
            elif method in LAUNCH:
                self.check_launch(db)
                if db.execute("""
                    SELECT 1 FROM jobs WHERE method='mode.set' AND state IN ('PENDING','RUNNING')
                    AND json_extract(params,'$.target.mode')='GATEWAY'
                    """).fetchone():
                    raise APIError("NATIVE_BUSY")
            if not stop and self.count(db, False) >= self.ordinary:
                raise APIError("NATIVE_BUSY")
            if "expected_revision" in params and params["expected_revision"] != revision:
                raise APIError("REVISION_CONFLICT", current_revision=revision)
            if method == "subscriptions.refresh":
                for entry in db.execute("""
                    SELECT id,params FROM jobs WHERE method='subscriptions.refresh'
                    AND state IN ('PENDING','RUNNING')
                    """):
                    if json_value(entry["params"]) == semantic:
                        db.execute(
                            "INSERT INTO requests VALUES(?,?,?,?,0)",
                            (uid, key, digest, entry["id"]),
                        )
                        return str(entry["id"])
            if (
                not stop
                and db.execute("""
                SELECT count(*) FROM jobs WHERE method!='runtime.stop' AND state='PENDING'
                """).fetchone()[0]
                >= 8
            ):
                raise APIError("NATIVE_BUSY")
            expires = None
            if method in {"mode.set", "network.apply"}:
                plan = db.execute("SELECT * FROM plans WHERE id=?", (params["plan_id"],)).fetchone()
                if (
                    plan is None
                    or plan["uid"] != uid
                    or plan["context"] != params["session_context"]
                    or plan["revision"] != revision
                ):
                    raise APIError("CONFIRMATION_REQUIRED")
                target = json_value(plan["target"])
                if (
                    method == "mode.set"
                    and target.get("mode") != params["confirm"]
                    or (
                        method == "network.apply"
                        and ("change" not in target or params["confirm"] is not True)
                    )
                ):
                    raise APIError("CONFIRMATION_REQUIRED")
                expires = plan["expires"]
                if expires <= now:
                    raise APIError("PLAN_EXPIRED")
                semantic["target"] = target
                db.execute("DELETE FROM plans WHERE id=?", (plan["id"],))
            if method in {"mode.prepare", "network.prepare"}:
                semantic["session_context"] = params["session_context"]
                semantic["uid"] = uid
            job = uuid.uuid4().hex
            if method in {"subscriptions.create", "subscriptions.update"}:
                protected = {
                    k: semantic.pop(k)
                    for k in ("url", "credential", "user_agent", "device_model")
                    if k in semantic
                }
                if protected:
                    slot = db.execute("""
                        SELECT 1 FROM jobs WHERE state IN ('PENDING','RUNNING')
                        AND json_extract(params,'$.sealed')=1
                        """).fetchone()
                    if slot:
                        raise APIError("NATIVE_BUSY")
                    atomic(self.secret_input, canonical({"job": job, "data": protected}))
                    semantic["sealed"] = True
            barrier = stop or (method == "mode.set" and params["confirm"] == "DIRECT")
            fence = meta["fence"] + int(barrier)
            if barrier:
                db.execute("UPDATE meta SET fence=? WHERE id=1", (fence,))
                db.execute(
                    """
                    UPDATE jobs SET state='SUPERSEDED',finished=?,error=?
                    WHERE state='PENDING' AND method IN ('runtime.start','runtime.restart')
                    """,
                    (now, canonical({"code": "SUPERSEDED"})),
                )
            db.execute(
                """
                INSERT INTO jobs(id,method,params,state,submitted,recovery,fence,expires)
                VALUES(?,?,?,'PENDING',?,'NONE',?,?)
                """,
                (job, method, canonical(semantic), now, fence, expires),
            )
            db.execute("INSERT INTO requests VALUES(?,?,?,?,?)", (uid, key, digest, job, stop))
            return job

    def operation(self, job: str) -> Object:
        with self.transaction(write=False) as db:
            entry = db.execute("SELECT * FROM jobs WHERE id=?", (job,)).fetchone()
        if entry is None:
            raise APIError("NOT_FOUND")
        response: Object = {
            "operation_id": job,
            "operation": entry["method"],
            "state": entry["state"],
            "submitted_at": timestamp(entry["submitted"]),
            "started_at": timestamp(entry["started"]) if entry["started"] is not None else None,
            "finished_at": timestamp(entry["finished"]) if entry["finished"] is not None else None,
            "completed_revision": entry["revision"],
            "recovery": entry["recovery"],
            "poll_after_ms": None if entry["state"] in TERMINAL else 250,
        }
        for field in ("result", "error"):
            if entry[field] is not None:
                response[field] = json_value(entry[field])
        if (
            entry["method"] in {"connection.switch", "servers.probe"}
            and entry["state"] == "RUNNING"
        ):
            response["phase"] = entry["phase"]
        return response

    def work(self, *, interrupted: bool = False) -> sqlite3.Row | None:
        with self.transaction() as db:
            state = "RUNNING" if interrupted else "PENDING"
            entry: sqlite3.Row | None = db.execute(
                """
                SELECT * FROM jobs WHERE state=? ORDER BY
                CASE method WHEN 'runtime.stop' THEN 0 ELSE 1 END, seq LIMIT 1
                """,
                (state,),
            ).fetchone()
            if entry is not None and not interrupted:
                db.execute(
                    "UPDATE jobs SET state='RUNNING',started=? WHERE id=?",
                    (time.time(), entry["id"]),
                )
            return entry

    def finish(
        self,
        db: sqlite3.Connection,
        job: str,
        revision: str | None,
        *,
        result: Object | None = None,
        error: Object | None = None,
        state: str | None = None,
        recovery: str = "NONE",
    ) -> None:
        db.execute(
            """
            UPDATE jobs SET state=?,finished=?,revision=?,result=?,error=?,recovery=? WHERE id=?
            """,
            (
                state or ("FAILED" if error else "SUCCEEDED"),
                time.time(),
                revision,
                canonical(result) if result is not None else None,
                canonical(error) if error is not None else None,
                recovery,
                job,
            ),
        )

    def plan(self, uid: int, context: str, revision: str, target: Object) -> tuple[str, str]:
        identifier, expires = uuid.uuid4().hex, time.time() + 300
        with self.transaction() as db:
            db.execute("DELETE FROM plans WHERE expires<?", (time.time(),))
            db.execute(
                "INSERT INTO plans VALUES(?,?,?,?,?,?)",
                (identifier, uid, context, revision, canonical(target), expires),
            )
        return identifier, timestamp(expires)

    def release_secret(self, job: str) -> None:
        with self.transaction():
            if (
                self.secret_input.exists()
                and json_value(self.secret_input.read_bytes())["job"] == job
            ):
                self.secret_input.unlink()

    def reap_secret(self) -> None:
        with self.transaction() as db:
            if not self.secret_input.is_file():
                return
            owner = json_value(self.secret_input.read_bytes())["job"]
            if (
                db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND state IN ('PENDING','RUNNING')",
                    (owner,),
                ).fetchone()
                is None
            ):
                self.secret_input.unlink()


def generation(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None
