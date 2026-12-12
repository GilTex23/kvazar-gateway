# ADR 0003 — VPN endpoint admission

**Status** Required provider-independent security policy. Stage 3 implements TEST binding. Stage 4 verifies traffic on an authorized subscription.

**Date** 2026-12-04

## Context

Subscription owners control which VPN endpoints their feeds distribute. The
gateway validates transport destinations and keeps its subscription control
plane separate from proxy traffic.

## Decision

Admit compatible subscription endpoints under a provider-independent rule.
Validate every answer as public unicast outside the host's connected networks,
and bind each effective local VPN dial to a checked literal IP. Preserve TLS,
REALITY and XHTTP identity. Reconcile addresses on DNS and subscription changes
according to the selected connection and pool policy. Apply the same rules to
fallbacks, observation paths and outbound chains. Use a separate constrained
HTTPS path for subscription retrieval. See [VPN endpoint admission](../remnawave.md#vpn-endpoint-admission).

## Alternatives and consequences

Tags select routes and carry no authority over network destinations. Runtime
binding requires transport-specific validation. Unsupported dial paths keep
the affected configuration inactive. Stage 4 observes actual dial targets,
DNS changes and fallback with synthetic or authorized subscription profiles.
