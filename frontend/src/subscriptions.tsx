import { useState, type FormEvent } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { collect } from './api'
import { pathId, sourceOf, type Subscription, type SubscriptionPatch } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Badge, Card, Dialog, ErrorNotice, Evidence, Fact, Loading, Measure, When } from './ui'

export function Subscriptions() {
  const { t } = useLocale()
  const label = useLabels()
  const { id } = useParams()
  const navigate = useNavigate()
  const { status, ready, reason } = useControl()
  const list = useResource('subscriptions', (read, signal) => collect<Subscription>(read, '/subscriptions', signal))
  const command = useCommand()
  const [editor, setEditor] = useState<{ feed?: Subscription; revision: string }>()
  const [review, setReview] = useState<{ type: 'disable' | 'remove'; feed: Subscription; revision: string }>()
  const items = list.data?.items ?? []
  const feed = items.find((item) => item.subscription_id === id)
  const revision = list.data?.revision
  const generalReason = !ready || !list.fresh ? label('STALE') : command.busy ? label('PENDING') : command.uncertain ? label('OUTCOME_UNKNOWN') : undefined
  const actionReason = (action: string) => generalReason || (reason(`subscriptions.${action}`) ? label(reason(`subscriptions.${action}`) ?? 'UNAVAILABLE') : undefined)
  const refresh = (item: Subscription) => void command.send({ path: `/subscriptions/${pathId(item.subscription_id)}/refresh`, method: 'POST', body: {} })
  const selected = status && sourceOf(status.selection)?.subscription_id === review?.feed.subscription_id
  return <div className="stack">
    {list.loading && !list.data && <Loading/>}
    {list.error && <ErrorNotice error={list.error.safe} retry={list.retry}/>}
    <div className="actions">{id && <Link className="button" to="/subscriptions">{t('All subscriptions', 'Все подписки')}</Link>}
      <Action className="primary" reason={actionReason('create') || (items.length >= 8 ? t('Eight-subscription limit reached', 'Достигнут лимит в восемь подписок') : undefined)}
        onClick={() => { if (revision) setEditor({ revision }) }}>{t('Add subscription', 'Добавить подписку')}</Action></div>
    <CommandResult command={command}/>
    {editor && <SubscriptionEditor key={editor.feed?.subscription_id ?? 'add'} feed={editor.feed} busy={command.busy || command.uncertain}
      conflict={!!revision && revision !== editor.revision} canReview={list.fresh && ready}
      onRebase={() => { if (revision) setEditor({ ...editor, revision }) }} onCancel={() => { command.discard(); setEditor(undefined) }}
      onSubmit={async (changes) => {
        if (editor.revision !== revision || actionReason(editor.feed ? 'update' : 'create')) return
        const path = editor.feed ? `/subscriptions/${pathId(editor.feed.subscription_id)}` : '/subscriptions'
        const accepted = await command.send({ path, method: editor.feed ? 'PATCH' : 'POST', body: { expected_revision: editor.revision, ...changes } })
        if (accepted) setEditor(undefined)
      }}/>}
    {list.fresh && !id && !items.length && <p className="notice">{t('No subscriptions. Add one, then refresh it to load the catalog.', 'Подписок нет. Добавьте подписку и обновите её, чтобы загрузить каталог.')}</p>}
    {list.fresh && id && !feed && <ErrorNotice error={{ code: 'NOT_FOUND' }}/>}
    {(id ? feed ? [feed] : [] : items).map((item) => <Card title={item.name} key={item.subscription_id}>
      <FeedFacts item={item}/>
      <div className="actions">
        <Action reason={actionReason('refresh')} onClick={() => refresh(item)}>{t('Refresh', 'Обновить')}</Action>
        <Link className="button" to={`/catalog?subscription_id=${pathId(item.subscription_id)}`}>{t('View servers & profiles', 'Открыть серверы и профили')}</Link>
        {!id ? <Link className="button" to={`/subscriptions/${pathId(item.subscription_id)}`}>{t('Open subscription', 'Открыть подписку')}</Link> : <>
          <Action reason={actionReason('update')} onClick={() => { if (revision) setEditor({ feed: item, revision }) }}>{t('Edit settings', 'Изменить настройки')}</Action>
          <Action reason={actionReason('update')} onClick={() => {
            if (!revision) return
            if (item.enabled) setReview({ type: 'disable', feed: item, revision })
            else void command.send({ path: `/subscriptions/${pathId(item.subscription_id)}`, method: 'PATCH', body: { expected_revision: revision, enabled: true } })
          }}>{item.enabled ? t('Disable', 'Выключить') : t('Enable', 'Включить')}</Action>
          <Action className="outline-danger" reason={actionReason('delete')} onClick={() => { if (revision) setReview({ type: 'remove', feed: item, revision }) }}>{t('Remove', 'Удалить')}</Action>
        </>}
      </div>
    </Card>)}
    {review && <Dialog title={review.type === 'remove' ? t('Remove subscription', 'Удалить подписку') : t('Disable subscription', 'Выключить подписку')}
      onCancel={() => setReview(undefined)}>
      <p>{review.feed.name} · {selected ? t('This source is referenced by the selected connection.', 'Этот источник используется в выбранном подключении.') :
        t('Profiles from this source may lose eligibility.', 'Профили этого источника могут потерять допуск.')}</p>
      <Action className="outline-danger" reason={actionReason(review.type === 'remove' ? 'delete' : 'update') ??
        (review.revision !== revision ? label('REVISION_CONFLICT') : undefined)} onClick={() => {
        const path = `/subscriptions/${pathId(review.feed.subscription_id)}`
        setReview(undefined)
        void command.send(review.type === 'remove' ? { path, method: 'DELETE', revision: review.revision } :
          { path, method: 'PATCH', body: { expected_revision: review.revision, enabled: false } }).then((accepted) => {
          if (accepted && review.type === 'remove') navigate('/subscriptions')
        })
      }}>{review.type === 'remove' ? t('Remove subscription', 'Удалить подписку') : t('Disable subscription', 'Выключить подписку')}</Action>
    </Dialog>}
  </div>
}

function FeedFacts({ item }: { item: Subscription }) {
  const { t, number } = useLocale()
  const label = useLabels()
  return <>
    <div className="actions"><Badge tone={item.state === 'READY' ? 'good' : item.state === 'DENIED' || item.state === 'EXPIRED' || item.state === 'LEASE_EXPIRED' ? 'danger' : 'warn'}>{label(item.state)}</Badge>
      <Badge tone={item.eligible ? 'good' : ''}>{item.eligible ? t('Eligible', 'Допущена') : t('Ineligible', 'Нет допуска')}</Badge></div>
    <dl className="grid">
      <Fact label={t('Provider title / adapter', 'Название / адаптер провайдера')}>{item.provider_title ?? label('UNOBSERVED')} · {item.provider}</Fact>
      <Fact label={t('Provider expiry', 'Срок подписки у провайдера')}><When value={item.provider_expiry_at}/></Fact>
      <Fact label={t('Eligible until', 'Допуск до')}><When value={item.authorized_until}/></Fact>
      <Fact label={t('Last refresh', 'Последнее обновление')}><When value={item.last_refresh_at}/></Fact>
      <Fact label={t('Next refresh', 'Следующее обновление')}><When value={item.next_refresh_at}/></Fact>
      <Fact label={t('Refresh interval / cache lease', 'Интервал обновления / срок кэша')}>{number(item.interval_seconds)} {t('s', 'с')} / {number(item.cache_hours)} {t('h', 'ч')}</Fact>
      <Fact label={t('Usage / provider quota', 'Использовано / квота провайдера')}><Evidence observation={item.quota}>{(value) => <><Measure bytes={value.used_bytes}/> / <Measure bytes={value.limit_bytes} unlimited={value.unlimited}/></>}</Evidence></Fact>
      {item.last_error_code && <Fact label={t('Last refresh error', 'Последняя ошибка обновления')}>{label(item.last_error_code)}</Fact>}
    </dl>
  </>
}

function SubscriptionEditor({ feed, busy, conflict, canReview, onRebase, onCancel, onSubmit }: {
  feed?: Subscription; busy: boolean; conflict: boolean; canReview: boolean; onRebase: () => void; onCancel: () => void;
  onSubmit: (patch: SubscriptionPatch) => Promise<void>
}) {
  const { t } = useLocale()
  const [credential, setCredential] = useState('')
  const [restoreTitle, setRestoreTitle] = useState(false)
  const [invalid, setInvalid] = useState(false)
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy || !canReview || conflict) return
    const data = new FormData(event.currentTarget)
    const value = (name: string) => String(data.get(name) ?? '').trim()
    const changes: SubscriptionPatch = {}
    const url = value('url')
    if (url) {
      try { if (new URL(url).protocol !== 'https:') throw new Error() }
      catch { setInvalid(true); return }
      changes.url = url
    }
    const name = value('name')
    if (restoreTitle) changes.name = null
    else if (name && name !== feed?.name) changes.name = name
    const provider = value('provider')
    if ((provider === 'auto' || provider === 'generic' || provider === 'remnawave') && provider !== feed?.provider) changes.provider = provider
    if (value('interval') && +value('interval') !== feed?.interval_seconds) changes.interval_seconds = +value('interval')
    if (value('cache') && +value('cache') !== feed?.cache_hours) changes.cache_hours = +value('cache')
    if (credential === 'clear') changes.credential = { action: 'CLEAR' }
    if (credential === 'replace') changes.credential = { action: 'REPLACE', token: String(data.get('token') ?? '') }
    if (value('user_agent')) changes.user_agent = value('user_agent')
    if (value('device_model')) changes.device_model = value('device_model')
    if (value('userinfo_expiry')) changes.userinfo_expiry = value('userinfo_expiry') === 'yes'
    if (value('provider_interval_hours')) changes.provider_interval_hours = value('provider_interval_hours') === 'yes'
    if (!Object.keys(changes).length) { onCancel(); return }
    setInvalid(false)
    await onSubmit(changes)
  }
  return <Card title={feed ? t('Edit subscription', 'Изменить подписку') : t('Add subscription', 'Добавить подписку')}>
    <form className="stack" onSubmit={(event) => void submit(event)} autoComplete="off">
      <label>{feed ? t('Replacement HTTPS URL', 'Новый HTTPS-адрес') : t('Subscription HTTPS URL', 'HTTPS-адрес подписки')}
        <input type="password" name="url" autoComplete="off" required={!feed} maxLength={4096}/></label>
      {feed && <p className="muted">{t('Replacing the origin clears the previous bearer token unless you supply a replacement.', 'При смене источника прежний токен доступа сбрасывается, если вы не укажете новый.')}</p>}
      <div className="pair"><label>{t('Local name', 'Локальное название')}<input name="name" defaultValue={feed?.name} disabled={restoreTitle} maxLength={128}/></label>
        <label>{t('Provider adapter', 'Адаптер провайдера')}<select name="provider" defaultValue={feed?.provider ?? 'auto'}>
          <option value="auto">{t('Detect automatically', 'Определить автоматически')}</option><option>remnawave</option><option>generic</option></select></label></div>
      {feed && <label className="check"><input type="checkbox" checked={restoreTitle} onChange={(event) => setRestoreTitle(event.target.checked)}/>{t('Restore provider title', 'Восстановить название провайдера')}</label>}
      <div className="pair"><label>{t('Refresh interval (seconds)', 'Интервал обновления (секунды)')}<input type="number" name="interval" min={60} max={86400} defaultValue={feed?.interval_seconds}/></label>
        <label>{t('Cache lease (hours)', 'Срок кэша (часы)')}<input type="number" name="cache" min={1} max={72} defaultValue={feed?.cache_hours}/></label></div>
      <details className="notice"><summary>{t('Credentials and compatibility', 'Токен доступа и совместимость')}</summary><div className="stack">
        <label>{t('Bearer token', 'Токен доступа')}<select value={credential} onChange={(event) => setCredential(event.target.value)}>
          <option value="">{t('Leave as configured', 'Сохранить текущую настройку')}</option><option value="replace">{t('Replace', 'Заменить')}</option><option value="clear">{t('Clear', 'Очистить')}</option></select></label>
        {credential === 'replace' && <label>{t('Replacement token', 'Новый токен')}<input type="password" name="token" autoComplete="off" required maxLength={1024}/></label>}
        <label>User-Agent<input name="user_agent" maxLength={1024}/></label>
        <label>{t('Device model header', 'Заголовок модели устройства')}<input name="device_model" maxLength={1024}/></label>
        {([[t('Use provider userinfo expiry', 'Использовать срок из userinfo'), 'userinfo_expiry'],
          [t('Interpret provider interval as hours', 'Считать интервал провайдера в часах'), 'provider_interval_hours']]).map(([title, key]) =>
          <label key={key}>{title}<select name={key}><option value="">{t('Leave as configured', 'Сохранить текущую настройку')}</option>
            <option value="yes">{t('Yes', 'Да')}</option><option value="no">{t('No', 'Нет')}</option></select></label>)}
      </div></details>
      {invalid && <p className="notice danger" role="alert">{t('Enter a valid HTTPS URL.', 'Введите корректный HTTPS-адрес.')}</p>}
      {conflict && <ErrorNotice error={{ code: 'REVISION_CONFLICT' }}/>}
      <div className="actions">
        {conflict && canReview && <button type="button" onClick={onRebase}>{t('Review against current revision', 'Проверить по текущей ревизии')}</button>}
        <button className="primary" disabled={busy || conflict || !canReview}>{feed ? t('Save subscription', 'Сохранить подписку') : t('Add subscription', 'Добавить подписку')}</button>
        <button type="button" onClick={onCancel} disabled={busy}>{t('Cancel', 'Отмена')}</button>
      </div>
    </form>
  </Card>
}
