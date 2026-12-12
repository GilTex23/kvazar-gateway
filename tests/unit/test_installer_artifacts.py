import hashlib
import io
import json
import stat
import zipfile
from pathlib import Path

import pytest

from scripts.kvazar_install.artifacts import (
    GEO_FILES,
    GEO_PUBLISHER,
    Artifact,
    ChecksumError,
    InstallError,
    download_verified,
    extract_xray,
    load_manifest,
    official_geo_pair,
    release_url,
)

MANIFEST = Path(__file__).resolve().parents[2] / "deploy/manifests/artifacts.toml"


def elf(machine: int) -> bytes:
    return b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x02\x00" + machine.to_bytes(2, "little")


def test_manifest_covers_both_architectures_and_both_geoassets() -> None:
    manifest = load_manifest(MANIFEST)

    assert manifest.xray_version == "26.11.9"
    assert set(manifest.xray) == {"amd64", "arm64"}
    assert set(manifest.geo) == {"geoip", "geosite"}


@pytest.mark.parametrize("invalid", [False, True])
def test_official_geo_pair_uses_one_tag_and_verifies_both_checksum_attachments(
    invalid: bool,
) -> None:
    version = "202612082205"
    assets = []
    responses = {}
    for filename in GEO_FILES:
        digest = hashlib.sha256(filename.encode()).hexdigest()
        checksum = f"{digest}  {filename}\n".encode()
        checksum_url = release_url(GEO_PUBLISHER, version, filename + ".sha256sum")
        responses[checksum_url] = checksum + (
            b"tampered" if invalid and filename == "geosite.dat" else b""
        )
        for name, content in (
            (filename, digest),
            (filename + ".sha256sum", hashlib.sha256(checksum).hexdigest()),
        ):
            assets.append(
                {
                    "name": name,
                    "digest": "sha256:" + content,
                    "state": "uploaded",
                    "browser_download_url": release_url(GEO_PUBLISHER, version, name),
                }
            )
    responses[f"https://api.github.com/repos/{GEO_PUBLISHER}/releases/latest"] = json.dumps(
        {
            "tag_name": version,
            "draft": False,
            "prerelease": False,
            "assets": assets,
        }
    ).encode()

    def open_fixture(url: str) -> io.BytesIO:
        return io.BytesIO(responses[url])

    if invalid:
        with pytest.raises(ChecksumError):
            official_geo_pair(open_fixture)
    else:
        pair = official_geo_pair(open_fixture)
        assert set(pair) == {"geoip", "geosite"}
        assert {file.version for file in pair.values()} == {version}


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("schema = 1", "schema = 2"),
        ("https://github.com/XTLS", "https://example.com/XTLS"),
        ("Xray-linux-64.zip", "Xray-linux-arm64-v8a.zip"),
        ("b651f7e1", "invalid!"),
    ],
)
def test_invalid_manifest_is_rejected(tmp_path: Path, before: str, after: str) -> None:
    candidate = tmp_path / "manifest.toml"
    data = MANIFEST.read_text(encoding="utf-8")
    assert before in data
    candidate.write_text(data.replace(before, after), encoding="utf-8")

    with pytest.raises(InstallError):
        load_manifest(candidate)


def test_download_verifies_checksum_and_removes_failed_output(tmp_path: Path) -> None:
    payload = b"fixture"
    artifact = Artifact("1", "https://example.com/fixture", hashlib.sha256(payload).hexdigest())
    target = tmp_path / "asset"

    download_verified(artifact, target, opener=lambda _: io.BytesIO(payload))
    assert target.read_bytes() == payload
    target.unlink()

    with pytest.raises(InstallError, match="SHA-256"):
        download_verified(artifact, target, opener=lambda _: io.BytesIO(b"corrupt"))
    assert not target.exists()


def test_download_error_does_not_expose_transport_details(tmp_path: Path) -> None:
    def failed(_: str) -> io.BytesIO:
        raise OSError("sensitive exception")

    artifact = Artifact("1", "https://example.com/fixture", "a" * 64)
    target = tmp_path / "asset"
    with pytest.raises(InstallError, match="download failed") as error:
        download_verified(artifact, target, opener=failed)
    assert "sensitive" not in str(error.value)
    assert not target.exists()


def test_extracts_only_the_expected_binary(tmp_path: Path) -> None:
    archive = tmp_path / "xray.zip"
    target = tmp_path / "binary"
    with zipfile.ZipFile(archive, "w") as fixture:
        fixture.writestr("xray", elf(183))
        fixture.writestr("README.md", "synthetic release")

    extract_xray(archive, target, "arm64")
    assert target.read_bytes() == elf(183)
    assert not (tmp_path / "README.md").exists()


@pytest.mark.parametrize("entry", ["../outside", "/absolute", "nested/../outside", r"a\..\b"])
def test_rejects_archive_traversal(tmp_path: Path, entry: str) -> None:
    archive = tmp_path / "xray.zip"
    target = tmp_path / "binary"
    with zipfile.ZipFile(archive, "w") as fixture:
        fixture.writestr("xray", elf(62))
        fixture.writestr(entry, "unexpected")

    with pytest.raises(InstallError, match="archive"):
        extract_xray(archive, target, "amd64")
    assert not target.exists()


def test_rejects_symlink_entries_and_corrupt_archives(tmp_path: Path) -> None:
    archive = tmp_path / "xray.zip"
    target = tmp_path / "binary"
    symlink = zipfile.ZipInfo("sidecar")
    symlink.create_system = 3
    symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(archive, "w") as fixture:
        fixture.writestr("xray", elf(62))
        fixture.writestr(symlink, "/etc/passwd")

    with pytest.raises(InstallError, match="archive"):
        extract_xray(archive, target, "amd64")
    archive.write_bytes(b"not a zip file")
    with pytest.raises(InstallError, match="archive"):
        extract_xray(archive, target, "amd64")
    assert not target.exists()


def test_rejects_an_elf_for_the_wrong_architecture(tmp_path: Path) -> None:
    archive = tmp_path / "xray.zip"
    with zipfile.ZipFile(archive, "w") as fixture:
        fixture.writestr("xray", elf(62))

    with pytest.raises(InstallError, match="architecture"):
        extract_xray(archive, tmp_path / "binary", "arm64")
