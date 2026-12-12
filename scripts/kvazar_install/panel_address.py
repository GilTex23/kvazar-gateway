"""Stage and verify changes to the managed panel address and its TLS material."""

import ipaddress
import json
import re
import secrets
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from agent.kvazar_agent import local_dns
from agent.kvazar_agent.management import Controller
from agent.kvazar_agent.management_journal import APIError, Journal, generation
from agent.kvazar_agent.runtime import locked
from deploy.compose import web_runtime

from . import managed_update, update_runtime, web
from .artifacts import InstallError
from .managed_update import LoadSettings, Release, Selection, Update, load, lock, save
from .native import Paths, check_managed_root, safe_roots
from .panel_tls import fingerprint, issue, make_ca, verify_tls
from .storage import present, read_small, sync_dir, verify_path, write_atomic
from .web_ca import CA_NAME, PUBLIC, publish


def protected_file(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise InstallError("Use an absolute path to the root-protected panel input")
    for parent in reversed(path.parents):
        verify_path(parent, directory=True)
    verify_path(path)


@dataclass(frozen=True)
class Address:
    hostname: str | None
    ip: str
    port: int | None
    http_port: int | None = None

    @classmethod
    def read(cls, path: Path) -> "Address":
        protected_file(path)
        wanted = {"KVAZAR_WEB_HOSTNAME", "KVAZAR_WEB_BIND_ADDRESS", "KVAZAR_WEB_HTTPS_PORT"}
        http_key = "KVAZAR_WEB_HTTP_PORT"
        values = {}
        for line in read_small(path).splitlines():
            key, _, value = line.partition("=")
            if key not in wanted and key != http_key:
                continue
            if key in values or not re.fullmatch(r"[A-Za-z0-9.-]*", value):
                raise InstallError(f"Invalid or repeated {key} in the panel environment file")
            values[key] = value
        if not wanted <= values.keys():
            raise InstallError(
                "Set KVAZAR_WEB_HOSTNAME, KVAZAR_WEB_BIND_ADDRESS and KVAZAR_WEB_HTTPS_PORT"
            )
        name, ip, port = (
            values[key]
            for key in ("KVAZAR_WEB_HOSTNAME", "KVAZAR_WEB_BIND_ADDRESS", "KVAZAR_WEB_HTTPS_PORT")
        )
        http = values.get(http_key, "")
        if port == http or any(
            value and (not re.fullmatch(r"[1-9][0-9]{0,4}", value) or int(value) > 65535)
            for value in (port, http)
        ):
            raise InstallError(
                "Configure at least one valid listener port. Enabled ports must differ"
            )
        return cls(
            local_dns.hostname(name) if name else None,
            str(ipaddress.IPv4Address(ip)),
            int(port) if port else None,
            int(http) if http else None,
        )

    def authority(self, host: str) -> str:
        return host if self.port == 443 else f"{host}:{self.port}"

    def configure(self, config: dict[str, object]) -> None:
        services = config["services"]
        assert isinstance(services, dict)
        backend, nginx = (services[name]["environment"] for name in ("backend", "nginx"))
        if "KVAZAR_WEB_HTTP_PORT" not in backend:
            raise InstallError("Update the panel to a release with configurable listeners first")
        primary, alternate = self.authority(self.hostname or self.ip), self.authority(self.ip)
        if ipaddress.IPv4Address(self.ip) not in ipaddress.IPv4Network(
            nginx["KVAZAR_WEB_LAN_CIDR"]
        ):
            raise InstallError("The candidate bind IP must be in the configured management LAN")
        backend.update(
            KVAZAR_WEB_ORIGIN=f"https://{primary}" if self.port else "",
            KVAZAR_WEB_IP_ORIGIN=f"https://{alternate}" if self.port else "",
            KVAZAR_WEB_HTTP_PORT=str(self.http_port or ""),
            KVAZAR_WEB_BIND_ADDRESS=self.ip,
        )
        nginx.update(
            KVAZAR_WEB_AUTHORITY=primary if self.port else "",
            KVAZAR_WEB_IP_AUTHORITY=alternate if self.port else "",
            KVAZAR_WEB_BIND_ADDRESS=self.ip,
            KVAZAR_WEB_HTTPS_PORT=str(self.port or ""),
            KVAZAR_WEB_HTTP_PORT=str(self.http_port or ""),
        )

    def verify_listener(self, old_ip: str, *old_ports: str) -> None:
        links = json.loads(web_runtime.command("/usr/sbin/ip", "-j", "-4", "address", "show", "up"))
        if not any(
            item["local"] == self.ip for link in links for item in link.get("addr_info", [])
        ):
            raise InstallError("The candidate LAN IP is not assigned to an up interface")
        for port in (self.port, self.http_port):
            if port is None or (self.ip == old_ip and str(port) in old_ports):
                continue
            sockets = web_runtime.command("/usr/bin/ss", "-H", "-ltn", f"sport = :{port}")
            conflicts = {f"{addr}:{port}" for addr in (self.ip, "0.0.0.0", "*", "[::]")}
            if any(row.split()[3] in conflicts for row in sockets.splitlines()):
                raise InstallError(f"Panel port {port} conflicts with an existing socket")


def directory(name: str) -> Path:
    root = web.WEB_ROOT / name
    if not present(root):
        root.mkdir(mode=0o700)
        sync_dir(root.parent)
    verify_path(root, directory=True, mode=0o700)
    return root


def prepare_ca(custom: Path | None) -> None:
    check_managed_root(Paths().config, 0o750)
    verify_path(web.WEB_ROOT, directory=True)
    with lock(managed_update.UPDATE_LOCK):
        root = directory("ca-rotations")
        rotation = root / secrets.token_hex(12)
        with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as work:
            candidate = Path(work) / "rotation"
            candidate.mkdir(mode=0o700)
            if custom is None:
                ca = make_ca(candidate / "signer")
            else:
                protected_file(custom)
                ca = custom
            publish(candidate / "public", ca)
            public = candidate / "public" / CA_NAME
            if not present(public):
                raise InstallError("The new public CA is unavailable")
            sha256 = fingerprint(public)
            sync_dir(candidate)
            candidate.rename(rotation)
        sync_dir(rotation.parent)
        print(
            json.dumps(
                {
                    "rotation": rotation.name,
                    "public_ca": str(rotation / "public" / CA_NAME),
                    "sha256": sha256,
                }
            )
        )


def find_signer(ca: Path) -> Path:
    rotations = web.WEB_ROOT / "ca-rotations"
    matches = [web.WEB_ROOT / "signing"]
    if present(rotations):
        verify_path(rotations, directory=True, mode=0o700)
        matches.extend(
            path / "signer"
            for path in rotations.iterdir()
            if re.fullmatch(r"[a-f0-9]{24}", path.name)
        )
    expected = fingerprint(ca)
    for signer in matches:
        if present(signer):
            verify_path(signer, directory=True, mode=0o700)
            if fingerprint(signer / CA_NAME) == expected:
                return signer
    raise InstallError(
        "No signing key for the current CA. Supply an externally signed certificate and key or prepare an explicit CA rotation"
    )


def prepare_tls(
    address: Address,
    current: Path | None,
    ca: Path | None,
    rotation: str | None,
    cert: Path | None,
    key: Path | None,
) -> tuple[Path, Path]:
    if (cert is None) != (key is None):
        raise InstallError("Supply both --certificate and --private-key for custom TLS")
    if rotation is not None:
        if not re.fullmatch(r"[a-f0-9]{24}", rotation):
            raise InstallError("Invalid prepared CA rotation ID")
        ca = web.WEB_ROOT / "ca-rotations" / rotation / "public" / CA_NAME
        protected_file(ca)
    if ca is None or not ca.is_file():
        raise InstallError(
            "Prepare a panel CA with --prepare-panel-ca and apply its rotation ID to enable HTTPS"
        )
    if current is not None and cert is None and rotation is None:
        try:
            verify_tls(current, ca, address.ip, address.hostname)
        except InstallError:
            pass
        else:
            return current, ca
    root = directory("certificates")
    target = root / secrets.token_hex(12)
    with tempfile.TemporaryDirectory(prefix=".prepare-", dir=root) as work:
        candidate = Path(work) / "tls"
        if cert is not None and key is not None:
            protected_file(cert)
            protected_file(key)
            verify_path(key, mode=0o600)
            candidate.mkdir(mode=0o700)
            write_atomic(candidate / "cert.pem", read_small(cert), mode=0o644)
            write_atomic(candidate / "key.pem", read_small(key))
            verify_tls(candidate, ca, address.ip, address.hostname)
        else:
            issue(candidate, find_signer(ca), address.ip, address.hostname)
        candidate.rename(target)
    sync_dir(target.parent)
    return target, ca


def sync_dns(manager: Update, config: dict[str, object]) -> None:
    (origin, _, _), *_ = web_runtime.endpoints(config)
    host = urlsplit(origin).hostname
    bind, _, _ = web_runtime.deployment_settings(config)
    desired = {host: bind} if host and host != bind else {}
    previous = local_dns.load(local_dns.PANEL)
    if previous == desired:
        return
    controller = Controller(
        manager.runtime, Journal(manager.runtime.path / "management", initialize=False)
    )
    journal = controller.journal
    intent = journal.snapshot()["generation"]
    backup = manager.runtime.verified_bytes() if intent else None

    def boundary(_phase: str) -> None:
        with journal.transaction() as db:
            journal.check_launch(db)

    local_dns.store(local_dns.PANEL, desired)
    try:
        if intent:
            candidate = controller.approved()
            if candidate is None:
                raise InstallError(
                    "Could not validate the current runtime with the new panel DNS record"
                )
            if candidate != backup or not controller.ready():
                manager.runtime.management_start(candidate, boundary, controller.approved)
            with journal.transaction() as db:
                journal.check_launch(db)
                db.execute("UPDATE meta SET generation=? WHERE id=1", (generation(candidate),))
    except (*managed_update.ERRORS, APIError) as error:
        local_dns.store(local_dns.PANEL, previous)
        if intent and (not backup or not controller.restore(backup, boundary)):
            controller.cleanup()
        if isinstance(error, APIError):
            raise InstallError(
                "Panel DNS activation was interrupted by a native operation"
            ) from None
        raise


def activate(manager: Update, selection: Selection, ca: Path | None) -> None:
    current = manager.web.releases / selection.current.web
    old = manager.web.releases / selection.previous.web if selection.previous else None
    web.systemctl("stop", web.UNIT)
    manager.web.select(current, old)
    web.systemctl("daemon-reload")
    web.systemctl("start", web.UNIT)
    update_runtime.panel_health(current, ca)
    try:
        sync_dns(manager, update_runtime.compose_config(current))
    except APIError:
        raise InstallError("Could not reconcile the managed panel DNS record") from None
    save(manager.state, asdict(selection))


def switch(manager: Update, state: Selection, target: Release, ca: Path | None) -> None:
    save(
        manager.paths.config / "panel-address-history.json",
        {
            "previous": asdict(state.current),
            "current": asdict(target),
        },
    )
    save(manager.state, asdict(replace(state, pending=target)))
    try:
        activate(manager, Selection(target, state.previous), ca)
    except managed_update.ERRORS as error:
        try:
            activate(manager, state, ca)
        except managed_update.ERRORS:
            raise InstallError(
                "Panel address recovery could not be verified. Run sudo kvazar-gateway rollback"
            ) from None
        raise InstallError(
            f"Panel address change failed. The previous endpoint was verified. {error}"
        ) from None


def current_selection(manager: Update) -> Selection:
    state = Selection.read(manager.state)
    if state.pending:
        raise InstallError(
            "Run sudo kvazar-gateway rollback to recover the interrupted deployment first"
        )
    manager.check_selection(state)
    update_runtime.units_ready(manager.paths, manager.runtime)
    update_runtime.stopped_provisioning(manager.runtime)
    update_runtime.check_images(manager.web.releases / state.current.web)
    return state


def apply(env: Path, rotation: str | None, cert: Path | None, key: Path | None) -> None:
    address = Address.read(env)
    paths = Paths()
    safe_roots(paths)
    with lock(managed_update.UPDATE_LOCK), locked(), lock(web.WEB_LOCK):
        manager = Update(paths)
        state = current_selection(manager)
        settings = LoadSettings(manager.settings)
        current = manager.web.releases / state.current.web
        config = update_runtime.compose_config(current)
        old = config["services"]["nginx"]["environment"]
        address.verify_listener(
            old["KVAZAR_WEB_BIND_ADDRESS"],
            old.get("KVAZAR_WEB_HTTPS_PORT", ""),
            old.get("KVAZAR_WEB_HTTP_PORT", ""),
        )
        address.configure(config)
        web_runtime.endpoints(config)
        tls = ca = None
        mounts = config["services"]["nginx"]["volumes"]
        if address.port:
            tls, ca = prepare_tls(
                address,
                update_runtime.tls_source(config),
                update_runtime.panel_ca(current, settings.ca),
                rotation,
                cert,
                key,
            )
            mounts[:] = [volume for volume in mounts if volume["target"] not in {web.TLS, PUBLIC}]
            mounts.extend(
                {"type": "bind", "target": path, "source": path, "read_only": True}
                for path in (web.TLS, PUBLIC)
            )
        elif any(item is not None for item in (rotation, cert, key)):
            raise InstallError("TLS inputs require an enabled HTTPS listener")
        if address.http_port:
            print("HTTP sends passwords and session data in cleartext. Use only a trusted LAN.")
        release = manager.web.stage(
            lambda out: web.stage_release(current, out, config, current / web.UNIT, ca=ca, tls=tls)
        )
        target = replace(state.current, web=release.name)
        switch(manager, state, target, settings.ca)
        manager.report(
            "panel_address_updated",
            state.current.revision,
            target.revision,
            installed_revision=target.revision,
            endpoints=[item[0] for item in web_runtime.endpoints(config)],
        )


def rollback() -> None:
    paths = Paths()
    safe_roots(paths)
    with lock(managed_update.UPDATE_LOCK), locked(), lock(web.WEB_LOCK):
        manager = Update(paths)
        state = current_selection(manager)
        settings = LoadSettings(manager.settings)
        record = paths.config / "panel-address-history.json"
        if not present(record):
            raise InstallError("There is no saved panel address to restore")
        history = load(record)
        previous = Release(**history["previous"])
        if Release(**history["current"]) != state.current or (previous.app, previous.revision) != (
            state.current.app,
            state.current.revision,
        ):
            raise InstallError("The saved panel address belongs to a different app selection")
        candidate = update_runtime.compose_config(manager.web.releases / previous.web)
        web_runtime.endpoints(candidate)
        update_runtime.check_images(manager.web.releases / previous.web)
        switch(manager, state, previous, settings.ca)
        manager.report(
            "panel_address_restored",
            previous.revision,
            previous.revision,
            installed_revision=previous.revision,
        )
