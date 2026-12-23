/* EXT-03.B: staff inbox client. Every response is validated before the UI sees it. */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'
import { conversationSummary, historyMessage } from './insights-api'
import type { ConversationSummary, HistoryMessage } from './insights-api'

export type HandoffState = 'bot' | 'waiting_for_staff' | 'staff' | 'closed'
export type Handoff = { state: HandoffState; revision: number; reason: string | null; at: string | null;
  assigned_user_id: string | null; assigned_to_me: boolean
  /** EXT-03.D: waiting longer than the org's threshold (list items only). */
  overdue?: boolean }
export type InboxItem = ConversationSummary & { handoff: Handoff }
export type InboxDetail = InboxItem & { messages: HistoryMessage[] }
/** EXT-03.F: one event with a stable key (alert once per key); never contains customer text. */
export type AlertKind = 'waiting' | 'overdue' | 'message'
export type InboxAlert = { key: string; kind: AlertKind; conversation_id: string }
export type AlertPreferences = { browser: boolean; sound: boolean }
export type InboxSummary = { waiting: number; mine: number; overdue: number; alerts: InboxAlert[] }
export const MAX_REPLY = 2000
const STATES: HandoffState[] = ['bot', 'waiting_for_staff', 'staff', 'closed']
const count = (v: unknown): v is number => Number.isSafeInteger(v) && (v as number) >= 0

export function handoff(value: unknown): Handoff {
  const h = value as Handoff
  if (!h || !STATES.includes(h.state) || !count(h.revision) || h.revision < 1 ||
      !(h.reason === null || (typeof h.reason === 'string' && h.reason.length <= 32)) ||
      !(h.at === null || (typeof h.at === 'string' && !Number.isNaN(Date.parse(h.at)))) ||
      !(h.assigned_user_id === null || uuid(h.assigned_user_id)) || typeof h.assigned_to_me !== 'boolean' ||
      !(h.overdue === undefined || typeof h.overdue === 'boolean')) throw new ApiError(502)
  return { state: h.state, revision: h.revision, reason: h.reason, at: h.at, assigned_user_id: h.assigned_user_id,
    assigned_to_me: h.assigned_to_me, ...(h.overdue !== undefined ? { overdue: h.overdue } : {}) }
}

function alerts(value: unknown): InboxAlert[] {
  if (!Array.isArray(value) || value.length > 150) throw new ApiError(502)
  return value.map((a: InboxAlert) => {
    if (!a || typeof a.key !== 'string' || a.key.length > 100 || !['waiting', 'overdue', 'message'].includes(a.kind) ||
        !uuid(a.conversation_id)) throw new ApiError(502)
    return { key: a.key, kind: a.kind, conversation_id: a.conversation_id }
  })
}

function preferences(value: unknown): AlertPreferences {
  const p = value as AlertPreferences
  if (!p || typeof p.browser !== 'boolean' || typeof p.sound !== 'boolean') throw new ApiError(502)
  return { browser: p.browser, sound: p.sound }
}

function item(value: unknown): InboxItem {
  return { ...conversationSummary(value), handoff: handoff((value as InboxItem)?.handoff) }
}

export class InboxApi {
  #prefix: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#prefix = `/organizations/${orgId}/inbox`
  }

  async summary(signal?: AbortSignal): Promise<InboxSummary> {
    const r = await this.session.request(`${this.#prefix}/summary`, 'GET', undefined, signal) as InboxSummary
    if (!r || !count(r.waiting) || !count(r.mine) || !(r.overdue === undefined || count(r.overdue))) throw new ApiError(502)
    return { waiting: r.waiting, mine: r.mine, overdue: r.overdue ?? 0, alerts: alerts(r.alerts ?? []) }
  }

  async preferences(signal?: AbortSignal) {
    return preferences(await this.session.request(`${this.#prefix}/preferences`, 'GET', undefined, signal))
  }
  async savePreferences(value: AlertPreferences) {
    return preferences(await this.session.request(`${this.#prefix}/preferences`, 'PUT', value))
  }

  async list(state: 'waiting_for_staff' | 'staff', signal?: AbortSignal): Promise<InboxItem[]> {
    const r = await this.session.request(`${this.#prefix}/conversations?state=${state}&page_size=50`, 'GET', undefined, signal) as
      { items?: unknown }
    if (!r || !Array.isArray(r.items) || r.items.length > 50) throw new ApiError(502)
    const items = r.items.map(item)
    if (items.some(i => i.handoff.state !== state) || new Set(items.map(i => i.id)).size !== items.length) throw new ApiError(502)
    return items
  }

  /** The whole conversation, oldest first. The server sends 100 messages at a time. With the messages it already `known`,
   * a refresh reads only the last 100 of them again (a visitor may have rated one) and what came after. */
  async detail(id: string, signal?: AbortSignal, known: HistoryMessage[] = []): Promise<InboxDetail> {
    if (!uuid(id)) throw new ApiError(400)
    const messages = known.slice(0, -100)
    for (;;) {
      const after = messages.at(-1)?.sequence ?? 0
      const r = await this.session.request(`${this.#prefix}/conversations/${id}?after=${after}`, 'GET', undefined, signal) as
        { messages?: unknown; has_more?: unknown }
      const base = item(r)
      if (base.id !== id || !Array.isArray(r.messages) || r.messages.length > 100 || typeof r.has_more !== 'boolean' ||
          (r.has_more && !r.messages.length)) throw new ApiError(502)
      messages.push(...r.messages.map(historyMessage))
      if (messages.some((m, i) => i > 0 && m.sequence <= messages[i - 1].sequence)) throw new ApiError(502)
      if (!r.has_more) return { ...base, messages }
    }
  }

  async #act(id: string, action: string, body: Record<string, unknown>): Promise<Handoff> {
    if (!uuid(id)) throw new ApiError(400)
    const r = await this.session.request(`${this.#prefix}/conversations/${id}/${action}`, 'POST', body) as { id?: unknown; handoff?: unknown }
    if (!r || r.id !== id) throw new ApiError(502)
    return handoff(r.handoff)
  }

  claim(id: string, revision: number) { return this.#act(id, 'claim', { expected_revision: revision }) }
  move(id: string, revision: number, state: 'waiting_for_staff' | 'bot' | 'closed') {
    return this.#act(id, 'state', { expected_revision: revision, state })
  }
  async assign(id: string, revision: number, userId: string | null) {
    if (userId !== null && !uuid(userId)) throw new ApiError(400)
    return this.#act(id, 'assign', { expected_revision: revision, user_id: userId })
  }
  async reply(id: string, revision: number, text: string) {
    const value = text.trim()
    if (!value || value.length > MAX_REPLY) throw new ApiError(422)
    return this.#act(id, 'reply', { expected_revision: revision, text: value })
  }
}
