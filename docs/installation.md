# Native installation

The stage 2 installer prepares a private Xray binary, GeoAssets, a Python
virtual environment, service identities, persistent state and inactive systemd
templates and the native CLI. A new installation records TEST mode.
The services stay inactive until explicit native registration or start.
See [native management](native-core.md) for Stage 3 commands.

## One-command panel setup on a clean host

From the reviewed [root-owned checkout](#migrate-to-the-protected-git-checkout),
run the panel installer with the management LAN interface. Use one stable,
non-public IPv4 address on that interface, either configured statically or
reserved independently of Kvazar. This path is for a dedicated Debian 13
or Trixie-based Armbian host with systemd.

```bash
cd /opt/kvazar-gateway
sudo ./install.sh --panel --interface end0
```

The first install uses the reviewed source checkout. The default update
channel is `main`. For a development host, clone the `dev` branch, verify its
full commit ID, then run `sudo ./install.sh --panel --interface end0 --channel dev`.
See [update channels](#choose-or-change-the-update-channel) for later changes.

The default is HTTPS only on port 8443. Choose `--listeners http` for
HTTP only or `--listeners both` to enable both. `--http-port` defaults to
8080; `--port` controls HTTPS. For example:

```bash
sudo ./install.sh --panel --interface end0 --listeners http --http-port 8080
```

HTTP sends passwords, setup tokens, and session data in cleartext. Use it
only on a trusted LAN. The installer prints the HTTP URL using the LAN IPv4
address. HTTP-only setup, login, and management require no listener
certificate or CA. Use the printed URLs for the listeners you enabled.

For a verified release tree without Git metadata, supply its published commit
and your trusted Git origin in the same install command.

```bash
sudo ./install.sh --panel --interface end0 --installed-ref '<full release commit>' \
  --update-source 'https://github.com/OWNER/kvazar-gateway.git'
```

The installer installs the supported Debian Docker/Compose and DHCPv4
dependencies, prepares the native runtime in TEST, registers its services,
provisions the socket, and enables the selected management listeners. It uses the repository's
dedicated Docker profile and pinned image inputs. It reports the LAN URLs,
the public CA certificate path when HTTPS is enabled and, for an uninitialized
panel, a single-use administrator setup token. The installer
checks the setup endpoint and panel page on each selected URL and prints
elapsed host setup time. When HTTPS is enabled, transfer only
the public CA certificate over a trusted local channel such as an existing
SSH session. Trust it on the administration device, open the URL, and finish
account setup and TEST onboarding in the browser. The certificate is issued
for the selected IPv4 address. Replacing an expired certificate requires
the local TLS maintenance procedure and may require updating client trust.
See [HTTPS setup for admin devices](https-device-setup.md) for the first
trusted copy, certificate import, and Settings → HTTPS.

After TEST, the Network wizard leads through [the two-device trial](lan-gateway-trial.md).
Keep external DHCP for that trial and configure Option 3 on the router only
after it passes. Kvazar DHCPv4 starts disabled. A clean host with cached or
reachable package and image sources is the approximately 30-minute target.
Download, build and first browser setup time on physical ODROID remain
acceptance checks.
On an interrupted fresh install, retry the same interface, mode, and ports. Use the
[adoption procedure](#adopt-the-updater-on-an-existing-managed-installation)
for an established managed installation. [Debian Compose package](https://packages.debian.org/trixie/docker-compose)

## Direct RC1 upgrade through stable

For the owner **after publication and release qualification**. Keep the
primary Orange Pi on RC1 until then. This path requires an adopted native
and managed panel pair at `65c8b76`, the original RC1 controller and the
same protected origin. No reinstall, readoption or controller refresh
is required. Other controller inventories require separate review.

Have local console access, recovery media, a protected backup and space
for staging with both image sets retained. Keep the previous local images.
Finish native jobs and IPv4 confirmation. Check gateway and DHCP health.
A stopped or degraded GATEWAY cannot switch safely. Do not change router
settings, core artifacts or network mode to force the update.

Use the verified, root-owned `v1.0.0` source tree (a separate checkout
or [verified archive](release-candidate.md#prepare-and-verify-an-archive)).
The helper is supplied with that release. It is absent from the RC1
checkout. Obtain the full reviewed release commit independently. Run
from the verified directory. Check for the RC1 revision, `main` or
`stable`, and `pending: false`.

```bash
sudo /usr/bin/python3 -IB scripts/migrate_rc1.py status
```

Keep the same shell for the following commands. Substitute the approved
40-character commit ID. Preparation verifies the stable target before
saving the channel. It leaves an existing `stable` selection unchanged.

```bash
approved='<full reviewed v1.0.0 commit ID>'
sudo /usr/bin/python3 -IB scripts/migrate_rc1.py prepare "$approved" &&
  sudo kvazar-gateway update --check
```

Stop on any error or unexpected `new_revision`. Apply through the
installed controller with a second revision check before staging.

```bash
sudo /usr/bin/python3 -IB scripts/migrate_rc1.py apply "$approved" &&
  sudo /usr/bin/python3 -IB scripts/migrate_rc1.py status
```

Require `updated` (or `up_to_date` on repeat), the approved revision,
`stable` and no pending deployment. Verify administrator access, listener
trust, selected profile, rules, schedules, protected and DIRECT traffic,
DNS and lease continuity. The independent [observer](offline-recovery.md#independent-timer-observer)
remains optional and separately registered.

### Recovery after an RC1 migration attempt

Read status and the local update log first. A failed preparation may
leave the verified channel saved. On `restored` with RC1 current and
no pending deployment, no further app rollback is needed. If the switch
is pending or the new pair needs reversal, use the saved local pair.

```bash
sudo kvazar-gateway rollback
sudo /usr/bin/python3 -IB scripts/migrate_rc1.py status
```

`recovered` ends the interrupted operation. `rolled_back` switches to
the saved predecessor. Verify RC1 and service health before retrying.
Avoid a second rollback after success because it can switch forward.
Keep traffic guarded if verification fails. Rollback retains `stable`
and the current databases. To undo **only** a prior `main` to `stable`
change on RC1 with matching settings, use the same verified helper.

```bash
sudo /usr/bin/python3 -IB scripts/migrate_rc1.py restore-main
```

## Managed app and panel updates on ODROID

The panel installer records the installed revision and installs the stable
`/usr/local/bin/kvazar-gateway` command. The normal procedure is:

```bash
sudo kvazar-gateway update
```

The updater fetches the configured channel from the saved Git origin. Use
an explicit version from the selected history to pin a deployment. Use
`rollback` to restore the previous coordinated native and panel selection.

```bash
sudo kvazar-gateway update '<verified full commit or vMAJOR.MINOR.PATCH>'
sudo kvazar-gateway rollback
```

The first live-update protocol supports running LAN GATEWAY, including
Kvazar DHCPv4. It stages both releases before stopping the panel and native
API. It leaves Xray, dnsmasq, the guard, IPv4 configuration, native state,
leases, TLS, and the panel database in place. The candidate must preserve
the installed service templates, Compose layout and persistent formats,
and must reproduce the verified running Xray configuration. An incompatible
release is rejected before the management services stop.

The updater verifies LAN forwarding, Xray readiness, configured LAN DNS
and DHCP ownership, and checks each configured LAN URL and the actual
backend container. HTTPS uses the selected CA. If a check fails it restores both previous
selections. Output and `/etc/kvazar-gateway/app-update.log` record the exact
old, requested and installed revisions and the measured management
switching time. An interrupted switching journal is recovered by the next
`update` or `rollback` command. Run `update` again after a successful
interruption recovery if you still want the new revision. Keep the saved
previous images in the local Docker store.

### Choose or change the update channel

Use `--channel` with `install.sh --panel` or `install.sh --adopt-updates`.
The administrator chooses a trusted origin and branch for installed code.

| Channel | Default target | Explicit versions |
| --- | --- | --- |
| `main` (default) | Tip of `origin/main` | `origin/main`, a stable tag or a full commit ID on that branch |
| `dev` | Tip of `origin/dev` | `origin/dev` or a full commit ID on that branch |
| `stable` | Highest `vMAJOR.MINOR.PATCH` tag reachable from `origin/main` | Same as `main` |

Use the installed CLI to read the saved channel offline or change it under
the deployment lock. For example, to follow development builds:

```bash
sudo kvazar-gateway update --show-channel
sudo kvazar-gateway update --set-channel dev
```

Changing the channel resolves the target before saving the setting. An
unavailable branch or a missing stable release leaves the previous setting
in place. The command reports `new_revision` and `fast_forward` and leaves
both installed selections and their rollback history in place. Finish any
interrupted deployment before changing channels.

With `fast_forward: true`, run `sudo kvazar-gateway update --check` and then
`sudo kvazar-gateway update`. With `fast_forward: false`, such as when
returning from a development build ahead of `main`, verify the full target
commit and run `sudo kvazar-gateway update '<verified full commit ID>'`.
Explicit selection still requires a compatible release. Rollback restores
the previous pair locally and retains the saved channel for subsequent updates.

Older controllers need a one-time [refresh](#refresh-the-installed-update-controller)
from a reviewed checkout supporting the channel options.

### Refresh the installed update controller

`kvazar-gateway update` uses the installed controller, which fetches the
configured channel in a temporary Git repository. `git pull --ff-only` changes
the deployment checkout only. `update --check` reports the channel revision.
The live-update compatibility check runs during `update`, before services
switch.

Each controller recognizes a set of reviewed persistent-format file digests.
When a release adds a new digest, its upgrade instructions should identify
the transition and the approved checkout used to refresh the controller. A
persistent-format error on another transition needs compatibility review.

For example, the daily proxy restart calendar added an optional SQLite table
to `management_journal.py`. The previous controller rejected the new file
digest before switching services. The target's controller recognizes both
journal revisions. After verifying the target checkout, refresh from it and
select that same target explicitly:

```bash
(
  cd /opt/kvazar-gateway || exit
  approved='<full approved target commit ID>'
  changes=$(sudo git status --porcelain --untracked-files=all --ignored=matching \
    -- . ':(exclude)deploy/compose/.env') &&
    test -z "$changes" &&
    test "$(sudo git rev-parse HEAD)" = "$approved" &&
    sudo ./install.sh --refresh-update-controller &&
    sudo kvazar-gateway update "$approved"
)
```

The manual refresh updates the controller from the reviewed checkout. The
app and panel switch remains a separate operation. An existing installation
tracks its configured origin and revision ancestry. Switching an installation
from the private development history to a new public history requires a
reviewed migration with its own backup and rollback verification.

### Migrate a managed ODROID to 1.0.0

This procedure covers older deployments missing reviewed format digests.
For `v1.0.0-rc.1` follow the [direct stable upgrade procedure](#direct-rc1-upgrade-through-stable).
The original RC1 controller supports a saved `stable` channel but lacks
`--show-channel` and `--set-channel`. Qualification is still pending.

After review, use the protected checkout at the exact 1.0.0 revision. Wait
for pending native operations to finish, then refresh the installed update
controller and apply the reviewed app revision.

```bash
sudo ./install.sh --refresh-update-controller
sudo kvazar-gateway update '<verified full 1.0.0 commit>'
```

The controller refresh accepts the reviewed worker and receipt digests. The
app update retains existing native state, LAN configuration, TLS and the
installed core bundle. The existing refresh timer starts the separate
automatic GeoAssets check after the update. Verify the installed GeoIP and
GeoSite versions, last check and result in Updates. The rollback path for the
application is still `sudo kvazar-gateway rollback`. The timer is enabled
when the native services are registered.

### Adopt the updater on an existing managed installation

From the reviewed checkout containing the updater, run:

```bash
sudo ./install.sh --adopt-updates --installed-ref '<commit used for the installed app and panel>'
```

Use the commit from the last successful deployment. The adopter compares
the installed native source digests with that commit and checks the paired
running panel and pinned images. Supply `--update-source` to override the
checkout's origin and `--ca /absolute/path/to/ca.pem` if managed HTTPS uses
a different trusted CA. Adoption leaves the current release and the LAN
running. Once adopted, use the coordinated commands above for app updates.

### Use a dedicated OpenSSH config for a private origin

On a clean install or during adoption, add `--ssh-config /root/.ssh/kvazar-gateway.conf`
when the trusted update origin uses SSH. For example, from the protected checkout:

```bash
sudo ./install.sh --adopt-updates --installed-ref '<installed revision>' \
  --ssh-config /root/.ssh/kvazar-gateway.conf
```

Use the protected origin's existing OpenSSH config. The updater requires a
regular file and root-owned, non-writable-by-others parent directories.
Keep the deploy key, pinned `UserKnownHostsFile`, and any files included by
the config under root control. The updater stores only the absolute config
path and uses `ssh -F` with batch mode and strict host-key checking. It uses
its own Git environment and supports both SHA-1 and SHA-256 origins.

For a host that has already adopted updates, run these from the trusted
checkout containing the SSH repair:

```bash
sudo ./install.sh --repair-update-ssh --ssh-config /root/.ssh/kvazar-gateway.conf
sudo kvazar-gateway update
```

The repair refreshes the installed updater and changes only its SSH setting.
It can be repeated to correct the path. Subsequent updates and rollbacks use
the normal CLI commands. Authentication, host-key and Git object-format
errors are reported with fixed messages in the console and update log.
Fetch and persistent-format compatibility checks run before staging or stopping services.

### Verify the live update on a test LAN

Keep Kvazar DHCPv4 serving and the router DHCPv4 server disabled for the
whole trial. Record one test client's lease, default route, DNS, and a
timestamped stream of traffic through Xray. On the ODROID record the
service PIDs and run the update:

```bash
sudo systemctl show -p MainPID kvazar-gateway-xray-transparent.service kvazar-gateway-dhcpv4.service
sudo kvazar-gateway update
sudo systemctl show -p MainPID kvazar-gateway-xray-transparent.service kvazar-gateway-dhcpv4.service
```

Compare the PIDs, lease expiration and packet gaps. Connect a second
client with a fresh MAC and verify that it gets a lease with the expected
Option 3 gateway and Option 6 DNS. Check UDP and TCP LAN DNS if configured,
trusted HTTPS, and the device policy shown in the panel. Run update again
to verify `up_to_date`, then use an explicitly reviewed compatible ref.
In an isolated acceptance environment, exercise a post-switch health
failure and confirm both previous selections return with the lease and
panel state intact. Record the observed dataplane interruption separately
from the reported management switching time.

## Platform and prerequisites

The initial targets are Debian 13 Trixie and Trixie-based Armbian on ARM64 and
AMD64. The installer checks the Debian release, kernel and userspace architecture,
Python 3.13, systemd as PID 1, and at least 256 MiB free under `/opt`.
The machine needs configured Debian package sources and verified HTTPS access
to GitHub's official artifact endpoints. For Git deployment, also provide Git.
Private origins using SSH require the OpenSSH client and outbound SSH access.
Prepare the
[protected checkout](#migrate-to-the-protected-git-checkout) before running
preflight or privileged entry points.

Use the preflight to check nftables, NFT socket, NFT TPROXY, IPv4 policy routing
and optional TUN without loading modules. Missing or unverified interception
features are diagnostic in stage 2 and block future GATEWAY activation pending
verification. The package bootstrap uses apt to install missing
`python3`, `python3-venv`, `ca-certificates`, `iproute2` and `kmod`. Review the
distro's nftables service and configuration before installing or activating
it in stage 5. This keeps nftables package service hooks outside stage 2.

## Commands

| Invocation | Behavior |
| --- | --- |
| `./install.sh --check` | Read-only prerequisite and conflict report. Exit 1 for unmet required prerequisites. A missing Python reports partial checks. |
| `./install.sh --dry-run` | Read-only plan. Missing installable packages are reported as planned work. Platform or safety conflicts still fail the check. |
| `sudo ./install.sh` | Install missing packages and prepare missing native components. Verify existing installations and retain their selected versions and data. |
| `sudo kvazar-gateway update [ref]` | Prepare and apply the trusted native and panel update on an adopted host. |
| `sudo kvazar-gateway rollback` | Restore the previous coordinated native and panel selection. |
| `sudo ./update.sh --check` | Verify the candidate native file inventory, source permissions, per-file size limits, and artifact manifest. |
| `sudo ./update.sh` | Verify and stage changed native templates and the manifest in a new app generation. Keep the current Xray and GeoAssets selection. |
| `sudo ./update.sh --rollback` | Switch back to the previous verified app generation. |
| `./scripts/doctor.sh` | Read-only platform, artifacts, permissions, kernel, systemd template, Docker and identity report. Run with sudo to inspect protected state. |
| `sudo ./uninstall.sh` | Remove the managed runtime and volatile state. Preserve settings, HWID, user data and locked identities for reinstall. |
| `sudo ./uninstall.sh --purge` | Warn and remove the owned runtime, state, settings, HWID and managed service identities. Back up required data first. |

`--check`, `--dry-run`, and doctor use read-only probes. They take no mutation
lock and contact no release endpoint. Preflight checks the source permissions
and required files using the same rules as install. Non-root diagnostics report
protected state separately. Use `sudo ./install.sh --dry-run` from the reviewed
checkout for a full preflight when persistent state already exists. Without Python,
the shell reports a partial preflight and can bootstrap Debian Python during
installation before completing the native-state checks. Read-only
diagnostics show volatile state as absent after a reboot until the installer
or future systemd units create it. Apt updates the index only if a required
package is missing. Distribution package dependencies stay installed after
removal.

Run `sudo ./update.sh --check` from the reviewed, root-owned candidate checkout
before stopping the web service, disabling the API socket, or unregistering the
native units. This check can run while those services are active. It validates
the source payload and leaves the installed selection and services untouched.
Each packaged Python module is limited to 128 KiB. Each unit, tmpfiles rule,
and the artifact manifest is limited to 64 KiB.
Apply the normal upgrade prerequisites before running `sudo ./update.sh`.

## Paths and ownership

| Path | Purpose |
| --- | --- |
| `/opt/kvazar-gateway/` | Root-owned Git checkout of the reviewed deployment revision. |
| `/root/.ssh/kvazar-gateway*` | Dedicated deployment key pair, SSH client settings and pinned GitHub host key. |
| `/opt/kvazar-stage2.*/repo/` | Optional archive-based source for offline source transfer. |
| `/opt/kvazar-gateway-runtime/app/selection/current/` | Root-controlled venv, artifact manifest and systemd templates. |
| `/opt/kvazar-gateway-runtime/xray/selection/current/` | Verified Xray binary and paired GeoIP and GeoSite files. |
| `/etc/kvazar-gateway/` | Root-owned settings and persistent HWID, readable by the dedicated agent group where needed. |
| `/var/lib/kvazar-gateway/` | Persistent agent data and separate Xray configuration directory. |
| `/run/kvazar-gateway/` | Volatile state and future Unix socket hierarchy. |
| `/run/kvazar-gateway-native.lock` | Root-only advisory lock shared by all native mutating commands. |

Units have project-specific names and are stored under the selected app
generation. The installer checks loaded units, unit search paths, and exact,
prefix and service-wide drop-ins. Treat reported site-wide policy as a host
conflict to review before installing. The installer verifies the staged units
with `systemd-analyze verify`. Xray has a dedicated account, no ambient
capabilities and a configuration existence check. The CLI registers units only on explicit
request and starts TEST listeners after validated configuration activation.
Transparent binding, socket marking and kernel configuration need separate
privilege review in stage 5. Keep the TEST service unprivileged and validate
any future capability grant against the pinned Xray release and target kernel.
See [ADR 0007](adr/0007-private-runtime-and-independent-artifacts.md).

Global Xray binaries, GeoAssets and services belong to their existing
deployment. Kvazar uses private paths throughout and reports the common global
paths in diagnostics. The project creates neither a global Xray alias nor a
shared GeoAssets directory.

## Independent Xray and GeoAssets management

The clean-install manifest pins the upstream Xray 26.11.9 pre-release for
AMD64 and ARM64, and Loyalsoldier GeoIP and GeoSite 202612012205. The SHA-256 values were
cross-checked against the publishers' checksum attachments and GitHub asset
digests. The upstream releases provide the archive names and checksums.
[Artifact manifest](../deploy/manifests/artifacts.toml) ·
[Xray 26.11.9](https://github.com/XTLS/Xray-core/releases/tag/v26.11.9) ·
[Loyalsoldier 202612012205](https://github.com/Loyalsoldier/v2ray-rules-dat/releases/tag/202612012205)

| Invocation | Behavior |
| --- | --- |
| `./scripts/update-xray.sh --check` | Show installed version and official digest, list compatible stable and pre-release entries from the recent GitHub catalog, and report a newer stable candidate. |
| `sudo ./scripts/update-xray.sh` | Explicitly select a newer official stable Xray if found. |
| `sudo ./scripts/update-xray.sh --version 26.11.9` | Select an explicit official version, including a pre-release when explicitly named. |
| `sudo ./scripts/update-xray.sh --rollback` | Restore the previous verified Xray and GeoAssets generation together. |
| `sudo ./scripts/update-geoassets.sh` | Select the two pinned GeoAssets from the reviewed source manifest. |
| `sudo ./scripts/update-geoassets.sh --geoip` or `--geosite` | Select only the requested pinned asset while retaining the other installed asset. |

An alternate GeoAssets publisher can be reviewed and pinned in the manifest
as a specific GitHub repository, tag, artifact URL and SHA-256. Independent Xray
selection uses only the official XTLS catalog and checks each asset's published
SHA-256 and ELF architecture. The core generation records exact versions,
source URLs, download checksums and installed-file checksums. Reinstall keeps
this selection. Ordinary uninstall removes the generations and their selection.
An installation after uninstall starts with the deployment manifest's pins.
Automatic selection and download on a schedule are disabled.

Each successful Xray, GeoIP or GeoSite change publishes a complete bundle and
makes the previous bundle available. Rollback switches to that immediate
predecessor, including all three versions. For example, after changing Xray,
then GeoIP, then GeoSite, the first rollback reverses the GeoSite change and
keeps the already selected Xray and GeoIP versions. A second rollback switches
back to the newer bundle if it passed integrity checks. History holds one
predecessor. `doctor` reports all three versions of each available bundle.

New downloads require GitHub access. Rollback uses verified local files.
During Stage 3 TEST, core changes with registered Kvazar services validate
the currently authorized configuration using the staged bundle and check
listener readiness after switching. Application deployment remains offline
with its units unregistered. See [native artifact management](native-core.md#artifact-changes-and-recovery).

## Migrate to the protected Git checkout

The ODROID is a deployment host. Review code and run development tests on a
separate machine and in GitHub Actions. Before deployment, obtain the full
approved commit ID from that trusted review workflow. A branch name or the ID
returned by the target's fetch cannot establish approval.

### Preserve the existing checkout

Inspect the current tree from the account that owns it. The example uses the
path `/opt/kvazar-gateway` and the deployment branch `main`.
If the old tree is elsewhere, inspect it at its actual path and leave it
there. Preserve local work through the normal development workflow.

```bash
cd /opt/kvazar-gateway
git --no-optional-locks status --short --untracked-files=all --ignored=matching
git log -1 --oneline
cd /
```

The migration renames the old tree to `/opt/kvazar-gateway.previous` without
changing its files or ownership. Clone fresh so the old working files, Git
settings, hooks and objects never become input to privileged deployment.
Existing native state under `/etc/kvazar-gateway` and `/var/lib/kvazar-gateway`
stays in place. If Git or SSH is missing, install `git` and `openssh-client`
from the configured Debian package sources before proceeding.

### Configure the read-only Deploy Key

For a public origin, continue to [clone and verify](#clone-and-verify-the-approved-commit)
using HTTPS. For a private GitHub origin, configure a dedicated Deploy Key.

Start a root login shell with `sudo -i`. The commands below create a key
dedicated to this checkout and a separate SSH configuration. If a target file
already exists, inspect the existing setup before retrying.

```bash
(
  set -euo pipefail
  [[ $EUID == 0 ]]
  umask 077
  ssh_dir=/root/.ssh
  test ! -L "$ssh_dir"
  install -d -o root -g root -m 0700 "$ssh_dir"
  for name in kvazar-gateway kvazar-gateway.pub kvazar-gateway.conf kvazar-gateway.known_hosts; do
    test ! -e "$ssh_dir/$name" && test ! -L "$ssh_dir/$name" || exit 1
  done
  ssh-keygen -q -t ed25519 -N '' -C 'Kvazar Gateway deployment (ODROID)' -f "$ssh_dir/kvazar-gateway"
  set -o noclobber
  cat > "$ssh_dir/kvazar-gateway.known_hosts" <<'HOST_KEY'
github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl
HOST_KEY
  cat > "$ssh_dir/kvazar-gateway.conf" <<'SSH_CONFIG'
Host github.com
    HostName github.com
    User git
    IdentityFile /root/.ssh/kvazar-gateway
    IdentitiesOnly yes
    IdentityAgent none
    ForwardAgent no
    BatchMode yes
    StrictHostKeyChecking yes
    HostKeyAlgorithms ssh-ed25519
    GlobalKnownHostsFile /dev/null
    UserKnownHostsFile /root/.ssh/kvazar-gateway.known_hosts
SSH_CONFIG
  ssh-keygen -lf "$ssh_dir/kvazar-gateway.known_hosts"
  cat "$ssh_dir/kvazar-gateway.pub"
)
```

Compare the displayed fingerprint with GitHub's published Ed25519 fingerprint
before the first connection. If GitHub rotates the host key, verify the
replacement through GitHub's documentation. Keep strict host verification
enabled. [GitHub SSH fingerprints](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints).

On the review machine, open the repository's **Settings → Deploy keys →
Add deploy key**. Enter a title that identifies the ODROID and paste the
displayed `.pub` line. Leave **Allow write access** unchecked. Keep the
private key on the ODROID, accessible only to root. Revoke a retired or
compromised key in the repository settings.
[GitHub Deploy Key setup](https://docs.github.com/en/authentication/connecting-to-github-with-ssh/managing-deploy-keys#deploy-keys).

### Clone and verify the approved commit

In a root login shell, substitute the GitHub repository owner, the full
approved commit, and the account that owns the existing checkout. For a
private origin, uncomment both SSH settings and use the Deploy Key configured
above. The first remote check confirms read access and the approved branch tip
before renaming the old tree. The check after clone also covers a branch
advance during the migration.

```bash
(
  set -euo pipefail
  [[ $EUID == 0 ]]
  umask 022
  repository='OWNER/kvazar-gateway'
  approved='<full commit ID approved on the review machine>'
  previous_owner='<account that owns the old checkout>'
  checkout=/opt/kvazar-gateway
  backup=/opt/kvazar-gateway.previous
  remote="https://github.com/$repository.git"
  transport=()
  # remote="git@github.com:$repository.git"
  # transport=(-c 'core.sshCommand=/usr/bin/ssh -F /root/.ssh/kvazar-gateway.conf')
  [[ $approved =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]
  test -d /opt && test ! -L /opt
  owner_mode=$(stat -c '%u:%a' -- /opt)
  [[ $owner_mode =~ ^0:([0-7]{1,4})$ ]]
  (( (8#${BASH_REMATCH[1]} & 022) == 0 ))
  advertised=$(git "${transport[@]}" ls-remote --exit-code "$remote" refs/heads/main)
  [[ $advertised == "$approved"$'\trefs/heads/main' ]]

  if [[ -e $checkout || -L $checkout ]]; then
    [[ -d $checkout && ! -L $checkout ]]
    [[ $(stat -c '%u' -- "$checkout") == "$(id -u -- "$previous_owner")" ]]
    [[ ! -e $backup && ! -L $backup ]]
    mv -T -- "$checkout" "$backup"
  fi
  git clone --branch main --single-branch --no-tags --no-recurse-submodules \
    --template= "${transport[@]}" -c core.hooksPath=/dev/null -- "$remote" "$checkout"
  actual=$(git -C "$checkout" rev-parse --verify HEAD)
  [[ $actual == "$approved" ]]
  unsafe=$(find "$checkout" \( ! -uid 0 -o ! -gid 0 -o \( \( -type f -o -type d \) -perm /022 \) \) -print -quit)
  [[ -z $unsafe ]]
  changes=$(git -C "$checkout" status --porcelain=v1 --untracked-files=all --ignored=matching)
  [[ -z $changes ]]
  printf 'Approved deployment checkout: %s\n' "$actual"
)
```

Proceed only after the block prints the approved revision. Exit the root
shell and follow the [ODROID rehearsal](#first-odroid-rehearsal).
If migration stops after the rename, retain the backup. Retry the clone and
verification after moving any failed clone aside. To abandon the migration,
first move any failed clone to an unused path and restore the old directory
name with `sudo mv -T -- /opt/kvazar-gateway.previous /opt/kvazar-gateway`.
The restored user-owned tree is suitable for recovering local work. Use a
verified root-owned source for any privileged Kvazar operation.

## Update from the protected Git checkout

Use one root deployment session at a time. Review the intended revision and
its GitHub Actions results away from the ODROID. When ready, run the following
in a root login shell. Set the expected URL to the same HTTPS or SSH origin
used to clone the checkout and enter the approved commit. The status
checks include ignored files and stop on local changes so the server remains
a clean deployment checkout. The native lock protects runtime operations
and does not cover the preceding Git fetch.

```bash
(
  set -euo pipefail
  [[ $EUID == 0 ]]
  umask 022
  approved='<full commit ID approved on the review machine>'
  remote='https://github.com/OWNER/kvazar-gateway.git'
  [[ $approved =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]
  [[ ! -L /opt && ! -L /opt/kvazar-gateway ]]
  owner_mode=$(stat -c '%u:%a' -- /opt)
  [[ $owner_mode =~ ^0:([0-7]{1,4})$ ]]
  (( (8#${BASH_REMATCH[1]} & 022) == 0 ))
  cd /opt/kvazar-gateway
  [[ -d .git && ! -L .git ]]
  unsafe=$(find . \( ! -uid 0 -o ! -gid 0 -o \( \( -type f -o -type d \) -perm /022 \) \) -print -quit)
  [[ -z $unsafe ]]
  [[ $(git symbolic-ref --quiet --short HEAD) == main ]]
  [[ $(git remote get-url origin) == "$remote" ]]
  changes=$(git status --porcelain=v1 --untracked-files=all --ignored=matching)
  [[ -z $changes ]]
  previous=$(git rev-parse --verify HEAD)
  printf 'Previous deployment source revision: %s\n' "$previous"
  git pull --ff-only --no-rebase --no-recurse-submodules origin main
  actual=$(git rev-parse --verify HEAD)
  printf 'Fetched deployment source revision: %s\n' "$actual"
  [[ $actual == "$approved" ]]
  changes=$(git status --porcelain=v1 --untracked-files=all --ignored=matching)
  [[ -z $changes ]]
  ./update.sh --check
  ./install.sh --dry-run
  ./update.sh
  ./scripts/doctor.sh
)
```

If Git refuses the fast-forward or the new ID differs from the approved one,
stop before running installer commands. A completed pull can advance the
working tree while the installed runtime remains on its previous generation.
Have the exact new revision reviewed before applying it. If needed, use
`git switch --detach <previous-approved-commit>` from the clean root-owned
tree to recover access to previously reviewed scripts. Resolve the deployment
branch through the review workflow before resuming the main-branch update.
See [Git fast-forward options](https://git-scm.com/docs/git-pull).

## Offline source transfer

On the trusted review machine, export the reviewed revision using Git's
built-in tar format. Record the SHA-256 through your trusted review workflow.
The archive carries the installer, deployment inputs and synthetic fixture.
Use this option when the target cannot fetch the source Git repository.
Installation still needs access to Debian packages and pinned upstream
artifacts when they are absent.

```bash
reviewed_commit='<full reviewed commit ID>'
git archive --format=tar --output=kvazar-stage2.tar "$reviewed_commit" -- \
  install.sh update.sh uninstall.sh scripts agent deploy tests/fixtures
sha256sum kvazar-stage2.tar
```

Transfer the archive to the target. Supply the digest recorded on the review
machine. The target verifies a private root-owned copy before extraction and
then makes the verified tree readable for preflight. Use a fresh directory
for each reviewed revision.

```bash
archive=/absolute/path/to/kvazar-stage2.tar
expected_sha256='<SHA-256 recorded on the review machine>'
stage=$(sudo /bin/bash -s -- "$archive" "$expected_sha256" <<'STAGE'
set -euo pipefail
[[ $2 =~ ^[0-9a-f]{64}$ ]]
umask 077
stage=$(mktemp -d /opt/kvazar-stage2.XXXXXXXX)
install -o root -g root -m 0600 -- "$1" "$stage/source.tar"
printf '%s  %s\n' "$2" "$stage/source.tar" | sha256sum --strict --check --status
install -d -o root -g root -m 0755 "$stage/repo"
(
  umask 022
  tar --extract --file "$stage/source.tar" --directory "$stage/repo" \
    --no-same-owner --no-same-permissions
)
chmod 0755 "$stage"
printf '%s\n' "$stage/repo"
STAGE
) && cd -- "$stage"
```

The shell starts reading an entry point before its internal guards can run.
Use the printed root-owned path for privileged commands. Every source parent
must be root-owned and protected against modification by other users. A Git
clone owned by a login user fails preflight even if an individual file has mode
`0644`. A group-writable file such as mode `0664` independently fails the same
check. On staging failure, stop and compare the transferred archive with the
recorded digest before proceeding.

## First ODROID rehearsal

Use an authorized maintenance window and the verified Git checkout above.
Run the preflight as the normal login user. A check can exit 1 when an
installable dependency is missing. Review any prerequisite failure and require
the dry run to pass before running the installer.

```bash
cd /opt/kvazar-gateway
./install.sh --check
./install.sh --dry-run && sudo ./install.sh && sudo ./scripts/doctor.sh
```

Verify the staged unit syntax, Xray version and the two GeoAssets through the
synthetic Xray fixture. The fixture runs in config-test mode without opening
proxy listeners.

```bash
runtime=/opt/kvazar-gateway-runtime
units="$runtime/app/selection/current/units"
core="$runtime/xray/selection/current"
sudo env SYSTEMD_UNIT_PATH="$units:" systemd-analyze verify "$units"/kvazar-gateway-*
sudo -u kvazar-xray "$core/xray" version
fixture_dir=$(mktemp -d)
install -m 0644 tests/fixtures/xray-stage2-smoke.json "$fixture_dir/smoke.json"
chmod 0755 "$fixture_dir"
sudo -u kvazar-xray env XRAY_LOCATION_ASSET="$core" "$core/xray" run -test \
  -config "$fixture_dir/smoke.json"
unlink "$fixture_dir/smoke.json"
rmdir "$fixture_dir"
systemctl show -p LoadState --value kvazar-gateway-xray.service
sudo ./install.sh
sudo ./scripts/doctor.sh
```

Expect Xray 26.11.9 on a fresh machine, verified asset digests, staged units,
TEST mode and `not-found` for the unregistered unit. Keep real subscription
data out of this rehearsal. Leave the SNR, DHCP, forwarding, sysctls and
network rules untouched.

## Recovery

A download, archive or staging failure before selection leaves an existing
generation active. Fix the issue reported by the command and rerun it. An
initial install interrupted between components can leave valid managed state
and an existing HWID. Rerunning install from the same verified copy resumes
preparation and preserves that identity. An incomplete Linux account needs
operator inspection of `getent passwd`, `getent group`, and the protected
ownership record before retrying. Unexpected ownership or an invalid HWID
requires verifying the original data or restoring it from a protected backup.

Use `sudo ./update.sh --rollback` for an app change or
`sudo ./scripts/update-xray.sh --rollback` for a core change. A verified
predecessor can replace a damaged current generation. The damaged generation
leaves rollback history. If the predecessor fails verification, the selector
stays in place. On an unsuccessful first rehearsal without a previous version,
use `sudo ./uninstall.sh` to remove the managed runtime and keep the generated
identity for the next attempt.

After interruption during removal, repeat the same uninstall invocation from
the verified checkout or archive. Removal first detaches managed roots into protected sibling
directories. Purge detaches private data before releasing the account IDs.
The installer reports unfinished removal and waits for that operation to
complete. Treat a checksum or ownership conflict as a reason to compare the
installed files and known release evidence before recovery.

Runtime rollback changes the selected generation. It does not change Git
`HEAD` or replace the reviewed source. Source recovery and runtime rollback
are separate operations until the future
[Deployment & Release Manager](adr/0010-root-owned-git-deployment.md) coordinates them.

### Recover the legacy Stage 6 API runtime directory

On an existing TEST installation, the old global API tmpfiles rule can leave
`/run/kvazar-gateway` without `.kvazar-managed` after reboot. The API can
serve status while native validation rejects that directory. Use the fixed,
approved revision in the root-owned checkout. Compare its full commit ID
with the approved ID before running the recovery commands.

```bash
cd /opt/kvazar-gateway
sudo git pull --ff-only
sudo git rev-parse HEAD
```

Wait for any panel operation to finish. Run the following in a Bash shell
from the checkout. The repair validates the installed legacy units and
tmpfiles link, the provisioned API identity, and the precise directory and
socket layout. It adds the native marker in place. The socket directory
inode, Compose mounts, web database, subscription, HWID, and selected
profile are preserved. The updater requires both the API socket and the
native systemd units to be unregistered. The API is briefly unavailable
during app selection and re-enabling.

```bash
(
  set -euo pipefail
  cd /opt/kvazar-gateway
  kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
  sudo ./update.sh --check
  sudo "$kg" --json status | python3 -c \
    'import json,sys; sys.exit(json.load(sys.stdin)["operating_mode"] != "TEST")'
  sudo systemctl stop kvazar-gateway-refresh.timer
  timeout 240s bash -ec '
    while :; do
      case "$(systemctl show -p ActiveState --value kvazar-gateway-refresh.service)" in
        inactive|failed) exit 0 ;;
        active|activating|deactivating|reloading|refreshing) sleep 1 ;;
        *) exit 1 ;;
      esac
    done
  '
  sudo bash scripts/management-socket.sh repair-runtime
  sudo bash scripts/management-socket.sh disable
  sudo "$kg" stop
  sudo "$kg" --json status | python3 -c \
    'import json,sys; s=json.load(sys.stdin); sys.exit(s["xray_active"] or s["running_requested"])'
  sudo "$kg" unregister
  sudo bash update.sh
  sudo "$kg" register
  sudo bash scripts/management-socket.sh enable
  sudo "$kg" validate
  sudo "$kg" start
  sudo systemctl is-active kvazar-gateway-api.socket kvazar-gateway-refresh.timer
  sudo "$kg" status
)
```

Expect a valid configuration, active API socket, and ready TEST listeners.
Reload the panel and verify authenticated status with the existing account.
If repair reports an ownership or layout conflict, inspect the reported
path before proceeding. The command leaves unexpected entries in place.
The installed socket now initializes the marked parent before binding,
including on an empty `/run`.

If the repair succeeded and `update.sh` reported conflicting registered
native units, resume at `sudo "$kg" unregister` with `kg` set as above.
Disabling the API removed the legacy socket links and tmpfiles rule that
the repair command requires. Native registration after the update
reenables the refresh timer.

## Docker

Doctor detects the Docker CLI and the system-wide Compose CLI plugin through
their installed paths. Install Docker in a separate approved operation using
the Debian instructions for Docker Engine and the Compose plugin. Users and
groups remain under the administrator's control. The native installer does
not start Compose or alter host network configuration.
[Docker Engine on Debian](https://docs.docker.com/engine/install/debian/).

### Enable managed Stage 6 web startup

Use the reviewed, root-owned deployment checkout and the existing
[Stage 6 Compose settings](management-api.md#local-deployment). The managed
service uses rootful Docker and its system-wide Compose plugin without UID
remapping. For GATEWAY use the [dedicated Docker profile](adr/0012-docker-and-gateway-coexistence.md).
Persist the configured LAN IPv4 address in the host's network configuration.
Keep the existing `/var/lib/kvazar-web` database and `/etc/kvazar-web/tls` files.
Wait for ongoing web operations to finish before changing the deployment.

For a running manual deployment, use its Compose project name. If it was
explicitly selected with `-p` or an exported `COMPOSE_PROJECT_NAME`, record
that value as `COMPOSE_PROJECT_NAME` in `deploy/compose/.env`. Find the name
of the existing project with `sudo docker compose ls --all`. An ordinary
run from the repository Compose file uses `compose` by default. Keep the
same name for the lifetime of the managed deployment.

From the candidate checkout, with both images already present locally and
the native API socket provisioned, run the following. For a first install,
prepare both images with the build and pull commands under upgrade below.

```bash
cd /opt/kvazar-gateway
sudo chown root:root deploy/compose/.env
sudo chmod 0600 deploy/compose/.env
sudo systemctl is-active docker.service
sudo systemctl is-active kvazar-gateway-api.socket
sudo bash scripts/management-web.sh enable
sudo systemctl is-enabled kvazar-gateway-web.service
sudo systemctl is-active kvazar-gateway-web.service
```

`enable` resolves the existing settings, records local image IDs, and
installs a protected deployment under `/etc/kvazar-web/deployment`. It
adopts the same Compose project and may recreate its containers once. At
boot the service waits for Docker, the assigned LAN address and a successful
read-only native socket request as the configured backend UID and GID.
It uses the installed settings and local images with builds and pulls
disabled. If readiness fails, inspect `journalctl -u kvazar-gateway-web.service -b`,
correct the reported condition, and start the service again.

### Stop, upgrade and roll back the web deployment

Stop and resume the web stack independently of Xray and the refresh timer.
Use `disable` when it should also stay stopped at the next boot.

```bash
sudo systemctl stop kvazar-gateway-web.service
sudo systemctl start kvazar-gateway-web.service
# Stop now and at subsequent boots when needed.
sudo bash scripts/management-web.sh disable
```

For a web upgrade, prepare the new images explicitly from the approved
checkout, keeping `.env` and its project name. An explicit `enable` then
switches the managed deployment and restarts the two services. The current
and previous selections share the existing TLS and database paths. Check
database compatibility before installing a future backend with migrations.
Keep both sets of local images available through the rollback window.

```bash
cd /opt/kvazar-gateway
sudo docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yml build backend
sudo docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yml pull nginx
sudo bash scripts/management-web.sh enable
```

Verify trusted HTTPS and authenticated status after an upgrade. If needed,
select and restart the preceding managed deployment with the same project
and persistent state.

```bash
sudo bash scripts/management-web.sh rollback
```

To roll back the first adoption, disable the managed service and resume the
original project using its previous local images and settings.

```bash
sudo bash scripts/management-web.sh disable
sudo docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yml up -d --no-build --pull never
```

Before a separate native upgrade that requires disabling the API socket,
stop the web service. After native registration and socket re-enabling,
start the web service again. The installed web release stays selected across
that maintenance. See the [reboot and independent stop checks](stage6-deployment-smoke.md#managed-web-reboot-and-independent-stop).

### Upgrade with a full Stop reserve

The upgraded native app opens the existing operation journal with 16 dedicated
Stop slots. Retained receipts and idempotency keys stay in the same journal.
If the host is in LAN GATEWAY, complete the [LAN teardown and DIRECT transition](lan-gateway-trial.md)
before native maintenance. In a verified stopped TEST or DIRECT state, skip the
redundant Stop request and let `unregister` quiesce the runtime during upgrade.

```bash
(
  set -e
  cd /opt/kvazar-gateway
  kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
  sudo ./update.sh --check
  sudo systemctl stop kvazar-gateway-web.service
  sudo bash scripts/management-socket.sh disable
  sudo "$kg" unregister
  sudo ./update.sh
  sudo "$kg" register
  sudo bash scripts/management-socket.sh enable
  sudo systemctl start kvazar-gateway-web.service
)
```

Update the backend image from the same approved checkout using the managed
web upgrade above to show the new error and its retry time over HTTPS.
