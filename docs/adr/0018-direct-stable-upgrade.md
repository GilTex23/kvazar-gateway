# 0018. Direct managed upgrade from RC1 to stable 1.0.0

**Status** Accepted. Controller migration verified in minimal VMs.
Installed service verification remains open.

## Decision

Develop on `dev`. Preserve `v1.0.0-rc.1` at `65c8b76`. The next release
and tag are `v1.0.0`. There will be no further candidate releases or tags.
Only the owner commits, tags, signs and publishes. The primary Orange Pi
Zero 3 stays on RC1 until the owner returns and applies stable after
publication. No intermediate hardware trials are planned.

Require an in-place, coordinated native and web upgrade from a managed
RC1 installation through `stable` with the original controller. Preserve
configuration without reinstalling the OS, resetting the panel, restoring
a backup, installing a bridge build or first refreshing the controller.
Exercise rollback and reapplication on the same persistent state. Retain
all local, integration, regression, virtual and hosted checks. Record
[hardware risks](../release-candidate.md#hardware-only-risks) separately.

This replaces the candidate sequence in [0017](0017-rc1-follow-up.md)
and the prepublication physical gates in [0015](0015-release-monitoring-geoassets-and-server-controls.md)
and [0016](0016-scheduled-proxy-maintenance.md). The general deployment
rules in [0010](0010-root-owned-git-deployment.md) still apply. The older
ODROID controller refresh procedure covers a different transition.

## Audit of the RC1 controller

Read the following paths **at the RC1 tag**. A checkout of the target
cannot change the code that admits the first update.

1. `scripts/kvazar-gateway.sh` runs `update` and `rollback` from
   `/opt/kvazar-gateway-runtime/update-controller`. Adoption installs this
   copy and saves the origin, channel, CA, optional SSH configuration and
   baseline digests. An app switch leaves the controller in place. The
   installed app revision alone cannot establish controller provenance.
2. `scripts/kvazar_install/update_source.py` fetches protected `main` and
   version tags from the configured Git origin. Automatic `stable` selects
   the highest `vMAJOR.MINOR.PATCH` reachable from that branch. Prereleases
   are skipped. No eligible tag fails resolution. `managed_update.py`
   requires the same Git object format and a fast-forward from the recorded
   installation. Preserve RC1 ancestry on the same trusted origin. A fresh
   history or a tag only on `dev` breaks the path. Git transport and origin
   protection govern this operation. The signed distribution archive has
   its own verification process.
3. RC1 defaults to `main` and accepts `stable` at installation or adoption.
   Its CLI lacks `--show-channel` and `--set-channel`. Verify the saved
   channel locally without printing the settings file. The board's actual
   settings are unknown. Use the channel operation below. An explicit
   ref would bypass automatic selection and its fast-forward check.
4. `update --check` resolves a revision and records it. `update` resolves
   again, then checks the archived sources against the **saved** baseline.
   Keep the approved origin and release refs stable across both calls.
   The five guarded files are `model.py`, `operations.py` and
   `management_journal.py` under `agent/kvazar_agent`, plus `backend/auth.py`
   and `backend/requirements.txt`. Only RC1's existing reviewed digest
   combinations are accepted when these differ.
5. `native.py` copies a fixed list into the Python 3.13 environment.
   Limits are 128 KiB per site-packages input and 64 KiB per other input.
   `update_runtime.py` checks installed systemd and tmpfiles templates,
   the web unit, listener endpoints and normalized Compose layout. It
   builds the backend and pulls Nginx during staging. Check available
   space and memory with both releases and images retained. A new source
   module, dependency or service in the target can be missing at runtime
   even when the checkout works.
6. Under deployment, native and web locks, the switch checks selections,
   pending native work and host preparation, service health and exact
   reproduction of the running Xray configuration. GATEWAY requires
   active interception and forwarding. A stopped or degraded GATEWAY
   must be refused safely. Only management services cycle. A durable
   pending record precedes activation. Failure triggers restoration.
   An interrupted switch requires a subsequent `update` or `rollback`
   to recover the recorded pair. A recovery result ends that invocation.
7. Rollback uses local releases and images. It also checks gateway health
   and candidate configuration. It restores code selections without
   rewinding databases, host networking, leases or independent Xray and
   GeoAssets selections. Verify old readers and writers **after** new
   writes and reboot. For example, P0 creates `service_recovery` outside
   the fingerprinted journal module. Digest equality cannot prove that
   delayed retries, Stop or pause survive a round trip.

## Administrator operation

The [one-shot helper](../../scripts/migrate_rc1.py) runs from the reviewed
release source under isolated Python. It reads the separately installed
controller. Pin the aggregate SHA-256 of the 36 Python files copied by
RC1. In sorted relative path order, hash each UTF-8 path, a zero byte and
the binary SHA-256 of its content. Check before import and under the
deployment lock. Reject other inventories. This assumes the existing
protected host and controller directories remain under root control.

- `status` returns only channel, installed revision and pending state.
- `prepare` resolves automatic `stable` with the saved origin and SSH
  settings. Require the exact owner-approved revision, the same commit
  at `v1.0.0` and RC1 ancestry. For `main`, save a private undo receipt
  with the expected settings digest before atomically saving the channel.
  For `stable`, repeat verification without writing either file. Preserve
  the paired selections, previous release and baseline.
- `apply` invokes the original controller's no-ref update under the same
  lock. For this invocation only, wrap its resolver in memory to verify
  the selected tag and revision in the very clone used for staging.
  This closes the race between a prior check and a changed ref. Leave the
  controller files unchanged. Keep all original preflight, journaling,
  restoration and offline rollback behavior.
- `restore-main` is a separate offline channel undo on RC1. Require the
  matching receipt and unchanged settings. Reject mutations on a pending
  deployment. Use stock `rollback` to recover the pair first.

See the [operator procedure](../installation.md#direct-rc1-upgrade-through-stable)
and [VM tests](../testing.md#direct-rc1-upgrade).

## Consequences for implementation

Keep the upgrade functional with the RC1 inventory. Test imports and
behavior from staged files on every change. Prefer additive, idempotent
storage with safe defaults for missing data. Review the downgrade effect
of each new setting and prevent stale actions after reapplication. Block
incompatible changes until a compatible design is demonstrated.

The optional [timer observer](../offline-recovery.md#independent-timer-observer)
requires separate reversible registration from matching verified source
after upgrade. Test native recovery without it. Resolve how to deliver
the proposed SMTP worker before accepting its service or API design.
Neither optional feature may become a prerequisite for the migration.
See the [acceptance matrix](../release-candidate.md#direct-upgrade-gate)
and [implementation order](../roadmap.md#work-remaining-for-100).
