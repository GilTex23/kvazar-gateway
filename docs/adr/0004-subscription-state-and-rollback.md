# ADR 0004 — Subscription state and rollback

**Status** Proposed state model. The initial configurable cache limit is 72 hours. Upstream response classification and final lease bounds are open.

**Date** 2026-12-02

## Context

An intermittent HTTPS failure can coexist with a working Xray profile. An
authoritative access denial must outlive reboots and terminate proxying. Disk
state, systemd and network state can diverge on a partial apply.

## Decision

Use one native mutation path with durable intent, staged generations and
revisioned committed state. Verify staged configurations and operational health
before promotion. Keep a last healthy authorized generation within a bounded
lease. Persist a stop condition on confirmed denial and prevent any restore
that violates current entitlement and endpoint policy.

Treat 72 hours since the last successful entitlement verification as the
preliminary configurable maximum for temporary failures. Ambiguous HTTP
responses cannot confirm revocation. A confirmed revocation immediately stops
proxying and permanently invalidates the previously cached entitlement.

## Stage 4 import compatibility

Detect the Xray JSON response shape independently of the subscription's HTTP
mode. New automatic imports derive a stable device ID for each verified HTTPS
origin from the installed identity. Explicit Remnawave records retain the
original HWID and stored authorization settings. Refresh updates the feed title
separately from any locally configured name. See [native management](../native-core.md#manage-subscriptions-selection-and-routing).

## Alternatives and consequences

Write-in-place replacement risks broken state at interruption. Keeping stale
profiles indefinitely extends exposure when the source becomes ambiguous.
Stopping on every fetch error trades availability for simpler recovery.
Generations add controlled storage and reconciliation work. Validate lock
contention, error classifications and interrupted state transitions before
relying on rollback. See [subscription classification](../remnawave.md#fetch-classify-and-refresh).
