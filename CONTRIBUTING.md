# Contributing to Kvazar Gateway

For a bug report, include the Kvazar version or commit, operating system,
architecture, TEST or GATEWAY mode, and the expected and observed behavior.
Use the smallest reproducible example with synthetic profiles and reserved
addresses. Remove credentials, subscription URLs, HWIDs, UUIDs, keys, working
Xray configs, and identifying network details before sharing diagnostics.
Use the [security policy](SECURITY.md) for vulnerabilities.

For changes to the deployment model, management API, or network policy, discuss
the design before implementing it. The [roadmap](docs/roadmap.md) and
[architecture decisions](docs/adr/README.md) show the current scope and existing
contracts.

- Use the [development checks](README.md#development-checks) for Python changes.
- For panel changes, use Node.js 24 and run `npm ci`, `npm run build`, and
  `npm test` from `frontend/`. The [testing guide](docs/testing.md#stage-7-web-panel)
  describes the Playwright fixture.
- Use a disposable Linux system and synthetic subscriptions for changes that
  affect systemd, network policy or installation. See the
  [verification guide](docs/testing.md) for the applicable scenario.

In the pull request, describe the change and list the checks you ran, including
their execution environment. Use English for documentation and source code
comments, and UTF-8 with LF line endings for repository text.
