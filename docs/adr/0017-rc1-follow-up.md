# 0017. Unattended recovery and device observations after RC1

Status is proposed. The [Stage 8 handoff](../roadmap.md#stage-8-handoff-from-v100-rc1)
records the field evidence and acceptance work. This proposal keeps the
existing [maintenance rules](0016-scheduled-proxy-maintenance.md) in force
until an explicit review.

## Recovery

Separate the operator's request to run from process health. A temporary
carrier or upstream failure can require stopping the process while keeping
the request pending. Use the existing native lock, stop fence and approved
generation checks. Retry with bounded backoff and recheck the route, guard,
profile approval and entitlement before starting. Confirm readiness and
interception before reopening protected traffic. Keep pause semantics intact.
An explicit Stop cancels pending recovery, including after reboot.

Review which errors are transient, retry timing and when to require
administrator action. Never retry by silently selecting DIRECT, accepting
an unverified configuration or replaying a consumed schedule slot. A generic
systemd restart policy alone cannot enforce the approval checks.

## Watchdog ownership and SMTP delivery

Propose one native owner for recovery decisions. A systemd check may detect
a stalled controller but must respect the same lock, stop fence and schedule.
Review readiness thresholds, retry budgets and maintenance suppression.
Keep the existing Netplan rollback path independent of this controller.

Propose a separate unprivileged delivery worker with a bounded local queue.
Review service ownership and the typed settings, test and status operations
before implementation. Neither the browser nor Docker should be required
for recovery or alert delivery. Mail failure must never hold the native lock.

Require authenticated administrator access over trusted HTTPS for SMTP
setup. Verify server certificates and prohibit plaintext fallback. Accept
credentials only on write and expose only whether a secret is configured.
Keep secrets out of logs, receipts, backups and exports. Review permitted
relay destinations, DNS resolution and timeouts. Restrict test sends to
configured recipients and rate-limit them. Use fixed templates with safe
event categories. Exclude client identifiers, subscription data and raw logs.

## Device identity and accounting

Reuse the existing interface and MAC identity for observations. Keep aliases
separate from untrusted names and policy decisions. A changed MAC may create
a new identity. Review retention and user-controlled deletion before storing
history. Keep missing names and unavailable counters explicit in the API.

Evaluate native counters at a single suitable point per direction against
known transfers. Establish how to count replies from transparent proxies
and handle unassigned bytes before promising totals. Record aggregate
byte deltas, time buckets and coverage gaps locally. Avoid payloads, domains,
destination histories and per-packet writes. Batch persistence and set
storage and retention limits based on ARM64 measurements. The web service
must remain unprivileged and optional for forwarding and recovery.

Review the sampling interval, reset detection, time zone, retention budget,
schema migration and rollback. Agree on typed native operations and API
responses for aliases, usage ranges and recovery status before UI work.
