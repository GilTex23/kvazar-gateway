# Kvazar Gateway

[Документация на русском](README.ru.md)

Kvazar Gateway is a standalone, provider-independent VPN client for Linux. One
gateway manages connections and routing for multiple network devices. The native
core uses Xray and supports Remnawave XRAY_JSON alongside compatible generic
Xray JSON subscriptions. Subscription refresh discovers changes to servers and
profiles, and native operation continues independently of the management web
interface. Linux ARM64 and AMD64 are the target architectures.

## Status

Kvazar Gateway is preparing its first stable release, 1.0.0. The
[release checklist](docs/release-candidate.md) and [roadmap](docs/roadmap.md)
record the remaining deployment and hardware checks.

## Get started

Follow the [quick start](docs/quick-start.md) for a dedicated Debian 13 or
Trixie-based Armbian host. The first hardware target is the ARM64 ODROID-C2.

- **TEST** is the initial mode and provides loopback SOCKS5 and HTTP proxies
  after the administrator configures and starts the native service.
- **GATEWAY** is an explicit opt-in for LAN clients that use Kvazar as their
  IPv4 gateway. It supports external DHCP and optional Kvazar-managed DHCPv4.
- **DIRECT** removes Kvazar's interception rules. Restore the clients'
  upstream route before switching to DIRECT.

## Repository layout

```text
.github/workflows/    AMD64 and ARM64 GitHub Actions workflow
agent/                Native Python Gateway Agent and CLI
backend/              FastAPI management backend and panel serving
frontend/             React and TypeScript panel and Playwright acceptance tests
deploy/systemd/       Native unit templates staged for explicit registration
deploy/manifests/     Pinned native artifacts and SHA-256 digests
deploy/compose/       Managed Compose deployment and LAN HTTP/HTTPS listeners
scripts/              Native installer modules, doctor and artifact updates
docs/                 Design, operations plan, and verification gates
docs/adr/             Architectural decisions and proposals
tests/repository/     Executable repository checks
tests/unit/           Installer, artifact and native core tests
tests/integration/    Disposable Linux native lifecycle scenarios
tests/fixtures/       Synthetic test data
```

## Prepare a native-only Linux host

Use `/opt/kvazar-gateway` as a root-owned Git checkout on the deployment
host. Review and test on a separate development machine and in GitHub
Actions. Fetch a public origin over HTTPS or use a dedicated read-only Deploy
Key for a private origin. Confirm that the checkout matches the exact reviewed
commit before running preflight.
See [protected checkout setup](docs/installation.md#migrate-to-the-protected-git-checkout).

```bash
cd /opt/kvazar-gateway
./install.sh --check
./install.sh --dry-run && sudo ./install.sh && sudo ./scripts/doctor.sh
```

Subsequent native-only source updates use `git pull --ff-only` and an exact
revision check before applying the update. Managed panel installations use
`sudo kvazar-gateway update` and `sudo kvazar-gateway rollback`.
See [updates](docs/installation.md#update-from-the-protected-git-checkout),
[recovery](docs/installation.md#recovery), and the
[optional archive procedure](docs/installation.md#offline-source-transfer).

## Development checks

Use Python 3.13 and a local virtual environment. From the repository root on
Linux:

```bash
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m ruff check .
python -m ruff format --check .
python -m mypy
python -m pytest
```

On Windows, create the environment with `py -3.13 -m venv .venv` and use
`./.venv/Scripts/python.exe` in place of the activated `python`. Use a
disposable Linux system for native and network testing.

## Documentation

- [Product vision and core principles](docs/product-vision.md)
- [Architecture and draft control contract](docs/architecture.md)
- [Native TEST and management CLI](docs/native-core.md)
- [Network modes and single-interface deployment](docs/networking.md)
- [Security model and controls](docs/security.md)
- [Remnawave subscription and Xray profile contract](docs/remnawave.md)
- [Installation and update design](docs/installation.md)
- [Testing and CI](docs/testing.md)
- [Roadmap, risks, and open questions](docs/roadmap.md)
- [Architecture decision records](docs/adr/README.md)
- [Changelog](CHANGELOG.md)

## Contributing and license

See [Contributing](CONTRIBUTING.md) for development and bug reports and
[Security policy](SECURITY.md) for private vulnerability reporting.
Kvazar Gateway is licensed under the [GNU General Public License v3](LICENSE).
