import { useEffect, useRef, useState, type FormEvent } from 'react'
import { isId, isRecord, type DhcpStatus, type HostPreparation, type HostPreparationChange } from './contract'
import { useCommand, useControl } from './control'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Dialog, ErrorNotice, Fact, When } from './ui'

export function preparingHost(host?: HostPreparation) {
  return !!host && ['QUEUED', 'APPLYING', 'AWAITING_CONFIRMATION', 'ROLLING_BACK', 'VERIFYING_RECOVERY'].includes(host.state)
}

export function DhcpHost({ data, fresh, retry, external = false }: { external?: boolean; data: DhcpStatus; fresh: boolean; retry: () => void }) {
  const { t } = useLocale()
  const label = useLabels()
  const { ready, status, reason } = useControl()
  const prepare = useCommand()
  const apply = useCommand()
  const [closed, setClosed] = useState<string>()
  const [routerRestored, setRouterRestored] = useState(false)
  const host = data.host_preparation
  const pending = preparingHost(host)
  const refresh = useRef(retry)
  refresh.current = retry
  useEffect(() => {
    if (!pending) return
    const timer = setInterval(() => refresh.current(), 3000)
    return () => clearInterval(timer)
  }, [pending])
  if (!host?.available && !pending && host?.state !== 'COMMITTED') return null
  if (!host) return null

  const blocked = reason('network.prepare') ?? reason('network.apply')
  const busy = blocked ? label(blocked) : !ready || !fresh || data.revision !== status?.revision ? label('STALE') :
    prepare.busy || apply.busy || status?.pending_operation_id ? label('PENDING') :
    prepare.uncertain || apply.uncertain ? label('OUTCOME_UNKNOWN') : undefined
  const disabled = data.enabled || data.active
  const unavailable = disabled ? t('Stop Kvazar DHCPv4 first.', 'Сначала остановите DHCPv4 Kvazar.') : busy
  const plan = prepare.operation?.state === 'SUCCEEDED' ? prepare.operation.result : undefined
  const review = isRecord(plan) && isId(plan.plan_id) && plan.plan_id !== closed && isId(plan.expected_revision) &&
    typeof plan.expires_at === 'string' && isRecord(plan.change) && plan.change.kind === 'DHCPV4_HOST' ? plan : undefined
  const change = review?.change as HostPreparationChange | undefined
  const names = {
    IDLE: t('Ready to review', 'Можно проверить план'), QUEUED: t('Queued', 'В очереди'),
    APPLYING: t('Applying static IPv4', 'Применяется статический IPv4'), AWAITING_CONFIRMATION: t('Verified, awaiting confirmation', 'Проверено, требуется подтверждение'),
    COMMITTED: t('Static IPv4 confirmed', 'Статический IPv4 подтверждён'), ROLLING_BACK: t('Restoring previous Netplan configuration', 'Восстанавливается прежняя конфигурация Netplan'),
    VERIFYING_RECOVERY: t('Netplan configuration restored. Waiting for the DHCPv4 lease, route and link DNS.', 'Конфигурация Netplan восстановлена. Ожидается аренда DHCPv4, маршрут и DNS интерфейса.'),
    ROLLED_BACK: t('Previous network restored', 'Прежняя сеть восстановлена'), FAILED: t('Preparation failed', 'Подготовка не удалась'),
  }
  function planChange(change: HostPreparationChange) {
    if (unavailable) return
    void prepare.send({ path: '/network/settings/plans', method: 'POST', body: { expected_revision: data.revision, change } })
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!host?.proposed) return
    const form = new FormData(event.currentTarget)
    const field = (name: string) => String(form.get(name) ?? '').trim()
    const values = {
      interface: host.proposed.interface, address: host.proposed.address, prefix: Number(field('prefix')), gateway: field('gateway'),
      dns: field('dns').split(',').map((item) => item.trim()).filter(Boolean),
    }
    planChange(external ? { kind: 'DHCPV4_HOST', action: 'PREPARE', provider: 'EXTERNAL', values }
      : { kind: 'DHCPV4_HOST', action: 'PREPARE', values: { ...values, pool_start: field('pool_start'), pool_end: field('pool_end') } })
  }
  return <section className="stack">
    <h3>{t('Prepare the host IPv4 address', 'Подготовка IPv4 хоста')}</h3>
    <p role="status">{names[host.state]} {host.expires_at && <When value={new Date(host.expires_at * 1000).toISOString()}/>}</p>
    {host.error && <ErrorNotice error={{ code: 'VALIDATION_FAILED', details: { reason_code: host.error } }}/>}
    {host.current && <dl className="grid">
      <Fact label={t('LAN interface', 'LAN-интерфейс')}><code>{host.current.interface}</code></Fact>
      <Fact label={t('Current IPv4', 'Текущий IPv4')}><code>{host.current.address}/{host.current.prefix}</code></Fact>
      <Fact label={t('Upstream gateway', 'Вышестоящий шлюз')}><code>{host.current.gateway}</code></Fact>
      <Fact label={t('Host DNS', 'DNS хоста')}><code>{host.current.dns.join(', ')}</code></Fact>
    </dl>}
    {host.current?.dynamic && host.proposed && !pending && host.state !== 'COMMITTED' && <>
      <p>{external ? t('Keep router DHCP enabled. Reserve this IPv4 and enter the actual upstream router and independent host DNS.', 'Оставьте DHCP роутера включённым. Закрепите этот IPv4 и укажите настоящий адрес роутера и независимый DNS хоста.') : t('Keep router DHCP enabled for this step. Reserve the current host address on the router so it cannot be reassigned. Review the proposed pool against static addresses and current leases.',
        'На этом шаге DHCP роутера должен работать. Закрепите текущий адрес хоста на роутере, чтобы его не выдали другому устройству. Сверьте предложенный пул со статическими адресами и действующими арендами.')}</p>
      <form className="stack" key={JSON.stringify(host.proposed)} onSubmit={submit}>
        <p>{t('The panel stays on the current IPv4 address. The selected interface comes from the current LAN route.', 'Панель остаётся на текущем IPv4. Интерфейс определяется по действующему маршруту LAN.')}</p>
        <div className="grid">
          <label>{t('IPv4 prefix length', 'Длина префикса IPv4')}<input name="prefix" readOnly={external} type="number" min="8" max="29" defaultValue={host.proposed.prefix} required/></label>
          <label>{t('Upstream gateway', 'Вышестоящий шлюз')}<input name="gateway" defaultValue={host.proposed.gateway} maxLength={15} required/></label>
          <label>{t('Host DNS IPv4, comma separated', 'DNS IPv4 хоста через запятую')}<input name="dns" defaultValue={host.proposed.dns.join(', ')} maxLength={51} required/></label>
          {!external && <><label>{t('Proposed pool start', 'Начало предлагаемого пула')}<input name="pool_start" defaultValue={host.proposed.pool_start} maxLength={15} required/></label>
          <label>{t('Proposed pool end', 'Конец предлагаемого пула')}<input name="pool_end" defaultValue={host.proposed.pool_end} maxLength={15} required/></label></>}
        </div>
        <div><button disabled={!!unavailable}>{t('Check host IPv4 plan', 'Проверить план IPv4 хоста')}</button></div>
        {unavailable && <small>{unavailable}</small>}
      </form>
    </>}
    {pending && <p>{t('Keep router DHCP enabled. If the panel disconnects, try reopening this LAN URL. An unconfirmed change is rolled back automatically, including after a reboot.',
      'Оставьте DHCP роутера включённым. При потере связи снова откройте этот LAN-адрес. Неподтверждённое изменение откатится автоматически, в том числе после перезагрузки.')}</p>}
    {host.state === 'AWAITING_CONFIRMATION' && <Action reason={unavailable} onClick={() => planChange({ kind: 'DHCPV4_HOST', action: 'COMMIT' })}>
      {t('Review and keep verified IPv4', 'Проверить и сохранить статический IPv4')}</Action>}
    {host.state === 'COMMITTED' && <>
      <p>{t('To restore the previous host configuration, stop Kvazar DHCPv4, restore router DHCPv4 and verify a router lease on a test client. Restore the host configuration last.',
        'Для возврата прежней сети остановите DHCPv4 Kvazar, восстановите DHCPv4 роутера и проверьте аренду на тестовом устройстве. Восстановите настройки хоста в последнюю очередь.')}</p>
      <label className="check"><input type="checkbox" checked={routerRestored} disabled={disabled} onChange={(event) => setRouterRestored(event.target.checked)}/>
        {t('Router DHCPv4 and the original router and DNS options are restored. A test lease works.', 'DHCPv4 роутера и исходные настройки шлюза и DNS восстановлены. Тестовая аренда работает.')}</label>
      <Action reason={unavailable ?? (!routerRestored ? t('Confirm router DHCP recovery first.', 'Сначала подтвердите восстановление DHCP роутера.') : undefined)}
        onClick={() => planChange({ kind: 'DHCPV4_HOST', action: 'RESTORE', router_dhcp_restored: true })}>{t('Review restoration of host DHCP', 'Проверить возврат хоста на DHCP')}</Action>
    </>}
    <CommandResult command={prepare}/><CommandResult command={apply}/>
    {review && change && <Dialog title={t('Review host IPv4 change', 'Проверить изменение IPv4 хоста')} onCancel={() => setClosed(String(review.plan_id))}>
      {change.action === 'PREPARE' ? <>
        <p>{change.provider === 'EXTERNAL' ? t('Keep router DHCP enabled. Confirm the new host settings within three minutes or they will roll back. Kvazar DHCP stays off.', 'Не отключайте DHCP роутера. Подтвердите новые настройки хоста за три минуты, иначе они отменятся. DHCP Kvazar останется выключенным.') : t('Kvazar will prepare dnsmasq-base, arm rollback and apply static IPv4. Reopen this panel and explicitly confirm the result within three minutes of application.',
          'Kvazar подготовит dnsmasq-base, включит автоматический откат и применит статический IPv4. Снова откройте панель и явно подтвердите результат в течение трёх минут после применения.')}</p>
        <dl className="grid">
          <Fact label={t('Static IPv4', 'Статический IPv4')}><code>{change.values.interface} · {change.values.address}/{change.values.prefix}</code></Fact>
          <Fact label={t('Upstream gateway', 'Вышестоящий шлюз')}><code>{change.values.gateway}</code></Fact>
          <Fact label={t('Host DNS', 'DNS хоста')}><code>{change.values.dns.join(', ')}</code></Fact>
          {change.provider !== 'EXTERNAL' && <Fact label={t('Proposed DHCP pool', 'Предложенный пул DHCP')}><code>{change.values.pool_start} – {change.values.pool_end}</code></Fact>}
        </dl>
      </> : <p>{change.action === 'COMMIT' ? external ? t('Keep the verified static IPv4 across reboots and leave router DHCP enabled.', 'Сохранить проверенный статический IPv4 после перезагрузки и оставить DHCP роутера включённым.') : t('Keep the verified static IPv4 across reboots. Router DHCP can then be turned off manually before starting Kvazar DHCP.',
        'Сохранить проверенный статический IPv4 после перезагрузки. Затем можно вручную отключить DHCP роутера перед запуском DHCP Kvazar.') :
        t('Remove the Kvazar Netplan overlay and return the host to router DHCP.', 'Удалить файл Kvazar Netplan и вернуть хост на DHCP роутера.')}</p>}
      <Action className="primary" reason={unavailable ?? (review.expected_revision !== data.revision ? label('REVISION_CONFLICT') :
        Date.now() >= Date.parse(String(review.expires_at)) ? label('PLAN_EXPIRED') : undefined)} onClick={() => {
        setClosed(String(review.plan_id))
        void apply.send({ path: '/network/settings/apply', method: 'POST', body: { plan_id: review.plan_id, expected_revision: review.expected_revision, confirm: true } })
      }}>{t('Confirm host change', 'Подтвердить изменение хоста')}</Action>
    </Dialog>}
  </section>
}
