import { expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { costCap, installSnippet, messageCap, originList, WidgetAdminApi } from './widget-admin-api'
import { testPage } from './WidgetPanel'

const id = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, '0')}`
const widget = { id: id(5), assistant_id: id(4), public_id: 'w_abcDEF123_-xyz', enabled: true, allowed_origins: ['https://shop.example.com'],
  theme: { name: 'Nour', welcome_message: 'Hi', primary_color: '#0e7490', position: 'right' }, citations: 'title', revision: 3,
  created_at: '2026-12-20T00:00:00Z', updated_at: '2026-12-20T00:00:00Z', daily_message_limit: 500, daily_cost_limit_micro: null,
  today: { day: '2026-12-21', messages: 2, cost_micro: 30 } }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport); await session.signIn('x', 'x')
  return { api: new WidgetAdminApi(session, id(1)), transport, signal: new AbortController().signal }
}

it('reads, treats 404 as not configured, and saves with the optimistic revision', async () => {
  const { api, transport, signal } = await fixture()
  transport.mockResolvedValueOnce(json({ detail: 'Widget not configured' }, 404))
  expect(await api.get(id(4), signal)).toBeNull()
  transport.mockResolvedValueOnce(json(widget))
  expect((await api.get(id(4), signal))?.public_id).toBe(widget.public_id)
  transport.mockResolvedValueOnce(json(widget))
  await api.save(id(4), 3, { enabled: false }, signal)
  const [url, init] = transport.mock.lastCall!
  expect(url).toBe(`/api/v1/organizations/${id(1)}/assistants/${id(4)}/widget`)
  expect(init!.method).toBe('PATCH')
  expect(JSON.parse(init!.body as string)).toEqual({ expected_revision: 3, enabled: false })
  transport.mockResolvedValueOnce(json({ ...widget, public_id: 'mr_live_secret' }))
  await expect(api.get(id(4), signal)).rejects.toMatchObject({ status: 502 })
  for (const bad of [{ daily_message_limit: 0 }, { daily_cost_limit_micro: '5' }, { today: undefined },
    { today: { day: '2026-12-21', messages: -1, cost_micro: 0 } }]) {
    transport.mockResolvedValueOnce(json({ ...widget, ...bad }))
    await expect(api.get(id(4), signal)).rejects.toMatchObject({ status: 502 })
  }
  transport.mockResolvedValueOnce(json({ revoked: 2 }))
  expect(await api.revokeSessions(id(4), signal)).toBe(2)
  await expect(api.get('../x', signal)).rejects.toMatchObject({ status: 400 })
})

it('builds install code from public values only', () => {
  const snippet = installSnippet('http://127.0.0.1:5173/anything', widget as never, 'ar')
  expect(snippet).toBe('<script src="http://127.0.0.1:5173/widget/v1/widget.js" data-widget-id="w_abcDEF123_-xyz" data-color="#0e7490" data-position="right" data-lang="ar" defer></script>')
  expect(testPage(snippet)).toContain(snippet)
  expect(() => installSnippet('https://a.com', { ...widget, public_id: 'x"><script>' } as never, 'en')).toThrow()
  expect(originList(' https://a.com/\nhttps://a.com, http://localhost:8080 ')).toEqual(['https://a.com', 'http://localhost:8080'])
})

it('parses daily caps: blank clears, dollars become micro-USD, bad input is rejected', () => {
  expect(messageCap('')).toBeNull()
  expect(messageCap(' 250 ')).toBe(250)
  for (const bad of ['0', '1.5', '-3', '1000001', 'abc']) expect(messageCap(bad)).toBeUndefined()
  expect(costCap('')).toBeNull()
  expect(costCap('2.5')).toBe(2_500_000)
  expect(costCap('0.0001')).toBe(100)
  for (const bad of ['0', '1.23456', '-1', '1e3', '$2']) expect(costCap(bad)).toBeUndefined()
})
