# 0016. Scheduled proxy maintenance

Stage 8 uses the installed native refresh timer for preventive Xray
restarts and for applying approved subscription changes. The timer works
with the same native lock and management stop fence as operator operations.
Systemd's monotonic start timestamp measures the life of the active Xray
process. Applying a subscription change starts a fresh interval.

On 2026-12-11 the operator approved managing the restart interval from
Overview through the typed Management API. The native journal stores the
setting and its write receipt atomically. Until the first save, the agent
uses the value from the protected host file. An explicit zero takes
precedence over that file and disables preventive restarts.

The operator approved daily restart times in addition to the prior interval
compatibility path. The native journal stores the IANA timezone, the daily
local times and the last consumed slot. The controller claims a slot before
restarting. A tick can use a slot up to five minutes late while Xray has
been running since before the slot. A nonexistent local time is skipped
and a repeated local time uses its first occurrence. Saving a new schedule
considers future slots. The protected TOML interval and older API requests
remain supported.

If a due subscription changes the approved effective configuration while
the proxy is running, the controller records the candidate generation, the
staged worker snapshot identity, and the stop fence in the native journal.
It closes admission and stops Xray before committing the new snapshot. The
controller starts the candidate only when fresh approval matches the record
and promotes the generation after verified readiness. The pause setting
continues to inform candidate generation. An interruption before the worker
commit allows recovery of the previous generation if it still passes
approval. After commit, recovery requires the configuration approved by the
committed snapshot. An unusable refreshed selection or failed activation
leaves the proxy stopped, with GATEWAY guarded.

The extra SQLite table is additive. Its records contain only snapshot and
generation identities plus the numeric stop fence. Older releases can use the
existing journal tables after rollback and apply their usual approved
generation checks.

Verify connection interruption and recovery in TEST and GATEWAY on
virtual guests. [ADR 0018](0018-direct-stable-upgrade.md) moves physical
observations outside the 1.0.0 publication gates.
