# 0015. Release monitoring, GeoAssets, and server controls

Status: accepted for 1.0.0 implementation on 2026-12-08. Physical verification
remains open.

The Management API process owns the host sampler and its 180-point RAM ring.
One process samples every five seconds, independently of browser activity.
Monitoring reads a snapshot of the ring. It never uses browser activity to
advance the sampling baseline. The sampler reads procfs, sysfs and filesystem
capacity and makes zero periodic writes. Reboot or API restart clears history.
An elapsed gap, unavailable counters, and interface identity or counter
changes break chart lines. A sample older than ten seconds is stale.

GeoIP and GeoSite come from one stable Loyalsoldier/v2ray-rules-dat tag. The
checker requires pinned tag URLs, GitHub asset digests and the corresponding
publisher checksum attachments. The installed refresh timer starts a bounded,
deduplicated systemd oneshot when the daily check is due. Download into the
private volatile directory before acquiring the native operation lock for
activation. Activation validates the active configuration, switches one
bundle selector, checks readiness, and restores the verified predecessor if
health fails. The selected Xray artifact is carried forward. The existing
manual artifact paths and managed app update workflow stay independent.

Server tests accept a subscription ID, at most eight endpoint IDs, and a
method. Native code reads eligible catalog entries, validates and pins
effective destinations, and runs no more than two probes concurrently with
a four-second per-probe deadline. ICMP and TCP measure the admitted peer.
TCP is unavailable for H3-only transport. HTTPS HEAD and GET use the native
probe URL, which must be HTTPS, and a private, fixed-destination Unix listener
in an unprivileged, temporary Xray process. The check connects to a validated
numeric address, verifies TLS for the configured hostname, measures through
the first successful HTTP status line, and follows no redirects. Probe
results are bounded in RAM. Measurements do not feed automatic selection.
Unsupported transports and detours have an explicit outcome.

The catalog exposes two explicit selection operations through one typed
switch endpoint. Applying a provider profile preserves its provider routing
and balancers. Selecting an endpoint within a profile applies manual mode.
Leaving Gateway Auto requires confirmation. The native transaction validates
the candidate before closing admission, then stops, starts, and verifies the
proxy before commit. Recovery prefers the last verified selection and closes
admission if it cannot restore it. A stopped proxy stays stopped. The pause
intent informs the candidate configuration and remains in effect across a
verified switch or successful recovery.

The existing managed updater fingerprints the worker and journal sources.
This release adds reviewed compatible digests for those files. The refresh procedure
applies to older controllers that lack these digests. RC1 already carries
them. Wait for native operations to finish before managed update or
rollback. The shipped service and tmpfiles templates stay byte-compatible.

[ADR 0018](0018-direct-stable-upgrade.md) supersedes the earlier hardware
gates. Run resource, synthetic transport, reboot, DHCP and installed Compose
checks in VMs. Track real provider and physical behavior separately.
