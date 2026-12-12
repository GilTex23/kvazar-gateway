# ADR 0011 — Native TEST controller and subscriptions

**Status** Implemented for Stage 3 TEST, subject to acceptance.

**Date** 2026-12-03

## Decision

Keep subscription responses, entitlement, server metadata, connection
selection and overrides in one atomically replaced native state file under
the dedicated agent identity. Upstream originals and the generated runtime
configuration have independent storage. Provider fetching and parsing run as
`kvazar-agent`. The local root CLI and fixed refresh controller hold the
existing native lock and hand typed operations to the worker through private
process streams. Only the controller publishes files for and manages the
dedicated `kvazar-xray` unit.

Discover endpoints dynamically. Distinguish provider profiles, a selected
endpoint, a same-profile Gateway Auto pool, and DISABLED. Build Gateway Auto
selectors in a reserved namespace and use Xray leastPing with blackhole
fallback. Reject unsupported and ambiguous route combinations. Resolve all
remote VPN names through the host before activation and pin the selected
public unicast IP outside connected networks. Reconcile known profiles and
endpoints only when declared identity or stable configuration evidence
establishes a unique match. A sole anonymous profile can retain its selection
while its membership changes.

The timer reconciles entitlement before and after each scheduled refresh.
The worker stages state, and the controller stops any affected Xray instance
before committing the change. The controller resumes a prepared state change
after interruption. Temporary failure leaves the last document eligible within
its lease. Observed expiry is stored durably. A restart regenerates and
validates the effective configuration before starting a listener. Artifact
switching records its predecessor under the same lock for crash recovery.

## Consequences

The native core has no Docker or web dependency. Privileged operations are
restricted to typed state handoff, the native artifact store, and known
systemd units. In-place application generation changes stay offline. Stage 4
verifies deployment-specific source formats and routing. Stage 5 reviews
additional capabilities and network changes separately.
See [native management](../native-core.md).
