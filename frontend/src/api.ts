import { isId, isRecord, type Page, type Receipt, type SafeError, type Session, type SetupState } from './contract'

const prefix = '/api/v1'
const requestTimeout = 18_000
export class ApiError extends Error {
  constructor(readonly safe: SafeError, readonly status: number) { super(safe.code) }
}
export function asError(error: unknown): ApiError {
  return error instanceof ApiError ? error : new ApiError({ code: 'INVALID_RESPONSE' }, 0)
}

export type Request = { path: string; method: 'POST' | 'PUT' | 'PATCH' | 'DELETE'; body?: object; revision?: string }
export type Intent = Request & { key: string; createdAt: number }
export function newIntent(request: Request, createdAt = Date.now()): Intent {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  for (let index = 0; index < 6; index++) bytes[index] = Math.floor(createdAt / 256 ** (5 - index)) % 256
  bytes[6] = (bytes[6] & 15) | 112
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  const key = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
  return { ...request, key, createdAt }
}

export async function http<T>(path: string, init?: Omit<Request, 'path'>, auth?: {
  csrf?: string; key?: string; signal?: AbortSignal
}): Promise<T> {
  const headers = new Headers({ Accept: 'application/json' })
  if (init?.body !== undefined) headers.set('Content-Type', 'application/json')
  if (init?.revision !== undefined) headers.set('If-Match', `"${init.revision}"`)
  if (auth?.csrf) headers.set('X-CSRF-Token', auth.csrf)
  if (auth?.key) headers.set('Idempotency-Key', auth.key)
  const timeout = AbortSignal.timeout(requestTimeout)
  let response: Response
  try {
    response = await fetch(prefix + path, {
      method: init?.method, body: init?.body === undefined ? undefined : JSON.stringify(init.body), headers,
      signal: auth?.signal ? AbortSignal.any([timeout, auth.signal]) : timeout,
      credentials: 'same-origin', mode: 'same-origin', redirect: 'error', cache: 'no-store',
      // WebKit can serialize Origin as null for same-origin writes that inherit no-referrer.
      ...(init && { referrerPolicy: 'strict-origin' as const }),
    })
  } catch (error) {
    if (auth?.signal?.aborted) throw error
    throw new ApiError({ code: auth?.key ? 'OUTCOME_UNKNOWN' : 'TRANSPORT_UNAVAILABLE' }, 0)
  }
  if (response.status === 204 && !auth?.key) return undefined as T
  let value: unknown
  try { value = await response.json() } catch {
    throw new ApiError({ code: auth?.key ? 'OUTCOME_UNKNOWN' : 'INVALID_RESPONSE' }, response.status)
  }
  if (!response.ok) {
    const error = isRecord(value) && isRecord(value.error) ? value.error : {}
    const code = typeof error.code === 'string' && /^[A-Z_]{1,64}$/.test(error.code)
      ? error.code : auth?.key ? 'OUTCOME_UNKNOWN' : 'INVALID_RESPONSE'
    const details = isRecord(error.details) ? error.details : {}
    throw new ApiError({ code, request_id: isId(error.request_id) ? error.request_id : undefined,
      retry_after_ms: typeof error.retry_after_ms === 'number' ? error.retry_after_ms : undefined,
      details: { operation_id: isId(details.operation_id) ? details.operation_id : undefined,
        field: typeof details.field === 'string' && /^[.a-z_]{1,64}$/.test(details.field) ? details.field : undefined,
        reason: typeof details.reason === 'string' && /^[A-Z_]{1,64}$/.test(details.reason) ? details.reason : undefined,
        reason_code: typeof details.reason_code === 'string' && /^[A-Z_]{1,64}$/.test(details.reason_code) ? details.reason_code : undefined,
        rollback_reason_code: typeof details.rollback_reason_code === 'string' && /^[A-Z_]{1,64}$/.test(details.rollback_reason_code) ? details.rollback_reason_code : undefined,
        retry_at: typeof details.retry_at === 'string' && details.retry_at.length <= 32 && Number.isFinite(Date.parse(details.retry_at)) ? details.retry_at : undefined },
    }, response.status)
  }
  if (auth?.key && (response.status !== 202 || !isRecord(value) || !isId(value.operation_id) ||
    response.headers.get('Location') !== `${prefix}/operations/${value.operation_id}`)) {
    throw new ApiError({ code: 'OUTCOME_UNKNOWN' }, 0)
  }
  return value as T
}

export function sessionValue(value: unknown): Session {
  if (isRecord(value) && value.role === 'ADMIN' && typeof value.username === 'string' &&
    typeof value.csrf_token === 'string' && typeof value.idle_expires_at === 'string' &&
    typeof value.expires_at === 'string') {
    return { role: value.role, username: value.username, csrf_token: value.csrf_token,
      idle_expires_at: value.idle_expires_at, expires_at: value.expires_at }
  }
  throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
}

export async function setupState(signal?: AbortSignal): Promise<SetupState> {
  const value = await http<unknown>('/auth/setup', undefined, { signal })
  if (isRecord(value) && (value.state === 'READY' || value.state === 'UNINITIALIZED' || value.state === 'RECOVERY_PENDING')) return value.state
  throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
}

export type Read = <T>(path: string, signal?: AbortSignal) => Promise<T>
export async function collect<T>(read: Read, path: string, signal?: AbortSignal): Promise<Page<T>> {
  const items: T[] = []
  const cursors = new Set<string>()
  let cursor: string | null = null
  let revision: string | undefined
  do {
    const query = new URLSearchParams({ limit: '100' })
    if (cursor) query.set('cursor', cursor)
    const page: Page<T> = await read<Page<T>>(`${path}${path.includes('?') ? '&' : '?'}${query}`, signal)
    if (!Array.isArray(page.items) || !isId(page.revision) || (page.next_cursor !== null && typeof page.next_cursor !== 'string')) {
      throw new ApiError({ code: 'INVALID_RESPONSE' }, 0)
    }
    if (revision !== undefined && (revision !== page.revision || cursors.has(cursor ?? ''))) {
      throw new ApiError({ code: 'REVISION_CONFLICT' }, 409)
    }
    if (cursor) cursors.add(cursor)
    revision = page.revision
    items.push(...page.items)
    cursor = page.next_cursor
  } while (cursor)
  return { items, revision, next_cursor: null }
}

export const admit = (intent: Intent, csrf: string, signal: AbortSignal) =>
  Date.now() - intent.createdAt < 86_400_000
    ? http<Receipt>(intent.path, intent, { csrf, key: intent.key, signal })
    : Promise.reject(new ApiError({ code: 'IDEMPOTENCY_WINDOW_EXPIRED' }, 410))
