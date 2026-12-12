import { useEffect, useState, type FormEvent } from 'react'
import { collect, asError } from './api'
import { type Page, pathId, type Profile, type RoutingSummary, type Rule, type RuleChange, type RuleFile, type RuleInput } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { completeOrder, decisions, emptyRule, kinds, parseRuleImport, reorder, ruleLimit } from './rules'
import { Action, Badge, Card, ErrorNotice, Loading } from './ui'

type Tab = 'local' | 'source' | 'effective'
export function Routing() {
  const { t } = useLocale()
  const [tab, setTab] = useState<Tab>('local')
  return <div className="stack">
    <div className="tabs" aria-label={t('Routing views', 'Представления правил')}>
      {([['local', t('Local rules', 'Локальные правила')], ['source', t('Provider source', 'Правила провайдера')],
        ['effective', t('Effective', 'Действующие правила')]] as const).map(([id, title]) =>
        <button key={id} className="tab" aria-pressed={tab === id} onClick={() => setTab(id)}>{title}</button>)}
    </div>
    <div hidden={tab !== 'local'}><LocalRules/></div>
    {tab !== 'local' && <RoutingView tab={tab}/>}
  </div>
}

function LocalRules() {
  const { t } = useLocale()
  const label = useLabels()
  const { read, reason, ready } = useControl()
  const resource = useResource('local-rules', (read, signal) => collect<Rule>(read, '/routing/rules', signal))
  const [editor, setEditor] = useState<{ value: 'add' | 'import' | Rule; revision: string }>()
  const [draft, setDraft] = useState<{ change: RuleChange; revision: string }>()
  const [exportError, setExportError] = useState<ReturnType<typeof asError>>()
  const [applied, setApplied] = useState<RuleChange>()
  const validation = useCommand()
  const apply = useCommand()
  const items = resource.data?.items ?? []
  const revision = resource.data?.revision
  const busy = apply.busy || validation.busy || apply.uncertain || validation.uncertain
  const disabled = !ready || !resource.fresh ? label('STALE') : reason('routing.update') ? label(reason('routing.update') ?? 'UNAVAILABLE')
    : busy ? label(apply.uncertain || validation.uncertain ? 'OUTCOME_UNKNOWN' : 'PENDING') : undefined
  useEffect(() => {
    if (apply.operation?.state === 'SUCCEEDED' && applied) setDraft((current) => current?.change === applied ? undefined : current)
  }, [apply.operation, applied])
  const review = (change: RuleChange, reviewedRevision = revision) => {
    if (reviewedRevision) { setDraft({ change, revision: reviewedRevision }); setEditor(undefined) }
  }
  const edit = (value: 'add' | 'import' | Rule) => { if (revision) { setEditor({ value, revision }); setDraft(undefined) } }
  async function download() {
    setExportError(undefined)
    try { saveJson('kvazar-local-rules.json', parseRuleImport(JSON.stringify(await read<RuleFile>('/routing/export')))) }
    catch (error) { setExportError(asError(error)) }
  }
  const conflict = draft && revision !== draft.revision
  const usableDraft = draft && (draft.change.action === 'REORDER' ? completeOrder(items, draft.change.rule_ids) :
    draft.change.action === 'EDIT' || draft.change.action === 'REMOVE' ? items.some((rule) => 'rule_id' in draft.change && rule.rule_id === draft.change.rule_id) : true)
  return <div className="stack">
    {resource.loading && !resource.data && <Loading/>}
    {resource.error && <ErrorNotice error={resource.error.safe} retry={resource.retry}/>}
    {exportError && <ErrorNotice error={exportError.safe}/>}
    <div className="actions">
      <Action className="primary" reason={disabled || (items.length >= ruleLimit ? t('128-rule limit reached', 'Достигнут лимит в 128 правил') : undefined)}
        onClick={() => edit('add')}>{t('Add rule', 'Добавить правило')}</Action>
      <Action reason={disabled} onClick={() => edit('import')}>{t('Import', 'Импорт')}</Action>
      <Action reason={!ready ? label('STALE') : reason('routing.export') && label(reason('routing.export') ?? 'UNAVAILABLE')}
        onClick={() => void download()}>{t('Export', 'Экспорт')}</Action>
    </div>
    <p className="muted">{t('DEFAULT continues evaluation after the local rules. DIRECT here is a rule decision.', 'DEFAULT продолжает проверку после локальных правил. Здесь DIRECT относится к отдельному правилу.')}</p>
    <div className={editor || draft ? 'pair' : 'stack'}>
      <div className="stack-small">
        {resource.fresh && !items.length && <p className="notice">{t('No local rules', 'Локальных правил нет')}</p>}
        {items.map((rule, index) => <div key={rule.rule_id} className="list-row stack-small">
          <div className="row"><strong>{index + 1} · {rule.name}</strong><Badge>{label(rule.action)}</Badge></div>
          <div className="muted">{label(rule.kind)} · <code>{rule.value}</code> · {rule.enabled ? t('Enabled', 'Включено') : t('Disabled', 'Выключено')}</div>
          <div className="actions">
            <button disabled={!!disabled} onClick={() => edit(rule)}>{t('Edit', 'Изменить')}</button>
            <button disabled={!!disabled} onClick={() => review({ action: 'EDIT', rule_id: rule.rule_id, fields: { enabled: !rule.enabled } })}>{rule.enabled ? t('Disable', 'Выключить') : t('Enable', 'Включить')}</button>
            <button disabled={!!disabled} onClick={() => review({ action: 'REMOVE', rule_id: rule.rule_id })}>{t('Remove', 'Удалить')}</button>
            {([-1, 1] as const).map((delta) => <button key={delta} disabled={!!disabled || index + delta < 0 || index + delta >= items.length}
              onClick={() => { const order = reorder(items, rule.rule_id, delta); if (order) review({ action: 'REORDER', rule_ids: order }) }}>
              {delta < 0 ? t('Move up', 'Поднять') : t('Move down', 'Опустить')}</button>)}
          </div>
        </div>)}
      </div>
      <div className="stack">
        {editor?.value === 'import' && <ImportRules onReview={(change) => review(change, editor.revision)} onCancel={() => setEditor(undefined)}/>}
        {editor && editor.value !== 'import' && <RuleEditor key={editor.value === 'add' ? 'add' : editor.value.rule_id} initial={editor.value === 'add' ? emptyRule : editor.value}
          onCancel={() => setEditor(undefined)} onReview={(rule) => {
            const previous = editor.value
            if (previous === 'import') return
            review(previous === 'add' ? { action: 'ADD', rule } : { action: 'EDIT', rule_id: previous.rule_id, fields: rule }, editor.revision)
          }}/>}
        {draft && <Card title={t('Review draft change', 'Проверить черновик')}>
          <DraftSummary change={draft.change} rules={items}/>
          {conflict && <ErrorNotice error={{ code: 'REVISION_CONFLICT' }}/>}
          <div className="actions">
            {conflict && usableDraft && resource.fresh && revision && <button onClick={() => setDraft({ ...draft, revision })}>{t('Review against current revision', 'Проверить по текущей ревизии')}</button>}
            <Action reason={disabled ?? (reason('routing.validate') ? label(reason('routing.validate') ?? 'UNAVAILABLE') : undefined) ??
              (conflict || !usableDraft ? label('REVISION_CONFLICT') : undefined)} onClick={() => void validation.send({ method: 'POST', path: '/routing/validate', body: { expected_revision: draft.revision, change: draft.change } })}>{t('Validate', 'Проверить')}</Action>
            <Action className="primary" reason={disabled ?? (conflict || !usableDraft ? label('REVISION_CONFLICT') : undefined)} onClick={() => {
              setApplied(draft.change); void apply.send({ method: 'PATCH', path: '/routing/rules', body: { expected_revision: draft.revision, change: draft.change } })
            }}>{t('Apply change', 'Применить изменение')}</Action>
            <button onClick={() => setDraft(undefined)}>{t('Cancel draft', 'Отменить черновик')}</button>
          </div>
        </Card>}
      </div>
    </div>
    <CommandResult command={validation}/><CommandResult command={apply}/>
  </div>
}

function DraftSummary({ change, rules }: { change: RuleChange; rules: Rule[] }) {
  const { t } = useLocale()
  const label = useLabels()
  const rule = 'rule_id' in change ? rules.find((item) => item.rule_id === change.rule_id) : undefined
  const row = change.action === 'ADD' ? change.rule : change.action === 'EDIT' ? { ...rule, ...change.fields } : rule
  if (change.action === 'IMPORT_REPLACE') return <>
    <p>{t(`Replace all ${rules.length} existing local rules with ${change.rules.length} imported rules.`, `Заменить все локальные правила (${rules.length}) импортированными (${change.rules.length}).`)}</p>
    <ol className="steps">{change.rules.map((item, index) => <li key={index}>{item.name} · <code>{item.value}</code> · {label(item.action)} · {item.enabled ? t('Enabled', 'Включено') : t('Disabled', 'Выключено')}</li>)}</ol>
  </>
  if (change.action === 'REORDER') return <><p>{t('New local rule order', 'Новый порядок локальных правил')}</p><ol className="steps">
    {change.rule_ids.map((id) => <li key={id}>{rules.find((item) => item.rule_id === id)?.name ?? id}</li>)}</ol></>
  return <p>{change.action === 'REMOVE' ? t('Remove', 'Удалить') : change.action === 'ADD' ? t('Add', 'Добавить') : t('Edit', 'Изменить')}
    {row?.name && <> · <strong>{row.name}</strong> · <code>{row.value}</code> · {label(row.action ?? 'UNOBSERVED')} · {row.enabled ? t('Enabled', 'Включено') : t('Disabled', 'Выключено')}</>}</p>
}

function RuleEditor({ initial, onReview, onCancel }: { initial: RuleInput; onReview: (rule: RuleInput) => void; onCancel: () => void }) {
  const { t } = useLocale()
  const label = useLabels()
  const [rule, setRule] = useState<RuleInput>({ name: initial.name, kind: initial.kind, value: initial.value, action: initial.action, enabled: initial.enabled })
  const update = <K extends keyof RuleInput>(key: K, value: RuleInput[K]) => setRule((current) => ({ ...current, [key]: value }))
  return <Card title={initial.name ? t('Edit rule', 'Изменить правило') : t('Add rule', 'Добавить правило')}>
    <form className="stack" onSubmit={(event) => { event.preventDefault(); if (rule.name.trim() && rule.value.trim()) onReview(rule) }}>
      <label>{t('Name', 'Название')}<input value={rule.name} onChange={(event) => update('name', event.target.value)} required maxLength={512}/></label>
      <label>{t('Match type', 'Тип совпадения')}<select value={rule.kind} onChange={(event) => update('kind', kinds.find((kind) => kind === event.target.value) ?? 'domain')}>
        {kinds.map((kind) => <option key={kind} value={kind}>{label(kind)}</option>)}</select></label>
      <label>{t('Match value', 'Значение')}<input value={rule.value} onChange={(event) => update('value', event.target.value)} required maxLength={512}/></label>
      <label>{t('Decision', 'Действие')}<select value={rule.action} onChange={(event) => update('action', decisions.find((action) => action === event.target.value) ?? 'DIRECT')}>
        {decisions.map((action) => <option key={action} value={action}>{label(action)}</option>)}</select></label>
      <label className="check"><input type="checkbox" checked={rule.enabled} onChange={(event) => update('enabled', event.target.checked)}/>{t('Enabled', 'Включено')}</label>
      <div className="actions"><button className="primary">{t('Review rule', 'Проверить правило')}</button><button type="button" onClick={onCancel}>{t('Cancel', 'Отмена')}</button></div>
    </form>
  </Card>
}
function ImportRules({ onReview, onCancel }: { onReview: (change: RuleChange) => void; onCancel: () => void }) {
  const { t } = useLocale()
  const [error, setError] = useState<string>()
  const [pending, setPending] = useState(false)
  async function readImport(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const file = new FormData(event.currentTarget).get('file')
    if (!(file instanceof File) || !file.size) { setError('INVALID_REQUEST'); return }
    if (file.size > 65_536) { setError('BODY_TOO_LARGE'); return }
    setPending(true); setError(undefined)
    try { onReview({ action: 'IMPORT_REPLACE', ...parseRuleImport(await file.text()) }) }
    catch { setError('INVALID_REQUEST') }
    finally { setPending(false) }
  }
  return <Card title={t('Import local routing rules', 'Импорт локальных правил')}>
    <form className="stack" onSubmit={(event) => void readImport(event)}>
      <p>{t('Choose a version 1 local rules JSON export. Applying it replaces all local rules.', 'Выберите экспорт локальных правил JSON версии 1. Применение заменит все локальные правила.')}</p>
      <label>{t('Rules JSON', 'Правила JSON')}<input type="file" name="file" accept=".json,application/json" required/></label>
      {error && <ErrorNotice error={{ code: error }}/>}
      <div className="actions"><button disabled={pending}>{t('Review import', 'Проверить импорт')}</button><button type="button" onClick={onCancel}>{t('Cancel', 'Отмена')}</button></div>
    </form>
  </Card>
}

function RoutingView({ tab }: { tab: Exclude<Tab, 'local'> }) {
  const { t } = useLocale()
  const { status, ready } = useControl()
  const [profile, setProfile] = useState('')
  const profiles = useResource(tab === 'source' ? 'routing-profiles' : null, (read, signal) => collect<Profile>(read, '/profiles', signal))
  const path = tab === 'effective' ? '/routing/views/effective' : profile ? `/routing/views/source?profile_id=${pathId(profile)}` : null
  const active = status?.active_selection
  const key = tab === 'effective' && active?.state === 'AVAILABLE' ? `${path}#${active.value.generation_id}` : path
  const rows = useResource<Page<RoutingSummary>>(key, (read, signal) => path ? collect<RoutingSummary>(read, path, signal) : Promise.reject())
  const verified = tab === 'effective' && ready && active?.state === 'AVAILABLE' && rows.fresh &&
    rows.data != null && rows.data.revision === status?.revision && rows.data.items.length > 0 &&
    rows.data.items.every((item) => item.generation_id === active.value.generation_id)
  const items = (verified || (tab === 'source' && rows.fresh)) ? rows.data?.items : undefined
  return <div className="stack">
    {tab === 'source' && <label>{t('Provider profile', 'Профиль провайдера')}<select value={profile} onChange={(event) => setProfile(event.target.value)}>
      <option value="">{t('Select a profile', 'Выберите профиль')}</option>
      {profiles.data?.items.map((item) => <option value={item.profile_id} key={item.profile_id}>{item.name}</option>)}
    </select></label>}
    {profiles.error && <ErrorNotice error={profiles.error.safe} retry={profiles.retry}/>}
    {(rows.loading || profiles.loading) && <Loading/>}
    {rows.error && <ErrorNotice error={rows.error.safe} retry={rows.retry}/>}
    {tab === 'effective' && (verified && active?.state === 'AVAILABLE' ? <p>{t('Verified generation', 'Подтверждённое поколение')} <code>{active.value.generation_id}</code></p>
      : <div className="notice warn">{t('No verified effective routing snapshot', 'Снимок действующих правил не подтверждён')}
        {rows.fresh && active?.state === 'AVAILABLE' && <div><button onClick={rows.retry}>{t('Reload rules', 'Обновить правила')}</button></div>}
      </div>)}
    {items?.length === 0 && <p className="notice">{t('No rules reported', 'Правила не получены')}</p>}
    {items?.map((item) => <RoutingRow key={item.order} item={item}/>)}
  </div>
}

function RoutingRow({ item }: { item: RoutingSummary }) {
  const { t } = useLocale()
  const label = useLabels()
  const names = { domain: t('Domains', 'Домены'), ip: t('IP addresses', 'IP-адреса'),
    port: t('Ports', 'Порты'), protocol: t('Protocols', 'Протоколы'), network: t('Transport', 'Транспорт') }
  const origin = item.origin === 'DEFAULT' ? t('Profile fallback', 'Маршрут по умолчанию') : label(item.origin)
  const opaque = Boolean(item.reason_code) || (!item.conditions?.length && !item.match)
  return <div className="list-row row">
    <div><strong>{item.order} · {origin}</strong>
      {item.conditions?.map((condition) => <div key={condition.kind}>
        {names[condition.kind]} · <code>{condition.values.join(', ')}</code>
        {condition.remaining > 0 && ` … +${condition.remaining}`}
      </div>)}
      {!item.conditions?.length && item.match && <div>{label(item.match.kind)} · <code>{item.match.value}</code></div>}
      {opaque && <div>{t('Some conditions could not be described.', 'Часть условий не удалось описать.')}</div>}
    </div>
    <Badge>{item.target === 'BALANCER' ? t('VPN balancer', 'Балансировщик VPN') : label(item.target)}</Badge>
  </div>
}
function saveJson(filename: string, value: RuleFile) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + '\n'], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url; link.download = filename; link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1_000)
}
