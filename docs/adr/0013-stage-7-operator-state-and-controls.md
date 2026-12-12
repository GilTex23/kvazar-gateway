# ADR 0013 — Stage 7 operator state and controls

**Status** Accepted for Stage 7 implementation.

**Date** 2026-12-05

## Decision

Use the [Stage 7 interaction design](../stage7-design.md) and
[frontend handoff](../stage7-handoff.md) as the approved screen and behavior baseline.
Keep requested host mode, selected connection, requested run intent and
native verification visible as separate fields. Display previous observations
with timestamps when evidence becomes stale. Gate controls with the native
capability and eligibility models.

Complete first-use onboarding at verified TEST readiness. Place GATEWAY
enrollment under Network with its own stopped-state review and Start action.
Give Stop a short, mode-specific confirmation and keep it reachable during
ordinary native work. Give DIRECT an expiring plan review and explicit client
route acknowledgement before confirmation. Surface route restoration after
verified cleanup. The browser presents the native receipt and observations.

## Implementation and release dependencies

The operator authorized implementation against the approved design and the
[Management API contract](../management-api.md) on 2026-12-05. The panel is
built into the existing web image and served at the management API origin.
The existing FastAPI trust boundary and Nginx LAN HTTPS listener serve the
panel and API together. The native agent remains the authority for runtime,
network policy and operation receipts.

Deployment owners verify the installed trust and recovery path before a
physical trial. The browser enables actions from reported capabilities plus
applicable mode and resource evidence. See [Stage 7 backend gaps](../stage7-integration-gaps.md)
and the [roadmap](../roadmap.md) for the remaining release evidence.
