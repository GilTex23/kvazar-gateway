import { describe, expect, it } from 'vitest'
import { formatRate, formatSize } from './measurements'

describe('measurement formatting', () => {
  it('distinguishes zero from missing data and scales sizes in binary units', () => {
    expect(formatSize(null, 'en')).toBe('Unknown')
    expect(formatSize('0', 'en')).toBe('0\u00a0B')
    expect(formatSize('1048576', 'en')).toBe('1\u00a0MiB')
    expect(formatSize('1610612736', 'ru')).toBe('1,5\u00a0ГиБ')
    expect(formatSize('1048575', 'en')).toBe('1\u00a0MiB')
  })

  it('rounds large decimal string counters without floating point conversion', () => {
    const base = 2n ** 60n
    const halfStep = (base + 199n) / 200n
    expect(formatSize(String(base + halfStep - 1n), 'en')).toBe('1\u00a0EiB')
    expect(formatSize(String(base + halfStep), 'en')).toBe('1.01\u00a0EiB')
  })

  it('uses decimal bit rates with explicitly localized units', () => {
    expect(formatRate(null, 'ru')).toBe('Нет данных')
    expect(formatRate(0, 'en')).toBe('0\u00a0bit/s')
    expect(formatRate(1_250, 'en')).toBe('1.25\u00a0kbit/s')
    expect(formatRate(12_000_000, 'ru')).toBe('12\u00a0Мбит/с')
    expect(formatRate(1_234_000_000, 'en')).toBe('1.23\u00a0Gbit/s')
  })
})
