# ADR 0010 — Root-owned Git deployment

**Status** Accepted for manual deployments. The managed live-update path is
described below. Supersedes the archive-first workflow in ADR 0006.

**Date** 2026-12-03

## Context

The ODROID is a deployment server. Development, code review and automated
testing happen on a separate machine and in GitHub Actions. A verified
archive provided a safe source path with a manual export, digest transfer
and extraction for each revision. The installer verifies the ownership,
type and permissions of source files. It accepts a protected Git worktree
with the same layout.

## Decision

Use a fresh root-owned Git checkout at `/opt/kvazar-gateway`. Fetch from the
private repository using a dedicated read-only Deploy Key and pinned GitHub
SSH host key. Keep the key and checkout metadata under root control. Use
`git pull --ff-only` for updates, then compare the full resulting commit ID
with the independently approved revision before executing entry points.
This approval is a manual deployment gate. Git transport and the installer's
ownership checks do not replace it.

Run installation and updates directly from the protected checkout. Keep the
native runtime in its existing separate path. Its ownership checks, artifact
checksums, staging, activation and rollback controls still apply. The verified
archive workflow remains an alternative for transporting source without Git
access on the target. See [deployment instructions](../installation.md#migrate-to-the-protected-git-checkout).

## Consequences

Normal updates require GitHub access and an approved commit ID. A fetch can
advance the tree before the operator applies its revision. The runtime still
has its own selected generation. Source recovery and runtime rollback are
separate operations at stage 2. A fresh clone avoids transferring a
developer's Git configuration, hooks or unreviewed local work.

The future Deployment & Release Manager will verify signed release
provenance against trusted signing identities, support controlled automated
updates, and coordinate source and runtime rollback to a verified previous
release. Signature enforcement and unattended deployment are future
capabilities. See [the roadmap](../roadmap.md).

## Managed live app deployment

The operator adopts a verified installed pair and delegates routine source
selection to the configured protected origin. Automatic selection follows
protected `main` by default, stable tags published on its history, or `dev`
after explicit administrator opt-in on a development host. A selected
version is an exact Git commit, and the updater does not modify the source
checkout. Transport authentication and origin protection are the trust
boundary for this path. Signed release acceptance remains a later gate.
For SSH origins, the operator can record a root-protected OpenSSH config
path. The updater uses that config in its isolated Git environment with
batch authentication and strict host-key checking. The deploy key remains
in its existing location. The temporary candidate repository negotiates
the trusted origin's object format before downloading the protected branch.

Channel changes resolve the requested source and save the channel atomically
under the deployment lock. They preserve the installed pair, prior rollback
selection and compatibility baseline. Automatic updates require a fast-forward.
Across diverged branches the administrator must select a reviewed version
reachable from the destination branch. Rollback uses the saved local pair
independently of the configured channel. See [channel selection](../installation.md#choose-or-change-the-update-channel).

Panel address changes use the same deployment lock and journal, but stage
only a web release and preserve the paired app revision and app rollback
record. Each release binds a read-only public CA directory. Endpoint and
certificate changes keep private TLS material and CA signing keys in
separate root-owned directories. A CA rotation is a prepared operation
with an independently distributable public certificate and fingerprint.

The coordinated record ties the verified native app and local web image
releases together. Prepare replacements without stopping services. Keep
the systemd templates, persistent formats, and running Xray configuration
compatible as a precondition for changing a live host. The update restarts
the management stack under the existing locks and verifies both planes.
The durable switching record allows the updater to restore the previous
pair after a failed check or on the next invocation after interruption.

The installed controller owns the persistent-format compatibility rules.
When a release adds an approved digest, identify the affected transition in
its upgrade instructions. Refresh the controller through the existing
administrator operation from the verified checkout, then select that reviewed
revision for the app update. This keeps the compatibility decision under the
same trust boundary as the controller. See the
[controller procedure](../installation.md#refresh-the-installed-update-controller).

The managed updater reports the selected revision, progress, and recovery
result through the host console and its root-owned update log. The panel
displays the Management API's update availability observation and guides
operators to the host workflow. Browser-initiated app updates and a typed
readback of the deployment revision and update journal remain outside the
current contract.
