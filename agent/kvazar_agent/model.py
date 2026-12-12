import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

type Object = dict[str, Any]

MAX_BODY = 2 * 1024**2
MAX_STATE = 24 * 1024**2
MAX_SUBSCRIPTIONS = 8
CACHE_LIMIT = 72 * 3600


class GatewayError(Exception):
    """A redacted native management diagnostic."""


def canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False
    ).encode("utf-8")


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def obj(value: object) -> Object:
    if not isinstance(value, dict):
        raise GatewayError("Expected an object")
    return value


def arr(value: object) -> list[Any]:
    if not isinstance(value, list):
        raise GatewayError("Expected an array")
    return value


def string(value: object) -> str:
    if not isinstance(value, str):
        raise GatewayError("Expected text")
    return value


def label(value: object, default: str) -> str:
    if not isinstance(value, str) or len(value) > 256:
        return default
    text = unicodedata.normalize("NFC", value.strip(" "))
    if (
        not 0 < len(text) <= 64
        or any(
            not (unicodedata.category(char)[0] in "LMNS" or char in " ._()-+&'!,[]:·•–—\u200d")
            for char in text
        )
        or re.search(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}|[a-z0-9_=+-]{24,}", text, re.I)
    ):
        return default
    return text


def strict_json(value: str) -> Any:
    def pairs(fields: list[tuple[str, Any]]) -> Object:
        result: Object = {}
        for key, item in fields:
            if key in result:
                raise GatewayError("Duplicate JSON member")
            result[key] = item
        return result

    def constant(_: str) -> Any:
        raise GatewayError("Invalid JSON number")

    def decimal(source: str) -> float:
        value = float(source)
        if not math.isfinite(value):
            raise GatewayError("Invalid JSON number")
        return value

    try:
        return json.loads(
            value, object_pairs_hook=pairs, parse_constant=constant, parse_float=decimal
        )
    except (ValueError, RecursionError):
        raise GatewayError("Invalid JSON") from None


def empty_state() -> Object:
    return {
        "schema": 1,
        "subscriptions": {},
        "server_settings": {},
        "registry": {},
        "connection": {
            "mode": "DISABLED",
            "sources": [],
            "profile": None,
            "endpoint": None,
            "pool": "ALL",
            "whitelist": [],
            "blacklist": [],
            "strategy": "leastPing",
        },
        "overrides": [],
        "running": False,
        "cursor": "",
    }


def load_state(path: Path) -> Object:
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_STATE + 1)
    except FileNotFoundError:
        return empty_state()
    if len(data) > MAX_STATE:
        raise GatewayError("Native state exceeds the size limit")
    result = obj(strict_json(data.decode("utf-8")))
    if set(result) != set(empty_state()) or result["schema"] != 1:
        raise GatewayError("Unsupported native state schema")
    return result


def sync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic(path: Path, data: bytes, mode: int = 0o600, gid: int | None = None) -> None:
    fd, name = tempfile.mkstemp(prefix=".kvazar-", dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            if gid is not None:
                os.fchown(stream.fileno(), -1, gid)
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        sync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def save_state(path: Path, state: Object) -> None:
    data = canonical(state)
    if len(data) > MAX_STATE:
        raise GatewayError("Native state exceeds the size limit")
    atomic(path, data)
