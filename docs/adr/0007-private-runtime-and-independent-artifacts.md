# ADR 0007 — Private runtime and independent artifacts

**Status** Implemented for offline preparation. Live checks are deferred.

**Date** 2026-12-03

## Context

Global Xray paths may belong to another installation. An operator must be able
to change Xray or an individual GeoAsset without updating the agent or web stack.

## Decision

Keep the binary and GeoAssets within the project-owned root runtime, separate
from the app's venv, templates and manifest. Each store stages a fresh generation
and verifies it before atomically switching a single selector for the current
and previous generations. A generation records installed versions and source
and file digests. Normal reinstall uses the manifest as the initial source and
preserves an existing selection.

Keep one verified predecessor per store. A valid rollback swaps the selected
and previous generation. When the current generation fails integrity checks,
recovery selects the verified predecessor alone. An interrupted removal keeps
the affected data under a root-only directory until the operator resumes it.
Purge protects private data before releasing service account IDs.

Pin Xray 26.11.9 and GeoIP/GeoSite 202612012205 for a clean install. Later
operator-driven Xray selections use the official XTLS catalog and compatible
SHA-256-bearing release files. Explicit pins may choose a pre-release.
GeoAsset source changes require pinning the new publisher and assets in the
manifest. Preserve the previous bundle for rollback and keep automatic
updates disabled by default.

Use the native advisory lock for installer and artifact transactions. Stage 3
will share it with config apply, validate the active configuration, perform
service health checks, and roll back on failure. Stage 6 may expose fixed agent
operations for the same trusted catalog. Do not send binary URLs or privileged
paths from web clients.

## Alternatives and consequences

Using `/usr/local/bin/xray` and `/usr/local/share/xray` can simplify manual use
and can conflict with existing Xray deployments. The project-specific path
requires explicit systemd paths and keeps existing binaries and GeoAssets
undisturbed. The selector permits rollback across binary and asset changes
without rebuilding Docker images. Verify live activation and rollback before
offering updates while Xray serves traffic.
