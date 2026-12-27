# Stage 8 P0 audit and approved recovery design

This document preserves the original P0 audit and delivery assumptions.
[ADR 0018](adr/0018-direct-stable-upgrade.md) supersedes the original release
gates. Use the [direct upgrade checklist](release-candidate.md#direct-upgrade-gate)
for stable qualification. The filename is retained for existing links.

Review baseline is `dev` at `77e4b4c`. The agent, backend and systemd
templates match `v1.0.0-rc.1` at `65c8b76`. The installer and update
controller have changed. The operator approved P0 in [ADR 0017](adr/0017-rc1-follow-up.md).
The [current recovery contract](management-api.md#native-revisions-retries-and-recovery)
and [ADR 0016](adr/0016-scheduled-proxy-maintenance.md) remain in force.

## What the evidence establishes

The [field record](roadmap.md#p0-unattended-recovery) identifies two carrier
losses. Only the second coincided with the scheduled restart. Exit status
255 and an unverified guard do not identify the Xray failure or prove a
traffic leak. The following are reproducible controller failure paths.
Attribution to the board remains open.

| Injected condition | Observed on the baseline |
| --- | --- |
| Retain IPv4 and the expected default route, report UP without LOWER_UP and mark the route linkdown | `lan_interface()` accepts the link. Carrier loss alone need not cause a stop. |
| Fail the environment check while running, then restore it after 132 seconds | The journal loses the running generation. A fresh controller stays stopped. The same path clears an existing pause. |
| Fail readiness on both launches in a daily slot, with guard verification unavailable, then recover after 126 seconds | Two attempts occur in one tick. The tick fails and the next controller has no running intent. |
| Lose the process with a healthy environment | The next tick restores it. Combining process loss with a failed environment check loses intent. |
| Admit Stop during the scheduled launch | The fixture remains stopped across subsequent ticks and controller recreation. Preserve this behavior. |
| Supply a permanent-lifetime address without dynamic or DHCP route markers | `read_link()` reports dynamic false even with a self-referencing gateway and DNS. This shape alone cannot prove static configuration. |
| Return a dynamic lease with a valid upstream and only the host's address as DNS | The DHCP rollback readback accepts it. |

These were ad hoc Windows probes using temporary SQLite state, the
`Scenario` fixture in [management acceptance](../tests/unit/test_management_acceptance.py),
an injected clock and synthetic link rows. The model used a simulated
process and guard. It did not run Xray, change a link, or reproduce exit 255.

### Why recovery can stop

1. [The tick](../agent/kvazar_agent/management_cli.py) drains jobs, recovers
   artifacts, reconciles, refreshes a subscription and reconciles again
   with scheduling enabled. A single tick has multiple launch paths.
2. [Controller.reconcile](../agent/kvazar_agent/management.py) maps a failed
   environment or approval check to cleanup. A due restart calls restore
   twice immediately. Restore collapses fence, approval, launch and health
   errors into false. The final stop clears the generation and pending
   reload **before** verifying shutdown. Cleanup can also remove pause.
   The recovery flag requests further cleanup. It cannot authorize a launch.
3. The same loss is possible during staged refresh in `mutate()` and failed
   explicit Restart in `start()`. Artifact rollback already has a limited
   preserve-intent path. Extending that flag to all errors would conflate
   temporary failures, policy denial and a superseding Stop.
4. [Gateway protection](../agent/kvazar_agent/gateway.py) combines the owned
   nftables table, admission, environment and routes in one observation.
   Losing a default route can yield UNVERIFIED even after closing admission.
   [Runtime](../agent/kvazar_agent/runtime.py) checks PID stability and
   sockets. Startup checks LAN DNS bindings when configured. Steady-state
   readiness omits LAN DNS and neither check verifies a DNS answer.
5. The [timer](../deploy/systemd/kvazar-gateway-refresh.timer) runs 30 seconds
   after service completion with 5 seconds of accuracy. The service timeout
   is 180 seconds. The API is socket activated. Neither establishes that a
   recent tick completed. [DHCP](../deploy/systemd/kvazar-gateway-dhcpv4.service)
   separately forces a retry every 10 seconds on TEMPFAIL without a start
   limit. Other failures such as a failed preflight lack that retry path.
6. [Host preparation](../agent/kvazar_agent/netplan_host.py) requires pool
   values and can install dnsmasq. The [external DHCP instructions](../frontend/src/network.tsx)
   expose Options 3 and 6 without evidence of host independence.
   `network.get` currently returns unobserved host resolvers.

## Recovery contract

Keep the existing native controller as the only decision maker. Reuse
the native lock, SQLite stop fence, committed generation and reload
checkpoint. Separate **quiesce**, **cancel intent** and **observe health**.
The existing generation remains the sole committed run request for RC1
compatibility. Never derive it from a retry record or a last-good file.

| Condition | Action |
| --- | --- |
| Stop or confirmed DIRECT barrier | Invalidate outstanding retry work at admission through the existing fence. Recheck before launch, opening admission and commit. Complete the queued operation first. |
| Failed first Start, revoked or expired authorization, invalid profile, denied destination, unapproved generation | Keep admission closed, cancel unusable intent and require explicit Start after correction. A committed refresh can change generation only through the existing approval checkpoint. |
| Missing carrier, temporarily absent expected route or unavailable host resolver | Close protected admission. Preserve previously committed intent and pause. Wait for fresh local evidence without spending launch attempts. A different upstream or self-reference requires correction. |
| Inactive Xray or sustained local readiness failure | Quiesce safely, then attempt one approved recovery when eligible. Preserve the paused configuration. Keep a healthy DHCP process and its leases. |
| Unknown approval failure, conflicting ownership or unverifiable protection | Fail closed, expose NEEDS_OPERATOR and continue observation. Never interpret raw exception strings as permission to retry. |
| Failed external probe, missing web stack or maintenance in progress | Report separately. Suppress preventive work and competing repairs during maintenance. Continue to honor Stop and authorization loss. |

Use typed local observations for link, address, upstream, host resolver,
owned guard closure, policy routes, forwarding, process state, listener
readiness and LAN DNS. Distinguish a missing prerequisite from a conflicting
configuration. If the worker cannot distinguish denial from a transient
error, fail closed. Keep subscription HTTPS independent of VPN endpoint
approval. Revalidate every effective dial path before activation.

For GATEWAY, verify the closed guard independently of route availability.
Recheck the current fence, enrollment, approval and entitlement before
launch. Verify stable PID, local listeners and transparent TCP/UDP sockets.
Test a deterministic local DNS answer over both protocols when configured,
using a local path that works with client admission closed. Recheck before
opening and verify interception immediately afterwards. Close on failure.
Preserve only explicit per-device DIRECT exceptions. TEST needs no LAN
enrollment. A pause still needs the approved paused Xray and LAN DNS.

### Timing and supervision

- Close unsafe admission immediately. Require two consecutive bad samples
  for a running but unready process before restarting it. Confirmed process
  exit can use the next eligible tick. A single external failure never counts.
- Allow one automatic launch per tick across both reconciliation passes,
  refresh and scheduling. Use minimum delays of 30, 60, 120 and 300 seconds,
  capped at 300 seconds. Limit automatic recovery to five starts per rolling
  15 minutes per service. At the limit, surface the incident, keep checking
  and resume only when budget returns. Hard denials never resume on timeout.
  Measure these defaults on ARM64. Do not sleep under the lock.
- Claim each daily slot at most once using the existing calendar. Do not
  replay skipped maintenance after an outage or lose the high-water mark
  on an identical save. Keep interval scheduling and pause semantics intact.
- Keep a bounded, private incident record keyed to the fence and generation.
  Persist transitions and launch timestamps, keep heartbeat data in the
  private runtime directory under `/run`, and avoid per-tick SD writes.
  Use monotonic time within a boot and conservative budget reconstruction
  after reboot or clock rollback. Recheck the journal before any retry.
- Use a separate systemd observer for missed ticks. Check last start and
  completion, active job, lock contention and maintenance. Distinguish an
  overdue idle timer from a running check within its 180-second timeout.
  Only request the existing controller through its owned timer or service
  after verifying registration and maintenance state. Never start Xray
  directly, touch Netplan rollback, or reboot. A disabled or masked timer
  needs an explicit policy before automatic reactivation.
- Bring DHCP TEMPFAIL under the same retry budget. For the unchanged RC1
  template, return a distinct non-restarting exit status from
  the native DHCP launcher when waiting for DNS. Let the controller
  reschedule only after DNS readiness. Require enabled intent,
  matching settings, verified enrollment and guard, DNS when advertised,
  no competing server and an owned UDP 67 listener after start. Treat a
  conflict as operator action. Test boot ordering and expired leases.

## Approved API additions

Keep existing fields and write receipts. Use the existing observation
envelope and explicit unavailable values. Keep volatile health samples out
of the configuration revision. Exclude raw worker errors, logs and identifiers.

| Native and HTTP surface | Addition |
| --- | --- |
| `status.get` / `GET /api/v1/status` | `recovery` with phase, component, safe reason code, interruption start, attempts, next retry, last completion, recovery time and outcome. Distinguish requested pause from effective pause. Expose the same summary in native CLI status. |
| `network.get` / `GET /api/v1/network` | `host_path` with interface, address source, upstream, host DNS, dependencies, verification time, cutover eligibility and blocking reason codes. Keep client DNS separate. |
| `network.prepare` and `network.apply` | Add a host-only external DHCP variant to the existing plan/apply flow. Reuse revision, expiry, explicit confirmation, readback and timed rollback. Preserve existing managed DHCP requests. |

Recovery phases are `IDLE`, `WAIT_NETWORK`, `BACKOFF`, `VERIFYING`,
`READY` and `NEEDS_OPERATOR`. Keep the last interruption and its outcome
visible after READY. An unknown timestamp or missing observation stays
unavailable. The panel must distinguish an old completion from a live check.

Verify effective Netplan/networkd DHCP settings alongside live address,
route and resolver evidence, including permanent leases and self-reference.
Unknown evidence blocks cutover guidance. Keep the management IPv4 and
require a verified independent upstream and DNS. Never guess a replacement
from a broken lease. External preparation must neither require a pool nor
install or enable dnsmasq. Withhold Options 3 and 6 until confirmed readback.
Before reverting the host to DHCP, require restoration of router options
and check the new lease, upstream and independent DNS. Leave unsupported
hosts unchanged.

## Original delivery order and release gates

See the [release checklist](release-candidate.md) for completed local checks and remaining evidence.

1. Commit deterministic regression tests for the two failure paths first.
   Add loss before, during and after a slot, slow boot, repeated flaps, early
   exit, Stop at each boundary, pause, revoked approval, duplicate schedule
   saves, interrupted refresh and artifact rollback. Test both clean TEST
   and enrolled GATEWAY. Establish the RC1 packaging fixture in this step.
2. Review the recovery contract. Split quiescence from cancellation and
   add typed preflight, one recovery decision per tick and bounded retries.
   Verify crash consistency around every persistent transition.
3. Add service checks and independent missed-tick detection. Exercise timer
   stop, stalled probes, competing maintenance, DNS loss, DHCP conflict and
   Docker downtime. Test watchdog installation and removal on rollback.
4. Add host-path evidence and external preparation. After architecture and
   API agreement, expose recovery and gate cutover instructions in the panel.
   Include an offline guide for both DHCP modes and complete host loss.
   Leave the unified wizard, SMTP and device history for P1.
5. Use disposable Linux namespaces with real Xray and dnsmasq and two
   clients. Measure protected and DIRECT egress during failure and recovery,
   DNS over UDP/TCP, retained and new leases, management reachability,
   downtime, attempts and last safe reason. Repeat renewal, reboot and
   rollback with external DHCP. Verify real systemd and Compose lifecycle
   separately, then repeat on isolated ARM64 with 1 GiB. Live trials need
   separate authorization. Keep the [release checklist](release-candidate.md)
   open until evidence exists for the candidate revision.

### RC1 upgrade constraint

Test the **installed RC1 controller** against a disposable protected main
history containing the reviewed full target commit. RC1 cannot select a
dev-only commit or a prerelease tag through stable. Its `update_source.py`
checks known file digests including `management_journal.py`, `operations.py`
and `model.py`. Its `native.py` stages a fixed module inventory and enforces
a 128 KiB Python input limit. Its `update_runtime.stage_native()` requires
identical existing unit templates. A new module or observer unit in the
checkout alone will not reach that installation.

Prefer a directly updatable recovery core within the RC1 inventory. Verify
the actual staged files and rollback with live synthetic Xray and DHCP.
Use a separate, reversible [administrator installation step](offline-recovery.md#independent-timer-observer)
for an independent observer if the existing updater cannot deploy it.
Require explicit evidence of observer coverage after upgrade and safe
removal or inert behavior on rollback. If a checked format must change,
test rejection before switching and the documented [controller refresh](installation.md#refresh-the-installed-update-controller)
path separately. A controller refresh alone does not relax template checks.
Do not claim a one-step upgrade until this is proven.
