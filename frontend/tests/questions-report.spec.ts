import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const CHAT = id(7)
const assistant = { id: id(4), org_id: id(1), kb_id: id(3), name: 'Support', public_id: 'Support', status: 'PUBLISHED', revision: 2,
  settings: { language: 'ar', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }
const full = {
  questions: { total: 120, recorded: 115, unknown: 5, answered: 80, tool: 10, not_found: 20, handoff: 5,
    answered_rate: 90 / 115, not_found_rate: 20 / 115, handoff_rate: 5 / 115 },
  feedback: { answers: 90, up: 8, down: 4, rate: 12 / 90, reasons: [{ reason: 'not_answered', count: 2 }, { reason: 'wrong', count: 1 }, { reason: null, count: 1 }] },
  handoffs: { total: 11, reasons: [{ reason: 'unanswered', count: 6 }, { reason: 'customer_request', count: 3 }, { reason: 'topic:refund', count: 2 }] },
}
const nothing = {
  questions: { total: 0, recorded: 0, unknown: 0, answered: 0, tool: 0, not_found: 0, handoff: 0, answered_rate: null, not_found_rate: null, handoff_rate: null },
  feedback: { answers: 0, up: 0, down: 0, rate: null, reasons: [] }, handoffs: { total: 0, reasons: [] },
}
const older = { ...nothing, questions: { ...nothing.questions, total: 3, unknown: 3 } }
const asked = (question: string, times: number, extra = {}) => ({ question, times, last_asked_at: '2026-12-21T09:00:00Z', conversation_id: CHAT,
  channel: 'widget', assistant_name: 'Support', ...extra })
const first = [asked('بتوصلوا المنصورة؟', 5), asked('<img src=x onerror=alert(1)>', 3, { channel: 'whatsapp' })]
const negative = [{ message_id: id(501), answered_at: '2026-12-21T09:00:00Z', conversation_id: CHAT, question: 'السعر كام؟', answer: 'السعر 100 جنيه',
  answer_cut: true, reason: 'wrong', comment: '<b>السعر قديم</b>', assistant_name: 'Support' }]

async function mock(page: Page, { role = 'OWNER', summary = full as object, failing = false } = {}) {
  const calls: URL[] = []
  await page.route('**/api/v1/**', async route => {
    const url = new URL(route.request().url()); const path = url.pathname
    calls.push(url)
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test',
      memberships: [{ id: id(1), name: 'Nour', slug: 'nour', role }] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: { items: [assistant], page: 1, page_size: 20, total_pages: 1 } })
    if (path.endsWith('/knowledge-bases')) return route.fulfill({ json: { items: [], page: 1, page_size: 20, total_pages: 0 } })
    const n = Number(url.searchParams.get('page'))
    const listed = (items: object[], pages: number) => ({ items, page: n, page_size: 10, total: items.length, total_pages: pages })
    if (path.endsWith('/reports/questions')) return failing ? route.fulfill({ status: 503, json: { detail: 'report_timeout' } }) :
      route.fulfill({ json: { since: url.searchParams.get('since'), until: url.searchParams.get('until'), ...summary } })
    if (path.endsWith('/reports/questions/unanswered')) return route.fulfill({ json: { ...listed(n === 1 ? first : [asked('Do you ship abroad?', 1)], 2), questions: 2000, limited: true } })
    if (path.endsWith('/reports/questions/negative')) return route.fulfill({ json: listed(negative, 1) })
    if (path.endsWith(`/history/conversations/${CHAT}`)) return route.fulfill({ json: { id: CHAT, assistant_id: assistant.id, assistant_name: 'Support',
      assistant_status: 'PUBLISHED', channel: 'widget', actor_kind: 'VISITOR', actor_id: 'v_1', source: 'https://shop.example.com', message_count: 1,
      failed_replies: 0, preview: 'x', created_at: '2026-12-21T09:00:00Z', updated_at: '2026-12-21T09:00:00Z', has_more: false, next_after: null,
      messages: [{ id: id(601), sequence: 1, role: 'user', text: 'Do you ship abroad?', status: 'COMPLETED', created_at: '2026-12-21T09:00:00Z', sources: [] }] } })
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(id(1))
  return calls
}
const report = (page: Page) => page.getByRole('region', { name: 'Questions report' })
const tile = (page: Page, label: string) => page.locator('.report-tile', { has: page.getByText(label, { exact: true }) })

test('every share shows what it is a share of', async ({ page }) => {
  const calls = await mock(page)
  await page.getByRole('button', { name: 'Questions report' }).click()
  await expect(tile(page, 'Customer questions')).toContainText('1205 older, result not recorded')
  await expect(tile(page, 'Answered')).toContainText('78.3%90 of 115 questions10 from your connected systems')
  await expect(tile(page, 'No answer found')).toContainText('17.4%20 of 115 questions')
  await expect(tile(page, 'Went straight to staff')).toContainText('4.3%5 of 115 questions')
  await expect(tile(page, 'Answers rated')).toContainText('13.3%12 of 90 website answers')
  const down = page.getByRole('region', { name: 'Answers customers marked 👎' })
  await expect(down.getByText('4 of 12 ratings (33.3%)')).toBeVisible()
  await expect(down.getByRole('list', { name: 'Reasons for 👎' }).getByRole('listitem')).toContainText(['Did not answer the question2 50%', 'Wrong information1 25%', 'No reason given1 25%'])
  await expect(down.getByText('السعر 100 جنيه…')).toBeVisible()
  await expect(down.getByText('<b>السعر قديم</b>')).toBeVisible()  // customer text stays text
  const staff = page.getByRole('region', { name: 'Moved to staff, by reason' })
  await expect(staff.getByText('11 times, out of 120 questions')).toBeVisible()
  await expect(staff.getByRole('list').getByRole('listitem')).toContainText(['Assistant could not answer6 54.5%', 'Customer asked for a person3 27.3%', 'Refund / return2 18.2%'])
  await expect(page.locator('.report-list img')).toHaveCount(0)
  // All three requests describe one period, and changing a filter starts a new one from page 1.
  const reads = () => calls.filter(c => c.pathname.includes('/reports/')).map(c => c.search)
  expect(new Set(reads().map(q => q.match(/since=[^&]+&until=[^&]+/)![0])).size).toBe(1)
  await page.getByRole('group', { name: 'Questions report' }).getByLabel('Assistant').selectOption(assistant.id)
  await page.getByLabel('Period').selectOption('7')
  await expect(tile(page, 'Answered')).toBeVisible()
  const last = new URLSearchParams(calls.filter(c => c.pathname.endsWith('/reports/questions')).at(-1)!.search)
  expect(last.get('assistant_id')).toBe(assistant.id)
  expect(Date.parse(last.get('until')!) - Date.parse(last.get('since')!)).toBe(7 * 86400000)
})

test('a question opens its conversation and closing it returns to the same page of the report', async ({ page }) => {
  await mock(page)
  await page.getByRole('button', { name: 'Questions report' }).click()
  const list = page.getByRole('region', { name: 'Questions without an answer' })
  await expect(list.getByText('Asked 5 times')).toBeVisible()
  await expect(list.getByText('<img src=x onerror=alert(1)>')).toBeVisible()
  await expect(list.getByText('Grouped from the latest 2,000 unanswered questions.', { exact: false })).toBeVisible()
  await list.getByRole('button', { name: 'Next' }).click()
  await expect(list.getByText('Asked once')).toBeVisible()
  await list.getByRole('button', { name: 'Open conversation' }).click()
  await expect(page.locator('.transcript').getByText('Do you ship abroad?')).toBeVisible()
  await expect(report(page)).toBeHidden()
  await page.getByRole('button', { name: 'Back to the report' }).click()
  await expect(list.getByText('Page 2 of 2')).toBeVisible()
  await expect(list.getByRole('button', { name: 'Open conversation' })).toBeFocused()
  await list.getByRole('button', { name: 'Open knowledge bases' }).click()
  await expect(page.getByRole('heading', { name: 'Knowledge bases' }).first()).toBeVisible()
})

test('nothing asked, or nothing recorded, reads as no data and never as 0%', async ({ page }) => {
  await mock(page, { summary: nothing })
  await page.getByRole('button', { name: 'Questions report' }).click()
  await expect(report(page).getByText('No data: customers asked nothing in this period.', { exact: false })).toBeVisible()
  await expect(report(page)).not.toContainText('%')
  await page.unrouteAll()
  const calls = await mock(page, { summary: older })
  await page.getByRole('button', { name: 'Questions report' }).click()
  await expect(tile(page, 'Customer questions')).toContainText('33 older, result not recorded')
  await expect(report(page).locator('.no-data')).toHaveCount(4)
  await expect(report(page)).not.toContainText('%')
  expect(calls.some(c => /unanswered|negative/.test(c.pathname))).toBe(false)
})

test('a slow report says what to do, and editors and support agents cannot open it', async ({ page }) => {
  await mock(page, { failing: true })
  await page.getByRole('button', { name: 'Questions report' }).click()
  await expect(report(page).getByRole('alert')).toHaveText('The report took too long. Choose a shorter period or one assistant.')
  for (const role of ['EDITOR', 'AGENT']) {
    await page.unrouteAll()
    const calls = await mock(page, { role })
    await expect(page.getByRole('button', { name: 'Questions report' })).toBeDisabled()
    expect(calls.some(c => c.pathname.includes('/reports/'))).toBe(false)
  }
})

test('Arabic report on a phone', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mock(page)
  await page.getByRole('button', { name: 'العربية' }).click()
  await page.getByRole('button', { name: 'تقرير الأسئلة' }).click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.getByText('اتسأل ٥ مرات')).toBeVisible()
  await expect(page.locator('.report-tiles')).not.toContainText('·')  // beside a digit it reads as an Arabic zero
  await expect(page.getByText('١١ مرة، من ١٢٠ سؤال')).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
