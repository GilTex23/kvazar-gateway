import { useState, type FormEvent } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { collect } from './api'
import { pathId, sourceOf, type ProbeMethod, type Profile, type Selection, type Server, type Subscription } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Badge, Card, Dialog, ErrorNotice, Fact, Loading, When } from './ui'

const probeLimit = 8
const probeMethods: Record<ProbeMethod, string> = {
  ICMP: 'ICMP', TCP: 'TCP', HTTPS_HEAD: 'HTTPS HEAD', HTTPS_GET: 'HTTPS GET',
}
const countryFlag = /[\u{1F1E6}-\u{1F1FF}]{2}/gu
const countryText = (name: string) => name.replace(countryFlag, '').trim()
function country(code: string | null | undefined, language: string) {
  if (!code || !/^[A-Z]{2}$/.test(code) || ['EU', 'UN', 'ZZ', 'QO'].includes(code)) return null
  const name = new Intl.DisplayNames(language, { type: 'region', fallback: 'none' }).of(code)
  return name ? { name, flag: String.fromCodePoint(...[...code].map((letter) => letter.charCodeAt(0) + 127397)) } : null
}

export function Catalog() {
  const { t, number, language } = useLocale()
  const label = useLabels()
  const { ready, reason, status } = useControl()
  const [query, setQuery] = useSearchParams()
  const source = query.get('subscription_id') ?? ''
  const [profile, setProfile] = useState('')
  const [tab, setTab] = useState<'profiles' | 'servers'>('profiles')
  const [sort, setSort] = useState('name')
  const [search, setSearch] = useState('')
  const [method, setMethod] = useState<ProbeMethod>('TCP')
  const [selected, setSelected] = useState<string[]>([])
  const [confirm, setConfirm] = useState<{ selection: Selection; revision: string }>()
  const [editor, setEditor] = useState<{ server: Server; revision: string }>()
  const command = useCommand()
  const filters = source ? `?subscription_id=${pathId(source)}` : ''
  const subscriptions = useResource('catalog-subscriptions', (read, signal) => collect<Subscription>(read, '/subscriptions', signal))
  const profiles = useResource(`/profiles${filters}`, (read, signal) => collect<Profile>(read, `/profiles${filters}`, signal))
  const profileFilter = profiles.data?.items.some((item) => item.profile_id === profile) ? profile : ''
  const serversPath = `/servers${profileFilter ? `?profile_id=${pathId(profileFilter)}` : filters}`
  const servers = useResource(tab === 'servers' ? serversPath : null, (read, signal) => collect<Server>(read, serversPath, signal))
  const feed = (id: string | null) => subscriptions.data?.items.find((item) => item.subscription_id === id)
  const blocked = command.uncertain || command.busy ? label(command.uncertain ? 'OUTCOME_UNKNOWN' : 'PENDING') : undefined
  const actionReason = (capability: string, fresh: boolean) => !ready || !fresh ? label('STALE')
    : reason(capability) ? label(reason(capability) ?? 'UNAVAILABLE') : blocked
  const disabled = actionReason('servers.update', servers.fresh)
  const probeReason = actionReason('servers.probe', servers.fresh)
  const chosen = status?.selection
  const matches = (name: string) => countryText(name).toLocaleLowerCase(language).includes(search.trim().toLocaleLowerCase(language))
  const probeEligible = (item: Server) => item.present && item.enabled && item.reason_code !== 'AMBIGUOUS' &&
    !!item.subscription_id && !!feed(item.subscription_id)?.eligible
  const rows = [...servers.data?.items ?? []].filter((item) => matches(item.name)).sort((first, second) => {
    const latency = (item: Server) => item.latest_probe?.latency_ms ?? Number.POSITIVE_INFINITY
    return (sort === 'latency' ? latency(first) - latency(second) : 0) ||
      countryText(first.name).localeCompare(countryText(second.name), language)
  })
  const batch = selected.filter((id) => servers.data?.items.some((item) =>
    item.endpoint_id === id && item.subscription_id === source && probeEligible(item)))

  function apply(selection: Selection, revision: string, confirmAutoExit = false) {
    if (chosen?.mode === 'GATEWAY_AUTO' && !confirmAutoExit) {
      setConfirm({ selection, revision })
      return
    }
    void command.send({ path: '/connection/switch', method: 'POST',
      body: { expected_revision: revision, selection, ...(confirmAutoExit ? { confirm_auto_exit: true } : {}) } })
    setConfirm(undefined)
  }
  function probe(subscription: string, endpoints: string[]) {
    if (probeReason || !servers.data) return
    void command.send({ path: '/servers/probes', method: 'POST',
      body: { expected_revision: servers.data.revision, subscription_id: subscription, endpoint_ids: endpoints, method } })
  }
  return <div className="stack">
    <div className="tabs" aria-label={t('Catalog views', 'Представления каталога')}>
      <button className="tab" aria-pressed={tab === 'profiles'} onClick={() => setTab('profiles')}>{t('Profiles', 'Профили')}</button>
      <button className="tab" aria-pressed={tab === 'servers'} onClick={() => setTab('servers')}>{t('Servers', 'Серверы')}</button>
    </div>
    <div className="catalog-filters"><label>{t('Subscription', 'Подписка')}<select value={source} onChange={(event) => {
      setProfile(''); setSelected([]); setQuery(event.target.value ? { subscription_id: event.target.value } : {}, { replace: true })
    }}>
      <option value="">{t('All subscriptions', 'Все подписки')}</option>
      {source && !feed(source) && <option value={source}>{t('Selected source', 'Выбранный источник')}</option>}
      {subscriptions.data?.items.map((item) => <option value={item.subscription_id} key={item.subscription_id}>{item.name}</option>)}
    </select></label>
      {tab === 'servers' && <label>{t('Profile', 'Профиль')}<select value={profileFilter} onChange={(event) => { setProfile(event.target.value); setSelected([]) }}>
        <option value="">{t('All profiles', 'Все профили')}</option>
        {profiles.data?.items.map((item) => <option value={item.profile_id} key={item.profile_id}>{item.name}</option>)}
      </select></label>}
      <label>{t('Search by name', 'Поиск по названию')}<input type="search" value={search} onChange={(event) => setSearch(event.target.value)}/></label>
      {tab === 'servers' && <label>{t('Sort by', 'Сортировка')}<select value={sort} onChange={(event) => setSort(event.target.value)}>
        <option value="name">{t('Name', 'Название')}</option><option value="latency">{t('Latency', 'Задержка')}</option>
      </select></label>}
    </div>
    {tab === 'servers' && <div className="row catalog-toolbar">
      <label>{t('Test method', 'Метод проверки')}<select value={method} onChange={(event) => setMethod(event.target.value as ProbeMethod)}>
        {Object.entries(probeMethods).map(([key, title]) => <option value={key} key={key}>{title}</option>)}
      </select></label>
      {source && <div className="stack-small"><button type="button" disabled={!!probeReason || !batch.length} onClick={() => probe(source, batch)}>
        {t('Test selected', 'Проверить выбранные')} ({number(batch.length)} / {probeLimit})</button>
        {batch.length === probeLimit && <small className="muted">{t('Batch limit reached', 'Достигнут предел проверки')}</small>}</div>}
    </div>}
    {confirm && <Dialog title={t('Leave Gateway Auto?', 'Выйти из автовыбора шлюза?')} onCancel={() => setConfirm(undefined)}>
      <p>{t('This switches the connection to your selected profile or server.', 'Подключение переключится на выбранный профиль или сервер.')}</p>
      <button className="primary" disabled={!!blocked || !ready} onClick={() => apply(confirm.selection, confirm.revision, true)}>
        {t('Apply selection', 'Применить выбор')}</button>
    </Dialog>}
    {[subscriptions, profiles, servers].map((resource, index) => resource.error && <ErrorNotice key={index} error={resource.error.safe} retry={resource.retry}/>)}
    {(profiles.loading || servers.loading || subscriptions.loading) && <Loading/>}
    <CommandResult command={command}/>
    {editor && tab === 'servers' && <ServerEditor key={editor.server.endpoint_id} server={editor.server} reason={disabled ||
      (editor.revision !== servers.data?.revision ? label('REVISION_CONFLICT') : undefined)} onCancel={() => { command.discard(); setEditor(undefined) }}
      onSave={async (fields) => {
        if (disabled || editor.revision !== servers.data?.revision) return
        const accepted = await command.send({ path: `/servers/${pathId(editor.server.endpoint_id)}`, method: 'PATCH', body: { expected_revision: editor.revision, ...fields } })
        if (accepted) setEditor(undefined)
      }}/>}
    {tab === 'profiles' && profiles.fresh && !profiles.data?.items.some((item) => matches(item.name)) && <EmptyCatalog/>}
    {tab === 'servers' && servers.fresh && !rows.length && <EmptyCatalog/>}
    {tab === 'profiles' && profiles.data?.items.filter((item) => matches(item.name)).map((item) => {
      const eligible = item.eligible && !!feed(item.subscription_id)?.eligible
      const current = chosen && sourceOf(chosen).profile_id === item.profile_id
      return <Card key={item.profile_id} title={item.name} className="catalog-profile">
        <dl className="grid"><Fact label={t('Subscription', 'Подписка')}>{feed(item.subscription_id)?.name ?? <code>{item.subscription_id}</code>}</Fact>
          <Fact label={t('Transports', 'Транспорты')}>{item.transports.join(', ') || label('UNOBSERVED')}</Fact></dl>
        <div className="actions"><Badge tone={eligible ? 'good' : 'warn'}>{current ? label(chosen.mode)
          : eligible ? t('Eligible', 'Допущен') : label(item.reason_code ?? 'ENTITLEMENT_UNAVAILABLE')}</Badge>
          <Action reason={actionReason('connection.switch', profiles.fresh) || (!eligible ? label('ENTITLEMENT_UNAVAILABLE') : undefined)}
            onClick={() => { if (profiles.data) apply({ mode: 'PROVIDER_PROFILE', subscription_id: item.subscription_id, profile_id: item.profile_id }, profiles.data.revision) }}>
            {t('Apply profile', 'Применить профиль')}</Action>
          <Link className="button" to="/connection" state={eligible ? { subscription_id: item.subscription_id, profile_id: item.profile_id } : undefined}>
            {eligible ? t('Use in connection', 'Выбрать для подключения') : t('Choose a replacement', 'Выбрать замену')}</Link>
          <button onClick={() => { setProfile(item.profile_id); setTab('servers') }}>{t('View servers', 'Открыть серверы')}</button></div>
      </Card>
    })}
    {tab === 'servers' && !!rows.length && <div className="catalog-server-list">{rows.map((item) => {
      const candidates = profiles.data?.items.filter((profile) => profile.eligible && profile.subscription_id === item.subscription_id && item.profile_ids.includes(profile.profile_id)) ?? []
      const useProfile = candidates.length === 1 ? candidates[0] : candidates.find((candidate) => candidate.profile_id === profileFilter)
      const eligible = probeEligible(item)
      const selection = chosen?.mode === 'MANUAL' && chosen.endpoint_id === item.endpoint_id
      const active = status?.active_selection.value?.selection
      const isActive = active?.mode === 'MANUAL' && active.endpoint_id === item.endpoint_id
      const region = country(item.country_code, language)
      const displayName = countryText(item.name) || t('Server', 'Сервер')
      const latest = item.latest_probe
      const picked = batch.includes(item.endpoint_id)
      const applyServer = (target: Profile) => {
        if (servers.data) apply({ mode: 'MANUAL', subscription_id: target.subscription_id,
          profile_id: target.profile_id, endpoint_id: item.endpoint_id }, servers.data.revision)
      }
      const switchReason = actionReason('connection.switch', servers.fresh) ||
        (!eligible ? label('ENTITLEMENT_UNAVAILABLE') : undefined)
      const state = isActive ? t('Active', 'Активен') : selection ? t('Selected', 'Выбран')
        : !item.present ? t('Removed', 'Удалён') : item.enabled ? t('Available', 'Доступен') : t('Disabled', 'Выключен')
      return <article className="catalog-server" key={item.endpoint_id} aria-label={displayName}>
        <div className="catalog-server-row">
          <div className="catalog-server-name">
            {source && <input type="checkbox" checked={picked} disabled={!eligible || (!picked && batch.length === probeLimit)}
              aria-label={t(`Include ${displayName} in test batch`, `Добавить ${displayName} в проверку`)}
              onChange={() => setSelected((before) => picked ? before.filter((id) => id !== item.endpoint_id) : [...before, item.endpoint_id])}/>}
            {region && <span className="catalog-flag" role="img" aria-label={region.name}>{region.flag}</span>}
            <strong>{displayName}</strong>
          </div>
          <span className="catalog-transport muted">{item.transport ?? label('UNOBSERVED')}</span>
          <div className="catalog-latency">
            {latest ? <><strong>{latest.latency_ms !== null ? `${number(latest.latency_ms)} ${t('ms', 'мс')}`
              : latest.status === 'TIMEOUT' ? t('Timed out', 'Тайм-аут') : t('Unavailable', 'Недоступно')}</strong>
              <small>{probeMethods[latest.method]}</small></> : <span className="muted">{t('Untested', 'Без проверки')}</span>}
          </div>
          <div className="catalog-state"><Badge tone={isActive ? 'good' : item.enabled && item.present ? '' : 'warn'}>{state}</Badge></div>
          <div className="catalog-row-actions">
            <button type="button" disabled={!eligible || !!probeReason}
              onClick={() => { if (item.subscription_id) probe(item.subscription_id, [item.endpoint_id]) }}>{t('Test', 'Проверить')}</button>
            <button type="button" disabled={!!switchReason || !useProfile}
              onClick={() => { if (useProfile) applyServer(useProfile) }}>{t('Select', 'Выбрать')}</button>
          </div>
        </div>
        <details className="disclosure catalog-server-details"><summary>{t('Details', 'Подробности')}</summary>
          <dl className="grid">
            <Fact label={t('Subscription', 'Подписка')}>{feed(item.subscription_id)?.name ?? label('UNOBSERVED')}</Fact>
            <Fact label={t('Category / labels', 'Категория / метки')}>{[item.category, ...item.labels].filter(Boolean).join(' · ') || '—'}</Fact>
            <Fact label={t('Auto eligibility', 'Допуск к автовыбору')}>{item.auto_eligible ? t('Enabled', 'Включён') : t('Disabled', 'Выключен')}</Fact>
            {latest && <Fact label={t('Last test', 'Последняя проверка')}><When value={latest.observed_at}/>
              {latest.reason_code && <small>{label(latest.reason_code)}</small>}</Fact>}
          </dl>
          {item.reason_code === 'AMBIGUOUS' && <p className="notice warn">{t('Confirm the endpoint replacement on the host.', 'Подтвердите замену сервера на хосте.')}</p>}
          {eligible && !useProfile && candidates.length > 1 && <div className="actions">
            {candidates.map((candidate) => <Action key={candidate.profile_id} reason={switchReason} onClick={() => applyServer(candidate)}>
              {t(`Select in ${candidate.name}`, `Выбрать в ${candidate.name}`)}</Action>)}
          </div>}
          <Action reason={disabled} onClick={() => { if (servers.data) setEditor({ server: item, revision: servers.data.revision }) }}>{t('Edit server', 'Изменить сервер')}</Action>
        </details>
      </article>
    })}</div>}
  </div>
}
function EmptyCatalog() {
  const { t } = useLocale()
  return <div className="notice row"><span>{t('The catalog is empty for this filter.', 'По этому фильтру записей нет.')}</span>
    <Link to="/subscriptions">{t('Open subscriptions', 'Открыть подписки')}</Link></div>
}

type ServerPatch = Partial<Pick<Server, 'name' | 'labels' | 'category' | 'enabled' | 'auto_eligible'>>
function ServerEditor({ server, reason, onSave, onCancel }: { server: Server; reason?: string; onSave: (fields: ServerPatch) => Promise<void>; onCancel: () => void }) {
  const { t } = useLocale()
  const [invalid, setInvalid] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (reason) return
    const data = new FormData(event.currentTarget)
    const name = String(data.get('name') ?? '').trim()
    const category = String(data.get('category') ?? '').trim() || null
    const labels = String(data.get('labels') ?? '').split(',').map((item) => item.trim()).filter(Boolean)
    const enabled = data.has('enabled')
    const auto_eligible = data.has('auto_eligible')
    if (!name || labels.length > 16 || labels.some((label) => label.length > 64)) { setInvalid(true); return }
    const fields: ServerPatch = {}
    if (name !== server.name) fields.name = name
    if (category !== server.category) fields.category = category
    if (JSON.stringify(labels) !== JSON.stringify(server.labels)) fields.labels = labels
    if (enabled !== server.enabled) fields.enabled = enabled
    if (auto_eligible !== server.auto_eligible) fields.auto_eligible = auto_eligible
    setInvalid(false)
    if (Object.keys(fields).length) await onSave(fields)
    else onCancel()
  }
  return <Card title={t('Edit local server metadata', 'Изменить локальные данные сервера')}>
    <form className="stack" onSubmit={(event) => void submit(event)}>
      <label>{t('Name', 'Название')}<input name="name" defaultValue={server.name} maxLength={128} required/></label>
      <label>{t('Category', 'Категория')}<input name="category" defaultValue={server.category ?? ''} maxLength={128}/></label>
      <label>{t('Labels (comma-separated)', 'Метки (через запятую)')}<input name="labels" defaultValue={server.labels.join(', ')} maxLength={1056}/></label>
      <label className="check"><input type="checkbox" name="enabled" defaultChecked={server.enabled}/>{t('Enabled', 'Включён')}</label>
      <label className="check"><input type="checkbox" name="auto_eligible" defaultChecked={server.auto_eligible}/>{t('Eligible for Auto', 'Допущен к автовыбору')}</label>
      {invalid && <ErrorNotice error={{ code: 'INVALID_REQUEST' }}/>}
      {reason && <p className="muted">{reason}</p>}
      <div className="actions"><button className="primary" disabled={!!reason}>{t('Save server', 'Сохранить сервер')}</button>
        <button type="button" onClick={onCancel}>{t('Cancel', 'Отмена')}</button></div>
    </form>
  </Card>
}
