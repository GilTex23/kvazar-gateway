# Stage 7 frontend handoff

Use the [interaction design](stage7-design.md), [annotated boards](stage7-wireframes.html)
and [Management API contract](management-api.md) together. The boards contain
synthetic design scenarios. Confirm the architecture/API agreement in the
[roadmap](roadmap.md) before frontend implementation. The reviewed Stage 6
candidate exposes gated P0. P1 routes are explicitly gated in the candidate
[FastAPI dispatcher](../backend/app.py).

## P0 endpoint map

Paths are relative to `/api/v1`. Receipt means `202` with an operation ID and
`Location`, followed by `GET /operations/{id}`. Full opaque IDs are used for
requests. For revisioned native writes send `expected_revision`; for native
DELETE send the quoted revision in `If-Match` and an empty body.

| View/action | HTTP | Binding and result |
| --- | --- | --- |
| Entry decision | `GET /auth/setup` | `UNINITIALIZED`, `READY`, `RECOVERY_PENDING` choose public form/guidance. Use `GET /auth/session` to resolve an existing session. |
| Initialize/sign in/recover | `POST /auth/bootstrap`, `POST /auth/login`, `POST /auth/recover` | `token,username,password` → 201 then login; `username,password` → 200 Session and cookie; `token,new_password` → 204 then login. Password confirmation is local form state. |
| Account | `GET /auth/session`, `POST /auth/logout`, `POST /auth/password` | Session supplies CSRF and expiry bounds. Logout `{}` and password change `{current_password,new_password}` return 204. Password change revokes all sessions and requires login. |
| Overview, shell and wizard | `GET /status`, `GET /capabilities`, `GET /operations/{id}`, `GET /diagnostics?view=health` | Map status, capabilities, typed receipts, safe warning codes and baseline health. Wizard uses the same feed, selection and runtime endpoints as daily operations. |
| Start, Stop, Restart | `POST /runtime/start`, `POST /runtime/stop`, `POST /runtime/restart` | Start/Restart use current native revision; Stop sends `{}` independent of revision. Receipt → `RuntimeReceipt`; reread status for actual observations. |
| Feed list/create/edit/remove/refresh | `GET /subscriptions`, `POST /subscriptions`, `PATCH /subscriptions/{id}`, `DELETE /subscriptions/{id}`, `POST /subscriptions/{id}/refresh` | `Subscription` supplies provider/local names, entitlement and refresh timestamps, eligibility, safe error and observed quota. Create requires URL; patch only edited fields. `name:null` restores provider title. Credential writes are replace/clear. Replacing the origin clears the previous bearer token unless a replacement is supplied. Refresh `{}` is revision-independent and can attach to an in-flight job. All writes return receipts. |
| Catalog | `GET /profiles?subscription_id=…`, `GET /servers?subscription_id=…` or `GET /servers?profile_id=…`, `PATCH /servers/{id}` | `Profile` and `Server` include stable IDs, relation IDs, presence, transport, eligibility or observed reachability/latency as defined. Patch `name`, `labels`, `category`, `enabled`, `auto_eligible` by supported capability. A choice link writes a connection draft only. |
| Connection and pool | `GET /connection`, `GET /connection/pool`, `POST /connection/validate`, `PUT /connection` | Use exact `Selection` union plus revision for validate/save. Pool applies to `GATEWAY_AUTO`. Baseline AUTO uses one source, `leastPing` and BLOCK fallback. Gate additional sources, strategies, probes and admitted endpoint fallback. Probe uses an approved ID. Save while verified stopped, then obtain fresh status. |
| Routing | `GET /routing/rules`, `GET /routing/views/source?profile_id=…`, `GET /routing/views/effective`, `POST /routing/validate`, `PATCH /routing/rules`, `GET /routing/export` | Edit with `RuleChange` ADD/EDIT/REMOVE/REORDER/IMPORT_REPLACE. Enable/disable uses EDIT. Reorder includes every rule ID exactly once, so load the whole snapshot before reordering (up to 128 rules). Import/export use `{format_version:1,rules}` for local rules. Validate and apply return independent receipts. Effective accepts no profile ID. |
| Devices | `GET /devices`, `PATCH /devices/{id}`, `PUT /devices/{id}/policy`, `GET /device-groups`, `POST /device-groups`, `PATCH /device-groups/{id}`, `DELETE /device-groups/{id}` | Baseline is the single client read surface. Gate device writes and discovery; use `DevicePatch`, requested `DevicePolicy` and `DeviceGroup`. Deleting a group requires it to be empty. Show `effective_policy` independently from policy intent. |
| Network / host mode | `GET /network`, `POST /network/mode-plans`, `POST /network/mode` | `NetworkSummary` includes enrollment, interface/upstream/DNS observations and warnings. Plan uses revision and `ModeTarget`; GATEWAY supplies `{interface,client_ipv4,client_mac}`. Apply exact `{expected_revision,plan_id,confirm:HostMode}`. Both commands have their own receipts. `ModeReceipt.client_route_action` drives upstream restoration guidance. |
| Network settings | `POST /network/settings/plans`, `POST /network/settings/apply` | Gate each `NetworkChange` kind (IPV4, DNS, IPV6, DHCP) until verified. Plan uses `{expected_revision,change}`; apply `{expected_revision,plan_id,confirm:true}`. Same visual review pattern with kind-specific impact and native rollback evidence. |

For domain/subdomain, exact domain, IP and CIDR, submit the corresponding
`RuleInput.kind`. Keep subscription creation at eight entries and local rules
at 128. Show provider validity, usage and quota only at reported granularity.
Provider-specific compatibility fields belong in a disclosure, with typed
allowlisted inputs. Manually entered local protocol groups and custom
per-device rule sets are future extensions with no form submission.

For setup and password recovery, mirror the contract's input bounds and keep
server validation authoritative. Usernames are 3–64 ASCII characters using
letters, digits, dot, underscore and hyphen. New passwords are 12–128 Unicode
characters, up to 512 UTF-8 bytes, with no truncation. Use the supported local
administration actions from the [authentication contract](management-api.md#bootstrap-sessions-and-recovery).
Display the server's 30-minute idle and 12-hour absolute expiry from `Session`.

## Planned GATEWAY expansion

The [LAN management contract](lan-management-api.md) covers the implemented
external-DHCP flow, device policy controls and optional Kvazar DHCPv4.
Network setup follows verified TEST onboarding. Expose router steps as
explicit operator tasks and keep the actual native state visible while a
plan, cutover or rollback is pending.

Use the [coverage and policy API extension](management-api.md#planned-multi-client-coverage-and-enforcement)
after native capability publication. The existing screen flow remains the
single-client path. Update the typed views in `frontend/src/contract.ts` and
the Network and Devices views in `frontend/src/network.tsx` when the extension
is available.

- **Network** shows configured and observed coverage alongside host mode.
  Offer the three coverage choices with capability reasons, and review the
  exact affected segments and path prerequisites in the native mode plan.
  Keep activation separate from Start. On DIRECT show the network's outstanding
  route restoration tasks and the latest verified state.
- **Devices** shows saved policy, effective policy, coverage membership and
  enforcement state with its timestamp. Keep guarded, out-of-scope,
  unverified and stale states distinct. Gate policy edits individually,
  including DIRECT transitions that need coordinated first-hop changes.
- **Overview and receipts** keep the existing runtime and protection views.
  After a write, poll the existing receipt and reread Status, Network and
  Devices. Merge observations from compatible revisions and preserve their
  timestamps. When the ODROID is unreachable, keep any previous evidence
  stale and surface management unavailability.

The first handoff target is entire-network IPv4 with device exceptions.
Wi-Fi-only and wired-only controls depend on verified membership and steering.
The panel provides review and recovery guidance through the native contract.

## P1 endpoint map

| View/action | HTTP | Binding and gate |
| --- | --- | --- |
| Monitoring | `GET /monitoring` | `Monitoring` observations, services, interface-specific `Traffic` and endpoint state. Charts use live ring buffers per source and reset boundary. |
| Logs and audit | `GET /events` with `since`, `until`, `source`, `severity` and cursor/limit | Native AGENT/XRAY/SYSTEM streams and independent WEB query. Use static labels from `Event.code`, opaque safe IDs, and a time/source/severity UI. Refresh starts a new high-water snapshot. |
| Diagnostics export and log levels | `GET /diagnostics/export`, `PUT /diagnostics/log-level` | Export is bounded versioned health plus a redacted `Page<Event>`. Warn if more pages are available or the backend declines the export. For writes use revision, approved `service`/`level`, then receipt. Gate each supported service/level pair on verified redaction. |
| Versions, catalog and history | `GET /settings/host`, `GET /artifacts`, `GET /events` | Host `app_version`, `ArtifactBundle` current/previous and eligible catalog `targets`; history uses artifact event codes. Use approved catalog target IDs. |
| Artifact update and rollback | `POST /artifacts/updates`, `POST /artifacts/rollback` | Revision plus `target_id` for a single artifact; revision plus previous `bundle_id` and `confirm:true` for verified-bundle rollback. Receipt → actual `ArtifactBundle`. Gate writes on approved catalog and isolated failover checks. |
| Preferences and interchange | `GET` and `PUT /settings/preferences`, `GET /settings/export`, `POST /settings/import` | Name, `en`/`ru` and `LIGHT`/`DARK`/`SYSTEM`. PUT includes the settings `revision`, import uses its own `expected_revision` with `format_version:1`; web writes return `200`. The export is presentation preferences. |
| Host and security | `GET /settings/host`, P0 `/auth/*` endpoints | Show sanitized app version/arch/kernel/OS/uptime and authorized credential management. Link the local administrator recovery path; the single administrator policy is deployment-owned. |
| Panel address | `GET /settings/origin`, `POST /settings/origin/plans`, `POST /settings/origin/apply`, `POST /settings/origin/confirm` | Origin uses its own revision. Prepare `{expected_revision,settings}` → `200` with expiring plan and token. Apply `{expected_revision,plan_id,confirm:true}` → `202` with `operation_id` and `confirm_by`. After new login at staged trusted origin send `{operation_id,confirmation_token}` → `200 {effective_origin,revision}`. Origin stays provisioned locally until the controller and recovery are verified. |
| Protected backup/restore and Gateway app updates | Later contract | Show explanatory availability status and operator recovery link when available. Gate broad backups/configuration restore and application release changes on Stage 8. |

## Frontend state and command rules

- **Requested and observed fields.** `host.mode`, `selection` and
  `requested_running` are independent intent. Display `host.effective_mode`
  and `phase`, runtime, protection, `active_selection` and observed endpoints
  separately. `STARTING` can appear with run intent off. `READY` confirms
  mode-specific listener readiness. Render `INTERCEPTING`, `GUARDED` and
  `UNVERIFIED` as distinct native evidence. Traffic and devices carry their
  reported scope. Never infer actual endpoints from catalog membership or
  discovery status from enrollment alone. The candidate's count represents the
  enrolled client, so label it accordingly until a connected count is defined.
- **Observation and freshness.** `AVAILABLE` carries a value/time, `STALE`
  carries the last value/time, and `UNOBSERVED` and `UNSUPPORTED` carry no
  value. Add a separate transport-unavailable state, optionally keeping an
  in-memory stale snapshot with its original timestamp. Initial loading,
  verified empty results, sample zero and unknown each get distinct rendering.
  Convert decimal byte strings without rounding away large integer precision;
  label counter scope, rates, units and reset time when reported.
- **Capability controls.** Use server availability, applicable modes and
  resource preconditions together. Unknown/absent capability gets a visible
  unavailable explanation. Map `NATIVE_GAP`, `MODE_RESTRICTED`,
  `VERIFICATION_REQUIRED`, `HOST_SETUP_REQUIRED`, `LATER_STAGE`. Keep action
  descriptions reachable by keyboard. A GATEWAY plan/save needs fresh verified
  STOPPED, no competing launch and applicable capability. Start/Restart in
  DIRECT are unavailable. Keep Stop available during ordinary native work on
  known registered hosts, honoring the independent reserved admission path.
- **Jobs.** A `202` means admitted. Show `PENDING`, `RUNNING`, `SUCCEEDED`,
  `FAILED`, `SUPERSEDED`, `UNKNOWN` as visible statuses. Keep terminal errors
  beside `PREVIOUS_APPROVED`, `GUARDED` or `NEEDS_OPERATOR`, when reported.
  Poll with `poll_after_ms`, back off on unavailability, and refetch status and
  affected resources on terminal result, uncertain response and reconnection.
  Resume from the receipt URL, known receipt or `pending_operation_id`. The
  candidate exposes one pending ID and a by-ID lookup, so the shell shows
  tracked operations and the pending job supplied by status. Cancel closes a
  review or draft. Accepted jobs stay under native control.
- **Transport and retry.** Use one lowercase UUIDv7 per user intent on native
  asynchronous commands and origin apply. On uncertainty, poll known receipt
  or use exactly the same method, target, body, revision and key inside the
  24-hour deduplication window. `STOP_PENDING` supplies an existing receipt.
  `NATIVE_BUSY` with `Retry-After` has no admission receipt. On `REVISION_CONFLICT`
  refetch and require review, including a new plan for guarded changes. On
  `PLAN_EXPIRED` or lost plan context, prepare again and request explicit
  confirmation. After the deduplication window, reread and obtain new intent.
  Unknown and recovery-required results surface actual native observations and
  a recovery link. Use code and safe details for localized messaging.
- **Session and secrets.** Use same-origin HTTPS, the server-managed HTTPS-only
  session cookie and in-memory CSRF for signed-in mutations. On `AUTH_REQUIRED`
  reset auth state, sign in, refetch and resume with valid receipts. Keep URL,
  token, password and origin confirmation token out of URLs, history, browser
  persistence, logs, exported fixtures and rendered errors. Secret-bearing
  drafts and identical-request retry payloads stay in memory while the form
  lives. After losing a draft, recover by ID if available or read state and
  require review before fresh input. Route confirmation token transfer across
  origins requires the approved handoff specified below.
- **Reading and pagination.** Respect API bounds (lists default 50, maximum 100;
  64 KiB JSON requests; 128 KiB socket responses and exports). Use opaque cursors
  with identical filters and restart reads on invalidation. Retain safe
  field-level errors and redacted request IDs, render provider text as plain
  text, and keep exports restricted to allowlisted response schemas.
- **Background behavior.** Propose status reads every 5 s while visible, a
  5 s opt-in monitoring interval when its session-idle behavior is verified,
  a two-minute live buffer and paused optional polling in a hidden tab. Keep
  native status poll, operation poll and session reads idle-neutral. Candidate
  dispatch touches sessions for most other reads, so native/monitoring
  background read behavior must be checked before enabling periodic P1 polling.

## Integration gaps for review

| Design requirement | Dependency or safe initial behavior |
| --- | --- |
| Feed format, automatic refresh toggle and advanced current values | `Subscription` includes provider and schedule but no detected format field, independent automatic-refresh toggle or read model for all non-secret advanced settings. Show the reported provider and interval, and use write-only advanced changes where supported. Confirm whether an independent auto toggle and safe field readbacks will be added. |
| Exact readiness and device count labels | Confirm availability of a separately reported functional probe, connected-device count, source for device enforcement and supported observed endpoints. Label the candidate count as enrolled and unavailable evidence explicitly. |
| Fine-grained capability discovery | Approve IDs for gated log level, AUTO probe/strategy/fallback, artifact writes per kind, network setting kind and device enrollment/policy scope. Confirm source of allowed probe IDs. Use documented baseline while only coarse capability flags exist. |
| Host information and P1 live sessions | Confirm service breakdown and uptime source. Confirm which scheduled reads extend idle timeout before enabling P1 polling. Real session activity and background telemetry need separate treatment. |
| Origin change | Define origin job lookup/terminal receipt cross-origin, the confirmation-token transfer between origins, client-route-safe deadline and recovery UX. Candidate endpoints are gated. Until approved, show origin information when supplied and local recovery guidance. |
| Update findings and backup | `ArtifactBundle` gives versions and `Event` gives safe codes and IDs. Attributing exact versions per history entry requires a typed event field or receipt lookup. Broad protected backup/restore and application changes need Stage 8 contracts. |

## Testable acceptance scenarios

| Layer | Scenarios to run during implementation |
| --- | --- |
| Vitest | Intent/observation matrix including `STARTING` with run intent false, `STOPPED` plus `GUARDED`, effective mode null, unknown versus zero, expired feed lease and confirmed denial; capability absence/mode mismatch → accessible reason; error mapping, stable retry key and read-only stale data; reorder requires every ID and preserves validated draft on conflict. |
| Playwright · setup and recovery | Trusted-LAN fixture, each setup state, expired token, separate login and session revoke, no secret echo or persistence. Resume the wizard and verify TEST evidence; expire session with an unused plan and an accepted job. |
| Playwright · control and network | Request Stop during pending Start, show pending and superseded outcomes, verify guarded result. Exercise separate DIRECT confirmation, cancel, expiry, conflict, failed cleanup and verified receipt with restore-upstream instruction. Block enrollment when running and keep separate Start after guard setup. |
| Playwright · routing and failures | Add/edit/reorder, import replacement, ambiguous PROXY, stale revision, failed activation with prior approved recovery, and unavailable agent during job polling. Both keyboards and touch have the same ordering actions. |
| Playwright · updates and settings | Capability-gated appearance, one-artifact version review, entire predecessor bundle review, ambiguous response and verified rollback. When implemented, test staged origin reauthentication and host-side revert with the panel unreachable. |
| Playwright · responsive and accessibility | 320, 390, 768 and 1440 CSS px, RU/EN, dark/light/system preference changes, visible focus, focus restore, screen-reader job announcements, no overflow and readable chart/telemetry states. |
| Isolated Linux and operator verification | Validate live mode transitions, admitted endpoint checks, Stop reserve/fence behavior through reboot, isolation and actual capability data, artifact failover, Compose/LAN HTTPS and authorized enrolled-client routing using the existing stage gates. |

## Design verification · 2026-12-05

- Local Windows documentation suite passed (11 pytest checks). Also verified
  UTF-8/LF, local links, and handoff representation of 52 distinct API paths.
- Local static preview passed in Chrome via Playwright at 320, 390, 768 and
  1440 CSS px, across light and dark OS preferences. Checked page identity,
  board contents, keyboard navigation to the Stop/DIRECT board, responsive
  navigation, system theme, horizontal fit and console errors. The review
  exercised the static board index and reviewed desktop and phone screenshots.
- Implementation acceptance and Stage 6 deployment matrix remain tracked in
  the [roadmap](roadmap.md).
