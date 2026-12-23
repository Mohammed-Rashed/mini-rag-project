import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'
// EXT-03.H: the owner of the company that runs the platform starts new companies with a link for their owners.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const token = (n: number) => String(n).padStart(43, 'L')
const sanad = { id: id(1), name: 'Sanad', slug: 'sanad', role: 'OWNER', platform: true }, cedar = { id: id(2), name: 'Cedar', slug: 'cedar', role: 'OWNER' }

async function setup(page: Page, memberships: object[] = [sanad], path = '/app/sanad/companies') {
  const companies = [{ id: sanad.id, name: sanad.name, slug: 'sanad', owner: 'owner@example.test', created_at: '2026-10-01T10:00:00Z' }]
  const invited: { id: string; name: string; slug: string; email: string; role: string; expires_at: string; expired: boolean }[] = []
  const state = { limits: true, links: 0, down: false }, writes: { method: string; path: string; body: any }[] = [], reads: string[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(), method = req.method(), path = new URL(req.url()).pathname, body = req.postDataJSON()
    const json = (json: unknown, status = 200) => route.fulfill({ json, status })
    if (path.endsWith('/auth/refresh')) return json({}, 401)
    if (path.endsWith('/auth/login')) return json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 })
    if (path.endsWith('/me')) return json({ id: id(9), email: 'owner@example.test', memberships })
    if (path.endsWith('/inbox/summary')) return json({ waiting: 0, mine: 0, alerts: [] })
    if (!path.includes('/companies')) return json({}, 503)
    if (state.down) return route.abort()
    if (method === 'GET') { reads.push(path); return json({ companies, invitations: invited }) }
    writes.push({ method, path: path.split('/companies')[1], body })
    if (method === 'DELETE') {
      const at = invited.findIndex(i => path.endsWith(`/invitations/${i.id}`))
      return at < 0 ? json({}, 404) : (invited.splice(at, 1), route.fulfill({ status: 204 }))
    }
    if (!state.limits) return json({ detail: 'limits_not_set' }, 409)
    let one = invited.find(i => i.slug === body.slug)
    if (companies.some(c => c.slug === body.slug) || (one && one.email !== body.email)) return json({ detail: 'secret detail' }, 409)
    if (!one) { one = { ...body, id: id(20 + invited.length), role: 'OWNER', expires_at: '', expired: false }; invited.unshift(one!) }
    Object.assign(one!, body, { expires_at: '2026-12-30T10:00:00Z', expired: false })
    return json({ ...one, token: token(++state.links) }, 201)
  })
  await signIn(page, path)
  return { companies, invited, state, writes, reads }
}
const form = (page: Page) => page.getByRole('form', { name: 'New company' }), card = (page: Page) => page.getByRole('region', { name: 'Invitation link' })
const waiting = (page: Page) => page.getByRole('list', { name: 'Not joined yet' }), create = (page: Page) => form(page).getByRole('button', { name: 'Create the link' })
async function fill(page: Page, name: string, email: string, slug?: string) {
  await form(page).getByLabel('Company name').fill(name)
  await form(page).getByLabel('Owner’s email').fill(email)
  if (slug !== undefined) await form(page).getByLabel('Its name in links').fill(slug)
}

test('the platform owner starts a company with a link, replaces it and cancels it', async ({ context, page }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write'])
  const { writes } = await setup(page)
  const list = page.getByRole('list', { name: 'Companies' })
  await expect(list.getByRole('listitem')).toHaveText(/^SSanadyoursowner@example\.test · \/app\/sanadSince 1 October 2026$/)
  await expect(page).toHaveTitle('Companies · Sanad · Sanad Connect')
  await page.getByRole('button', { name: 'New company' }).click()
  await expect(form(page).getByLabel('Company name')).toBeFocused()
  await expect(form(page)).toContainText('with the same usage limits as yours')
  await fill(page, ' Nour Store ', ' Mona@Example.test ')
  await create(page).click()
  await expect(form(page)).toHaveCount(0)
  await expect(card(page)).toBeFocused()  // the keyboard and the eye go to the link
  await expect(card(page).getByRole('heading')).toHaveText('Send this link to mona@example.test')
  await expect(card(page)).toContainText('Whoever has it becomes the owner of the company')
  await card(page).getByRole('button', { name: 'Copy: Invitation link' }).click()
  const link = (n: number) => `${new URL(page.url()).origin}/invite#en.${token(n)}`
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(link(1))
  await card(page).getByRole('button', { name: 'Done' }).click()
  await expect(page.locator('body')).not.toContainText(token(1))
  const nour = waiting(page).getByRole('listitem')
  await expect(nour).toContainText('Nour Store')
  await expect(nour).toContainText('mona@example.test · /app/nour-store')
  await expect(nour).toContainText('The link works until 30 Dec 2026')
  await nour.getByRole('button', { name: 'New link' }).click()
  await expect(card(page)).toContainText(link(2))
  await expect(nour).toHaveCount(1)
  await nour.getByRole('button', { name: 'Cancel invitation' }).click()
  await page.getByRole('group', { name: 'Cancel the invitation for mona@example.test?' }).getByRole('button', { name: 'Cancel invitation' }).click()
  await expect(page.getByRole('status')).toHaveText('Invitation cancelled. Its link no longer works.')
  await expect(waiting(page)).toHaveCount(0)
  await expect(card(page)).toHaveCount(0)
  await expect(list.getByRole('listitem')).toHaveCount(1)  // nothing started
  const body = { name: 'Nour Store', slug: 'nour-store', email: 'mona@example.test' }
  expect(writes).toEqual([{ method: 'POST', path: '', body }, { method: 'POST', path: '', body }, { method: 'DELETE', path: `/invitations/${id(20)}`, body: null }])
})

test('the name in links follows a Latin name until somebody types one', async ({ page }) => {
  const { writes } = await setup(page)
  await page.getByRole('button', { name: 'New company' }).click()
  const name = form(page).getByLabel('Company name'), slug = form(page).getByLabel('Its name in links')
  await expect(slug).toHaveAccessibleDescription(/^Small English letters, numbers and dashes, like nour-store\./)
  await fill(page, 'متجر نور', 'mona@example.test')
  await expect(slug).toHaveValue('')
  await expect(create(page)).toBeDisabled()  // an Arabic name has none of its own
  await name.fill('Nour & Sons 24')
  await expect(slug).toHaveValue('nour-sons-24')
  await slug.fill('Nour Store')
  await expect(slug).toHaveValue('nour-store')
  await name.fill('متجر نور')
  await expect(slug).toHaveValue('nour-store')
  for (const wrong of ['متجر', 'nour-', 'nour.store']) {
    await slug.fill(wrong)
    await create(page).click()
    await expect(page.getByRole('alert')).toContainText('Small English letters, numbers and dashes')
  }
  expect(writes).toEqual([])
  await slug.fill('nour')
  await create(page).click()
  await expect(card(page)).toBeVisible()
  expect(writes[0].body).toEqual({ name: 'متجر نور', slug: 'nour', email: 'mona@example.test' })
  await page.getByRole('button', { name: 'New company' }).click()
  for (const label of ['Company name', 'Owner’s email', 'Its name in links']) await expect(form(page).getByLabel(label)).toHaveValue('')  // ready for the next one
  await expect(card(page)).toHaveCount(0)
})

test('a refusal says what to do, and keeps what was typed', async ({ page }) => {
  const { state, invited, writes } = await setup(page)
  invited.push({ id: id(30), name: 'Nour', slug: 'nour', email: 'mona@example.test', role: 'OWNER', expires_at: '2026-12-20T10:00:00Z', expired: true })
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(waiting(page)).toContainText('The link is out of date')
  await page.getByRole('button', { name: 'New company' }).click()
  const says = async (text: string) => { await create(page).click(); await expect(page.getByRole('alert')).toHaveText(text) }
  await fill(page, 'Sanad', 'ali@example.test')
  await says('This name in links is taken. Choose another one.')
  await fill(page, 'Nour', 'ali@example.test')
  await says('This name in links is kept for an invitation in the list. Choose another one, or cancel that invitation first.')
  state.limits = false
  await fill(page, 'Cedar', 'ali@example.test')
  await says('Your own company has no active usage limits. Set them first: a new company starts with the same ones.')
  const before = writes.length
  await fill(page, 'Cedar', 'ali@localhost')
  await says('Check the company name and the email address.')
  expect(writes.length).toBe(before)
  await fill(page, 'Cedar', 'ali@example.test')
  state.down = true
  await says('Something went wrong. Please try again.')
  await expect(form(page).getByLabel('Company name')).toHaveValue('Cedar')
  await expect(page.locator('body')).not.toContainText('secret detail')
  Object.assign(state, { down: false, limits: true })
  await create(page).click()
  await expect(card(page)).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('the page shows who joined when the owner comes back to it', async ({ page }) => {
  const { companies, invited } = await setup(page)
  await page.getByRole('button', { name: 'New company' }).click()
  await fill(page, 'Nour Store', 'mona@example.test')
  await create(page).click()
  await expect(card(page)).toBeVisible()
  const { name, slug, email } = invited.shift()!
  companies.unshift({ id: id(3), name, slug, owner: email, created_at: '2026-12-23T10:00:00Z' })
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  const first = page.getByRole('list', { name: 'Companies' }).getByRole('listitem').first()
  await expect(first).toContainText('Nour Storemona@example.test · /app/nour-storeSince 23 December 2026')
  await expect(first).not.toContainText('yours')
  await expect(card(page)).toHaveCount(0)  // the link was used
  await expect(waiting(page)).toHaveCount(0)
})

test('nobody else has the page', async ({ page }) => {
  const menu = page.getByRole('navigation', { name: 'Menu' }).getByRole('link', { name: 'Companies' })
  const { reads } = await setup(page, [{ ...sanad, role: 'ADMIN' }, cedar])
  await expect(page.getByText('Access unavailable.')).toBeVisible()  // an admin of the platform's own company
  await expect(menu).toHaveCount(0)
  await page.goto('/app/cedar/companies')
  await signIn(page, '/app/cedar/companies')
  await expect(page.getByRole('heading', { name: 'Companies' })).toBeVisible()
  await expect(page.getByText('Access unavailable.')).toBeVisible()  // the owner of another company
  await expect(menu).toHaveCount(0)
  expect(reads).toEqual([])
})

test('changing the company from this page opens the other one’s first page', async ({ page }) => {
  await setup(page, [sanad, cedar])
  await expect(page.getByRole('navigation', { name: 'Menu' }).getByRole('link', { name: 'Companies' })).toHaveAttribute('aria-current', 'page')
  await page.getByLabel('Organization', { exact: true }).selectOption('Cedar')
  await expect(page).toHaveURL('/app/cedar')
})

test('it fits a phone in both languages', async ({ page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  const { invited } = await setup(page), fits = () => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)
  invited.push({ id: id(30), name: 'شركة النور للتجارة والتوزيع والخدمات اللوجستية', slug: 'a-very-long-name-in-links-that-somebody-typed-for-their-company', role: 'OWNER',
    email: 'a.very.long.address.of.an.owner@a-very-long-company-name.example.test', expires_at: '2026-12-30T10:00:00Z', expired: false })
  await page.getByRole('button', { name: 'New company' }).click()
  await fill(page, 'Nour Store', 'mona@example.test')
  expect(await fits()).toBe(true)
  await create(page).click()
  await expect(card(page)).toBeVisible()
  await expect(waiting(page).getByRole('listitem')).toHaveCount(2)
  expect(await fits()).toBe(true)
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.getByRole('heading', { name: 'الشركات', level: 1 })).toBeVisible()
  await expect(page.getByText('اللي معاه الرابط هيبقى صاحب الشركة')).toBeVisible()
  expect(await fits()).toBe(true)
  await page.getByRole('button', { name: 'شركة جديدة' }).click()
  await expect(page.getByLabel('اسمها في الرابط')).toHaveAttribute('dir', 'ltr')
  expect(await fits()).toBe(true)
})
