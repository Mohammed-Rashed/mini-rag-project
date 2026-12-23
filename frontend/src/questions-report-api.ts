/* EXT-07.B: questions report client. A rate is null when there is nothing to measure; that is "no data", not zero. */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid, writtenAnswer } from './knowledge-api'
import type { WrittenAnswer } from './knowledge-api'
import { readFeedback } from './message-feedback'
import type { Feedback } from './message-feedback'

/** Without `until` the server ends the period now. The lists repeat the times that came with the summary. */
export type ReportPeriod = { since: string; until?: string; assistantId?: string }
export type QuestionsSummary = {
  since: string; until: string
  questions: { total: number; recorded: number; unknown: number; answered: number; tool: number; not_found: number; handoff: number;
    answered_rate: number | null; not_found_rate: number | null; handoff_rate: number | null }
  feedback: { answers: number; up: number; down: number; rate: number | null; reasons: { reason: Feedback['reason']; count: number }[] }
  handoffs: { total: number; reasons: { reason: string; count: number }[] }
}
/** `asked_again`: customers asked it after the written answer was in use, and the assistant still found none. */
export type UnansweredQuestion = { message_id: string; question: string; times: number; last_asked_at: string; conversation_id: string;
  channel: 'api' | 'widget' | 'whatsapp'; assistant_name: string; answer: WrittenAnswer | null; asked_again: boolean }
export type NegativeAnswer = { message_id: string; answered_at: string; conversation_id: string; question: string; answer: string;
  answer_cut: boolean; reason: Feedback['reason']; comment: string | null; assistant_name: string }
/** `limited`: only the newest `questions` were grouped, and older ones exist. */
export type ReportPage<T> = { items: T[]; page: number; total: number; total_pages: number; questions: number; limited: boolean }

const PAGE_SIZE = 10
const count = (v: unknown): v is number => Number.isSafeInteger(v) && (v as number) >= 0
const text = (v: unknown, max: number): v is string => typeof v === 'string' && v.length <= max
const time = (v: unknown): v is string => typeof v === 'string' && !Number.isNaN(Date.parse(v))
const rate = (v: unknown) => v === null || (typeof v === 'number' && v >= 0 && v <= 1)

function summary(value: unknown): QuestionsSummary {
  const s = value as QuestionsSummary, q = s?.questions, f = s?.feedback, h = s?.handoffs
  if (!s || !time(s.since) || !time(s.until) || !q || !f || !h ||
      ![q.total, q.recorded, q.unknown, q.answered, q.tool, q.not_found, q.handoff, f.answers, f.up, f.down, h.total].every(count) ||
      ![q.answered_rate, q.not_found_rate, q.handoff_rate, f.rate].every(rate) ||
      !Array.isArray(f.reasons) || f.reasons.length > 5 || !f.reasons.every(r => r && count(r.count)) ||
      !Array.isArray(h.reasons) || h.reasons.length > 50 || !h.reasons.every(r => r && text(r.reason, 32) && count(r.count))) throw new ApiError(502)
  f.reasons.forEach(r => readFeedback({ rating: 'down', reason: r.reason, comment: null }))
  return s
}

function unanswered(value: unknown): UnansweredQuestion {
  const i = value as UnansweredQuestion
  if (!i || !uuid(i.message_id) || !text(i.question, 1000) || !count(i.times) || !time(i.last_asked_at) || !uuid(i.conversation_id) ||
      !['api', 'widget', 'whatsapp'].includes(i.channel) || !text(i.assistant_name, 200) || typeof i.asked_again !== 'boolean') throw new ApiError(502)
  if (i.answer !== null) writtenAnswer(i.answer)
  return i
}

function negative(value: unknown): NegativeAnswer {
  const i = value as NegativeAnswer
  if (!i || !uuid(i.message_id) || !time(i.answered_at) || !uuid(i.conversation_id) || !text(i.question, 1000) || !text(i.answer, 500) ||
      typeof i.answer_cut !== 'boolean' || !text(i.assistant_name, 200)) throw new ApiError(502)
  readFeedback({ rating: 'down', reason: i.reason, comment: i.comment })
  return i
}

export class QuestionsReportApi {
  #prefix: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#prefix = `/organizations/${orgId}/reports/questions`
  }

  #query(period: ReportPeriod) {
    const query = new URLSearchParams({ since: period.since })
    if (period.until) query.set('until', period.until)
    if (period.assistantId) { if (!uuid(period.assistantId)) throw new ApiError(400); query.set('assistant_id', period.assistantId) }
    return query
  }

  async summary(period: ReportPeriod, signal: AbortSignal) {
    return summary(await this.session.request(`${this.#prefix}?${this.#query(period)}`, 'GET', undefined, signal))
  }

  async #page<T>(path: string, read: (value: unknown) => T, period: ReportPeriod, page: number, signal: AbortSignal): Promise<ReportPage<T>> {
    if (!Number.isInteger(page) || page < 1 || page > 100000) throw new ApiError(400)
    const query = this.#query(period)
    query.set('page', String(page)); query.set('page_size', String(PAGE_SIZE))
    const r = await this.session.request(`${this.#prefix}/${path}?${query}`, 'GET', undefined, signal) as ReportPage<unknown>
    if (!r || !Array.isArray(r.items) || r.items.length > PAGE_SIZE || r.page !== page || !count(r.total) || !count(r.total_pages) ||
        (r.limited === true && !count(r.questions))) throw new ApiError(502)
    return { items: r.items.map(read), page, total: r.total, total_pages: r.total_pages, questions: r.questions ?? 0, limited: r.limited === true }
  }

  unanswered(period: ReportPeriod, page: number, signal: AbortSignal) { return this.#page('unanswered', unanswered, period, page, signal) }
  negative(period: ReportPeriod, page: number, signal: AbortSignal) { return this.#page('negative', negative, period, page, signal) }
}

/** The last `days` days. The server decides when "now" is, so a slow clock here cannot hide the newest questions. */
export function reportPeriod(days: number, assistantId?: string, now = new Date()): ReportPeriod {
  return { since: new Date(now.getTime() - days * 86400000).toISOString(), assistantId }
}

/** A share for display, or null when there is none. A few in thousands never reads as "0%", nor almost all as "100%". */
export function percent(value: number | null, lang: string): string | null {
  if (value === null) return null
  const format = (v: number) => new Intl.NumberFormat(lang, { style: 'percent', maximumFractionDigits: 1 }).format(v)
  if (value > 0 && value < 0.001) return '<' + format(0.001)
  if (value < 1 && value > 0.999) return '>' + format(0.999)
  return format(value)
}
