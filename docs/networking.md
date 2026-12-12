# Networking design

## Example single-interface lab topology

| Role | Address or interface |
| --- | --- |
| Primary SNR router, DHCP, Wi-Fi, NAT | `192.168.50.1` |
| ODROID-C2 gateway, `gateway.home.arpa` | `192.168.50.2`, `end0` |
| Shared LAN | `192.168.50.0/24` |
| First participating client | One manually configured test client |

The ODROID receives participating client traffic and reaches the SNR through the
same Ethernet interface. Keep the workstation, shared DHCP service, Wi-Fi, and
SNR default settings in their existing roles. During the first transparent
trial, change the IPv4 gateway on only the authorized test client. Linux hosts
with different interface names, addresses, or uplinks use explicit local
configuration.

## Modes and service loss

| Mode | Packet handling | Entry |
| --- | --- | --- |
| TEST | Loopback SOCKS5 and HTTP listeners after a profile is approved. No transparent hooks and no forwarding changes are required. | Clean-install default. |
| GATEWAY | Intercept eligible TCP and UDP from configured clients. Keep local and control-plane traffic reachable. | Explicit admin action after policy, health, and network preflight. |
| DIRECT | Stop proxy listeners and remove Kvazar interception and degraded guards. Use normal host routing. | Explicit admin action or clean removal. |

For TEST, use a client process on the host. An SSH local forward is suitable for
authorized remote TCP proxy testing. Use a host-local client for SOCKS UDP
tests. For DIRECT, the proposed lab recovery is to restore the test client's
default gateway to the SNR. Continued routing via the ODROID in DIRECT needs a
separate forwarding policy and a decision about same-interface return paths.

On Xray failure, confirmed revocation, expired local lease, or invalidated
policy, keep GATEWAY intent and block the affected forwarding
class instead of sending it directly. Keep management, local services, and the
agent's HTTPS refresh path reachable. In TEST, stop the proxy listeners. Reconcile
on reboot so a previously enabled gateway cannot forward the protected class
while its proxy and guard are unready. Verify the boot, crash, and restart gaps
before enabling the mode. An explicit DIRECT action releases the guard.

## Interception and rollback

- Classify traffic at ingress by the configured interface, client source set,
  and destination. Exclude host-local services, local subnets, broadcast and
  multicast, and designated management traffic. Check that management access
  remains available through an independent path.
- Use a Kvazar-owned nftables table with an ingress processing chain, TPROXY for
  TCP and UDP, a dedicated packet mark and mask, and an owned policy route and
  rule that deliver marked traffic to a transparent local listener. Detect table,
  hook priority, mark, rule priority, route, and port conflicts before activation.
- Keep Xray upstream sockets, host DNS, subscription HTTPS, and Docker bridge
  traffic out of the capture class. Preserve original destination visibility for
  Xray. Add socket options only where required by the tested packet path.
- Install the guard and policy route before admitting packets to interception.
  Use nftables transactions for owned rule changes and an explicit reconciler
  for cross-operation failure. During recovery, keep the guard until the proxy
  path is ready or the administrator requests DIRECT.
- Snapshot owned settings and prior sysctl values before changing them. Set
  redirect behavior after any forwarding change and verify the resulting
  sysctls. Restore only values still owned by Kvazar and remove only its routes,
  rules, and tables. Treat external modifications as a conflict. Reversing
  `ip_forward` can reset other IPv4 sysctls, so test the full sequence and avoid
  flipping it where another service owns forwarding.
- The single-interface design can trigger ICMP redirects, see asymmetric
  return paths, and interact with reverse-path checks and SNR firewall or NAT.
  Evaluate `send_redirects` at both global and ingress-interface scope. Verify
  with packet traces on isolated lab systems and retain a manual recovery path.
- Observe Docker's effective firewall backend, chain ordering and FORWARD
  policy before/after Compose startup. A rule in a separate nftables chain
  cannot override a drop in another base chain. Reject an incompatible host
  setup until the administrator can review a scoped resolution.

Kernel and Docker references include [Linux transparent proxy support](https://docs.kernel.org/networking/tproxy.html),
[Linux 6.18 IP sysctls](https://docs.kernel.org/6.18/networking/ip-sysctl.html),
[Docker packet filtering](https://docs.docker.com/engine/network/packet-filtering-firewalls/).

## DNS and IPv6

Proposed DNS behavior preserves upstream Xray DNS policy for captured flows.
Traffic to an on-link SNR or LAN resolver normally reaches it directly at layer
2 and follows the LAN exclusion if it reaches the gateway. For controlled tests,
use a test client whose chosen off-link resolver actually traverses the ODROID.
Test UDP and TCP DNS, application DoH/DoT, original-destination fidelity, bootstrap
resolution, and DNS loops. Document client DNS behavior before promising uniform
DNS handling. Do not prescribe a network-wide DNS change.

The proposed first GATEWAY lab is IPv4-only with IPv6 disabled on the enrolled
test client or isolated at its upstream boundary with permission. The ODROID can
block only traffic it receives. SNR Router Advertisements can supply a direct
IPv6 path on the same LAN despite the client's IPv4 gateway setting. Require
bypass tests before activation and record IPv6 coverage explicitly. Decide later
whether to deploy dual-stack TPROXY with controlled IPv6 routing and DNS or keep a
client-side restriction policy. See [the roadmap](roadmap.md).

## Stage 5 single-client slice

This slice enrolls one fixed IPv4 address and MAC on an unbridged Ethernet
interface. The IPv4 address must belong to one attached LAN subnet. `TEST`
remains the clean-install mode. `gateway enable` validates the nominated
client, the current VPN profile, the transparent listener port, nftables
hooks, and the IPv4 rule and route inventory. It records the enrollment and
installs the guard. `start` admits traffic after Xray passes readiness.
Only traffic arriving on the enrolled interface with both enrolled identifiers
is eligible for interception. Traffic using just one of the identifiers stays
guarded outside the local exceptions.

The nftables table is `inet kvazar_stage5`. The reserved IPv4 rule has
priority `10545`, mark/mask `0x40000000`, table `245`, and protocol `242`.
Table `245` contains one local route through `lo`. Xray adds TCP and UDP
TPROXY on `127.0.0.1:12345` to the existing loopback SOCKS5 and HTTP
listeners. The dedicated transparent unit adds `CAP_NET_RAW` for transparent
sockets and `CAP_NET_BIND_SERVICE` for UDP replies with a low original source
port. The TEST unit keeps its existing privilege boundary. Profiles with
rules tied to loopback inbound tags are rejected in this slice because those
rules cannot be applied equivalently to the transparent inbound.

Local host destinations, the attached LAN, and link-local, multicast, and
limited broadcast traffic are outside IPv4 interception. The gateway's own
connections, including subscription HTTPS and host DNS, originate on the host
and do not traverse the ingress capture. Off-link TCP and UDP, including port
53, enter the same profile pipeline. Use a known, approved off-link IPv4
resolver for the trial. LAN and on-link DNS remain outside that guarantee.
Disable IPv6 on the test client or isolate it upstream and verify that it has
no other IPv6 route. The guard drops IPv6 forwarding through the gateway for
the enrolled MAC. IPv6 traffic that bypasses the gateway at layer 2 is outside
its control. The slice provides no DHCP or router changes.

The controller opens the readiness set after verifying the listeners and
closes it before a requested stop. The prerouting rules drop unmatched
protected packets, including a failed TPROXY lookup. A separate forward-chain
guard drops protected traffic if the policy
route or mark fails. The boot unit restores the closed guard before networking
and the native refresh controller reconciles the route and Xray. Keep global
and ingress IPv4 forwarding off in host configuration, including at boot.
The slice needs no kernel forwarding or sysctl changes. It rejects foreign
ingress, prerouting, input and forwarding hooks, packet mark policy, legacy
iptables, flowtables and additional IPv4 policy rules for this bounded trial.

On an isolated host, with TEST registered, an eligible profile selected and
the runtime stopped, use the installed CLI as root. The addresses below belong
to the synthetic lab.

```bash
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" gateway enable --interface lan0 --client 192.0.2.3 --mac 02:00:00:00:00:03
sudo "$kg" start
sudo "$kg" status
sudo "$kg" stop
```

`stop` leaves the client guarded. Before clean removal, restore the test
client's ordinary route through the upstream router. Use `gateway direct`
to stop Xray and remove the owned policy entries and guard. `unregister` also
performs clean removal. Use `gateway test` after DIRECT to return to loopback
TEST. The host still has IPv4 forwarding disabled after DIRECT, so traffic
from a client that still points to this gateway will not be forwarded.

## Multi-client IPv4 and network coverage

The LAN-routed pilot uses the ODROID as first-hop IPv4 gateway for clients
that choose it manually or learn it from DHCP Option 3. Devices inherit
`ROUTING_RULES` and can use explicit per-device `DIRECT` via the SNR. The
same policy applies in both DHCP modes. Strict `VPN_ONLY` remains gated.
Device DIRECT in this topology depends on ODROID forwarding. See the
[two-device trial and DHCP rollback](lan-gateway-trial.md). The design
below describes the stronger network-wide boundary, including continued
DIRECT availability while the ODROID is down.

The next GATEWAY slice starts with `ENTIRE_NETWORK` and per-device exceptions
on a verified IPv4 forwarding boundary. Coverage selects which client paths
are subject to Kvazar policy. Host mode still selects TEST, GATEWAY or host
DIRECT. Keep the existing single-client enrollment as a separate entry path.

| Coverage | Membership | Release order |
| --- | --- | --- |
| `ENTIRE_NETWORK` | Every client on all segments in the explicitly declared managed LAN. Include new clients as their source bindings are verified. Surface unmanaged segments and refuse activation if an intended segment lacks a verified path. | First multi-client slice with device exceptions. |
| `WIFI_ONLY` | Verified Wi-Fi ingress or Wi-Fi segments from the router, AP, or VLAN inventory. Wired clients keep ordinary routing. | After independent classification and path checks for both client populations. |
| `WIRED_ONLY` | Verified wired ingress or wired segments. Wi-Fi clients keep ordinary routing. | Same gate as Wi-Fi-only. |

### Precedence and packet paths

1. Apply mandatory safety and control-plane boundaries. Preserve the gateway's
   own subscription refresh, management and named LAN services, plus the
   address and link control traffic required for operation. The policy scope
   is client internet egress. Same-link traffic remains subject to existing
   LAN controls. Keep the DNS exceptions below explicit.
2. Verify effective host mode, segment/path membership and source binding.
   TEST, host DIRECT and verified out-of-scope paths apply no device override.
   An ambiguous identity or path that could belong to the covered set cannot
   obtain a direct exception. Drop its covered egress wherever the boundary
   controls it and report the scope as unverified when that drop lacks proof.
3. Apply the verified device override inside the covered set. A client with a
   valid source binding and no explicit override inherits `ROUTING_RULES`.
   Discovery alone confers neither a binding nor an exception.

| Device policy | Verified normal behavior | Xray unavailable |
| --- | --- | --- |
| `ROUTING_RULES` | Run the effective shared rules through the admitted Xray generation. Rule-level DIRECT is part of that generation. | Keep covered internet egress guarded, including flows that would have matched a rule-level DIRECT. |
| `VPN_ONLY` | Preserve mandatory denies and terminal BLOCK decisions. Every remaining allowed flow uses a proven eligible VPN egress. Drop on ambiguous selection, unusable VPN, direct fallback or an unverified dial graph. | Guard; no ordinary-route fallback. |
| `DIRECT` | Use the SNR's ordinary IPv4 gateway, NAT and DNS path under existing router controls. The verified exception takes precedence over shared Xray rules. | Continue ordinary access through the SNR. |
| `BLOCKED` | Drop covered internet egress before Xray, including unsupported IP transports. Keep explicit local/control-plane allowances. | Continue blocking at the network boundary. |

For `DIRECT`, the first hop must recognize the exception and retain or
restore the ordinary SNR route. In the recommended topology the SNR stays
the first hop and simply routes verified DIRECT clients normally. A device
whose only configured gateway is the ODROID needs its route changed and
verified before DIRECT is reported. Same-interface Linux forwarding through
the ODROID is outside this slice. An explicit host DIRECT transition releases
Kvazar interception for the whole coverage set. Device DIRECT changes one
device's policy while host GATEWAY remains selected.

When the ODROID is unavailable, the independent first-hop boundary must keep
covered inherited and VPN-only traffic away from ordinary WAN access and
continue dropping BLOCKED traffic. DIRECT and verified out-of-scope clients
continue via the SNR while the route and their bindings are valid. The first
hop keeps expiry and reassignment checks active independently of Kvazar.
Simply steering clients to the ODROID loses connectivity during an outage
and cannot prevent a client from choosing the SNR as an alternate gateway
on a shared LAN. A
network-wide fail-closed claim therefore requires upstream enforcement of
that alternate path. The ODROID-hosted panel may be unreachable during this
outage. Its last snapshot becomes stale, and only independent evidence can
verify the first-hop guard while the agent is unavailable.

### SNR and segment evidence

In the current topology `end0` sees Ethernet frames for both Wi-Fi and wired
clients. A shared subnet, ARP, a MAC prefix, or an ordinary DHCP lease does
not identify the attachment medium. A routed packet can also carry the
router's next-hop MAC instead of the client's MAC.

- Obtain one authoritative mapping from SSID/AP or switch access port to a
  dedicated VLAN/L3 ingress, or from the SNR/AP/switch association table to a
  current, enforceable client binding. Record SSID/port or segment IDs, VLAN
  and subnet inventory, lease or reservation source, freshness, and device
  moves, roaming and randomized-MAC behavior. A trusted DHCP relay circuit
  ID is usable only with a verified mapping and trusted relay ingress.
  [RFC 3046](https://www.rfc-editor.org/rfc/rfc3046.html)
- Verify the actual SNR model, firmware and supported readback for ingress
  classification, client steering, source binding, IPv4 WAN deny rules and
  fail-closed behavior with the ODROID unreachable. Verify guest and mesh/AP
  paths separately. Use packet captures at the client, ODROID and upstream
  boundary to corroborate router evidence and prove that Wi-Fi and wired
  clients land in the expected classes before enabling either selector.
- Preserve original destination and a source identity the agent can verify.
  On a routed transit, correlate preserved client source addresses with
  authoritative first-hop bindings and admitted ingress. Verify both
  directions, separate upstream treatment of authorized ODROID-originated
  connections and unsteered client egress, absence of capture loops or
  ICMP redirects, and effects of Docker hooks and flow offload. Treat stale,
  contradictory or unreported evidence as a capability gate.

### DHCP, DNS and IPv6

- Keep the SNR as DHCP authority. Use reservations or trusted lease snapshots
  or events with source validation at ingress. Key policy by a native device
  ID and scoped attachment binding, with the IPv4 address as a leased
  attribute. On renewal or reassignment, retire the old binding and its
  exception before accepting the new one. On expiry, duplicates or identity
  change, revoke permissive entries and guard affected covered traffic until
  reconciled. A new holder of the same IP never inherits a prior override.
  Verify stale leases, spoofed IDs or addresses, and manual gateway changes.
  The lab can simulate leases and routes with its own first hop. Shared DHCP
  writes require separate authorization and verified rollback.
  [RFC 2131](https://www.rfc-editor.org/rfc/rfc2131.html)
- DIRECT and out-of-scope clients keep the normal SNR DNS path. For covered
  clients, verify UDP and TCP DNS over the controlled IPv4 path to an approved
  resolver. An approved local resolver needs an equally controlled upstream
  path. A shared on-link resolver that can send queries directly to the WAN
  is a bypass unless enforced at the first hop, the segment or the client.
  For BLOCKED devices, allow only explicitly approved local-only resolution
  if it is required. Deny external recursion through a LAN resolver.
  Test DNS redirection and loops, encrypted DNS over the permitted path and
  loss of Xray. Treat DoH/DoT as traffic under the device's egress policy and
  avoid promising DNS classification based only on port 53. Keep host and
  subscription DNS independent. Report DNS enforcement separately.
- Phase one carries IPv4 only. Require proof that covered clients cannot
  reach the internet via IPv6 through an alternate gateway, SLAAC/RA or a
  manual route. Enforce an independently verified IPv6 egress restriction at
  the boundary or use an isolated segment or explicitly restricted clients.
  ODROID can drop IPv6 only on traffic that reaches it. If proof is missing,
  limit activation to the controlled lab and report the boundary as
  unverified. Keep ordinary IPv6 for DIRECT and out-of-scope clients where
  verified. Dual-stack interception is later work.
  [RFC 4861](https://www.rfc-editor.org/rfc/rfc4861.html)

### Native work, failure and rollback

- Extend `GatewayNetwork` with a versioned coverage configuration, lease and
  trusted segment bindings, policy IDs and a committed policy generation.
  Preserve the legacy `Enrollment` representation, validation and route
  inventory for single-client activation. Compile owned nftables classes for
  inherited, VPN-only and blocked traffic and verify their structure and
  runtime admission. Separate transparent Xray classifications as needed and
  validate every candidate egress, including fallbacks and rule precedence.
  Use the existing native lock and agent-owned read models for CLI, timer and
  Management API. Keep privilege and external firewall controls at the native
  or first-hop boundary.
- Verify first-hop policy readback and actual paths, then apply while the
  runtime is verified stopped. Stage the external deny/steering boundary
  before client routes are exposed. Install the closed Kvazar guard before
  admitting any class. Start separately after listener, route, policy and
  entitlement checks. Revalidate on boot, leases, topology changes and
  refresh. Stop closes proxy admission and preserves the guard and explicit
  DIRECT exceptions. On partial failure retain verified available protection,
  report actual evidence and recover the last approved generation only if
  current inputs still satisfy preflight. For a policy change, stage denial
  of the affected egress before changing its bindings or next hop. Verify
  the candidate and compare router and native generations before opening
  allowed paths and publishing success. For a restrictive change, invalidate
  affected established flows and offload at the enforcing boundary before
  claiming enforcement. Reuse an approved previous state only through verified
  rollback.
- Roll back coverage with explicit host DIRECT or clean removal. Close proxy
  admission, stage the ordinary SNR route with the upstream deny still in
  place, and verify route restoration under that deny. Remove only verified
  owned local state. Release the matching upstream protection only after
  explicit approval and verified restoration, then check ordinary traffic
  and the before/after inventory. Keep management reachable by an independent
  path. On failure retain the available guard and identify pending operator
  steps. Compare recorded DHCP/route/firewall revisions before restoring
  changes, and preserve foreign or newer state. For a power loss, use the
  pre-reviewed first-hop recovery path from an independent management host.

### Isolated acceptance before LAN changes

Use a disposable VM or Linux namespaces with an independent first-hop router,
Wi-Fi and wired segment fixtures, synthetic leases, a synthetic VPN peer and
at least four clients. Compare packet traces and route/firewall inventories.

| Scenario | Evidence required |
| --- | --- |
| Entire network and exceptions | New bound client inherits. With `ROUTING_RULES`, VPN, rule-level DIRECT and BLOCK outcomes agree with the shared rules. `VPN_ONLY` has no direct egress, per-device DIRECT takes the ordinary route, and BLOCKED emits no internet traffic. TEST and single-client behavior still pass. |
| Failure and restart | Xray/entitlement loss, Stop, interrupted activation, reboot and a powered-off/removed ODROID keep covered traffic from reaching WAN. DIRECT keeps ordinary access. Forced ordinary-gateway attempts and existing or offloaded flows cannot bypass the boundary. |
| Lease and segment changes | Renewal, address reuse, expiry, collisions, spoofed bindings and Wi-Fi-to-wired moves reconcile without granting inherited exceptions. Selective coverage stays gated without authoritative mapping. |
| DNS, IPv6 and control plane | Check on-link and off-link DNS over UDP/TCP, DoH/DoT, alternate IPv6 default routes and continued LAN management, refresh and DHCP. Validate positive and negative paths for both covered and DIRECT clients. |
| Conflicts and rollback | Inject foreign hooks/routes, router drift and failures between apply phases. Validate boot order with Docker, compare owned and foreign inventory, then test explicit DIRECT and restoration without reopening guarded traffic early. |

Complete the isolated run before requesting a live trial. A LAN rollout
requires verified SNR/segment capabilities, independent management and
operator authorization for any shared DHCP or live router change.
