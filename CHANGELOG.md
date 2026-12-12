# Changelog

## 1.0.0-rc.1 (unreleased)

- Prepare the 1.0.0 release candidate with a signed source manifest workflow,
  a clean-host quick start and separate CI, isolated and hardware gates.
- Keep WebKit HTTPS sign-in and management writes compatible with exact-origin
  validation while retaining the page's no-referrer policy.
- Show host resource and interface measurements, service state, and
  neighbor observations separately from DHCP-provided names.
- Show managed release revisions and update outcomes alongside the pinned
  core catalog. Add a channel check and a private portable backup.
- Add a confirmed LAN VPN pause and resume with the existing fail-closed
  transparent path and profile-driven LAN DNS.
- Accept URL-only Xray JSON subscription imports and keep feed titles separate
  from local names. Show profile and endpoint names in the native CLI.
- Extend checked raw and XHTTP compatibility and report sanitized validation
  paths and TEST runtime status.
- Add the native TEST CLI, independent subscription records, dynamic profile
  discovery, connection policies and persistent routing overrides.
- Add explicit systemd registration, automatic refresh, validated loopback
  activation and live Xray and GeoAsset bundle recovery.

- Add the Linux native installer, update, uninstall, purge and read-only doctor.
- Pin Xray 26.11.9 and GeoIP/GeoSite 202612012205 with verified publisher checksums.
- Add independent Xray and GeoAssets selection, offline smoke checks and rollback.
- Stage inactive systemd templates, a private venv, service identities and a persistent HWID.
- Record future routing overrides, a configurable same-origin web domain and the proposed 72-hour offline lease.

## Stage 1

- Document the hybrid architecture, threat boundaries, subscription contract and implementation gates.
- Add the repository layout, Python tool configuration and Linux AMD64/ARM64 CI baseline.
