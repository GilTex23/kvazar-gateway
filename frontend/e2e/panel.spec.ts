import { expect, request, type Page } from '@playwright/test'
import { randomBytes } from 'node:crypto'
import { login, publicStatus, setup, test } from './fixture'

const feedUrl = 'https://subscription.example.invalid/fixture'
const name = (page: Page, title: string) => page.getByRole('heading', { name: title, exact: true })
const button = (page: Page, title: string) => page.getByRole('button', { name: title, exact: true })
function navigate(page: Page, title: string) {
  return page.getByRole('navigation', { name: 'Primary navigation' }).getByRole('link', { name: title, exact: true }).click()
}
async function prepareConnection(page: Page) {
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  await page.getByRole('link', { name: 'Add and refresh a subscription' }).click()
  await button(page, 'Add subscription').click()
  await page.getByLabel('Subscription HTTPS URL').fill(feedUrl)
  await page.getByLabel('Local name').fill('Example feed')
  await page.getByLabel('Provider adapter').selectOption('generic')
  await page.locator('form').getByRole('button', { name: 'Add subscription', exact: true }).click()
  await expect(name(page, 'Example feed')).toBeVisible()
  await button(page, 'Refresh').click()
  await expect(page.getByText('Eligible', { exact: true })).toBeVisible()
  await page.getByRole('link', { name: 'View servers & profiles' }).click()
  await expect(name(page, 'Example profile')).toBeVisible()
  await name(page, 'Example profile').locator('..').getByRole('link', { name: 'Use in connection', exact: true }).click()
  await button(page, 'Validate').click()
  await expect(page.getByText('Succeeded', { exact: true })).toBeVisible()
  await button(page, 'Review selection').click()
  await button(page, 'Save selection').click()
  await expect(page.getByText('Connection saved. Start is a separate action.')).toBeVisible()
}
async function start(page: Page) {
  await button(page, 'Start proxy').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Start proxy', exact: true }).click()
}
async function stopProxy(page: Page, mode: 'TEST' | 'GATEWAY') {
  await button(page, 'Stop proxy').click()
  const stop = page.getByRole('dialog')
  await expect(stop.getByRole('button', { name: 'Cancel' })).toBeFocused()
  await expect(stop.getByText(mode === 'TEST' ? 'Stop the proxy and close the local proxy listeners.' :
    'Stop the proxy and keep Gateway protection. Intercepted traffic that relies on the proxy can lose connectivity.')).toBeVisible()
  await stop.getByRole('button', { name: 'Stop proxy', exact: true }).click()
}
async function awaitStatus(page: Page, expected: Record<string, unknown>) {
  await expect.poll(() => publicStatus(page)).toMatchObject(expected)
}

test('Overview reports a missed check and preserves pause during link loss', async ({ fixture }) => {
  const { page } = fixture
  await fixture.command('link-down')
  await setup(fixture)
  await login(fixture)
  await navigate(page, 'Overview')
  await expect(name(page, 'Automatic recovery')).toBeVisible()
  await expect(page.getByText('Ethernet link down', { exact: true })).toBeVisible()
  await expect(page.getByText('The requested VPN pause is preserved.')).toBeVisible()
  await expect(page.getByText(/Checks are overdue/)).toBeVisible()
})

test('Overview saves the Xray schedule and shows its next restart', async ({ fixture }) => {
  const { page } = fixture
  await setup(fixture); await login(fixture)
  await navigate(page, 'Overview')
  const controls = page.locator('#proxy-controls')
  const schedule = controls.getByRole('button', { name: 'Xray automatic restart' })
  const dialog = page.getByRole('dialog', { name: 'Xray automatic restart' })
  await expect(controls.getByRole('button', { name: 'Restart proxy', exact: true })).toBeVisible()
  await schedule.click()
  await dialog.getByLabel('Daily schedule').check()
  await dialog.getByLabel('Time zone').fill('UTC')
  await dialog.getByRole('button', { name: 'Add time' }).click()
  await dialog.getByLabel('Restart time 2', { exact: true }).fill('15:00')
  await dialog.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(controls.getByText('Waiting for Xray to start', { exact: false })).toBeVisible()
  await expect(dialog).toHaveCount(0)

  await page.getByRole('link', { name: 'Open setup', exact: true }).click()
  await prepareConnection(page)
  await navigate(page, 'Overview')
  await start(page)
  await awaitStatus(page, { runtime: { value: 'READY' } })
  const next = controls.getByText('Next restart (estimated)', { exact: false })
  await expect(next.locator('time')).toHaveAttribute('datetime', /^\d{4}-\d{2}-\d{2}T/)
  await page.reload()
  await expect(next.locator('time')).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await schedule.click()
  await expect(dialog.getByLabel('Restart time 1', { exact: true })).toHaveValue('00:00')
  await expect(dialog.getByLabel('Restart time 2', { exact: true })).toHaveValue('15:00')
  await expect(dialog.getByLabel('Time zone')).toHaveValue('UTC')
  await dialog.getByLabel('Restart time 2', { exact: true }).fill('00:00')
  await expect(dialog.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
  await dialog.getByLabel('Daily schedule').uncheck()
  await dialog.getByRole('button', { name: 'Save', exact: true }).click()
  await expect(controls.getByText('Off', { exact: true })).toBeVisible()
  await expect(next).toHaveCount(0)
  await awaitStatus(page, { runtime: { value: 'READY' } })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('catalog probes, atomic selection and shared monitoring in two tabs', async ({ fixture }) => {
  const { page, origin } = fixture
  await setup(fixture); await login(fixture)
  await prepareConnection(page)
  await navigate(page, 'Overview')
  await start(page)
  await awaitStatus(page, { runtime: { value: 'READY' } })
  await expect(name(page, 'Interface traffic history')).toBeVisible()

  const other = await page.context().newPage()
  try {
    await other.goto(`${origin}/monitoring`)
    await expect(name(other, 'CPU history')).toBeVisible()
    await expect(name(other, 'Memory history').locator('..').getByText('256 MiB', { exact: true }).last()).toBeVisible()
    const points = (tab: Page) => tab.evaluate(async () => {
      const report = await (await fetch('/api/v1/monitoring')).json()
      return report.history.points.map((point: { observed_at: string }) => point.observed_at) as string[]
    })
    const initial = await points(other)
    await expect.poll(async () => (await points(page)).length, { timeout: 8000 }).toBeGreaterThan(initial.length)
    const shared = await points(other)
    expect(shared.slice(0, initial.length)).toEqual(initial)
    const latest = (await points(page))[shared.length - 1]
    expect(latest).toBe(shared.at(-1))
  } finally {
    await other.close()
  }

  await page.goto(`${origin}/catalog`)
  await button(page, 'Servers').click()
  await expect(page.getByRole('article', { name: 'Fixture Germany' }).getByRole('img', { name: 'Germany' })).toHaveCount(1)
  await page.getByLabel('Subscription').selectOption({ label: 'Example feed' })
  await page.getByLabel('Test method').selectOption('HTTPS_GET')
  await page.getByRole('checkbox', { name: 'Include Fixture Germany in test batch' }).check()
  await page.getByRole('checkbox', { name: 'Include Example profile in test batch' }).check()
  await page.getByRole('button', { name: 'Test selected (2 / 8)' }).click()
  const row = page.getByRole('article', { name: 'Fixture Germany' })
  await expect(row.getByText('12.5 ms', { exact: true })).toBeVisible()
  await expect(row.getByText('HTTPS GET', { exact: true })).toBeVisible()
  await page.getByLabel('Sort by').selectOption('latency')
  await expect(page.getByRole('article').first()).toHaveAccessibleName('Fixture Germany')
  await page.getByLabel('Search by name').fill('Ger')
  await expect(page.getByRole('article', { name: 'Example profile' })).toHaveCount(0)
  await row.getByRole('button', { name: 'Select', exact: true }).click()
  await expect(row.getByText('Active', { exact: true })).toBeVisible()
  await awaitStatus(page, { selection: { mode: 'MANUAL' }, runtime: { value: 'READY' } })
  await page.getByLabel('Search by name').clear()
  await fixture.command('fail-next-switch')
  await page.getByRole('article', { name: 'Example profile' }).getByRole('button', { name: 'Select', exact: true }).click()
  await expect(page.getByText('Previous approved generation restored', { exact: true })).toBeVisible()
  await expect(row.getByText('Active', { exact: true })).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(row.getByRole('button', { name: 'Test', exact: true })).toBeVisible()
  await row.getByText('Details', { exact: true }).click()
  await expect(row.getByText('Last test', { exact: true })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
  await page.route('**/api/v1/artifacts', (route) => route.fulfill({ json: {
    current: { xray: '26.11.9', geoip: '202612082205', geosite: '202612082205' }, previous: null,
    targets: { items: [] }, geo_update: { checked_at: 1_798_000_000, result: 'UPDATED', target_version: '202612082205' },
  } }))
  await page.goto(`${origin}/updates`)
  await expect(page.getByText('Pair updated', { exact: false })).toBeVisible()
})

test('LAN wizard, device policy and DHCP cutover review', async ({ fixture }) => {
  const { page } = fixture
  await setup(fixture); await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  const baseline = await page.evaluate(async () => {
    const read = async (path: string) => (await fetch(`/api/v1${path}`)).json()
    return { status: await read('/status'), capabilities: await read('/capabilities'), network: await read('/network') }
  })
  const revision = 'lan-fixture'
  const now = new Date().toISOString()
  const observed = (value: string | object | null) => value === null ? { state: 'UNOBSERVED', value: null, observed_at: null }
    : { state: 'AVAILABLE', value, observed_at: now }
  const jobs = new Map<string, object>()
  const plans = new Map<string, Record<string, unknown>>()
  let mode = 'TEST'
  let policy = 'ROUTING_RULES'
  let enabled = false
  let saved: object | null = null
  let sequence = 0
  let conflict = true
  let intercepting = false
  let lanDnsReady = true
  let bound = true
  let sharedMac = true
  const hostname = '<b>tablet</b>'
  const namedMac = '02:00:00:00:00:03'
  const unnamedMac = '02:00:00:00:00:04'
  let namedIp = '192.0.2.3'
  const guestIp = '192.0.2.33'
  let unnamedIp = '192.0.2.4'
  const leaseExpiration = Math.trunc(Date.now() / 1000) + 3600
  let hostState = 'IDLE'
  const hostValues = { interface: 'lan0', address: '192.0.2.2', prefix: 24, gateway: '192.0.2.1',
    dns: ['192.0.2.53'], pool_start: '192.0.2.30', pool_end: '192.0.2.45' }
  let pendingDeviceJob: string | undefined
  const tracked = ['network.lan_gateway', 'devices.set_policy', 'devices.policy.direct', 'devices.policy.routing_rules', 'dhcpv4.get', 'network.dhcpv4', 'network.prepare', 'network.apply']
  await page.route('**/api/v1/**', async (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname.replace('/api/v1', '')
    if (path === '/status') return route.fulfill({ json: { ...baseline.status, revision,
      host: { mode, effective_mode: mode, phase: 'VERIFIED' }, protection: observed(intercepting ? 'INTERCEPTING' : mode === 'GATEWAY' ? 'GUARDED' : 'OFF') } })
    if (path === '/capabilities') {
      const base = baseline.capabilities
      return route.fulfill({ json: [ ...base.filter((item: { id: string }) => !tracked.includes(item.id)), ...tracked.map((id) => (
        { id, availability: 'AVAILABLE', modes: ['TEST', 'GATEWAY', 'DIRECT'], reason_code: null })) ] })
    }
    if (path === '/network') return route.fulfill({ json: { ...baseline.network, revision,
      host_path: observed({ ...hostValues, source: hostState === 'COMMITTED' ? 'STATIC' : 'DHCP', cutover_allowed: hostState === 'COMMITTED', reasons: [] }),
      ...(mode === 'GATEWAY' ? { lan_gateway: { interface: 'lan0', gateway_ipv4: '192.0.2.2', upstream_ipv4: '192.0.2.1', subnet: '192.0.2.0/24', dhcpv4_configured: enabled, forwarding: observed('ENABLED'), dns_listener: observed(intercepting && lanDnsReady ? { address: '192.0.2.2', port: 53 } : null) } } : {}) } })
    if (path === '/devices') return route.fulfill({ json: { revision, next_cursor: null, items: [{
      device_id: 'fixture-device', name: 'LAN device', hostname, group_id: null, ipv4: bound && !sharedMac ? namedIp : null, mac: namedMac,
      observed_ipv4: !bound ? [] : sharedMac ? [namedIp, guestIp] : [namedIp], dhcp_ipv4: [namedIp],
      direct_ipv4: policy === 'DIRECT' ? namedIp : null,
      enrolled: true, last_seen_at: null, requested_policy: policy, effective_policy: observed(bound ? policy : null),
      effective_policy_reason_code: policy === 'DIRECT' && !bound ? 'DEVICE_BINDING_UNVERIFIED' : null, traffic: observed(null),
    }, ...(enabled ? [{
      device_id: 'unnamed-device', name: 'LAN device', group_id: null, ipv4: unnamedIp, mac: unnamedMac,
      enrolled: true, last_seen_at: null, requested_policy: 'ROUTING_RULES', effective_policy: observed('ROUTING_RULES'), traffic: observed(null),
    }] : [])] } })
    if (path === '/network/dhcpv4') return route.fulfill({ json: { revision, enabled, active: enabled,
      configuration: saved, package_available: hostState !== 'IDLE', leases: observed(enabled ? [
        { hostname, mac: namedMac, ipv4: namedIp, expires_at_unix: leaseExpiration },
        { mac: unnamedMac, ipv4: unnamedIp, expires_at_unix: leaseExpiration },
      ] : null), leases_truncated: false,
      host_preparation: { available: true, state: hostState,
        ...(hostState !== 'VERIFYING_RECOVERY' ? { current: { ...hostValues, dynamic: ['IDLE', 'ROLLED_BACK'].includes(hostState) } } : {}),
        proposed: hostValues, values: hostState === 'IDLE' ? null : hostValues,
        expires_at: hostState === 'AWAITING_CONFIRMATION' ? Math.trunc(Date.now() / 1000) + 180 : null,
        error: hostState === 'VERIFYING_RECOVERY' ? 'HOST_RECOVERY_UNVERIFIED' : null } } })
    if (path.startsWith('/operations/')) {
      const key = path.split('/').at(-1)
      const job = key && jobs.get(key)
      return job ? route.fulfill({ json: key === pendingDeviceJob ? { ...job, state: 'RUNNING', poll_after_ms: 250, result: undefined } : job }) : route.continue()
    }
    if (!['/network/mode-plans', '/network/mode', '/network/settings/plans', '/network/settings/apply', '/devices/fixture-device/policy'].includes(path)) return route.continue()
    const body = request.postDataJSON()
    const id = `fixture-${++sequence}`
    expect(body.expected_revision).toBe(revision)
    expect(request.headers()['x-csrf-token']).toBeTruthy()
    expect(request.headers()['idempotency-key']).toBeTruthy()
    let result: object
    let operation: string
    let error: object | undefined
    if (path === '/network/mode-plans') {
      if (body.target === 'DIRECT') expect(body.upstream_restored).toBe(true)
      else expect(body.lan_gateway).toEqual({ interface: 'lan0', upstream_ipv4: '192.0.2.1' })
      operation = 'mode.prepare'
      result = { plan_id: id, expected_revision: revision, target: body, expires_at: new Date(Date.now() + 300_000).toISOString(), warning_codes: [] }
    } else if (path === '/network/mode') {
      operation = 'mode.set'; mode = body.confirm
      if (mode === 'DIRECT') intercepting = false
      result = { effective_mode: mode, protection: observed(mode === 'DIRECT' ? 'OFF' : 'GUARDED'), client_route_action: 'NONE' }
    } else if (path.includes('/policy')) {
      operation = 'devices.set_policy'; policy = body.policy
      if (policy === 'DIRECT') {
        expect(body.ipv4).toBe(namedIp)
        pendingDeviceJob = id
      }
      result = { device_id: 'fixture-device', requested_policy: policy }
    } else if (path.endsWith('/plans')) {
      operation = 'network.prepare'
      if (body.change.provider === 'EXTERNAL') {
        expect(body.change.values).toEqual({ interface: 'lan0', address: '192.0.2.2', prefix: 24, gateway: '192.0.2.1', dns: ['192.0.2.53'] })
      } else if (body.change.action === 'PREPARE') expect(body.change.values).toEqual({ ...hostValues, dns: ['198.51.100.53'] })
      if (body.change.action === 'RESTORE') expect(body.change.router_dhcp_restored).toBe(true)
      if (body.change.action === 'ENABLE') expect(body.change.router_dhcp_disabled).toBe(true)
      if (body.change.action === 'ENABLE' && conflict) {
        conflict = false
        error = { code: 'NETWORK_CONFLICT', details: { reason_code: 'DHCPV4_SERVER_CONFLICT' } }
      }
      plans.set(id, body.change)
      result = { plan_id: id, expected_revision: revision, change: { ...body.change, settings: body.change.settings ?? saved }, expires_at: new Date(Date.now() + 300_000).toISOString() }
    } else {
      operation = 'network.apply'
      expect(body.confirm).toBe(true)
      const change = plans.get(body.plan_id)!
      if (change.action === 'CONFIGURE') saved = change.settings as object
      else if (change.action === 'PREPARE') hostState = 'AWAITING_CONFIRMATION'
      else if (change.action === 'COMMIT') hostState = 'COMMITTED'
      else if (change.action === 'RESTORE') hostState = 'VERIFYING_RECOVERY'
      else enabled = change.action === 'ENABLE'
      result = change.kind === 'DHCPV4_HOST' ? { host_preparation_state: hostState } : { enabled, active: enabled, configuration: saved }
    }
    jobs.set(id, { operation_id: id, operation, state: error ? 'FAILED' : 'SUCCEEDED', submitted_at: now, recovery: 'NONE', ...(error ? { error } : { result }) })
    return route.fulfill({ status: 202, headers: { Location: `/api/v1/operations/${id}` }, json: { operation_id: id } })
  })
  await navigate(page, 'Network')
  await button(page, 'Review LAN plan').click()
  await page.getByRole('dialog').getByRole('button', { name: 'Apply GATEWAY plan' }).click()
  const external = page.locator('section').filter({ has: name(page, 'External DHCP / test clients') })
  await expect(external.getByText('DHCP Option 3 · IPv4 gateway')).toBeHidden()
  await expect(external.getByLabel('Proposed pool start')).toHaveCount(0)
  await expect(external.getByLabel('Host DNS IPv4, comma separated')).toBeVisible()
  await button(page, 'Check host IPv4 plan').click()
  await expect(page.getByRole('dialog').getByText(/Kvazar DHCP stays off/)).toBeVisible()
  await expect(page.getByRole('dialog').getByText(/Proposed DHCP pool/)).toBeHidden()
  await page.keyboard.press('Escape')
  await expect(external.getByText(/DHCP Option 6/)).toBeHidden()
  await navigate(page, 'Devices')
  await expect(name(page, hostname)).toBeVisible()
  await expect(button(page, 'Set DIRECT')).toBeDisabled()
  await expect(page.getByText(`${namedIp}, ${guestIp} / ${namedMac}`, { exact: true })).toBeVisible()
  await page.getByLabel('IPv4 for DIRECT').selectOption(namedIp)
  await button(page, 'Set DIRECT').click()
  await expect(page.locator('.badge').getByText('Applying', { exact: true })).toBeVisible()
  bound = false
  pendingDeviceJob = undefined
  await expect(page.getByText(/DIRECT is waiting for a verified MAC\/IPv4 binding/)).toBeVisible()
  await expect(button(page, 'Set DIRECT')).toBeDisabled()
  await expect.poll(() => policy).toBe('DIRECT')
  await page.setViewportSize({ width: 390, height: 900 })
  await page.locator('.utilities select').first().selectOption('ru')
  await page.locator('.utilities select').last().selectOption('LIGHT')
  await expect(page.getByText(/DIRECT ожидает подтверждённую привязку/)).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  bound = true
  sharedMac = false
  await button(page, 'Обновить список устройств').click()
  await expect(page.getByText(/DIRECT ожидает подтверждённую привязку/)).toBeHidden()
  await button(page, 'Применять правила маршрутизации').click()
  await expect.poll(() => policy).toBe('ROUTING_RULES')
  await expect(page.locator('.badge').getByText('Выполнено', { exact: true })).toBeVisible()
  await page.locator('.utilities select').first().selectOption('en')
  await page.setViewportSize({ width: 1440, height: 900 })
  intercepting = true
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await navigate(page, 'Network')
  await expect(external.getByText(/DHCP Option 6/)).toBeHidden()
  await page.getByLabel('DHCPv4 provider').selectOption('KVAZAR')
  await page.getByLabel('Host DNS IPv4, comma separated').fill('198.51.100.53')
  await button(page, 'Check host IPv4 plan').click()
  await expect(page.getByRole('dialog').getByText('198.51.100.53')).toBeVisible()
  expect(hostState).toBe('IDLE')
  const confirmHost = () => page.getByRole('dialog').getByRole('button', { name: 'Confirm host change' }).click()
  await confirmHost()
  await expect(page.getByText(/Verified, awaiting confirmation/)).toBeVisible()
  await page.reload()
  await button(page, 'Review and keep verified IPv4').click()
  await confirmHost()
  await expect(page.getByText('Static IPv4 confirmed')).toBeVisible()
  await page.getByLabel('DHCPv4 provider').selectOption('EXTERNAL')
  await expect(external.getByText('DHCP Option 3 · IPv4 gateway')).toBeVisible()
  await expect(external.getByText(/DHCP Option 6/)).toBeVisible()
  await page.getByLabel('DHCPv4 provider').selectOption('KVAZAR')
  await page.getByLabel('Pool start').fill('192.0.2.30')
  await page.getByLabel('Pool end').fill('192.0.2.45')
  await page.getByLabel('DNS IPv4, comma separated').fill('192.0.2.2')
  await page.getByLabel('Reservations, one MAC=IPv4 per line').fill('02:00:00:00:00:30=192.0.2.2')
  await button(page, 'Validate and review configuration').click()
  await expect(page.getByText('Check the pool, DNS addresses, lease duration and reservations.')).toBeVisible()
  await page.getByLabel('Reservations, one MAC=IPv4 per line').fill('02:00:00:00:00:30=192.0.2.50')
  await button(page, 'Validate and review configuration').click()
  const confirm = () => page.getByRole('dialog').getByRole('button', { name: 'Confirm change' }).click()
  await expect(page.getByRole('dialog').getByText('192.0.2.2', { exact: true })).toBeVisible()
  await confirm()
  lanDnsReady = false
  await page.reload()
  await page.getByLabel('DHCPv4 provider').selectOption('KVAZAR')
  await expect(page.getByText(/The saved client DNS includes the Kvazar address/)).toBeVisible()
  lanDnsReady = true
  await page.reload()
  await page.getByLabel('DHCPv4 provider').selectOption('KVAZAR')
  await expect(button(page, 'Check for conflicts and review enable')).toBeDisabled()
  await page.getByRole('checkbox', { name: 'I disabled the router DHCPv4 server on this LAN.' }).check()
  await button(page, 'Check for conflicts and review enable').click()
  await expect(page.getByText('A DHCPv4 server is still active. Check the router and other DHCP servers on this LAN.')).toBeVisible()
  await page.getByRole('checkbox', { name: 'I disabled the router DHCPv4 server on this LAN.' }).check()
  await button(page, 'Check for conflicts and review enable').click()
  await confirm()
  const namedLease = page.getByRole('listitem').filter({ hasText: namedMac })
  const unnamedLease = page.getByRole('listitem').filter({ hasText: unnamedMac })
  await expect(namedLease).toContainText(hostname)
  await expect(namedLease.locator('b')).toHaveCount(0)
  await expect(namedLease.locator('time')).toBeVisible()
  await expect(unnamedLease).toContainText(unnamedIp)
  await expect(unnamedLease.locator('time')).toBeVisible()
  await navigate(page, 'Devices')
  const namedDevice = page.locator('section.card').filter({ has: name(page, hostname) })
  const unnamedDevice = page.locator('section.card').filter({ has: name(page, 'LAN device') })
  await expect(namedDevice).toContainText(`${namedIp} / ${namedMac}`)
  await expect(unnamedDevice).toContainText(`${unnamedIp} / ${unnamedMac}`)
  const search = page.getByRole('searchbox', { name: 'Find a device' })
  for (const query of ['tablet', namedIp, namedMac]) {
    await search.fill(query)
    await expect(namedDevice).toBeVisible()
    await expect(unnamedDevice).toBeHidden()
  }
  await search.clear()
  await expect(unnamedDevice).toBeVisible()
  const devicesRequest = /\/api\/v1\/devices\?/
  await page.route(devicesRequest, (route) => route.fulfill({
    status: 503,
    json: { error: { code: 'NATIVE_UNAVAILABLE' } },
  }))
  await button(page, 'Refresh devices').click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.locator('.device-list-meta').getByRole('status')).toHaveText('Stale')
  await expect(namedDevice).toBeVisible()
  await expect(namedDevice.getByRole('button', { name: 'Set DIRECT' })).toBeDisabled()
  await page.unroute(devicesRequest)
  unnamedIp = namedIp
  namedIp = '192.0.2.5'
  await button(page, 'Refresh devices').click()
  await expect(namedDevice).toContainText(`${namedIp} / ${namedMac}`)
  await expect(unnamedDevice).toContainText(`${unnamedIp} / ${unnamedMac}`)
  await navigate(page, 'Network')
  await page.reload()
  await expect(page.getByLabel('DHCPv4 provider')).toHaveValue('KVAZAR')
  await expect(button(page, 'Review DIRECT')).toBeDisabled()
  await page.getByLabel('DHCPv4 provider').selectOption('EXTERNAL')
  await expect(page.getByText('Stop the Kvazar DHCP service in the rollback section below before enabling router DHCP.')).toBeVisible()
  await page.getByLabel('DHCPv4 provider').selectOption('KVAZAR')
  await button(page, 'Review DHCP rollback').click()
  await confirm()
  await expect(page.getByText('Restore DHCP on the router, renew clients, and verify their upstream gateway.')).toBeVisible()
  expect(enabled).toBe(false)
  await expect(button(page, 'Review restoration of host DHCP')).toBeDisabled()
  await page.getByRole('checkbox', { name: 'Router DHCPv4 and the original router and DNS options are restored. A test lease works.' }).check()
  await button(page, 'Review restoration of host DHCP').click()
  await confirmHost()
  await expect(page.getByText('Netplan configuration restored. Waiting for the DHCPv4 lease, route and link DNS.')).toBeVisible()
  await expect(page.getByText('Previous network restored')).toBeHidden()
  hostState = 'ROLLED_BACK'
  await expect(page.getByText('Previous network restored')).toBeVisible()
  await expect(button(page, 'Review DIRECT')).toBeDisabled()
  await page.getByRole('checkbox', { name: /I restored router DHCP/ }).check()
  await button(page, 'Review DIRECT').click()
  const teardown = page.getByRole('dialog')
  await teardown.getByRole('checkbox').check()
  await teardown.getByRole('button', { name: 'Switch to DIRECT' }).click()
  await expect(page.getByText(/DIRECT verified\. Kvazar stopped scoped forwarding/)).toBeVisible()
})

test('secure bootstrap, separate login, password change, local recovery and session revocation', async ({ fixture }) => {
  const { page, origin, password, command } = fixture
  const shell = await page.goto(origin)
  expect(shell?.headers()['content-security-policy']).toContain("frame-ancestors 'none'")
  expect(await page.evaluate(() => isSecureContext)).toBe(true)
  expect(await page.evaluate(async () => (await fetch('/api/v1/status')).status)).toBe(401)
  await command('expire-setup')
  await setup(fixture)
  await expect(page.getByText(/Token invalid, expired or used/)).toBeVisible()
  const issued = (await command('reissue-setup')).token
  if (!issued) throw new Error('Fixture did not issue a replacement setup token')
  await setup(fixture, issued)
  await expect(page).toHaveURL(/\/login$/)
  expect(await page.evaluate(async () => (await fetch('/api/v1/status')).status)).toBe(401)
  await login(fixture, `Fixture-${randomBytes(18).toString('hex')}`)
  await expect(page.getByText('Sign-in failed')).toBeVisible()
  const signedIn = page.waitForResponse('**/api/v1/auth/login')
  await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  const cookies = await page.context().cookies()
  expect(cookies.some(({ httpOnly, secure }) => httpOnly && secure)).toBe(true)
  const cookieAttributes = (await (await signedIn).headerValues('set-cookie')).map(
    (header) => header.split(';').slice(1).map((attribute) => attribute.trim().toLowerCase()),
  )
  expect(cookieAttributes.some((attributes) => ['httponly', 'secure', 'samesite=strict'].every((flag) => attributes.includes(flag)))).toBe(true)
  expect(await page.evaluate(() => ({ local: Object.keys(localStorage).sort(), session: Object.keys(sessionStorage) }))).toEqual({
    local: ['kvazar.language', 'kvazar.theme'], session: [],
  })
  await page.getByRole('link', { name: 'Account', exact: true }).click()
  await page.getByRole('link', { name: 'Change password' }).click()
  const changed = `Fixture-${randomBytes(18).toString('hex')}`
  await page.getByLabel('Current password').fill(password)
  await page.getByLabel('New password', { exact: true }).fill(changed)
  await page.getByLabel('Confirm password').fill(changed)
  await button(page, 'Save new password').click()
  await expect(page).toHaveURL(/\/login$/)
  await login(fixture, changed)
  await expect(page.getByText('Too many attempts')).toBeVisible()
  await command('elapse-auth-window')
  await login(fixture, changed)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  const recovery = (await command('recover')).token
  if (!recovery) throw new Error('Fixture did not issue a recovery token')
  await page.reload()
  await expect(name(page, 'Recover administrator access')).toBeVisible()
  const replacement = `Fixture-${randomBytes(18).toString('hex')}`
  await page.getByLabel('Recovery token').fill(recovery)
  await page.getByLabel('New password', { exact: true }).fill(replacement)
  await page.getByLabel('Confirm password').fill(replacement)
  await button(page, 'Save new password').click()
  await expect(page).toHaveURL(/\/login$/)
  await login(fixture, replacement)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  expect(await page.evaluate((token) => !document.body.textContent?.includes(token), recovery)).toBe(true)
})

test('first connection, priority Stop and a separately confirmed DIRECT for the enrolled client', async ({ fixture }) => {
  const { page, command } = fixture
  await setup(fixture); await login(fixture)
  await prepareConnection(page)
  await page.goto(`${fixture.origin}/onboarding`)
  await start(page)
  await expect(page.getByText('TEST local proxy listeners verified')).toBeVisible()
  await awaitStatus(page, { host: { effective_mode: 'TEST' }, runtime: { value: 'READY' } })
  await page.getByRole('link', { name: 'Open Overview' }).click()
  const stopKeys: (string | undefined)[] = []
  await page.route('**/api/v1/runtime/stop', async (route) => {
    stopKeys.push(route.request().headers()['idempotency-key'])
    if (stopKeys.length > 1) { await route.continue(); return }
    const relay = await request.newContext({ ignoreHTTPSErrors: true })
    try {
      const headers = await route.request().allHeaders()
      const cookies = await page.context().cookies(fixture.origin)
      headers.cookie ??= cookies.map(({ name, value }) => `${name}=${value}`).join('; ')
      const accepted = await relay.post(`${fixture.origin}/api/v1/runtime/stop`, {
        headers, data: route.request().postData() ?? '{}',
      })
      expect(accepted.status()).toBe(202)
    } finally { await relay.dispose() }
    await route.abort('connectionreset')
  })
  await stopProxy(page, 'TEST')
  await button(page, 'Retry the same request').click()
  await expect.poll(() => stopKeys.length).toBe(2)
  expect(stopKeys[0]).toBeTruthy()
  expect(stopKeys[0]).toBe(stopKeys[1])
  await page.unroute('**/api/v1/runtime/stop')
  await awaitStatus(page, { host: { effective_mode: 'TEST' }, runtime: { value: 'STOPPED' }, protection: { value: 'OFF' } })
  await navigate(page, 'Network')
  await expect(name(page, 'Enroll an IPv4 device')).toBeVisible()
  await page.locator('section').filter({ has: name(page, 'Enroll an IPv4 device') }).getByLabel('Interface').selectOption('lan0')
  await page.getByLabel('Client IPv4').fill('192.0.2.24')
  await page.getByLabel('Client MAC').fill('02:00:00:00:00:24')
  await page.getByRole('checkbox', { name: /I will change the IPv4 route/ }).check()
  const reviewGateway = button(page, 'Review GATEWAY plan')
  await expect(reviewGateway).toBeEnabled()
  await reviewGateway.press('Enter')
  const enrollment = page.getByRole('dialog')
  await expect(enrollment.getByText('TEST → GATEWAY')).toBeVisible()
  await enrollment.getByRole('button', { name: 'Apply GATEWAY plan', exact: true }).click()
  await expect(page.getByText('Guard verified. Start the proxy separately.')).toBeVisible()
  await awaitStatus(page, { host: { effective_mode: 'GATEWAY' }, runtime: { value: 'STOPPED' }, protection: { value: 'GUARDED' }, device_count: { value: 1 } })
  await navigate(page, 'Overview')
  await command('hold-next-start')
  await start(page)
  await awaitStatus(page, { requested_running: false, runtime: { value: 'STARTING' } })
  await stopProxy(page, 'GATEWAY')
  await expect(page.getByRole('link', { name: 'View queued Stop' })).toBeVisible()
  await command('release-start')
  await awaitStatus(page, { host: { effective_mode: 'GATEWAY' }, requested_running: false, runtime: { value: 'STOPPED' }, protection: { value: 'GUARDED' }, device_count: { value: 1 } })
  await expect(page.locator('.badge').getByText('Superseded', { exact: true })).toBeVisible()
  await navigate(page, 'Devices')
  await expect(name(page, 'Enrolled client')).toBeVisible()
  await expect(page.getByText('192.0.2.24 / 02:00:00:00:00:24')).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('navigation', { name: 'Phone navigation' }).getByRole('link', { name: 'More' }).click()
  await page.locator('main').getByRole('link', { name: 'Network', exact: true }).click()
  const review = button(page, 'Review DIRECT')
  await expect(review).toBeEnabled()
  await review.press('Enter')
  const direct = page.getByRole('dialog')
  await expect(direct.getByText('GATEWAY → DIRECT')).toBeVisible()
  expect((await direct.boundingBox())?.width).toBeLessThan(390)
  await expect(direct.getByRole('button', { name: 'Switch to DIRECT', exact: true })).toBeDisabled()
  await direct.getByRole('button', { name: 'Cancel' }).click()
  await expect(review).toBeFocused()
  await review.click()
  await direct.getByRole('checkbox', { name: /client’s upstream route/ }).check()
  await direct.getByRole('button', { name: 'Switch to DIRECT', exact: true }).click()
  await expect(page.getByText('DIRECT verified · Restore the client’s upstream route')).toBeVisible()
  await awaitStatus(page, { host: { effective_mode: 'DIRECT' }, runtime: { value: 'STOPPED' }, protection: { value: 'OFF' }, device_count: { value: 0 } })
})

test('a DIRECT plan requires fresh review after expiry or session loss', async ({ fixture }) => {
  const { page, command } = fixture
  await setup(fixture); await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  await navigate(page, 'Network')
  await page.clock.install()
  await button(page, 'Review DIRECT').click()
  const direct = page.getByRole('dialog')
  await expect(direct).toBeVisible()
  await page.clock.fastForward(301_000)
  await expect(direct).toBeHidden()
  await expect(page.getByText('Plan expired. Prepare and review a new plan.')).toBeVisible()
  await page.clock.setSystemTime(Date.now())
  await page.reload()
  await expect(name(page, 'Network')).toBeVisible()
  await awaitStatus(page, { host: { effective_mode: 'TEST' } })
  await button(page, 'Review DIRECT').click()
  await expect(direct).toBeVisible()
  await direct.getByRole('checkbox').check()
  await command('expire-sessions')
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(name(page, 'Sign in')).toBeVisible()
  await login(fixture)
  await expect(name(page, 'Network')).toBeVisible()
  await expect(direct).toBeHidden()
  await button(page, 'Review DIRECT').click()
  await expect(direct.getByRole('checkbox')).not.toBeChecked()
  await direct.getByRole('button', { name: 'Cancel' }).click()
  await awaitStatus(page, { host: { effective_mode: 'TEST' } })
})

test('routing draft validation, ordering, import and genuine P1 gate', async ({ fixture }) => {
  const { page } = fixture
  await setup(fixture); await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  await navigate(page, 'Routing')
  async function add(ruleName: string) {
    await button(page, 'Add rule').click()
    await page.getByLabel('Name', { exact: true }).fill(ruleName)
    await page.getByLabel('Match value').fill(`${ruleName.toLowerCase()}.example.invalid`)
    await page.getByLabel('Decision').selectOption('BLOCK')
    await button(page, 'Review rule').click()
    await button(page, 'Apply change').click()
    await expect(page.locator('.list-row').getByText(new RegExp(`· ${ruleName}$`))).toBeVisible()
  }
  await add('Alpha'); await add('Bravo')
  await page.locator('.list-row').filter({ hasText: 'Bravo' }).getByRole('button', { name: 'Move up' }).click()
  await expect(page.getByRole('list').getByRole('listitem').first()).toHaveText('Bravo')
  await button(page, 'Validate').click()
  await expect(button(page, 'Apply change')).toBeEnabled()
  await button(page, 'Apply change').click()
  await expect(page.locator('.list-row').first()).toContainText('Bravo')
  await button(page, 'Import').click()
  await page.getByLabel('Rules JSON').setInputFiles({ name: 'rules.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({
    format_version: 1, rules: [{ name: 'Replacement', kind: 'exact-domain', value: 'work.example.invalid', action: 'DIRECT', enabled: true }],
  })) })
  await button(page, 'Review import').click()
  await expect(page.getByText('Replace all 2 existing local rules with 1 imported rules.')).toBeVisible()
  await button(page, 'Apply change').click()
  await expect(page.locator('.list-row')).toHaveCount(1)
  await expect(page.locator('.list-row')).toContainText('Replacement')
  await button(page, 'Effective').click()
  await expect(page.getByText('No verified effective routing snapshot')).toBeVisible()
  await navigate(page, 'Updates')
  await expect(page.getByText('Availability unreported', { exact: true }).first()).toBeVisible()
  await expect(page.getByText('sudo kvazar-gateway update', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Roll back bundle' })).toHaveCount(0)
  const responses = await page.evaluate(async () => {
    const paths = ['events', 'diagnostics/export', 'settings/host', 'settings/preferences', 'settings/origin']
    return Promise.all(paths.map(async (path) => {
      const response = await fetch(`/api/v1/${path}`)
      return { status: response.status, body: await response.json() }
    }))
  })
  for (const response of responses) expect(response).toMatchObject({ status: 409, body: { error: { code: 'CAPABILITY_UNAVAILABLE' } } })
})

test('routing summaries and provenance are shown for the active generation', async ({ fixture }) => {
  const { page } = fixture
  await setup(fixture); await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  await navigate(page, 'Routing')
  const status = await publicStatus(page)
  const profileId = 'synthetic-profile'
  const generation = 'a'.repeat(64)
  let matches = true
  const pageOf = (items: unknown[]) => ({ items, next_cursor: null, revision: status.revision })
  const provider = { rule_id: null, order: 1, origin: 'PROVIDER', target: 'DIRECT', match: null,
    reason_code: 'OPAQUE_CONDITION', conditions: [
      { kind: 'domain', values: ['geosite:test', 'full:other.example'], remaining: 1 },
      { kind: 'ip', values: ['geoip:private', '192.0.2.0/24'], remaining: 0 },
      { kind: 'port', values: ['443'], remaining: 0 },
      { kind: 'protocol', values: ['tls'], remaining: 0 },
    ] }
  await page.route('**/api/v1/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/status')) return route.fulfill({ json: { ...status, requested_running: true,
      runtime: { state: 'AVAILABLE', observed_at: status.observed_at, value: 'READY' }, active_selection: {
      state: 'AVAILABLE', observed_at: status.observed_at, value: { generation_id: generation, selection: status.selection },
    } } })
    if (path.endsWith('/profiles')) return route.fulfill({ json: pageOf([{ profile_id: profileId, name: 'Synthetic profile' }]) })
    if (path.endsWith('/routing/views/source')) return route.fulfill({ json: pageOf([provider]) })
    if (path.endsWith('/routing/views/effective')) {
      const generation_id = matches ? generation : 'b'.repeat(64)
      return route.fulfill({ json: pageOf([
        { ...provider, origin: 'SYSTEM', target: 'BLOCK', order: 1, generation_id },
        { ...provider, origin: 'LOCAL', target: 'BALANCER', order: 2, generation_id },
        { ...provider, order: 3, generation_id },
      ]) })
    }
    return route.fallback()
  })

  await button(page, 'Provider source').click()
  await page.getByLabel('Provider profile').selectOption(profileId)
  const rows = page.locator('.list-row')
  await expect(rows).toHaveCount(1)
  for (const text of ['1 · Provider', 'geosite:test, full:other.example', '… +1', 'geoip:private, 192.0.2.0/24',
    'Ports · 443', 'Protocols · tls', 'Some conditions could not be described.']) {
    await expect(rows.first()).toContainText(text)
  }
  await button(page, 'Effective').click()
  await expect(rows).toHaveCount(3)
  await expect(rows.nth(0)).toContainText('1 · System')
  await expect(rows.nth(1)).toContainText('2 · Local')
  await expect(rows.nth(1)).toContainText('VPN balancer')
  await expect(rows.nth(2)).toContainText('3 · Provider')
  matches = false
  await button(page, 'Local rules').click()
  await button(page, 'Effective').click()
  await expect(page.getByText('No verified effective routing snapshot')).toBeVisible()
  await expect(rows).toHaveCount(0)
  matches = true
  await button(page, 'Reload rules').click()
  await expect(rows).toHaveCount(3)
})

test('both languages and three themes at 320, 390, 768 and 1440 CSS pixels', async ({ fixture }) => {
  const { page } = fixture
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.setViewportSize({ width: 320, height: 900 })
  await page.goto(fixture.origin)
  await page.getByLabel('Language', { exact: true }).selectOption('ru')
  await expect(name(page, 'Создать администратора')).toBeVisible()
  await page.getByLabel('Тема', { exact: true }).selectOption('LIGHT')
  await expect(page.locator('body')).toHaveCSS('background-color', 'rgb(243, 245, 251)')
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(320)
  await page.getByLabel('Язык', { exact: true }).selectOption('en')
  await page.setViewportSize({ width: 1440, height: 900 })
  await setup(fixture); await login(fixture)
  await expect(name(page, 'Set up the first connection')).toBeVisible()
  await navigate(page, 'Overview')
  await expect(name(page, 'Gateway mode')).toBeVisible()
  await page.keyboard.press('Tab')
  const modeDetails = page.locator('summary').filter({ hasText: 'Mode details' })
  await expect(modeDetails).toBeFocused()
  expect(await modeDetails.evaluate((el) => getComputedStyle(el).outlineStyle)).toBe('solid')
  for (const width of [320, 390, 768, 1440]) {
    await page.setViewportSize({ width, height: 900 })
    for (const language of ['en', 'ru']) {
      await page.locator('.utilities select').first().selectOption(language)
      await expect(page.locator('html')).toHaveAttribute('lang', language)
      await expect(name(page, language === 'ru' ? 'Обзор' : 'Overview')).toBeVisible()
      for (const [theme, scheme, color] of [
        ['DARK', 'light', 'rgb(10, 16, 32)'], ['LIGHT', 'dark', 'rgb(243, 245, 251)'],
        ['SYSTEM', 'light', 'rgb(243, 245, 251)'], ['SYSTEM', 'dark', 'rgb(10, 16, 32)'],
      ] as const) {
        await page.emulateMedia({ colorScheme: scheme })
        await page.locator('.utilities select').last().selectOption(theme)
        await expect(page.locator('body')).toHaveCSS('background-color', color)
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(width)
        if (width < 768) {
          const phone = page.locator('.mobile-nav')
          await phone.getByRole('link', { name: language === 'ru' ? 'Ещё' : 'More' }).click()
          await checkNavigation(page)
          await phone.getByRole('link', { name: language === 'ru' ? 'Обзор' : 'Overview' }).click()
        } else if (width === 1440) {
          await checkNavigation(page)
          await expect(page.locator('.rail').getByRole('link', { name: 'Kvazar Gateway' })).toBeVisible()
        }
      }
    }
    if (width < 768) {
      await page.getByRole('navigation', { name: 'Навигация телефона' }).getByRole('link', { name: 'Ещё' }).click()
      await expect(page.getByRole('navigation', { name: 'Основная навигация' }).getByRole('link', { name: 'Сеть' }).last()).toBeVisible()
      await page.getByRole('navigation', { name: 'Навигация телефона' }).getByRole('link', { name: 'Обзор' }).click()
    } else if (width === 768) {
      const menu = button(page, 'Меню')
      await menu.click(); await expect(menu).toHaveAttribute('aria-expanded', 'true')
      await menu.click()
    }
  }
  expect(errors).toEqual([])
})

async function checkNavigation(page: Page) {
  const nav = page.locator('nav.navigation:visible')
  const heading = nav.getByRole('heading').first()
  const background = await heading.evaluate((item) => getComputedStyle(item).backgroundColor)
  await heading.hover()
  await expect(heading).toHaveCSS('background-color', background)
  await expect(heading).toHaveCSS('cursor', 'default')
  expect(await heading.evaluate((item) => item.tabIndex)).toBe(-1)
  const rows = await nav.locator('a').evaluateAll((links) => links.map((link) => {
    const row = link.getBoundingClientRect()
    const [label, chevron] = Array.from(link.children, (item) => item.getBoundingClientRect())
    return { right: row.right - chevron.right, left: label.left - row.left, gap: chevron.left - label.right,
      alignment: Math.abs(chevron.top + chevron.height / 2 - (row.top + row.height / 2)) }
  }))
  expect(rows.length).toBeGreaterThan(5)
  expect(rows.every((row) => row.right >= 11 && row.left === 11 && row.gap >= 12 && row.alignment < 1)).toBe(true)
  expect(new Set(rows.map((row) => row.right)).size).toBe(1)
}
