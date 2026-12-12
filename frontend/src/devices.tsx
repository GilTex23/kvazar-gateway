import { useState } from 'react'
import { Link } from 'react-router-dom'
import { collect } from './api'
import { pathId, type Device } from './contract'
import { useCommand, useControl, useResource } from './control'
import { Icon } from './icons'
import { useLabels, useLocale } from './locale'
import { CommandResult } from './operations'
import { Action, Badge, ErrorNotice, Evidence, Fact, Loading, TrafficFacts, When } from './ui'

function DeviceActions({ device, revision, fresh }: { device: Device; revision: string; fresh: boolean }) {
  const { t } = useLocale()
  const label = useLabels()
  const { ready, reason, status } = useControl()
  const command = useCommand()
  const [pickedAddress, setPickedAddress] = useState('')
  const unavailable = reason('devices.set_policy')
  if (unavailable) return null
  const blocked = !ready || !fresh || status?.revision !== revision ? label('STALE') :
    command.busy || status?.pending_operation_id ? t('Change in progress', 'Изменение выполняется')
      : command.uncertain ? label('OUTCOME_UNKNOWN') : undefined
  const addresses = device.observed_ipv4 ?? (device.ipv4 ? [device.ipv4] : [])
  const selected = addresses.length === 1 ? addresses[0] :
    addresses.includes(pickedAddress) ? pickedAddress : ''
  const directActive = device.effective_policy.state === 'AVAILABLE' && device.effective_policy.value === 'DIRECT'
  const directReason = reason('devices.policy.direct')
  const routingReason = reason('devices.policy.routing_rules')
  const path = `/devices/${pathId(device.device_id)}/policy`
  return <div className="stack-small">
    {!directReason && addresses.length > 1 && <label>{t('IPv4 for DIRECT', 'IPv4 для DIRECT')}
      <select value={selected} onChange={(event) => setPickedAddress(event.currentTarget.value)}>
        <option value="">{t('Select an IPv4 address', 'Выберите IPv4')}</option>
        {addresses.map((address) => <option key={address} value={address}>{address}</option>)}
      </select>
    </label>}
    <div className="actions device-actions">
      {!(device.requested_policy === 'ROUTING_RULES' && device.effective_policy.value === 'ROUTING_RULES') &&
        <Action reason={blocked ?? (routingReason && label(routingReason))}
          onClick={() => void command.send({ path, method: 'PUT', body: { expected_revision: revision, policy: 'ROUTING_RULES' } })}>
          {t('Use routing rules', 'Применять правила маршрутизации')}
        </Action>}
      {(!directActive || addresses.length > 1) &&
        <Action reason={blocked ?? (directReason ? label(directReason) : !selected
          ? addresses.length ? t('Select an IPv4 address', 'Выберите IPv4') : t('No observed IPv4', 'Нет наблюдаемого IPv4')
          : directActive && selected === device.direct_ipv4
            ? t('Already applied for this IPv4', 'Уже применяется для этого IPv4') : undefined)}
          onClick={() => void command.send({ path, method: 'PUT', body: {
            expected_revision: revision, policy: 'DIRECT', ...(device.observed_ipv4 && { ipv4: selected }),
          } })}>{t('Set DIRECT', 'Включить DIRECT')}</Action>}
    </div>
    <CommandResult command={command}/>
  </div>
}

export function Devices() {
  const { t, number, language } = useLocale()
  const label = useLabels()
  const { reason, ready } = useControl()
  const devices = useResource('devices', (read, signal) => collect<Device>(read, '/devices', signal))
  const [query, setQuery] = useState('')
  const search = query.trim().toLocaleLowerCase(language)
  const { compare } = new Intl.Collator(language, { numeric: true })
  const page = devices.data
  const editing = reason('devices.set_policy')
  const deviceName = (device: Device) => device.hostname?.trim() || (device.name === 'Enrolled client'
    ? t('Enrolled client', 'Зарегистрированный клиент') : device.name === 'LAN device'
      ? t('LAN device', 'Устройство LAN') : device.name)
  const rows = page?.items.map((device) => {
    const name = deviceName(device)
    return { device, name, matches: [name, device.ipv4, device.mac, ...device.observed_ipv4 ?? [], ...device.dhcp_ipv4 ?? []]
      .some((value) => value?.toLocaleLowerCase(language).includes(search)) }
  }).sort((a, b) => Number(!!b.device.hostname?.trim()) - Number(!!a.device.hostname?.trim()) ||
    compare(a.name, b.name)) ?? []
  const matching = rows.filter((row) => row.matches).length
  return <div className="stack">
    <p className="page-intro">{t('These policies apply to traffic routed through Kvazar.', 'Эти политики применяются к трафику, который проходит через Kvazar.')}</p>
    {devices.loading && !page && <Loading/>}
    {devices.error && <ErrorNotice error={devices.error.safe} retry={devices.retry}/>}
    <div className="device-toolbar">
      <label className="search-field">
        <span className="sr-only">{t('Find a device', 'Найти устройство')}</span><Icon name="search"/>
        <input type="search" value={query} onChange={(event) => setQuery(event.target.value)}
          placeholder={t('Search by name, IPv4 or MAC', 'Поиск по имени, IPv4 или MAC')}/>
      </label>
      <button onClick={() => { if (!devices.loading) devices.retry() }} aria-disabled={devices.loading} className="refresh-devices">
        <Icon name="updates"/>{t('Refresh devices', 'Обновить список устройств')}
      </button>
    </div>
    {page && <div className="device-list-meta row">
      <small>{t('Devices shown', 'Показано устройств')} · {number(matching)} / {number(rows.length)}</small>
      <small role="status">{!ready || devices.error ? label('STALE') : devices.loading ? t('Refreshing…', 'Обновляем…') : ''}</small>
    </div>}
    {devices.fresh && !page?.items.length && <p className="notice">{!editing
      ? t('No LAN devices observed. Send traffic from a test device using Kvazar as its gateway, then refresh.', 'Устройства LAN пока не обнаружены. Отправьте трафик с тестового устройства через Kvazar и обновите список.')
      : t('No device enrolled', 'Устройства не зарегистрированы')}</p>}
    {rows.length > 0 && matching === 0 && <p className="notice">{t('No devices match this search.', 'Устройства по этому запросу не найдены.')}</p>}
    {page && rows.length > 0 && <div className="device-list" hidden={matching === 0}>
      <div className="device-list-head device-grid" aria-hidden="true">
        <span>{t('Device', 'Устройство')}</span><span>{t('Addresses', 'Адреса')}</span>
        <span>{t('Effective policy', 'Фактическая политика')}</span><span>{t('Change policy', 'Изменить политику')}</span>
      </div>
      {rows.map(({ device, name, matches }) => {
        const waiting = device.requested_policy === 'DIRECT' &&
          !(device.effective_policy.state === 'AVAILABLE' && device.effective_policy.value === 'DIRECT')
        const explanation = device.effective_policy_reason_code ?? (!device.ipv4 ? 'DEVICE_BINDING_UNVERIFIED' : 'DIRECT_PATH_UNVERIFIED')
        const stale = device.effective_policy.state === 'STALE' || !ready || !!devices.error
        return <section className="card device-row" key={device.device_id} hidden={!matches}>
          <div className="device-grid">
            <div className="device-name"><span className="icon-tile"><Icon name="devices"/></span><h2>{name}</h2></div>
            <div className="device-addresses">
              <small>{t('Observed IPv4 / MAC', 'Видимые IPv4 / MAC')}</small>
              <code>{device.observed_ipv4?.join(', ') || device.ipv4 || '—'} / {device.mac ?? '—'}</code>
              {!!device.dhcp_ipv4?.length && <small>{t('DHCP', 'По DHCP')} · <code>{device.dhcp_ipv4.join(', ')}</code></small>}
            </div>
            <dl><Fact label={t('Effective policy', 'Фактическая политика')}><Evidence observation={device.effective_policy} time={false}>
              {(value) => <Badge tone={stale ? 'warn' : value === 'BLOCKED' ? 'danger' : value === 'DIRECT' ? '' : 'good'}>
                {label(value)}{value === 'DIRECT' && device.direct_ipv4 && ` · ${device.direct_ipv4}`}
              </Badge>}
            </Evidence></Fact></dl>
            <DeviceActions device={device} revision={page.revision} fresh={devices.fresh}/>
          </div>
          {waiting && <p className="notice warn">{label(explanation)}</p>}
          <details className="disclosure device-details"><summary>{t('Device details', 'Сведения об устройстве')}</summary>
            <dl className="grid">
              <Fact label={t('Enrollment', 'Регистрация')}>{device.enrolled ? t('Enrolled', 'Зарегистрирован') : t('Enrollment not reported', 'Регистрация не подтверждена')}</Fact>
              <Fact label={t('Last confirmed by the gateway', 'Последнее подтверждение шлюзом')}><When value={device.last_seen_at}/></Fact>
              {device.neighbor_observation && <Fact label={t('Network observation', 'Наблюдение сети')}>
                {device.neighbor_observation === 'REACHABLE' ? t('Reachable neighbor', 'Доступный сосед') :
                  device.neighbor_observation === 'CACHED' ? t('Cached neighbor', 'Запись из кеша соседей') :
                    t('Saved policy', 'Сохранённая политика')}</Fact>}
              {device.hostname && <Fact label={t('Hostname source', 'Источник имени устройства')}>{t('DHCP lease', 'Аренда DHCP')}</Fact>}
              <Fact label={t('Requested policy', 'Запрошенная политика')}>{label(device.requested_policy ?? 'UNOBSERVED')}</Fact>
              <Fact label={t('Traffic', 'Трафик')}><Evidence observation={device.traffic}>{(value) => <TrafficFacts value={value}/>}</Evidence></Fact>
            </dl>
          </details>
        </section>
      })}
    </div>}
    {editing && <p className="notice">{t('Device policy changes', 'Изменение политик устройств')} · {label(editing)}</p>}
    <Link to="/network" className="inline-action">{t('Open network setup', 'Открыть мастер настройки сети')}<Icon name="chevron"/></Link>
  </div>
}
