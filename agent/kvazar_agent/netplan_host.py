"""Durable, reversible IPv4 preparation for the managed DHCPv4 workflow."""

import copy
import ipaddress
import itertools
import os
import re
import stat
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from . import dhcpv4
from .gateway import IP, LanEnrollment, rows
from .model import GatewayError, Object, atomic, canonical, digest, obj, strict_json, sync_directory
from .runtime import NETPLAN_BOOT, NETPLAN_SERVICE, NETPLAN_TIMER, Runtime, invoke

NETPLAN = "/usr/sbin/netplan"
RESOLVECTL = "/usr/bin/resolvectl"
OVERLAY = Path("/etc/netplan/99-zz-kvazar-dhcpv4.yaml")
CONFIRM_SECONDS = 180
OWNER_UID = 0
PENDING = {"QUEUED", "APPLYING", "AWAITING_CONFIRMATION", "ROLLING_BACK", "VERIFYING_RECOVERY"}


def checked(*args: str, payload: bytes | None = None, timeout: int = 15) -> bytes:
    result = invoke(*args, payload=payload, timeout=timeout)
    if result.returncode or len(result.stdout) > 512 * 1024:
        raise GatewayError("Host network check failed")
    return result.stdout


def netplan() -> Object:
    # Netplan provides PyYAML for the system interpreter. The native venv stays isolated.
    data = checked(NETPLAN, "get")
    decoded = checked(
        "/usr/bin/python3",
        "-IBc",
        "import json,sys,yaml; print(json.dumps(yaml.safe_load(sys.stdin.buffer)))",
        payload=data,
    )
    return obj(strict_json(decoded.decode("utf-8")))


def boot_id() -> str:
    return Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()


def read_link(interface: str | None = None, *, require_dhcp: bool = False) -> Object:
    routes = rows(IP, "-j", "-4", "route", "show", "default")
    if len(routes) != 1 or not routes[0].get("gateway") or not routes[0].get("dev"):
        raise GatewayError("Expected one IPv4 default route via the LAN")
    route = routes[0]
    interface = interface or route["dev"]
    if route["dev"] != interface or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,14}", interface):
        raise GatewayError("Select the interface carrying the IPv4 default route")
    link = rows(IP, "-j", "address", "show", "dev", interface)
    addresses = [
        a
        for item in link
        for a in item.get("addr_info", [])
        if a.get("family") == "inet" and a.get("scope") == "global"
    ]
    if (
        len(link) != 1
        or link[0].get("link_type") != "ether"
        or link[0].get("master")
        or not {"UP", "LOWER_UP"} <= set(link[0].get("flags", []))
        or "linkdown" in route.get("flags", [])
        or len(addresses) != 1
    ):
        raise GatewayError("Expected one global IPv4 address on a standalone Ethernet interface")
    address = addresses[0]
    dns = checked(RESOLVECTL, "dns", interface).decode("utf-8").strip().partition(": ")[2]
    resolvers = [str(ipaddress.ip_address(value.split("%", 1)[0])) for value in dns.split()]
    dynamic = route.get("protocol") == "dhcp" or address.get("dynamic") is True
    index = link[0].get("ifindex")
    if type(index) is int and index > 0:
        lease = Path("/run/systemd/netif/leases") / str(index)
        with suppress(FileNotFoundError):
            dynamic = (
                dynamic
                or f"ADDRESS={address['local']}" in lease.read_text(encoding="utf-8").splitlines()
            )
    if require_dhcp:
        local = ipaddress.IPv4Interface(f"{address['local']}/{address['prefixlen']}")
        gateway = ipaddress.IPv4Address(route["gateway"])
        if (
            not dynamic
            or address.get("valid_life_time", 0) <= 0
            or address.get("deprecated")
            or gateway == local.ip
            or str(local.ip) in resolvers
            or gateway not in local.network
            or not any(
                not (server.is_unspecified or server.is_loopback or server.is_multicast)
                for server in map(ipaddress.ip_address, resolvers)
            )
        ):
            raise GatewayError("DHCPv4 lease, default route or link DNS is unverified")
    return {
        "interface": interface,
        "address": address["local"],
        "prefix": address["prefixlen"],
        "gateway": route["gateway"],
        "dns": resolvers,
        "dynamic": dynamic,
    }


def check_values(values: Object) -> None:
    address = ipaddress.IPv4Interface(f"{values['address']}/{values['prefix']}")
    gateway = ipaddress.IPv4Address(values["gateway"])
    forbidden = {
        address.network.network_address,
        address.network.broadcast_address,
        gateway,
        address.ip,
    }
    managed = "pool_start" in values or "pool_end" in values
    invalid_pool = False
    if managed:
        first, last = map(ipaddress.IPv4Address, (values["pool_start"], values["pool_end"]))
        invalid_pool = (
            any(value not in address.network for value in (first, last))
            or not 0 <= int(last) - int(first) < 4096
            or any(first <= value <= last for value in forbidden)
        )
    dns = [ipaddress.IPv4Address(value) for value in values["dns"]]
    if (
        not 8 <= address.network.prefixlen <= 29
        or address.ip == gateway
        or address.ip in (address.network.network_address, address.network.broadcast_address)
        or gateway not in address.network
        or gateway in (address.network.network_address, address.network.broadcast_address)
        or invalid_pool
        or not 1 <= len(dns) <= 3
        or len(dns) != len(set(dns))
        or any(
            value == address.ip or value.is_unspecified or value.is_loopback or value.is_multicast
            for value in dns
        )
    ):
        raise GatewayError("Invalid static IPv4 values or DHCP pool")


def proposal(current: Object) -> Object:
    address = ipaddress.IPv4Interface(f"{current['address']}/{current['prefix']}")
    excluded = sorted(
        {
            int(address.network.network_address),
            int(address.network.broadcast_address),
            int(address.ip),
            int(ipaddress.IPv4Address(current["gateway"])),
        }
    )
    start, end = max(itertools.pairwise(excluded), key=lambda pair: pair[1] - pair[0])
    return {
        **{key: current[key] for key in ("interface", "address", "prefix")},
        "gateway": current["gateway"] if current["gateway"] != current["address"] else "",
        "dns": [
            value for value in current["dns"] if ":" not in value and value != current["address"]
        ][:3],
        "pool_start": str(ipaddress.IPv4Address(start + 1)),
        "pool_end": str(ipaddress.IPv4Address(min(end - 1, start + 64))),
    }


def overlay_values(values: Object) -> Object:
    return {
        "dhcp4": False,
        "addresses": [f"{values['address']}/{values['prefix']}"],
        "routes": [{"to": "0.0.0.0/0", "via": values["gateway"]}],
        "nameservers": {"addresses": values["dns"]},
    }


class Preparation:
    def __init__(self, runtime: Runtime, overlay: Path = OVERLAY) -> None:
        self.runtime = runtime
        self.path = runtime.path / "netplan-preparation.json"
        self.overlay = overlay

    def read(self) -> Object:
        if not self.path.exists(follow_symlinks=False):
            return {"state": "IDLE"}
        info = self.path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != OWNER_UID
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 8192
        ):
            raise GatewayError("Unsafe Netplan preparation record")
        return obj(strict_json(self.path.read_text(encoding="utf-8")))

    def save(self, data: Object, state: str, **fields: object) -> None:
        data.update(fields, state=state)
        atomic(self.path, canonical(data))

    def supported(self) -> bool:
        return Path("/etc/armbian-release").is_file() and all(
            Path(path).is_file() for path in (NETPLAN, RESOLVECTL)
        )

    def link(self, interface: str | None) -> Object:
        current = read_link(interface)
        network = obj(netplan()["network"])
        link = obj(obj(network.get("ethernets")).get(current["interface"]))
        if (
            link.get("renderer", network.get("renderer", "networkd")) != "networkd"
            or not self.networkd_active()
        ):
            raise GatewayError("Unsupported host network manager")
        current["dynamic"] = current["dynamic"] or link.get("dhcp4") is True
        return current

    def host_path(self, enrollment: LanEnrollment | None) -> Object | None:
        if not self.supported():
            return None
        try:
            current = self.link(enrollment.interface if enrollment else None)
            state = self.read()
            reasons = []
            if current["dynamic"]:
                reasons.append("HOST_USES_DHCP")
            if current["gateway"] == current["address"]:
                reasons.append("SELF_GATEWAY")
            if current["address"] in current["dns"]:
                reasons.append("SELF_DNS")
            if not any(":" not in v for v in current["dns"]):
                reasons.append("HOST_DNS_UNVERIFIED")
            if state["state"] in PENDING:
                reasons.append("HOST_PREPARATION_PENDING")
            if state["state"] == "COMMITTED":
                self.verify(state)
            elif not current["dynamic"]:
                # Require an explicit persistent configuration matching live IPv4.
                link = netplan()["network"]["ethernets"][current["interface"]]
                if (
                    f"{current['address']}/{current['prefix']}" not in link.get("addresses", [])
                    or not any(
                        r.get("to") in {"default", "0.0.0.0/0"}
                        and r.get("via") == current["gateway"]
                        for r in link.get("routes", [])
                    )
                    or [v for v in link.get("nameservers", {}).get("addresses", []) if ":" not in v]
                    != [v for v in current["dns"] if ":" not in v]
                ):
                    reasons.append("HOST_CONFIG_UNVERIFIED")
            if enrollment is None or (
                current["address"],
                current["gateway"],
                current["prefix"],
            ) != (
                enrollment.address,
                enrollment.upstream,
                ipaddress.IPv4Network(enrollment.lan).prefixlen,
            ):
                reasons.append("UPSTREAM_UNVERIFIED")
            if enrollment is not None and not reasons:
                self.runtime.gateway.check_environment()
                check_values({**current, "dns": [v for v in current["dns"] if ":" not in v]})
            return {
                **current,
                "source": "DHCP" if current["dynamic"] else "STATIC" if not reasons else "UNKNOWN",
                "cutover_allowed": not reasons,
                "reasons": reasons,
            }
        except (OSError, GatewayError, KeyError, ValueError, TypeError):
            return None

    def require_static_for_dhcp(self, interface: str) -> None:
        if self.read()["state"] in PENDING or (
            self.supported() and self.link(interface)["dynamic"]
        ):
            raise dhcpv4.DHCPHostPreparationRequired("Complete host IPv4 preparation first")

    def status(self, interface: str | None) -> Object:
        data = self.read()
        result = {key: data.get(key) for key in ("state", "values", "expires_at", "error")}
        result["error"] = data.get("recovery_error") or result["error"]
        # Older records marked recovery complete as soon as Netplan exited.
        legacy_rollback = data["state"] == "ROLLED_BACK" and not data.get("recovery_verified")
        if legacy_rollback:
            result.update(state="VERIFYING_RECOVERY", error="HOST_RECOVERY_UNVERIFIED")
        if not self.supported():
            return {**result, "available": False}
        if legacy_rollback:
            try:
                self.recovery_link(data)
            except (GatewayError, OSError, ValueError):
                pass
            else:
                result.update(state="ROLLED_BACK", error=data.get("error"))
        try:
            current = self.link(interface)
            return {**result, "available": True, "current": current, "proposed": proposal(current)}
        except (GatewayError, OSError, ValueError):
            return {
                **result,
                "available": True,
                "error": result["error"] or "HOST_NETWORK_UNVERIFIED",
            }

    def networkd_active(self) -> bool:
        return (
            self.runtime.control(
                "is-active", "--quiet", "systemd-networkd.service", check=False
            ).returncode
            == 0
        )

    def eligibility(self, values: Object) -> Object:
        if not self.supported() or not self.networkd_active():
            raise GatewayError("Armbian Netplan and systemd-networkd are required")
        dhcp = dhcpv4.DHCP(self.runtime)
        if dhcp.active() or dhcp.intent.exists(follow_symlinks=False):
            raise GatewayError("Stop Kvazar DHCPv4 before changing the host network")
        check_values(values)
        current = self.link(values["interface"])
        if "pool_start" not in values and (
            current["prefix"] != values["prefix"]
            or current["gateway"] not in (current["address"], values["gateway"])
        ):
            raise GatewayError("Keep the verified upstream and IPv4 prefix")
        _, lan = self.runtime.gateway.read()
        if lan is not None and (
            not isinstance(lan, LanEnrollment)
            or (values["interface"], values["address"], values["prefix"], values["gateway"])
            != (lan.interface, lan.address, ipaddress.IPv4Network(lan.lan).prefixlen, lan.upstream)
        ):
            raise GatewayError("Keep the enrolled LAN address and route or return to DIRECT first")
        if values["address"] != current["address"]:
            raise GatewayError("Keep the observed IPv4 address for the managed HTTPS listener")
        return current

    def plan(self, values: Object) -> Object:
        current = self.eligibility(values)
        info = self.overlay.parent.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != OWNER_UID
            or info.st_mode & 0o022
            or self.overlay.exists(follow_symlinks=False)
        ):
            raise GatewayError("Conflicting Netplan overlay or directory")
        base = netplan()
        network = obj(base.get("network"))
        link = obj(obj(network.get("ethernets")).get(values["interface"]))
        if (
            link.get("renderer", network.get("renderer", "networkd")) != "networkd"
            or link.get("dhcp4") is not True
            or not current["dynamic"]
            or {"match", "set-name", "gateway4", "routing-policy"} & link.keys()
            or any(":" not in address for address in link.get("addresses", []))
            or any(
                ":" not in route.get("via", route.get("to", "")) for route in link.get("routes", [])
            )
            or any(
                ":" not in address for address in link.get("nameservers", {}).get("addresses", [])
            )
        ):
            raise GatewayError("Expected an IPv4 DHCP-only Netplan definition on the selected link")
        return {"current": current, "values": values, "baseline": digest(base)}

    def queue(
        self, plan: Object, operation: str, *, boundary: Callable[[], None] = lambda: None
    ) -> Object:
        state = self.read()
        if state.get("operation") == operation:
            return state
        if (
            state["state"] not in {"IDLE", "ROLLED_BACK", "FAILED"}
            or self.plan(plan["values"]) != plan
        ):
            raise GatewayError("Host network or preparation changed")
        boundary()
        self.arm_recovery()
        boundary()
        data = {**plan, "boot": boot_id(), "operation": operation}
        self.save(data, "QUEUED")
        self.kick()
        return data

    def kick(self) -> None:
        # A transient start failure leaves the durable intent for the armed timer.
        with suppress(GatewayError):
            self.runtime.control("start", "--no-block", NETPLAN_SERVICE, check=False)

    def arm_recovery(self) -> None:
        for unit in (NETPLAN_BOOT, NETPLAN_SERVICE, NETPLAN_TIMER):
            if not self.runtime.managed_unit(unit) or not self.runtime.loaded_unit_owned(unit):
                raise GatewayError("The registered Netplan recovery units are required")
        self.runtime.control("enable", NETPLAN_BOOT)
        self.runtime.control("enable", "--now", NETPLAN_TIMER)
        self.runtime.control("is-enabled", "--quiet", NETPLAN_BOOT)
        self.runtime.control("is-active", "--quiet", NETPLAN_TIMER)

    def overlay_bytes(self, values: Object) -> bytes:
        return (
            canonical(
                {
                    "network": {
                        "version": 2,
                        "ethernets": {values["interface"]: overlay_values(values)},
                    }
                }
            )
            + b"\n"
        )

    def staging_path(self, data: Object) -> Path:
        operation = data["operation"]
        if not isinstance(operation, str) or not re.fullmatch(r"[a-f0-9]{32}", operation):
            raise GatewayError("Invalid Netplan preparation identifier")
        return self.overlay.with_name(f".kvazar-netplan-{operation}")

    def publish_overlay(self, data: Object) -> None:
        pending = self.staging_path(data)
        # A named staging file lets recovery handle an interruption after link().
        with pending.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(self.overlay_bytes(data["values"]))
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(pending, self.overlay)
        finally:
            pending.unlink()
        sync_directory(self.overlay.parent)

    def owned_overlay(self, data: Object) -> bool:
        if not self.overlay.exists(follow_symlinks=False):
            return False
        info = self.overlay.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != OWNER_UID
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 8192
            or self.overlay.read_bytes() != self.overlay_bytes(data["values"])
        ):
            raise GatewayError("Conflicting Netplan file ownership or content")
        return True

    def verify(self, data: Object) -> None:
        values = data["values"]
        current = self.link(values["interface"])
        if (
            not self.owned_overlay(data)
            or digest(netplan()) != data["merged"]
            or current["dynamic"]
            or any(
                current[key] != values[key] for key in ("interface", "address", "prefix", "gateway")
            )
            or [value for value in current["dns"] if ":" not in value] != values["dns"]
        ):
            raise GatewayError("Static IPv4 address, route or DNS readback failed")

    def confirm(self, operation: str, *, boundary: Callable[[], None] = lambda: None) -> Object:
        data = self.read()
        if (
            data["state"] != "AWAITING_CONFIRMATION"
            or data["boot"] != boot_id()
            or time.monotonic() >= data["deadline"]
        ):
            raise GatewayError("The host preparation is outside its confirmation window")
        self.eligibility(data["values"])
        self.verify(data)
        boundary()
        if time.monotonic() >= data["deadline"]:
            raise GatewayError("The host preparation is outside its confirmation window")
        self.save(data, "COMMITTED", operation=operation, expires_at=None)
        return data

    def restore(self, operation: str, *, boundary: Callable[[], None] = lambda: None) -> Object:
        data = self.read()
        if data["state"] not in {"AWAITING_CONFIRMATION", "COMMITTED"}:
            raise GatewayError("There is no static IPv4 preparation to restore")
        self.eligibility(data["values"])
        boundary()
        self.arm_recovery()
        boundary()
        self.save(data, "ROLLING_BACK", operation=operation, boot=boot_id(), expires_at=None)
        self.kick()
        return data

    def rollback(self, data: Object, *, live: bool) -> None:
        self.save(data, "ROLLING_BACK")
        try:
            pending = self.staging_path(data)
            pending.unlink(missing_ok=True)
            if self.owned_overlay(data):
                self.overlay.unlink()
                sync_directory(self.overlay.parent)
            checked(NETPLAN, "apply" if live else "generate", timeout=35)
        except (GatewayError, OSError):
            self.save(data, "ROLLING_BACK", error="HOST_ROLLBACK_FAILED")
            raise
        if data.get("error") == "HOST_ROLLBACK_FAILED":
            data.pop("error")
        self.save(data, "VERIFYING_RECOVERY", expires_at=None)
        if live:
            self.check_recovery(data)

    def recovery_link(self, data: Object) -> Object:
        if not self.networkd_active() or self.overlay.exists(follow_symlinks=False):
            raise GatewayError("The original Netplan configuration is not active")
        return read_link(data["values"]["interface"], require_dhcp=True)

    def check_recovery(self, data: Object) -> None:
        try:
            self.recovery_link(data)
        except (GatewayError, OSError, ValueError):
            if data.get("recovery_error") != "HOST_RECOVERY_UNVERIFIED":
                self.save(data, data["state"], recovery_error="HOST_RECOVERY_UNVERIFIED")
        else:
            data.pop("recovery_error", None)
            self.save(data, "ROLLED_BACK", recovery_verified=True)

    def wait_for_readback(self, data: Object) -> None:
        for _ in range(12):
            if time.monotonic() >= data["deadline"]:
                break
            try:
                self.verify(data)
            except (GatewayError, OSError, ValueError):
                time.sleep(1)
            else:
                if time.monotonic() < data["deadline"]:
                    return
                break
        raise GatewayError("Static IPv4 address, route or DNS readback failed")

    def service(self, *, boot: bool = False) -> None:
        data = self.read()
        state = data["state"]
        if state == "VERIFYING_RECOVERY" or (
            state == "ROLLED_BACK" and not data.get("recovery_verified")
        ):
            if not boot:
                self.check_recovery(data)
            return
        if state not in PENDING:
            return
        previous_boot = data["boot"] != boot_id()
        if boot and not previous_boot:
            return
        if (
            previous_boot
            or state in {"APPLYING", "ROLLING_BACK"}
            or (state == "AWAITING_CONFIRMATION" and time.monotonic() >= data["deadline"])
        ):
            self.rollback(data, live=not boot and self.networkd_active())
            return
        if state != "QUEUED":
            return
        try:
            expected_plan = {key: data[key] for key in ("current", "values", "baseline")}
            if self.plan(data["values"]) != expected_plan:
                raise GatewayError("Netplan changed after the plan was confirmed")
            if "pool_start" in data["values"] and not Path(dhcpv4.DNSMASQ).is_file():
                apt = ("/usr/bin/env", "DEBIAN_FRONTEND=noninteractive", "/usr/bin/apt-get")
                checked(*apt, "update", timeout=40)
                checked(
                    *apt, "-y", "--no-install-recommends", "install", "dnsmasq-base", timeout=65
                )
            original = netplan()
            if self.plan(data["values"]) != expected_plan or digest(original) != data["baseline"]:
                raise GatewayError("Netplan changed while preparing the package")
        except (GatewayError, OSError, ValueError):
            self.save(data, "FAILED", error="HOST_PREPARATION_FAILED")
            return
        values = data["values"]
        self.save(
            data,
            "APPLYING",
            deadline=time.monotonic() + CONFIRM_SECONDS,
            expires_at=int(time.time()) + CONFIRM_SECONDS,
        )
        try:
            self.publish_overlay(data)
            helper = copy.deepcopy(original)
            before = helper["network"]["ethernets"][values["interface"]]
            overlay = overlay_values(values)
            before["dhcp4"] = False
            for key in ("addresses", "routes"):
                before.setdefault(key, []).extend(overlay[key])
            before.setdefault("nameservers", {}).setdefault("addresses", []).extend(values["dns"])
            merged = netplan()
            data["merged"] = digest(merged)
            expected = helper["network"]["ethernets"][values["interface"]]
            actual = merged["network"]["ethernets"][values["interface"]]
            for link in (expected, actual):
                link.setdefault("dhcp4", False)
                # Netplan prints addresses grouped by family. Keep the order within each family.
                link["addresses"].sort(key=lambda address: ":" in address)
                link["nameservers"]["addresses"].sort(key=lambda address: ":" in address)
                for route in link["routes"]:
                    if route["to"] == "default":
                        route["to"] = "0.0.0.0/0" if ":" not in route["via"] else "::/0"
            if merged != helper:
                raise GatewayError(
                    "The Netplan overlay changes settings outside the reviewed IPv4 plan"
                )
            checked(NETPLAN, "apply", timeout=35)
            self.wait_for_readback(data)
        except (GatewayError, OSError, KeyError, TypeError, ValueError):
            data["error"] = "HOST_STATIC_VALIDATION_FAILED"
            self.rollback(data, live=True)
        else:
            self.save(data, "AWAITING_CONFIRMATION")
