# Kvazar Gateway 1.0.0 release candidate

Use this checklist for `1.0.0-rc.1`. Record the exact revision and environment
for every check. The repository owner controls signing identities, the final
tag, license and visibility.

The original review evidence was collected with candidate changes applied to
`18147dc`. The monitoring, GeoAssets and server-control review used the working
tree based on `5817b41`. Record hosted evidence for the final candidate commit.

## CI

- [ ] Run the configured AMD64 and ARM64 Python, Ruff, Mypy, repository and
  ShellCheck jobs on the reviewed release revision.
- [ ] Build the frontend and run Vitest and the Chromium and WebKit suites.
  Install WebKit with `npx playwright install webkit` in `frontend/` and set
  `KVAZAR_E2E_BROWSER=webkit` when running `npm run test:e2e`.

Local frontend verification covered the build, Vitest, Chromium, and targeted
WebKit sign-in, session persistence, routing writes and DIRECT expiry review.
The full WebKit suite still needs a clean run. Local Ruff, Mypy and ShellCheck
passed. Debian AMD64 ran 281 unit tests.

## Repository publication

Public source access and the stable 1.0.0 release have separate acceptance
checks. Keep the current release status in the [README](../README.md).

Prepare the public repository from a reviewed source snapshot with its own
initial commit. Existing installations use their configured origin. Historical
verification records cite development revisions retained in the private
repository.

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
  keyboard-driven first-connection flow remained intermittent. The full
  WebKit suite remains open.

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
  clock. The browser test checked actual polling cadence. Repeat resource
  measurements on the 1 GB ODROID target.

Use the [managed ODROID migration procedure](installation.md#migrate-a-managed-odroid-to-100)
from the reviewed release checkout.

## Isolated verification

- [x] Run a clean native install and `doctor` on Debian 13 AMD64 in WSL and
  Debian 13 ARM64 in QEMU. Both selected TEST and verified the pinned Xray
  and GeoAssets checksums. The ARM64 installer installed `python3-venv`.
- [ ] Install the full native and Compose stack on clean Debian 13 AMD64
  and ARM64 hosts. Use synthetic profiles and disposable data.
- [x] Switch and roll back app selections in isolated Debian AMD64 network
  namespaces with real Xray and dnsmasq. Check a retained lease and a fresh
  lease with the expected gateway and DNS. The web and service switch in
  this test uses fixtures.
- [ ] Verify the managed app update from the previous release, failure
  recovery, and rollback with Xray and DHCP running. Record the update
  interruption and lease behavior with the real Compose deployment.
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

## Hardware evidence

- [ ] On a physical iPhone, use trusted TLS and a synthetic administrator.
  Sign in on the hostname and LAN IPv4 URLs in Safari. Reload each tab
  to check session persistence and perform an authenticated write such as
  Sign out. When diagnosing an error, record only the `Origin`, authority
  and trusted forwarded scheme. Keep the synthetic password, session
  cookies and tokens out of diagnostics.
- [ ] On the physical ODROID-C2, verify a cold boot with authenticated
  panel access, DHCP lease retention and renewal, local and upstream DNS,
  Xray, managed update and rollback. Record ARM64 OS, kernel, Xray and
  release revisions and whether the two-client pause path passed.

## Private backup and restore

The portable backup contains subscriptions and the subscription identity,
the native connection selection and routing preferences, user-defined LAN
DNS records, and the administrator password verifier. It omits TLS keys,
session credentials, lease files, network activation intent and deployment
history. Keep the file root-owned with mode `0600` and transfer it through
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
python3 scripts/release.py build --version 1.0.0-rc.1 \
  --revision '<full reviewed commit ID>' --output out
ssh-keygen -Y sign -f /path/to/owner-signing-key -n kvazar-release \
  out/kvazar-gateway-1.0.0-rc.1.manifest.json
```

Verify from a trusted copy of the verifier before extracting the archive.
The signature covers the version, exact revision and archive SHA-256.

```bash
python3 scripts/release.py verify out/kvazar-gateway-1.0.0-rc.1.manifest.json \
  --allowed-signers /path/to/trusted-allowed-signers \
  --signature out/kvazar-gateway-1.0.0-rc.1.manifest.json.sig
```

- [ ] Compare the verified revision with the review record.
- [ ] Record the owner's signature and the archive digest once all release
  gates pass.
