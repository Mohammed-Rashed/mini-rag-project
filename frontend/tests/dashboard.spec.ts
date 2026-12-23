import { test, expect } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'

const a = { id: '00000000-0000-4000-8000-000000000001', name: 'Nour Logistics', slug: 'nour', role: 'OWNER' }
const b = { id: '00000000-0000-4000-8000-000000000002', name: 'Cedar Store', slug: 'cedar', role: 'VIEWER' }
const user = { id: '00000000-0000-4000-8000-000000000003', email: 'owner@example.test', memberships: [a, b] }
const pair = (letter = 'a') => ({ access_token: letter.repeat(43), refresh_token: letter.toUpperCase().repeat(43), token_type: 'bearer', expires_in: 900 })

async function mockApi(page: Page, options: { empty?: boolean; invalid?: boolean; expired?: boolean } = {}) {
  let rotated = false
  // Models the server's HttpOnly refresh cookie; it survives page reloads like the real one.
  let cookie = false
  const calls: string[] = []
  await page.route('**/api/v1/**', async route => {
    const path = new URL(route.request().url()).pathname
    calls.push(path)
    if (path.startsWith('/api/v1/auth/')) expect(route.request().headers()['x-auth-mode']).toBe('cookie')
    if (path.endsWith('/auth/login')) {
      cookie = !options.invalid
      return route.fulfill({ status: options.invalid ? 401 : 200,
        json: options.invalid ? { detail: 'private diagnostic' } : { ...pair(), refresh_token: undefined } })
    }
    if (path.endsWith('/auth/refresh')) {
      expect(route.request().postData()).toBeNull()
      if (!cookie) return route.fulfill({ status: 401, json: {} })
      rotated = true; return route.fulfill({ json: { ...pair('b'), refresh_token: undefined } })
    }
    if (path.endsWith('/me')) {
      if (options.expired && !rotated) return route.fulfill({ status: 401, json: {} })
      return route.fulfill({ json: { ...user, memberships: options.empty ? [] : user.memberships } })
    }
    if (path.endsWith('/auth/logout')) { cookie = false; return route.fulfill({ status: 204 }) }
    return route.fulfill({ status: 404, json: {} })
  })
  return calls
}

const login = (page: Page) => signIn(page, '/', user.email)

test('sign in, choose and switch organizations; logout and no stored tokens', async ({ page }) => {
  const calls = await mockApi(page)
  await login(page)
  const picker = page.getByLabel('Organization', { exact: true })
  await expect(picker).toBeVisible()
  await picker.selectOption(a.id)
  await expect(page.getByRole('heading', { name: a.name })).toBeVisible()
  await expect(page).toHaveURL('/app/nour')
  await page.screenshot({ path: 'test-results/mr25-dashboard.png', fullPage: true })
  await picker.selectOption(b.id)
  await expect(page.getByRole('heading', { name: b.name })).toBeVisible()
  await expect(page).toHaveURL('/app/cedar')
  await expect(page.getByRole('heading', { name: a.name })).toHaveCount(0)
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length, cookies: document.cookie })))
    .toEqual({ local: 0, session: 0, cookies: '' })
  await page.getByRole('button', { name: 'Sign out', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  await expect(page).toHaveURL('/')  // the next person on this device does not start on somebody else's page
  expect(calls).toContain('/api/v1/auth/logout')
})

test('invalid credentials show safe error and clear password', async ({ page }) => {
  await mockApi(page, { invalid: true })
  await login(page)
  await expect(page.getByRole('alert')).toHaveText('Check your email and password.')
  await expect(page.getByLabel('Password', { exact: true })).toHaveValue('')
  await expect(page.getByText('private diagnostic')).toHaveCount(0)
})

test('empty memberships have a useful empty state and refresh', async ({ page }) => {
  await mockApi(page, { empty: true })
  await login(page)
  await expect(page.getByRole('heading', { name: 'No organizations yet' })).toBeVisible()
  await expect(page.getByLabel('Organization', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Refresh access' }).click()
  await expect(page.getByRole('heading', { name: 'No organizations yet' })).toBeVisible()
})

test('refresh rotates credentials, reload keeps the session and sign-out ends it', async ({ page }) => {
  const calls = await mockApi(page, { expired: true })
  await login(page)
  await expect(page.getByLabel('Organization', { exact: true })).toBeVisible()
  // One rejected restore on first load (no cookie yet), then one rotation for the expired read.
  expect(calls.filter(path => path.endsWith('/auth/refresh'))).toHaveLength(2)
  await page.reload()
  await expect(page.getByLabel('Organization', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toHaveCount(0)
  expect(await page.evaluate(() => ({ local: localStorage.length, session: sessionStorage.length, cookies: document.cookie })))
    .toEqual({ local: 0, session: 0, cookies: '' })
  await page.getByRole('button', { name: 'Sign out', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in', exact: true })).toBeEnabled()
})

test('Arabic RTL and narrow layout remain usable', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await mockApi(page)
  await login(page)
  await expect(page.getByRole('heading', { name: 'Choose your organization' })).toBeVisible()
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.locator('html')).toHaveAttribute('lang', 'ar')
  await page.getByRole('link', { name: a.name }).click()
  await expect(page.getByRole('heading', { name: a.name })).toBeVisible()
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true)
  await page.screenshot({ path: 'test-results/mr25-dashboard-ar-mobile.png', fullPage: true })
})

test('refresh removes revoked organizations and never keeps the old workspace', async ({ page }) => {
  await mockApi(page)
  await login(page)
  await page.getByLabel('Organization', { exact: true }).selectOption(a.id)
  await page.route('**/api/v1/me', route => route.fulfill({ json: { ...user, memberships: [b] } }))
  await page.getByRole('button', { name: 'Refresh access' }).click()
  await expect(page.getByRole('heading', { name: 'This organization is not in your account' })).toBeVisible()
  await expect(page.getByRole('heading', { name: a.name })).toHaveCount(0)
  await expect(page.getByLabel('Organization', { exact: true })).toHaveValue('')
  await expect(page.getByLabel('Organization', { exact: true }).getByRole('option', { name: /Nour/ })).toHaveCount(0)
})

test('membership errors clear the workspace and allow retry', async ({ page }) => {
  await mockApi(page)
  await login(page)
  await page.getByLabel('Organization', { exact: true }).selectOption(a.id)
  await page.route('**/api/v1/me', route => route.fulfill({ status: 503, json: { detail: 'internal-secret' } }))
  await page.getByRole('button', { name: 'Refresh access' }).click()
  await expect(page.getByRole('alert')).toHaveText('Unable to connect. Please try again.')
  await expect(page.getByRole('heading', { name: a.name })).toHaveCount(0)
  await page.route('**/api/v1/me', route => route.fulfill({ json: user }))
  await page.getByRole('button', { name: 'Try again' }).click()
  await expect(page.getByLabel('Organization', { exact: true })).toBeVisible()
})

test('one company opens by itself, and its name renders as text', async ({ page }) => {
  await mockApi(page)
  await page.route('**/api/v1/me', route => route.fulfill({ json: { ...user,
    memberships: [{ ...a, name: '<img src=x onerror=alert(1)>' }] } }))
  await login(page)
  await expect(page.getByRole('heading', { name: '<img src=x onerror=alert(1)>' })).toBeVisible()
  await expect(page).toHaveURL('/app/nour')
  await expect(page.locator('img')).toHaveCount(0)
  await expect(page.getByLabel('Organization', { exact: true })).toHaveCount(0)  // nothing to choose
})

test('reload shows a splash, never the sign-in form, while the session restores', async ({ page }) => {
  await mockApi(page)
  await login(page)
  await expect(page.getByLabel('Organization', { exact: true })).toBeVisible()
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/v1/auth/refresh', async route => {
    await gate
    await route.fulfill({ json: { access_token: 'c'.repeat(43), token_type: 'bearer', expires_in: 900 } })
  })
  await page.reload()
  await expect(page.getByRole('status')).toHaveText('Restoring your session…')
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toHaveCount(0)
  await expect(page.getByLabel('Email address')).toHaveCount(0)
  release()
  await expect(page.getByLabel('Organization', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toHaveCount(0)
})
