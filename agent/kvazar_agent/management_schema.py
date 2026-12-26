import ipaddress
import re
import uuid
from zoneinfo import ZoneInfoNotFoundError

from .local_dns import entries
from .management_journal import APIError
from .model import Object
from .runtime import (
    MAX_DAILY_TIMES,
    MAX_PROXY_RESTART_INTERVAL,
    MIN_PROXY_RESTART_INTERVAL,
    DailySchedule,
)

BODY_LIMIT = 65536
REPLY_LIMIT = 131072
PROBE_LIMIT = 8
PAGE = {"limit", "cursor"}
MODES = {"TEST", "GATEWAY", "DIRECT"}
READS = {
    "status.get": set(),
    "monitoring.get": set(),
    "updates.get": set(),
    "artifacts.list": PAGE,
    "capabilities.list": set(),
    "operations.get": {"operation_id"},
    "diagnostics.get": {"view"},
    "subscriptions.list": PAGE,
    "profiles.list": PAGE | {"subscription_id"},
    "servers.list": PAGE | {"subscription_id", "profile_id"},
    "connection.get": set(),
    "connection.pool": PAGE,
    "runtime.maintenance.get": set(),
    "routing.list": PAGE,
    "routing.view": PAGE | {"view", "profile_id"},
    "routing.export": set(),
    "devices.list": PAGE,
    "device_groups.list": PAGE,
    "network.get": set(),
    "dhcpv4.get": set(),
    "dns.records": set(),
}
SUBSCRIPTION = {
    "name",
    "enabled",
    "url",
    "credential",
    "provider",
    "interval_seconds",
    "cache_hours",
    "user_agent",
    "device_model",
    "userinfo_expiry",
    "provider_interval_hours",
}
WRITES = {
    "subscriptions.create": ({"url"}, SUBSCRIPTION),
    "subscriptions.update": ({"subscription_id"}, SUBSCRIPTION),
    "subscriptions.delete": ({"subscription_id"}, set()),
    "subscriptions.refresh": ({"subscription_id"}, set()),
    "servers.update": ({"endpoint_id"}, {"name", "enabled", "auto_eligible", "labels", "category"}),
    "servers.probe": ({"subscription_id", "endpoint_ids", "method"}, set()),
    "connection.set": ({"selection"}, set()),
    "connection.switch": ({"selection"}, {"confirm_auto_exit"}),
    "connection.validate": ({"selection"}, set()),
    "runtime.start": (set(), set()),
    "runtime.stop": (set(), set()),
    "runtime.restart": (set(), set()),
    "runtime.maintenance.set": (set(), {"restart_interval_seconds", "daily_schedule"}),
    "runtime.pause": ({"confirm"}, set()),
    "runtime.resume": ({"confirm"}, set()),
    "routing.validate": ({"change"}, set()),
    "routing.update": ({"change"}, set()),
    "mode.prepare": (
        {"target", "session_context"},
        {"enrollment", "lan_gateway", "upstream_restored"},
    ),
    "mode.set": ({"plan_id", "confirm", "session_context"}, set()),
    "devices.update": ({"device_id"}, {"name", "group_id"}),
    "devices.set_policy": ({"device_id", "policy"}, {"ipv4"}),
    "device_groups.create": ({"name"}, set()),
    "device_groups.update": ({"group_id", "name"}, set()),
    "device_groups.delete": ({"group_id"}, set()),
    "network.prepare": ({"change", "session_context"}, set()),
    "network.apply": ({"plan_id", "confirm", "session_context"}, set()),
    "dns.replace": ({"records"}, set()),
}
LATER = {
    "events.list",
    "diagnostics.export",
    "diagnostics.set_log_level",
    "artifacts.update",
    "artifacts.rollback",
    "host.get",
    "settings.origin.prepare",
    "settings.origin.apply",
    "settings.origin.confirm",
}
RULE_FIELDS = {"name", "kind", "value", "action", "enabled"}


def invalid(field: str, reason: str) -> APIError:
    return APIError("INVALID_REQUEST", field=field, reason=reason)


def fields(value: object, required: set[str], optional: set[str], name: str) -> Object:
    if not isinstance(value, dict):
        raise invalid(name, "TYPE")
    if required - value.keys():
        raise invalid(name, "REQUIRED")
    if value.keys() - required - optional:
        raise invalid(name, "UNSUPPORTED")
    return value


def string(value: object, name: str, limit: int = 256) -> str:
    if not isinstance(value, str):
        raise invalid(name, "TYPE")
    if not 0 < len(value) <= limit or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise invalid(name, "RANGE")
    return value


def choice(value: object, candidates: set[str], name: str) -> str:
    if not isinstance(value, str) or value not in candidates:
        raise invalid(name, "UNSUPPORTED")
    return value


def integer(value: object, minimum: int, maximum: int, name: str) -> int:
    if type(value) is not int:
        raise invalid(name, "TYPE")
    if not minimum <= value <= maximum:
        raise invalid(name, "RANGE")
    return value


def identifier(value: object, name: str) -> str:
    result = string(value, name, 96)
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", result):
        raise invalid(name, "FORMAT")
    return result


def boolean(value: object, name: str) -> None:
    if type(value) is not bool:
        raise invalid(name, "TYPE")


def array(value: object, name: str, maximum: int = 128) -> list[object]:
    if not isinstance(value, list):
        raise invalid(name, "TYPE")
    if len(value) > maximum:
        raise invalid(name, "RANGE")
    return value


def idempotency(value: object) -> None:
    if not isinstance(value, str):
        raise invalid("idempotency_key", "TYPE")
    try:
        key = uuid.UUID(value)
    except ValueError:
        raise invalid("idempotency_key", "FORMAT") from None
    if key.version != 7 or str(key) != value:
        raise invalid("idempotency_key", "FORMAT")


def unavailable(capability: str, reason: str = "NATIVE_GAP") -> APIError:
    return APIError("CAPABILITY_UNAVAILABLE", capability_id=capability, reason_code=reason)


def selection(value: object) -> Object:
    name = "selection"
    mode = choice(
        value.get("mode") if isinstance(value, dict) else None,
        {"PROVIDER_PROFILE", "MANUAL", "GATEWAY_AUTO", "DISABLED"},
        name,
    )
    if mode == "GATEWAY_AUTO":
        data = fields(value, {"mode", "sources", "pool", "strategy"}, {"probe", "fallback"}, name)
        sources = array(data["sources"], name, 8)
        if len(sources) != 1 or data["strategy"] != "leastPing" or "probe" in data:
            raise unavailable("connection.auto.advanced")
        for source in sources:
            source_data = fields(source, {"subscription_id", "profile_id"}, set(), name)
            for key, entry in source_data.items():
                identifier(entry, key)
        pool = fields(data["pool"], {"kind"}, {"endpoint_ids"}, name)
        kind = choice(pool["kind"], {"ALL", "WHITELIST", "BLACKLIST"}, name)
        fields(pool, {"kind"} if kind == "ALL" else {"kind", "endpoint_ids"}, set(), name)
        for entry in array(pool.get("endpoint_ids", []), name):
            identifier(entry, "endpoint_id")
        if "fallback" in data and data["fallback"] != {"kind": "BLOCK"}:
            raise unavailable("connection.auto.advanced")
        return data
    source_keys = {"subscription_id", "profile_id"}
    keys = source_keys | ({"endpoint_id"} if mode == "MANUAL" else set())
    data = fields(
        value,
        {"mode"} | (keys if mode != "DISABLED" else set()),
        source_keys if mode == "DISABLED" else set(),
        name,
    )
    for key in keys & data.keys():
        identifier(data[key], key)
    return data


def rule(value: object, *, partial: bool = False) -> None:
    data = fields(value, set() if partial else RULE_FIELDS, RULE_FIELDS, "rule")
    for key in {"name", "value"} & data.keys():
        string(data[key], key, 512)
    if "enabled" in data:
        boolean(data["enabled"], "enabled")
    if "kind" in data:
        choice(data["kind"], {"domain", "exact-domain", "ip", "cidr"}, "kind")
    if "action" in data:
        choice(data["action"], {"DIRECT", "PROXY", "BLOCK", "DEFAULT"}, "action")


def rule_change(value: object) -> None:
    data = fields(
        value,
        {"action"},
        {"rule", "rule_id", "fields", "rule_ids", "format_version", "rules"},
        "change",
    )
    keys = {
        "ADD": {"rule"},
        "EDIT": {"rule_id", "fields"},
        "REMOVE": {"rule_id"},
        "REORDER": {"rule_ids"},
        "IMPORT_REPLACE": {"format_version", "rules"},
    }
    action = choice(data["action"], set(keys), "action")
    fields(data, {"action"} | keys[action], set(), "change")
    if "rule" in data:
        rule(data["rule"])
    if "fields" in data:
        rule(data["fields"], partial=True)
    if "rule_id" in data:
        identifier(data["rule_id"], "rule_id")
    if "rule_ids" in data:
        for entry in array(data["rule_ids"], "rule_ids"):
            identifier(entry, "rule_ids")
    if "rules" in data:
        integer(data["format_version"], 1, 1, "format_version")
        for entry in array(data["rules"], "rules"):
            rule(entry)


def params_for(method: str, value: object) -> Object:
    if method in READS:
        data = fields(
            value,
            {"operation_id"} if method == "operations.get" else set(),
            READS[method],
            "params",
        )
    elif method in WRITES:
        required, optional = WRITES[method]
        required = required | {"idempotency_key"}
        if method not in {"runtime.stop", "subscriptions.refresh"}:
            required |= {"expected_revision"}
        data = fields(value, required, optional, "params")
        idempotency(data["idempotency_key"])
    elif method in LATER:
        raise unavailable(method, "LATER_STAGE")
    else:
        raise invalid("operation", "UNSUPPORTED")
    for key, entry in data.items():
        if key.endswith("_id") or key in {"expected_revision", "session_context"}:
            identifier(entry, key)
    if method == "runtime.maintenance.set":
        name = "restart_interval_seconds"
        if (name in data) == ("daily_schedule" in data):
            raise invalid("params", "REQUIRED")
        if name in data:
            interval = integer(data[name], 0, MAX_PROXY_RESTART_INTERVAL, name)
            if 0 < interval < MIN_PROXY_RESTART_INTERVAL:
                raise invalid(name, "RANGE")
        else:
            daily = fields(data["daily_schedule"], {"timezone", "times"}, set(), "daily_schedule")
            timezone = string(daily["timezone"], "daily_schedule.timezone", 64)
            times = tuple(
                string(item, "daily_schedule.times", 5)
                for item in array(daily["times"], "daily_schedule.times", MAX_DAILY_TIMES)
            )
            try:
                DailySchedule(timezone, times).zone()
            except ZoneInfoNotFoundError:
                raise invalid("daily_schedule.timezone", "UNSUPPORTED") from None
            except ValueError:
                raise invalid("daily_schedule", "FORMAT") from None
            data["daily_schedule"] = {"timezone": timezone, "times": sorted(times)}
    if method == "dns.replace":
        try:
            data = {**data, "records": entries(data["records"])}
        except ValueError:
            raise invalid("records", "RANGE") from None
    if "limit" in data:
        integer(data["limit"], 1, 100, "limit")
    if "cursor" in data:
        string(data["cursor"], "cursor", 256)
    if method.startswith("subscriptions.") and method in WRITES:
        for key in {"name", "url", "user_agent", "device_model"} & data.keys():
            if key != "name" or data[key] is not None:
                string(data[key], key, 4096 if key == "url" else 1024)
        for key in {"enabled", "userinfo_expiry", "provider_interval_hours"} & data.keys():
            boolean(data[key], key)
        if "provider" in data:
            choice(data["provider"], {"auto", "remnawave", "generic"}, "provider")
        for key in {"interval_seconds", "cache_hours"} & data.keys():
            integer(data[key], 1, 31_536_000, key)
        if "credential" in data:
            item = fields(data["credential"], {"action"}, {"token"}, "credential")
            action = choice(item["action"], {"REPLACE", "CLEAR"}, "credential")
            fields(
                item,
                {"action", "token"} if action == "REPLACE" else {"action"},
                set(),
                "credential",
            )
            if action == "REPLACE":
                string(item["token"], "credential", 1024)
    if "selection" in data:
        selection(data["selection"])
    if method == "connection.switch":
        chosen = data["selection"]
        if (
            chosen["mode"] not in {"PROVIDER_PROFILE", "MANUAL"}
            or not {"subscription_id", "profile_id"} <= chosen.keys()
            or (chosen["mode"] == "MANUAL" and "endpoint_id" not in chosen)
        ):
            raise invalid("selection", "UNSUPPORTED")
        if "confirm_auto_exit" in data:
            boolean(data["confirm_auto_exit"], "confirm_auto_exit")
    if method == "servers.probe":
        choice(data["method"], {"ICMP", "TCP", "HTTPS_HEAD", "HTTPS_GET"}, "method")
        endpoints = array(data["endpoint_ids"], "endpoint_ids")
        if not 1 <= len(endpoints) <= PROBE_LIMIT:
            raise invalid("endpoint_ids", "RANGE")
        for endpoint in endpoints:
            identifier(endpoint, "endpoint_ids")
        if len(set(endpoints)) != len(endpoints):
            raise invalid("endpoint_ids", "DUPLICATE")
    if method.startswith("routing.") and "change" in data:
        rule_change(data["change"])
    if method == "mode.prepare":
        target = choice(data["target"], MODES, "target")
        if target == "GATEWAY":
            kind = "lan_gateway" if "lan_gateway" in data else "enrollment"
            if {"lan_gateway", "enrollment"} <= data.keys() or "upstream_restored" in data:
                raise invalid("target", "UNSUPPORTED")
            keys = (
                {"interface", "upstream_ipv4"}
                if kind == "lan_gateway"
                else {"interface", "client_ipv4", "client_mac"}
            )
            for key, entry in fields(data.get(kind), keys, set(), kind).items():
                string(entry, key, 64)
        elif {"lan_gateway", "enrollment"} & data.keys():
            raise invalid("target", "UNSUPPORTED")
        elif "upstream_restored" in data:
            if target != "DIRECT":
                raise invalid("upstream_restored", "UNSUPPORTED")
            boolean(data["upstream_restored"], "upstream_restored")
    if method == "mode.set":
        choice(data["confirm"], MODES, "confirm")
    if method in {"runtime.pause", "runtime.resume"} and data["confirm"] is not True:
        raise invalid("confirm", "REQUIRED")
    if method == "devices.set_policy":
        choice(data["policy"], {"ROUTING_RULES", "VPN_ONLY", "DIRECT", "BLOCKED"}, "policy")
        if "ipv4" in data:
            if data["policy"] != "DIRECT":
                raise invalid("ipv4", "UNSUPPORTED")
            try:
                ipaddress.IPv4Address(string(data["ipv4"], "ipv4", 15))
            except ValueError:
                raise invalid("ipv4", "FORMAT") from None
    if method == "network.prepare":
        value = data["change"] if isinstance(data["change"], dict) else {}
        if value.get("kind") == "DHCPV4_HOST":
            action = choice(value.get("action"), {"PREPARE", "COMMIT", "RESTORE"}, "change.action")
            if action == "PREPARE":
                fields(value, {"kind", "action", "values"}, {"provider"}, "change")
                if "provider" in value and value["provider"] != "EXTERNAL":
                    raise invalid("change.provider", "FORMAT")
                external = value.get("provider") == "EXTERNAL"
                pool = set() if external else {"pool_start", "pool_end"}
                static = fields(
                    value["values"],
                    {"interface", "address", "prefix", "gateway", "dns"} | pool,
                    set(),
                    "change.values",
                )
                for name in ("interface", "address", "gateway", *sorted(pool)):
                    string(static[name], f"change.values.{name}", 15)
                integer(static["prefix"], 8, 29, "change.values.prefix")
                for address in array(static["dns"], "change.values.dns", 3):
                    string(address, "change.values.dns", 15)
            elif action == "RESTORE":
                fields(value, {"kind", "action", "router_dhcp_restored"}, set(), "change")
                if value["router_dhcp_restored"] is not True:
                    raise APIError("CONFIRMATION_REQUIRED", reason_code="RESTORE_ROUTER_DHCP_FIRST")
            else:
                fields(value, {"kind", "action"}, set(), "change")
            return data
        if value.get("kind") != "DHCPV4":
            raise unavailable("network.prepare")
        change = fields(value, {"kind", "action"}, {"settings", "router_dhcp_disabled"}, "change")
        action = choice(change["action"], {"CONFIGURE", "ENABLE", "DISABLE"}, "change.action")
        expected = {"kind", "action"} | (
            {"settings"}
            if action == "CONFIGURE"
            else {"router_dhcp_disabled"}
            if action == "ENABLE"
            else set()
        )
        fields(change, expected, set(), "change")
        if action == "CONFIGURE":
            settings = fields(
                change["settings"],
                {"interface", "start", "end", "dns", "lease_seconds", "reservations"},
                set(),
                "change.settings",
            )
            for name in ("interface", "start", "end"):
                string(settings[name], f"change.settings.{name}", 15)
            integer(settings["lease_seconds"], 120, 604800, "change.settings.lease_seconds")
            for address in array(settings["dns"], "change.settings.dns", 3):
                string(address, "change.settings.dns", 15)
            reservations = settings["reservations"]
            if not isinstance(reservations, dict) or len(reservations) > 256:
                raise invalid("change.settings.reservations", "RANGE")
            for mac, address in reservations.items():
                string(mac, "change.settings.reservations", 17)
                string(address, "change.settings.reservations", 15)
        elif action == "ENABLE" and change["router_dhcp_disabled"] is not True:
            raise APIError(
                "CONFIRMATION_REQUIRED",
                resource_id="dhcpv4",
                reason_code="CONFIRM_ROUTER_DHCP_DISABLED",
            )
    if method == "network.apply":
        boolean(data["confirm"], "confirm")
    if method == "servers.update":
        for key in {"enabled", "auto_eligible"} & data.keys():
            boolean(data[key], key)
        for key in {"name", "category"} & data.keys():
            if key != "category" or data[key] is not None:
                string(data[key], key, 128)
        if "labels" in data:
            for label in array(data["labels"], "labels", 16):
                string(label, "labels", 64)
    return data
