# LAN GATEWAY and DHCPv4 management

Paths below are relative to `/api/v1`. Existing session, Origin/CSRF,
UUIDv7 idempotency key and revision rules apply. Mutations return `202`
with `operation_id` and `Location`. Poll the receipt until terminal and
refresh Status, Network, Devices or DHCP as appropriate. Prepare and apply
plans in the same authenticated session and revision. A plan expires after
five minutes and is single-use.

| HTTP and Unix operation | Request and result |
| --- | --- |
| `GET /network` · `network.get` | `{}` → existing `NetworkSummary` plus optional `lan_gateway` with `interface`, `subnet`, `gateway_ipv4`, `upstream_ipv4`, `dhcpv4_configured` and `forwarding: Observed<'ENABLED' \| 'DISABLED' \| 'UNVERIFIED'>`. Read `/status` for guard and runtime. |
| `POST /network/mode-plans` · `mode.prepare` | `WithRevision<{target:'GATEWAY',lan_gateway:{interface,upstream_ipv4}}>` → `ModePlan`. Requires stopped runtime, verified LAN topology and an eligible transparent Xray candidate. The legacy `enrollment` variant remains supported. |
| `POST /network/mode` · `mode.set` | `{expected_revision,plan_id,confirm:'GATEWAY'}` → guarded `ModeReceipt`. Installs the guard before enabling scoped forwarding. Start is separate. |
| `GET /devices` · `devices.list` | Paged device intent and observed effective policy, with LAN IPv4 neighbors identified by interface/MAC. LAN records may also include `hostname` and `effective_policy_reason_code`. |
| `PUT /devices/{id}/policy` · `devices.set_policy` | `WithRevision<{policy:'ROUTING_RULES' \| 'DIRECT',ipv4?:string}>` → `{device_id,requested_policy}`. DIRECT accepts a selected observed IPv4 and infers it when the MAC has one observed address. |

LAN device rows include `observed_ipv4` with the addresses seen for the
MAC, `dhcp_ipv4` with addresses leased to that MAC, and `direct_ipv4`
with the saved exception or null. The existing
`ipv4` remains the unique observed address when one is available. The
controller rechecks the selected pair before installing or replacing the
single DIRECT exception for that MAC. Other addresses use routing rules.
| `POST /network/mode-plans` · `mode.prepare` | `WithRevision<{target:'DIRECT',upstream_restored:true}>` for LAN teardown. Stop Kvazar DHCP first if it was in use, restore ordinary DHCP/routes, and verify affected clients. Apply with `confirm:'DIRECT'`; the agent stops Xray, disables forwarding and removes its owned state. Then prepare/apply TEST if desired. |
| `GET /network/dhcpv4` · `dhcpv4.get` | `{}` → `DhcpStatus` below. This read does not extend the idle session. |
| `POST /network/settings/plans` · `network.prepare` | `{expected_revision,change:DhcpChange}` → `{plan_id,change,expected_revision,expires_at}`. ENABLE returns the exact saved settings bound to the plan after probing for a competing DHCP server. |
| `POST /network/settings/apply` · `network.apply` | `{expected_revision,plan_id,confirm:true}` → terminal `DhcpStatus`. Checks the saved settings and native constraints again. ENABLE repeats conflict detection before starting. |

```ts
type DhcpSettings = {interface: string; start: string; end: string;
  dns: string[]; lease_seconds: number; reservations: Record<string, string>}
type DhcpChange = {kind: 'DHCPV4'} & (
  {action: 'CONFIGURE'; settings: DhcpSettings} |
  {action: 'ENABLE'; router_dhcp_disabled: true} |
  {action: 'DISABLE'})
type DhcpStatus = {revision: string; enabled: boolean; active: boolean;
  package_available: boolean; configuration: DhcpSettings | null;
  leases: Observed<{mac: string; ipv4: string; expires_at_unix: number; hostname?: string}[]>;
  leases_truncated: boolean}
```

`CONFIGURE` edits saved settings while stopped. `ENABLE` starts with exactly
those settings and requires the operator's confirmation after disabling the
other DHCPv4 server. `DISABLE` preserves the draft and lease file. `enabled`
reports native intent, `active` reports systemd state, and up to 256 currently
valid leases are observed. Each item can include the client-supplied
`hostname` from the saved dnsmasq leases. Empty and `*` values are omitted,
and DHCP client IDs stay private.
Interrupted enable or disable is reconciled toward stopped service and
reported as `OUTCOME_UNKNOWN` or `RECOVERY_REQUIRED`.

The enrolled Kvazar address can appear in the client `dns` list while it
remains excluded from lease pools and reservations. Configuration checks
can save it while Xray is stopped. Planning and applying `ENABLE` require
verified LAN DNS on the enrolled address if the list contains that address.
If the listener is unavailable, the operation returns
`CAPABILITY_UNAVAILABLE` with `DHCPV4_LAN_DNS_UNAVAILABLE`. The start path
checks again before serving leases. For an already enabled service,
the native controller waits for DNS and requests the enabled unit under
its retry budget. The registered service repeats its conflict checks.
A competing server blocks automatic attempts until operator correction. The saved resolver list stays intact, and dnsmasq
continues to serve DHCP only.

### Host independence before external DHCP cutover

`network.get` and `GET /api/v1/network` add an observed `host_path`
with `interface`, `address`, `prefix`, `gateway`, `dns`, `dynamic`, `source`
(`DHCP`, `STATIC` or `UNKNOWN`), `cutover_allowed` and `reasons`.
The envelope supplies observation time. Host resolvers are separate from
the DNS offered to clients. Unknown evidence blocks guidance. Check for
`HOST_USES_DHCP`, `SELF_GATEWAY`, `SELF_DNS`, `HOST_DNS_UNVERIFIED`,
`HOST_CONFIG_UNVERIFIED`, `HOST_PREPARATION_PENDING` and `UPSTREAM_UNVERIFIED`.
A reservation with a permanent lifetime is still dynamic when networkd,
Netplan or the route reports DHCP. Require matching persistent and live
host settings, verified forwarding and interception and inactive managed
DHCP before showing Option 3. Option 6 also requires the LAN resolver.

### Guided Armbian host preparation

`GET /api/v1/network/dhcpv4` (`dhcpv4.get`) also returns
`host_preparation` with `available`, `state`, `current?`, `proposed?`,
`values`, `expires_at` and `error`. The current snapshot is read-only and
contains `interface`, `address`, `prefix`, `gateway`, `dns` and `dynamic`.
The proposal includes IPv4 host DNS and suggested `pool_start` and
`pool_end`. `values` contains the last accepted proposal or `null`.
`expires_at` is a Unix timestamp in seconds or `null`.

Use the existing session-bound `POST /api/v1/network/settings/plans`
(`network.prepare`) and `POST /api/v1/network/settings/apply`
(`network.apply`) with the regular revision, idempotency key and explicit
confirmation fields.

```ts
type HostValues = {interface: string; address: string; prefix: number;
  gateway: string; dns: string[]; pool_start: string; pool_end: string}
type HostChange = {kind: 'DHCPV4_HOST'} & (
  {action: 'PREPARE'; values: HostValues} |
  {action: 'PREPARE'; provider: 'EXTERNAL'; values: Omit<HostValues, 'pool_start' | 'pool_end'>} |
  {action: 'COMMIT'} |
  {action: 'RESTORE'; router_dhcp_restored: true})
```

External preparation preserves the management address and prefix, checks
the upstream and independent host DNS, and skips installation and activation
of dnsmasq. Restore the original router and DNS options and verify a client
lease before acknowledging restore. Reject self-references on DHCP readback.

Preparing a plan checks the live interface and merged Netplan configuration
without installing packages, writing files or changing services. Applying
`PREPARE` durably queues work in the agent. Its receipt acknowledges admission.
Read `host_preparation.state` for the outcome. A verified apply advances from
`QUEUED` through `APPLYING` to `AWAITING_CONFIRMATION`. Only a separate
authenticated, CSRF-checked apply of a `COMMIT` plan confirms management
reachability and persists the static configuration. The agent rechecks
the merged configuration, IPv4 address, default route and link resolvers
before accepting that confirmation and enforces the monotonic deadline.
`COMMITTED` is durable across reboot. On timeout, interrupted apply or
reboot before commit, the native watchdog restores Netplan in `ROLLING_BACK`.
Early boot generates the original configuration before systemd-networkd
starts. Once Netplan succeeds, `VERIFYING_RECOVERY` means configuration is
restored and live checks are pending. The watchdog retries readback without
reapplying Netplan. Only a live DHCPv4 lease, usable IPv4 default route and
link DNS on the selected interface allow `ROLLED_BACK`. A pre-apply failure
reports `FAILED`. The typed apply receipt
includes `host_preparation_state`. Repeat the same HTTP operation with its
original idempotency key or refresh the existing receipt and observed
state. An expired or changed plan requires a fresh revision and review.

`RESTORE` requires Kvazar DHCPv4 stopped and explicit confirmation that the
operator restored router DHCP. The independent watcher retries failed
rollback and will preserve a conflicting overlay. `HOST_PREPARATION_FAILED`
is the sanitized plan/apply failure reason. Observed state can additionally
report `HOST_STATIC_VALIDATION_FAILED`, `HOST_NETWORK_UNVERIFIED`, or
`HOST_ROLLBACK_FAILED`. `HOST_RECOVERY_UNVERIFIED` means Netplan succeeded
and live checks could not yet confirm recovery. Starting Kvazar DHCPv4
during an unconfirmed change, pending recovery or on a DHCP-addressed
supported host returns `NETWORK_CONFLICT` with
`HOST_PREPARATION_PENDING`. A restore without the required acknowledgement
returns `CONFIRMATION_REQUIRED` with `RESTORE_ROUTER_DHCP_FIRST`. The
existing DHCP server conflict checks and manual router confirmation still
apply.

## Capabilities and errors

- `network.lan_gateway` controls availability of the LAN mode plan.
- `devices.set_policy`, `devices.policy.routing_rules`, and
  `devices.policy.direct` control editable LAN device policies.
- `devices.policy.vpn_only` is unavailable with `NATIVE_GAP`. A `VPN_ONLY`
  write returns `CAPABILITY_UNAVAILABLE`.
- `dhcpv4.get` controls DHCP readback. `network.dhcpv4` controls serving
  inside LAN GATEWAY. `network.prepare` and `network.apply` also support
  Armbian host preparation on registered native installations. Check
  `host_preparation.available` and `package_available` for the related controls.

`ROUTING_RULES` is the default and clears any device-level DIRECT override.
The transparent Xray inbound follows mandatory checks, enabled local rules,
provider rules in order, and the active profile fallback. A DIRECT decision
within those rules still depends on Xray and is guarded when Xray stops.
Explicit device `DIRECT` uses verified forwarding independently of Xray.
Clients of the earlier pilot API should send `ROUTING_RULES` to restore the
default. Existing stored `DIRECT` overrides require no migration.

`network.get` may include `lan_gateway.dns_listener` as
`Observed<{address:string,port:53}>`. `AVAILABLE` requires both sockets on the
LAN IPv4 address, the committed Xray generation and verified interception.
`UNSUPPORTED` covers an older enrollment or an incompatible running profile.
`UNOBSERVED` covers a stopped or unverified listener. Offer DHCP Option 6
guidance only on fresh availability, followed by the device verification in
the [LAN trial](lan-gateway-trial.md#verify-the-profile-dns-listener-before-advertising-option-6).

A saved `DIRECT` override can outlive its verified MAC/IPv4 pair. In that
case `devices.list` reports `DEVICE_BINDING_UNVERIFIED` while the requested
policy remains `DIRECT`. Observe the current binding and reapply the override
if its IPv4 address changed. `DIRECT_PATH_UNVERIFIED` means the binding still
matches and the owned rules or forwarding could not be verified. The panel
refreshes the device after the operation and shows the separate effective
policy from the readback.

The optional device `hostname` comes from a unique named, unexpired lease
on the enrolled LAN, matched by normalized MAC. Names do not follow a
reassigned IPv4 address. The existing `name`, device ID, and policies keep
their established semantics. The panel displays the hostname as plain text
when present and uses the existing device title otherwise.

| Code | `details.reason_code` and response |
| --- | --- |
| `CAPABILITY_UNAVAILABLE` | `HOST_SETUP_REQUIRED`, `MODE_RESTRICTED`, `NATIVE_GAP`, or `DHCPV4_PACKAGE_REQUIRED`. Publish the reason and keep the affected action unavailable. |
| `CONFIRMATION_REQUIRED` | `CONFIRM_ROUTER_DHCP_DISABLED` or `RESTORE_UPSTREAM_FIRST` where applicable. Explain the router/client step and prepare a fresh plan. |
| `NETWORK_CONFLICT` | `DHCPV4_SERVER_CONFLICT` or `DHCPV4_MUST_BE_DISABLED` where applicable. Stop the conflicting service or restore the expected native state, then prepare again. |
| `VALIDATION_FAILED` | `DHCPV4_CONFIGURATION_REQUIRED` or `DHCPV4_INVALID_CONFIGURATION`. Review the draft, LAN, pool and reservations. |
| `APPLY_FAILED` | `DHCPV4_CHECK_HOST` indicates a failed native prerequisite. `DHCPV4_UNIT_START_FAILED`, `DHCPV4_LISTENER_NOT_BOUND` and `DHCPV4_LISTENER_UNVERIFIED` identify activation failures. `DHCPV4_UNIT_CONFLICT`, `DHCPV4_SHUTDOWN_UNVERIFIED` and `DHCPV4_UNIT_RESTORE_FAILED` identify cleanup failures. |
| `REVISION_CONFLICT`, `PLAN_EXPIRED`, `RUNTIME_NOT_STOPPED`, `GUARD_UNVERIFIED`, `RECOVERY_REQUIRED` | Use the existing Management API semantics and refresh current observations. |

The operator changes Option 3 or router DHCP and verifies client routes
using the [trial and rollback procedure](lan-gateway-trial.md).

DHCPv4 activation verifies the IPv4 UDP/67 socket against the active
systemd unit's cgroup. The supported Debian and Armbian host must expose
cgroup v2 socket ownership through `ss --cgroup`. The unprivileged web
backend receives only the stable reason codes. If cleanup itself fails,
the original `details.reason_code` is preserved and
`details.rollback_reason_code` identifies the cleanup failure. Follow
the [native recovery procedure](lan-gateway-trial.md#recover-a-stopped-dhcpv4-service-with-a-missing-unit)
if the panel reports missing registration.
