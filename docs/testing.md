# Verification

## Direct RC1 upgrade

Use a full checkout with the original `v1.0.0-rc.1` tag and the reviewed
descendant at HEAD. The tests package **committed HEAD**. The test driver
and administrator helper run from the working tree. A dirty checkout cannot
qualify the release. All data, subscriptions and origins must be synthetic.

### Offline controller regression

[rc1_upgrade.py](../tests/integration/rc1_upgrade.py) runs on the Python 3.13
AMD64 and ARM64 CI runners. Run from the repository root as an ordinary
Linux user with Git. The rootless test substitutes the fixture UID and
skips parent directory ownership checks. To exercise those checks, run the
second command only in a disposable Debian 13 VM with a root-owned checkout,
Python 3.13 with venv support, Git and a protected `/opt`.

```bash
python3.13 -IB tests/integration/rc1_upgrade.py
sudo env KVAZAR_DISPOSABLE_VM=yes /usr/bin/python3 -IB tests/integration/rc1_upgrade.py
```

Run each guest with 1 GiB RAM and no external network adapter. Require
exit status zero and the final `PASS RC1 stable migration` line. The test
creates temporary bare refs for protected main, RC1 and the simulated
stable release, without writing the project repository. It installs and
imports the controller from the original tag. The original resolver clones
from the local bare repository through a test-only Git URL substitution.

The two Python environments, staged files, update lock, settings, SQLite
journal, selector switches and rollback use real storage. The test injects
service and Docker operations, the web build, native lock location, health
results and systemd template verification. An exception interrupts the
switch after only one selector moved. No process availability or guest
reboot claim follows from this test.

### Controller under live synthetic traffic

Use the [Stage 5 setup](#stage-5-single-client-verification) with a full
root-owned checkout, Git, Python 3.13, the verified Xray binary and
dnsmasq. From a disposable Linux VM run the following command.

```bash
sudo env KVAZAR_STAGE5_DISPOSABLE=yes KVAZAR_DHCPV4_FIXTURE=/usr/sbin/dnsmasq \
  KVAZAR_RC1_UPGRADE=yes PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
  unshare --mount --net --propagation private -- \
  /usr/bin/python3 -B tests/integration/stage5_gateway.py /path/to/verified/xray
```

The supervisor runs the frozen controller in a separate process to avoid
mixing Python versions of the same modules. At each gateway health request,
the parent checks the isolated LAN, confirms the two service PIDs and leases,
probes protected and DIRECT traffic and checks panel DNS over UDP and TCP.
It returns the observed mode and PIDs to RC1. Require both the RC1 migration
and Stage 5 pass messages. The test switches the fixture deployment while
the separate synthetic data plane runs. Testing actual service management
requires the installed regression below.

### Installed stack regression

[rc1_installed.py](../tests/integration/rc1_installed.py) changes a real
deployment inside a disposable QEMU or KVM guest. Never run on a live
gateway. Start with a snapshot for each architecture and saved channel.

1. Use a protected release checkout with the full RC1 history. Provision
   a separate test-only SSH Git origin at `ssh://USER@127.0.0.1:PORT/opt/test.git`
   in the guest. Serve only the fixture repository using a temporary key
   and pinned host key. Put the reviewed descendant on its main branch
   and point its private `v1.0.0` ref at that commit. Provide build inputs
   and image access for both releases. Keep the synthetic LAN isolated.
2. Install the original RC1 managed panel from the tagged source with
   this update source and SSH config. Seed a synthetic administrator,
   profile and policies, enroll the isolated LAN, start Xray and managed
   DHCP and obtain a lease. Keep the fixture quiescent across the run
   (no scheduled restarts, refreshes or lease renewals). Save a snapshot.
3. From the separate reviewed release checkout in the guest run the
   following command with the original RC1 controller still installed.

```bash
sudo env KVAZAR_DISPOSABLE_VM=yes /usr/bin/python3 -IB tests/integration/rc1_installed.py
```

Require the final PASS line. The driver exercises prepare, check, guarded
apply, repeat, rollback and reapplication. It compares the paired records,
admin verifier, native files, DNS and DHCP settings, lease file, core
selection and PIDs privately. The original controller checks panel health,
running images and interception. Revert the guest snapshot afterwards.
Repeat with the other starting channel. Run the remaining [release checks](release-candidate.md#direct-upgrade-gate)
separately, including interactive login, client traffic, guest reboot,
fault injection and resource measurements.

## Default checks

The GitHub Actions workflow runs Python 3.13 checks on Ubuntu 24.04 AMD64 and
ARM64 hosted runners. It uses SHA-pinned actions with read-only repository
permissions and a version-pinned Python development dependency set. Run the
same Ruff, Mypy, and Pytest commands locally from the [README](../README.md).

The default tests verify required documents, UTF-8/LF, local inline Markdown
links and installer behavior. Mypy checks the installer modules and Python
tests against the Linux target. CI uses pinned ShellCheck v0.11.0 to check
tracked Bash files on each architecture. CI runner labels alone do not
establish Debian 13 or Armbian compatibility.

## Stage 2 native checks

- Unit tests use fixture platform data, dependency probes, injected downloads,
  unsafe archives and real temporary files. POSIX tests cover ownership,
  symlinks, managed account validation, process exit around publication,
  interruption during removal, and read-only inspection during pruning.
  These tests run on Linux and skip on Windows.
- Run the native lifecycle on a disposable Debian 13 guest with systemd as PID
  1, GitHub access and a reviewed checkout on a Linux filesystem.
- Check both official ZIP files against the publisher digests and their ELF
  architectures. Validate the synthetic Xray fixture using the pinned GeoAssets.
  Its two sample categories establish compatibility for the fixture only.

```bash
sudo env KVAZAR_STAGE2_DISPOSABLE=yes ./tests/integration/stage2_native.sh
```

The integration test expects an unused test system. It checks read-only
preflight and source permissions, then exercises the native lock, foreign
accounts and unit overrides, systemd template verification, unprivileged
Xray configuration testing, reinstall, and permission isolation between
service accounts. It checks three successive independent artifact updates,
full-bundle rollback, app and core corruption recovery, bad checksums, normal
uninstall, and purge. It compares IPv4 forwarding and route state before and
after the scenario and retains synthetic external Xray files and test logs in
the guest.

### Protected Git checkout

Run this scenario on a separate clean disposable Debian 13 systemd guest
with Git available. It uses a local Git remote and the real deployment path
`/opt/kvazar-gateway`.

```bash
sudo env KVAZAR_STAGE2_DISPOSABLE=yes bash tests/integration/stage2_git_checkout.sh
```

The test checks ownership and non-root write access, installs from a clean
clone, pulls a second approved revision with fast-forward only, and applies the
native update from that checkout. It checks that HWID and Xray selection
survive the update and that runtime rollback leaves the Git revision in place.
GitHub SSH authentication is outside this local-remote test.

On 2026-12-03, the scenario passed in an isolated Debian 13.8 AMD64 WSL2
guest with systemd as PID 1 and Git 2.47.3. Bash parsed the installation
guide's command blocks. OpenSSH parsed the dedicated configuration and
`ssh-keygen` reproduced GitHub's published Ed25519 host fingerprint from the
pinned entry. ODROID and GitHub Deploy Key authentication remain separate
deployment checks.

## Stage 2 independent review evidence

On 2026-12-03, the Debian 13.8 AMD64 WSL2 guest and the Debian 13.8 ARM64 QEMU
guest each passed all 53 Python tests and the native lifecycle with systemd
as PID 1. Both guests verified the four staged units and ran Xray 26.11.9 in
configuration-test mode as `kvazar-xray`. The AMD64 guest also passed the
documented deployment staging procedure, Ruff and Mypy. The process-exit
tests exercise publication on a running filesystem. The operator subsequently
reported that the [Stage 2 ODROID rehearsal](roadmap.md#stage-2-boundaries)
passed at `3fcada4`.

Windows Python 3.13.18 passed 37 tests with 16 POSIX skips. Ruff lint and
format checks, Mypy, ShellCheck v0.11.0 on all eight Bash files, and actionlint
v1.7.12 passed locally. The four pinned release hashes matched the manifest,
the publishers' checksum files, the official GitHub asset digests and the
downloaded bytes. The Xray ZIPs contain ELF64 binaries for the declared
architectures. The workflow was reviewed and checked locally. Hardware,
live proxy service and real subscription checks have separate gates.

## Test environments

| Layer | Scope | Isolation |
| --- | --- | --- |
| Python unit | Subscription HTTP classification, parsing, timing, endpoint graph, adapter diff, state, and mutation sequencing. | Inject HTTP client, clock, resolver, filesystem/storage, systemd, process, and network adapter. Use temporary files and synthetic inputs. |
| Network integration | TCP and UDP original destination, DNS, policy routing, Docker coexistence, and rollback. | Disposable Linux namespaces for packet paths, plus a Linux VM for systemd and full host-state lifecycle. |
| Native package smoke | Binary and GeoAssets checksums, installation, service identities, venv, unit security, and clean update/uninstall. | Disposable Debian 13 ARM64 and AMD64 environments. Verify systemd and use suitable kernels for network tests. |
| Backend and UI | UDS permissions and protocol, authentication and bootstrap, API schema, UI state, and setup flows. | Use FastAPI and Pytest contract tests, Vitest for frontend units, and Playwright for browser workflows after those components exist. |
| ODROID smoke | Real Remnawave response, approved Xray routes, local TEST proxy, then one-client GATEWAY trial. | Separate authorized run with recovery access. Start with TEST and keep shared DHCP unchanged. |

Keep non-privileged tests in the default suite. Introduce a separate, explicitly
invoked integration job for privileged tests once they exist. Record actual
commands, platform, fixtures or deployment revision, and pass/fail/skip status.

The supplied lab baseline is an ODROID-C2 with Amlogic S905 (4 Cortex-A53
cores), 2 GB RAM, SanDisk microSD 256 GB A2, and full-duplex Gigabit Ethernet.
It reports Armbian 26.11.4 Minimal (Debian 13 Trixie), Linux
`6.18.65-current-meson64`, Python 3.13.5, and nftables 1.1.3. The specification
reports TUN, TPROXY, nftables, NFT socket matching, and policy routing support.
IPv4 forwarding is initially disabled and neither Xray nor Docker is installed.
Capture actual versions and capabilities when an authorized lab session begins.

## Stage 3 native integration

Run the integration scenario from a clean disposable Debian 13 systemd
guest with the reviewed source at `/opt/kvazar-gateway`.

```bash
sudo env KVAZAR_STAGE3_DISPOSABLE=yes bash tests/integration/stage3_core.sh
```

It uses a synthetic subscription to validate Xray leastPing without dialing
its endpoints. It activates DISABLED TEST, checks the loopback listeners,
refresh service and doctor, changes GeoIP while Xray runs, rejects a bad
digest, recovers an interrupted selection and rolls back. It resumes a prepared
authoritative removal and verifies that the listeners stop. A regression test
checks the ordering of the stop and state commit. The scenario also checks
the install preflight while Stage 3 units are registered, resumption of
partial unregister, and operation after the
installer-owned volatile directory disappears. The test checks IPv4
forwarding, routes and HWID stability.
The test uses public official artifact downloads. It makes no requests to a
subscription provider or remote VPN connection.

The developer reported that on 2026-12-03 the original Stage 3 scenario passed on Debian 13 AMD64 in an isolated
WSL2 guest with systemd as PID 1, Python 3.13.5, Xray 26.11.9 and GeoAssets
202612012205. It temporarily selected GeoIP 202611252204 and restored the
original bundle. The Stage 2 native regression also passed in the guest.
An upgrade from the installed `3fcada4` runtime started and stopped Stage 3
TEST, then restored the original application generation with the same Xray
selection and HWID. Pytest passed 69 tests on Debian and passed 53 tests on
Windows with 16 POSIX skips. Ruff lint and format, Mypy, and ShellCheck
v0.11.0 on all ten Bash scripts passed on Windows.

### Independent Stage 3 verification

On 2026-12-04 the reviewed snapshot passed all 83 Python tests, Ruff lint and
formatting, Mypy and the Stage 3 systemd scenario on Debian 13.8 AMD64 in an
isolated WSL2 distribution and on Debian 13.8 ARM64 in a QEMU guest. Both had
systemd as PID 1 and used pinned Xray 26.11.9 to verify the synthetic leastPing
configuration. Xray listened only on IPv4 loopback in DISABLED. The scenario
covered active GeoIP update, bad checksum rejection, interrupted artifact and
entitlement recovery, and partial unregister. IPv4 forwarding and routes
matched their initial values in both guests.

The applicable Stage 2 native lifecycle also passed on AMD64. A clean
installation of Stage 2 at `3fcada4` upgraded and started TEST, restored its
exact Stage 2 app generation on rollback, then returned to Stage 3 with HWID,
core bundle, synthetic subscription and local rule intact. Windows Python
3.13.18 passed 67 tests with 16 POSIX skips. Ruff lint and formatting, Mypy
and ShellCheck v0.11.0 on all ten Bash scripts also passed on Windows. The
operator reported Stage 3 ODROID acceptance at `086f635`. The Stage 4 live
subscription trial has a separate [verification gate](roadmap.md#stage-4-live-subscription-trial).

### Stage 4 compatibility checks

The focused regressions exercise JSON shape detection, Unicode and Base64
titles, local name precedence, legacy and scoped device identities, saved
profile and endpoint IDs, ambiguous selection, transport aliases, and
sanitized rejection of alternate dials. Run them with
`python -m pytest -q tests/unit/test_gateway_stage4.py`.

On 2026-12-04, 101 Python tests passed on Debian 13 AMD64 in an isolated WSL2
guest. Windows passed 85 tests with 16 POSIX skips. Ruff lint and formatting,
Mypy, and ShellCheck passed on Windows. The expanded systemd scenario
validated synthetic raw FinalMask and XHTTP alias profiles with Xray 26.11.9
and checked URL-only import and the CLI tables. A separate upgrade from
`086f635` preserved the stored subscription state, HWID, and Xray selection
byte for byte. The new CLI retained the profile and endpoint IDs and displayed
the previously stored Unicode profile and local endpoint name. These checks
did not use the ODROID or a live subscription.

The developer reported a separate focused run on 2026-12-04 with Python
3.13.18 on Windows. The synthetic Stage 4, core, and lifecycle suites passed
64 tests. A second local run on Windows with Python 3.14.4 reproduced the
64 passes, including confirmed-denial handling and expiry during activation.
See the [roadmap](roadmap.md#stage-4-live-subscription-trial) for the
operator-reported ODROID results.

## Stage 5 single-client verification

Run the scenario as root on a disposable Linux host with network namespaces,
nftables TPROXY, iproute2 and Python 3.13. Pass the Linux Xray 26.11.9 binary
extracted from the archive after verifying the manifest and publisher SHA-256.

```bash
sudo env -u PYTHONOPTIMIZE KVAZAR_STAGE5_DISPOSABLE=yes PYTHONPATH="$PWD" \
  unshare --mount --net --propagation private -- \
  /usr/bin/python3 -B "$PWD/tests/integration/stage5_gateway.py" /path/to/verified/xray
```

The scenario requires explicit opt-in and separate mount and network
namespaces before its first mutation. It rejects optimized Python because
its assertions are part of the verification.

The scenario creates an enrolled client, a separate client, an upstream
segment and synthetic echo services. It runs the native controller with a
test supervisor and a real unprivileged Xray with the transparent unit's
capabilities. It checks foreign nftables hook, policy-rule, route and listener
conflicts, same-interface TCP/UDP interception including port 53, and local
and host-originated traffic. It verifies fail-closed behavior on loss of the
policy rule, SIGKILL of Xray, and revocation before opening interception.
It also verifies the IPv6 forwarding guard, restart, and
the boot guard with empty kernel state. DIRECT and clean unregister must
restore the original nftables and policy-routing inventories. The port 53
fixture checks transport delivery using an echo payload. Resolver behavior and
on-link DNS and IPv6 bypass require separate LAN evidence.

On 2026-12-04 the isolated scenario passed in Debian 13.8 AMD64 on WSL2
(kernel 6.18.33.1, nftables 1.1.3, Xray 26.11.9). The staged app inventory,
legacy inventory reader, installed CLI and six systemd templates passed a
separate Linux packaging check. The boot guard was exercised with recreated
kernel state in a namespace. The default suite passed 118
tests on Debian and 102 tests with 16 POSIX skips on Windows Python 3.13.18.

The Stage 5 review follow-up passed the expanded namespace scenario on the
same AMD64 tools. The test preserved a conflicting `ready` entry and reported
a dormant table as unverified. All 28 focused regressions passed, including
read-only installer diagnostics on a unit mismatch and refusal of optimized
Python. The default suite passed 146 tests on Debian and 130 with 16 POSIX
skips on Windows. The separate staged-app check verified all six systemd
templates.

### Operator-reported Stage 5 ODROID acceptance

The operator reported testing revision `566cf9d` on the physical ODROID-C2
with ARM64 Armbian, Linux kernel 6.18.65 and Xray 26.11.9.

| Check | Operator-reported result |
| --- | --- |
| Isolated scenario | Passed TCP and UDP interception, proxy loss, guard behavior and rollback. Port 53 used a synthetic transport fixture. |
| Live LAN trial | One iPhone successfully used IPv4 GATEWAY. With Xray stopped, the enrolled client remained guarded before and after a physical reboot. Start restored interception and Telegram connectivity. |
| DIRECT cleanup | The `kvazar_stage5` nftables table and IPv4 policy rule `10545` were removed. The ordinary policy rules, subscription and selected profile remained in place. |

The live trial was IPv4-only. The port-53 fixture verifies synthetic
transport delivery. Live resolver behavior and dual-stack coverage have their
own verification gates.

## Stage 6 Management API

On 2026-12-05 the nine operation-safety contract cases passed in 18
parameterized runs using temporary SQLite databases, injected controller
failures and the FastAPI ASGI test client. The full suite passed 168 tests in
Debian 13.8 AMD64 on WSL2 (kernel 6.18.33.1, Python 3.13.5) and 151 tests
with 17 POSIX or Linux skips on Windows Python 3.13.18. The Linux suite verified
kernel peer credentials with separate child UIDs and exercised strict socket
framing. The ASGI tests exercised the same native journal as the injected
controller and checked revocation, plan binding, idempotent retry, Origin
and CSRF.

The private mount and network namespace command in the Stage 5 section also
exercises the Stage 6 journal with a supervised Xray 26.11.9 process and real
nftables and policy routing. On the same AMD64 WSL2 host it verified that
GATEWAY enrollment left admission closed, a failure after Xray started
remained stopped through controller recovery, a fresh Start intercepted
synthetic TCP and UDP, Stop preserved the guard, and DIRECT removed only
owned state. The Stage 5 port-53 coverage remains synthetic.

```bash
python3.13 -m pip install -r requirements-dev.txt
python3.13 -m pytest -q tests/unit/test_management_acceptance.py tests/unit/test_management_web.py -k test_0
python3.13 -m pytest -q
```

In a separate WSL2 mount namespace the staged native app, legacy inventory,
installed launcher and eight systemd templates passed packaging verification.
Compose configuration resolved with synthetic values and the pinned
backend requirements resolved to ARM64 wheels. A running Compose deployment
with its actual host UID mapping, trusted TLS, outage behavior and GATEWAY
firewall coexistence remains an acceptance check on AMD64 and ARM64.

The Stage 6 blocker fixes passed 186 tests on Debian AMD64 WSL2 and
169 tests with 17 platform skips on Windows on 2026-12-05. The focused
regressions exercise registration errors, source CIDR denial before auth,
socket account and unit ownership, entitlement expiry after a native
commit, phase deadlines and reserved Stop ordering. The isolated Xray
26.11.9 scenario also injected a foreign prerouting hook before enrollment
and after a verified Start. It preserved the foreign hook and blocked
traffic after native reconciliation in the second case. This exercises the
network safety checks without running a Docker daemon. Real installed
Compose acceptance uses both startup orders in the
[dedicated VM smoke procedure](stage6-deployment-smoke.md).

The API-first runtime regression passed on Debian AMD64 WSL2 with
Xray 26.11.9, a private empty `/run` tmpfs, and the test Xray supervisor.
The socket pre-start entry point and real tmpfiles created the marked
parent before a real Unix peer connected. Native path verification,
Xray configuration validation, and TEST Start then passed. The same
scenario repaired a legacy tree while retaining its socket inode and
refused a tree with unrelated content. The staged package and eight
systemd units also passed verification. The deployed-systemd cold start
check is in the [VM procedure](stage6-deployment-smoke.md).

Managed web startup passed 196 tests in private mount and network namespaces
on Debian AMD64 under WSL2, and 176 tests with 20 platform skips on Windows.
The focused checks cover readiness ordering, native Unix protocol replies,
the configured non-root peer, local image requirements and web-only stop,
upgrade and rollback. `systemd-analyze verify` and offline `systemctl --root`
enable, selection switch and disable passed with the web unit in a temporary
root. The Compose 5.1.4 CLI parsed both the source and installed forms with
synthetic settings and preserved the project, peer identity and Nginx
environment. This check used the CLI without a running Docker daemon.

### Operator-reported Stage 6 ODROID verification

The operator reported the following results on ODROID at `e2761d2b`.

- The managed web service started after reboot.
- Login succeeded over trusted HTTPS, and authenticated `/api/v1/status`
  reported TEST.
- With the web service stopped, Xray continued to pass HTTPS through the
  SOCKS5 listener.

The full installed-stack deployment matrix on Debian AMD64 and ARM64
remains pending for final Stage 6 acceptance. See the
[deployment smoke test](stage6-deployment-smoke.md) and its
[managed web reboot and stop checks](stage6-deployment-smoke.md#managed-web-reboot-and-independent-stop).

## Stage 7 web panel

Run the frontend checks with Node 24, the pinned Python development
dependencies, OpenSSL and locally installed Chrome. Set `KVAZAR_TEST_PYTHON`
to the Python interpreter when it differs from `.venv/Scripts/python.exe` on
Windows or `python3` on Linux. `KVAZAR_CHROME_PATH` and `KVAZAR_OPENSSL` can
override the executable paths.

```bash
cd frontend
npm ci
npm run build
npm test
npm run test:e2e
```

### Setup, sign-in and recovery

On 2026-12-05, Playwright 1.65.2 and Chrome on Windows passed the loopback
HTTPS scenario with a temporary certificate pinned to its public key for the
browser process. The fixture uses FastAPI, SQLite authentication, native
command dispatch and the durable journal, with injected provider and host
operations. It covered expired setup, local reissue, separate sign-in,
generic failure, throttling, password change, recovery, session revocation
and the Secure, HttpOnly, SameSite session cookie. The browser persisted
only the language and theme settings during the auth scenario.

### Stop, DIRECT and the enrolled client

The Windows browser scenario completed TEST readiness, verified GATEWAY
enrollment with a closed guard, then requested Stop during Start. The
Start receipt became `SUPERSEDED`, while the status showed stopped and
guarded with one enrolled client. It also checked a lost Stop response and
same-key retry. The mobile DIRECT review required client-route acknowledgement.
It verified cancellation, expiry, fresh review after session loss, and the
successful receipt with the upstream-route task.

The [Stage 5 single-client scenario](#stage-5-single-client-verification)
also passed on Debian 13.8 AMD64 on WSL2 (kernel 6.18.33.1, nftables 1.1.3,
Xray 26.11.9). This isolated test used packet probes from an enrolled client.
Its traffic remained blocked after guarded Stop and native recovery. DIRECT
removed the Kvazar policy entries, then the fixture restored its original
upstream route and reached the TCP/UDP echo targets directly.

### Responsive layouts, languages and themes

The Windows browser checks passed at 320, 390, 768 and 1440 CSS pixels in
English and Russian. They covered Dark, Light, and System with both OS color
schemes, responsive navigation and horizontal fit. The DIRECT review was
exercised on a 390 px viewport with keyboard focus on Cancel and focus
restoration after cancelling.

### Routing, capabilities and deployment evidence

The five Playwright scenarios passed, including route add, reorder,
validation, import replacement, and checks for gated P1 API responses.
TypeScript/Vite and seven Vitest checks passed on Windows with Node 24.15.0.
Python 3.13.18 passed 176 pytest checks with 20 POSIX-only skips, plus Ruff
and mypy. Compose 5.1.4 validated the config with synthetic LAN settings.
The Docker engine was offline. The managed image build, trusted LAN
deployment, ARM64/ODROID checks and CI have no Stage 7 run here. See
[backend integration gaps](stage7-integration-gaps.md) for P1 dependencies.

## Multi-client IPv4 and optional DHCPv4

Ran the legacy single-client scenario and the two-client LAN path together
on Debian AMD64 under WSL2 in private mount and network namespaces. The
fixture ran Xray 26.11.9 with a synthetic VLESS/TLS peer and a distinct
ordinary upstream path. TCP and UDP probes distinguished VPN and DIRECT
egress. Native API policy switches preserved the test client's default route.
Stop blocked VPN traffic while DIRECT continued, and the forward guard
blocked IPv6 delivered to the ODROID even with forwarding enabled in the
fixture. The legacy TEST and single-client recovery checks passed.

Debian `dnsmasq-base` 2.91-1+deb13u2, extracted into the disposable fixture,
provided real leases for the DHCPv4 check. The test rejected a competing
server, verified a dynamic lease and a reservation with the configured
lease duration and DHCP Options 3 and 6, and checked that VPN and DIRECT
retained their behavior. A supervisor shim exercised DHCP startup and
shutdown; package verification checked the managed systemd templates and
the previous release inventories separately.

Run the combined scenario on a disposable Debian AMD64 or ARM64 VM with
`dnsmasq-base`, a checksum-verified Xray 26.11.9 binary, and the Stage 5 tooling.
Use the namespace preconditions from the single-client scenario above.

```bash
sudo env KVAZAR_STAGE5_DISPOSABLE=yes KVAZAR_DHCPV4_FIXTURE=/usr/sbin/dnsmasq \
  PYTHONPATH="$PWD" PYTHONDONTWRITEBYTECODE=1 \
  unshare --mount --net --propagation private -- \
  /usr/bin/python3 -B tests/integration/stage5_gateway.py /path/to/verified/xray
```

The physical ODROID, its systemd boot path and shared router remain pending
for this slice. See the [operator trial and rollback](lan-gateway-trial.md).

The Option 6 follow-up passed 243 Python tests on Debian AMD64 under WSL2
and the focused Windows Playwright Network scenario. An isolated transient
unit under the real WSL systemd manager used the DHCPv4 unit's restart
settings. It observed exit status 75 while DNS readiness was false, then
repeated the start precheck and resumed after synthetic DNS readiness changed.
The installed unit templates also passed native package verification.
With pinned Xray 26.11.9 and real dnsmasq 2.91 in private namespaces,
the LAN scenario verified the external resolver while Xray was stopped,
rejected activation with the saved local resolver while LAN DNS was
unavailable, and verified a real DHCP reply advertising the same Kvazar
address in Options 3 and 6 after starting Xray.

The activation rollback follow-up passed 250 Python tests on Debian AMD64
under WSL2. A real systemd fixture reproduced hidden process details in
`ss -p` from the Management API capability set while the UDP/67 socket
still exposed its cgroup. Another transient service with a read-only
`/etc` repaired a deliberately unlinked unit, cleared the retained intent
and preserved the saved DHCP settings. The isolated Xray/dnsmasq LAN
scenario, the Windows frontend tests and the focused Playwright scenario
also passed.

## Panel LAN and DHCPv4 workflow

In private Debian AMD64 WSL2 namespaces, used native API operation plans to
activate LAN GATEWAY, verify scoped forwarding and guard state, start Xray
26.11.9, switch a client's policy, and tear down through DIRECT to TEST.
With real dnsmasq 2.91 and a fixture supervisor, configured, enabled and
disabled DHCPv4 through the same plan API. Observed the real reserved and
dynamic leases and verified that shutdown preserved saved configuration.
A competing synthetic server was detected on the isolated LAN. A transient
systemd service with a private network namespace also verified write access
to the allowed per-interface forwarding setting while global forwarding
remained read-only.

The frontend build, seven Vitest tests and six loopback HTTPS/Chrome
scenarios passed. The new browser case covers LAN activation, policy
selection, a DHCP conflict, confirmation, and rollback with synthetic API
outcomes. The Python suite passed 203 tests in Debian AMD64 WSL2 and 182
tests with 21 platform skips on Windows. The installer TLS unit test used
OpenSSL to verify the generated IP certificate and reject a different
address. Debian Compose 2.26.1 accepted the project configuration with
synthetic deployment values.

For clean-host acceptance, run `sudo ./install.sh --panel --interface end0`
on a disposable systemd Debian VM or a separately authorized test ODROID.
Record elapsed time, imported CA trust, successful browser bootstrap and
login, and TEST startup. Reboot and recheck trusted HTTPS. Follow the
[two-client trial](lan-gateway-trial.md) without touching shared DHCP until
the VPN, DIRECT, IPv6 and rollback cases pass. The one-command path with
real Docker, ARM64 and the physical LAN remains pending.

The DHCP hostname regression passed the 251-test Debian AMD64 suite.
It covers named, unnamed, expired and ambiguous leases, an interface
mismatch, and IPv4 reassignment to a different MAC. The focused Windows
Playwright scenario checked both Devices and Active leases, including
literal rendering of markup in a fixture hostname. In a separate Debian
AMD64 namespace run, real dnsmasq wrote named and unnamed leases from
synthetic DHCP clients. Both native responses reported the name only for
the client that supplied it.

## Managed live app update

The Debian AMD64 WSL2 Python suite exercised a protected local Git origin,
stable and explicit resolution, a repeat with no selector changes, rollback
with the current panel down, paired rollback on failed health, interrupted
selector recovery, and preflight rejection on a persistence change.
Native package staging and stable CLI dispatch ran in isolated mount and
network namespaces. Debian Compose 2.26.1 rendered the saved and candidate
topologies identically in a separate configuration-only check.

An isolated LAN test ran Xray 26.11.9, dnsmasq 2.91 and the real coordinated
selector workflow with fixture management services. TCP and UDP probes
passed at the simulated panel stop and start. Both data-plane PIDs and the
first client's stored lease were preserved, and a fresh client received a
lease advertising Kvazar in Options 3 and 6. The fixture measured **1.211
seconds** from management cutover to verified selection. Full Compose
activation, physical packet-gap measurement, and Armbian ARM64 acceptance
remain pending. See the [operator verification procedure](installation.md#verify-the-live-update-on-a-test-lan).

### Private SSH update source

Run from a protected root-owned test checkout in a disposable Debian 13
environment with Git, OpenSSH client and server, and iproute2.

```bash
sudo unshare --mount --net --propagation private \
  env KVAZAR_UPDATE_SSH_DISPOSABLE=yes bash tests/integration/managed_update_ssh.sh
```

The scenario provisions a loopback SSH server and synthetic keys. It runs
the installed updater against a SHA-256 origin and verifies the one-time
repair, stable-tag fetch, the persistent-format preflight, and sanitized
authentication, host-key and object-format failures. The previous native
and web selections stay active in the deployment record throughout.

### Native inventory upgrade from `cd4a3d4`

Run the LAN scenario with a disposable local SHA-256 Git mirror whose
`main` points to `f5b66f3`. The mirror must include `cd4a3d4` in its history.
Supply the publisher-verified Xray 26.11.9 binary and a working dnsmasq
binary in the Debian 13 test guest.

```bash
mirror=$(mktemp -d)
git init --bare --object-format=sha256 --initial-branch=main "$mirror"
git push "$mirror" f5b66f3:refs/heads/main
sudo unshare --mount --net --propagation private env \
  KVAZAR_STAGE5_DISPOSABLE=yes KVAZAR_DHCPV4_FIXTURE=/usr/sbin/dnsmasq \
  KVAZAR_UPDATE_INVENTORY_MIRROR="$mirror" PYTHONPATH="$PWD" \
  python3 tests/integration/stage5_gateway.py /absolute/path/to/xray --lan-only
```

The scenario builds the old venv and controller from the exact release,
refreshes the controller, stages `f5b66f3`, and rolls back. The candidate
worker uses each staged venv with synthetic inputs. Real Xray, dnsmasq and
the guard run in namespaces. The management systemd and Compose calls use
test doubles. The scenario also checks a candidate missing `local_dns.py`
and a modified file in the installed generation.

On Debian 13 AMD64 under WSL2, the scenario selected `f5b66f3` and then
restored `cd4a3d4` with the original Xray and dnsmasq PIDs. Both negative
cases were rejected before a management service switch. The physical
ODROID and ARM64 were outside this run.

### Panel address, certificates and local DNS

Debian 13 AMD64 in isolated WSL2 namespaces exercised real Nginx workers
with the private TLS directory at `0700`. Authenticated requests returned
the exact public CA bytes for installer-generated and externally supplied
certificates. Anonymous requests, direct requests to the internal route
and a public-path symlink were denied. Missing public material returned
404. Both hostname and IP logins were exercised over TLS on 443 and 8443.

The LAN namespace scenario used Xray 26.11.9 and dnsmasq 2.91. A synthetic
client took the resolver address from DHCPv4 Option 6 and used it over UDP
and TCP for the managed panel name and the DIRECT and VPN resolver cases.
It also exercised editing and removing a local record and kept the existing
lease and Xray/dnsmasq processes across a fixture app switch. Windows Chrome
exercised the corresponding add, edit and delete controls.

Real OpenSSL checked SAN changes under the original CA, certificate reuse
for a port change, and replacement trust after explicit rotation. The
managed selector fixture exercised failure restoration, then a later app
switch and rollback after an address change. Compose rendered the legacy
migration and both HTTPS authorities. A real Compose launch and a full
clean installer run on 443 remain deployment checks.

## Guided DHCPv4 host preparation

- Debian 13 AMD64 in a disposable WSL source directory, with private mount
  and network namespaces, passed the full 233-test Python suite. The native
  regressions cover a read-only plan, explicit commit, failed readback,
  timeout without confirmation, idempotent retry, rollback after an
  interrupted file publication, and committed and unconfirmed reboot
  paths. The tests inject boot IDs, the clock and host observations.
- Netplan 1.1.2-7 ran against a temporary root with synthetic IPv4 and IPv6.
  The real `get` and networkd generator accepted the overlay, retained
  IPv6 address, route, DNS, RA and DHCPv6 settings, and regenerated the
  original DHCPv4 configuration after rollback. The test substitutes
  generation and simulated readback for live `netplan apply`.
- The isolated Linux package check assembled the app, verified the included
  systemd templates and read the pre-Netplan generation inventory.
- Windows passed the frontend build, eight unit tests and the focused
  Playwright LAN wizard scenario. It verifies editing and reviewing the
  plan, explicit commit after page reload, DHCP conflict handling, and
  restoration after router DHCP confirmation.

On an isolated Armbian ARM64 host, keep router DHCP available and record
the IPv4 address, route and DNS, and the IPv6 lease/RA configuration.
Exercise the [guided workflow](lan-gateway-trial.md#optional-kvazar-dhcpv4)
with one test client. Confirm trusted HTTPS after applying the static
configuration, then reboot and read it again. In another attempt, leave the
change unconfirmed and disconnect the management session. Verify automatic
return to DHCP after the deadline and repeat with a cold reboot inside the
confirmation window. Verify DNS, the upstream route and HTTPS after each
recovery. Complete the DHCP conflict, lease and manual router rollback
checks before trying a shared cutover.

The rollback readback follow-up passed 241 Python tests on Debian 13
AMD64 in private mount and network namespaces. The regressions verify
that a successful Netplan apply without a lease stays pending, boot-time
generation stays pending through delayed DHCP, and an existing static
IPv4 permits Kvazar DHCPv4 without rewriting Netplan. The boot regression
injects the boot ID and networkd state. A separate veth namespace check
confirmed the live iproute2 address, carrier, lifetime and default route
fields. The Windows Playwright LAN wizard scenario verified that the
network-restored message appears only after the pending state clears.

## Stage 7 LAN GATEWAY follow-up

### Devices and external DHCP

On 2026-12-05 Windows Chrome with Playwright exercised the browser against a
loopback HTTPS fixture. Controlled LAN responses covered `RUNNING` and
terminal device receipts, requested versus effective policy, missing binding
guidance and refresh, `VPN_ONLY` and `DIRECT`, and the two Option 3 and
rollback addresses. LAN teardown required confirmation of the restored router
route. The existing browser fixture continues to exercise live FastAPI
authentication separately.

The isolated Debian 13.8 AMD64 WSL2 LAN scenario ran in private mount and
network namespaces with Xray 26.11.9. Two synthetic clients exercised TCP
and UDP through VPN and DIRECT, policy switches, guarded Stop and LAN
rollback. Adding an ambiguous neighbor binding preserved the requested
DIRECT override, cleared its effective observation, and returned
`DEVICE_BINDING_UNVERIFIED`.

### Optional DHCPv4 and host setup

Playwright covered config validation, conflict feedback, explicit enable,
lease readback, selection of the active DHCP provider after a panel reload,
rollback review and the interlock before leaving LAN GATEWAY.
In the WSL2 network scenario dnsmasq 2.91 detected a competing test server,
served dynamic and reserved leases with Options 3 and 6, and shut down before
the guard was removed. Its process supervisor was injected.

Debian Docker Compose 2.26.1-4 accepted the deployment model with synthetic
settings. Debian Python 3.13.5 and OpenSSL 3.5.9 passed three installer checks
for HTTPS readiness, CA/address binding and private bridge selection. Bash
syntax validation passed. The Docker daemon, cold install on ODROID, its
elapsed time and the physical SNR trial remain pending.

### Sidebar and regression checks

Playwright checked chevron alignment and spacing and non-interactive group
labels in the sidebar and phone menu, in English and Russian at 320, 390, 768
and 1440 CSS pixels with light, dark and system themes. Six Playwright and
seven Vitest tests passed with the Windows TypeScript/Vite build. Ruff and
mypy passed. Windows pytest passed 183 checks with 21 platform skips.

### Native packaging upgrade

On isolated Debian 13 AMD64 WSL2 with systemd as PID 1 and Python 3.13.5,
the native installer installed `a790717` with checksum-verified cached Xray
26.11.9 and GeoAssets. The original `579f05b` updater rejected the 68,725-byte
`management.py` at the previous 65,536-byte cap. Its immediate predecessor,
`221b08c`, also exceeded that cap.

The fixed candidate's `sudo ./update.sh --check` validated 34 inputs while
the native agent, timer, and API socket were active and the native lock was
held. A synthetic 131,073-byte Python file was rejected without changing
service state or the selected generation. The real upgrade selected
`868cc073bd673be6b1e8263a` and retained `282ec11a89bced85d0217911` as the
rollback generation. The packaged module matched the checkout. The core
selection and HWID were preserved. Native registration, API socket enable,
and `doctor` passed in TEST. ARM64 and ODROID verification remain pending.

### LAN GATEWAY validation with a tagged provider rule

On ODROID at `e88e736`, the operator reproduced the same Xray exit 23 from
root and a transient systemd service with the API sandbox settings. Xray
reported a duplicate routing rule tag in the LAN candidate. The same failure
was reproduced on Debian AMD64 WSL2 with Xray 26.11.9 and a synthetic tagged
provider block rule. That profile passed TEST validation before the fix.

With the fix, Xray accepted the LAN candidate under both execution contexts.
The generated block rule scoped to the transparent inbound precedes its VPN
default and leaves the original rule's tag intact. A separate synthetic
profile containing duplicate tags in its source still failed with the
sanitized reason `XRAY_DUPLICATE_RULE_TAG`. The operator verification on
ODROID preceded the fix.

The namespace integration scenario passed `mode.prepare` with the tagged
provider rule while preserving the previous host mode and leaving forwarding
off. Subsequent LAN apply, VPN and DIRECT TCP/UDP paths, policy changes,
guarded Stop, and rollback passed with synthetic traffic.

### LAN GATEWAY shared routing precedence

In isolated Debian AMD64 WSL2 namespaces with Xray 26.11.9, one inherited
LAN client reached a provider DIRECT destination from the gateway's ordinary
address over TCP and UDP. Adding a local IP rule through `routing.update`
switched that same destination to VPN egress. Removing the rule restored
DIRECT. A separate destination used the profile's VPN fallback. Killing Xray
blocked both destinations for the inherited client, and Stop left a verified
guard. An explicit device DIRECT exception retained ordinary access. The
same scenario passed single-client GATEWAY and rollback checks.

The Windows production build, seven Vitest tests, and the Chromium LAN
wizard and device-policy Playwright scenario passed. Physical-client app
and egress verification on ODROID is pending.

### Upgrade with eight retained Stop receipts

On isolated Debian AMD64 WSL2 with systemd and Xray 26.11.9, `8361f6b`
returned `NATIVE_BUSY` for Start after eight completed Stop requests. The
native preflight, unregister, update, and register sequence kept the same
SQLite journal. The new app started Xray and ran a ninth Stop ahead of eight
pending ordinary jobs. All eight old receipts matched and same-key retries
returned their original IDs. The acceptance tests also fill the ordinary
receipt budget, verify the exact retention cutoff, and check HTTP 409 with
`STOP_RESERVE_EXHAUSTED`, UTC `retry_at`, and `Retry-After`.

### Profile-driven LAN DNS

Debian AMD64 WSL2 namespaces with pinned Xray 26.11.9 verified UDP and
TCP on the enrolled LAN address. Synthetic resolvers answered only on
their expected ordinary or VPN egress paths. After stopping the VPN peer
with Xray still running, a fresh remote name failed and a fresh DIRECT
name still resolved. After stopping Xray, Network no longer reported the
listener ready. The LAN guard and rollback scenario passed. Chromium
verified that the Option 6 hint was hidden while guarded and shown after
verified readiness. The real provider profile, ODROID, IPv6 and
application-managed encrypted DNS remain unverified for this change.

The shared-tag regression uses two synthetic IP-literal DoH URLs. It
verifies DIRECT for the domain-scoped resolver and the `auto` VPN balancer
for the default resolver, with rejection for an unsafe DIRECT default or
an unresolved rule condition. The Debian AMD64 WSL2 namespace scenario
used the same shared-tag routing with UDP upstream resolvers and pinned
Xray 26.11.9. LAN UDP and TCP queries used the intended paths. After
stopping the VPN peer, default queries failed over both transports and
the DIRECT resolver continued to work.

## Regression matrix

- Subscription tests cover malformed JSON, duplicate keys, bounds, media type,
  HTTP deny variants including 200 with a rejection body, missing HWID, fake
  clocks, exponential backoff, single flight, lease expiry, and restart across
  revocation. Include changed order, duplicate remarks, profile removal, and
  ambiguous identity.
- Endpoint tests cover default and fallback paths, balancers, observer selectors,
  indirect detours, multiple servers, DNS drift, mixed answers, unsupported
  stream options, and local-destination rejection. Use synthetic traffic endpoints and
  test the separate subscription HTTPS path.
- Adapter tests compare ordered subtrees and expected changes across fixtures.
  Include DNS, RU Direct, direct/block, sniffing, XHTTP, REALITY, and TCP
  fallback. Run Xray's config validation with pinned assets in integration.
- Fault injection covers Xray parse/start/health failure, lock contention,
  partial writes, power-loss-like interruption, revoked rollback, symlinks,
  checksums, and rerunning install/update/uninstall. Verify state preservation
  and that rollback never restores a forbidden generation.
- Network tests cover a one-interface path, TEST isolation, deliberate GATEWAY
  activation, TCP/UDP/DNS, IPv6 bypass, clean DIRECT, and boot/crash ordering.
  Test Docker before and after the gateway and compare owned/unowned host state
  before and after rollback.
- Security tests cover unauthorized socket peers, namespace identity mappings,
  oversize input, unsafe origins, CSRF, expired and replayed bootstrap tokens,
  log redaction, and sustained native operation during Compose shutdown.

Keep fixture domains under reserved example domains or local test-only names,
and use documentation-only IP ranges for static fixtures. Use only synthetic
IDs, keys, credentials and response bodies. When testing socket and route
semantics, bind or allocate addresses only inside the disposable environment.

## Optional LAN management listeners

On Debian 13 AMD64 in disposable mount and network namespaces, real Nginx
workers, Uvicorn, the built panel, and Chromium verified HTTP-only, HTTPS-only,
and both listeners. Chromium trusted a fixture CA through a private NSS
database. The scenario performed browser onboarding, login, authenticated
status and a typed Stop request with a synthetic native transport. Negative
checks covered off-LAN sources, unexpected Host, missing CSRF, an injected
forwarded scheme, and replaying each session token under the other scheme's
cookie name. In the same browser context, HTTPS first primed HSTS for the
hostname. After adding HTTP, the documented IPv4 URL opened and supported
login and management. The HTTP-only readiness probe used no CA.

The Linux managed-updater test exercised update and rollback with real
HTTP health requests and no CA, using test doubles for Docker, systemd,
and the native runtime. A deployment with a Docker daemon and a physical
ARM64 host remains pending.

To repeat the browser test on a disposable Debian host, build the panel
with `npm run build` in `frontend/`. Use a Python environment containing
the developer requirements and Playwright, plus Nginx, Chromium headless
shell, OpenSSL, curl, iproute2 and NSS certutil. Run from the repository root.

```bash
sudo unshare --mount --net --propagation private \
  env KVAZAR_PANEL_LISTENERS_DISPOSABLE=yes PYTHONPATH="$PWD" \
  "$PWD/.venv/bin/python" tests/integration/management_listeners.py \
  /usr/lib/chromium/chromium-headless-shell /usr/bin/certutil
```
