# Kvazar Gateway v1.0.0 release checklist

The next release after `v1.0.0-rc.1` is `v1.0.0` through `stable`.
Develop on `dev`. No intermediate releases, tags or hardware trials.
Only the owner commits, signs, tags, publishes and upgrades the primary
Orange Pi. See [ADR 0018](adr/0018-direct-stable-upgrade.md).

Record the revision, environment, commands, results, skips and remaining
gaps for each run. Historical passes below describe their original
snapshots. Repeat the full matrix on the exact release revision. A failed
direct upgrade or configuration comparison blocks publication.

## Direct upgrade gate

Run in isolated Linux VMs with synthetic data. Use a disposable origin
representing the reviewed `main` history and final stable ref. Keep all
test refs outside the project and its remotes. Never require a public
tag to run prepublication tests.

- [ ] Install the **tagged RC1** native and managed web stack, including
  its original controller. Capture the saved channel, origin continuity,
  object format, installed revision, format baseline and paired selectors
  privately. Cover `stable` and the original `main` default separately.
  Verify the channel-only path for the latter before proceeding. No app
  update, reinstall, readoption or controller refresh may bridge the gap.
- [ ] Verify missing stable tags, prereleases, higher off-main tags,
  divergent history, object-format mismatch and failed transport. Check
  HTTPS and pinned SSH. Validate selection of the highest eligible tag.
  Reject wrong targets before switching. Cover a changed target between
  check and update in the release procedure.
- [ ] Follow the [RC1 procedure](installation.md#direct-rc1-upgrade-through-stable).
  Exercise `sudo kvazar-gateway update --check` and the helper's guarded
  `apply`. Repeat the stock no-ref `update` in a controlled VM.
  Require the reviewed `v1.0.0` revision in both results. A check alone
  does not stage files. Verify installed imports and the active API,
  panel and gateway. Repeat the update and expect `up_to_date`.
- [ ] Run clean TEST, stopped TEST and enrolled, forwarding GATEWAY
  cases with external and managed DHCP. Include active pause and device
  exceptions. Refuse unsafe GATEWAY, pending native work or unconfirmed
  host changes without opening admission or losing Stop intent.
- [ ] Exercise low disk, failed build or pull, unavailable images,
  incompatible digests, missing imports, template/layout drift and a
  changed Xray plan. Verify preflight rejection where supported. Block
  any incompatible package in CI even if RC1 would stage it.
- [ ] Fail panel and gateway checks during activation. Interrupt after
  the pending record, between selectors and before final persistence.
  Reboot and verify automatic restoration on handled failure or explicit
  recovery on the next `rollback` or `update`. A pending `--check` must
  refuse. Retain the journal if recovery cannot be verified. Confirm the
  restored pair and a clear journal before a separate retry.
- [ ] After new writes and a reboot, disconnect the Git origin, run
  `sudo kvazar-gateway rollback` with the saved images and exercise RC1
  reads and writes. Reconnect and reapply through `stable`. Test optional
  observer absence, installation, removal and inert behavior on RC1.
- [ ] Repeat on AMD64 and ARM64, including a 1 GiB ARM64 QEMU guest with
  real systemd, Compose, Xray, dnsmasq and virtual clients. Measure
  management downtime, client loss, peak RAM, CPU and disk use including
  staging and rollback images. Keep resource and timing evidence per guest.

### Configuration comparison

Compare before update, after switch, after reboot, after rollback and
after reapplication. Track deliberate edits separately. Use private
synthetic fixtures and report only pass/fail and safe counts or timings.

| Area | Evidence required |
| --- | --- |
| Native state | Subscription identity and subscriptions, profile and endpoint selection, routing overrides, device exceptions, local DNS, schedule, consumed slots, run, pause and Stop intent remain consistent. No duplicate retries or unexpected DIRECT. |
| LAN and DHCP | Same mode, enrollment, guard, host address, route, DNS, DHCP ownership, pool, reservations and lease continuity. Check existing and new clients, Options 3 and 6, UDP/TCP DNS and protected and DIRECT egress. |
| Running services | During a healthy live switch, retain Xray and managed DHCP PIDs, verified configuration and forwarding. After reboot check readiness and behavior afresh. Keep independently selected Xray and GeoAssets versions unchanged by app operations. |
| Management | Retain administrator login without bootstrap, web database, listener addresses and ports, TLS trust and panel name. Exercise authenticated reads and writes over supported listeners. Verify Compose volumes and socket access. |
| Deployment | Match the reviewed revision, native and web pair, predecessor and local images, controller, channel and trusted source settings. Verify no unfinished transaction. Exercise old readers with additive tables and new readers after RC1 edits. |

## RC1 compatibility audit

At `6abfb6b` on Windows, local `main` and `v1.0.0-rc.1` both resolved
to `65c8b76`, an ancestor of `dev` in a SHA-1 repository. RC1 was the
only local tag. No stable publication or remote history was verified.

- In Ubuntu 26.04 AMD64 WSL, Python 3.14.4, UID 1000, an offline probe
  loaded RC1 modules from a Git archive and used the fixture UID for
  ownership. Both trees passed the RC1 input checks (39 files). Five
  format digests, 14 native templates and the web unit matched. The
  largest input, `management.py`, used 118,325 of 131,072 bytes.
  With simulated Git refs and real local ancestry, the RC1 resolver
  rejected a set with no eligible stable release and selected the highest
  eligible stable revision when present. This covered resolution only.
- Four fresh Python processes opened one disposable SQLite journal in
  sequence (RC1, `6abfb6b`, RC1, `6abfb6b`). RC1's maintenance interval
  survived the new recovery table. RC1 then changed the interval and
  admitted Stop. The new code read the edit and ignored the stale Xray
  incident after the fence advanced. SQLite integrity passed at every step.
  This tested journal access without executing jobs or switching services.
- On the same WSL host, targeted `test_managed_update.py` and
  `test_update_https.py` ran with pytest 9.2.0. 28 passed, two port 443
  cases skipped and the temporary Git commit/tag test was deselected.
  The Windows Argon2 extension could not load in Linux, so the separate
  release-candidate unit suite ran on Windows Python 3.14.4. Seven passed,
  one POSIX-only restore skipped and the temporary signer/commit fixture
  was deselected. All 12 Windows repository tests passed. Keep the
  skipped and deselected cases in the full release matrix.
- The original staging fixture exercised explicit SHA staging and
  rejection of prereleases only. The new tests below replace it.

## Direct migration development evidence

The migration scenarios used RC1 `65c8b76` as the baseline and a synthetic `v1.0.0`
ref pointing to `6abfb6b` inside disposable repositories. The helper
and tests came from the working tree. These results qualify the development
snapshot only. See [reproduction](testing.md#direct-rc1-upgrade).

| Environment | Result |
| --- | --- |
| Minimal Debian 13 AMD64 and ARM64, QEMU 10.2.1 TCG, 1 GiB each, Linux 6.12.117, Python 3.13.5 | Both guests passed the [controller scenario](../tests/integration/rc1_upgrade.py). Real Git, RC1 controller copy, venv creation, imports, paired selectors and SQLite were exercised. Competing lock acquisition, missing or unexpected stable targets and a moved tag were refused. Injected panel failure restored RC1. An interruption between selectors retained its journal through a failed recovery and recovered on retry. Repeat update, disconnected rollback and reapplication passed. |
| Same guests, separate loopback OpenSSH check | With ephemeral SSH keys, pinned host key and fixture selectors, both passed the actual administrator CLI `status`, `prepare`, installed RC1 `update --check` and `restore-main`. Both reported the approved revision and returned to `main`. No external network adapter was attached. |
| Ubuntu 26.04 AMD64 WSL, UID 1000 | Rootless controller scenario passed with Python 3.13.5. With Python 3.14.4 the managed update and HTTPS suites passed 39 tests, with two skips for binding port 443. |

In a separate [Stage 5 run](testing.md#controller-under-live-synthetic-traffic)
on Ubuntu 26.04 AMD64 WSL with private mount and network namespaces,
Python 3.13.5, Xray 26.11.9, nftables 1.1.6 and dnsmasq 2.92, the
RC1 migration passed ten live health checks. Xray and DHCP PIDs and
leases remained unchanged. Protected and DIRECT TCP/UDP egress and
local UDP/TCP DNS passed at each sample. A subsequent lease advertised
the expected Options 3 and 6. The full scenario passed through guarded
Stop, boot guard and cleanup. Link recovery took 4.5 seconds normally
and 33.8 seconds with an injected scheduled start failure. These are
fixture timings. The live supervisor supplied health observations to
the separate deployment fixture. Systemd and Compose were still simulated.

The isolated Linux regression on Ubuntu 26.04 AMD64 WSL used Python
3.13.5, pinned requirements and Nginx 1.28.3. All 376 pytest tests passed
as root on a temporary Linux filesystem in private mount and network
namespaces. A rootless pass had 368 passes and eight platform skips.

The controller scenario preserved synthetic native subscription and profile
settings, routing overrides, DNS records, pause intent, DHCP settings and
lease bytes. It checked the restart interval and consumed slot, writes
from RC1 after rollback and rejection of a stale retry after Stop admission.
The offline run injected systemd, image and gateway checks, web staging
and health.
The interruption was an exception, without a guest power cycle.
Reported synthetic PIDs and switch timings cannot establish continuity
or performance. The [installed stack scenario](../tests/integration/rc1_installed.py)
still requires provisioned guests. Hosted CI and final revision checks
remain open.

## P0 local evidence

The following checks used the working tree based on `77e4b4c`. They are
local development evidence. Repeat on the reviewed release commit.

| Environment | Result |
| --- | --- |
| Windows, Python 3.14.4 | Ruff lint and format, strict Mypy and targeted recovery and management tests passed. The root-owned observer installation test requires Linux. |
| Windows, Node 24.15.0, Playwright | Production build and 11 Vitest tests passed. All 14 HTTPS fixture scenarios passed in each of Chrome and WebKit, including overdue checks, retained pause, the external host plan and withheld cutover advice. |
| Ubuntu 26.04 AMD64 in WSL, Python 3.13.11, Nginx 1.28.3 | All 366 pytest tests passed in a disposable Linux filesystem and isolated network with loopback. Includes synthetic root ownership, injected systemd install and removal, observer clock tests, Netplan confirmation, interruption, permanent leases, self-DNS and restore. |
| Same WSL, separate mount and network namespaces, Python 3.14, Xray 26.11.9, nftables 1.1.6 and dnsmasq 2.92 | Full Stage 5 scenario passed with two clients, protected and DIRECT egress, UDP/TCP DNS, synthetic LAN management reachability, guarded Stop, boot guard and cleanup. An existing lease and PID survived the link flap. A fresh lease used Kvazar Options 3 and 6. Killing the DHCP process separately led to a new PID and working lease with Xray unchanged. |
| Same WSL, Python 3.13.11, temporary Git main and native stores | Original RC1 staging fixture used unmodified installer modules from the RC1 tag, selected a full SHA, rejected prereleases through stable, checked format digests and unit templates, staged both venvs and verified imports after selection and rollback. UID 1000 replaced the fixture owner. The two observer units passed `systemd-analyze verify` with a temporary executable path. |

A dry run of `scripts/release.py build` on a disposable working-tree
snapshot produced a test source archive and manifest. The archive included
both watchdog units, the observer installer, the recovery component and
offline guide. The snapshot was temporary and unsigned. No tag was created
in the project repository.

The virtual switch port can take longer to forward than the host takes to
report carrier. The test waits for both. With injected ticks, ordinary
loss took 3.4 seconds from injection to verified readiness, one launch,
`NO_CARRIER`. Loss during a scheduled launch took 33.6 seconds, two
attempts including the injected failure, `XRAY_START_FAILED`. These short
faults measure the fixture, including its retry wait. They do not measure
the production timer or reproduce the physical cause of exit 255.
The 132 and 126 second cases use an injected clock.

The live-process app switch uses synthetic release selections and substitutes
systemd and Compose management. The separate RC1 staging test uses a local
transport and omits the running deployment. Neither proves an installed
end-to-end production upgrade. The RC1 updater cannot deploy the observer.
Use the [separate administrator step](offline-recovery.md#independent-timer-observer).
A dev-only SHA is outside RC1's supported main history.

### Pending P0 verification

- [ ] Run CI on the exact candidate, including ARM64. Repeat the installed RC1 upgrade
  and rollback in VMs with systemd, Compose, live synthetic
  Xray and DHCP. Check observer installation, missed ticks and removal.
- [ ] Test a stopped timer, hung check and Docker outage with real systemd.
  Measure retry timing, CPU and memory in an isolated ARM64 VM with 1 GiB.
- [ ] Exercise the external permanent reservation, renewal, reboot and
  timed rollback with real Netplan and networkd in an ARM64 VM.
  Record differences from the Armbian image. Verify host DNS
  and upstream separately from client DNS, management and egress.

Keep live networks and real subscriptions outside this matrix.

## CI

- [ ] Run the configured AMD64 and ARM64 Python, Ruff, Mypy, repository and
  ShellCheck jobs on the reviewed release revision.
- [ ] Build the frontend and run Vitest and the Chromium and WebKit suites.
  Install WebKit with `npx playwright install webkit` in `frontend/` and set
  `KVAZAR_E2E_BROWSER=webkit` when running `npm run test:e2e`.

Earlier review evidence used candidate changes on `18147dc`. The monitoring,
GeoAssets and server-control review used a tree based on `5817b41`.
Local checks covered the frontend build, Vitest, Chromium and targeted
WebKit sign-in, session persistence, routing writes and DIRECT expiry review.
The later P0 WebKit run is recorded above. Local Ruff, Mypy and ShellCheck
passed. Debian AMD64 ran 281 unit tests.

## Repository publication

Public source access and the stable 1.0.0 release have separate acceptance
checks. Keep the current release status in the [README](../README.md).

The initial public snapshot is the RC1 baseline. Preserve its history and
the configured origin. Historical verification records also cite earlier
private development revisions.

- [ ] Verify the final reviewed commit descends from RC1 on protected
  `main` and that the owner's release plan targets that exact commit with
  `v1.0.0`. Keep the origin stable during rollout. Confirm the published
  tag and archive match before any owner upgrade.
- [x] Choose a separate public history. The 2026-12-12 Windows audit
  covered the 49 commits reachable from local `main` and `origin/main` at
  `5e73b8a`. Gitleaks 8.30.0 reported no matches in that history or the source
  archive built from the same commit. A separate review of Git metadata and
  project-specific patterns identified a personal email in 47 commits and a
  deployment account name in historical documentation. LAN documentation
  now uses example hostnames and addresses.
- [ ] Before publishing, verify that the selected refs contain only the
  reviewed public history. Scan the exact public commit and any material
  selected for import, such as issues or release attachments. Run the separate
  archive check below before uploading a release asset.
- [ ] Enable private vulnerability reporting for the public repository and
  verify the reporting route in the [security policy](../SECURITY.md).
  [GitHub private reporting setup](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/configure-vulnerability-reporting/configure-for-a-repository)

## Monitoring, GeoAssets, and server-control evidence

### Rootless tests and static checks

- On Debian 13.8 AMD64 in WSL under UID 65534, Python 3.13.5 with the pinned
  requirements, curl and OpenSSH passed 308 tests with seven skips for
  unavailable tools, privileged ports and root-only fixtures. Ruff lint,
  formatter and Mypy passed. ShellCheck 0.11.0 passed on Windows. Windows
  pytest passed 229 tests with 86 platform skips.
- Debian 13.8 ARM64 in a disposable QEMU guest passed the pinned Python
  3.13.5, Ruff, Mypy and verified ShellCheck 0.11.0 checks. Rootless pytest
  under UID 65534 also passed 308 tests with seven skips. The ARM64 snapshot
  preceded the final empty-history status adjustment, which passed on
  AMD64 and Windows.
- The rootless fixtures now use disposable DNS and policy paths and model
  installer ownership for backup restore and HTTPS checks. Hosted Actions
  were unavailable from this session. Hosted AMD64 and ARM64 remain open.

### Browser flows

- On Windows with Node.js 24 and the loopback HTTPS fixture, the build and
  11 Vitest tests passed. Chromium passed all 12 Playwright scenarios. The
  new catalog and monitoring scenario passed in both Chromium and WebKit.
  It covered two tabs sharing history, a batch test, a successful and a
  rolled-back server switch, 1440 and 390 CSS pixel layouts, and the
  GeoAssets update result display.
- The Windows WebKit full suite recorded nine passes and three failures.
  The Local DNS Enter-key failure reproduced on the unchanged `5817b41`
  baseline. The authentication failure passed on an isolated rerun. The
  keyboard-driven first-connection flow remained intermittent. See the later
  [P0 results](#p0-local-evidence) for the subsequent full run.

### Native probes, updates, and resource measurements

- In a disposable Debian AMD64 network namespace with real Xray 26.11.9,
  IPv4 and IPv6 ICMP, TCP connect, HTTPS HEAD and GET through a synthetic
  VLESS peer passed. pytest covered endpoint admission, timeout and
  unsupported outcomes, plus switch success and failure for running,
  stopped and paused proxy states.
- Disposable Debian AMD64 staging used the managed updater to stage the
  candidate native release against the baseline inventory, select it, and
  roll back the selector. A transient systemd test exercised the scheduling
  properties. GeoAssets fixtures covered an installed pair, unchanged
  releases, upstream failure, checksum rejection and activation rollback
  with retained run and pause intent for recovery.
  A read-only upstream check verified the publisher checksum attachments
  and both data files from tag `202612072204`. Xray 26.11.9 validated a
  synthetic configuration against that pair.
  The installed Compose update with Xray and DHCP running remains open.
- With a 1 GiB process address-space limit on Debian AMD64 in WSL, the
  five-second cadence and 180-point buffer used 69,276 bytes of traced
  Python allocations. A full history response was 32,109 bytes before
  HTTP framing. Mean CPU time was 91 microseconds per sample and 174
  microseconds per history snapshot and JSON serialization. The sampler
  opened zero files for writing. The benchmark accelerated the sampling
  clock. The browser test checked actual polling cadence. Repeat these
  measurements in the 1 GiB ARM64 guest.

## Isolated verification

- [x] Run a clean native install and `doctor` on Debian 13 AMD64 in WSL and
  Debian 13 ARM64 in QEMU. Both selected TEST and verified the pinned Xray
  and GeoAssets checksums. The ARM64 installer installed `python3-venv`.
- [ ] Install the full native and Compose stack on clean Debian 13 AMD64
  and ARM64 guests. Use synthetic profiles and disposable data.
- [x] Switch and roll back app selections in isolated Debian AMD64 network
  namespaces with real Xray and dnsmasq. Check a retained lease and a fresh
  lease with the expected gateway and DNS. The web and service switch in
  this test uses fixtures.
- [ ] Complete the [direct upgrade gate](#direct-upgrade-gate) with the
  installed Compose deployment and record interruption and lease behavior.
- [x] Restore native state and an administrator account to fresh synthetic
  Debian AMD64 state and retry the restore with the same backup.
- [ ] Verify protected backup and restore on a fresh instance. Check
  account login, the local DNS records, subscriptions and TEST readiness.
- [x] Verify two namespace clients before, during and after a confirmed VPN pause.
  Confirm direct egress and local DNS during the pause and blocked transit
  on unexpected Xray loss. The dnsmasq process and leases remained in place.
- [x] Verify signing and checksum rejection using a disposable signer and
  source archive.
- [ ] Reproduce RC1 carrier loss both during normal forwarding and during
  scheduled restart. Verify guarded recovery, explicit Stop precedence,
  DHCP and DNS without a running panel. See the [Stage 8 handoff](roadmap.md#stage-8-handoff-from-v100-rc1).
- [ ] Verify watchdog retry limits, stalled controller detection and manual
  Stop precedence. Test optional SMTP alerts with a local test relay,
  including outage recovery, deduplication and credential redaction.
- [ ] Verify host route and DNS independence after renewal and reboot with
  external DHCP. Exercise the unified wizard and rollback in both DHCP modes.
- [ ] Verify lease-only and unnamed devices, alias persistence and isolation
  of policy and history across reassigned addresses.
- [ ] Verify per-device byte accounting. Device observations currently expose
  reachability and availability of counters. Interface totals include host
  and client traffic for the measured link.
- [ ] Scan the reviewed tree and exact release archive before upload. Resolve
  any findings and retain the evidence with the candidate revision.

## Hardware-only risks

These observations remain open after virtual qualification. They are
outside the prepublication gates. No intermediate board, router or
physical client tests are scheduled.

| Residual risk | What simulation cannot establish |
| --- | --- |
| Orange Pi Zero 3, 1 GiB | Actual memory pressure during image builds, thermal throttling, SD latency and durability, power loss and boot timing with the installed Armbian kernel and services. |
| Physical LAN | Cause of the 132 and 126 second carrier losses, PHY and driver recovery, switch forwarding delay and the exact circumstances of Xray exit 255. |
| Archer AX53 and clients | Actual reservation and renewal behavior, persisted Options 3 and 6, host route and DNS after cold boot and real client lease continuity. |
| Client and board differences | Physical iPhone Safari trust and session persistence across hostname and IP, ODROID-C2 boot, networking and resource behavior. WebKit and ARM64 emulation provide partial coverage only. |

### Owner handoff after publication

The owner alone performs the primary upgrade after returning home.
Before switching, confirm local console access, recovery media, available
space, retained images and a protected backup. Verify the actual managed
RC1 release, controller, trusted origin and saved channel against
the [tested path](installation.md#direct-rc1-upgrade-through-stable).
Use the helper to prepare `stable` if the installation still uses `main`. These installation details and real provider behavior
remain unverified. Stop if they differ, if a transaction is pending or
if the resolved revision differs from the approved release.

Use the guarded check and apply sequence in the installation guide. Verify the installed
revision, login, gateway, DNS and lease behavior before accepting the
result. If verification fails, inspect the reported recovery state from
the console. Use the tested local rollback for an unhealthy new pair or
a pending switch. Avoid reversing a successful automatic restore. Keep
traffic guarded if recovery cannot be verified. Record only sanitized
outcomes, versions and timings. Any further live trial requires separate
authorization.

## Private backup and restore

The portable backup is for disaster recovery on a fresh instance. It cannot
recreate the complete live deployment. It contains subscriptions and the
subscription identity, native connection selection and routing preferences,
user-defined LAN DNS records and the administrator password verifier.
It omits TLS keys, session credentials, lease files, network activation
intent and deployment history. Keep the file root-owned with mode `0600` and transfer it through
an authenticated encrypted channel. Restore the subscription identity as
part of replacement, with refresh disabled on the source host.

```bash
sudo ./install.sh --backup /root/kvazar-backup.json
```

Install the destination managed panel and leave it in stopped TEST before
claiming the bootstrap token. Stop the destination web service, restore,
and then start the web service. A retry with the same backup can complete
an interrupted restore. Restore checks native and web data before applying
the backup to the fresh instance.

```bash
sudo systemctl stop kvazar-gateway-web.service
sudo ./install.sh --restore-backup /root/kvazar-backup.json
sudo systemctl start kvazar-gateway-web.service
```

Sign in with the restored administrator password. Use the CA provisioned by
the destination. Review TEST and explicitly configure the destination LAN
before enabling GATEWAY or DHCP.

## Prepare and verify an archive

Use a reviewed clean commit and an empty output directory. The source
archive uses Git's tracked tree at the supplied revision. Obtain the public
signing identity from the owner over an independent trusted channel. The
allowed signers file uses the SSH principal `kvazar-release`.

```bash
mkdir -p out
python3 scripts/release.py build --version 1.0.0 \
  --revision '<full reviewed commit ID>' --output out
ssh-keygen -Y sign -f /path/to/owner-signing-key -n kvazar-release \
  out/kvazar-gateway-1.0.0.manifest.json
```

Verify from a trusted copy of the verifier before extracting the archive.
The signature covers the version, exact revision and archive SHA-256.

```bash
python3 scripts/release.py verify out/kvazar-gateway-1.0.0.manifest.json \
  --allowed-signers /path/to/trusted-allowed-signers \
  --signature out/kvazar-gateway-1.0.0.manifest.json.sig
```

- [ ] Compare the verified revision with the review record.
- [ ] Record the owner's signature and the archive digest once all release
  gates pass.
