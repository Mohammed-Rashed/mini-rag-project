import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { CredentialsApi, decodeCredential, originOf } from './credentials-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const record = { id: id(5), name: 'crm_read', origin: 'https://api.example.com', version: 1, status: 'active',
  created_at: '2026-12-21T10:00:00Z', updated_at: '2026-12-21T10:00:00Z', revoked_at: null }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new CredentialsApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('sends the secret once and accepts only metadata back', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json(record, 201))
  expect(await api.create('crm_read', 'https://api.example.com', 'tok-123', signal)).toEqual(record)
  const [url, init] = transport.mock.lastCall!
  expect(url).toBe(`/api/v1/organizations/${id(1)}/credentials`)
  expect(JSON.parse(init!.body as string)).toEqual({ name: 'crm_read', origin: 'https://api.example.com', token: 'tok-123' })
  // A response that echoes a secret (or any unknown field) is refused.
  transport.mockResolvedValueOnce(json({ items: [{ ...record, token: 'tok-123' }] }))
  await expect(api.list(signal)).rejects.toMatchObject({ status: 502 })
  transport.mockResolvedValueOnce(json({ ...record, version: 2 }))
  await api.rotate(id(5), 1, 'tok-456', signal)
  expect(transport.mock.lastCall![0]).toBe(`/api/v1/organizations/${id(1)}/credentials/${id(5)}/rotate`)
  expect(JSON.parse(transport.mock.lastCall![1]!.body as string)).toEqual({ expected_version: 1, token: 'tok-456' })
  transport.mockResolvedValueOnce(json({ ...record, version: 2, status: 'revoked', revoked_at: '2026-12-21T11:00:00Z' }))
  expect((await api.revoke(id(5), 1, signal)).status).toBe('revoked')
})

it('validates inputs before sending and decodes strictly', async () => {
  const { api, transport, signal } = await fixture()
  await expect(api.create('crm read', 'https://api.example.com', 'tok', signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.create('crm', 'http://api.example.com', 'tok', signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.create('crm', 'https://api.example.com', 'has space', signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.rotate('../x', 1, 'tok', signal)).rejects.toMatchObject({ status: 400 })
  expect(transport).toHaveBeenCalledTimes(1) // sign-in only
  expect(() => decodeCredential({ ...record, status: 'revoked' })).toThrow()
  expect(() => decodeCredential({ ...record, origin: 'https://api.example.com/path' })).toThrow()
})

it('normalizes a host into an HTTPS origin', () => {
  expect(originOf(' API.Example.com/ ')).toBe('https://api.example.com')
  expect(originOf('https://api.example.com')).toBe('https://api.example.com')
  for (const bad of ['http://api.example.com', 'api.example.com/v1', 'api.example.com:8443', 'user@api.example.com', ''])
    expect(originOf(bad)).toBeNull()
})
