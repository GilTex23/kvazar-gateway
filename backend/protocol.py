import json
import math
import socket
import time
from pathlib import Path
from typing import Any

type Object = dict[str, Any]

LIMIT = 65536
REPLY_LIMIT = 131072
UNIX_SOCKET = Path("/run/kvazar-gateway/api/control.sock")


class APIError(Exception):
    def __init__(
        self, code: str, *, retry_after_ms: int | None = None, details: Object | None = None
    ) -> None:
        super().__init__(code)
        self.code = code
        self.retry_after_ms = retry_after_ms
        self.details = details


def decode(raw: bytes) -> Any:
    def unique(items: list[tuple[str, Any]]) -> Object:
        result: Object = {}
        for name, value in items:
            if name in result:
                raise ValueError
            result[name] = value
        return result

    def invalid(_: str) -> Any:
        raise ValueError

    def decimal(source: str) -> float:
        value = float(source)
        if not math.isfinite(value):
            raise ValueError
        return value

    return json.loads(
        raw.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid, parse_float=decimal
    )


def native_call(path: Path, request_id: str, method: str, params: Object, mutation: bool) -> Any:
    request = json.dumps(
        {
            "version": 1,
            "request_id": request_id,
            "operation": method,
            "params": params,
        },
        ensure_ascii=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    if len(request) > LIMIT:
        raise APIError("BODY_TOO_LARGE")
    connected = False
    try:
        deadline = time.monotonic() + 5
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(5)
            conn.connect(str(path))
            connected = True
            conn.sendall(request + b"\n")
            conn.shutdown(socket.SHUT_WR)
            data = bytearray()
            while len(data) <= REPLY_LIMIT + 1:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                conn.settimeout(remaining)
                chunk = conn.recv(min(8192, REPLY_LIMIT + 2 - len(data)))
                if not chunk:
                    break
                data.extend(chunk)
            raw = bytes(data)
        if not raw.endswith(b"\n") or len(raw) > REPLY_LIMIT + 1 or raw.count(b"\n") != 1:
            raise ValueError
        result = decode(raw)
        if result.get("version") != 1 or result.get("request_id") != request_id:
            raise ValueError
        if set(result) == {"version", "request_id", "error"}:
            error = result["error"]
            raise APIError(
                error["code"],
                retry_after_ms=error.get("retry_after_ms"),
                details=error.get("details"),
            )
        if set(result) != {"version", "request_id", "result"}:
            raise ValueError
        return result["result"]
    except (OSError, ValueError, UnicodeError, RecursionError, AttributeError, KeyError, TypeError):
        raise APIError(
            "OUTCOME_UNKNOWN" if connected and mutation else "NATIVE_UNAVAILABLE"
        ) from None
