import { expect, it, vi } from 'vitest'
import { CompaniesApi, suggestedSlug } from './companies-api'
import { SLUG } from './routes'
import { DashboardSession } from './session'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const company = { id: id(2), name: 'متجر نور', slug: 'nour', owner: 'mona@example.test', created_at: '2026-12-23T10:00:00Z' }
const sent = { id: id(20), name: 'Cedar', slug: 'cedar', email: 'ali@example.test', expires_at: '2026-12-30T10:00:00Z', expired: false }
const token = 'aB3-_'.padEnd(43, 'x'), path = `/api/v1/organizations/${id(1)}/companies`

async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new CompaniesApi(session, id(1)), transport }
}

it('lists the companies and the links nobody used, and refuses any other answer', async () => {
  const { api, transport } = await fixture()
  transport.mockResolvedValueOnce(json({ companies: [{ ...company, status: 'ACTIVE' }], invitations: [{ ...sent, role: 'OWNER' }] }))
  expect(await api.list()).toEqual([[company], [sent]])
  expect(transport.mock.lastCall![0]).toBe(path)
  const wrong = [null, [], { companies: [] }, { invitations: [] }, { companies: [null], invitations: [] },
    ...[{ id: 'x' }, { name: '' }, { slug: '../admin' }, { owner: null }, { created_at: 'soon' }].map(change => ({ companies: [{ ...company, ...change }], invitations: [] })),
    ...[{ id: 'x' }, { name: 5 }, { slug: 'Cedar' }, { email: null }, { expires_at: 'soon' }, { expired: 1 }].map(change => ({ companies: [], invitations: [{ ...sent, ...change }] }))]
  for (const answer of wrong) {
    transport.mockResolvedValueOnce(json(answer))
    await expect(api.list(), JSON.stringify(answer)).rejects.toMatchObject({ status: 502 })
  }
})

it('makes a link for a new company and cancels one', async () => {
  const { api, transport } = await fixture()
  transport.mockResolvedValueOnce(json({ ...sent, role: 'OWNER', token }, 201))
  expect(await api.invite('  Cedar ', 'cedar', ' Ali@Example.test ')).toEqual({ ...sent, token })
  let [url, init] = transport.mock.lastCall!
  expect([url, init!.method, JSON.parse(String(init!.body))]).toEqual([path, 'POST', { name: 'Cedar', slug: 'cedar', email: 'ali@example.test' }])
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.cancel(id(20))
  ;[url, init] = transport.mock.lastCall!
  expect([url, init!.method]).toEqual([`${path}/invitations/${id(20)}`, 'DELETE'])
  const calls = transport.mock.calls.length
  for (const slug of ['', 'Cedar', 'ce dar', '-cedar', 'cedar-', 'ce--dar', 'أرز', 'a/b'])
    await expect(api.invite('Cedar', slug, 'ali@example.test'), slug).rejects.toMatchObject({ status: 422, code: 'company_slug' })
  await expect(api.invite(' ', 'cedar', 'ali@example.test')).rejects.toMatchObject({ status: 422, code: '' })
  await expect(api.invite('Cedar', 'cedar', 'not-an-email')).rejects.toMatchObject({ status: 422, code: '' })
  await expect(api.cancel('../invitations')).rejects.toMatchObject({ status: 400 })
  expect(transport.mock.calls.length).toBe(calls)
  transport.mockResolvedValueOnce(json({ ...sent, token: 'short' }, 201))
  await expect(api.invite('Cedar', 'cedar', 'ali@example.test')).rejects.toMatchObject({ status: 502 })
  transport.mockResolvedValueOnce(json({ detail: 'limits_not_set' }, 409))
  await expect(api.invite('Cedar', 'cedar', 'ali@example.test')).rejects.toMatchObject({ status: 409, code: 'limits_not_set' })
})

it('suggests a name in links that the server accepts, or none', () => {
  for (const [name, slug] of [['Nour Store', 'nour-store'], ['  Café & Más! ', 'cafe-mas'], ['Ali’s Shop', 'alis-shop'], ['متجر Nour 24', 'nour-24'], ['Bio_Lab/2', 'bio-lab-2'],
    ['İzmir Kahve', 'izmir-kahve'], ['متجر نور', ''], ['--', ''], ['', '']]) expect(suggestedSlug(name), name).toBe(slug)
  for (const name of [`${'a'.repeat(62)} b`, `- ${'long name '.repeat(10)}`]) {
    expect(suggestedSlug(name)).toMatch(SLUG)
    expect(suggestedSlug(name).length).toBeLessThanOrEqual(63)
  }
})
