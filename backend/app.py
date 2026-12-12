import ipaddress
import os
import re
import sqlite3
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.staticfiles import StaticFiles

from .auth import COOKIE, HTTP_COOKIE, SESSION_TTL, Auth, password, token, username
from .protocol import LIMIT, UNIX_SOCKET, APIError, Object, decode, native_call

PREFIX = "/api/v1"
PANEL_ROUTES = (
    "/",
    "/setup",
    "/login",
    "/recover",
    "/welcome",
    "/onboarding",
    "/more",
    "/connection",
    "/subscriptions",
    "/subscriptions/{subscription_id}",
    "/catalog",
    "/routing",
    "/devices",
    "/network",
    "/diagnostics",
    "/monitoring",
    "/updates",
    "/settings",
    "/account",
    "/account/password",
    "/operations",
    "/operations/{operation_id}",
)
PANEL_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)
ERRORS = {
    400: ("INVALID_REQUEST", "VERSION_UNSUPPORTED"),
    401: ("AUTH_REQUIRED", "INVALID_CREDENTIALS", "AUTH_TOKEN_INVALID"),
    403: ("ORIGIN_DENIED", "CSRF_INVALID", "AUTH_FORBIDDEN"),
    404: ("NOT_FOUND",),
    409: (
        "REVISION_CONFLICT",
        "IDEMPOTENCY_MISMATCH",
        "HOST_MODE_CONFLICT",
        "RUNTIME_NOT_STOPPED",
        "CONFIRMATION_REQUIRED",
        "NATIVE_BUSY",
        "STOP_PENDING",
        "STOP_RESERVE_EXHAUSTED",
        "NETWORK_CONFLICT",
        "OWNERSHIP_CONFLICT",
        "RESOURCE_IN_USE",
        "GUARD_UNVERIFIED",
        "CAPABILITY_UNAVAILABLE",
        "AUTH_ALREADY_INITIALIZED",
    ),
    410: ("PLAN_EXPIRED", "IDEMPOTENCY_WINDOW_EXPIRED"),
    413: ("BODY_TOO_LARGE",),
    415: ("UNSUPPORTED_MEDIA_TYPE",),
    422: (
        "VALIDATION_FAILED",
        "SOURCE_DENIED",
        "ENTITLEMENT_UNAVAILABLE",
        "ENDPOINT_DENIED",
        "AMBIGUOUS_PROXY",
        "RESPONSE_TOO_LARGE",
    ),
    429: ("RATE_LIMITED",),
    500: ("INTERNAL_ERROR", "APPLY_FAILED", "RECOVERY_REQUIRED"),
    503: ("NATIVE_UNAVAILABLE",),
    504: ("OUTCOME_UNKNOWN",),
}
STATUSES = {code: status for status, codes in ERRORS.items() for code in codes}
MESSAGES = {
    "AUTH_REQUIRED": "Sign in to continue.",
    "CSRF_INVALID": "Refresh the session and try again.",
    "NATIVE_BUSY": "The native operation queue is busy.",
    "STOP_RESERVE_EXHAUSTED": "The Stop reserve is full until a retained receipt expires.",
    "OUTCOME_UNKNOWN": "Read the operation status or retry with the same idempotency key.",
    "REVISION_CONFLICT": "Read the current configuration before retrying.",
    "CAPABILITY_UNAVAILABLE": "This capability is unavailable.",
}
ROUTES = (
    ("GET", "/status", "status.get"),
    ("GET", "/capabilities", "capabilities.list"),
    ("GET", "/operations/{operation_id}", "operations.get"),
    ("GET", "/diagnostics", "diagnostics.get"),
    ("GET", "/subscriptions", "subscriptions.list"),
    ("POST", "/subscriptions", "subscriptions.create"),
    ("PATCH", "/subscriptions/{subscription_id}", "subscriptions.update"),
    ("DELETE", "/subscriptions/{subscription_id}", "subscriptions.delete"),
    ("POST", "/subscriptions/{subscription_id}/refresh", "subscriptions.refresh"),
    ("GET", "/profiles", "profiles.list"),
    ("GET", "/servers", "servers.list"),
    ("POST", "/servers/probes", "servers.probe"),
    ("PATCH", "/servers/{endpoint_id}", "servers.update"),
    ("GET", "/connection", "connection.get"),
    ("GET", "/connection/pool", "connection.pool"),
    ("PUT", "/connection", "connection.set"),
    ("POST", "/connection/switch", "connection.switch"),
    ("POST", "/connection/validate", "connection.validate"),
    ("POST", "/runtime/start", "runtime.start"),
    ("POST", "/runtime/stop", "runtime.stop"),
    ("POST", "/runtime/restart", "runtime.restart"),
    ("GET", "/runtime/maintenance", "runtime.maintenance.get"),
    ("PUT", "/runtime/maintenance", "runtime.maintenance.set"),
    ("POST", "/runtime/pause", "runtime.pause"),
    ("POST", "/runtime/resume", "runtime.resume"),
    ("GET", "/routing/rules", "routing.list"),
    ("GET", "/routing/views/{view}", "routing.view"),
    ("POST", "/routing/validate", "routing.validate"),
    ("PATCH", "/routing/rules", "routing.update"),
    ("GET", "/routing/export", "routing.export"),
    ("GET", "/devices", "devices.list"),
    ("GET", "/monitoring", "monitoring.get"),
    ("GET", "/updates", "updates.get"),
    ("GET", "/artifacts", "artifacts.list"),
    ("PATCH", "/devices/{device_id}", "devices.update"),
    ("PUT", "/devices/{device_id}/policy", "devices.set_policy"),
    ("GET", "/device-groups", "device_groups.list"),
    ("POST", "/device-groups", "device_groups.create"),
    ("PATCH", "/device-groups/{group_id}", "device_groups.update"),
    ("DELETE", "/device-groups/{group_id}", "device_groups.delete"),
    ("GET", "/network", "network.get"),
    ("GET", "/network/dhcpv4", "dhcpv4.get"),
    ("GET", "/network/dns-records", "dns.records"),
    ("PUT", "/network/dns-records", "dns.replace"),
    ("POST", "/network/mode-plans", "mode.prepare"),
    ("POST", "/network/mode", "mode.set"),
    ("POST", "/network/settings/plans", "network.prepare"),
    ("POST", "/network/settings/apply", "network.apply"),
)
GATED = (
    ("GET", "/events", "events.list"),
    ("GET", "/diagnostics/export", "diagnostics.export"),
    ("PUT", "/diagnostics/log-level", "diagnostics.set_log_level"),
    ("POST", "/artifacts/updates", "artifacts.update"),
    ("POST", "/artifacts/rollback", "artifacts.rollback"),
    ("GET", "/settings/preferences", "settings.preferences"),
    ("PUT", "/settings/preferences", "settings.preferences"),
    ("GET", "/settings/export", "settings.export"),
    ("POST", "/settings/import", "settings.import"),
    ("GET", "/settings/host", "host.get"),
    ("GET", "/settings/origin", "settings.origin"),
    ("POST", "/settings/origin/plans", "settings.origin.prepare"),
    ("POST", "/settings/origin/apply", "settings.origin.apply"),
    ("POST", "/settings/origin/confirm", "settings.origin.confirm"),
)


def error_response(request_id: str, error: APIError) -> JSONResponse:
    code = error.code if error.code in STATUSES else "INTERNAL_ERROR"
    value: Object = {
        "code": code,
        "message": MESSAGES.get(code, code.replace("_", " ").capitalize() + "."),
        "request_id": request_id,
    }
    headers = {"Cache-Control": "no-store", "X-Request-ID": request_id}
    if error.details:
        value["details"] = error.details
    if error.retry_after_ms:
        value["retry_after_ms"] = error.retry_after_ms
        headers["Retry-After"] = str((error.retry_after_ms + 999) // 1000)
    return JSONResponse({"error": value}, status_code=STATUSES[code], headers=headers)


def header(request: Request, name: str) -> str | None:
    entries = request.headers.getlist(name)
    if len(entries) > 1:
        raise APIError("INVALID_REQUEST")
    return entries[0] if entries else None


async def body(request: Request, *, allow_empty: bool = False) -> Object:
    media_type = header(request, "content-type")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > LIMIT:
            raise APIError("BODY_TOO_LARGE")
        data.extend(chunk)
    if allow_empty and not data:
        return {}
    if media_type is None or media_type.split(";", 1)[0].strip().lower() != "application/json":
        raise APIError("UNSUPPORTED_MEDIA_TYPE")
    try:
        value = decode(bytes(data))
    except (ValueError, UnicodeError, RecursionError):
        raise APIError("INVALID_REQUEST") from None
    if not isinstance(value, dict):
        raise APIError("INVALID_REQUEST")
    return value


def create_app(
    origin: str,
    db: Path,
    *,
    trusted_proxy: str | None,
    lan_cidr: str,
    socket_path: Path = UNIX_SOCKET,
    transport: Callable[[Path, str, str, Object, bool], Any] = native_call,
    frontend_dir: Path | None = None,
    ip_origin: str | None = None,
    http_origin: str | None = None,
) -> FastAPI:
    parsed = urlsplit(origin)
    if origin and (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Configure one HTTPS origin without a path")
    origins = {("https", parsed.netloc): origin} if origin else {}
    if ip_origin:
        alternate = urlsplit(ip_origin)
        ip = str(ipaddress.IPv4Address(alternate.hostname or ""))
        port = parsed.port or 443
        authority = ip if port == 443 else f"{ip}:{port}"
        if not origin or ip_origin != f"https://{authority}":
            raise ValueError("Configure one exact IPv4 HTTPS origin on the primary port")
        origins["https", authority] = ip_origin
    if http_origin:
        cleartext = urlsplit(http_origin)
        ip = str(ipaddress.IPv4Address(cleartext.hostname or ""))
        if http_origin != lan_http_origin(
            ip, str(cleartext.port if cleartext.port is not None else 80)
        ):
            raise ValueError("Configure one exact IPv4 HTTP origin")
        origins["http", cleartext.netloc] = http_origin
    if not origins:
        raise ValueError("Configure at least one panel listener")
    proxy = ipaddress.ip_address(trusted_proxy) if trusted_proxy is not None else None
    lan = ipaddress.IPv4Network(lan_cidr)
    if lan.prefixlen == 0:
        raise ValueError("Configure a bounded IPv4 management network")
    auth = Auth(db)
    http_auth = Auth(db, secure=False) if http_origin else None
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)

    @app.middleware("http")
    async def boundary(request: Request, call_next: Callable[..., Any]) -> Response:
        request_id = str(uuid.uuid4())
        request.state.request_id = request_id
        try:
            host = header(request, "host")
            scheme = request.url.scheme
            client = ipaddress.ip_address(request.client.host) if request.client else None
            if proxy is not None:
                scheme = header(request, "x-forwarded-proto") or ""
                if client != proxy or scheme not in {"http", "https"}:
                    raise APIError("ORIGIN_DENIED")
                client = ipaddress.ip_address(header(request, "x-kvazar-client") or "")
            if client is None or client not in lan:
                raise APIError("AUTH_FORBIDDEN")
            request.state.client = str(client)
            effective = origins.get((scheme, host or ""))
            if effective is None or (
                request.method not in {"GET", "HEAD"} and header(request, "origin") != effective
            ):
                raise APIError("ORIGIN_DENIED")
            request.state.secure = scheme == "https"
            result: Response = await call_next(request)
            if result.status_code in {404, 405}:
                return error_response(request_id, APIError("NOT_FOUND"))
        except APIError as error:
            return error_response(request_id, error)
        except ValueError:
            return error_response(request_id, APIError("INVALID_REQUEST"))
        except (sqlite3.Error, OSError):
            return error_response(request_id, APIError("INTERNAL_ERROR"))
        result.headers["X-Request-ID"] = request_id
        result.headers["Cache-Control"] = "no-store"
        result.headers["X-Content-Type-Options"] = "nosniff"
        if frontend_dir is not None and not request.url.path.startswith(PREFIX + "/"):
            result.headers["Content-Security-Policy"] = PANEL_CSP
            result.headers["Referrer-Policy"] = "no-referrer"
        return result

    @app.exception_handler(APIError)
    async def error_handler(request: Request, error: APIError) -> JSONResponse:
        return error_response(request.state.request_id, error)

    def credentials(request: Request) -> tuple[Auth, str]:
        if http_auth is not None and not request.state.secure:
            return http_auth, HTTP_COOKIE
        return auth, COOKIE

    def authenticated(request: Request, db: sqlite3.Connection, *, touch: bool = False) -> Object:
        scoped, cookie = credentials(request)
        current = scoped.session(db, request.cookies.get(cookie), touch=touch)
        if request.method != "GET":
            auth.csrf(current, header(request, "x-csrf-token"))
        return current

    @app.get(PREFIX + "/auth/setup")
    def setup() -> Object:
        return {"state": auth.setup()}

    @app.get(PREFIX + "/auth/session")
    def session(request: Request) -> Object:
        with auth.db(write=False) as connection:
            return auth.session_view(authenticated(request, connection))

    @app.get(PREFIX + "/settings/https/ca")
    def public_ca(request: Request) -> Response:
        if not request.state.secure:
            raise APIError("NOT_FOUND")
        with auth.db(write=False) as connection:
            authenticated(request, connection)
        return Response(headers={"X-Accel-Redirect": "/_kvazar_public_ca"})

    def auth_mutation(request: Request, action: str, data: Object) -> Response:
        expected = {
            "bootstrap": {"token", "username", "password"},
            "login": {"username", "password"},
            "logout": set(),
            "password": {"current_password", "new_password"},
            "recover": {"token", "new_password"},
        }[action]
        if data.keys() != expected:
            raise APIError("INVALID_REQUEST")
        scoped, cookie_name = credentials(request)
        cookie = request.cookies.get(cookie_name)
        csrf = header(request, "x-csrf-token")
        if action == "password":
            with auth.db(write=False) as connection:
                authenticated(request, connection)
        if action != "logout":
            auth.attempt(request.state.client)
        result: Response = Response(status_code=204)
        if action == "bootstrap":
            user = username(data["username"])
            auth.redeem(
                "bootstrap", token(data["token"]), password(data["password"], "password"), user
            )
            return JSONResponse({"username": user}, status_code=201)
        if action == "login":
            try:
                user = username(data["username"])
                secret = password(data["password"], "password", creating=False)
            except APIError:
                raise APIError("INVALID_CREDENTIALS") from None
            raw, view = scoped.login(user, secret, cookie)
            result = JSONResponse(view)
            result.set_cookie(
                cookie_name,
                raw,
                max_age=SESSION_TTL,
                secure=scoped.secure,
                httponly=True,
                samesite="strict",
                path="/",
            )
            return result
        if action == "logout":
            scoped.logout(cookie, csrf)
        elif action == "password":
            scoped.change_password(
                cookie,
                csrf,
                password(data["current_password"], "current_password", creating=False),
                password(data["new_password"], "new_password"),
            )
        else:
            auth.redeem(
                "recovery", token(data["token"]), password(data["new_password"], "new_password")
            )
        result.delete_cookie(
            cookie_name, secure=scoped.secure, httponly=True, samesite="strict", path="/"
        )
        return result

    def auth_endpoint(action: str) -> Callable[..., Any]:
        async def handler(request: Request) -> Response:
            return await run_in_threadpool(auth_mutation, request, action, await body(request))

        return handler

    for action in ("bootstrap", "login", "logout", "password", "recover"):
        app.add_api_route(PREFIX + "/auth/" + action, auth_endpoint(action), methods=["POST"])

    def dispatch(
        request: Request, method: str, params: Object, mutation: bool, gated: bool
    ) -> Response:
        touch = method not in {"status.get", "operations.get", "dhcpv4.get"}
        request_id = request.state.request_id
        result_error = None
        with auth.db(write=touch) as connection:
            actor = authenticated(request, connection, touch=touch)
            if gated:
                raise APIError(
                    "CAPABILITY_UNAVAILABLE",
                    details={"capability_id": method, "reason_code": "LATER_STAGE"},
                )
            if method in {"mode.prepare", "mode.set", "network.prepare", "network.apply"}:
                params["session_context"] = actor["context"]
            if mutation:
                # This transaction orders dispatch against revocation by logout, password change or recovery.
                try:
                    result = transport(socket_path, request_id, method, params, True)
                except APIError as error:
                    result_error = error
                auth.audit(
                    connection,
                    method,
                    result_error.code if result_error else "ACCEPTED",
                    actor["username"],
                    request_id,
                )
            else:
                result = transport(socket_path, request_id, method, params, False)
        if result_error:
            raise result_error
        if mutation:
            return JSONResponse(
                result,
                status_code=202,
                headers={"Location": PREFIX + "/operations/" + result["operation_id"]},
            )
        if method == "capabilities.list":
            result += [
                {
                    "id": op,
                    "availability": "AVAILABLE",
                    "modes": ["TEST", "GATEWAY", "DIRECT"],
                    "reason_code": None,
                }
                for op in ("auth.bootstrap", "auth.session", "auth.recovery")
            ]
        return JSONResponse(result)

    def endpoint(method: str, *, gated: bool = False) -> Callable[..., Any]:
        async def handler(request: Request) -> Response:
            mutation = request.method != "GET"
            params: Object = {}
            if request.method == "DELETE":
                if await body(request, allow_empty=True):
                    raise APIError("INVALID_REQUEST")
                match = re.fullmatch(r'"([a-zA-Z0-9_-]{1,96})"', header(request, "if-match") or "")
                if match is None:
                    raise APIError(
                        "INVALID_REQUEST",
                        details={"field": "expected_revision", "reason": "REQUIRED"},
                    )
                params["expected_revision"] = match[1]
            elif mutation:
                params = await body(
                    request, allow_empty=method in {"runtime.stop", "subscriptions.refresh"}
                )
            if mutation:
                if (
                    params.keys() & {"idempotency_key", "session_context", *request.path_params}
                    or request.query_params
                ):
                    raise APIError("INVALID_REQUEST")
                params["idempotency_key"] = header(request, "idempotency-key")
            else:
                for key, value in request.query_params.multi_items():
                    if key in params or key in request.path_params:
                        raise APIError("INVALID_REQUEST")
                    if key == "limit":
                        if not re.fullmatch(r"[0-9]{1,3}", value):
                            raise APIError("INVALID_REQUEST")
                        params[key] = int(value)
                    else:
                        params[key] = value
            params.update(request.path_params)
            return await run_in_threadpool(dispatch, request, method, params, mutation, gated)

        return handler

    for verb, path, operation in ROUTES:
        app.add_api_route(PREFIX + path, endpoint(operation), methods=[verb])
    for verb, path, operation in GATED:
        app.add_api_route(PREFIX + path, endpoint(operation, gated=True), methods=[verb])
    if frontend_dir is not None:
        index_file = frontend_dir / "index.html"
        if not index_file.is_file():
            raise ValueError("Build the frontend before starting the panel")

        def panel() -> FileResponse:
            return FileResponse(index_file)

        for path in PANEL_ROUTES:
            app.add_api_route(path, panel, methods=["GET", "HEAD"], include_in_schema=False)
        app.mount("/assets", StaticFiles(directory=frontend_dir / "assets"))
    return app


def lan_http_origin(address: str, port: str) -> str:
    ip = ipaddress.IPv4Address(address)
    if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
        raise ValueError("Invalid HTTP listener port")
    return f"http://{ip}" + ("" if port == "80" else f":{port}")


def deployed_app() -> FastAPI:
    os.umask(0o077)
    http_port = os.environ.get("KVAZAR_WEB_HTTP_PORT")
    return create_app(
        os.environ.get("KVAZAR_WEB_ORIGIN", ""),
        Path("/var/lib/kvazar-web/auth.sqlite3"),
        trusted_proxy=os.environ["KVAZAR_WEB_PROXY_IP"],
        lan_cidr=os.environ["KVAZAR_WEB_LAN_CIDR"],
        ip_origin=os.environ.get("KVAZAR_WEB_IP_ORIGIN"),
        http_origin=lan_http_origin(os.environ["KVAZAR_WEB_BIND_ADDRESS"], http_port)
        if http_port
        else None,
        frontend_dir=Path("/app/frontend"),
    )
