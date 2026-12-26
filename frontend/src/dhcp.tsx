import { useEffect, useState, type FormEvent } from 'react'
import { isId, isRecord, type DhcpChange, type DhcpSettings, type DhcpStatus, type LanGateway } from './contract'
import { useCommand, useControl, useResource } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Card, Dialog, ErrorNotice, Evidence, Fact, Loading, When } from './ui'
import { validDhcpSettings } from './dhcp-settings'
import { DhcpHost, preparingHost } from './dhcp-host'

type Plan = { plan_id: string; expected_revision: string; expires_at: string; change: { action: DhcpChange['action']; settings?: DhcpSettings } }

function parsePlan(value: unknown): Plan | null {
  if (!isRecord(value) || !isId(value.plan_id) || !isId(value.expected_revision) || typeof value.expires_at !== 'string' ||
    !Number.isFinite(Date.parse(value.expires_at)) || !isRecord(value.change) || value.change.kind !== 'DHCPV4' ||
    !['CONFIGURE', 'ENABLE', 'DISABLE'].includes(String(value.change.action))) return null
  if (value.change.action !== 'DISABLE') {
    const config = value.change.settings
    if (!isRecord(config) || !['interface', 'start', 'end'].every((name) => typeof config[name] === 'string') ||
      !Array.isArray(config.dns) || !config.dns.every((entry) => typeof entry === 'string') ||
      typeof config.lease_seconds !== 'number' || !isRecord(config.reservations) ||
      !Object.values(config.reservations).every((entry) => typeof entry === 'string')) return null
  }
  return value as Plan
}

export function useDhcpStatus() {
  const { reason } = useControl()
  return useResource(reason('dhcpv4.get') ? null : 'dhcpv4', (read, signal) => read<DhcpStatus>('/network/dhcpv4', signal))
}

export function DhcpLeases({ lan, resource }: { lan?: LanGateway; resource: ReturnType<typeof useDhcpStatus> }) {
  const { t } = useLocale()
  const { ready, status, reason } = useControl()
  const label = useLabels()
  const data = resource.data
  const available = !reason('dhcpv4.get')
  return <Card title={t('Active leases', 'Активные аренды')}>
    {resource.loading && !data && <Loading/>}
    {resource.error && <ErrorNotice error={resource.error.safe} retry={resource.retry}/>}
    {data && (!ready || !resource.fresh || data.revision !== status?.revision) &&
      <p className="muted" role="status">{resource.loading ? t('Refreshing leases…', 'Обновляем аренды…') : label('STALE')}</p>}
    {data?.active && lan && <p>{t('Renew a lease on a test client. Confirm its address in Active leases and verify that the client’s default gateway is', 'Обновите аренду на тестовом устройстве. Найдите его адрес в активных арендах и убедитесь, что шлюз по умолчанию')} <code>{lan.gateway_ipv4}</code>.</p>}
    {data && (data.active || data.enabled ? <Evidence observation={data.leases}>{(leases) => leases.length ? <ul className="plain-list lease-list">
      {leases.map((lease) => <li key={`${lease.mac}/${lease.ipv4}`}>
        {lease.hostname && <strong>{lease.hostname}</strong>}
        <code>{lease.ipv4} · {lease.mac}</code><small><When value={new Date(lease.expires_at_unix * 1000).toISOString()}/></small>
      </li>)}
    </ul> : t('No active leases reported', 'Активных аренд нет')}</Evidence>
      : <p className="muted">{t('Kvazar DHCP is off. Check leases on the server that assigns addresses.', 'DHCP Kvazar выключен. Проверьте аренды на сервере, который выдаёт адреса.')}</p>)}
    {data?.leases_truncated && <small>{t('Showing the first 256 leases.', 'Показаны первые 256 аренд.')}</small>}
    {!data && !available && <p className="muted">{t('Lease data is unavailable from Kvazar.', 'Данные об арендах недоступны в Kvazar.')}</p>}
    {available && <div><button aria-disabled={resource.loading} onClick={() => { if (!resource.loading) resource.retry() }}>{t('Refresh leases', 'Обновить аренды')}</button></div>}
  </Card>
}

export function DhcpSetup({ lan, showEditor, interceptionVerified, resource }: {
  lan?: LanGateway; showEditor: boolean; interceptionVerified: boolean; resource: ReturnType<typeof useDhcpStatus>
}) {
  const { t } = useLocale()
  const label = useLabels()
  const { ready, status, reason } = useControl()
  const prepare = useCommand()
  const apply = useCommand()
  const [closed, setClosed] = useState<string>()
  const [expired, setExpired] = useState(false)
  const [routerOff, setRouterOff] = useState(false)
  const data = resource.data
  const hasState = data?.enabled || data?.active
  const plan = prepare.operation?.state === 'SUCCEEDED' ? parsePlan(prepare.operation.result) : null
  useEffect(() => {
    if (!plan || plan.plan_id === closed) return
    const timer = setTimeout(() => { setClosed(plan.plan_id); setExpired(true) }, Math.max(0, Date.parse(plan.expires_at) - Date.now()))
    return () => clearTimeout(timer)
  }, [plan?.plan_id, plan?.expires_at, closed])
  if (!showEditor && !hasState && !apply.id && !prepare.id) return null
  const unavailable = reason('network.dhcpv4') ?? reason('network.prepare') ?? reason('network.apply')
  const blocked = unavailable ? label(unavailable) : !ready || !resource.fresh || data?.revision !== status?.revision ? label('STALE') :
    prepare.busy || apply.busy || status?.pending_operation_id ? label('PENDING') : prepare.uncertain || apply.uncertain ? label('OUTCOME_UNKNOWN') : undefined
  const host = data?.host_preparation
  const localDnsUnavailable = lan && data?.configuration?.dns.includes(lan.gateway_ipv4) &&
    (lan.dns_listener?.state !== 'AVAILABLE' || lan.dns_listener.value?.address !== lan.gateway_ipv4 || lan.dns_listener.value.port !== 53)
  const activationBlocked = preparingHost(host) || (host?.available && host.current?.dynamic !== false) ?
    t('Confirm a static IPv4 address on the host before disabling router DHCP.', 'Подтвердите статический IPv4 хоста перед отключением DHCP роутера.') :
    localDnsUnavailable ? label('DHCPV4_LAN_DNS_UNAVAILABLE') :
    !interceptionVerified ? t('Verify LAN forwarding and start the VPN before enabling DHCP.', 'Подтвердите пересылку LAN и запустите VPN перед включением DHCP.') : undefined
  function start(change: DhcpChange) {
    if (!data || blocked || (change.action === 'ENABLE' && activationBlocked)) return
    setExpired(false)
    if (change.action === 'ENABLE') setRouterOff(false)
    void prepare.send({ path: '/network/settings/plans', method: 'POST', body: { expected_revision: data.revision, change } })
  }
  return <Card title={t('Kvazar DHCPv4', 'DHCPv4 Kvazar')}>
    <p>{t('Optional service. Kvazar DHCPv4 is off by default.', 'Дополнительная служба. По умолчанию DHCPv4 Kvazar выключен.')}</p>
    {!data && resource.loading && <Loading/>}
    {resource.error && <ErrorNotice error={resource.error.safe} retry={resource.retry}/>}
    {!lan && <p>{t('Activate and test LAN GATEWAY before setting up DHCP.', 'Сначала активируйте и проверьте LAN GATEWAY.')}</p>}
    {data && <>
      <dl className="pair">
        <Fact label={t('Configured to start', 'Настроен на запуск')}>{label(data.enabled ? 'ENABLED' : 'DISABLED')}</Fact>
        <Fact label={t('Service', 'Служба')}>{label(data.active ? 'READY' : 'STOPPED')}</Fact>
      </dl>
      {data.enabled !== data.active && <p className="notice warn" role="status">{data.enabled && localDnsUnavailable ?
        label('DHCPV4_LAN_DNS_UNAVAILABLE') : t('The saved DHCP intent and observed service differ. Review Diagnostics or stop the service before restoring router DHCP.', 'Сохранённое состояние DHCP расходится с состоянием службы. Проверьте диагностику или остановите службу перед восстановлением DHCP роутера.')}</p>}
      {showEditor && <DhcpHost data={data} fresh={resource.fresh} retry={resource.retry}/>}
      {!data.package_available && !host?.current?.dynamic && !preparingHost(host) &&
        <ErrorNotice error={{ code: 'CAPABILITY_UNAVAILABLE', details: { reason_code: 'DHCPV4_PACKAGE_REQUIRED' } }}/>}
      {lan && !hasState && <DhcpForm key={JSON.stringify([lan.interface, data.configuration, host?.state === 'COMMITTED' && host.values])}
        lan={lan} settings={data.configuration} pool={host?.state === 'COMMITTED' && host.values && 'pool_start' in host.values ? host.values : null}
        blocked={blocked} onSave={(settings) => start({ kind: 'DHCPV4', action: 'CONFIGURE', settings })}/>}
      {data.configuration && <>
        {hasState && <dl className="grid">
          <Fact label={t('LAN interface', 'LAN-интерфейс')}><code>{data.configuration.interface}</code></Fact>
          <Fact label={t('Pool', 'Пул')}><code>{data.configuration.start} – {data.configuration.end}</code></Fact>
          <Fact label="DNS"><code>{data.configuration.dns.join(', ')}</code></Fact>
          <Fact label={t('Lease (seconds)', 'Аренда (секунды)')}>{data.configuration.lease_seconds}</Fact>
          <Fact label={t('Reservations', 'Резервации')}>{Object.entries(data.configuration.reservations).map(([mac, ip]) => <div key={mac}><code>{mac} · {ip}</code></div>)}</Fact>
        </dl>}
        {!hasState && activationBlocked && <p role="status">{activationBlocked}</p>}
        {!hasState && !activationBlocked && <><p>{t('After the client trial passes, save the current router settings. Make sure the new pool avoids static addresses and existing leases. Disable router DHCPv4 on this LAN, then run the conflict check.',
          'После проверки клиентов сохраните текущие настройки роутера. Убедитесь, что новый пул не пересекается со статическими адресами и действующими арендами. Отключите DHCPv4 роутера в этой LAN и запустите проверку конфликтов.')}</p>
        <p>{t('If you cancel or the check fails, verify that Kvazar DHCP is stopped, then restore router DHCP and renew the test lease.',
          'Если вы отменили переход или проверка завершилась ошибкой, убедитесь, что DHCP Kvazar остановлен. Затем восстановите DHCP роутера и обновите тестовую аренду.')}</p>
        <label className="check"><input type="checkbox" checked={routerOff} onChange={(event) => setRouterOff(event.target.checked)}/>
          {t('I disabled the router DHCPv4 server on this LAN.', 'Я отключил DHCPv4 роутера в этой LAN.')}</label>
        <Action reason={blocked ?? activationBlocked ?? (!data.package_available ? label('DHCPV4_PACKAGE_REQUIRED') : !routerOff ? label('CONFIRM_ROUTER_DHCP_DISABLED') : undefined)}
          onClick={() => start({ kind: 'DHCPV4', action: 'ENABLE', router_dhcp_disabled: true })}>{t('Check for conflicts and review enable', 'Проверить конфликты и подготовить включение')}</Action></>}
      </>}
      {hasState && <div id="dhcp-rollback" className="stack">
        <h3>{t('DHCP recovery', 'Восстановление DHCP')}</h3>
        <p>{t('To edit the configuration or return DHCP to the router, stop Kvazar DHCP first. Restore and verify router leases before removing LAN GATEWAY.',
          'Для изменения настроек или возврата DHCP на роутер сначала остановите DHCP Kvazar. Перед снятием LAN GATEWAY восстановите и проверьте аренды роутера.')}</p>
        <Action className="outline-danger" reason={blocked} onClick={() => start({ kind: 'DHCPV4', action: 'DISABLE' })}>{t('Review DHCP rollback', 'Проверить откат DHCP')}</Action>
      </div>}
      {!hasState && resource.fresh && apply.operation?.state === 'SUCCEEDED' && plan?.change.action === 'DISABLE' &&
        <p role="status">{t('Restore DHCP on the router, renew clients, and verify their upstream gateway.', 'Восстановите DHCP на роутере, обновите аренды клиентов и проверьте обычный шлюз.')}</p>}
    </>}
    <CommandResult command={prepare}/><CommandResult command={apply}/>
    {prepare.operation?.state === 'SUCCEEDED' && !plan && <ErrorNotice error={{ code: 'INVALID_RESPONSE' }}/>}
    {expired && <ErrorNotice error={{ code: 'PLAN_EXPIRED' }}/>}
    {plan && closed !== plan.plan_id && <Dialog title={t('Review DHCPv4 change', 'Проверить изменение DHCPv4')} onCancel={() => setClosed(plan.plan_id)}>
      <p>{plan.change.action === 'ENABLE' ? t('Kvazar will check again for competing DHCP servers and then begin serving leases.', 'Kvazar повторно проверит наличие других DHCP-серверов, затем начнёт выдавать аренды.') :
        plan.change.action === 'DISABLE' ? t('After Kvazar stops DHCP, restore DHCP on the router and renew the affected clients.', 'После остановки DHCP Kvazar восстановите DHCP на роутере и обновите аренды клиентов.') : t('Save this configuration with DHCP service stopped.', 'Сохранить настройки при выключенном DHCP.')}</p>
      {plan.change.settings && <dl className="grid">
        <Fact label={t('Interface', 'Интерфейс')}><code>{plan.change.settings.interface}</code></Fact>
        <Fact label={t('Pool', 'Пул')}><code>{plan.change.settings.start} – {plan.change.settings.end}</code></Fact>
        <Fact label="DNS"><code>{plan.change.settings.dns.join(', ')}</code></Fact>
        <Fact label={t('Lease (seconds)', 'Аренда (секунды)')}>{plan.change.settings.lease_seconds}</Fact>
        <Fact label={t('Reservations', 'Резервации')}>{Object.entries(plan.change.settings.reservations).map(([mac, ip]) => <div key={mac}><code>{mac} · {ip}</code></div>)}</Fact>
      </dl>}
      <Action className="primary" reason={blocked ?? (plan.change.action === 'ENABLE' ? activationBlocked : undefined) ?? (plan.expected_revision !== data?.revision ? label('REVISION_CONFLICT') : undefined)} onClick={() => {
        if (Date.now() >= Date.parse(plan.expires_at)) { setClosed(plan.plan_id); setExpired(true); return }
        setClosed(plan.plan_id)
        if (plan.change.action === 'ENABLE') setRouterOff(false)
        void apply.send({ path: '/network/settings/apply', method: 'POST', body: { plan_id: plan.plan_id, expected_revision: plan.expected_revision, confirm: true } })
      }}>{t('Confirm change', 'Подтвердить изменение')}</Action>
    </Dialog>}
  </Card>
}

function DhcpForm({ lan, settings, pool, blocked, onSave }: { lan: LanGateway; settings: DhcpSettings | null;
  pool?: { pool_start: string; pool_end: string } | null; blocked?: string; onSave: (settings: DhcpSettings) => void }) {
  const { t } = useLocale()
  const [start, setStart] = useState(settings?.start ?? pool?.pool_start ?? '')
  const [end, setEnd] = useState(settings?.end ?? pool?.pool_end ?? '')
  const [dns, setDns] = useState(settings?.dns.join(', ') ?? '')
  const [duration, setDuration] = useState(String(settings?.lease_seconds ?? 3600))
  const [reservations, setReservations] = useState(Object.entries(settings?.reservations ?? {}).map(([mac, ip]) => `${mac}=${ip}`).join('\n'))
  const [error, setError] = useState(false)
  function submit(event: FormEvent) {
    event.preventDefault()
    if (blocked) return
    const parsed: Record<string, string> = {}
    for (const row of reservations.trim().split('\n').filter(Boolean)) {
      const match = /^((?:[\da-f]{2}:){5}[\da-f]{2})\s*=\s*(\d{1,3}(?:\.\d{1,3}){3})$/i.exec(row.trim())
      if (!match || match[1].toLowerCase() in parsed) { setError(true); return }
      parsed[match[1].toLowerCase()] = match[2]
    }
    const config = { interface: lan.interface, start: start.trim(), end: end.trim(), dns: dns.split(',').map((item) => item.trim()).filter(Boolean), lease_seconds: +duration, reservations: parsed }
    if (!validDhcpSettings(config, lan)) { setError(true); return }
    setError(false); onSave(config)
  }
  return <form className="stack" onSubmit={submit}>
    <Fact label={t('LAN interface', 'LAN-интерфейс')}><code>{lan.interface} · {lan.subnet}</code></Fact>
    <div className="pair">
      <label>{t('Pool start', 'Начало пула')}<input value={start} onChange={(e) => setStart(e.target.value)} required maxLength={15}/></label>
      <label>{t('Pool end', 'Конец пула')}<input value={end} onChange={(e) => setEnd(e.target.value)} required maxLength={15}/></label>
      <label>{t('DNS IPv4, comma separated', 'DNS IPv4 через запятую')}<input value={dns} onChange={(e) => setDns(e.target.value)} required maxLength={51}/></label>
      <label>{t('Lease (seconds)', 'Аренда (секунды)')}<input type="number" min="120" max="604800" value={duration} onChange={(e) => setDuration(e.target.value)} required/></label>
    </div>
    <label>{t('Reservations, one MAC=IPv4 per line', 'Резервации, по одной записи MAC=IPv4 на строку')}<textarea value={reservations} onChange={(e) => setReservations(e.target.value)} rows={3} maxLength={12288}/></label>
    {error && <ErrorNotice error={{ code: 'VALIDATION_FAILED', details: { reason_code: 'DHCPV4_INVALID_CONFIGURATION' } }}/>}
    <div><button disabled={!!blocked}>{t('Validate and review configuration', 'Проверить конфигурацию')}</button></div>
    {blocked && <small>{blocked}</small>}
  </form>
}
