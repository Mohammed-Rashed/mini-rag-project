import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'
// UX-01: the first page of a company, against a mocked API.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const base = `/api/v1/organizations/${id(1)}`
const kb = { id: id(3), name: 'Policies', public_id: 'Policies', status: 'ACTIVE', content_epoch: 1 }
const assistant = { id: id(4), org_id: id(1), kb_id: kb.id, name: 'Support', public_id: 'Support', status: 'DRAFT', revision: 1,
  settings: { language: 'en', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }
const waiting = { id: id(7), assistant_id: assistant.id, assistant_name: 'Support', assistant_status: 'PUBLISHED', channel: 'widget', actor_kind: 'VISITOR', actor_id: 'v_1',
  source: null, message_count: 2, failed_replies: 0, preview: 'Where is my order?', created_at: '2026-12-21T09:59:00Z', updated_at: '2026-12-21T10:00:00Z',
  handoff: { state: 'waiting_for_staff', revision: 2, reason: 'customer_request', at: '2026-12-21T10:00:00Z', assigned_user_id: null, assigned_to_me: false, overdue: true } }
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total: items.length, total_pages: items.length ? 1 : 0 })
const report = { since: '2026-11-22T10:00:00Z', until: '2026-12-22T10:00:00Z', feedback: { answers: 0, up: 0, down: 0, rate: null, reasons: [] }, handoffs: { total: 0, reasons: [] },
  questions: { total: 120, recorded: 100, unknown: 20, answered: 80, tool: 0, not_found: 15, handoff: 5, answered_rate: .8, not_found_rate: .15, handoff_rate: .05 } }
const usage = { generated_at: '2026-12-22T10:00:00Z', days: 7, cost_currency: 'USD', cost_is_estimate: true, sources: [],
  policy: { revision: 1, enabled: true, period_seconds: 3600, request_limit: 100, token_limit: 1000, cost_limit_micro: 2000000, pricing_version: 'v1' },
  current_period: { period_start: '2026-12-22T10:00:00Z', period_end: '2026-12-22T11:00:00Z', admitted_operations: 10,
    accounted_tokens_including_reservations: 900, estimated_cost_micro_including_reservations: 1000, pending_operations: 0 },
  daily: [16, 17, 18, 19, 20, 21, 22].map(day => ({ date: `2026-12-${day}`, operations: day, failed_operations: 0, reported_tokens: 0, accounted_tokens: 0, estimated_cost_micro: 0, unreported_calls: 0 })) }

async function home(page: Page, role: string, changes: Record<string, object | number> = {}) {
  const calls: string[] = []
  const answers: Record<string, object | number> = { '/knowledge-bases': pageOf([kb]), '/assistants': pageOf([assistant]), '/history/conversations': pageOf([]),
    '/api-keys': pageOf([]), '/whatsapp-numbers': 503, '/inbox/summary': { waiting: 1, mine: 2, overdue: 1, alerts: [] }, '/inbox/preferences': { browser: false, sound: false },
    '/inbox/conversations': pageOf([waiting]), '/reports/questions': report, '/usage/summary': usage, ...changes }
  await page.route('**/api/v1/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'mona@example.test', memberships: [{ id: id(1), name: 'Nour', slug: 'nour', role }] } })
    const name = path.replace(base, ''), answer = answers[name] ?? 404
    if (path.startsWith(base)) calls.push(name)
    return typeof answer === 'number' ? route.fulfill({ status: answer, json: {} }) : route.fulfill({ json: answer })
  })
  await signIn(page, '/app/nour', 'mona@example.test')
  await expect(page.getByRole('heading', { name: 'Nour', level: 1 })).toBeVisible()
  return calls
}
const tile = (page: Page, name: string) => page.getByRole('region', { name: 'At a glance' }).getByRole('link', { name: new RegExp(`^${name}`) })

test('an owner sees what needs attention and the setup steps that are left', async ({ page }) => {
  await home(page, 'OWNER')
  await expect(page.getByText('One conversation is waiting for your team.')).toBeVisible()
  await expect(tile(page, 'Waiting for staff')).toContainText('11 overdue')
  await expect(tile(page, 'Customer questions')).toContainText('12080% answered')
  await expect(tile(page, 'Without an answer')).toContainText('15')
  await expect(tile(page, 'Usage')).toContainText('90%Tokens, of this period’s limit')  // the limit that is reached first
  const setup = page.getByRole('region', { name: 'Get your assistant live' })
  await expect(setup.getByText('1 of 4 done')).toBeVisible()
  await expect(setup.getByRole('link')).toHaveText(['Start', 'Start', 'Start'])
  await setup.getByRole('link', { name: 'Start: Create an assistant and publish it' }).click()
  await expect(page).toHaveURL(`/app/nour/assistants/${assistant.id}`)
  await page.goBack()
  await page.getByRole('region', { name: 'Waiting now' }).getByRole('link', { name: /Where is my order/ }).click()
  await expect(page).toHaveURL(`/app/nour/inbox/${waiting.id}`)
})

test('a part that cannot load leaves the rest, and a finished setup is not shown', async ({ page }) => {
  await home(page, 'ADMIN', { '/assistants': pageOf([{ ...assistant, status: 'PUBLISHED' }]), '/history/conversations': pageOf([waiting]), '/reports/questions': 503, '/usage/summary': 503,
    '/api-keys': pageOf([{ id: id(5), name: 'Shop', prefix: '0123456789ab', scopes: ['chat:write'], assistant_ids: [assistant.id], created_at: '2026-12-20T18:00:00Z', revoked_at: null, last_used_at: null }]) })
  await expect(tile(page, 'Waiting for staff')).toContainText('1')
  await expect(tile(page, 'Customer questions')).toContainText('—')
  await expect(tile(page, 'Usage')).toContainText('—')
  await expect(page.getByRole('region', { name: 'Waiting now' }).getByText('Where is my order?')).toBeVisible()
  await expect(page.getByRole('region', { name: 'Get your assistant live' })).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('a support agent gets the queue, and a viewer the pages to read', async ({ page }) => {
  const calls = await home(page, 'AGENT')
  await expect(tile(page, 'Overdue')).toContainText('1')
  await expect(tile(page, 'With me')).toContainText('2')
  await expect(page.getByRole('region', { name: 'Waiting now' }).getByText('Where is my order?')).toBeVisible()
  expect(calls.filter(call => !call.startsWith('/inbox/'))).toEqual([])
  await page.unrouteAll()
  const reads = await home(page, 'VIEWER')
  await expect(page.getByRole('region', { name: 'Where to start' }).getByRole('link')).toHaveText([/^Knowledge bases/, /^Assistants/])
  expect(reads).toEqual([])
})
