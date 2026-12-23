import { expect, test } from '@playwright/test'
import type { BrowserContext, Page } from '@playwright/test'
import { signIn } from './sign-in'
// EXT-03.G: an invitation link opens a page where the person joins the team, and is signed in.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const TOKEN = 'aB3-_'.padEnd(43, 'x'), link = (locale = 'en') => `/invite#${locale}.${TOKEN}`
const PASSWORD = 'a long password', team = { id: id(1), name: 'متجر نور', slug: 'nour' }

/** The accounts, one invitation for mona@example.test, and one sign-in per browser: the newest token works, the cookie renews it. */
async function server(context: BrowserContext) {
  const accounts: Record<string, { password: string; companies: object[] }> = {
    'owner@example.test': { password: 'synthetic-password', companies: [{ ...team, role: 'OWNER' }] } }
  const state = { accounts, answer: 200, role: 'AGENT', joins: [] as string[], looks: 0 }
  let me = '', issued = 0
  await context.route('**/api/v1/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname.replace('/api/v1', ''), body = request.postDataJSON()
    const json = (json: unknown, status = 200) => route.fulfill({ json, status })
    const access = () => String(issued).padStart(43, 'a')
    const enter = (email: string) => { me = email; issued++; return json({ access_token: access(), token_type: 'bearer', expires_in: 900 }) }
    if (path === '/auth/refresh') return me ? enter(me) : json({}, 401)
    if (path === '/auth/login') return accounts[body.email]?.password === body.password ? enter(body.email) : json({}, 401)
    if (path.startsWith('/auth/invitations/')) {
      const looking = path.endsWith('/preview'), mona = accounts['mona@example.test']
      if (looking) state.looks++; else state.joins.push(body.password)
      if (body.token !== TOKEN) return json({}, 404)
      if (state.answer === 0) return route.abort()
      if (state.answer !== 200) return json({ detail: 'secret detail' }, state.answer)
      if (looking) return json({ organization: { name: team.name, slug: team.slug }, email: 'mona@example.test', role: state.role, has_account: !!mona })
      if (mona && mona.password !== body.password) return json({}, 401)
      accounts['mona@example.test'] = { password: body.password, companies: [...mona?.companies ?? [], { ...team, role: state.role }] }
      state.answer = 410
      return enter('mona@example.test')
    }
    if (request.headers().authorization !== `Bearer ${access()}`) return json({}, 401)
    if (path === '/me') return json({ id: id(9), email: me, memberships: accounts[me].companies })
    if (path.endsWith('/inbox/summary')) return json({ waiting: 0, mine: 0, alerts: [] })
    if (path.endsWith('/members')) return json([{ id: id(9), email: 'owner@example.test', role: 'OWNER' }])
    if (path.endsWith('/invitations')) return json([])
    return json({}, 404)
  })
  return state
}
const join = (page: Page) => page.getByRole('button', { name: 'Join the team' })
const fits = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)

test('a new person chooses a password and lands in the team, signed in', async ({ context, page }) => {
  const { joins } = await server(context)
  await page.goto(link())
  await expect(page.getByRole('heading', { name: 'Join متجر نور' })).toBeVisible()
  await expect(page.getByText('Your role in the team: Support agent.')).toBeVisible()
  await expect(page.getByLabel('Email address')).toHaveValue('mona@example.test')
  await expect(page.getByLabel('Email address')).not.toBeEditable()
  const password = page.getByLabel('Choose a password'), again = page.getByLabel('Repeat the password')
  await expect(password).toHaveAccessibleDescription('At least 12 characters.')
  await password.fill('short'); await again.fill('short'); await join(page).click()
  expect(await password.evaluate((field: HTMLInputElement) => field.validity.tooShort)).toBe(true)
  await password.fill(PASSWORD); await again.fill(`${PASSWORD}s`); await join(page).click()
  await expect(page.getByRole('alert')).toHaveText('The two passwords are not the same.')
  expect(joins).toEqual([])  // nothing was sent so far
  await again.fill(PASSWORD); await join(page).click()
  await expect(page).toHaveURL('/app/nour')
  await expect(page.getByRole('navigation', { name: 'Menu' }).getByRole('link')).toHaveText(['Home', 'Inbox'])
  await expect(page.getByText('mona@example.test')).toBeVisible()
  expect(joins).toEqual([PASSWORD])
  expect(await page.evaluate(() => [{ ...localStorage }, { ...sessionStorage }])).toEqual([{ 'sanad.locale': 'en' }, {}])
  await page.reload()
  await expect(page.getByRole('navigation', { name: 'Menu' }).getByRole('link')).toHaveText(['Home', 'Inbox'])
  await page.goBack()
  await expect(page).toHaveURL('about:blank')  // the used link is not in the way back
})

test('somebody with an account joins with its password, also when the account is newer than the page', async ({ context, page }) => {
  const state = await server(context)
  await page.goto(link())
  await expect(page.getByLabel('Repeat the password')).toBeVisible()
  state.accounts['mona@example.test'] = { password: 'the one she has', companies: [{ id: id(2), name: 'Hers', slug: 'hers', role: 'OWNER' }] }
  await page.getByLabel('Choose a password').fill(PASSWORD); await page.getByLabel('Repeat the password').fill(PASSWORD); await join(page).click()
  await expect(page.getByRole('alert')).toHaveText('Check your password.')
  await expect(page.getByText('You already have a Sanad Connect account with this email.')).toBeVisible()
  await expect(page.getByLabel('Repeat the password')).toHaveCount(0)
  const password = page.getByLabel('Password', { exact: true })
  await expect(password).toHaveValue('')
  await expect(password).toHaveAttribute('autocomplete', 'current-password')
  await password.fill('the one she has'); await join(page).click()
  await expect(page).toHaveURL('/app/nour')
  await expect(page.getByLabel('Organization', { exact: true }).locator('option')).toHaveText(['Hers', 'متجر نور'])
  expect(state.joins).toEqual([PASSWORD, 'the one she has'])
})

test('an invited owner opens a company of their own', async ({ context, page }) => {
  const state = await server(context)
  state.role = 'OWNER'
  await page.goto(link('ar'))
  await expect(page.getByRole('heading', { name: 'افتح شركتك: متجر نور' })).toBeVisible()
  await expect(page.getByText('اختار كلمة مرور، وشركتك تبقى جاهزة.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'افتح شركتي' })).toBeVisible()
  await page.getByRole('button', { name: 'English' }).click()
  await expect(page.getByRole('heading', { name: 'Open your company: متجر نور' })).toBeVisible()
  await expect(page.getByText('role in the team')).toHaveCount(0)
  state.accounts['mona@example.test'] = { password: 'the one she has', companies: [] }
  await page.reload()
  await expect(page.getByText('Enter its password to open your company.')).toBeVisible()
  await page.getByLabel('Password', { exact: true }).fill('the one she has')
  await page.getByRole('button', { name: 'Open my company' }).click()
  await expect(page).toHaveURL('/app/nour')
  const menu = page.getByRole('navigation', { name: 'Menu' })
  await expect(menu.getByRole('link', { name: 'Team' })).toBeVisible()
  await expect(menu.getByRole('link', { name: 'Companies' })).toHaveCount(0)
})

test('a link that cannot be used says why, and what to do', async ({ context, page }) => {
  const state = await server(context), heading = (name: string) => page.getByRole('heading', { name })
  state.answer = 410
  await page.goto(link())
  await expect(heading('This link was already used')).toBeVisible()
  await page.getByRole('link', { name: 'Go to sign in' }).click()
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeVisible()
  await page.goBack()
  await expect(heading('This link was already used')).toBeVisible()
  const looks = state.looks
  for (const cut of ['/invite', '/invite#en', `/invite#en.${TOKEN.slice(1)}`]) {
    await page.goto(cut)
    await expect(heading('This link doesn’t work')).toBeVisible()
  }
  expect(state.looks).toBe(looks)  // a link that was cut short asks nothing
  state.answer = 404
  await page.goto(link())
  await expect(page.getByText('Ask the person who invited you for a new link.')).toBeVisible()
  for (const [answer, says] of [[0, 'Unable to connect.'], [503, 'Unable to connect.'], [429, 'Too many requests.']] as const) {
    state.answer = answer
    await page.reload()
    await expect(heading('The invitation did not open')).toBeVisible()
    await expect(page.getByRole('alert')).toContainText(says)
  }
  state.answer = 200
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(heading('Join متجر نور')).toBeVisible()
  // It can also stop working while the page is open, or only the connection can.
  for (const [answer, says] of [[503, 'Unable to connect.'], [429, 'Too many requests.'], [404, 'It may be incomplete']] as const) {
    state.answer = answer
    await page.getByLabel('Choose a password').fill(PASSWORD); await page.getByLabel('Repeat the password').fill(PASSWORD); await join(page).click()
    await expect(page.getByRole('alert')).toContainText(says)
  }
  await expect(join(page)).toHaveCount(0)
  await expect(page.locator('body')).not.toContainText('secret detail')
})

test('another invitation opened in the same tab replaces the first', async ({ context, page }) => {
  const { joins } = await server(context)
  await page.goto(`/invite#en.${'z'.repeat(43)}`)
  await expect(page.getByRole('heading', { name: 'This link doesn’t work' })).toBeVisible()
  await page.evaluate(next => { location.href = next }, link())  // only what follows the # changes, so nothing reloads
  await expect(page.getByRole('heading', { name: 'Join متجر نور' })).toBeVisible()
  expect(joins).toEqual([])
})

test('whoever is signed in stays until somebody joins, and then every tab follows', async ({ context, page }) => {
  const state = await server(context)
  await signIn(page, '/app/nour/team')
  await expect(page.getByRole('button', { name: 'Invite a member' })).toBeVisible()
  const second = await context.newPage()
  await second.goto(link())
  await expect(second.getByText('This browser is signed in as owner@example.test. Joining here signs that account out.')).toBeVisible()
  const send = async () => { await second.getByLabel('Choose a password').fill(PASSWORD); await second.getByLabel('Repeat the password').fill(PASSWORD); await join(second).click() }
  state.answer = 410  // somebody else used it meanwhile
  await send()
  await expect(second.getByRole('heading', { name: 'This link was already used' })).toBeVisible()
  await second.getByRole('link', { name: 'Go to the home page' }).click()
  await expect(second).toHaveURL('/app/nour')
  await expect(second.getByRole('navigation', { name: 'Menu' }).getByRole('link', { name: 'Team' })).toBeVisible()  // still the owner
  state.answer = 200
  await second.goto(link())
  await send()
  await expect(second).toHaveURL('/app/nour')
  for (const tab of [second, page]) {
    await expect(tab.getByText('mona@example.test')).toBeVisible()
    await expect(tab.getByRole('navigation', { name: 'Menu' }).getByRole('link')).toHaveText(['Home', 'Inbox'])
  }
})

test('the page opens in the language of whoever sent the link, and keeps it', async ({ context, page }) => {
  await server(context)
  await page.goto(link('ar'))
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.getByRole('heading', { name: 'انضم لفريق متجر نور' })).toBeVisible()
  await expect(page.getByText('دورك في الفريق: موظف دعم.')).toBeVisible()
  await page.getByLabel('اختار كلمة مرور').fill(PASSWORD); await page.getByLabel('اكتب كلمة المرور تاني').fill(PASSWORD)
  await page.getByRole('button', { name: 'انضم للفريق' }).click()
  await expect(page).toHaveURL('/app/nour')
  await page.goto('/')
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')  // the next visit is in the same language
  await page.evaluate(() => localStorage.setItem('sanad.locale', 'en'))
  await page.goto(link('ar')); await page.reload()
  await expect(page.locator('html')).toHaveAttribute('dir', 'ltr')  // a language this browser chose comes first
})

test('the invitation fits a phone in both languages', async ({ context, page }) => {
  await page.setViewportSize({ width: 360, height: 740 })
  await server(context)
  await page.goto(link())
  await expect(join(page)).toBeVisible()
  expect(await fits(page)).toBe(true)
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.getByRole('button', { name: 'انضم للفريق' })).toBeVisible()
  expect(await fits(page)).toBe(true)
})
