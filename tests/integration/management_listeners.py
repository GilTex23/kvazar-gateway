"""Exercise the real panel in Chromium through unprivileged Nginx workers."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from string import Template
from typing import Any
from unittest.mock import patch

import uvicorn

from agent.kvazar_agent.management_cli import uuid7
from backend.app import create_app
from backend.auth import COOKIE, HTTP_COOKIE, Auth
from backend.protocol import Object
from scripts.kvazar_install import panel, panel_tls
from scripts.kvazar_install.web_ca import publish

ADDRESS = "192.0.2.2"
HOSTNAME = "panel.example.invalid"
HTTP = f"http://{ADDRESS}:8080"
HTTPS = f"https://{HOSTNAME}:8443"
PASSWORD = "Synthetic panel password"
DEPLOY = Path("deploy/compose")


def require_isolated() -> None:
    if (
        not __debug__
        or os.geteuid() != 0
        or os.getenv("KVAZAR_PANEL_LISTENERS_DISPOSABLE") != "yes"
    ):
        raise SystemExit("Run only as root in the opt-in disposable fixture")
    for kind in ("mnt", "net"):
        if os.readlink(f"/proc/self/ns/{kind}") == os.readlink(f"/proc/1/ns/{kind}"):
            raise SystemExit(f"Private {kind} namespace is required")


@contextmanager
def site(
    work: Path, *, http: bool, tls: Path | None, ca: Path | None
) -> Iterator[tuple[str | None, list[str]]]:
    app_db = work / "auth.sqlite3"
    auth = Auth(app_db)
    token = auth.issue("bootstrap") if auth.setup() == "UNINITIALIZED" else None
    operations: list[str] = []

    def transport(_path: Path, _id: str, method: str, _params: Object, mutation: bool) -> object:
        if method == "capabilities.list":
            return []
        if method == "runtime.stop" and mutation:
            operations.append(method)
            return {"operation_id": "synthetic-stop"}
        return {"fixture": True}

    backend = create_app(
        HTTPS if tls else "",
        app_db,
        lan_cidr="192.0.2.0/24",
        trusted_proxy="127.0.0.1",
        http_origin=HTTP if http else None,
        frontend_dir=Path("frontend/dist"),
        transport=transport,
    )
    env = {
        "KVAZAR_WEB_BIND_ADDRESS": ADDRESS,
        "KVAZAR_WEB_HTTP_PORT": "8080" if http else "",
        "KVAZAR_WEB_HTTPS_PORT": "8443" if tls else "",
        "KVAZAR_WEB_AUTHORITY": f"{HOSTNAME}:8443" if tls else "",
        "KVAZAR_WEB_IP_AUTHORITY": f"{HOSTNAME}:8443" if tls else "",
        "KVAZAR_WEB_LAN_CIDR": "192.0.2.0/24",
        "KVAZAR_WEB_PROXY_IP": "127.0.0.1",
        "KVAZAR_WEB_BACKEND_IP": "127.0.0.1",
    }
    rendered = subprocess.check_output(
        ("/bin/sh", str(DEPLOY / "nginx-listeners.sh"), "/usr/bin/env", "-0"),
        env={**os.environ, **env},
        encoding="utf-8",
    )
    values = dict(
        item.split("=", 1) for item in rendered.split("\x00") if item.startswith("KVAZAR_WEB_")
    )
    if ca is not None:
        publish(work / "public", ca)
    nginx = shutil.which("nginx")
    if not nginx:
        raise SystemExit("Nginx is required")
    with socket.socket() as upstream:
        upstream.bind(("127.0.0.1", 0))
        template = (DEPLOY / "nginx.conf.template").read_text(encoding="utf-8")
        content = Template(
            template.replace(":8000;", f":{upstream.getsockname()[1]};")
        ).safe_substitute(values)
        content = content.replace("/etc/kvazar-web/tls/", f"{tls}/").replace(
            "/etc/kvazar-web/public/", f"{work}/public/"
        )
        temp = "\n".join(
            f"{name}_temp_path {work}/{name};"
            for name in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
        )
        nginx_config = work / "nginx.conf"
        nginx_config.write_text(
            f"user nobody nogroup;\npid {work}/nginx.pid;\nevents {{}}\nhttp {{\n{temp}\n{content}\n}}\n",
            encoding="utf-8",
        )
        server = uvicorn.Server(
            uvicorn.Config(backend, proxy_headers=False, access_log=False, log_level="warning")
        )
        worker = threading.Thread(target=lambda: server.run(sockets=[upstream]), daemon=True)
        worker.start()
        with subprocess.Popen(
            (nginx, "-p", str(work), "-c", str(nginx_config), "-g", "daemon off;")
        ) as process:
            try:
                for _ in range(100):
                    if process.poll() is not None:
                        raise RuntimeError("Nginx could not start")
                    with socket.socket() as connection:
                        if (
                            server.started
                            and connection.connect_ex((ADDRESS, 8080 if http else 8443)) == 0
                        ):
                            break
                    time.sleep(0.05)
                else:
                    raise RuntimeError("Management listeners did not start")
                yield token, operations
            finally:
                process.terminate()
                process.wait(timeout=10)
                server.should_exit = True
                worker.join(timeout=10)


def check_http_readiness() -> None:
    curl = shutil.which("curl")
    assert curl
    run = panel.run
    with patch.object(panel, "run", lambda _, *args, **kwargs: run(curl, *args, **kwargs)):
        assert panel.wait_for_panel(HTTP, None) == "UNINITIALIZED"


def status(origin: str, ca: Path, *flags: str, resource: str = "/api/v1/auth/session") -> str:
    curl = shutil.which("curl")
    assert curl
    tls_args = (
        ("--cacert", str(ca), "--resolve", f"{HOSTNAME}:8443:{ADDRESS}") if origin == HTTPS else ()
    )
    return subprocess.check_output(
        (
            curl,
            "--disable",
            "--noproxy",
            "*",
            "--silent",
            "--show-error",
            "--max-time",
            "5",
            "--output",
            "/dev/null",
            "--write-out",
            "%{http_code}",
            *tls_args,
            *flags,
            origin + resource,
        ),
        encoding="utf-8",
    )


def login(page: Any, origin: str, token: str | None) -> None:
    response = page.goto(origin)
    assert response.status == 200 and page.url.startswith(origin)
    if token:
        page.get_by_label("Setup token").fill(token)
        page.get_by_label("Username").fill("operator")
        page.get_by_label("New password", exact=True).fill(PASSWORD)
        page.get_by_label("Confirm password", exact=True).fill(PASSWORD)
        page.get_by_role("button", name="Create administrator").click()
    page.get_by_role("button", name="Sign in", exact=True).wait_for()
    if origin.startswith("http:"):
        page.get_by_text("HTTP sends passwords", exact=False).wait_for()
    page.get_by_label("Username").fill("operator")
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    with page.expect_response(
        lambda response: response.url == origin + "/api/v1/auth/login"
    ) as logged_in:
        page.get_by_role("button", name="Sign in", exact=True).click()
    assert logged_in.value.status == 200


def manage(page: Any) -> None:
    result = page.evaluate(
        """async (key) => {
        const session = await fetch('/api/v1/auth/session')
        const details = await session.json()
        const status = await fetch('/api/v1/status')
        const denied = await fetch('/api/v1/runtime/stop', {method: 'POST', headers: {
          'Content-Type': 'application/json', 'Idempotency-Key': key}, body: '{}'})
        const stop = await fetch('/api/v1/runtime/stop', {method: 'POST', headers: {
          'Content-Type': 'application/json', 'X-CSRF-Token': details.csrf_token,
          'Idempotency-Key': key}, body: '{}'})
        return [session.status, status.status, denied.status, stop.status]
    }""",
        uuid7(),
    )
    assert result == [200, 200, 403, 202], result


def verify(chromium: str, certutil: str) -> None:
    from playwright.sync_api import sync_playwright  # type: ignore[import-not-found]

    subprocess.run(("/usr/sbin/ip", "link", "set", "lo", "up"), check=True)
    subprocess.run(("/usr/sbin/ip", "addr", "add", f"{ADDRESS}/32", "dev", "lo"), check=True)
    with tempfile.TemporaryDirectory(prefix="kvazar-listeners-", dir="/var/tmp") as directory:
        root = Path(directory)
        root.chmod(0o755)
        plain, combined, adopted, home = (
            root / part for part in ("plain", "both", "adopted", "home")
        )
        for path in (plain, combined, adopted, home):
            path.mkdir(mode=0o755)
        ca = panel_tls.make_ca(root / "signer")
        tls = root / "tls"
        panel_tls.issue(tls, root / "signer", ADDRESS, HOSTNAME)
        nss = home / ".pki/nssdb"
        nss.mkdir(parents=True)
        (home / ".local/share/pki").mkdir(parents=True)
        (home / ".local/share/pki/nssdb").symlink_to(nss)
        nss_db = f"sql:{nss}"
        subprocess.run((certutil, "-N", "-d", nss_db, "--empty-password"), check=True)
        subprocess.run(
            (
                certutil,
                "-A",
                "-d",
                nss_db,
                "-n",
                "Kvazar browser fixture",
                "-t",
                "C,,",
                "-i",
                str(ca),
            ),
            check=True,
        )
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=chromium,
                env={**os.environ, "HOME": str(home)},
                args=[f"--host-resolver-rules=MAP {HOSTNAME} {ADDRESS}", "--no-proxy-server"],
            )
            try:
                for work, http, ssl in (
                    (plain, True, False),
                    (combined, True, True),
                    (adopted, False, True),
                ):
                    page = browser.new_page()
                    with site(
                        work, http=http, tls=tls if ssl else None, ca=ca if ssl else None
                    ) as (token, operations):
                        if http:
                            check_http_readiness()
                        login(page, HTTPS if ssl else HTTP, token)
                        manage(page)
                        assert operations == ["runtime.stop"]
                        if not ssl:
                            assert not page.evaluate("window.isSecureContext")
                            assert not (work / "public").exists()
                        if work == combined:
                            login(page, HTTP, None)
                            manage(page)
                            assert operations == ["runtime.stop", "runtime.stop"]
                            cookies = {item["name"]: item for item in page.context.cookies()}
                            assert cookies[COOKIE]["secure"] and not cookies[HTTP_COOKIE]["secure"]
                            for origin, actual, foreign in (
                                (HTTPS, COOKIE, HTTP_COOKIE),
                                (HTTP, HTTP_COOKIE, COOKIE),
                            ):
                                copied = f"Cookie: {actual}={cookies[foreign]['value']}"
                                assert status(origin, ca, "--header", copied) == "401"
                                assert status(origin, ca, "--interface", "127.0.0.1") == "403"
                                assert status(origin, ca, "--header", "Host: bad.invalid") == "421"
                            assert (
                                status(
                                    HTTP,
                                    ca,
                                    "--header",
                                    "X-Forwarded-Proto: https",
                                    "--header",
                                    f"Cookie: {HTTP_COOKIE}={cookies[HTTP_COOKIE]['value']}",
                                )
                                == "200"
                            )
                            assert (
                                status(
                                    HTTP,
                                    ca,
                                    "--header",
                                    f"Cookie: {HTTP_COOKIE}={cookies[HTTP_COOKIE]['value']}",
                                    resource="/api/v1/settings/https/ca",
                                )
                                == "404"
                            )
                        if work == adopted:
                            response = page.goto(f"http://{HOSTNAME}:8443")
                            assert response.status == 200 and page.url.startswith(HTTPS), (
                                "HSTS was not cached"
                            )
                    if work == adopted:
                        with site(work, http=True, tls=tls, ca=ca) as (token, operations):
                            login(page, HTTP, token)
                            assert page.url.startswith(HTTP)
                            manage(page)
                            assert operations == ["runtime.stop"]
                    page.context.close()
            finally:
                browser.close()
    print(
        "Chromium and Nginx verified HTTP-only, HTTPS-only, both, scheme isolation and HSTS migration."
    )


if __name__ == "__main__":
    require_isolated()
    verify(*sys.argv[1:])
