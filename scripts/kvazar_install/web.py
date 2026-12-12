"""Install the optional, separately managed Stage 6 web deployment."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from deploy.compose import web_runtime

from .api import UNIT_DIR, verify_loaded
from .artifacts import InstallError
from .panel_tls import verify_tls
from .storage import OWNER_UID, Store, present, read_small, verify_path, write_atomic
from .web_ca import CA_NAME, PUBLIC, publish

WEB_ROOT = Path("/etc/kvazar-web")
WEB_LOCK = Path("/run/kvazar-gateway-web.lock")
UNIT = "kvazar-gateway-web.service"
TEMPLATE = "/etc/nginx/templates/default.conf.template"
LISTENERS = "/etc/nginx/kvazar-listeners.sh"
NGINX_ENTRYPOINT = ["/bin/sh", LISTENERS, "/docker-entrypoint.sh", "nginx", "-g", "daemon off;"]
TLS = "/etc/kvazar-web/tls"


def systemctl(*args: str) -> None:
    try:
        web_runtime.command("/usr/bin/systemctl", *args, timeout=225)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        raise InstallError(
            f"systemd {args[0]} failed for the web deployment. Check {UNIT}."
        ) from None


def local_image_id(service: str, image: str) -> str:
    try:
        image_id = web_runtime.command(
            *web_runtime.DOCKER, "image", "inspect", "--format", "{{.Id}}", "--", image
        ).strip()
    except RuntimeError:
        raise InstallError(f"Cannot inspect the local {service} image {image}") from None
    if re.fullmatch(r"sha256:[0-9a-f]{64}", image_id) is None:
        raise InstallError(f"Invalid local {service} image ID")
    return image_id


def freeze_images(config: dict[str, Any]) -> None:
    project = config["name"]
    for service, definition in config["services"].items():
        image_id = local_image_id(service, definition.get("image", f"{project}-{service}"))
        tag = f"kvazar-web-local/{service}:{image_id.removeprefix('sha256:')}"
        web_runtime.command(*web_runtime.DOCKER, "image", "tag", "--", image_id, tag)
        definition["image"] = tag
        definition.pop("build", None)


def release_config(source: Path, current: Path | None) -> dict[str, Any]:
    env_file = source / ".env"
    verify_path(env_file)
    config: dict[str, Any] = json.loads(
        web_runtime.command(
            *web_runtime.DOCKER,
            "compose",
            "--env-file",
            str(env_file),
            "-f",
            str(source / "compose.yml"),
            "config",
            "--format",
            "json",
            timeout=30,
        )
    )
    web_runtime.project_command(source, config["name"])
    web_runtime.deployment_settings(config)
    web_runtime.endpoints(config)
    if config["services"].keys() != {"backend", "nginx"}:
        raise InstallError("Unexpected services in the Kvazar Compose project")
    if current is not None:
        old = json.loads((current / "compose.json").read_text(encoding="utf-8"))
        if config["name"] != old["name"]:
            raise InstallError("Keep the existing Compose project name in deploy/compose/.env")
    return config


def stage_release(
    source: Path,
    release: Path,
    config: dict[str, Any],
    unit_source: Path,
    *,
    ca: Path | None = None,
    tls: Path | None = None,
) -> None:
    mounts = config["services"]["nginx"]["volumes"]
    has_tls = any(url.startswith("https:") for url, _, _ in web_runtime.endpoints(config))
    nginx = config["services"]["nginx"]
    configured = nginx["environment"]
    filenames = ["nginx.conf.template", "web_runtime.py"]
    launchers = [volume for volume in mounts if volume["target"] == LISTENERS]
    entrypoint = nginx.get("entrypoint")
    if "KVAZAR_WEB_HTTP_PORT" in configured:
        if entrypoint != NGINX_ENTRYPOINT:
            raise InstallError("Unexpected Nginx entrypoint")
        if (
            len(launchers) != 1
            or launchers[0].get("read_only") is not True
            or launchers[0]["source"] != str(source / "nginx-listeners.sh")
        ):
            raise InstallError("Unexpected Nginx listener script mount")
        launchers[0]["source"] = str(release / "nginx-listeners.sh")
        filenames.append("nginx-listeners.sh")
    elif entrypoint is not None or launchers:
        raise InstallError("Unexpected Nginx launcher configuration")
    if not has_tls:
        mounts = [volume for volume in mounts if volume["target"] not in {TLS, PUBLIC}]
        nginx["volumes"] = mounts
    templates = [volume for volume in mounts if volume["target"] == TEMPLATE]
    if len(templates) != 1 or templates[0]["source"] != str(source / "nginx.conf.template"):
        raise InstallError("Unexpected Nginx template mount")
    templates[0]["source"] = str(release / "nginx.conf.template")
    for volume in mounts:
        if volume["target"] == TLS and tls is not None:
            verify_path(tls, directory=True)
            volume["source"] = str(tls)
        if volume["target"] == PUBLIC:
            if volume["source"] != PUBLIC or volume.get("read_only") is not True:
                raise InstallError("Unexpected public CA mount")
            # The release root may be private. Docker binds the traversable child directly.
            publish(release / "public", ca if ca is not None else WEB_ROOT / "tls" / CA_NAME)
            volume["source"] = str(release / "public")
        if volume["target"] in {TEMPLATE, TLS, PUBLIC, LISTENERS}:
            volume["bind"] = {**volume.get("bind", {}), "create_host_path": False}
    # Compose config already escapes literal dollar signs for a subsequent parse.
    write_atomic(release / "compose.json", json.dumps(config, indent=2) + "\n")
    for name in filenames:
        write_atomic(release / name, read_small(source / name), mode=0o644)
    write_atomic(release / UNIT, read_small(unit_source), mode=0o644)
    web_runtime.command(*web_runtime.project_command(release, config["name"]), "config", "-q")


def configure(action: str, repository: Path) -> None:
    store = Store(WEB_ROOT / "deployment")
    link = UNIT_DIR / UNIT
    template = store.pointer / "current" / UNIT
    if present(WEB_ROOT):
        verify_path(WEB_ROOT, directory=True)
    if action == "publish-ca":
        ca = WEB_ROOT / "tls" / CA_NAME
        source = repository / "deploy" / "compose"
        if present(source / ".env"):
            config = release_config(source, None)
            primary, *_ = web_runtime.endpoints(config)
            if config["services"]["backend"]["environment"].get("KVAZAR_WEB_IP_ORIGIN"):
                address, _, _ = web_runtime.deployment_settings(config)
                host = urlsplit(primary[0]).hostname
                verify_tls(WEB_ROOT / "tls", ca, address, host if host != address else None)
        publish(WEB_ROOT / "public", ca)
        return
    current, previous = store.selected()
    installed = present(link)
    if installed and (
        not link.is_symlink() or link.lstat().st_uid != OWNER_UID or link.readlink() != template
    ):
        raise InstallError(f"Conflicting web deployment file {link}")
    if action == "disable" and not installed:
        return
    systemctl("daemon-reload")
    verify_loaded(UNIT, template, allow_missing=not installed)
    if action == "disable":
        systemctl("disable", "--now", UNIT)
        # Keep the release selection available for rollback.
        return
    if action == "rollback":
        if current is None or previous is None:
            raise InstallError("There is no previous managed web deployment")
        config = json.loads((previous / "compose.json").read_text(encoding="utf-8"))
        for service, definition in config["services"].items():
            image = definition["image"]
            if image.rpartition(":")[2] != local_image_id(service, image).removeprefix("sha256:"):
                raise InstallError(f"The previous {service} image no longer matches its saved ID")
        if installed:
            systemctl("stop", UNIT)
        store.select(previous, current)
    else:
        source = repository / "deploy" / "compose"
        config = release_config(source, current)
        freeze_images(config)
        if any(url.startswith("https:") for url, _, _ in web_runtime.endpoints(config)):
            verify_path(WEB_ROOT / "tls", directory=True)
        store.prepare()

        def stage(release: Path) -> None:
            stage_release(source, release, config, repository / "deploy" / "systemd" / UNIT)
            if installed:
                systemctl("stop", UNIT)

        store.publish(stage)
    if not installed:
        link.symlink_to(template)
    systemctl("daemon-reload")
    verify_loaded(UNIT, template, allow_missing=False)
    systemctl("enable", "--now", UNIT)
    store.prune()
    print(f"Managed web enabled for {UNIT}.")


def main() -> int:
    import fcntl

    try:
        verify_path(WEB_LOCK.parent, directory=True)
        with os.fdopen(
            os.open(WEB_LOCK, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600), "r+b"
        ) as lock:
            verify_path(WEB_LOCK, mode=0o600)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise InstallError(
                    "Another Kvazar web deployment operation holds the lock"
                ) from None
            configure(sys.argv[2], Path(sys.argv[1]))
    except (InstallError, OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0
