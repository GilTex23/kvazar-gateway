import ipaddress
import re
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .model import (
    GatewayError,
    Object,
    arr,
    atomic,
    canonical,
    digest,
    obj,
    strict_json,
    sync_directory,
)

PORT = 12345
TABLE = "kvazar_stage5"
ROUTE_TABLE = "245"
RULE_PRIORITY = "10545"
PROTOCOL = "242"
MARK = "0x40000000"
DIRECT_MARK = "0x20000000"
NFT = "/usr/sbin/nft"
IP = "/usr/sbin/ip"


class LinkUnavailable(GatewayError):
    """An expected link prerequisite is temporarily absent."""


def command(*args: str, payload: str | None = None) -> bytes:
    from .runtime import invoke

    result = invoke(*args, payload=payload.encode("utf-8") if payload is not None else None)
    if result.returncode or len(result.stdout) > 1024**2:
        raise GatewayError(f"GATEWAY {Path(args[0]).name} operation failed")
    return result.stdout


def rows(*args: str) -> list[Object]:
    return [obj(row) for row in arr(strict_json(command(*args).decode("utf-8")))]


@dataclass(frozen=True)
class Enrollment:
    interface: str
    client: str
    mac: str
    lan: str
    token: str
    fingerprint: str | None = None

    def __post_init__(self) -> None:
        try:
            interface_ok = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", self.interface)
            mac_ok = re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", self.mac)
            client = ipaddress.IPv4Address(self.client)
            lan = ipaddress.IPv4Network(self.lan)
            if (
                not interface_ok
                or self.interface == "lo"
                or not mac_ok
                or int(self.mac[:2], 16) & 1
                or self.mac == "00:00:00:00:00:00"
                or not re.fullmatch(r"[0-9a-f]{32}", self.token)
                or str(client) != self.client
                or str(lan) != self.lan
                or (
                    self.fingerprint is not None
                    and not re.fullmatch(r"[0-9a-f]{64}", self.fingerprint)
                )
                or client not in lan
                or client in (lan.network_address, lan.broadcast_address)
                or client.is_loopback
                or client.is_multicast
                or client.is_link_local
                or client.is_unspecified
            ):
                raise ValueError
        except (TypeError, ValueError):
            raise GatewayError("Invalid single-client GATEWAY enrollment") from None

    def rules(self) -> str:
        table = f"inet {TABLE}"
        interface = f'iifname "{self.interface}"'
        client = f"{interface} ether saddr {self.mac}"
        return f"""create table {table}
add set {table} owner_{self.token} {{ type ipv4_addr; }}
add set {table} ready {{ type ipv4_addr; }}
add chain {table} capture
add chain {table} ingress {{ type filter hook prerouting priority -150; policy accept; }}
add chain {table} forward_guard {{ type filter hook forward priority -150; policy accept; }}
add chain {table} input_guard {{ type filter hook input priority -150; policy accept; }}
add rule {table} ingress {interface} ip saddr {self.client} ether saddr != {self.mac} jump capture
add rule {table} ingress {client} meta nfproto ipv4 jump capture
add rule {table} capture fib daddr type local return
add rule {table} capture ip daddr {{ {self.lan}, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255 }} return
add rule {table} capture ether saddr {self.mac} ip saddr @ready meta l4proto {{ tcp, udp }} tproxy ip to 127.0.0.1:{PORT} meta mark set meta mark | {MARK} accept
add rule {table} capture drop
add rule {table} forward_guard {client} meta nfproto ipv6 drop
add rule {table} forward_guard {interface} ip saddr {self.client} ip daddr != {self.lan} drop
add rule {table} forward_guard {client} ip daddr != {self.lan} drop
add rule {table} input_guard iifname != "lo" ip daddr 127.0.0.1 meta l4proto {{ tcp, udp }} th dport {PORT} drop
"""


def valid_mac(mac: str) -> bool:
    return bool(
        re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", mac)
        and not int(mac[:2], 16) & 1
        and mac != "00:00:00:00:00:00"
    )


@dataclass(frozen=True)
class LanEnrollment:
    interface: str
    address: str
    upstream: str
    lan: str
    token: str
    fingerprint: str | None
    direct: dict[str, str]
    dns_guard: bool = False

    def __post_init__(self) -> None:
        if (
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", self.interface)
            or self.interface == "lo"
            or not re.fullmatch(r"[0-9a-f]{32}", self.token)
            or (
                self.fingerprint is not None and not re.fullmatch(r"[0-9a-f]{64}", self.fingerprint)
            )
            or not isinstance(self.direct, dict)
            or len(self.direct) > 256
            or type(self.dns_guard) is not bool
        ):
            raise GatewayError("Invalid LAN GATEWAY enrollment")
        network = ipaddress.IPv4Network(self.lan)
        addresses = [self.address, self.upstream, *self.direct.values()]
        ips = [ipaddress.IPv4Address(address) for address in addresses]
        if (
            len(set(addresses)) != len(addresses)
            or any(
                address not in network
                or address in (network.network_address, network.broadcast_address)
                for address in ips
            )
            or not all(valid_mac(mac) for mac in self.direct)
        ):
            raise GatewayError("Invalid LAN GATEWAY address or device binding")

    def rules(self) -> str:
        table = f"inet {TABLE}"
        ingress = f'iifname "{self.interface}"'
        egress = f'oifname "{self.interface}"'
        dns = f"ip daddr {self.address} meta l4proto {{ tcp, udp }} th dport 53"
        dns_rules = (
            f"add rule {table} input_guard {dns} {ingress} ip saddr {self.lan} iifname @ready accept\n"
            f"add rule {table} input_guard {dns} drop\n"
            if self.dns_guard
            else ""
        )
        return f"""create table {table}
add set {table} owner_{self.token} {{ type ipv4_addr; }}
add set {table} ready {{ type ifname; }}
add set {table} direct {{ type ether_addr . ipv4_addr; }}
add set {table} direct_ips {{ type ipv4_addr; }}
add chain {table} capture
add chain {table} ingress {{ type filter hook prerouting priority -150; policy accept; }}
add chain {table} forward_guard {{ type filter hook forward priority -150; policy accept; }}
add chain {table} input_guard {{ type filter hook input priority -150; policy accept; }}
add chain {table} suppress_redirect {{ type filter hook output priority -150; policy accept; }}
add chain {table} direct_nat {{ type nat hook postrouting priority srcnat; policy accept; }}
add rule {table} ingress {ingress} ip saddr {self.lan} jump capture
add rule {table} capture fib daddr type local return
add rule {table} capture ip daddr {{ {self.lan}, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255 }} return
add rule {table} capture ether saddr . ip saddr @direct ct direction original ct mark set {DIRECT_MARK} return
add rule {table} capture iifname @ready meta l4proto {{ tcp, udp }} tproxy ip to 127.0.0.1:{PORT} meta mark set meta mark | {MARK} accept
add rule {table} capture drop
add rule {table} forward_guard {ingress} {egress} meta nfproto ipv4 ct direction original ct mark {DIRECT_MARK} ether saddr . ip saddr @direct rt ip nexthop {self.upstream} accept
add rule {table} forward_guard {ingress} {egress} meta nfproto ipv4 ct direction reply ct mark {DIRECT_MARK} ip daddr @direct_ips accept
add rule {table} forward_guard {ingress} drop
add rule {table} forward_guard {egress} drop
add rule {table} input_guard iifname != "lo" ip daddr 127.0.0.1 meta l4proto {{ tcp, udp }} th dport {PORT} drop
{dns_rules}add rule {table} suppress_redirect {egress} ip protocol icmp icmp type redirect drop
add rule {table} direct_nat {egress} meta nfproto ipv4 ct mark {DIRECT_MARK} snat ip to {self.address}
"""


type GatewayEnrollment = Enrollment | LanEnrollment


def lan_interface(interface: str, upstream: str) -> tuple[str, str]:
    lan = interface_lan(interface, upstream, "")
    matches = [
        address["local"]
        for link in rows(IP, "-j", "address", "show", "dev", interface)
        for address in link.get("addr_info", [])
        if address.get("family") == "inet"
        and address.get("scope") == "global"
        and str(ipaddress.IPv4Interface(f"{address['local']}/{address['prefixlen']}").network)
        == lan
    ]
    defaults = rows(IP, "-j", "-4", "route", "show", "default")
    if not defaults:
        raise LinkUnavailable("NO_ROUTE")
    if (
        len(defaults) == 1
        and (defaults[0].get("dev"), defaults[0].get("gateway")) == (interface, upstream)
        and "linkdown" in defaults[0].get("flags", [])
    ):
        raise LinkUnavailable("NO_CARRIER")
    if (
        len(matches) != 1
        or len(defaults) != 1
        or (defaults[0].get("dev"), defaults[0].get("gateway")) != (interface, upstream)
    ):
        raise GatewayError(
            "LAN GATEWAY requires a single IPv4 address and default route via the upstream"
        )
    return matches[0], lan


def forwarding(interface: str) -> bool:
    return (
        Path(f"/proc/sys/net/ipv4/conf/{interface}/forwarding").read_text(encoding="utf-8").strip()
        == "1"
    )


def set_elements(inventory: list[Object], name: str) -> list[object]:
    return [
        element
        for item in inventory
        if item.get("set", {}).get("table") == TABLE
        and item["set"].get("family") == "inet"
        and item["set"].get("name") == name
        for element in item["set"].get("elem", [])
    ]


def direct_elements(enrollment: LanEnrollment) -> tuple[list[object], list[object]]:
    addresses: list[object] = [*sorted(enrollment.direct.values())]
    return (
        [{"concat": [mac, address]} for mac, address in sorted(enrollment.direct.items())],
        addresses,
    )


def ready_value(enrollment: GatewayEnrollment) -> str:
    return enrollment.interface if isinstance(enrollment, LanEnrollment) else enrollment.client


def interface_lan(interface: str, client: str, mac: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,14}", interface):
        raise GatewayError("Invalid GATEWAY interface name")
    try:
        client_ip = ipaddress.IPv4Address(client)
    except ValueError:
        raise GatewayError("Invalid GATEWAY client IPv4 address") from None
    try:
        links = rows(IP, "-j", "address", "show", "dev", interface)
    except GatewayError:
        if not any(row.get("ifname") == interface for row in rows(IP, "-j", "link", "show")):
            raise LinkUnavailable("NO_CARRIER") from None
        raise
    if not links:
        raise LinkUnavailable("NO_CARRIER")
    if len(links) != 1:
        raise GatewayError("GATEWAY requires one active Ethernet interface")
    link = links[0]
    if (
        link.get("link_type") != "ether"
        or link.get("master")
        or link.get("xdp")
        or link.get("address", "").lower() == mac
    ):
        raise GatewayError("GATEWAY requires an unbridged Ethernet ingress and a separate client")
    if not {"UP", "LOWER_UP"} <= set(link.get("flags", [])) or "NO-CARRIER" in link.get(
        "flags", []
    ):
        raise LinkUnavailable("NO_CARRIER")
    addresses = [
        ipaddress.IPv4Interface(f"{item['local']}/{item['prefixlen']}")
        for item in link.get("addr_info", [])
        if item.get("family") == "inet" and item.get("scope") == "global"
    ]
    if not addresses:
        raise LinkUnavailable("NO_ADDRESS")
    candidates = {item.network for item in addresses if client_ip in item.network}
    if len(candidates) != 1 or any(item.ip == client_ip for item in addresses):
        raise GatewayError("GATEWAY client must be in one directly attached IPv4 subnet")
    return str(candidates.pop())


def nft_inventory() -> list[Object]:
    reply = obj(strict_json(command(NFT, "-j", "-a", "list", "ruleset").decode("utf-8")))
    return [obj(item) for item in arr(reply.get("nftables"))]


def owned_table(inventory: list[Object], enrollment: GatewayEnrollment | None) -> Object | None:
    tables = [
        item["table"] for item in inventory if "table" in item and item["table"]["name"] == TABLE
    ]
    if not tables:
        return None
    if len(tables) != 1 or tables[0]["family"] != "inet" or enrollment is None:
        raise GatewayError("Conflicting GATEWAY nftables table")
    if not any(
        item.get("set", {}).get("family") == "inet"
        and item["set"].get("table") == TABLE
        and item["set"].get("name") == f"owner_{enrollment.token}"
        for item in inventory
    ):
        raise GatewayError("Conflicting GATEWAY nftables ownership")
    return obj(tables[0])


def table_fingerprint(inventory: list[Object]) -> str:
    contents: list[Object] = []
    for item in inventory:
        kind, data = next(iter(item.items()))
        if data.get("family") != "inet":
            continue
        if kind == "table":
            # Keep existing fingerprints valid for the default, flagless table.
            if data.get("name") == TABLE and data.get("flags"):
                contents.append({"table": {"flags": data["flags"]}})
            continue
        if data.get("table") != TABLE:
            continue
        properties = dict(data)
        properties.pop("handle", None)
        if kind == "set" and properties.get("name") in {"ready", "direct", "direct_ips"}:
            properties.pop("elem", None)
        contents.append({kind: properties})
    return digest(contents)


def probe_rule(enrollment: LanEnrollment) -> Object:
    # Only loopback traffic from the enrolled address to its own DNS socket.
    def match(left: Object, right: object) -> Object:
        return {"match": {"op": "==", "left": left, "right": right}}

    return {
        "family": "inet",
        "table": TABLE,
        "chain": "input_guard",
        "comment": "kvazar-dns-check-" + enrollment.token,
        "expr": [
            match({"meta": {"key": "iifname"}}, "lo"),
            match({"payload": {"protocol": "ip", "field": "saddr"}}, enrollment.address),
            match({"payload": {"protocol": "ip", "field": "daddr"}}, enrollment.address),
            match({"meta": {"key": "l4proto"}}, {"set": ["tcp", "udp"]}),
            match({"payload": {"protocol": "th", "field": "dport"}}, 53),
            {"accept": None},
        ],
    }


def probe_handle(inventory: list[Object], enrollment: GatewayEnrollment) -> int | None:
    if not isinstance(enrollment, LanEnrollment) or not enrollment.dns_guard:
        return None
    rule = probe_rule(enrollment)
    for entry in inventory:
        item = entry.get("rule", {})
        handle = item.get("handle")
        if type(handle) is int and item == {**rule, "handle": handle}:
            return handle
    return None


def verified_table(inventory: list[Object], enrollment: GatewayEnrollment) -> Object | None:
    table = owned_table(inventory, enrollment)
    if table is None:
        return None
    if table.get("flags"):
        raise GatewayError("GATEWAY nftables table has unexpected flags")
    # A probe may overlap a status read or a killed controller. Ignore only
    # one exact, token-bound, host-local DNS exception, never an arbitrary rule.
    handle = probe_handle(inventory, enrollment)
    if handle is not None and isinstance(enrollment, LanEnrollment):
        probe = {"rule": {**probe_rule(enrollment), "handle": handle}}
        inventory = inventory.copy()
        inventory.remove(probe)
    if enrollment.fingerprint != table_fingerprint(inventory):
        raise GatewayError("GATEWAY nftables structure does not match the recorded fingerprint")
    ready = [
        entry["set"].get("elem", [])
        for entry in inventory
        if entry.get("set", {}).get("family") == "inet"
        and entry["set"].get("table") == TABLE
        and entry["set"].get("name") == "ready"
    ]
    if ready not in ([[]], [[ready_value(enrollment)]]):
        raise GatewayError("GATEWAY nftables readiness set has unexpected entries")
    if isinstance(enrollment, LanEnrollment):
        pairs, addresses = direct_elements(enrollment)
        current = (set_elements(inventory, "direct"), set_elements(inventory, "direct_ips"))
        if current != ([], []) and (
            sorted(map(canonical, current[0])) != sorted(map(canonical, pairs))
            or sorted(map(canonical, current[1])) != sorted(map(canonical, addresses))
        ):
            raise GatewayError("GATEWAY nftables DIRECT bindings are inconsistent")
    return table


def verify_forwarding_off(interface: str) -> None:
    for setting in (
        "/proc/sys/net/ipv4/ip_forward",
        f"/proc/sys/net/ipv4/conf/{interface}/forwarding",
    ):
        if Path(setting).read_text(encoding="utf-8").strip() != "0":
            raise GatewayError("The single-client GATEWAY trial requires IPv4 forwarding off")


def verify_hooks(inventory: list[Object], *, lan: bool = False) -> None:
    hooks = {"ingress", "prerouting", "input", "forward"}
    if lan:
        hooks.update({"egress", "output", "postrouting"})
    for item in inventory:
        chain = item.get("chain", {})
        if (chain.get("table") != TABLE and chain.get("hook") in hooks) or "flowtable" in item:
            raise GatewayError("Conflicting host nftables hook or flowtable")
        rule = item.get("rule")
        if rule and rule.get("table") != TABLE and b'"key":"mark"' in canonical(rule["expr"]):
            raise GatewayError("Conflicting host nftables packet mark policy")
    for path in ("/proc/net/ip_tables_names", "/proc/net/ip6_tables_names"):
        try:
            if Path(path).read_text(encoding="utf-8").strip():
                raise GatewayError("Legacy iptables is outside the single-client GATEWAY trial")
        except FileNotFoundError:
            pass


def policy_entries(*, strict: bool) -> tuple[bool, bool]:
    rules = rows(IP, "-N", "-j", "-4", "rule", "show")
    routes = rows(IP, "-N", "-j", "-4", "route", "show", "table", "all")
    owned_rule = {
        "priority": int(RULE_PRIORITY),
        "src": "all",
        "fwmark": MARK,
        "fwmask": MARK,
        "table": ROUTE_TABLE,
        "protocol": PROTOCOL,
    }
    defaults = [
        {"priority": priority, "src": "all", "table": table}
        for priority, table in [(0, "255"), (32766, "254"), (32767, "253")]
    ]
    reserved_rules = [
        rule
        for rule in rules
        if rule.get("table") == ROUTE_TABLE or rule.get("priority") == int(RULE_PRIORITY)
    ]
    if (reserved_rules and reserved_rules != [owned_rule]) or (
        strict and any(rule not in [*defaults, owned_rule] for rule in rules)
    ):
        raise GatewayError("Conflicting IPv4 policy routing rules")
    reserved_routes = [route for route in routes if route.get("table") == ROUTE_TABLE]
    owned_route = {
        "type": "2",
        "dst": "default",
        "dev": "lo",
        "table": ROUTE_TABLE,
        "protocol": PROTOCOL,
        "scope": "254",
        "flags": [],
    }
    if reserved_routes and reserved_routes != [owned_route]:
        raise GatewayError("Conflicting IPv4 GATEWAY route table")
    return bool(reserved_rules), bool(reserved_routes)


def policy_rule(action: str) -> None:
    command(
        IP,
        "-4",
        "rule",
        action,
        "pref",
        RULE_PRIORITY,
        "fwmark",
        f"{MARK}/{MARK}",
        "lookup",
        ROUTE_TABLE,
        "protocol",
        PROTOCOL,
    )


def policy_route(action: str) -> None:
    command(
        IP,
        "-4",
        "route",
        action,
        "local",
        "0.0.0.0/0",
        "dev",
        "lo",
        "table",
        ROUTE_TABLE,
        "proto",
        PROTOCOL,
        "scope",
        "host",
    )


class GatewayNetwork:
    def __init__(self, path: Path) -> None:
        self.path = path / "gateway.json"

    def read(self) -> tuple[str, GatewayEnrollment | None]:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return "TEST", None
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 16384
        ):
            raise GatewayError("Invalid protected GATEWAY intent")
        data = obj(strict_json(self.path.read_text(encoding="utf-8")))
        if data == {"mode": "DIRECT"}:
            return "DIRECT", None
        if data.pop("mode", None) != "GATEWAY":
            raise GatewayError("Invalid protected GATEWAY intent")
        if set(data) - {"dns_guard"} == {
            "interface",
            "address",
            "upstream",
            "lan",
            "token",
            "fingerprint",
            "direct",
        }:
            return "GATEWAY", LanEnrollment(**data)
        if set(data) != {
            "interface",
            "client",
            "mac",
            "lan",
            "token",
            "fingerprint",
        }:
            raise GatewayError("Invalid protected GATEWAY intent")
        return "GATEWAY", Enrollment(**data)

    def mode(self) -> str:
        return self.read()[0]

    def closed(self) -> bool:
        _, enrollment = self.read()
        if enrollment is None:
            return True
        inventory = nft_inventory()
        return verified_table(inventory, enrollment) is not None and not set_elements(
            inventory, "ready"
        )

    def protection(self, xray_active: bool) -> str:
        _, enrollment = self.read()
        if enrollment is None:
            return "off"
        try:
            inventory = nft_inventory()
            if verified_table(inventory, enrollment) is None:
                return "unverified"
            admitted = set_elements(inventory, "ready") == [ready_value(enrollment)]
            try:
                routes = self.verify_environment(enrollment, inventory)
            except LinkUnavailable:
                return "unverified" if admitted else "guarded"
            if admitted:
                if xray_active and routes == (True, True):
                    return "intercepting"
                return "unverified"
        except (OSError, GatewayError):
            return "unverified"
        return "guarded"

    def verify_environment(
        self,
        enrollment: GatewayEnrollment,
        inventory: list[Object],
    ) -> tuple[bool, bool]:
        if isinstance(enrollment, LanEnrollment):
            verify_hooks(inventory, lan=True)
            if lan_interface(enrollment.interface, enrollment.upstream) != (
                enrollment.address,
                enrollment.lan,
            ) or forwarding("all"):
                raise GatewayError("LAN GATEWAY route or global forwarding changed")
        else:
            verify_hooks(inventory)
            if (
                interface_lan(enrollment.interface, enrollment.client, enrollment.mac)
                != enrollment.lan
            ):
                raise GatewayError("GATEWAY LAN changed since enrollment")
            verify_forwarding_off(enrollment.interface)
        return policy_entries(strict=True)

    def check_environment(self) -> None:
        _, enrollment = self.read()
        if enrollment is not None:
            self.verify_environment(enrollment, nft_inventory())

    def preview(self, interface: str, client: str, mac: str) -> Enrollment:
        if self.read()[1] is not None:
            raise GatewayError("Select DIRECT before replacing the GATEWAY enrollment")
        mac = mac.lower()
        enrollment = Enrollment(
            interface, client, mac, interface_lan(interface, client, mac), uuid.uuid4().hex
        )
        inventory = nft_inventory()
        owned_table(inventory, None)
        verify_hooks(inventory)
        if any(policy_entries(strict=True)):
            raise GatewayError("Reserved GATEWAY policy routes already exist")
        verify_forwarding_off(interface)
        if command("/usr/bin/ss", "-H", "-lntu", f"sport = :{PORT}"):
            raise GatewayError("Conflicting transparent listener port")
        command(NFT, "-c", "-f", "-", payload=enrollment.rules())
        return enrollment

    def preview_lan(self, interface: str, upstream: str) -> LanEnrollment:
        if self.read()[1] is not None:
            raise GatewayError("Select DIRECT before replacing the GATEWAY enrollment")
        address, lan = lan_interface(interface, upstream)
        enrollment = LanEnrollment(
            interface, address, upstream, lan, uuid.uuid4().hex, None, {}, True
        )
        inventory = nft_inventory()
        owned_table(inventory, None)
        if any(self.verify_environment(enrollment, inventory)) or forwarding(interface):
            raise GatewayError(
                "LAN GATEWAY requires a clean policy route and forwarding off at enrollment"
            )
        if command("/usr/bin/ss", "-H", "-lntu", f"sport = :{PORT}"):
            raise GatewayError("Conflicting transparent listener port")
        dns_sockets = command("/usr/bin/ss", "-H", "-lntu", "sport = :53")
        if any(
            row.split()[4] in {f"{address}:53".encode(), b"*:53", b"0.0.0.0:53", b"[::]:53"}
            for row in dns_sockets.splitlines()
            if len(row.split()) >= 5
        ):
            raise GatewayError("Conflicting LAN DNS listener port")
        command(NFT, "-c", "-f", "-", payload=enrollment.rules())
        return enrollment

    def enroll(self, enrollment: GatewayEnrollment) -> None:
        self.save(enrollment)
        self.arm()

    def save(self, enrollment: GatewayEnrollment) -> None:
        atomic(self.path, canonical({"mode": "GATEWAY", **asdict(enrollment)}))

    def remove_dns_probe(self, enrollment: GatewayEnrollment) -> None:
        inventory = nft_inventory()
        if verified_table(inventory, enrollment) is None:
            raise GatewayError("Missing GATEWAY protection")
        handle = probe_handle(inventory, enrollment)
        if handle is not None:
            command(NFT, "delete", "rule", "inet", TABLE, "input_guard", "handle", str(handle))

    @contextmanager
    def dns_probe(self, address: str) -> Iterator[None]:
        _, lan = self.read()
        if not isinstance(lan, LanEnrollment) or not lan.dns_guard or lan.address != address:
            raise GatewayError("Unexpected LAN DNS address")
        self.remove_dns_probe(lan)
        try:
            body = canonical({"nftables": [{"insert": {"rule": probe_rule(lan)}}]})
            command(NFT, "-j", "-f", "-", payload=body.decode("utf-8"))
            yield
        finally:
            self.remove_dns_probe(lan)

    def ensure_guard(self, enrollment: GatewayEnrollment) -> list[Object]:
        inventory = nft_inventory()
        if verified_table(inventory, enrollment) is not None:
            if probe_handle(inventory, enrollment) is not None:
                self.remove_dns_probe(enrollment)
                inventory = nft_inventory()
                if verified_table(inventory, enrollment) is None:
                    raise GatewayError("GATEWAY protection unavailable")
            return inventory
        command(NFT, "-f", "-", payload=enrollment.rules())
        inventory = nft_inventory()
        recorded = (
            enrollment
            if enrollment.fingerprint is not None
            else replace(enrollment, fingerprint=table_fingerprint(inventory))
        )
        if verified_table(inventory, recorded) is None:
            raise GatewayError("Could not verify the GATEWAY nftables guard")
        if enrollment.fingerprint is None:
            self.save(recorded)
        return inventory

    def boot_guard(self) -> None:
        self.close()

    def arm(self) -> None:
        _, enrollment = self.read()
        if enrollment is None:
            return
        inventory = self.ensure_guard(enrollment)
        try:
            rule, route = self.verify_environment(enrollment, inventory)
            if not (rule and route):
                self.close()
            if not route:
                policy_route("add")
            if not rule:
                policy_rule("add")
            if policy_entries(strict=True) != (True, True):
                raise GatewayError("Could not verify the GATEWAY policy route")
            if isinstance(enrollment, LanEnrollment):
                self.publish_direct(replace(enrollment, fingerprint=table_fingerprint(inventory)))
        except (OSError, GatewayError):
            self.close()
            raise

    def open(self) -> None:
        self.arm()
        _, enrollment = self.read()
        if enrollment is not None:
            if verified_table(nft_inventory(), enrollment) is None:
                raise GatewayError("GATEWAY nftables guard disappeared before opening interception")
            command(
                NFT, "add", "element", "inet", TABLE, "ready", "{", ready_value(enrollment), "}"
            )

    def close(self) -> None:
        _, enrollment = self.read()
        if enrollment is not None:
            self.ensure_guard(enrollment)
            command(NFT, "flush", "set", "inet", TABLE, "ready")

    def publish_direct(self, enrollment: LanEnrollment, *, closed: bool = False) -> None:
        inventory = nft_inventory()
        if verified_table(inventory, enrollment) is None:
            raise GatewayError("LAN GATEWAY guard is missing")
        pairs = {} if closed else enrollment.direct
        desired = direct_elements(replace(enrollment, direct=pairs))
        if all(
            sorted(map(canonical, set_elements(inventory, name)))
            == sorted(map(canonical, elements))
            for name, elements in zip(("direct", "direct_ips"), desired, strict=True)
        ):
            return
        table = f"inet {TABLE}"
        changes = [f"flush set {table} direct", f"flush set {table} direct_ips"]
        if pairs:
            elements = ", ".join(f"{mac} . {address}" for mac, address in sorted(pairs.items()))
            changes.append(f"add element {table} direct {{ {elements} }}")
            changes.append(
                f"add element {table} direct_ips {{ {', '.join(sorted(pairs.values()))} }}"
            )
        command(NFT, "-f", "-", payload="\n".join(changes) + "\n")
        final = nft_inventory()
        if verified_table(final, replace(enrollment, direct=pairs)) is None or len(
            set_elements(final, "direct")
        ) != len(pairs):
            raise GatewayError("LAN GATEWAY DIRECT policy could not be verified")

    def devices(self, enrollment: LanEnrollment) -> list[Object]:
        network = ipaddress.IPv4Network(enrollment.lan)
        identities: dict[str, set[str]] = {}
        reachable: dict[tuple[str, str], int | None] = {}
        for row in rows(IP, "-j", "-s", "-4", "neigh", "show", "dev", enrollment.interface):
            mac = row.get("lladdr", "").lower()
            address = row.get("dst", "")
            states = set(row.get("state", []))
            if (
                valid_mac(mac)
                and address not in {enrollment.address, enrollment.upstream}
                and ipaddress.IPv4Address(address) in network
                and states & {"REACHABLE", "STALE", "DELAY", "PROBE", "PERMANENT"}
            ):
                identities.setdefault(mac, set()).add(address)
                if "REACHABLE" in states:
                    age = row.get("confirmed")
                    reachable[mac, address] = age if type(age) is int and 0 <= age < 3600 else None
        for mac in enrollment.direct:
            identities.setdefault(mac, set())
        result = []
        for mac, addresses in sorted(identities.items()):
            ipv4 = next(iter(addresses)) if len(addresses) == 1 else None
            live = ipv4 is not None and (mac, ipv4) in reachable
            result.append(
                {
                    "device_id": digest([enrollment.interface, mac])[:24],
                    "mac": mac,
                    "ipv4": ipv4,
                    "observed_ipv4": sorted(addresses, key=ipaddress.IPv4Address),
                    "neighbor_observation": "REACHABLE"
                    if live
                    else "CACHED"
                    if addresses
                    else "POLICY_ONLY",
                    "confirmed_age_seconds": reachable.get((mac, ipv4))
                    if ipv4 is not None
                    else None,
                }
            )
        return result

    def set_device_policy(self, device_id: str, policy: str, ipv4: str | None = None) -> Object:
        _, enrollment = self.read()
        if not isinstance(enrollment, LanEnrollment):
            raise GatewayError("Device overrides require LAN GATEWAY")
        self.verify_environment(enrollment, nft_inventory())
        selected = next(
            (row for row in self.devices(enrollment) if row["device_id"] == device_id), None
        )
        if selected is None:
            raise LookupError
        bindings = dict(enrollment.direct)
        mac, address = selected["mac"], ipv4 if ipv4 is not None else selected["ipv4"]
        if policy == "DIRECT":
            if address not in selected["observed_ipv4"] or not forwarding(enrollment.interface):
                raise GatewayError(
                    "DIRECT requires an observed MAC and IPv4 pair and scoped forwarding"
                )
            bindings[mac] = address
        else:
            bindings.pop(mac, None)
        next_enrollment = replace(enrollment, direct=bindings)
        self.publish_direct(enrollment, closed=True)
        self.save(next_enrollment)
        self.publish_direct(next_enrollment)
        return {"device_id": device_id, "requested_policy": policy}

    def set_forwarding(self, enabled: bool) -> None:
        _, enrollment = self.read()
        if not isinstance(enrollment, LanEnrollment):
            if enabled:
                raise GatewayError("Select LAN GATEWAY before enabling scoped forwarding")
            return
        path = Path(f"/proc/sys/net/ipv4/conf/{enrollment.interface}/forwarding")
        if enabled:
            self.arm()
        path.write_text(f"{int(enabled)}\n", encoding="utf-8")
        if forwarding(enrollment.interface) != enabled:
            raise GatewayError("Could not verify scoped IPv4 forwarding")

    def clear(self, *, direct: bool = False) -> None:
        _, enrollment = self.read()
        if enrollment is not None:
            if (self.path.parent / "dhcpv4" / "intent.json").exists(follow_symlinks=False):
                raise GatewayError("Disable Kvazar DHCPv4 before removing the gateway guard")
            if isinstance(enrollment, LanEnrollment) and (
                forwarding("all") or forwarding(enrollment.interface)
            ):
                raise GatewayError("Disable LAN forwarding before removing the GATEWAY guard")
            inventory = nft_inventory()
            table = verified_table(inventory, enrollment)
            rule, route = policy_entries(strict=False)
            if table is not None:
                self.close()
            if rule:
                policy_rule("del")
            if route:
                policy_route("del")
            if table is not None:
                command(NFT, "delete", "table", "inet", "handle", str(table["handle"]))
            if verified_table(nft_inventory(), enrollment) is not None or any(
                policy_entries(strict=False)
            ):
                raise GatewayError("GATEWAY cleanup could not be verified")
        if direct:
            atomic(self.path, canonical({"mode": "DIRECT"}))
        elif self.path.exists():
            self.path.unlink()
            sync_directory(self.path.parent)
