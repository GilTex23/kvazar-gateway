import errno
import json
import os
import shutil
import ssl
import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from deploy.compose import web_runtime
from scripts.kvazar_install import panel, storage, update_runtime
from scripts.kvazar_install.artifacts import InstallError

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Linux curl and installer probe")

NAME = "unresolved-panel.invalid"
ADDRESS = "127.0.0.1"
IMAGE = "c" * 64


@pytest.fixture(scope="module")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    openssl = shutil.which("openssl")
    if not openssl:
        pytest.skip("OpenSSL is required for the TLS fixture")
    directory = tmp_path_factory.mktemp("update-https")

    def generate(*args: str) -> None:
        subprocess.run((openssl, *args), cwd=directory, check=True, capture_output=True)

    for ca in ("trusted", "untrusted"):
        generate(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            f"/CN=Test {ca} CA",
            "-keyout",
            f"{ca}.key",
            "-out",
            f"{ca}.crt",
        )
    extensions = directory / "extensions"
    extensions.write_text(
        f"subjectAltName=DNS:{NAME},IP:{ADDRESS}\nextendedKeyUsage=serverAuth\n", encoding="utf-8"
    )
    generate(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-subj",
        f"/CN={NAME}",
        "-keyout",
        "leaf.key",
        "-out",
        "leaf.req",
    )
    generate(
        "x509",
        "-req",
        "-in",
        "leaf.req",
        "-CA",
        "trusted.crt",
        "-CAkey",
        "trusted.key",
        "-CAcreateserial",
        "-days",
        "1",
        "-extfile",
        extensions.name,
        "-out",
        "leaf.crt",
    )
    return directory


@pytest.fixture
def real_panel_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    curl = shutil.which("curl")
    if not curl:
        pytest.skip("curl is required for the panel fixture")
    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    run = panel.run
    monkeypatch.setattr(panel, "run", lambda _curl, *args, **kwargs: run(curl, *args, **kwargs))
    monkeypatch.setattr(panel, "PANEL_CHECK_ATTEMPTS", 1)


@contextmanager
def serve_panel(
    port: int, certificates: Path | None
) -> Iterator[tuple[int, list[str | None], list[tuple[str, str]]]]:
    names: list[str | None] = []
    requests: list[tuple[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests.append((self.path, self.headers["Host"]))
            if self.path == "/api/v1/auth/setup":
                body = json.dumps({"state": "READY"}).encode()
            elif self.path == "/":
                body = b"Panel"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *args: Any) -> None:
            pass

    try:
        server = ThreadingHTTPServer((ADDRESS, port), Handler)
    except OSError as error:
        if error.errno in {errno.EACCES, errno.EADDRINUSE}:
            pytest.skip(f"Cannot bind the panel fixture on port {port}")
        raise
    with server:
        if certificates is not None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certificates / "leaf.crt", certificates / "leaf.key")
            context.set_servername_callback(
                lambda _conn, server_name, _ctx: names.append(server_name)
            )
            server.socket = context.wrap_socket(server.socket, server_side=True)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield server.server_port, names, requests
        finally:
            server.shutdown()
            worker.join()


@pytest.fixture
def tls_panel(
    request: pytest.FixtureRequest, certificates: Path, real_panel_probe: None
) -> Iterator[tuple[int, Path, list[str | None], list[tuple[str, str]]]]:
    with serve_panel(getattr(request, "param", 8443), certificates) as result:
        port, names, requests = result
        yield port, certificates / "trusted.crt", names, requests


@pytest.fixture
def https_deployment(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    config = {
        "name": "kvazar-test",
        "services": {
            "nginx": {
                "environment": {"KVAZAR_WEB_BIND_ADDRESS": ADDRESS},
                "image": f"nginx:{IMAGE}",
            },
            "backend": {"environment": {}, "image": f"backend:{IMAGE}"},
        },
    }
    monkeypatch.setattr(update_runtime, "compose_config", lambda _directory: config)
    monkeypatch.setattr(web_runtime, "deployment_settings", lambda _config: (ADDRESS, 425, 425))
    monkeypatch.setattr(web_runtime, "verify_socket", lambda *_: None)

    def command(*args: str, **_kwargs: Any) -> str:
        if "ps" in args:
            return "a" * 64
        if "inspect" in args:
            return "sha256:" + IMAGE
        assert "exec" in args
        return ""

    monkeypatch.setattr(web_runtime, "command", command)
    return config


def configure_https(config: dict[str, Any], authority: str, port: int) -> None:
    config["services"]["backend"]["environment"]["KVAZAR_WEB_ORIGIN"] = f"https://{authority}"
    config["services"]["nginx"]["environment"].update(
        KVAZAR_WEB_AUTHORITY=authority, KVAZAR_WEB_HTTPS_PORT=str(port)
    )


@pytest.mark.parametrize(
    ("tls_panel", "hostname", "authority"),
    [(8443, NAME, f"{NAME}:8443"), (443, NAME, NAME), (8443, None, f"{ADDRESS}:8443")],
    indirect=["tls_panel"],
)
def test_health_for_hostname_and_ip_origins(
    tmp_path: Path,
    https_deployment: dict[str, Any],
    tls_panel: tuple[int, Path, list[str | None], list[tuple[str, str]]],
    hostname: str | None,
    authority: str,
) -> None:
    port, ca, names, requests = tls_panel
    configure_https(https_deployment, authority, port)
    assert update_runtime.panel_health(tmp_path, ca) == "READY"
    assert names == [hostname, hostname]
    assert requests == [("/api/v1/auth/setup", authority), ("/", authority)]


@pytest.mark.parametrize("tls_panel", [443, 8443], indirect=True)
def test_shared_health_probes_both_authorities(
    tmp_path: Path,
    https_deployment: dict[str, Any],
    tls_panel: tuple[int, Path, list[str | None], list[tuple[str, str]]],
) -> None:
    port, ca, names, requests = tls_panel
    suffix = "" if port == 443 else f":{port}"
    configure_https(https_deployment, NAME + suffix, port)
    services = https_deployment["services"]
    services["backend"]["environment"]["KVAZAR_WEB_IP_ORIGIN"] = f"https://{ADDRESS}{suffix}"
    services["nginx"]["environment"]["KVAZAR_WEB_IP_AUTHORITY"] = f"{ADDRESS}{suffix}"
    assert update_runtime.panel_health(tmp_path, ca) == "READY"
    assert names == [NAME, NAME, None, None]
    assert [host for _, host in requests] == [NAME + suffix] * 2 + [ADDRESS + suffix] * 2


@pytest.mark.parametrize("problem", ["authority", "port", "wrong-ca", "wrong-san"])
def test_health_rejects_mismatched_deployment_or_certificate(
    tmp_path: Path,
    https_deployment: dict[str, Any],
    tls_panel: tuple[int, Path, list[str | None], list[tuple[str, str]]],
    problem: str,
) -> None:
    port, ca, names, requests = tls_panel
    authority = f"{NAME}:{port}"
    configure_https(https_deployment, authority, port)
    nginx = https_deployment["services"]["nginx"]["environment"]
    if problem == "authority":
        nginx["KVAZAR_WEB_AUTHORITY"] = f"other.invalid:{port}"
    elif problem == "port":
        nginx["KVAZAR_WEB_HTTPS_PORT"] = "443"
    elif problem == "wrong-ca":
        ca = ca.with_name("untrusted.crt")
    else:
        configure_https(https_deployment, f"wrong-san.invalid:{port}", port)
    expected_error = {"authority": "authority", "port": "listener port"}.get(problem, "certificate")
    with pytest.raises(InstallError, match=expected_error):
        update_runtime.panel_health(tmp_path, ca)
    if problem in {"authority", "port"}:
        assert not names
    assert not requests
