export type HostMode = 'TEST' | 'GATEWAY' | 'DIRECT'
export type Source = { subscription_id: string; profile_id: string }
export type Pool = { kind: 'ALL' } | { kind: 'WHITELIST' | 'BLACKLIST'; endpoint_ids: string[] }
export type Selection =
  | ({ mode: 'PROVIDER_PROFILE' } & Source)
  | ({ mode: 'MANUAL'; endpoint_id: string } & Source)
  | { mode: 'GATEWAY_AUTO'; sources: Source[]; pool: Pool; strategy: string;
      subscription_id?: string; profile_id?: string;
      probe?: { probe_id: string; interval_seconds: number };
      fallback?: { kind: 'BLOCK' } | { kind: 'ENDPOINT'; endpoint_id: string } }
  | { mode: 'DISABLED'; subscription_id?: string; profile_id?: string }

export type Observed<T> =
  | { state: 'AVAILABLE' | 'STALE'; value: T; observed_at: string }
  | { state: 'UNOBSERVED' | 'UNSUPPORTED'; value: null; observed_at: null }
export type Traffic = { rx_bytes: string; tx_bytes: string; rx_bps: number | null; tx_bps: number | null;
  scope: 'INTERFACE' | 'XRAY' | 'GATEWAY_GUARD'; reset_at: string | null }
export type Incident = {
  component: 'XRAY' | 'DHCP' | 'FORWARDING'
  phase: 'IDLE' | 'WAIT_NETWORK' | 'BACKOFF' | 'VERIFYING' | 'READY' | 'NEEDS_OPERATOR'
  reason: string | null; attempts: number; interrupted_at: string | null; next_retry_at: string | null
  recovered_at: string | null; outcome: 'PENDING' | 'RECOVERED' | null
}
export type RecoveryStatus = Incident & {
  dhcp: Incident; forwarding?: Incident; pause_requested: boolean; controller: 'UNKNOWN' | 'RUNNING' | 'READY' | 'DEGRADED'
  last_completion: string | null; panel_service: string; observer: string
}
export type Status = {
  recovery?: Observed<RecoveryStatus>
  revision: string; observed_at: string; registered: boolean
  host: { mode: HostMode; effective_mode: HostMode | null; phase: 'VERIFIED' | 'TRANSITIONING' | 'DEGRADED' }
  selection: Selection; requested_running: boolean
  runtime: Observed<'STOPPED' | 'STARTING' | 'READY' | 'DEGRADED'>
  protection: Observed<'OFF' | 'GUARDED' | 'INTERCEPTING' | 'UNVERIFIED'>
  vpn_paused?: Observed<boolean>
  active_selection: Observed<{ generation_id: string; selection: Selection }>
  observed_endpoint_ids: Observed<string[]>
  health: { agent: 'READY' | 'DEGRADED'; refresh: 'READY' | 'DEGRADED' | 'UNKNOWN' }
  traffic: Observed<Traffic>; device_count: Observed<number>; update_available: Observed<boolean>
  warning_codes: string[]; pending_operation_id: string | null
}
export type Health = Pick<Status, 'observed_at' | 'revision' | 'runtime' | 'protection' | 'warning_codes'> & { services: Status['health'] }
export type MetricPoint = {
  observed_at: string; gap_before: boolean; interface: string | null; counter_reset: boolean;
  cpu_pct: number | null; memory_used_bytes: string | null; rx_bps: number | null; tx_bps: number | null;
}
export type MetricHistory = {
  interval_seconds: number; capacity: number; age_seconds: number | null; stale: boolean; points: MetricPoint[];
}
export type MonitoringReport = {
  observed_at: string; cpu_pct: Observed<number>; uptime_seconds: Observed<number>;
  memory: Observed<{ used_bytes: string; total_bytes: string }>;
  disk: Observed<{ used_bytes: string; total_bytes: string }>;
  interfaces: Observed<{ name: string; up: boolean | null; traffic: Traffic }[]>;
  services: { xray: Observed<string>; dhcpv4: Observed<string> };
  history?: MetricHistory;
}
export type AppUpdateReport = {
  current_revision: string | null; previous_revision: string | null; pending_revision: string | null;
  availability: { time_unix: number; available: boolean; target_revision: string } | null;
  history: { result: string; time_unix: number; old_revision: string; new_revision: string }[];
}
export type ArtifactBundle = { bundle_id: string; xray: string; geoip: string; geosite: string };
export type ArtifactReport = { current: ArtifactBundle; previous: ArtifactBundle | null;
  geo_update?: { checked_at: number | null; result: string; target_version: string | null };
  targets: Page<{ artifact: 'XRAY' | 'GEOIP' | 'GEOSITE'; version: string }> };
export type Capability = { id: string; availability: 'AVAILABLE' | 'UNAVAILABLE'; modes: HostMode[]; reason_code: string | null }
export type SafeError = { code: string; retry_after_ms?: number; request_id?: string;
  details?: { field?: string; reason?: string; operation_id?: string; reason_code?: string; rollback_reason_code?: string; retry_at?: string } }
export type Operation = { operation_id: string; operation: string;
  state: 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED' | 'SUPERSEDED' | 'UNKNOWN';
  submitted_at: string; started_at: string | null; finished_at: string | null; phase?: string | null;
  completed_revision: string | null; poll_after_ms: number | null;
  result?: unknown; error?: SafeError; recovery: 'NONE' | 'PREVIOUS_APPROVED' | 'GUARDED' | 'NEEDS_OPERATOR' }
export type Receipt = { operation_id: string }
export type Session = { username: string; role: 'ADMIN'; csrf_token: string; idle_expires_at: string; expires_at: string }
export type SetupState = 'UNINITIALIZED' | 'READY' | 'RECOVERY_PENDING'
export type Page<T> = { items: T[]; next_cursor: string | null; revision: string }

export type SubscriptionPatch = { name?: string | null; enabled?: boolean; url?: string;
  credential?: { action: 'REPLACE'; token: string } | { action: 'CLEAR' };
  provider?: 'auto' | 'remnawave' | 'generic'; interval_seconds?: number; cache_hours?: number;
  user_agent?: string; device_model?: string; userinfo_expiry?: boolean; provider_interval_hours?: boolean }
export type Subscription = { subscription_id: string; name: string; provider_title: string | null;
  provider: NonNullable<SubscriptionPatch['provider']>; enabled: boolean;
  state: 'NEW' | 'READY' | 'TEMPORARY_FAILURE' | 'DENIED' | 'EXPIRED' | 'LEASE_EXPIRED' | 'EMPTY' | 'DISABLED';
  eligible: boolean; interval_seconds: number; cache_hours: number; last_refresh_at: string | null;
  next_refresh_at: string | null; authorized_until: string | null; provider_expiry_at: string | null;
  quota: Observed<{ limit_bytes: string | null; used_bytes: string | null; unlimited?: boolean }>; last_error_code: string | null }
export type Profile = Source & { name: string; transports: string[]; endpoint_ids: string[]; eligible: boolean; reason_code: string | null }
export type ProbeMethod = 'ICMP' | 'TCP' | 'HTTPS_HEAD' | 'HTTPS_GET'
export type ServerProbe = { method: ProbeMethod; status: 'OK' | 'TIMEOUT' | 'UNAVAILABLE';
  latency_ms: number | null; observed_at: string; reason_code: string | null }
export type Server = { endpoint_id: string; subscription_id: string | null; profile_ids: string[];
  name: string; labels: string[]; category: string | null; transport: string | null;
  country_code?: string | null; latest_probe?: ServerProbe | null;
  present: boolean; enabled: boolean; auto_eligible: boolean;
  reason_code?: 'AMBIGUOUS' | null;
  reachability: Observed<'REACHABLE' | 'UNREACHABLE'>; latency_ms: Observed<number> }
export type PoolMember = Pick<Server, 'endpoint_id' | 'reachability' | 'latency_ms'> & {
  eligible: boolean; selected: boolean; reason_code: string | null }
export type Connection = { revision: string; selection: Selection }

export type RuleInput = { name: string; kind: 'domain' | 'exact-domain' | 'ip' | 'cidr'; value: string;
  action: 'DIRECT' | 'PROXY' | 'BLOCK' | 'DEFAULT'; enabled: boolean }
export type Rule = RuleInput & { rule_id: string }
export type RuleFile = { format_version: 1; rules: RuleInput[] }
export type RuleChange = { action: 'ADD'; rule: RuleInput } |
  { action: 'EDIT'; rule_id: string; fields: Partial<RuleInput> } |
  { action: 'REMOVE'; rule_id: string } | { action: 'REORDER'; rule_ids: string[] } |
  ({ action: 'IMPORT_REPLACE' } & RuleFile)
export type RoutingSummary = { rule_id: string | null; order: number;
  origin: 'SYSTEM' | 'LOCAL' | 'PROVIDER' | 'DEFAULT'; match: Pick<RuleInput, 'kind' | 'value'> | null;
  generation_id?: string; conditions?: { kind: 'domain' | 'ip' | 'port' | 'protocol' | 'network'; values: string[]; remaining: number }[];
  target: RuleInput['action'] | 'BALANCER' | 'OTHER'; reason_code: string | null }
export type DevicePolicy = 'ROUTING_RULES' | 'VPN_ONLY' | 'DIRECT' | 'BLOCKED'
export type Device = { device_id: string; name: string; hostname?: string; group_id: string | null;
  neighbor_observation?: 'REACHABLE' | 'CACHED' | 'POLICY_ONLY';
  observed_ipv4?: string[]; dhcp_ipv4?: string[]; direct_ipv4?: string | null;
  ipv4: string | null; mac: string | null; enrolled: boolean; last_seen_at: string | null;
  requested_policy: DevicePolicy | null; effective_policy: Observed<DevicePolicy>;
  effective_policy_reason_code?: string | null; traffic: Observed<Traffic> }
export type Enrollment = { interface: string; client_ipv4: string; client_mac: string }
export type LanTarget = { interface: string; upstream_ipv4: string }
export type LanGateway = LanTarget & { subnet: string; gateway_ipv4: string;
  forwarding: Observed<'ENABLED' | 'DISABLED' | 'UNVERIFIED'>; dhcpv4_configured?: boolean;
  dns_listener?: Observed<{ address: string; port: number }> }
export type ModeTarget = { target: 'TEST' } | { target: 'DIRECT'; upstream_restored?: true }
  | { target: 'GATEWAY'; enrollment: Enrollment } | { target: 'GATEWAY'; lan_gateway: LanTarget }
export type ModePlan = { plan_id: string; target: ModeTarget; expected_revision: string; expires_at: string; warning_codes: string[] }
export type ModeReceipt = { effective_mode: HostMode | null; protection: Status['protection']; client_route_action: 'NONE' | 'RESTORE_UPSTREAM' }
export type Network = { host_path?: Observed<HostIpv4 & { source: 'STATIC' | 'DHCP' | 'UNKNOWN'; cutover_allowed: boolean; reasons: string[] }>; revision: string; enrollment: Enrollment | null; lan_gateway?: LanGateway;
  interfaces: Observed<{ name: string; up: boolean; cidrs: string[] }[]>;
  upstream: Observed<{ interface: string; address: string }>; dns_resolvers: Observed<string[]>; warning_codes: string[] }
export type DhcpSettings = { interface: string; start: string; end: string; dns: string[];
  lease_seconds: number; reservations: Record<string, string> }
export type DhcpChange = { kind: 'DHCPV4' } & ({ action: 'CONFIGURE'; settings: DhcpSettings } |
  { action: 'ENABLE'; router_dhcp_disabled: true } | { action: 'DISABLE' })
type HostIpv4 = { interface: string; address: string; prefix: number; gateway: string; dns: string[] }
export type HostPreparationValues = HostIpv4 & { pool_start: string; pool_end: string }
export type HostPreparationChange = { kind: 'DHCPV4_HOST' } & ({ action: 'PREPARE'; provider?: undefined; values: HostPreparationValues } |
  { action: 'PREPARE'; provider: 'EXTERNAL'; values: HostIpv4 } |
  { action: 'COMMIT' } | { action: 'RESTORE'; router_dhcp_restored: true })
export type HostPreparation = {
  available: boolean; state: 'IDLE' | 'QUEUED' | 'APPLYING' | 'AWAITING_CONFIRMATION' | 'COMMITTED' | 'ROLLING_BACK' | 'VERIFYING_RECOVERY' | 'ROLLED_BACK' | 'FAILED';
  current?: HostIpv4 & { dynamic: boolean }; proposed?: HostPreparationValues; values: HostPreparationValues | HostIpv4 | null;
  expires_at: number | null; error: string | null
}
export type DhcpStatus = { revision: string; enabled: boolean; active: boolean; package_available: boolean;
  configuration: DhcpSettings | null; leases: Observed<{ mac: string; ipv4: string; expires_at_unix: number; hostname?: string }[]>;
  leases_truncated: boolean; host_preparation?: HostPreparation }

export const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value)
export const isId = (value: unknown): value is string => typeof value === 'string' && /^[a-zA-Z0-9_-]{1,96}$/.test(value)
export const pathId = (value: string) => encodeURIComponent(value)
export const inProgress = (operation: Operation) => operation.state === 'PENDING' || operation.state === 'RUNNING'
export const sourceOf = (selection: Selection) => selection.mode === 'GATEWAY_AUTO' ? selection.sources?.[0] ?? selection : selection
