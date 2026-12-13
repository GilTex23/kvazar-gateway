# Quick start

Use a dedicated Debian 13 or Trixie-based Armbian host on AMD64 or ARM64.
Start from a reviewed root-owned checkout, or verify a signed source release
before extracting it. Select the LAN interface with a stable IPv4 address.
[Installation](installation.md) · [Release verification](release-candidate.md)

```bash
sudo ./install.sh --panel --interface end0
```

The default update channel is `main`. For a development host, start from a
reviewed `dev` checkout and add `--channel dev` to the install command.
[Channel selection and changes](installation.md#choose-or-change-the-update-channel)

The installer prints the LAN panel URL and a single-use administrator setup
token. HTTPS is the default. Copy the public CA over a trusted local channel
and trust it on the administration device before opening the panel. Keep its
private key on the gateway. [Device trust instructions](https-device-setup.md)

Create the administrator account, add a subscription, select and validate a
profile, and start in TEST. Confirm that HTTPS passes through the loopback
SOCKS5 or HTTP proxy. For LAN use, follow the two-client trial before changing
the default gateway. Kvazar DHCPv4 starts disabled. [LAN trial](lan-gateway-trial.md)

Run updates from the gateway console or trusted SSH.

```bash
sudo kvazar-gateway update --check
sudo kvazar-gateway update
sudo kvazar-gateway rollback
```

The Updates page shows the current revision, the last channel check, the
recorded update results, and available artifact commands.
