import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'
import { readToolEvidence } from './tool-evidence'
import type { ToolEvidence } from './tool-evidence'
import { readFeedback } from './message-feedback'
import type { Feedback } from './message-feedback'

export type Channel = 'dashboard' | 'api' | 'widget' | 'whatsapp'
export type ConversationSummary = {
  id: string; assistant_id: string; assistant_name: string; assistant_status: string; channel: Channel;
  actor_kind: 'USER' | 'EXTERNAL' | 'VISITOR'; actor_id: string; source: string | null; message_count: number;
  failed_replies: number; preview: string | null; created_at: string; updated_at: string
}
export type HistoryMessage = { id: string; sequence: number; role: 'user' | 'assistant' | 'staff'; text: string;
  status: 'COMPLETED' | 'FAILED'; created_at: string; sources: { file_name: string; page: number | null }[];tool_results?:ToolEvidence[]
  /** EXT-07.A: the website visitor's rating of this answer. */
  feedback?: Feedback | null }
export type ConversationDetail = ConversationSummary & { messages: HistoryMessage[]; has_more: boolean; next_after: number | null }
export type HistoryPage = { items: ConversationSummary[]; page: number; page_size: number; total: number; total_pages: number }
export type HistoryFilter = { assistantId?: string; channel?: Channel; since?: Date }
export type Member = { id: string; email: string; role: string }

export type DailyUsage = { date: string; operations: number; failed_operations: number; reported_tokens: number;
  accounted_tokens: number; estimated_cost_micro: number; unreported_calls: number }
export type UsageSummary = {
  generated_at: string; days: number; cost_currency: 'USD'; cost_is_estimate: true;
  policy: { revision: number; enabled: boolean; period_seconds: number; request_limit: number; token_limit: number;
    cost_limit_micro: number; pricing_version: string | null } | null;
  current_period: { period_start: string; period_end: string; admitted_operations: number;
    accounted_tokens_including_reservations: number; estimated_cost_micro_including_reservations: number;
    pending_operations: number } | null;
  daily: DailyUsage[];
  sources: { source: string; operations: number; failed_operations: number; accounted_tokens: number; estimated_cost_micro: number }[]
}

const count = (v: unknown): v is number => Number.isSafeInteger(v) && (v as number) >= 0
const text = (v: unknown, max = 200000): v is string => typeof v === 'string' && v.length <= max
const time = (v: unknown): v is string => typeof v === 'string' && !Number.isNaN(Date.parse(v))
const CHANNELS = ['dashboard', 'api', 'widget', 'whatsapp']

function summary(value: unknown): ConversationSummary {
  const c = value as ConversationSummary
  if (!c || !uuid(c.id) || !uuid(c.assistant_id) || !text(c.assistant_name, 200) || !text(c.assistant_status, 20) ||
      !CHANNELS.includes(c.channel) || !['USER', 'EXTERNAL', 'VISITOR'].includes(c.actor_kind) || !text(c.actor_id, 255) ||
      !(c.source === null || text(c.source, 300)) || !count(c.message_count) || !count(c.failed_replies) ||
      !(c.preview === null || text(c.preview, 200)) || !time(c.created_at) || !time(c.updated_at)) throw new ApiError(502)
  return { id: c.id, assistant_id: c.assistant_id, assistant_name: c.assistant_name, assistant_status: c.assistant_status,
    channel: c.channel, actor_kind: c.actor_kind, actor_id: c.actor_id, source: c.source, message_count: c.message_count,
    failed_replies: c.failed_replies, preview: c.preview, created_at: c.created_at, updated_at: c.updated_at }
}

function message(value: unknown): HistoryMessage {
  const m = value as HistoryMessage
  if (!m || !uuid(m.id) || !count(m.sequence) || !['user', 'assistant', 'staff'].includes(m.role) || !text(m.text) ||
      !['COMPLETED', 'FAILED'].includes(m.status) || !time(m.created_at) || !Array.isArray(m.sources) || m.sources.length > 100 ||
      !m.sources.every(s => s && text(s.file_name, 255) && (s.page === null || count(s.page)) && Object.keys(s).length === 2))
    throw new ApiError(502)
  return { id: m.id, sequence: m.sequence, role: m.role, text: m.text, status: m.status, created_at: m.created_at,
    sources: m.sources.map(s => ({ file_name: s.file_name, page: s.page })),tool_results:readToolEvidence(m.tool_results),
    feedback: readFeedback(m.feedback) }
}

function usage(value: unknown): UsageSummary {
  const u = value as UsageSummary
  const p = u?.policy, c = u?.current_period
  if (!u || !time(u.generated_at) || !count(u.days) || u.cost_is_estimate !== true || u.cost_currency !== 'USD' ||
      !(p === null || (p && typeof p.enabled === 'boolean' && [p.revision, p.period_seconds, p.request_limit, p.token_limit,
        p.cost_limit_micro].every(count) && (p.pricing_version === null || text(p.pricing_version, 100)))) ||
      !(c === null || (c && time(c.period_start) && time(c.period_end) && [c.admitted_operations,
        c.accounted_tokens_including_reservations, c.estimated_cost_micro_including_reservations, c.pending_operations].every(count))) ||
      !Array.isArray(u.daily) || u.daily.length !== u.days || !u.daily.every(d => d && /^\d{4}-\d{2}-\d{2}$/.test(d.date) &&
        [d.operations, d.failed_operations, d.reported_tokens, d.accounted_tokens, d.estimated_cost_micro, d.unreported_calls].every(count)) ||
      !Array.isArray(u.sources) || u.sources.length > 50 || !u.sources.every(s => s && text(s.source, 60) &&
        [s.operations, s.failed_operations, s.accounted_tokens, s.estimated_cost_micro].every(count))) throw new ApiError(502)
  return u
}

export class InsightsApi {
  #prefix: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#prefix = `/organizations/${orgId}`
  }

  async conversations(page: number, filter: HistoryFilter, signal: AbortSignal): Promise<HistoryPage> {
    if (!Number.isInteger(page) || page < 1 || page > 100000) throw new ApiError(400)
    const query = new URLSearchParams({ page: String(page), page_size: '20' })
    if (filter.assistantId) { if (!uuid(filter.assistantId)) throw new ApiError(400); query.set('assistant_id', filter.assistantId) }
    if (filter.channel) { if (!CHANNELS.includes(filter.channel)) throw new ApiError(400); query.set('channel', filter.channel) }
    if (filter.since) query.set('since', filter.since.toISOString())
    const r = await this.session.request(`${this.#prefix}/history/conversations?${query}`, 'GET', undefined, signal) as HistoryPage
    if (!r || !Array.isArray(r.items) || r.items.length > 20 || r.page !== page || r.page_size !== 20 || !count(r.total) ||
        !count(r.total_pages)) throw new ApiError(502)
    const items = r.items.map(summary)
    if (new Set(items.map(i => i.id)).size !== items.length) throw new ApiError(502)
    return { items, page, page_size: 20, total: r.total, total_pages: r.total_pages }
  }

  async conversation(id: string, after: number, signal: AbortSignal): Promise<ConversationDetail> {
    if (!uuid(id) || !count(after)) throw new ApiError(400)
    const r = await this.session.request(`${this.#prefix}/history/conversations/${id}?after=${after}&page_size=50`, 'GET', undefined, signal) as ConversationDetail
    const base = summary(r)
    if (base.id !== id || !Array.isArray(r.messages) || r.messages.length > 50 || typeof r.has_more !== 'boolean' ||
        !(r.next_after === null || count(r.next_after))) throw new ApiError(502)
    const messages = r.messages.map(message)
    if (messages.some((m, i) => m.sequence <= (i ? messages[i - 1].sequence : after))) throw new ApiError(502)
    return { ...base, messages, has_more: r.has_more, next_after: r.next_after }
  }

  async usage(days: number, signal: AbortSignal): Promise<UsageSummary> {
    if (![7, 30, 90].includes(days)) throw new ApiError(400)
    return usage(await this.session.request(`${this.#prefix}/usage/summary?days=${days}`, 'GET', undefined, signal))
  }

  async members(signal: AbortSignal): Promise<Member[]> {
    const r = await this.session.request(`${this.#prefix}/members`, 'GET', undefined, signal)
    if (!Array.isArray(r) || r.length > 1000 || !r.every(m => m && uuid(m.id) && text(m.email, 254) && text(m.role, 10)))
      throw new ApiError(502)
    return r.map(m => ({ id: m.id, email: m.email, role: m.role }))
  }
}

export const historyMessage = (value: unknown) => message(value)
export const conversationSummary = (value: unknown) => summary(value)

/** An estimate in millionths of a dollar as a short text, the same in both languages: the Arabic form ("6.12 US$") comes out
 *  scrambled beside other text. */
export function money(micro: number) {
  const format = (value: number, digits: number) => new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD',
    minimumFractionDigits: 2, maximumFractionDigits: digits }).format(value)
  // Never show real spend as zero: tiny amounts become "<$0.0001".
  if (micro > 0 && micro < 100) return '<' + format(0.0001, 4)
  return format(micro / 1e6, micro && micro < 10000 ? 4 : 2)
}

/** Share of a limit as 0–100+, or null when there is no limit to compare against. */
export function share(used: number, limit: number | undefined) {
  return limit ? Math.round((used / limit) * 100) : null
}

export function sinceFor(range: 'day' | 'week' | 'month' | 'all', now = new Date()): Date | undefined {
  const days = { day: 1, week: 7, month: 30, all: 0 }[range]
  return days ? new Date(now.getTime() - days * 86400000) : undefined
}
