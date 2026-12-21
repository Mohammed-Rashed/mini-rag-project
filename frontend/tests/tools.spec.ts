import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
// EXT-01.3.B: dashboard tool catalog, test runs and assistant grants against a mocked API.
const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour', slug: 'nour', role: 'OWNER' }
const kb = { id: id(3), name: 'Policies', public_id: 'Policies', status: 'ACTIVE', content_epoch: 1 }
const assistant = { id: id(4), org_id: org.id, kb_id: kb.id, name: 'Support', public_id: 'Support', status: 'DRAFT', revision: 1,
  settings: { language: 'en', tone: 'professional', fallback: 'No answer.', top_k: 3, score_threshold: null } }
const pageOf = (items: unknown[]) => ({ items, page: 1, page_size: 20, total: items.length, total_pages: items.length ? 1 : 0 })
const definition = (url: string) => ({ url, credential_ref: null, timeout_seconds: 5, max_response_bytes: 8192,
  parameters: [{ name: 'branch', query_name: null, type: 'string', description: 'Branch code', required: true, default: null,
    enum: null, min_length: null, max_length: null, minimum: null, maximum: null }],
  fixed_query: {}, output: { fields: [{ name: 'open', path: ['data', 'open'], type: 'boolean', required: true,
    max_length: null, max_items: null, item_type: null, items: null }] }, customer: null })

type Call = { method: string; path: string; body: any; key?: string }
async function setup(page: Page, role = 'OWNER', options: { preview?: (call: Call, n: number) => any } = {}) {
  const tools: any[] = []
  const credentials: any[] = []
  const grants = new Set<string>()
  const calls: Call[] = []
  let previews = 0
  await page.route('**/api/v1/**', async route => {
    const req = route.request(); const path = new URL(req.url()).pathname; const method = req.method()
    const body = req.postData() ? req.postDataJSON() : null
    if (path.endsWith('/auth/refresh')) return route.fulfill({ status: 401, json: {} })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(9), email: 'owner@example.test', memberships: [{ ...org, role }] } })
    if (path.endsWith('/knowledge-bases')) return route.fulfill({ json: pageOf([kb]) })
    if (path.endsWith('/assistants')) return route.fulfill({ json: pageOf([assistant]) })
    if (path.endsWith(`/assistants/${assistant.id}`)) return route.fulfill({ json: assistant })
    if (path.endsWith('/api-keys')) return route.fulfill({ json: pageOf([]) })
    if (path.endsWith('/credentials') && method === 'GET') return route.fulfill({ json: { items: credentials } })
    if (path.endsWith('/credentials') && method === 'POST') {
      calls.push({ method, path, body })
      const created = { id: id(80 + credentials.length), name: body.name, origin: body.origin, version: 1, status: 'active',
        created_at: '2026-12-21T09:00:00Z', updated_at: '2026-12-21T09:00:00Z', revoked_at: null }
      credentials.push(created)
      return route.fulfill({ status: 201, json: created })
    }
    const credentialMatch = path.match(/\/credentials\/([0-9a-f-]+)\/(rotate|revoke)$/)
    if (credentialMatch) {
      calls.push({ method, path, body })
      const current = credentials.find(c => c.id === credentialMatch[1])
      current.version += 1
      if (credentialMatch[2] === 'revoke') Object.assign(current, { status: 'revoked', revoked_at: '2026-12-21T10:00:00Z' })
      return route.fulfill({ json: current })
    }
    if (path.endsWith('/tools') && method === 'GET') return route.fulfill({ json: pageOf(tools) })
    if (path.endsWith('/tools') && method === 'POST') {
      calls.push({ method, path, body })
      const created = { id: id(30 + tools.length), revision: 1, created_at: '2026-12-21T09:00:00Z',
        destination: body.definition.url.includes('pending') ? 'pending_approval' : 'approved', ...body }
      tools.push(created)
      return route.fulfill({ status: 201, json: created })
    }
    const toolMatch = path.match(/\/tools\/([0-9a-f-]+)(\/preview)?$/)
    if (toolMatch) {
      const current = tools.find(t => t.id === toolMatch[1])
      if (toolMatch[2]) {
        const call = { method, path, body, key: req.headers()['idempotency-key'] }; calls.push(call); previews++
        const answer = options.preview?.(call, previews)
        if (answer === 'abort') return route.abort('failed')
        if (answer) return route.fulfill(answer)
        return route.fulfill({ json: { request_id: id(50 + previews), tool_id: current.id, tool_name: current.name, tool_revision: current.revision,
          assistant_id: body.assistant_id ?? null, status: 'completed', result: { open: '<img src=x onerror=alert(1)>' }, truncated: [] } })
      }
      if (method === 'PATCH') {
        calls.push({ method, path, body })
        if (body.expected_revision !== current.revision) return route.fulfill({ status: 409, json: { error: { code: 'tool_revision_changed' } } })
        const { expected_revision: _ignored, ...changes } = body
        Object.assign(current, changes, { revision: current.revision + 1 })
      }
      return route.fulfill({ json: current })
    }
    const grantMatch = path.match(/\/assistants\/[0-9a-f-]+\/tool-grants(?:\/([0-9a-f-]+))?$/)
    if (grantMatch) {
      if (method === 'PUT') { calls.push({ method, path, body }); grants.add(grantMatch[1]); return route.fulfill({ json: { created: true } }) }
      if (method === 'DELETE') { calls.push({ method, path, body }); grants.delete(grantMatch[1]); return route.fulfill({ status: 204 }) }
      return route.fulfill({ json: { assistant_id: assistant.id, items: tools.filter(t => grants.has(t.id))
        .map((tool, i) => ({ grant_id: id(70 + i), granted_at: '2026-12-21T09:00:00Z', tool })) } })
    }
    return route.fulfill({ status: 404, json: {} })
  })
  await page.goto('/')
  await page.getByLabel('Email address').fill('owner@example.test')
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
  await page.getByLabel('Organization', { exact: true }).selectOption(org.id)
  return { tools, calls, credentials }
}
const panel = (page: Page) => page.getByRole('region', { name: 'Tools', exact: true })
async function openTools(page: Page) {
  await page.getByRole('button', { name: 'Integration', exact: true }).click()
  await page.getByRole('button', { name: 'Tools', exact: true }).click()
  await expect(panel(page).getByRole('heading', { name: 'No tools yet' })).toBeVisible()
}
async function createTool(page: Page, name = 'branch_hours', url = 'https://api.example.com/hours') {
  await panel(page).getByRole('button', { name: 'New tool', exact: true }).click()
  const form = page.getByRole('form', { name: 'New tool' })
  await form.getByLabel('Tool name').fill(name)
  await form.getByLabel('Description', { exact: true }).fill('Opening hours per branch')
  await form.getByLabel('HTTPS endpoint URL').fill(url)
  await form.getByRole('button', { name: 'Add input' }).click()
  await form.getByLabel('Name', { exact: true }).fill('branch')
  await form.getByLabel('What this input means').fill('Branch code')
  await form.getByRole('group', { name: 'Inputs 1' }).getByLabel('Required').check()
  await form.getByLabel('Field name').fill('open')
  await form.getByLabel('JSON path (keys separated by dots)').fill('data.open')
  await form.getByLabel('Type').last().selectOption('boolean')
  await form.getByRole('group', { name: 'Returned fields 1' }).getByLabel('Required').check()
  await form.getByLabel('Enabled').check()
  await form.getByRole('button', { name: 'Create tool' }).click()
  await expect(panel(page).getByText('Tool created.')).toBeVisible()
}

test('owner creates a tool with field feedback, then sees it listed with its destination state', async ({ page }) => {
  const { calls } = await setup(page)
  await openTools(page)
  await panel(page).getByRole('button', { name: 'New tool', exact: true }).click()
  const form = page.getByRole('form', { name: 'New tool' })
  await form.getByLabel('Tool name').fill('Branch Hours')
  await form.getByRole('button', { name: 'Create tool' }).click()
  await expect(form.getByRole('alert')).toHaveText('Check the tool name format.')
  await form.getByLabel('Tool name').fill('branch_hours')
  await form.getByLabel('Description', { exact: true }).fill('Hours')
  await form.getByLabel('HTTPS endpoint URL').fill('http://api.example.com/hours')
  await form.getByRole('button', { name: 'Create tool' }).click()
  await expect(form.getByRole('alert')).toContainText('https://')
  expect(calls).toHaveLength(0)
  await form.getByRole('button', { name: 'Cancel' }).click()

  await createTool(page)
  expect(calls[0].body).toEqual({ name: 'branch_hours', description: 'Opening hours per branch', enabled: true, definition: definition('https://api.example.com/hours') })
  const card = panel(page).getByRole('listitem').filter({ hasText: 'branch_hours' })
  await expect(card.getByText('Destination approved')).toBeVisible()
  await createTool(page, 'faq_lookup', 'https://pending.example.com/faq')
  const pending = panel(page).getByRole('listitem').filter({ hasText: 'faq_lookup' })
  await expect(pending.getByText(/not approved for outbound calls yet/)).toBeVisible()
  await expect(pending.getByRole('button', { name: 'Test', exact: true })).toBeDisabled()
})

test('edits use the stored revision and a conflict asks for reload without retrying', async ({ page }) => {
  const { tools, calls } = await setup(page)
  await openTools(page)
  await createTool(page)
  const card = panel(page).getByRole('listitem').filter({ hasText: 'branch_hours' })
  await card.getByRole('button', { name: 'Edit', exact: true }).click()
  tools[0].revision = 5 // changed elsewhere after the list loaded
  await page.getByRole('form', { name: 'Edit branch_hours' }).getByLabel('Description', { exact: true }).fill('Changed')
  await page.getByRole('button', { name: 'Save tool' }).click()
  await expect(panel(page).getByRole('alert')).toHaveText('This tool changed meanwhile. Reload and try again.')
  expect(calls.filter(c => c.method === 'PATCH')).toHaveLength(1)
  expect(calls.at(-1)!.body.expected_revision).toBe(1)
})

test('test run sends declared arguments only, renders the result as text and replays an unknown outcome', async ({ page }) => {
  let alerted = false
  page.on('dialog', dialog => { alerted = true; void dialog.dismiss() })
  const { calls } = await setup(page, 'OWNER', { preview: (_call, n) => n === 1 ? 'abort' : n === 3
    ? { status: 502, json: { error: { code: 'tool_schema_mismatch' } } } : undefined })
  await openTools(page)
  await createTool(page)
  const card = panel(page).getByRole('listitem').filter({ hasText: 'branch_hours' })
  await card.getByRole('button', { name: 'Test', exact: true }).click()
  const form = page.getByRole('form', { name: 'Test tool branch_hours' })
  await form.getByRole('button', { name: 'Run test' }).click()
  await expect(form.getByRole('alert')).toContainText('Check this input')
  await form.getByLabel(/^branch \*/).fill('cai')
  await form.getByRole('button', { name: 'Run test' }).click()
  await expect(form.getByRole('alert')).toHaveText('The result is unknown. Refresh before trying again.')
  await form.getByRole('button', { name: 'Run test' }).click()
  await expect(form.getByRole('region', { name: 'Result' })).toContainText('"open": "<img src=x onerror=alert(1)>"')
  const runs = calls.filter(c => c.path.endsWith('/preview'))
  expect(runs[0].body).toEqual({ arguments: { branch: 'cai' } })
  expect(runs[1].key).toBe(runs[0].key) // unknown outcome: same key so the server replays instead of re-calling
  await form.getByLabel('Check access as assistant (optional)').selectOption(assistant.id)
  await form.getByRole('button', { name: 'Run test' }).click()
  await expect(form.getByRole('alert')).toContainText('no longer matches the returned fields')
  const third = calls.filter(c => c.path.endsWith('/preview'))[2]
  expect(third.key).not.toBe(runs[0].key)
  expect(third.body).toEqual({ arguments: { branch: 'cai' }, assistant_id: assistant.id })
  expect(alerted).toBe(false)
})

test('owner grants and revokes a tool for one assistant', async ({ page }) => {
  const { calls } = await setup(page)
  await openTools(page)
  await createTool(page)
  await page.getByRole('button', { name: 'Assistants', exact: true }).click()
  await page.getByRole('button', { name: 'Configure', exact: true }).click()
  const grants = page.getByRole('region', { name: 'Tools this assistant may use' })
  const box = grants.getByRole('checkbox', { name: /branch_hours/ })
  await expect(box).not.toBeChecked()
  await box.click() // the box follows the server: it changes only after the grant succeeds
  await expect(grants.getByText('Tool access updated.')).toBeVisible()
  await expect(box).toBeChecked()
  await box.click()
  await expect(box).not.toBeChecked()
  expect(calls.filter(c => c.path.includes('/tool-grants/')).map(c => c.method)).toEqual(['PUT', 'DELETE'])
})

test('editors see neither the tool catalog nor grants', async ({ page }) => {
  await setup(page, 'EDITOR')
  await page.getByRole('button', { name: 'Assistants', exact: true }).click()
  await page.getByRole('button', { name: 'Configure', exact: true }).click()
  await expect(page.getByLabel('Assistant name')).toHaveValue('Support')
  await expect(page.getByRole('region', { name: 'Tools this assistant may use' })).toHaveCount(0)
})

test('owner adds a write-only credential, replaces and revokes it', async ({ page }) => {
  const { calls } = await setup(page)
  await openTools(page)
  const region = page.getByRole('region', { name: 'API credentials', exact: true })
  await expect(region.getByRole('heading', { name: 'No credentials yet' })).toBeVisible()
  await region.getByRole('button', { name: 'New credential' }).click()
  const form = page.getByRole('form', { name: 'New credential' })
  await form.getByLabel('Reference name').fill('crm_read')
  await form.getByLabel('Allowed host').fill('http://api.example.com')
  await form.getByLabel('Secret (bearer token)').fill('synthetic-secret-1')
  await expect(form.getByLabel('Secret (bearer token)')).toHaveAttribute('type', 'password')
  await form.getByRole('button', { name: 'Save credential' }).click()
  await expect(form.getByRole('alert')).toHaveText('Enter a host like api.example.com.')
  expect(calls).toHaveLength(0)
  await form.getByLabel('Allowed host').fill('API.example.com')
  await form.getByRole('button', { name: 'Save credential' }).click()
  await expect(region.getByText('Credential saved.', { exact: false })).toBeVisible()
  expect(calls[0].body).toEqual({ name: 'crm_read', origin: 'https://api.example.com', token: 'synthetic-secret-1' })
  await expect(page.getByText('synthetic-secret-1')).toHaveCount(0)
  const card = region.getByRole('listitem').filter({ hasText: 'crm_read' })
  await expect(card.getByText('https://api.example.com')).toBeVisible()

  // The tool editor suggests active credential names.
  await panel(page).getByRole('button', { name: 'New tool', exact: true }).click()
  await expect(page.getByRole('form', { name: 'New tool' }).locator('datalist option')).toHaveAttribute('value', 'crm_read')
  await panel(page).getByRole('button', { name: 'Cancel', exact: true }).first().click()

  await card.getByRole('button', { name: 'Replace secret' }).click()
  await card.getByLabel('Secret (bearer token)').fill('synthetic-secret-2')
  await card.getByRole('button', { name: 'Replace secret' }).click()
  await expect(region.getByText(/Secret replaced/)).toBeVisible()
  expect(calls.at(-1)!.body).toEqual({ expected_version: 1, token: 'synthetic-secret-2' })
  await card.getByRole('button', { name: 'Revoke', exact: true }).click()
  await card.getByRole('group', { name: 'Revoke this credential?' }).getByRole('button', { name: 'Confirm' }).click()
  await expect(card.getByText('Revoked', { exact: true })).toBeVisible()
  expect(calls.at(-1)).toMatchObject({ path: expect.stringMatching(/\/revoke$/), body: { expected_version: 2 } })
  await expect(card.getByRole('button', { name: 'Replace secret' })).toHaveCount(0)
})
