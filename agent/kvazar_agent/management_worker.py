import ipaddress
import re
import shutil
import time
import uuid
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from .config import BLOCK, DIRECT, PEER, override_match
from .management_journal import APIError, Journal, json_value, timestamp
from .model import GatewayError, Object, canonical, digest, label
from .registry import catalog
from .subscription import entitlement_usable, private_label, subscription_label


class Recovery:
    """Bounded incident state. Only the journal's generation can authorize launch."""

    def __init__(
        self, journal: Journal, component: str, *, boot: str, now: float, mono: float
    ) -> None:
        self.journal = journal
        self.component = component
        self.now, self.mono, self.boot = now, mono, boot
        with journal.transaction(write=False) as db:
            meta = journal.meta(db)
            record = db.execute(
                "SELECT data FROM service_recovery WHERE component=?", (component,)
            ).fetchone()
        self.fence = meta["fence"]
        self.generation = meta["generation"]
        state: Object = json_value(record["data"]) if record else {}
        if component == "XRAY" and (
            state.get("fence") != self.fence or state.get("generation") != self.generation
        ):
            state = {}
        self.data = state
        self.previous = canonical(state)
        if state and state.get("boot") != boot:
            # Unknown downtime or a wall-clock jump must not reset a restart budget.
            state["starts"] = [mono for _ in state.get("starts", [])]
            state["due"] = mono + state.get("delay", 0)
            state["boot"] = boot

    def save(self) -> None:
        self.data.update(fence=self.fence, generation=self.generation, boot=self.boot)
        value = canonical(self.data)
        if value == self.previous:
            return
        with self.journal.transaction() as db:
            meta = self.journal.meta(db)
            if self.component == "XRAY" and (
                self.fence != meta["fence"] or self.generation != meta["generation"]
            ):
                raise APIError("SUPERSEDED")
            db.execute(
                "INSERT OR REPLACE INTO service_recovery VALUES (?,?)", (self.component, value)
            )
        self.previous = value

    def fault(self, reason: str, phase: str = "BACKOFF") -> None:
        if self.data.get("outcome") != "PENDING":
            self.data.update(interrupted_at=timestamp(self.now), attempts=0, recovered_at=None)
        self.data.update(reason=reason, phase=phase, outcome="PENDING")
        self.save()

    def resolved(self) -> None:
        if self.data.get("outcome") == "PENDING":
            self.data.update(
                phase="READY", outcome="RECOVERED", recovered_at=timestamp(self.now), due=0, delay=0
            )
            self.save()

    def allowed(self) -> bool:
        starts = [t for t in self.data.get("starts", []) if t + 900 > self.mono]
        if len(starts) >= 5:
            self.data.update(due=starts[0] + 900, delay=900)
            self.fault("RETRY_LIMIT", "NEEDS_OPERATOR")
            return False
        if self.data and self.previous != canonical(self.data):
            self.save()
        return bool(self.mono >= self.data.get("due", 0))

    def claim(self, reason: str) -> None:
        # Charge before the effect, so a killed process cannot get a free retry.
        starts = [t for t in self.data.get("starts", []) if t + 900 > self.mono]
        pending = self.data.get("outcome") == "PENDING"
        delay = (30, 60, 120, 300)[min(self.data["attempts"] if pending else 0, 3)]
        self.data.update(starts=starts + [self.mono], due=self.mono + delay, delay=delay)
        if self.data.get("outcome") != "PENDING":
            self.data.update(interrupted_at=timestamp(self.now), attempts=0, recovered_at=None)
        self.data.update(
            attempts=self.data["attempts"] + 1,
            reason=self.data.get("reason", reason) if pending else reason,
            phase="VERIFYING",
            outcome="PENDING",
        )
        self.save()

    def view(self, ready: bool) -> Object:
        due = self.data.get("due", 0)
        return {
            "component": self.component,
            "phase": self.data.get("phase")
            if self.data.get("outcome") == "PENDING"
            else ("READY" if ready else "IDLE"),
            "reason": self.data.get("reason"),
            "interrupted_at": self.data.get("interrupted_at"),
            "attempts": self.data.get("attempts", 0),
            "next_retry_at": timestamp(self.now + due - self.mono)
            if due
            and (
                self.data.get("phase") == "BACKOFF"
                or self.data.get("reason") == "RETRY_LIMIT"
                and self.data.get("outcome") == "PENDING"
            )
            else None,
            "recovered_at": self.data.get("recovered_at"),
            "outcome": self.data.get("outcome"),
        }


class HostMeasurements:
    """Keep recent host measurements in the native API process."""

    INTERVAL = 5
    CAPACITY = 180

    def __init__(
        self, state: Path, proc: Path = Path("/proc"), network: Path = Path("/sys/class/net")
    ) -> None:
        self.state = state
        self.proc = proc
        self.network = network
        self.lock = Lock()
        self.last_at = 0.0
        self.last_interface: str | None = None
        self.last_cpu: tuple[int, int] | None = None
        self.last_link: tuple[int, int, int] | None = None
        self.link_available = False
        self.cached: Object | None = None
        self.points: deque[Object] = deque(maxlen=self.CAPACITY)
        self.reset_at: str | None = None

    def default_interface(self) -> str | None:
        try:
            with (self.proc / "net/route").open(encoding="ascii") as stream:
                candidates = [
                    fields[0]
                    for line in stream
                    if len(fields := line.split()) >= 8
                    and fields[1] == fields[7] == "00000000"
                    and fields[2] != "00000000"
                    and int(fields[3], 16) & 3 == 3
                ]
        except (OSError, ValueError):
            return None
        return candidates[0] if len(candidates) == 1 else None

    def cpu_times(self) -> tuple[int, int] | None:
        try:
            with (self.proc / "stat").open(encoding="ascii") as stream:
                name, *fields = stream.readline(512).split()
            ticks = [int(field) for field in fields[:8]]
            if name == "cpu" and len(ticks) == 8 and min(ticks) >= 0:
                return sum(ticks), sum(ticks[3:5])
        except (OSError, ValueError):
            pass
        return None

    def memory(self) -> Object | None:
        try:
            with (self.proc / "meminfo").open(encoding="ascii") as stream:
                values = {
                    key: int(fields.split()[0]) * 1024
                    for line in stream
                    for key, _, fields in [line.partition(":")]
                    if key in {"MemTotal", "MemAvailable"}
                }
            total, available = values["MemTotal"], values["MemAvailable"]
            if 0 <= available <= total and total > 0:
                return {"used_bytes": str(total - available), "total_bytes": str(total)}
        except (OSError, ValueError, KeyError, IndexError):
            pass
        return None

    def disk(self) -> Object | None:
        try:
            disk = shutil.disk_usage(self.state)
            return {"used_bytes": str(disk.used), "total_bytes": str(disk.total)}
        except OSError:
            return None

    def uptime(self) -> int | None:
        try:
            with (self.proc / "uptime").open(encoding="ascii") as stream:
                seconds = int(float(stream.read(128).split()[0]))
            return seconds if seconds >= 0 else None
        except (OSError, ValueError, IndexError, OverflowError):
            return None

    def link(self, interface: str | None) -> tuple[int, int, int] | None:
        if interface is None or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,14}", interface):
            return None
        path = self.network / interface
        try:
            index = int((path / "ifindex").read_text(encoding="ascii"))
            rx = int((path / "statistics/rx_bytes").read_text(encoding="ascii"))
            tx = int((path / "statistics/tx_bytes").read_text(encoding="ascii"))
            if index > 0 and min(rx, tx) >= 0:
                return index, rx, tx
        except (OSError, ValueError):
            pass
        return None

    def sample(self, interface: str | None) -> tuple[Object, float]:
        with self.lock:
            now = time.monotonic()
            observed_at = datetime.now(UTC).isoformat()
            elapsed = now - self.last_at
            same_link = interface == self.last_interface
            if self.cached is not None and same_link and elapsed < 4:
                return self.cached, elapsed
            baseline = self.cached is not None and 1 <= elapsed <= self.INTERVAL * 1.5
            cpu, link = self.cpu_times(), self.link(interface)
            utilisation = None
            if baseline and cpu is not None and self.last_cpu is not None:
                total = cpu[0] - self.last_cpu[0]
                idle = cpu[1] - self.last_cpu[1]
                if total > 0 and 0 <= idle <= total:
                    utilisation = round(100 * (total - idle) / total, 1)
            traffic = None
            reset = False
            if not same_link:
                self.reset_at = None
                self.last_link = None
            if link is not None:
                index, rx, tx = link
                old = self.last_link if same_link else None
                reset = old is not None and (old[0] != index or rx < old[1] or tx < old[2])
                if reset:
                    self.reset_at = observed_at
                valid = baseline and self.link_available and not reset
                traffic = {
                    "rx_bytes": str(rx),
                    "tx_bytes": str(tx),
                    "rx_bps": round(8 * (rx - old[1]) / elapsed) if valid and old else None,
                    "tx_bps": round(8 * (tx - old[2]) / elapsed) if valid and old else None,
                    "scope": "INTERFACE",
                    "reset_at": self.reset_at,
                }
            memory = self.memory()
            self.cached = {
                "cpu_pct": utilisation,
                "memory": memory,
                "disk": self.disk(),
                "uptime_seconds": self.uptime(),
                "traffic": traffic,
            }
            self.points.append(
                {
                    "observed_at": observed_at,
                    "gap_before": not baseline,
                    "interface": interface,
                    "counter_reset": reset,
                    "cpu_pct": utilisation,
                    "memory_used_bytes": memory["used_bytes"] if memory else None,
                    "rx_bps": traffic["rx_bps"] if traffic else None,
                    "tx_bps": traffic["tx_bps"] if traffic else None,
                }
            )
            self.last_cpu = cpu
            if link is not None:
                self.last_link = link
            self.link_available = link is not None
            self.last_interface, self.last_at = interface, now
            return self.cached, 0

    def snapshot(self) -> tuple[Object | None, str | None, Object]:
        with self.lock:
            age = time.monotonic() - self.last_at if self.points else None
            return (
                self.cached,
                self.last_interface,
                {
                    "interval_seconds": self.INTERVAL,
                    "capacity": self.CAPACITY,
                    "age_seconds": round(age, 1) if age is not None else None,
                    "stale": age is not None and age > 2 * self.INTERVAL,
                    "points": list(self.points),
                },
            )


def material(state: Object, now: int) -> str:
    subscriptions = {
        key: {**item, "eligible": entitlement_usable(item, now)}
        for key, item in state["subscriptions"].items()
    }
    return digest(
        {
            key: value
            for key, value in {**state, "subscriptions": subscriptions}.items()
            if key not in {"cursor", "running"}
        }
    )


def subscription_rows(state: Object, now: int) -> list[Object]:
    return [
        {
            "id": key,
            "name": subscription_label(item, key),
            "provider_title": private_label(item.get("provider_title"), item) or None,
            "provider": item["provider"],
            "enabled": item["enabled"],
            "status": item["status"],
            "expires": item.get("expires"),
            "interval_seconds": item["interval"],
            "cache": item["cache"],
            "next_refresh": item["next_refresh"],
            "authorized_at": item.get("authorized_at"),
            "last_refresh": item.get("last_refresh"),
            "quota": item.get("quota"),
            "usable": entitlement_usable(item, now),
        }
        for key, item in state["subscriptions"].items()
    ]


def selection_request(state: Object, selection: Object, now: int) -> Object:
    result: Object = {"action": "set", "mode": selection["mode"]}
    source = selection.get("subscription_id")
    profile = selection.get("profile_id")
    endpoint = selection.get("endpoint_id")
    if selection["mode"] == "GATEWAY_AUTO":
        source = selection["sources"][0]["subscription_id"]
        profile = selection["sources"][0]["profile_id"]
        pool = selection["pool"]
        result.update(pool=pool["kind"], whitelist=[], blacklist=[], strategy="leastPing")
        if pool["kind"] != "ALL":
            result[pool["kind"].lower()] = pool["endpoint_ids"]
    if source is not None:
        if source not in state["subscriptions"]:
            raise GatewayError("Unknown subscription")
        result["sources"] = [source]
    if profile is not None:
        chosen = next(
            (row for row in catalog(state, now) if row.id == profile and row.source == source), None
        )
        if chosen is None:
            raise GatewayError("Unknown or unavailable profile")
        identifiers = {item.id for item in chosen.endpoints}
        if endpoint is not None and endpoint not in identifiers:
            raise GatewayError("Unknown endpoint")
        if not (set(result.get("whitelist", [])) | set(result.get("blacklist", []))) <= identifiers:
            raise GatewayError("Unknown pool endpoint")
        result["profile"] = profile
    elif source is not None:
        state["connection"]["profile"] = None
    if endpoint is not None:
        result["endpoint"] = endpoint
    else:
        state["connection"]["endpoint"] = None
    return result


def replace_rules(state: Object, change: Object) -> list[str]:
    rules: list[Object] = state["overrides"]
    by_id = {item["id"]: item for item in rules}
    action = change["action"]
    if action == "IMPORT_REPLACE":
        rules = [{**entry, "id": uuid.uuid4().hex[:24]} for entry in change["rules"]]
    elif action == "REORDER":
        identifiers = change["rule_ids"]
        if len(identifiers) != len(rules) or set(identifiers) != set(by_id):
            raise GatewayError("Rule order must identify each current rule exactly once")
        rules = [by_id[key] for key in identifiers]
    elif action == "ADD":
        rules.append({**change["rule"], "id": uuid.uuid4().hex[:24]})
    else:
        identifier = change["rule_id"]
        if identifier not in by_id:
            raise GatewayError("Unknown routing rule")
        if action == "EDIT":
            by_id[identifier].update(change["fields"])
        else:
            rules.remove(by_id[identifier])
    if len(rules) > 128:
        raise GatewayError("Routing rule limit reached")
    for entry in rules:
        if not label(entry["name"], ""):
            raise GatewayError("Invalid routing rule name")
        override_match(entry["kind"], entry["value"])
    state["overrides"] = rules
    return [entry["id"] for entry in rules]


def server_patch(request: Object, settings: Object) -> None:
    if "labels" in request:
        if any(not label(item, "") for item in request["labels"]):
            raise GatewayError("Invalid server label")
        settings["labels"] = request["labels"]
    if "category" in request:
        if request["category"] is not None and not label(request["category"], ""):
            raise GatewayError("Invalid server category")
        settings["category"] = request["category"]


def routing_summary(
    rules: object,
    protocols: dict[str, str],
    *,
    provenance: list[Object] | None = None,
    generation_id: str | None = None,
) -> list[Object]:
    if not isinstance(rules, list) or (provenance is not None and len(provenance) != len(rules)):
        return []
    result: list[Object] = []
    for index, row in enumerate(rules):
        if not isinstance(row, dict):
            continue
        source = provenance[index] if provenance is not None else {"origin": "PROVIDER"}
        if not isinstance(source, dict) or source.get("origin") not in {
            "LOCAL",
            "SYSTEM",
            "PROVIDER",
            "DEFAULT",
        }:
            return []
        rule_id = source.get("rule_id") if source["origin"] == "LOCAL" else None
        if rule_id is not None and (
            not isinstance(rule_id, str) or not re.fullmatch(r"[a-f0-9]{24}", rule_id)
        ):
            return []
        target = row.get("outboundTag")
        kind = "OTHER"
        if row.get("balancerTag"):
            kind = "BALANCER"
        elif isinstance(target, str):
            protocol = protocols.get(target)
            if target == BLOCK or protocol == "blackhole":
                kind = "BLOCK"
            elif target == DIRECT or protocol == "freedom":
                kind = "DIRECT"
            elif target.startswith(PEER) or protocol in {
                "vless",
                "vmess",
                "trojan",
                "shadowsocks",
                "socks",
                "http",
            }:
                kind = "PROXY"
        conditions, opaque = routing_conditions(row)
        result.append(
            {
                "rule_id": rule_id,
                "order": index + 1,
                "origin": source["origin"],
                "match": routing_match(row),
                "conditions": conditions,
                "target": kind,
                "reason_code": "OPAQUE_CONDITION" if opaque else None,
                **({"generation_id": generation_id} if generation_id is not None else {}),
            }
        )
    return result


CONDITION_FIELDS = ("domain", "ip", "port", "protocol", "network")
DNS_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"


def condition_value(field: str, item: object) -> str | None:
    if field == "port" and type(item) is int:
        item = str(item)
    if not isinstance(item, str) or not 1 <= len(item) <= 80:
        return None
    if field == "domain":
        if re.fullmatch(r"geosite:[a-zA-Z0-9_-]{1,40}(?:@[a-zA-Z0-9_!-]{1,20})?", item):
            return item
        if re.fullmatch(rf"(?:(?:full|domain|keyword):)?{DNS_LABEL}(?:\.{DNS_LABEL})+\.?", item):
            return item
    elif field == "ip":
        if re.fullmatch(r"geoip:!?[a-zA-Z0-9_-]{1,40}", item):
            return item
        if re.fullmatch(r"[0-9a-fA-F:./]+", item):
            try:
                return str(
                    ipaddress.ip_network(item, strict=False)
                    if "/" in item
                    else ipaddress.ip_address(item)
                )
            except ValueError:
                pass
    elif field == "port":
        if re.fullmatch(r"[0-9]{1,5}(?:-[0-9]{1,5})?", item):
            ports = [int(port) for port in item.split("-")]
            if 0 <= ports[0] <= ports[-1] <= 65535:
                return item
    elif (
        field == "protocol"
        and item in {"http", "tls", "quic", "bittorrent", "dns"}
        or field == "network"
        and item in {"tcp", "udp"}
    ):
        return item
    return None


def routing_conditions(row: Object) -> tuple[list[Object], bool]:
    opaque = bool(
        row.keys()
        - {*CONDITION_FIELDS, "type", "ruleTag", "outboundTag", "balancerTag", "domainMatcher"}
    )
    conditions = []
    for field in CONDITION_FIELDS:
        if field not in row:
            continue
        raw = row[field]
        if isinstance(raw, list):
            entries = raw
        elif field in {"ip", "network", "port"} and isinstance(raw, str):
            entries = raw.split(",")
        else:
            entries = [raw] if field == "port" else []
        values = [
            value for item in entries[:3] if (value := condition_value(field, item)) is not None
        ]
        opaque |= not entries or len(values) != len(entries[:3])
        if values:
            conditions.append(
                {"kind": field, "values": values, "remaining": max(0, len(entries) - 3)}
            )
    return conditions, opaque or not conditions


def routing_match(row: Object) -> Object | None:
    if row.keys() - {"type", "domain", "ip", "outboundTag", "balancerTag"}:
        return None
    for key in ("domain", "ip"):
        entries = row.get(key)
        if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], str):
            continue
        if key == "ip" and "domain" not in row:
            value = entries[0]
            try:
                address = (
                    ipaddress.ip_network(value) if "/" in value else ipaddress.ip_address(value)
                )
                return {"kind": "cidr" if "/" in value else "ip", "value": str(address)}
            except ValueError:
                return None
        if key == "domain" and "ip" not in row:
            prefix, _, host = entries[0].partition(":")
            if (
                prefix in {"domain", "full"}
                and len(host) <= 253
                and "." in host
                and all(re.fullmatch(r"[a-zA-Z0-9-]{1,23}", part) for part in host.split("."))
            ):
                return {"kind": "domain" if prefix == "domain" else "exact-domain", "value": host}
    return None
