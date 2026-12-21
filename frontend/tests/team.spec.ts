import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour' }

async function setup(page: Page, role: 'OWNER' | 'ADMIN') {
  const members = [{ id: id(9), email: 'owner@example.test', role: 'OWNER' }, { id: id(10), email: 'editor@example.test', role: 'EDITOR' }]
  const writes: { method: string; path: string; body: any }[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const path = new URL(req.url()).pathname
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [{ ...org, role }] } })
    if (path.endsWith('/inbox/summary')) return route.fulfill({ json: { waiting: 0, mine: 0 } })
    if (path.endsWith('/members') && req.method() === 'GET') return route.fulfill({ json: members })
    if (path.endsWith('/members') && req.method() === 'POST') {
      const body = req.postDataJSON(); writes.push({ method: 'POST', path, body })
      if (body.email === 'ghost@example.test') return route.fulfill({ status: 404, json: { detail: 'missing' } })
      const added = { id: id(11), email: body.email, role: body.role }; members.push(added)
      return route.fulfill({ status: 201, json: added })
    }
    const target = members.find(m => path.endsWith(`/members/${m.id}`))
    if (target && req.method() === 'PUT') { writes.push({ method: 'PUT', path, body: req.postDataJSON() }); target.role = req.postDataJSON().role; return route.fulfill({ status: 204 }) }
    if (target && req.method() === 'DELETE') { writes.push({ method: 'DELETE', path, body: null }); members.splice(members.indexOf(target), 1); return route.fulfill({ status: 204 }) }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  await page.getByRole('button', { name: 'Team', exact: true }).click()
  return { writes }
}

test('owner adds a support agent by email, changes a role and removes access after confirming', async ({ page }) => {
  const { writes } = await setup(page, 'OWNER')
  const form = page.getByRole('form', { name: 'Add member' })
  await expect(form.getByLabel('Role')).toHaveValue('AGENT')
  await expect(form).toContainText('Only the inbox')
  await form.getByLabel('Email address').fill('ghost@example.test')
  await form.getByRole('button', { name: 'Add member' }).click()
  await expect(page.getByRole('alert')).toContainText('Ask them to register first')
  await form.getByLabel('Email address').fill(' Mona@Example.test ')
  await form.getByRole('button', { name: 'Add member' }).click()
  await expect(page.getByRole('status')).toHaveText('Member added.')
  await expect(page.locator('.team-row strong', { hasText: 'mona@example.test' })).toBeVisible()
  await expect(page.getByLabel('Role · owner@example.test')).toHaveCount(0)  // the owner row cannot be changed
  await page.getByLabel('Role · editor@example.test').selectOption('VIEWER')
  await expect(page.getByRole('status')).toHaveText('Role updated.')
  await page.locator('.team-row', { hasText: 'editor@example.test' }).getByRole('button', { name: 'Remove' }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: 'Remove access' }).click()
  await expect(page.locator('.team-row', { hasText: 'editor@example.test' })).toHaveCount(0)
  expect(writes.map(w => [w.method, w.body])).toEqual([['POST', { email: 'ghost@example.test', role: 'AGENT' }],
    ['POST', { email: 'mona@example.test', role: 'AGENT' }], ['PUT', { role: 'VIEWER' }], ['DELETE', null]])
})

test('admin sees the team read-only', async ({ page }) => {
  const { writes } = await setup(page, 'ADMIN')
  await expect(page.getByText('Only the owner can add people')).toBeVisible()
  await expect(page.getByRole('form', { name: 'Add member' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Remove' })).toHaveCount(0)
  expect(writes).toEqual([])
})
