import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }
const other = { ...org, id: id(2), name: 'Cedar', slug: 'cedar' }
const published = { id: id(4), org_id: org.id, kb_id: id(3), name: 'Support', public_id: 'Support', status: 'PUBLISHED', revision: 2,
  settings: { language: 'en', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }
const draft = { ...published, id: id(5), name: 'Sales draft', public_id: 'Sales', status: 'DRAFT' }
const secret = `mr_live_0123456789ab_${'S'.repeat(43)}`
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total_pages: items.length ? 1 : 0 })

async function setup(page: Page, role = 'OWNER', options: { createGate?: Promise<void> } = {}) {
  const keys: any[] = []
  const writes: { method: string; path: string; body: any }[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const path = new URL(req.url()).pathname
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [{ ...org, role }, other] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: pageOf([published, draft]) })
    if (path.endsWith('/api-keys') && req.method() === 'GET') return route.fulfill({ json: pageOf(keys) })
    // EXT-01.3.B/D panels on the same page.
    if (path.endsWith('/tools')) return route.fulfill({ json: pageOf([]) })
    if (path.endsWith('/credentials')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/verification-issuers')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/api-keys') && req.method() === 'POST') {
      const body = req.postDataJSON(); writes.push({ method: 'POST', path, body })
      if (options.createGate) await options.createGate
      const key = { id: id(20 + keys.length), name: body.name, prefix: '0123456789ab', scopes: body.scopes, assistant_ids: body.assistant_ids,
        created_at: '2026-12-20T18:00:00Z', revoked_at: null, last_used_at: null }
      keys.unshift(key)
      return route.fulfill({ status: 201, json: { ...key, api_key: secret } })
    }
    if (/\/api-keys\/[0-9a-f-]+$/.test(path) && req.method() === 'DELETE') {
      writes.push({ method: 'DELETE', path, body: null })
      const key = keys.find(k => path.endsWith(k.id)); if (key) key.revoked_at = '2026-12-20T19:00:00Z'
      return route.fulfill({ status: 204 })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  return { keys, writes }
}
async function openIntegration(page: Page) {
  await page.getByRole('button', { name: 'Integration', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'API keys', exact: true })).toBeVisible()
}

test('owner creates a key limited to chosen assistants and sees the secret exactly once', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const { writes } = await setup(page)
  await openIntegration(page)
  await expect(page.getByRole('heading', { name: 'No API keys yet' })).toBeVisible()
  await page.getByRole('button', { name: 'Create API key', exact: true }).click()
  const form = page.getByRole('form', { name: 'Create API key' })
  await form.getByLabel('Key name').fill('  Store backend ')
  await expect(form.getByRole('button', { name: 'Create API key' })).toBeDisabled()
  await form.getByRole('checkbox', { name: /Sales draft/ }).check()
  await form.getByRole('button', { name: 'Create API key' }).click()
  const card = page.getByRole('alert').filter({ hasText: 'Copy your API key now' })
  await expect(card.getByText(secret)).toBeVisible()
  expect(writes).toEqual([{ method: 'POST', path: `/api/v1/organizations/${org.id}/api-keys`,
    body: { name: 'Store backend', scopes: ['chat:write'], assistant_ids: [draft.id] } }])
  await card.getByRole('button', { name: /^Copy/ }).click()
  await expect(card.getByRole('button', { name: /^Copy/ })).toHaveText('Copied')
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(secret)
  await card.getByRole('button', { name: 'I’ve stored it safely' }).click()
  await expect(page.getByText(secret)).toHaveCount(0)
  await expect(page.getByText('mr_live_0123456789ab_••••')).toBeVisible()
  await expect(page.locator('.key-card').getByText('Sales draft')).toBeVisible()
  expect(await page.content()).not.toContain('S'.repeat(43))
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length }))).toEqual({ local: 0, session: 0 })
})

test('revoke needs confirmation, cancel sends nothing, and a revoked key cannot be revoked again', async ({ page }) => {
  const { writes } = await setup(page)
  await openIntegration(page)
  await page.getByRole('button', { name: 'Create API key', exact: true }).click()
  const form = page.getByRole('form', { name: 'Create API key' })
  await form.getByLabel('Key name').fill('Old backend')
  await form.getByRole('checkbox', { name: /Support/ }).check()
  await form.getByRole('button', { name: 'Create API key' }).click()
  await page.getByRole('button', { name: 'I’ve stored it safely' }).click()
  await page.getByRole('button', { name: 'Revoke', exact: true }).click()
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  expect(writes.filter(w => w.method === 'DELETE')).toHaveLength(0)
  await page.getByRole('button', { name: 'Revoke', exact: true }).click()
  await expect(page.getByText('Requests using it stop working immediately.', { exact: false })).toBeVisible()
  await page.getByRole('button', { name: 'Revoke key', exact: true }).click()
  await expect(page.getByText('Key revoked.')).toBeVisible()
  await expect(page.locator('.key-card .badge')).toHaveText('Revoked')
  await expect(page.getByRole('button', { name: 'Revoke', exact: true })).toHaveCount(0)
  expect(writes.filter(w => w.method === 'DELETE').map(w => w.path)).toEqual([`/api/v1/organizations/${org.id}/api-keys/${id(20)}`])
})

test('snippets use the chosen assistant and URL, never a secret, and reject unsafe URLs', async ({ page }) => {
  await setup(page)
  await openIntegration(page)
  const box = page.getByRole('region', { name: 'Connect your server' })
  await expect(box.getByLabel('Assistant')).toHaveValue(published.id)
  await expect(box.locator('pre').first()).toContainText(`"assistant_id":"${published.id}"`)
  await box.getByLabel('API base URL').fill('https://api.nour.example/')
  await expect(box.locator('pre').first()).toContainText(`'https://api.nour.example/api/v1/chat'`)
  await box.getByRole('button', { name: 'Laravel', exact: true }).click()
  for (const file of ['.env', 'config/services.php', 'app/Services/SanadClient.php', 'app/Services/SanadException.php',
    'app/Http/Controllers/SupportChatController.php', 'routes/web.php', 'resources/views/support.blade.php'])
    await expect(box.getByText(file, { exact: true })).toBeVisible()
  await expect(box.getByText(`SANAD_ASSISTANT_ID=${published.id}`)).toBeVisible()
  await box.getByLabel('Assistant').selectOption(draft.id)
  await expect(box.getByText(`SANAD_ASSISTANT_ID=${draft.id}`)).toBeVisible()
  expect(await box.innerText()).not.toMatch(/mr_live_[a-f0-9]{12}_[A-Za-z0-9_-]{43}/)
  await box.getByLabel('API base URL').fill("javascript:alert('x')")
  await expect(box.getByText('Enter an http(s) address without query or credentials.')).toBeVisible()
  await expect(box.locator('pre')).toHaveCount(0)
})

test('editors and viewers cannot open key management', async ({ page }) => {
  await setup(page, 'EDITOR')
  await expect(page.getByRole('button', { name: 'Integration', exact: true })).toBeDisabled()
})

test('switching organization while a key is being issued drops the late secret', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await setup(page, 'OWNER', { createGate: gate })
  await openIntegration(page)
  await page.getByRole('button', { name: 'Create API key', exact: true }).click()
  const form = page.getByRole('form', { name: 'Create API key' })
  await form.getByLabel('Key name').fill('Racing key')
  await form.getByRole('checkbox', { name: /Support/ }).check()
  await form.getByRole('button', { name: 'Create API key' }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(other.id)
  release()
  await expect(page.getByRole('heading', { name: 'API keys', exact: true })).toBeVisible()
  await page.waitForTimeout(300)
  await expect(page.getByText(secret)).toHaveCount(0)
})

test('Arabic mobile layout keeps code inside its own scroll area', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await setup(page)
  await openIntegration(page)
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.getByRole('heading', { name: 'مفاتيح API', exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Laravel', exact: true }).click()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: 'test-results/mr28-integration-ar-mobile.png', fullPage: true })
})

test('integration sub-pages show one section at a time and the chosen language survives reload', async ({ page }) => {
  await setup(page)
  await openIntegration(page)
  await expect(page.getByRole('region', { name: 'Website widget' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Tools', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'API keys', exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Tools', exact: true })).toHaveAttribute('aria-current', 'page')
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.getByRole('button', { name: 'الأدوات', exact: true })).toHaveAttribute('aria-current', 'page')
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  // Only the language preference is stored: no tokens or account data.
  expect(await page.evaluate(() => ({ ...localStorage }))).toEqual({ 'sanad.locale': 'ar' })
  await page.reload()
  await expect(page.getByRole('heading', { name: 'أهلًا بعودتك' })).toBeVisible()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await page.getByRole('button', { name: 'English' }).click()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
})
