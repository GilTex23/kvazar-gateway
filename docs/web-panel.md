# Web panel product scope

Kvazar Gateway provides a modern VPN client for the home network. The web panel
is the primary place to set up and manage supported Gateway features. Ordinary
workflows should be possible without SSH, Linux administration, or editing Xray
configuration. The native gateway continues operating when the panel or Docker
is unavailable.

This document records the agreed functional scope and priorities. The section
names group related capabilities. Stage 7 UI/UX work can combine sections and
choose navigation, layouts, and interactions while preserving the functionality.

## Release priorities

| Priority | Scope |
| --- | --- |
| P0 | Functional MVP with Dashboard, Subscriptions, Servers & Profiles, Connection, Routing, Devices, and Network. Include secure setup, authentication, baseline diagnostics, and recovery from the first release. |
| P1 | Full administration through Monitoring, Logs & Diagnostics, Updates, and Settings. |
| P2 | Historical statistics, advanced analytics, notifications, additional integrations, and expanded automation. |

Individual features depend on native support and the applicable verification
gates. Future extensions listed below can follow the core workflow for their
section. Show whether a feature is supported and whether its data is observable
on the current host and in the current mode.

## Dashboard

- Show connection status and controls to start, stop, and restart it.
- Show the active subscription, profile, connection mode, and observed servers.
- Show current download and upload rates, total traffic, connected-device count
  where observable, and key system health indicators.
- Surface warnings, errors, available updates, and links to common actions.

## Subscriptions

- Add a subscription by URL and detect supported formats and metadata, including
  the provider-supplied title, automatically. Keep the workflow independent of
  the provider's server panel.
- Maintain multiple independent subscriptions. Rename, enable, disable, remove,
  and refresh them. Configure automatic refresh and its interval.
- Show subscription status and refresh errors. Show validity periods, quotas,
  and traffic usage when the provider supplies them.
- Provide advanced HTTP and compatibility controls within supported subscription
  policies. Future local groups can accept individual VLESS, VMess, Trojan,
  Shadowsocks, and other supported configurations.

## Servers & Profiles

- Discover servers and profiles from subscriptions. Show names, transport,
  source subscription, reachability, and latency where measurable.
- Select a server or profile manually. Allow local names, labels, and categories,
  enable or disable individual servers, and exclude servers from auto selection.
- Show unavailable and removed entries. Preserve local settings across refreshes
  when the server or profile can be identified unambiguously.
- Keep discovery and selection independent of fixed server names, countries,
  hosting providers, IP addresses, and provider infrastructure.

## Connection

| Mode | Behavior |
| --- | --- |
| `PROVIDER_PROFILE` | Use the compatible provider profile, including its own balancing. |
| `MANUAL` | Use a selected server or connection variant. |
| `GATEWAY_AUTO` | Select from a pool managed by Gateway. |
| `DISABLED` | Disable the VPN connection while continuing to enforce the applicable routing policies. |

Connection selection and the Gateway operating mode are separate settings.

- Build Gateway Auto pools from selected sources. `ALL` uses all eligible
  servers, `WHITELIST` uses only selected eligible servers, and `BLACKLIST`
  excludes selected servers from the eligible set.
- Offer supported balancing strategies from `leastPing`, `leastLoad`,
  `roundRobin`, and `random`. Let users configure supported health checks and
  see pool health and observed connections when that information is available.
- Control fallback explicitly and prevent unintended direct egress.

## Routing

- Show the provider's original routing rules and the effective rules in sanitized
  views. Explain ordering, including mandatory protections and local overrides.
- Create, edit, delete, enable, disable, and reorder local rules. Support
  `DIRECT`, `PROXY`, `BLOCK`, and `DEFAULT` for domain, IP, and CIDR matches
  under the [local routing contract](adr/0008-local-routing-overrides.md).
- Validate local rules before applying them and support import and export.
  Preserve local rules across subscription changes, server switches, upgrades,
  and restarts.
- Future matches can include GeoIP, GeoSite, regular expressions, ports,
  protocols, and other supported criteria.

## Devices

- Discover LAN devices as the deployment permits. Show observed IP and MAC
  addresses, names, status, and traffic usage when available. Allow custom names
  and groups.
- Assign a device policy of Routing Rules (shared routing policy), VPN Only
  (internet traffic through the VPN), Direct (internet access outside the VPN),
  or Blocked (deny internet traffic through Gateway).
- Future versions can assign custom rule sets or routing profiles to individual
  devices and groups.
- Show discovery, requested policy and observed enforcement separately.
  Include coverage membership, protection state and observation time.
  Distinguish verified first-hop policy from enforcement on the gateway.

## Network

- Detect interfaces, the upstream router, and local subnets. Show current
  addresses and settings and allow manual overrides.
- Manage Gateway operating mode and transparent proxying. Configure DNS, IPv4,
  and IPv6. Keep clean installs in TEST and require explicit administrator
  activation for GATEWAY.
- Keep GATEWAY coverage separate from host mode and device policies. Offer
  Entire Network first with verified IPv4 device exceptions. Offer Wi-Fi Only
  and Wired Ethernet Only after segment classification and enforcement are
  verified. Show the effective coverage and DNS/IPv6 boundaries.
- Plan an optional DHCP service with ranges and address reservations, off by
  default. Keep shared DHCP and the primary router configuration outside the
  initial trials. Offer DHCP controls once the native capability and its safe
  activation and recovery flow are verified.
- Diagnose conflicts, validate changes before applying them, and provide safe
  application and rollback. Account for routing loops, asymmetric paths, ICMP
  redirects, DHCP conflicts, and policy bypass through IPv6 or DNS.
- Discover settings without assumptions about router models, interface names,
  or address ranges. See [networking](networking.md).

## Monitoring

- Show CPU, memory, temperature when available, disk usage, uptime, and service
  health for Xray, the agent, and other Gateway services.
- Show interface state, live rates and traffic totals, and observed server
  reachability. Chart key metrics without overloading low-power hosts such as
  the ODROID-C2. Historical metrics are a later extension.

## Logs & Diagnostics

- Show bounded, redacted events from the agent, Xray, and Gateway system services,
  including connection failures and switches, refreshes, and configuration changes.
- Filter by time, source, and severity. Support approved log-level controls,
  built-in diagnostics, and sanitized diagnostic export.
- Keep subscription URLs and tokens, UUIDs, HWIDs, private keys, and raw working
  configuration out of views, logs, and diagnostics exports.

## Updates

- Show installed Gateway, Xray, GeoIP, and GeoSite versions, available updates,
  supported target versions, and update history.
- Update Xray and GeoAssets independently. Verify artifact integrity, support
  rollback, and preserve subscriptions, HWID, user settings, and local rules.
- Add Gateway application updates when the Deployment & Release Manager is ready.

## Settings

- Manage the Gateway name, general preferences, language, and theme. Show
  application and host environment information.
- Manage administrator credentials, authentication and security settings, the
  panel hostname, and supported HTTP and HTTPS settings.
- Support protected backup and restore, and configuration import and export.
  The baseline recovery flow is available from P0. Broader backup and recovery
  capabilities follow the roadmap.

## User experience and implementation boundaries

- Support desktop, tablet, and phone layouts in Russian and English. Follow
  Kvazar branding and support light, dark, and system themes.
- Refresh status in place. Use clear states, errors, and warnings. Keep routine
  controls easy to find, put advanced controls in suitable settings, and confirm
  actions that can interrupt access or remove data.
- On Stage 6, map the full functional scope to bounded, typed management
  operations and sanitized read models. Record which capabilities depend on
  verified native support or a later stage. Keep the native agent authoritative
  for privileged state, using the existing lock and recovery model. The web
  backend runs without host privileges. See [architecture](architecture.md)
  and [security](security.md).
- On Stage 7, bring in a dedicated UI/UX designer after agreement on the
  architecture and Management API. Design the full panel, then implement the
  agreed priorities in the order established by the [roadmap](roadmap.md).
