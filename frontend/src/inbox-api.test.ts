import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { InboxApi } from './inbox-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const handoff = { state: 'waiting_for_staff', revision: 2, reason: 'customer_request', at: '2026-12-21T10:00:00Z',
  assigned_user_id: null, assigned_to_me: false }
const item = { id: id(7), assistant_id: id(4), assistant_name: 'Support', assistant_status: 'PUBLISHED', channel: 'whatsapp',
  actor_kind: 'EXTERNAL', actor_id: '201000000000@s.whatsapp.net', source: null, message_count: 3, failed_replies: 0,
  preview: 'عايز أكلم موظف', created_at: '2026-12-21T09:59:00Z', updated_at: '2026-12-21T10:00:00Z', handoff }

async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new InboxApi(session, id(1)), transport }
}

it('reads the queue and summary and rejects malformed handoff data', async () => {
  const { api, transport } = await fixture()
  transport.mockResolvedValueOnce(json({ waiting: 2, mine: 1 }))
  expect(await api.summary()).toEqual({ waiting: 2, mine: 1, overdue: 0, alerts: [] })  // older servers send no overdue count
  transport.mockResolvedValueOnce(json({ waiting: 2, mine: 1, overdue: 1 }))
  expect(await api.summary()).toEqual({ waiting: 2, mine: 1, overdue: 1, alerts: [] })
  transport.mockResolvedValueOnce(json({ items: [item], page: 1, page_size: 50, total: 1, total_pages: 1 }))
  const items = await api.list('waiting_for_staff')
  expect(items[0].handoff.reason).toBe('customer_request')
  expect(String(transport.mock.lastCall![0])).toContain(`/organizations/${id(1)}/inbox/conversations?state=waiting_for_staff`)
  for (const bad of [{ ...handoff, state: 'human' }, { ...handoff, revision: 0 }, { ...handoff, assigned_user_id: '../x' },
                     { ...handoff, state: 'staff' }]) {
    transport.mockResolvedValueOnce(json({ items: [{ ...item, handoff: bad }], page: 1, page_size: 50, total: 1, total_pages: 1 }))
    await expect(api.list('waiting_for_staff')).rejects.toMatchObject({ status: 502 })
  }
  transport.mockResolvedValueOnce(json({ waiting: -1, mine: 0 }))
  await expect(api.summary()).rejects.toMatchObject({ status: 502 })
})

it('sends revisioned actions and trims replies', async () => {
  const { api, transport } = await fixture()
  const claimed = { ...handoff, state: 'staff', revision: 3, assigned_user_id: id(9), assigned_to_me: true }
  transport.mockResolvedValueOnce(json({ id: id(7), handoff: claimed }))
  expect((await api.claim(id(7), 2)).assigned_to_me).toBe(true)
  expect(JSON.parse(String(transport.mock.lastCall![1]!.body))).toEqual({ expected_revision: 2 })
  transport.mockResolvedValueOnce(json({ id: id(7), message_id: id(8), sequence: 4, handoff: { ...claimed, revision: 4 } }))
  await api.reply(id(7), 3, '  أهلاً  ')
  const [url, init] = transport.mock.lastCall!
  expect(String(url)).toContain(`/inbox/conversations/${id(7)}/reply`)
  expect(JSON.parse(String(init!.body))).toEqual({ expected_revision: 3, text: 'أهلاً' })
  await expect(api.reply(id(7), 3, '   ')).rejects.toMatchObject({ status: 422 })
  await expect(api.reply(id(7), 3, 'x'.repeat(2001))).rejects.toMatchObject({ status: 422 })
  await expect(api.assign(id(7), 3, 'nobody')).rejects.toMatchObject({ status: 400 })
  transport.mockResolvedValueOnce(json({ id: id(6), handoff: claimed }))
  await expect(api.move(id(7), 4, 'bot')).rejects.toMatchObject({ status: 502 })  // a reply for another conversation
})

it('reads a long conversation to its end, and on a refresh only its last messages', async () => {
  const { api, transport } = await fixture()
  const message = (sequence: number, text = 'x') => ({ id: id(1000 + sequence), sequence, role: 'user', text, status: 'COMPLETED',
    created_at: '2026-12-21T10:00:00Z', sources: [] })
  const part = (from: number, to: number, has_more: boolean) => json({ ...item, has_more,
    messages: Array.from({ length: to - from + 1 }, (_, i) => message(from + i)) })
  const asked = () => transport.mock.calls.map(([url]) => /\?after=(\d+)/.exec(String(url))?.[1]).filter(Boolean)
  transport.mockResolvedValueOnce(part(1, 100, true)).mockResolvedValueOnce(part(101, 200, true)).mockResolvedValueOnce(part(201, 230, false))
  const first = await api.detail(id(7))
  expect(first.messages.map(m => m.sequence)).toEqual(Array.from({ length: 230 }, (_, i) => i + 1))
  expect(asked()).toEqual(['0', '100', '200'])
  transport.mockResolvedValueOnce(json({ ...item, has_more: false, messages: [...Array.from({ length: 100 }, (_, i) => message(131 + i, 'again')), message(231)] }))
    .mockResolvedValueOnce(json({ ...item, has_more: false, messages: [message(1)] }))
  await expect(api.detail(id(7), undefined, first.messages)).rejects.toMatchObject({ status: 502 })  // more than 100 at once
  expect(asked().at(-1)).toBe('130')
  transport.mockReset().mockResolvedValueOnce(part(131, 230, true)).mockResolvedValueOnce(part(231, 231, false))
  const second = await api.detail(id(7), undefined, first.messages)
  expect(second.messages.map(m => m.sequence)).toEqual(Array.from({ length: 231 }, (_, i) => i + 1))
  expect(asked()).toEqual(['130', '230'])
})

it('never shows a conversation with missing, repeated or endless parts', async () => {
  const { api, transport } = await fixture()
  const message = (sequence: number) => ({ id: id(1000 + sequence), sequence, role: 'user', text: 'x', status: 'COMPLETED',
    created_at: '2026-12-21T10:00:00Z', sources: [] })
  for (const parts of [[{ messages: [message(2), message(1)], has_more: false }], [{ messages: [message(1)], has_more: true }, { messages: [message(1)], has_more: false }],
                       [{ messages: [], has_more: true }], [{ messages: [message(1)] }], [{ messages: [message(1)], has_more: false, id: id(6) }]]) {
    for (const part of parts) transport.mockResolvedValueOnce(json({ ...item, ...part }))
    await expect(api.detail(id(7)), JSON.stringify(parts)).rejects.toMatchObject({ status: 502 })
  }
})
