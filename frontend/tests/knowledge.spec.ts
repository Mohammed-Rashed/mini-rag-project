import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { signIn } from './sign-in'

const id = (value: number) => `00000000-0000-4000-8000-${String(value).padStart(12, '0')}`
const org = { id: id(1), name: 'Nour Logistics', slug: 'nour', role: 'OWNER' }
const other = { id: id(2), name: 'Cedar Store', slug: 'cedar', role: 'OWNER' }
const kb = { id: id(3), name: 'Support policies', public_id: 'Support', status: 'ACTIVE', content_epoch: 0 }
const secondKb = { ...kb, id: id(4), name: 'Returns', public_id: 'Returns' }
const record = { document_id: id(5), kb_id: kb.id, name: 'policy.txt', mime: 'text/plain', checksum: 'a'.repeat(64),
  status: 'READY', active_version_id: id(6), version_id: id(6), version_no: 1, version_status: 'READY',
  job_id: id(7), job_status: 'COMPLETED', job_attempts: 1, error_code: null as string | null }
const pageOf = (items: unknown[], number = 1, pages = items.length ? 1 : 0) => ({ items, page: number, page_size: 20, total_pages: pages })

async function setup(page: Page, role = 'OWNER') {
  const calls: { path: string; method: string; body: string | null }[] = []
  await page.route('**/api/v1/**', async route => {
    const req = route.request()
    const path = new URL(req.url()).pathname
    calls.push({ path, method: req.method(), body: req.postData() })
    if (path.endsWith('/auth/login')) return route.fulfill({ json: { access_token: 'a'.repeat(43), refresh_token: 'b'.repeat(43), token_type: 'bearer', expires_in: 900 } })
    if (path.endsWith('/me')) return route.fulfill({ json: { id: id(8), email: 'owner@example.test', memberships: [{ ...org, role }, other] } })
    if (path.endsWith('/knowledge-bases')) return route.fulfill({ json: pageOf([kb, secondKb]) })
    const one = [kb, secondKb].find(item => path.endsWith(`/knowledge-bases/${item.id}`))
    if (one) return route.fulfill({ json: one })
    if (path.endsWith('/documents')) return route.fulfill({ json: pageOf([record]) })
    return route.fulfill({ status: 404, json: {} })
  })
  await signIn(page, '/app/nour/knowledge')
  await expect(page.getByRole('heading', { name: kb.name })).toBeVisible()
  return calls
}

async function open(page: Page, name = kb.name) {
  await page.getByRole('link', { name }).click()
  await expect(page.getByRole('region', { name: 'Documents', exact: true })).toBeVisible()
}

test('create a KB, upload real multipart UTF-8, poll queued work to READY and stop', async ({ page }) => {
  await setup(page)
  const created = { ...kb, id: id(9), name: 'New policies', public_id: 'NewPolicies1a2b3c' }
  await page.route(`**/organizations/${org.id}/knowledge-bases*`, async route => {
    if (route.request().method() !== 'POST') return route.fulfill({ json: pageOf([kb]) })
    expect(route.request().postDataJSON()).toEqual({ name: created.name, public_id: expect.stringMatching(/^Newpolicies[\da-f]{6}$/) })
    return route.fulfill({ status: 201, json: created })
  })
  await page.route(`**/knowledge-bases/${created.id}`, route => route.fulfill({ json: created }))
  let uploaded = false
  let reads = 0
  await page.route(`**/knowledge-bases/${created.id}/documents*`, async route => {
    if (route.request().method() === 'POST') {
      expect(route.request().headers()['content-type']).toContain('multipart/form-data; boundary=')
      expect(route.request().postDataBuffer()?.toString('utf8')).toContain('سياسة التوصيل')
      uploaded = true
      return route.fulfill({ status: 202, json: { ...record, kb_id: created.id, status: 'QUEUED', active_version_id: null, version_status: 'QUEUED', job_status: 'QUEUED' } })
    }
    if (!uploaded) return route.fulfill({ json: pageOf([]) })
    reads++
    const item = { ...record, kb_id: created.id, ...(reads === 1 ? { status: 'QUEUED', active_version_id: null, version_status: 'QUEUED', job_status: 'QUEUED' } : {}) }
    return route.fulfill({ json: pageOf([item]) })
  })
  await page.getByRole('button', { name: 'New knowledge base' }).click()
  await page.getByLabel('Knowledge base name').fill(created.name)
  await page.getByRole('button', { name: 'Create knowledge base', exact: true }).click()
  await expect(page).toHaveURL(`/app/nour/knowledge/${created.id}`)  // it opens, ready for its first file
  await expect(page.getByRole('heading', { name: created.name })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'No documents yet' })).toBeVisible()
  await page.getByLabel('Choose a document').setInputFiles({ name: 'policy.txt', mimeType: '', buffer: Buffer.from('سياسة التوصيل') })
  await page.getByRole('button', { name: 'Upload document', exact: true }).click()
  await expect(page.locator('.badge')).toHaveText('Getting ready')
  await expect(page.locator('.poll-status')).toBeVisible()
  await expect(page.locator('.badge')).toHaveText('Ready', { timeout: 8000 })
  await expect(page.locator('.poll-status')).toHaveCount(0)
  expect(reads).toBe(2)
  // A file dropped anywhere on the page is chosen.
  const dropped = await page.evaluateHandle(() => { const data = new DataTransfer(); data.items.add(new File(['prices'], 'prices.txt')); return data })
  await page.dispatchEvent('h1', 'drop', { dataTransfer: dropped })
  await expect(page.getByRole('form', { name: 'Upload document' })).toContainText('prices.txt')
  await expect(page.getByRole('button', { name: 'Upload document', exact: true })).toBeEnabled()
})

test('failed latest version preserves active version, retry and confirmed background deletion', async ({ page }) => {
  await setup(page)
  let item: Omit<typeof record, 'active_version_id'> & { active_version_id: string | null } = {
    ...record, version_id: id(10), version_no: 2, version_status: 'FAILED', job_status: 'FAILED', error_code: 'embedding_failed',
  }
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => route.fulfill({ json: pageOf([item]) }))
  let retries = 0
  let deletes = 0
  await page.route(`**/documents/${record.document_id}/retry`, route => {
    retries++; expect(route.request().postDataJSON()).toEqual({})
    item = { ...item, version_status: 'QUEUED', job_status: 'QUEUED', error_code: null }
    return route.fulfill({ status: 202, json: { document_id: record.document_id, status: 'READY' } })
  })
  await page.route(`**/documents/${record.document_id}`, route => {
    deletes++
    item = { ...item, status: 'DELETING', active_version_id: null, job_status: 'QUEUED' }
    return route.fulfill({ status: 202, json: { document_id: record.document_id, status: 'DELETING' } })
  })
  await open(page)
  await expect(page.getByText('The latest version is not ready.', { exact: false })).toBeVisible()
  await page.getByText('Details', { exact: true }).click()
  await expect(page.getByText(record.job_id, { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Retry processing' }).click()
  await expect(page.getByRole('button', { name: 'Retry processing' })).toHaveCount(0)
  expect(retries).toBe(1)
  const question = page.getByRole('group', { name: 'Delete this document?' })
  for (const no of [() => page.keyboard.press('Escape'), () => page.getByRole('button', { name: 'Cancel', exact: true }).click()]) {
    await page.getByRole('button', { name: 'Delete document', exact: true }).click()
    await expect(question).toBeFocused()  // so it is read out, and in view
    await no()
    await expect(question).toHaveCount(0)
  }
  expect(deletes).toBe(0)
  await page.getByRole('button', { name: 'Delete document', exact: true }).click()
  await page.getByRole('button', { name: 'Confirm delete', exact: true }).click()
  await expect(page.locator('.badge')).toHaveText('Deleting')
  expect(deletes).toBe(1)
  await expect(page.getByRole('button', { name: 'Delete document', exact: true })).toHaveCount(0)
})

for (const role of ['VIEWER', 'EDITOR', 'ADMIN']) {
  test(`${role} sees only allowed upload/retry/delete controls`, async ({ page }) => {
    await setup(page, role)
    await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => route.fulfill({ json: pageOf([
      { ...record, job_status: 'FAILED', version_status: 'FAILED' },
      { ...record, document_id: id(11), name: 'cleanup.txt', status: 'DELETING', job_status: 'FAILED' },
    ]) }))
    await expect(page.getByRole('button', { name: 'New knowledge base' })).toHaveCount(role === 'VIEWER' ? 0 : 1)
    await open(page)
    await expect(page.getByRole('button', { name: 'Upload document', exact: true })).toHaveCount(role === 'VIEWER' ? 0 : 1)
    await expect(page.getByRole('button', { name: 'Retry processing' })).toHaveCount(role === 'VIEWER' ? 0 : role === 'ADMIN' ? 2 : 1)
    await expect(page.getByRole('button', { name: 'Delete document', exact: true })).toHaveCount(role === 'ADMIN' ? 1 : 0)
  })
}

for (const role of ['EDITOR', 'VIEWER']) {
  test(`${role} finds a written answer by its question${role === 'EDITOR' ? ' and edits it in place' : ''}`, async ({ page }) => {
    await setup(page, role)
    const answer = { document_id: record.document_id, version_no: 2, question: 'بتوصلوا المنصورة؟', answer: 'أيوه، خلال 48 ساعة.', state: 'ready' }
    let item: object = { ...record, name: 'إجابات الفريق', version_no: 2, written_answer: answer }
    await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => route.fulfill({ json: pageOf([item, { ...record, document_id: id(11), name: 'policy.txt', written_answer: null }]) }))
    const edits: object[] = []
    await page.route(`**/documents/${record.document_id}/answer`, route => {
      edits.push(route.request().postDataJSON())
      if (edits.length === 1) return route.fulfill({ status: 409, json: {} })
      const saved = { ...answer, answer: 'خلال يومين.', version_no: 3, state: 'preparing' }
      item = { ...item, version_no: 3, job_status: 'QUEUED', written_answer: saved }
      return route.fulfill({ status: 202, json: saved })
    })
    await open(page)
    const card = page.getByRole('listitem').filter({ has: page.getByRole('heading', { name: 'بتوصلوا المنصورة؟' }) })
    await expect(card.getByText('Written answer', { exact: true })).toBeVisible()
    await expect(card.getByText('أيوه، خلال 48 ساعة.')).toBeVisible()
    await expect(page.getByRole('button', { name: 'Edit the answer' })).toHaveCount(role === 'EDITOR' ? 1 : 0)
    if (role === 'VIEWER') return
    await card.getByRole('button', { name: 'Edit the answer' }).click()
    await card.getByLabel('Answer', { exact: true }).fill('خلال يومين.')
    await card.getByRole('button', { name: 'Save the answer' }).click()
    await expect(page.getByRole('alert')).toHaveText('Somebody else has just answered this or changed the answer. Copy your text, then refresh to see theirs.')
    await page.evaluate(() => {
      const shown: (string | null)[] = []
      new MutationObserver(() => document.querySelectorAll('.written-answer').forEach(p => shown.push(p.textContent)))
        .observe(document.body, { subtree: true, childList: true })
      Object.assign(window, { shown })
    })
    await card.getByRole('button', { name: 'Save the answer' }).click()
    await expect(page.getByText('Answer saved. The assistant will use it in a moment.')).toBeVisible()
    await expect(card.getByText('خلال يومين.')).toBeVisible()
    await expect(card.getByRole('button', { name: 'Edit the answer' })).toBeDisabled()  // until this version is ready
    // The old answer did not come back for a moment while the list was reloading.
    expect(await page.evaluate(() => [...new Set((window as unknown as { shown: string[] }).shown)])).toEqual(['خلال يومين.'])
    expect(edits).toEqual(Array(2).fill({ question: 'بتوصلوا المنصورة؟', answer: 'خلال يومين.', version_no: 2 }))
  })
}

test('an answer that a colleague changed meanwhile is not overwritten', async ({ page }) => {
  await page.clock.install()
  await setup(page, 'EDITOR')
  const first = { document_id: record.document_id, version_no: 2, question: 'Do you ship abroad?', answer: 'No.', state: 'ready' }
  let answer: typeof first | null = first, reads = 0
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => { reads++
    return route.fulfill({ json: pageOf([{ ...record, version_no: answer?.version_no ?? 3, status: answer ? 'READY' : 'DELETING', written_answer: answer },
      { ...record, document_id: id(11), name: 'new.txt', job_status: 'PROCESSING' }]) }) })
  const versions: number[] = []
  await page.route(`**/documents/${record.document_id}/answer`, route => { versions.push(route.request().postDataJSON().version_no); return route.fulfill({ status: 409, json: {} }) })
  await open(page)
  await page.getByRole('button', { name: 'Edit the answer' }).click()
  const text = page.getByLabel('Answer', { exact: true })
  await text.fill('Yes, to Europe.')
  await expect(page.getByLabel('Choose a document')).toBeDisabled()  // an upload would reload the list and drop this text
  answer = { ...first, version_no: 3, answer: 'Only to Egypt.' }
  const before = reads
  await page.clock.runFor(3000)  // the page follows new.txt, and gets the colleague's version with it
  await expect.poll(() => reads).toBe(before + 1)
  await expect(page.getByText('Version 3')).toBeAttached()  // among the closed details
  await page.getByRole('button', { name: 'Save the answer' }).click()
  await expect(page.getByRole('alert')).toContainText('Somebody else has just answered this or changed the answer.')
  await expect(text).toHaveValue('Yes, to Europe.')
  expect(versions).toEqual([2])
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText('Only to Egypt.')).toBeVisible()
  const form = page.getByRole('form', { name: 'Edit the answer' })
  await expect(form).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  await page.getByRole('button', { name: 'Edit the answer' }).click()
  answer = null  // now the colleague deletes it: there is nothing left to edit, and the page works again
  await page.clock.runFor(3000)
  await expect(form).toHaveCount(0)
  await expect(page.getByLabel('Choose a document')).toBeEnabled()
})

test('switching org discards late documents and cancels their poll owner', async ({ page }) => {
  await setup(page)
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let entered!: () => void
  const requested = new Promise<void>(resolve => { entered = resolve })
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, async route => {
    entered(); await gate
    await route.fulfill({ json: pageOf([{ ...record, name: 'private-old-org.txt', job_status: 'PROCESSING' }]) }).catch(() => {})
  })
  await open(page)
  await requested
  await page.route(`**/organizations/${other.id}/knowledge-bases*`, route => route.fulfill({ json: pageOf([{ ...secondKb, name: 'Other organization KB' }]) }))
  await page.getByLabel('Organization', { exact: true }).selectOption(other.id)
  release()
  await expect(page.getByRole('heading', { name: 'Other organization KB' })).toBeVisible()
  await expect(page.getByText('private-old-org.txt')).toHaveCount(0)
  await expect(page.getByRole('region', { name: 'Documents', exact: true })).toHaveCount(0)
})

test('switching KB destroys the old upload selection and pending response', async ({ page }) => {
  await setup(page)
  await open(page)
  await page.getByLabel('Choose a document').setInputFiles({ name: 'private-draft.txt', mimeType: 'text/plain', buffer: Buffer.from('text') })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let entered!: () => void
  const requested = new Promise<void>(resolve => { entered = resolve })
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, async route => {
    entered(); await gate; await route.fulfill({ json: pageOf([record]) }).catch(() => {})
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await requested
  await page.getByRole('link', { name: 'All knowledge bases' }).click()
  await page.route(`**/knowledge-bases/${secondKb.id}/documents*`, route => route.fulfill({ json: pageOf([]) }))
  await open(page, secondKb.name)
  release()
  await expect(page.getByRole('heading', { name: 'No documents yet' })).toBeVisible()
  await expect(page.getByText('private-draft.txt', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Upload document', exact: true })).toBeDisabled()
})

test('read errors clear document data; write failures show safe guidance without replay', async ({ page }) => {
  await setup(page)
  let attempts = 0
  await page.route(`**/documents/${record.document_id}`, route => {
    attempts++; return route.fulfill({ status: 503, json: { detail: 'secret-storage-credentials' } })
  })
  await open(page)
  await page.getByRole('button', { name: 'Delete document', exact: true }).click()
  await page.getByRole('button', { name: 'Confirm delete' }).click()
  await expect(page.getByRole('alert')).toContainText('Refresh the list before repeating it')
  expect(attempts).toBe(1)
  await expect(page.getByText('secret-storage-credentials')).toHaveCount(0)
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => route.fulfill({ status: 403, json: {} }))
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByText(record.name, { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Upload document', exact: true })).toBeDisabled()
})

test('KB and document pagination use scoped bounded pages', async ({ page }) => {
  await setup(page)
  await page.route(`**/organizations/${org.id}/knowledge-bases*`, route => {
    const number = Number(new URL(route.request().url()).searchParams.get('page'))
    return route.fulfill({ json: pageOf(number === 1 ? [kb] : [secondKb], number, 2) })
  })
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await page.getByRole('button', { name: 'Next', exact: true }).click()
  await expect(page.getByRole('heading', { name: secondKb.name })).toBeVisible()
  await expect(page.getByRole('heading', { name: kb.name })).toHaveCount(0)
  await page.route(`**/knowledge-bases/${secondKb.id}/documents*`, route => {
    const number = Number(new URL(route.request().url()).searchParams.get('page'))
    return route.fulfill({ json: pageOf([{ ...record, kb_id: secondKb.id, name: `page-${number}.txt` }], number, 2) })
  })
  await open(page, secondKb.name)
  await expect(page.getByRole('heading', { name: 'page-1.txt' })).toBeVisible()
  await page.getByRole('button', { name: 'Next', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'page-2.txt' })).toBeVisible()
})

test('invalid files, upload content errors, and KB conflicts are visible and safe', async ({ page }) => {
  await setup(page)
  await page.route(`**/organizations/${org.id}/knowledge-bases`, async route => {
    if (route.request().method() === 'POST') return route.fulfill({ status: 409, json: {} })
    return route.fulfill({ json: pageOf([kb]) })
  })
  await page.getByRole('button', { name: 'New knowledge base' }).click()
  await page.getByLabel('Knowledge base name').fill('Support')
  await page.getByRole('button', { name: 'Create knowledge base', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('Refresh, then try again.')
  await open(page)
  await page.getByLabel('Choose a document').setInputFiles({ name: 'bad.exe', mimeType: 'application/octet-stream', buffer: Buffer.from('x') })
  await expect(page.getByRole('alert')).toContainText('non-empty PDF or TXT')
  await expect(page.getByRole('button', { name: 'Upload document', exact: true })).toBeDisabled()
  await page.route(`**/knowledge-bases/${kb.id}/documents`, route => route.fulfill({ status: 422, json: { detail: 'ocr_required' } }))
  await page.getByLabel('Choose a document').setInputFiles({ name: 'scan.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-test') })
  await page.getByRole('button', { name: 'Upload document', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('needs OCR')
})

test('Arabic documents and narrow layout render safe names and job details', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await setup(page)
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => route.fulfill({ json: pageOf([
    { ...record, name: '<img src=x onerror=alert(1)>.txt', job_status: 'FAILED', version_status: 'FAILED', error_code: 'embedding_failed' },
  ]) }))
  await open(page)
  await page.getByRole('button', { name: 'العربية' }).click()
  await expect(page.locator('html')).toHaveAttribute('dir', 'rtl')
  await expect(page.getByRole('heading', { name: '<img src=x onerror=alert(1)>.txt' })).toBeVisible()
  await page.getByText('التفاصيل', { exact: true }).click()
  await expect(page.getByText(record.checksum, { exact: true })).toBeVisible()
  await expect(page.locator('img')).toHaveCount(0)
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true)
  await page.screenshot({ path: 'test-results/mr26-documents-ar-mobile.png', fullPage: true })
})

test('empty KB state supports creation, and expired polling clears private data', async ({ page }) => {
  await setup(page)
  await page.route(`**/organizations/${org.id}/knowledge-bases*`, route => route.fulfill({ json: pageOf([]) }))
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'No knowledge bases yet' })).toBeVisible()
  await page.getByLabel('Knowledge base name').fill('First')  // the form is already there
  await expect(page.getByRole('button', { name: 'Create knowledge base', exact: true })).toBeEnabled()
  await page.route(`**/organizations/${org.id}/knowledge-bases*`, route => route.fulfill({ json: pageOf([kb]) }))
  await page.getByRole('button', { name: 'Refresh', exact: true }).click()
  let expired = false
  await page.route(`**/knowledge-bases/${kb.id}/documents*`, route => {
    return expired ? route.fulfill({ status: 401, json: {} }) :
      route.fulfill({ json: pageOf([{ ...record, job_status: 'PROCESSING' }]) })
  })
  await page.route('**/api/v1/auth/refresh', route => route.fulfill({ status: 401, json: {} }))
  await open(page)
  await expect(page.getByRole('heading', { name: record.name })).toBeVisible()
  expired = true
  await expect(page.getByRole('heading', { name: 'Welcome back' })).toBeVisible({ timeout: 8000 })
  await expect(page.getByText(record.name, { exact: true })).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveText('Your session expired. Please sign in again.')
})
