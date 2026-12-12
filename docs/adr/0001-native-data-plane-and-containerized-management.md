# ADR 0001 — Native data plane and containerized management

**Status** Required architecture. Socket protocol and identity details are proposed.

**Date** 2026-12-02

## Context

The gateway must operate independently of the web stack. Native operations have
privileged effects and the web backend handles requests from the LAN.

## Decision

Run Xray, the agent and network reconciliation on the host. Run Nginx, the React
bundle and FastAPI in Compose, with SQLite owned by the web backend. Use a
filesystem Unix socket with a fixed, typed API. Use file permissions and a
verified host-visible peer identity. See [the draft control contract](../architecture.md#draft-control-contract).

## Alternatives and consequences

A fully containerized data plane couples recovery to Docker and requires more
host privilege at the container boundary. An all-native UI can avoid container
UID mapping, with deployment and upgrade coupling between web and data plane.
The hybrid design introduces socket lifecycle and UID/GID mapping tests. Verify
native availability during Compose shutdown and reject a deployment if peer
authentication cannot be established. Revisit socket details for user-namespaced
deployments.
