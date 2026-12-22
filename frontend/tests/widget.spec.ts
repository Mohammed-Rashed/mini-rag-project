import { expect, test } from '@playwright/test'
import type { Page, Route } from '@playwright/test'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
// The fixture shop is served by the dev server as http://localhost:5177: a different origin
// from the embed (127.0.0.1:5177), and loopback, so Chrome's local-network rules allow it.
const SHOP = 'http://localhost:5177'
const EMBED = 'http://127.0.0.1:5177'
const TOKEN = `mr_ws_${'T'.repeat(43)}`
const WIDGET = 'w_demoWidget01'

type Options = { origin?: string; answer?: string; chatStatus?: number; identity?: boolean; handoff?: boolean; botCheck?: boolean; feedbackFails?: number }
async function widgetApi(page: Page, options: Options = {}) {
  const calls: { path: string; auth: string | null; body: any; origin: string | null }[] = []
  await page.route(`${EMBED}/api/v1/widget/**`, async (route: Route) => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    calls.push({ path, auth: req.headers().authorization ?? null, body: req.postDataJSON(), origin: req.headers().origin ?? null })
    if (path.endsWith('/session')) {
      if (req.postDataJSON().parent_origin !== (options.origin ?? SHOP)) return route.fulfill({ status: 403, json: { error: { code: 'origin_not_allowed' } } })
      if (options.botCheck && req.postDataJSON().bot_token !== 'fake-proof')
        return route.fulfill({ status: 403, headers: { 'X-Bot-Check-Site-Key': '0x4AAAAAAA' }, json: { error: { code: 'bot_check_required' } } })
      return route.fulfill({ status: 201, json: { session_token: TOKEN, expires_in: 900, conversation_id: id(7),
        config: { name: 'Nour Support', welcome_message: 'أهلاً! كيف أساعدك؟', primary_color: '#7c3aed', position: 'left', language: 'ar', citations: 'page',
          ...(options.identity ? { customer_verification: true } : {}) } } })
    }
    if (path.endsWith('/verification')) return route.fulfill({ status: 201, json: { verified: true, expires_in: 1800 } })
    if (path.endsWith('/verification/revoke')) return route.fulfill({ json: { verified: false } })
    if (path.endsWith('/chat')) {
      if (options.chatStatus) return route.fulfill({ status: options.chatStatus, json: { error: { code: 'rate_limited' } } })
      if (options.handoff) return route.fulfill({ json: { request_id: id(8), conversation_id: id(7), message_id: id(9), status: 'handed_off',
        answer: 'حوّلت محادثتك لفريق خدمة العملاء.', sources: [] } })
      if (req.postDataJSON().message === 'السلام عليكم') return route.fulfill({ json: { request_id: id(8), conversation_id: id(7),
        message_id: id(10), status: 'answered', answer: 'وعليكم السلام ورحمة الله وبركاته!', sources: [], rateable: false } })
      return route.fulfill({ json: { request_id: id(8), conversation_id: id(7), message_id: id(9), status: 'answered',
        answer: options.answer ?? 'خلال يومين.', sources: [{ document_name: 'shipping.pdf', page: 3 }] } })
    }
    if (path.endsWith('/feedback')) {
      if (options.feedbackFails) { options.feedbackFails -= 1; return route.fulfill({ status: 503, json: { error: { code: 'unavailable' } } }) }
      return route.fulfill({ json: { message_id: id(9), rating: req.postDataJSON().rating } })
    }
    if (path.endsWith('/messages')) return route.fulfill({ json: { handoff: 'staff',
      messages: Number(new URL(req.url()).searchParams.get('after')) < 3 ? [{ id: id(20), sequence: 3,
        text: 'أهلاً، أنا منى من فريق الدعم', created_at: '2026-12-21T10:00:00Z' }] : [] } })
    return route.fulfill({ status: 404, json: {} })
  })
  return calls
}

async function shop(page: Page, file = 'shop.html') {
  const messages: string[] = []
  await page.exposeFunction('recordMessage', (value: string) => { messages.push(value) })
  await page.addInitScript(() => addEventListener('message', e => (window as any).recordMessage(JSON.stringify(e.data))))
  await page.goto(`${SHOP}/tests/fixtures/${file}`)
  return messages
}
const launcher = (page: Page) => page.locator('[data-sanad-widget]').locator('button.launcher')
const chat = (page: Page) => page.frameLocator('[data-sanad-widget] iframe')

test('third-party page: lazy iframe, verified origin handshake, Arabic chat and safe close', async ({ page }) => {
  const calls = await widgetApi(page)
  const messages = await shop(page)
  await expect(launcher(page)).toBeVisible()           // host page CSS cannot hide it
  await expect(launcher(page)).toHaveAttribute('aria-label', 'افتح محادثة الدعم')
  expect(calls).toHaveLength(0)                       // nothing loads until opened
  await launcher(page).click()
  const frame = chat(page)
  await expect(frame.getByText('أهلاً! كيف أساعدك؟')).toBeVisible()
  await expect(frame.locator('.embed')).toHaveAttribute('dir', 'rtl')
  expect(calls[0]).toMatchObject({ path: '/api/v1/widget/session', auth: null,
    body: { widget_id: WIDGET, parent_origin: SHOP }, origin: EMBED })
  await expect(launcher(page)).toHaveCSS('background-color', 'rgb(124, 58, 237)') // SANAD_THEME applied
  await frame.getByPlaceholder('اكتب سؤالك…').fill('كم مدة التوصيل؟')
  await frame.getByPlaceholder('اكتب سؤالك…').press('Enter')
  await expect(frame.getByText('خلال يومين.')).toBeVisible()
  await expect(frame.getByText('shipping.pdf · صفحة 3')).toBeVisible()
  expect(calls[1]).toMatchObject({ path: '/api/v1/widget/chat', auth: `Bearer ${TOKEN}`, body: { message: 'كم مدة التوصيل؟' } })
  expect(calls[1].body.client_message_id).toMatch(/^[0-9a-f-]{36}$/)
  // The parent page never receives the token or chat content.
  expect(messages.join()).not.toContain('mr_ws_')
  expect(messages.join()).not.toContain('خلال')
  expect(await page.content()).not.toContain('mr_ws_')
  await frame.getByRole('button', { name: 'إغلاق المحادثة' }).click()
  await expect(page.locator('[data-sanad-widget] iframe')).toBeHidden()
  await expect(launcher(page)).toBeFocused()
  await launcher(page).click()
  await expect(frame.getByText('خلال يومين.')).toBeVisible()  // same conversation, no new session
  expect(calls.filter(c => c.path.endsWith('/session'))).toHaveLength(1)
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-sanad-widget] iframe')).toBeHidden()
})

test('answers render as text, never HTML', async ({ page }) => {
  await widgetApi(page, { answer: '<img src=x onerror="window.top.pwned=1"><b>bold</b>' })
  await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await frame.getByPlaceholder('اكتب سؤالك…').fill('xss?')
  await frame.getByRole('button', { name: 'إرسال' }).click()
  await expect(frame.getByText('<img src=x onerror="window.top.pwned=1"><b>bold</b>')).toBeVisible()
  await expect(frame.locator('img, b')).toHaveCount(0)
  expect(await page.evaluate(() => (window as any).pwned)).toBeUndefined()
})

test('a website that is not allowed gets no session and a clear message', async ({ page }) => {
  const calls = await widgetApi(page, { origin: 'http://other.localhost:8080' })
  await shop(page)
  await launcher(page).click()
  await expect(chat(page).getByText('المحادثة غير متاحة على هذا الموقع.')).toBeVisible()
  expect(calls).toHaveLength(1)
})

test('busy server keeps the question and retries with the same message id', async ({ page }) => {
  const calls = await widgetApi(page, { chatStatus: 429 })
  await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await frame.getByPlaceholder('اكتب سؤالك…').fill('سؤال')
  await frame.getByPlaceholder('اكتب سؤالك…').press('Enter')
  await expect(frame.getByText('المساعد مشغول. حاول مرة أخرى بعد دقيقة.')).toBeVisible()
  await frame.getByRole('button', { name: 'حاول مرة أخرى' }).click()
  await expect(frame.getByText('المساعد مشغول. حاول مرة أخرى بعد دقيقة.')).toBeVisible()
  const chats = calls.filter(c => c.path.endsWith('/chat'))
  expect(chats).toHaveLength(2)
  expect(chats[0].body.client_message_id).toBe(chats[1].body.client_message_id)
})

test('duplicate installs, invalid ids and direct embed visits do nothing unsafe', async ({ page }) => {
  await widgetApi(page)
  await shop(page, 'shop-duplicate.html')
  await expect(page.locator('[data-sanad-widget]')).toHaveCount(1)
  const direct = await page.context().newPage()
  const calls = await widgetApi(direct)
  await direct.goto(`${EMBED}/embed.html?widget=${WIDGET}`)
  await expect(direct.getByText('Chat is not available on this website.')).toBeVisible()
  expect(calls).toHaveLength(0)
})

test('phone layout opens full screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await widgetApi(page)
  await shop(page)
  await launcher(page).click()
  await expect(chat(page).getByText('أهلاً! كيف أساعدك؟')).toBeVisible()
  const box = await page.locator('[data-sanad-widget] iframe').boundingBox()
  expect(box).toMatchObject({ x: 0, y: 0, width: 390, height: 844 })
  await page.screenshot({ path: 'test-results/mr30-widget-mobile.png' })
})

// Dashboard: owner configures the widget and copies install code.
const org = { id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }
const assistant = { id: id(4), org_id: org.id, kb_id: id(3), name: 'Support', public_id: 'Support', status: 'PUBLISHED', revision: 2,
  settings: { language: 'ar', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }

test('owner creates, enables and revokes a widget from Integration', async ({ page }) => {
  let saved: any = null
  const writes: any[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const path = new URL(req.url()).pathname
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [org] } })
    if (path.endsWith('/assistants')) return route.fulfill({ json: { items: [assistant], page: 1, page_size: 20, total_pages: 1 } })
    if (path.endsWith('/api-keys')) return route.fulfill({ json: { items: [], page: 1, page_size: 20, total_pages: 0 } })
    if (path.endsWith('/widget') && req.method() === 'GET') return saved ? route.fulfill({ json: saved }) : route.fulfill({ status: 404, json: {} })
    if (path.endsWith('/widget') && req.method() === 'PATCH') {
      const body = req.postDataJSON(); writes.push(body)
      if (body.allowed_origins.some((o: string) => o.startsWith('http://shop'))) return route.fulfill({ status: 422, json: {} })
      saved = { id: id(5), assistant_id: assistant.id, public_id: WIDGET, enabled: body.enabled, allowed_origins: body.allowed_origins,
        theme: body.theme, citations: body.citations, revision: (saved?.revision ?? 0) + 1, created_at: '2026-12-20T00:00:00Z', updated_at: '2026-12-20T00:00:00Z',
        daily_message_limit: body.daily_message_limit, daily_cost_limit_micro: body.daily_cost_limit_micro,
        today: { day: '2026-12-21', messages: 7, cost_micro: 1500 },
        bot_check: body.bot_check ?? saved?.bot_check ?? false, bot_check_available: true }
      return route.fulfill({ json: saved })
    }
    if (path.endsWith('/widget/sessions/revoke')) { writes.push('revoke'); return route.fulfill({ json: { revoked: 3 } }) }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  await page.getByRole('button', { name: 'Integration', exact: true }).click()
  await page.getByRole('button', { name: 'Website widget', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Website widget' })
  await expect(panel.getByText('No widget yet for this assistant.')).toBeVisible()
  const botCheck = panel.getByLabel('Check that each new visitor is a person', { exact: false })
  await expect(botCheck).toBeDisabled()  // EXT-09.B: unavailable until the operator configures Turnstile
  await expect(panel.getByText('the server operator must add the Turnstile', { exact: false })).toBeVisible()
  await panel.getByLabel('Widget enabled').check()
  await panel.getByLabel('Allowed websites').fill('http://shop.example.com')
  await panel.getByRole('button', { name: 'Create widget' }).click()
  await expect(panel.getByText('Check the settings', { exact: false })).toBeVisible()
  await panel.getByLabel('Allowed websites').fill('https://Shop.example.com/\nhttp://localhost:8080')
  await panel.getByLabel('Welcome message').fill('أهلاً!')
  await panel.getByRole('button', { name: 'Create widget' }).click()
  await expect(panel.getByText('Widget saved.')).toBeVisible()
  expect(writes[1]).toMatchObject({ expected_revision: 0, enabled: true, allowed_origins: ['https://Shop.example.com', 'http://localhost:8080'],
    citations: 'none', theme: { name: 'Support', welcome_message: 'أهلاً!', primary_color: '#0e7490', position: 'right' },
    daily_message_limit: 500, daily_cost_limit_micro: null })
  await expect(panel.getByText('Used today (UTC): 7 / 500', { exact: false })).toBeVisible()
  await expect(panel.locator('pre').first()).toHaveText(
    `<script src="${EMBED}/widget/v1/widget.js" data-widget-id="${WIDGET}" data-color="#0e7490" data-position="right" data-lang="ar" defer></script>`)
  await panel.getByRole('button', { name: 'End all visitor chats' }).click()
  await page.getByRole('group', { name: 'End all visitor chats' }).getByRole('button', { name: 'End all visitor chats' }).click()
  await expect(panel.getByText('Ended visitor chats: 3')).toBeVisible()
  expect(writes).toContain('revoke')
  await panel.getByLabel('Widget enabled').uncheck()
  await panel.getByRole('button', { name: 'Save widget' }).click()
  await expect(panel.getByText('The widget is disabled', { exact: false })).toBeVisible()
  expect(writes.at(-1)).toMatchObject({ expected_revision: 1, enabled: false })
  // EXT-09.A daily budget: invalid input is caught locally, blank clears a cap, dollars become micro-USD.
  const count = writes.length
  await panel.getByLabel('Estimated cost per day (USD)').fill('1.234567')
  await panel.getByRole('button', { name: 'Save widget' }).click()
  await expect(panel.getByText('Use a whole number of messages', { exact: false })).toBeVisible()
  expect(writes.length).toBe(count)
  await panel.getByLabel('Messages per day').fill('')
  await panel.getByLabel('Estimated cost per day (USD)').fill('2.5')
  await panel.getByRole('button', { name: 'Save widget' }).click()
  await expect(panel.getByText('Used today (UTC): 7 ·', { exact: false })).toContainText('$2.50')
  expect(writes.at(-1)).toMatchObject({ expected_revision: 2, daily_message_limit: null, daily_cost_limit_micro: 2_500_000 })
  expect(writes.at(-1)).not.toHaveProperty('bot_check')  // unchanged settings are not sent
  await botCheck.check()
  await panel.getByRole('button', { name: 'Save widget' }).click()
  await expect(panel.getByText('Widget saved.')).toBeVisible()
  expect(writes.at(-1)).toMatchObject({ expected_revision: 3, bot_check: true })
  await expect(botCheck).toBeChecked()
})

test('identified visitor: the page hands a signed assertion to the iframe, then signs out (EXT-09.C)', async ({ page }) => {
  const calls = await widgetApi(page, { identity: true })
  const assertion = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJjdXN0LTEifQ.c2lnbmF0dXJlLXZhbHVl'
  await page.addInitScript(value => { (window as any).SanadIdentity = () => Promise.resolve(value) }, assertion)
  await shop(page)
  await launcher(page).click()
  await expect(chat(page).getByText('تم تسجيل الدخول')).toBeVisible()
  expect(calls.find(c => c.path === '/api/v1/widget/verification')).toMatchObject({ auth: `Bearer ${TOKEN}`, body: { assertion } })
  await page.evaluate(() => (window as any).SanadWidget.signOut())
  await expect(chat(page).getByText('تم تسجيل الدخول')).toHaveCount(0)
  await expect.poll(() => calls.some(c => c.path === '/api/v1/widget/verification/revoke')).toBe(true)
})

test('anonymous widget never asks the page for identity', async ({ page }) => {
  const calls = await widgetApi(page)
  await page.addInitScript(() => { (window as any).SanadIdentity = () => { throw new Error('must not be called') } })
  await shop(page)
  await launcher(page).click()
  await expect(chat(page).getByText('أهلاً! كيف أساعدك؟')).toBeVisible()
  expect(calls.some(c => c.path.includes('/verification'))).toBe(false)
})

test('after a handoff the bubble shows the support team reply (EXT-03.B)', async ({ page }) => {
  const calls = await widgetApi(page, { handoff: true })
  await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await frame.getByPlaceholder('اكتب سؤالك…').fill('عايز أكلم موظف')
  await frame.getByPlaceholder('اكتب سؤالك…').press('Enter')
  await expect(frame.getByText('مع فريق الدعم')).toBeVisible()
  expect(calls.some(c => c.path.endsWith('/messages'))).toBe(false)  // no polling before the handoff
  await expect(frame.locator('.bubble.staff')).toContainText('أهلاً، أنا منى من فريق الدعم', { timeout: 9000 })
  await expect(frame.locator('.bubble.staff .embed-tag')).toHaveText('فريق الدعم')
  await expect(frame.locator('.embed-feedback')).toHaveCount(0)  // notices and staff replies are not rated
  const poll = calls.find(c => c.path.endsWith('/messages'))!
  expect(poll.auth).toBe(`Bearer ${TOKEN}`)
  await expect.poll(() => calls.filter(c => c.path.endsWith('/messages')).length, { timeout: 9000 }).toBeGreaterThan(1)
  await expect(frame.locator('.bubble.staff')).toHaveCount(1)  // the next poll asks only for newer replies
})

test('a widget with the bot check solves it invisibly and retries with the proof (EXT-09.B)', async ({ page }) => {
  const calls = await widgetApi(page, { botCheck: true })
  const rendered: any[] = []
  await page.exposeFunction('recordChallenge', (value: string) => { rendered.push(JSON.parse(value)) })
  // A stand-in for Cloudflare's script: no network, and it reports how it was asked to render.
  await page.route('https://challenges.cloudflare.com/turnstile/v0/api.js*', route => route.fulfill({ contentType: 'text/javascript',
    body: `window.turnstile = { render(el, o) { window.recordChallenge(JSON.stringify({ sitekey: o.sitekey, action: o.action,
      cData: o.cData, appearance: o.appearance })); setTimeout(() => o.callback('fake-proof'), 50); return 'w1' }, remove() {} }` }))
  await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await expect(frame.getByText('أهلاً! كيف أساعدك؟')).toBeVisible()
  expect(rendered).toEqual([{ sitekey: '0x4AAAAAAA', action: 'widget_session', cData: WIDGET, appearance: 'interaction-only' }])
  const sessions = calls.filter(c => c.path.endsWith('/session'))
  expect(sessions.map(c => c.body.bot_token ?? null)).toEqual([null, 'fake-proof'])
})

test('a failed bot check offers to try again instead of saying the chat is unavailable', async ({ page }) => {
  await widgetApi(page, { botCheck: true })
  await page.route('https://challenges.cloudflare.com/turnstile/v0/api.js*', route => route.fulfill({ contentType: 'text/javascript',
    body: `window.turnstile = { render(el, o) { setTimeout(() => o['error-callback'](), 20); return 'w1' }, remove() {} }` }))
  await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await expect(frame.getByRole('alert')).toContainText('لم نتمكن من التحقق')
  await expect(frame.getByRole('button', { name: 'محادثة جديدة' })).toBeVisible()
})

test('a visitor rates an answer, explains a thumbs down and can change it (EXT-07.A)', async ({ page }) => {
  const calls = await widgetApi(page, { feedbackFails: 1 })
  const messages = await shop(page)
  await launcher(page).click()
  const frame = chat(page)
  await expect(frame.getByText('أهلاً! كيف أساعدك؟')).toBeVisible()
  await expect(frame.locator('.embed-feedback')).toHaveCount(0)  // the welcome message is not an answer
  await frame.getByPlaceholder('اكتب سؤالك…').fill('كم مدة التوصيل؟')
  await frame.getByPlaceholder('اكتب سؤالك…').press('Enter')
  const up = frame.getByRole('button', { name: 'إجابة مفيدة', exact: true }), down = frame.getByRole('button', { name: 'إجابة غير مفيدة' })
  await down.click()
  await expect(frame.getByText('لم يُحفظ التقييم. حاول مرة أخرى.')).toBeVisible()
  await expect(down).toHaveAttribute('aria-pressed', 'false')
  await down.click()
  await expect(down).toHaveAttribute('aria-pressed', 'true')
  await frame.getByRole('button', { name: 'معلومة خاطئة' }).click()
  await frame.getByLabel('أخبرنا بالمزيد (اختياري)').fill('  المدة أسبوع  ')
  await frame.locator('.embed-feedback-send').click()
  await expect(frame.getByText('شكرًا على رأيك.')).toBeVisible()
  await expect(frame.locator('.embed-feedback form')).toHaveCount(0)
  await up.click()
  await expect(up).toHaveAttribute('aria-pressed', 'true')
  const sent = calls.filter(c => c.path.endsWith('/feedback'))
  expect(sent.map(c => c.body)).toEqual([{ message_id: id(9), rating: 'down' }, { message_id: id(9), rating: 'down' },
    { message_id: id(9), rating: 'down', reason: 'wrong', comment: 'المدة أسبوع' }, { message_id: id(9), rating: 'up' }])
  expect(sent.every(c => c.auth === `Bearer ${TOKEN}`)).toBe(true)
  expect(messages.join()).not.toContain('المدة أسبوع')  // the host page never sees the comment
  await expect(frame.getByPlaceholder('اكتب سؤالك…')).toBeEnabled()
})

test('a greeting gets a normal reply without rating buttons (AQ-02)', async ({ page }) => {
  await widgetApi(page)
  await shop(page)
  await launcher(page).click()
  const frame = chat(page), box = frame.getByPlaceholder('اكتب سؤالك…')
  await box.fill('السلام عليكم')
  await box.press('Enter')
  await expect(frame.getByText('وعليكم السلام ورحمة الله وبركاته!')).toBeVisible()
  await expect(frame.locator('.embed-feedback')).toHaveCount(0)
  await expect(frame.locator('.embed-tag')).toHaveCount(0)
  await box.fill('كم مدة التوصيل؟')
  await box.press('Enter')
  await expect(frame.getByText('خلال يومين.')).toBeVisible()
  await expect(frame.locator('.embed-feedback')).toHaveCount(1)  // under the answer only
})
