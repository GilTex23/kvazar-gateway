import json
import os
import shutil
import socket
import ssl
import subprocess
import threading
import time
from pathlib import Path
from string import Template

import httpx2 as httpx
import pytest
import uvicorn

from backend.app import create_app
from backend.auth import Auth
from scripts.kvazar_install import panel_tls, storage
from scripts.kvazar_install.web_ca import publish


@pytest.mark.parametrize(("managed", "https_port"), [(True, 443), (False, 8443)])
def test_nginx_serves_only_the_public_ca_to_an_authenticated_admin(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    managed: bool,
    https_port: int,
) -> None:
    nginx, openssl, curl = map(shutil.which, ("nginx", "openssl", "curl"))
    if os.name != "posix" or not nginx or not openssl or not curl:
        pytest.skip(
            "Nginx, OpenSSL and curl on Linux are required for the HTTPS publication fixture"
        )

    monkeypatch.setattr(storage, "OWNER_UID", os.getuid())
    hostname = "panel.example.invalid"
    tls = tmp_path / "tls"
    if managed:
        signer = tmp_path / "signer"
        panel_tls.make_ca(signer)
        ca = panel_tls.issue(tls, signer, "127.0.0.1", hostname)
    else:
        tls.mkdir(mode=0o700)
        ca = tls / "panel-ca.crt"

        def generate(*args: str) -> None:
            subprocess.run((openssl, *args), cwd=tls, check=True, capture_output=True)

        generate(
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=Test CA",
            "-addext",
            "basicConstraints=critical,CA:TRUE",
            "-addext",
            "keyUsage=critical,keyCertSign,cRLSign",
            "-keyout",
            "ca.key",
            "-out",
            ca.name,
        )
        generate(
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            f"subjectAltName=IP:127.0.0.1,DNS:{hostname}",
            "-addext",
            "basicConstraints=critical,CA:FALSE",
            "-addext",
            "keyUsage=critical,digitalSignature",
            "-addext",
            "extendedKeyUsage=serverAuth",
            "-keyout",
            "key.pem",
            "-out",
            "leaf.req",
        )
        generate(
            "x509",
            "-req",
            "-in",
            "leaf.req",
            "-CA",
            ca.name,
            "-CAkey",
            "ca.key",
            "-CAcreateserial",
            "-copy_extensions",
            "copy",
            "-days",
            "1",
            "-out",
            "cert.pem",
        )
    trust = ssl.create_default_context(cafile=str(ca))
    expected = ca.read_bytes()
    public = tmp_path / "public"
    publish(public, ca)
    published = public / ca.name
    privilege = ""
    if os.geteuid() == 0:
        # Only pytest's dedicated temporary directory hierarchy is traversable by the worker.
        for directory in (tmp_path, tmp_path.parent, tmp_path.parent.parent):
            directory.chmod(0o711)
        privilege = "user nobody nogroup;\n"

    with socket.socket() as backend, socket.socket() as frontend:
        backend.bind(("127.0.0.1", 0))
        try:
            frontend.bind(("127.0.0.1", https_port))
        except OSError:
            pytest.skip(f"The HTTPS fixture could not reserve port {https_port}")
        port = frontend.getsockname()[1]
        suffix = "" if port == 443 else f":{port}"
        origin = f"https://127.0.0.1{suffix}"
        name_origin = f"https://{hostname}{suffix}"
        db = tmp_path / "web.sqlite3"
        token = Auth(db).issue("bootstrap")
        app = create_app(
            name_origin, db, trusted_proxy="127.0.0.1", lan_cidr="127.0.0.1/32", ip_origin=origin
        )
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", access_log=False))
        worker = threading.Thread(target=lambda: server.run(sockets=[backend]), daemon=True)
        worker.start()

        template = Path("deploy/compose/nginx.conf.template").read_text(encoding="utf-8")
        generated = subprocess.check_output(
            ("/bin/sh", "deploy/compose/nginx-listeners.sh", "/usr/bin/env", "-0"),
            env={
                **os.environ,
                "KVAZAR_WEB_BIND_ADDRESS": "127.0.0.1",
                "KVAZAR_WEB_HTTPS_PORT": str(port),
            },
            encoding="utf-8",
        )
        listeners = dict(
            item.split("=", 1) for item in generated.split("\x00") if item.startswith("KVAZAR_WEB_")
        )
        site = (
            Template(template.replace(":8000;", f":{backend.getsockname()[1]};"))
            .safe_substitute(
                listeners,
                KVAZAR_WEB_AUTHORITY=f"{hostname}{suffix}",
                KVAZAR_WEB_IP_AUTHORITY=f"127.0.0.1{suffix}",
                KVAZAR_WEB_LAN_CIDR="127.0.0.1/32",
                KVAZAR_WEB_PROXY_IP="127.0.0.1",
                KVAZAR_WEB_BACKEND_IP="127.0.0.1",
            )
            .replace("/etc/kvazar-web/tls/", f"{tls}/")
            .replace("/etc/kvazar-web/public/", f"{public}/")
        )
        temp_paths = "\n".join(
            f"{kind}_temp_path {tmp_path}/{kind};"
            for kind in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi")
        )
        config = tmp_path / "nginx.conf"
        config.write_text(
            f"{privilege}pid {tmp_path}/nginx.pid;\nerror_log stderr;\nevents {{}}\nhttp {{\n{temp_paths}\n{site}\n}}\n",
            encoding="utf-8",
        )
        frontend.close()
        with (tmp_path / "nginx.log").open("w+b") as log:
            process = subprocess.Popen(
                (
                    nginx,
                    "-p",
                    str(tmp_path),
                    "-c",
                    str(config),
                    "-g",
                    "daemon off;",
                ),
                stderr=log,
            )
            try:
                with httpx.Client(base_url=origin, verify=trust, trust_env=False) as browser:
                    last_result = "no response"
                    for _ in range(100):
                        if process.poll() is not None:
                            log.seek(0)
                            pytest.fail(log.read().decode(encoding="utf-8", errors="replace"))
                        try:
                            response = browser.get("/api/v1/auth/setup")
                            if response.status_code == 200:
                                break
                            last_result = f"status {response.status_code}"
                        except httpx.ConnectError as error:
                            last_result = str(error)
                        time.sleep(0.05)
                    else:
                        log.seek(0)
                        pytest.fail(
                            f"HTTPS fixture did not become ready ({last_result})\n"
                            + log.read().decode(encoding="utf-8", errors="replace")
                        )

                    path = "/api/v1/settings/https/ca"
                    assert browser.get(path).status_code == 401
                    credentials = {"username": "fixture", "password": "Synthetic passphrase"}
                    created = browser.post(
                        "/api/v1/auth/bootstrap",
                        json={**credentials, "token": token},
                        headers={"Origin": origin},
                    )
                    assert created.status_code == 201
                    assert (
                        browser.post(
                            "/api/v1/auth/login", json=credentials, headers={"Origin": origin}
                        ).status_code
                        == 200
                    )
                    hostname_session = subprocess.check_output(
                        (
                            curl,
                            "--disable",
                            "-fsS",
                            "--noproxy",
                            "*",
                            "--cacert",
                            str(ca),
                            "--resolve",
                            f"{hostname}:{https_port}:127.0.0.1",
                            "--header",
                            f"Origin: {name_origin}",
                            "--json",
                            json.dumps(credentials),
                            name_origin + "/api/v1/auth/login",
                        ),
                        timeout=10,
                    )
                    assert "csrf_token" in json.loads(hostname_session)
                    response = browser.get(path, params={"file": "key.pem"})
                    assert response.status_code == 200 and response.content == expected
                    assert response.headers["Content-Type"] == "application/x-x509-ca-cert"
                    assert response.headers["Cache-Control"] == "no-store"
                    assert "X-Accel-Redirect" not in response.headers
                    for forbidden in ("/_kvazar_public_ca", "/tls/key.pem", "/tls/cert.pem"):
                        assert browser.get(forbidden).status_code == 404
                    published.unlink()
                    missing = browser.get(path)
                    assert missing.status_code == 404
                    assert missing.headers["Cache-Control"] == "no-store"
                    published.symlink_to(tls / "key.pem")
                    assert browser.get(path).status_code in {403, 404}
            finally:
                process.terminate()
                process.wait(timeout=5)
                server.should_exit = True
                worker.join(timeout=5)
