# Stage 7 web panel design

Design proposal for operator review. The [product scope](web-panel.md) defines
P0 and P1. The [Management API](management-api.md) and [architecture](architecture.md)
define the state, trust and capability boundaries. The [visual boards](stage7-wireframes.html)
are static design references with synthetic data. Use the [frontend handoff](stage7-handoff.md)
for the endpoint mapping, release gates and acceptance scenarios.

## Navigation map

| Group | Desktop destination | Phone destination | Job |
| --- | --- | --- | --- |
| Public · P0 | `/setup`, `/login`, `/recover` | Full-page forms with language and theme controls | Establish trusted access, sign in, or recover the administrator. |
| Getting started · P0 | `/onboarding` | Resume from Overview | Prepare and verify the first connection in TEST. |
| Operate · P0 | Overview `/` | Overview | Read requested and observed state, run Start, Stop or Restart, and investigate warnings. |
| Operate · P0 | Connection `/connection` | Connection | Choose and validate a connection and inspect its pool. Section links to Egress sources. |
| Operate · P0 | Subscriptions `/subscriptions`, including `/subscriptions/:id` | More → Subscriptions | Manage feeds, refresh, health and compatibility. |
| Operate · P0 | Servers & profiles `/catalog` | More → Servers & profiles | Browse sources and edit local server metadata. |
| Network policy · P0 | Routing `/routing` | Routing | Edit local rules and inspect source and effective rules. |
| Network policy · P0 | Devices `/devices` | More → Devices | Discover or inspect devices and check enrollment and effective policy. |
| Network policy · P0 | Network `/network` | More → Network | Inspect the host path, enroll a client and change host mode. |
| Administration · P0/P1 | Diagnostics `/diagnostics` | More → Diagnostics | View baseline health in P0. Add Events, log levels and export in P1. |
| Administration · P1 | Monitoring `/monitoring`, Updates `/updates`, Settings `/settings` | More → matching destination | Inspect live health, manage release artifacts and administer the web panel. |

The desktop shell has a left rail, page heading and breadcrumbs on detail views.
Utility controls open operation details, language/theme and the account menu.
Phone tabs are Overview, Connection, Routing and More. More opens a full-page
menu with the same labels and groups. An active operation is reachable from any
signed-in page. Its details display the receipt link, current state, last update,
safe error and recovery result. Direct receipt links use `/operations/:id`.
P0 sign out, password change and recovery guidance remain reachable from the
account menu. Settings adds their administrative home in P1.

## Screen annotations

Desktop starts with an operator summary above supporting content. At 768–1023 px
use a collapsible rail and fewer columns. Below 768 px use a single column and
the phone tabs. Rows become labeled cards where comparison or ordering survives
the change. Keep actions after their consequences in reading and tab order.

| Screen | Content order and interaction | Exceptional states |
| --- | --- | --- |
| Setup, login and recovery | Trusted HTTPS cue → task-specific form → help link. Setup takes a local one-time token, username, password and client-only confirmation. Login takes username and password. Recovery takes the separate local token and new password. Put trust and console instructions in a disclosure beside each form. | Expired or consumed token links to local reissue instructions. Invalid sign-in stays generic. Show retry time on throttling. Certificate/origin failure points to trusted local recovery instructions available before deployment. |
| First connection | Checklist: native readiness → add and refresh a subscription → choose an eligible profile → review and Start in TEST → verify loopback readiness. Resume from committed resources after reload. On completion open Overview and offer a link to optional Network enrollment. | Missing native registration points to host provisioning. Native unavailable can retry status. An empty, expired, denied or incompatible catalog links back to the affected source. An accepted but unverified Start keeps the verification step open. |
| Overview | ① Requested host mode and verified mode/phase. ② Requested selection with source/profile/endpoint when applicable, plus the active generation and observed endpoints on their own lines. ③ Run intent, runtime, protection and timestamps. ④ Start, Stop and Restart with action-specific reasons. ⑤ Warnings and operation, then scoped traffic rates and totals, observed device count, agent/refresh health and update link. | Keep these fields visible in transitions. A stopped guarded host shows `STOPPED` and `GUARDED` together. Stale or missing telemetry has a text label and date where known. |
| Subscriptions | List local name, provider title, format/type where returned, eligibility, entitlement, last and next refresh, usage and quota. Add opens a write-only URL form with provider detection by default. Detail offers rename/reset to provider title, enable/disable, refresh, remove, automatic refresh interval, cache lease and advanced supported HTTP/compatibility options. Confirm impactful disable/remove with references and native conflict handling. | Temporary failure shows whether the eligible lease is still valid and its end time. Denial, expiration and lease expiry use different copy and explain why use stopped. Empty feeds offer Refresh. Unsupported metadata shows its observation state. |
| Servers & profiles | Two views with source/profile filtering. Show safe names, transports, source, eligibility/presence, reachability and latency. Server detail edits local name, labels, category, enabled and Auto eligibility. “Use in connection” opens a draft selection for review. | Unavailable and removed entries remain identifiable when returned. Never promote a look-alike when identity is ambiguous. Show “Choose a replacement” and link to Connection. |
| Connection | Current committed choice → four-mode form with capability-filtered parameters → optional Validate → save summary. Provider Profile picks a source/profile and describes provider-owned balancing. Manual picks a specific eligible endpoint. Gateway Auto shows eligible pool list, ALL/WHITELIST/BLACKLIST, supported strategy/probe/fallback controls and measured health. Disabled explains that the VPN selection is disabled and applicable routing policy still governs traffic. | Show available strategy choices with reasons for gated ones. Save requires stopped runtime; while running, offer the separate Stop flow and retain the draft in memory. An invalid or conflicting save preserves the committed choice and requires review. |
| Routing | Local rules, Provider source, Effective tabs. Local rules show ordered priority, criterion, enabled state and decision. Edit/add/delete, toggle, move up/down and optional drag; select Import/Export from the local tab. Provider source has a profile selector and sanitized ordered rules. Effective shows generation and observation context with System → Local → Provider → Default. | Unsupported provider predicates show a safe placeholder. Ambiguous PROXY rejects the candidate. Unverified effective view shows its gap. Draft reorder/import displays exact proposed change, count and replacement impact before Apply. |
| Devices | List identity, last seen, discovery/enrollment and applied policy separately. Detail shows IP/MAC when returned, requested and observed policy, traffic, and name/group/policy actions by capability. Device policy choices are Routing Rules, VPN Only, Direct and Blocked. Enroll opens Network with a draft when supported. | Discovery is a sightings list. Enforcement applies to traffic traversing Gateway. Single Ethernet IPv4/MAC enrollment is the baseline. Unobserved devices, traffic and policies never get derived from presence alone. |
| Network | Requested/effective mode pair and protection → current interfaces, addresses, subnets, upstream, DNS and enrollment → actions for TEST/GATEWAY and separate DIRECT flow → IPv4, IPv6, DNS and DHCP settings with preflight and recovery when supported. | Plans surface native warnings including topology conflict, DNS/IPv6 bypass and rollback where supported. DHCP starts off and gated; shared DHCP and the primary router stay outside initial trials. Show an unverified applied state until positive proof arrives. |
| Diagnostics · P0/P1 | Health summary and operation evidence first. P1 adds Events with time/source/severity filters, pagination, bounded export preview and supported log level controls. Keep the web audit source labeled separately. Link failures to affected screens with the originating receipt. | Offline health exposes last observation or Unavailable. Missing P1 event sources and export give explicit reasons. Native and WEB events are separate queries. |
| Monitoring · P1 | Snapshot tiles for CPU, memory, temperature, disk and uptime, then Xray/agent/other supported service health, interface state and scoped counters, endpoint observations. Small live charts use a bounded in-memory sample window and break at gaps or resets. | Missing sensor gets Unobserved/Unsupported. A stale chart stops advancing. Render uptime by reported source; retain an accessible tabular readout. |
| Updates · P1 | Current Gateway, Xray, GeoIP and GeoSite versions → eligible catalog targets → update/rollback review → native job and health → history. Only one artifact target per update. Rollback lists each component's current and predecessor version. | Explain possible proxy interruption and unverified recovery. Gated writes offer availability reason. Application updates remain a labeled roadmap gate. |
| Settings · P1 | General (gateway name, language, theme); Security (administrator and session/recovery); Host (app and environment); Panel address (origin, hostname, bind, HTTP/HTTPS, trusted certificate profile); Preferences export/import; Backup & recovery availability. | Origin edits require staged HTTPS verification and a host-side revert deadline. Preferences import states its scope. Protected full backup/restore has a later-stage availability label. |

## Critical operator flows

### Secure setup and reauthentication

1. Operator opens the provisioned, trusted LAN HTTPS origin. A generic HTTP
   landing/redirect has no form. `UNINITIALIZED` opens setup, `READY` opens
   sign-in and `RECOVERY_PENDING` opens recovery guidance with the reset form.
2. The operator obtains a locally issued setup token and creates the sole
   administrator within 15 minutes. After success, sign in explicitly. The
   setup wizard reads native state and offers the first connection in TEST.
3. Use current state to resume the wizard. An existing verified deployment
   goes to Overview. TEST readiness states the evidence scope: verified local
   listeners, with diagnostics linking to a verified probe only if reported.
4. On session expiry, show sign-in and require fresh confirmation for unused
   plans. Restore receipt tracking after login. Clear secrets on exit and
   expiry. Accepted jobs continue independently of the session.
5. To regain access, use locally issued 15-minute recovery credentials, set a
   new password and sign in again. During recovery existing browser sessions
   are revoked and sign-in is suspended. Local reissue and cancel are available
   to the operator. If the origin or certificate was lost, restore the last
   trusted deployment settings through the local console or trusted SSH first.
   A lost web database needs fresh local provisioning. Native gateway state is
   independent of those web recovery steps.

### Refresh, select and start

Add → accepted job → eligible catalog → choose and validate → save committed
selection while stopped → Start → verify. Show the previous committed state
while saving. A selection change never launches the proxy. Use separate safe
messages for a refresh lease, confirmed denial, removed/ambiguous identity,
and endpoint admission failure. A failed Start from idle keeps run intent off
and needs a new explicit action after verified cleanup. A failed Restart can
show two results together: the failure and recovery of an approved generation.
If the native outcome is unknown, reread status and follow its recovery cue.

### Stop and DIRECT

| | Stop proxy | Switch to DIRECT |
| --- | --- | --- |
| Entry | Overview or Connection runtime controls. Keep reachable during Start, Restart and ordinary queued work. | Network → Operating mode → Review DIRECT. |
| Before action | In TEST: “Stop the proxy and close the local proxy listeners.” In GATEWAY: “Stop the proxy and keep Gateway protection. Intercepted traffic that relies on the proxy can lose connectivity.” Show degraded or missing protection evidence alongside the consequence. | “Stop the proxy and remove Kvazar’s interception and policy routing after cleanup is verified. Restore the enrolled client’s ordinary upstream route. A client still pointing at Kvazar may lose connectivity.” Show the currently enrolled client and upstream when reported. |
| Approval | Short consequence dialog with the explicit button **Stop proxy**. The emergency action has no typed phrase or plan wait. Cancelling leaves the runtime alone. | Prepare plan, then review target, client, warnings and expiry. Explicitly acknowledge the client-route consequence, then choose **Switch to DIRECT**. Cancel and expiry return to Network. A revision or context conflict requires a fresh plan and fresh confirmation. |
| During | Show Stop queued or running until verified. Reopen an existing Stop when the API returns `STOP_PENDING`. Earlier unfinished launches can become `SUPERSEDED`. | Show transition and protection evidence while pending. Retain the actual host mode observation while uncertain. Failed or incomplete cleanup shows degraded state and the recovery path. |
| Verified result | TEST: stopped with listeners closed. GATEWAY: stopped with guard verified if reported. Host mode, selection and enrollment remain available for the next action. | Effective DIRECT after native verification. Surface `RESTORE_UPSTREAM` as a post-change task. Offer an operator checklist to restore the route on that client and check connectivity from it. |

### Enroll one device in GATEWAY

1. Network → Enroll a device. Review a single wired IPv4/MAC enrollment: choose
   the detected eligible interface, enter client IPv4 and MAC, review upstream
   and acknowledge the scope. Leave shared DHCP and the primary router alone.
2. Require fresh verified stopped status before planning. The UI shows the
   separate Stop path when needed and retains the enrollment draft in memory.
   Preparation and apply can both reject with `RUNTIME_NOT_STOPPED`.
3. Prepare → review the exact target and its five-minute expiry → confirm
   GATEWAY → check the receipt and observed guard. Successful enrollment leaves
   a closed guard. Start is a separate choice. Guide the operator to configure
   and test only the enrolled client's IPv4 route during the planned outage.
4. Report INTERCEPTING when the agent verifies the path. Device detail keeps
   the enforcement scope and time visible. Present DNS and IPv6 capability gaps
   before the trial. A move from GATEWAY to TEST goes through verified DIRECT.

### Edit routing and recover from failed apply

Draft a rule or reorder the loaded list → optionally validate → review and
apply with native revision. For import, parse only the local JSON schema, show
how many existing local rules will be replaced, and apply as one replacement.
`DEFAULT` continues evaluation beyond the local override layer. `DIRECT` here is
a rule decision; the Network control changes host mode. `PROXY` uses the
admitted profile decision and can be rejected as ambiguous. On conflict, reload
and explicitly reapply a reviewed draft. On failed apply, show the error and
any still-approved recovery separately. A stopped runtime stays stopped.

### Diagnose loss of connectivity

Start from the Overview warning and go to Diagnostics with the receipt link.
Read native availability → operation/recovery result → requested and effective
mode → current runtime/guard → source entitlement → verified active selection.
Observe when each check ran. Where the agent is unavailable, show the age of
the last known snapshot and retry reads. A panel outage calls for the local
recovery runbook; healthy native forwarding does not depend on the panel.
Use sanitized events/export when available and show a copyable safe request ID.

### Update or roll back artifacts and change the panel address

Updates shows catalog eligibility, target version and change impact before
confirmation. Review the complete bundle before rollback. Track the accepted
job, refresh native status, and verify versions and reported health after finish.
Keep failed operation and recovery visible together. A lost response enters
receipt recovery and leaves any retry tied to the same intent.

For a supported origin controller, Settings stages the approved HTTPS origin,
shows the deadline and asks the operator to open the exact staged address. On
that address the operator signs in and explicitly confirms with the one-time
token. The host controller restores the previous listener on expiry/failure.
Show the previous address and local recovery instructions before staging.

## Visual system and content

- Dark follows Kvazar Void `#0A1020`, Nebula `#151B33`, Light `#F4F5F7` and
  Muted `#8A93B8`. Use Indigo `#5B4BFF` as brand accent, Sky `#4FC3FF` for focus,
  and Mint `#5FF0D0` for verified data. Reserve green `#22C55E` and red `#EF4444`
  for status marks paired with text and icons. Light uses `#F3F5FB` canvas,
  white surface, `#151B33` text, `#465473` muted, `#4032B4` Indigo actions,
  `#0B5A8E` focus, `#14532D` success and `#9F202C` danger. Use contrast-adjusted
  semantic text and dedicated warning colors in both themes.
- Use a system sans stack with Cyrillic coverage and tabular digits for
  telemetry. Keep mode codes, IP/MAC, and rates easy to scan. Use a dark default
  wireframe, a light board and system preference samples. Theme and language
  are selectable before sign-in using only non-sensitive local preferences;
  authenticated preferences are server-owned when that capability is available.
- Keep `TEST`, `GATEWAY`, `DIRECT`, `PROXY` and `BLOCK` where the exact code aids
  diagnosis, always paired with localized explanatory labels where ambiguous.
  Locale formats units, times and numbers. Show timezone on evidence and expiry
  details. Render dates from UTC and retain exact values in accessible details.
- Target 44 px touch controls, visible keyboard focus, and reflow at 320 CSS px.
  Keep the navigation focus order and skip link consistent. Confirmations trap
  focus with an accessible title, focus Cancel by default and restore focus on
  close. After meaningful asynchronous transitions announce a concise status;
  continuous telemetry updates remain quiet. Keep text and icons for state,
  offer keyboard rule ordering, and respect reduced motion.

| Meaning | English | Russian |
| --- | --- | --- |
| Requested host mode | Requested host mode | Запрошенный режим хоста |
| Effective mode | Verified host mode | Подтверждённый режим хоста |
| Desired connection | Selected connection | Выбранное подключение |
| Committed run intent | Run requested | Запрошен запуск |
| Native active connection | Verified active connection | Подтверждённое активное подключение |
| Guard and interception | Guard verified / Interception verified | Защита подтверждена / Перехват подтверждён |
| Missing evidence | No observation / Unsupported / Agent unavailable | Нет данных наблюдения / Не поддерживается / Агент недоступен |
| Stale evidence | Stale · observed at {time} | Данные устарели · наблюдение в {time} |
| Pending and unknown | Queued / Applying / Outcome unknown | В очереди / Применяется / Результат неизвестен |
| Stop decision | Stop proxy | Остановить прокси |
| DIRECT decision | Switch to DIRECT | Перейти в DIRECT |

## Operator decisions before frontend implementation

| Review item | Proposal and effect |
| --- | --- |
| First-use exit and enrollment | Complete the wizard at verified TEST readiness. Move the deliberate single-device GATEWAY trial to Network, with a separate Start and client-route check. Confirm the wording and timing for changing and restoring the trial client's upstream route. |
| Stop and DIRECT confirmation | Approve a short Stop confirmation with mode-specific consequences and no typing. Approve an expiring reviewed plan plus client-route acknowledgement for DIRECT. Verify phone reachability of priority Stop while another operation runs. |
| Production capability baseline | Confirm the expected Stage 6 deployment matrix and operator acceptance, published capability IDs, stale thresholds, and recoverable P1 artifact/origin gates. The handoff flags contract gaps that affect what may be shown or acted on. |
| LAN trust and recovery | Confirm the exact supported entry point for local token issuance, trusted certificate provisioning, and the offline recovery instructions for this deployment. |
| Visual and language review | Approve the light palette and Russian operator terminology, especially “Защита подтверждена” and the wording for an ambiguous outcome. |
