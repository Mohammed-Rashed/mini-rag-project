import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { claimsExample, VerificationApi } from './verification-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const issuer = { id: id(7), name: 'store', issuer: 'vi_abcdefghijklmnopqrstuv', audience: 'sanad', version: 1, status: 'active',
  created_at: '2026-12-21T09:00:00Z', updated_at: '2026-12-21T09:00:00Z', revoked_at: null }
const SECRET = 'S'.repeat(43)
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new VerificationApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('returns the secret only from create/rotate and rejects it anywhere else', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ ...issuer, secret: SECRET }, 201))
  const created = await api.create('store', signal)
  expect(created.secret).toBe(SECRET)
  expect(Object.keys(created.issuer)).not.toContain('secret')
  expect(JSON.parse(transport.mock.lastCall![1]!.body as string)).toEqual({ name: 'store' })
  transport.mockResolvedValueOnce(json({ items: [{ ...issuer, secret: SECRET }] }))
  await expect(api.list(signal)).rejects.toMatchObject({ status: 502 })  // a listing must never carry a secret
  transport.mockResolvedValueOnce(json({ ...issuer, version: 2 }))
  await expect(api.rotate(id(7), 1, signal)).rejects.toMatchObject({ status: 502 })  // rotate without a secret is invalid
  transport.mockResolvedValueOnce(json({ ...issuer, status: 'revoked', revoked_at: '2026-12-21T10:00:00Z', version: 2 }))
  expect((await api.revoke(id(7), 1, signal)).status).toBe('revoked')
  for (const bad of [{ audience: 'other' }, { issuer: 'w_abc' }, { status: 'revoked' }]) {
    transport.mockResolvedValueOnce(json({ items: [{ ...issuer, ...bad }] }))
    await expect(api.list(signal)).rejects.toMatchObject({ status: 502 })
  }
  await expect(api.create('bad name', signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.rotate('../x', 1, signal)).rejects.toMatchObject({ status: 400 })
})

it('shows example claims with the public issuer id and no secret', () => {
  const text = claimsExample(issuer as never)
  expect(JSON.parse(text)).toMatchObject({ iss: issuer.issuer, aud: 'sanad', scope: ['orders.read'] })
  expect(text).not.toContain(SECRET)
})
