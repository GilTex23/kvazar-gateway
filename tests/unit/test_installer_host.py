from pathlib import Path

import pytest

from scripts.kvazar_install import host
from scripts.kvazar_install.__main__ import version_key
from scripts.kvazar_install.artifacts import InstallError
from scripts.kvazar_install.host import platform_arch, requirements


@pytest.mark.parametrize(
    ("release", "machine", "dpkg", "expected"),
    [
        ('ID=debian\nVERSION_ID="13"\nVERSION_CODENAME=trixie', "x86_64", "amd64", "amd64"),
        ("ID=debian\nVERSION_ID=13\nVERSION_CODENAME=trixie", "aarch64", "arm64", "arm64"),
        ('ID=armbian\nID_LIKE="debian"\nVERSION_CODENAME=trixie', "aarch64", "arm64", "arm64"),
    ],
)
def test_supported_platforms(release: str, machine: str, dpkg: str, expected: str) -> None:
    assert platform_arch(release, "Linux", machine, dpkg, 64) == expected


@pytest.mark.parametrize(
    ("release", "system", "machine", "dpkg", "bits"),
    [
        ("ID=debian\nVERSION_ID=12", "Linux", "x86_64", "amd64", 64),
        ("ID=ubuntu\nVERSION_ID=13", "Linux", "x86_64", "amd64", 64),
        ("ID=debian\nVERSION_ID=13", "Linux", "armv7l", "armhf", 32),
        ("ID=debian\nVERSION_ID=13", "Linux", "aarch64", "armhf", 32),
        ("ID=debian\nVERSION_ID=13", "Linux", "aarch64", "amd64", 64),
        ("ID=debian\nVERSION_ID=13", "Windows", "x86_64", "amd64", 64),
    ],
)
def test_unsupported_platforms(
    release: str, system: str, machine: str, dpkg: str, bits: int
) -> None:
    with pytest.raises(InstallError):
        platform_arch(release, system, machine, dpkg, bits)


def test_missing_dependencies_are_identified_without_running_any_commands() -> None:
    present = {"python3", "ca-certificates", "iproute2"}

    assert set(requirements(present.__contains__)) == {"python3-venv", "kmod"}


def test_stable_release_supersedes_prerelease_with_same_number() -> None:
    assert version_key("26.11.9") > version_key("26.11.9-rc.1")
    assert version_key("26.11.9") < version_key("26.11.10-rc.1")


def test_project_prefix_drop_ins_are_unit_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(host, "UNIT_PATHS", (str(tmp_path),))
    monkeypatch.setattr(host, "query", lambda *_: (1, ""))
    override = tmp_path / "kvazar-gateway-.service.d"
    override.mkdir()
    (override / "10-settings.conf").write_text("[Service]\nNice=1\n", encoding="utf-8")

    assert set(host.unit_conflicts()) == {unit for unit in host.UNITS if unit.endswith(".service")}


def test_missing_failed_timer_is_not_a_unit_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unit = "kvazar-gateway-refresh.timer"
    monkeypatch.setattr(host, "UNIT_PATHS", (str(tmp_path),))

    def query(*args: str) -> tuple[int, str]:
        return (0, f"{unit} not-found failed failed {unit}") if "list-units" in args else (1, "")

    monkeypatch.setattr(host, "query", query)
    assert host.unit_conflicts() == []
    (tmp_path / unit).touch()
    assert host.unit_conflicts() == [unit]
