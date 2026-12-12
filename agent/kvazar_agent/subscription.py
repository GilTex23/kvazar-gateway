import base64
import binascii
import hmac
import http.client
import ipaddress
import platform
import re
import socket
import ssl
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import VERSION
from .model import CACHE_LIMIT, MAX_BODY, GatewayError, Object, label, obj, strict_json

MAX_PROFILES = 64
MIN_POLL = 60
MAX_POLL = 24 * 3600
DEADLINE = 12.0
TRANSITION_NETWORKS = tuple(
    ipaddress.ip_network(value) for value in ("64:ff9b::/96", "64:ff9b:1::/48", "2002::/16")
)
DOMAIN = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$",
    re.I,
)


@dataclass(frozen=True)
class Reply:
    status: int
    headers: dict[str, str]
    body: str


def parse_profiles(body: str, _provider: str | None = None) -> list[Object]:
    parsed = strict_json(body)
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list) or len(parsed) > MAX_PROFILES:
        raise GatewayError("Expected a full Xray JSON profile or a bounded profile array")
    profiles = [obj(item) for item in parsed]
    for profile in profiles:
        outbounds = profile.get("outbounds")
        if not isinstance(outbounds, list) or not 1 <= len(outbounds) <= 128:
            raise GatewayError("Expected Xray outbounds in every profile")
        if not all(
            isinstance(item, dict) and isinstance(item.get("protocol"), str) for item in outbounds
        ):
            raise GatewayError("Invalid Xray outbound")
    return profiles


def valid_url(url: str) -> tuple[str, int, str]:
    try:
        if (
            not url.isascii()
            or not 1 <= len(url) <= 4096
            or any(c.isspace() or ord(c) < 33 for c in url)
        ):
            raise ValueError
        parts = urlsplit(url)
        host = parts.hostname
        if (
            parts.scheme != "https"
            or not host
            or not DOMAIN.fullmatch(host)
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or parts.port not in (443, None)
            or "\\" in url
        ):
            raise ValueError
    except ValueError:
        raise GatewayError(
            "Subscription URL must use HTTPS on port 443 without embedded login"
        ) from None
    path = (parts.path or "/") + (("?" + parts.query) if parts.query else "")
    return host, 443, path


def public_unicast(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        address.is_global
        and not (address.is_multicast or address.is_reserved)
        and getattr(address, "scope_id", None) is None
        and getattr(address, "ipv4_mapped", None) is None
        and not any(address in network for network in TRANSITION_NETWORKS)
    )


def subscription_label(sub: Object, identifier: str) -> str:
    return (
        private_label(sub.get("name"), sub)
        or private_label(sub.get("provider_title"), sub)
        or f"Subscription {identifier[:8]}"
    )


def private_label(value: object, sub: Object) -> str:
    display = label(value, "")
    if not display:
        return ""
    secrets = [sub.get("token")]
    if sub.get("url"):
        _, _, path = valid_url(sub["url"])
        secrets.extend(re.split(r"[/&=?]", unquote(path)))
    return (
        ""
        if any(secret and len(secret) >= 6 and secret in display for secret in secrets)
        else display
    )


def response_title(headers: dict[str, str], sub: Object) -> str:
    title = headers.get("profile-title", "").strip()
    if len(title) > 1024:
        return ""
    if title.lower().startswith("base64:"):
        try:
            encoded = title[7:]
            title = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True).decode(
                "utf-8"
            )
        except (UnicodeError, binascii.Error):
            return ""
    else:
        # http.client exposes ISO-8859-1 header octets as text.
        with suppress(UnicodeError):
            title = title.encode("latin-1").decode("utf-8")
    return private_label(title, sub)


def request_headers(sub: Object, hwid: str) -> dict[str, str]:
    headers = {
        "User-Agent": sub.get("user_agent") or f"Kvazar-Gateway/{VERSION}",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if sub["provider"] in {"auto", "remnawave"}:
        if not re.fullmatch(r"[a-fA-F0-9]{64}", hwid):
            raise GatewayError("Invalid installed HWID")
        if sub["provider"] == "auto":
            host, port, _ = valid_url(sub["url"])
            hwid = hmac.digest(
                bytes.fromhex(hwid), f"https://{host.lower().rstrip('.')}:{port}".encode(), "sha256"
            ).hex()
        try:
            release = platform.freedesktop_os_release().get("VERSION_ID", "")
        except OSError:
            release = ""
        model = platform.machine()
        try:
            actual = Path("/proc/device-tree/model").read_text(encoding="utf-8").strip("\x00\n ")
            model = "ODROID-C2" if "odroid-c2" in actual.lower() else actual
        except (OSError, UnicodeError):
            pass

        def safe(text: str) -> str:
            return re.sub(r"[^a-zA-Z0-9 ._()-]", "", text)[:100] or "unknown"

        headers.update(
            {
                "x-hwid": hwid,
                "x-device-os": "Linux",
                "x-ver-os": safe(release),
                "x-device-model": safe(sub.get("device_model") or model),
            }
        )
    if sub.get("token"):
        headers["Authorization"] = "Bearer " + sub["token"]
    return headers


class VerifiedConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, address: str, port: int, timeout: float) -> None:
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self) -> None:
        raw = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def fetch(sub: Object, hwid: str) -> Reply:
    host, port, path = valid_url(sub["url"])
    deadline = time.monotonic() + DEADLINE
    try:
        addresses = sorted(
            {
                str(ipaddress.ip_address(row[4][0]))
                for row in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            }
        )
        if not addresses or any(not public_unicast(ipaddress.ip_address(ip)) for ip in addresses):
            raise GatewayError("Subscription origin resolved to a non-public address")
        headers = request_headers(sub, hwid)
        for address in addresses[:2]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            conn = VerifiedConnection(host, address, port, min(5.0, remaining))
            try:
                conn.request("GET", path, headers=headers)
                response = conn.getresponse()
                collected: dict[str, str] = {}
                for name, value in response.getheaders():
                    key = name.lower()
                    collected[key] = f"{collected[key]},{value}" if key in collected else value
                expires = reported_expiry(sub, collected)
                if (
                    response.status != 200
                    or hwid_denied(sub, collected)
                    or (expires is not None and expires <= int(time.time()))
                ):
                    return Reply(response.status, collected, "")
                if collected.get("content-encoding", "identity").lower() != "identity":
                    raise GatewayError("Unsupported response encoding")
                data = bytearray()
                while True:
                    if time.monotonic() >= deadline:
                        raise TimeoutError
                    chunk = response.read1(min(65536, MAX_BODY + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                    if len(data) > MAX_BODY:
                        raise GatewayError("Subscription response exceeds the size limit")
                if response.length not in (0, None):
                    raise http.client.IncompleteRead(b"")
                return Reply(response.status, collected, data.decode("utf-8"))
            except ssl.SSLError:
                raise GatewayError("Subscription TLS verification failed") from None
            except (OSError, http.client.HTTPException):
                continue
            finally:
                conn.close()
    except (OSError, http.client.HTTPException):
        pass
    except UnicodeError:
        raise GatewayError("Invalid subscription UTF-8") from None
    raise GatewayError("Subscription temporarily unreachable")


def entitlement_usable(sub: Object, now: int) -> bool:
    since = sub.get("authorized_at")
    expires = sub.get("expires")
    return bool(
        sub.get("enabled")
        and sub.get("raw")
        and isinstance(since, int)
        and since <= now < since + sub["cache"]
        and (expires is None or now < expires)
    )


def failed(sub: Object, status: str, now: int) -> None:
    failures = min(sub.get("failures", 0) + 1, 8)
    sub.update(
        status=status, failures=failures, next_refresh=now + min(60 * 2 ** (failures - 1), 3600)
    )


def expiry(headers: dict[str, str]) -> int | None:
    data = headers.get("subscription-userinfo", "")
    entries = [
        part.partition("=")[2].strip()
        for part in data.split(";")
        if part.partition("=")[0].strip() == "expire"
    ]
    return (
        int(entries[0]) if len(entries) == 1 and re.fullmatch(r"[0-9]{1,12}", entries[0]) else None
    )


def quota(headers: dict[str, str], now: int, provider: str = "generic") -> Object | None:
    data: dict[str, int] = {}
    seen: set[str] = set()
    unlimited = False
    for part in headers.get("subscription-userinfo", "").split(";"):
        key, _, value = part.strip().partition("=")
        if key not in {"upload", "download", "total"}:
            continue
        value = value.strip()
        if key in seen:
            return None
        seen.add(key)
        if key == "total" and value.casefold() == "unlimited":
            unlimited = True
            continue
        if not re.fullmatch(r"[0-9]{1,20}", value) or int(value) >= 2**64:
            return None
        data[key] = int(value)
    used = data["upload"] + data["download"] if {"upload", "download"} <= data.keys() else None
    if "total" not in data and used is None and not unlimited:
        return None
    return {
        "limit_bytes": str(data["total"]) if "total" in data else None,
        "used_bytes": str(used) if used is not None else None,
        "unlimited": unlimited or (provider == "remnawave" and data.get("total") == 0),
        "observed_at": now,
    }


def reported_expiry(sub: Object, headers: dict[str, str]) -> int | None:
    if not sub.get("userinfo_expiry", sub["provider"] == "auto"):
        return None
    result = expiry(headers)
    if result is None:
        previous = sub.get("expires")
        return previous if isinstance(previous, int) else None
    return result or None


def hwid_denied(sub: Object, headers: dict[str, str]) -> bool:
    return sub["provider"] in {"auto", "remnawave"} and any(
        "true" in {value.strip().lower() for value in headers.get(key, "").split(",")}
        for key in ("x-hwid-max-devices-reached", "x-hwid-limit", "x-hwid-not-supported")
    )


def refresh(sub: Object, reply: Reply, now: int) -> None:
    if hwid_denied(sub, reply.headers):
        sub.update(authorized_at=None, expires=None)
        failed(sub, "denied", now)
        return
    if reply.status != 200:
        failed(sub, "http-error", now)
        return
    expires = reported_expiry(sub, reply.headers)
    if expires is not None and expires <= now:
        sub.update(authorized_at=None, expires=expires)
        failed(sub, "expired", now)
        return
    content = reply.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content != "application/json" and not content.endswith("+json"):
        failed(sub, "unsupported-format", now)
        return
    try:
        if len(reply.body.encode("utf-8")) > MAX_BODY:
            raise GatewayError("Subscription response exceeds the size limit")
        profiles = parse_profiles(reply.body)
    except GatewayError:
        failed(sub, "invalid-profile", now)
        return
    interval = sub["interval"]
    if sub.get("provider_interval_hours"):
        hint = reply.headers.get("profile-update-interval", "").strip()
        if re.fullmatch(r"[0-9]{1,5}", hint) and int(hint) > 0:
            interval = max(MIN_POLL, min(MAX_POLL, int(hint) * 3600))
    sub.update(
        raw=reply.body,
        authorized_at=now if profiles else None,
        expires=expires,
        failures=0,
        next_refresh=now + interval,
        status="ready" if profiles else "empty",
        quota=quota(reply.headers, now, sub["provider"]),
    )
    if "url" in sub and (title := response_title(reply.headers, sub)):
        sub["provider_title"] = title


def new_subscription(
    name: str | None, url: str, provider: str, interval: int, cache: int
) -> Object:
    valid_url(url)
    if provider not in {"auto", "generic", "remnawave"} or not MIN_POLL <= interval <= MAX_POLL:
        raise GatewayError("Unsupported provider or refresh interval")
    if not MIN_POLL <= cache <= CACHE_LIMIT:
        raise GatewayError("Cache must be between one minute and 72 hours")
    return {
        "name": name,
        "url": url,
        "provider": provider,
        "format": "xray-json",
        "enabled": True,
        "interval": interval,
        "cache": cache,
        "status": "new",
        "next_refresh": 0,
    }
