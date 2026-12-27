# Architecture decision records

| ADR | Status | Subject |
| --- | --- | --- |
| [0001](0001-native-data-plane-and-containerized-management.md) | Required architecture with proposed socket details | Native data plane and containerized management |
| [0002](0002-upstream-profile-and-routing-semantics.md) | Required architecture with proposed adapter boundaries | Upstream XRAY_JSON as the routing authority |
| [0003](0003-vpn-endpoint-admission.md) | Required provider-independent TEST admission | VPN endpoint admission |
| [0004](0004-subscription-state-and-rollback.md) | Proposed state model | Subscription state and rollback |
| [0005](0005-opt-in-network-interception.md) | Required modes with proposed failure and IPv6 policies | Opt-in network interception |
| [0006](0006-pinned-and-staged-native-installation.md) | Required artifact and deployment source controls | Pinned and staged native installation |
| [0007](0007-private-runtime-and-independent-artifacts.md) | Implemented stage 2 selection, live checks deferred | Private runtime and independent artifacts |
| [0008](0008-local-routing-overrides.md) | Planned, adapter details require fixtures | Persistent local routing overrides |
| [0009](0009-configurable-local-web-origin.md) | Planned, TLS and recovery require verification | Configurable local web origin |
| [0010](0010-root-owned-git-deployment.md) | Accepted deployment workflow | Root-owned Git deployment |
| [0011](0011-native-test-controller-and-subscriptions.md) | Stage 3 TEST implementation | Native controller, admission and subscriptions |
| [0012](0012-docker-and-gateway-coexistence.md) | Deployment profile implemented, installed-stack acceptance pending | Docker and the single-client GATEWAY |
| [0013](0013-stage-7-operator-state-and-controls.md) | Accepted for Stage 7 implementation | Stage 7 operator state and controls |
| [0014](0014-gateway-coverage-and-device-policy.md) | Scope and order requested, first-hop design pending verification | GATEWAY coverage and device policy |
| [0015](0015-release-monitoring-geoassets-and-server-controls.md) | Accepted for 1.0.0 implementation | Release monitoring, GeoAssets, and server controls |
| [0016](0016-scheduled-proxy-maintenance.md) | Implemented, hardware risks tracked separately | Scheduled proxy maintenance |
| [0017](0017-rc1-follow-up.md) | P0 implemented, P1 proposed | Unattended recovery, device identity and usage accounting |
| [0018](0018-direct-stable-upgrade.md) | Strategy accepted, verification pending | Direct managed upgrade from RC1 to stable 1.0.0 |

These records distinguish project requirements from stage 1 proposals. Resolve
open questions or supersede a record when its assumptions change. See
[roadmap and stage gates](../roadmap.md).
