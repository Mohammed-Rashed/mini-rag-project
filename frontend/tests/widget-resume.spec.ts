/* EXT-09.D: the bubble keeps its conversation from page to page in one browser tab. */
import { expect, test } from '@playwright/test'
import type { Page, Route } from '@playwright/test'

const SHOP = 'http://localhost:5177', EMBED = 'http://127.0.0.1:5177', WIDGET = 'w_demoWidget01'
const HOME = `${SHOP}/tests/fixtures/shop.html`, PRODUCT = `${SHOP}/tests/fixtures/shop-product.html`
const uuid = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const HELP = 'عايز أكلم موظف', QUESTION = 'كم مدة التوصيل؟', ANSWER = 'خلال يومين.', WELCOME = 'أهلاً! كيف أساعدك؟'

type Message = { id: string; sequence: number; role: 'user' | 'assistant' | 'staff'; text: string
  status?: string; sources?: object[]; rateable?: boolean; rating?: string | null }
type Chat = { id: string; key: string; token: string; messages: Message[]; handoff: string; customer: string | null; ended: boolean }
type Reply = [number, object]
const refused = (status: number, code: string): Reply => [status, { error: { code } }]

/** A stand-in for the guest API which, like the server, remembers conversations between pages. */
class Support {
  calls: { path: string; key: string; body: any }[] = []
  chats: Chat[] = []
  runs: string[] = []                                    // questions that reached the model
  failures: Record<string, Reply[]> = {}                 // what the next requests to a path get instead
  slow: Promise<void> | undefined
  identified = false
  errors: string[] = []
  #answers = new Map<string, Reply | 'pending'>()
  #count = 100

  count(path: string) { return this.calls.filter(call => call.path === path).length }
  secret(kind: string) { return `mr_${kind}_${String(this.#count += 1).padStart(43, 'x')}` }

  add(chat: Chat, role: Message['role'], text: string, more: Partial<Message> = {}) {
    const message = { id: uuid(this.#count += 1), sequence: (chat.messages.at(-1)?.sequence ?? 0) + 1, role, text, ...more }
    chat.messages.push(message)
    return message
  }
  staff(text: string) { this.add(this.chats.at(-1)!, 'staff', text); this.chats.at(-1)!.handoff = 'staff' }

  async handle(route: Route) {
    const req = route.request(), url = new URL(req.url()), path = url.pathname.split('/widget/')[1]
    const key = (req.headers().authorization ?? '').replace('Bearer ', ''), body = req.postDataJSON()
    this.calls.push({ path, key, body })
    const [status, json] = this.failures[path]?.shift() ?? await this.reply(path, key, body, Number(url.searchParams.get('after')))
    await route.fulfill({ status, json }).catch(() => { /* the visitor already left that page */ })
  }

  async reply(path: string, key: string, body: any, after: number): Promise<Reply> {
    const config = { name: 'Nour Support', welcome_message: WELCOME, primary_color: '#7c3aed', position: 'left', language: 'ar', citations: 'page',
      customer_verification: this.identified }
    const opened = (chat: Chat) => ({ session_token: chat.token, expires_in: 900, conversation_id: chat.id, config })
    const customer = body?.assertion ? Buffer.from(body.assertion.split('.')[1], 'base64url').toString() : null
    if (path === 'session') {
      const chat: Chat = { id: uuid(this.#count += 1), key: this.secret('wr'), token: this.secret('ws'), messages: [], handoff: 'bot', customer: null, ended: false }
      this.chats.push(chat)
      return [201, { ...opened(chat), resume_key: chat.key }]
    }
    if (path === 'session/resume' || path === 'session/end') {
      const chat = this.chats.find(value => value.key === key && !value.ended)
      if (!chat) return refused(401, 'invalid_session')
      if (path === 'session/end') { chat.ended = true; return [200, { ended: true }] }
      expect(body).toMatchObject({ widget_id: WIDGET, parent_origin: SHOP })
      if (chat.customer && !customer) return refused(403, 'customer_verification_required')
      if (chat.customer && customer !== chat.customer) return refused(409, 'customer_changed')
      chat.customer ??= customer
      chat.token = this.secret('ws')
      return [200, { ...opened(chat), handoff: chat.handoff, messages: chat.messages, verified_for: customer ? 1800 : null }]
    }
    const chat = this.chats.find(value => value.token === key && !value.ended)
    if (!chat) return refused(401, 'invalid_session')
    if (path === 'verification') { chat.customer ??= customer; return [201, { verified: true, expires_in: 1800 }] }
    if (path === 'verification/revoke') { chat.key = ''; return [200, { verified: false }] }
    if (path === 'feedback') { chat.messages.find(value => value.id === body.message_id)!.rating = body.rating; return [200, body] }
    if (path === 'messages') return [200, { handoff: chat.handoff, messages: chat.messages.filter(m => m.role === 'staff' && m.sequence > after) }]
    const known = this.#answers.get(chat.id + body.client_message_id)
    if (known) return known === 'pending' ? refused(409, 'request_pending') : known
    this.#answers.set(chat.id + body.client_message_id, 'pending')
    const answer = await this.chat(chat, body.message)
    this.#answers.set(chat.id + body.client_message_id, answer)
    return answer
  }

  async chat(chat: Chat, question: string): Promise<Reply> {
    const reply = (id: string, status: string, answer: string, sources: object[] = []): Reply =>
      [200, { conversation_id: chat.id, message_id: id, status, answer, sources }]
    if (chat.handoff !== 'bot') return reply(this.add(chat, 'user', question).id, 'with_staff', 'رسالتك وصلت لفريق الدعم.')
    if (question === HELP) {
      this.add(chat, 'user', question)
      chat.handoff = 'waiting_for_staff'
      return reply(this.add(chat, 'assistant', 'حوّلت محادثتك لفريق الدعم.', { status: 'handed_off', sources: [], rateable: false }).id, 'handed_off', 'حوّلت محادثتك لفريق الدعم.')
    }
    this.runs.push(question)
    await this.slow
    const failure = this.failures.model?.shift()        // stored: the same id repeats it
    if (failure) return failure
    this.add(chat, 'user', question)
    const sources = [{ document_name: 'shipping.pdf', page: 3 }]
    return reply(this.add(chat, 'assistant', ANSWER, { status: 'answered', sources, rateable: true, rating: null }).id, 'answered', ANSWER, sources)
  }
}

async function support(page: Page) {
  const server = new Support()
  await page.context().route(`${EMBED}/api/v1/widget/**`, route => server.handle(route))
  page.on('pageerror', error => server.errors.push(String(error)))
  return server
}
const launcher = (page: Page) => page.locator('[data-sanad-widget] button.launcher')
const frame = (page: Page) => page.locator('[data-sanad-widget] iframe')
const chat = (page: Page) => page.frameLocator('[data-sanad-widget] iframe')
const button = (page: Page, name: string) => chat(page).getByRole('button', { name, exact: true })
const flags = (page: Page) => page.evaluate(key => JSON.parse(sessionStorage.getItem(key) ?? 'null'), `sanad:${WIDGET}`)
async function ask(page: Page, text: string) {
  await chat(page).getByPlaceholder('اكتب سؤالك…').fill(text)
  await chat(page).getByPlaceholder('اكتب سؤالك…').press('Enter')
}
async function openAndAsk(page: Page, text = QUESTION, reply = ANSWER) {
  await launcher(page).click()
  await ask(page, text)
  await expect(chat(page).getByText(reply)).toBeVisible()
}

test('an open chat continues on the next page, in the same tab only', async ({ page, context }) => {
  const server = await support(page), messages: string[] = []
  await page.exposeFunction('recordMessage', (value: string) => { messages.push(value) })
  await page.addInitScript(() => { if (window === top) addEventListener('message', e => (window as any).recordMessage(JSON.stringify(e.data))) })
  await page.goto(HOME)
  await openAndAsk(page)
  await button(page, 'إجابة مفيدة').click()
  await expect(button(page, 'إجابة مفيدة')).toHaveAttribute('aria-pressed', 'true')
  await page.goto(PRODUCT)
  await expect(chat(page).getByText(QUESTION)).toBeVisible()   // it was open, so it opens again by itself
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await expect(chat(page).getByText('shipping.pdf · صفحة 3')).toBeVisible()
  await expect(button(page, 'إجابة مفيدة')).toHaveAttribute('aria-pressed', 'true')
  await expect(page.getByLabel('Quantity')).toBeFocused()      // without disturbing the new page
  expect(await page.evaluate(() => scrollY)).toBe(0)
  await ask(page, 'وبكام؟')
  await expect(chat(page).getByText(ANSWER)).toHaveCount(2)
  await page.reload()
  await expect(chat(page).getByText('وبكام؟')).toBeVisible()
  expect(server.chats).toHaveLength(1)
  // The shop's page only knows that the bubble was open; it never receives the key or any text.
  expect(await page.evaluate(() => JSON.stringify([{ ...sessionStorage }, { ...localStorage }]))).toBe(JSON.stringify([{ [`sanad:${WIDGET}`]: '{"open":1}' }, {}]))
  expect(messages.join()).not.toMatch(/mr_w|خلال|التوصيل/)
  const other = await context.newPage()
  await other.goto(PRODUCT)
  await expect(launcher(other)).toBeVisible()
  await expect(frame(other)).toBeHidden()
  await launcher(other).click()
  await expect(chat(other).getByText(WELCOME)).toBeVisible()
  await expect(chat(other).getByText(ANSWER)).toHaveCount(0)
  expect(server.chats).toHaveLength(2)
  expect(server.errors).toEqual([])
})

test('a closed bubble loads nothing on the next page until it is opened', async ({ page }) => {
  const server = await support(page)
  await page.goto(HOME)
  await openAndAsk(page)
  await button(page, 'إغلاق المحادثة').click()
  await page.goto(PRODUCT)
  await expect(launcher(page)).toHaveAttribute('aria-label', 'افتح محادثة الدعم')
  await page.waitForTimeout(400)
  expect(await frame(page).getAttribute('src')).toBeNull()
  expect(server.count('session/resume')).toBe(0)
  await launcher(page).click()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  expect(server.chats).toHaveLength(1)
})

test('a question asked just before the page change is answered once', async ({ page }) => {
  const server = await support(page)
  const held = () => { let done!: () => void; server.slow = new Promise(resolve => { done = resolve }); return done }
  let finish = held()
  await page.goto(HOME)
  await launcher(page).click()
  await ask(page, QUESTION)
  await expect.poll(() => server.runs.length).toBe(1)
  await page.goto(PRODUCT)                                    // still being written: the next page waits for it
  await expect(chat(page).getByText(QUESTION)).toBeVisible()
  await expect(chat(page).locator('.typing')).toBeVisible()
  await expect.poll(() => server.count('chat')).toBeGreaterThan(1)
  finish()
  await expect(chat(page).getByText(ANSWER)).toBeVisible({ timeout: 8000 })
  await expect(chat(page).locator('.typing')).toHaveCount(0)
  finish = held()
  await ask(page, 'وبكام؟')
  await expect.poll(() => server.runs.length).toBe(2)
  await page.goto('about:blank')                              // answered while no page was open
  finish()
  await expect.poll(() => server.chats[0].messages.length).toBe(4)
  await page.goto(HOME)
  await expect(chat(page).getByText(ANSWER)).toHaveCount(2)
  await expect(chat(page).locator('.typing')).toHaveCount(0)
  await expect(chat(page).locator('.bubble.me')).toHaveCount(2)
  expect(server.runs).toEqual([QUESTION, 'وبكام؟'])            // the model answered each question once
  expect(new Set(server.calls.filter(c => c.path === 'chat').map(c => c.body.client_message_id)).size).toBe(2)
})

test('an answer already on screen is not asked again when the sign-in changed meanwhile', async ({ page }) => {
  const server = await support(page)
  let finish!: () => void
  server.slow = new Promise(resolve => { finish = resolve })
  await page.goto(HOME)
  await launcher(page).click()
  await ask(page, QUESTION)
  await expect.poll(() => server.runs.length).toBe(1)
  await page.goto('about:blank')
  finish()
  await expect.poll(() => server.chats[0].messages.length).toBe(2)
  server.failures.chat = [refused(409, 'replay_context_changed')]  // the server does not repeat the stored answer now
  await page.goto(PRODUCT)
  await expect.poll(() => server.failures.chat.length).toBe(0)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await expect(chat(page).locator('.typing')).toHaveCount(0)
  await expect(chat(page).locator('.bubble.me')).toHaveCount(1)
  await expect(chat(page).getByRole('alert')).toHaveCount(0)
  await expect(chat(page).getByPlaceholder('اكتب سؤالك…')).toBeEnabled()
  const asked = server.count('chat')
  await page.goto(HOME)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  expect(server.count('chat')).toBe(asked)
  expect(server.errors).toEqual([])
})

test('a support team reply is waiting for the visitor on the next page', async ({ page }) => {
  const server = await support(page), UNREAD = 'افتح محادثة الدعم، لديك رد جديد'
  await page.goto(HOME)
  await openAndAsk(page, HELP, 'حوّلت محادثتك لفريق الدعم.')
  for (let n = 0; n < 9; n += 1) server.add(server.chats[0], 'user', `رسالة ${n}`)
  await button(page, 'إغلاق المحادثة').click()
  await expect.poll(() => flags(page)).toEqual({ waiting: 1 })  // the page hears it from the frame, a moment later
  await page.goto(PRODUCT)
  await expect.poll(() => server.count('session/resume')).toBe(1)  // loaded quietly, only because a person may answer
  await expect(frame(page)).toBeHidden()
  await expect(launcher(page)).toHaveAttribute('aria-label', 'افتح محادثة الدعم')
  server.staff('أهلاً، طلبك خرج للتوصيل')
  await expect(launcher(page)).toHaveAttribute('aria-label', UNREAD, { timeout: 9000 })
  await page.goto(HOME)
  await expect(launcher(page)).toHaveAttribute('aria-label', UNREAD)  // still unread
  await page.screenshot({ path: 'test-results/ext09d-unread.png' })
  await expect.poll(() => server.count('session/resume')).toBe(2)
  await launcher(page).click()
  await expect(chat(page).locator('.bubble.staff')).toBeInViewport()  // the newest message, not the top of a long chat
  await page.goto(PRODUCT)
  await expect(chat(page).locator('.bubble.staff')).toBeInViewport()
  await button(page, 'إغلاق المحادثة').click()
  await expect(launcher(page)).toHaveAttribute('aria-label', 'افتح محادثة الدعم')  // read
  await page.goto('about:blank')
  server.staff('وصل؟')                                         // a reply sent while no page was open
  await page.goto(PRODUCT)
  await expect(launcher(page)).toHaveAttribute('aria-label', UNREAD)
  expect(server.errors).toEqual([])
})

test('on a phone the chat waits behind the button instead of covering the new page', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await support(page)
  await page.goto(HOME)
  await openAndAsk(page)
  await page.goto(PRODUCT)
  await expect(launcher(page)).toBeVisible()
  await page.waitForTimeout(300)
  await expect(frame(page)).toBeHidden()
  await launcher(page).click()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
})

test('the visitor can start over, and the old chat stays closed', async ({ page }) => {
  const server = await support(page)
  await page.goto(HOME)
  await launcher(page).click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await expect(button(page, 'محادثة جديدة')).toHaveCount(0)    // nothing to replace yet
  await ask(page, QUESTION)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await button(page, 'محادثة جديدة').click()
  await page.screenshot({ path: 'test-results/ext09d-start-over.png' })
  await button(page, 'إلغاء').click()
  await expect(button(page, 'محادثة جديدة')).toBeFocused()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await button(page, 'محادثة جديدة').click()
  await button(page, 'نعم، ابدأ').click()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await page.goto(PRODUCT)
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  expect(server.chats.map(value => value.ended)).toEqual([true, false])
})

test('a busy server or an ended chat never replaces the chat without the visitor', async ({ page }) => {
  const server = await support(page)
  await page.goto(HOME)
  await openAndAsk(page)
  server.failures['session/resume'] = [refused(503, 'unavailable')]
  await page.goto(PRODUCT)
  await expect(chat(page).getByText('المساعد مشغول. حاول مرة أخرى بعد دقيقة.')).toBeVisible()
  await button(page, 'حاول مرة أخرى').click()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  server.chats[0].ended = true                                // for example after a day, or ended by the company
  await page.goto(HOME)
  await expect(chat(page).getByText('انتهت هذه المحادثة.')).toBeVisible()
  expect(server.chats).toHaveLength(1)
  await button(page, 'محادثة جديدة').click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  expect(server.chats).toHaveLength(2)
})

test('"try again" really asks again after a failed answer', async ({ page }) => {
  const server = await support(page)
  server.failures.model = [refused(502, 'generation_failed')]
  await page.goto(HOME)
  await launcher(page).click()
  await ask(page, QUESTION)
  await expect(chat(page).getByText('حدث خطأ. حاول مرة أخرى.')).toBeVisible()
  await button(page, 'حاول مرة أخرى').click()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await expect(chat(page).locator('.bubble.me')).toHaveCount(1)
  await expect(chat(page).getByPlaceholder('اكتب سؤالك…')).toBeEnabled()
  const ids = server.calls.filter(c => c.path === 'chat').map(c => c.body.client_message_id)
  expect(new Set(ids).size).toBe(2)                           // the server repeats a stored failure for the same id
})

test('a signed-in chat reopens only for the same signed-in customer', async ({ page }) => {
  const server = await support(page), SIGN_IN = 'سجّل الدخول في الموقع لمتابعة محادثتك.'
  let customer = 'cust-1'
  server.identified = true
  await page.exposeFunction('whoIsSignedIn', () => customer && `eyJhbGciOiJIUzI1NiJ9.${Buffer.from(customer).toString('base64url')}.c2lnbmF0dXJl`)
  await page.addInitScript(() => { (window as any).SanadIdentity = () => (window as any).whoIsSignedIn() })
  await page.goto(HOME)
  await launcher(page).click()
  await expect(chat(page).getByText('تم تسجيل الدخول')).toBeVisible()
  await ask(page, QUESTION)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await page.goto(PRODUCT)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await expect(chat(page).getByText('تم تسجيل الدخول')).toBeVisible()
  customer = ''                                               // a page where nobody is signed in
  await page.goto(HOME)
  await expect(chat(page).getByText(SIGN_IN)).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  customer = 'cust-1'
  await button(page, 'حاول مرة أخرى').click()
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  customer = 'cust-2'
  await page.goto(PRODUCT)
  await expect(chat(page).getByText('انتهت هذه المحادثة.')).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  await button(page, 'محادثة جديدة').click()
  await expect(chat(page).getByText('تم تسجيل الدخول')).toBeVisible()
  expect(server.chats.map(value => value.customer)).toEqual(['cust-1', 'cust-2'])
  expect(server.errors).toEqual([])
})

test('signing out on any page leaves no chat for the next person', async ({ page }) => {
  const server = await support(page)
  const signOut = () => page.evaluate(() => (window as any).SanadWidget.signOut())
  await page.goto(HOME)
  await openAndAsk(page)
  await button(page, 'إغلاق المحادثة').click()
  await page.goto(PRODUCT)
  await signOut()                                             // the bubble is not even loaded on this page
  expect(await flags(page)).toEqual({ forget: 1 })
  await page.goto(HOME)
  await launcher(page).click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  await expect.poll(() => flags(page)).toEqual({ open: 1 })
  expect(server.chats).toHaveLength(2)
  await ask(page, QUESTION)
  await expect(chat(page).getByText(ANSWER)).toBeVisible()
  await signOut()                                             // and with the bubble open
  await expect.poll(() => server.count('verification/revoke')).toBe(1)
  await page.goto(PRODUCT)
  await launcher(page).click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  expect(server.chats).toHaveLength(3)
})

test('the Back button never brings back an old copy of the chat', async ({ page }) => {
  const server = await support(page)
  // Browsers can restore a page exactly as it was left. Test browsers turn that off, so only its event is simulated.
  const restored = (flags: string) => page.evaluate(([key, value]) => {
    sessionStorage.setItem(key, value)                        // what a later page left behind
    dispatchEvent(new PageTransitionEvent('pageshow', { persisted: true }))
  }, [`sanad:${WIDGET}`, flags])
  await page.goto(HOME)
  expect(await page.evaluate(() => sessionStorage.length)).toBe(0)  // nothing is stored before the bubble is used
  await openAndAsk(page)
  server.staff('أهلاً، طلبك خرج للتوصيل')                       // the chat went on after this page was left
  await restored('{"open":1}')
  await expect(chat(page).locator('.bubble.staff')).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(1)
  expect(server.chats).toHaveLength(1)
  await restored('{"forget":1}')                              // signed out on a later page, where the bubble was closed
  await expect(frame(page)).toBeHidden()
  await launcher(page).click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  await expect(chat(page).getByText(ANSWER)).toHaveCount(0)
  expect(server.chats).toHaveLength(2)
  await expect.poll(() => flags(page)).toEqual({ open: 1 })
  expect(server.errors).toEqual([])
})

test('with browser storage blocked the bubble works as before, page by page', async ({ page }) => {
  const server = await support(page)
  await page.addInitScript(() => Object.defineProperty(window, 'sessionStorage', { get() { throw new DOMException('denied', 'SecurityError') } }))
  await page.goto(HOME)
  await openAndAsk(page)
  await page.goto(PRODUCT)
  await expect(launcher(page)).toBeVisible()
  await expect(frame(page)).toBeHidden()
  await launcher(page).click()
  await expect(chat(page).getByText(WELCOME)).toBeVisible()
  expect(server.chats).toHaveLength(2)
  expect(server.errors).toEqual([])
})
