from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_management_acceptance import MODE, Scenario
from test_management_acceptance import scenario as scenario_fixture  # noqa: F401

from agent.kvazar_agent import management
from agent.kvazar_agent.management_cli import uuid7
from agent.kvazar_agent.management_journal import APIError as NativeError
from backend.app import create_app
from backend.auth import COOKIE, HTTP_COOKIE, Auth
from backend.protocol import APIError, Object

ORIGIN = "https://panel.example.invalid"
BASE = "/api/v1"
PASS = "Synthetic admin password"
REPLACEMENT = "Synthetic replacement password"


def test_http_sessions_and_https_sessions_are_not_interchangeable(tmp_path: Path) -> None:
    db = tmp_path / "web.sqlite3"
    clear = "http://192.0.2.2:8080"
    app = create_app(ORIGIN, db, trusted_proxy=None, lan_cidr="192.0.2.0/24", http_origin=clear)
    http = TestClient(app, base_url=clear, client=("192.0.2.5", 12345))
    https = TestClient(app, base_url=ORIGIN, client=("192.0.2.5", 12345))
    data = {"username": "synthetic", "password": PASS}
    assert (
        http.post(
            BASE + "/auth/bootstrap",
            json={**data, "token": Auth(db).issue("bootstrap")},
            headers={"Origin": clear},
        ).status_code
        == 201
    )
    result = http.post(BASE + "/auth/login", headers={"Origin": clear}, json=data)
    assert result.status_code == 200 and result.headers["Set-Cookie"].startswith(HTTP_COOKIE + "=")
    assert (
        "Secure" not in result.headers["Set-Cookie"]
        and "Domain=" not in result.headers["Set-Cookie"]
    )
    assert (
        "HttpOnly" in result.headers["Set-Cookie"]
        and "SameSite=strict" in result.headers["Set-Cookie"]
    )
    raw_http = http.cookies[HTTP_COOKIE]
    assert (
        https.get(BASE + "/auth/session", headers={"Cookie": f"{COOKIE}={raw_http}"}).status_code
        == 401
    )
    with Auth(db).db(write=False) as connection, pytest.raises(APIError):
        Auth(db).session(connection, raw_http)
    result = https.post(BASE + "/auth/login", headers={"Origin": ORIGIN}, json=data)
    assert result.status_code == 200 and "Secure" in result.headers["Set-Cookie"]
    assert (
        http.get(
            BASE + "/auth/session", headers={"Cookie": f"{HTTP_COOKIE}={https.cookies[COOKIE]}"}
        ).status_code
        == 401
    )
    assert http.get(BASE + "/settings/https/ca").status_code == 404
    assert http.post(BASE + "/auth/logout", headers={"Origin": ORIGIN}, json={}).status_code == 403
    assert http.post(BASE + "/auth/logout", headers={"Origin": clear}, json={}).status_code == 403


def backend(tmp_path: Path, fake: Callable[..., Any]) -> tuple[Auth, Callable[[str], TestClient]]:
    db = tmp_path / "web.sqlite3"
    auth = Auth(db)
    app = create_app(ORIGIN, db, trusted_proxy="192.0.2.2", lan_cidr="192.0.2.0/24", transport=fake)

    def client(address: str) -> TestClient:
        return TestClient(
            app,
            base_url=ORIGIN,
            client=("192.0.2.2", 17321),
            headers={"Origin": ORIGIN, "X-Forwarded-Proto": "https", "X-Kvazar-Client": address},
        )

    bootstrap = auth.issue("bootstrap")
    created = client("192.0.2.5").post(
        BASE + "/auth/bootstrap",
        json={
            "token": bootstrap,
            "username": "Synthetic",
            "password": PASS,
        },
    )
    assert created.status_code == 201
    return auth, client


def login(client: TestClient, password: str = PASS) -> str:
    response = client.post(
        BASE + "/auth/login", json={"username": "synthetic", "password": password}
    )
    assert response.status_code == 200
    cookie = response.headers["Set-Cookie"]
    assert all(
        flag in cookie
        for flag in ("Secure", "HttpOnly", "SameSite=strict", "Path=/", "Max-Age=43200")
    )
    csrf: str = response.json()["csrf_token"]
    return csrf


def test_non_management_source_is_denied_before_authentication(tmp_path: Path) -> None:
    auth, client_for = backend(tmp_path, lambda *_: pytest.fail("Native dispatch is forbidden"))
    outside = client_for("203.0.113.3")
    for path in ("auth/setup", "auth/session", "status"):
        response = outside.get(BASE + "/" + path)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "AUTH_FORBIDDEN"
    assert (
        outside.post(
            BASE + "/auth/login", json={"username": "Synthetic", "password": PASS}
        ).status_code
        == 403
    )
    with auth.db(write=False) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1


def test_public_ca_uses_only_the_fixed_internal_redirect_after_authentication(
    tmp_path: Path,
) -> None:
    _, client_for = backend(tmp_path, lambda *_: pytest.fail("Native dispatch is forbidden"))
    path = BASE + "/settings/https/ca"
    client = client_for("192.0.2.5")
    assert client_for("203.0.113.3").get(path).status_code == 403
    unauthenticated = client.get(path)
    assert unauthenticated.status_code == 401
    assert "X-Accel-Redirect" not in unauthenticated.headers
    login(client)
    assert client.get(path, headers={"Host": "other.example.invalid"}).status_code == 403
    response = client.get(path, params={"file": "key.pem"})
    assert response.status_code == 200 and not response.content
    assert response.headers["X-Accel-Redirect"] == "/_kvazar_public_ca"
    assert response.headers["Cache-Control"] == "no-store"
    assert client.get("/_kvazar_public_ca").status_code == 404


@pytest.mark.parametrize("port", [443, 8443])
def test_ip_origin_has_its_own_session_and_exact_csrf_origin(tmp_path: Path, port: int) -> None:
    suffix = "" if port == 443 else f":{port}"
    name = f"https://panel.example.invalid{suffix}"
    ip = f"https://192.0.2.2{suffix}"
    db = tmp_path / "web.sqlite3"
    auth = Auth(db)
    app = create_app(name, db, trusted_proxy=None, lan_cidr="192.0.2.0/24", ip_origin=ip)
    client = TestClient(app, base_url=name, client=("192.0.2.5", 12345))
    credentials = {"username": "synthetic", "password": PASS}
    assert (
        client.post(
            BASE + "/auth/bootstrap",
            headers={"Origin": name},
            json={**credentials, "token": auth.issue("bootstrap")},
        ).status_code
        == 201
    )
    assert (
        client.post(BASE + "/auth/login", headers={"Origin": name}, json=credentials).status_code
        == 200
    )
    assert client.get(ip + BASE + "/auth/session").status_code == 401
    assert (
        client.post(
            ip + BASE + "/auth/login", headers={"Origin": name}, json=credentials
        ).status_code
        == 403
    )
    login_response = client.post(
        ip + BASE + "/auth/login", headers={"Origin": ip}, json=credentials
    )
    assert login_response.status_code == 200
    assert "Secure" in login_response.headers["Set-Cookie"]
    assert (
        client.post(ip + BASE + "/auth/logout", headers={"Origin": ip}, json={}).status_code == 403
    )
    csrf = login_response.json()["csrf_token"]
    assert (
        client.post(
            ip + BASE + "/auth/logout", headers={"Origin": ip, "X-CSRF-Token": csrf}, json={}
        ).status_code
        == 204
    )
    assert client.get(BASE + "/auth/session").status_code == 200
    outside = TestClient(app, base_url=ip, client=("203.0.113.1", 12345))
    assert outside.get(BASE + "/auth/setup").status_code == 403
    assert (
        client.get(
            ip + BASE + "/auth/setup", headers={"Host": "stranger.example.invalid"}
        ).status_code
        == 403
    )


def test_stop_reserve_exhaustion_preserves_retry_time_in_http(
    tmp_path: Path,
    scenario_fixture: Scenario,  # noqa: F811
) -> None:
    scenario = scenario_fixture
    scenario.journal.stops = 1
    scenario.enqueue("runtime.stop")
    scenario.execute_next()
    native_error: Object = {}

    def native(path: Path, request_id: str, method: str, params: Object, mutation: bool) -> object:
        try:
            return scenario.submit(1001, method, params)
        except NativeError as error:
            native_error.update(error.error)
            raise APIError(
                error.error["code"],
                details=error.error.get("details"),
                retry_after_ms=error.error.get("retry_after_ms"),
            ) from None

    _, client_for = backend(tmp_path, native)
    client = client_for("192.0.2.6")
    response = client.post(
        BASE + "/runtime/start",
        json={"expected_revision": scenario.revision()},
        headers={"X-CSRF-Token": login(client), "Idempotency-Key": uuid7()},
    )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "STOP_RESERVE_EXHAUSTED"
    assert error["details"]["retry_at"] == native_error["details"]["retry_at"]
    assert error["retry_after_ms"] == native_error["retry_after_ms"] > 86_400_000
    assert response.headers["Retry-After"] == str((error["retry_after_ms"] + 999) // 1000)
    assert "Location" not in response.headers


def test_maintenance_api_saves_durable_interval_and_estimates_next_restart(
    tmp_path: Path,
    scenario_fixture: Scenario,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scenario = scenario_fixture
    monkeypatch.setattr(management, "proxy_restart_interval", lambda: 86_400)
    monkeypatch.setattr(scenario.host, "xray_uptime", lambda: 300.0)

    def native(path: Path, request_id: str, method: str, params: Object, mutation: bool) -> object:
        try:
            return scenario.submit(1001, method, params)
        except NativeError as error:
            raise APIError(error.error["code"], details=error.error.get("details")) from None

    _, client_for = backend(tmp_path, native)
    client = client_for("192.0.2.6")
    path = BASE + "/runtime/maintenance"
    assert client.get(path).status_code == 401
    csrf = login(client)
    initial = client.get(path).json()
    assert initial["restart_interval_seconds"] == 86_400
    assert initial["next_restart_at"] is None

    def save(interval: object, revision: str, key: str | None = None) -> Any:
        return client.put(
            path,
            json={"expected_revision": revision, "restart_interval_seconds": interval},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid7()},
        )

    for unsupported in (True, 299, 2_592_001):
        assert save(unsupported, initial["revision"]).status_code == 400
    key = uuid7()
    applied = save(3600, initial["revision"], key)
    assert applied.status_code == 202
    job = scenario.journal.work()
    assert job is not None and job["id"] == applied.json()["operation_id"]
    scenario.recover()
    receipt = scenario.journal.operation(job["id"])
    assert receipt["result"] == {"restart_interval_seconds": 3600}
    assert save(3600, initial["revision"], key).json() == applied.json()
    assert save(7200, initial["revision"]).status_code == 409
    assert Scenario(scenario.host).restart_interval() == 3600
    assert scenario.host.launches == []

    scenario.enqueue("runtime.start")
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    running = client.get(path).json()
    assert running["restart_interval_seconds"] == 3600
    assert running["next_restart_at"] is not None
    scenario.host.pause_intent.write_bytes(b"paused\n")
    paused = client.get(path).json()
    assert paused["next_restart_at"] is None
    assert save(0, paused["revision"]).status_code == 202
    assert scenario.execute_next()["result"] == {"restart_interval_seconds": 0}
    assert client.get(path).json()["restart_interval_seconds"] == 0
    assert scenario.host.launches == [scenario.host.candidate]


def test_08_session_revocation_preserves_only_already_admitted_work(
    tmp_path: Path,
    scenario_fixture: Scenario,  # noqa: F811
) -> None:
    scenario = scenario_fixture
    calls: list[str] = []

    def native(path: Path, request_id: str, method: str, params: Object, mutation: bool) -> object:
        calls.append(method)
        try:
            return scenario.submit(1001, method, params)
        except NativeError as error:
            raise APIError(error.error["code"], details=error.error.get("details")) from None

    auth, client_for = backend(tmp_path, native)
    original = client_for("192.0.2.6")
    first = login(original)

    def post(
        client: TestClient, path: str, csrf: str, payload: Object, key: str | None = None
    ) -> Any:
        return client.post(
            BASE + path,
            json=payload,
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid7()},
        )

    plan = post(
        original, "/network/mode-plans", first, {**MODE, "expected_revision": scenario.revision()}
    )
    assert plan.status_code == 202
    result = scenario.execute_next()["result"]
    confirmation = {
        "plan_id": result["plan_id"],
        "confirm": "GATEWAY",
        "expected_revision": scenario.revision(),
    }
    assert post(original, "/auth/logout", first, {}).status_code == 204
    before = len(calls)
    assert (
        post(original, "/network/mode", first, confirmation).json()["error"]["code"]
        == "AUTH_REQUIRED"
    )
    assert len(calls) == before
    second_client = client_for("192.0.2.7")
    second = login(second_client)
    assert (
        post(second_client, "/network/mode", second, confirmation).json()["error"]["code"]
        == "CONFIRMATION_REQUIRED"
    )
    third_client = client_for("192.0.2.8")
    third = login(third_client)
    assert (
        post(
            second_client,
            "/auth/password",
            second,
            {
                "current_password": PASS,
                "new_password": REPLACEMENT,
            },
        ).status_code
        == 204
    )
    assert post(third_client, "/runtime/stop", third, {}).json()["error"]["code"] == "AUTH_REQUIRED"
    fourth_client = client_for("192.0.2.9")
    fourth = login(fourth_client, REPLACEMENT)
    key = uuid7()
    accepted = post(fourth_client, "/runtime/stop", fourth, {}, key)
    assert accepted.status_code == 202
    assert accepted.headers["Location"] == BASE + "/operations/" + accepted.json()["operation_id"]
    recovery = auth.issue("recovery")
    assert (
        post(fourth_client, "/runtime/stop", fourth, {}, key).json()["error"]["code"]
        == "AUTH_REQUIRED"
    )
    assert scenario.execute_next()["state"] == "SUCCEEDED"
    assert (
        post(
            fourth_client, "/auth/recover", "", {"token": recovery, "new_password": PASS}
        ).status_code
        == 204
    )
    new = login(fourth_client)
    retry = post(fourth_client, "/runtime/stop", new, {}, key)
    assert retry.json() == accepted.json()


def test_origin_csrf_json_and_capability_gates(tmp_path: Path) -> None:
    calls: list[str] = []

    def fake(path: Path, request_id: str, method: str, params: Object, mutation: bool) -> Object:
        calls.append(method)
        return {"operation_id": "fixture"} if mutation else {}

    _, get_client = backend(tmp_path, fake)
    client = get_client("192.0.2.6")
    csrf = login(client)
    denied = client.post(
        BASE + "/runtime/stop", json={}, headers={"Origin": "null", "X-CSRF-Token": csrf}
    )
    assert denied.json()["error"]["code"] == "ORIGIN_DENIED"
    csrf_denied = client.post(BASE + "/runtime/stop", json={})
    assert csrf_denied.json()["error"]["code"] == "CSRF_INVALID"
    malformed = client.post(
        BASE + "/runtime/start",
        content=b'{"expected_revision":"a","expected_revision":"b"}',
        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf},
    )
    assert malformed.json()["error"]["code"] == "INVALID_REQUEST"
    assert client.get(BASE + "/events").json()["error"]["code"] == "CAPABILITY_UNAVAILABLE"
    assert not calls
    assert client.get(BASE + "/status").status_code == 200
    assert client.cookies.get(COOKIE)
