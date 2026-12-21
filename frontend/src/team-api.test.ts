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

it('lists, adds by normalized email, changes roles and removes members', async () => {
  const { api, transport } = await fixture()
  transport.mockResolvedValueOnce(json([{ id: id(9), email: 'owner@example.test', role: 'OWNER' }, { id: id(10), email: 'mona@example.test', role: 'AGENT' }]))
  expect((await api.list()).map(m => m.role)).toEqual(['OWNER', 'AGENT'])
  transport.mockResolvedValueOnce(json({ id: id(11), email: 'ali@example.test', role: 'AGENT' }, 201))
  await api.add('  Ali@Example.test ', 'AGENT')
  let [url, init] = transport.mock.lastCall!
  expect(String(url)).toContain(`/organizations/${id(1)}/members`)
  expect([init!.method, JSON.parse(String(init!.body))]).toEqual(['POST', { email: 'ali@example.test', role: 'AGENT' }])
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.setRole(id(11), 'ADMIN')
  ;[url, init] = transport.mock.lastCall!
  expect([String(url).endsWith(`/members/${id(11)}`), init!.method]).toEqual([true, 'PUT'])
  transport.mockResolvedValueOnce(new Response(null, { status: 204 }))
  await api.remove(id(11))
  expect(transport.mock.lastCall![1]!.method).toBe('DELETE')
  await expect(api.add('not-an-email', 'AGENT')).rejects.toMatchObject({ status: 422 })
  await expect(api.add('x@example.test', 'OWNER' as never)).rejects.toMatchObject({ status: 422 })
  await expect(api.remove('../x')).rejects.toMatchObject({ status: 400 })
  transport.mockResolvedValueOnce(json([{ id: id(9), email: 'x@example.test', role: 'ROOT' }]))
  await expect(api.list()).rejects.toMatchObject({ status: 502 })
})
