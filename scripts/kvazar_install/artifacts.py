import hashlib
import json
import re
import shutil
import stat
import tomllib
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from http.client import HTTPException, HTTPMessage
from pathlib import Path
from typing import IO
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

XRAY_PUBLISHER = "XTLS/Xray-core"
XRAY_ARCHIVES = {"amd64": "Xray-linux-64.zip", "arm64": "Xray-linux-arm64-v8a.zip"}
ELF_MACHINES = {"amd64": 62, "arm64": 183}
GITHUB_API = f"https://api.github.com/repos/{XRAY_PUBLISHER}/releases"
GEO_PUBLISHER = "Loyalsoldier/v2ray-rules-dat"
GEO_FILES = ("geoip.dat", "geosite.dat")
ASSET_LIMIT = 128 * 1024**2
VERSION_PATTERN = r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-[A-Za-z0-9][A-Za-z0-9.-]{0,40})?"
SHA_PATTERN = r"[a-f0-9]{64}"


class InstallError(Exception):
    """A redacted, actionable installation diagnostic."""


class ChecksumError(InstallError):
    """The publisher's checksum does not match the release asset."""


@dataclass(frozen=True)
class Artifact:
    version: str
    url: str
    sha256: str


@dataclass(frozen=True)
class Manifest:
    xray_version: str
    xray: dict[str, Artifact]
    geo: dict[str, Artifact]


@dataclass(frozen=True)
class Release:
    version: str
    prerelease: bool
    artifact: Artifact


def release_url(publisher: str, tag: str, asset: str) -> str:
    return f"https://github.com/{publisher}/releases/download/{tag}/{asset}"


def read_artifact(row: object, version: str, expected_url: str) -> Artifact:
    if not isinstance(row, dict):
        raise InstallError("Invalid artifact table")
    digest = row.get("sha256")
    if row.get("url") != expected_url or not isinstance(digest, str):
        raise InstallError("Unexpected artifact URL or missing checksum")
    if not re.fullmatch(SHA_PATTERN, digest):
        raise InstallError("Invalid artifact SHA-256")
    return Artifact(version, expected_url, digest)


def load_manifest(path: Path) -> Manifest:
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024:
            raise InstallError("Artifact manifest must be a regular file below 64 KiB")
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        schema = data["schema"]
        if (
            type(schema) is not int
            or schema != 1
            or set(data) != {"schema", "xray", "geoip", "geosite"}
        ):
            raise InstallError("Unsupported artifact manifest schema")
        core = data["xray"]
        version = core["version"]
        if (
            core["publisher"] != XRAY_PUBLISHER
            or set(core) != {"publisher", "version", *XRAY_ARCHIVES}
            or not re.fullmatch(VERSION_PATTERN, version)
        ):
            raise InstallError("Invalid Xray release manifest")
        xray = {
            arch: read_artifact(
                core[arch], version, release_url(XRAY_PUBLISHER, f"v{version}", name)
            )
            for arch, name in XRAY_ARCHIVES.items()
        }
        geo = {}
        for name in ("geoip", "geosite"):
            row = data[name]
            publisher, tag = row["publisher"], row["version"]
            if (
                not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_.-]+", publisher)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", tag)
                or tag.lower() == "latest"
            ):
                raise InstallError("GeoAssets require a pinned GitHub publisher and release tag")
            geo[name] = read_artifact(row, tag, release_url(publisher, tag, f"{name}.dat"))
        return Manifest(version, xray, geo)
    except (OSError, UnicodeError, tomllib.TOMLDecodeError, KeyError, TypeError, AttributeError):
        raise InstallError("Cannot read artifact manifest") from None


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> Request | None:
        target = urlsplit(newurl)
        original = urlsplit(req.full_url)
        allowed = (
            {"api.github.com"}
            if original.hostname == "api.github.com"
            else {
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            }
        )
        if target.scheme != "https" or target.netloc not in allowed:
            raise InstallError("Unexpected GitHub release redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_release(url: str) -> IO[bytes]:
    request = Request(url, headers={"User-Agent": "Kvazar-Gateway-Installer", "Accept": "*/*"})
    response: IO[bytes] = build_opener(ProxyHandler({}), ReleaseRedirect()).open(
        request, timeout=30
    )
    return response


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download_verified(
    artifact: Artifact,
    target: Path,
    opener: Callable[[str], IO[bytes]] = open_release,
) -> None:
    created = False
    complete = False
    try:
        with opener(artifact.url) as source, target.open("xb") as output:
            created = True
            digest = hashlib.sha256()
            size = 0
            while chunk := source.read(1024 * 1024):
                size += len(chunk)
                if size > ASSET_LIMIT:
                    raise InstallError("Release asset exceeds the allowed size")
                digest.update(chunk)
                output.write(chunk)
        if digest.hexdigest() != artifact.sha256:
            raise ChecksumError("Release asset SHA-256 mismatch")
        complete = True
    except (OSError, HTTPException, URLError):
        raise InstallError("Release asset download failed") from None
    finally:
        if created and not complete:
            target.unlink(missing_ok=True)


def verify_elf(path: Path, arch: str) -> None:
    with path.open("rb") as stream:
        header = stream.read(20)
    if (
        len(header) != 20
        or header[:7] != b"\x7fELF\x02\x01\x01"
        or int.from_bytes(header[16:18], "little") not in {2, 3}
        or int.from_bytes(header[18:20], "little") != ELF_MACHINES.get(arch)
    ):
        raise InstallError("Xray ELF architecture does not match the host")


def extract_xray(archive: Path, target: Path, arch: str) -> None:
    created = False
    complete = False
    try:
        with zipfile.ZipFile(archive) as source:
            members = source.infolist()
            if len(members) > 256 or sum(row.file_size for row in members) > 2 * ASSET_LIMIT:
                raise InstallError("Xray archive exceeds safe extraction limits")
            names = set()
            for member in members:
                name = member.orig_filename.rstrip("/")
                mode = stat.S_IFMT(member.external_attr >> 16)
                if (
                    not re.fullmatch(r"[A-Za-z0-9_. /+-]+", name)
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                    or name in names
                    or mode not in {0, stat.S_IFREG, stat.S_IFDIR}
                    or (name == "xray" and (member.is_dir() or mode == stat.S_IFDIR))
                ):
                    raise InstallError("Unsafe member in the Xray archive")
                names.add(name)
            with source.open("xray") as binary, target.open("xb") as output:
                created = True
                shutil.copyfileobj(binary, output, length=1024 * 1024)
        verify_elf(target, arch)
        complete = True
    except (OSError, ValueError, KeyError, NotImplementedError, RuntimeError, zipfile.BadZipFile):
        raise InstallError("Xray archive is invalid or could not be extracted") from None
    finally:
        if created and not complete:
            target.unlink(missing_ok=True)


def official_releases(arch: str, version: str | None = None) -> list[Release]:
    if version is not None and not re.fullmatch(VERSION_PATTERN, version):
        raise InstallError("Use an explicit Xray version such as 26.11.9")
    endpoint = f"{GITHUB_API}/tags/v{version}" if version else f"{GITHUB_API}?per_page=30"
    try:
        with open_release(endpoint) as response:
            data = response.read(8 * 1024**2 + 1)
        if len(data) > 8 * 1024**2:
            raise InstallError("Official release metadata exceeds the allowed size")
        decoded = json.loads(data)
        rows = [decoded] if isinstance(decoded, dict) else decoded
        result = []
        filename = XRAY_ARCHIVES[arch]
        for row in rows:
            tag = row["tag_name"]
            if (
                row["draft"]
                or not tag.startswith("v")
                or not re.fullmatch(VERSION_PATTERN, tag[1:])
            ):
                continue
            if version is not None and tag != f"v{version}":
                continue
            url = release_url(XRAY_PUBLISHER, tag, filename)
            for asset in row["assets"]:
                digest = asset.get("digest")
                if (
                    asset["name"] == filename
                    and asset["browser_download_url"] == url
                    and asset["state"] == "uploaded"
                    and isinstance(digest, str)
                    and re.fullmatch(f"sha256:{SHA_PATTERN}", digest)
                ):
                    result.append(
                        Release(tag[1:], row["prerelease"], Artifact(tag[1:], url, digest[7:]))
                    )
                    break
        if not result:
            raise InstallError("No matching official Xray release with an architecture checksum")
        return result
    except (OSError, HTTPException, URLError, ValueError, KeyError, TypeError, AttributeError):
        raise InstallError("Could not read the official Xray release catalog") from None


def official_geo_pair(opener: Callable[[str], IO[bytes]] = open_release) -> dict[str, Artifact]:
    try:
        with opener(f"https://api.github.com/repos/{GEO_PUBLISHER}/releases/latest") as response:
            data = response.read(1024**2 + 1)
        if len(data) > 1024**2:
            raise InstallError("Official GeoAssets metadata exceeds the allowed size")
        release = json.loads(data)
        tag = release["tag_name"]
        if not re.fullmatch(r"[0-9]{12}", tag) or release["draft"] or release["prerelease"]:
            raise InstallError("Invalid stable GeoAssets release")
        assets = release["assets"]
        result = {}
        for filename in GEO_FILES:
            asset_url = release_url(GEO_PUBLISHER, tag, filename)
            checksum_url = asset_url + ".sha256sum"

            def asset_digest(name: str, url: str) -> str:
                matches = [item for item in assets if item["name"] == name]
                if len(matches) != 1:
                    raise InstallError("GeoAssets release pair is incomplete")
                item = matches[0]
                if item["state"] != "uploaded" or item["browser_download_url"] != url:
                    raise InstallError("Invalid GeoAssets release attachment")
                digest = item.get("digest")
                if not isinstance(digest, str) or not re.fullmatch(f"sha256:{SHA_PATTERN}", digest):
                    raise ChecksumError("Missing or invalid GeoAssets release checksum")
                return digest.removeprefix("sha256:")

            digest = asset_digest(filename, asset_url)
            checksum = asset_digest(filename + ".sha256sum", checksum_url)
            with opener(checksum_url) as response:
                attachment = response.read(257)
            if hashlib.sha256(attachment).hexdigest() != checksum or not re.fullmatch(
                rf"{digest} [ *]{re.escape(filename)}\r?\n?".encode(), attachment
            ):
                raise ChecksumError("GeoAssets checksum attachment does not match release metadata")
            result[filename.removesuffix(".dat")] = Artifact(tag, asset_url, digest)
        return result
    except (OSError, HTTPException, URLError, ValueError, KeyError, TypeError, AttributeError):
        raise InstallError("Could not read the official GeoAssets release") from None
