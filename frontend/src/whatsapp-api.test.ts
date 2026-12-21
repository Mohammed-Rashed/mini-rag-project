import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { decodeNumber, WhatsAppApi } from './whatsapp-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const row = { id: id(7), assistant_id: id(8), display_name: 'Support', status: 'disconnected', customer_identity: false,
  revision: 1, created_at: '2026-12-21T09:00:00Z' }
const json = (body: unknown) => new Response(JSON.stringify(body))
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new WhatsAppApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('uses org-scoped creation, explicit risk consent, revisions and POST QR requests', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json(row))
  expect(await api.create(row.id, 'Support', row.assistant_id, signal)).toEqual(row)
  expect(JSON.parse(transport.mock.lastCall![1]!.body as string)).toEqual({ request_id: row.id, display_name: 'Support',
    assistant_id: row.assistant_id, accept_unofficial_risk: true })
  transport.mockResolvedValueOnce(json({ number: { ...row, status: 'pending_qr', revision: 2 }, qr: 'data:image/png;base64,iVBORw0KGgo=' }))
  expect((await api.action(row as any, 'connect', signal))?.qr).toContain('data:image/png;')
  expect(transport.mock.lastCall![1]!.method).toBe('POST')
  expect(JSON.parse(transport.mock.lastCall![1]!.body as string)).toEqual({ expected_revision: 1 })
  transport.mockResolvedValueOnce(json({ deleted: true }))
  expect(await api.action(row as any, 'delete', signal)).toBeNull()
  expect(transport.mock.lastCall![1]!.method).toBe('DELETE')
})

it('rejects secret-bearing listings, unsafe QR sources and invalid identifiers', async () => {
  for (const extra of [{ instance_name: 'secret' }, { token: 'secret' }, { customer_identity: true }, { status: 'invalid' }])
    expect(() => decodeNumber({ ...row, ...extra })).toThrow()
  const { api, transport, signal } = await fixture()
  for (const qr of ['https://external.test/qr', 'data:image/svg+xml;base64,AAAA', 'data:image/png;base64,AAAA']) {
    transport.mockResolvedValueOnce(json({ number: row, qr }))
    await expect(api.action(row as any, 'connect', signal)).rejects.toMatchObject({ status: 502 })
  }
  await expect(api.status('../other-org', signal)).rejects.toMatchObject({ status: 400 })
})
