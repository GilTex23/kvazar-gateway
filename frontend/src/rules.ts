import { isRecord, type Rule, type RuleFile, type RuleInput } from './contract'

export const kinds = ['domain', 'exact-domain', 'ip', 'cidr'] as const
export const decisions = ['DIRECT', 'PROXY', 'BLOCK', 'DEFAULT'] as const
export const ruleLimit = 128
export const emptyRule: RuleInput = { name: '', kind: 'domain', value: '', action: 'DIRECT', enabled: true }

export function parseRuleImport(text: string): RuleFile {
  if (new TextEncoder().encode(text).length > 65_536) throw new Error('BODY_TOO_LARGE')
  const file: unknown = JSON.parse(text)
  if (!isRecord(file) || Object.keys(file).length !== 2 || file.format_version !== 1 ||
    !Array.isArray(file.rules) || file.rules.length > ruleLimit || !file.rules.every(isRule)) throw new Error('INVALID_REQUEST')
  return { format_version: 1, rules: file.rules }
}
function isRule(value: unknown): value is RuleInput {
  return isRecord(value) && Object.keys(value).length === 5 && typeof value.name === 'string' &&
    value.name.trim().length > 0 && value.name.length <= 512 && typeof value.value === 'string' &&
    value.value.trim().length > 0 && value.value.length <= 512 && kinds.some((kind) => kind === value.kind) &&
    decisions.some((action) => action === value.action) && typeof value.enabled === 'boolean'
}
export function reorder(rules: Rule[], id: string, delta: -1 | 1) {
  const order = rules.map((rule) => rule.rule_id)
  const position = order.indexOf(id)
  const next = position + delta
  if (position === -1 || next < 0 || next >= order.length) return null
  order.splice(position, 1)
  order.splice(next, 0, id)
  return order
}
export const completeOrder = (rules: Rule[], order: string[]) => order.length === rules.length && new Set(order).size === order.length &&
  rules.every((rule) => order.includes(rule.rule_id))
