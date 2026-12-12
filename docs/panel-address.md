# Panel address and TLS maintenance

An installer-managed clean deployment can use both a hostname and its LAN
IPv4 address. Leave the existing ODROID on 8443 for the migration. On a
clean host, 443 uses HTTPS authorities without a port suffix.

```bash
sudo ./install.sh --panel --interface end0 --hostname gateway.home.arpa --port 8443
# Clean installation using the standard HTTPS port:
sudo ./install.sh --panel --interface end0 --hostname gateway.home.arpa --port 443
```

The hostname and IP are separate browser origins. Sign in on the account's
other endpoint when switching to it. Use the same username and password.
Same-origin checks pair the exact Host with the corresponding HTTPS Origin.
Sessions have host-only secure cookies and mutations still require CSRF.
Both endpoints use the existing management source CIDR.

## Choose the listeners

The installer supports `--listeners http`, `--listeners https` (the
default), and `--listeners both`. Use `--http-port` to select the HTTP
port and `--port` for HTTPS. When both are enabled, use different ports.
HTTP sends credentials and session data in cleartext. Use it only on a trusted LAN.

```bash
sudo ./install.sh --panel --interface end0 --hostname gateway.home.arpa \
  --listeners both --port 8443 --http-port 8080
```

This prints `http://192.168.50.2:8080` for a host at that address, along
with its HTTPS URLs. Always use the printed **IPv4** HTTP URL. A browser
that has visited the HTTPS hostname may upgrade an HTTP request to that
hostname even on a different port because of cached HSTS. The IPv4 URL
does not match the hostname's cached policy. If your browser enables its
own HTTPS-only mode, use its per-site option to allow HTTP on the LAN.
Sign in separately when changing schemes. [RFC 6797 HSTS host matching](https://www.rfc-editor.org/rfc/rfc6797#section-8.3)

## Existing managed deployment

From a reviewed root-owned checkout containing the migration, refresh the
installed controller once. This preserves the trusted update source,
including any dedicated SSH configuration, and the saved app selections.
Then use the normal update to stage the separate public-CA mount and dual
endpoint support. The first update retains the existing endpoint and TLS.

```bash
sudo ./install.sh --refresh-update-controller
sudo kvazar-gateway update
```

Edit the following in the root-protected operator file
`/opt/kvazar-gateway/deploy/compose/.env`. Use plain `KEY=value` syntax.
Leave the hostname empty for IP-only access.

```dotenv
KVAZAR_WEB_HOSTNAME=gateway.home.arpa
KVAZAR_WEB_BIND_ADDRESS=192.168.50.2
KVAZAR_WEB_HTTPS_PORT=8443
KVAZAR_WEB_HTTP_PORT=8080
```

```bash
sudo ./install.sh --apply-panel-address --env-file /opt/kvazar-gateway/deploy/compose/.env
```

Leave a port empty to disable that listener. Keep at least one enabled.
To add HTTP to the current ODROID deployment, keep HTTPS at 8443 and set
the HTTP port only when ready to apply the change. To switch to HTTP only,
clear the HTTPS port. To enable HTTPS after an HTTP-only installation,
prepare trust using the rotation procedure below and pass the rotation ID.

The bind address must already be assigned to an up interface and belong
to the configured management LAN. The command stages TLS when enabled
and a managed Compose release, probes all configured origins and the
native socket, and restores the previous listeners if the switch fails.
It preserves the paired app revision and app rollback
record. A later managed update inherits the address and trust material.
A changed panel DNS record can restart Xray briefly when LAN DNS is in use.
The DHCP service, leases and panel database are preserved.

Retain the previous IPv4 address on the interface until verification.
For the last successful address or CA change on this app selection, run
`sudo ./install.sh --rollback-panel-address` to restore its saved endpoint.
For an interrupted switch with a pending journal, run
`sudo kvazar-gateway rollback` to recover that journal first.

The existing server certificate is reused if it covers both endpoints,
including on port-only changes. Installer-managed certificates are
reissued under the existing CA when the signing key is available. Some
older installers kept only the public CA and discarded its signing key.
For those installs, use a certificate signed externally by the same CA
or prepare an explicit rotation before enabling the IP endpoint.

With a custom CA, supply a PEM certificate chain (leaf first) and matching
`0600` PEM private key from protected absolute paths. The leaf must have
an IP SAN for the bind address and a DNS SAN covering the hostname. The
operator supplies the chain of the existing trusted CA or prepares a
rotation for a different CA. Kvazar checks chain, key and both endpoint
identities before the switch.

```bash
sudo ./install.sh --apply-panel-address --env-file /opt/kvazar-gateway/deploy/compose/.env \
  --certificate /root/kvazar-panel/leaf-and-chain.pem --private-key /root/kvazar-panel/leaf.key
```

## Ordinary Compose deployment

Use the `.env` at `deploy/compose/.env` and the existing Compose project
name from `COMPOSE_PROJECT_NAME`. Keep its other settings, including the
socket peer, management CIDR and dedicated bridge addresses. For the
example above, set these additional Compose values explicitly:

```dotenv
KVAZAR_WEB_ORIGIN=https://gateway.home.arpa:8443
KVAZAR_WEB_AUTHORITY=gateway.home.arpa:8443
KVAZAR_WEB_IP_ORIGIN=https://192.168.50.2:8443
KVAZAR_WEB_IP_AUTHORITY=192.168.50.2:8443
```

For 443 omit `:443` from all four values. Before applying the new values,
check that the certificate covers both targets against the deployed CA:

```bash
cd /opt/kvazar-gateway
tls=/etc/kvazar-web/tls
sudo openssl verify -purpose sslserver -CAfile "$tls/panel-ca.crt" \
  -untrusted "$tls/cert.pem" -verify_hostname gateway.home.arpa "$tls/cert.pem"
sudo openssl verify -purpose sslserver -CAfile "$tls/panel-ca.crt" \
  -untrusted "$tls/cert.pem" -verify_ip 192.168.50.2 "$tls/cert.pem"
sudo bash scripts/management-web.sh publish-ca
sudo docker compose --env-file deploy/compose/.env -f deploy/compose/compose.yml up -d
```

For HTTP only, set `KVAZAR_WEB_HTTP_PORT` and leave
`KVAZAR_WEB_HTTPS_PORT` and all four HTTPS origin and authority fields empty.
Skip the certificate checks. Run `publish-ca` to prepare the public
mount directory, which can remain empty. For both, keep the HTTPS settings
and set an independent HTTP port.

Repeat `publish-ca` when the custom public CA file changes. Compose uses
the already-built backend image with dual-origin support, or build that
image once when migrating from the previous release. Address changes on
managed hosts use the managed command above so selection and recovery
remain coordinated.

## Explicit CA rotation

Prepare a replacement CA without changing the running listener:

```bash
sudo ./install.sh --prepare-panel-ca
```

For an external CA, add `--ca /root/kvazar-panel/new-root.crt` and supply
its signed server certificate and private key on apply. The preparation
prints a rotation ID, the new public certificate path and its SHA-256
fingerprint. Copy only that public file over an independently trusted SSH
or local channel. Install and confirm trust on clients before switching.
Keep the previous CA trusted until both new endpoints have been tested.
See [device trust instructions](https-device-setup.md).

```bash
sudo ./install.sh --apply-panel-address --env-file /opt/kvazar-gateway/deploy/compose/.env \
  --rotation '<prepared rotation ID>'
```

Verify both endpoints without disabling certificate validation. A failed
switch restores the previous release and DNS mapping. If clients need to
return to the trusted old endpoint after a successful switch, use
`--rollback-panel-address` while its saved app selection is current.

## Local DNS records

Use **Network → Local DNS records** to add, edit and delete exact IPv4
records. The hostname assigned to the managed panel is shown separately.
The records are persisted on the gateway independently of provider data.
They are served when the profile supports the Kvazar LAN DNS listener and
the client uses that listener. With DHCPv4 Option 6 advertising Kvazar,
renew a test client's lease and query the panel hostname and one DIRECT
and VPN name. Host DNS and subscription refresh use their own settings.
