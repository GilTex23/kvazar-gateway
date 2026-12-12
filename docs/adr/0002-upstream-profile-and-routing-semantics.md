# ADR 0002 — Upstream XRAY_JSON as the routing authority

**Status** Required architecture. Exact adapter transformations await fixtures.

**Date** 2026-12-02

## Context

Remnawave already supplies ordered rules, DNS, balancers, direct/block outbounds,
and observatory settings. Gateway use needs different inbound and socket
behavior without changing the existing policy.

## Decision

For Remnawave, use the full XRAY_JSON profile array as input. Apply the same
preservation rules to other compatible full Xray JSON profiles. Adapt a copy
with a deterministic, reviewed, minimal diff. Preserve routing precedence,
observatory and balancer behavior, and relevant DNS and sniffing. Treat profile
headlines and Happ routing metadata as outside the policy decision. See
[profile identity and adaptation](../remnawave.md#profile-identity-and-adaptation).

## Alternatives and consequences

A local routing policy can specialize rules for the gateway at the cost of
drift from central configuration. A Base64/VLESS implementation would lose
upstream profile semantics. Retaining full profiles requires a safe feature
boundary and version-specific fixtures. Require explicit evidence for each
inbound-tag change and reject unsupported profiles before activation.

[ADR 0008](0008-local-routing-overrides.md) specifies how explicit local rules
will be added without editing the original subscription.
