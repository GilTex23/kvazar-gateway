# Product vision

Kvazar Gateway is a standalone, provider-independent VPN client for Linux. It
operates at the network level so one gateway can manage connections and routing
for multiple devices, without installing a VPN app on each device. Happ and
INCY are references for familiar client behavior. Kvazar Gateway defines its
feature scope and architecture independently. See the [roadmap](roadmap.md).

## The user experience

1. Add a personal subscription from a compatible provider.
2. Refresh the subscription. The native service also refreshes it in the background.
3. Review the servers and profiles discovered from the subscription.
4. Choose a server, a provider profile, or an automatic selection policy.
5. Connect through the gateway.
6. Adjust local routing preferences where needed.

Users can keep multiple subscriptions independently, decide which servers can
participate in their automatic pools, and switch between available connections.
Refresh discovers provider-side additions, removals, renames, and address
changes without requiring source changes, manual address lists, or approval of
each compatible server. The user's selection and pool rules determine which
eligible servers are used. If a changed selection becomes ambiguous, the user
can select a replacement.

## Principles and boundaries

- Manage subscriptions on the client using credentials issued for personal
  access. Administrative API credentials, remote user creation, and VPN server
  operation remain with the provider. Users can choose any provider with a
  compatible subscription format, including Kvazar.
- Discover endpoints from subscription data. Apply the same destination safety
  rules across providers, hosting companies, addresses, and network topologies.
  Treat imported configurations as untrusted, validate every effective VPN
  dial path, and fail closed on unknown paths. Use a separate verified HTTPS
  path for subscription retrieval. See [ADR 0003](adr/0003-vpn-endpoint-admission.md).
- Preserve compatible provider routing and keep persistent local overrides
  separate from imported profiles. Local preferences remain available when a
  subscription refreshes or the active connection changes.
- Run the native service continuously in the background. Keep native operation
  independent of the management interface, protect credentials locally, and
  maintain privilege separation. Manage Xray and GeoAssets independently of
  gateway application releases. See the [architecture](architecture.md).

## Gateway capabilities

The gateway roadmap includes transparent handling of traffic from enrolled
devices, centralized routing and connection management, and device-specific
policies where supported. The [web panel](web-panel.md) is the primary way to
set up and manage supported Gateway features during ordinary use. The reviewed
Stage 3 runtime exposes loopback-only TEST and a native management CLI. See the
[native TEST guide](native-core.md) and [verification gates](roadmap.md).
