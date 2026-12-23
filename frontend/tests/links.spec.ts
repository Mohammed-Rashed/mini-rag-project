import { expect, test } from '@playwright/test'
import type { BrowserContext } from '@playwright/test'
import { signIn } from './sign-in'
// UX-01: every page has its own link, and the tabs of one browser share one sign-in.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const companies = [{ id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }, { id: id(2), name: 'Cedar', slug: 'cedar', role: 'VIEWER' }]
const kb = { id: id(3), name: 'Policies', public_id: 'Policies', status: 'ACTIVE', content_epoch: 1 }
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total: items.length, total_pages: items.length ? 1 : 0 })

/** One sign-in as the real server keeps it: only its newest access token works, and each refresh cookie is taken once. */
async function server(context: BrowserContext) {
  const state = { refreshes: 0, members: [{ id: id(9), email: 'owner@example.test', role: 'OWNER' }], invited: [] as { id: string; email: string }[] }
  let issued = 0, access = '', refresh = '', cookie = ''  // `cookie` is the browser's copy; it changes when the answer arrives
  await context.route('**/api/v1/**', async route => {
    const request = route.request(), method = request.method(), path = new URL(request.url()).pathname.replace('/api/v1', '')
    const renew = async () => {
      access = `Bearer ${String(++issued).padStart(43, 'a')}`; refresh = `r${issued}`
      const next = refresh
      await new Promise(done => setTimeout(done, 40))
      cookie = next
      return route.fulfill({ json: { access_token: `Bearer ${String(issued).padStart(43, 'a')}`.slice(7), token_type: 'bearer', expires_in: 900 } })
    }
    if (path === '/auth/login') return renew()
    if (path === '/auth/logout') { access = refresh = cookie = ''; return route.fulfill({ status: 204 }) }
    if (path === '/auth/refresh') {
      state.refreshes++
      if (cookie && cookie === refresh) return renew()
      access = refresh = cookie = ''
      return route.fulfill({ status: 401, json: {} })
    }
    if (!access || request.headers().authorization !== access) return route.fulfill({ status: 401, json: {} })
    if (path === '/me') return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: companies } })
    if (path.endsWith('/inbox/summary')) return route.fulfill({ json: { waiting: 0, mine: 0, alerts: [] } })
    if (path.endsWith('/invitations') && method === 'POST') {
      const made = { id: id(20 + state.invited.length), ...request.postDataJSON(), expires_at: '2026-12-30T10:00:00Z', expired: false }
      state.invited.push(made)
      return route.fulfill({ status: 201, json: { ...made, token: 'i'.repeat(43) } })
    }
    if (path.endsWith('/invitations')) return route.fulfill({ json: state.invited })
    if (path.endsWith('/members')) return route.fulfill({ json: state.members })
    if (path.endsWith('/knowledge-bases') || path.endsWith('/documents')) return route.fulfill({ json: pageOf(path.endsWith('/documents') ? [] : [kb]) })
    if (path.endsWith(`/knowledge-bases/${kb.id}`)) return route.fulfill({ json: kb })
    return route.fulfill({ status: 404, json: {} })
  })
  return { state, expire: () => { access = 'expired' } }
}

test('a page opens from its link, and stays through sign-in, reload, back, forward and a new tab', async ({ context, page }) => {
  await server(context)
  await page.goto(`/app/nour/knowledge/${kb.id}`)
  await expect(page.getByText('Sign in to open the page you asked for.')).toBeVisible()
  await signIn(page, `/app/nour/knowledge/${kb.id}`)
  const documents = page.getByRole('heading', { name: 'Policies', level: 1 })
  await expect(documents).toBeVisible()
  await expect(page).toHaveTitle('Knowledge bases · Nour · Sanad Connect')
  await page.reload()
  await expect(documents).toBeVisible()
  await page.getByRole('link', { name: 'Team', exact: true }).click()
  await expect(page).toHaveURL('/app/nour/team')
  await expect(page.getByRole('main')).toBeFocused()  // reading goes on at the new page
  await expect(page.getByRole('link', { name: 'Team', exact: true })).toHaveAttribute('aria-current', 'page')
  await page.goBack()
  await expect(documents).toBeVisible()
  await page.goForward()
  await expect(page.getByRole('heading', { name: 'Team', level: 1 })).toBeVisible()
  const opened = context.waitForEvent('page')
  await page.getByRole('link', { name: 'Knowledge bases', exact: true }).click({ modifiers: ['ControlOrMeta'] })
  await expect((await opened).getByRole('heading', { name: 'Policies' })).toBeVisible()  // and nobody signs in again
  await expect(page).toHaveURL('/app/nour/team')
})

test('a link that cannot open says why, and shows the way on', async ({ context, page }) => {
  await server(context)
  await signIn(page, '/app/acme/inbox')
  await expect(page.getByRole('heading', { name: 'This organization is not in your account' })).toBeVisible()
  await page.getByRole('main').getByRole('link', { name: 'Cedar' }).click()
  await expect(page).toHaveURL('/app/cedar')
  await page.goto('/app/cedar/usage')
  await expect(page.getByText('Access unavailable. Contact your administrator.')).toBeVisible()
  await expect(page.getByRole('navigation', { name: 'Menu' }).getByRole('link')).toHaveText(['Home', 'Knowledge bases', 'Assistants'])
  for (const [at, gone] of [['inbox', 'This conversation is not in your inbox'], ['conversations', 'This conversation is not here'], ['questions', 'This conversation is not here'],
    ['assistants', 'This assistant is not here'], ['playground', 'This assistant is not here'], ['knowledge', 'This knowledge base is not here']]) {
    await page.goto(`/app/nour/${at}/${id(404)}`)  // deleted, or never there
    await expect(page.getByRole('heading', { name: gone })).toBeVisible()
  }
  await page.getByRole('link', { name: 'All knowledge bases' }).click()
  await expect(page.getByRole('heading', { name: 'Policies' })).toBeVisible()
  for (const path of ['/app/nour/knowlege', '/app/nour/usage/7', '/app/nour/team/list/all']) {
    await page.goto(path)
    await expect(page.getByRole('heading', { name: 'This page does not exist' })).toBeVisible()
  }
  await page.getByRole('link', { name: 'Go to the home page' }).click()
  await expect(page).toHaveURL('/app/nour')  // still in the same company
})

test('another company opens at the same page where that is allowed, never at the same item', async ({ context, page }) => {
  await server(context)
  await signIn(page, `/app/nour/knowledge/${kb.id}`)
  const company = page.getByLabel('Organization', { exact: true })
  await company.selectOption(companies[1].id)
  await expect(page).toHaveURL('/app/cedar/knowledge')
  await company.selectOption(companies[0].id)
  await expect(page).toHaveURL('/app/nour/knowledge')
  await page.getByRole('button', { name: 'New knowledge base' }).click()
  await page.getByLabel('Knowledge base name').fill('Only for Nour')
  await company.selectOption(companies[1].id)
  await expect(page).toHaveURL('/app/cedar/knowledge')
  await company.selectOption(companies[0].id)
  await expect(page.getByRole('button', { name: 'New knowledge base' })).toBeVisible()
  await expect(page.getByLabel('Knowledge base name')).toHaveCount(0)  // what was typed for one company never waits in another
  await page.goto('/app/nour/team')
  await company.selectOption(companies[1].id)
  await expect(page).toHaveURL('/app/cedar')
})

test('tabs side by side share one sign-in: both renew it at once, a change is made once, and signing out reaches both', async ({ context, page }) => {
  const { state, expire } = await server(context)
  await signIn(page, '/app/nour/team')
  await page.getByRole('button', { name: 'Invite a member' }).click()
  await page.getByRole('form').getByLabel('Email address').fill('mona@example.test')
  const second = await context.newPage()
  await second.goto('/app/nour/knowledge')
  await expect(second.getByRole('heading', { name: 'Policies' })).toBeVisible()
  const before = state.refreshes
  expire()  // fifteen minutes later
  await Promise.all([page.getByRole('button', { name: 'Create the link' }).click(), second.getByRole('button', { name: 'Refresh', exact: true }).click()])
  await expect(page.getByRole('heading', { name: 'Send this link to mona@example.test' })).toBeVisible()
  await expect(second.getByRole('heading', { name: 'Policies' })).toBeVisible()
  expect(state.invited.map(i => i.email)).toEqual(['mona@example.test'])
  expect(state.refreshes).toBe(before + 1)
  await second.getByRole('button', { name: 'Sign out' }).click()
  await expect(second).toHaveURL('/')
  await expect(page.getByText('Sign in to open the page you asked for.')).toBeVisible()
  expect(await page.evaluate(() => [localStorage.length, sessionStorage.length])).toEqual([0, 0])
})

test('the phone menu opens over the page, closes with Escape, and follows a link', async ({ context, page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  const { state } = await server(context)
  for (let n = 1; n < 12; n++) state.members.push({ id: id(20 + n), email: `staff${n}@example.test`, role: 'AGENT' })
  await signIn(page, '/app/nour/team')
  const button = page.getByRole('button', { name: 'Menu' }), menu = page.getByRole('navigation', { name: 'Menu' }), behind = page.locator('.main-column')
  await expect(menu).toBeHidden()
  await button.click()
  await expect(menu.getByRole('link', { name: 'Home' })).toBeFocused()
  await expect(behind).toHaveAttribute('inert')  // the keyboard and the screen reader stay in the menu
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await expect(button).toBeFocused()
  await expect(behind).not.toHaveAttribute('inert')
  await page.setViewportSize({ width: 390, height: 360 })
  await page.getByText('staff11@example.test').first().scrollIntoViewIfNeeded()
  expect(await page.evaluate(() => window.scrollY)).toBeGreaterThan(0)
  await button.click()
  await menu.getByRole('link', { name: 'Home' }).click()
  await expect(page).toHaveURL('/app/nour')
  await expect(menu).toBeHidden()
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBe(0)  // a new page is read from its top
})
