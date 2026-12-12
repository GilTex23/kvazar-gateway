# ADR 0005 — Opt-in network interception

**Status** Required modes and fail-closed behavior on Xray loss. First-lab IPv6 restrictions are proposed.

**Date** 2026-12-02

## Context

The SNR retains primary LAN services. The first prototype uses one Ethernet
interface and an explicitly configured test client.

## Decision

Start in TEST and add per-client GATEWAY using owned nftables objects and policy
routing only after explicit activation. Verify that IPv6 cannot bypass the trial's
scope. Use a protection guard for the captured class on unexpected service loss.
Keep DIRECT as an explicit transition to ordinary routing. See
[network modes](../networking.md#modes-and-service-loss).

## Stage 5 implementation

Use a single explicit Ethernet, IPv4 and MAC enrollment. Require IPv4
forwarding off and keep host sysctls unchanged. Transparent delivery uses an
owned local policy route. The readiness set gates TPROXY, while the independent
forward hook drops protected traffic if delivery fails. Persist enrollment
before applying kernel state and restore the closed guard during boot. Stop,
service loss and startup failures retain the guard. DIRECT and clean removal
delete the owned route, rule and table. DIRECT recovery for the lab includes
restoring the client's ordinary upstream route.

For this first trial, reject foreign packet-steering hooks and additional
IPv4 policy rules. Require a known off-link IPv4 resolver for DNS-path checks
and a client-side or upstream IPv6 restriction. Shared DHCP, on-link IPv6
bypass and coexistence with a competing host firewall require separate
verification. See [scope and commands](../networking.md#stage-5-single-client-slice).

## Alternatives and consequences

LAN-wide DHCP rollout would make trial failures affect nonparticipating clients.
Publishing dual-stack interception from the beginning requires control of
client IPv6 routing and DNS. Automatic direct forwarding on service loss would
preserve connectivity while bypassing policy. The guard trades external
reachability for predictable handling of selected traffic. Validate management
reachability, DNS/IPv6 paths, same-interface behavior, and rollback before
expanding scope.
