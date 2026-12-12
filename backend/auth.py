import contextlib
import hashlib
import re
import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

from .protocol import APIError, Object

COOKIE = "__Host-kvazar_session"
HTTP_COOKIE = "kvazar_http_session"
SESSION_TTL = 43200
IDLE = 1800
TOKEN_TTL = 900
HASHER = PasswordHasher(time_cost=3, memory_cost=65536, parallelism=1)
VERIFIERS = threading.BoundedSemaphore(2)
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{43}")


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("ascii")).digest()


def iso(value: float) -> str:
    return datetime.fromtimestamp(value, UTC).isoformat()


def username(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.-]{3,64}", value):
        raise APIError("INVALID_REQUEST", details={"field": "username", "reason": "FORMAT"})
    return value


def password(value: object, field: str, *, creating: bool = True) -> str:
    if not isinstance(value, str):
        raise APIError("INVALID_REQUEST", details={"field": field, "reason": "TYPE"})
    try:
        if not (12 if creating else 1) <= len(value) <= 128 or len(value.encode("utf-8")) > 512:
            raise ValueError
    except (UnicodeError, ValueError):
        raise APIError("INVALID_REQUEST", details={"field": field, "reason": "RANGE"}) from None
    return value


def token(value: object) -> str:
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise APIError("AUTH_TOKEN_INVALID")
    return value


@contextlib.contextmanager
def verification_slot() -> Iterator[None]:
    if not VERIFIERS.acquire(blocking=False):
        raise APIError("RATE_LIMITED", retry_after_ms=1000)
    try:
        yield
    finally:
        VERIFIERS.release()


class Auth:
    def __init__(self, path: Path, *, secure: bool = True) -> None:
        self.path = path
        self.secure = secure
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS admin (
                    id INTEGER PRIMARY KEY CHECK(id=1), username TEXT NOT NULL, hash TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS credential (
                    kind TEXT PRIMARY KEY, digest BLOB NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    digest BLOB PRIMARY KEY, context TEXT NOT NULL, csrf TEXT NOT NULL,
                    idle REAL NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (client TEXT NOT NULL, "at" REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS audit (
                    seq INTEGER PRIMARY KEY, "at" REAL NOT NULL, action TEXT NOT NULL,
                    actor TEXT, request_id TEXT, outcome TEXT NOT NULL
                );
                """)

    def session_digest(self, value: str) -> bytes:
        # Existing HTTPS rows retain their digest. An HTTP token has no HTTPS preimage
        # in the valid cookie syntax, including when rolling back to a HTTPS-only build.
        return digest(value if self.secure else "\x00http:" + value)

    @contextlib.contextmanager
    def db(self, *, write: bool = True) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=6)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def audit(
        db: sqlite3.Connection,
        action: str,
        outcome: str,
        actor: str | None = None,
        request_id: str | None = None,
    ) -> None:
        db.execute(
            'INSERT INTO audit("at",action,actor,request_id,outcome) VALUES(?,?,?,?,?)',
            (time.time(), action, actor, request_id, outcome),
        )
        db.execute("DELETE FROM audit WHERE seq <= (SELECT max(seq)-2048 FROM audit)")

    def setup(self) -> str:
        with self.db(write=False) as db:
            if db.execute("SELECT 1 FROM credential WHERE kind='recovery'").fetchone():
                return "RECOVERY_PENDING"
            return "READY" if db.execute("SELECT 1 FROM admin").fetchone() else "UNINITIALIZED"

    def issue(self, kind: str) -> str:
        value = secrets.token_urlsafe(32)
        with self.db() as db:
            exists = db.execute("SELECT 1 FROM admin").fetchone() is not None
            if kind == "bootstrap" and exists:
                raise APIError("AUTH_ALREADY_INITIALIZED")
            if kind == "recovery" and not exists:
                raise APIError("AUTH_TOKEN_INVALID")
            db.execute(
                "INSERT OR REPLACE INTO credential VALUES(?,?,?)",
                (kind, digest(value), time.time() + TOKEN_TTL),
            )
            if kind == "recovery":
                db.execute("DELETE FROM sessions")
            self.audit(db, kind + ".issue", "SUCCEEDED")
        return value

    def cancel_recovery(self) -> None:
        with self.db() as db:
            db.execute("DELETE FROM credential WHERE kind='recovery'")
            self.audit(db, "recovery.cancel", "SUCCEEDED")

    def attempt(self, client: str) -> None:
        now = time.time()
        with self.db() as db:
            db.execute('DELETE FROM attempts WHERE "at"<=?', (now - TOKEN_TTL,))
            times = db.execute(
                'SELECT "at" FROM attempts WHERE client=? ORDER BY "at"', (client,)
            ).fetchall()
            shared = db.execute('SELECT count(*),min("at") FROM attempts').fetchone()
            if len(times) >= 5 or shared[0] >= 100:
                oldest = times[0][0] if len(times) >= 5 else shared[1]
                raise APIError(
                    "RATE_LIMITED", retry_after_ms=max(1000, int((oldest + TOKEN_TTL - now) * 1000))
                )
            db.execute("INSERT INTO attempts VALUES(?,?)", (client, now))

    def redeem(self, kind: str, value: str, secret: str, user: str | None = None) -> None:
        def claim(db: sqlite3.Connection) -> None:
            if kind == "bootstrap" and db.execute("SELECT 1 FROM admin").fetchone():
                raise APIError("AUTH_ALREADY_INITIALIZED")
            row = db.execute(
                "SELECT digest,expires FROM credential WHERE kind=?", (kind,)
            ).fetchone()
            if (
                row is None
                or row["expires"] <= time.time()
                or not secrets.compare_digest(row["digest"], digest(value))
            ):
                raise APIError("AUTH_TOKEN_INVALID")

        with self.db(write=False) as db:
            claim(db)
        with verification_slot():
            hashed = HASHER.hash(secret)
        with self.db() as db:
            claim(db)
            if kind == "bootstrap":
                db.execute("INSERT INTO admin VALUES(1,?,?)", (user, hashed))
            else:
                db.execute("UPDATE admin SET hash=?", (hashed,))
                db.execute("DELETE FROM sessions")
            db.execute("DELETE FROM credential WHERE kind=?", (kind,))
            self.audit(db, kind + ".redeem", "SUCCEEDED", user)

    @staticmethod
    def verify(hashed: str, secret: str) -> bool:
        try:
            with verification_slot():
                return HASHER.verify(hashed, secret)
        except VerificationError:
            return False

    def login(self, user: str, secret: str, previous: str | None) -> tuple[str, Object]:
        with self.db(write=False) as db:
            admin = db.execute("SELECT * FROM admin").fetchone()
            suspended = db.execute("SELECT 1 FROM credential WHERE kind='recovery'").fetchone()
        if suspended or admin is None:
            raise APIError("INVALID_CREDENTIALS")
        if not self.verify(admin["hash"], secret) or admin["username"].lower() != user.lower():
            raise APIError("INVALID_CREDENTIALS")
        value = secrets.token_urlsafe(32)
        now = time.time()
        with self.db() as db:
            latest = db.execute("SELECT hash FROM admin").fetchone()
            if (
                latest["hash"] != admin["hash"]
                or db.execute("SELECT 1 FROM credential WHERE kind='recovery'").fetchone()
            ):
                raise APIError("INVALID_CREDENTIALS")
            db.execute("DELETE FROM sessions WHERE expires<=? OR idle<=?", (now, now))
            if previous and TOKEN_RE.fullmatch(previous):
                db.execute("DELETE FROM sessions WHERE digest=?", (self.session_digest(previous),))
            if db.execute("SELECT count(*) FROM sessions").fetchone()[0] >= 32:
                raise APIError("RATE_LIMITED", retry_after_ms=1000)
            db.execute(
                "INSERT INTO sessions VALUES(?,?,?,?,?)",
                (
                    self.session_digest(value),
                    secrets.token_hex(24),
                    secrets.token_urlsafe(32),
                    now + IDLE,
                    now + SESSION_TTL,
                ),
            )
            self.audit(db, "auth.login", "SUCCEEDED", admin["username"])
            return value, self.session_view(self.session(db, value))

    def session(self, db: sqlite3.Connection, value: str | None, *, touch: bool = False) -> Object:
        if value is None or not TOKEN_RE.fullmatch(value):
            raise APIError("AUTH_REQUIRED")
        now = time.time()
        row = db.execute(
            """
            SELECT s.*,a.username FROM sessions s CROSS JOIN admin a
            WHERE s.digest=? AND s.idle>? AND s.expires>?
            """,
            (self.session_digest(value), now, now),
        ).fetchone()
        if row is None:
            raise APIError("AUTH_REQUIRED")
        result = dict(row)
        if touch:
            result["idle"] = min(result["expires"], now + IDLE)
            db.execute(
                "UPDATE sessions SET idle=? WHERE digest=?", (result["idle"], result["digest"])
            )
        return result

    @staticmethod
    def session_view(session: Object) -> Object:
        return {
            "username": session["username"],
            "role": "ADMIN",
            "csrf_token": session["csrf"],
            "idle_expires_at": iso(session["idle"]),
            "expires_at": iso(session["expires"]),
        }

    @staticmethod
    def csrf(session: Object, value: str | None) -> None:
        if (
            value is None
            or not TOKEN_RE.fullmatch(value)
            or not secrets.compare_digest(session["csrf"], value)
        ):
            raise APIError("CSRF_INVALID")

    def logout(self, value: str | None, csrf: str | None) -> None:
        with self.db() as db:
            current = self.session(db, value)
            self.csrf(current, csrf)
            db.execute("DELETE FROM sessions WHERE digest=?", (current["digest"],))
            self.audit(db, "auth.logout", "SUCCEEDED", current["username"])

    def change_password(
        self, value: str | None, csrf: str | None, current: str, replacement: str
    ) -> None:
        with self.db(write=False) as db:
            session = self.session(db, value)
            self.csrf(session, csrf)
            account = db.execute("SELECT hash FROM admin").fetchone()
        if not self.verify(account["hash"], current):
            raise APIError("INVALID_CREDENTIALS")
        with verification_slot():
            hashed = HASHER.hash(replacement)
        with self.db() as db:
            latest = self.session(db, value)
            self.csrf(latest, csrf)
            changed = db.execute("UPDATE admin SET hash=? WHERE hash=?", (hashed, account["hash"]))
            if changed.rowcount != 1:
                raise APIError("AUTH_REQUIRED")
            db.execute("DELETE FROM sessions")
            self.audit(db, "auth.password", "SUCCEEDED", session["username"])
