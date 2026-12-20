import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { InsightsApi, money, share, sinceFor } from './insights-api'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const item = { id: id(7), assistant_id: id(4), assistant_name: 'Support', assistant_status: 'PUBLISHED', channel: 'widget',
  actor_kind: 'VISITOR', actor_id: 'v_abc', source: 'https://shop.example.com', message_count: 2, failed_replies: 0,
  preview: 'When?', created_at: '2026-12-20T10:00:00Z', updated_at: '2026-12-20T10:01:00Z' }
const message = (sequence: number, extra = {}) => ({ id: id(100 + sequence), sequence, role: sequence % 2 ? 'user' : 'assistant',
  text: 'x', status: 'COMPLETED', created_at: '2026-12-20T10:00:00Z', sources: [], ...extra })
const day = (date: string) => ({ date, operations: 1, failed_operations: 0, reported_tokens: 10, accounted_tokens: 12,
  estimated_cost_micro: 5, unreported_calls: 0 })
const summary = { generated_at: '2026-12-20T10:00:00Z', days: 7, cost_currency: 'USD', cost_is_estimate: true,
  policy: { revision: 1, enabled: true, period_seconds: 3600, request_limit: 100, token_limit: 1000, cost_limit_micro: 1000000, pricing_version: 'p1' },
  current_period: { period_start: '2026-12-20T10:00:00Z', period_end: '2026-12-20T11:00:00Z', admitted_operations: 85,
    accounted_tokens_including_reservations: 100, estimated_cost_micro_including_reservations: 1000, pending_operations: 0 },
  daily: ['14', '15', '16', '17', '18', '19', '20'].map(d => day(`2026-12-${d}`)),
  sources: [{ source: 'widget-chat', operations: 7, failed_operations: 0, accounted_tokens: 84, estimated_cost_micro: 35 }] }

async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new InsightsApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('lists history with encoded filters and validates every row', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ items: [item], page: 2, page_size: 20, total: 21, total_pages: 2 }))
  const since = new Date('2026-12-13T00:00:00Z')
  const page = await api.conversations(2, { assistantId: id(4), channel: 'widget', since }, signal)
  expect(page.items[0].source).toBe('https://shop.example.com')
  const url = new URL(String(transport.mock.lastCall![0]), 'http://x')
  expect(url.pathname).toBe(`/api/v1/organizations/${id(1)}/history/conversations`)
  expect(Object.fromEntries(url.searchParams)).toEqual({ page: '2', page_size: '20', assistant_id: id(4), channel: 'widget',
    since: '2026-12-13T00:00:00.000Z' })
  for (const bad of [{ ...item, channel: 'email' }, { ...item, actor_kind: 'ADMIN' }, { ...item, message_count: -1 }, { ...item, id: '../x' }]) {
    transport.mockResolvedValueOnce(json({ items: [bad], page: 1, page_size: 20, total: 1, total_pages: 1 }))
    await expect(api.conversations(1, {}, signal)).rejects.toMatchObject({ status: 502 })
  }
  await expect(api.conversations(1, { channel: 'email' as never }, signal)).rejects.toMatchObject({ status: 400 })
  await expect(api.conversations(1, { assistantId: 'x' }, signal)).rejects.toMatchObject({ status: 400 })
})

it('reads a conversation in order and refuses excerpts in sources', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ ...item, messages: [message(1), message(2, { sources: [{ file_name: 'faq.pdf', page: 2 }] })],
    has_more: true, next_after: 2 }))
  const detail = await api.conversation(id(7), 0, signal)
  expect(detail.messages[1].sources).toEqual([{ file_name: 'faq.pdf', page: 2 }])
  expect(String(transport.mock.lastCall![0])).toContain('?after=0&page_size=50')
  transport.mockResolvedValueOnce(json({ ...item, messages: [message(2, { sources: [{ file_name: 'f', page: 1, text: 'secret' }] })],
    has_more: false, next_after: null }))
  await expect(api.conversation(id(7), 0, signal)).rejects.toMatchObject({ status: 502 })
  transport.mockResolvedValueOnce(json({ ...item, messages: [message(2), message(1)], has_more: false, next_after: null }))
  await expect(api.conversation(id(7), 0, signal)).rejects.toMatchObject({ status: 502 })
  transport.mockResolvedValueOnce(json({ ...item, id: id(8), messages: [], has_more: false, next_after: null }))
  await expect(api.conversation(id(7), 0, signal)).rejects.toMatchObject({ status: 502 })
})

it('reads usage summary, members and rejects malformed shapes', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json(summary))
  expect((await api.usage(7, signal)).current_period?.admitted_operations).toBe(85)
  for (const bad of [{ ...summary, cost_is_estimate: false }, { ...summary, daily: summary.daily.slice(1) },
                     { ...summary, policy: { ...summary.policy, token_limit: -1 } }]) {
    transport.mockResolvedValueOnce(json(bad))
    await expect(api.usage(7, signal)).rejects.toMatchObject({ status: 502 })
  }
  transport.mockResolvedValueOnce(json({ ...summary, policy: null, current_period: null }))
  expect((await api.usage(7, signal)).policy).toBeNull()
  await expect(api.usage(5, signal)).rejects.toMatchObject({ status: 400 })
  transport.mockResolvedValueOnce(json([{ id: id(9), email: 'a@example.test', role: 'ADMIN' }]))
  expect(await api.members(signal)).toEqual([{ id: id(9), email: 'a@example.test', role: 'ADMIN' }])
})

it('formats estimates, shares and time windows', () => {
  expect(money(1_500_000, 'en-US')).toBe('$1.50')
  expect(money(25, 'en-US')).toBe('<$0.0001')
  expect(money(0, 'en-US')).toBe('$0.00')
  expect(money(2500, 'en-US')).toBe('$0.0025')
  expect(share(85, 100)).toBe(85)
  expect(share(5, 0)).toBeNull()
  const now = new Date('2026-12-20T12:00:00Z')
  expect(sinceFor('week', now)?.toISOString()).toBe('2026-12-13T12:00:00.000Z')
  expect(sinceFor('all', now)).toBeUndefined()
})
