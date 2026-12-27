# Implementation roadmap

The stage gate includes the listed verification evidence and any review decisions
needed for the next stage. Carry design questions forward only if they cannot
affect the correctness of the stage being entered.

| Stage | Deliverable | Exit evidence |
| --- | --- | --- |
| 1 | Design, ADRs, repository layout, and CI baseline | Local static checks and repository tests recorded. Review decisions that affect native installation. |
| 2 | Native installer, doctor, pinned distribution manifest and independent Xray/GeoAssets selection | Completed. Isolated checks passed on AMD64 and ARM64. The operator reported successful ODROID-C2 acceptance at `3fcada4`. |
| 3 | Native agent, subscription lifecycle, first local override support and live Xray/GeoAssets lifecycle | Independent review and physical ODROID-C2 acceptance completed at `086f635`. |
| 4 | Authorized TEST trial | Completed. The operator verified SOCKS5 and HTTP, endpoint binding, provider routing, and entitlement expiry on the physical ODROID-C2 at app generation `dc9e354bd3c1956786bc23cc`. |
| 5 | TPROXY, nftables, policy routing, DNS, IPv6 policy | Completed for the single-client IPv4 slice. The operator verified interception, protection across a physical reboot, and DIRECT cleanup on ODROID-C2 at `566cf9d`. |
| 6 | Management API for the [web panel scope](web-panel.md), Unix socket, FastAPI, SQLite, Compose, Nginx and configurable local origin | [Contract in review](management-api.md). Verify socket authorization, LAN TLS, port and origin validation, recovery, and Docker independence after agreement. |
| 7 | UI/UX design and React and TypeScript implementation for the [web panel scope](web-panel.md), including the setup wizard | Architecture and API agreement recorded before frontend work. Verify the P0 user workflows and pass Vitest and Playwright for secure setup, routing policy changes and update/rollback. |
| 8 | Recovery, backups, hardening, Deployment & Release Manager, and stable release | In progress on `dev`. Prove the direct RC1 upgrade through `stable` and complete the [1.0.0 checklist](release-candidate.md). Track [physical risks](release-candidate.md#hardware-only-risks) separately. |

## Stage 8 handoff from v1.0.0-rc.1

The owner committed P0 recovery at `6abfb6b`. Keep the primary Orange Pi
Zero 3 (1 GiB) on `v1.0.0-rc.1` (`65c8b76`). Preserve the tag and its
history. The next release is `v1.0.0`. No intermediate
candidate builds will be published or tagged. The owner alone commits,
tags, signs and publishes, then updates the board directly through
`stable` after returning home. See [ADR 0018](adr/0018-direct-stable-upgrade.md).

| Priority | Target | Work |
| --- | --- | --- |
| P0 | First release blocker | Prove direct in-place RC1 migration, configuration preservation, failure recovery, rollback and reapplication without a controller refresh or reinstall. |
| P0 | Implemented, verification open | Regress link loss, native watchdog, independent host routing and DNS, and recovery without the panel on the upgraded installation. |
| P1 | 1.0.0 | Unified DHCP wizard, device identification, usage totals and recent history, optional SMTP alerts, operator recovery instructions. |
| P2 | Proposed 1.1.0 | Hardware watchdog evaluation, longer history, usage alerts and richer identification. |

### Work remaining for 1.0.0

1. **Controller migration implemented on `dev`.** The
   [administrator procedure](installation.md#direct-rc1-upgrade-through-stable)
   handles the original `main` default and existing `stable` settings.
   The [regression fixture](../tests/integration/rc1_upgrade.py) is configured
   for both CI architectures. Local QEMU guests passed the frozen-controller
   scenario and a separate loopback SSH CLI check. Stage 5 passed ten
   live traffic checks during the simulated deployment on WSL with real
   Xray and DHCP. See the [evidence](release-candidate.md#direct-migration-development-evidence).
   The primary board's installed controller and channel remain unverified.
2. **Prove the installed migration.** Run the [installed VM scenario](../tests/integration/rc1_installed.py)
   and the remaining [direct upgrade gate](release-candidate.md#direct-upgrade-gate)
   on disposable AMD64 and ARM64 guests with real systemd, Docker Compose,
   Xray and DHCP. Compare state through success, failure, interruption,
   reboot, rollback and retry. Record downtime and resource peaks on a
   1 GiB ARM64 guest. Keep this gate running throughout P1.
3. **Regress P0 on upgraded guests.** Repeat both field incidents and
   the watchdog, DHCP, guard and Netplan cases below. Include recovery
   with the original controller and without the optional observer, then
   test separate observer registration and removal.
4. **Complete P1 in compatible slices.** Start with the DHCP workflow,
   then identity before accounting. Review storage, counter accuracy,
   retention and rollback. Resolve SMTP delivery and packaging under
   RC1 constraints. Obtain architecture and API agreement before each
   new frontend contract. Repeat migration after each slice and verify
   the [offline procedure](offline-recovery.md).
5. **Qualify the final revision.** Repeat full local, integration,
   regression, browser, virtual and hosted suites, clean TEST installations,
   restore, signing and archive checks. Attach evidence to the exact
   reviewed revision. Recheck ancestry and source integrity after integration
   into `main`. Keep the [hardware risk register](release-candidate.md#hardware-only-risks)
   open for the owner's post-publication assessment. Prior hardware
   plans confer no authorization for live trials.

### P0 unattended recovery

The [P0 audit](rc2-p0-audit.md) and [ADR 0017](adr/0017-rc1-follow-up.md)
describe the accepted P0 work. The implementation on `dev` preserves prior
run and pause requests through temporary link loss, bounds service retries,
and verifies local DNS before opening admission. It includes a separately
installed observer, external DHCP host preparation and the
[offline procedure](offline-recovery.md). See the [P0 local evidence](release-candidate.md#p0-local-evidence)
for results, environments and remaining gates. No live trial was performed.

On Orange Pi Zero 3 (1 GiB, Armbian Trixie ARM64), the operator reported
working LAN GATEWAY and managed DHCP. Read-only inspection of RC1 logs on
2026-12-25 showed two carrier losses lasting 132 and 126 seconds. The
second overlapped the 04:00 scheduled restart. Xray exited with status 255
and guard verification failed. The link returned at 04:02 and Xray next
started at 08:12 after a panel request. No extra operator Stop was recorded.
The cause of the link losses and the exact Xray error remain unknown.
This is incident evidence. Recovery acceptance remains open.

Local baseline at `77e4b4c` on Windows with Python 3.14.4 reproduced lost
intent in temporary SQLite fixtures after an environment failure and after
two failed scheduled launches. Synthetic link rows also exposed missing
carrier and self-DNS checks. The full local pytest run had 244 passes,
88 skips and three installer diagnostics failures at the Python 3.13
version check. On Ubuntu 26.04 AMD64 in WSL as UID 1000 with Python
3.14.4 and pytest 9.2.0, all 108 management acceptance, Netplan host,
DHCPv4 and managed update tests passed. These checks cover the baseline.
The linked P0 evidence supersedes these baseline results for local verification.

1. Reproduce both incidents with injected events, then isolated Linux
   namespaces. Start with `management.py` scheduled recovery and the stop
   paths in `runtime.py`. Cover link loss before, during and after a restart,
   an Xray exit just after startup, a slow router after reboot and repeated
   network interruptions. Keep preventive scheduling independent of recovery.
2. Verify automatic recovery without a browser or Docker. Keep protected
   traffic blocked during failure. Test Stop during retry, explicit pause,
   expired subscriptions, invalid profiles and duplicate schedule saves.
   Verify each slot runs at most once and no stale intent restarts Xray.
3. Check actual VPN and DIRECT egress, DNS over UDP and TCP, retained and
   new DHCP leases, and local management access after recovery. Record
   downtime, retry count and the last safe error category. Repeat on isolated
   ARM64 guests with 1 GiB of RAM.
4. Show the last interruption, reason, next retry and recovery outcome.
   Give operators a short offline recovery guide for both DHCP modes,
   including how to restore router DHCP without two servers. Distinguish
   a temporary link outage from complete loss of the gateway host.

### P0 native service watchdog

- Extend the existing native recovery controller. Keep the Netplan rollback
  watchdog independent. Detect missed controller runs and distinguish an
  inactive service from a running process that fails readiness checks.
- Check carrier, upstream route, guard, Xray, LAN DNS and managed DHCP
  against the selected mode and operator intent. Track panel availability
  separately. A failed external probe alone must never trigger a restart.
- Require sustained failure, retry with backoff and cap restarts per time
  window. Escalate persistent faults to the operator. Keep monitoring for
  recovery. Never reboot the board automatically in this phase.
- Verify stalled checks, a stopped timer, repeated link changes, deliberate
  Stop, maintenance, failed DNS and Docker downtime. Confirm no restart
  loop, duplicate DHCP server or unintended direct traffic.

### P1 SMTP notifications

- Keep monitoring local to the gateway. A powered-off or frozen host cannot
  send alerts. After recovery, report only events supported by saved evidence.
- Add an optional Notifications section in Settings. Include SMTP host,
  port, implicit TLS or required STARTTLS, username, replaceable credential,
  sender, recipients, event selection, test message and last delivery status.
  Keep delivery off until explicitly enabled. See [ADR 0017](adr/0017-rc1-follow-up.md).
- Offer outage and recovery notices with time, duration and action taken.
  Include exhausted retries, DNS or DHCP failure, approaching subscription
  expiry, refresh failures and update or rollback results. Suppress expected
  maintenance interruptions and repeated alerts for the same incident.
- Queue a bounded incident summary during outages. If service returns before
  delivery, send one resolved summary with the original timestamps. Keep
  local incident history available even when delivery fails.
- Test against an injected SMTP server with TLS and authentication failures,
  network loss, reboot, a full queue and repeated events. Verify redaction,
  retry limits and that mail delivery cannot delay network recovery.

### P1 device identification

RC1 showed 12 leases, five without a hostname, and 11 devices in the
operator's snapshots. The device view uses IPv4 neighbors and policy
bindings. A lease alone does not establish current reachability.

- Join lease and observation data by LAN interface and MAC. Show editable
  local aliases consistently in Devices, Leases, search and usage reports.
  Fall back to the current hostname, a labeled last known name, then an
  identifiable placeholder with the IPv4 or a short MAC suffix.
- Show address, lease expiry, last observation and confidence separately.
  Explain lease-only rows and stale observations. Do not infer wired or
  wireless access from the gateway's Ethernet port.
- Test missing and duplicate names, expired leases, IP reuse, private MAC
  rotation and alias persistence after reboot. Never transfer DIRECT or
  usage history to another device solely because it inherited an IP.

### P1 per-device traffic accounting

- Show bytes received, sent and combined from the client's perspective,
  current rates, last traffic time and cumulative usage since a visible
  start date. Include today, yesterday, the last seven days and this month.
  Provide hourly and daily views, peak rate with sampling interval, and
  a sortable list of the largest consumers for the selected period.
- Count only observed client traffic through Kvazar. Exclude host traffic,
  local administration and duplicate counts across forwarding, NAT and
  proxy legs. Distinguish unavailable data, gaps and measured zero.
  Explain coverage limits for IPv6, direct router access and local traffic.
- Validate two clients with known transfers in both directions, including
  simultaneous flows, policy switches and counter resets. Check clock
  changes, midnight, restart, reboot, upgrade, rollback and storage limits.
  Measure error, CPU, peak RAM and daily disk writes in a 1 GiB ARM64
  guest. SD-card behavior remains a physical risk.

### P2 proposed follow-ups

- Evaluate a hardware watchdog on supported boards in isolation. Require
  explicit opt-in, boot-loop protection and a tested recovery procedure.
  Loss of internet connectivity alone must never cause a reboot.
- Compare billing periods, show monthly trends and offer opt-in local
  usage alerts. Split VPN and DIRECT totals only when actual egress can
  be attributed reliably. A routing policy alone does not prove egress.
- Consider offline vendor hints for globally assigned MACs, optional local
  name discovery and editable device icons. Label guesses and allow correction.
- Add a pre-departure check for unattended homes covering restart recovery,
  DNS, DHCP, IPv6 bypass, backup freshness and stable update readiness.
  Explain when no stable tag has been published yet.

## Stage 8 external DHCP verification

P0 adds host-path observations and an external-only plan using the existing
Netplan watchdog. Permanent DHCP, self-reference and restore were tested
with injected Netplan and networkd operations. Real renewal, cold boot
and console recovery remain open in a virtual LAN with Netplan and networkd.

The operator reported that an Orange Pi Zero 3 running Armbian Trixie
ARM64 and Kvazar v1.0.0-rc.1 received its own IPv4 as the default gateway
and first DNS server after reboot. The Archer AX53 reservation preserved
the address but the host still accepted client DHCP options.

- Before recommending changes to router Options 3 or 6, detect host DHCP
  dependencies, including permanent leases and self-referencing routes or DNS.
- Offer automatic host preparation directly in the external DHCP wizard.
  Keep the management address, pin the verified upstream router and independent
  host DNS, and reuse the native confirmation and rollback flow. Keep Kvazar
  DHCPv4 off. Require no manual Netplan edits on supported hosts.
- Withhold cutover guidance until readback succeeds. If the host already
  points to itself, guide recovery using the verified upstream settings.
  Explain unsupported configurations and how to restore router DHCP options
  before reverting the host to DHCP.
- Verify lease renewal, reboot, interrupted confirmation and rollback in an
  isolated LAN, including the permanent reservation case. Check management
  access, host DNS, upstream reachability and client routing separately.
  Track board and router behavior separately after publication.

## Stage 8 planned unified DHCP wizard

Replace the simultaneous host preparation and DHCP forms with one guided
workflow. Ask who provides DHCP first. Show host IPv4, upstream gateway
and host DNS separately from client DNS. For Kvazar DHCP, collect the
address pool once, alongside lease duration and reservations. Reuse that
pool for host validation and the saved DHCP configuration. Show the final
values for review without asking the operator to re-enter them.

Keep the timed host confirmation and automatic rollback independent of
DHCP activation. Resume at the correct step after reconnecting. Require
explicit router DHCP shutdown confirmation and a conflict check before
starting Kvazar DHCP. Skip server settings for external DHCP.

Verify both paths in browser tests, including editing the pool, reopening
an existing configuration, interrupted confirmation and failed conflict
checks. Confirm that edits invalidate stale plans and no step silently
substitutes a different range.

## Stage 8 development update channel

On 2026-12-13 the operator requested an opt-in `dev` channel for the ODROID
development host. The [deployment decision](adr/0010-root-owned-git-deployment.md#managed-live-app-deployment)
and [channel guide](installation.md#choose-or-change-the-update-channel)
cover selection at installation, later channel changes and rollback.

Windows validation passed Ruff, Mypy and ShellCheck for the installer and
channel examples. With Python 3.13, pytest passed 247 tests with 88 skips.
Ubuntu 26.04 AMD64 under WSL with Python 3.14 ran the managed update and
panel installer suites rootless, with 25 passes and two root-only TLS skips.
Local Git fixtures covered diverged histories, explicit commits and stable
tag selection. Injected host operations covered CLI channel selection,
coordinated update and rollback. Clean ARM64 installation, installed Compose
switching and rollback remain open in virtual machines. Keep `dev` off the primary board.

## Stage 8 public source preparation

On 2026-12-12, a Windows review of `5e73b8a` covered the local Git history and
a source archive built from that revision. The
[publication checklist](release-candidate.md#repository-publication) records
the findings and the decision to prepare an independent public history.
Public source access can describe the project as pre-release while the stable
1.0.0 acceptance checks remain open.

On Windows with Python 3.13, Ruff lint and formatting, Mypy, and pytest passed
with 246 tests passing and 86 skips. The updated documentation passed UTF-8,
LF, and local link checks. ShellCheck 0.11.0 passed for the HTTPS and SSH
checkout examples and the update example. Gitleaks 8.30.0 reported no matches
in the proposed working tree. GitHub-hosted content and the final publication
revision remain outside this verification.

The public snapshot includes a [Russian installation guide](../README.ru.md).
On Windows with Python 3.13, Ruff, Mypy and pytest passed with 247 tests passing
and 86 skips. ShellCheck 0.11.0 passed for the Russian guide's command examples
and the controller refresh examples in the installation guide.

## Stage 8 managed controller compatibility

The [RC1 audit](adr/0018-direct-stable-upgrade.md#audit-of-the-rc1-controller)
and [local results](release-candidate.md#rc1-compatibility-audit) establish
the current packaging limits. Enforce them before P1 adds code or schema
changes. The following older ODROID incident explains why a successful
channel check alone cannot prove compatibility.

On the physical ODROID-C2, the operator reported that the installed controller
rejected `ff7ae00` to `5e73b8a` during preparation. Refreshing the controller
from the target checkout allowed that transition. The update reported that
Xray and DHCP processes were preserved in GATEWAY, with 18.499 seconds of
management switching time.

A local Windows check with Python 3.13 reproduced the digest decision with both
historical controller revisions. A disposable SQLite database accepted the
added calendar table and remained readable by the previous journal code.
The [installation guide](installation.md#refresh-the-installed-update-controller)
and [deployment decision](adr/0010-root-owned-git-deployment.md#managed-live-app-deployment)
record the explicit controller refresh step for reviewed transitions.

## 1.0.0 monitoring, GeoAssets, and server controls

The operator approved the architecture and API for the Stage 8 follow-up on
2026-12-08. The candidate adds localized measurements, a shared native history,
automatic GeoAssets pair updates, and catalog probes and selection. See the
[decision record](adr/0015-release-monitoring-geoassets-and-server-controls.md)
and [Management API contract](management-api.md#p1-operations-and-later-gates).
Verification used the working tree based on `5817b41`. The
[release checklist](release-candidate.md#monitoring-geoassets-and-server-control-evidence)
records local and isolated evidence. The hosted release matrix and publication remain pending.

## Stage 8 scheduled proxy maintenance

The native refresh timer applies approved subscription changes to a running
proxy and supports an administrator-set restart interval measured from Xray
startup. The [maintenance decision](adr/0016-scheduled-proxy-maintenance.md)
records how the stop fence and committed subscription govern recovery.

Windows checks with Python 3.13 passed Ruff, Mypy and 243 tests with 86
skips. In a separate Debian 13.8 AMD64 WSL2 guest, 119 targeted native and
managed update tests passed with three curl-dependent skips. The guest also
verified the protected interval file and the start timestamp and interval
reset using a transient systemd service. Installed Xray traffic across
scheduled restarts remains open in the VM matrix.

On 2026-12-11 the operator approved editing the restart interval in Overview
and reading the estimated next restart through the
[maintenance API](management-api.md#native-revisions-retries-and-recovery).
The Windows checks passed Ruff, Mypy, the production panel build, 244 Python
tests with 86 skips, 11 Vitest tests and 13 Chrome Playwright scenarios over
loopback HTTPS. The maintenance scenario covered saving, the forecast after
Xray starts, browser reload, interval validation and disabling the schedule
on a narrow viewport. The isolated Debian WSL2 guest passed 17 targeted tests
and a transient systemd check for elapsed uptime and reset after restart.

On 2026-12-12 the operator approved daily restart times and a DIRECT
address selector for a shared MAC. The [maintenance decision](adr/0016-scheduled-proxy-maintenance.md)
records timezone and missed-slot behavior. The [LAN decision](adr/0014-gateway-coverage-and-device-policy.md)
records the explicit MAC/IPv4 selection and the scope of the exception.

Windows validation passed Ruff, Mypy, the production panel build, 246
Python tests with 86 skips, 11 Vitest tests and 13 Chrome Playwright
scenarios over loopback HTTPS. Debian WSL2 passed 19 targeted tests and
calendar checks for Vladivostok and daylight-saving transitions. Repeat
forwarding through the selected exception and scheduled service restart
on upgraded virtual guests.

## Stage 2 boundaries

Stage 2 selects Xray 26.11.9 and GeoAssets 202612012205, prepares the native
runtime and supports independent offline artifact changes. See
[installation and recovery](installation.md) and [verification](testing.md).
Systemd templates are staged. Service activation and subscription work enter
stage 3 after the native verification gate.

The independent stage 2 review recorded Windows static checks and Debian 13.8
AMD64 and ARM64 lifecycle results in [verification](testing.md#stage-2-independent-review-evidence).
Deploy from the protected Git checkout with a read-only Deploy Key and
manual revision approval as described in
[installation](installation.md#migrate-to-the-protected-git-checkout). The
operator reported Stage 2 acceptance on the physical ODROID-C2 at
`3fcada4`. The protected checkout and pull, initial and repeated installation,
Xray 26.11.9 ARM64, GeoIP and GeoSite 202612012205, checksums, unit verification,
synthetic Xray config validation, stable HWID and doctor all passed. Services
remained staged and unregistered in TEST. Stage 2 retains one verified
artifact predecessor.

## Stage 3 verification and transition

- The independent Stage 3 review passed the Debian 13.8 AMD64 and ARM64
  TEST scenarios. The [verification record](testing.md#independent-stage-3-verification)
  includes the upgrade and rollback from `3fcada4`. The operator reported
  successful ODROID-C2 acceptance at deployment revision
  `086f635a4cd2bbb39ad2cd8c15f9c2067849a2965889a64bd55f38498f8e9115`.
- The native TEST core shares the Stage 2 lock across config and artifact
  changes. Validate candidate configuration with the candidate bundle and
  check the local systemd service and listeners after restart. See
  [native-core](native-core.md).
- Validate the deployed subscription signals. Use a configurable cache limit
  up to 72 hours for ambiguous failure. Stop use of affected content on
  confirmed revocation. Discover compatible endpoints from the selected
  subscription and validate every effective dial path.
- Use sanitized profiles to place mandatory checks and local override rules
  ahead of original routing without changing the source. Start with domains,
  addresses and CIDRs. Keep profile-dependent PROXY resolution within the
  checked endpoint set. Verify later that DNS and IPv6 do not bypass the
  enforced policy in GATEWAY. See [local routing ADR](adr/0008-local-routing-overrides.md).

## Stage 4 live subscription trial

The operator reported that the first live feed refreshed successfully and
returned six profiles and five distinct endpoints. The first adapter rejected
a transport field before startup. The developer later relayed successful
activation of a real profile on the physical ODROID-C2, retention of the
existing HWID, and HTTPS requests through both the SOCKS5 and HTTP TEST
listeners. See the [loopback trial](native-core.md#continue-the-stage-4-odroid-trial).

On 2026-12-04, the operator reported successful DIRECT and PROXY requests on
the physical ODROID-C2 in TEST. PROXY used a different egress from DIRECT.
BLOCK rejected the test request while Xray stayed active. The temporary rule
cleanup initially encountered native lock contention. The operator then
reported successful deletion and an empty local rule list.

The operator verified application generation `dc9e354bd3c1956786bc23cc` on the
physical ODROID-C2 and ran the routing matrix through SOCKS5 and HTTP in TEST.
For both listeners, DIRECT matched the host egress and PROXY used a different
egress. While probing PROXY, the check observed an established Xray TCP socket
matching an admitted VPN endpoint in the verified generation's active
configuration. With BLOCK, both HTTPS requests failed during TLS setup and
Xray remained active. The temporary rule was removed and cleanup verified.

The operator compared the cached provider profile with the verified running
configuration in PROVIDER_PROFILE mode. All 12 provider rules matched in order
after the mandatory TEST block rule. The routing options, default outbound,
and balancer configuration with its enforced fallback also matched.

The operator then used a separate short-lived subscription in TEST. HTTPS
worked before expiry. The refresh controller recorded `expired`, Xray became
inactive, and both loopback listeners closed. Cleanup restored the working
profile. This completed the Stage 4 live acceptance on the physical ODROID-C2.
Confirmed-denial handling is covered by the focused synthetic tests. Live
provider DNS/address rotation remains follow-up coverage.

## Stage 5 single-client acceptance

The operator reported acceptance of `566cf9d` on the physical ODROID-C2
with ARM64 Armbian, Linux 6.18.65 and Xray 26.11.9. The isolated TCP and UDP
scenario passed interception, proxy loss, guard and rollback checks. One
iPhone used IPv4 GATEWAY in the LAN trial. With Xray stopped, the client
remained guarded before and after a physical reboot. Start restored
interception and Telegram connectivity.

The operator confirmed that DIRECT removed the `kvazar_stage5` nftables
table and IPv4 policy rule `10545`. Ordinary policy rules, the subscription
and the selected profile remained in place. The live acceptance covers one
IPv4 client. Port 53 was covered by the synthetic transport scenario.
See the [verification record](testing.md#operator-reported-stage-5-odroid-acceptance)
and [network design](networking.md#stage-5-single-client-slice).

Coverage of live DNS resolution, dual-stack interception, additional
clients and coexistence with other host firewalls remains separate from this
acceptance. Shared DHCP and primary router changes are outside the slice.

## Stage 6 and 7 management scope

The [web panel product scope](web-panel.md) is the functional baseline for API
and frontend work. The reviewed [Management API contract](management-api.md)
maps the full scope to native capabilities and verification gates. The Stage 6
candidate includes the native socket, durable operations, administrator
authentication and the gated P0 API. See [Stage 6 checks](testing.md#stage-6-management-api).
Combined Compose and GATEWAY uses the
[dedicated Docker profile](adr/0012-docker-and-gateway-coexistence.md).
Managed Compose startup and independent shutdown have an installed-service
[acceptance check](stage6-deployment-smoke.md#managed-web-reboot-and-independent-stop).

On ODROID at `e2761d2b`, the operator reported that the managed web service
started after reboot, login succeeded over trusted HTTPS, and authenticated
`/api/v1/status` reported TEST. With the web service stopped, Xray continued
to pass HTTPS through the SOCKS5 listener. The full Debian AMD64 and ARM64
deployment matrix remains pending for final Stage 6 acceptance.
See the [ODROID verification record](testing.md#operator-reported-stage-6-odroid-verification).

On 2026-12-05 the operator authorized Stage 7 implementation using the approved
[interaction design](stage7-design.md), [wireframes](stage7-wireframes.html),
[frontend handoff](stage7-handoff.md), [operator-state decisions](adr/0013-stage-7-operator-state-and-controls.md)
and the [Management API contract](management-api.md). The web image builds and
serves the React and TypeScript panel on the existing management origin. The
frontend covers the seven P0 areas, secure setup, diagnostics and recovery.
Availability for administration features follows the verified capability
baseline. Local Windows and isolated Debian AMD64 checks are recorded in
[Stage 7 verification](testing.md#stage-7-web-panel). Managed web deployment,
virtual client coverage and gated P1 acceptance remain open. See the
[backend gaps](stage7-integration-gaps.md).

On 2026-12-06, the panel redesign was verified from integrated `main`
at `04cf3bc` on Windows with Node.js 24 and Chrome against the loopback
HTTPS fixture. The production build, eight Vitest tests and six Playwright
scenarios passed. Browser checks covered Overview, Devices, Network and
Updates at 390 and 1440 CSS pixels, plus keyboard focus, a pending write,
a device refresh failure and confirmation dialogs. Installed deployment
acceptance remains open. The Updates page follows the
[host-managed update boundary](adr/0010-root-owned-git-deployment.md#managed-live-app-deployment).

The [panel address maintenance workflow](panel-address.md) supports a
hostname and a separate IPv4 HTTPS authority, a staged address change
and explicit CA rotation. The LAN DNS UI manages exact IPv4 mappings and
shows the panel's managed name. Local checks are recorded in
[testing](testing.md#panel-address-certificates-and-local-dns). The physical
ODROID rollout stays on 8443. Clean Compose installation and ARM64
verification remain open.

The [management listener configuration](panel-address.md#choose-the-listeners)
now supports HTTPS only, opt-in HTTP only, and both. Managed updates inherit
the current listeners. Real Nginx and Chromium verified all three modes and
the migration from an HSTS-cached HTTPS hostname to the advertised HTTP IPv4
URL on isolated Debian AMD64. [Verification details](testing.md#optional-lan-management-listeners)

## Next GATEWAY expansion

The LAN-routed IPv4 pilot supports inherited routing rules and per-device DIRECT for
clients that use the ODROID as their gateway. Router DHCP can advertise that
path through Option 3. Optional Kvazar DHCPv4 uses the same policy with an
explicit opt-in. The [two-device ODROID trial](lan-gateway-trial.md) remains
outside the release plan. Keep shared DHCP unchanged.

The panel now exposes LAN plans, forwarding evidence, device policies and
the optional DHCPv4 lifecycle through typed native operations. Browser
onboarding starts in TEST and continues through the Network wizard. The
[clean-host installer](installation.md#one-command-panel-setup-on-a-clean-host)
prepares the selected management listeners and the bootstrap token. Windows browser checks and
isolated Debian AMD64 checks verified the device-first flow, external DHCP
guidance, and the optional managed DHCPv4 lifecycle. Debian Compose accepted
the deployment model. Verify cold installation, elapsed time and installed
systemd transitions with real Docker on disposable Linux guests. See the
[verification record](testing.md#stage-7-lan-gateway-follow-up) and the
[LAN API handoff](lan-management-api.md).

The Network wizard can now prepare static IPv4 and `dnsmasq-base` on
Armbian with Netplan and systemd-networkd. It keeps router DHCP active until
the operator confirms management readback. A native watchdog handles
unconfirmed changes before and after reboot. Debian AMD64 checks verified
the state transitions, package inventory and Netplan generation. A Windows
browser check verified the panel sequence. Exercise real Netplan
apply, confirmation, reboot and rollback in an isolated ARM64 guest.
A live cutover requires a separate decision. See [guided preparation verification](testing.md#guided-dhcpv4-host-preparation).

Prioritize multi-client IPv4 and entire-network coverage with per-device
exceptions. Preserve TEST and the single-client enrollment. Plan native
policy and guard enforcement, then publish the verified Management API
capabilities for the panel. Wi-Fi-only and wired-only follow verified
classification and steering on the actual topology. Complete isolated
failure, DNS/IPv6 and rollback checks before requesting any shared DHCP or
live router changes. See the [coverage design](networking.md#multi-client-ipv4-and-network-coverage),
[ADR 0014](adr/0014-gateway-coverage-and-device-policy.md) and
[frontend handoff](stage7-handoff.md#planned-gateway-expansion).

## Potential technical problems

| Risk | Evidence to collect |
| --- | --- |
| DNS lookup differs from the Xray transport dial path | Capture actual destinations for approved, mixed, denied, changed, and chained endpoints including fallback and observatory. |
| Adapter changes inbound-dependent DNS, sniffing, or RU Direct rules | Compare ordered source/generated config and traffic outcomes with anonymized representative fixtures. |
| Crash during a switch or revocation | Fault-inject at each durable state transition, including reboots and Docker-independent recovery. |
| One Ethernet segment creates asymmetric routing or ICMP redirects | Trace a disposable client and the upstream route, then verify observed forwarding and return paths on the authorized lab. |
| Docker firewall or sysctls alter native forwarding | Exercise both start orders, rule priority conflicts, and rollback under the actual host firewall backend. |
| Resource and SD-card limits | Measure throughput, CPU, RAM and write rate with synthetic XHTTP and UDP traffic in VMs. Track thermal and SD effects separately. |
| Storage or kernel differences across architectures | Verify Xray/GeoAsset distribution, compiled-in and modular TPROXY features, filesystem ownership, and systemd sandboxing on each target. |

## Open decisions

| Confirm before | Decision or evidence needed |
| --- | --- |
| Expanded provider coverage | Verify representative GeoAsset categories and provider DNS/address rotation. Check which feeds expose stable profile identifiers. Require explicit selection if a refresh makes the current profile ambiguous. |
| Profile-driven LAN DNS | Test synthetic resolver policies and client UDP/TCP Option 6 behavior in VMs. Defer real provider checks to a separately authorized trial. Verify IPv6 and application-managed encrypted DNS separately. |
| Network-wide GATEWAY trial | Verify multi-client IPv4 and device exceptions in isolation, including first-hop guard on ODROID loss, DNS/IPv6 bypass controls, Docker coexistence and rollback. Verify the SNR or an independent managed boundary before changing the live LAN. |
| Wi-Fi-only or wired-only coverage | Verify authoritative segment membership, roaming and device moves, steering and independent guard behavior for both populations. |
| Stage 6 deployment acceptance | Complete the deployment matrix on Debian AMD64 and ARM64, including actual Compose socket UID mapping, trusted LAN HTTPS and authenticated status after reboot, native traffic during a managed web outage, and GATEWAY coexistence. |
| Stage 7 release acceptance | Verify the managed panel deployment over trusted LAN HTTPS, including enrolled virtual clients. Verify each P1 feature after its backend capability is published. |

## Requirements in tension

- Unsupported upstream fallbacks, observers and detours need an explicit
  compatibility review before activation. Keep subscription HTTPS validation
  separate from VPN destination validation.
- A stale healthy config can improve availability, while confirmed revocation
  requires immediate stop. Deployment evidence must distinguish ambiguous
  failure from authoritative denial. Use a bounded local lease for ambiguity.
- Keeping the SNR in charge of the shared LAN limits transparent DNS and IPv6
  coverage. On-link traffic and IPv6 Router Advertisements can bypass an
  IPv4-only gateway. Scope the first claim to verified enrolled-client traffic.
- Ordinary access in DIRECT and fail-closed behavior on proxy loss require
  different transitions. Keep DIRECT an explicit choice and verify what ordinary
  routing means for a client still configured to use the ODROID.
- The installer precedes working native services in the stage order. Stage 2
  can verify packaging and unit definitions. Operational service startup needs
  the stage 3 agent, an eligible profile, and the relevant native gates.
