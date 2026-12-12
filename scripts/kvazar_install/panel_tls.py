"""Prepare private TLS material and verify every configured endpoint."""

import re
import secrets
import subprocess
from pathlib import Path

from .artifacts import InstallError
from .storage import read_small, sync_release, verify_path, write_atomic
from .web_ca import CA_NAME

OPENSSL = "/usr/bin/openssl"


def openssl(*args: str, data: str | None = None) -> str:
    result = subprocess.run(
        (OPENSSL, *args),
        input=data,
        capture_output=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise InstallError("Panel TLS certificate, key or trust chain failed OpenSSL verification")
    return result.stdout.strip()


def verify_tls(tls: Path, ca: Path, address: str, hostname: str | None) -> None:
    verify_path(tls, directory=True)
    cert, key = tls / "cert.pem", tls / "key.pem"
    verify_path(cert)
    verify_path(key, mode=0o600)
    verify_path(ca)
    openssl(
        "verify",
        "-purpose",
        "sslserver",
        "-CAfile",
        str(ca),
        "-untrusted",
        str(cert),
        "-verify_ip",
        address,
        str(cert),
    )
    if hostname:
        alt_names = openssl("x509", "-in", str(cert), "-noout", "-ext", "subjectAltName")
        if "DNS:" not in alt_names:
            raise InstallError("The panel server certificate needs a DNS subject alternative name")
        openssl(
            "verify",
            "-purpose",
            "sslserver",
            "-CAfile",
            str(ca),
            "-untrusted",
            str(cert),
            "-verify_hostname",
            hostname,
            str(cert),
        )
    if openssl("x509", "-in", str(cert), "-pubkey", "-noout") != openssl(
        "pkey", "-in", str(key), "-pubout", "-passin", "pass:"
    ):
        raise InstallError("The panel TLS private key does not match the server certificate")


def make_ca(signer: Path) -> Path:
    signer.mkdir(mode=0o700)
    ca, key = signer / CA_NAME, signer / "ca.key"
    openssl(
        "req",
        "-new",
        "-x509",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-days",
        "825",
        "-sha256",
        "-subj",
        "/CN=Kvazar local panel CA",
        "-addext",
        "basicConstraints=critical,CA:TRUE,pathlen:0",
        "-addext",
        "keyUsage=critical,keyCertSign,cRLSign",
        "-keyout",
        str(key),
        "-out",
        str(ca),
    )
    key.chmod(0o600)
    ca.chmod(0o644)
    sync_release(signer)
    return ca


def fingerprint(ca: Path) -> str:
    value = openssl("x509", "-in", str(ca), "-noout", "-fingerprint", "-sha256").partition("=")[2]
    if re.fullmatch(r"(?:[0-9A-F]{2}:){31}[0-9A-F]{2}", value) is None:
        raise InstallError("Could not read the public CA fingerprint")
    return value


def issue(tls: Path, signer: Path, address: str, hostname: str | None) -> Path:
    verify_path(signer, directory=True, mode=0o700)
    signing_ca, signing_key = signer / CA_NAME, signer / "ca.key"
    verify_path(signing_ca)
    verify_path(signing_key, mode=0o600)
    tls.mkdir(mode=0o700)
    key, cert, ca = tls / "key.pem", tls / "cert.pem", tls / CA_NAME
    request = tls / "request.pem"
    openssl(
        "req",
        "-new",
        "-newkey",
        "ec",
        "-pkeyopt",
        "ec_paramgen_curve:prime256v1",
        "-nodes",
        "-sha256",
        "-subj",
        f"/CN={hostname or address}",
        "-keyout",
        str(key),
        "-out",
        str(request),
    )
    key.chmod(0o600)
    ext = tls / "extensions"
    san = f"IP:{address}" + (f",DNS:{hostname}" if hostname else "")
    write_atomic(
        ext,
        "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
        f"extendedKeyUsage=serverAuth\nsubjectAltName={san}\n",
    )
    openssl(
        "x509",
        "-req",
        "-in",
        str(request),
        "-CA",
        str(signing_ca),
        "-CAkey",
        str(signing_key),
        "-set_serial",
        f"0x{secrets.token_hex(16)}",
        "-days",
        "365",
        "-sha256",
        "-extfile",
        str(ext),
        "-out",
        str(cert),
    )
    request.unlink()
    ext.unlink()
    cert.chmod(0o644)
    write_atomic(ca, read_small(signing_ca), mode=0o644)
    verify_tls(tls, ca, address, hostname)
    sync_release(tls)
    return ca
