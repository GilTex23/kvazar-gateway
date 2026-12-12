# ADR 0008 — Persistent local routing overrides

**Status** Planned. Rule insertion and resolution require subscription fixtures.

**Date** 2026-12-03

## Decision

The adapter will preserve the original subscription profile and construct an
effective profile in this order:

1. Mandatory system and security rules for local and service traffic, DNS,
   loop prevention and endpoint admission.
2. Enabled local overrides in explicit priority order with deterministic ties.
3. Compatible upstream rules in their existing order.
4. The active profile's original default route.

Derive insertion points after inspecting inbound-dependent DNS, sniffing,
`routeOnly`, and catch-all behavior. Domain matching in transparent traffic
depends on the data available from DNS or sniffing. Confirm observed behavior
before promising a match in the UI.

Store rules separately in native persistent agent state. Each rule has a
stable ID, label or description, condition type and value, action, priority,
enabled flag, and optional scope. Start with global rules for domains including
subdomains, exact domains, IP addresses and CIDRs. Add GeoIP, GeoSite, regular
expressions, destination ports, source IP, protocol and per-profile/device
scopes in later increments. Rebuild the generated configuration on every apply.
Preserve rules through refresh, profile changes, Xray and app updates, reboot
and normal reinstall.

`DIRECT` forces an eligible flow direct. `BLOCK` rejects it. `DEFAULT` means
the local override layer makes no decision. `PROXY` derives a safe outbound
or balancer from the current profile, without relying on fixed tags or rule
indexes. Refuse an ambiguous route with a typed diagnostic. Public destination
checks apply before entry, including every fallback. Explicit
DIRECT mode keeps VPN inactive regardless of a local PROXY rule.

## Alternatives and consequences

Editing the upstream JSON or indexing its rule array makes local state brittle
across refresh. A typed local layer lets the UI add, edit, remove, disable and
reorder rules, detect conflicts and preview effective policy. Validate configs
before apply and roll back failures. Include a global disable and validated
import/export. Cover merge precedence, changed upstream tags and ambiguous
PROXY actions with automated tests.
