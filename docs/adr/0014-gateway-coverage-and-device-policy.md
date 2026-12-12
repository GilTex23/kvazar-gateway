# ADR 0014 — GATEWAY coverage and device policy

**Status** Coverage, policy and rollout order requested. First-hop design
recommended, pending isolated verification and topology evidence.

## Context

Stage 5 verified one IPv4 client with an explicit gateway on an ODROID
sharing one Ethernet interface with the SNR. Stage 7 can display device
policy intent and observations. The deployed native API still represents
one fixed enrollment. The ODROID sees only traffic delivered to it, and
the shared interface alone cannot classify Wi-Fi and wired senders.

## Decision and alternatives

Keep TEST and single-client enrollment. Add `ENTIRE_NETWORK`, `WIFI_ONLY`
and `WIRED_ONLY` as separate GATEWAY coverage choices. Start with
multi-client IPv4 and `ENTIRE_NETWORK` with device exceptions. Release the
other selectors after verified segment classification. Keep the four
existing per-device policies and report their observed enforcement.

Prefer an independent first-hop boundary, with the SNR retaining ordinary
routing and DHCP where it can satisfy the verification gates. The first hop
keeps DIRECT on its ordinary route, steers protected classes through the
ODROID and denies their ordinary WAN path on proxy or ODROID loss. This
preserves ordinary DIRECT access and allows the ODROID runtime to operate
without Linux forwarding in the initial slice. It requires verified router
capabilities, explicit configuration ownership and coordinated recovery.

Client gateway changes remain useful for isolated trials and the existing
single-client flow. Applying them network-wide via DHCP alone would move
ordinary access onto the ODROID and leave alternate paths through the SNR
to be controlled separately. The LAN-routed IPv4 pilot explicitly adopts
that first-hop dependency for clients using Kvazar. The default `ROUTING_RULES`
uses [shared routing precedence](0008-local-routing-overrides.md) and stays
guarded on Xray loss, including rule-level DIRECT. An explicit device `DIRECT`
uses scoped IPv4 forwarding and source NAT through the SNR. Strict `VPN_ONLY`
and `BLOCKED` remain gated in this pilot. DHCP can remain on the router or use
Kvazar's opt-in server with the same policy. This is a gate before the stronger independent
first-hop assurance. A separately managed routed segment or VLAN
is the alternative when the SNR cannot provide the required classification
or upstream guard. That option needs a verified topology and its own
management and rollback path. Retain the single-client flow on the live LAN
until a network-wide boundary can be proved.

For a LAN MAC with several observed IPv4 addresses, the approved panel flow
shows each address and lets the operator select one for DIRECT. The native
controller verifies the selected pair against current neighbors on the
enrolled interface before replacing that MAC's exception. The existing
nftables pair match keeps all other addresses under the routing rules.
DHCP lease addresses are displayed as separate evidence.

## Review gates

The native agent owns configuration, checked admission and observations for
its data plane. The authorized network operator owns external DHCP, router
and segment changes for the first slice. The panel renders capabilities and
observations and sends typed operations. Before any live changes, complete
the [isolated acceptance matrix](../networking.md#isolated-acceptance-before-lan-changes)
and verify the actual SNR firmware, first-hop behavior, segment identity,
DNS and IPv6 boundary. Revisit the topology if the SNR cannot keep DIRECT
available and protect covered clients during ODROID loss. See the
[API handoff](../management-api.md#planned-multi-client-coverage-and-enforcement).

## Browser setup and DHCP ownership

Profile-driven LAN DNS uses Xray's built-in DNS engine and the existing DNS
server order and domain matches. The pilot supports routed literal-IP UDP,
`tcp://` and `https://` resolvers with explicit resolver-tag routing. Direct
resolvers require domain matches and are excluded from fallback. The default
resolver must use a validated VPN egress. IPv4 UDP/TCP port 53 accepts A and
AAAA queries from the enrolled interface and subnet while interception is
ready. Host and subscription DNS stay independent. IPv6 and encrypted DNS
from applications remain separate boundaries.

Kvazar DHCPv4 may advertise the gateway's LAN address as client DNS.
Activation requires verified LAN DNS at that address. An enabled DHCP
service retries temporary listener unavailability after boot and preserves
the configured DNS list. dnsmasq stays in DHCP-only mode.

Provision trusted HTTPS and TEST from the clean-host installer. The operator
imports the installation CA through a trusted channel and consumes a one-time
token in the browser. The agent serializes LAN transitions, device changes
and Kvazar DHCPv4 under the native lock. The browser asks for a revisioned
plan, displays native evidence, and requires the operator to confirm the
router DHCP cutover or restored routes before switching the corresponding
native service. Router DHCP and Option 3 remain operator-managed. Confirm
the clean install and registered systemd paths with real Docker on the
physical platform. See the [LAN API](../lan-management-api.md).

On Armbian, the agent can convert the current DHCP-assigned management IPv4
to static through a dedicated Netplan overlay. It checks the complete merged
configuration for unrelated changes, including IPv6, and keeps the enrolled
interface and current management address. The independent systemd watchdog
is enabled before writing the overlay. A boot helper restores unconfirmed
configuration before networkd starts. Keeping the overlay requires fresh
native readback and explicit confirmation through authenticated HTTPS.
Router DHCP remains available throughout host preparation and remains a
manual cutover step.
