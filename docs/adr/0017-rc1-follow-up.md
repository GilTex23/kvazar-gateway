# 0017. Unattended recovery and device observations after RC1

The operator approved the P0 recovery architecture and API additions,
implemented on `dev` at `6abfb6b`. [ADR 0018](0018-direct-stable-upgrade.md)
sets the direct RC1 to stable release path. SMTP and device work below
remain proposals. See the [field record](../roadmap.md#stage-8-handoff-from-v100-rc1)
and [P0 implementation contract](../rc2-p0-audit.md). ADR 0016 continues
to govern slot selection and subscription checkpoints.

## Recovery

Separate the operator's request to run from process health. A temporary
carrier or upstream failure can require stopping the process while keeping
the request pending. Use the existing native lock, stop fence and approved
generation checks. Retry with bounded backoff and recheck the route, guard,
profile approval and entitlement before starting. Confirm readiness and
interception before reopening protected traffic. Keep pause semantics intact.
An explicit Stop cancels pending recovery, including after reboot.

Treat missing carrier, missing address or route and temporary endpoint
resolver failures as pending prerequisites. Unknown approval errors,
revocation, conflicting ownership and unverifiable closure stop automatic
activation. Retry a confirmed exit or a second local readiness failure
under the same lock. Close admission on the first failure. Limit each
service to five starts per rolling 900 seconds, with delays of 30, 60,
120 and then 300 seconds. Charge before launch and conservatively carry
the budget across boot. Skip elapsed calendar slots, including during
recovery. Never silently select DIRECT.

The additive SQLite incident table is independent of launch authority.
For the RC1 guard fingerprint, a local DNS check temporarily permits only
loopback traffic from the enrolled address to its own port 53. Verify the
exact token-bound rule, remove it in cleanup and recognize it after a crash.
Use a random name under `.invalid` and an unsupported query type so Xray
answers locally on both transports. No external availability probe drives
restarts. Measure the additional nftables work in a 1 GiB ARM64 guest.
Physical timing remains an open risk.

## Host path and deployment

External DHCP uses the existing confirmed Netplan transaction without a
pool or DHCP package installation. Require persistent static IPv4 and live
readback, independent host DNS and the enrolled upstream before advertising
router options. A permanent lease alone is insufficient. Leave unsupported
hosts unchanged. Preserve managed DHCP settings and the independent
Netplan rollback timer.

## Watchdog ownership and SMTP delivery

The native refresh controller owns repair decisions. Its optional independent
systemd observer uses the same lock and requests only registered refresh
units. A disabled or masked timer is left to the administrator. The observer
has its own [reversible installation](../offline-recovery.md#independent-timer-observer)
because the RC1 updater requires identical managed unit templates. The
existing DHCP launcher exits UNAVAILABLE while waiting for LAN DNS, giving
the controller control of retries. A conflict blocks automatic relaunch.
Observe the web service separately. Neither Docker nor a browser is needed
for native recovery. No automatic reboot is authorized.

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
