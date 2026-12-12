# Architecture

This is the target design. Details marked **proposed** require review or
validation before they become implementation contracts.

The gateway is a provider-independent VPN client shared by enrolled devices.
Subscription integrations interpret supported formats and provider-specific
response signals. The native agent owns local subscription records, discovery,
connection selection, and routing preferences across providers. Remnawave is
one supported integration. See the [product vision](product-vision.md).

## Context and component ownership

```mermaid
flowchart LR
    Clients[Selected LAN clients]
    Admin[LAN administrator]
    Sources[Subscription origins]
    Nodes[Validated subscription VPN endpoints]
    Upstream[Upstream router and internet access]
    subgraph Linux[Linux host]
        subgraph Native[Native services]
            Kernel[nftables and policy routing]
            Xray[Xray-core]
            Agent[Gateway Agent]
            State[(Native state and secrets)]
            Timer[systemd timer]
        end
        subgraph Compose[Docker Compose]
            Nginx[Nginx TLS and React UI]
            API[FastAPI backend]
            UIState[(SQLite UI state and event history)]
        end
    end
    Clients --> Kernel --> Xray
    Xray --> Upstream --> Nodes
    Admin -->|HTTPS| Nginx --> API
    API --> UIState
    API -->|Unix socket| Agent
    Agent --> State
    Agent -->|Verified HTTPS via host routing| Sources
    Timer --> Agent
    Agent --> Xray
    Agent --> Kernel
```

| Component | Responsibility |
| --- | --- |
| Gateway Agent | Owns desired mode, effective state, subscription identity, refresh, endpoint admission, Xray generations, and network reconciliation. |
| Xray-core | Runs under a dedicated identity. Applies the adapted upstream profile, including DNS, routing, balancing, and observatory. |
| Host adapters | Implement fixed operations for HTTP, storage, endpoint resolution, Xray validation and health, systemd, and networking. Inject them into testable business logic. |
| systemd | Supervises native services and schedules refresh. The service and timer share the agent's mutation path and lock. |
| FastAPI, Pydantic and SQLite | Manage authenticated web sessions, preferences, and redacted event history. Validate and relay typed operations. Native operational state remains authoritative in the agent. |
| Nginx and React | Serve a same-origin UI and HTTPS API. Build the UI with TypeScript, Vite, Tailwind CSS and shadcn/ui after architecture and API review. |

Build and run native packages on Linux ARM64 and AMD64. Derive interface names,
addresses, and device metadata from validated host configuration. Capacity tests
on the 2 GB ODROID target will measure proxy throughput, memory, CPU
temperature, and write rate. The native plane keeps bounded logs, a small
number of configuration generations, and no per-flow database writes.

The private native runtime keeps separate app and Xray/GeoAssets generations.
Xray and each GeoAsset can be selected independently of the app. Stage 3
configuration apply and release updates share the native lock. The future Agent
fixed API will mediate update requests for the approved release sources. The
backend and browser have no privileged installer or ability to submit an
arbitrary download URL. See [native release ownership](adr/0007-private-runtime-and-independent-artifacts.md).

The Stage 3 native worker runs as `kvazar-agent` and owns a single persistent
state record for subscription snapshots, policies and local metadata. A
short-lived privileged controller performs fixed systemd and file-publishing
operations while holding the existing native lock. The CLI and timer use
the same worker operations. Xray keeps its separate service identity.
[ADR 0011](adr/0011-native-test-controller-and-subscriptions.md).

## Apply and recover

1. A manual request or a due scheduled refresh enters one host-side mutation
   pipeline. Reads use a committed snapshot and can expose a pending operation.
2. Fetch and classify the response, parse profiles, and validate effective VPN
   destinations under [ADR 0003](adr/0003-vpn-endpoint-admission.md). Stage a
   deterministic adapted generation and check it with the pinned Xray binary
   and matching GeoAssets.
3. Persist a transaction intent. Write the staged generation and atomically
   switch the configuration reference on the same filesystem. Start or restart
   Xray through systemd and check listener readiness plus a bounded functional
   probe. A successful process start alone is insufficient.
4. Commit the generation and health state after verification. If apply fails,
   restore a previous healthy generation only if entitlement, cache freshness,
   and destination validation still permit it. Otherwise stop proxying and enter
   the degraded behavior defined in [networking](networking.md).
5. On restart after an interrupted operation, reconcile the intent against the
   stored generation, effective network state, entitlement, and destination
   safety before serving traffic. Persist revocation before stopping Xray so
   reboot and rollback cannot revive a revoked configuration.

Keep the desired mode separate from the effective state. A fresh install is
`TEST` with an idle proxy until an eligible profile is activated. A Docker outage
leaves the native services and refresh running. If the agent becomes unavailable,
the backend may still serve its UI and local history while reporting native
status as unavailable. Healthy native forwarding and proxy operation do not
depend on a web heartbeat.

## Draft control contract

This contract is proposed for review before stage 6. Use a single versioned
JSON request/response per connection on a pathname-based Unix stream socket.
The draft framing is UTF-8 JSON followed by LF with fixed request/response size,
deadline, and concurrency limits. A request carries `version`, `request_id`,
`operation`, and `params`. A response includes `version`, `request_id`, and
either typed `result` or `error` with a stable code. Reject unknown operations,
fields, versions, and invalid values. Validate kernel peer credentials as
described in [security](security.md).

| Operation | Input | Result |
| --- | --- | --- |
| `status.get` | None | Desired mode, effective state, active profile ID, subscription and Xray health, timestamps and revision. |
| `profiles.list` | None | Current revision and profile IDs, display names, eligibility and safe rejection reasons. |
| `profiles.activate` | Profile ID, expected revision | Accepted operation ID or typed conflict/admission error. |
| `subscription.set_url` | Write-only URL | Accepted operation ID. The agent validates the subscription HTTPS origin separately from VPN destinations. |
| `subscription.refresh` | None | Accepted or existing refresh operation ID. |
| `mode.set` | Mode, expected revision, explicit confirmation for GATEWAY | Accepted operation ID or typed conflict/admission error. |
| `operations.get` | Operation ID | Pending or terminal outcome, with a redacted error code if needed. |
| `diagnostics.get` | Fixed view and bounded result size | Allowlisted health, counters, resource metrics, or redacted events. |

The backend authenticates the web actor and records administrative actions. The
agent authorizes the socket peer and independently enforces operating invariants.
Use bounded asynchronous mutations with revision checks and deduplication for
retries. Exact schemas, operation lifetime, framing limits, and error mapping
are stage 6 review items. SQLite stores only redacted UI event records, preferences
and session data. The agent exports typed summaries of resources and counters.
Xray counters and nftables counters have distinct scopes and reset conditions.

The [web panel product scope](web-panel.md) defines the functional requirements
for the Stage 6 Management API and Stage 7 UI. Review the API against all
planned capabilities, with implementation gated by verified native support and
release priorities. Keep privileged operations typed and operational data
bounded and sanitized.

The Kvazar dark palette uses Void `#0A1020` and Nebula `#151B33`
surfaces, Indigo `#5B4BFF`, Sky `#4FC3FF` and Mint `#5FF0D0` accents, Light
`#F4F5F7` and Muted `#8A93B8` text, and Success `#22C55E` and Danger `#EF4444`
status colors. Verify text contrast and keyboard interaction in stage 7.

## Local routing overrides

Policy precedence is mandatory system and security rules, ordered local
overrides, compatible upstream rules and the active profile's default
route. The original source document remains unchanged. Determine rule insertion
points from representative upstream fixtures, including inbound tags, DNS
rules, sniffing with `routeOnly`, and catch-all rules. Mandatory protections
for LAN and control traffic, DNS, loop prevention and VPN endpoint admission
apply regardless of an override. See [ADR 0008](adr/0008-local-routing-overrides.md).

## Configurable local web origin

Compose will expose a single LAN-bound Nginx entry point for the SPA, `/api/`
and an optional event stream. Proposed environment keys are `APP_DOMAIN`,
`APP_SCHEME`, `APP_BIND_IP`, `APP_HTTP_PORT`, `APP_HTTPS_PORT` and
`APP_TLS_ENABLED`. The usual ports are HTTP 80 and HTTPS 443. For the first
installation, `http://gateway.home.arpa` can be a landing or redirect address.
Administrative login, bootstrap and subscription writes use trusted HTTPS
or an explicitly protected local channel over SSH. See
[ADR 0009](adr/0009-configurable-local-web-origin.md).
