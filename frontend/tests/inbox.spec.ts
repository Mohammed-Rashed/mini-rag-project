import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour' }
const me = id(9)
const message = (sequence: number, role: string, text: string) => ({ id: id(100 + sequence), sequence, role, text, status: 'COMPLETED',
  created_at: '2026-12-21T10:00:00Z', sources: [], tool_results: [], author_user_id: role === 'staff' ? me : null })

async function setup(page: Page, role: 'AGENT' | 'OWNER') {
  const state = { handoff: { state: 'waiting_for_staff', revision: 2, reason: 'customer_request', at: '2026-12-21T10:00:00Z',
    assigned_user_id: null as string | null, assigned_to_me: false },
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
    if (path.endsWith('/inbox/summary')) return route.fulfill({ json: { waiting: state.handoff.state === 'waiting_for_staff' ? 1 : 0, mine: 0 } })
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
  await page.goto('/')
  await page.getByLabel('Email address').fill('mona@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  return { state, writes }
}

test('a support agent sees only the inbox, takes over, replies and returns the chat to the assistant', async ({ page }) => {
  const { writes } = await setup(page, 'AGENT')
  for (const name of ['Knowledge bases', 'Assistants', 'Playground', 'Integration', 'Conversations', 'Usage'])
    await expect(page.getByRole('button', { name, exact: true })).toBeDisabled()
  const inbox = page.getByRole('button', { name: /Inbox/ })
  await expect(inbox).toContainText('1')  // new-handoff badge
  await inbox.click()
  await page.getByRole('button', { name: /Website visitor/ }).click()
  await expect(page.getByText('عايز أكلم موظف').last()).toBeVisible()
  await expect(page.getByLabel('Assigned to')).toHaveCount(0)  // assignment is for owners and admins
  await page.getByRole('button', { name: 'Take over' }).click()
  await page.getByLabel('Your reply to the customer').fill('  أهلاً، أنا منى من فريق الدعم  ')
  await page.getByRole('button', { name: 'Send reply' }).click()
  await expect(page.locator('.turn-staff')).toContainText('أهلاً، أنا منى من فريق الدعم')
  await expect(page.getByLabel('Your reply to the customer')).toHaveValue('')
  await page.getByRole('button', { name: 'Return to assistant' }).click()
  await expect(page.getByRole('button', { name: 'Send reply' })).toHaveCount(0)
  expect(writes.map(w => [w.path, w.body.expected_revision])).toEqual([['claim', 2], ['reply', 3], ['state', 4]])
  expect(writes[1].body.text).toBe('أهلاً، أنا منى من فريق الدعم')
})

test('owner assigns to staff members only and a stale revision reloads with a clear message', async ({ page }) => {
  const { state } = await setup(page, 'OWNER')
  await page.getByRole('button', { name: /Inbox/ }).click()
  await page.getByRole('button', { name: /Website visitor/ }).click()
  const assign = page.getByLabel('Assigned to')
  await expect(assign.locator('option')).toHaveText(['Nobody', 'mona@example.test', 'ali@example.test'])
  state.handoff.revision = 5  // someone else acted meanwhile
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('alert')).toContainText('This conversation changed')
  await page.getByRole('button', { name: 'Take over' }).click()
  await expect(page.getByRole('button', { name: 'Close conversation' })).toBeVisible()
})
