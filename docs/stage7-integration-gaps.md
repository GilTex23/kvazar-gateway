# Stage 7 backend integration gaps

Paths below are relative to `/api/v1`. The P0 panel uses real FastAPI and
native controller responses. P1 routes are gated by the current FastAPI
dispatcher. The native capability list omits the detailed P1 IDs, although
it returns coarse unavailable features for `monitoring`, `logs`, `updates`
and `settings`.

| Affected screen | Endpoint | Expected behavior | Current behavior |
| --- | --- | --- | --- |
| Subscriptions | `GET /subscriptions`, `POST /subscriptions`, `PATCH /subscriptions/{id}` | Return detected feed format and an independent refresh switch. Expose safe current compatibility settings for editable fields. | The API gives the configured provider, interval and cache lease. The URL and bearer token are write-only. Other compatibility settings have write fields and incomplete readback. The panel shows the reported schedule and offers supported write-only edits. |
| Servers & profiles, Overview and onboarding | `GET /profiles`, `GET /servers`, `GET /status`, `GET /diagnostics?view=health` | Report removed or ineligible profile identities and reason codes when known. Distinguish listener readiness, optional functional probes, actual dialed endpoints, service and refresh health, and connected clients. | Profiles are built from the admitted catalog. Server reachability and latency, endpoint use, and functional probes have no observation. Refresh health is `UNKNOWN`. The device count is enrollment size. |
| Connection | `GET /capabilities`, `GET /connection/pool`, `POST /connection/validate`, `PUT /connection` | Publish verified strategy, source, probe and fallback capabilities and expose native-approved probe IDs plus measured pool health. | The single-source `leastPing` pool with `BLOCK` fallback is available. Additional AUTO choices and measured member health are unavailable. A failed validation carries a coarse error code. |
| Routing | `GET /routing/views/effective` | Return the verified generation and an observation state alongside reported rules. Distinguish an empty verified ruleset from unavailable verification. | The endpoint can return an empty page when a verified generation is unavailable. The panel uses a matching snapshot revision and an observed active generation to label the available evidence. |
| Devices | `GET /devices`, `PATCH /devices/{id}`, `PUT /devices/{id}/policy`, `/device-groups` | Report observed sightings, last seen and per-device traffic. Enable metadata, group and policy changes at verified enforcement scope. | The API reports the single enrolled client. Effective shared routing policy is observed during interception. Discovery, groups, device writes and traffic are gated. |
| Network | `GET /network`, `POST /network/mode-plans`, `POST /network/mode`, `/network/settings/plans`, `/network/settings/apply` | Report eligible enrollment interfaces, DNS observation, per-kind verification and the client route task in each applicable receipt. Expose typed preflight and rollback evidence for supported settings. | Interfaces expose address and link observations. The agent validates enrollment. DNS is unobserved, and IPv4/DNS/IPv6/DHCP settings are gated. DIRECT returns `RESTORE_UPSTREAM` even when the previous mode had no client. The panel uses that receipt to show a checklist scoped to an enrolled client. |
| Monitoring | `GET /capabilities`, `GET /monitoring`, `GET /settings/host` | Advertise available observations with scope, timestamps and reset boundaries. Provide an idle-neutral path for scheduled reads. | Metrics, interface traffic, endpoint observations and host environment are gated. |
| Diagnostics · Events | `GET /events`, `GET /diagnostics/export`, `PUT /diagnostics/log-level` | Provide paged, redacted native and web events and a bounded export. Advertise supported log levels by service after redaction is verified. | The baseline health view is available. Events, export and log-level routes are gated. |
| Updates | `GET /artifacts`, `POST /artifacts/updates`, `POST /artifacts/rollback`, `GET /events` | Report current and verified previous bundles, allowed targets and typed version history. Enable updates and rollback when catalog admission and failover verification pass. | No web bundle catalog, history or mutation is enabled. |
| Settings | `GET/PUT /settings/preferences`, `GET /settings/export`, `POST /settings/import`, `GET /settings/host`, `GET /settings/origin`, `/settings/origin/{plans,apply,confirm}` | Persist preferences, report sanitized host and origin information, and stage origin changes with a deadline, explicit reauthentication, a safe token transfer, and verified host-side revert. | These routes are gated. Browser-local appearance and the P0 administrator account remain available. Full protected backup and application updates have a later-stage contract. |

When enabling a route, publish its stable ID, mode applicability and reason
in `GET /capabilities`, and keep the dispatcher and native gates in agreement.
Status and receipt polling use idle-neutral existing reads. Most other reads
currently touch the session, so the panel does not poll administrative
telemetry in the background.
