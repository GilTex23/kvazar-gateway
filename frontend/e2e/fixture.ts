import { chromium, expect, test as base, webkit, type Page } from '@playwright/test'
import { execFileSync, spawn } from 'node:child_process'
import { createHash, randomBytes } from 'node:crypto'
import { mkdtemp, readFile, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { createInterface } from 'node:readline'

type Fixture = {
  page: Page; origin: string; token: string; password: string; publicCA: Buffer; command: (name: string) => Promise<{ token?: string; done?: boolean }>
}
const root = resolve(import.meta.dirname, '..', '..')
const openssl = (args: string[], input?: Buffer) => execFileSync(process.env.KVAZAR_OPENSSL ?? 'openssl', args, { input, stdio: ['pipe', 'pipe', 'pipe'] })

export const test = base.extend<{ fixture: Fixture }>({
  fixture: async ({ browserName }, use) => {
    const work = await mkdtemp(join(tmpdir(), 'kvazar-panel-'))
    const cert = join(work, 'panel.pem')
    const key = join(work, 'panel.key')
    try {
      openssl(['req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1', '-subj', '/CN=127.0.0.1',
        '-addext', 'subjectAltName=IP:127.0.0.1,DNS:localhost', '-keyout', key, '-out', cert])
      const publicCA = await readFile(cert)
      const publicKey = openssl(['x509', '-pubkey', '-noout', '-in', cert])
      const spki = createHash('sha256').update(openssl(['pkey', '-pubin', '-outform', 'der'], publicKey)).digest('base64')
      const processPath = process.env.KVAZAR_TEST_PYTHON ?? (process.platform === 'win32' ? '.venv/Scripts/python.exe' : 'python3')
      const child = spawn(processPath.startsWith('.') ? resolve(root, processPath) : processPath,
        [resolve(root, 'frontend/e2e/serve_panel.py'), work, resolve(root, 'frontend/dist')], {
          cwd: root, env: { ...process.env, PYTHONPATH: root }, stdio: ['pipe', 'pipe', 'pipe'],
        })
      const lines = createInterface({ input: child.stdout })
      // Only fixed fixture metadata goes through this private pipe. Keep tokens out of reporter output.
      let stderr = ''
      child.stderr.on('data', (data: Buffer) => { stderr = (stderr + data.toString('utf8')).slice(-4000) })
      const messages = lines[Symbol.asyncIterator]()
      const ended = new Promise<void>((complete) => { child.once('close', () => complete()) })
      try {
        const startup = await Promise.race([messages.next(), ended.then(() => { throw new Error(`HTTPS fixture did not start\n${stderr}`) })])
        if (startup.done || typeof startup.value !== 'string') throw new Error(`HTTPS fixture did not start\n${stderr}`)
        const { origin, token }: { origin: string; token: string } = JSON.parse(startup.value)
        const isWebKit = browserName === 'webkit'
        const browser = isWebKit ? await webkit.launch() :
          await chromium.launch({ channel: 'chrome', executablePath: process.env.KVAZAR_CHROME_PATH,
            args: [`--ignore-certificate-errors-spki-list=${spki}`] })
        try {
          const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, timezoneId: 'Asia/Vladivostok',
            ignoreHTTPSErrors: isWebKit })
          const page = await context.newPage()
          await use({ page, origin, token, publicCA, password: `Fixture-${randomBytes(18).toString('hex')}`, command: async (name) => {
            child.stdin.write(`${name}\n`)
            const response = await messages.next()
            if (response.done || typeof response.value !== 'string') throw new Error('Fixture command could not complete')
            return JSON.parse(response.value)
          } })
        } finally { await browser.close() }
      } finally { lines.close(); child.kill(); await ended }
    } finally { await rm(work, { recursive: true, force: true, maxRetries: 5 }) }
  },
})

export async function setup({ page, origin, token, password }: Fixture, override = token) {
  await page.goto(origin)
  await expect(page.getByRole('heading', { name: 'Create administrator' })).toBeVisible()
  await page.getByLabel('Setup token').fill(override)
  await page.getByLabel('Username').fill('operator')
  await page.getByLabel('New password', { exact: true }).fill(password)
  await page.getByLabel('Confirm password').fill(password)
  await page.getByRole('button', { name: 'Create administrator' }).click()
}

export async function login({ page, password }: Fixture, override = password) {
  await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible()
  await page.getByLabel('Username').fill('operator')
  await page.getByLabel('Password', { exact: true }).fill(override)
  await page.getByRole('button', { name: 'Sign in' }).click()
}

export async function publicStatus(page: Page) {
  return page.evaluate(async () => {
    const response = await fetch('/api/v1/status')
    if (!response.ok) throw new Error(`Status returned ${response.status}`)
    return response.json()
  })
}
