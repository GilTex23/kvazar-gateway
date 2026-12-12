import { useState, type ReactNode } from 'react'
import { Link, useLocation } from 'react-router-dom'
import { collect } from './api'
import { isId, isRecord, pathId, sourceOf, type Connection as ConnectionValue, type Pool, type PoolMember, type Profile, type Selection, type Server, type Subscription } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { HostFacts, Protection, RuntimeActions, SelectionName } from './overview'
import { Action, Badge, Card, ErrorNotice, Evidence, Fact, Loading } from './ui'

const modes = ['PROVIDER_PROFILE', 'MANUAL', 'GATEWAY_AUTO', 'DISABLED'] as const
type Draft = { mode: Selection['mode']; subscription: string; profile: string; endpoint: string; pool: Pool; revision: string }
function fromSelection(selection: Selection, revision: string): Draft {
  const source = sourceOf(selection)
  return { mode: selection.mode, subscription: source?.subscription_id ?? '', profile: source?.profile_id ?? '',
    endpoint: selection.mode === 'MANUAL' ? selection.endpoint_id : '',
    pool: selection.mode === 'GATEWAY_AUTO' ? selection.pool ?? { kind: 'ALL' } : { kind: 'ALL' }, revision }
}
function selectedValue(draft: Draft): Selection {
  const source = { subscription_id: draft.subscription, profile_id: draft.profile }
  switch (draft.mode) {
    case 'DISABLED': return { mode: draft.mode }
    case 'PROVIDER_PROFILE': return { mode: draft.mode, ...source }
    case 'MANUAL': return { mode: draft.mode, ...source, endpoint_id: draft.endpoint }
    case 'GATEWAY_AUTO': return { mode: draft.mode, sources: [source], pool: draft.pool, strategy: 'leastPing', fallback: { kind: 'BLOCK' } }
  }
}

function comparableSelection(selection: Selection): string {
  const normal = selectedValue(fromSelection(selection, ''))
  if (normal.mode === 'GATEWAY_AUTO' && normal.pool.kind !== 'ALL') {
    normal.pool = { ...normal.pool, endpoint_ids: [...normal.pool.endpoint_ids].sort() }
  }
  return JSON.stringify(normal)
}

export function Connection() {
  const { t } = useLocale()
  const { status } = useControl()
  const label = useLabels()
  const location = useLocation()
  const resource = useResource('connection', async (read, signal) => {
    const [current, subscriptions, profiles, servers] = await Promise.all([
      read<ConnectionValue>('/connection', signal), collect<Subscription>(read, '/subscriptions', signal),
      collect<Profile>(read, '/profiles', signal), collect<Server>(read, '/servers', signal),
    ])
    return { current, subscriptions: subscriptions.items, profiles: profiles.items, servers: servers.items,
      coherent: [subscriptions, profiles, servers].every((page) => page.revision === current.revision) }
  })
  return <div className="stack">
    {resource.loading && !resource.data && <Loading/>}
    {resource.error && <ErrorNotice error={resource.error.safe} retry={resource.retry}/>}
    {resource.data && !resource.data.coherent && <ErrorNotice error={{ code: 'REVISION_CONFLICT' }} retry={resource.retry}/>}
    <div className="pair">
      {resource.data && <ConnectionEditor key={location.key} {...resource.data} fresh={resource.fresh && resource.data.coherent} seed={location.state}/>}
      {status && <Card title={t('Runtime operation', 'Управление прокси')}>
        <HostFacts status={status}/>
        <dl className="stack"><Fact label={t('Runtime', 'Прокси')}><Evidence observation={status.runtime}>{label}</Evidence></Fact>
          <Fact label={t('Protection', 'Защита')}><Protection observation={status.protection}/></Fact></dl>
        <RuntimeActions/>
      </Card>}
    </div>
    {resource.data?.current.selection.mode === 'GATEWAY_AUTO' && <ActivePool servers={resource.data.servers}/>}
  </div>
}

function ConnectionEditor({ current, subscriptions, profiles, servers, fresh, seed }: {
  current: ConnectionValue; subscriptions: Subscription[]; profiles: Profile[]; servers: Server[]; fresh: boolean; seed: unknown
}) {
  const { t } = useLocale()
  const label = useLabels()
  const { ready, stopped, reason } = useControl()
  const [draftState, setDraft] = useState<Draft | null>(() => {
    if (!isRecord(seed) || !isId(seed.subscription_id) || !isId(seed.profile_id)) return null
    return { mode: isId(seed.endpoint_id) ? 'MANUAL' : 'PROVIDER_PROFILE', subscription: seed.subscription_id,
      profile: seed.profile_id, endpoint: isId(seed.endpoint_id) ? seed.endpoint_id : '', pool: { kind: 'ALL' }, revision: current.revision }
  })
  const draft = draftState ?? fromSelection(current.selection, current.revision)
  const [review, setReview] = useState(false)
  const validation = useCommand()
  const save = useCommand()
  const feed = subscriptions.find((item) => item.subscription_id === draft.subscription)
  const availableProfiles = profiles.filter((item) => item.subscription_id === draft.subscription)
  const profile = availableProfiles.find((item) => item.profile_id === draft.profile)
  const endpoints = servers.filter((item) => item.profile_ids.includes(draft.profile) && item.subscription_id === draft.subscription)
  const server = endpoints.find((item) => item.endpoint_id === draft.endpoint)
  const valid = draft.mode === 'DISABLED' || (feed?.eligible && profile?.eligible &&
    (draft.mode !== 'MANUAL' || (server?.present && server.enabled && profile.endpoint_ids.includes(server.endpoint_id))) &&
    (draft.mode !== 'GATEWAY_AUTO' || draft.pool.kind === 'ALL' || draft.pool.endpoint_ids.every((id) => endpoints.some((entry) => entry.endpoint_id === id))))
  const busy = save.busy || validation.busy || save.uncertain || validation.uncertain
  const conflict = draft.revision !== current.revision
  const selection = selectedValue(draft)
  const alreadySaved = comparableSelection(selection) === comparableSelection(current.selection)
  const draftReason = !fresh || !ready ? label('STALE') : busy ? label(save.uncertain || validation.uncertain ? 'OUTCOME_UNKNOWN' : 'PENDING')
    : conflict ? label('REVISION_CONFLICT') : !valid ? t('Choose an eligible source and profile or endpoint', 'Выберите допущенный источник и профиль или сервер') : undefined
  const saveReason = draftReason || reason('connection.set') || (!stopped ? 'RUNTIME_NOT_STOPPED' : alreadySaved ? t('Already saved', 'Уже сохранено') : undefined)
  const send = async (check: boolean) => {
    const command = check ? validation : save
    const accepted = await command.send({ path: check ? '/connection/validate' : '/connection', method: check ? 'POST' : 'PUT',
      body: { expected_revision: draft.revision, selection } })
    if (accepted && !check) setReview(false)
  }
  const update = (patch: Partial<Draft>) => { setReview(false); setDraft({ ...draft, ...patch }) }
  return <Card title={t('Selected connection', 'Выбранное подключение')}>
    <div className="notice"><SelectionName selection={current.selection} subscriptions={subscriptions} profiles={profiles}/></div>
    <div className="tabs" aria-label={t('Selection modes', 'Режимы выбора')}>
      {modes.map((mode) => <button key={mode} className="tab" aria-pressed={draft.mode === mode} onClick={() => update({ mode })}>{label(mode)}</button>)}
    </div>
    {draft.mode !== 'DISABLED' && <>
      <label>{t('Subscription', 'Подписка')}<select value={draft.subscription} onChange={(event) => update({ subscription: event.target.value, profile: '', endpoint: '', pool: { kind: 'ALL' } })}>
        <option value="">{t('Select a subscription', 'Выберите подписку')}</option>
        {draft.subscription && !feed && <option value={draft.subscription} disabled>{t('Previously selected source unavailable', 'Выбранный ранее источник недоступен')}</option>}
        {subscriptions.map((item) => <option value={item.subscription_id} key={item.subscription_id} disabled={!item.eligible}>{item.name} · {label(item.state)}</option>)}
      </select></label>
      <label>{t('Profile', 'Профиль')}<select value={draft.profile} onChange={(event) => update({ profile: event.target.value, endpoint: '', pool: { kind: 'ALL' } })}>
        <option value="">{t('Select a profile', 'Выберите профиль')}</option>
        {draft.profile && !profile && <option value={draft.profile} disabled>{t('Previously selected profile unavailable', 'Ранее выбранный профиль недоступен')}</option>}
        {availableProfiles.map((item) => <option value={item.profile_id} key={item.profile_id} disabled={!item.eligible}>{item.name}</option>)}
      </select></label>
    </>}
    {draft.mode === 'PROVIDER_PROFILE' && <p className="muted">{t('The provider profile defines upstream routing and balancing.', 'Маршрутизация и балансировка определяются профилем провайдера.')}</p>}
    {draft.mode === 'MANUAL' && <label>{t('Endpoint', 'Сервер')}<select value={draft.endpoint} onChange={(event) => update({ endpoint: event.target.value })}>
      <option value="">{t('Select an endpoint', 'Выберите сервер')}</option>
      {draft.endpoint && !server && <option value={draft.endpoint} disabled>{t('Previously selected endpoint unavailable', 'Ранее выбранный сервер недоступен')}</option>}
      {endpoints.map((item) => <option key={item.endpoint_id} value={item.endpoint_id} disabled={!item.present || !item.enabled}>{item.name}</option>)}
    </select></label>}
    {draft.mode === 'GATEWAY_AUTO' && <AutoDraft pool={draft.pool} endpoints={endpoints} onChange={(pool) => update({ pool })}/>}
    {draft.mode === 'DISABLED' && <p>{t('VPN selection is disabled. Applicable routing policy continues to govern traffic.', 'Выбор VPN отключён. К трафику по-прежнему применяются действующие правила маршрутизации.')}</p>}
    <Link to={`/catalog${draft.subscription ? `?subscription_id=${pathId(draft.subscription)}` : ''}`}>{t('Browse egress sources', 'Открыть источники подключения')}</Link>
    {conflict && !alreadySaved && <ErrorNotice error={{ code: 'REVISION_CONFLICT' }}/>}
    {alreadySaved && save.operation?.state === 'SUCCEEDED' && <p className="notice good">{t('Connection saved. Start is a separate action.', 'Подключение сохранено. Запуск выполняется отдельно.')}</p>}
    {!review && <div className="actions">
      {conflict && fresh && <button onClick={() => update({ revision: current.revision })}>{t('Review against current revision', 'Проверить по текущей ревизии')}</button>}
      {draftState && <button onClick={() => { setReview(false); setDraft(null) }}>{t('Reset draft', 'Сбросить черновик')}</button>}
      <Action reason={draftReason ?? (reason('connection.validate') ? label(reason('connection.validate') ?? 'UNAVAILABLE') : undefined)} onClick={() => void send(true)}>{t('Validate', 'Проверить')}</Action>
      <Action className="primary" reason={saveReason && label(saveReason)} onClick={() => setReview(true)}>{t('Review selection', 'Проверить выбор')}</Action>
    </div>}
    {review && <div className="notice stack-small"><strong>{t('Save while the proxy is stopped', 'Сохранить при остановленном прокси')}</strong>
      <SelectionName selection={selection} subscriptions={subscriptions} profiles={profiles}/>
      {selection.mode === 'GATEWAY_AUTO' && <p>{label(selection.pool.kind)}{selection.pool.kind !== 'ALL' && ` · ${selection.pool.endpoint_ids.length}`} · leastPing · BLOCK</p>}
      <div className="actions"><button onClick={() => setReview(false)}>{t('Cancel review', 'Отменить проверку')}</button>
        <Action className="primary" reason={saveReason && label(saveReason)} onClick={() => void send(false)}>{t('Save selection', 'Сохранить выбор')}</Action></div>
    </div>}
    <CommandResult command={validation}/><CommandResult command={save}/>
  </Card>
}

function AutoDraft({ pool, endpoints, onChange }: { pool: Pool; endpoints: Server[]; onChange: (pool: Pool) => void }) {
  const { t } = useLocale()
  const label = useLabels()
  const { reason } = useControl()
  const ids = pool.kind === 'ALL' ? [] : pool.endpoint_ids
  const unavailable = label(reason('connection.auto.advanced') ?? 'VERIFICATION_REQUIRED')
  return <>
    <label>{t('Pool', 'Пул')}<select value={pool.kind} onChange={(event) => {
      const kind = event.target.value
      onChange(kind === 'WHITELIST' || kind === 'BLACKLIST' ? { kind, endpoint_ids: ids } : { kind: 'ALL' })
    }}>
      {(['ALL', 'WHITELIST', 'BLACKLIST'] as const).map((kind) => <option key={kind} value={kind}>{label(kind)}</option>)}
    </select></label>
    {pool.kind !== 'ALL' && <fieldset className="stack-small"><legend>{t('Pool endpoints', 'Серверы пула')}</legend>
      {endpoints.map((item) => <label key={item.endpoint_id} className="check"><input type="checkbox" checked={ids.includes(item.endpoint_id)}
        disabled={(!item.present || !item.enabled || !item.auto_eligible) && !ids.includes(item.endpoint_id)}
        onChange={(event) => onChange({ kind: pool.kind, endpoint_ids: event.target.checked ? [...ids, item.endpoint_id] : ids.filter((id) => id !== item.endpoint_id) })}/>{item.name}</label>)}
    </fieldset>}
    <dl className="grid"><Fact label={t('Strategy / fallback', 'Стратегия / резервное действие')}>leastPing · BLOCK</Fact>
      <Fact label={t('Other strategies, probes, sources and fallback', 'Другие стратегии, проверки, источники и резервные действия')}>{unavailable}</Fact></dl>
  </>
}

function ActivePool({ servers }: { servers: Server[] }) {
  const { t } = useLocale()
  const label = useLabels()
  const pool = useResource('connection-pool', (read, signal) => collect<PoolMember>(read, '/connection/pool', signal))
  let contents: ReactNode = pool.loading ? <Loading/> : t('No pool members reported', 'Участники пула не получены')
  if (pool.data?.items.length) contents = pool.data.items.map((item) => <div key={item.endpoint_id} className="list-row stack-small">
    <div className="row"><strong>{servers.find((entry) => entry.endpoint_id === item.endpoint_id)?.name ?? item.endpoint_id}</strong>
      <Badge tone={item.eligible ? 'good' : ''}>{item.selected ? t('Selected for pool', 'Выбран для пула') : t('Outside pool', 'Вне пула')} · {item.eligible ? t('Eligible', 'Допущен') : t('Ineligible', 'Нет допуска')}</Badge></div>
    <dl className="grid"><Fact label={t('Reachability', 'Доступность')}><Evidence observation={item.reachability}>{label}</Evidence></Fact>
      <Fact label={t('Latency', 'Задержка')}><Evidence observation={item.latency_ms}>{(value) => `${value} ${t('ms', 'мс')}`}</Evidence></Fact></dl>
  </div>)
  return <Card title={t('Committed Gateway Auto pool', 'Сохранённый пул автовыбора')}>
    {pool.error ? <ErrorNotice error={pool.error.safe} retry={pool.retry}/> : contents}
  </Card>
}
