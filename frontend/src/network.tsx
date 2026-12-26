import { useEffect, useState, type FormEvent } from 'react'
import { Link } from 'react-router-dom'
import { isId, isRecord, type Enrollment, type HostMode, type LanTarget, type ModePlan, type ModeTarget, type Network as NetworkSummary } from './contract'
import { useCommand, useControl, useResource } from './control'
import { DhcpLeases, DhcpSetup, useDhcpStatus } from './dhcp'
import { DhcpHost } from './dhcp-host'
import { Icon } from './icons'
import { useLabels, useLocale } from './locale'
import { LocalDns } from './local-dns'
import { CommandResult } from './operations'
import { HostFacts, Protection, RuntimeActions, Warnings } from './overview'
import { Action, Badge, Card, Dialog, ErrorNotice, Evidence, Fact, Loading, RecoveryLink, When } from './ui'

const directCopy = [
  'Stop the proxy and remove Kvazar’s interception and policy routing after cleanup is verified. Restore the enrolled client’s ordinary upstream route. A client still pointing at Kvazar may lose connectivity.',
  'Прокси остановится. Kvazar удалит свои правила перехвата и маршрутизации и проверит, что они сняты. Восстановите на клиенте обычный маршрут через вышестоящий роутер. Пока клиент направляет трафик через Kvazar, связь может пропасть.',
] as const
function modePlan(value: unknown): ModePlan | null {
  if (!isRecord(value) || !isId(value.plan_id) || !isId(value.expected_revision) || typeof value.expires_at !== 'string' ||
    !Number.isFinite(Date.parse(value.expires_at)) || !Array.isArray(value.warning_codes) || !isRecord(value.target) ||
    !['TEST', 'DIRECT', 'GATEWAY'].includes(String(value.target.target))) return null
  if (value.target.target === 'GATEWAY') {
    const enrollment = value.target.enrollment
    const lan = value.target.lan_gateway
    if (lan !== undefined ? enrollment !== undefined || !isRecord(lan) || typeof lan.interface !== 'string' || typeof lan.upstream_ipv4 !== 'string'
      : !isRecord(enrollment) || !['interface', 'client_ipv4', 'client_mac'].every((key) => typeof enrollment[key] === 'string')) return null
  }
  return value as ModePlan
}

export function Network() {
  const { t } = useLocale()
  const label = useLabels()
  const { status, ready, stopped, reason, operations } = useControl()
  const network = useResource('network', (read, signal) => read<NetworkSummary>('/network', signal))
  const dhcp = useDhcpStatus()
  const prepare = useCommand()
  const apply = useCommand()
  const [closedPlan, setClosedPlan] = useState<string>()
  const [expiredPlan, setExpiredPlan] = useState<string>()
  const [upstreamRestored, setUpstreamRestored] = useState(false)
  const [chosenDhcp, setChosenDhcp] = useState<'EXTERNAL' | 'KVAZAR'>()
  const [reviewTarget, setReviewTarget] = useState<HostMode>()
  const plan = prepare.operation?.state === 'SUCCEEDED' ? modePlan(prepare.operation.result) : null
  const data = network.data
  const lan = data?.lan_gateway
  const kvazarServing = !!(lan?.dhcpv4_configured || dhcp.data?.enabled || dhcp.data?.active)
  const hostPreparation = dhcp.data?.host_preparation
  const externalPlan = hostPreparation?.values && !('pool_start' in hostPreparation.values)
  const dhcpChoice = chosenDhcp ?? (kvazarServing || (hostPreparation && hostPreparation.state !== 'IDLE' && !externalPlan) ? 'KVAZAR' : 'EXTERNAL')
  const mode = status?.host.effective_mode
  const currentNetwork = ready && network.fresh && data?.revision === status?.revision
  const forwardingVerified = !!(currentNetwork && lan?.forwarding.state === 'AVAILABLE' && lan.forwarding.value === 'ENABLED')
  const interceptionVerified = forwardingVerified && status?.protection.state === 'AVAILABLE' && status.protection.value === 'INTERCEPTING'
  const dnsOption = interceptionVerified &&
    lan?.dns_listener?.state === 'AVAILABLE' && lan.dns_listener.value?.address === lan.gateway_ipv4 ? lan.gateway_ipv4 : undefined
  useEffect(() => setUpstreamRestored(false), [lan?.interface, lan?.gateway_ipv4, lan?.upstream_ipv4, kvazarServing, mode])
  const sharedReason = !ready || !network.fresh || data?.revision !== status?.revision ? label('STALE') : reason('mode.prepare') || reason('mode.set') ||
    (apply.uncertain || prepare.uncertain ? 'OUTCOME_UNKNOWN' : apply.busy || prepare.busy || status?.pending_operation_id ? 'PENDING' : undefined)
  const sendPlan = (target: ModeTarget) => {
    if (!data || sharedReason || (target.target === 'GATEWAY' && !stopped)) return
    setReviewTarget(target.target)
    setExpiredPlan(undefined)
    void prepare.send({ path: '/network/mode-plans', method: 'POST', body: { expected_revision: data.revision, ...target } })
  }
  const direct = operations.find(({ receipt }) => receipt?.operation === 'mode.set' && receipt.state === 'SUCCEEDED' &&
    isRecord(receipt.result) && receipt.result.effective_mode === 'DIRECT' && receipt.result.client_route_action === 'RESTORE_UPSTREAM')
  const enrolled = operations.find(({ receipt }) => receipt?.operation === 'mode.set' && receipt.state === 'SUCCEEDED' &&
    isRecord(receipt.result) && receipt.result.effective_mode === 'GATEWAY')
  const feedback = <><CommandResult command={prepare}/><CommandResult command={apply}/>
    {expiredPlan && <ErrorNotice error={{ code: 'PLAN_EXPIRED' }}/>}
    {prepare.operation?.state === 'SUCCEEDED' && !plan && <ErrorNotice error={{ code: 'INVALID_RESPONSE' }}/>}
    {apply.operation && ['FAILED', 'UNKNOWN'].includes(apply.operation.state) && <RecoveryLink/>}</>
  const observedDhcp = dhcp.data
  const currentDhcp = ready && dhcp.fresh && observedDhcp?.revision === status?.revision
  const hostPath = currentNetwork && data?.host_path?.state === 'AVAILABLE' ? data.host_path.value : null
  const canAdvertise = currentDhcp && !kvazarServing && interceptionVerified && hostPath?.cutover_allowed === true &&
    hostPath.source === 'STATIC' && hostPath.address === lan?.gateway_ipv4 && hostPath.gateway === lan?.upstream_ipv4
  const dhcpState = observedDhcp?.active ? t('Kvazar is assigning addresses', 'Kvazar выдаёт адреса')
    : observedDhcp?.enabled ? t('Kvazar DHCP is stopped', 'DHCP Kvazar остановлен')
      : observedDhcp ? t('Kvazar DHCP is off', 'DHCP Kvazar выключен') : label('UNOBSERVED')
  return <div className="stack">
    <p className="page-intro">{t('Check how devices reach the internet and manage their network settings.', 'Проверьте, как устройства выходят в интернет, и управляйте настройками сети.')}</p>
    <Card title={t('Network health', 'Состояние сети')} className="network-health">
      <dl className="health-list">
        <div><dt><Icon name="network"/>{t('Gateway', 'Шлюз')}</dt><dd>
          <Badge tone={ready && status?.host.phase === 'VERIFIED' ? 'good' : 'warn'}>{mode ?? label('UNOBSERVED')}</Badge>
          {status && (!ready || status.host.phase !== 'VERIFIED') && <small>{label(ready ? status.host.phase : 'STALE')}</small>}
          {lan && <code>{lan.gateway_ipv4}</code>}
          {lan && !currentNetwork && <small>{label('STALE')}</small>}
          {lan && <Evidence observation={lan.forwarding} time={false}>{(value) => <small>
            {value === 'ENABLED' ? t('IPv4 forwarding enabled', 'Пересылка IPv4 включена') : label(value)}</small>}</Evidence>}
        </dd></div>
        <div><dt><Icon name="layers"/>DNS</dt><dd>
          {lan?.dns_listener ? <Evidence observation={lan.dns_listener} time={false}>{(value) => <code>{value.address}:{value.port}</code>}</Evidence>
            : data ? <Evidence observation={data.dns_resolvers} time={false}>{(values) => values.length
              ? <code>{values.join(', ')}</code> : t('No host resolvers reported', 'Адреса DNS хоста не указаны')}</Evidence> : label('UNOBSERVED')}
          <small>{lan?.dns_listener ? t('LAN DNS listener', 'DNS-сервер для LAN') : t('Host DNS', 'DNS хоста')}</small>
          {data && !currentNetwork && <Badge tone="warn">{label('STALE')}</Badge>}
        </dd></div>
        <div><dt><Icon name="list"/>DHCP</dt><dd>
          <Badge tone={!observedDhcp ? '' : !currentDhcp || observedDhcp.active !== observedDhcp.enabled ? 'warn' : observedDhcp.active ? 'good' : ''}>
            {dhcpState}</Badge>
          {observedDhcp && !currentDhcp && <small>{label('STALE')}</small>}
        </dd></div>
      </dl>
    </Card>
    <LocalDns listening={currentNetwork && lan?.dns_listener?.state === 'AVAILABLE'}/>
    <nav className="task-links" aria-label={t('Network tasks', 'Задачи сети')}>
      <Link to="#network-activation"><Icon name="power"/>{t('Activation', 'Активация')}<Icon name="chevron"/></Link>
      <Link to="#network-leases"><Icon name="list"/>{t('Leases', 'Аренды')}<Icon name="chevron"/></Link>
      <Link to="#network-recovery"><Icon name="updates"/>{t('Recovery', 'Восстановление')}<Icon name="chevron"/></Link>
    </nav>
    {network.loading && !data && <Loading/>}
    {network.error && <ErrorNotice error={network.error.safe} retry={network.retry}/>}
    <div id="network-activation" className="stack">
      <div className="section-heading"><h2>{t('Gateway activation', 'Активация шлюза')}</h2></div>
      {data && mode !== 'GATEWAY' && <LanGatewayForm network={data}
        reason={sharedReason ? label(sharedReason) : reason('network.lan_gateway') ? label(reason('network.lan_gateway')!) : stopped ? undefined : label('RUNTIME_NOT_STOPPED')}
        onSubmit={(lan_gateway) => sendPlan({ target: 'GATEWAY', lan_gateway })}/>}
      {data && mode !== 'GATEWAY' && <EnrollmentForm network={data} reason={sharedReason ? label(sharedReason) : stopped ? undefined : label('RUNTIME_NOT_STOPPED')}
        onSubmit={(enrollment) => sendPlan({ target: 'GATEWAY', enrollment })}/>}
      {reviewTarget === 'GATEWAY' && feedback}
      {status && mode !== 'GATEWAY' && !stopped && <RuntimeActions onlyStop/>}
      {lan && <Card title={t('LAN activation and client check', 'Активация LAN и проверка устройств')}>
        <p className={interceptionVerified ? 'notice good' : 'notice warn'}>{interceptionVerified
          ? t('Forwarding and VPN interception are verified. Test the clients before changing DHCP.', 'Пересылка и перехват VPN подтверждены. Проверьте устройства перед изменением DHCP.')
          : t('Wait for verified forwarding and VPN interception before changing DHCP. Start the proxy if the guard is closed.', 'Дождитесь подтверждения пересылки и перехвата VPN перед изменением DHCP. Запустите прокси, если защита закрыта.')}</p>
        <p>{t('On two test devices, first set the IPv4 gateway to', 'Сначала укажите на двух тестовых устройствах шлюз IPv4')} <code>{lan.gateway_ipv4}</code>. {t('Check their default routes and actual egress, then verify DNS and IPv6.', 'Проверьте маршруты по умолчанию и фактический выход в интернет, затем DNS и IPv6.')}</p>
        <Link to="/devices">{t('Device policies', 'Политики устройств')}</Link>{status && <RuntimeActions/>}
      </Card>}
      {ready && mode === 'GATEWAY' && enrolled && status?.protection.state === 'AVAILABLE' && status.protection.value === 'GUARDED' &&
        <div className="notice good stack-small"><strong>{t('Guard verified. Start the proxy separately.', 'Защита подтверждена. Запустите прокси отдельно.')}</strong>
          <p>{lan ? t('Keep the existing DHCP settings until the two test devices pass.', 'Сохраните текущие настройки DHCP до успешной проверки двух устройств.') :
            t('During the planned outage, configure and test only the enrolled client’s IPv4 route through Kvazar.', 'Во время запланированного перерыва настройте и проверьте маршрут IPv4 через Kvazar только на зарегистрированном клиенте.')}</p>
          <Link to="/#proxy-controls">{t('Open runtime controls', 'Открыть управление прокси')}</Link></div>}
    </div>
    <Card title={t('Network setup', 'Мастер настройки сети')}>
      <label>{t('DHCPv4 provider', 'Кто выдаёт DHCPv4')}<select value={dhcpChoice} onChange={(event) => setChosenDhcp(event.target.value === 'KVAZAR' ? 'KVAZAR' : 'EXTERNAL')}>
        <option value="EXTERNAL">{t('Upstream router or existing server', 'Роутер или существующий сервер')}</option>
        <option value="KVAZAR">{t('Kvazar DHCPv4', 'DHCPv4 Kvazar')}</option></select></label>
      <ol className="steps">
        <li>{t('Review and apply a LAN GATEWAY plan, then start the VPN.', 'Проверьте и примените план LAN GATEWAY, затем запустите VPN.')}</li>
        <li>{t('Try two clients with the current DHCP service still running. Verify VPN egress, DIRECT, DNS and IPv6.', 'Проверьте два устройства при работающем DHCP. Проверьте выход через VPN и DIRECT, DNS и IPv6.')}</li>
        <li>{dhcpChoice === 'EXTERNAL' ? kvazarServing
          ? t('Stop Kvazar DHCPv4 before restoring the external DHCP server.', 'Остановите DHCPv4 Kvazar перед восстановлением внешнего DHCP-сервера.')
          : t('Keep the existing DHCP service and verify independent routing and DNS on the host.', 'Оставьте действующий DHCP-сервер и проверьте независимость маршрута и DNS хоста.')
          : t('Save the Kvazar configuration. Disable router DHCPv4, check for conflicts and confirm activation.', 'Сохраните конфигурацию Kvazar. Отключите DHCPv4 на роутере, проверьте конфликты и подтвердите включение.')}</li>
      </ol>
    </Card>
    <details className="card disclosure"><summary>{t('Interfaces and mode details', 'Интерфейсы и параметры режима')}</summary>
    <div className="pair technical-details">
      {status && <Card title={t('Operating mode', 'Режим работы')}><HostFacts status={status}/><Protection observation={status.protection}/></Card>}
      {data && <Card title={t('Host path', 'Сетевой путь хоста')}>
        <dl className="stack">
          <Fact label={t('Interfaces and subnets', 'Интерфейсы и подсети')}><Evidence observation={data.interfaces}>{(interfaces) => interfaces.length ?
            <ul className="plain-list">{interfaces.map((item) => <li key={item.name}><code>{item.name}</code> · {item.up ? t('Up', 'Активен') : t('Down', 'Неактивен')}
              {item.cidrs.length > 0 && <> · <code>{item.cidrs.join(', ')}</code></>}</li>)}</ul> : t('No interfaces reported', 'Интерфейсы не обнаружены')}</Evidence></Fact>
          <Fact label={t('Upstream', 'Вышестоящий роутер')}><Evidence observation={data.upstream}>{(value) => <code>{value.address} · {value.interface}</code>}</Evidence></Fact>
          <Fact label="DNS"><Evidence observation={data.dns_resolvers}>{(values) => values.length ? values.join(', ') : t('No resolvers reported', 'Резолверы не обнаружены')}</Evidence></Fact>
          {lan ? <Fact label={t('LAN GATEWAY address', 'Адрес LAN GATEWAY')}><code>{lan.gateway_ipv4} · {lan.interface}</code></Fact>
            : <Fact label={t('Enrolled client', 'Зарегистрированный клиент')}>{data.enrollment ? <EnrollmentFact client={data.enrollment}/> : t('No client enrolled', 'Клиент не зарегистрирован')}</Fact>}
          {lan && <Fact label={t('Scoped IPv4 forwarding', 'Пересылка IPv4 в LAN')}><Evidence observation={lan.forwarding}>{label}</Evidence></Fact>}
          {lan?.dns_listener && <Fact label={t('LAN DNS listener', 'DNS-сервер LAN')}><Evidence observation={lan.dns_listener}>{(value) => <code>{value.address}:{value.port} · UDP/TCP</code>}</Evidence></Fact>}
        </dl>
      </Card>}
    </div></details>
    {data && <Warnings codes={data.warning_codes}/>}
    {dhcpChoice === 'EXTERNAL' && <Card title={t('External DHCP / test clients', 'Внешний DHCP и тестовые устройства')}>
      {dhcp.error && <ErrorNotice error={dhcp.error.safe} retry={dhcp.retry}/>}
      {hostPath?.reasons.includes('SELF_GATEWAY') || hostPath?.reasons.includes('SELF_DNS') ?
        <p className="notice warn">{t('The host points to itself. Restore the original router and DNS settings on the DHCP server before renewing the host lease.', 'Хост указывает на себя. Перед продлением аренды хоста верните исходные адреса шлюза и DNS на DHCP-сервере.')}</p> : null}
      {!canAdvertise && !kvazarServing && <p role="status" className="notice warn">{t('Keep client DHCP settings unchanged until the host has a verified static address, upstream router, independent DNS and working interception.', 'Не меняйте DHCP клиентов, пока не проверены статический адрес хоста, вышестоящий роутер, независимый DNS и перехват трафика.')}</p>}
      {hostPreparation?.available === false && <p>{t('Automatic setup requires Armbian with Netplan and networkd.', 'Автоматическая настройка требует Armbian с Netplan и networkd.')}</p>}
      {dhcp.data && !kvazarServing && <DhcpHost key="external" data={dhcp.data} fresh={dhcp.fresh} retry={dhcp.retry} external/>}
      {lan && canAdvertise && <dl className="grid">
        <Fact label={t('DHCP Option 3 · IPv4 gateway', 'DHCP Option 3 · шлюз IPv4')}><code>{lan.gateway_ipv4}</code></Fact>
        <Fact label={t('Router address for rollback', 'Адрес роутера для отката')}><code>{lan.upstream_ipv4}</code></Fact>
      </dl>
      }
      {kvazarServing ? <p className="notice warn">{t('Stop the Kvazar DHCP service in the rollback section below before enabling router DHCP.', 'Остановите DHCP Kvazar в разделе отката ниже перед включением DHCP на роутере.')}</p> : lan && canAdvertise && <ol className="steps">
        <li>{t('After the two-client trial passes, save the current router DHCP settings. On the existing DHCP server set Option 3 (Router / Default gateway) to the Kvazar address above. Keep Kvazar DHCPv4 off.', 'После проверки двух устройств сохраните текущие настройки DHCP роутера. На действующем DHCP-сервере укажите адрес Kvazar из поля выше в Option 3 (Router / Default gateway). DHCPv4 Kvazar оставьте выключенным.')}</li>
        <li>{t('Renew the lease on a test client. Check its IPv4 default gateway in network settings, ipconfig on Windows, or ip -4 route show default on Linux. It should match Option 3. Verify internet access from the client.', 'Обновите аренду на тестовом устройстве. Проверьте шлюз IPv4 в настройках сети, через ipconfig в Windows или ip -4 route show default в Linux. Адрес должен совпадать с Option 3. Проверьте доступ в интернет с устройства.')}</li>
        {dnsOption && <li>{t('After verifying DIRECT and VPN DNS on the test client, you can advertise this IPv4 DNS address in DHCP Option 6:', 'После проверки прямого и VPN DNS на тестовом устройстве этот IPv4-адрес DNS можно указать в DHCP Option 6:')} <code>{dnsOption}</code>. {t('Use it as the sole resolver for covered clients.', 'Используйте его как единственный резолвер для охваченных клиентов.')}</li>}
        <li>{t('To roll back, restore the saved DHCP settings on the router and the original gateway on clients with static settings. Renew leases and verify ordinary internet access before reviewing DIRECT below.', 'Для отката верните сохранённые настройки DHCP на роутере и прежний шлюз на устройствах со статическими настройками. Обновите аренды и проверьте обычный доступ в интернет перед переходом в DIRECT ниже.')}</li>
      </ol>}
    </Card>}
    <DhcpSetup lan={lan} showEditor={dhcpChoice === 'KVAZAR'} interceptionVerified={interceptionVerified} resource={dhcp}/>
    <div id="network-leases"><DhcpLeases lan={lan} resource={dhcp}/></div>
    <div id="network-recovery" className="stack">
    <div className="section-heading"><h2>{t('Network recovery', 'Восстановление сети')}</h2><RecoveryLink/></div>
    {(observedDhcp?.enabled || observedDhcp?.active) && <Link className="inline-action" to="#dhcp-rollback">{t('Open DHCP recovery', 'Открыть восстановление DHCP')}<Icon name="chevron"/></Link>}
    {data && status && <Card title={t('Change host mode', 'Сменить режим хоста')}>
      {lan && <label className="check"><input type="checkbox" checked={upstreamRestored} disabled={kvazarServing} onChange={(event) => setUpstreamRestored(event.target.checked)}/>
        {t('I restored router DHCP and verified the upstream gateway on affected clients.', 'Я восстановил DHCP на роутере и проверил обычный шлюз на затронутых устройствах.')}</label>}
      <div className="actions">
        <Action reason={sharedReason ? label(sharedReason) : mode === 'GATEWAY' ? t('Switch through verified DIRECT first', 'Сначала перейдите в подтверждённый DIRECT')
          : mode === 'TEST' ? t('Current mode', 'Текущий режим') : undefined} onClick={() => sendPlan({ target: 'TEST' })}>{t('Review TEST plan', 'Проверить план TEST')}</Action>
        <Action className="outline-danger" reason={sharedReason ? label(sharedReason) : mode === 'DIRECT' ? t('Current mode', 'Текущий режим')
          : kvazarServing ? label('DHCPV4_MUST_BE_DISABLED') : lan && !upstreamRestored ? label('RESTORE_UPSTREAM_FIRST') : undefined}
          onClick={() => sendPlan(lan ? { target: 'DIRECT', upstream_restored: true } : { target: 'DIRECT' })}>{t('Review DIRECT', 'Проверить план DIRECT')}</Action>
      </div>
      {reviewTarget !== 'GATEWAY' && feedback}
      {plan && closedPlan !== plan.plan_id && <PlanReview key={plan.plan_id} plan={plan} network={data}
        currentMode={mode} reason={!ready || !network.fresh ? label('STALE') : status.revision !== plan.expected_revision || data.revision !== plan.expected_revision
          ? label('REVISION_CONFLICT') : reason('mode.set') ? label(reason('mode.set') ?? 'UNAVAILABLE')
            : apply.busy || status.pending_operation_id ? label('PENDING') : plan.target.target === 'GATEWAY' && !stopped ? label('RUNTIME_NOT_STOPPED') : undefined}
        onCancel={() => setClosedPlan(plan.plan_id)} onExpire={() => {
          setClosedPlan(plan.plan_id); setExpiredPlan(plan.plan_id)
        }} onApply={() => {
          setClosedPlan(plan.plan_id)
          void apply.send({ path: '/network/mode', method: 'POST', body: {
            expected_revision: plan.expected_revision, plan_id: plan.plan_id, confirm: plan.target.target,
          } })
        }}/>}
      {ready && status.host.phase === 'VERIFIED' && mode === 'DIRECT' && direct && <div className="notice warn stack-small" role="status">
        <strong>{t('DIRECT verified · Restore the client’s upstream route', 'DIRECT подтверждён · Восстановите маршрут клиента через роутер')}</strong>
        <ol className="steps"><li>{t('On the enrolled client restore its ordinary IPv4 gateway (or its previous DHCP settings).', 'На зарегистрированном клиенте восстановите обычный шлюз IPv4 или прежние настройки DHCP.')}</li>
          <li>{t('Check connectivity from that client.', 'Проверьте доступ к сети с этого клиента.')}</li></ol>
        <Link to={`/operations/${direct.id}`}>{t('View receipt', 'Открыть квитанцию')}</Link></div>}
      {ready && status.host.phase === 'VERIFIED' && mode === 'DIRECT' && apply.operation?.state === 'SUCCEEDED' &&
        plan?.target.target === 'DIRECT' && plan.target.upstream_restored &&
        <p className="notice good" role="status">{t('DIRECT verified. Kvazar stopped scoped forwarding and removed the LAN guard after you restored the router route.', 'DIRECT подтверждён. Kvazar остановил пересылку и снял защиту LAN после восстановления маршрута через роутер.')}</p>}
    </Card>}
    </div>
  </div>
}

function EnrollmentFact({ client }: { client: Enrollment }) {
  return <code>{client.client_ipv4} · {client.client_mac} · {client.interface}</code>
}

const ipv4Address = (value: string) => /^(?:\d{1,3}\.){3}\d{1,3}$/.test(value) && value.split('.').every((part) => +part <= 255)

function LanGatewayForm({ network, reason, onSubmit }: { network: NetworkSummary; reason?: string; onSubmit: (target: LanTarget) => void }) {
  const { t } = useLocale()
  const upstream = network.upstream.state === 'AVAILABLE' ? network.upstream.value : undefined
  const [name, setName] = useState<string>()
  const [address, setAddress] = useState<string>()
  const chosen = name ?? upstream?.interface ?? ''
  const router = address ?? upstream?.address ?? ''
  const interfaces = network.interfaces.state === 'AVAILABLE' ? network.interfaces.value.filter((item) => item.up && item.name !== 'lo') : []
  const blocked = reason ?? (!interfaces.some((item) => item.name === chosen) || !ipv4Address(router)
    ? t('Select a LAN interface and the current upstream IPv4 gateway.', 'Выберите LAN-интерфейс и введите текущий адрес IPv4-шлюза.') : undefined)
  return <Card title={t('LAN GATEWAY', 'LAN GATEWAY')}>
    <p>{t('Keep router DHCP for the first trial with two clients.', 'Для первой проверки с двумя устройствами оставьте DHCP на роутере.')}</p>
    <form className="stack" onSubmit={(event) => { event.preventDefault(); if (!blocked) onSubmit({ interface: chosen, upstream_ipv4: router }) }}>
      <div className="pair">
        <label>{t('LAN interface', 'LAN-интерфейс')}<select value={chosen} onChange={(event) => setName(event.target.value)} required>
          <option value="">{t('Select interface', 'Выберите интерфейс')}</option>
          {interfaces.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}</select></label>
        <label>{t('Upstream IPv4', 'IPv4 роутера')}<input value={router} onChange={(event) => setAddress(event.target.value)} required maxLength={15}/></label>
      </div>
      <div><button className="primary" disabled={!!blocked}>{t('Review LAN plan', 'Проверить план LAN')}</button></div>
      {blocked && <small>{blocked}</small>}
    </form>
  </Card>
}
function EnrollmentForm({ network, reason, onSubmit }: { network: NetworkSummary; reason?: string; onSubmit: (client: Enrollment) => void }) {
  const { t } = useLocale()
  const [name, setName] = useState('')
  const [ipv4, setIPv4] = useState('')
  const [mac, setMac] = useState('')
  const [scope, setScope] = useState(false)
  const interfaces = network.interfaces.state === 'AVAILABLE' ? network.interfaces.value.filter((item) => item.up && item.name !== 'lo') : []
  const canSubmit = !reason && scope && interfaces.some((item) => item.name === name) &&
    /^(?:\d{1,3}\.){3}\d{1,3}$/.test(ipv4) && ipv4.split('.').every((part) => +part <= 255) && /^(?:[\da-f]{2}:){5}[\da-f]{2}$/i.test(mac)
  function submit(event: FormEvent) {
    event.preventDefault()
    if (canSubmit) onSubmit({ interface: name, client_ipv4: ipv4, client_mac: mac })
  }
  return <Card title={t('Enroll an IPv4 device', 'Зарегистрировать устройство IPv4')}>
    <p>{t('One wired client uses the closed guard after enrollment. Start is a separate action.', 'После регистрации защита одного проводного клиента будет закрыта. Запуск выполняется отдельно.')}</p>
    <form className="stack" onSubmit={submit}>
      <label>{t('Interface', 'Интерфейс')}<select value={name} onChange={(event) => setName(event.target.value)} required>
        <option value="">{interfaces.length ? t('Select interface', 'Выберите интерфейс') : t('No observed interfaces', 'Интерфейсы не наблюдались')}</option>
        {interfaces.map((item) => <option key={item.name} value={item.name}>{item.name}</option>)}
      </select></label>
      <div className="pair"><label>{t('Client IPv4', 'IPv4 клиента')}<input value={ipv4} onChange={(event) => setIPv4(event.target.value)} required maxLength={15}/></label>
        <label>{t('Client MAC', 'MAC клиента')}<input value={mac} onChange={(event) => setMac(event.target.value)} required maxLength={17}/></label></div>
      <label className="check"><input type="checkbox" checked={scope} onChange={(event) => setScope(event.target.checked)}/>
        {t('I will change the IPv4 route only on this client and verify DNS and IPv6 separately.', 'Я изменю маршрут IPv4 только на этом клиенте и отдельно проверю DNS и IPv6.')}</label>
      <div><button className="primary" disabled={!canSubmit}>{t('Review GATEWAY plan', 'Проверить план GATEWAY')}</button></div>
      {reason && <small>{reason}</small>}
    </form>
  </Card>
}

function PlanReview({ plan, network, currentMode, reason, onCancel, onExpire, onApply }: {
  plan: ModePlan; network: NetworkSummary; currentMode?: HostMode | null; reason?: string; onCancel: () => void; onExpire: () => void; onApply: () => void
}) {
  const { t } = useLocale()
  const [ack, setAck] = useState(false)
  useEffect(() => {
    const timer = setTimeout(onExpire, Math.max(0, Date.parse(plan.expires_at) - Date.now()))
    return () => clearTimeout(timer)
  }, [plan.expires_at, onExpire])
  const direct = plan.target.target === 'DIRECT'
  const restored = plan.target.target === 'DIRECT' && plan.target.upstream_restored
  const client = plan.target.target === 'GATEWAY' && 'enrollment' in plan.target ? plan.target.enrollment : network.enrollment
  const lan = plan.target.target === 'GATEWAY' && 'lan_gateway' in plan.target ? plan.target.lan_gateway : undefined
  const title = direct ? t('Switch to DIRECT', 'Перейти в DIRECT') : t(`Apply ${plan.target.target} plan`, `Применить план ${plan.target.target}`)
  return <Dialog title={title} onCancel={onCancel}>
    <div className="card stack-small"><strong>{currentMode ?? t('No observation', 'Нет данных наблюдения')} → {plan.target.target}</strong>
      {client && <EnrollmentFact client={client}/>}
      {lan && <code>{lan.interface} · {lan.upstream_ipv4}</code>}
      <Evidence observation={network.upstream}>{(value) => <span>{t('Upstream', 'Вышестоящий роутер')} · <code>{value.address}</code></span>}</Evidence>
      <small>{t('Plan expires', 'План истекает')} <When value={plan.expires_at}/></small></div>
    <Warnings codes={plan.warning_codes}/>
    {direct && <><p className="notice warn">{restored ? t('Kvazar will stop the proxy and scoped forwarding, then remove its guard after the restored upstream route you confirmed.', 'Kvazar остановит прокси и пересылку, затем снимет защиту после подтверждённого возврата маршрута через роутер.') : t(...directCopy)}</p><label className="check">
      <input type="checkbox" checked={ack} onChange={(event) => setAck(event.target.checked)}/>
      {t('I understand that the client’s upstream route must be restored.', 'Я понимаю, что маршрут на клиенте нужно восстановить.')}</label></>}
    {plan.target.target === 'GATEWAY' && <p>{t('Applying this plan installs the guard in its closed state. Check the result, then start the proxy separately.',
      'После применения плана защита будет закрыта. Проверьте результат, затем запустите прокси отдельно.')}</p>}
    <Action className={direct ? 'outline-danger' : 'primary'} reason={reason ?? (direct && !ack ?
      t('Acknowledge the client-route consequence', 'Подтвердите последствия для маршрута клиента') : undefined)}
      onClick={() => { if (Date.now() < Date.parse(plan.expires_at)) onApply(); else onExpire() }}>{title}</Action>
  </Dialog>
}
