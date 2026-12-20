import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './tests',
  fullyParallel: true,
  workers: 2,
  use: { baseURL: 'http://127.0.0.1:5177', browserName: 'chromium', trace: 'retain-on-failure' },
  webServer: { command: 'npm run dev -- --mode e2e --port 5177 --bypass-lock', url: 'http://127.0.0.1:5177', reuseExistingServer: false },
})
