import { describe, expect, it, vi } from 'vitest'
import { ApiError, admit, collect, newIntent, type Read } from './api'
import { validPassword } from './access'
import { capabilityReason, isStopped, testReady } from './control'
import type { Capability, Status } from './contract'
import { completeOrder, emptyRule, parseRuleImport, reorder } from './rules'

const timestamp = '2026-12-05T00:00:00Z'
const none = { state: 'UNOBSERVED', value: null, observed_at: null } as const
const observed = <T>(value: T) => ({ state: 'AVAILABLE' as const, value, observed_at: timestamp })
const status: Status = {
  revision: 'revision', observed_at: timestamp, registered: true,
  host: { mode: 'GATEWAY', effective_mode: 'GATEWAY', phase: 'VERIFIED' },
  selection: { mode: 'DISABLED' }, requested_running: false, runtime: observed('STOPPED'), protection: observed('GUARDED'),
  active_selection: none, observed_endpoint_ids: none, health: { agent: 'READY', refresh: 'UNKNOWN' },
  traffic: none, device_count: observed(0), update_available: none, warning_codes: [], pending_operation_id: null,
}
describe('fresh host evidence', () => {
  it('distinguishes guarded Stop, starting without run intent and unknown mode', () => {
    expect(isStopped(status)).toBe(true)
    expect(isStopped({ ...status, runtime: observed('STARTING') })).toBe(false)
    expect(isStopped({ ...status, host: { ...status.host, effective_mode: null } })).toBe(false)
    expect(isStopped({ ...status, pending_operation_id: 'accepted' })).toBe(false)
    expect(isStopped({ ...status, runtime: { ...observed('STOPPED' as const), state: 'STALE' } })).toBe(false)
    expect(status.device_count.value).toBe(0)
    expect(status.traffic.value).toBeNull()
  })
  it('requires observed local TEST readiness', () => {
    const runtime = observed('READY' as const)
    expect(testReady({ ...status, runtime })).toBe(false)
    const host = { mode: 'TEST', effective_mode: 'TEST', phase: 'VERIFIED' } as const
    expect(testReady({ ...status, host, runtime })).toBe(true)
    expect(testReady({ ...status, host, runtime: none })).toBe(false)
  })
  it('gates absent, unverified and mode-restricted operations', () => {
    const capabilities: Capability[] = [
      { id: 'runtime.start', availability: 'AVAILABLE', modes: ['TEST', 'GATEWAY'], reason_code: null },
      { id: 'events.list', availability: 'UNAVAILABLE', modes: [], reason_code: 'NATIVE_GAP' },
    ]
    expect(capabilityReason(capabilities, 'runtime.start', 'DIRECT')).toBe('MODE_RESTRICTED')
    expect(capabilityReason(capabilities, 'events.list')).toBe('NATIVE_GAP')
    expect(capabilityReason(capabilities, 'monitoring.get')).toBe('UNAVAILABLE')
    expect(capabilityReason(capabilities, 'runtime.start', 'TEST')).toBeUndefined()
  })
})

it('preserves the full request and UUIDv7 on retry and prevents an expired retry', async () => {
  const intent = newIntent({ path: '/runtime/stop', method: 'POST', body: {} })
  expect(intent.key).toMatch(/^[a-f0-9]{8}-[a-f0-9]{4}-7[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/)
  const calls: RequestInit[] = []
  const fetcher = vi.spyOn(globalThis, 'fetch').mockImplementation(async (_path, init) => {
    calls.push(init ?? {})
    if (calls.length === 1) throw new TypeError('Connection lost')
    return new Response(JSON.stringify({ operation_id: 'same-job' }), { status: 202, headers: { Location: '/api/v1/operations/same-job' } })
  })
  try {
    const signal = new AbortController().signal
    await expect(admit(intent, 'fixture', signal)).rejects.toMatchObject({ safe: { code: 'OUTCOME_UNKNOWN' } })
    await expect(admit(intent, 'fixture', signal)).resolves.toEqual({ operation_id: 'same-job' })
    expect(new Headers(calls[0].headers).get('idempotency-key')).toBe(new Headers(calls[1].headers).get('idempotency-key'))
    expect(calls.map((request) => [request.method, request.body])).toEqual([['POST', '{}'], ['POST', '{}']])
    await expect(admit({ ...intent, createdAt: 0 }, 'fixture', signal)).rejects.toMatchObject({ safe: { code: 'IDEMPOTENCY_WINDOW_EXPIRED' } })
    expect(fetcher).toHaveBeenCalledTimes(2)
  } finally { fetcher.mockRestore() }
})

it('preserves the Stop reserve retry time on an admission rejection', async () => {
  const intent = newIntent({ path: '/runtime/start', method: 'POST', body: { expected_revision: status.revision } })
  const error = { code: 'STOP_RESERVE_EXHAUSTED', retry_after_ms: 86_520_001, details: { retry_at: timestamp } }
  const fetcher = vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify({ error }), { status: 409 }))
  try {
    await expect(admit(intent, 'fixture', new AbortController().signal)).rejects.toMatchObject({ safe: error })
    expect(fetcher).toHaveBeenCalledTimes(1)
  } finally { fetcher.mockRestore() }
})

it('rejects a paginated snapshot whose revision changed between pages', async () => {
  const page = (cursor: boolean) => cursor ? { items: [], next_cursor: null, revision: 'second' } : { items: [], next_cursor: 'cursor', revision: 'first' }
  const read = ((path: string) => Promise.resolve(page(path.includes('cursor=')))) as Read
  await expect(collect(read, '/routing/rules')).rejects.toBeInstanceOf(ApiError)
})

it('allows Unicode passwords without truncation and enforces length', () => {
  expect(validPassword('🔑'.repeat(128))).toBe(true)
  expect(validPassword('🔑'.repeat(129))).toBe(false)
  expect(validPassword('я'.repeat(11))).toBe(false)
})

it('requires complete ordering and accepts only versioned local rules', () => {
  const input = { ...emptyRule, name: 'Documentation example', value: 'example.invalid' }
  const rules = [{ ...input, rule_id: 'a' }, { ...input, rule_id: 'b' }]
  const proposed = reorder(rules, 'b', -1)
  expect(proposed).toEqual(['b', 'a'])
  expect(completeOrder(rules, proposed ?? [])).toBe(true)
  expect(completeOrder(rules, ['a', 'a'])).toBe(false)
  expect(completeOrder(rules, ['a'])).toBe(false)
  expect(parseRuleImport(JSON.stringify({ format_version: 1, rules: [input] }))).toEqual({ format_version: 1, rules: [input] })
  expect(() => parseRuleImport(JSON.stringify({ format_version: 1, rules }))).toThrow()
})
