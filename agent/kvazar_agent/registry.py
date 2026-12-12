import copy
import ipaddress
import re
from collections import defaultdict
from dataclasses import dataclass, replace

from .model import Object, digest, label
from .subscription import DOMAIN, entitlement_usable, parse_profiles, private_label

TRANSPORTS = {"raw", "tcp", "xhttp", "splithttp", "ws", "grpc", "httpupgrade", "kcp", "hysteria"}
COUNTRY_FIELDS = {"country", "countryCode", "country_code"}


@dataclass(frozen=True)
class Endpoint:
    id: str
    tag: str
    name: str
    server: str
    purpose: str
    eligible: bool
    outbound: Object
    ambiguous: bool = False
    name_priority: int = 0
    country_code: str | None = None

    @property
    def transport(self) -> str:
        return endpoint_transport(self.outbound)


@dataclass(frozen=True)
class Profile:
    id: str
    source: str
    name: str
    config: Object
    endpoints: tuple[Endpoint, ...]


def endpoint_transport(outbound: Object) -> str:
    stream = outbound.get("streamSettings", {})
    if not isinstance(stream, dict):
        return "unknown"
    network = stream.get("method", stream.get("network", "tcp"))
    if not isinstance(network, str) or network.lower() not in TRANSPORTS:
        return "unknown"
    network = network.lower()
    return {"tcp": "raw", "splithttp": "xhttp"}.get(network, network)


def endpoint_fallback(data: Object, identifier: str) -> str:
    settings = data.get("settings")
    servers = settings.get("vnext") if isinstance(settings, dict) else None
    server = servers[0] if isinstance(servers, list) and len(servers) == 1 else settings
    if isinstance(server, dict):
        address, port = server.get("address"), server.get("port")
        if isinstance(address, str) and type(port) is int and 1 <= port <= 65535:
            try:
                ip = ipaddress.ip_address(address)
            except ValueError:
                if DOMAIN.fullmatch(address) and all(
                    label(part, "") for part in address.split(".")
                ):
                    return f"{address}:{port}"
            else:
                if "/" not in address and "%" not in address:
                    return f"[{ip}]:{port}" if ip.version == 6 else f"{ip}:{port}"
    return f"{endpoint_transport(data).upper()} endpoint {identifier[:8]}"


def endpoint_rows(source: str, config: Object) -> tuple[Endpoint, ...]:
    candidates = []
    for data in config["outbounds"]:
        if data.get("protocol") != "vless" or not isinstance(data.get("tag"), str):
            continue
        signature = {
            key: value
            for key, value in data.items()
            if key
            not in {
                "tag",
                "id",
                "serverId",
                "remarks",
                "purpose",
                "autoEligible",
                "meta",
                *COUNTRY_FIELDS,
            }
        }
        stream = data.get("streamSettings")
        transport = stream.get("network", "tcp") if isinstance(stream, dict) else "unknown"
        identity = data.get("id")
        key = digest(
            [source, "id", identity, transport]
            if isinstance(identity, str)
            else [source, "fingerprint", signature]
        )[:24]
        physical = data.get("serverId")
        server = digest([source, physical])[:24] if isinstance(physical, str) else key
        candidates.append(
            Endpoint(
                key,
                data["tag"],
                endpoint_fallback(data, key),
                server,
                label(data.get("purpose"), ""),
                data.get("autoEligible", True) is True,
                data,
            )
        )
    counts = {entry.id: sum(item.id == entry.id for item in candidates) for entry in candidates}
    return tuple(
        entry
        if counts[entry.id] == 1
        else replace(entry, id=digest([entry.id, entry.outbound["tag"], entry.outbound])[:24])
        for entry in candidates
    )


def profile_key(source: str, config: Object) -> str:
    identity = config.get("id")
    value = (
        [source, "id", identity]
        if isinstance(identity, str)
        else [
            source,
            {key: value for key, value in config.items() if key not in {"remarks", "meta"}},
        ]
    )
    return digest(value)[:24]


def profile_endpoint_rows(source: str, configs: list[Object]) -> list[tuple[Endpoint, ...]]:
    groups = [endpoint_rows(source, config) for config in configs]
    variants: dict[str, set[str]] = defaultdict(set)

    def variant(endpoint: Endpoint) -> str:
        return digest(
            {
                key: value
                for key, value in connection_fields(endpoint.outbound).items()
                if key != "tag"
            }
        )

    for endpoints in groups:
        for endpoint in endpoints:
            if isinstance(endpoint.outbound.get("id"), str):
                variants[endpoint.id].add(variant(endpoint))
    return [
        tuple(
            replace(endpoint, id=digest([endpoint.id, variant(endpoint)])[:24])
            if len(variants.get(endpoint.id, ())) > 1
            else endpoint
            for endpoint in endpoints
        )
        for endpoints in groups
    ]


def source_profiles(source: str, sub: Object, *, aliases: Object | None = None) -> list[Profile]:
    if not sub.get("raw"):
        return []
    if aliases is None:
        aliases = sub.get("identity", {})
    profiles = []

    def display(value: object) -> str:
        return private_label(value, sub) if sub.get("url") else label(value, "")

    configs = parse_profiles(sub["raw"])
    for config, rows in zip(configs, profile_endpoint_rows(source, configs), strict=True):
        endpoints = []
        metadata = config.get("meta")
        name = display(config.get("remarks"))
        if not name and isinstance(metadata, dict):
            name = display(metadata.get("name")) or display(metadata.get("title"))
        for endpoint in rows:
            identifier = aliases.get("endpoints", {}).get(endpoint.id, endpoint.id)
            endpoint_name = display(endpoint.outbound.get("remarks"))
            priority = 3
            if not endpoint_name and len(rows) == 1 and name:
                endpoint_name, priority = name, 2
            if not endpoint_name:
                raw_tag = display(endpoint.tag)
                if raw_tag and not re.fullmatch(
                    r"(?:proxy|vless|outbound|vpn)(?:[-_]?\d+)?", raw_tag, re.I
                ):
                    endpoint_name, priority = raw_tag, 1
                else:
                    endpoint_name, priority = (
                        display(endpoint.name) or f"Endpoint {identifier[:8]}",
                        0,
                    )
            endpoints.append(
                replace(
                    endpoint,
                    id=identifier,
                    name=endpoint_name,
                    name_priority=priority,
                    server=identifier if endpoint.server == endpoint.id else endpoint.server,
                    ambiguous=endpoint.id in aliases.get("ambiguous", []),
                    country_code=country_code(
                        endpoint.outbound,
                        metadata if len(rows) == 1 and isinstance(metadata, dict) else {},
                        endpoint_name,
                    ),
                )
            )
        key = profile_key(source, config)
        identifier = aliases.get("profiles", {}).get(key, key)
        profiles.append(
            Profile(
                identifier,
                source,
                name or (endpoints[0].name if len(endpoints) == 1 else f"Profile {identifier[:8]}"),
                config,
                tuple(endpoints),
            )
        )
    return profiles


def country_code(outbound: Object, metadata: Object, name: str) -> str | None:
    endpoint_metadata = outbound.get("meta")
    for fields in (
        outbound,
        endpoint_metadata if isinstance(endpoint_metadata, dict) else {},
        metadata,
    ):
        codes = {
            value.upper()
            for key in COUNTRY_FIELDS
            if isinstance(value := fields.get(key), str) and re.fullmatch(r"[a-zA-Z]{2}", value)
        }
        if codes:
            return next(iter(codes)) if len(codes) == 1 else None
    flags = set(re.findall(r"[\U0001f1e6-\U0001f1ff]{2}", name))
    if len(flags) != 1:
        return None
    return "".join(chr(ord(char) - 0x1F1E6 + ord("A")) for char in next(iter(flags)))


def endpoint_anchor(endpoint: Endpoint) -> str | None:
    data = endpoint.outbound
    for field in ("id", "serverId"):
        if isinstance(data.get(field), str) and data[field]:
            return digest([field, data[field]])
    settings = data.get("settings")
    stream = data.get("streamSettings")
    if not isinstance(settings, dict) or not isinstance(stream, dict):
        return None
    servers = settings.get("vnext")
    if isinstance(servers, list) and len(servers) == 1 and isinstance(servers[0], dict):
        users = servers[0].get("users")
    elif "vnext" not in settings and "address" in settings:
        users = [settings]
    else:
        return None
    security = stream.get("security")
    if security not in {"tls", "reality"} or not isinstance(users, list) or not users:
        return None
    credentials = stream.get("realitySettings" if security == "reality" else "tlsSettings")
    if not isinstance(credentials, dict) or not credentials.get("serverName"):
        return None
    keys = [user.get("id") for user in users if isinstance(user, dict)]
    if len(keys) != len(users) or any(not isinstance(key, str) or not key for key in keys):
        return None
    return digest(
        [
            security,
            credentials["serverName"],
            credentials.get("password", credentials.get("publicKey")),
            credentials.get("shortId"),
            sorted(keys),
        ]
    )


def connection_fields(outbound: Object) -> Object:
    return {
        key: value
        for key, value in outbound.items()
        if key not in {"remarks", "purpose", "autoEligible", "meta", *COUNTRY_FIELDS}
    }


def rotation_signature(endpoint: Endpoint) -> str | None:
    anchor = endpoint_anchor(endpoint)
    if anchor is None:
        return None
    outbound = copy.deepcopy(connection_fields(endpoint.outbound))
    outbound.pop("tag", None)
    settings = outbound.get("settings")
    if not isinstance(settings, dict):
        return None
    servers = settings.get("vnext")
    if isinstance(servers, list) and len(servers) == 1 and isinstance(servers[0], dict):
        server = servers[0]
    elif "vnext" not in settings:
        server = settings
    else:
        return None
    if not isinstance(server.pop("address", None), str):
        return None
    return digest([anchor, outbound])


def profile_connections(item: Profile) -> str:
    return digest(
        {
            key: [connection_fields(outbound) for outbound in value]
            if key == "outbounds"
            else value
            for key, value in item.config.items()
            if key not in {"remarks", "meta"}
        }
    )


def reconcile_identity(source: str, sub: Object, previous: list[Profile]) -> None:
    fresh = source_profiles(source, sub, aliases={})
    past = {
        old.id: effective
        for profile, endpoints in zip(
            previous,
            profile_endpoint_rows(source, [profile.config for profile in previous]),
            strict=True,
        )
        for old, effective in zip(endpoints, profile.endpoints, strict=True)
    }
    next_endpoints = {endpoint.id: endpoint for profile in fresh for endpoint in profile.endpoints}
    old_aliases = sub.get("identity", {})
    aliases = {
        key: past[key].id if key in past else old_aliases.get("endpoints", {}).get(key, key)
        for key in next_endpoints
        if key in past or key in old_aliases.get("endpoints", {})
    }
    ambiguous = (
        set(old_aliases.get("ambiguous", []))
        | {key for key, endpoint in past.items() if endpoint.ambiguous}
    ) & next_endpoints.keys()
    # Keep Stage 3 IDs for saved records, including disambiguated endpoints with metadata-only edits.
    consumed = set(aliases.values())
    for signature in (
        lambda endpoint: digest(connection_fields(endpoint.outbound)),
        rotation_signature,
    ):
        old_signatures: dict[str, list[Endpoint]] = defaultdict(list)
        new_signatures: dict[str, list[str]] = defaultdict(list)
        for key in past.keys() - next_endpoints.keys():
            endpoint = past[key]
            if endpoint.id not in consumed and (value := signature(endpoint)) is not None:
                old_signatures[value].append(endpoint)
        for key in next_endpoints.keys() - aliases.keys():
            if (value := signature(next_endpoints[key])) is not None:
                new_signatures[value].append(key)
        for value, keys in new_signatures.items():
            old = old_signatures.get(value, [])
            if len(old) == len(keys) == 1 and not old[0].ambiguous:
                aliases[keys[0]] = old[0].id
                consumed.add(old[0].id)
    old_anchors: dict[str, list[Endpoint]] = defaultdict(list)
    next_anchors: dict[str, list[str]] = defaultdict(list)
    for key in past.keys() - next_endpoints.keys():
        if past[key].id not in consumed and (anchor := endpoint_anchor(past[key])) is not None:
            old_anchors[anchor].append(past[key])
    for key in next_endpoints.keys() - aliases.keys():
        if (anchor := endpoint_anchor(next_endpoints[key])) is not None:
            next_anchors[anchor].append(key)
    for anchor, keys in next_anchors.items():
        old = old_anchors.get(anchor, [])
        if len(old) == len(keys) == 1 and not old[0].ambiguous:
            aliases[keys[0]] = old[0].id
        elif old:
            ambiguous.update(keys)

    prev_profiles = {profile_key(source, item.config): item.id for item in previous}
    profiles = {
        item.id: prev_profiles.get(item.id, old_aliases.get("profiles", {}).get(item.id, item.id))
        for item in fresh
    }
    unmatched_old = [item for item in previous if item.id not in profiles.values()]
    unmatched_new = [
        item for item in fresh if profiles[item.id] == item.id and item.id not in prev_profiles
    ]
    old_connections = {item.id: profile_connections(item) for item in unmatched_old}
    links: dict[str, list[Profile]] = {}
    for item in unmatched_new:
        if isinstance(item.config.get("id"), str):
            continue
        fingerprint = profile_connections(item)
        members = {
            aliases.get(endpoint.id, endpoint.id)
            for endpoint in item.endpoints
            if endpoint.id not in ambiguous
        }
        compatible = [
            old
            for old in unmatched_old
            if not isinstance(old.config.get("id"), str)
            and (
                old_connections[old.id] == fingerprint
                or (len(previous) == len(fresh) == 1)
                or members.intersection(endpoint.id for endpoint in old.endpoints)
            )
        ]
        name = item.config.get("remarks")
        named = [old for old in compatible if name and old.config.get("remarks") == name]
        links[item.id] = named or compatible
    for key, matches in links.items():
        if (
            len(matches) == 1
            and sum(matches[0] in candidates for candidates in links.values()) == 1
        ):
            profiles[key] = matches[0].id
    sub["identity"] = {
        "profiles": {key: value for key, value in profiles.items() if key != value},
        "endpoints": {key: value for key, value in aliases.items() if key != value},
        "ambiguous": sorted(ambiguous),
    }


def catalog(state: Object, now: int, *, include_expired: bool = False) -> list[Profile]:
    return [
        profile
        for source, sub in state["subscriptions"].items()
        if include_expired or entitlement_usable(sub, now)
        for profile in source_profiles(source, sub)
    ]


def remember_registry(state: Object, source: str, now: int) -> None:
    for record in state["registry"].values():
        if record["source"] == source:
            record["present"] = False
    for profile in catalog(state, now):
        if profile.source != source:
            continue
        for endpoint in profile.endpoints:
            state["registry"][endpoint.id] = {
                "id": endpoint.id,
                "source": source,
                "name": endpoint.name,
                "server": endpoint.server,
                "purpose": endpoint.purpose,
                "present": True,
            }
    if len(state["registry"]) > 4096:
        removable = [
            key
            for key, row in state["registry"].items()
            if not row["present"] and key not in state["server_settings"]
        ]
        for key in removable[: len(state["registry"]) - 4096]:
            del state["registry"][key]
