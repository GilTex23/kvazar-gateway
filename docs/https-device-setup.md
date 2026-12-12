# HTTPS setup for admin devices

For the first device, copy the public CA path printed by the installer
(`/etc/kvazar-web/tls/panel-ca.crt` by default) over an already trusted
channel such as established SSH. An administrator already signed in over
trusted HTTPS can also use **Settings → HTTPS → Set up this device** and
transfer the download securely. Use the same trusted channel to confirm the
SHA-256 certificate fingerprint before approving trust. The browser requires
a trusted connection before it can open this setup screen.

Read the expected fingerprint on the gateway through the trusted console or
SSH session. Compare it with the fingerprint of the device copy.

```bash
sudo openssl x509 -in /etc/kvazar-web/tls/panel-ca.crt -noout -fingerprint -sha256
openssl x509 -in kvazar-ca.crt -noout -fingerprint -sha256
openssl x509 -in kvazar-ca.crt -outform DER -out kvazar-ca.cer
```

The `.crt` download contains the deployed PEM file. The `.cer` download
contains the same X.509 certificate in DER form. The displayed fingerprint
is SHA-256 over DER. Use the `.cer` on iOS, Android, Windows or macOS and the
`.crt` on Linux. For each device, confirm trust only after comparing the
fingerprint. Open the configured panel URL again and verify it loads over
trusted HTTPS.

- **iOS and iPadOS.** Open the `.cer` in Safari. Confirm installation under
  Settings → Profile Downloaded with the device passcode. Then enable and
  confirm full trust for this CA under Settings → General → About → Certificate
  Trust Settings. [Profile installation](https://support.apple.com/en-us/102400) · [Full TLS trust](https://support.apple.com/en-us/102390)
- **Android.** Find Install a certificate in the security settings, choose
  CA certificate, and confirm the warning with the device lock. Menu names
  vary. Test in the browser you will use. Managed profiles can restrict CA
  installation, and apps may exclude user-added CAs from their trust policy.
  [Google Pixel certificate settings](https://support.google.com/pixelphone/answer/2844832?hl=en) · [Android trust policies](https://developer.android.com/privacy-and-security/security-config)
- **Windows.** Open the `.cer`, select Install Certificate, and choose the
  current user and Trusted Root Certification Authorities. Confirm the
  trust prompt. [DER certificate import](https://learn.microsoft.com/en-us/azure/databox-online/azure-stack-edge-gpu-manage-certificates#import-certificates-as-der-format)
- **macOS.** In Keychain Access, import the `.cer` into the login keychain.
  Open the CA, expand Trust, select Always Trust for SSL, and confirm in
  macOS. [Keychain trust settings](https://support.apple.com/guide/keychain-access/kyca11871/mac) · [SSL trust policy](https://support.apple.com/guide/mac-help/mchlp2824/mac)
- **Linux.** On Debian or Ubuntu, install the `.crt` under
  `/usr/local/share/ca-certificates/` and run `sudo update-ca-certificates`.
  Other distributions use their own trust tools. If your browser keeps a
  separate certificate store, import the `.crt` as a website CA under
  Authorities in its certificate manager. [Ubuntu trust store](https://ubuntu.com/server/docs/how-to/security/install-a-root-ca-certificate-in-the-trust-store/) · [Firefox guidance](https://support.mozilla.org/en-US/kb/setting-certificate-authorities-firefox) · [Chromium on Linux](https://chromium.googlesource.com/chromium/src/+/main/docs/linux/cert_management.md)

## Managed deployment

`GET /api/v1/settings/https/ca` requires the existing HTTPS management
boundary and an administrator session. Nginx serves the single regular
public PEM file at `/etc/kvazar-web/public/panel-ca.crt` through an internal
redirect. It returns 404 if the file is absent. The public directory has
its own read-only mount. The TLS directory can remain `0700` and the leaf
private key remains `0600`. The CA signing key has a separate, unmounted
private directory. Managed releases bind their own verified public copy.

If the installation uses a custom trust source outside that directory,
set the managed updater trust source during adoption. For ordinary Compose,
place its verified root certificate at `/etc/kvazar-web/tls/panel-ca.crt`
as a root-owned regular file with mode `0644`, then run
`scripts/management-web.sh publish-ca` with sudo. Export it with
`openssl x509 -outform PEM` and verify it against the deployed HTTPS certificate.
Use a single `CA:TRUE` certificate with no additional PEM objects. If the
deployment uses a browser-trusted public CA and needs no private trust
anchor, leave this file absent. The panel will show that no CA is published.

See [deployment migration and address maintenance](panel-address.md) for
existing installations and explicit CA rotation.
