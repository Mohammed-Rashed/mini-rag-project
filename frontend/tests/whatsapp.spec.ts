import { expect, test } from '@playwright/test'
import { signIn } from './sign-in'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }
const assistant = { id: id(8), org_id: org.id, kb_id: id(2), name: 'Support assistant', public_id: 'support',
  status: 'PUBLISHED', revision: 1, settings: { language: 'en', tone: 'professional', fallback: 'Unavailable', top_k: 3,
    score_threshold: null, answer_cache: false } }
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total: items.length, total_pages: items.length ? 1 : 0 })

test('owner connects a number with consent, sees QR, pauses and deletes it', async ({ page }) => {
  let number: any = null
  const writes: any[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), path = new URL(req.url()).pathname, method = req.method()
    const body = req.postData() ? req.postDataJSON() : null
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [org] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: pageOf([assistant]) })
    if (path.endsWith('/api-keys') || path.endsWith('/tools')) return route.fulfill({ json: pageOf([]) })
    if (path.endsWith('/credentials') || path.endsWith('/verification-issuers')) return route.fulfill({ json: { items: [] } })
    if (path.endsWith('/whatsapp-numbers') && method === 'GET') return route.fulfill({ json: { items: number ? [number] : [] } })
    if (path.endsWith('/whatsapp-numbers') && method === 'POST') {
      writes.push(body)
      number = { id: body.request_id, assistant_id: body.assistant_id, display_name: body.display_name,
        status: 'disconnected', revision: 1, customer_identity: false, created_at: '2026-12-21T09:00:00Z' }
      return route.fulfill({ status: 201, json: number })
    }
    if (path.endsWith('/connect')) {
      writes.push(body); number = { ...number, status: 'pending_qr', revision: number.revision + 1 }
      return route.fulfill({ json: { number, qr: 'data:image/png;base64,iVBORw0KGgo=' } })
    }
    if (path.endsWith('/status')) return route.fulfill({ json: number })
    if (path.endsWith('/pause')) {
      writes.push(body); number = { ...number, status: 'paused', revision: number.revision + 1 }
      return route.fulfill({ json: number })
    }
    if (path.includes('/whatsapp-numbers/') && method === 'DELETE') {
      writes.push(body); number = null; return route.fulfill({ json: { deleted: true } })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await signIn(page, '/app/nour/integrations/whatsapp')
  const panel = page.getByRole('region', { name: 'WhatsApp numbers' })
  await panel.getByLabel('Number label').fill('Test line')
  await panel.getByLabel('WhatsApp assistant').selectOption(assistant.id)
  await expect(panel.getByRole('button', { name: 'Add number', exact: true })).toBeDisabled()
  await panel.getByLabel('I understand and accept the unofficial connection risk').check()
  await panel.getByRole('button', { name: 'Add number', exact: true }).click()
  await expect(panel.getByRole('heading', { name: 'Test line' })).toBeVisible()
  await panel.getByRole('button', { name: 'Connect / reconnect', exact: true }).click()
  await expect(panel.getByRole('img', { name: 'WhatsApp QR' })).toHaveAttribute('src', /^data:image\/png;/)
  await panel.getByRole('button', { name: 'Pause bot', exact: true }).click()
  await expect(panel.getByRole('img', { name: 'WhatsApp QR' })).toHaveCount(0)
  await expect(panel.getByText(/Bot paused/)).toBeVisible()
  await panel.getByRole('button', { name: 'Delete number', exact: true }).click()
  await panel.getByRole('group', { name: 'Delete this number and its provider connection?' }).getByRole('button', { name: 'Delete number', exact: true }).click()
  await expect(panel.getByText('No numbers connected yet.')).toBeVisible()
  expect(writes[0].accept_unofficial_risk).toBe(true)
  expect(writes.slice(1).map(v => v.expected_revision)).toEqual([1, 2, 3])
  expect(await page.evaluate(() => Object.keys(localStorage))).not.toContain('qr')
})

test('a server without WhatsApp says so, and offers nothing that cannot work', async ({ page }) => {
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [org] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: pageOf([assistant]) })
    if (path.endsWith('/whatsapp-numbers')) return route.fulfill({ status: 503, json: { error: { code: 'whatsapp_disabled' } } })
    return route.fulfill({ status: path.endsWith('/auth/refresh') ? 401 : 404, json: {} })
  })
  await signIn(page, '/app/nour/integrations/whatsapp')
  await expect(page.getByRole('heading', { name: 'WhatsApp is not set up yet' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Add number' })).toHaveCount(0)
})
