# Offline recovery for a LAN gateway

Keep a copy of this guide, the gateway management address, and the original
router DHCP pool, reservations, gateway and DNS options offline. Arrange
console access and one independent way to reach the router. Keep credentials
and configuration exports private.

## The host responds but clients have lost access

1. Check power, cable, switch port and the upstream router. Use the console
   or the management IPv4 address if LAN DNS is unavailable. Leave the
   current DHCP server and routing policy in place during a short outage.
2. On the host, read local evidence. These commands do not change the network.

```sh
kg=/opt/kvazar-gateway-runtime/app/selection/current/venv/bin/kvazar-gateway
sudo "$kg" status
sudo "$kg" --json dhcpv4 status
systemctl is-active kvazar-gateway-refresh.timer kvazar-gateway-watchdog.timer
ip -br link
ip -4 route show default
resolvectl dns
```

3. Check that the host uses the real upstream router and independent DNS.
   If a router reservation gave the host its own IP as gateway or DNS,
   restore the original client options at the external DHCP server first.
   Renew the host lease from the console. Verify its route and DNS again.
   Prepare a static host IPv4 before another cutover. Reserve this IP outside
   the dynamic pool. Never guess the old upstream from a self-reference.
4. With a committed run request, `WAIT_NETWORK` waits for local prerequisites.
   `BACKOFF` delays a retry. Check the last completion and the next retry.
   A retained pause still uses Xray and LAN DNS. A closed guard blocks
   protected transit while explicit device DIRECT exceptions can continue.
   Verify the effective pause, interception, and UDP and TCP DNS on two clients
   once ready. A single external probe failure does not justify a restart.
5. For `NEEDS_OPERATOR`, inspect the reason. A retry limit expires as starts
   leave the rolling window. For a profile or entitlement failure, correct
   the selection and explicitly start after review. For a guard or ownership
   error, keep clients isolated until verified. For stale checks, inspect
   the native units and any ongoing maintenance before restoring the timer.
   A disabled or masked timer requires an administrator. A missing optional
   observer has no effect on ordinary ticks.
6. To cancel proxy recovery, run `sudo "$kg" stop` and check for no run
   request and a guarded GATEWAY. This leaves DHCP intent intact.
   Never flush nftables, force a DIRECT fallback or start Xray by hand.

## The host is down or must be taken out of service

A powered-off host cannot restore itself. Returning clients to the router
can expose ordinary direct traffic. Disconnect clients requiring protection
unless a separate first-hop guard enforces their policy.

- **External DHCP**. Keep the existing server running. Restore its saved
  Option 3 and Option 6, renew a test client and verify its lease, gateway,
  DNS and access to the router. Restore static client settings as needed.
- **Kvazar DHCP**. If the host is reachable, disable the service with
  `sudo "$kg" dhcpv4 disable` and verify both enabled and active are false.
  If unreachable, physically isolate its LAN connection and keep it isolated
  through boot. Only then enable the router DHCP server with the saved pool
  and original options. Verify a fresh lease on a test client. Clear saved
  Kvazar DHCP intent from the console and verify shutdown before reconnecting.
  Never run both servers on the same segment.
- Restore other clients only after verifying the test client. Restore the
  host to DHCP **last** using the reviewed host restore plan. Wait for
  `ROLLED_BACK`. `VERIFYING_RECOVERY` means a lease, route or DNS remains
  unverified. Keep console access. Follow the [guard removal procedure](lan-gateway-trial.md#roll-back-to-the-snr)
  only after clients have moved off the gateway.

## Independent timer observer

Use the verified, root-owned candidate checkout matching the selected
native application. The RC1 app updater leaves systemd templates unchanged.
Installation is a separate administrator operation after native registration.

```sh
sudo /usr/bin/python3 -IB scripts/watchdog.py install
systemctl is-enabled kvazar-gateway-watchdog.timer
systemctl is-active kvazar-gateway-watchdog.timer
```

Check the observer and last completion in native status after the first
minute. It may request an overdue enabled refresh timer or its service
under the native lock. It never directly starts Xray or reboots the host.
Before rollback or unregistration, use the same verified candidate checkout.

```sh
sudo /usr/bin/python3 -IB scripts/watchdog.py remove
```

If the observer remains installed on RC1, its service condition skips the
unsupported operation. Remove the units from the matching candidate checkout.
An unexpected unit or drop-in requires inspection before making changes.
