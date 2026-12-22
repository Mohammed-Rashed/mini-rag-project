import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const ME = id(9), TEAM = id(10)
const org = (role: string) => ({ id: id(1), name: 'Nour', slug: 'nour', role })
const assistant = { id: id(4), org_id: id(1), kb_id: id(3), name: 'Support', public_id: 'Support', status: 'PUBLISHED', revision: 2,
  settings: { language: 'ar', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }
const row = (n: number, extra: Record<string, unknown>) => ({ id: id(100 + n), assistant_id: assistant.id, assistant_name: 'Support',
  assistant_status: 'PUBLISHED', channel: 'dashboard', actor_kind: 'USER', actor_id: ME, source: null, message_count: 2, failed_replies: 0,
  preview: 'Question ' + n, created_at: '2026-12-20T09:00:00Z', updated_at: '2026-12-20T09:0' + n + ':00Z', ...extra })
const rows = [
  row(1, { channel: 'widget', actor_kind: 'VISITOR', actor_id: 'v_1', source: 'https://shop.example.com', preview: 'متى يصل الطلب؟', failed_replies: 1 }),
  row(2, { channel: 'api', actor_kind: 'EXTERNAL', actor_id: 'cust-42', source: 'Laravel key' }),
  row(3, { actor_id: TEAM, preview: '<img src=x onerror=alert(1)>' }),
  row(4, {}),
]
const message = (n: number, role: string, text: string, extra = {}) => ({ id: id(500 + n), sequence: n, role, text, status: 'COMPLETED',
  created_at: '2026-12-20T09:00:00Z', sources: [], ...extra })
const day = (d: number, operations: number) => ({ date: `2026-12-${String(d).padStart(2, '0')}`, operations, failed_operations: d === 20 ? 1 : 0,
  reported_tokens: operations * 100, accounted_tokens: operations * 110, estimated_cost_micro: operations * 900, unreported_calls: 0 })
const summary = (requests: number) => ({ generated_at: '2026-12-20T10:00:00Z', days: 7, cost_currency: 'USD', cost_is_estimate: true,
  policy: { revision: 3, enabled: true, period_seconds: 3600, request_limit: 100, token_limit: 100000, cost_limit_micro: 2000000, pricing_version: 'gpt-2026-12' },
  current_period: { period_start: '2026-12-20T10:00:00Z', period_end: '2026-12-20T11:00:00Z', admitted_operations: requests,
    accounted_tokens_including_reservations: 20000, estimated_cost_micro_including_reservations: 2000000, pending_operations: 1 },
  daily: [14, 15, 16, 17, 18, 19, 20].map((d, i) => day(d, [3, 0, 5, 8, 2, 0, 12][i])),
  sources: [{ source: 'widget-chat', operations: 20, failed_operations: 1, accounted_tokens: 2200, estimated_cost_micro: 18000 },
            { source: 'api-chat', operations: 10, failed_operations: 0, accounted_tokens: 1100, estimated_cost_micro: 9000 }] })

async function mock(page: Page, role = 'OWNER') {
  const calls: string[] = []
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url()); const path = url.pathname
    calls.push(path + url.search)
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: ME, email: 'owner@example.test', memberships: [org(role)] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: { items: [assistant], page: 1, page_size: 20, total_pages: 1 } })
    if (path.endsWith('/members')) return route.fulfill({ json: [{ id: ME, email: 'owner@example.test', role: 'OWNER' },
      { id: TEAM, email: 'sara@example.test', role: 'ADMIN' }] })
    if (path.endsWith('/history/conversations')) {
      const channel = url.searchParams.get('channel')
      const items = channel ? rows.filter(r => r.channel === channel) : rows
      return route.fulfill({ json: { items, page: 1, page_size: 20, total: items.length, total_pages: 1 } })
    }
    if (path.endsWith(`/history/conversations/${rows[0].id}`)) {
      const after = Number(url.searchParams.get('after'))
      return route.fulfill({ json: after === 0
        ? { ...rows[0], messages: [message(1, 'user', 'متى يصل الطلب؟'), message(2, 'assistant', 'خلال يومين.', { sources: [{ file_name: 'shipping.pdf', page: 3 }],
          feedback: { rating: 'down', reason: 'wrong', comment: '<b>المدة أسبوع</b>' } })], has_more: true, next_after: 2 }
        : { ...rows[0], messages: [message(3, 'user', 'شكرا'), message(4, 'assistant', 'Provider down', { status: 'FAILED' })], has_more: false, next_after: null } })
    }
    if (path.endsWith('/usage/summary')) return route.fulfill({ json: summary(85) })
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(id(1))
  return calls
}

test('owner filters history across channels and reads a transcript safely', async ({ page }) => {
  const calls = await mock(page)
  await page.getByRole('button', { name: 'Conversations', exact: true }).click()
  const list = page.locator('.history-list')
  await expect(list.getByText('4 conversations')).toBeVisible()
  await expect(list.getByText('Website visitor')).toBeVisible()
  await expect(list.getByText('Customer · cust-42')).toBeVisible()
  await expect(list.getByText('sara@example.test')).toBeVisible()
  await expect(list.getByText('You')).toBeVisible()
  await expect(list.getByText('<img src=x onerror=alert(1)>')).toBeVisible()
  await expect(page.locator('.history-list img')).toHaveCount(0)
  await expect(list.getByText('1 failed replies')).toBeVisible()
  expect(calls.find(c => c.includes('/history/conversations?'))).toMatch(/since=\d{4}-/)  // default: last 30 days
  await page.getByLabel('Channel').selectOption('widget')
  await expect(list.getByText('1 conversations')).toBeVisible()
  expect(calls.at(-1)).toContain('channel=widget')
  await page.getByLabel('Period').selectOption('all')
  expect(calls.at(-1)).not.toContain('since=')
  await list.getByRole('button', { name: /متى يصل الطلب/ }).click()
  const detail = page.locator('.conversation-detail')
  await expect(detail.getByText('خلال يومين.')).toBeVisible()
  await expect(detail.getByText('shipping.pdf · 3')).toBeVisible()
  await expect(detail.locator('.feedback-down')).toContainText('Wrong information')
  await expect(detail.getByText('<b>المدة أسبوع</b>')).toBeVisible()  // visitor comment stays text
  await expect(detail.getByText('https://shop.example.com')).toBeVisible()
  await detail.getByRole('button', { name: 'Load more messages' }).click()
  await expect(detail.getByText('Reply failed')).toBeVisible()
  await expect(detail.getByRole('button', { name: 'Load more messages' })).toHaveCount(0)
  expect(calls.some(c => c.includes('after=2'))).toBe(true)
})

test('usage shows limits with labelled alerts, daily chart, table and sources', async ({ page }) => {
  await mock(page)
  await page.getByRole('button', { name: 'Usage', exact: true }).click()
  const alerts = page.getByRole('alert')
  await expect(alerts.getByText('is above 80% of its limit for this period.')).toBeVisible()   // requests 85%
  await expect(alerts.getByText('has reached its limit', { exact: false })).toBeVisible()     // cost 100%
  await expect(page.getByRole('progressbar', { name: 'Requests' })).toHaveAttribute('aria-valuenow', '85')
  await expect(page.getByRole('progressbar', { name: 'Estimated cost' })).toHaveAttribute('aria-valuenow', '100')
  await expect(page.getByText('Near limit')).toBeVisible()
  await expect(page.getByText('Limit reached')).toBeVisible()
  await expect(page.getByText('Within limit')).toBeVisible()
  await expect(page.getByText('gpt-2026-12')).toBeVisible()
  await expect(page.locator('.bar-slot')).toHaveCount(7)
  await page.getByText('Daily details').click()
  await expect(page.getByRole('row', { name: /2026-12-20 12 1 1,200 1,320 \$0\.01 0/ })).toBeVisible()
  await expect(page.getByRole('row', { name: /Website widget 20 1 2,200/ })).toBeVisible()
  await expect(page.getByRole('row', { name: /API chat 10 0 1,100/ })).toBeVisible()
  await expect(page.getByText('Reported tokens come from the model provider', { exact: false })).toBeVisible()
})

test('editors cannot open history or usage', async ({ page }) => {
  const calls = await mock(page, 'EDITOR')
  await expect(page.getByRole('button', { name: 'Conversations', exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Usage', exact: true })).toBeDisabled()
  expect(calls.some(c => c.includes('/history/') || c.includes('/usage'))).toBe(false)
})

test('Arabic phone layout shows list then transcript', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mock(page)
  await page.getByRole('button', { name: 'العربية' }).click()
  await page.getByRole('button', { name: 'المحادثات', exact: true }).click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await page.locator('.conversation-row').first().click()
  await expect(page.locator('.history-list')).toBeHidden()
  await expect(page.locator('.conversation-detail')).toBeVisible()
  await page.locator('.conversation-detail .back').click()
  await expect(page.locator('.history-list')).toBeVisible()
  await page.screenshot({ path: 'test-results/mr31-history-mobile.png', fullPage: true })
})
