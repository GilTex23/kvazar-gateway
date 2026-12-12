import { useState } from 'react'
import { Link } from 'react-router-dom'
import { asError } from './api'
import type { AppUpdateReport, ArtifactReport, Health } from './contract'
import { useControl, useResource } from './control'
import { Icon } from './icons'
import { Appearance, useLabels, useLocale } from './locale'
import { Job } from './operations'
import { MetricChart, useMonitoring } from './metric-chart'
import { HostFacts, Protection, Warnings } from './overview'
import { HttpsSetup } from './https-setup'
import { Badge, Card, ErrorNotice, Evidence, Fact, Loading, LocalRecovery, Measure, TrafficFacts, When } from './ui'

export function Diagnostics() {
  const { t } = useLocale()
  const label = useLabels()
  const { status, operations, retryStatus } = useControl()
  const health = useResource('health', (read, signal) => read<Health>('/diagnostics?view=health', signal))
  const recent = operations.find(({ receipt }) => receipt !== undefined)?.receipt
  return <div className="stack">
    <div className="pair">
      <Card title={t('Gateway health', 'Состояние шлюза')}>
        {health.loading && !health.data && <Loading/>}
        {health.error && <ErrorNotice error={health.error.safe} retry={health.retry}/>}
        {health.data && <>
          <div className="row"><Badge tone={health.fresh && health.data.services.agent === 'READY' ? 'good' : 'warn'}>
            {label(health.fresh ? health.data.services.agent : 'STALE')}</Badge><When value={health.data.observed_at}/></div>
          {status && <HostFacts status={status}/>}
          <dl className="grid"><Fact label={t('Runtime', 'Прокси')}><Evidence observation={health.data.runtime}>{label}</Evidence></Fact>
            <Fact label={t('Protection', 'Защита')}><Protection observation={health.data.protection}/></Fact>
            <Fact label={t('Refresh', 'Обновление')}>
              {label(health.data.services.refresh === 'UNKNOWN' ? 'UNOBSERVED' : health.data.services.refresh)}</Fact></dl>
          <Warnings codes={health.data.warning_codes}/>
        </>}
        <div><button onClick={retryStatus}>{t('Retry status', 'Обновить состояние')}</button></div>
      </Card>
      <Card title={t('Operation evidence', 'Сведения об операциях')}>
        {recent ? <Job operation={recent}/> : <p>{t('No tracked operations', 'Нет отслеживаемых операций')}</p>}
        <Link to="/operations">{t('View operations', 'Открыть операции')}</Link>
      </Card>
    </div>
    <div id="recovery"><LocalRecovery/></div>
    <Availability title={t('Events and export', 'События и экспорт')} features={[
      [t('Native and web audit events', 'События агента и аудит панели'), 'events.list'],
      [t('Diagnostics export', 'Экспорт диагностики'), 'diagnostics.export'],
      [t('Log levels', 'Уровни журналирования'), 'diagnostics.set_log_level'],
    ]}/>
  </div>
}

export function Availability({ title, features }: { title: string; features: [string, string][] }) {
  const label = useLabels()
  const { reason } = useControl()
  return <Card title={title}><dl className="grid">{features.map(([name, capability]) => <Fact key={capability} label={name}>
    {label(reason(capability) ?? 'VERIFICATION_REQUIRED')}
  </Fact>)}</dl></Card>
}
export function Monitoring() {
  const { t, number } = useLocale()
  const label = useLabels()
  const report = useMonitoring()
  if (report.unavailable) return <Availability title={t('Live measurements', 'Текущие измерения')} features={[
    [t('Host metrics, services and traffic', 'Метрики хоста, службы и трафик'), 'monitoring.get'],
  ]}/>
  const current = report.data
  const storage = ({ used_bytes, total_bytes }: { used_bytes: string; total_bytes: string }) =>
    <><Measure bytes={used_bytes}/> / <Measure bytes={total_bytes}/></>
  return <div className="stack">
    {report.error && <ErrorNotice error={report.error.safe} retry={report.retry}/>}
    {report.loading && !current && <Loading/>}
    {current && <>
      <div className="row">{report.error && <Badge tone="warn">{label('STALE')}</Badge>}<When value={current.observed_at}/></div>
      <div className="pair">
        <Card title={t('Gateway resources', 'Ресурсы шлюза')}><dl className="grid">
          <Fact label="CPU"><Evidence time={false} observation={current.cpu_pct}>{(value) => `${number(value)}%`}</Evidence></Fact>
          <Fact label={t('Memory', 'Память')}><Evidence time={false} observation={current.memory}>{storage}</Evidence></Fact>
          <Fact label={t('State disk', 'Диск с данными')}><Evidence time={false} observation={current.disk}>{storage}</Evidence></Fact>
          <Fact label={t('Uptime', 'Время работы')}><Evidence time={false} observation={current.uptime_seconds}>{(value) => t(`${number(value)} s`, `${number(value)} с`)}</Evidence></Fact>
        </dl></Card>
        <Card title={t('Services', 'Службы')}><dl className="grid">
          <Fact label="Xray"><Evidence time={false} observation={current.services.xray}>{label}</Evidence></Fact>
          <Fact label="DHCPv4"><Evidence time={false} observation={current.services.dhcpv4}>{label}</Evidence></Fact>
        </dl></Card>
      </div>
      <Card title={t('Interface traffic', 'Трафик интерфейса')}>
        <Evidence time={false} observation={current.interfaces}>{(links) => links.map((link) =>
          <div className="list-row row" key={link.name}><strong>{link.name}</strong><TrafficFacts value={link.traffic}/></div>)}</Evidence>
      </Card>
      <div className="pair">
        <MetricChart kind="cpu" history={current.history} offline={!!report.error}/>
        <MetricChart kind="memory" history={current.history} offline={!!report.error}/>
      </div>
      <MetricChart kind="traffic" history={current.history} offline={!!report.error}/>
    </>}
  </div>
}
export function Updates() {
  const { t } = useLocale()
  const label = useLabels()
  const { reason } = useControl()
  const report = useResource(reason('updates.get') ? null : 'app-updates', (read, signal) =>
    read<AppUpdateReport>('/updates', signal))
  const current = report.data
  const available = current?.availability
  const stale = Boolean(report.error || (available && Date.now() - available.time_unix * 1000 > 86_400_000))
  const results: Record<string, string> = {
    updated: t('Updated', 'Обновлено'), rolled_back: t('Rolled back', 'Выполнен откат'),
    restored: t('Previous release restored', 'Предыдущий выпуск восстановлен'),
    recovered: t('Interrupted update recovered', 'Восстановлено после прерывания'),
    failed: t('Failed', 'Ошибка'), recovery_required: t('Recovery required', 'Требуется восстановление'),
  }
  return <div className="stack">
    <p className="page-intro">{t('Update Kvazar Gateway and the web panel together from the gateway host.', 'Обновляйте Kvazar Gateway и веб-панель вместе с самого шлюза.')}</p>
    {report.error && <ErrorNotice error={report.error.safe} retry={report.retry}/>}
    <div className="pair">
      <Card title={t('Installed revision', 'Установленная ревизия')}>
        <div className="status-value"><span className="icon-tile"><Icon name="layers"/></span>
          <strong>{current?.current_revision?.slice(0, 12) ?? label('UNOBSERVED')}</strong></div>
        {current?.current_revision && <code>{current.current_revision}</code>}
        {current?.pending_revision && <p className="notice warn">{results.recovery_required}</p>}
      </Card>
      <Card title={t('Update availability', 'Доступность обновления')}>
        <div><Badge tone={available && (stale || available.available) ? 'warn' : ''}>
          {available ? available.available ? t('Update reported', 'Сообщается об обновлении') : t('No update reported', 'Обновление не обнаружено')
            : t('Availability unreported', 'Данных о доступности нет')}</Badge></div>
        {available && <small>{stale ? `${label('STALE')} · ` : ''}<When value={new Date(available.time_unix * 1000).toISOString()}/></small>}
        <code className="command">sudo kvazar-gateway update --check</code>
        <button onClick={report.retry}>{t('Refresh result', 'Обновить результат')}</button>
      </Card>
    </div>
    <Card title={t('Update on the gateway host', 'Обновление на шлюзе')}>
      <p>{t('Run this command from the local console or trusted SSH. Keep the terminal open to read progress and the final result.',
        'Выполните команду в локальной консоли или через доверенный SSH. Оставьте терминал открытым, чтобы видеть ход и результат обновления.')}</p>
      <code className="command">sudo kvazar-gateway update</code>
      <dl className="update-stages">
        <Fact label={t('Preparing', 'Подготовка')}>{t('The host checks and stages the candidate release.', 'Шлюз проверяет и подготавливает новый выпуск.')}</Fact>
        <Fact label={t('Switching', 'Переключение')}>{t('The management services restart briefly. Follow the terminal if the panel disconnects.',
          'Службы управления ненадолго перезапускаются. Если панель потеряет связь, следите за выводом в терминале.')}</Fact>
        <Fact label={t('Result', 'Результат')}>{t('The terminal reports the installed revision, whether it was already current, or why the change failed.',
          'В терминале появится установленная ревизия и итог: обновление выполнено, версия уже актуальна или произошла ошибка.')}</Fact>
      </dl>
    </Card>
    <Card title={t('Outcome and recovery', 'Результат и восстановление')}>
      {current?.history.length ? <ul>
        {current.history.map((entry, index) => <li key={`${entry.time_unix}-${index}`}>
          {results[entry.result] ?? label('UNOBSERVED')} · <code>{entry.old_revision.slice(0, 12)} → {entry.new_revision.slice(0, 12)}</code>
          {' · '}<When value={new Date(entry.time_unix * 1000).toISOString()}/>
        </li>)}
      </ul> : <p>{t('No update or rollback result reported.', 'Нет результатов обновления или отката.')}</p>}
      <details className="disclosure"><summary>{t('If the update fails or is interrupted', 'Если обновление прервалось или завершилось ошибкой')}</summary>
        <dl className="update-stages">
          <Fact label={t('Previous release restored', 'Предыдущий выпуск восстановлен')}>
            {t('The updater verified the restored release. Review the failure reason before retrying.', 'Установщик проверил восстановленный выпуск. Перед повтором уточните причину ошибки.')}</Fact>
          <Fact label={t('Recovery required', 'Требуется восстановление')}>
            {t('If verification failed, run rollback from the host to recover the previous deployment. Rollback also restores a saved predecessor after a completed update.',
              'Если проверка не удалась, запустите откат на шлюзе, чтобы восстановить предыдущее развёртывание. После успешного обновления та же команда возвращает сохранённый предыдущий выпуск.')}
            <code className="command">sudo kvazar-gateway rollback</code></Fact>
          <Fact label={t('Interrupted update recovered', 'Восстановление после прерывания завершено')}>
            {t('After recovery succeeds, start update again if you still want the new revision.', 'После успешного восстановления снова запустите обновление, если новый выпуск всё ещё нужен.')}</Fact>
        </dl>
      </details>
      <Link to="/diagnostics#recovery" className="inline-action">{t('Local recovery guidance', 'Инструкция по локальному восстановлению')}<Icon name="chevron"/></Link>
    </Card>
    <Card title={t('Xray and GeoAssets', 'Xray и GeoAssets')}><ArtifactVersions/></Card>
  </div>
}

function ArtifactVersions() {
  const { t } = useLocale()
  const label = useLabels()
  const { reason } = useControl()
  const availability = reason('artifacts.list')
  const artifacts = useResource(availability ? null : 'artifact-versions', (read, signal) =>
    read<ArtifactReport>('/artifacts', signal))
  if (availability) return <p>{label(availability)}</p>
  const installed = artifacts.data?.current
  const geo = artifacts.data?.geo_update
  const results: Record<string, string> = {
    NEVER: t('Waiting for first check', 'Ожидание первой проверки'),
    CHECKING: t('Checking', 'Проверяется'), UPDATED: t('Pair updated', 'Пара обновлена'),
    UNCHANGED: t('Already current', 'Установлена актуальная версия'),
    UPSTREAM_ERROR: t('Unable to read upstream release', 'Не удалось получить выпуск'),
    INVALID_CHECKSUM: t('Checksum verification failed', 'Контрольные суммы не совпали'),
    ACTIVATION_FAILED: t('Activation failed', 'Ошибка активации'),
    RECOVERY_REQUIRED: t('Recovery required', 'Требуется восстановление'),
    INTERRUPTED: t('Check interrupted', 'Проверка прервана'),
    DEFERRED: t('Deferred while another native operation runs', 'Отложено до завершения другой операции'),
  }
  return <div className="stack-small">
    {artifacts.error && <ErrorNotice error={artifacts.error.safe} retry={artifacts.retry}/>}
    {artifacts.loading && !installed && <Loading/>}
    {installed && <>
      <dl className="grid"><Fact label="Xray">{installed.xray}</Fact><Fact label="GeoIP">{installed.geoip}</Fact>
        <Fact label="GeoSite">{installed.geosite}</Fact>
        <Fact label={t('Last GeoAssets check', 'Последняя проверка GeoAssets')}>
          <When value={geo?.checked_at ? new Date(geo.checked_at * 1000).toISOString() : null}/></Fact>
        <Fact label={t('Last GeoAssets result', 'Результат проверки GeoAssets')}>
          {geo ? results[geo.result] ?? label('UNOBSERVED') : label('UNOBSERVED')}
          {geo?.target_version && <> · <code>{geo.target_version}</code></>}</Fact>
      </dl>
      <details className="disclosure"><summary>{t('Host artifact maintenance', 'Управление артефактами на хосте')}</summary>
        {artifacts.data?.targets.items.filter(({ artifact }) => artifact === 'XRAY').map(({ version }) =>
          <code key={version}>{`sudo ./scripts/update-xray.sh --version ${version}`}</code>)}
      {artifacts.data?.previous && <div>
        {t('Previous bundle', 'Предыдущий комплект')} · {artifacts.data.previous.xray} / {artifacts.data.previous.geoip} / {artifacts.data.previous.geosite}
        <br/><code>sudo ./scripts/update-xray.sh --rollback</code>
      </div>}
      </details>
    </>}
  </div>
}
export function Settings() {
  const { t } = useLocale()
  return <div className="stack">
    {window.location.protocol === 'https:' && <HttpsSetup/>}
    <Card title={t('Appearance on this browser', 'Внешний вид в этом браузере')}><Appearance/></Card>
    <Availability title={t('Panel settings', 'Настройки панели')} features={[
      [t('Saved gateway name and preferences', 'Название шлюза и сохранённые настройки'), 'settings.preferences'],
      [t('Export preferences', 'Экспорт настроек'), 'settings.export'], [t('Import preferences', 'Импорт настроек'), 'settings.import'],
      [t('Host environment', 'Сведения о хосте'), 'host.get'], [t('Panel address', 'Адрес панели'), 'settings.origin'],
      [t('Change panel address', 'Изменить адрес панели'), 'settings.origin.prepare'],
      [t('Protected backup and restore', 'Защищённое резервное копирование и восстановление'), 'settings'],
    ]}/>
    <Card title={t('Security', 'Безопасность')}><Link to="/account">{t('Open administrator account', 'Открыть учётную запись администратора')}</Link><LocalRecovery/></Card>
  </div>
}
export function Account({ onLogout }: { onLogout: () => void }) {
  const { t } = useLocale()
  const { session, authWrite } = useControl()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ReturnType<typeof asError>>()
  async function logout() {
    if (busy) return
    setBusy(true); setError(undefined)
    try { await authWrite('/auth/logout', {}); onLogout() }
    catch (failure) { setError(asError(failure)) }
    finally { setBusy(false) }
  }
  return <div className="stack">
    <Card title={t('Administrator session', 'Сеанс администратора')}><dl className="grid">
      <Fact label={t('Administrator', 'Администратор')}>{session.username}</Fact>
      <Fact label={t('Inactivity expiry (30 minutes)', 'Истечение при неактивности (30 минут)')}><When value={session.idle_expires_at}/></Fact>
      <Fact label={t('Absolute expiry (12 hours)', 'Максимальный срок (12 часов)')}><When value={session.expires_at}/></Fact>
    </dl>
      {error && <ErrorNotice error={error.safe}/>}
      <div className="actions"><Link className="button" to="/account/password">{t('Change password', 'Изменить пароль')}</Link>
        <button disabled={busy} onClick={() => void logout()}>{t('Sign out', 'Выйти')}</button></div>
    </Card><LocalRecovery/>
  </div>
}
