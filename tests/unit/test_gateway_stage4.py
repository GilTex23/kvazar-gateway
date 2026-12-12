import json
from base64 import b64encode

import pytest

from agent.kvazar_agent import __main__ as cli
from agent.kvazar_agent.config import build
from agent.kvazar_agent.model import GatewayError, Object, empty_state
from agent.kvazar_agent.operations import connection, server_info, subscriptions
from agent.kvazar_agent.registry import (
    catalog,
    reconcile_identity,
    remember_registry,
    source_profiles,
)
from agent.kvazar_agent.subscription import Reply, refresh, request_headers


def source_profile() -> Object:
    return {
        "remarks": "🇫🇮 Север",
        "outbounds": [
            {
                "tag": "proxy",
                "protocol": "vless",
                "settings": {
                    "vnext": [
                        {
                            "address": "vpn.example",
                            "port": 443,
                            "users": [
                                {
                                    "id": "00000000-0000-4000-8000-000000000001",
                                    "encryption": "none",
                                }
                            ],
                        }
                    ]
                },
                "streamSettings": {
                    "network": "splithttp",
                    "security": "tls",
                    "splithttpSettings": {"host": "vpn.example", "path": "/demo"},
                },
            }
        ],
    }


def saved(profile: Object) -> Object:
    state = empty_state()
    state["subscriptions"]["fixture"] = {
        "name": "Existing",
        "url": "https://sub.example/private-part",
        "provider": "remnawave",
        "enabled": True,
        "interval": 3600,
        "cache": 7200,
        "authorized_at": 100,
        "next_refresh": 400,
        "status": "ready",
        "raw": json.dumps([profile]),
    }
    chosen = catalog(state, 101)[0]
    state["connection"].update(mode="PROVIDER_PROFILE", sources=["fixture"], profile=chosen.id)
    remember_registry(state, "fixture", 101)
    return state


def test_xray_splithttp_alias_preserves_tls_and_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    effective = build(saved(source_profile()), {}, now=101, resolve=lambda _: ["192.0.2.19"])
    stream = effective["outbounds"][0]["streamSettings"]
    assert stream["splithttpSettings"]["path"] == "/demo"
    assert stream["tlsSettings"]["serverName"] == "vpn.example"


@pytest.mark.parametrize("timeout", [-(2**31), 0, 15_000, 2**31 - 1])
def test_tcp_user_timeout_preserves_the_checked_vpn_dial(
    monkeypatch: pytest.MonkeyPatch, timeout: int
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    profile["outbounds"][0]["streamSettings"]["sockopt"] = {"tcpUserTimeout": timeout}

    effective = build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])

    outbound = effective["outbounds"][0]
    assert outbound["streamSettings"]["sockopt"] == {"tcpUserTimeout": timeout}
    assert outbound["settings"]["vnext"][0]["address"] == "192.0.2.19"


@pytest.mark.parametrize("timeout", [-(2**31) - 1, 2**31, True, 1.0, "1000", None])
def test_tcp_user_timeout_rejects_values_outside_json_int32(
    monkeypatch: pytest.MonkeyPatch, timeout: object
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    profile["outbounds"][0]["streamSettings"]["sockopt"] = {"tcpUserTimeout": timeout}

    with pytest.raises(
        GatewayError, match=r"Malformed configuration at .*streamSettings\.sockopt\.tcpUserTimeout"
    ):
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])


def test_provider_profile_drops_empty_burst_probe_connectivity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    ping = {"destination": "https://probe.example/check", "interval": "60s", "sampling": 2}
    profile["burstObservatory"] = {
        "subjectSelector": ["proxy"],
        "pingConfig": {**ping, "connectivity": ""},
    }
    state = saved(profile)

    effective = build(state, {}, now=101, resolve=lambda _: ["192.0.2.19"])

    assert effective["burstObservatory"] == {"subjectSelector": ["proxy"], "pingConfig": ping}
    assert json.loads(state["subscriptions"]["fixture"]["raw"]) == [profile]


@pytest.mark.parametrize("connectivity", ["https://probe.example/direct", " ", None, False, 0, []])
def test_provider_profile_rejects_nonempty_or_nonstring_burst_probe_connectivity(
    monkeypatch: pytest.MonkeyPatch, connectivity: object
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    profile["burstObservatory"] = {
        "subjectSelector": ["proxy"],
        "pingConfig": {"connectivity": connectivity},
    }

    with pytest.raises(GatewayError, match="Unsupported burst probe field"):
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])


def test_an_unknown_transport_field_does_not_expose_its_contents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    profile["outbounds"][0]["streamSettings"]["opaque-secret-key"] = "private-value"
    with pytest.raises(
        GatewayError, match=r"outbounds\[0\]\.streamSettings\.<unknown-field>"
    ) as error:
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])
    assert "private-value" not in str(error.value)
    assert "opaque-secret-key" not in str(error.value)


def test_url_only_import_and_title_does_not_replace_local_name() -> None:
    args = cli.parser().parse_args(["subscription", "add", "--url-prompt"])
    assert args.name is None
    state = empty_state()
    added = subscriptions(state, {"action": "add", "url": "https://sub.example/private-part"}, 100)
    assert isinstance(added, dict)
    item = state["subscriptions"][added["id"]]
    assert item["provider"] == "auto"
    assert "private-part" not in str(subscriptions(state, {"action": "list"}, 100))
    title = "🌐 Мой профиль"
    reply = Reply(
        200,
        {
            "content-type": "application/json",
            "profile-title": "base64:" + b64encode(title.encode()).decode(),
        },
        json.dumps(source_profile()),
    )
    refresh(item, reply, 101)
    assert item["status"] == "ready"
    rows = subscriptions(state, {"action": "list"}, 101)
    assert isinstance(rows, list) and rows[0]["name"] == title
    subscriptions(state, {"action": "edit", "id": added["id"], "name": "Local 🛡️"}, 102)
    refresh(item, reply, 103)
    rows = subscriptions(state, {"action": "list"}, 103)
    assert isinstance(rows, list) and rows[0]["name"] == "Local 🛡️"
    assert rows[0]["provider_title"] == title


def test_profile_and_endpoint_metadata_preserve_ids_and_resolve_names() -> None:
    state = saved(source_profile())
    item = catalog(state, 101)[0]
    assert item.name == "🇫🇮 Север"
    assert item.endpoints[0].name == item.name
    updated = source_profile()
    updated["remarks"] = "🇫🇮 Новый"
    state["subscriptions"]["fixture"]["raw"] = json.dumps([updated])
    renamed = catalog(state, 101)[0]
    assert (renamed.id, renamed.endpoints[0].id) == (item.id, item.endpoints[0].id)
    server_info(
        state, {"action": "edit", "id": renamed.endpoints[0].id[:8], "name": "Local 🧭"}, 101
    )
    choice = connection(
        state,
        {
            "action": "set",
            "mode": "MANUAL",
            "sources": ["Existing"],
            "profile": "🇫🇮 Новый",
            "endpoint": "Local 🧭",
        },
        101,
    )
    assert isinstance(choice, dict)
    assert choice["endpoint"] == item.endpoints[0].id


def test_legacy_hwid_and_expiry_remain_enforced() -> None:
    item = saved(source_profile())["subscriptions"]["fixture"]
    item.update(userinfo_expiry=True, expires=300)
    assert request_headers(item, "a" * 64)["x-hwid"] == "a" * 64
    refresh(item, Reply(200, {"content-type": "application/json"}, item["raw"]), 200)
    assert item["expires"] == 300
    refresh(item, Reply(200, {"x-hwid-max-devices-reached": "true"}, ""), 201)
    assert item["authorized_at"] is None
    assert item["status"] == "denied"


def test_flat_vless_and_known_tcp_mask_preserve_the_checked_dial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    peer = profile["outbounds"][0]
    server = peer["settings"]["vnext"][0]
    peer["settings"] = {"address": server["address"], "port": server["port"], **server["users"][0]}
    peer["streamSettings"] = {
        "method": "raw",
        "security": "tls",
        "rawSettings": {"acceptProxyProtocol": False},
        "finalmask": {
            "tcp": [
                {
                    "type": "fragment",
                    "settings": {"packets": "tlshello", "length": "16-32", "delay": "1-2"},
                }
            ]
        },
    }
    peer["settings"]["email"] = "ignored@example.invalid"
    effective = build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])
    output = effective["outbounds"][0]
    assert output["settings"]["address"] == "192.0.2.19"
    assert "email" not in output["settings"]
    assert output["streamSettings"]["finalmask"] == peer["streamSettings"]["finalmask"]
    assert output["streamSettings"]["tlsSettings"]["serverName"] == "vpn.example"


def test_nested_alternate_dial_is_rejected_with_its_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    xhttp = profile["outbounds"][0]["streamSettings"]["splithttpSettings"]
    xhttp["extra"] = {"downloadSettings": {"address": "private.example"}}
    with pytest.raises(
        GatewayError, match=r"Security rejection at .*splithttpSettings\.extra\.downloadSettings"
    ) as error:
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])
    assert "private.example" not in str(error.value)


def test_finalmask_unknown_type_and_malformed_stream_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("agent.kvazar_agent.config.public_unicast", lambda _: True)
    profile = source_profile()
    peer = profile["outbounds"][0]
    peer["streamSettings"]["finalmask"] = {"tcp": [{"type": "unsupported-mask"}]}
    with pytest.raises(
        GatewayError, match=r"Unsupported finalmask type at .*finalmask\.tcp\[0\]\.type"
    ) as error:
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])
    assert "unsupported-mask" not in str(error.value)
    peer["streamSettings"] = {"network": [], "security": "tls"}
    with pytest.raises(GatewayError, match=r"Malformed configuration at .*streamSettings\.network"):
        build(saved(profile), {}, now=101, resolve=lambda _: ["192.0.2.19"])


def test_auto_http_uses_stable_origin_scoped_hwid_and_keeps_denial() -> None:
    hwid = "a" * 64
    item = saved(source_profile())["subscriptions"]["fixture"]
    item.update(provider="auto", url="https://sub.example/private-part")
    headers = request_headers(item, hwid)
    assert headers["x-hwid"] != hwid
    assert (
        headers["x-hwid"]
        == request_headers({**item, "url": "https://sub.example/other"}, hwid)["x-hwid"]
    )
    assert (
        headers["x-hwid"]
        != request_headers({**item, "url": "https://other.example/one"}, hwid)["x-hwid"]
    )
    refresh(
        item,
        Reply(
            200,
            {"content-type": "application/x-xray+json", "subscription-userinfo": "expire=500"},
            json.dumps(source_profile()),
        ),
        110,
    )
    assert item["status"] == "ready" and item["expires"] == 500
    refresh(item, Reply(404, {"x-hwid-limit": "true"}, ""), 120)
    assert item["status"] == "denied" and item["authorized_at"] is None


@pytest.mark.parametrize("title", ["private-part", "base64:invalid$", "\x1b[31mHidden", "a" * 36])
def test_untrusted_or_secret_subscription_title_is_not_displayed(title: str) -> None:
    item = saved(source_profile())["subscriptions"]["fixture"]
    refresh(
        item,
        Reply(200, {"content-type": "application/json", "profile-title": title}, item["raw"]),
        110,
    )
    assert item["status"] == "ready"
    assert "provider_title" not in item


def test_plain_title_preserves_utf8_header_octets() -> None:
    item = saved(source_profile())["subscriptions"]["fixture"]
    title = "🌐 Север"
    wire = title.encode().decode("latin-1")
    refresh(
        item,
        Reply(200, {"content-type": "application/json", "profile-title": wire}, item["raw"]),
        110,
    )
    assert item["provider_title"] == title
    assert item["name"] == "Existing"


def test_metadata_only_edit_preserves_disambiguated_endpoint_ids() -> None:
    profile = source_profile()
    peer = profile["outbounds"][0]
    profile["outbounds"].append({**peer, "tag": "proxy-2"})
    state = saved(profile)
    subscription = state["subscriptions"]["fixture"]
    previous = source_profiles("fixture", subscription)
    cursor = previous[0].endpoints[0].id
    state["server_settings"][cursor] = {"enabled": False}
    profile["outbounds"][0]["remarks"] = "Имя узла 🧭"
    subscription["raw"] = json.dumps([profile])
    reconcile_identity("fixture", subscription, previous)
    current = catalog(state, 110)[0]
    assert current.endpoints[0].id == cursor
    assert current.endpoints[0].name == "Имя узла 🧭"
    assert current.id == previous[0].id
    assert not state["server_settings"][cursor]["enabled"]


def test_generic_proxy_tag_falls_back_to_publicly_displayable_connection_metadata() -> None:
    profile = source_profile()
    del profile["remarks"]
    state = saved(profile)
    row = catalog(state, 110)[0]
    assert row.name == "vpn.example:443"
    assert row.endpoints[0].name == "vpn.example:443"


def test_ambiguous_names_and_short_ids_do_not_select_an_arbitrary_subscription() -> None:
    state = saved(source_profile())
    item = state["subscriptions"].pop("fixture")
    state["subscriptions"]["2000" + "0" * 20] = item
    state["subscriptions"]["2000" + "1" * 20] = dict(item)
    for reference in ("Existing", "2000"):
        with pytest.raises(GatewayError, match="Ambiguous subscription"):
            subscriptions(state, {"action": "disable", "id": reference}, 110)
    assert all(record["enabled"] for record in state["subscriptions"].values())


def test_cli_table_and_machine_output_have_consistent_labels(
    capsys: pytest.CaptureFixture[str],
) -> None:
    profile = catalog(saved(source_profile()), 101)[0]
    rows = [
        {
            "id": profile.id,
            "name": profile.name,
            "subscription_name": "Example",
            "endpoints": [profile.endpoints[0].id],
            "transports": ["xhttp"],
        }
    ]
    cli.output(rows, False, {"command": "profiles"})
    text = capsys.readouterr().out
    assert text.startswith("ID") and "🇫🇮 Север" in text and "xhttp" in text
    assert profile.id[:8] in text and profile.id not in text
    cli.output(rows, True, {"command": "profiles"})
    assert json.loads(capsys.readouterr().out) == rows
