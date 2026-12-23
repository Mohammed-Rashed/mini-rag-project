import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour' }
const token = (n: number) => String(n).padStart(43, 'L')

async function setup(page: Page, role: 'OWNER' | 'ADMIN') {
  const members = [{ id: id(9), email: 'owner@example.test', role: 'OWNER' }, { id: id(10), email: 'editor@example.test', role: 'EDITOR' }]
  const invited: { id: string; email: string; role: string; expires_at: string; expired: boolean }[] = []
  const writes: { method: string; path: string; body: any }[] = [], state = { down: false, links: 0, reads: 0 }
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), method = req.method(), path = new URL(req.url()).pathname
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [{ ...org, role }] } })
    if (path.endsWith('/inbox/summary')) return route.fulfill({ json: { waiting: 0, mine: 0 } })
    if (state.down) return route.abort()
    if (method !== 'GET') writes.push({ method, path: path.split('/').slice(5).join('/'), body: req.postDataJSON() })
    if (path.endsWith('/members') && method === 'GET') { state.reads++; return route.fulfill({ json: members }) }
    if (path.includes('/invitations') && role !== 'OWNER') return route.fulfill({ status: 403, json: {} })
    if (path.endsWith('/invitations') && method === 'GET') return route.fulfill({ json: invited })
    if (path.endsWith('/invitations') && method === 'POST') {
      const { email, role } = req.postDataJSON()
      if (members.some(m => m.email === email)) return route.fulfill({ status: 409, json: { detail: 'member' } })
      if (email === 'one-too-many@example.test') return route.fulfill({ status: 429, json: { detail: 'limit' } })
      let one = invited.find(i => i.email === email)
      if (!one) { one = { id: id(20 + invited.length), email, role, expires_at: '', expired: false }; invited.unshift(one) }
      Object.assign(one, { role, expires_at: '2026-12-30T10:00:00Z', expired: false })
      return route.fulfill({ status: 201, json: { ...one, token: token(++state.links) } })
    }
    const list = path.includes('/invitations/') ? invited : members, at = (list as { id: string }[]).findIndex(row => path.endsWith(`/${row.id}`))
    if (at < 0) return route.fulfill({ status: 404, json: {} })
    if (method === 'PUT') members[at].role = req.postDataJSON().role
    if (method === 'DELETE') list.splice(at, 1)
    return route.fulfill({ status: 204 })
  })
  await signIn(page, '/app/nour/team')
  return { writes, members, invited, state }
}

test('owner invites a support agent with a link, replaces it and cancels it', async ({ context, page }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const { writes } = await setup(page, 'OWNER')
  await page.getByRole('button', { name: 'Invite a member' }).click()
  const form = page.getByRole('form', { name: 'Invite a member' }), card = page.getByRole('region', { name: 'Invitation link' })
  await expect(form.getByLabel('Role')).toHaveValue('AGENT')
  await expect(form).toContainText('Only the inbox')
  for (const [email, problem] of [['editor@example.test', 'Already a member.'], ['one-too-many@example.test', 'Cancel some invitations first.']]) {
    await form.getByLabel('Email address').fill(email)
    await form.getByRole('button', { name: 'Create the link' }).click()
    await expect(page.getByRole('alert')).toContainText(problem)
  }
  await form.getByLabel('Email address').fill(' Mona@Example.test ')
  await form.getByRole('button', { name: 'Create the link' }).click()
  await expect(form).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(card).toBeFocused()  // the keyboard and the eye go to the link
  await expect(card.getByRole('heading')).toHaveText('Send this link to mona@example.test')
  await card.getByRole('button', { name: 'Copy: Invitation link' }).click()
  const link = (n: number) => `${new URL(page.url()).origin}/invite#en.${token(n)}`
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(link(1))
  await card.getByRole('button', { name: 'Done' }).click()
  await expect(card).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText(token(1))
  const waiting = page.getByRole('list', { name: 'Not joined yet' }), mona = waiting.getByRole('listitem')
  await expect(mona).toContainText('mona@example.test')
  await expect(mona).toContainText('Support agent')
  await expect(mona).toContainText('The link works until 30 Dec 2026')
  await mona.getByRole('button', { name: 'New link' }).click()
  await expect(card).toContainText(link(2))
  await expect(mona).toHaveCount(1)
  const sure = page.getByRole('group', { name: 'Cancel the invitation for mona@example.test?' })
  await mona.getByRole('button', { name: 'Cancel invitation' }).click()
  await sure.getByRole('button', { name: 'Keep it' }).click()
  await expect(sure).toHaveCount(0)
  await mona.getByRole('button', { name: 'Cancel invitation' }).click()
  await sure.getByRole('button', { name: 'Cancel invitation' }).click()
  await expect(page.getByRole('status')).toHaveText('Invitation cancelled. Its link no longer works.')
  await expect(waiting).toHaveCount(0)
  await expect(card).toHaveCount(0)  // nobody sends a link that stopped working
  expect(writes).toEqual([...['editor@example.test', 'one-too-many@example.test', 'mona@example.test', 'mona@example.test']
    .map(email => ({ method: 'POST', path: 'invitations', body: { email, role: 'AGENT' } })), { method: 'DELETE', path: `invitations/${id(20)}`, body: null }])
})

test('the team page follows who joined when the owner comes back to it', async ({ page }) => {
  const { members, invited, state } = await setup(page, 'OWNER')
  invited.push({ id: id(30), email: 'late@example.test', role: 'VIEWER', expires_at: '2026-12-20T10:00:00Z', expired: true })
  await page.getByRole('button', { name: 'Invite a member' }).click()
  await page.getByLabel('Email address').fill('mona@example.test')
  await page.getByRole('button', { name: 'Create the link' }).click()
  const card = page.getByRole('region', { name: 'Invitation link' }), waiting = page.getByRole('list', { name: 'Not joined yet' })
  await expect(card).toBeVisible()
  await expect(waiting.getByRole('listitem').filter({ hasText: 'late@example.test' })).toContainText('The link is out of date')
  const comeBack = () => page.evaluate(() => window.dispatchEvent(new Event('focus')))
  state.down = true
  await Promise.all([page.waitForEvent('requestfailed'), comeBack()])  // the connection is not back yet: what is on the page stays
  await expect(card).toBeVisible()
  await expect(page.getByText('owner@example.test').first()).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  state.down = false
  members.push({ ...invited.shift()!, id: id(11) })
  await comeBack()
  await expect(page.getByLabel('Role · mona@example.test')).toHaveValue('AGENT')
  await expect(card).toHaveCount(0)  // the link was used
  await expect(waiting.getByRole('listitem')).toHaveCount(1)
  members.push({ ...invited.shift()!, id: id(12) })  // the last one joins just before the owner cancels
  await waiting.getByRole('button', { name: 'Cancel invitation' }).click()
  await page.getByRole('group').getByRole('button', { name: 'Cancel invitation' }).click()
  await expect(page.getByRole('alert')).toHaveText('This invitation was already used or cancelled. The list is up to date now.')
  await expect(page.getByLabel('Role · late@example.test')).toHaveValue('VIEWER')
  await expect(waiting).toHaveCount(0)
})

test('owner changes a role and removes access after confirming', async ({ page }) => {
  const { writes } = await setup(page, 'OWNER')
  await expect(page.getByLabel('Role · owner@example.test')).toHaveCount(0)  // the owner row cannot be changed
  await page.getByLabel('Role · editor@example.test').selectOption('VIEWER')
  await expect(page.getByRole('status')).toHaveText('Role updated.')
  await page.locator('.team-row', { hasText: 'editor@example.test' }).getByRole('button', { name: 'Remove' }).click()
  await page.getByRole('group', { name: /^Remove access for .+@example.test\?$/ }).getByRole('button', { name: 'Remove access' }).click()
  await expect(page.locator('.team-row', { hasText: 'editor@example.test' })).toHaveCount(0)
  expect(writes.map(w => [w.method, w.path, w.body])).toEqual([['PUT', `members/${id(10)}`, { role: 'VIEWER' }], ['DELETE', `members/${id(10)}`, null]])
})

test('admin sees the team read-only', async ({ page }) => {
  const { writes } = await setup(page, 'ADMIN')
  await expect(page.getByText('Only the owner can invite people')).toBeVisible()
  await expect(page.locator('.team-row', { hasText: 'editor@example.test' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Invite a member' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Remove' })).toHaveCount(0)
  expect(writes).toEqual([])
})
