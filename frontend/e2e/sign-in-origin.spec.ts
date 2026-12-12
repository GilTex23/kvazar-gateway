import { expect } from '@playwright/test'
import { login, setup, test } from './fixture'

for (const host of ['localhost', '127.0.0.1']) {
  test(`HTTPS sign-in, session persistence and an authenticated write on ${host}`, async ({ fixture }) => {
    const { page } = fixture
    const url = new URL(fixture.origin)
    url.hostname = host
    const origin = url.origin
    await page.setViewportSize({ width: 390, height: 844 })
    await setup({ ...fixture, origin })
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()

    if (process.env.KVAZAR_E2E_BROWSER === 'webkit') {
      const inherited = await page.evaluate(async () => {
        const reply = await fetch('/api/v1/auth/login', {
          method: 'POST', mode: 'same-origin', headers: { 'Content-Type': 'application/json' },
          body: '{}',
        })
        return { status: reply.status, origin: reply.headers.get('x-fixture-origin'),
          reason: (await reply.json()).error.code }
      })
      expect(inherited).toEqual({ status: 403, origin: 'null', reason: 'ORIGIN_DENIED' })
    }

    const signedIn = page.waitForResponse((response) =>
      response.url() === `${origin}/api/v1/auth/login` && response.request().method() === 'POST')
    await login(fixture)
    const response = await signedIn
    expect(response.status()).toBe(200)
    expect(response.headers()['x-fixture-origin']).toBe(origin)
    expect(response.headers()['x-fixture-authority']).toBe(url.host)
    expect(response.headers()['x-fixture-forwarded-proto']).toBe('https')
    expect(response.headers()['x-fixture-lan-client']).toBe('127.0.0.1')
    await expect(page.getByRole('heading', { name: 'Set up the first connection' })).toBeVisible()
    await page.reload()
    await expect(page.getByRole('heading', { name: 'Set up the first connection' })).toBeVisible()

    await page.goto(`${origin}/routing`)
    await page.getByRole('button', { name: 'Add rule', exact: true }).click()
    await page.getByLabel('Name', { exact: true }).fill('Synthetic WebKit rule')
    await page.getByLabel('Match value').fill('browser-fixture.example.invalid')
    await page.getByLabel('Decision').selectOption('BLOCK')
    await page.getByRole('button', { name: 'Review rule', exact: true }).click()
    const updated = page.waitForResponse((response) =>
      response.url() === `${origin}/api/v1/routing/rules` && response.request().method() === 'PATCH')
    await page.getByRole('button', { name: 'Apply change', exact: true }).click()
    expect((await updated).status()).toBe(202)
    await expect(page.locator('.list-row')).toContainText('Synthetic WebKit rule')

    await page.goto(`${origin}/account`)
    const signedOut = page.waitForResponse((response) =>
      response.url() === `${origin}/api/v1/auth/logout` && response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Sign out' }).click()
    expect((await signedOut).status()).toBe(204)
    await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  })
}
