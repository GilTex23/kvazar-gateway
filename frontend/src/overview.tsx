import { useState } from 'react'
import { Link } from 'react-router-dom'
import { collect } from './api'
import { sourceOf, type Profile, type Selection, type Status, type Subscription } from './contract'
import { testReady, useCommand, useControl, useResource } from './control'
import { Icon } from './icons'
import { useLabels, useLocale } from './locale'
import { CommandResult, Job } from './operations'
import { Action, Badge, Card, Dialog, ErrorNotice, Evidence, Fact, Loading, RecoveryLink, TrafficFacts, When } from './ui'
import { OverviewTraffic } from './metric-chart'
import { RecoverySummary } from './recovery-status'
import { ProxyMaintenance } from './proxy-maintenance'

export function Warnings({ codes }: { codes: string[] }) {
  const label = useLabels()
  return codes.length > 0 && <ul className="notice warn warning-list">{codes.map((code) => <li key={code}>{label(code)}</li>)}</ul>
}
export function HostFacts({ status }: { status: Status }) {
  const { t } = useLocale()
  const label = useLabels()
  return <dl className="stack">
    <Fact label={t('Requested host mode', 'Запрошенный режим хоста')}>{status.host.mode}</Fact>
    <Fact label={t('Verified host mode', 'Подтверждённый режим хоста')}><Badge tone={status.host.phase === 'VERIFIED' ? 'good' : 'warn'}>
      {status.host.effective_mode ?? label('UNOBSERVED')} · {label(status.host.phase)}</Badge></Fact>
  </dl>
}
export function Protection({ observation }: { observation: Status['protection'] }) {
  const label = useLabels()
  return <Evidence observation={observation}>{(value) => <Badge tone={value === 'GUARDED' || value === 'INTERCEPTING' ? 'good' : value === 'UNVERIFIED' ? 'warn' : ''}>{label(value)}</Badge>}</Evidence>
}
export function SelectionName({ selection, subscriptions, profiles }: { selection: Selection; subscriptions: Subscription[]; profiles: Profile[] }) {
  const label = useLabels()
  const source = sourceOf(selection)
  const subscription = subscriptions.find((item) => item.subscription_id === source?.subscription_id)
  const profile = profiles.find((item) => item.profile_id === source?.profile_id)
  return <>{label(selection.mode)}{source?.subscription_id && <> · {subscription?.name ?? <code>{source.subscription_id}</code>}</>}
    {source?.profile_id && <> / {profile?.name ?? <code>{source.profile_id}</code>}</>}
    {selection.mode === 'MANUAL' && <> · <code>{selection.endpoint_id}</code></>}</>
}

export function RuntimeActions({ onlyStop = false, showMaintenance = false }: { onlyStop?: boolean; showMaintenance?: boolean }) {
  const { t } = useLocale()
  const label = useLabels()
  const { status, ready, stopped, reason, operations } = useControl()
  const [review, setReview] = useState<'stop' | 'restart' | 'start' | 'pause' | 'resume' | null>(null)
  const command = useCommand()
  const stop = useCommand()
  if (!status) return null
  const mode = status.host.effective_mode ?? status.host.mode
  const running = status.runtime.state === 'AVAILABLE' && status.runtime.value === 'READY'
  const stopReceipt = operations.find(({ receipt }) => receipt?.operation === 'runtime.stop' && (receipt.state === 'PENDING' || receipt.state === 'RUNNING'))
  const stopReason = stop.busy ? label('PENDING') : reason('runtime.stop', mode) ? label(reason('runtime.stop', mode) ?? 'UNAVAILABLE')
    : stop.uncertain ? label('OUTCOME_UNKNOWN') : undefined
  const runtimeReason = !ready ? label('STALE') : command.busy || stop.busy || status.pending_operation_id ? label('PENDING')
    : command.uncertain || stop.uncertain ? label('OUTCOME_UNKNOWN') : status.selection.mode === 'DISABLED' ? t('Choose a connection', 'Выберите подключение') : undefined
  const startReason = reason('runtime.start', mode) ?? runtimeReason ?? (stopped ? undefined : running ? t('Already running', 'Уже запущен') : 'RUNTIME_NOT_STOPPED')
  const restartReason = reason('runtime.restart', mode) ?? runtimeReason ?? (status.requested_running ? undefined : t('Start the proxy first', 'Сначала запустите прокси'))
  const pause = status.vpn_paused?.value === true ? 'resume' : 'pause'
  const pauseTitle = (action: 'pause' | 'resume') => action === 'pause' ? t('Pause VPN', 'Приостановить VPN') : t('Resume VPN', 'Возобновить VPN')
  const pauseReason = reason(`runtime.${pause}`, mode) ?? runtimeReason ??
    (running && status.vpn_paused?.state === 'AVAILABLE' ? undefined : t('A verified running LAN gateway is required', 'Требуется подтверждённый работающий LAN-шлюз'))
  const confirmReason = review === 'stop' ? stopReason : review === 'start' ? startReason :
    review === 'restart' ? restartReason : pauseReason
  const reviewTitle = review === 'pause' || review === 'resume' ? pauseTitle(review) : label(`runtime.${review}`)
  return <div className="stack">
    <div className="actions">
      {stopReceipt ? <Link className="button outline-danger" to={`/operations/${stopReceipt.id}`}>{t('View queued Stop', 'Открыть операцию остановки')}</Link>
        : <Action className="outline-danger" reason={stopReason} onClick={() => setReview('stop')}>{label('runtime.stop')}</Action>}
      {!onlyStop && <><Action reason={restartReason && label(restartReason)} onClick={() => setReview('restart')}>{label('runtime.restart')}</Action>
        {showMaintenance && <ProxyMaintenance/>}
        <Action className="primary" reason={startReason && label(startReason)} onClick={() => setReview('start')}>{label('runtime.start')}</Action></>}
      {!onlyStop && mode === 'GATEWAY' && status.vpn_paused && <Action reason={pauseReason && label(pauseReason)}
        onClick={() => setReview(pause)}>{pauseTitle(pause)}</Action>}
    </div>
    {!onlyStop && status.vpn_paused?.value === true && <p className="notice warn">{t('VPN paused. LAN clients use a direct path through the gateway.', 'VPN приостановлен. Клиенты LAN используют прямой маршрут через шлюз.')}</p>}
    <CommandResult command={stop}/><CommandResult command={command}/>
    {review && <Dialog title={reviewTitle} onCancel={() => setReview(null)}>
      {review === 'stop' ? <>
        <p>{mode === 'TEST' ? t('Stop the proxy and close the local proxy listeners.', 'Прокси остановится, локальные прокси-порты закроются.')
          : mode === 'GATEWAY' ? t('Stop the proxy and keep Gateway protection. Intercepted traffic that relies on the proxy can lose connectivity.', 'Защита шлюза сохранится. Перехваченный трафик, которому нужен прокси, может потерять доступ к сети.')
          : t('Stop the proxy and verify shutdown.', 'Остановить прокси и проверить остановку.')}</p>
        <Protection observation={status.protection}/>{!ready && <p className="warn notice">{label('STALE')} · <When value={status.observed_at}/></p>}
      </> : review === 'pause' ? <p>{t('LAN clients will use a direct path. DHCP and local DNS remain configured. If Xray stops unexpectedly, protected clients lose access.',
        'Клиенты LAN перейдут на прямой маршрут. Настройки DHCP и локального DNS сохранятся. При внезапной остановке Xray защищённые клиенты потеряют доступ.')}</p>
        : review === 'resume' ? <p>{t('Reapply the selected VPN routes and resolver routing.', 'Восстановить выбранные VPN-маршруты и маршрутизацию DNS.')}</p>
        : <p>{review === 'start' ? t('Start the selected connection in', 'Запустить выбранное подключение в режиме')
        : t('The proxy may briefly stop while the active connection is reapplied in', 'Прокси может временно остановиться при повторном применении подключения в режиме')} <strong>{mode}</strong>.</p>}
      <Action className={review === 'stop' ? 'outline-danger' : 'primary'} reason={confirmReason && label(confirmReason)} onClick={() => {
        const action = review
        setReview(null)
        void (action === 'stop' ? stop : command).send({ method: 'POST', path: `/runtime/${action}`,
          body: action === 'stop' ? {} : { expected_revision: status.revision,
            ...(action === 'pause' || action === 'resume' ? { confirm: true } : {}) } })
      }}>{reviewTitle}</Action>
    </Dialog>}
  </div>
}

function useSelectionCatalog() {
  return useResource('summary-catalog', async (read, signal) => {
    const [subscriptions, profiles] = await Promise.all([collect<Subscription>(read, '/subscriptions', signal), collect<Profile>(read, '/profiles', signal)])
    return { subscriptions: subscriptions.items, profiles: profiles.items }
  })
}
export function Overview() {
  const { status, statusError, ready, operations } = useControl()
  const { t, number } = useLocale()
  const label = useLabels()
  const catalog = useSelectionCatalog()
  if (!status) return statusError ? <RecoveryLink/> : <Loading/>
  const pending = operations.find((item) => item.id === status.pending_operation_id)
  const source = sourceOf(status.selection)
  const feed = catalog.data?.subscriptions.find((item) => item.subscription_id === source?.subscription_id)
  const feedIssue = feed && ['TEMPORARY_FAILURE', 'DENIED', 'EXPIRED', 'LEASE_EXPIRED'].includes(feed.state)
  const runtime = status.runtime.state === 'AVAILABLE' ? status.runtime.value : null
  const mode = status.host.effective_mode
  const verified = ready && status.host.phase === 'VERIFIED'
  const recovery = status.recovery?.state === 'AVAILABLE' ? status.recovery.value : null
  const needsAttention = recovery?.outcome === 'PENDING' || recovery?.dhcp.outcome === 'PENDING' || recovery?.forwarding?.outcome === 'PENDING' || status.warning_codes.length > 0 || !verified || status.health.agent === 'DEGRADED' ||
    status.health.refresh === 'DEGRADED' || runtime === 'DEGRADED' || (status.requested_running && runtime === null) ||
    (mode === 'GATEWAY' && (status.protection.state !== 'AVAILABLE' || status.protection.value !== 'INTERCEPTING') && runtime === 'READY')
  const next = !ready
    ? { title: t('Check the gateway connection', 'Проверьте связь со шлюзом'), to: '/diagnostics', action: t('Open diagnostics', 'Открыть диагностику') }
    : feedIssue
      ? { title: label(feed.state), to: `/subscriptions/${feed.subscription_id}`, action: t('Open subscription', 'Открыть подписку') }
      : needsAttention
        ? { title: t('Gateway needs attention', 'Шлюз требует внимания'), to: '/diagnostics', action: t('Open diagnostics', 'Открыть диагностику') }
        : status.selection.mode === 'DISABLED'
          ? { title: t('Set up the first connection', 'Настройте первое подключение'), to: '/onboarding', action: t('Open setup', 'Открыть настройку') }
          : runtime === 'STOPPED' && mode !== 'DIRECT'
            ? { title: t('The proxy is stopped', 'Прокси остановлен'), to: '#proxy-controls', action: t('Open proxy controls', 'Открыть управление прокси') }
            : mode === 'GATEWAY'
              ? { title: t('Manage devices using Kvazar', 'Устройства, использующие Kvazar'), to: '/devices', action: t('Open devices', 'Открыть устройства') }
              : { title: t('Review the network setup', 'Проверьте настройки сети'), to: '/network', action: t('Open network setup', 'Открыть мастер настройки сети') }
  const selection = (value: Selection) => <SelectionName selection={value} subscriptions={catalog.data?.subscriptions ?? []} profiles={catalog.data?.profiles ?? []}/>
  return <div className="stack">
    <p className="page-intro">{t('Gateway mode, proxy status and the next step for your home network.', 'Режим шлюза, состояние прокси и следующий шаг для домашней сети.')}</p>
    <div className="overview-status">
      <Card title={t('Gateway mode', 'Режим шлюза')} className="status-card">
        <div className="status-value"><span className="icon-tile"><Icon name="network"/></span><strong>{mode ?? label('UNOBSERVED')}</strong>
          <Badge tone={verified ? 'good' : 'warn'}>{label(ready ? status.host.phase : 'STALE')}</Badge></div>
        <p className="muted">{mode === 'GATEWAY' ? t('Kvazar handles traffic from devices that use it as their gateway.', 'Kvazar обрабатывает трафик устройств, которые используют его как шлюз.')
          : mode === 'TEST' ? t('The proxy is available to test locally when it is running.', 'В этом режиме запущенный прокси доступен для локальной проверки.')
            : mode === 'DIRECT' ? t('Kvazar interception is off in DIRECT mode.', 'В режиме DIRECT перехват трафика Kvazar выключен.')
              : t('The active mode is awaiting confirmation.', 'Действующий режим ещё не подтверждён.')}</p>
        <dl><Fact label={t('Protection', 'Защита')}><Protection observation={status.protection}/></Fact></dl>
        <details className="disclosure"><summary>{t('Mode details', 'Подробности режима')}</summary><HostFacts status={status}/></details>
      </Card>
      <Card title={t('Proxy', 'Прокси')} className="status-card">
        <div className="status-value"><span className={`icon-tile ${ready && runtime === 'READY' ? 'good' : ''}`}>
          <Icon name={ready && runtime === 'READY' ? 'check' : 'power'}/></span>
          <strong><Evidence observation={status.runtime} time={false}>{(value) => value === 'READY'
            ? t('Running', 'Работает') : label(value)}</Evidence></strong></div>
        <p className="muted">{status.requested_running ? t('The proxy is set to run.', 'Запуск прокси запрошен.') : t('The proxy is set to stay stopped.', 'Прокси настроен оставаться выключенным.')}</p>
        <Link className="inline-action" to="#proxy-controls">{t('Proxy controls', 'Управление прокси')}<Icon name="chevron"/></Link>
      </Card>
    </div>
    {status.pending_operation_id ? <div className="notice warn">{pending?.receipt ? <Job operation={pending.receipt}/> :
      <Link className="inline-action" to={`/operations/${status.pending_operation_id}`}>{t('View pending operation', 'Открыть текущую операцию')}<Icon name="chevron"/></Link>}</div>
      : <section className={`notice next-step ${needsAttention || feedIssue ? 'warn' : ''}`}>
        <Icon name="info"/><div><h2>{next.title}</h2>
          {feedIssue && feed.eligible && <small>{t('Eligible until', 'Допуск до')} <When value={feed.authorized_until}/></small>}</div>
        <Link className="button primary" to={next.to}>{next.action}<Icon name="chevron"/></Link>
      </section>}
    <Warnings codes={status.warning_codes}/>
    {recovery && <RecoverySummary value={recovery} fresh={ready}/>}
    <OverviewTraffic/>
    <div className="pair">
      <Card title={t('Enrolled IPv4 clients', 'Зарегистрированные клиенты IPv4')}>
        <Evidence observation={status.device_count}>{(value) => <strong className="metric">{number(value)}</strong>}</Evidence>
        <Link className="inline-action" to="/devices">{t('Open devices', 'Открыть устройства')}<Icon name="chevron"/></Link>
      </Card>
      <Card title={t('Selected connection', 'Выбранное подключение')}>
        <strong>{selection(status.selection)}</strong>
        <Evidence observation={status.active_selection} time={false}>{(value) => <small>
          {t('Active connection', 'Активное подключение')} · {selection(value.selection)}</small>}</Evidence>
        {catalog.error && <ErrorNotice error={catalog.error.safe} retry={catalog.retry}/>}
        <Link className="inline-action" to="/connection">{t('Open connection', 'Открыть подключение')}<Icon name="chevron"/></Link>
      </Card>
    </div>
    <div id="proxy-controls"><Card title={t('Proxy controls', 'Управление прокси')}><RuntimeActions showMaintenance/></Card></div>
    <details className="card disclosure"><summary>{t('Technical details', 'Технические сведения')}</summary>
      <dl className="pair">
        <Fact label={t('Download / upload', 'Загрузка / отдача')}><Evidence observation={status.traffic}>{(value) => <TrafficFacts value={value}/>}</Evidence></Fact>
        <Fact label={t('Agent / refresh', 'Агент / обновление')}>{label(status.health.agent)} / {label(status.health.refresh === 'UNKNOWN' ? 'UNOBSERVED' : status.health.refresh)}</Fact>
        <Fact label={t('Active generation', 'Активное поколение')}><Evidence observation={status.active_selection}>{(value) => <code>{value.generation_id}</code>}</Evidence></Fact>
        <Fact label={t('Observed servers', 'Наблюдаемые серверы')}><Evidence observation={status.observed_endpoint_ids}>{(value) =>
          value.length ? <code>{value.join(', ')}</code> : t('No observed servers', 'Серверы не наблюдались')}</Evidence></Fact>
      </dl>
    </details>
    {ready && status.update_available.state === 'AVAILABLE' && status.update_available.value &&
      <Link className="inline-action" to="/updates">{t('Update available', 'Доступно обновление')}<Icon name="chevron"/></Link>}
  </div>
}

export function Onboarding() {
  const { status, statusError, ready } = useControl()
  const { t } = useLocale()
  const catalog = useSelectionCatalog()
  if (!status) return statusError ? <RecoveryLink/> : <Loading/>
  const complete = ready && testReady(status)
  const refreshed = catalog.fresh && catalog.data?.subscriptions.some((feed) => feed.eligible)
  const source = sourceOf(status.selection)
  const selected = refreshed && status.selection.mode !== 'DISABLED' && catalog.data?.profiles.some((profile) => profile.eligible &&
    profile.profile_id === source?.profile_id && profile.subscription_id === source?.subscription_id &&
    catalog.data?.subscriptions.some((feed) => feed.eligible && feed.subscription_id === profile.subscription_id))
  return <Card title={t('First connection checklist', 'Шаги первого подключения')}>
    <ol className="steps">
      <li>{ready && status.registered ? t('Native services ready', 'Службы хоста готовы') : <><strong>{t('Register the native host', 'Зарегистрируйте хост')}</strong> · <RecoveryLink/></>}</li>
      <li>{refreshed ? t('Eligible subscription refreshed', 'Подписка обновлена и допущена') : <Link to="/subscriptions">{t('Add and refresh a subscription', 'Добавить и обновить подписку')}</Link>}</li>
      <li>{selected ? t('Eligible connection selected', 'Допущенное подключение выбрано') : <Link to="/connection">{t('Choose an eligible profile', 'Выбрать допущенный профиль')}</Link>}</li>
      <li>{t('Start in TEST and verify', 'Запустить в TEST и проверить')}</li>
    </ol>
    {catalog.error && <ErrorNotice error={catalog.error.safe} retry={catalog.retry}/>}
    {complete ? <div className="notice good stack-small" role="status">
      <strong>{t('TEST local proxy listeners verified', 'Локальные прокси-порты TEST подтверждены')}</strong>
      <When value={status.runtime.observed_at}/><Link to="/">{t('Open Overview', 'Открыть обзор')}</Link><Link to="/network">{t('Continue to network setup', 'Перейти к мастеру настройки сети')}</Link>
    </div> : status.host.effective_mode === 'TEST' ? <>
      <p className="muted">{t('Waiting for verified local proxy listeners.', 'Ожидается подтверждение локальных прокси-портов.')}</p>
      <RuntimeActions onlyStop={!selected}/>
    </> : <Link to="/network">{t('Review the current host mode in Network', 'Проверить текущий режим хоста в разделе «Сеть»')}</Link>}
  </Card>
}
