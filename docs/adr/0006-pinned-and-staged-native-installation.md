# ADR 0006 — Pinned and staged native installation

**Status** Required artifact controls. ADR 0010 supersedes the default source transfer method.

**Date** 2026-12-02

## Context

Development checkouts are writable. The source used for deployment and
the installed native runtime need their own trust boundary. The runtime has
privileged effects and serves ARM64 and AMD64. Xray and GeoAssets evolve
independently of application code.

## Decision

Install root-owned runtime files and a separate venv. Select pinned Xray,
GeoAssets, and Python dependencies. Verify architecture and checksums from a
reviewed manifest, then stage and validate releases before making them active.
Keep native settings, the HWID, and subscription state outside release directories
and preserve them during a normal update or removal.

Preflight and installation use the same source ownership rules. Privileged
entry points and their imported sources require protected root-owned file
and directory paths. [ADR 0010](0010-root-owned-git-deployment.md) makes a
reviewed root-owned Git checkout the default deployment source. An archive
of reviewed source remains available for offline source transfer. Verify its
separately recorded digest against a root-owned copy before extraction.

## Alternatives and consequences

Executing from a developer-owned checkout weakens privileged code
provenance. Using the latest upstream artifacts simplifies initial
installation and increases compatibility drift. Pinning needs a deliberate release update and compatibility
checks for Xray and asset categories. Verify package idempotency, ownership
conflicts, service startup after implementation, and recoverability on both
architectures. See [installation design](../installation.md).

See [ADR 0007](0007-private-runtime-and-independent-artifacts.md) for the private
paths, implemented offline selection and initial artifact versions.
