import argparse
import os
import platform
import re
import sys
from collections.abc import Callable
from pathlib import Path

from agent.kvazar_agent.model import GatewayError
from agent.kvazar_agent.runtime import UNITS_DIR, Runtime

from . import host
from .artifacts import (
    Artifact,
    InstallError,
    Manifest,
    download_verified,
    file_sha256,
    load_manifest,
    official_releases,
)
from .native import (
    API_UNITS,
    Paths,
    account_exists,
    app_inputs,
    check_accounts,
    fetch_xray,
    install_mode,
    prepare_app,
    prepare_core,
    prepare_host,
    read_app,
    read_core,
    refuse_running_runtime,
    remove_installation,
    service_paths_ready,
    smoke_xray,
    trim_history,
    validate_hwid_if_present,
    validate_mutation,
)
from .storage import check_owned_dir, present, removal_directory, verify_path

REPO = Path(__file__).resolve().parents[2]
MANIFEST_PATH = REPO / "deploy/manifests/artifacts.toml"
GLOBAL_XRAY = (Path("/usr/local/bin/xray"), Path("/usr/local/share/xray"))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Kvazar Gateway native runtime")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", allow_abbrev=False)
    mode = install.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    update = commands.add_parser("update", allow_abbrev=False).add_mutually_exclusive_group()
    update.add_argument("--rollback", action="store_true")
    update.add_argument(
        "--check", action="store_true", help="validate native update inputs without staging"
    )
    commands.add_parser("uninstall", allow_abbrev=False).add_argument(
        "--purge", action="store_true"
    )
    commands.add_parser("doctor")
    xray = commands.add_parser("xray", allow_abbrev=False)
    action = xray.add_mutually_exclusive_group()
    action.add_argument("--check", action="store_true")
    action.add_argument("--version")
    action.add_argument(
        "--rollback", action="store_true", help="swap the last two artifact bundles"
    )
    geo = commands.add_parser("geo", allow_abbrev=False)
    geo.add_argument("--geoip", action="store_true")
    geo.add_argument("--geosite", action="store_true")
    return parser.parse_args()


def probe(paths: Paths, arch: str) -> tuple[bool, bool, list[str]]:
    systemd = host.systemd_ready()
    print(f"Platform: Debian 13 family, {arch}")
    print(f"Kernel: {platform.release()}")
    print(f"Python: {platform.python_version()}")
    print("Systemd: " + ("running" if systemd else "unavailable"))
    try:
        memory = Path("/proc/meminfo").read_text(encoding="utf-8")
        for label in ("MemTotal", "MemAvailable"):
            value = re.search(rf"^{label}:\s+(\d+) kB$", memory, re.MULTILINE)
            if value is not None:
                print(f"{label}: {int(value[1]) // 1024} MiB")
    except OSError:
        print("RAM: unavailable")
    free = host.free_bytes(paths.runtime.parent)
    print(f"Space under /opt: {free // 1024**2} MiB free")
    for label, status in host.kernel_features().items():
        print(f"{label}: {status}")
    print("nft userspace tool (stage 5): " + ("available" if host.available("nft") else "absent"))
    docker, compose = host.docker_status()
    print(f"Docker: {docker}; Compose: {compose}")
    missing = host.requirements()
    print("Missing native packages: " + (", ".join(missing) or "none"))
    tools = host.missing_tools()
    print("Missing base tools: " + (", ".join(tools) or "none"))
    return systemd and not tools, free >= host.SPACE_REQUIRED, missing


def audit(paths: Paths, arch: str, *, allow_partial: bool = False) -> tuple[bool, bool]:
    good = True
    ready = True
    runtime = Runtime(paths.state / "xray")
    registered = runtime.registered()
    for path, mode in paths.managed.items():
        try:
            for parent in reversed(path.parents):
                verify_path(parent, directory=True)
            if present(removal_directory(path)):
                print(f"{path}: unfinished removal. Resume the last uninstall operation.")
                good = False
            if present(path):
                check_owned_dir(path, mode)
                print(f"{path}: managed permissions")
            else:
                print(
                    f"{path}: absent"
                    + (" (optional volatile directory)" if path == paths.volatile else "")
                )
                if path != paths.volatile:
                    ready = False
        except PermissionError:
            print(f"{path}: protected, use sudo for full diagnostics")
        except (InstallError, OSError):
            print(f"{path}: ownership, permissions, or path conflict")
            good = False
    for path in GLOBAL_XRAY:
        if present(path):
            print(f"Existing external Xray path: {path} (outside installer ownership)")
    owned_units = {name: UNITS_DIR / name for name in host.UNITS} if registered else None
    for unit in host.unit_conflicts(owned_units):
        print(f"Systemd conflict: {unit} is already registered or has an override")
        good = False
    if not good:
        return good, False
    try:
        installed, previous = paths.core.inspect(lambda path: read_core(path, arch))
        if installed is None:
            print("Xray and GeoAssets: absent")
            ready = False
        else:
            for name, artifact in installed.artifacts.items():
                print(f"{name}: {artifact.version}, SHA-256 verified")
            if previous is not None:
                print(f"Previous bundle: {describe_bundle(previous.artifacts)}")
        app, _ = paths.app.inspect(read_app)
        if app is None:
            print("Native venv and systemd templates: absent")
            ready = False
        elif registered:
            runtime.units_safe()
            print("Kvazar systemd units: registered")
            if os.geteuid() == 0:
                print(f"Operating mode: {runtime.gateway.mode()}")
                print("Xray service: " + ("active" if runtime.active_service() else "inactive"))
        else:
            for unit in host.UNITS:
                print(f"{unit}: staged and unregistered")
    except (InstallError, GatewayError, OSError):
        print("Native artifact or template integrity: failed")
        good = False
    try:
        identity = paths.config / "hwid"
        if present(paths.config) and not os.access(paths.config, os.X_OK):
            print("HWID: protected; install mode: protected")
        else:
            if os.geteuid() == 0:
                check_accounts(paths.config)
                ready = service_paths_ready(paths, allow_partial=allow_partial) and ready
            elif any(
                any(account_exists(name)) for name in ("kvazar-agent", "kvazar-xray")
            ) and not present(paths.config):
                raise InstallError("Unmanaged service identity")
            if present(identity) and os.geteuid() == 0:
                validate_hwid_if_present(paths.config)
                print("HWID: present, format and permissions verified")
            elif present(identity):
                print("HWID: present, verification requires sudo")
            else:
                print("HWID: absent")
                ready = False
            installed_mode = install_mode(paths.config)
            if installed_mode is None:
                ready = False
                installed_mode = "TEST (clean-install default)"
            print(f"Install mode: {installed_mode}")
    except (InstallError, OSError, UnicodeError):
        print("HWID, install mode, service identity or data permissions: integrity check failed")
        good = False
    return good, ready


def install_preview(args: argparse.Namespace, paths: Paths, arch: str) -> int:
    manifest = load_manifest(app_inputs(REPO)["artifacts.toml"])
    systemd, space, missing = probe(paths, arch)
    good, _ = audit(paths, arch, allow_partial=True)
    if Runtime().registered():
        print("Unregister the Kvazar TEST services before changing the application deployment.")
        good = False
    print(f"Manifest Xray: {manifest.xray_version}")
    if args.dry_run:
        print(
            "Plan: prepare missing Debian packages and identities, then managed directories and HWID."
        )
        print(
            "Plan: stage the native venv and systemd templates; install pinned artifacts if absent."
        )
        print(
            "Plan: retain existing configuration, data, and independently selected artifact versions."
        )
        print("Dry run complete. No downloads, writes, or service changes performed.")
    return int(not (systemd and space and good and (args.dry_run or not missing)))


def publish_core(
    paths: Paths,
    arch: str,
    manifest: Manifest,
    *,
    xray_version: str | None = None,
    xray_update: bool = False,
    geo_update: set[str] | None = None,
    managed: Runtime | None = None,
) -> None:
    current, previous = paths.core.selected()
    prior = read_core(current, arch) if current is not None else None
    if not xray_update and geo_update is None and prior is not None:
        print(f"Retaining installed Xray {prior.artifacts['xray'].version} and GeoAssets.")
        trim_history(paths.core)
        return
    if managed is None:
        validate_mutation(paths)
    artifacts = (
        dict(prior.artifacts)
        if prior is not None
        else {"xray": manifest.xray[arch], **manifest.geo}
    )
    if xray_update:
        releases = official_releases(arch, xray_version)
        if xray_version is not None:
            artifacts["xray"] = releases[0].artifact
        else:
            stable = [item for item in releases if not item.prerelease and "-" not in item.version]
            if not stable:
                raise InstallError("No compatible stable release found")
            newest = max(stable, key=lambda item: version_key(item.version))
            if version_key(newest.version) > version_key(artifacts["xray"].version):
                artifacts["xray"] = newest.artifact
    if geo_update is not None:
        artifacts.update({name: manifest.geo[name] for name in geo_update})
    if prior is not None and artifacts == prior.artifacts:
        print("Selected artifact versions and checksums already match.")
        trim_history(paths.core)
        return

    def stage(directory: Path) -> None:
        prepare_core(
            directory,
            arch,
            artifacts,
            prior,
            download_verified,
            fetch_xray,
            lambda binary: smoke_xray(binary, artifacts["xray"].version),
        )
        if managed is not None and current is not None and managed.current_bytes() is not None:
            managed.validate_artifact(directory)
            managed.begin_artifact(current, previous)

    try:
        paths.core.publish(stage)
        if managed is not None and managed.pending.exists():
            managed.finish_artifact()
    except (GatewayError, InstallError, OSError):
        if managed is not None:
            managed.recover_artifact()
        raise
    trim_history(paths.core)
    print(f"Selected bundle: {describe_bundle(artifacts)}.")


def describe_bundle(artifacts: dict[str, Artifact]) -> str:
    return ", ".join(
        f"{label} {artifacts[name].version}"
        for label, name in (("Xray", "xray"), ("GeoIP", "geoip"), ("GeoSite", "geosite"))
    )


def version_key(version: str) -> tuple[tuple[int, ...], bool]:
    number, separator, _ = version.partition("-")
    return tuple(int(part) for part in number.split(".")), not separator


def check_xray(paths: Paths, arch: str) -> None:
    current, _ = paths.core.inspect(lambda path: read_core(path, arch))
    installed = current.artifacts["xray"] if current is not None else None
    print(
        f"Installed Xray: {installed.version} ({installed.sha256})"
        if installed
        else "Installed Xray: absent"
    )
    releases = official_releases(arch)
    for prerelease in (False, True):
        versions = [item.version for item in releases if item.prerelease == prerelease]
        print(
            ("Pre-release" if prerelease else "Stable")
            + ": "
            + (", ".join(versions) or "none found")
        )
    stable = [item.version for item in releases if not item.prerelease and "-" not in item.version]
    if stable:
        newest = max(stable, key=version_key)
        if installed is None or version_key(newest) > version_key(installed.version):
            print(f"Available stable Xray: {newest}")
        else:
            print("No newer compatible stable release in the official catalog.")


def install_runtime(paths: Paths, arch: str) -> None:
    sources = app_inputs(REPO)
    manifest = load_manifest(sources["artifacts.toml"])
    validate_mutation(paths, check_config=False)
    refuse_running_runtime(paths)
    if not host.systemd_ready():
        raise InstallError("Systemd must be running as PID 1")
    if tools := host.missing_tools():
        raise InstallError("Required Debian base tools are missing: " + ", ".join(tools))
    if host.free_bytes(paths.runtime.parent) < host.SPACE_REQUIRED:
        raise InstallError("At least 256 MiB of free space under /opt is required")
    check_accounts(paths.config)
    service_paths_ready(paths, allow_partial=True)
    validate_hwid_if_present(paths.config)
    install_mode(paths.config)
    app, _ = paths.app.selected()
    core, _ = paths.core.selected()
    if app is not None:
        read_app(app)
    if core is not None:
        read_core(core, arch)
    host.install_packages(host.requirements())
    prepare_host(paths)
    publish_core(paths, arch, manifest)
    if app is None:
        paths.app.publish(lambda directory: prepare_app(directory, sources))
    trim_history(paths.app)
    print("Native runtime prepared. Systemd templates are staged.")


def update_app(paths: Paths, *, rollback: bool) -> None:
    current, previous = paths.app.selected(allow_invalid_current=rollback)
    if rollback:
        if previous is None:
            raise InstallError("No previous native runtime is available")
        read_app(previous)
        paths.app.select(previous, reversible_release(current, read_app))
    else:
        if current is None:
            raise InstallError("Install the native runtime first")
        record = read_app(current)
        sources = app_inputs(REPO)
        load_manifest(sources["artifacts.toml"])
        old = record["files"]
        if isinstance(old, dict) and all(
            file_sha256(path) == old.get(name) for name, path in sources.items()
        ):
            print("Native manifest and unit templates already match.")
            trim_history(paths.app)
            return
        paths.app.publish(lambda directory: prepare_app(directory, sources))
    trim_history(paths.app)
    print("Native runtime selection updated.")


def reversible_release(current: Path | None, read: Callable[[Path], object]) -> Path | None:
    if current is not None:
        try:
            read(current)
            return current
        except (InstallError, OSError, UnicodeError):
            pass
    print("The damaged generation will be excluded from rollback history.")
    return None


def run(args: argparse.Namespace) -> int:
    if sys.version_info[:2] != (3, 13):
        raise InstallError("Debian Python 3.13 is required")
    arch = host.inspect_platform()
    if args.command == "update" and args.check:
        sources = app_inputs(REPO)
        load_manifest(sources["artifacts.toml"])
        print(f"Native update inputs validated ({len(sources)} files).")
        return 0
    paths = Paths()
    if args.command == "doctor":
        systemd, _, missing = probe(paths, arch)
        good, ready = audit(paths, arch)
        return int(not (systemd and good and ready and not missing))
    if args.command == "install" and (args.check or args.dry_run):
        return install_preview(args, paths, arch)
    if args.command == "xray" and args.check:
        if present(paths.runtime):
            check_owned_dir(paths.runtime, 0o755)
        check_xray(paths, arch)
        return 0
    if os.geteuid() != 0:
        raise InstallError("Run this operation with sudo")
    if args.command in {"install", "update", "uninstall"} and any(
        present(UNITS_DIR / name) for name in API_UNITS
    ):
        raise InstallError("Disable the Management API socket before changing the app generation")
    runtime = Runtime(paths.state / "xray")
    if args.command in {"install", "update"} and runtime.gateway.mode() == "GATEWAY":
        raise InstallError("Select DIRECT or cleanly unregister before changing the app generation")
    if args.command == "install":
        install_runtime(paths, arch)
        probe(paths, arch)
        good, ready = audit(paths, arch)
        return int(not (good and ready))
    managed = runtime if args.command in {"xray", "geo"} and runtime.registered() else None
    validate_mutation(
        paths,
        check_config=args.command in {"xray", "geo"} and managed is None,
        allow_removal=args.command == "uninstall",
        owned_units={name: UNITS_DIR / name for name in host.UNITS} if managed else None,
    )
    if managed is not None:
        managed.require_units_for_mutation()
        managed.verify_identities()
        managed.recover_state()
        managed.mutate({"command": "expire"})
        managed.recover_artifact()
    if managed is None:
        refuse_running_runtime(paths)
    if args.command == "uninstall":
        if args.purge and present(Path("/etc/netplan/99-zz-kvazar-dhcpv4.yaml")):
            raise InstallError("Restore the host's original Netplan configuration before purging")
        runtime.gateway.clear()
        remove_installation(paths, purge=args.purge)
        print(
            "Kvazar runtime removed."
            if args.purge
            else "Kvazar runtime removed. Settings, HWID, and work data retained."
        )
        return 0
    if args.command == "update":
        update_app(paths, rollback=args.rollback)
        return 0
    check_accounts(paths.config)
    current, previous = paths.core.selected(
        allow_invalid_current=args.command == "xray" and args.rollback
    )
    if args.command == "xray" and args.rollback:
        if previous is None:
            raise InstallError("No previous Xray and GeoAssets release is available")
        target = read_core(previous, arch)
        smoke_xray(previous / "xray", target.artifacts["xray"].version)
        reversible = reversible_release(current, lambda path: read_core(path, arch))
        if managed is not None and managed.current_bytes() is not None:
            if reversible is None:
                raise InstallError(
                    "Stop the managed runtime before replacing a damaged active artifact"
                )
            managed.validate_artifact(previous)
            managed.begin_artifact(reversible, previous)
        try:
            paths.core.select(previous, reversible)
            if managed is not None and managed.pending.exists():
                managed.finish_artifact()
        except (GatewayError, InstallError, OSError):
            if managed is not None:
                managed.recover_artifact()
            raise
        trim_history(paths.core)
        print(f"Restored bundle: {describe_bundle(target.artifacts)}.")
    elif current is None:
        raise InstallError("Install the native runtime first")
    elif args.command == "xray":
        publish_core(
            paths,
            arch,
            load_manifest(MANIFEST_PATH),
            xray_update=True,
            xray_version=args.version,
            managed=managed,
        )
    else:
        selected = {name for name in ("geoip", "geosite") if getattr(args, name)}
        publish_core(
            paths,
            arch,
            load_manifest(MANIFEST_PATH),
            geo_update=selected or {"geoip", "geosite"},
            managed=managed,
        )
    return 0


def main() -> int:
    try:
        return run(parse_args())
    except (InstallError, GatewayError) as error:
        print(f"Error: {error}", file=sys.stderr)
    except (OSError, UnicodeError):
        print(
            "Error: Cannot access managed native files. Run doctor to inspect ownership and integrity.",
            file=sys.stderr,
        )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
