# Multi-client IPv4 GATEWAY trial

## Two Wi-Fi devices before changing shared DHCP

Use the reviewed native release and retain independent SSH or console
access through the SNR. The example uses ODROID `192.168.50.2` on `end0`
and SNR `192.168.50.1`. Identify the addresses and MACs that your two test
devices actually use on this SSID. Select an admitted profile with known
provider DIRECT and VPN matches for the trial. If single-client GATEWAY is
active, first restore that client's upstream route and complete its existing
DIRECT transition. TEST remains the default on unconfigured hosts.

In the panel, open **Network**, select external DHCP, and review and apply
the LAN GATEWAY plan. Verify the LAN forwarding observation and the guard.
Start the proxy separately. Follow the test-client steps below and change
policies from **Devices**. The command-line path remains available.
Upgrade the native app and the panel image together on an existing host so
the running socket service has the current LAN and DHCPv4 permissions.
Use the [managed upgrade sequence](installation.md#stop-upgrade-and-roll-back-the-web-deployment).

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" stop
sudo "$kg" gateway enable-lan --interface end0 --upstream 192.168.50.1
sudo systemctl enable --now kvazar-gateway-lan-forwarding.service
sudo "$kg" validate
sudo "$kg" start
```

Forwarding starts after the owned guard is installed. It enables IPv4
forwarding on `end0` only. Kvazar suppresses IPv4 redirects on that
interface and source-NATs only admitted DIRECT flows to the ODROID address
so their replies return through the guarded path. The global IPv4 forwarding
setting must stay off. Keep the dedicated Docker profile when Compose runs
alongside GATEWAY. [Docker and GATEWAY](adr/0012-docker-and-gateway-coexistence.md)

1. On the two test devices only, select the ODROID as IPv4 gateway. Keep a
   unique address and the existing subnet mask. Use an approved off-link DNS
   resolver for the protected test. Reach an ODROID LAN service from each
   device so its IPv4/MAC binding appears in the neighbor table.
2. Open **Devices** and refresh. Both devices start with `ROUTING_RULES`. Set
   device B to `DIRECT` and wait for its operation receipt. Check the
   effective policy after the readback. Verify A reaches a trusted
   HTTPS test endpoint matched by a VPN rule with VPN egress and B reaches
   it with the SNR's usual egress. On A also verify a provider DIRECT match.
   Add a local `PROXY` rule for that destination, verify VPN egress, then
   remove the override and verify ordinary egress again. Use a profile with
   an unambiguous PROXY destination. Record both IPv4 addresses and routes.
3. Switch B to `ROUTING_RULES` and verify the VPN and provider DIRECT matches.
   Switch A to `DIRECT` and verify ordinary egress. Both policy switches use
   the current lease. While A is DIRECT, use **Stop proxy** in the panel and
   verify Xray is stopped. A should still reach the HTTPS endpoint. B should
   fail for both destinations, and local management should remain reachable.
   Start again, verify B recovers, and leave the devices in the approved test
   policies.
4. On each device under `ROUTING_RULES`, test a known dual-stack HTTPS fixture
   over IPv4 and then force IPv6, for example `curl -4` and `curl -6` on a
   test laptop. Inspect the routes for an IPv6 default learned from the SNR.
   Use a fixture matched by a VPN rule for the IPv4 egress comparison.
   Successful ordinary IPv6 is a bypass and blocks rollout until the test
   clients or upstream suppress that path.
   An on-link SNR DNS resolver is a separate bypass if it recurses directly
   to the WAN. Verify the chosen DNS path before expanding the trial.

The policy write uses the existing HTTP endpoint, CSRF header, operation
receipt and revision. With an already authenticated cookie jar and CSRF
token from `/api/v1/auth/session`, run this from a trusted LAN client. Use
system trust or pass the deployment CA with `--cacert`. Generate a fresh
UUIDv7 for each deliberate switch and keep that key if retrying the same
request. `device_id`, `origin`, `cookie_jar`, `csrf`, and `key` below are
local shell variables. On the ODROID you can generate the key with the
installed Python using `"${kg%/*}/python" -I -B -c 'from kvazar_agent.management_cli import uuid7; print(uuid7())'`.

```bash
api="$origin/api/v1"
revision=$(curl -fsS -b "$cookie_jar" "$api/status" | jq -er .revision)
policy=DIRECT
receipt=$(jq -nc --arg r "$revision" --arg p "$policy" \
  '{expected_revision:$r,policy:$p}' |
  curl -fsS -X PUT -b "$cookie_jar" -H "Origin: $origin" \
    -H "X-CSRF-Token: $csrf" -H "Idempotency-Key: $key" \
    -H 'Content-Type: application/json' --data-binary @- "$api/devices/$device_id/policy")
op=$(jq -er .operation_id <<<"$receipt")
curl -fsS -b "$cookie_jar" "$api/operations/$op" | jq '{state,result,error}'
curl -fsS -b "$cookie_jar" "$api/devices" |
  jq --arg id "$device_id" '.items[] | select(.device_id == $id) | {requested_policy,effective_policy}'
```

Poll the receipt until terminal before testing a new connection. The native
identity is scoped to interface and MAC. DIRECT is effective only for the
confirmed MAC/IPv4 pair. If a device changes address or rotates its MAC, it
follows `ROUTING_RULES` until the operator verifies its current binding and
reapplies DIRECT. A different MAC cannot inherit an old IP's
DIRECT exception.

Once the two-device check passes, open **Network** and select the existing
DHCP server. Use the displayed Kvazar address as the sole Option 3 router
and follow the client renewal and rollback steps in the panel. This deployment
protects traffic delivered to Kvazar. It cannot stop a client from selecting
the SNR directly on the same LAN. With the ODROID down, both policies lose
off-link access through it. Keep a console or a separate ordinary-route
device for recovery. [DHCP router option](https://www.rfc-editor.org/rfc/rfc2132.html#section-3.5)

## Verify the profile DNS listener before advertising Option 6

For an existing LAN enrollment, restore router settings and use the DIRECT
teardown below before upgrading and enrolling LAN GATEWAY again. The new
enrollment installs the scoped DNS guard. Resolve any existing wildcard or
LAN-address port 53 listener conflict before enrolling. A resolver bound only
to loopback can remain available for the host.

Select and start a compatible Provider Profile. The profile needs explicit
Xray routing by DNS resolver `inboundTag`, an eligible VPN default resolver,
and domain matches for any direct resolver. Check **Network → LAN DNS
listener** for the gateway IPv4 address and UDP/TCP port 53. If it is
unavailable, keep existing DHCP DNS settings.

On a test client, point `dig` at the Kvazar address and check a known DIRECT
domain and a VPN domain over both UDP and TCP. Verify their respective
resolver paths with controlled answers or resolver-side observations.
Repeat with the VPN peer unavailable and Xray still running. A fresh VPN
domain query must fail without reaching the direct resolver. Stop Xray and
verify the LAN listener becomes unavailable. Restore Xray and retest.

Once verified, advertise the Kvazar IPv4 address as the sole DNS resolver for
the tested covered clients using Option 6, or enter it in the Kvazar DHCPv4
form. Kvazar can advertise its LAN IPv4 for both Option 3 and Option 6.
With this choice, DHCPv4 starts only after LAN DNS is verified on UDP and TCP
port 53. After reboot, an enabled DHCPv4 service retries while the listener
is unavailable and keeps the configured resolver list. Host DNS remains
separate. Devices that require upstream DNS while Xray is stopped need a
separate DNS setting or DHCP policy. Restore the original DNS values and
renew leases before tearing down LAN GATEWAY. Verify IPv6 and app-managed
encrypted DNS separately.

## Optional Kvazar DHCPv4

Router DHCP plus Option 3 is the baseline. Enable Kvazar DHCPv4 only after
the two-device trial. It is off by default and requires `dnsmasq-base` from
Debian, a static ODROID LAN address, the verified
LAN guard, and explicit confirmation that the existing DHCPv4 server on
that segment is disabled. Save the original server settings before changing
them. Keep the chosen pool or reservations disjoint from retained static
addresses and leases unless migration and expiry have been verified.

In **Network**, choose **Kvazar DHCPv4** and follow this order.

1. Keep router DHCPv4 on. On a supported Armbian host, reserve the current
   ODROID address on the router. Review the observed Ethernet interface,
   IPv4/prefix, upstream route, and host DNS. Check the proposed client pool
   against static addresses and current leases. Edit the prefix, gateway,
   IPv4 host resolvers or pool before reviewing the native plan. The first
   version keeps the current management IPv4 and the interface that carries
   its default route. An existing LAN enrollment additionally binds its
   subnet and upstream.
2. Confirm **Check host IPv4 plan**. The host prepares `dnsmasq-base`,
   verifies the independent rollback units, and applies a dedicated Netplan
   file. Reopen the same trusted HTTPS address, review the readback and
   explicitly confirm **Review and keep verified IPv4**. The three-minute
   confirmation window starts when the host begins changing Netplan.
   If the connection drops, reopen the panel. Without confirmation the
   watchdog restores router DHCP on the host. A reboot before confirmation
   restores the previous Netplan setup before networkd starts. The panel
   reports recovery only after the interface has a DHCPv4 lease, default
   route and link DNS. If the panel still shows pending recovery, leave
   router DHCP on and check those values from the host console.
3. Keep the separately tested LAN GATEWAY active. Save the client pool,
   DNS, duration and reservations while Kvazar DHCPv4 is stopped. Host DNS
   and the DNS advertised to clients are separate settings.
4. Disable DHCPv4 manually on the router, confirm that step in the panel,
   and review the conflict-check result before enabling Kvazar. Renew a
   lease on one test client. Verify its entry in **Active leases**, its
   IPv4 default gateway and DNS, and the expected device policy.

Guided preparation supports Armbian with one default IPv4 route through a
standalone Ethernet interface defined by name in Netplan and managed by
systemd-networkd and systemd-resolved. The existing IPv4 configuration on
that link must come from DHCP. Existing IPv6 configuration and the original
Netplan files are retained. The overlay is
`/etc/netplan/99-zz-kvazar-dhcpv4.yaml`. The package remains installed after
rollback. Hosts already configured with static IPv4 can use the existing
manual prerequisite path.

For rollback, stop Kvazar DHCPv4 and verify it is stopped. Restore router
DHCPv4, renew a test client and verify its ordinary route. Then use **Review
restoration of host DHCP** if you also want to remove the static IPv4 overlay.
Keep local console access available during the first physical trial.
See the [API contract](lan-management-api.md).

```bash
sudo apt-get install --no-install-recommends dnsmasq-base
sudo "$kg" dhcpv4 enable --interface end0 \
  --start 192.168.50.100 --end 192.168.50.180 --dns 1.1.1.1 \
  --lease-seconds 3600 --reservation 02:00:00:00:00:04=192.168.50.90 \
  --router-dhcp-disabled
sudo "$kg" --json dhcpv4 status
```

Substitute approved resolvers and actual reservation values. Repeat `--dns`
for up to three resolvers and `--reservation` for each pin. Kvazar advertises
its own address via Option 3 and supplies IPv4 leases only. Its dnsmasq
instance has DNS serving disabled and uses its own configuration and lease
file. Activation rejects a local UDP/67 collision or a server response to
LAN discovery probes. The same check runs before boot activation. A server
that ignores the probes can still serve other clients, so the operator's
confirmation and a verified lease renewal remain required. Changing the
DHCP configuration requires a deliberate disable and enable. The same
device-policy API is used with either DHCP server.

### Recover a stopped DHCPv4 service with a missing unit

Use the installed native CLI to recover a missing registration and clear a
stale intent. The command checks the unit, process and local UDP port 67
before modifying state. It preserves saved DHCP settings and leases.

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" --json dhcpv4 disable
sudo "$kg" --json dhcpv4 status
sudo systemctl show -p LoadState -p ActiveState -p UnitFileState kvazar-gateway-dhcpv4.service
```

Expect `enabled:false,active:false` and an inactive, loaded unit. A unit
state of `linked` means the Kvazar template is registered for manual
activation. If the CLI reports a conflicting unit or an active listener,
inspect the loaded unit and the UDP/67 owner before proceeding.

On the older `bde5ea7` app, restore the missing registration first so its
CLI can clear the intent before the upgrade. This applies when the
installed template is intact and the native service is already stopped.

```bash
sudo bash -s <<'RECOVER'
set -euo pipefail
unit=kvazar-gateway-dhcpv4.service
app=/opt/kvazar-gateway-runtime/app/selection/current
template="$app/units/$unit"
lock=/run/kvazar-gateway-native.lock
[[ -f $lock && ! -L $lock && $(stat -c '%u:%a:%h' -- "$lock") == 0:600:1 ]]
(
  flock -n 9
  [[ ! -e /etc/systemd/system/$unit && ! -L /etc/systemd/system/$unit ]]
  [[ $(systemctl show -p LoadState --value "$unit") == not-found ]]
  state=$(systemctl show -p ActiveState --value "$unit")
  [[ $state == inactive || $state == failed ]]
  [[ $(systemctl show -p MainPID --value "$unit") == 0 ]]
  overrides=$(systemctl show -p FragmentPath -p DropInPaths --value "$unit")
  [[ -z $overrides ]]
  listeners=$(ss -H -lun 'sport = :67')
  [[ -z $listeners ]]
  [[ -f $template && ! -L $template && $(stat -c '%u' -- "$template") == 0 ]]
  mode=$(stat -c '%a' -- "$template")
  (( (8#$mode & 022) == 0 ))
  systemctl link "$template"
) 9<"$lock"
"$app/venv/bin/kvazar-gateway" --json dhcpv4 disable
"$app/venv/bin/kvazar-gateway" --json dhcpv4 status
RECOVER
```

The link operation does not start DHCP. If a check fails, use the service
journal and verify the host state before attempting recovery again.

## Roll back to the SNR

1. If Kvazar DHCPv4 is active, run `sudo "$kg" dhcpv4 disable` and verify
   `enabled:false,active:false`. Restore and enable the SNR's DHCPv4 server.
   If SNR DHCP has been serving throughout, leave it active and restore its
   original Option 3 value, the SNR address.
2. Renew or reconnect affected devices and restore any manually configured
   gateways. Verify the SNR is their IPv4 default and ordinary access has
   returned. Restore explicitly changed DNS or IPv6 settings as appropriate.
3. Stop `kvazar-gateway-lan-forwarding.service`, run `sudo "$kg" gateway direct`,
   and verify the owned table and policy rule are gone. Use `gateway test`
   to return to loopback TEST. The forwarding service does nothing when
   booted outside LAN GATEWAY. The native launcher refuses to remove the
   guard while forwarding or configured Kvazar DHCP is still present.

If the ODROID is unreachable, use independent access to restore the router's
DHCP configuration and renew the clients. The native cleanup can wait
until the ODROID is reachable. When DHCP was served by Kvazar, ensure it
stays out of service before restoring the SNR DHCP server and clear the
saved Kvazar DHCP intent before returning it to the shared LAN.
