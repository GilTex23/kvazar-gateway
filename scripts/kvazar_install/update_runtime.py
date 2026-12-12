"""Prepare and probe both sides of a live application release."""

import json
import re
from copy import deepcopy
from pathlib import Path
from typing import Any

from agent.kvazar_agent.dhcpv4 import DHCP
from agent.kvazar_agent.gateway import LanEnrollment, forwarding
from agent.kvazar_agent.management import Controller
from agent.kvazar_agent.management_journal import Journal
from agent.kvazar_agent.model import canonical
from agent.kvazar_agent.netplan_host import PENDING, Preparation
from agent.kvazar_agent.runtime import Runtime, configured_lan_dns, invoke
from deploy.compose import web_runtime

from . import api, host, web
from .artifacts import InstallError, file_sha256, load_manifest
from .native import API_UNITS, Paths, app_inputs, prepare_app, read_app
from .panel import wait_for_panel
from .storage import Store, read_small, verify_path, write_atomic
from .web_ca import CA_NAME, PUBLIC

TEMPLATES = (*host.UNITS, *API_UNITS, "kvazar-gateway-api.conf")


def stopped_provisioning(runtime: Runtime) -> None:
    if Preparation(runtime).read()["state"] in PENDING:
        raise InstallError("Finish or roll back the host IPv4 preparation first")
    if Controller(runtime, Journal(runtime.path / "management", initialize=False)).pending():
        raise InstallError("Wait for pending native operations to finish")


def stage_native(paths: Paths, current: Path, source: Path) -> Path:
    inputs = app_inputs(source)
    load_manifest(inputs["artifacts.toml"])
    old = read_app(current)["files"]
    assert isinstance(old, dict)
    for template in TEMPLATES:
        key = f"units/{template}"
        if file_sha256(inputs[key]) != old.get(key):
            raise InstallError(
                f"Live update requires the same systemd and tmpfiles templates ({template})"
            )

    def prepare(directory: Path) -> None:
        prepare_app(directory, inputs)
        read_app(directory, require_current=True)

    return paths.app.stage(prepare)


def compose_config(directory: Path) -> dict[str, Any]:
    path = directory / "compose.json"
    verify_path(path, mode=0o600)
    result: dict[str, Any] = json.loads(read_small(path))
    web_runtime.deployment_settings(result)
    if result["services"].keys() != {"backend", "nginx"}:
        raise InstallError("Unexpected services in the managed Compose deployment")
    return result


def check_images(directory: Path) -> None:
    for service, definition in compose_config(directory)["services"].items():
        image = definition["image"]
        if not re.fullmatch(rf"kvazar-web-local/{service}:[a-f0-9]{{64}}", image):
            raise InstallError("The managed web deployment does not pin local image IDs")
        if image.rpartition(":")[2] != web.local_image_id(service, image).removeprefix("sha256:"):
            raise InstallError(f"The pinned {service} image does not match the saved ID")


def inherited_env(config: dict[str, Any]) -> str:
    backend, nginx = (config["services"][name] for name in ("backend", "nginx"))
    network = config["networks"]["api"]["ipam"]["config"][0]
    uid, gid = backend["user"].split(":")
    values = {
        "COMPOSE_PROJECT_NAME": config["name"],
        "KVAZAR_API_UID": uid,
        "KVAZAR_API_GID": gid,
        "KVAZAR_WEB_ORIGIN": backend["environment"]["KVAZAR_WEB_ORIGIN"],
        "KVAZAR_WEB_IP_ORIGIN": backend["environment"].get("KVAZAR_WEB_IP_ORIGIN", ""),
        "KVAZAR_WEB_HTTP_PORT": nginx["environment"].get("KVAZAR_WEB_HTTP_PORT", ""),
        "KVAZAR_WEB_IP_AUTHORITY": nginx["environment"].get(
            "KVAZAR_WEB_IP_AUTHORITY", nginx["environment"]["KVAZAR_WEB_AUTHORITY"]
        ),
        "KVAZAR_WEB_API_SUBNET": network["subnet"],
        **{
            f"KVAZAR_WEB_{key}": nginx["environment"][f"KVAZAR_WEB_{key}"]
            for key in (
                "AUTHORITY",
                "BIND_ADDRESS",
                "HTTPS_PORT",
                "LAN_CIDR",
                "BACKEND_IP",
                "PROXY_IP",
            )
        },
    }
    if any(
        not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_./:-]*", value)
        for value in values.values()
    ):
        raise InstallError("Unsupported values in the managed web settings")
    return "".join(f"{key}={value}\n" for key, value in values.items())


def compose_layout(config: dict[str, Any]) -> dict[str, Any]:
    layout = deepcopy(config)
    for definition in layout["services"].values():
        definition.pop("image", None)
        definition.pop("build", None)
    backend, nginx = (layout["services"][name] for name in ("backend", "nginx"))
    backend["environment"].pop("KVAZAR_WEB_IP_ORIGIN", None)
    backend["environment"].pop("KVAZAR_WEB_HTTP_PORT", None)
    backend["environment"].pop("KVAZAR_WEB_BIND_ADDRESS", None)
    nginx["environment"].pop("KVAZAR_WEB_HTTP_PORT", None)
    nginx["environment"].pop("KVAZAR_WEB_IP_AUTHORITY", None)
    if nginx.get("entrypoint") in (None, web.NGINX_ENTRYPOINT):
        nginx.pop("entrypoint", None)
    if "NGINX_ENVSUBST_FILTER" in nginx["environment"]:
        nginx["environment"].pop("NGINX_ENVSUBST_FILTER")
    volumes = layout["services"]["nginx"]["volumes"]
    layout["services"]["nginx"]["volumes"] = [
        volume
        for volume in volumes
        if volume["target"] not in {PUBLIC, web.LISTENERS}
        and (volume["target"] != web.TLS or nginx["environment"].get("KVAZAR_WEB_HTTPS_PORT"))
    ]
    for volume in layout["services"]["nginx"]["volumes"]:
        if volume["target"] in {web.TEMPLATE, web.TLS}:
            volume["source"] = volume["target"]
            volume.setdefault("bind", {})["create_host_path"] = False
    return layout


def stage_web(current: Path, source: Path, *, ca: Path | None = None) -> Path:
    compose = source / "deploy/compose"
    old = compose_config(current)
    unit = source / "deploy/systemd" / web.UNIT
    if file_sha256(unit) != file_sha256(current / web.UNIT):
        raise InstallError("Live update requires the same web lifecycle unit")
    env_file = compose / ".env"
    write_atomic(env_file, inherited_env(old))
    new = web.release_config(compose, current)
    if web_runtime.endpoints(new) != web_runtime.endpoints(old) or compose_layout(
        new
    ) != compose_layout(old):
        raise InstallError(
            "The candidate Compose deployment changes the installed LAN or persistence layout"
        )
    command = (
        *web_runtime.DOCKER,
        "compose",
        "--env-file",
        str(env_file),
        "-f",
        str(compose / "compose.yml"),
    )
    web_runtime.command(*command, "build", "backend", timeout=1800)
    web_runtime.command(*command, "pull", "nginx", timeout=300)
    web.freeze_images(new)
    active_ca = panel_ca(current, ca)
    return Store(web.WEB_ROOT / "deployment").stage(
        lambda directory: web.stage_release(
            compose, directory, new, unit, ca=active_ca, tls=tls_source(old)
        )
    )


def tls_source(config: dict[str, Any]) -> Path | None:
    return next(
        (
            Path(volume["source"])
            for volume in config["services"]["nginx"]["volumes"]
            if volume["target"] == web.TLS
        ),
        None,
    )


def panel_ca(directory: Path, fallback: Path | None) -> Path | None:
    selected = directory / "public" / CA_NAME
    if selected.exists(follow_symlinks=False):
        verify_path(selected, mode=0o644)
        return selected
    return fallback


def gateway_health(runtime: Runtime) -> tuple[str, bytes, bytes]:
    mode, enrollment = runtime.gateway.read()
    current = runtime.current_bytes()
    xray = b"0"
    if current is not None:
        if current != runtime.verified_bytes() or not runtime.ready_now():
            raise InstallError("The current Xray generation is not verified")
        xray = runtime.observe_unit(runtime.xray_unit(), "--property=MainPID", "--value").strip()
        if not xray.isdigit() or xray == b"0":
            raise InstallError("Could not verify the current Xray process")
    elif not runtime.verified_stopped():
        raise InstallError("The current proxy runtime cannot be verified stopped")
    if mode == "GATEWAY" and (
        not isinstance(enrollment, LanEnrollment)
        or current is None
        or runtime.gateway.protection(True) != "intercepting"
        or not forwarding(enrollment.interface)
    ):
        raise InstallError("Live GATEWAY update requires verified LAN interception and forwarding")
    dhcp = DHCP(runtime)
    dhcp_pid = b"0"
    if dhcp.intent.exists(follow_symlinks=False):
        settings = dhcp.intent_settings()
        enrolled = dhcp.enrollment()
        if not dhcp.active():
            raise InstallError("The configured DHCPv4 service is not active")
        dhcp_pid = dhcp.wait_for_listener()
        dhcp.require_lan_dns(settings, enrolled)
    elif dhcp.active():
        raise InstallError("DHCPv4 is active without owned intent")
    if (
        isinstance(enrollment, LanEnrollment)
        and configured_lan_dns(current)
        and not runtime.lan_dns_ready(enrollment, current)
    ):
        raise InstallError("The configured LAN DNS listener is not ready")
    return mode, xray, dhcp_pid


def candidate_runtime(runtime: Runtime, app: Path) -> None:
    current = runtime.current_bytes()
    if current is None:
        return
    mode, enrollment = runtime.gateway.read()
    result = invoke(
        str(app / "venv/bin/python"),
        "-I",
        "-B",
        "-m",
        "kvazar_agent",
        "_worker",
        user="kvazar-agent",
        timeout=25,
        payload=canonical(
            {
                "command": "plan",
                "validate": True,
                "staged": False,
                "transparent": mode == "GATEWAY",
                "lan_dns": enrollment.address
                if isinstance(enrollment, LanEnrollment) and enrollment.dns_guard
                else None,
            }
        ),
    )
    if result.returncode or canonical(json.loads(result.stdout)["result"].get("config")) != current:
        raise InstallError(
            "The candidate does not reproduce the verified running Xray configuration"
        )


def panel_health(directory: Path, ca: Path | None) -> str:
    config = compose_config(directory)
    _, uid, gid = web_runtime.deployment_settings(config)
    try:
        endpoints = web_runtime.endpoints(config)
    except ValueError as error:
        raise InstallError(str(error)) from None
    if any(origin.startswith("https:") for origin, _, _ in endpoints):
        ca = panel_ca(directory, ca)
        if ca is not None:
            verify_path(ca)
    web_runtime.verify_socket(directory, uid, gid, 5)
    compose = web_runtime.project_command(directory, config["name"])
    for service, definition in config["services"].items():
        identifier = web_runtime.command(
            *compose, "ps", "-q", "--status", "running", service
        ).strip()
        if not re.fullmatch(r"[a-f0-9]{12,64}", identifier):
            raise InstallError(f"Could not identify the running {service} container")
        image = web_runtime.command(
            *web_runtime.DOCKER, "inspect", "--format", "{{.Image}}", "--", identifier
        ).strip()
        if image != "sha256:" + definition["image"].rpartition(":")[2]:
            raise InstallError(f"The running {service} is not using the selected image")
    states = {
        wait_for_panel(origin, ca, authority=authority, resolve=resolve)
        for origin, authority, resolve in endpoints
    }
    if len(states) != 1:
        raise InstallError("Panel listeners reported different setup states")
    web_runtime.command(
        *compose,
        "exec",
        "-T",
        "backend",
        "python",
        "-c",
        "from backend.protocol import UNIX_SOCKET,native_call; "
        "assert isinstance(native_call(UNIX_SOCKET,'app-update','capabilities.list',{},False),list)",
        timeout=15,
    )
    return states.pop()


def managed_links(paths: Paths) -> None:
    expected = {
        **{name: paths.app.pointer / "current" / "units" / name for name in API_UNITS},
        web.UNIT: web.WEB_ROOT / "deployment/selection/current" / web.UNIT,
    }
    for name, template in expected.items():
        path = api.UNIT_DIR / name
        if not path.is_symlink() or path.lstat().st_uid != 0 or path.readlink() != template:
            raise InstallError(f"Unexpected installed service link ({name})")
        api.verify_loaded(name, template, allow_missing=False)


def units_ready(paths: Paths, runtime: Runtime, *, management_up: bool = True) -> None:
    runtime.units_safe()
    managed_links(paths)
    if not management_up:
        return
    for name in (web.UNIT, API_UNITS[0]):
        if host.query("/usr/bin/systemctl", "is-active", "--quiet", name)[0]:
            raise InstallError(f"The managed deployment must be active ({name})")
