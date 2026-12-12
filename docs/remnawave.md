# Remnawave subscription and Xray profiles

## Service contract

Kvazar operates Remnawave and Bedolaga Bot. The gateway consumes a dedicated
user's personal HTTPS subscription link. Administrative API credentials and
any bot integration stay outside the gateway.

The deployment's Subscription Response Rule matches a User-Agent starting with
`Kvazar-Gateway/`, selects `XRAY_JSON`, and keeps `disableHwidCheck` false.
Order it before broader matching rules. The user has one allowed device slot.
Confirm rule ordering and responses on the deployed version at the stage 3/4
gate. See [Remnawave response rules](https://docs.rw/learn-en/routing-rules/).

| Request header | Value |
| --- | --- |
| `User-Agent` | `Kvazar-Gateway/{version}` |
| `Accept` | `application/json` |
| `x-hwid` | Lowercase hex from 32 cryptographically random bytes |
| `x-device-os` | `Linux` |
| `x-ver-os` | OS release version from validated host metadata |
| `x-device-model` | Device model from host metadata, with a generic architecture label as fallback |

Generate and persist the HWID once on the native side. Use exclusive creation
with restrictive permissions so concurrent startup cannot create competing
identities. Keep it through reboot, update, and ordinary uninstall/reinstall.
Restoring it to replace a device and resetting it intentionally require an
operator workflow coordinated with the upstream slot. HWID limits subscription
retrieval. A stolen VLESS UUID requires server-side credential rotation.

## Fetch, classify, and refresh

- Verify HTTPS certificate chains and hostname. Constrain the subscription
  origin and resolved addresses with host-owned policy. Reject redirects by
  default. Enforce connect/read/total deadlines and limits for transferred and
  decoded bytes. Use only a verified origin for sensitive headers.
- Inspect HWID headers case-insensitively before accepting content. Treat
  documented, verified max-device signals as access denial. Record an
  unsupported or missing HWID signal as an identity/configuration error.
  Qualify both against the deployed version, including 200 responses with
  an empty body or a rejection payload. See
  [Remnawave HWID headers](https://docs.rw/features/hwid-device-limit/).
- Treat deployment-confirmed revocation or denial as a durable stop condition.
  Stop active proxying and invalidate cached generations for that entitlement.
  Explicitly test how the deployed service represents disabled, expired,
  quota-exhausted, invalid, and HWID-denied subscriptions. Generic 401, 403, or
  404 responses may originate from an intermediary or response rule and need
  deployment-specific classification.
- Classify timeouts, rate limits, and 5xx responses as temporary faults with
  bounded backoff and jitter. Keep TLS failures and unexpected/malformed 2xx
  responses visible as distinct errors. A positive response requires the
  expected media type (normalized independently of parameters), strict UTF-8,
  bounded JSON with unique keys, and a non-empty array of profile objects matching
  the agreed shape. HTML, Base64, and explanatory or placeholder payloads are
  invalid. Classify intentionally empty or stub template responses with the
  deployed service before making them authority for access changes.
- On ambiguous failure, reuse the last healthy generation only within the
  approved local lease and while it still passes endpoint policy. Only verified
  entitlement extends the lease. A verified denial, locally expired lease,
  explicit deletion, or removal of the selected profile from a valid subscription
  prevents silent fallback. A newly configured link is staged independently and
  cannot inherit cached access from the previous link.
- Let the native scheduler and manual requests share one mutation lock.
  `profile-update-interval` is optional and subordinate to local limits. First
  verify the deployed units and format, then parse only the supported integer
  shape and clamp to documented local bounds. Use the local default for a
  missing, duplicate, or malformed value. Use 72 hours as the proposed
  configurable maximum cache age. The supported bounds and clock handling
  remain [open decisions](roadmap.md). See
  [Remnawave subscription header migration](https://f.docs.rw/t/topic/354/1).

## Profile identity and adaptation

Keep the received document and generated configuration separately on the host.
Use ordered arrays and a canonical content digest for change detection. Derive
the list dynamically from the feed. Keep remarks as display text and use an
opaque local ID. Reconcile with a verified upstream stable ID if available or a
unique, reviewed identity match. If a changed response cannot safely identify
the selected profile, require reselection and follow the approved stop policy.
Never silently choose a similarly named profile or the first array item.

The reviewed adapter transforms a copy. Preserve the order of `routing.rules`,
`outbounds`, DNS servers, balancers, `observatory` and `burstObservatory`, and
their first-match, default-outbound and fallback behavior. Keep the upstream
`routing` JSON authoritative and ignore the Happ routing response header. For
gateway mode, add one owned TPROXY inbound and extend inbound-tag selectors only
where fixture evidence shows the equivalent treatment. Resolve port and tag
conflicts, keep required sniffing, and adapt local SOCKS5 and HTTP to loopback.
Review inbound-specific rules and sniffing conflicts before merging tag behavior.
Set only required socket and logging options. Reject unsafe inbounds, file
references, unsupported external control hooks, and ambiguous transformations.
Regression fixtures must show both the intended diff and preserved behavior.

## VPN endpoint admission

The subscription owner controls the distributed endpoints. Kvazar validates
all effective VPN outbounds, including defaults, balancers, fallbacks,
observatory selectors and supported chains. Unknown tag references, cycles and
unsupported transport dial overrides cause the candidate to fail validation.

Each resolved endpoint must have only public unicast IPv4 or IPv6 answers
outside the host's connected networks. Kvazar passes a literal checked IP to
Xray and preserves the TLS, REALITY and XHTTP identities separately. The
controller re-resolves during reconciliation and preserves the local selection
when endpoint identity remains unambiguous. Subscription HTTPS uses its
separate verified connection to the configured origin. Destinations reached
through a remote proxy are governed by that proxy's routing.
See [Xray socket options](https://xtls.github.io/en/config/transports/sockopt.html).
