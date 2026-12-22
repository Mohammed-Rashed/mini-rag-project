import { describe, expect, test, vi } from 'vitest'
import type { DashboardSession } from './session'
import { percent, QuestionsReportApi, reportPeriod } from './questions-report-api'

const org = '00000000-0000-4000-8000-000000000001', chat = '00000000-0000-4000-8000-000000000002'
const summary = { since: '2026-11-22T10:00:00Z', until: '2026-12-22T10:00:00Z',
  questions: { total: 10, recorded: 8, unknown: 2, answered: 4, tool: 1, not_found: 2, handoff: 1, answered_rate: 0.625, not_found_rate: 0.25, handoff_rate: 0.125 },
  feedback: { answers: 5, up: 1, down: 1, rate: 0.4, reasons: [{ reason: null, count: 1 }] },
  handoffs: { total: 1, reasons: [{ reason: 'topic:refund', count: 1 }] } }
const asked = { question: 'سؤال', times: 2, last_asked_at: '2026-12-21T10:00:00Z', conversation_id: chat, channel: 'widget', assistant_name: 'Support' }
const disliked = { message_id: chat, answered_at: '2026-12-21T10:00:00Z', conversation_id: chat, question: 'q', answer: 'a', answer_cut: false,
  reason: 'wrong', comment: null, assistant_name: 'Support' }
const page = (items: unknown[], extra = {}) => ({ items, page: 1, page_size: 10, total: items.length, total_pages: 1, ...extra })
const client = (value: unknown) => {
  const request = vi.fn(async (..._: unknown[]) => value)
  return { request, api: new QuestionsReportApi({ request } as unknown as DashboardSession, org) }
}
const period = reportPeriod(7, undefined, new Date('2026-12-22T10:00:00Z')), signal = new AbortController().signal

describe('questions report client', () => {
  test('one fixed UTC period and assistant reach every request', async () => {
    const { api, request } = client(page([asked], { limited: true, questions: 2000 }))
    const result = await api.unanswered({ ...period, assistantId: chat }, 1, signal)
    const url = new URL('http://x' + request.mock.calls[0][0])
    expect(url.pathname).toBe(`/organizations/${org}/reports/questions/unanswered`)
    expect(Object.fromEntries(url.searchParams)).toEqual({ since: '2026-12-15T10:00:00.000Z', until: '2026-12-22T10:00:00.000Z',
      assistant_id: chat, page: '1', page_size: '10' })
    expect(result).toMatchObject({ limited: true, questions: 2000, total: 1, items: [asked] })
    expect((await client(page([disliked])).api.negative(period, 1, signal)).limited).toBe(false)
    expect(await client(summary).api.summary(period, signal)).toEqual(summary)
  })

  test('malformed responses are refused', async () => {
    const change = (part: object) => ({ ...summary, ...part })
    for (const bad of [null, {}, change({ questions: { ...summary.questions, answered_rate: 1.2 } }), change({ questions: { ...summary.questions, total: -1 } }),
      change({ feedback: { ...summary.feedback, reasons: [{ reason: 'rude', count: 1 }] } }), change({ handoffs: { total: 1, reasons: [{ reason: 5, count: 1 }] } })])
      await expect(client(bad).api.summary(period, signal)).rejects.toMatchObject({ status: 502 })
    for (const bad of [{ ...asked, conversation_id: 'x' }, { ...asked, channel: 'dashboard' }, { ...asked, times: 1.5 }])
      await expect(client(page([bad])).api.unanswered(period, 1, signal)).rejects.toMatchObject({ status: 502 })
    for (const bad of [{ ...disliked, reason: 'rude' }, { ...disliked, answer: 'x'.repeat(501) }, { ...disliked, comment: 5 }])
      await expect(client(page([bad])).api.negative(period, 1, signal)).rejects.toMatchObject({ status: 502 })
    await expect(client(page([], { limited: true })).api.unanswered(period, 1, signal)).rejects.toMatchObject({ status: 502 })
    await expect(client(page([], { page: 2 })).api.negative(period, 1, signal)).rejects.toMatchObject({ status: 502 })
    await expect(client(page([])).api.negative({ ...period, assistantId: 'x' }, 1, signal)).rejects.toMatchObject({ status: 400 })
  })

  test('no data is not zero, and tiny or nearly full shares are not rounded away', () => {
    expect(percent(null, 'en-US')).toBeNull()
    expect([0, 0.0002, 0.0424, 0.625, 0.9999, 1].map(v => percent(v, 'en-US'))).toEqual(['0%', '<0.1%', '4.2%', '62.5%', '>99.9%', '100%'])
  })
})
