import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { TeamApi } from './team-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })

async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new TeamApi(session, id(1)), transport }
}

it('lists members, changes roles and removes them', async () => {
  const { api, transport } = await fixture()
  transport.mockResolvedValueOnce(json([{ id: id(9), email: 'owner@example.test', role: 'OWNER' }, { id: id(10), email: 'mona@example.test', role: 'AGENT' }]))
  expect((await api.members()).map(m => m.role)).toEqual(['OWNER', 'AGENT'])
  expect(String(transport.mock.lastCall![0])).toBe(`/api/v1/organizations/${id(1)}/members`)
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.setRole(id(11), 'ADMIN')
  const [url, init] = transport.mock.lastCall!
  expect([String(url).endsWith(`/members/${id(11)}`), init!.method, init!.body]).toEqual([true, 'PUT', JSON.stringify({ role: 'ADMIN' })])
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.remove(id(11))
  expect(transport.mock.lastCall![1]!.method).toBe('DELETE')
  await expect(api.setRole(id(11), 'OWNER' as never)).rejects.toMatchObject({ status: 400 })
  await expect(api.remove('../x')).rejects.toMatchObject({ status: 400 })
  transport.mockResolvedValueOnce(json([{ id: id(9), email: 'x@example.test', role: 'ROOT' }]))
  await expect(api.members()).rejects.toMatchObject({ status: 502 })
})

it('invites by normalized email, lists the invitations nobody used and cancels one', async () => {
  const { api, transport } = await fixture()
  const sent = { id: id(20), email: 'ali@example.test', role: 'AGENT', expires_at: '2026-12-30T10:00:00Z', expired: false }, token = 'aB3-_'.padEnd(43, 'x')
  transport.mockResolvedValueOnce(json({ ...sent, token }, 201))
  expect(await api.invite('  Ali@Example.test ', 'AGENT')).toEqual({ ...sent, token })
  let [url, init] = transport.mock.lastCall!
  expect([url, init!.method, JSON.parse(String(init!.body))]).toEqual([`/api/v1/organizations/${id(1)}/invitations`, 'POST', { email: 'ali@example.test', role: 'AGENT' }])
  transport.mockResolvedValueOnce(json([sent, { ...sent, id: id(21), expired: true }]))
  expect((await api.invitations()).map(i => i.expired)).toEqual([false, true])
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.cancel(id(20))
  ;[url, init] = transport.mock.lastCall!
  expect([url, init!.method]).toEqual([`/api/v1/organizations/${id(1)}/invitations/${id(20)}`, 'DELETE'])
  const calls = transport.mock.calls.length
  await expect(api.invite('not-an-email', 'AGENT')).rejects.toMatchObject({ status: 422 })
  await expect(api.invite('x@example.test', 'OWNER' as never)).rejects.toMatchObject({ status: 422 })
  await expect(api.cancel('../members')).rejects.toMatchObject({ status: 400 })
  expect(transport.mock.calls.length).toBe(calls)
  for (const wrong of [{ role: 'OWNER' }, { expires_at: 'soon' }, { expired: 1 }, { id: 'x' }]) {
    transport.mockResolvedValueOnce(json([{ ...sent, ...wrong }]))
    await expect(api.invitations()).rejects.toMatchObject({ status: 502 })
  }
  for (const wrong of [undefined, 'short', `${token}/`]) {
    transport.mockResolvedValueOnce(json({ ...sent, token: wrong }, 201))
    await expect(api.invite('ali@example.test', 'AGENT')).rejects.toMatchObject({ status: 502 })
  }
})
