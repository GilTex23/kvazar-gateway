"""Root-published static addresses used by the LAN DNS listener."""

import ipaddress
import json
import os
import re
import stat
from pathlib import Path

from .model import GatewayError, atomic, canonical

DIRECTORY = Path("/var/lib/kvazar-gateway/agent")
USER = "lan-dns-hosts.json"
PANEL = "lan-dns-panel.json"
LIMIT = 128
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"


def hostname(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Invalid DNS hostname")
    name = value.lower().removesuffix(".")
    if len(name) > 253 or not re.fullmatch(rf"{LABEL}(?:\.{LABEL})*", name, re.ASCII):
        raise ValueError("Invalid DNS hostname")
    if not name.rsplit(".", 1)[-1].isdecimal():
        return name
    raise ValueError("IP literals are not DNS hostnames")


def entries(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > LIMIT:
        raise ValueError("Invalid local DNS record list")
    result = {}
    for key, raw in value.items():
        name = hostname(key)
        if not isinstance(raw, str):
            raise ValueError("Invalid local DNS IPv4 address")
        ip = ipaddress.IPv4Address(raw)
        if ip.is_unspecified or ip.is_loopback or ip.is_multicast or name in result:
            raise ValueError("Invalid or duplicate local DNS record")
        result[name] = str(ip)
    return result


def load(file: str) -> dict[str, str]:
    path = DIRECTORY / file
    if not path.exists(follow_symlinks=False):
        return {}
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        raise GatewayError("Cannot open the local DNS records") from None
    try:
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                raise ValueError("Unsafe local DNS file")
            data = stream.read(65537)
        if len(data) > 65536:
            raise ValueError("Oversized local DNS file")
        return entries(json.loads(data))
    except (OSError, ValueError):
        raise GatewayError("Invalid local DNS records") from None


def store(file: str, values: dict[str, str]) -> None:
    atomic(DIRECTORY / file, canonical(entries(values)), mode=0o644)


def records() -> dict[str, str]:
    return load(USER) | load(PANEL)
