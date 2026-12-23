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
const asked = (question: string, times: number, extra = {}) => ({ message_id: id(700 + times), question, times, last_asked_at: '2026-12-21T09:00:00Z',
  conversation_id: CHAT, channel: 'widget', assistant_name: 'Support', answer: null, asked_again: false, ...extra })
const first = [asked('بتوصلوا المنصورة؟', 5), asked('<img src=x onerror=alert(1)>', 3, { channel: 'whatsapp' })]
const written = { document_id: id(801), version_no: 1, question: 'بتوصلوا المنصورة؟', answer: 'أيوه، خلال 48 ساعة.', state: 'ready' }
const negative = [{ message_id: id(501), answered_at: '2026-12-21T09:00:00Z', conversation_id: CHAT, question: 'السعر كام؟', answer: 'السعر 100 جنيه',
  answer_cut: true, reason: 'wrong', comment: '<b>السعر قديم</b>', assistant_name: 'Support' }]

const NOW = '2026-12-22T10:00:00.123456+00:00'  // the server's clock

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
      route.fulfill({ json: { since: url.searchParams.get('since'), until: NOW, ...summary } })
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
  // The server ends the period, the lists repeat exactly that one, and changing a filter starts a new one from page 1.
  const reads = calls.filter(c => c.pathname.includes('/reports/'))
  const ends = (part: string) => [...new Set(reads.filter(c => c.pathname.endsWith(part)).map(c => c.searchParams.get('until')))]
  expect(new Set(reads.map(c => c.searchParams.get('since'))).size).toBe(1)
  expect(['/questions', '/unanswered', '/negative'].map(ends)).toEqual([[null], [NOW], [NOW]])
  await page.getByRole('group', { name: 'Questions report' }).getByLabel('Assistant').selectOption(assistant.id)
  await page.getByLabel('Period').selectOption('7')
  await expect(tile(page, 'Answered')).toBeVisible()
  const last = calls.filter(c => c.pathname.endsWith('/reports/questions')).at(-1)!.searchParams
  expect(last.get('assistant_id')).toBe(assistant.id)
  expect(last.get('until')).toBeNull()
  expect(Math.abs(Date.now() - Date.parse(last.get('since')!) - 7 * 86400000)).toBeLessThan(60000)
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

const questions = (page: Page) => page.getByRole('region', { name: 'Questions without an answer' })
const question = (page: Page, text: string) => questions(page).getByRole('listitem').filter({ hasText: text })
const unanswered = (page: Page, items: object[]) => page.route('**/reports/questions/unanswered?**', route => route.fulfill({
  json: { items, page: 1, page_size: 10, total: items.length, total_pages: 1, questions: 9, limited: false } }))

test('an answer written in the report is saved once, prepared and then used', async ({ page }) => {
  await mock(page)
  await page.clock.install()
  const sent: [string, string, object][] = []
  const looks = ['preparing', 503, 'ready', 'ready']  // what the report finds each time it looks
  let reads = 0, answer = { ...written, state: 'preparing' }
  await page.route('**/api/v1/organizations/*/reports/questions/unanswered/*/answer', async route => {
    const body = route.request().postDataJSON(); sent.push([route.request().method(), new URL(route.request().url()).pathname, body])
    answer = { ...written, ...body, state: 'preparing' }
    await new Promise(done => setTimeout(done, 200))
    return route.fulfill({ status: 202, json: answer })
  })
  await page.route(`**/api/v1/organizations/*/documents/${written.document_id}/answer`, route => {
    const { version_no, ...body } = route.request().postDataJSON(); sent.push([route.request().method(), new URL(route.request().url()).pathname, { version_no, ...body }])
    answer = { ...answer, ...body, version_no: version_no + 1, state: 'preparing' }
    return route.fulfill({ status: 202, json: answer })
  })
  await page.route(`**/api/v1/organizations/*/documents/${written.document_id}`, route => {
    const state = looks[reads++]
    return state === 503 ? route.fulfill({ status: 503, json: {} }) :
      route.fulfill({ json: { document_id: written.document_id, written_answer: { ...answer, state } } })
  })
  await page.getByRole('button', { name: 'Questions report' }).click()
  const item = question(page, 'بتوصلوا المنصورة؟')
  await item.getByRole('button', { name: 'Write the answer' }).click()
  const form = item.getByRole('form', { name: 'Write the answer' })
  await expect(form.getByLabel('Question')).toHaveValue('بتوصلوا المنصورة؟')
  await expect(form.getByLabel('Answer')).toBeFocused()
  await expect(form.getByText('Any customer can get this answer. Remove names, phone numbers', { exact: false })).toBeVisible()
  const save = form.getByRole('button', { name: 'Save the answer' })
  await expect(save).toBeDisabled()
  await form.getByLabel('Answer').fill('أيوه، خلال 48 ساعة.')
  await save.dblclick()
  await expect(item.getByRole('status')).toHaveText('Getting the answer ready. The assistant will use it in a moment.')
  await expect(item.locator('.report-answer')).toHaveText('Answerأيوه، خلال 48 ساعة.')
  await expect(item.getByRole('button', { name: 'Edit the answer' })).toHaveCount(0)
  const look = async (times: number) => { await page.clock.runFor(3000); await expect.poll(() => reads).toBe(times) }
  for (const times of [1, 2]) {
    await look(times)
    await expect(item.getByRole('status')).toHaveText('Getting the answer ready. The assistant will use it in a moment.')
  }
  await look(3)
  await expect(item.getByRole('status')).toHaveText('The assistant uses this answer.')
  await expect(questions(page).getByRole('listitem').first()).toContainText('بتوصلوا المنصورة؟')  // it does not jump while they work
  await item.getByRole('button', { name: 'Edit the answer' }).click()
  await item.getByLabel('Answer', { exact: true }).fill('أيوه، خلال يومين.')
  await item.getByRole('button', { name: 'Save the answer' }).click()
  await expect(item.getByRole('status')).toHaveText('Getting the answer ready. The assistant will use it in a moment.')
  await expect(item.locator('.question-answer')).toBeFocused()  // the form is gone, but the keyboard stays at this question
  await look(4)
  await expect(item.getByRole('status')).toHaveText('The assistant uses this answer.')
  await expect(item.locator('.report-answer')).toContainText('خلال يومين')
  const base = `/api/v1/organizations/${id(1)}`
  expect(sent).toEqual([
    ['POST', `${base}/reports/questions/unanswered/${id(705)}/answer`, { question: 'بتوصلوا المنصورة؟', answer: 'أيوه، خلال 48 ساعة.' }],
    ['PUT', `${base}/documents/${written.document_id}/answer`, { version_no: 1, question: 'بتوصلوا المنصورة؟', answer: 'أيوه، خلال يومين.' }]])
  await page.clock.runFor(30000)  // nothing is left to follow
  expect(reads).toBe(4)
})

test('typed text survives a failed save, and cancelling saves nothing', async ({ page }) => {
  await mock(page)
  let status = 409, posts = 0
  await page.route('**/reports/questions/unanswered/*/answer', route => { posts++; return route.fulfill({ status, json: { detail: 'private detail' } }) })
  await page.getByRole('button', { name: 'Questions report' }).click()
  const item = question(page, '<img src=x')
  await item.getByRole('button', { name: 'Write the answer' }).click()
  await expect(item.getByLabel('Question')).toHaveValue('<img src=x onerror=alert(1)>')
  await item.getByLabel('Answer', { exact: true }).fill('my answer')
  for (const [code, message] of [[409, 'Somebody else has just answered this'], [404, 'This question or its answer is no longer there.'], [403, 'You can no longer change answers here.'],
    [422, 'Check the question and the answer.'], [503, 'We could not confirm that the answer was saved.']] as [number, string][]) {
    status = code
    await item.getByRole('button', { name: 'Save the answer' }).click()
    await expect(item.getByRole('alert')).toContainText(message)
    await expect(item.getByLabel('Answer', { exact: true })).toHaveValue('my answer')
  }
  await expect(page.getByText('private detail')).toHaveCount(0)
  await item.getByRole('button', { name: 'Cancel' }).click()
  await expect(item.getByRole('form')).toHaveCount(0)
  await expect(item.locator('.question-answer')).toBeFocused()
  await expect(item.getByRole('status')).toBeEmpty()
  await item.getByRole('button', { name: 'Write the answer' }).click()
  await expect(item.getByRole('alert')).toHaveCount(0)
  expect(posts).toBe(5)
})

test('answers that need another look say why, and a deleted one can be written again', async ({ page }) => {
  await mock(page)
  await page.clock.install()
  const long = 'Q-long ' + 'س'.repeat(700)
  await unanswered(page, [asked(long, 5), asked('Q-again', 4, { answer: written, asked_again: true }), asked('Q-failed', 3, { answer: { ...written, state: 'failed' } }),
    asked('Q-ready', 2, { answer: written }), asked('Q-deleted', 1, { answer: { ...written, state: 'preparing' } })])
  await page.route(`**/documents/${written.document_id}`, route => route.fulfill({ json: { document_id: written.document_id, status: 'DELETING', written_answer: null } }))
  await page.getByRole('button', { name: 'Questions report' }).click()
  const status = (text: string) => question(page, text).getByRole('status')
  await expect(status('Q-again')).toContainText('A customer asked this again after your answer')
  await expect(status('Q-failed')).toHaveText('The assistant could not take in this answer. Open it and save it again.')
  await expect(status('Q-ready')).toHaveText('The assistant uses this answer.')
  await expect(status('Q-deleted')).toHaveText('Getting the answer ready. The assistant will use it in a moment.')
  await page.clock.runFor(3000)
  await expect(question(page, 'Q-deleted').getByRole('button', { name: 'Write the answer' })).toBeVisible()
  await expect(status('Q-deleted')).toBeEmpty()
  await question(page, 'Q-again').getByRole('button', { name: 'Edit the answer' }).click()
  await expect(status('Q-again')).toContainText('Make the question or the answer clearer.')  // still visible while they do
  await question(page, 'Q-long').getByRole('button', { name: 'Write the answer' }).click()
  await expect(question(page, 'Q-long').getByLabel('Question')).toHaveValue(long.slice(0, 500))  // as much as can be saved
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
  await page.getByRole('button', { name: 'اكتب الإجابة' }).first().click()
  await expect(page.getByRole('form', { name: 'اكتب الإجابة' }).getByLabel('الإجابة')).toBeFocused()
  await expect(page.getByText('أي عميل ممكن توصله الإجابة دي.', { exact: false })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
})
