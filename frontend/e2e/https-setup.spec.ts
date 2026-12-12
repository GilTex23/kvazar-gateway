import { expect } from '@playwright/test'
import { X509Certificate } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { login, setup, test } from './fixture'

test('HTTPS setup downloads the public CA and displays its SHA-256 fingerprint', async ({ fixture, browserName }) => {
  const { page, origin, publicCA } = fixture
  const ca = new X509Certificate(publicCA)
  let published = false
  await setup(fixture)
  await login(fixture)
  await expect(page.getByRole('heading', { name: 'Set up the first connection' })).toBeVisible()
  expect(await page.evaluate(async () => (await fetch('/api/v1/settings/https/ca')).headers.get('X-Accel-Redirect'))).toBe('/_kvazar_public_ca')
  await page.route('**/api/v1/settings/https/ca', (route) => route.fulfill(
    published ? { body: publicCA, contentType: 'application/x-x509-ca-cert' } : { status: 404 },
  ))
  await page.getByRole('link', { name: 'Settings', exact: true }).click()
  await page.getByText('Set up this device', { exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('No public CA is published')
  await expect(page.getByRole('link', { name: 'Download CA (.cer)' })).toHaveCount(0)
  await expect(page.getByText(/Enable Full Trust for Root Certificates/)).toBeVisible()
  published = true
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(page.getByText(ca.fingerprint256, { exact: true })).toBeVisible()
  for (const [label, expected] of [['Download CA (.cer)', ca.raw], ['Download CA (.crt / PEM)', publicCA]] as const) {
    const [download] = await Promise.all([page.waitForEvent('download'), page.getByRole('link', { name: label }).click()])
    expect(await readFile(await download.path())).toEqual(expected)
  }
  if (browserName === 'chromium') await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin })
  await page.getByRole('button', { name: 'Copy fingerprint' }).click()
  if (browserName === 'chromium') {
    await expect(page.getByText('Fingerprint copied.')).toBeVisible()
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(ca.fingerprint256)
  } else {
    await expect(page.getByText(/Fingerprint copied\.|Select and copy the fingerprint above\./)).toBeVisible()
  }
  const platform = page.getByLabel('Device platform')
  for (const [name, instruction] of [['Android', 'screen lock'], ['Windows', 'Trusted Root Certification Authorities'],
    ['macOS', 'Keychain Access'], ['Linux', 'sudo update-ca-certificates']]) {
    await platform.selectOption(name)
    await expect(page.getByText(instruction, { exact: false })).toBeVisible()
  }
  await page.getByLabel('Language', { exact: true }).last().selectOption('ru')
  await expect(page.getByText('Настроить это устройство', { exact: true })).toBeVisible()
  await expect(page.getByText('Если браузер использует собственное хранилище', { exact: false })).toBeVisible()
})
