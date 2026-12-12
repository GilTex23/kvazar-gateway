# ADR 0009 — Configurable local web origin

**Status** Accepted for the management deployment.

**Date** 2026-12-03

## Decision

Use Nginx in Compose for the frontend SPA and `/api/v1`. Serve the selected
LAN IPv4 address with independent HTTP and HTTPS listener ports. HTTPS is
the default. Opt-in HTTP supports setup and management and sends credentials
and session data in cleartext. Use distinct cookie names and server-side
session scopes for the two schemes. Trust the scheme selected by Nginx.

Check listener port conflicts, reject unexpected Host headers, use same-origin
requests and protect state-changing requests against CSRF. Keep the backend on
the internal Compose network and constrain publication to the intended LAN
address. Restrict CORS and trust forwarded headers only from an explicitly
configured proxy. No router port forward is required.

Use the IPv4 address in the advertised HTTP origin so adding HTTP does not
rely on clearing browser HSTS for an existing HTTPS hostname. The managed
deployment registers the configured HTTPS hostname in Kvazar LAN DNS when
applicable. Hosts using a different LAN resolver need a record in that
resolver. See [panel address setup](../panel-address.md).

## Alternatives and consequences

A published backend port creates a second origin and weakens the management
boundary. Keep the agreed origins behind the same LAN policy and trusted
proxy. Managed app updates inherit the existing listener configuration. An
explicit address change validates the new listeners and can restore the
saved deployment from the local console or trusted SSH.
