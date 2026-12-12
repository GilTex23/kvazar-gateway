import ipaddress
import json
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent import config as adapter
from agent.kvazar_agent import local_dns, operations
from agent.kvazar_agent.config import BLOCK, PEER, POOL, build, pin_address, pool_members
from agent.kvazar_agent.model import GatewayError, Object, empty_state
from agent.kvazar_agent.registry import catalog, remember_registry
from agent.kvazar_agent.subscription import (
    Reply,
    entitlement_usable,
    parse_profiles,
    public_unicast,
    refresh,
)

IP = "192.0.2.10"


@pytest.fixture(autouse=True)
def documentation_addresses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    example = ipaddress.ip_network("192.0.2.0/24")
    monkeypatch.setattr(adapter, "public_unicast", lambda address: address in example)
    monkeypatch.setattr(local_dns, "DIRECTORY", tmp_path)


def test_compatible_xhttp_uses_live_dns_without_an_address_allowlist(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    old, new = "192.0.2.10", "198.51.100.27"
    monkeypatch.setattr(adapter, "public_unicast", lambda address: str(address) in {old, new})
    original = profile("vpn.example")
    original["meta"] = {"serverDescription": "Example"}
    original["outbounds"][0]["streamSettings"] = {
        "network": "xhttp",
        "security": "tls",
        "tlsSettings": {"serverName": "", "enableSessionResumption": False},
        "xhttpSettings": {"mode": "auto", "path": "/fixture"},
    }
    state = seeded(original)
    answers = iter(([old], [new]))
    for address in (old, new):
        result = build(state, {}, now=101, resolve=lambda _: next(answers))
        peer = next(item for item in result["outbounds"] if item["tag"].startswith(PEER))
        assert peer["settings"]["vnext"][0]["address"] == address
        assert peer["streamSettings"]["tlsSettings"]["serverName"] == "vpn.example"
        assert peer["streamSettings"]["xhttpSettings"]["path"] == "/fixture"
        assert "meta" not in result
    assert json.loads(state["subscriptions"]["fixture"]["raw"]) == original


def test_doh_keeps_its_tls_name_and_binds_validated_dns_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter, "public_unicast", lambda address: str(address) == IP)
    server = {"address": "https://resolver.example/query", "tag": "dns-upstream"}
    dns = {"servers": [server], "hosts": {"full:local.example": "198.51.100.3"}}

    result = adapter.vetted_dns(dns, lambda _: [IP])

    assert result["servers"] == [server]
    assert result["hosts"]["full:resolver.example"] == [IP]
    assert result["hosts"]["full:local.example"] == "198.51.100.3"


@pytest.mark.parametrize("default", ["vpn", "direct", "system"])
def test_lan_dns_requires_a_vpn_default(default: str) -> None:
    original = profile()
    original["dns"] = {
        "servers": [
            {"address": IP, "domains": ["domain:direct.example.invalid"], "tag": "dns-direct"},
            {"address": "localhost" if default == "system" else IP, "tag": "dns-default"},
        ]
    }
    original["routing"]["rules"] += [
        {"type": "field", "inboundTag": ["dns-direct"], "outboundTag": "direct"},
        {
            "type": "field",
            "inboundTag": ["dns-default"],
            "outboundTag": "direct" if default == "direct" else "vpn",
        },
    ]
    state = seeded(original, "PROVIDER_PROFILE")
    result = build(state, {}, now=101, transparent=True, lan_dns="192.168.10.2")
    assert any(inbound["tag"] == adapter.LAN_DNS for inbound in result["inbounds"]) == (
        default == "vpn"
    )
    if default == "vpn":
        assert result["dns"]["servers"][0]["skipFallback"] is True
        assert [rule["outboundTag"] for rule in result["routing"]["rules"][2:4]] == [
            "direct",
            "vpn",
        ]
    assert json.loads(state["subscriptions"]["fixture"]["raw"]) == original


@pytest.mark.parametrize(
    ("selector", "supported"),
    [
        ({"ip": [IP]}, True),
        ({"ip": ["192.0.2.0/28"]}, True),
        ({"ip": f"{IP},192.0.2.64/26"}, True),
        ({"ip": ["192.0.2.0/24"]}, False),
        ({"ip": ["geoip:private"]}, False),
        ({"ip": [IP], "port": "443"}, False),
    ],
)
def test_lan_dns_routes_ip_literal_doh_resolvers_with_a_shared_tag(
    selector: Object, supported: bool
) -> None:
    original = profile()
    original["dns"] = {
        "tag": "dns-module",
        "servers": [
            {
                "address": f"https://{IP}/dns-query",
                "domains": ["domain:direct.example.invalid"],
                "skipFallback": True,
            },
            {"address": "https://192.0.2.53/dns-query"},
        ],
    }
    original["routing"]["balancers"] = [{"tag": "auto", "selector": ["vpn"]}]
    original["routing"]["rules"] += [
        {
            "type": "field",
            "inboundTag": ["dns-module"],
            "ip": ["192.0.2.100"],
            "port": "443",
            "outboundTag": "direct",
        },
        {"type": "field", "inboundTag": ["dns-module"], "outboundTag": "direct", **selector},
        {"type": "field", "inboundTag": ["dns-module"], "balancerTag": "auto"},
    ]
    state = seeded(original, "PROVIDER_PROFILE")
    result = build(state, {}, now=101, transparent=True, lan_dns="192.168.10.2")
    assert any(inbound["tag"] == adapter.LAN_DNS for inbound in result["inbounds"]) == supported
    provider_rules = original["routing"]["rules"]
    assert result["routing"]["rules"][-len(provider_rules) :] == provider_rules
    assert json.loads(state["subscriptions"]["fixture"]["raw"]) == original
    if supported:
        first, default = result["dns"]["servers"]
        assert first["domains"] == original["dns"]["servers"][0]["domains"]
        assert first["skipFallback"] is True
        assert result["routing"]["rules"][2:5] == [
            {
                "type": "field",
                "inboundTag": [first["tag"]],
                "outboundTag": "direct",
                "ip": selector["ip"],
            },
            {"type": "field", "inboundTag": [first["tag"]], "outboundTag": BLOCK},
            {"type": "field", "inboundTag": [default["tag"]], "balancerTag": "auto"},
        ]
        assert result["routing"]["balancers"][0]["fallbackTag"] == BLOCK
    else:
        assert result["dns"] == original["dns"]


def test_empty_authenticated_catalog_removes_previous_profiles() -> None:
    headers = {"content-type": "application/json"}
    sub = {"provider": "remnawave", "enabled": True, "interval": 600, "cache": 3600}
    refresh(sub, Reply(200, headers, json.dumps([profile()])), 100)
    refresh(sub, Reply(200, headers, "[]"), 101)
    assert sub["status"] == "empty"
    assert not entitlement_usable(sub, 102)


def test_missing_or_invalid_expiry_keeps_previous_deadline() -> None:
    headers = {"content-type": "application/json"}
    body = json.dumps([profile()])
    sub = {"provider": "remnawave", "interval": 600, "cache": 3600, "userinfo_expiry": True}
    refresh(sub, Reply(200, {**headers, "subscription-userinfo": "expire=200"}, body), 100)
    refresh(sub, Reply(200, headers, body), 110)
    refresh(sub, Reply(200, {**headers, "subscription-userinfo": "expire=bad"}, body), 120)
    assert sub["expires"] == 200
    refresh(sub, Reply(200, {**headers, "subscription-userinfo": "expire=0"}, body), 130)
    assert sub["expires"] is None


def test_subscription_origin_change_drops_existing_bearer() -> None:
    sub = {
        "provider": "generic",
        "name": "Fixture",
        "url": "https://source.example/fixture",
        "interval": 600,
        "cache": 3600,
        "token": "synthetic",
    }
    operations.edit_subscription(sub, {"url": "https://source.example/new-path"})
    assert sub["token"] == "synthetic"
    operations.edit_subscription(sub, {"url": "https://replacement.example/fixture"})
    assert not sub.get("token")


def profile(address: str = IP) -> Object:
    return {
        "remarks": "Lab profile",
        "outbounds": [
            {
                "tag": "vpn",
                "protocol": "vless",
                "streamSettings": {"security": "tls", "tlsSettings": {"serverName": "vpn.example"}},
                "settings": {
                    "vnext": [
                        {
                            "address": address,
                            "port": 443,
                            "users": [
                                {"id": "00000000-0000-4000-8000-000000000001", "encryption": "none"}
                            ],
                        }
                    ]
                },
            },
            {"tag": "direct", "protocol": "freedom"},
        ],
        "routing": {
            "rules": [{"type": "field", "domain": ["full:example.org"], "outboundTag": "direct"}]
        },
    }


def test_formats_distinguish_empty_catalog_from_malformed_response() -> None:
    assert len(parse_profiles(json.dumps([profile()]), "remnawave")) == 1
    assert len(parse_profiles(json.dumps(profile()), "generic")) == 1
    assert parse_profiles("[]", "generic") == []
    for data in ("{}", '{"outbounds": [], "outbounds": []}', "vless://invalid"):
        with pytest.raises(GatewayError):
            parse_profiles(data, "generic")


def test_secret_prompt_refuses_visible_input(monkeypatch: pytest.MonkeyPatch) -> None:
    import getpass
    import sys

    def prompt(_: str) -> str:
        warnings.warn("Synthetic echo failure", getpass.GetPassWarning, stacklevel=1)
        pytest.fail("Visible input must never be reached")

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(getpass, "getpass", prompt)
    with pytest.raises(GatewayError, match="Cannot disable terminal echo"):
        cli.hidden("Synthetic URL: ")


def test_temporary_fault_preserves_snapshot_and_confirmed_denial_invalidates_it() -> None:
    sub = {"provider": "remnawave", "interval": 3600, "cache": 3600}
    refresh(sub, Reply(200, {"content-type": "application/json"}, json.dumps([profile()])), 100)
    original = sub["raw"]
    refresh(sub, Reply(503, {}, ""), 200)
    assert sub["raw"] == original
    assert sub["authorized_at"] == 100
    refresh(sub, Reply(200, {"x-hwid-max-devices-reached": "true"}, ""), 300)
    assert sub["status"] == "denied"
    assert sub["authorized_at"] is None


def test_pool_policies_include_only_eligible_members() -> None:
    endpoints = {"a": True, "b": False, "c": True}
    assert pool_members(endpoints, "ALL", [], []) == ["a", "c"]
    assert pool_members(endpoints, "WHITELIST", ["c", "b"], []) == ["c"]
    assert pool_members(endpoints, "BLACKLIST", [], ["a"]) == ["c"]


def test_builder_preserves_upstream_rules_and_blocks_disabled_proxy_default() -> None:
    state = empty_state()
    original = profile()
    state["subscriptions"]["fixture"] = {
        "name": "Fixture",
        "provider": "generic",
        "raw": json.dumps(original),
        "enabled": True,
        "authorized_at": 100,
        "cache": 3600,
        "expires": None,
    }
    state["connection"].update(mode="DISABLED", sources=["fixture"])
    result = build(state, {}, now=101, resolve=lambda _: [IP])
    assert result["outbounds"][0]["protocol"] == "blackhole"
    assert original["routing"]["rules"][0] in result["routing"]["rules"]
    assert all(item["listen"] == "127.0.0.1" for item in result["inbounds"])
    assert json.loads(state["subscriptions"]["fixture"]["raw"]) == original


def seeded(source_profile: Object, mode: str = "MANUAL") -> Object:
    state = empty_state()
    state["subscriptions"]["fixture"] = {
        "name": "Fixture",
        "provider": "generic",
        "raw": json.dumps(source_profile),
        "enabled": True,
        "authorized_at": 100,
        "cache": 3600,
        "expires": None,
    }
    item = catalog(state, 101)[0]
    state["connection"].update(
        mode=mode, sources=["fixture"], profile=item.id, endpoint=item.endpoints[0].id
    )
    return state


def test_destination_validation_rejects_mixed_answers_without_an_allowlist() -> None:
    assert pin_address("vpn.example", lambda _: [IP]) == IP
    with pytest.raises(GatewayError, match="public unicast"):
        pin_address("vpn.example", lambda _: [IP, "127.0.0.1"])
    with pytest.raises(GatewayError, match="non-local"):
        pin_address("vpn.example", lambda _: [IP], (ipaddress.ip_network("192.0.2.0/24"),))
    for value in ("127.0.0.1", "169.254.1.1", "::1", "::ffff:192.0.2.10", "64:ff9b::c000:20a", IP):
        assert not public_unicast(ipaddress.ip_address(value))


def test_catalog_country_uses_provider_metadata_or_a_single_flag() -> None:
    original = profile()
    original["remarks"] = "\U0001f1ef\U0001f1f5 Japan fixture"
    state = seeded(original)
    assert catalog(state, 101)[0].endpoints[0].country_code == "JP"
    original["outbounds"][0]["meta"] = {"country_code": "de"}
    state = seeded(original)
    assert catalog(state, 101)[0].endpoints[0].country_code == "DE"
    runtime = build(state, {}, now=101)
    assert "meta" not in next(row for row in runtime["outbounds"] if row["tag"].startswith(PEER))
    del original["outbounds"][0]["meta"]
    original["remarks"] = "Example without country"
    assert catalog(seeded(original), 101)[0].endpoints[0].country_code is None


def test_probe_plan_pins_the_peer_and_https_destination(monkeypatch: pytest.MonkeyPatch) -> None:
    state = seeded(profile("vpn.example.invalid"))
    endpoint = catalog(state, 101)[0].endpoints[0]
    monkeypatch.setattr(operations, "interface_networks", lambda: ())
    monkeypatch.setattr(
        operations, "resolve_host", lambda host: [IP if host.startswith("vpn.") else "192.0.2.40"]
    )
    monkeypatch.setattr(
        operations,
        "policy_settings",
        lambda: {"probe_url": "https://probe.example.invalid/fixture"},
    )
    request = {"subscription_id": "fixture", "endpoint_ids": [endpoint.id], "method": "HTTPS_GET"}
    plan = operations.probe_plan(state, request, 101)[0]
    assert plan["address"] == IP
    assert plan["target"] == {
        "address": "192.0.2.40",
        "host": "probe.example.invalid",
        "port": 443,
        "path": "/fixture",
    }
    assert plan["outbound"]["settings"]["vnext"][0]["address"] == IP
    monkeypatch.setattr(operations, "resolve_host", lambda _: [IP, "127.0.0.1"])
    assert operations.probe_plan(state, request, 101)[0]["reason_code"] == "ENDPOINT_NOT_ADMITTED"


def test_manual_pin_does_not_change_tls_name_or_original_profile() -> None:
    original = profile("vpn.example")
    original["outbounds"][0]["streamSettings"] = {"security": "tls"}
    state = seeded(original)
    config = build(state, {}, now=101, resolve=lambda _: [IP])
    target = next(item for item in config["outbounds"] if item["tag"].startswith(PEER))
    assert target["settings"]["vnext"][0]["address"] == IP
    assert target["streamSettings"]["tlsSettings"]["serverName"] == "vpn.example"
    assert original == json.loads(state["subscriptions"]["fixture"]["raw"])


def test_gateway_auto_excludes_blocked_members_and_has_only_blackhole_fallback() -> None:
    original = profile()
    extra = profile("198.51.100.27")["outbounds"][0]
    original["outbounds"].append({**extra, "tag": "vpn2"})
    state = seeded(original, "GATEWAY_AUTO")
    config = build(state, {}, now=101, resolve=lambda _: [IP])
    assert sum(item["tag"].startswith(PEER) for item in config["outbounds"]) == 1
    assert config["routing"]["balancers"] == [
        {"tag": POOL, "selector": [PEER], "fallbackTag": BLOCK, "strategy": {"type": "leastPing"}}
    ]
    assert config["observatory"]["subjectSelector"] == [PEER]
    state["connection"].update(pool="WHITELIST", whitelist=[])
    with pytest.raises(GatewayError, match="empty"):
        build(state, {}, now=101, resolve=lambda _: [IP])


def test_provider_profile_keeps_balancer_and_refuses_direct_fallback() -> None:
    original = profile()
    original["routing"]["balancers"] = [
        {"tag": "upstream-auto", "selector": ["vpn"], "strategy": {"type": "leastPing"}}
    ]
    original["routing"]["rules"].append(
        {"type": "field", "network": "tcp,udp", "balancerTag": "upstream-auto"}
    )
    original["observatory"] = {"subjectSelector": ["vpn"]}
    config = build(
        seeded(original, "PROVIDER_PROFILE"),
        {},
        now=101,
        resolve=lambda _: [IP],
    )
    assert config["routing"]["balancers"][0]["fallbackTag"] == BLOCK
    assert config["routing"]["rules"][-1] == original["routing"]["rules"][-1]
    original["routing"]["balancers"][0]["fallbackTag"] = "direct"
    with pytest.raises(GatewayError, match="fallback"):
        build(
            seeded(original, "PROVIDER_PROFILE"),
            {},
            now=101,
            resolve=lambda _: [IP],
        )


def test_authoritative_removal_preserves_metadata_but_refuses_old_endpoint() -> None:
    old = profile()
    old["id"] = "upstream-profile"
    state = seeded(old)
    item = catalog(state, 101)[0].endpoints[0]
    remember_registry(state, "fixture", 101)
    state["server_settings"][item.id] = {"name": "Saved"}
    new = profile("192.0.2.12")
    new["id"] = old["id"]
    new["outbounds"][0]["settings"]["vnext"][0]["users"][0]["id"] = (
        "00000000-0000-4000-8000-000000000002"
    )
    state["subscriptions"]["fixture"]["raw"] = json.dumps(new)
    remember_registry(state, "fixture", 102)
    assert state["registry"][item.id]["present"] is False
    assert state["server_settings"][item.id]["name"] == "Saved"
    with pytest.raises(GatewayError, match="Manual endpoint"):
        build(state, {}, now=102, resolve=lambda _: [IP])


def test_local_priority_and_lease_cutoff() -> None:
    state = seeded(profile())
    state["overrides"] = [
        {"enabled": True, "kind": "exact-domain", "value": "example.org", "action": "PROXY"},
        {"enabled": True, "kind": "exact-domain", "value": "example.net", "action": "DEFAULT"},
    ]
    config = build(state, {}, now=101, resolve=lambda _: [IP])
    rules = config["routing"]["rules"]
    assert rules[0]["outboundTag"] == BLOCK
    assert rules[1]["outboundTag"].startswith(PEER)
    assert rules[2]["outboundTag"] == "direct"
    assert not entitlement_usable(state["subscriptions"]["fixture"], 3701)


def test_confirmed_expiry_precedes_invalid_response_payload() -> None:
    sub = {"provider": "remnawave", "interval": 3600, "cache": 3600, "userinfo_expiry": True}
    refresh(sub, Reply(200, {"content-type": "application/json"}, json.dumps([profile()])), 100)
    refresh(sub, Reply(200, {"subscription-userinfo": "upload=0; expire=102"}, "expired"), 103)
    assert sub["status"] == "expired"
    assert sub["authorized_at"] is None


def test_http_error_is_not_an_authoritative_removal() -> None:
    sub = {"provider": "remnawave", "interval": 3600, "cache": 3600}
    refresh(sub, Reply(200, {"content-type": "application/json"}, json.dumps([profile()])), 100)
    refresh(sub, Reply(404, {}, ""), 101)
    assert sub["status"] == "http-error"
    assert sub["authorized_at"] == 100


def test_due_subscriptions_refresh_independently(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = seeded(profile())
    state["subscriptions"]["first"] = {
        **state["subscriptions"]["fixture"],
        "url": "https://first.example/private",
        "interval": 600,
        "next_refresh": 0,
    }
    state["subscriptions"]["last"] = {
        **state["subscriptions"].pop("fixture"),
        "url": "https://last.example/private",
        "interval": 600,
        "next_refresh": 0,
    }
    reply = Reply(200, {"content-type": "application/json"}, json.dumps(profile()))

    def fetch(subscription: Object, _: str) -> Reply:
        return reply if subscription["url"].startswith("https://first.") else Reply(503, {}, "")

    monkeypatch.setattr(operations, "load_state", lambda _: state)
    monkeypatch.setattr(operations, "save_state", lambda *_: None)
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 101))
    monkeypatch.setattr(operations, "fetch", fetch)
    path = tmp_path / "gateway.json"

    assert operations.run_worker({"command": "tick"}, path) == {
        "refreshed": "first",
        "status": "ready",
    }
    assert operations.run_worker({"command": "tick"}, path) == {
        "refreshed": "last",
        "status": "http-error",
    }
    assert operations.run_worker({"command": "tick"}, path) == {"refreshed": None}
    assert state["subscriptions"]["first"]["authorized_at"] == 101
    assert state["subscriptions"]["last"]["authorized_at"] == 100
    assert state["subscriptions"]["last"]["next_refresh"] == 161
    assert {item.source for item in catalog(state, 101)} == {"first", "last"}


@pytest.mark.parametrize("policy, count", [("ALL", 2), ("BLACKLIST", 1), ("WHITELIST", 1)])
def test_refresh_keeps_selected_profile_and_reconciles_membership(
    monkeypatch: pytest.MonkeyPatch, policy: str, count: int
) -> None:
    state = seeded(profile(), "GATEWAY_AUTO")
    sub = state["subscriptions"]["fixture"]
    sub.update(interval=600)
    selected_profile = catalog(state, 101)[0]
    endpoint = selected_profile.endpoints[0].id
    refresh_body = profile("192.0.2.12")
    refresh_body["remarks"] = "Renamed profile"
    refresh_body["outbounds"][0]["tag"] = "renamed"
    extra = profile("192.0.2.14")["outbounds"][0]
    extra["tag"] = "additional"
    extra["settings"]["vnext"][0]["users"][0]["id"] = "00000000-0000-4000-8000-000000000003"
    refresh_body["outbounds"].append(extra)
    state["server_settings"][endpoint] = {"name": "Local name"}
    state["connection"].update(pool=policy, whitelist=[endpoint], blacklist=[endpoint])
    reply = Reply(200, {"content-type": "application/json"}, json.dumps(refresh_body))
    monkeypatch.setattr(operations, "fetch", lambda *_: reply)
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 102))

    assert operations.refresh_one(state, "fixture", 102) == "ready"
    refreshed = catalog(state, 102)[0]
    assert refreshed.id == selected_profile.id
    assert refreshed.endpoints[0].id == endpoint
    assert state["server_settings"][endpoint]["name"] == "Local name"
    effective = build(state, {}, now=102)
    targets = {item["tag"] for item in effective["outbounds"] if item["tag"].startswith(PEER)}
    assert len(targets) == count
    assert (PEER + endpoint in targets) == (policy != "BLACKLIST")


def test_ambiguous_endpoint_replacement_does_not_restore_manual_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = seeded(profile())
    remember_registry(state, "fixture", 101)
    state["subscriptions"]["fixture"].update(interval=600)
    new = profile("192.0.2.12")
    other = profile("192.0.2.14")["outbounds"][0]
    other["tag"] = "other"
    new["outbounds"].append(other)
    reply = Reply(200, {"content-type": "application/json"}, json.dumps(new))
    monkeypatch.setattr(operations, "fetch", lambda *_: reply)
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 102))

    assert operations.refresh_one(state, "fixture", 102) == "ready"

    with pytest.raises(GatewayError, match="Manual endpoint"):
        build(state, {}, now=102)
    state["connection"]["mode"] = "GATEWAY_AUTO"
    with pytest.raises(GatewayError, match="pool is empty"):
        build(state, {}, now=102)

    old = state["connection"]["endpoint"]
    candidate = catalog(state, 102)[0].endpoints[0].id
    state["server_settings"][old] = {"name": "Saved endpoint"}
    result = operations.server_info(
        state,
        {
            "action": "confirm-replacement",
            "id": candidate,
            "replaces": old,
        },
        102,
    )
    assert result == {"id": old}
    state["connection"]["mode"] = "MANUAL"
    assert build(state, {}, now=102)
    assert state["server_settings"][old]["name"] == "Saved endpoint"


@pytest.mark.parametrize("provider_id", [None, "provider-server"])
@pytest.mark.parametrize("ports", [(443, 443), (443, 8443)])
def test_ip_rotation_across_provider_profiles(
    monkeypatch: pytest.MonkeyPatch, provider_id: str | None, ports: tuple[int, int]
) -> None:
    def profiles(address: str) -> list[Object]:
        result = []
        for name, port in zip(
            ("Auto", "Netherlands", "Netherlands Backup"), (*ports, ports[0]), strict=True
        ):
            item = profile(address)
            item["remarks"] = name
            item["routing"]["rules"][0]["domain"] = [
                f"full:{name.lower().replace(' ', '-')}.example.invalid"
            ]
            endpoint = item["outbounds"][0]
            endpoint["settings"]["vnext"][0]["port"] = port
            if provider_id:
                endpoint["id"] = provider_id
            result.append(item)
        return result

    state = seeded(profile(), "PROVIDER_PROFILE")
    sub = state["subscriptions"]["fixture"]
    sub.update(raw=json.dumps(profiles(IP)), interval=600)
    previous = catalog(state, 101)
    state["connection"]["profile"] = previous[0].id
    for row in previous:
        state["server_settings"][row.endpoints[0].id] = {"name": "Preserved"}
    assert len(state["server_settings"]) == len(set(ports))
    rotated = profiles("192.0.2.12")
    monkeypatch.setattr(
        operations,
        "fetch",
        lambda *_: Reply(200, {"content-type": "application/json"}, json.dumps(rotated)),
    )
    monkeypatch.setattr(operations, "time", SimpleNamespace(time=lambda: 102))
    assert operations.refresh_one(state, "fixture", 102) == "ready"
    for old, new in zip(previous, catalog(state, 102), strict=True):
        assert new.id == old.id
        assert new.endpoints[0].id == old.endpoints[0].id
        assert not new.endpoints[0].ambiguous
    candidate = build(state, {}, now=102)
    assert candidate["routing"]["rules"][-1] == rotated[0]["routing"]["rules"][0]
    assert candidate["outbounds"][0]["settings"]["vnext"][0]["address"] == "192.0.2.12"
