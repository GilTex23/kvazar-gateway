import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { admit, ApiError, asError, http, newIntent, sessionValue, type Intent, type Read, type Request } from './api'
import { inProgress, isId, isRecord, type Capability, type HostMode, type Operation, type Session, type Status } from './contract'

type Tracked = { id: string; receipt?: Operation; error?: ApiError }
type Control = {
  read: Read; authWrite: (path: string, body: object) => Promise<unknown>; submit: (intent: Intent) => Promise<string>
  session: Session; status: Status | null; statusError: ApiError | null; ready: boolean; stopped: boolean
  operations: Tracked[]; track: (id: string) => void; invalidate: () => void; version: number
  reason: (id: string, mode?: HostMode) => string | undefined; retryStatus: () => void
}
const Context = createContext<Control | null>(null)
export const statusPollMs = 5_000
export const isStopped = (status: Status | null) => status?.host.phase === 'VERIFIED' && status.host.effective_mode !== null &&
  status.runtime.state === 'AVAILABLE' && status.runtime.value === 'STOPPED' && !status.requested_running && !status.pending_operation_id
export const testReady = (status: Status) => status.host.effective_mode === 'TEST' && status.host.phase === 'VERIFIED' &&
  status.runtime.state === 'AVAILABLE' && status.runtime.value === 'READY'

export function capabilityReason(capabilities: Capability[], id: string, mode?: HostMode) {
  const capability = capabilities.find((item) => item?.id === id)
  if (!capability) return 'UNAVAILABLE'
  if (capability.availability !== 'AVAILABLE' || !Array.isArray(capability.modes)) return capability.reason_code || 'UNAVAILABLE'
  return mode && !capability.modes.includes(mode) ? 'MODE_RESTRICTED' : undefined
}

function statusValue(value: unknown): Status {
  if (!isRecord(value) || !isId(value.revision) || typeof value.observed_at !== 'string' ||
    typeof value.registered !== 'boolean' || typeof value.requested_running !== 'boolean' ||
    !isRecord(value.host) || !['TEST', 'GATEWAY', 'DIRECT'].includes(String(value.host.mode)) ||
    !(value.host.effective_mode === null || ['TEST', 'GATEWAY', 'DIRECT'].includes(String(value.host.effective_mode))) ||
    !['VERIFIED', 'TRANSITIONING', 'DEGRADED'].includes(String(value.host.phase)) ||
    !isRecord(value.selection) || !['PROVIDER_PROFILE', 'GATEWAY_AUTO', 'MANUAL', 'DISABLED'].includes(String(value.selection.mode)) ||
    (value.selection.mode === 'GATEWAY_AUTO' && value.selection.sources !== undefined && !Array.isArray(value.selection.sources)) ||
    !isRecord(value.health) || !Array.isArray(value.warning_codes) ||
    !(value.pending_operation_id === null || isId(value.pending_operation_id)) ||
    !['runtime', 'protection', 'active_selection', 'observed_endpoint_ids', 'traffic', 'device_count', 'update_available'].every((key) => {
      const observation = value[key]
      return isRecord(observation) && (['AVAILABLE', 'STALE'].includes(String(observation.state))
        ? typeof observation.observed_at === 'string' && observation.value != null
        : ['UNOBSERVED', 'UNSUPPORTED'].includes(String(observation.state)) && observation.observed_at === null && observation.value === null)
    })) throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
  return value as Status
}

function operationValue(value: unknown, id: string) {
  if (!isRecord(value) || value.operation_id !== id || typeof value.operation !== 'string' ||
    !['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED', 'SUPERSEDED', 'UNKNOWN'].includes(String(value.state)) ||
    !['NONE', 'PREVIOUS_APPROVED', 'GUARDED', 'NEEDS_OPERATOR'].includes(String(value.recovery)) ||
    typeof value.submitted_at !== 'string') throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
  return value as Operation
}

export function ControlProvider({ initialSession, onExpired, ids, children }: {
  initialSession: Session; onExpired: () => void; ids: Set<string>; children: ReactNode
}) {
  const [session, setSession] = useState(initialSession)
  const [lifetime] = useState(() => new AbortController())
  const [status, setStatus] = useState<Status | null>(null)
  const [statusError, setStatusError] = useState<ApiError | null>(null)
  const [capabilities, setCapabilities] = useState<Capability[]>([])
  const [version, setVersion] = useState(0)
  const [operations, setOperations] = useState<Tracked[]>(() => [...ids].map((id) => ({ id })))
  const reconciliation = useRef(new Set(ids))
  const statusRequest = useRef<AbortController | null>(null)
  const refreshCaps = useRef(true)
  const knownOffline = useRef(false)
  const retryWake = useRef<(() => void) | null>(null)
  const previous = useRef<Status | null>(null)
  const lastStatusAt = useRef(0)
  const [statusWarm, setStatusWarm] = useState(false)

  async function authenticated<T>(path: string, request?: Request, key?: string, signal?: AbortSignal): Promise<T> {
    if (lifetime.signal.aborted) throw new ApiError({ code: 'AUTH_REQUIRED' }, 401)
    const combined = signal ? AbortSignal.any([signal, lifetime.signal]) : lifetime.signal
    try { return await http<T>(path, request, { csrf: request ? initialSession.csrf_token : undefined, key, signal: combined }) }
    catch (error) {
      if (!combined.aborted && ['AUTH_REQUIRED', 'CSRF_INVALID'].includes(asError(error).safe.code)) onExpired()
      throw error
    }
  }
  // The provider is recreated for each login. Background readers share that session lifetime.
  const read: Read = useCallback((path, signal) => authenticated(path, undefined, undefined, signal), [initialSession, onExpired, lifetime])
  const track = useCallback((id: string) => {
    if (!isId(id)) return
    // Keep an in-memory receipt list across reauthentication. It contains opaque identifiers only.
    ids.add(id)
    setOperations((current) => current.some((item) => item.id === id) ? current : [{ id }, ...current])
  }, [ids])
  const invalidate = useCallback(() => {
    setVersion((previous) => previous + 1)
    retryWake.current?.()
  }, [])
  const retryStatus = () => { refreshCaps.current = true; invalidate() }

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>
    let sessionPoll = 0
    async function refresh() {
      clearTimeout(timer)
      statusRequest.current?.abort()
      if (document.visibilityState === 'hidden') return
      const controller = new AbortController()
      statusRequest.current = controller
      if (Date.now() - lastStatusAt.current > 3 * statusPollMs) setStatusWarm(false)
      try {
        if (Date.now() >= sessionPoll) {
          const credentials = sessionValue(await read('/auth/session', controller.signal))
          if (controller.signal.aborted) return
          setSession(credentials); sessionPoll = Date.now() + 30_000
        }
        const fresh = statusValue(await read('/status', controller.signal))
        if (controller.signal.aborted) return
        const reconnected = knownOffline.current
        if (reconnected || (previous.current !== null && previous.current.revision !== fresh.revision)) setVersion((count) => count + 1)
        if (previous.current?.registered !== fresh.registered || previous.current?.revision !== fresh.revision ||
          previous.current?.host.effective_mode !== fresh.host.effective_mode || reconnected) refreshCaps.current = true
        previous.current = fresh
        knownOffline.current = false
        lastStatusAt.current = Date.now()
        setStatus(fresh); setStatusError(null); setStatusWarm(true)
        if (fresh.pending_operation_id) track(fresh.pending_operation_id)
        if (refreshCaps.current) {
          const value = await read<Capability[]>('/capabilities', controller.signal)
          if (controller.signal.aborted) return
          setCapabilities(Array.isArray(value) ? value : [])
          refreshCaps.current = false
        }
      } catch (error) {
        if (!controller.signal.aborted) { knownOffline.current = true; setStatusError(asError(error)) }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(() => void refresh(), statusPollMs)
      }
    }
    const wake = () => void refresh()
    retryWake.current = wake
    wake()
    window.addEventListener('focus', wake); window.addEventListener('online', wake)
    document.addEventListener('visibilitychange', wake)
    return () => {
      retryWake.current = null; lifetime.abort(); statusRequest.current?.abort(); clearTimeout(timer)
      window.removeEventListener('focus', wake); window.removeEventListener('online', wake)
      document.removeEventListener('visibilitychange', wake)
    }
  }, [read, track, lifetime])

  const submit = async (intent: Intent) => {
    if (lifetime.signal.aborted) throw new ApiError({ code: 'AUTH_REQUIRED' }, 401)
    try {
      const receipt = await admit(intent, initialSession.csrf_token, lifetime.signal)
      track(receipt.operation_id)
      return receipt.operation_id
    } catch (error) {
      const { safe } = asError(error)
      if (safe.code === 'STOP_PENDING' && safe.details?.operation_id) {
        track(safe.details.operation_id)
        return safe.details.operation_id
      }
      if (!lifetime.signal.aborted) {
        if (['AUTH_REQUIRED', 'CSRF_INVALID'].includes(safe.code)) onExpired()
        else if (['REVISION_CONFLICT', 'OUTCOME_UNKNOWN', 'PLAN_EXPIRED', 'IDEMPOTENCY_WINDOW_EXPIRED', 'RUNTIME_NOT_STOPPED', 'HOST_MODE_CONFLICT'].includes(safe.code)) invalidate()
      }
      throw error
    }
  }
  const ready = !!status && statusWarm && !statusError
  const stopped = ready && isStopped(status) && !operations.some((item) => item.receipt
    ? inProgress(item.receipt) && ['runtime.start', 'runtime.restart', 'mode.set'].includes(item.receipt.operation) : !item.error)
  return <Context.Provider value={{ read, submit, session, status, statusError, ready, stopped, operations, track, invalidate, version,
    authWrite: (path, body) => authenticated(path, { path, method: 'POST', body }), retryStatus,
    reason: (id, mode = status?.host.effective_mode ?? status?.host.mode) => capabilityReason(capabilities, id, mode),
  }}>
    {children}
    {operations.map(({ id }) => <OperationPoll key={id} id={id} read={read} update={(receipt, error) => {
      setOperations((current) => current.map((item) => item.id === id ? { id, receipt: receipt ?? item.receipt, error } : item))
      if (receipt && !inProgress(receipt)) {
        if (reconciliation.current.has(id)) { reconciliation.current.delete(id); return }
        invalidate()
      }
    }}/>)}</Context.Provider>
}

function OperationPoll({ id, read, update }: { id: string; read: Read; update: (receipt?: Operation, error?: ApiError) => void }) {
  const updateRef = useRef(update)
  updateRef.current = update
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    let delay = 500
    async function poll() {
      try {
        const receipt = operationValue(await read(`/operations/${id}`, controller.signal), id)
        if (controller.signal.aborted) return
        updateRef.current(receipt)
        if (!inProgress(receipt)) return
        delay = Math.max(250, Math.min(10_000, receipt.poll_after_ms ?? 500))
      } catch (error) {
        if (controller.signal.aborted) return
        const failure = asError(error)
        updateRef.current(undefined, failure)
        if (failure.safe.code === 'NOT_FOUND') return
        delay = Math.min(15_000, delay * 2)
      }
      timer = setTimeout(() => void poll(), delay)
    }
    void poll()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [read, id])
  return null
}

export function useControl() {
  const control = useContext(Context)
  if (!control) throw new Error('Control provider is required')
  return control
}

export function useCommand() {
  const { submit, operations, invalidate } = useControl()
  const [id, setId] = useState<string>()
  const [error, setError] = useState<ApiError>()
  const [sending, setSending] = useState(false)
  const [uncertain, setUncertain] = useState(false)
  const pending = useRef(false)
  const retryIntent = useRef<Intent | null>(null)
  const tracked = operations.find((item) => item.id === id)
  const operation = tracked?.receipt
  const busy = sending || (!!id && (operation ? inProgress(operation) : !tracked?.error || tracked.error.safe.code !== 'NOT_FOUND'))
  async function run(intent: Intent) {
    if (pending.current) return false
    pending.current = true; setSending(true); setError(undefined)
    try { setId(await submit(intent)); retryIntent.current = null; setUncertain(false); return true }
    catch (error) {
      const failure = asError(error)
      retryIntent.current = failure.safe.code === 'OUTCOME_UNKNOWN' ? intent : null
      setUncertain(retryIntent.current !== null); setError(failure)
      return false
    } finally { pending.current = false; setSending(false) }
  }
  return { id, operation, tracked, busy, sending, error, uncertain,
    send: (request: Request) => busy || uncertain ? Promise.resolve(false) : run(newIntent(request)),
    retry: () => { if (retryIntent.current) void run(retryIntent.current) },
    discard: () => { retryIntent.current = null; setUncertain(false); setError(undefined); invalidate() },
  }
}

export function useResource<T>(key: string | null, load: (read: Read, signal: AbortSignal) => Promise<T>, refreshAfterWrite = true, pollMs = 0) {
  const { read, version } = useControl()
  const generation = refreshAfterWrite ? version : 0
  const [manual, setManual] = useState(0)
  const [snapshot, setSnapshot] = useState<{ key: string; generation: number; manual: number; data?: T; error?: ApiError }>()
  const loadRef = useRef(load)
  loadRef.current = load
  useEffect(() => {
    if (!key) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    async function refresh(resource: string) {
      try {
        const value = await loadRef.current(read, controller.signal)
        if (!controller.signal.aborted) setSnapshot({ key: resource, generation, manual, data: value })
      } catch (failure) {
        if (!controller.signal.aborted) setSnapshot((previous) => ({ key: resource, generation, manual,
          data: previous?.key === resource ? previous.data : undefined, error: asError(failure) }))
      } finally {
        if (pollMs && !controller.signal.aborted) timer = setTimeout(() => void refresh(resource), pollMs)
      }
    }
    void refresh(key)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [key, generation, manual, pollMs, read])
  const current = snapshot?.key === key ? snapshot : undefined
  const loading = !!key && (!current || current.generation !== generation || current.manual !== manual)
  return { data: current?.data, error: current?.error, loading, fresh: !loading && !!current && !current.error,
    retry: () => setManual((value) => value + 1) }
}
