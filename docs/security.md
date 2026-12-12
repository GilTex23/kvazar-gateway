# Security model

## Trust boundaries

| Boundary | Required control |
| --- | --- |
| Browser to Nginx | LAN management address and source restrictions, exact-origin checks, and trusted TLS by default. Opt-in HTTP carries management data in cleartext. No public publish or router port forward. |
| Backend to Gateway Agent | One pathname Unix socket, dedicated service identity, filesystem permissions, kernel peer credentials, and typed operations. |
| Agent to Remnawave | Host-provisioned origin and address policy, verified TLS, bounded input, and separate network path from Xray. |
| Subscription to Xray | Untrusted data. Review config features and references, check actual VPN dial paths, and validate the generated configuration before launch. |
| Xray to host | Dedicated account with read access to its active configuration and GeoAssets. Contain processes, files, privileges, and listener exposure. |
| Installer to host | Root-owned installed code, verified artifacts, fixed paths, and operator-controlled changes. |

## Web and Unix socket

Browser bootstrap uses an expiring high-entropy single-use credential
created on the host by a local privileged setup action. The operator submits
it on the selected management origin. Store a verifier and
consume the credential atomically with account creation. Disable the bootstrap
flow after use, rate-limit authentication, and make account recovery local and
auditable. Keep TLS trust and recovery under [design review](roadmap.md).

Use host-only HttpOnly session cookies, CSRF defenses for state changes, strong
password hashing and rate limits. HTTPS cookies use Secure. Opt-in HTTP uses a
separate cookie and server-side session scope. Enable HTTP only on a trusted LAN
where cleartext credentials, session data and management traffic are acceptable.
Require explicit confirmation for
GATEWAY mode, authorize every mutation, and record redacted actions. Return
generic errors to the browser. Confirm Docker port publication and host firewall
behavior from another host on the LAN and from an unauthorized network.

Use a root-controlled socket-only directory below `/run/kvazar-gateway/` with
restricted traversal. The socket is owned by root and a dedicated gateway API
group, with mode `0660`. Mount the directory read-only into the backend so
service restarts can recreate the socket without pinning a stale inode. Align
the backend process's numeric UID and supplementary GID with the intended host
credentials and validate the host-visible UID using `SO_PEERCRED`. Account for
user namespace mappings and verify authorized/unauthorized peers on both
architectures. Group membership controls filesystem access. The agent also
checks the peer identity. See [systemd socket ownership](https://www.freedesktop.org/software/systemd/man/256/systemd.socket.html)
and [Linux Unix sockets](https://www.man7.org/linux/man-pages/man7/unix.7.html).

Run FastAPI as a dedicated non-root user with all capabilities dropped,
no-new-privileges, and no host namespace or Docker socket. Give it only the
agent socket and its own writable SQLite volume. Nginx exposes only the selected
management listeners. Reject arbitrary commands, paths, units, rule snippets,
profile JSON, and unbounded log or journal reads in agent requests. A compromised
backend can exercise operations granted to its identity, so the agent still
enforces source, profile, endpoint, and mode policy on each request. Backend
audit history does not prove which actor used a compromised backend.

## Host secrets and privilege

Keep the personal link and HWID under the native configuration tree with tight
ownership, using mode `0600` for files read only by the agent. Give Xray access
to the active generated configuration through a dedicated reader group or an
equivalent service-restricted mechanism. Separate the web bootstrap credential,
TLS private key, and session signing material from the subscription secrets.
Protect backups and test recovery. The web UI can submit a link over TLS, but
responses, traces, and activity history must exclude the URL, HWID, UUIDs, keys,
headers, payloads, and full Xray configurations.

Treat URL input as sensitive and untrusted. The host owner provisions the
approved HTTPS origin and any controlled exceptions outside the web API. Reject
user-info, unexpected ports, redirect targets, local/link-local/metadata addresses
and address rebinding. Validate the actual connected address with the origin's
expected TLS identity. Ignore ambient proxy configuration for subscription fetch
unless a reviewed deployment explicitly supplies one.

Treat native subprocesses as fixed operations over absolute paths with sanitized
arguments, environment, timeouts, and output bounds. Use systemd sandboxing with
justified read/write paths. Test required Linux capabilities on the pinned Xray
version, granting transparent listener privileges only if needed. Keep development
checkout paths out of privileged unit commands. Disable subscription-controlled
listeners and file/log destinations that the adapter cannot safely preserve.
Keep journal retention and rate limits bounded for a small SD-card system.

A denied VPN endpoint remains denied during fallback, rollback, and service
recovery. `DIRECT` is an explicit mode, and temporary service loss in GATEWAY
must preserve the approved protection policy. See [endpoint admission](remnawave.md#vpn-endpoint-admission)
and [failure behavior](networking.md#modes-and-service-loss).

## Stage 2 installer boundaries

Run privileged entry points from the reviewed revision in the root-owned
`/opt/kvazar-gateway` Git checkout. Keep the worktree, `.git` and their parent
directories protected against writes by unprivileged accounts. Create the
deployment checkout fresh and retain any old user-owned copy separately.
Entry points continue to check their source paths and imported files.
Preflight uses the same deployment permissions. Runtime executables, the
venv, templates and artifact metadata are root-controlled. Stage 2 prepares
inactive templates. [Protected checkout setup](installation.md#migrate-to-the-protected-git-checkout).

Fetch a public origin over HTTPS. For a private GitHub origin, use a dedicated
read-only Deploy Key with a root-only private file and a verified GitHub SSH
host key. Keep personal credentials and agent forwarding out of deployment.
After `git pull --ff-only`, compare `HEAD` with
the full commit ID obtained from the separate review workflow before invoking
any code from that revision. The review comparison authorizes the revision.
The installer checks source ownership and downstream artifact integrity.
For offline source transfer, verify the recorded archive digest before
extraction. [ADR 0010](adr/0010-root-owned-git-deployment.md).

The installer rejects unexpected ownership, writable path components,
symlinks and foreign identities at managed targets. Managed accounts have
dedicated UIDs and GIDs and no supplementary groups. Runtime selectors use
validated relative symlinks inside a root-controlled store. The lock lives in
the protected `/run` directory and covers native mutating entry points. Downloads
use verified TLS, fixed release sources and SHA-256 checks before extraction.
The installed Xray smoke probe runs under the locked non-root service account.

The stage 2 HWID file uses `0640` with root ownership and the dedicated agent
group, inside a `0750` directory. Only the identity's presence and validation
status are reported. Do not copy identity files or private working data into
diagnostic attachments. Use ordinary uninstall to preserve state and the
account IDs needed for reinstall. Purge permanently erases the project data.

## Stage 3 TEST boundaries

The CLI and the short-lived refresh controller use the native lock. They
pass typed requests over private subprocess streams to the non-root agent.
The controller manages only its owned units, a verified artifact
selection and the root-owned Xray configuration directory. Its systemd
sandbox permits restoring artifact selectors while keeping release files
read-only. Xray starts with its own identity and no added network
capabilities. Systemd owns the per-service volatile directories. The installer
keeps ownership of the separate `/run/kvazar-gateway` directory. Native logs
and diagnostics exclude upstream payloads, secrets and Xray parse output.

Subscription HTTPS uses certificate verification and binds the connection
to a public resolved address while maintaining the destination's TLS
identity. Redirects are rejected. The TEST builder checks each VPN answer
for public unicast outside connected networks and binds the VPN dial to a
checked literal IP. Subscription and connection policy determine the VPN
endpoints. TEST listeners bind IPv4 loopback, and generated Freedom
outbounds apply explicit private-destination protections. This stage leaves
host forwarding and firewall configuration untouched. See
[host policy and activation](native-core.md).
