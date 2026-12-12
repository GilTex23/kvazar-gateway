import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  fullyParallel: false,
  workers: 1,
  timeout: 55_000,
  expect: { timeout: 10_000 },
  use: { browserName: process.env.KVAZAR_E2E_BROWSER === 'webkit' ? 'webkit' : 'chromium',
    actionTimeout: 12_000, trace: 'off', video: 'off', screenshot: 'off' },
})
