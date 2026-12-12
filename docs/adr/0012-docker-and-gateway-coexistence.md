# ADR 0012: Docker and the single-client GATEWAY

Status: implemented deployment profile. Installed-stack acceptance is pending
on Debian AMD64 and ARM64.

The Stage 5 guard rejects competing packet hooks, conflicting policy rules
and IPv4 forwarding. Docker's default bridge configuration can introduce
these conditions. Standalone native TEST and GATEWAY keep their existing
network requirements. Combined Docker and GATEWAY deployment uses the
[dedicated daemon profile](../../deploy/compose/docker-gateway.json) on a
host reserved for Kvazar. It starts without the default bridge, Docker
firewall changes, masquerading, forwarded ports or upgrades to host IPv4
forwarding. No other Docker workloads share this deployment.

Nginx alone binds a specific host LAN IPv4 address and HTTPS port with a
source CIDR ACL. It uses the original client address and connects to the
backend at a fixed IP on a private internal Docker bridge. The bridge
gateway IP is the expected source of the trusted reverse proxy. FastAPI
runs without host networking, published ports, capabilities or Docker
access. It independently enforces the management source CIDR after checking
the proxy and before processing authentication. Backend image builds use
host networking to fetch pinned dependencies while the host is online.

The optional `kvazar-gateway-web.service` owns the Compose project's boot
and shutdown lifecycle. The web installer captures the selected project,
resolved settings and local image IDs independently of the native app.
Boot waits for the configured LAN IPv4 address and a successful native
socket request from the backend identity. Boot uses the installed local
images without registry access. Web stop affects only the two Compose
services. The previous deployment uses the same database and TLS mounts.

The native controller checks actual network state independently of the
daemon configuration. It revalidates the current LAN, hooks, forwarding and
policy routing before reporting interception ready. On an unsupported
change it closes owned admission and quiesces Xray at the next native
reconciliation. If the guard cannot be verified, status reports
`UNVERIFIED`. Foreign state remains under its owner's control.

The acceptance run starts the engine before GATEWAY and repeats with
GATEWAY active before bringing the engine up. Each direction must retain
the Stage 5 protection and control-plane boundaries. The disposable VM
procedure also verifies the source ACL and the real host-visible backend
UID. [Deployment smoke procedure](../stage6-deployment-smoke.md)

[Docker packet filtering](https://docs.docker.com/engine/network/packet-filtering-firewalls/) ·
[Docker host networking](https://docs.docker.com/engine/network/drivers/host/) ·
[Internal bridge behavior](https://docs.docker.com/reference/cli/docker/network/create/#network-internal-mode---internal)
