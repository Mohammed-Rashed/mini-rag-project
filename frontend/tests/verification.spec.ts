import { expect, test } from '@playwright/test'
// EXT-02.A: owner manages customer verification issuers against a mocked API.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total: items.length, total_pages: items.length ? 1 : 0 })
const FIRST = 'A'.repeat(43), SECOND = 'B'.repeat(43)

test('owner creates an issuer, sees its secret once, replaces and revokes it', async ({ page }) => {
  let issuer: any = null
  const writes: any[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const path = new URL(req.url()).pathname; const method = req.method()
    const body = req.postData() ? req.postDataJSON() : null
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [org] } })
    if (path.endsWith('/assistants') || path.endsWith('/api-keys') || path.endsWith('/tools')) return route.fulfill({ json: pageOf([]) })
    if (path.endsWith('/credentials')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/verification-issuers') && method === 'GET') return route.fulfill({ json: { items: issuer ? [issuer] : [] } })
    if (path.endsWith('/verification-issuers') && method === 'POST') {
      writes.push(body)
      issuer = { id: id(7), name: body.name, issuer: 'vi_abcdefghijklmnopqrstuv', audience: 'sanad', version: 1, status: 'active',
        created_at: '2026-12-21T09:00:00Z', updated_at: '2026-12-21T09:00:00Z', revoked_at: null }
      return route.fulfill({ status: 201, json: { ...issuer, secret: FIRST } })
    }
    if (path.endsWith('/rotate')) { writes.push(body); issuer = { ...issuer, version: 2 }; return route.fulfill({ json: { ...issuer, secret: SECOND } }) }
    if (path.endsWith('/revoke')) {
      writes.push(body); issuer = { ...issuer, version: 3, status: 'revoked', revoked_at: '2026-12-21T10:00:00Z' }
      return route.fulfill({ json: issuer })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  await page.getByRole('button', { name: 'Integration', exact: true }).click()
  await page.getByRole('button', { name: 'Customer verification', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Customer verification' })
  await expect(panel.getByText('No issuers yet')).toBeVisible()
  await panel.getByRole('button', { name: 'New issuer' }).click()
  await panel.getByLabel('Issuer name').fill('bad name')
  await panel.getByRole('button', { name: 'Create issuer' }).click()
  await expect(panel.getByText('Use 1–64 letters')).toBeVisible()
  await panel.getByLabel('Issuer name').fill('store_backend')
  await panel.getByRole('button', { name: 'Create issuer' }).click()
  const once = panel.getByRole('group', { name: 'Copy the secret now' })
  await expect(once.locator('pre[aria-label="Issuer secret (HS256)"]')).toHaveText(FIRST)
  await expect(once.locator('pre[aria-label="Example claims"]')).toContainText('"iss": "vi_abcdefghijklmnopqrstuv"')
  expect(writes[0]).toEqual({ name: 'store_backend' })
  await once.getByRole('button', { name: 'I’ve stored it safely' }).click()
  await expect(panel.getByText(FIRST)).toHaveCount(0)
  await expect(panel.getByText('vi_abcdefghijklmnopqrstuv')).toBeVisible()
  await panel.getByRole('button', { name: 'Replace secret' }).click()
  await panel.getByRole('group', { name: 'Replace this secret?' }).getByRole('button', { name: 'Confirm' }).click()
  await expect(panel.locator('pre[aria-label="Issuer secret (HS256)"]')).toHaveText(SECOND)
  expect(writes[1]).toEqual({ expected_version: 1 })
  await panel.getByRole('button', { name: 'I’ve stored it safely' }).click()
  await panel.getByRole('button', { name: 'Revoke' }).click()
  await panel.getByRole('group', { name: 'Revoke this issuer?' }).getByRole('button', { name: 'Confirm' }).click()
  await expect(panel.getByText('Revoked', { exact: true })).toBeVisible()
  expect(writes[2]).toEqual({ expected_version: 2 })
  await expect(page.getByText(SECOND)).toHaveCount(0)
})
