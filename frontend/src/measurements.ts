const sizeUnits = [
  ['B', 'Б'], ['KiB', 'КиБ'], ['MiB', 'МиБ'], ['GiB', 'ГиБ'],
  ['TiB', 'ТиБ'], ['PiB', 'ПиБ'], ['EiB', 'ЭиБ'],
] as const
const rateUnits = [
  ['bit/s', 'бит/с'], ['kbit/s', 'кбит/с'], ['Mbit/s', 'Мбит/с'], ['Gbit/s', 'Гбит/с'],
] as const

type Language = 'en' | 'ru'
const locale = (language: Language) => language === 'ru' ? 'ru-RU' : 'en-US'
const unknown = (language: Language) => language === 'ru' ? 'Нет данных' : 'Unknown'
const unit = (labels: readonly [string, string], language: Language) => labels[language === 'ru' ? 1 : 0]

export function formatSize(value: string | null, language: Language): string {
  if (value === null || !/^\d+$/.test(value)) return unknown(language)
  const bytes = BigInt(value)
  const whole = new Intl.NumberFormat(locale(language))
  let scale = 1n
  let index = 0
  while (index < sizeUnits.length - 1 && bytes >= scale * 1024n) {
    scale *= 1024n
    index++
  }
  if (index === 0) return `${whole.format(bytes)}\u00a0${unit(sizeUnits[index], language)}`
  let rounded = (bytes * 100n + scale / 2n) / scale
  if (index < sizeUnits.length - 1 && rounded >= 102400n) {
    scale *= 1024n
    index++
    rounded = (bytes * 100n + scale / 2n) / scale
  }
  const remainder = rounded % 100n
  const decimal = whole.formatToParts(1.1).find((part) => part.type === 'decimal')?.value ?? '.'
  const fraction = remainder === 0n ? '' : decimal + remainder.toString().padStart(2, '0').replace(/0$/, '')
  return `${whole.format(rounded / 100n)}${fraction}\u00a0${unit(sizeUnits[index], language)}`
}

export function formatRate(value: number | null, language: Language): string {
  if (value === null || !Number.isFinite(value) || value < 0) return unknown(language)
  const decimal = new Intl.NumberFormat(locale(language), { maximumFractionDigits: 2 })
  let scaled = value
  let index = 0
  while (index < rateUnits.length - 1 && scaled >= 999.995) {
    scaled /= 1000
    index++
  }
  return `${decimal.format(scaled)}\u00a0${unit(rateUnits[index], language)}`
}
