import hashlib
import ipaddress
import os
import re
import subprocess
import time
import tomllib
import uuid
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import urlsplit

from .config import (
    PEER,
    PROBE,
    Network,
    build,
    chain,
    choose_profile,
    enabled_endpoint,
    override_match,
    pin_address,
    probe_url,
    resolve_host,
    vetted_endpoint,
)
from .management_worker import (
    material,
    replace_rules,
    routing_summary,
    selection_request,
    server_patch,
    subscription_rows,
)
from .model import (
    MAX_STATE,
    MAX_SUBSCRIPTIONS,
    GatewayError,
    Object,
    label,
    load_state,
    obj,
    save_state,
    strict_json,
    sync_directory,
)
from .registry import (
    Endpoint,
    Profile,
    catalog,
    reconcile_identity,
    remember_registry,
    source_profiles,
)
from .subscription import (
    entitlement_usable,
    failed,
    fetch,
    new_subscription,
    private_label,
    refresh,
    subscription_label,
    valid_url,
)

STATE = Path("/var/lib/kvazar-gateway/agent/gateway.json")
HWID = Path("/etc/kvazar-gateway/hwid")
POLICY = Path("/etc/kvazar-gateway/endpoint-policy.toml")


def policy_settings() -> Object:
    try:
        info = POLICY.lstat()
    except FileNotFoundError:
        return {}
    if POLICY.is_symlink() or not POLICY.is_file() or info.st_uid != 0 or info.st_mode & 0o022:
        raise GatewayError("Endpoint policy must be a protected root-owned file")
    if info.st_size > 32 * 1024:
        raise GatewayError("Endpoint policy exceeds the size limit")
    try:
        return tomllib.loads(POLICY.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        raise GatewayError("Invalid host endpoint policy") from None


def interface_networks() -> tuple[Network, ...]:
    try:
        result = subprocess.run(
            ("/usr/sbin/ip", "-j", "address", "show"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={"LC_ALL": "C.UTF-8"},
            timeout=3,
            check=True,
        )
        if len(result.stdout) > 256 * 1024:
            raise ValueError
        return tuple(
            ipaddress.ip_interface(f"{address['local']}/{address['prefixlen']}").network
            for interface in strict_json(result.stdout.decode("utf-8"))
            for address in interface.get("addr_info", [])
            if address.get("family") in {"inet", "inet6"}
        )
    except (OSError, ValueError, UnicodeError, KeyError, TypeError, subprocess.SubprocessError):
        raise GatewayError("Could not verify local interface networks") from None


def effective_configuration(
    state: Object,
    now: int,
    *,
    transparent: bool = False,
    lan_dns: str | None = None,
    provenance: list[Object] | None = None,
    paused: bool = False,
) -> Object:
    profile = choose_profile(state, now)
    try:
        return build(
            state,
            policy_settings(),
            now=now,
            protected=interface_networks(),
            transparent=transparent,
            lan_dns=lan_dns,
            provenance=provenance,
            paused=paused,
        )
    except GatewayError as error:
        if profile is None:
            raise
        subscription = subscription_label(state["subscriptions"][profile.source], profile.source)
        raise GatewayError(
            f"Subscription {subscription} / profile {profile.name} ({profile.id[:8]}): {error}"
        ) from None


def probe_plan(state: Object, request: Object, now: int) -> list[Object]:
    method = request["method"]
    source = request["subscription_id"]
    requested = set(request["endpoint_ids"])
    endpoints = {
        endpoint.id: endpoint
        for profile in catalog(state, now)
        if profile.source == source
        for endpoint in profile.endpoints
        if endpoint.id in requested
    }
    protected = interface_networks()
    target: Object | None = None
    if method.startswith("HTTPS_"):
        try:
            url = urlsplit(probe_url(policy_settings().get("probe_url", PROBE)))
            if url.scheme == "https" and url.hostname:
                target = {
                    "address": pin_address(url.hostname, resolve_host, protected),
                    "host": url.hostname,
                    "port": url.port or 443,
                    "path": (url.path or "/") + (f"?{url.query}" if url.query else ""),
                }
        except GatewayError:
            pass
    result = []
    for identifier in request["endpoint_ids"]:
        endpoint = endpoints.get(identifier)
        row: Object = {"endpoint_id": identifier}
        if endpoint is None or not enabled_endpoint(endpoint, state["server_settings"]):
            row["reason_code"] = "ENDPOINT_UNAVAILABLE"
        elif endpoint.transport not in {"raw", "xhttp"}:
            row["reason_code"] = "UNSUPPORTED_TRANSPORT"
        else:
            try:
                outbound = vetted_endpoint(endpoint.outbound, resolve_host, protected)
                stream = outbound["streamSettings"]
                if chain(outbound, "outbound"):
                    row["reason_code"] = "UNSUPPORTED_CHAIN"
                elif method == "TCP" and stream.get("tlsSettings", {}).get("alpn") in (
                    ["h3"],
                    "h3",
                ):
                    row["reason_code"] = "UNSUPPORTED_TRANSPORT"
                elif method.startswith("HTTPS_") and target is None:
                    row["reason_code"] = "PROBE_DESTINATION_UNAVAILABLE"
                else:
                    server = outbound["settings"]
                    if "vnext" in server:
                        server = server["vnext"][0]
                    row.update(address=server["address"], port=server["port"])
                    if target is not None:
                        row.update(outbound=outbound, target=target)
            except GatewayError:
                row["reason_code"] = "ENDPOINT_NOT_ADMITTED"
        result.append(row)
    return result


def lookup(rows: Object, identifier: str) -> Object:
    row = rows.get(identifier)
    if not isinstance(row, dict):
        raise GatewayError("Unknown ID")
    return row


def identifier_for(options: Iterable[tuple[str, str]], reference: str, kind: str) -> str:
    choices = list(options)
    if any(identifier == reference for identifier, _ in choices):
        return reference
    name = reference.casefold()
    short = re.fullmatch(r"[0-9a-f]{4,23}", name) is not None
    matches = {
        identifier
        for identifier, display in choices
        if name == display.casefold() or (short and identifier.startswith(name))
    }
    if len(matches) > 1:
        raise GatewayError(f"Ambiguous {kind}. Use a longer ID or a unique name")
    if not matches:
        raise GatewayError(f"Unknown {kind}. List the available entries")
    return matches.pop()


def input_label(value: str) -> str:
    sanitized = label(value, "")
    if not sanitized:
        raise GatewayError("Use a short display label without credentials")
    return sanitized


def edit_subscription(data: Object, request: Object) -> None:
    if (
        request.get("url") is not None
        and request.get("token") is None
        and valid_url(data["url"])[:2] != valid_url(request["url"])[:2]
    ):
        data.pop("token", None)
    for key in (
        "name",
        "url",
        "token",
        "user_agent",
        "device_model",
        "provider",
        "interval",
        "cache",
        "userinfo_expiry",
        "provider_interval_hours",
    ):
        value = request.get(key)
        if value is None:
            continue
        if key in {"name", "device_model"}:
            value = input_label(value)
        if key in {"token", "user_agent"} and (
            len(value) > 1024 or not re.fullmatch(r"[\x20-\x7e]*", value)
        ):
            raise GatewayError("Invalid HTTP setting")
        if (
            key in {"url", "token", "user_agent", "device_model", "provider", "userinfo_expiry"}
            and data.get(key) != value
        ):
            data.update(authorized_at=None, raw=None, expires=None, next_refresh=0, status="new")
            if key in {"url", "provider"}:
                data.pop("provider_title", None)
        data[key] = value
    if request.get("use_provider_name"):
        if request.get("name") is not None:
            raise GatewayError("Choose a local name or the subscription title")
        data["name"] = None
    if request.get("clear_token") and data.pop("token", None) is not None:
        data.update(authorized_at=None, raw=None, expires=None, next_refresh=0, status="new")
    if "enabled" in request:
        data["enabled"] = request["enabled"]
        data["next_refresh"] = 0
        if not data["enabled"]:
            data.update(authorized_at=None, status="disabled")
    valid_url(data["url"])
    new_subscription(data["name"], data["url"], data["provider"], data["interval"], data["cache"])
    if any(
        request.get(key) is not None for key in ("interval", "cache", "provider_interval_hours")
    ):
        data["next_refresh"] = 0


def refresh_one(state: Object, identifier: str, now: int) -> str:
    data = lookup(state["subscriptions"], identifier)
    if not data["enabled"]:
        raise GatewayError("Subscription is disabled")
    previous = source_profiles(identifier, data)
    hwid = (
        HWID.read_text(encoding="utf-8").strip()
        if data["provider"] in {"auto", "remnawave"}
        else ""
    )
    try:
        reply = fetch(data, hwid)
    except GatewayError:
        failed(data, "transport-error", now)
    else:
        now = max(now, int(time.time()))
        refresh(data, reply, now)
        if data["status"] == "ready":
            reconcile_identity(identifier, data, previous)
    data["last_refresh"] = now
    if data["status"] in {"ready", "denied", "expired", "empty"}:
        remember_registry(state, identifier, now)
    return str(data["status"])


def subscriptions(state: Object, request: Object, now: int) -> object:
    records = state["subscriptions"]
    action = request["action"]
    if action == "list":
        return [
            {
                "id": key,
                "name": subscription_label(item, key),
                "local_name": private_label(item.get("name"), item) or None,
                "provider_title": private_label(item.get("provider_title"), item) or None,
                "provider": item["provider"],
                "enabled": item["enabled"],
                "status": item["status"],
                "expires": item.get("expires"),
                "interval_seconds": item["interval"],
                "next_refresh": item["next_refresh"],
                "usable": entitlement_usable(item, now),
            }
            for key, item in records.items()
        ]
    if action == "add":
        if len(records) >= MAX_SUBSCRIPTIONS:
            raise GatewayError("Subscription limit reached")
        identifier = uuid.uuid4().hex[:24]
        data = new_subscription(
            None,
            request.get("url") or "",
            request.get("provider") or "auto",
            request["interval"] if request.get("interval") is not None else 3600,
            request["cache"] if request.get("cache") is not None else 72 * 3600,
        )
        edit_subscription(data, request)
        records[identifier] = data
        return {"id": identifier}
    if request.get("exact") and request["id"] not in records:
        raise GatewayError("Unknown subscription")
    identifier = identifier_for(
        ((key, subscription_label(item, key)) for key, item in records.items()),
        request["id"],
        "subscription",
    )
    data = lookup(records, identifier)
    if action == "edit":
        edit_subscription(data, request)
        if not data["enabled"]:
            remember_registry(state, identifier, now)
    elif action == "remove":
        del records[identifier]
        remember_registry(state, identifier, now)
    elif action in {"enable", "disable"}:
        data["enabled"] = action == "enable"
        data["next_refresh"] = 0
        if action == "disable":
            data.update(authorized_at=None, status="disabled")
        remember_registry(state, identifier, now)
    elif action == "refresh":
        status = refresh_one(state, identifier, now)
        return {
            "status": status,
            "id": identifier,
            "name": subscription_label(data, identifier),
            "profiles": len(source_profiles(identifier, data))
            if entitlement_usable(data, max(now, int(time.time())))
            else 0,
            "next_refresh": data["next_refresh"],
        }
    else:
        raise GatewayError("Unknown subscription operation")
    return {"id": identifier}


def connection(state: Object, request: Object, now: int) -> object:
    data = state["connection"]
    if request["action"] == "show":
        return describe_connection(state, now)
    if request["action"] == "pool":
        profile = choose_profile(state, now)
        if profile is None:
            return {"eligible": [], "selected": []}
        candidates = {
            entry.id: enabled_endpoint(entry, state["server_settings"], automatic=True)
            for entry in profile.endpoints
        }
        effective = []
        if data["mode"] == "GATEWAY_AUTO":
            config = effective_configuration(state, now)
            effective = [
                entry["tag"][len(PEER) :]
                for entry in config["outbounds"]
                if entry["tag"].startswith(PEER)
            ]
        return {
            "eligible": sorted(key for key, eligible in candidates.items() if eligible),
            "selected": effective,
            "members": [
                {
                    "id": entry.id,
                    "name": endpoint_name(state, entry),
                    "transport": entry.transport,
                    "eligible": candidates[entry.id],
                    "selected": entry.id in effective,
                }
                for entry in profile.endpoints
            ],
        }
    if request["action"] != "set":
        raise GatewayError("Unknown connection operation")
    selection = dict(request)
    if selection.get("sources") is not None:
        options = [
            (key, subscription_label(item, key)) for key, item in state["subscriptions"].items()
        ]
        selection["sources"] = [
            identifier_for(options, item, "subscription") for item in selection["sources"]
        ]
    profiles = catalog(state, now)
    if selection.get("profile"):
        sources = selection.get("sources")
        options = [
            (item.id, item.name) for item in profiles if not sources or item.source in sources
        ]
        profile_id = identifier_for(options, selection["profile"], "profile")
        selection["profile"] = profile_id
        if not sources:
            selection["sources"] = sorted(
                {item.source for item in profiles if item.id == profile_id}
            )
    for key in ("mode", "sources", "profile", "pool", "strategy"):
        if selection.get(key) is not None:
            data[key] = selection[key]
    if (
        data["mode"] == "DISABLED"
        and selection.get("sources") is None
        and selection.get("mode") == "DISABLED"
    ):
        data.update(profile=None, sources=[], endpoint=None)
    if len(set(data["sources"])) != len(data["sources"]) or any(
        key not in state["subscriptions"] for key in data["sources"]
    ):
        raise GatewayError("Unknown or repeated subscription source")
    if data["mode"] in {"MANUAL", "GATEWAY_AUTO"} and len(data["sources"]) != 1:
        raise GatewayError("TEST selection requires exactly one subscription source")
    if any(selection.get(key) is not None for key in ("endpoint", "whitelist", "blacklist")):
        chosen = choose_profile(state, now)
        if chosen is None:
            raise GatewayError("Select a profile before choosing endpoints")
        options = [(entry.id, endpoint_name(state, entry)) for entry in chosen.endpoints]
        if selection.get("endpoint") is not None:
            reference = selection["endpoint"]
            physical = {entry.server for entry in chosen.endpoints if entry.server == reference}
            data["endpoint"] = (
                reference if physical else identifier_for(options, reference, "endpoint")
            )
        for key in ("whitelist", "blacklist"):
            if selection.get(key) is not None:
                data[key] = [identifier_for(options, entry, "endpoint") for entry in selection[key]]
    return describe_connection(state, now)


def endpoint_name(state: Object, endpoint: Endpoint) -> str:
    return label(state["server_settings"].get(endpoint.id, {}).get("name"), endpoint.name)


def describe_connection(state: Object, now: int) -> Object:
    data = state["connection"]
    profiles = [
        entry
        for entry in catalog(state, now)
        if entry.source in data["sources"] and (not data["profile"] or entry.id == data["profile"])
    ]
    profile = profiles[0] if len(profiles) == 1 else None
    peer = (
        next((entry for entry in profile.endpoints if entry.id == data["endpoint"]), None)
        if profile
        else None
    )
    return {
        **data,
        "effective_profile": profile.id if profile else None,
        "profile_name": profile.name if profile else None,
        "endpoint_name": endpoint_name(state, peer) if peer else None,
        "source_names": {
            key: subscription_label(state["subscriptions"][key], key)
            for key in data["sources"]
            if key in state["subscriptions"]
        },
    }


def server_rows(state: Object, profiles: list[Profile]) -> list[Object]:
    memberships: dict[str, list[Profile]] = {}
    preferred: dict[str, Endpoint] = {}
    for profile in profiles:
        for endpoint in profile.endpoints:
            memberships.setdefault(endpoint.id, []).append(profile)
            if (
                endpoint.id not in preferred
                or endpoint.name_priority > preferred[endpoint.id].name_priority
            ):
                preferred[endpoint.id] = endpoint
    records = []
    for key in dict.fromkeys((*state["registry"], *preferred)):
        entry = state["registry"].get(key, {})
        local = state["server_settings"].get(key, {})
        candidate = preferred.get(key)
        upstream = candidate.name if candidate else label(entry.get("name"), f"Endpoint {key[:8]}")
        records.append(
            {
                **entry,
                **local,
                "id": key,
                "name": label(local.get("name"), upstream),
                "provider_name": upstream,
                "source": memberships[key][0].source if candidate else entry.get("source"),
                "provider_eligible": candidate.eligible if candidate else False,
                "present": candidate is not None,
                "ambiguous": candidate.ambiguous if candidate else False,
                "country_code": candidate.country_code if candidate else None,
                "transport": candidate.transport if candidate else None,
                "profiles": [
                    {"id": item.id, "name": item.name} for item in memberships.get(key, [])
                ],
                "availability": "unknown",
                "latency_ms": None,
            }
        )
    return records


def server_info(state: Object, request: Object, now: int) -> object:
    action = request["action"]
    records = server_rows(state, catalog(state, now))
    if action == "list":
        return records
    if action == "confirm-replacement":
        candidate = request["id"]
        row = next(
            (item for item in records if item["id"] == candidate and item["ambiguous"]), None
        )
        if row is None:
            raise GatewayError("Confirmation requires the full ID of an ambiguous endpoint")
        source = row["source"]
        sub = state["subscriptions"][source]
        identity = sub["identity"]
        keys = [
            key for key in identity["ambiguous"] if identity["endpoints"].get(key, key) == candidate
        ]
        if len(keys) != 1:
            raise GatewayError("Endpoint confirmation does not identify a unique replacement")
        previous = request.get("replaces")
        if previous is not None:
            old = state["registry"].get(previous, {})
            if old.get("source") != source or any(
                item["id"] == previous and item["present"] for item in records
            ):
                raise GatewayError(
                    "Replacement requires the full ID of an absent endpoint in the same subscription"
                )
            if candidate in state["server_settings"]:
                raise GatewayError("Replacement candidate already has local settings")
            identity["endpoints"][keys[0]] = previous
        identity["ambiguous"].remove(keys[0])
        remember_registry(state, source, now)
        return {"id": previous or candidate}
    if request.get("exact") and not any(record["id"] == request["id"] for record in records):
        raise GatewayError("Unknown endpoint")
    identifier = identifier_for(
        ((row["id"], row["name"]) for row in records), request["id"], "endpoint"
    )
    settings = state["server_settings"].setdefault(identifier, {})
    if request.get("name"):
        settings["name"] = input_label(request["name"])
    if request.get("purpose"):
        settings["purpose"] = input_label(request["purpose"])
    if request.get("notes") is not None:
        if len(request["notes"]) > 256 or (request["notes"] and not request["notes"].isprintable()):
            raise GatewayError("Invalid endpoint notes")
        settings["notes"] = request["notes"]
    for key in ("enabled", "auto"):
        if request.get(key) is not None:
            settings[key] = request[key]
    server_patch(request, settings)
    return {"id": identifier}


def routing(state: Object, request: Object) -> object:
    rules: list[Object] = state["overrides"]
    action = request["action"]
    if action == "list":
        return rules
    if action == "add":
        if len(rules) >= 128:
            raise GatewayError("Routing rule limit reached")
        rule: Object = {"id": uuid.uuid4().hex[:24], "enabled": True}
        rules.append(rule)
    else:
        identifier = identifier_for(
            ((row["id"], row.get("name", "")) for row in rules), request["id"], "routing rule"
        )
        rule = next(entry for entry in rules if entry["id"] == identifier)
    if action == "remove":
        rules.remove(rule)
    elif action == "move":
        index = request["position"] - 1
        if not 0 <= index < len(rules):
            raise GatewayError("Position is outside the routing rule list")
        rules.remove(rule)
        rules.insert(index, rule)
    elif action in {"enable", "disable"}:
        rule["enabled"] = action == "enable"
    elif action in {"add", "edit"}:
        for key in ("kind", "value", "name", "target"):
            if request.get(key) is not None:
                rule["action" if key == "target" else key] = (
                    input_label(request[key]) if key == "name" else request[key]
                )
        override_match(rule["kind"], rule["value"])
    else:
        raise GatewayError("Unknown routing operation")
    return {"id": rule["id"]}


def commit_id(path: Path) -> str | None:
    # Atomic rename retains the inode. Include the bytes to distinguish a replaced
    # snapshot without making the identity depend on entitlement or the clock.
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_STATE + 1)
            inode = os.fstat(stream.fileno()).st_ino
    except FileNotFoundError:
        return None
    if len(data) > MAX_STATE or inode == 0:
        raise GatewayError("Cannot identify the native state snapshot")
    return f"{inode:x}-{hashlib.sha256(data).hexdigest()}"


def run_worker(request: Object, path: Path = STATE) -> object:
    pending = path.with_name(".gateway-next.json")
    command = request["command"]
    if command == "prepared":
        return {"prepared": pending.is_file()}
    if command == "management-commit-id":
        return {"commit_id": commit_id(pending if request.get("staged") else path)}
    if command == "discard":
        pending.unlink(missing_ok=True)
        sync_directory(path.parent)
        return {"discarded": True}
    if command == "commit":
        if "commit_id" in request and request["commit_id"] != commit_id(pending):
            raise GatewayError("Prepared native state changed before commit")
        pending.replace(path)
        sync_directory(path.parent)
        return {"committed": True}
    state = load_state(pending if request.get("staged") else path)
    now = int(time.time())
    prepared = request.get("prepare", False)
    match command:
        case "management-probes":
            return probe_plan(state, request, now)
        case "management-snapshot":
            admitted = catalog(state, now)
            return {
                "material": material(state, now),
                "running": state["running"],
                "selection": describe_connection(state, now),
                "subscriptions": subscription_rows(state, now),
                "rules": state["overrides"],
                "profiles": [
                    {
                        "id": item.id,
                        "source": item.source,
                        "name": item.name,
                        "endpoints": [entry.id for entry in item.endpoints],
                        "transports": sorted({entry.transport for entry in item.endpoints}),
                    }
                    for item in admitted
                ],
                "servers": [
                    {
                        key: value
                        for key, value in entry.items()
                        if key
                        in {
                            "id",
                            "source",
                            "name",
                            "profiles",
                            "transport",
                            "enabled",
                            "auto",
                            "labels",
                            "category",
                            "country_code",
                            "present",
                            "ambiguous",
                        }
                    }
                    for entry in server_rows(state, admitted)
                ],
            }
        case "management-selection" | "management-rules":
            if command == "management-selection":
                candidate = obj(
                    connection(state, selection_request(state, request["selection"], now), now)
                )
            else:
                candidate = {"rule_ids": replace_rules(state, request["change"])}
            if request.get("build") and state["connection"]["mode"] != "DISABLED":
                candidate["config"] = effective_configuration(
                    state,
                    now,
                    transparent=request["transparent"],
                    lan_dns=request.get("lan_dns"),
                    paused=request.get("paused", False),
                )
            if request.get("persist"):
                save_state(pending, state)
            return candidate
        case "management-source-rules":
            profile = next(
                (entry for entry in catalog(state, now) if entry.id == request["profile_id"]), None
            )
            if profile is None:
                raise GatewayError("Unknown profile")
            return routing_summary(
                profile.config.get("routing", {}).get("rules", []),
                {
                    item["tag"]: item["protocol"]
                    for item in profile.config.get("outbounds", [])
                    if isinstance(item.get("tag"), str) and isinstance(item.get("protocol"), str)
                },
            )
        case "plan":
            if not state["running"] and not request.get("validate"):
                return {"running": False}
            provenance: list[Object] | None = [] if request.get("routing_provenance") else None
            config = effective_configuration(
                state,
                now,
                transparent=request.get("transparent", False),
                lan_dns=request.get("lan_dns"),
                provenance=provenance,
                paused=request.get("paused", False),
            )
            plan_result: Object = {"running": True, "config": config}
            if provenance is not None:
                plan_result["routing_provenance"] = provenance
            return plan_result
        case "status":
            return {
                "running_requested": state["running"],
                "connection": describe_connection(state, now),
                "subscriptions": len(state["subscriptions"]),
            }
        case "profiles":
            return [
                {
                    "id": profile.id,
                    "source": profile.source,
                    "subscription_name": subscription_label(
                        state["subscriptions"][profile.source], profile.source
                    ),
                    "name": profile.name,
                    "endpoints": [endpoint.id for endpoint in profile.endpoints],
                    "transports": sorted({endpoint.transport for endpoint in profile.endpoints}),
                    "provider_balancers": bool(profile.config.get("routing", {}).get("balancers")),
                }
                for profile in catalog(state, now)
            ]
        case "subscription":
            result = subscriptions(state, request, now)
        case "connection":
            result = connection(state, request, now)
        case "server":
            result = server_info(state, request, now)
        case "routing":
            result = routing(state, request)
        case "tick":
            due = sorted(
                key
                for key, item in state["subscriptions"].items()
                if item["enabled"] and now >= item["next_refresh"]
            )
            if not due:
                result = {"refreshed": None}
                return {"prepared": False, "result": result} if prepared else result
            identifier = next((key for key in due if key > state["cursor"]), due[0])
            state["cursor"] = identifier
            result = {"refreshed": identifier, "status": refresh_one(state, identifier, now)}
        case "expire":
            expired = []
            for key, item in state["subscriptions"].items():
                if isinstance(item.get("authorized_at"), int) and not entitlement_usable(item, now):
                    status = (
                        "expired"
                        if isinstance(item.get("expires"), int) and now >= item["expires"]
                        else "lease-expired"
                    )
                    item.update(authorized_at=None, status=status)
                    expired.append(key)
            for key in expired:
                remember_registry(state, key, now)
            result = {"expired": expired}
            if not expired:
                return {"prepared": False, "result": result} if prepared else result
        case "start" | "stop":
            state["running"] = command == "start"
            result = {"running_requested": state["running"]}
        case _:
            raise GatewayError("Unknown Gateway operation")
    if request.get("action") not in {"list", "show", "pool"}:
        save_state(pending if prepared else path, state)
    return {"prepared": True, "result": result} if prepared else result
