"""Destructive smoke test for a snapshotted synthetic RC1 guest with a local test origin."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TOOL = ("/usr/bin/python3", "-IB", str(ROOT / "scripts/migrate_rc1.py"))
CLI = "/usr/local/bin/kvazar-gateway"
CONFIG = Path("/etc/kvazar-gateway")
DATA = Path("/var/lib/kvazar-gateway")
RUNTIME = Path("/opt/kvazar-gateway-runtime")


def command(*args: str) -> str:
    return subprocess.check_output(args, cwd=ROOT, text=True, timeout=3600).strip()


def record(name: str) -> dict[str, Any]:
    value: dict[str, Any] = json.loads((CONFIG / name).read_bytes())
    return value


def snapshot() -> dict[str, object]:
    result: dict[str, object] = {}
    for path in (
        CONFIG / "hwid",
        DATA / "agent/gateway.json",
        DATA / "agent/lan-dns-hosts.json",
        DATA / "agent/lan-dns-panel.json",
        DATA / "xray/gateway.json",
        DATA / "xray/active.json",
        DATA / "xray/last-good.json",
        DATA / "xray/vpn-paused",
        DATA / "xray/dhcpv4/intent.json",
        DATA / "xray/dhcpv4/settings.json",
        DATA / "xray/dhcpv4/dhcp.leases",
    ):
        result[str(path)] = hashlib.sha256(path.read_bytes()).digest() if path.exists() else None
    result["core"] = (RUNTIME / "xray/selection/current").resolve(strict=True)
    for service in ("xray", "xray-transparent", "dhcpv4"):
        result[service] = command(
            "/usr/bin/systemctl",
            "show",
            "-p",
            "MainPID",
            "--value",
            f"kvazar-gateway-{service}.service",
        )
    with closing(sqlite3.connect("file:/var/lib/kvazar-web/auth.sqlite3?mode=ro", uri=True)) as db:
        admin = db.execute("SELECT username,hash FROM admin WHERE id=1").fetchone()
        if not admin:
            raise RuntimeError("Seed a synthetic administrator first")
        result["admin"] = admin
    return result


def main() -> None:
    if (
        not __debug__
        or os.geteuid()
        or os.environ.get("KVAZAR_DISPOSABLE_VM") != "yes"
        or command("/usr/bin/systemd-detect-virt", "--vm") not in {"qemu", "kvm"}
    ):
        sys.exit("Requires an explicitly disposable, snapshotted systemd VM")
    settings = record("app-update-source.json")
    if not re.fullmatch(
        r"ssh://[A-Za-z0-9_-]+@127\.0\.0\.1:[0-9]+/opt/test\.git", settings["source"]
    ):
        sys.exit("Expected the disposable guest's loopback SSH test origin")
    target = command("/usr/bin/git", "rev-parse", "HEAD")
    base = command("/usr/bin/git", "rev-parse", "v1.0.0-rc.1^{commit}")
    assert target != base and command("/usr/bin/git", "merge-base", base, target) == base
    initial = record("app-deployment.json")
    assert not initial["pending"] and initial["current"]["revision"] == base
    before = snapshot()
    assert before["xray-transparent"] not in {"0", ""} and before["dhcpv4"] not in {"0", ""}
    assert (DATA / "xray/dhcpv4/dhcp.leases").read_bytes().strip()
    assert before[str(DATA / "agent/gateway.json")] and before[str(CONFIG / "hwid")]
    command(*TOOL, "prepare", target)
    assert record("app-deployment.json") == initial
    stable = {**settings, "channel": "stable"}
    assert record("app-update-source.json") == stable
    for action, revision in (
        ("apply", target),
        ("repeat", target),
        ("rollback", base),
        ("apply", target),
    ):
        if action == "rollback":
            output = command(CLI, "rollback")
        else:
            checked = json.loads(command(CLI, "update", "--check"))
            assert checked["new_revision"] == target
            output = command(*TOOL, "apply", target)
        event = json.loads(output.splitlines()[-1])
        assert (
            event["result"]
            == {"apply": "updated", "repeat": "up_to_date", "rollback": "rolled_back"}[action]
        )
        state = record("app-deployment.json")
        assert state["current"]["revision"] == revision and state["pending"] is None
        assert record("app-update-source.json") == stable
        if action == "rollback":
            assert state["current"] == initial["current"]
        else:
            assert state["previous"] == initial["current"]
        if snapshot() != before:
            raise RuntimeError("Configuration, account, core selection or data plane changed")
        print(action, revision, event.get("management_seconds"))
    print("PASS installed RC1 stable upgrade, repeat, rollback and reapplication")


if __name__ == "__main__":
    main()
