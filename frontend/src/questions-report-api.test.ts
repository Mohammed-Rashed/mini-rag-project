import { describe, expect, test, vi } from 'vitest'
import type { DashboardSession } from './session'
import { percent, QuestionsReportApi, reportPeriod } from './questions-report-api'

const org = '00000000-0000-4000-8000-000000000001', chat = '00000000-0000-4000-8000-000000000002'
const summary = { since: '2026-11-22T10:00:00Z', until: '2026-12-22T10:00:00Z',
  questions: { total: 10, recorded: 8, unknown: 2, answered: 4, tool: 1, not_found: 2, handoff: 1, answered_rate: 0.625, not_found_rate: 0.25, handoff_rate: 0.125 },
  feedback: { answers: 5, up: 1, down: 1, rate: 0.4, reasons: [{ reason: null, count: 1 }] },
  handoffs: { total: 1, reasons: [{ reason: 'topic:refund', count: 1 }] } }
const written = { document_id: org, version_no: 1, question: 'سؤال', answer: 'إجابة', state: 'ready' }
const asked = { message_id: org, question: 'سؤال', times: 2, last_asked_at: '2026-12-21T10:00:00Z', conversation_id: chat, channel: 'widget',
  assistant_name: 'Support', answer: null as object | null, asked_again: false }
const disliked = { message_id: chat, answered_at: '2026-12-21T10:00:00Z', conversation_id: chat, question: 'q', answer: 'a', answer_cut: false,
  reason: 'wrong', comment: null, assistant_name: 'Support' }
const page = (items: unknown[], extra = {}) => ({ items, page: 1, page_size: 10, total: items.length, total_pages: 1, ...extra })
const client = (value: unknown) => {
  const request = vi.fn(async (..._: unknown[]) => value)
  return { request, api: new QuestionsReportApi({ request } as unknown as DashboardSession, org) }
}
const period = reportPeriod(7, undefined, new Date('2026-12-22T10:00:00Z')), signal = new AbortController().signal

describe('questions report client', () => {
  test('the server ends the period, and the lists ask for exactly the same one', async () => {
    const totals = client(summary)
    expect(await totals.api.summary(period, signal)).toEqual(summary)
    expect(totals.request.mock.calls[0][0]).toBe(`/organizations/${org}/reports/questions?since=2026-12-15T10%3A00%3A00.000Z`)
    const { api, request } = client(page([asked], { limited: true, questions: 2000 })), until = '2026-12-22T10:00:00.123456+00:00'
    const result = await api.unanswered({ ...period, until, assistantId: chat }, 1, signal)
    const url = new URL('http://x' + request.mock.calls[0][0])
    expect(url.pathname).toBe(`/organizations/${org}/reports/questions/unanswered`)
    expect(Object.fromEntries(url.searchParams)).toEqual({ since: '2026-12-15T10:00:00.000Z', until,
      assistant_id: chat, page: '1', page_size: '10' })
    expect(result).toMatchObject({ limited: true, questions: 2000, total: 1, items: [asked] })
    expect((await client(page([{ ...asked, answer: written, asked_again: true }])).api.unanswered(period, 1, signal)).items[0])
      .toMatchObject({ answer: written, asked_again: true })
    expect((await client(page([disliked])).api.negative(period, 1, signal)).limited).toBe(false)
  })

  test('malformed responses are refused', async () => {
    const change = (part: object) => ({ ...summary, ...part })
    for (const bad of [null, {}, change({ questions: { ...summary.questions, answered_rate: 1.2 } }), change({ questions: { ...summary.questions, total: -1 } }),
      change({ feedback: { ...summary.feedback, reasons: [{ reason: 'rude', count: 1 }] } }), change({ handoffs: { total: 1, reasons: [{ reason: 5, count: 1 }] } })])
      await expect(client(bad).api.summary(period, signal)).rejects.toMatchObject({ status: 502 })
    for (const bad of [{ ...asked, conversation_id: 'x' }, { ...asked, channel: 'dashboard' }, { ...asked, times: 1.5 }, { ...asked, message_id: 'x' },
      { ...asked, asked_again: null }, { ...asked, answer: undefined }, { ...asked, answer: { ...written, state: 'lost' } }, { ...asked, answer: { ...written, answer: '' } }])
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
