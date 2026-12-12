import gzip
import platform
import shutil
import struct
import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from .artifacts import InstallError

PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
PACKAGES = ("python3", "python3-venv", "ca-certificates", "iproute2", "kmod")
BASE_TOOLS = (
    "apt-get",
    "dpkg",
    "flock",
    "groupdel",
    "passwd",
    "runuser",
    "systemctl",
    "systemd-analyze",
    "useradd",
    "userdel",
)
UNITS = (
    "kvazar-gateway-xray.service",
    "kvazar-gateway-agent.service",
    "kvazar-gateway-refresh.service",
    "kvazar-gateway-refresh.timer",
    "kvazar-gateway-xray-transparent.service",
    "kvazar-gateway-guard.service",
    "kvazar-gateway-lan-forwarding.service",
    "kvazar-gateway-dhcpv4.service",
    "kvazar-gateway-netplan.service",
    "kvazar-gateway-netplan.timer",
    "kvazar-gateway-netplan-boot.service",
)
UNIT_PATHS = (
    "/etc/systemd/system.control",
    "/run/systemd/system.control",
    "/etc/systemd/system",
    "/etc/systemd/system.attached",
    "/run/systemd/system",
    "/run/systemd/system.attached",
    "/run/systemd/transient",
    "/run/systemd/generator.early",
    "/run/systemd/generator",
    "/run/systemd/generator.late",
    "/usr/local/lib/systemd/system",
    "/usr/lib/systemd/system",
    "/lib/systemd/system",
)
KERNEL_FEATURES = {
    "nftables": ("NF_TABLES", "nf_tables"),
    "NFT socket": ("NFT_SOCKET", "nft_socket"),
    "NFT TPROXY": ("NFT_TPROXY", "nft_tproxy"),
    "IPv4 policy routing": ("IP_MULTIPLE_TABLES", ""),
    "TUN (optional)": ("TUN", "tun"),
}
SPACE_REQUIRED = 256 * 1024**2


def available(command: str) -> str | None:
    return shutil.which(command, path=PATH)


def query(*args: str, timeout: int = 10, umask: int = 0o077) -> tuple[int, str]:
    try:
        result = subprocess.run(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env={"PATH": PATH, "LC_ALL": "C.UTF-8"},
            cwd="/",
            umask=umask,
        )
        return result.returncode, result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return 127, ""


def platform_arch(release: str, system: str, machine: str, dpkg: str, bits: int) -> str:
    fields = {}
    for line in release.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            fields[key] = value.strip().strip("'\042")
    os_id = fields.get("ID")
    codename = fields.get("VERSION_CODENAME")
    debian = os_id == "debian" and fields.get("VERSION_ID") == "13" and codename in {None, "trixie"}
    armbian = (
        os_id == "armbian"
        and "debian" in fields.get("ID_LIKE", "").split()
        and codename == "trixie"
    )
    if system != "Linux" or not (debian or armbian):
        raise InstallError("Supported OS: Debian 13 Trixie and Armbian based on Trixie")
    arch = {"aarch64": "arm64", "x86_64": "amd64"}.get(machine)
    if arch is None or arch != dpkg or bits != 64:
        raise InstallError("The kernel and userspace must both be ARM64 or both AMD64")
    return arch


def inspect_platform() -> str:
    try:
        release = Path("/etc/os-release").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        raise InstallError("Cannot read the system OS release") from None
    _, dpkg = query("/usr/bin/dpkg", "--print-architecture")
    return platform_arch(
        release, platform.system(), platform.machine(), dpkg, struct.calcsize("P") * 8
    )


def package_installed(package: str) -> bool:
    code, status = query("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status}", package)
    return code == 0 and status == "installed"


def requirements(installed: Callable[[str], bool] = package_installed) -> list[str]:
    return [package for package in PACKAGES if not installed(package)]


def missing_tools() -> list[str]:
    return [tool for tool in BASE_TOOLS if available(tool) is None]


def install_packages(missing: list[str]) -> None:
    if not missing:
        return
    print("Installing missing Debian dependencies: " + " ".join(missing), flush=True)
    for args in (("update",), ("-y", "--no-install-recommends", "install", *missing)):
        try:
            subprocess.run(
                ("/usr/bin/apt-get", *args),
                cwd="/",
                timeout=900,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={"PATH": PATH, "LC_ALL": "C.UTF-8", "DEBIAN_FRONTEND": "noninteractive"},
            )
        except (OSError, subprocess.SubprocessError):
            raise InstallError(
                "Debian package preparation failed. Check apt and rerun install."
            ) from None


def systemd_ready() -> bool:
    try:
        pid1 = Path("/proc/1/comm").read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return (
        pid1 == "systemd"
        and Path("/run/systemd/system").is_dir()
        and query("/usr/bin/systemctl", "show", "--property=Version", "--value")[0] == 0
    )


def free_bytes(path: Path) -> int:
    while not path.exists():
        path = path.parent
    return shutil.disk_usage(path).free


def kernel_features() -> dict[str, str]:
    kernel = platform.release()
    config = ""
    try:
        with gzip.open("/proc/config.gz", "rt", encoding="utf-8") as source:
            config = source.read(1024**2)
    except (OSError, UnicodeError):
        with suppress(OSError, UnicodeError):
            config = Path(f"/boot/config-{kernel}").read_text(encoding="utf-8")
    settings = set(config.splitlines())
    modinfo = available("modinfo")
    statuses = {}
    for label, (option, module) in KERNEL_FEATURES.items():
        if f"CONFIG_{option}=y" in settings:
            status = "built-in"
        elif module and Path(f"/sys/module/{module}").is_dir():
            status = "present"
        elif module and modinfo and query(modinfo, "-k", kernel, "-F", "filename", module)[0] == 0:
            status = "available module"
        elif f"# CONFIG_{option} is not set" in settings:
            status = "unavailable on this kernel"
        else:
            status = "unverified"
        statuses[label] = status
    return statuses


def unit_conflicts(owned: dict[str, Path] | None = None) -> list[str]:
    owned = owned or {}
    status, paths = query("/usr/bin/systemctl", "show", "--property=UnitPath", "--value")
    directories = {Path(base) for base in UNIT_PATHS}
    if status == 0:
        directories.update(Path(base) for base in paths.split() if base.startswith("/"))
    status, loaded = query(
        "/usr/bin/systemctl",
        "list-units",
        "--all",
        "--full",
        "--plain",
        "--no-legend",
        "--no-pager",
        "--",
        *UNITS,
    )
    conflicts = set()
    if status == 0:
        for line in loaded.splitlines():
            fields = line.split()
            if (
                len(fields) >= 3
                and fields[0] not in owned
                and not (fields[1] == "not-found" and fields[2] in {"inactive", "failed"})
            ):
                conflicts.add(fields[0])
    for unit in UNITS:
        stem, kind = unit.rsplit(".", 1)
        prefixes = stem.split("-")[:-1]
        drop_ins = [f"{'-'.join(prefixes[:i])}-.{kind}.d" for i in range(1, len(prefixes) + 1)]
        for directory in directories:
            unit_path = directory / unit
            if (unit_path.exists(follow_symlinks=False) and unit_path != owned.get(unit)) or (
                directory / f"{unit}.d"
            ).exists(follow_symlinks=False):
                conflicts.add(unit)
                break
            if any(any((directory / name).glob("*.conf")) for name in (*drop_ins, f"{kind}.d")):
                conflicts.add(unit)
                break
    return [unit for unit in UNITS if unit in conflicts]


def verify_units(directory: Path, *, extra: tuple[str, ...] = ()) -> None:
    status, _ = query(
        "/usr/bin/env",
        f"SYSTEMD_UNIT_PATH={directory}:",
        "/usr/bin/systemd-analyze",
        "verify",
        "--man=no",
        *(str(directory / unit) for unit in (*UNITS, *extra)),
        timeout=30,
    )
    if status != 0:
        raise InstallError("Staged systemd templates failed verification")


def docker_status() -> tuple[str, str]:
    if available("docker") is None:
        return "absent", "absent"
    # Check the system plugin paths without invoking a plugin or contacting Docker.
    compose = any(
        (Path(base) / "docker/cli-plugins/docker-compose").is_file()
        for base in ("/usr/lib", "/usr/libexec", "/usr/local/lib", "/usr/local/libexec")
    )
    return "available", "system CLI plugin present" if compose else "system CLI plugin not found"


def create_venv(destination: Path) -> None:
    code, _ = query(
        sys.executable,
        "-I",
        "-B",
        "-m",
        "venv",
        "--without-pip",
        "--copies",
        str(destination),
        timeout=120,
        umask=0o022,
    )
    if code != 0:
        raise InstallError("Could not prepare the native Python virtual environment")
    code, version = query(str(destination / "bin/python"), "-I", "-B", "--version")
    if code != 0 or not version.startswith("Python 3.13."):
        raise InstallError("The staged Python virtual environment failed its smoke check")
