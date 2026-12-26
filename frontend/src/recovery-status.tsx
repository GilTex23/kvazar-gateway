import type { Incident, RecoveryStatus } from './contract'
import { useLocale } from './locale'
import { Card, Fact, When } from './ui'

function Interruption({ entry }: { entry: Incident }) {
  const { t } = useLocale()
  const labels = {
    WAIT_NETWORK: t('Waiting for network', 'Ожидание сети'),
    BACKOFF: t('Waiting to retry', 'Ожидание повторной попытки'),
    NEEDS_OPERATOR: t('Check the gateway', 'Проверьте шлюз'),
    VERIFYING: t('Checking readiness', 'Проверка готовности'),
    READY: t('Ready', 'Готово'), IDLE: t('Idle', 'Остановлено'),
  }
  const reasons: Record<string, string> = {
    NO_CARRIER: t('Ethernet link down', 'Нет сигнала Ethernet'),
    NO_ROUTE: t('No upstream route', 'Нет маршрута до роутера'),
    NO_ADDRESS: t('No host IPv4', 'Нет IPv4 хоста'),
    HOST_DNS_UNAVAILABLE: t('Host DNS unavailable', 'Недоступен DNS хоста'),
    XRAY_INACTIVE: t('Xray exited', 'Процесс Xray завершился'),
    XRAY_START_FAILED: t('Xray failed to start', 'Ошибка запуска Xray'),
    LISTENER_UNREADY: t('Listener unavailable', 'Порт сервиса недоступен'),
    RETRY_LIMIT: t('Restart limit reached', 'Достигнут лимит перезапусков'),
    GUARD_UNVERIFIED: t('Protection unverified', 'Защита не подтверждена'),
    DHCP_CONFLICT: t('Another DHCP server detected', 'Обнаружен другой DHCP-сервер'),
    PREFLIGHT_REJECTED: t('Check host and profile settings', 'Проверьте настройки хоста и профиля'),
    MAINTENANCE: t('Waiting for network maintenance', 'Идёт настройка сети'),
    LAN_DNS_UNREADY: t('Local DNS check failed', 'Локальный DNS не отвечает'),
    EARLY_EXIT: t('Xray stopped during startup', 'Xray остановился при запуске'),
    INTERCEPTION_LOST: t('Interception lost', 'Перехват трафика прерван'),
    READINESS_FAILED: t('Readiness check failed', 'Сервис не прошёл проверку готовности'),
    ACTIVATION_REJECTED: t('Activation rejected', 'Запуск отклонён'),
    SCHEDULED_RESTART: t('Scheduled restart', 'Плановый перезапуск'),
    SUBSCRIPTION_RELOAD: t('Subscription refresh', 'Обновление подписки'),
    FORWARDING_UNVERIFIED: t('Check LAN forwarding', 'Проверьте пересылку пакетов в LAN'),
    FORWARDING_INACTIVE: t('LAN forwarding stopped', 'Пересылка пакетов в LAN остановлена'),
    DHCP_DISABLED: t('DHCP service disabled', 'Служба DHCP отключена'),
    DHCP_INACTIVE: t('DHCP service stopped', 'Служба DHCP остановлена'),
    DHCP_WAIT_NETWORK: t('Waiting for LAN and DNS', 'Ожидание сети и DNS'),
    DHCP_UNVERIFIED: t('Check DHCP service and port', 'Проверьте службу и порт DHCP'),
    DHCP_START_FAILED: t('DHCP failed to start', 'Ошибка запуска DHCP'),
    APPROVAL_FAILED: t('Profile approval required', 'Требуется проверка профиля'),
  }
  if (!entry.interrupted_at) return null
  return <section className="stack-small">
    <strong>{entry.component === 'XRAY' ? 'Xray' : entry.component === 'FORWARDING' ? 'LAN' : 'DHCP'} · {entry.outcome === 'RECOVERED'
      ? t('Recovered', 'Восстановлено') : labels[entry.phase]}</strong>
    <dl className="grid">
      <Fact label={t('Interruption', 'Начало сбоя')}><When value={entry.interrupted_at}/></Fact>
      <Fact label={t('Reason', 'Причина')}>{entry.reason ? reasons[entry.reason] ?? entry.reason : '—'}</Fact>
      <Fact label={t('Attempts', 'Попытки')}>{entry.attempts}</Fact>
      {entry.next_retry_at && <Fact label={t('Next attempt', 'Следующая попытка')}><When value={entry.next_retry_at}/></Fact>}
      {entry.recovered_at && <Fact label={t('Recovered at', 'Время восстановления')}><When value={entry.recovered_at}/></Fact>}
    </dl>
  </section>
}

export function RecoverySummary({ value, fresh }: { value: RecoveryStatus; fresh: boolean }) {
  const { t } = useLocale()
  const states: Record<string, string> = {
    READY: t('Ready', 'Готово'), UNKNOWN: t('No recent data', 'Нет свежих данных'),
    RUNNING: t('Checking', 'Идёт проверка'), DEGRADED: t('Overdue', 'Проверка просрочена'),
    DISABLED: t('Timer disabled', 'Таймер отключён'), STALLED: t('Check stalled', 'Проверка зависла'),
    OVERDUE: t('Check missed', 'Проверка пропущена'), ACTIVE: t('Active', 'Активна'), INACTIVE: t('Inactive', 'Неактивна'),
  }
  const attention = value.controller === 'DEGRADED' || value.outcome === 'PENDING' || value.dhcp.outcome === 'PENDING' || value.forwarding?.outcome === 'PENDING'
  return <Card title={t('Automatic recovery', 'Автовосстановление')}>
    {(!fresh || value.controller === 'DEGRADED') && <p className="notice warn" role="status">{t('Checks are overdue or stale. Verify the native refresh timer on the host.', 'Данные устарели. Проверьте таймер обновления на хосте.')}</p>}
    <div className="stack" aria-live="polite">
      <Interruption entry={value}/><Interruption entry={value.dhcp}/>
      {value.forwarding && <Interruption entry={value.forwarding}/>}
      {attention && value.pause_requested && <p>{t('The requested VPN pause is preserved.', 'Запрошенная пауза VPN сохранена.')}</p>}
      <dl className="grid">
        <Fact label={t('Last completed check', 'Последняя завершённая проверка')}><When value={value.last_completion}/></Fact>
        <Fact label={t('Controller', 'Контроллер')}>{states[value.controller]}</Fact>
        <Fact label={t('Timer observer', 'Контроль таймера')}>{states[value.observer] ?? '—'}</Fact>
        <Fact label={t('Panel service', 'Служба панели')}>{states[value.panel_service] ?? '—'}</Fact>
      </dl>
    </div>
  </Card>
}
