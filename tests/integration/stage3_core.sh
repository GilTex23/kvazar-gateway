#!/bin/bash
set -euo pipefail

[[ ${KVAZAR_STAGE3_DISPOSABLE:-} == yes && $EUID == 0 && $(< /proc/1/comm) == systemd ]] ||
    { echo 'Run only as root in a disposable Debian 13 systemd VM.' >&2; exit 1; }
cd /opt/kvazar-gateway
[[ ! -e /opt/kvazar-gateway-runtime && ! -e /etc/kvazar-gateway && ! -e /var/lib/kvazar-gateway ]] ||
    { echo 'The TEST host must start with an empty native deployment.' >&2; exit 1; }

network=$(cat /proc/sys/net/ipv4/ip_forward /proc/net/route)
./install.sh
app=/opt/kvazar-gateway-runtime/app/selection/current
xray=/opt/kvazar-gateway-runtime/xray/selection/current
cli=$app/venv/bin/kvazar-gateway
before=$(sha256sum /etc/kvazar-gateway/hwid)
systemd-analyze verify "$app"/units/kvazar-gateway-{agent.service,refresh.service,refresh.timer,xray.service}
# Volatile installer state disappears on boot. Units manage their own directories.
unlink /run/kvazar-gateway/.kvazar-managed
rmdir /run/kvazar-gateway
printf '%s\n' 'https://subscription.example.invalid/fixture' |
    "$cli" subscription add --url-stdin
runuser -u kvazar-agent -- "$app/venv/bin/python" -I -B - <<'PY'
import json
import time
from kvazar_agent.model import load_state, save_state
from kvazar_agent.operations import STATE
from kvazar_agent.registry import catalog, remember_registry
from kvazar_agent.subscription import Reply, refresh

now = int(time.time())
state = load_state(STATE)
key = next(iter(state["subscriptions"]))
profile = {"remarks":"🧪 Synthetic", "outbounds":[
    {"tag":"vpn1","protocol":"vless","streamSettings":{"method":"raw","security":"tls","tlsSettings":{"serverName":"vpn.example"},"finalmask":{"tcp":[{"type":"fragment","settings":{"packets":"tlshello","length":"16-32","delay":"1-2"}}]}},"settings":{"vnext":[{"address":"192.0.2.10","port":443,"users":[{"id":"00000000-0000-4000-8000-000000000001","encryption":"none"}]}]}},
    {"tag":"vpn2","protocol":"vless","streamSettings":{"network":"splithttp","security":"tls","tlsSettings":{"serverName":"vpn.example"},"splithttpSettings":{"host":"vpn.example","path":"/fixture"}},"settings":{"address":"192.0.2.20","port":443,"id":"00000000-0000-4000-8000-000000000002","encryption":"none"}},
    {"tag":"direct","protocol":"freedom"}
], "routing":{"rules":[{"type":"field","domain":["full:example.org"],"outboundTag":"direct"}]}}
profile["outbounds"][0]["streamSettings"]["sockopt"] = {"tcpUserTimeout": 15000}
profile["burstObservatory"] = {
    "subjectSelector": ["vpn"],
    "pingConfig": {"destination": "https://probe.example/check", "connectivity": ""},
}
refresh(state["subscriptions"][key], Reply(200, {"content-type": "application/json", "profile-title": "Synthetic feed"}, json.dumps(profile)), now)
remember_registry(state, key, now)
chosen = catalog(state, now)[0]
state["connection"].update(mode="GATEWAY_AUTO", sources=[key], profile=chosen.id)
save_state(STATE, state)
PY
# Validate the leastPing and provider candidates with the real Xray. Documentation addresses
# are allowed only inside this validation process, with no VPN service started.
"$app/venv/bin/python" -I -B - <<'PY'
import time
from unittest.mock import patch

from kvazar_agent.config import build
from kvazar_agent.model import canonical, load_state
from kvazar_agent.operations import STATE
from kvazar_agent.runtime import Runtime

state = load_state(STATE)
now = int(time.time())
with patch("kvazar_agent.config.public_unicast", lambda address: str(address) in {"192.0.2.10", "192.0.2.20"}):
    for mode in ("GATEWAY_AUTO", "PROVIDER_PROFILE"):
        state["connection"]["mode"] = mode
        config = build(state, {}, now=now)
        Runtime().validate(canonical(config))
        print(f"Synthetic {mode} configuration validated")
PY
"$cli" subscription list | grep -F 'Synthetic feed'
"$cli" profiles | grep -F '🧪 Synthetic'
"$cli" server list | grep -F 'xhttp'
profile_id=$("$cli" --json profiles | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])')
source_id=$("$cli" --json profiles | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["source"])')
"$cli" connection set --mode DISABLED --sources "$source_id" --profile "$profile_id"
"$cli" validate
"$cli" register
"$cli" start
systemctl is-active --quiet kvazar-gateway-xray.service
[[ ! -e /run/kvazar-gateway ]]
ss -H -ltn 'sport = :10808 or sport = :10809' | awk '
    $4 != "127.0.0.1:10808" && $4 != "127.0.0.1:10809" { exit 1 }
    END { if (NR != 2) exit 1 }
'
systemctl start kvazar-gateway-refresh.service
"$cli" restart
./scripts/doctor.sh
if ./install.sh --dry-run; then
    echo 'Registered TEST units must block the install preview' >&2
    exit 1
fi

# Simulate an interrupted refresh that prepared an authoritative removal.
# The real refresh controller must stop Xray before it commits that state.
flock -x /run/kvazar-gateway-native.lock runuser -u kvazar-agent -- "$app/venv/bin/python" -I -B - <<'PY'
from kvazar_agent.model import load_state, save_state
from kvazar_agent.operations import STATE

state = load_state(STATE)
subscription = next(iter(state["subscriptions"].values()))
subscription.update(raw="[]", authorized_at=None, status="empty")
save_state(STATE.with_name(".gateway-next.json"), state)
PY
systemctl start kvazar-gateway-refresh.service || true
[[ ! -e /var/lib/kvazar-gateway/agent/.gateway-next.json ]]
if systemctl is-active --quiet kvazar-gateway-xray.service; then
    echo 'Interrupted authoritative removal must stop Xray' >&2
    exit 1
fi
"$cli" connection set --mode DISABLED
systemctl is-active --quiet kvazar-gateway-xray.service

manifest=deploy/manifests/artifacts.toml
copy=$(mktemp)
cp -- "$manifest" "$copy"
restore_manifest() {
    cp -- "$copy" "$manifest"
    unlink "$copy"
}
trap restore_manifest EXIT
sed -i '
/^\[geoip\]/,/^\[geosite\]/ {
    s/202612012205/202611252204/g
    s/9dc8e7de8db8300ce27b606f4a30632265713d2f33bcc568c0d2c44c825c8687/d4ec4c5e5d5a38c1399964ea9fd8c94288426a3b31b483904b67819fc07f4466/
}' "$manifest"
original=$(readlink -f "$xray")
"$cli" artifacts update-geo geoip
[[ $(readlink -f "$xray") != "$original" ]]
systemctl is-active --quiet kvazar-gateway-xray.service
changed=$(readlink -f "$xray")
sed -i 's/^sha256 = "d4ec4c5e/sha256 = "00000000/' "$manifest"
if "$cli" artifacts update-geo geoip; then
    echo 'Expected staged GeoAsset checksum failure' >&2
    exit 1
fi
[[ $(readlink -f "$xray") == "$changed" ]]
systemctl is-active --quiet kvazar-gateway-xray.service
"$app/venv/bin/python" -I -B - "$changed" "$original" <<'PY'
import sys
from pathlib import Path
from kvazar_agent.runtime import Runtime, locked
from scripts.kvazar_install.native import Paths

current, previous = map(Path, sys.argv[1:])
with locked():
    Runtime().begin_artifact(current, previous)
    Paths().core.select(previous, current)
PY
[[ $(readlink -f "$xray") == "$original" ]]
systemctl start kvazar-gateway-refresh.service
[[ $(readlink -f "$xray") == "$changed" ]]
[[ ! -e /var/lib/kvazar-gateway/xray/artifact-pending.json ]]
systemctl is-active --quiet kvazar-gateway-xray.service
"$cli" artifacts rollback
[[ $(readlink -f "$xray") == "$original" ]]
systemctl is-active --quiet kvazar-gateway-xray.service
restore_manifest
trap - EXIT

"$cli" stop
# Resume unregister after one of its owned links has already disappeared.
unlink /etc/systemd/system/kvazar-gateway-refresh.timer
"$cli" unregister
if systemctl is-active --quiet kvazar-gateway-agent.service; then
    echo 'The agent should be inactive after unregister' >&2
    exit 1
fi
[[ $(sha256sum /etc/kvazar-gateway/hwid) == "$before" ]]
[[ $(cat /proc/sys/net/ipv4/ip_forward /proc/net/route) == "$network" ]]
./uninstall.sh --purge
printf 'Stage 3 systemd TEST integration passed.\n'
