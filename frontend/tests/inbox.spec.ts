import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour' }
const me = id(9)
const message = (sequence: number, role: string, text: string) => ({ id: id(100 + sequence), sequence, role, text, status: 'COMPLETED',
  created_at: '2026-12-21T10:00:00Z', sources: [], tool_results: [], author_user_id: role === 'staff' ? me : null })

async function setup(page: Page, role: 'AGENT' | 'OWNER', { overdue = false, at = '/app/nour/inbox' } = {}) {
  const state = { handoff: { state: 'waiting_for_staff', revision: 2, reason: 'customer_request', at: '2026-12-21T10:00:00Z',
    assigned_user_id: null as string | null, assigned_to_me: false, overdue },
    support: { revision: 0, hours_enabled: false, timezone: 'UTC', weekly: {} as Record<string, unknown>, away_message_ar: null,
      away_message_en: null as string | null, overdue_minutes: 15, open_now: true,
      default_away_message: { ar: 'الفريق مش متاح دلوقتي', en: 'Our team is away' } },
    preferences: { browser: false, sound: false }, alerts: [] as { key: string; kind: string; conversation_id: string }[],
    messages: [message(1, 'user', 'عايز أكلم موظف'), message(2, 'assistant', 'حوّلت محادثتك لفريق خدمة العملاء.')] }
  const writes: { path: string; body: any }[] = []
  const conversation = () => ({ id: id(7), assistant_id: id(4), assistant_name: 'Support', assistant_status: 'PUBLISHED',
    channel: 'widget', actor_kind: 'VISITOR', actor_id: 'v_abc', source: 'https://shop.example.com', message_count: state.messages.length,
    failed_replies: 0, preview: 'عايز أكلم موظف', created_at: '2026-12-21T09:59:00Z', updated_at: '2026-12-21T10:00:00Z', handoff: state.handoff })
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const url = new URL(req.url()); const path = url.pathname
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: me, email: 'mona@example.test', memberships: [{ ...org, role }] } })
    if (path.endsWith('/inbox/summary')) return route.fulfill({ json: { waiting: state.handoff.state === 'waiting_for_staff' ? 1 : 0, mine: 0, alerts: state.alerts } })
    if (path.endsWith('/inbox/preferences')) {
      if (req.method() === 'PUT') { state.preferences = req.postDataJSON(); writes.push({ path: 'preferences', body: state.preferences }) }
      return route.fulfill({ json: state.preferences })
    }
    if (path.endsWith('/support-settings') && req.method() === 'GET') return route.fulfill({ json: state.support })
    if (path.endsWith('/support-settings') && req.method() === 'PUT') {
      const body = req.postDataJSON(); writes.push({ path: 'support', body })
      if (body.expected_revision !== state.support.revision) return route.fulfill({ status: 409, json: {} })
      const { expected_revision: _, ...rest } = body
      Object.assign(state.support, rest, { revision: state.support.revision + 1, open_now: !rest.hours_enabled })
      return route.fulfill({ json: state.support })
    }
    if (path.endsWith('/members')) return route.fulfill({ json: [{ id: me, email: 'mona@example.test', role: 'OWNER' },
      { id: id(10), email: 'ali@example.test', role: 'AGENT' }, { id: id(11), email: 'editor@example.test', role: 'EDITOR' }] })
    if (path.endsWith('/inbox/conversations')) {
      const items = state.handoff.state === url.searchParams.get('state') ? [conversation()] : []
      return route.fulfill({ json: { items, page: 1, page_size: 50, total: items.length, total_pages: items.length ? 1 : 0 } })
    }
    if (path.endsWith(`/inbox/conversations/${id(7)}`)) return route.fulfill({ json: { ...conversation(), messages: state.messages,
      has_more: false, next_after: null } })
    const action = path.match(/\/inbox\/conversations\/[0-9a-f-]+\/(\w+)$/)?.[1]
    if (action && req.method() === 'POST') {
      const body = req.postDataJSON(); writes.push({ path: action, body })
      if (body.expected_revision !== state.handoff.revision) return route.fulfill({ status: 409, json: { detail: 'changed' } })
      const h = state.handoff
      if (action === 'claim') Object.assign(h, { state: 'staff', reason: 'claimed', assigned_user_id: me, assigned_to_me: true })
      if (action === 'reply') state.messages.push(message(state.messages.length + 1, 'staff', body.text))
      if (action === 'state') Object.assign(h, { state: body.state, assigned_user_id: null, assigned_to_me: false })
      h.revision += 1
      return route.fulfill({ json: { id: id(7), handoff: h } })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await signIn(page, at, 'mona@example.test')
  return { state, writes }
}
const row = (page: Page) => page.getByRole('link', { name: /Website visitor/ })

test('a support agent sees only the inbox, takes over, replies and returns the chat to the assistant', async ({ page }) => {
  const { writes } = await setup(page, 'AGENT', { at: '/app/nour' })
  const menu = page.getByRole('navigation', { name: 'Menu' })
  await expect(menu.getByRole('link')).toHaveText(['Home', /^Inbox/])
  const inbox = menu.getByRole('link', { name: /Inbox/ })
  await expect(inbox).toContainText('1')  // new-handoff badge
  await inbox.click()
  await row(page).click()
  await expect(page).toHaveURL(`/app/nour/inbox/${id(7)}`)
  await expect(page.locator('.transcript').getByText('عايز أكلم موظف')).toBeVisible()
  await expect(page.getByLabel('Assigned to')).toHaveCount(0)  // assignment is for owners and admins
  await page.getByRole('button', { name: 'Take over' }).click()
  await page.getByLabel('Your reply to the customer').fill('  أهلاً، أنا منى من فريق الدعم  ')
  await page.getByRole('button', { name: 'Send reply' }).click()
  await expect(page.locator('.turn-staff')).toContainText('أهلاً، أنا منى من فريق الدعم')
  await expect(page.getByLabel('Your reply to the customer')).toHaveValue('')
  await page.getByRole('button', { name: 'Return to assistant' }).click()
  await expect(page.getByRole('button', { name: 'Send reply' })).toHaveCount(0)
  await expect(page).toHaveURL('/app/nour/inbox')  // on to the next customer
  expect(writes.map(w => [w.path, w.body.expected_revision])).toEqual([['claim', 2], ['reply', 3], ['state', 4]])
  expect(writes[1].body.text).toBe('أهلاً، أنا منى من فريق الدعم')
})

test('owner assigns to staff members only and a stale revision reloads with a clear message', async ({ page }) => {
  const { state } = await setup(page, 'OWNER')
  await row(page).click()
  const assign = page.getByLabel('Assigned to')
  await expect(assign.locator('option')).toHaveText(['Nobody', 'mona@example.test', 'ali@example.test'])
  state.handoff.revision = 5  // someone else acted meanwhile
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('alert')).toContainText('This conversation changed')
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('button', { name: 'Back to the queue' })).toBeVisible()
  await expect(assign).toHaveValue(me)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('on a phone the open conversation takes the page, and back returns to the list', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await setup(page, 'AGENT')
  await row(page).click()
  await expect(page.getByRole('button', { name: 'Take over' })).toBeInViewport()
  await expect(page.getByLabel('Your reply to the customer')).toBeInViewport({ ratio: 1 })
  await expect(row(page)).toBeHidden()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.getByRole('link', { name: 'Back', exact: true }).click()
  await expect(row(page)).toBeVisible()
  await expect(page.getByText('Choose a conversation.')).toBeHidden()  // no empty half under the list
  await expect(page.getByRole('button', { name: 'Take over' })).toHaveCount(0)
})

test('overdue conversations are marked and the owner sets working hours and the away message (EXT-03.D)', async ({ page }) => {
  const { writes, state } = await setup(page, 'OWNER', { overdue: true })
  await expect(row(page).locator('.overdue-tag')).toHaveText('Overdue')
  await expect(row(page)).toContainText(/waiting \d+ h/)
  await page.getByRole('button', { name: 'Working hours & away message' }).click()
  const panel = page.getByRole('form', { name: 'Working hours' })
  await expect(panel.getByRole('status').first()).toHaveText('Open now')
  await expect(panel.getByLabel('Away message (English)')).toHaveAttribute('placeholder', 'Our team is away')
  await panel.getByLabel('Use working hours', { exact: false }).check()
  await panel.getByLabel('Time zone').selectOption('Africa/Cairo')
  await panel.getByLabel('Saturday').check()
  await panel.getByLabel('Saturday from').fill('10:00')
  await panel.getByLabel('Saturday to').fill('09:00')
  await panel.getByRole('button', { name: 'Save working hours' }).click()
  await expect(panel.getByRole('alert')).toContainText('closing time after its opening time')
  expect(writes.filter(w => w.path === 'support')).toHaveLength(0)
  await panel.getByLabel('Saturday to').fill('00:00')  // midnight
  await panel.getByLabel('Away message (English)').fill('  Back at 10 tomorrow  ')
  await panel.getByLabel('Mark a waiting conversation as overdue after', { exact: false }).fill('30')
  await panel.getByRole('button', { name: 'Save working hours' }).click()
  await expect(panel.getByText('Working hours saved.')).toBeVisible()
  await expect(panel.getByRole('status').first()).toHaveText('Closed now')
  expect(writes.at(-1)!.body).toEqual({ expected_revision: 0, hours_enabled: true, timezone: 'Africa/Cairo',
    weekly: { sat: [{ open: '10:00', close: '24:00' }] }, away_message_ar: null, away_message_en: 'Back at 10 tomorrow',
    overdue_minutes: 30 })
  expect(state.support.revision).toBe(1)
})

test('support agents do not see the working hours settings', async ({ page }) => {
  await setup(page, 'AGENT')
  await expect(row(page)).toBeVisible()
  await expect(page.getByRole('button', { name: 'Working hours & away message' })).toHaveCount(0)
})

/** Records notifications instead of showing them; `answer` is what the visitor picks in the permission prompt. */
async function fakeNotifications(page: Page, answer: 'granted' | 'denied') {
  await page.clock.install()
  await page.addInitScript(result => {
    const shown: any[] = []
    class Fake {
      static permission = 'default'
      static requestPermission = async () => (Fake.permission = result)
      onclick: null | (() => void) = null
      constructor(public title: string, public options: any) { shown.push(this) }
      close() {}
    }
    Object.assign(window, { Notification: Fake, shown })
  }, answer)
}

test('staff turn on browser alerts: one per event, no customer text, and a click opens the conversation (EXT-03.F)', async ({ page }) => {
  await fakeNotifications(page, 'granted')
  const { state, writes } = await setup(page, 'AGENT')
  await expect(page).toHaveTitle('(1) Inbox · Nour · Sanad Connect')
  await page.getByLabel('Browser notifications').click()
  await expect(page.getByLabel('Browser notifications')).toBeChecked()
  expect(writes).toEqual([{ path: 'preferences', body: { browser: true, sound: false } }])
  const poll = async () => {
    const answered = page.waitForResponse(r => r.url().endsWith('/inbox/summary'))
    await page.clock.runFor(20_000); await answered
  }
  const titles = () => page.evaluate(() => (window as any).shown.map((n: any) => `${n.title} | ${n.options.body}`))
  state.alerts = [{ key: `waiting:${id(7)}:1`, kind: 'waiting', conversation_id: id(7) }]
  await poll()
  await expect.poll(titles).toEqual(['New conversation waiting for staff | Open the inbox to see it.'])
  await poll(); await poll()
  expect(await titles()).toHaveLength(1)
  await page.getByRole('link', { name: 'Home', exact: true }).click()
  await expect(page).toHaveURL('/app/nour')
  await page.evaluate(() => (window as any).shown[0].onclick())
  await expect(page.getByRole('button', { name: 'Take over' })).toBeVisible()
  await expect(page).toHaveURL(`/app/nour/inbox/${id(7)}`)
  expect(await page.evaluate(() => Object.keys(localStorage).filter(k => k !== 'sanad.locale'))).toEqual([])
})

test('a refused notification permission saves nothing and explains what to do', async ({ page }) => {
  await fakeNotifications(page, 'denied')
  const { writes } = await setup(page, 'AGENT')
  await page.getByLabel('Browser notifications').click()
  await expect(page.getByText('Notifications are blocked for this site.', { exact: false })).toBeVisible()
  await expect(page.getByLabel('Browser notifications')).not.toBeChecked()
  expect(writes).toEqual([])
})
