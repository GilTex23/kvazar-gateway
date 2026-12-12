#!/bin/bash
set -euo pipefail
umask 077

fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }
[[ $EUID == 0 && ${KVAZAR_STAGE6_DISPOSABLE:-} == yes && $# == 1 && -t 0 ]] ||
    fail 'Run as root from the console of a disposable VM with explicit opt-in and a checkout argument.'
case "$(dpkg --print-architecture)" in amd64|arm64) ;; *) fail 'Use Debian AMD64 or ARM64.' ;; esac
if [[ $(</proc/1/comm) != systemd ]] || ! grep -qx 'VERSION_ID="13"' /etc/os-release; then
    fail 'Use a fresh Debian 13 VM booted with systemd.'
fi
if ! command -v docker >/dev/null || ! docker compose version || ! docker info --format '{{.ServerVersion}}'; then
    fail 'Install and start rootful Docker Engine with Compose in this VM.'
fi
if docker info --format '{{json .SecurityOptions}}' | grep -Eq 'name=(rootless|userns)'; then
    fail 'Use rootful Docker without UID remapping for this fixture.'
fi
[[ -z $(docker ps -aq) ]] || fail 'Remove this test environment from service and use a VM with no containers.'
for path in /opt/kvazar-gateway-runtime /etc/kvazar-gateway /etc/kvazar-web /var/lib/kvazar-gateway /var/lib/kvazar-web; do
    [[ ! -e "$path" && ! -L "$path" ]] || fail "Existing state at $path. Use a fresh VM."
done
if getent passwd kvazar-api || getent group kvazar-api; then fail 'Existing socket identity.'; fi
for ns in kz6-provider kz6-client kz6-denied; do
    [[ ! -e /run/netns/$ns ]] || fail "Existing network namespace $ns."
done

checkout=$(realpath -- "$1")
git_read() { git -c safe.directory="$checkout" -C "$checkout" "$@"; }
revision=$(git_read rev-parse --verify HEAD)
printf 'Candidate %s on %s, kernel %s\n' "$revision" "$(dpkg --print-architecture)" "$(uname -r)"
read -rp 'Confirm a disposable VM snapshot exists. Type disposable-stage6: ' answer
[[ $answer == disposable-stage6 ]] || fail 'Snapshot confirmation missing.'

apt-get update
apt-get install -y --no-install-recommends jq curl openssl nftables iproute2 ca-certificates
[[ -r /etc/docker/daemon.json ]] ||
    fail 'Provision the dedicated Docker daemon as described in the smoke procedure.'
jq -e --slurpfile expected "$checkout/deploy/compose/docker-gateway.json" \
    '. as $actual | $expected[0] | to_entries | all(.[]; $actual[.key] == .value)' \
    /etc/docker/daemon.json >/dev/null || fail 'Docker daemon configuration does not match the GATEWAY profile.'
[[ $(</proc/sys/net/ipv4/ip_forward) == 0 ]] || fail 'IPv4 forwarding must be off.'
if nft list table inet kvazar_stage5 >/dev/null 2>&1 ||
   ip -j -4 rule show | jq -e 'any(.[]; .priority==10545)' >/dev/null; then
    fail 'Existing GATEWAY kernel state.'
fi
lab=$(mktemp -d /opt/kvazar-stage6.XXXXXX)
repo=$lab/repo
mkdir "$repo"
git_read -c tar.umask=0022 archive "$revision" | tar -xf - -C "$repo"
export COMPOSE_PROJECT_NAME=kvazar-stage6-smoke PYTHONDONTWRITEBYTECODE=1
envfile=$repo/deploy/compose/.env
dc() { docker compose --env-file "$envfile" -f "$repo/deploy/compose/compose.yml" "$@"; }
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
web=kvazar-gateway-web.service
xray=/opt/kvazar-gateway-runtime/xray/selection/current/xray
ns_provider=kz6-provider
ns_client=kz6-client
ns_denied=kz6-denied
panel=panel.example.invalid
origin=https://$panel:8443
lan=192.0.2.2
client=192.0.2.3
upstream=192.0.2.1
mac=02:00:00:00:00:03
fixture=198.51.100.10
vpn=192.0.0.9
feed=192.0.0.10

# shellcheck disable=SC2329
rollback() {
    local result=$?
    trap - EXIT INT TERM
    set +e
    bash "$repo/scripts/management-web.sh" disable
    # Restore the client route before removing an enrolled guard.
    ip -n "$ns_client" route replace default via "$upstream" 2>/dev/null
    if [[ -x "$kg" ]]; then
        if "$kg" --json status | jq -e '.operating_mode == "GATEWAY"' >/dev/null; then
            "$kg" gateway direct || printf '%s\n' 'DIRECT failed. Keep the VM offline and revert its snapshot.' >&2
        fi
        "$kg" stop
        "$kg" unregister
    fi
    [[ ! -f "$envfile" ]] || dc down --volumes --remove-orphans
    bash "$repo/scripts/management-socket.sh" disable
    for ns in "$ns_client" "$ns_denied" "$ns_provider"; do
        if [[ -e /run/netns/$ns ]]; then
            while IFS= read -r process; do
                kill "$process" 2>/dev/null
            done < <(ip netns pids "$ns")
            ip netns del "$ns"
        fi
    done
    rm -f -- "$lab/cookies" "$lab/body" "$lab/headers"
    printf 'Smoke exit %d. Revert the VM snapshot before reconnecting its uplink.\n' "$result" >&2
    exit "$result"
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

bash "$repo/install.sh"
"$kg" register
"$kg" stop
bash "$repo/scripts/management-socket.sh" enable
# Exercise the socket unit's cold-/run path before the panel validates or
# starts Xray. Limit removal to the fixture's verified, otherwise empty tree.
systemctl stop kvazar-gateway-api.socket kvazar-gateway-api.service
volatile=/run/kvazar-gateway
[[ $(stat -c '%u:%g:%a' "$volatile") == 0:0:755 &&
   $(cat "$volatile/.kvazar-managed") == 'kvazar-gateway stage-2 schema-1' ]] ||
    fail 'Unexpected native volatile ownership.'
rmdir -- "$volatile/api"
rm -- "$volatile/.kvazar-managed"
rmdir -- "$volatile"
systemctl start kvazar-gateway-api.socket
[[ -S "$volatile/api/control.sock" &&
   $(cat "$volatile/.kvazar-managed") == 'kvazar-gateway stage-2 schema-1' ]] ||
    fail 'Cold socket startup did not initialize the owned runtime directory.'
api_uid=$(id -u kvazar-api)
api_gid=$(id -g kvazar-api)
install -d -o "$api_uid" -g "$api_gid" -m 0700 /var/lib/kvazar-web
install -d -m 0755 /etc/kvazar-web/tls
cat >"$envfile" <<EOF
COMPOSE_PROJECT_NAME=$COMPOSE_PROJECT_NAME
KVAZAR_API_UID=$api_uid
KVAZAR_API_GID=$api_gid
KVAZAR_WEB_ORIGIN=$origin
KVAZAR_WEB_AUTHORITY=$panel:8443
KVAZAR_WEB_BIND_ADDRESS=$lan
KVAZAR_WEB_HTTPS_PORT=8443
KVAZAR_WEB_LAN_CIDR=192.0.2.0/24
KVAZAR_WEB_API_SUBNET=172.31.225.0/28
KVAZAR_WEB_PROXY_IP=172.31.225.1
KVAZAR_WEB_BACKEND_IP=172.31.225.2
EOF
dc config -q
dc build --pull backend
dc pull nginx
read -rp 'Disconnect the VM uplink in the hypervisor now. At the VM console type offline: ' answer
[[ $answer == offline && -z $(ip -4 route show default) && -z $(ip -6 route show default) ]] ||
    fail 'Disconnect the uplink and clear default routes in the disposable VM before retrying.'

ip netns add "$ns_provider"
ip netns add "$ns_client"
ip netns add "$ns_denied"
for ns in "$ns_provider" "$ns_client" "$ns_denied"; do ip -n "$ns" link set lo up; done
ip link add kz6lan type veth peer name kz6lanp netns "$ns_provider"
ip -n "$ns_client" link add kz6cl type veth peer name kz6clp netns "$ns_provider"
ip -n "$ns_provider" link add kz6br type bridge
for port in kz6lanp kz6clp; do
    ip -n "$ns_provider" link set "$port" master kz6br
    ip -n "$ns_provider" link set "$port" up
done
ip -n "$ns_provider" link set kz6br up
ip -n "$ns_provider" addr add "$upstream/24" dev kz6br
for addr in "$vpn" "$feed" "$fixture"; do ip -n "$ns_provider" addr add "$addr/32" dev lo; done
ip addr add "$lan/24" dev kz6lan
ip link set kz6lan up
for addr in "$vpn" "$feed" "$fixture"; do ip route add "$addr/32" via "$upstream" dev kz6lan; done
ip -n "$ns_client" link set kz6cl address "$mac"
ip -n "$ns_client" addr add "$client/24" dev kz6cl
ip -n "$ns_client" link set kz6cl up
ip netns exec "$ns_client" bash -c 'printf "1\n" >/proc/sys/net/ipv6/conf/all/disable_ipv6'
ip -n "$ns_client" route add default via "$upstream"
ip link add kz6other type veth peer name kz6otherp netns "$ns_denied"
ip addr add 203.0.113.1/24 dev kz6other
ip link set kz6other up
ip -n "$ns_denied" addr add 203.0.113.3/24 dev kz6otherp
ip -n "$ns_denied" link set kz6otherp up
ip -n "$ns_denied" route add "$lan/32" via 203.0.113.1
ip route get "$vpn" | grep -q "via $upstream dev kz6lan"
ip route get "$feed" | grep -q "via $upstream dev kz6lan"

openssl req -x509 -newkey rsa:2048 -nodes -days 2 -subj '/CN=Kvazar Disposable CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout "$lab/ca.key" -out "$lab/ca.crt" >/dev/null 2>&1
openssl req -new -newkey rsa:2048 -nodes -subj "/CN=$panel" \
    -keyout /etc/kvazar-web/tls/key.pem -out "$lab/leaf.csr" >/dev/null 2>&1
printf '%s\n' 'subjectAltName=DNS:panel.example.invalid,DNS:subscription.example.invalid,DNS:vpn.example.invalid' \
    'extendedKeyUsage=serverAuth' >"$lab/leaf.ext"
openssl x509 -req -in "$lab/leaf.csr" -CA "$lab/ca.crt" -CAkey "$lab/ca.key" -CAcreateserial \
    -extfile "$lab/leaf.ext" -days 2 -out /etc/kvazar-web/tls/cert.pem >/dev/null 2>&1
install -m 0644 "$lab/ca.crt" /usr/local/share/ca-certificates/kvazar-stage6-smoke.crt
update-ca-certificates
printf '%s subscription.example.invalid\n%s vpn.example.invalid\n' "$feed" "$vpn" >>/etc/hosts

mkdir "$lab/feed"
python3 - "$lab" "$vpn" "$feed" "$fixture" <<'PY'
import hashlib
import json
import ssl
import sys
import uuid
from pathlib import Path

lab = Path(sys.argv[1])
vpn, feed, echo = sys.argv[2:]
client = str(uuid.uuid4())
cert = Path("/etc/kvazar-web/tls/cert.pem").read_text(encoding="utf-8")
pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert)).hexdigest()
profile = {"outbounds": [{"tag": "vpn", "protocol": "vless", "settings": {
    "address": vpn, "port": 18444, "id": client, "encryption": "none",
}, "streamSettings": {"security": "tls", "tlsSettings": {
    "serverName": "vpn.example.invalid", "pinnedPeerCertSha256": pin,
}}}]}
peer = {"inbounds": [{"listen": vpn, "port": 18444, "protocol": "vless", "settings": {
    "clients": [{"id": client}], "decryption": "none",
}, "streamSettings": {"security": "tls", "tlsSettings": {"certificates": [{
    "certificateFile": "/etc/kvazar-web/tls/cert.pem", "keyFile": "/etc/kvazar-web/tls/key.pem",
}]}}}], "outbounds": [{"protocol": "freedom", "sendThrough": vpn, "settings": {"finalRules": [
    {"action": "allow", "network": "tcp", "ip": [feed], "port": "443"},
    {"action": "allow", "network": "tcp,udp", "ip": [echo], "port": "18080"},
    {"action": "block"},
]}}]}
(lab / "feed/profile.json").write_text(json.dumps(profile), encoding="utf-8")
(lab / "peer.json").write_text(json.dumps(peer), encoding="utf-8")
PY
printf 'kvazar-fixture' >"$lab/feed/ping"
ip netns exec "$ns_provider" "$xray" run -test -config "$lab/peer.json"
ip netns exec "$ns_provider" "$xray" run -config "$lab/peer.json" >"$lab/peer.log" 2>&1 &
ip netns exec "$ns_provider" python3 - "$feed" "$lab/feed" >"$lab/feed.log" 2>&1 <<'PY' &
import functools
import http.server
import ssl
import sys

handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=sys.argv[2])
with http.server.ThreadingHTTPServer((sys.argv[1], 443), handler) as server:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/etc/kvazar-web/tls/cert.pem", "/etc/kvazar-web/tls/key.pem")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()
PY
PYTHONPATH="$repo" ip netns exec "$ns_provider" python3 "$repo/tests/integration/stage5_gateway.py" \
    echo "$fixture" 18080 >"$lab/echo.log" 2>&1 &
for ((attempt=0; attempt<12; attempt++)); do
    if curl -fsS --noproxy '*' --cacert "$lab/ca.crt" --max-time 2 https://subscription.example.invalid/ping >/dev/null 2>&1 &&
       grep -qx READY "$lab/echo.log"; then break; fi
    sleep 1
done
[[ $(curl -fsS --noproxy '*' --cacert "$lab/ca.crt" --max-time 3 https://subscription.example.invalid/ping) == kvazar-fixture ]]
grep -qx READY "$lab/echo.log"

curl_args=(--noproxy '*' --cacert "$lab/ca.crt" --resolve "$panel:8443:$lan" --connect-timeout 2 --max-time 10)
api=$origin/api/v1
body=$lab/body
cookies=$lab/cookies
headers=$lab/headers
http() {
    local expected=$1 path=$2 code
    shift 2
    code=$(curl -sS "${curl_args[@]}" -c "$cookies" -b "$cookies" -D "$headers" \
        -o "$body" -w '%{http_code}' "$@" "$api/$path")
    [[ $code == "$expected" ]] || fail "$path returned $code, expected $expected."
    grep -qi '^X-Request-ID:' "$headers" || fail 'Missing correlation header.'
}
job() {
    local verb=$1 path=$2 json=$3 key op receipt state
    key=$(cd "$repo" && python3 -c 'from agent.kvazar_agent.management_cli import uuid7; print(uuid7())')
    printf '%s' "$json" | http 202 "$path" -X "$verb" -H "Origin: $origin" \
        -H "X-CSRF-Token: $csrf" -H "Idempotency-Key: $key" -H 'Content-Type: application/json' --data-binary @-
    op=$(jq -er .operation_id "$body")
    grep -qi "^location: /api/v1/operations/$op" "$headers" || fail 'Missing operation location.'
    for ((attempt=0; attempt<120; attempt++)); do
        http 200 "operations/$op"
        state=$(jq -er .state "$body")
        case "$state" in PENDING|RUNNING) sleep 1 ;; *) receipt=$(cat "$body"); printf '%s\n' "$receipt"; return ;; esac
    done
    fail "Operation $op timed out. Use its receipt to resolve the outcome."
}
ok() { jq -e '.state == "SUCCEEDED"'; }
rev() { http 200 status; jq -er .revision "$body"; }
revision_body() { jq -nc --arg rev "$(rev)" '{expected_revision:$rev}'; }
probe() {
    local want=$1 protocol
    for protocol in tcp udp; do
        [[ $(PYTHONPATH="$repo" ip netns exec "$ns_client" python3 "$repo/tests/integration/stage5_gateway.py" \
            probe "$fixture" 18080 "$protocol") == "$want" ]] ||
            fail "$protocol probe expected $want."
    done
}
inventory() {
    ip -N -j -4 rule show | jq -cS .
    ip -N -j -4 route show table all | jq -cS .
    nft -j list ruleset | jq -cS '[.nftables[] | select(.metainfo == null) | walk(if type == "object" and has("packets") and has("bytes") then del(.packets,.bytes) else . end)]'
}

bash "$repo/scripts/management-web.sh" enable
systemctl is-enabled "$web"
systemctl is-active "$web"
for ((attempt=0; attempt<30; attempt++)); do
    if curl -fsS "${curl_args[@]}" "$api/auth/setup" >"$body" 2>/dev/null; then break; fi
    sleep 1
done
http 200 auth/setup
jq -e '.state == "UNINITIALIZED"' "$body"
ip netns exec "$ns_client" curl -fsS "${curl_args[@]}" "$api/auth/setup" | jq -e '.state == "UNINITIALIZED"'
[[ $(curl -sS "${curl_args[@]}" -H 'Host: denied.example.invalid:8443' -o /dev/null -w '%{http_code}' "$api/auth/setup") == 421 ]]
outside=$(ip netns exec "$ns_denied" curl -sS "${curl_args[@]}" -H 'X-Kvazar-Client: 192.0.2.3' \
    -o /dev/null -w '%{http_code}' "$api/auth/setup")
[[ $outside == 403 ]] || fail "An unauthorized subnet with the correct Host received HTTP $outside instead of 403."

http 401 status
jq -e '.error.code == "AUTH_REQUIRED"' "$body"
token=$(bash "$repo/scripts/web-auth.sh" bootstrap-issue)
secret=$(openssl rand -hex 24)
bootstrap() { printf '{"token":"%s","username":"fixture-admin","password":"%s"}' "$token" "$secret"; }
login() { printf '{"username":"fixture-admin","password":"%s"}' "$secret"; }
bootstrap | http 403 auth/bootstrap -H 'Content-Type: application/json' --data-binary @-
jq -e '.error.code == "ORIGIN_DENIED"' "$body"
bootstrap | http 201 auth/bootstrap -H "Origin: $origin" -H 'Content-Type: application/json' --data-binary @-
bootstrap | http 409 auth/bootstrap -H "Origin: $origin" -H 'Content-Type: application/json' --data-binary @-
jq -e '.error.code == "AUTH_ALREADY_INITIALIZED"' "$body"
login | http 200 auth/login -H "Origin: $origin" -H 'Content-Type: application/json' --data-binary @-
unset token secret
grep -qi '^Set-Cookie: __Host-kvazar_session=.*Secure' "$headers"
grep -qi '^Set-Cookie: __Host-kvazar_session=.*HttpOnly' "$headers"
grep -qi '^Set-Cookie: __Host-kvazar_session=.*SameSite=Strict' "$headers"
csrf=$(jq -er .csrf_token "$body")
for mismatched in '' incorrect; do
    http 403 runtime/stop -X POST -H "Origin: $origin" -H "X-CSRF-Token: $mismatched" \
        -H 'Content-Type: application/json' --data '{}'
    jq -e '.error.code == "CSRF_INVALID"' "$body"
done
http 403 runtime/stop -X POST -H 'Origin: https://denied.example.invalid' -H "X-CSRF-Token: $csrf" \
    -H 'Content-Type: application/json' --data '{}'
jq -e '.error.code == "ORIGIN_DENIED"' "$body"

pid=$(docker inspect --format '{{.State.Pid}}' "$(dc ps -q backend)")
[[ $(awk '/^Uid:/ {print $3}' "/proc/$pid/status") == "$(cat /etc/kvazar-gateway/api-peer-uid)" ]]
[[ $(awk '/^Gid:/ {print $3}' "/proc/$pid/status") == "$api_gid" ]]
[[ $(awk '/^CapEff:/ {print $2}' "/proc/$pid/status") == 0000000000000000 ]]
[[ $(awk '/^NoNewPrivs:/ {print $2}' "/proc/$pid/status") == 1 ]]
[[ $(stat -c '%u:%g:%a' /run/kvazar-gateway/api) == "0:$api_gid:750" ]]
[[ $(stat -c '%u:%g:%a' /run/kvazar-gateway/api/control.sock) == "0:$api_gid:660" ]]
bad_uid=65532
[[ $api_uid != "$bad_uid" ]] || bad_uid=65531
for who in "$api_uid" "$bad_uid"; do
    dc exec -T --user "$who:$api_gid" backend python - "$who" "$api_uid" "$api_gid" <<'PY'
import json
import os
import socket
import sys

uid, approved, group = map(int, sys.argv[1:])
assert uid == os.geteuid() and group == os.getegid()
request = {"version": 1, "request_id": "stage6-smoke", "operation": "status.get", "params": {}}
with socket.socket(socket.AF_UNIX) as sock:
    sock.settimeout(8)
    sock.connect("/run/kvazar-gateway/api/control.sock")
    # Both processes must pass filesystem permissions before SO_PEERCRED is tested.
    try:
        sock.sendall(json.dumps(request).encode() + b"\n")
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            response = stream.read(131074)
    except (BrokenPipeError, ConnectionResetError):
        response = b""
if uid == approved:
    reply = json.loads(response)
    assert reply["request_id"] == request["request_id"] and reply["result"]["registered"]
else:
    assert not response, "Unexpected dispatch to unauthorized peer"
PY
done
printf '%s\n' 'PASS: trusted HTTPS, bootstrap, login, Origin, CSRF, and actual Unix peer authorization.'

sub=$(job POST subscriptions "$(jq -nc --arg r "$(rev)" \
    '{expected_revision:$r,url:"https://subscription.example.invalid/profile.json",name:"Smoke fixture",provider:"generic"}')" |
    jq -er 'select(.state == "SUCCEEDED") | .result.subscription_id')
job POST "subscriptions/$sub/refresh" '{}' | jq -e '.state=="SUCCEEDED" and .result.eligible'
http 200 "profiles?subscription_id=$sub"
profile=$(jq -er '.items[0].profile_id' "$body")
selection=$(jq -nc --arg r "$(rev)" --arg s "$sub" --arg p "$profile" \
    '{expected_revision:$r,selection:{mode:"PROVIDER_PROFILE",subscription_id:$s,profile_id:$p}}')
job POST connection/validate "$selection" | ok
job PUT connection "$selection" | ok
job POST runtime/start "$(revision_body)" | ok
for proxy in http://127.0.0.1:10809 socks5h://127.0.0.1:10808; do
    [[ $(curl -fsS --noproxy '' --proxy "$proxy" --cacert "$lab/ca.crt" --max-time 8 \
        https://subscription.example.invalid/ping) == kvazar-fixture ]]
done
systemctl stop "$web"
running=$(dc ps --status running -q)
[[ -z $running ]] || fail 'Web stack is still running.'
systemctl is-active kvazar-gateway-api.socket
systemctl is-active kvazar-gateway-refresh.timer
[[ $(curl -fsS --noproxy '' --proxy http://127.0.0.1:10809 --cacert "$lab/ca.crt" --max-time 8 \
    https://subscription.example.invalid/ping) == kvazar-fixture ]]
"$kg" --json status | jq -e '.running_requested and .xray_active'
"$kg" stop
if curl -fsS --noproxy '' --proxy http://127.0.0.1:10809 --cacert "$lab/ca.crt" --max-time 3 \
    https://subscription.example.invalid/ping >/dev/null 2>&1; then fail 'Proxy still open after native Stop.'; fi
"$kg" start
[[ $(curl -fsS --noproxy '' --proxy http://127.0.0.1:10809 --cacert "$lab/ca.crt" --max-time 8 \
    https://subscription.example.invalid/ping) == kvazar-fixture ]]
"$kg" stop
printf '%s\n' 'PASS: TEST traffic, native Stop and native Start with Compose services stopped.'
systemctl start "$web"
for ((attempt=0; attempt<30; attempt++)); do
    if curl -fsS "${curl_args[@]}" "$api/auth/setup" >/dev/null 2>&1; then break; fi
    sleep 1
done
http 200 status
jq -e '.host.mode == "TEST" and (.requested_running | not)' "$body"

probe "$client"
inventory >"$lab/network.before"
printf 'Docker live, IPv4 forwarding=%s\n' "$(cat /proc/sys/net/ipv4/ip_forward)"
plan=$(job POST network/mode-plans "$(jq -nc --arg r "$(rev)" --arg ip "$client" --arg mac "$mac" \
    '{expected_revision:$r,target:"GATEWAY",enrollment:{interface:"kz6lan",client_ipv4:$ip,client_mac:$mac}}')")
if jq -e '.state == "FAILED" and .error.code == "NETWORK_CONFLICT"' <<<"$plan" >/dev/null; then
    inventory | cmp "$lab/network.before" -
    http 200 status
    jq -e '.host.mode == "TEST" and (.requested_running | not)' "$body"
    probe "$client"
    printf '%s\n' 'BLOCKER: Docker-active GATEWAY preflight rejected the host and preserved network state.' >&2
    exit 1
fi
plan_id=$(jq -er 'select(.state == "SUCCEEDED") | .result.plan_id' <<<"$plan")
job POST network/mode "$(jq -nc --arg r "$(rev)" --arg p "$plan_id" \
    '{expected_revision:$r,plan_id:$p,confirm:"GATEWAY"}')" |
    jq -e '.state=="SUCCEEDED" and .result.protection.value=="GUARDED"'
ip -n "$ns_client" route replace default via "$lan"
probe blocked
job POST runtime/start "$(revision_body)" | jq -e '.state=="SUCCEEDED" and .result.protection.value=="INTERCEPTING"'
probe "$vpn"
printf '%s\n' 'PASS: Docker started before GATEWAY.'

systemctl stop "$web"
systemctl stop docker.service docker.socket
if systemctl is-active --quiet docker.service; then fail 'Docker did not stop.'; fi
"$kg" stop
probe blocked
"$kg" start
probe "$vpn"
systemctl start docker.service
systemctl start "$web"
for ((attempt=0; attempt<30; attempt++)); do
    if curl -fsS "${curl_args[@]}" "$api/auth/setup" >/dev/null 2>&1; then break; fi
    sleep 1
done
# Let the registered native timer execute its revalidation after the engine restart.
systemctl start kvazar-gateway-refresh.service
http 200 status
jq -e '.host.effective_mode=="GATEWAY" and .runtime.value=="READY" and .protection.value=="INTERCEPTING"' "$body"
probe "$vpn"
[[ $(</proc/sys/net/ipv4/ip_forward) == 0 ]] || fail 'Docker enabled IPv4 forwarding.'
printf '%s\n' 'PASS: GATEWAY started before Docker.'

job POST runtime/stop '{}' | jq -e '.state=="SUCCEEDED" and .result.protection.value=="GUARDED"'
probe blocked
ip -n "$ns_client" route replace default via "$upstream"
plan_id=$(job POST network/mode-plans "$(jq -nc --arg r "$(rev)" '{expected_revision:$r,target:"DIRECT"}')" |
    jq -er 'select(.state=="SUCCEEDED") | .result.plan_id')
job POST network/mode "$(jq -nc --arg r "$(rev)" --arg p "$plan_id" \
    '{expected_revision:$r,plan_id:$p,confirm:"DIRECT"}')" |
    jq -e '.state=="SUCCEEDED" and .result.effective_mode=="DIRECT"'
inventory | cmp "$lab/network.before" -
probe "$client"
printf '%s\n' 'PASS: Docker-active GATEWAY enrollment, Start, guarded Stop and DIRECT rollback.'
