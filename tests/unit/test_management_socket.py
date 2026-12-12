import os
import socket
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from agent.kvazar_agent.management import Controller
from agent.kvazar_agent.management_socket import connection
from agent.kvazar_agent.model import Object, canonical, strict_json
from backend.protocol import APIError, native_call


def frame(payload: bytes, endpoint: socket.socket) -> Any:
    endpoint.settimeout(2)
    endpoint.sendall(payload)
    endpoint.shutdown(socket.SHUT_WR)
    with endpoint.makefile("rb") as stream:
        return strict_json(stream.read().decode())


def test_dispatch_requires_single_complete_utf8_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    request = (
        canonical({"version": 1, "request_id": "fixture", "operation": "status.get", "params": {}})
        + b"\n"
    )
    events: list[str] = []

    class Fixture(Controller):
        def __init__(self) -> None:
            pass

        def submit(self, uid: int, method: str, value: object) -> Object:
            events.append(method)
            return {"fixture": True}

    monkeypatch.setattr("agent.kvazar_agent.management_socket.authorized", lambda *_: True)
    for data, error in (
        (request, None),
        (request * 2, "INVALID_REQUEST"),
        (request[:-1], "INVALID_REQUEST"),
        (request + b"x", "INVALID_REQUEST"),
        (b'{"version":1,"version":1}\n', "INVALID_REQUEST"),
        (b'{"x":"\xff"}\n', "INVALID_REQUEST"),
    ):
        client, server = socket.socketpair()
        server_thread = threading.Thread(target=connection, args=(server, Fixture(), 1001))
        server_thread.start()
        with client:
            result = frame(data, client)
        server_thread.join(2)
        assert not server_thread.is_alive()
        if error is None:
            assert result["result"]["fixture"]
        else:
            assert result["error"]["code"] == error
    assert events == ["status.get"]


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() != 0, reason="Linux test with disposable child UID"
)
def test_socket_peer_requires_exact_nonroot_uid() -> None:
    calls: list[int] = []

    class Fixture(Controller):
        def __init__(self) -> None:
            pass

        def submit(self, uid: int, method: str, value: object) -> Object:
            calls.append(uid)
            return {"fixture": True}

    # Bind an abstract socket to avoid changing permissions on any host directory.
    address = "\x00kvazar-fixture-" + str(os.getpid())
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(address)
        listener.listen(3)
        listener.settimeout(3)
        for actual, expected in ((12345, 12345), (12346, 12345), (0, 0)):
            pid = os.fork()
            if pid == 0:
                try:
                    if actual:
                        os.setgroups([])
                        os.setgid(12345)
                        os.setuid(actual)
                    accepted = actual == expected and actual != 0
                    try:
                        result = native_call(Path(address), "fixture", "status.get", {}, False)
                    except APIError as error:
                        os._exit(0 if not accepted and error.code == "NATIVE_UNAVAILABLE" else 1)
                    os._exit(0 if accepted and result == {"fixture": True} else 1)
                except (OSError, ValueError):
                    os._exit(1)
            conn, _ = listener.accept()
            connection(conn, Fixture(), expected)
            assert os.waitpid(pid, 0)[1] == 0
    assert calls == [12345]
