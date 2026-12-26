import copy
import ipaddress
import re
import socket
from collections.abc import Callable
from urllib.parse import urlsplit

from .gateway import PORT as TRANSPARENT_PORT
from .model import GatewayError, Object, arr, obj, string
from .registry import Endpoint, Profile, catalog
from .subscription import DOMAIN, public_unicast

PREFIX = "kvazar-internal-"
BLOCK = PREFIX + "block"
DIRECT = PREFIX + "direct"
POOL = PREFIX + "pool"
PEER = PREFIX + "peer-"
TRANSPARENT = PREFIX + "transparent"
LAN_DNS = PREFIX + "lan-dns"
LAN_DNS_PORT = 53
PORTS = {"socks": 10808, "http": 10809}
SECTIONS = {
    "id",
    "remarks",
    "meta",
    "log",
    "inbounds",
    "outbounds",
    "routing",
    "dns",
    "policy",
    "observatory",
    "burstObservatory",
    "fakedns",
    "stats",
}
PROBE = "https://www.gstatic.com/generate_204"
PRIVATE_RANGES = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/4",
    "240.0.0.0/4",
    "::/128",
    "::1/128",
    "64:ff9b::/96",
    "64:ff9b:1::/48",
    "2002::/16",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
]
type Resolver = Callable[[str], list[str]]
type Network = ipaddress.IPv4Network | ipaddress.IPv6Network

STREAM_FIELDS = {
    "method",
    "network",
    "security",
    "tlsSettings",
    "realitySettings",
    "xhttpSettings",
    "splithttpSettings",
    "tcpSettings",
    "rawSettings",
    "sockopt",
    "finalmask",
}
XHTTP_FIELDS = {
    "host",
    "path",
    "mode",
    "headers",
    "xPaddingBytes",
    "xPaddingObfsMode",
    "xPaddingKey",
    "xPaddingHeader",
    "xPaddingPlacement",
    "xPaddingMethod",
    "uplinkHTTPMethod",
    "sessionIDPlacement",
    "sessionIDKey",
    "sessionIDTable",
    "sessionIDLength",
    "seqPlacement",
    "seqKey",
    "uplinkDataPlacement",
    "uplinkDataKey",
    "uplinkChunkSize",
    "noGRPCHeader",
    "noSSEHeader",
    "scMaxEachPostBytes",
    "scMinPostsIntervalMs",
    "scMaxBufferedPosts",
    "scStreamUpServerSecs",
    "serverMaxHeaderBytes",
    "xmux",
}
SECURITY_FIELDS = {
    "address",
    "port",
    "downloadSettings",
    "echSockopt",
    "echConfigList",
    "echServerKeys",
    "certificates",
    "masterKeyLog",
    "target",
    "dest",
    "privateKey",
    "mark",
    "tproxy",
    "interface",
    "customSockopt",
    "addressPortStrategy",
    "reverse",
    "quicParams",
}
KNOWN_UNSUPPORTED_FIELDS = (
    STREAM_FIELDS
    | XHTTP_FIELDS
    | SECURITY_FIELDS
    | {
        "kcpSettings",
        "grpcSettings",
        "wsSettings",
        "httpupgradeSettings",
        "hysteriaSettings",
        "masqueSettings",
        "xdriveSettings",
        "h2Params",
        "serverNames",
        "shortIds",
        "xver",
        "trustedXForwardedFor",
        "extra",
    }
)


def at_object(value: object, path: str) -> Object:
    if not isinstance(value, dict):
        raise GatewayError(f"Malformed configuration at {path}. Expected an object")
    return value


def fields(data: Object, allowed: set[str], context: str, *, path: str = "") -> None:
    extra = data.keys() - allowed
    if not extra:
        return
    if not path:
        raise GatewayError(f"Unsupported {context} field")
    known = sorted(extra & KNOWN_UNSUPPORTED_FIELDS)
    field = known[0] if known else "<unknown-field>"
    if field in SECURITY_FIELDS:
        raise GatewayError(
            f"Security rejection at {path}.{field}. Unsupported destination or host override"
        )
    raise GatewayError(f"Unsupported {context} field at {path}.{field}")


def tag(value: object, reserved: bool = False) -> str:
    if (
        not isinstance(value, str)
        or not re.fullmatch(r"[a-zA-Z0-9_.-]{1,100}", value)
        or (not reserved and value.startswith(PREFIX))
    ):
        raise GatewayError("Invalid or reserved Xray tag")
    return value


def resolve_host(host: str) -> list[str]:
    return sorted(
        {str(row[4][0]) for row in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    )


def probe_url(value: object) -> str:
    url = string(value)
    try:
        probe = urlsplit(url)
        port = probe.port
        if (
            not url.isascii()
            or any(ord(char) < 33 for char in url)
            or probe.scheme not in {"http", "https"}
            or not probe.hostname
            or not DOMAIN.fullmatch(probe.hostname)
            or probe.username is not None
            or probe.password is not None
            or port == 0
            or probe.fragment
        ):
            raise ValueError
    except ValueError:
        raise GatewayError("Invalid health probe URL") from None
    return url


def validate_policy(data: Object) -> Object:
    fields(data, {"probe_url", "probe_interval"}, "TEST probe settings")
    probe_url(data.get("probe_url", PROBE))
    interval = data.get("probe_interval", 90)
    if type(interval) is not int or not 30 <= interval <= 600:
        raise GatewayError("Probe interval must be between 30 and 600 seconds")
    return data


def allowed_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address, protected: tuple[Network, ...]
) -> bool:
    return public_unicast(address) and not any(address in network for network in protected)


class ResolverUnavailable(GatewayError):
    """Retryable name service failure, distinct from an inadmissible answer."""


def checked_addresses(
    host: str, resolve: Resolver, protected: tuple[Network, ...] = ()
) -> list[str]:
    host = host.lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
        addresses = [address]
    except ValueError:
        if not DOMAIN.fullmatch(host):
            raise GatewayError("Invalid VPN hostname") from None
        try:
            addresses = [ipaddress.ip_address(value) for value in resolve(host)]
        except socket.gaierror as error:
            if error.errno == socket.EAI_AGAIN:
                raise ResolverUnavailable("Host resolver unavailable") from None
            raise GatewayError("VPN hostname could not be resolved") from None
        except TimeoutError:
            raise ResolverUnavailable("Host resolver unavailable") from None
        except (OSError, ValueError):
            raise GatewayError("VPN hostname could not be resolved") from None
    if not addresses or any(not allowed_address(address, protected) for address in addresses):
        raise GatewayError(
            "Destination must resolve exclusively to non-local public unicast IP addresses"
        )
    return [str(ip) for ip in sorted(set(addresses), key=lambda ip: (ip.version, int(ip)))]


def pin_address(host: str, resolve: Resolver, protected: tuple[Network, ...] = ()) -> str:
    return checked_addresses(host, resolve, protected)[0]


def vetted_endpoint(
    data: Object, resolve: Resolver, protected: tuple[Network, ...], *, path: str = "outbound"
) -> Object:
    fields(
        data,
        {
            "tag",
            "protocol",
            "settings",
            "streamSettings",
            "proxySettings",
            "mux",
            "id",
            "serverId",
            "remarks",
            "purpose",
            "autoEligible",
            "country",
            "countryCode",
            "country_code",
            "meta",
        },
        "VLESS outbound",
        path=path,
    )
    result = copy.deepcopy(data)
    for key in (
        "id",
        "serverId",
        "remarks",
        "purpose",
        "autoEligible",
        "country",
        "countryCode",
        "country_code",
        "meta",
    ):
        result.pop(key, None)
    settings_path = path + ".settings"
    settings = at_object(result.get("settings"), settings_path)
    user_fields = {"id", "encryption", "flow", "level", "email"}
    if "vnext" in settings:
        fields(settings, {"vnext"}, "VLESS settings", path=settings_path)
        servers = settings["vnext"]
        if not isinstance(servers, list) or len(servers) != 1:
            raise GatewayError(
                f"Malformed configuration at {settings_path}.vnext. Use one VLESS endpoint"
            )
        server_path = settings_path + ".vnext[0]"
        server = at_object(servers[0], server_path)
        fields(server, {"address", "port", "users"}, "VLESS server", path=server_path)
        users = server.get("users")
        if not isinstance(users, list) or len(users) != 1:
            raise GatewayError(
                f"Malformed configuration at {server_path}.users. Expected one VLESS user"
            )
        user_path = server_path + ".users[0]"
        user = at_object(users[0], user_path)
        fields(user, user_fields, "VLESS user", path=user_path)
    else:
        server, user, server_path = settings, settings, settings_path
        fields(settings, user_fields | {"address", "port"}, "VLESS settings", path=server_path)
    user.pop("email", None)
    address, port = server.get("address"), server.get("port")
    if not isinstance(address, str):
        raise GatewayError(
            f"Malformed configuration at {server_path}.address. Expected a destination"
        )
    if type(port) is not int or not 1 <= port <= 65535:
        raise GatewayError(f"Malformed configuration at {server_path}.port. Expected a valid port")
    stream_path = path + ".streamSettings"
    stream = at_object(result.setdefault("streamSettings", {}), stream_path)
    fields(stream, STREAM_FIELDS, "transport", path=stream_path)
    network_key = "method" if "method" in stream else "network"
    transport = stream.get(network_key, "tcp")
    if not isinstance(transport, str):
        raise GatewayError(f"Malformed configuration at {stream_path}.{network_key}. Expected text")
    if transport.lower() not in {"raw", "tcp", "xhttp", "splithttp"}:
        raise GatewayError(f"Unsupported TEST transport at {stream_path}.{network_key}")
    security = stream.get("security", "none")
    if not isinstance(security, str):
        raise GatewayError(f"Malformed configuration at {stream_path}.security. Expected text")
    security = security.lower()
    if security not in {"tls", "reality"}:
        raise GatewayError(
            f"Security rejection at {stream_path}.security. TEST requires TLS or REALITY"
        )
    try:
        pinned = pin_address(address, resolve, protected)
    except GatewayError as error:
        raise GatewayError(f"Security rejection at {server_path}.address. {error}") from None
    original_name: str | None
    try:
        ipaddress.ip_address(address)
    except ValueError:
        original_name = address.rstrip(".")
    else:
        original_name = None
    server["address"] = pinned
    if "sockopt" in stream:
        socket_path = stream_path + ".sockopt"
        sockopt = at_object(stream["sockopt"], socket_path)
        fields(
            sockopt,
            {
                "dialerProxy",
                "tcpKeepAliveIdle",
                "tcpKeepAliveInterval",
                "tcpNoDelay",
                "tcpFastOpen",
                "tcpUserTimeout",
            },
            "socket option",
            path=socket_path,
        )
        if "tcpUserTimeout" in sockopt:
            timeout = sockopt["tcpUserTimeout"]
            if type(timeout) is not int or not -(2**31) <= timeout < 2**31:
                raise GatewayError(
                    f"Malformed configuration at {socket_path}.tcpUserTimeout. Expected an int32"
                )
    for key in ("rawSettings", "tcpSettings"):
        if key in stream:
            raw_path = stream_path + "." + key
            raw = at_object(stream[key], raw_path)
            fields(raw, {"header", "acceptProxyProtocol"}, "raw transport", path=raw_path)
            if raw.get("acceptProxyProtocol", False) is not False:
                raise GatewayError(
                    f"Unsupported raw transport option at {raw_path}.acceptProxyProtocol"
                )
            header = at_object(raw.get("header", {}), raw_path + ".header")
            fields(header, {"type"}, "raw transport header", path=raw_path + ".header")
            if header.get("type", "none") != "none":
                raise GatewayError(f"Unsupported raw transport header at {raw_path}.header.type")
    for key in ("xhttpSettings", "splithttpSettings"):
        if key in stream:
            xhttp_path = stream_path + "." + key
            vetted_xhttp(at_object(stream[key], xhttp_path), xhttp_path)
    if "finalmask" in stream:
        vetted_finalmask(stream["finalmask"], stream_path + ".finalmask")
    if "tlsSettings" in stream or security == "tls":
        tls_path = stream_path + ".tlsSettings"
        tls = at_object(stream.setdefault("tlsSettings", {}), tls_path)
        fields(
            tls,
            {
                "serverName",
                "alpn",
                "fingerprint",
                "enableSessionResumption",
                "cipherSuites",
                "curvePreferences",
                "disableSystemRoot",
                "useSystemCA",
                "allowInsecure",
                "minVersion",
                "maxVersion",
                "pinnedPeerCertSha256",
                "pinnedPeerCertificateChainSha256",
                "verifyPeerCertByName",
            },
            "TLS settings",
            path=tls_path,
        )
        if tls.get("allowInsecure", False) is not False:
            raise GatewayError(
                f"Security rejection at {tls_path}.allowInsecure. Insecure outbound TLS is forbidden"
            )
        if original_name and not tls.get("serverName"):
            tls["serverName"] = original_name
    if "realitySettings" in stream or security == "reality":
        reality_path = stream_path + ".realitySettings"
        reality = at_object(stream.get("realitySettings"), reality_path)
        fields(
            reality,
            {
                "serverName",
                "fingerprint",
                "password",
                "publicKey",
                "shortId",
                "spiderX",
                "show",
                "mldsa65Verify",
            },
            "REALITY settings",
            path=reality_path,
        )
        if original_name and not reality.get("serverName"):
            reality["serverName"] = original_name
        if not isinstance(reality.get("serverName"), str) or not DOMAIN.fullmatch(
            reality["serverName"]
        ):
            raise GatewayError(
                f"Malformed configuration at {reality_path}.serverName. REALITY requires a fixed server name"
            )
        reality["show"] = False
    if "proxySettings" in result:
        chain_path = path + ".proxySettings"
        fields(
            at_object(result["proxySettings"], chain_path),
            {"tag", "transportLayer"},
            "outbound chain",
            path=chain_path,
        )
    return result


def vetted_xhttp(settings: Object, path: str) -> None:
    fields(settings, XHTTP_FIELDS | {"extra"}, "XHTTP settings", path=path)
    sections = [(settings, path)]
    if "extra" in settings:
        extra_path = path + ".extra"
        extra = at_object(settings["extra"], extra_path)
        fields(extra, XHTTP_FIELDS, "XHTTP extra settings", path=extra_path)
        sections.append((extra, extra_path))
    for section, location in sections:
        if "xmux" in section:
            mux_path = location + ".xmux"
            fields(
                at_object(section["xmux"], mux_path),
                {
                    "maxConcurrency",
                    "maxConnections",
                    "cMaxReuseTimes",
                    "hMaxRequestTimes",
                    "hMaxReusableSecs",
                    "hKeepAlivePeriod",
                },
                "XHTTP multiplexer",
                path=mux_path,
            )


def vetted_finalmask(value: object, path: str) -> None:
    if value is None:
        return
    settings = at_object(value, path)
    fields(settings, {"tcp", "udp"}, "finalmask", path=path)
    if settings.get("udp") not in (None, []):
        raise GatewayError(
            f"Unsupported finalmask at {path}.udp. TEST supports checked TCP masks only"
        )
    masks = settings.get("tcp", [])
    if not isinstance(masks, list) or len(masks) > 4:
        raise GatewayError(f"Malformed configuration at {path}.tcp. Expected a bounded mask array")
    for index, value in enumerate(masks):
        mask_path = f"{path}.tcp[{index}]"
        mask = at_object(value, mask_path)
        fields(mask, {"type", "settings"}, "finalmask TCP mask", path=mask_path)
        if mask.get("type") != "fragment":
            raise GatewayError(
                f"Unsupported finalmask type at {mask_path}.type. TEST supports TCP fragment only"
            )
        options_path = mask_path + ".settings"
        fields(
            at_object(mask.get("settings", {}), options_path),
            {"packets", "length", "delay", "lengths", "delays", "maxSplit"},
            "TCP fragment settings",
            path=options_path,
        )


def chain(data: Object, path: str) -> str | None:
    proxy = at_object(data.get("proxySettings", {}), path + ".proxySettings").get("tag")
    stream = at_object(data.get("streamSettings", {}), path + ".streamSettings")
    dial = at_object(stream.get("sockopt", {}), path + ".streamSettings.sockopt").get("dialerProxy")
    if proxy and dial:
        raise GatewayError(f"Security rejection at {path}. Ambiguous outbound chain")
    return tag(proxy or dial) if proxy or dial else None


def vetted_direct(data: Object, blocked: list[str]) -> Object:
    fields(data, {"tag", "protocol", "settings"}, "direct, block or DNS outbound")
    settings = obj(data.get("settings", {}))
    allowed = (
        {"domainStrategy", "targetStrategy", "userLevel"}
        if data["protocol"] == "freedom"
        else (
            {"response"}
            if data["protocol"] == "blackhole"
            else {"nonIPQuery", "blockTypes", "userLevel"}
        )
    )
    fields(settings, allowed, "direct, block or DNS settings")
    if data["protocol"] != "freedom":
        return data
    return {
        **data,
        "settings": {
            **settings,
            "finalRules": [{"action": "block", "ip": blocked, "delay": "0"}],
        },
        "streamSettings": {"sockopt": {"domainStrategy": "ForceIP"}},
    }


def vetted_dns(data: Object, resolve: Resolver, protected: tuple[Network, ...] = ()) -> Object:
    fields(
        data,
        {
            "servers",
            "hosts",
            "clientIp",
            "queryStrategy",
            "disableCache",
            "disableFallback",
            "disableFallbackIfMatch",
            "enableParallelQuery",
            "tag",
            "serveStale",
            "serveExpiredTTL",
        },
        "DNS",
    )
    result = copy.deepcopy(data)
    hosts = obj(result.get("hosts", {}))
    for item in arr(result.get("servers", [])):
        if isinstance(item, dict):
            fields(
                item,
                {
                    "address",
                    "port",
                    "domains",
                    "expectIPs",
                    "unexpectedIPs",
                    "skipFallback",
                    "tag",
                    "queryStrategy",
                    "timeoutMs",
                    "disableCache",
                    "finalQuery",
                },
                "DNS server",
            )
        address = string(item if isinstance(item, str) else obj(item).get("address"))
        if address == "localhost":
            continue
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            try:
                target = urlsplit(address if "://" in address else "//" + address)
                hostname = target.hostname
                if (
                    target.scheme
                    not in {"", "https", "tcp", "tcp+local", "https+local", "quic+local"}
                    or not hostname
                    or target.username is not None
                    or target.password is not None
                    or target.port == 0
                    or target.fragment
                ):
                    raise ValueError
            except ValueError:
                raise GatewayError("Unsupported DNS resolver transport") from None
            try:
                ipaddress.ip_address(hostname)
            except ValueError:
                if target.scheme.endswith("+local"):
                    raise GatewayError(
                        "Local-mode DNS resolvers require a public IP address"
                    ) from None
                hostname = hostname.rstrip(".")
                exact = f"full:{hostname}"
                existing = hosts.get(exact, hosts.get(hostname))
                if existing is None:
                    hosts[exact] = checked_addresses(hostname, resolve, protected)
                else:
                    values = existing if isinstance(existing, list) else [existing]
                    try:
                        verified = [ipaddress.ip_address(value) for value in values]
                    except (ValueError, TypeError):
                        raise GatewayError(
                            "DNS resolver has an unsupported static binding"
                        ) from None
                    if not verified or any(
                        not allowed_address(value, protected) for value in verified
                    ):
                        raise GatewayError(
                            "DNS resolver static binding must use public addresses"
                        ) from None
            else:
                checked_addresses(hostname, resolve, protected)
        else:
            if not allowed_address(ip, protected):
                raise GatewayError("DNS resolver must use public addresses")
    if hosts:
        result["hosts"] = hosts
    return result


def lan_dns_rule(
    rules: list[Object], tag: str, address: ipaddress.IPv4Address | ipaddress.IPv6Address | None
) -> Object | None:
    for rule in rules:
        if tag not in rule.get("inboundTag", []):
            continue
        if "ip" in rule:
            matches = rule["ip"]
            if isinstance(matches, str):
                matches = matches.split(",")
            if address is None or not isinstance(matches, list) or not matches:
                return None
            if any(not isinstance(value, str) for value in matches):
                return None
            try:
                networks = [ipaddress.ip_network(value, strict=False) for value in matches]
            except ValueError:
                return None
            if not any(address in network for network in networks):
                continue
        if rule.keys() - {"type", "inboundTag", "ip", "outboundTag", "balancerTag", "ruleTag"}:
            return None
        return rule
    return None


def lan_dns_routes(
    dns: Object, rules: list[Object], outbounds: dict[str, Object], balancers: dict[str, Object]
) -> list[Object]:
    servers = dns.get("servers", [])
    if not servers or len(servers) > 16 or dns.get("disableFallback"):
        return []
    checked = []
    routes = []
    has_default = False
    for index, value in enumerate(servers):
        server = dict(value) if isinstance(value, dict) else {"address": value}
        address = server["address"]
        parsed = urlsplit(address)
        routed_url = parsed.scheme in {"tcp", "https"}
        host = parsed.hostname if routed_url else address
        try:
            resolver_ip = ipaddress.ip_address(host or "")
        except ValueError:
            if not routed_url:
                return []
            resolver_ip = None
        tag = server.get("tag", dns.get("tag"))
        if not tag:
            return []
        rule = lan_dns_rule(rules, tag, resolver_ip)
        if rule is None:
            return []
        path: Object = {key: rule[key] for key in ("outboundTag", "balancerTag") if key in rule}
        protocol = outbounds.get(rule.get("outboundTag", ""), {}).get("protocol")
        if protocol == "freedom":
            if not server.get("domains"):
                return []
            server["skipFallback"] = True
        elif protocol == "vless" or "balancerTag" in path:
            if "balancerTag" in path:
                pool = balancers[path["balancerTag"]]
                if any(
                    outbounds[name]["protocol"] != "vless"
                    for name in prefix_targets(pool["selector"], outbounds)
                ):
                    return []
            has_default |= not server.get("domains") and not server.get("skipFallback")
        else:
            return []
        server["tag"] = f"{LAN_DNS}-{index}"
        inbound = [server["tag"]]
        if "ip" in rule:
            # Keep the destination constraint after assigning the internal resolver tag.
            routes.append(proxy_rule(path, inboundTag=inbound, ip=rule["ip"]))
            routes.append(proxy_rule({"outboundTag": BLOCK}, inboundTag=inbound))
        else:
            routes.append(proxy_rule(path, inboundTag=inbound))
        checked.append(server)
    if not has_default:
        return []
    dns.update(servers=checked, enableParallelQuery=False)
    return routes


def local_inbounds(upstream: object) -> list[Object]:
    listeners: dict[str, Object] = {}
    for item in arr(upstream):
        data = obj(item)
        name = data.get("protocol")
        if name not in PORTS or name in listeners:
            raise GatewayError("TEST supports one HTTP and one SOCKS inbound")
        current = {
            "tag": tag(data["tag"]) if "tag" in data else PREFIX + name,
            "protocol": name,
            "listen": "127.0.0.1",
            "port": PORTS[name],
            "settings": {"auth": "noauth", "udp": False} if name == "socks" else {},
        }
        if "sniffing" in data:
            sniff = obj(data["sniffing"])
            fields(
                sniff,
                {
                    "enabled",
                    "destOverride",
                    "metadataOnly",
                    "routeOnly",
                    "domainsExcluded",
                    "ipsExcluded",
                },
                "sniffing",
            )
            current["sniffing"] = sniff
        listeners[name] = current
    for name in PORTS:
        if name not in listeners:
            listeners[name] = {
                "tag": PREFIX + name,
                "protocol": name,
                "listen": "127.0.0.1",
                "port": PORTS[name],
                "settings": {"udp": False} if name == "socks" else {},
                "sniffing": {"enabled": True, "destOverride": ["http", "tls"], "routeOnly": True},
            }
    if len({item["tag"] for item in listeners.values()}) != len(listeners):
        raise GatewayError("Duplicate inbound tag")
    return list(listeners.values())


def prefix_targets(selectors: object, outbounds: dict[str, Object]) -> set[str]:
    prefixes = [tag(x, reserved=True) for x in arr(selectors)]
    if any(name.startswith(prefix) for name in (DIRECT, BLOCK) for prefix in prefixes):
        raise GatewayError("Provider selector overlaps the internal outbound namespace")
    matches = {name for name in outbounds if any(name.startswith(prefix) for prefix in prefixes)}
    if not matches or any(outbounds[name]["protocol"] != "vless" for name in matches):
        raise GatewayError("Balancer or observatory selector includes unsafe or missing outbounds")
    return matches


def seconds(value: object, lower: int, upper: int) -> None:
    match = re.fullmatch(r"([0-9]{1,4})(s|m)", string(value))
    if match is None or not lower <= int(match[1]) * (60 if match[2] == "m" else 1) <= upper:
        raise GatewayError("Observer timing is outside the TEST limits")


def pool_members(
    endpoints: dict[str, bool], policy: str, whitelist: list[str], blacklist: list[str]
) -> list[str]:
    if policy not in {"ALL", "WHITELIST", "BLACKLIST"}:
        raise GatewayError("Unknown pool membership policy")
    return sorted(
        key
        for key, eligible in endpoints.items()
        if eligible
        and (policy != "WHITELIST" or key in whitelist)
        and (policy != "BLACKLIST" or key not in blacklist)
    )


def override_match(kind: str, value: str) -> Object:
    if kind in {"domain", "exact-domain"} and DOMAIN.fullmatch(value):
        return {"domain": [("domain:" if kind == "domain" else "full:") + value.lower()]}
    try:
        if kind == "ip":
            return {"ip": [str(ipaddress.ip_address(value))]}
        if kind == "cidr":
            return {"ip": [str(ipaddress.ip_network(value, strict=True))]}
    except ValueError:
        pass
    raise GatewayError("Invalid local routing match")


def choose_profile(state: Object, now: int) -> Profile | None:
    connection = state["connection"]
    profiles = [item for item in catalog(state, now) if item.source in connection["sources"]]
    if connection["profile"]:
        profiles = [item for item in profiles if item.id == connection["profile"]]
    if len(profiles) != 1:
        if connection["mode"] == "DISABLED" and not connection["sources"]:
            return None
        raise GatewayError("Select exactly one available compatible profile")
    return profiles[0]


def enabled_endpoint(endpoint: Endpoint, settings: Object, *, automatic: bool = False) -> bool:
    local = settings.get(endpoint.id, {})
    return bool(
        not endpoint.ambiguous
        and local.get("enabled", True)
        and (not automatic or (endpoint.eligible and local.get("auto", True)))
    )


def proxy_rule(destination: Object, **match: object) -> Object:
    return {"type": "field", **match, **destination}


def build(
    state: Object,
    policy: Object,
    *,
    now: int,
    resolve: Resolver = resolve_host,
    protected: tuple[Network, ...] = (),
    transparent: bool = False,
    lan_dns: str | None = None,
    provenance: list[Object] | None = None,
    paused: bool = False,
) -> Object:
    validate_policy(policy)
    chosen = choose_profile(state, now)
    mode = state["connection"]["mode"]
    if mode not in {"PROVIDER_PROFILE", "MANUAL", "GATEWAY_AUTO", "DISABLED"}:
        raise GatewayError("Unknown connection mode")
    if transparent and mode == "DISABLED":
        raise GatewayError("Select a VPN profile for the GATEWAY trial")
    upstream = copy.deepcopy(chosen.config) if chosen else {"outbounds": [], "routing": {}}
    fields(upstream, SECTIONS, "Xray configuration")
    upstream.pop("meta", None)
    dns = vetted_dns(obj(upstream["dns"]), resolve, protected) if "dns" in upstream else {}
    blocked = sorted(set(PRIVATE_RANGES) | {str(network) for network in protected})
    inbounds = local_inbounds(upstream.get("inbounds", []))
    inbound_names = {item["tag"] for item in inbounds}
    for data in [dns, *arr(dns.get("servers", []))]:
        if isinstance(data, dict) and data.get("tag"):
            inbound_names.add(tag(data["tag"]))
    outbounds: dict[str, Object] = {}
    positions: dict[str, int] = {}
    for index, item in enumerate(upstream["outbounds"]):
        name = tag(item.get("tag"))
        protocol = item["protocol"]
        if name in outbounds or protocol not in {"vless", "freedom", "blackhole", "dns"}:
            raise GatewayError("Duplicate or unsupported Xray outbound")
        positions[name] = index
        outbounds[name] = item if protocol == "vless" else vetted_direct(item, blocked)
    proxies = {name for name, item in outbounds.items() if item["protocol"] == "vless"}
    endpoints = {item.tag: item for item in chosen.endpoints} if chosen else {}

    def outbound_path(name: str) -> str:
        return f"outbounds[{positions[name]}]"

    def checked_outbound(endpoint: Endpoint) -> Object:
        try:
            return vetted_endpoint(
                endpoint.outbound, resolve, protected, path=outbound_path(endpoint.tag)
            )
        except GatewayError as error:
            raise GatewayError(
                f"Endpoint {endpoint.id[:8]} ({endpoint.transport}): {error}"
            ) from None

    routing = obj(upstream.get("routing", {}))
    fields(routing, {"domainStrategy", "domainMatcher", "rules", "balancers"}, "routing")
    rules = [obj(rule) for rule in arr(routing.get("rules", []))]
    upstream_origins: list[Object] = [{"origin": "PROVIDER"} for _ in rules]
    balancers: dict[str, Object] = {}
    for entry in arr(routing.get("balancers", [])):
        balancer = obj(entry)
        fields(balancer, {"tag", "selector", "strategy", "fallbackTag"}, "balancer")
        name = tag(balancer.get("tag"))
        if name in balancers:
            raise GatewayError("Duplicate balancer tag")
        prefix_targets(balancer.get("selector"), outbounds)
        strategy = obj(balancer.get("strategy", {}))
        fields(strategy, {"type", "settings"}, "balancer strategy")
        if strategy.get("type", "random") not in {"random", "roundRobin", "leastPing", "leastLoad"}:
            raise GatewayError("Unsupported provider balancing strategy")
        fallback = balancer.get("fallbackTag")
        if fallback and (
            fallback not in outbounds
            or outbounds[fallback]["protocol"] not in {"vless", "blackhole"}
        ):
            raise GatewayError("Unsafe provider balancer fallback")
        balancer["fallbackTag"] = fallback or BLOCK
        balancers[name] = balancer
    for rule in rules:
        fields(
            rule,
            {
                "type",
                "domain",
                "ip",
                "port",
                "sourcePort",
                "network",
                "source",
                "user",
                "inboundTag",
                "protocol",
                "attrs",
                "outboundTag",
                "balancerTag",
                "ruleTag",
                "domainMatcher",
            },
            "routing rule",
        )
        outbound, rule_balancer = rule.get("outboundTag"), rule.get("balancerTag")
        if (
            bool(outbound) == bool(rule_balancer)
            or (outbound and outbound not in outbounds)
            or (rule_balancer and rule_balancer not in balancers)
        ):
            raise GatewayError("Invalid routing rule target")
        if "inboundTag" in rule and any(
            name not in inbound_names for name in arr(rule["inboundTag"])
        ):
            raise GatewayError("Unknown routing inbound tag")
        if transparent and set(rule.get("inboundTag", [])) & {item["tag"] for item in inbounds}:
            raise GatewayError("GATEWAY requires a profile without loopback-specific routing")
    if re.search(r"(?:ext:|ext-ip:|ext-domain:|file://|unix://)", str(upstream), re.I):
        raise GatewayError("External file references are forbidden")

    original_default = next(iter(outbounds), None)
    destination: Object | None = None
    observer: Object = {}
    if mode == "PROVIDER_PROFILE":
        if not proxies:
            raise GatewayError("Provider profile has no supported VPN endpoint")
        for name in (name for name in outbounds if name in proxies):
            endpoint = endpoints.get(name)
            if endpoint is not None and endpoint.ambiguous:
                raise GatewayError(f"Ambiguous VPN endpoint {endpoint.id}")
            if endpoint is None or not enabled_endpoint(endpoint, state["server_settings"]):
                raise GatewayError("Provider profile references a disabled or unsupported endpoint")
            seen = {name}
            target = chain(outbounds[name], outbound_path(name))
            while target is not None:
                if target not in proxies or target in seen:
                    raise GatewayError("Unsafe or cyclic provider outbound chain")
                seen.add(target)
                target = chain(outbounds[target], outbound_path(target))
        for name in (name for name in outbounds if name in proxies):
            outbounds[name] = checked_outbound(endpoints[name])
        if len(proxies) == 1 and not balancers:
            destination = {"outboundTag": next(iter(proxies))}
        elif len(balancers) == 1 and not any(rule.get("outboundTag") in proxies for rule in rules):
            destination = {"balancerTag": next(iter(balancers))}
        observed: set[str] = set()
        for name in ("observatory", "burstObservatory"):
            if name in upstream:
                item = obj(upstream[name])
                fields(
                    item,
                    {"subjectSelector", "probeURL", "probeInterval", "enableConcurrency"}
                    if name == "observatory"
                    else {"subjectSelector", "pingConfig"},
                    "observatory",
                )
                observed.update(prefix_targets(item.get("subjectSelector"), outbounds))
                ping = obj(item.get("pingConfig", {}))
                if name == "burstObservatory" and ping.get("connectivity") == "":
                    ping.pop("connectivity")
                fields(ping, {"destination", "interval", "sampling", "timeout"}, "burst probe")
                url = probe_url(item.get("probeURL", ping.get("destination", PROBE)))
                if name == "observatory":
                    item["probeURL"] = url
                    item.setdefault("probeInterval", f"{policy.get('probe_interval', 90)}s")
                    seconds(item["probeInterval"], 30, 600)
                    item["enableConcurrency"] = False
                else:
                    ping["destination"] = url
                    ping.setdefault("interval", f"{policy.get('probe_interval', 90)}s")
                    seconds(ping["interval"], 30, 600)
                    seconds(ping.get("timeout", "5s"), 1, 15)
                    sampling = ping.get("sampling", 2)
                    if type(sampling) is not int or not 1 <= sampling <= 8:
                        raise GatewayError("Invalid burst observation sample size")
                    item["pingConfig"] = ping
                observer[name] = item
        for item in balancers.values():
            if obj(item.get("strategy", {})).get("type") in {"leastPing", "leastLoad"} and not (
                prefix_targets(item["selector"], outbounds) <= observed
            ):
                raise GatewayError("Provider observatory does not cover its balancer")
        if len(observer) > 1:
            raise GatewayError("Select one supported provider observatory")
    else:
        if mode in {"MANUAL", "GATEWAY_AUTO"}:
            if len(state["connection"]["sources"]) != 1 or any(
                chain(outbounds[name], outbound_path(name)) for name in proxies
            ):
                raise GatewayError(
                    "Use one profile without outbound chains for compatible selection"
                )
            routed = {rule.get("outboundTag") for rule in rules} & proxies
            routed_balancers = {rule["balancerTag"] for rule in rules if "balancerTag" in rule}
            if len(routed) + len(routed_balancers) > 1:
                raise GatewayError("Profile contains multiple distinct VPN routing lanes")
            if original_default in proxies and routed and original_default not in routed:
                raise GatewayError("Profile contains multiple distinct default VPN routes")
            if mode == "MANUAL":
                selected = [
                    item
                    for item in endpoints.values()
                    if state["connection"]["endpoint"] in {item.id, item.server}
                    and enabled_endpoint(item, state["server_settings"])
                ]
                if len(selected) != 1:
                    raise GatewayError("Manual endpoint is unavailable or disabled")
            else:
                connection = state["connection"]
                available = {
                    item.id: enabled_endpoint(item, state["server_settings"], automatic=True)
                    for item in endpoints.values()
                }
                ids = pool_members(
                    available, connection["pool"], connection["whitelist"], connection["blacklist"]
                )
                selected = [item for item in endpoints.values() if item.id in ids]
                if not selected:
                    raise GatewayError("Gateway Auto pool is empty")
            first_rejection: GatewayError | None = None
            for entry in selected:
                try:
                    item = checked_outbound(entry)
                except GatewayError as error:
                    if mode == "MANUAL":
                        raise
                    if first_rejection is None:
                        first_rejection = error
                    continue
                item["tag"] = PEER + entry.id
                outbounds[item["tag"]] = item
            if mode == "MANUAL":
                destination = {"outboundTag": PEER + selected[0].id}
            else:
                if not any(name.startswith(PEER) for name in outbounds):
                    raise GatewayError(
                        f"Gateway Auto pool has no compatible admitted endpoints. {first_rejection}"
                    )
                destination = {"balancerTag": POOL}
                observer["observatory"] = {
                    "subjectSelector": [PEER],
                    "probeURL": policy.get("probe_url", PROBE),
                    "probeInterval": f"{policy.get('probe_interval', 90)}s",
                    "enableConcurrency": False,
                }
        replacement = destination or {"outboundTag": BLOCK}
        for rule in rules:
            if rule.get("outboundTag") in proxies or "balancerTag" in rule:
                rule.pop("outboundTag", None)
                rule.pop("balancerTag", None)
                rule.update(replacement)
        if original_default in proxies:
            rules.append(proxy_rule(replacement, network="tcp,udp"))
            upstream_origins.append({"origin": "DEFAULT"})
        outbounds = {name: item for name, item in outbounds.items() if name not in proxies}
        balancers = (
            {
                POOL: {
                    "tag": POOL,
                    "selector": [PEER],
                    "fallbackTag": BLOCK,
                    "strategy": {"type": "leastPing"},
                }
            }
            if mode == "GATEWAY_AUTO"
            else {}
        )
    custom = []
    local_origins = []
    for override in state["overrides"]:
        if not override["enabled"]:
            continue
        match = override_match(override["kind"], override["value"])
        action = override["action"]
        if action == "DEFAULT":
            continue
        if action == "PROXY":
            if destination is None and mode != "DISABLED":
                raise GatewayError("Local PROXY rule has no unambiguous VPN destination")
            target_rule = destination or {"outboundTag": BLOCK}
        else:
            target_rule = {"outboundTag": DIRECT if action == "DIRECT" else BLOCK}
        custom.append(proxy_rule(target_rule, **match))
        local_origins.append({"origin": "LOCAL", "rule_id": override.get("id")})
    outbounds[BLOCK] = {"tag": BLOCK, "protocol": "blackhole"}
    outbounds[DIRECT] = vetted_direct({"tag": DIRECT, "protocol": "freedom"}, blocked)
    default = original_default if original_default in outbounds else BLOCK
    ordered = [outbounds[default], *(item for name, item in outbounds.items() if name != default)]
    routing["rules"] = [proxy_rule({"outboundTag": BLOCK}, ip=blocked), *custom, *rules]
    origins = [{"origin": "SYSTEM"}, *local_origins, *upstream_origins]
    routing["balancers"] = list(balancers.values())
    if lan_dns and transparent and "fakedns" not in upstream:
        address = str(ipaddress.IPv4Address(lan_dns))
        dns_routes = lan_dns_routes(dns, rules, outbounds, balancers)
        if dns_routes:
            from .local_dns import records

            local = records()
            local_rules: list[Object] = []
            if local:
                names = {name.casefold() for name in local}
                provider_hosts = dns.get("hosts", {})
                dns["hosts"] = {f"full:{name}": ip for name, ip in local.items()} | {
                    name: value
                    for name, value in provider_hosts.items()
                    if name.removeprefix("full:").rstrip(".").casefold() not in names
                }
                local_rules = [
                    {"action": "hijack", "qType": 1, "domain": [f"full:{name}" for name in local]},
                    {"action": "return", "rCode": 0, "domain": [f"full:{name}" for name in local]},
                ]
            inbounds.append(
                {
                    "tag": LAN_DNS,
                    "listen": address,
                    "port": LAN_DNS_PORT,
                    "protocol": "dokodemo-door",
                    "settings": {
                        "address": "127.0.0.1",
                        "port": LAN_DNS_PORT,
                        "network": "tcp,udp",
                    },
                }
            )
            ordered.append(
                {
                    "tag": LAN_DNS,
                    "protocol": "dns",
                    "settings": {
                        "rules": [
                            *local_rules,
                            {"action": "hijack", "qType": "1,28"},
                            {"action": "return", "rCode": 4},
                        ]
                    },
                }
            )
            routing["rules"][0:1] = [
                proxy_rule({"outboundTag": LAN_DNS}, inboundTag=[LAN_DNS]),
                routing["rules"][0],
                *dns_routes,
            ]
            origins[0:1] = [{"origin": "SYSTEM"} for _ in range(2 + len(dns_routes))]
            if paused:
                # Keep the admitted resolvers and DNS matching. Route only their VPN legs directly.
                for rule in dns_routes:
                    target = rule.get("outboundTag")
                    if (
                        "balancerTag" in rule
                        or isinstance(target, str)
                        and outbounds.get(target, {}).get("protocol") == "vless"
                    ):
                        rule.pop("balancerTag", None)
                        rule["outboundTag"] = DIRECT
                position = 2 + len(dns_routes)
                blocked_rules = [
                    ({**rule, "inboundTag": [TRANSPARENT]}, origin)
                    for rule, origin in zip(custom, local_origins, strict=True)
                    if rule.get("outboundTag") == BLOCK
                ]
                routing["rules"][position:position] = [
                    *(rule for rule, _ in blocked_rules),
                    proxy_rule(
                        {"outboundTag": DIRECT}, inboundTag=[TRANSPARENT], network="tcp,udp"
                    ),
                ]
                origins[position:position] = [
                    *(origin for _, origin in blocked_rules),
                    {"origin": "SYSTEM"},
                ]
    if paused and not any(item["tag"] == LAN_DNS for item in inbounds):
        raise GatewayError("Planned VPN pause requires profile-driven LAN DNS")
    if transparent:
        inbounds.append(
            {
                "tag": TRANSPARENT,
                "listen": "127.0.0.1",
                "port": TRANSPARENT_PORT,
                "protocol": "dokodemo-door",
                "settings": {"network": "tcp,udp", "followRedirect": True},
                "streamSettings": {"sockopt": {"tproxy": "tproxy"}},
                "sniffing": {"enabled": True, "destOverride": ["http", "tls"], "routeOnly": True},
            }
        )
    if provenance is not None:
        provenance.extend(origins)
    return {
        "log": {"loglevel": "none"},
        "inbounds": inbounds,
        "outbounds": ordered,
        "routing": routing,
        **observer,
        **({"dns": dns} if "dns" in upstream else {}),
        **{key: upstream[key] for key in ("policy", "stats", "fakedns") if key in upstream},
    }
