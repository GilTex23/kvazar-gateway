# Stage 6 deployment smoke test

Run on Debian 13 AMD64 and ARM64. Use disposable VMs booted with systemd,
with snapshots, a hypervisor console, and rootful Docker Engine with
Compose and BuildKit. Use the dedicated daemon profile from
[ADR 0012](adr/0012-docker-and-gateway-coexistence.md). This fixture uses an
identity-mapped daemon. A deployment with user namespace remapping needs
separate validation of its host-visible UID and GID.

Start with a fresh VM and a clean checkout of the candidate. The script
exports the checked-out commit into a root-owned deployment copy, installs
the native package, builds the pinned images and provisions the real socket.
It prompts for snapshot confirmation and asks the operator to disconnect the
VM uplink **at the hypervisor** before creating the test network. Use the VM
console throughout. Keep the VM offline until the snapshot is restored.

On the fresh VM, provision the dedicated Docker settings and reboot while
the uplink is still connected. The boot clears any volatile hooks created
by the daemon's previous default configuration.

```bash
cd /path/to/kvazar-gateway
sudo test ! -e /etc/docker/daemon.json &&
  sudo install -D -m 0644 deploy/compose/docker-gateway.json /etc/docker/daemon.json &&
  sudo reboot
```

After reboot, run the smoke test from the console.

```bash
cd /path/to/kvazar-gateway
sudo env KVAZAR_STAGE6_DISPOSABLE=yes \
  bash tests/integration/stage6_deployment.sh "$PWD"
```

The script generates the Compose configuration. Nginx binds
192.0.2.2:8443 for https://panel.example.invalid:8443 and admits source
192.0.2.0/24. The private API bridge uses 172.31.225.0/28, with the
backend at 172.31.225.2 and Nginx originating proxy connections from the
host's bridge address 172.31.225.1. The backend uses
the UID and GID allocated by the socket helper and a disposable SQLite
directory. The authorized client is 192.0.2.3 on kz6lan. A separate
namespace on 203.0.113.0/24 probes the source restriction.

The script generates a CA, server certificate and single-use administrator
credentials. It verifies TLS with that CA and the configured hostname.
The fake HTTPS subscription, TLS VPN peer and TCP/UDP echo server run in
the provider namespace. The two IANA special-purpose IPv4 addresses for
the feed and VPN have explicit host routes into that namespace after
uplink disconnection. This exercises the normal address validation while
keeping all fixture traffic inside the VM.
[IANA address registry](https://www.iana.org/assignments/iana-ipv4-special-registry/iana-ipv4-special-registry.xhtml)

The synthetic profile pins the generated VPN leaf certificate.
[Xray TLS settings](https://xtls.github.io/en/config/transports/tls.html)

## Expected results

| Check | Expected result |
| --- | --- |
| Managed Compose and Nginx | The installed web service is enabled and starts the locally prepared project. Trusted HTTPS responds from the management LAN. An unexpected Host returns 421. An unauthorized source with the correct Host and a forged client header receives 403. |
| Authentication | Unauthenticated status returns 401. Bootstrap without Origin returns 403, bootstrap with the issued token returns 201, and replay returns 409. Login returns 200 with a secure HttpOnly SameSite cookie. Missing or wrong CSRF and a foreign Origin return 403 with their documented codes. |
| Deployed socket | The effective UID and GID in host /proc match provisioning. The approved container UID receives the correlated status.get response. A different container UID with the same GID passes the socket filesystem check and receives no protocol reply. |
| API-first startup | Starting the socket with the fixture's volatile tree absent creates the marked native parent. The subsequent profile validation and TEST Start succeed. |
| Native independence | TEST serves HTTPS through loopback SOCKS5 and HTTP. Stopping the web unit stops both containers. The API socket, refresh timer and TEST proxy stay active. CLI Stop closes the proxy and CLI Start restores it. |
| Docker before GATEWAY | Enrollment admits only a closed guard. Separate Start passes synthetic TCP and UDP. |
| GATEWAY before Docker | With the Docker service and socket stopped, a native Start restores interception. Starting Docker and Compose preserves interception after native revalidation. Stop blocks both protocols. DIRECT and restoration of the test client's ordinary route return the baseline traffic and owned-object inventory. |

If the engine creates a foreign hook or enables IPv4 forwarding, expect
FAILED / NETWORK_CONFLICT at GATEWAY preflight, or closed admission with
an explicit unverified guard after revalidation of an already running
GATEWAY. The script exits nonzero on either conflict. A preflight
rejection also checks that TEST and the baseline inventory were preserved.
Leave foreign rules intact.
[Docker packet filtering and sysctls](https://docs.docker.com/engine/network/packet-filtering-firewalls/)

## Managed web reboot and independent stop

Use a persistent lab deployment for the reboot check. Keep its LAN address
configured across boots and its authenticated HTTPS origin reachable from
an allowed LAN client. The smoke script above uses temporary interfaces
and cleans up on exit. Finish setup and verify an authenticated status
before this check. Use the same database, CA, operator account and Compose
project after reboot. Use a disposable snapshot when verifying on a VM.

On the host, verify the boot registration and reboot from a console.

```bash
sudo systemctl is-enabled kvazar-gateway-web.service
sudo reboot
```

After boot, wait for the services to become active. Run these checks
before issuing any manual Compose or web start command.

```bash
(
  set -e
  for unit in docker.service kvazar-gateway-api.socket \
      kvazar-gateway-refresh.timer kvazar-gateway-web.service; do
    sudo systemctl is-active "$unit"
  done
)
sudo journalctl -b -u kvazar-gateway-web.service --no-pager
```

From an allowed LAN client, substitute the actual origin and CA below.
If DNS is unavailable, add `--resolve panel.example.invalid:8443:192.0.2.2`
to the `tls` array with the configured host, port and address. Require
successful certificate and hostname validation for every request. Use a
fresh login with the existing administrator account and keep its cookie
in a private temporary directory.

```bash
(
  set +x
  set -euo pipefail
  origin=https://panel.example.invalid:8443
  ca=/path/to/lab-ca.pem
  tls=(--cacert "$ca" --max-time 10)
  umask 077
  work=$(mktemp -d)
  trap 'rm -f -- "$work/cookies"; rmdir -- "$work"' EXIT
  curl -fsS "${tls[@]}" "$origin/api/v1/auth/setup" | jq -e '.state == "READY"'
  python3 -c 'import getpass,json; print(json.dumps({
    "username": getpass.getpass("Administrator username: "),
    "password": getpass.getpass("Password: ")
  }))' | curl -fsS "${tls[@]}" -H "Origin: $origin" -H 'Content-Type: application/json' \
    -c "$work/cookies" --data-binary @- -o /dev/null "$origin/api/v1/auth/login"
  curl -fsS "${tls[@]}" -b "$work/cookies" "$origin/api/v1/status" |
    jq -e '.registered == true and (.revision | type == "string")'
)
```

In TEST with Xray already started and a verified synthetic HTTPS fixture,
check that the web shutdown stops both containers and leaves the native
socket, refresh timer, and loopback HTTP proxy working. Set `fixture` and
`ca` to the same diagnostic endpoint and trust used before the stop.

```bash
(
  set -euo pipefail
  cd /opt/kvazar-gateway
  kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
  fixture=https://subscription.example.invalid/ping
  ca=/path/to/lab-ca.pem
  dc() { sudo docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yml "$@"; }
  native_proxy() {
    sudo "$kg" --json status | jq -e '.operating_mode == "TEST" and .xray_active and .running_requested'
    curl -fsS --noproxy '' --proxy http://127.0.0.1:10809 --cacert "$ca" \
      --max-time 8 -o /dev/null "$fixture"
  }
  native_proxy
  sudo systemctl stop kvazar-gateway-web.service
  running=$(dc ps --status running -q)
  test -z "$running"
  sudo systemctl is-active kvazar-gateway-api.socket
  sudo systemctl is-active kvazar-gateway-refresh.timer
  native_proxy
  sudo systemctl start kvazar-gateway-web.service
)
```

Both `jq` checks on the LAN client should return `true`, and the two native
proxy requests should succeed. Repeat the authenticated status request after
resuming web service. See the [web rollback](installation.md#stop-upgrade-and-roll-back-the-web-deployment)
if startup fails.

## Rollback and evidence

The exit handler disables the managed web service, restores the test client's
ordinary route, requests DIRECT if enrolled, stops and unregisters the runtime, stops the named
Compose project, disables the API socket and removes its three fixture
namespaces. A failed DIRECT or any cleanup conflict keeps the VM offline
until snapshot restoration. Revert the VM snapshot even after a successful
run to remove Docker images, packages, CA trust, hostname entries and all
disposable state.

Record revision, architecture, kernel, Docker and Compose versions, passed
checkpoints and stable error codes. Keep tokens, cookies, passwords,
private keys and full runtime output in the disposable VM. Exit zero
requires the positive GATEWAY branch and the source restriction check.

The fixture's HTTPS feed, generated Xray configuration, TLS VPN tunnel
through the loopback HTTP proxy and baseline TCP/UDP probes passed with
Xray 26.11.9 in private AMD64 WSL2 namespaces. The complete Compose
procedure still requires a run on both VM architectures.
