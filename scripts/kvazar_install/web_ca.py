"""Publish the public trust anchor without exposing the private TLS tree."""

import re
import subprocess
from pathlib import Path

from .artifacts import InstallError
from .storage import present, read_small, sync_dir, verify_path, write_atomic

PUBLIC = "/etc/kvazar-web/public"
CA_NAME = "panel-ca.crt"


def publish(directory: Path, ca: Path) -> None:
    verify_path(directory.parent, directory=True)
    if not present(directory):
        directory.mkdir(mode=0o755)
        directory.chmod(0o755)
        sync_dir(directory.parent)
    verify_path(directory, directory=True, mode=0o755)
    public = directory / CA_NAME
    if not present(ca):
        if present(public):
            verify_path(public, mode=0o644)
            public.unlink()
            sync_dir(directory)
        return
    verify_path(ca)
    pem = read_small(ca)
    if (
        re.fullmatch(
            r"\s*-----BEGIN CERTIFICATE-----\s+[A-Za-z0-9+/=\s]+-----END CERTIFICATE-----\s*", pem
        )
        is None
    ):
        raise InstallError("The panel public CA must contain exactly one PEM certificate")
    result = subprocess.run(
        ("/usr/bin/openssl", "x509", "-noout", "-ext", "basicConstraints"),
        input=pem,
        capture_output=True,
        encoding="utf-8",
        check=False,
        timeout=5,
    )
    if result.returncode or "CA:TRUE" not in result.stdout:
        raise InstallError("The panel public CA is not an X.509 CA certificate")
    write_atomic(public, pem, mode=0o644, replace=present(public))
