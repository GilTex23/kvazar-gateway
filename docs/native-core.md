# Native Gateway Core

Stage 3 implements local TEST management. Xray listens on IPv4 loopback
TCP ports 10808 (SOCKS) and 10809 (HTTP). The installed CLI has no web API,
Docker requirements or forwarding setup.

## Install and register

In the reviewed root-owned deployment checkout, use `sudo ./install.sh` for
a fresh host or `sudo ./update.sh` to upgrade a staged Stage 2 deployment.
Register and start the native units explicitly after reviewing the deployment.
See [installation and source verification](installation.md).

## ODROID-C2 TEST acceptance

Use the protected checkout on the authorized ODROID with the accepted Stage 2
runtime. Fetch the reviewed revision using the deployment procedure, then
compare it with the approved full commit ID. Verify ARM64 userspace and a
running systemd before the native update.

```bash
(
  set -e
  cd /opt/kvazar-gateway
  approved='<full approved Stage 3 commit ID>'
  test "$(sudo git rev-parse HEAD)" = "$approved"
  test -z "$(sudo git status --porcelain)"
  test "$(uname -m)" = aarch64
  test "$(dpkg --print-architecture)" = arm64
  test "$(cat /proc/1/comm)" = systemd
  sudo ./install.sh --dry-run
  sudo ./update.sh
  sudo ./scripts/doctor.sh
)
```

For fresh installation, apply `sudo ./install.sh` after a successful dry run.
With no test subscription configured, verify the staged units, start the
loopback listeners in DISABLED mode and exercise the refresh service. End the
rehearsal by stopping TEST and unregistering the units.

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
units=/opt/kvazar-gateway-runtime/app/selection/current/units
before_network=$(cat /proc/sys/net/ipv4/ip_forward /proc/net/route)
before_hwid=$(sudo sha256sum /etc/kvazar-gateway/hwid)
sudo env SYSTEMD_UNIT_PATH="$units:" systemd-analyze verify "$units"/kvazar-gateway-*
sudo "$kg" connection set --mode DISABLED
sudo "$kg" validate
sudo "$kg" register
sudo "$kg" start
sudo "$kg" --json status
systemctl is-active --quiet kvazar-gateway-xray.service
ss -H -ltn 'sport = :10808 or sport = :10809' | awk '
  $4 != "127.0.0.1:10808" && $4 != "127.0.0.1:10809" { exit 1 }
  END { if (NR != 2) exit 1 }
'
sudo systemctl start kvazar-gateway-refresh.service
sudo "$kg" stop
sudo "$kg" unregister
test "$(cat /proc/sys/net/ipv4/ip_forward /proc/net/route)" = "$before_network"
test "$(sudo sha256sum /etc/kvazar-gateway/hwid)" = "$before_hwid"
```

`register` links the managed unit templates, starts the non-root agent state
check and enables the refresh timer. It leaves Xray idle until the operator
requests a running TEST configuration. The initial connection policy is
`DISABLED` and the default outbound blocks. `unregister` stops the TEST
runtime and removes its owned unit links. Use it before changing the
application generation or uninstalling a registered deployment. Subscription
and routing state remains in place. Xray and GeoAssets have a separate live
update path.

If the native application needs to be restored after an upgrade, stop and
unregister the Stage 3 units, then run `sudo ./update.sh --rollback` in the
protected checkout. This restores the previous installed application
generation. The checkout and separately managed artifact bundle retain
their selections. Run doctor from the Stage 3 checkout after rollback so it
can verify both generations in the application store.

## Provider-independent destinations

Compatible endpoints are discovered from each subscription. The selected
connection policy and local server settings determine which endpoints can be
used. Each endpoint must resolve exclusively to public unicast IP addresses
outside the host's connected networks. The controller passes a checked
literal address to Xray, preserves TLS, REALITY and XHTTP identity, and
refreshes the binding during reconciliation. Mixed unsafe DNS answers and
unsupported alternate dials fail validation. Subscription HTTPS has its own
verified TLS and DNS path.

Routed DNS keeps its configured resolver names and tags, with checked host
bindings for named resolvers. Subscription-supplied local-mode resolvers
require a public IP address. `localhost` uses the host's configured resolver.

The optional root-owned `/etc/kvazar-gateway/endpoint-policy.toml` configures
Gateway Auto probes with `probe_url` and `probe_interval`. The default works
without the file. If you have an earlier Stage 3 development copy of this
file, keep only the probe settings. Use mode `0640` with group `kvazar-agent`.

## Manage subscriptions, selection and routing

Subscription URL and optional bearer token arrive via the private prompt or
an explicitly protected stdin stream. Avoid putting them into interactive
shell commands or exported environment variables. Import detects a full Xray
JSON object or an array of profiles from a JSON response. Provider-specific
HTTP behavior is a separate setting. Use the same CLI for any compatible feed.

```bash
sudo "$kg" subscription add --url-prompt
sudo "$kg" subscription list
sudo "$kg" subscription refresh <subscription-id>
sudo "$kg" profiles
sudo "$kg" server list
sudo "$kg" server edit <endpoint-id> --name 'Backup' --no-auto
sudo "$kg" connection set --mode PROVIDER_PROFILE --sources <subscription-id> --profile <profile-id>
sudo "$kg" connection set --mode MANUAL --sources <subscription-id> --profile <profile-id> --endpoint <endpoint-id>
sudo "$kg" connection set --mode GATEWAY_AUTO --sources <subscription-id> --profile <profile-id> --pool ALL
sudo "$kg" connection set --pool WHITELIST --whitelist <endpoint-id>
sudo "$kg" connection set --pool BLACKLIST --blacklist <endpoint-id>
sudo "$kg" connection pool
sudo "$kg" routing add --name 'Example' --kind exact-domain --value example.org --target BLOCK
sudo "$kg" routing list
sudo "$kg" routing move <rule-id> 1
sudo "$kg" validate
sudo "$kg" --json status
```

List commands show short IDs and display names. Use a unique display name or
an unambiguous ID prefix of at least four characters for a subscription,
profile, endpoint, or rule. Quote names containing spaces. Use `--json`
before the command to obtain full IDs and machine-readable data. Profile
names use `remarks` or supported display metadata. Server names use outbound
remarks or the name of a single-endpoint profile when available. They fall
back to an informative tag or endpoint address and port.

A local `--name` takes precedence over the feed's `profile-title`. The client
supports plain text and `base64:` UTF-8 titles, including Unicode and emoji.
If the feed supplies no usable title, the generated name contains only the
local subscription ID. Use `subscription edit <id> --use-provider-name` to
clear a local override. Existing stored subscription names remain local names.

`subscription edit` changes the HTTP mode, credentials or refresh settings.
A changed subscription URL, provider or access credential discards its previous
authorization. A changed HTTPS origin clears a saved bearer unless an explicit
replacement is supplied. A transient failure leaves the cached document
available within its local lease. An authenticated, successful empty JSON
array removes the prior catalog. The timer schedules subscriptions
independently and preserves known local identities across unambiguous changes.
Verified Remnawave HWID denial headers invalidate admission. Treat an HTTP
error without a supported denial signal as ambiguous.

When a scheduled refresh changes the effective configuration of a running
proxy, the controller closes admission, commits the refreshed subscription,
and validates and starts Xray with the approved configuration. An unchanged
configuration keeps the running process. If the refreshed selection is
unavailable, ambiguous, or unsafe, the controller stops the proxy and keeps
GATEWAY guarded. Refresh continues while the proxy is stopped.

New subscriptions default to `auto`. The client sends a stable device ID
derived separately for each HTTPS origin and uses verified device denial and
Unix-second `subscription-userinfo` expiry signals. `--provider remnawave`
keeps the original installation HWID behavior. `--provider generic` omits
device headers. Existing HTTP modes, credentials, expiry options, and accepted
snapshots retain their stored values. Keep the existing record for a
subscription already bound to the installation HWID.

Use the local interval by default. A deployment that uses a specific client
identity can select it with `--user-agent`. `--provider-interval-hours`
enables the bounded hours convention for `profile-update-interval`.
`--userinfo-expiry` and `--no-userinfo-expiry` control the expiration field.
Zero means no reported expiry. Missing or malformed expiry data retains the
last valid deadline when expiry processing is enabled. Cache duration is
configurable up to 72 hours.
[Remnawave HWID headers](https://docs.rw/features/hwid-device-limit/) ·
[Remnawave expiry implementation](https://github.com/remnawave/backend/blob/main/src/modules/subscription/utils/get-user-info.headers.ts)

### Schedule preventive Xray restarts

On **Overview**, open **Xray automatic restart** next to **Restart proxy**.
Enable **Daily schedule**, select a timezone and add one or more local times.
For example, set `00:00` and `15:00` for two restarts per day. Clear the
checkbox to disable preventive restarts. The panel shows the estimated next
restart while Xray is running and VPN traffic is active. The native timer
reads the saved setting independently of the web panel.

The timer can use a slot up to five minutes late. It skips a slot when Xray
has already started since that time. A previously saved uptime interval
remains active until a new panel setting takes effect.

For host provisioning before the first panel save, use
`sudoedit /etc/kvazar-gateway/proxy-maintenance.toml` and set an interval in
seconds. Use a root-owned regular file with mode `0600`. This example restarts
the running proxy after 24 hours of uptime. The native journal setting takes
precedence after the first save in the panel.

```toml
restart_interval_seconds = 86400
```

The host file supports intervals from 300 seconds to 30 days. Each verified
Xray start resets the uptime interval, including a restart that applied a
subscription update. Preventive restarts are off by default. The timer skips
them while the proxy is stopped or VPN traffic is paused. Connections can
briefly drop during a restart.

Use `sudo journalctl -u kvazar-gateway-refresh.service` to see the result.
The timer logs `Runtime: restarted` on a successful preventive restart.

In DISABLED mode, existing explicit DIRECT and BLOCK decisions can be applied
from a selected usable profile. Proxy routes and PROXY overrides block. With no
selected source the default is block. A DEFAULT override makes no decision and
lets the next matching rule or original policy apply. Local rules are evaluated
in order after TEST protections and before original upstream rules.

### Repair an ambiguous endpoint after refresh

Refresh keeps a unique provider endpoint ID when available. For feeds without
one, an IP-only change can retain the endpoint when its admitted identity and
other connection fields match uniquely. Shared TLS credentials alone cannot
choose between competing replacements. The Servers view and `server list`
show `AMBIGUOUS` for affected current endpoints.

After updating the native app, use the full IDs from the JSON server list.
Check the candidate against the provider and confirm it only when the mapping
is known. The old endpoint must be absent and belong to the same subscription.

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" --json server list | jq '.[] | {id, source, present, ambiguous, transport}'
sudo "$kg" server confirm-replacement "$candidate_id" --replaces "$old_id"
sudo "$kg" validate
```

Omit `--replaces` to admit the candidate as a new endpoint with its own ID.
If the previously selected profile ID is unavailable, reselect the current
profile in Connection. Start after validation if the runtime is stopped.
Confirmation changes identity mapping. Entitlement and outbound admission
still apply during validation and Start.

Synthetic refresh tests cover Auto, Netherlands and Netherlands Backup
profiles, shared identical outbounds, distinct TLS ports and optional
provider IDs. The live outbound differences remain unverified.

## Artifact changes and recovery

```bash
sudo "$kg" artifacts show
sudo "$kg" artifacts check-xray
sudo "$kg" artifacts update-xray --version 26.11.9
sudo "$kg" artifacts update-geo geoip
sudo "$kg" artifacts rollback
sudo "$kg" diagnostics
```

Use the reviewed protected checkout for release updates. The existing
Stage 2 commands provide the same operations. A live switch validates the
current approved configuration against the candidate bundle before switching.
The controller checks systemd and the TEST listeners after switching.
Failed or interrupted switches can restore the recorded previous artifact
selection. A previous configuration is eligible for recovery only if current
subscription and local policy still approve it. If proof is unavailable the
TEST listeners stop. Xray versions below 26.11.9 remain available for offline
selection through the installer. Stage 3 validation requires the verified
minimum version for TEST protections.

## Compatibility and next-stage evidence

TEST supports compatible VLESS raw/TCP and XHTTP outbounds, with vetted
TLS and REALITY settings, along with direct, block and compatible DNS
outbounds. VLESS supports one server in `vnext` or the flat settings layout.
Both `xhttpSettings` and Xray's `splithttpSettings` spelling are checked.
TEST admits the TCP `fragment` variant of `finalmask`. Other masks, separate
download destinations, file-backed TLS options, and uncontrolled socket or
destination overrides require separate compatibility and safety review.
See the pinned [Xray transport schema](https://github.com/XTLS/Xray-core/blob/v26.11.9/infra/conf/transport_internet.go)
and [FinalMask schema](https://github.com/XTLS/Xray-core/blob/v26.11.9/infra/conf/transport_finalmask.go).

Gateway Auto uses one compatible profile and Xray leastPing.
It excludes locally disabled, ineligible and unsupported candidates and
uses a blackhole fallback. Provider mode validates its original selectors
and chain references. Ambiguous VPN routing lanes, multiple VLESS connection
targets in a single outbound, custom listeners, unknown transport overrides,
unsafe DNS and external file references fail activation. Cross-provider
pools, separate routing policy composition, other formats and strategies,
and per-node CLI latency and availability reporting are deferred. Xray
observatory handles balancing internally. The CLI reports endpoint health
as unknown where it has no trustworthy measurement.

For Stage 4, obtain authorization to use the physical host and a test
subscription. Bring sanitized representative profiles and their GeoAsset
categories. Confirm the subscription format and the deployed provider's
authorization, revocation and refresh signals. Record the expected DNS,
routing, transports and fallback behavior. Verify observed VPN dial targets,
DNS changes and SOCKS/HTTP behavior from a client on the gateway's loopback.

## Identify a rejected stream field

On the accepted Stage 3 deployment, run this check after selecting the profile
that returned `Unsupported transport field`. It reads the saved profile and
prints only the outbound index and rejected schema field. An unrecognized
property name appears as `<unknown-field>`. The command does not download,
modify, or print the subscription and does not start Xray.

```bash
sudo -u kvazar-agent /opt/kvazar-gateway-runtime/app/selection/current/venv/bin/python -I -B - <<'PY'
from kvazar_agent.model import load_state
from kvazar_agent.operations import STATE
from kvazar_agent.registry import catalog

state = load_state(STATE)
selected = state['connection']['profile']
accepted = set('network security tlsSettings realitySettings xhttpSettings rawSettings tcpSettings sockopt'.split())
known = set('address port method finalmask splithttpSettings kcpSettings grpcSettings wsSettings httpupgradeSettings hysteriaSettings masqueSettings xdriveSettings'.split())
found = False
for profile in catalog(state, 0, include_expired=True):
    if profile.id != selected:
        continue
    for i, outbound in enumerate(profile.config['outbounds']):
        stream = outbound.get('streamSettings')
        if outbound.get('protocol') != 'vless' or not isinstance(stream, dict):
            continue
        for key in sorted(stream.keys() - accepted):
            name = key if key in known else '<unknown-field>'
            print(f'outbounds[{i}].streamSettings.{name}')
            found = True
if not found:
    print('No rejected streamSettings keys in the selected cached profile.')
PY
```

The updated `validate` command reports the available profile and endpoint
context, rejected field path, and whether the previous TEST runtime is still
active. Share the structured diagnostic with `--json validate` if needed.
Keep the original response and credentials on the test host.

## Continue the Stage 4 ODROID trial

If the TEST units are registered, stop and unregister them from the current
installed CLI before updating. Fetch and verify the approved Stage 4 revision
using the [root-owned checkout procedure](installation.md#update-from-the-protected-git-checkout).
Then apply `sudo ./update.sh` and `sudo ./scripts/doctor.sh` in the protected
checkout. Keep the existing subscription record and HWID.

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" subscription list
subscription='<existing subscription name or short ID>'
sudo "$kg" subscription refresh "$subscription"
sudo "$kg" profiles
sudo "$kg" server list
profile='<profile name or short ID>'
sudo "$kg" connection set --mode PROVIDER_PROFILE --sources "$subscription" --profile "$profile"
sudo "$kg" validate
```

When validation succeeds and the live subscription trial is authorized, start
loopback TEST and check its listeners. Stop TEST after the trial.

```bash
sudo "$kg" register && sudo "$kg" start
sudo "$kg" status
ss -H -ltn 'sport = :10808 or sport = :10809'
sudo "$kg" stop
```
