import { expect, it, vi } from 'vitest'
import { ApiError, DashboardSession } from './session'
import { DraftError, emptyField, fromDraft, previewArguments, toDraft, ToolsApi } from './tools-api'
import type { ToolDraft } from './tools-api'
import { toolErrorText } from './ToolsPanel'
import { toolsCopy } from './tools-copy'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const definition = {
  url: 'https://api.example.com/v1/hours', credential_ref: null, timeout_seconds: 5, max_response_bytes: 8192,
  parameters: [{ name: 'branch', query_name: null, type: 'string', description: 'Branch code', required: true, default: null,
    enum: null, min_length: 1, max_length: 20, minimum: null, maximum: null },
  { name: 'days', query_name: 'n', type: 'integer', description: '', required: false, default: 3, enum: null,
    min_length: null, max_length: null, minimum: 1, maximum: 7 }],
  fixed_query: { format: 'json' },
  output: { fields: [{ name: 'open', path: ['data', 'open'], type: 'boolean', required: true, max_length: null, max_items: null, item_type: null, items: null },
    { name: 'slots', path: ['data', 'slots'], type: 'array', required: false, max_length: null, max_items: 5, item_type: null,
      items: [{ name: 'from', path: ['from'], type: 'string', required: true, max_length: 10, max_items: null, item_type: null, items: null }] }] },  customer: null,
}
const tool = { id: id(7), name: 'branch_hours', description: 'Opening hours', enabled: true, revision: 2, created_at: '2026-12-20T00:00:00Z',
  destination: 'approved', definition, input_schema: { type: 'object' } }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new ToolsApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('lists, creates and updates with the optimistic revision', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ items: [tool], page: 1, page_size: 20, total: 1, total_pages: 1 }))
  const page = await api.list(1, signal)
  expect(page.items[0].definition.parameters[0].query_name).toBeNull()
  expect(transport.mock.lastCall![0]).toBe(`/api/v1/organizations/${id(1)}/tools?page=1&page_size=20`)

  transport.mockResolvedValueOnce(json({ ...tool, revision: 3, enabled: false }))
  expect((await api.update(id(7), 2, { enabled: false }, signal)).revision).toBe(3)
  const [url, init] = transport.mock.lastCall!
  expect(url).toBe(`/api/v1/organizations/${id(1)}/tools/${id(7)}`)
  expect(init!.method).toBe('PATCH')
  expect(JSON.parse(init!.body as string)).toEqual({ expected_revision: 2, enabled: false })
  await expect(api.update(id(7), 0, {}, signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.update('../x', 2, {}, signal)).rejects.toMatchObject({ status: 400 })
})

it('rejects malformed or unsafe responses', async () => {
  const { api, transport, signal } = await fixture()
  for (const bad of [{ ...tool, name: 'Bad Name' }, { ...tool, destination: 'open' }, { ...tool, definition: { ...definition, url: 'http://x.test' } },
    { ...tool, definition: { ...definition, output: { fields: [] } } }]) {
    transport.mockResolvedValueOnce(json({ items: [bad], page: 1, page_size: 20, total_pages: 1 }))
    await expect(api.list(1, signal)).rejects.toMatchObject({ status: 502 })
  }
  transport.mockResolvedValueOnce(json({ assistant_id: id(9), items: [] }))
  await expect(api.grants(id(4), signal)).rejects.toMatchObject({ status: 502 })
})

it('keeps only known error codes from the error envelope', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ error: { code: 'tool_revision_changed', message: 'x' } }, 409))
  const error = await api.update(id(7), 2, { enabled: true }, signal).catch(e => e)
  expect(error).toMatchObject({ status: 409, code: 'tool_revision_changed' })
  expect(toolErrorText(error, toolsCopy.en, true)).toBe(toolsCopy.en.errors.tool_revision_changed)
  transport.mockResolvedValueOnce(json({ error: { code: '<img src=x>' } }, 422))
  expect(await api.update(id(7), 2, {}, signal).catch(e => e)).toMatchObject({ status: 422, code: '' })
  expect(toolErrorText(new ApiError(0), toolsCopy.ar, true)).toBe(toolsCopy.ar.uncertain)
})

it('sends grants and previews with an idempotency key and no caller-chosen URL', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ assistant_id: id(4), items: [{ grant_id: id(8), granted_at: '2026-12-20T00:00:00Z', tool }] }))
  expect((await api.grants(id(4), signal))[0].tool.id).toBe(id(7))
  transport.mockResolvedValueOnce(json({ tool_id: id(7), created: true }))
  await api.grant(id(4), id(7), signal)
  expect(transport.mock.lastCall![0]).toBe(`/api/v1/organizations/${id(1)}/assistants/${id(4)}/tool-grants/${id(7)}`)
  expect(transport.mock.lastCall![1]!.method).toBe('PUT')
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.revoke(id(4), id(7), signal)
  expect(transport.mock.lastCall![1]!.method).toBe('DELETE')

  transport.mockResolvedValueOnce(json({ request_id: id(9), tool_id: id(7), tool_name: 'branch_hours', tool_revision: 2, assistant_id: null,
    status: 'completed', result: { open: true }, truncated: ['slots'] }))
  const result = await api.preview(id(7), { branch: 'cai' }, null, 'op-1', signal)
  expect(result.truncated).toEqual(['slots'])
  const init = transport.mock.lastCall![1]!
  expect((init.headers as Record<string, string>)['Idempotency-Key']).toBe('op-1')
  expect(JSON.parse(init.body as string)).toEqual({ arguments: { branch: 'cai' } })
})

it('round-trips a tool through the editor draft', () => {
  const draft = toDraft(tool as never)
  expect(draft.parameters[1]).toMatchObject({ query_name: 'n', default: '3', min: '1', max: '7' })
  expect(draft.fixed_query).toBe('format=json')
  expect(draft.fields[1].path).toBe('data.slots')
  const body = fromDraft(draft)
  expect(body.definition).toEqual(definition)
  expect(body).toMatchObject({ name: 'branch_hours', description: 'Opening hours', enabled: true })
})

it('round-trips a private tool and keeps the customer id out of model inputs', () => {
  const draft = { ...toDraft(tool as never), private: true, operation: 'orders.read', customer_param: 'customer_id' }
  const body = fromDraft(draft)
  expect(body.definition.customer).toEqual({ operation: 'orders.read', query_name: 'customer_id' })
  expect(body.definition.parameters.map(p => p.name)).not.toContain('customer_id')
  expect(toDraft({ ...tool, definition: body.definition } as never)).toMatchObject({ private: true, operation: 'orders.read', customer_param: 'customer_id' })
  const problem = (d: ToolDraft) => { try { fromDraft(d); return null } catch (e) { return (e as DraftError).problem } }
  expect(problem({ ...draft, operation: 'Orders Read' })).toBe('customer')
  expect(problem({ ...draft, customer_param: 'n' })).toBe('duplicate')  // clashes with an input's query name
  expect(fromDraft({ ...draft, private: false }).definition.customer).toBeNull()
})

it('reports the first invalid draft value', () => {
  const base: ToolDraft = { ...toDraft(), name: 'faq_lookup', description: 'FAQ', url: 'https://api.example.com/faq',
    fields: [{ ...emptyField(), name: 'answer', path: 'answer' }] }
  expect(fromDraft(base).definition.output.fields[0]).toMatchObject({ name: 'answer', path: ['answer'], type: 'string' })
  const problem = (draft: ToolDraft) => { try { fromDraft(draft); return null } catch (e) { return (e as DraftError).problem } }
  expect(problem({ ...base, name: 'FAQ' })).toBe('name')
  expect(problem({ ...base, url: 'http://api.example.com/faq' })).toBe('url')
  expect(problem({ ...base, url: 'https://api.example.com/faq?key=1' })).toBe('url')
  expect(problem({ ...base, url: 'https://user:pw@api.example.com/' })).toBe('url')
  expect(problem({ ...base, timeout: '30' })).toBe('number')
  expect(problem({ ...base, fields: [] })).toBe('noFields')
  expect(problem({ ...base, fields: [{ ...emptyField(), name: 'a', path: 'x..y' }] })).toBe('path')
  expect(problem({ ...base, fixed_query: 'no-equals' })).toBe('fixedQuery')
  expect(problem({ ...base, parameters: [{ ...toDraft(tool as never).parameters[1], default: 'abc' }] })).toBe('default')
  expect(problem({ ...base, parameters: [{ ...toDraft(tool as never).parameters[0], required: true, default: 'x' }] })).toBe('default')
  expect(problem({ ...base, fields: [{ ...emptyField(), name: 'list', path: 'l', type: 'array' }] })).toBe('field')
})

it('builds preview arguments from text inputs', () => {
  const params = toDraft(tool as never) && (tool.definition.parameters as never)
  expect(previewArguments(params, { branch: 'cai', days: '' })).toEqual({ branch: 'cai' })
  expect(previewArguments(params, { branch: 'cai', days: '4' })).toEqual({ branch: 'cai', days: 4 })
  expect(() => previewArguments(params, { branch: '' })).toThrow(DraftError)
  expect(() => previewArguments(params, { branch: 'cai', days: 'four' })).toThrow(DraftError)
})
