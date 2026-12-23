/*
 * Guest transport for the hosted widget iframe. The short-lived session token lives only in this object's memory.
 * EXT-09.D: a separate resume key stays in the iframe's sessionStorage (session-store.ts), so the next page in the
 * same tab continues the chat. No cookies, and nothing is ever sent to the parent page.
 */
import type { ChatStore } from './session-store'

export const WIDGET_ID = /^w_[A-Za-z0-9_-]{2,80}$/
const TOKEN = /^mr_ws_[A-Za-z0-9_-]{43}$/
const UUID = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i
const COLOR = /^#[0-9a-fA-F]{6}$/
/** Compact JWS (header.payload.signature); the server verifies everything else. */
export const ASSERTION = /^[A-Za-z0-9_-]{2,1024}\.[A-Za-z0-9_-]{2,2048}\.[A-Za-z0-9_-]{2,1024}$/

export type WidgetConfig = {
  name: string; welcome_message: string; primary_color: string; position: 'right' | 'left';
  language: string; citations: 'none' | 'title' | 'page'
  /** EXT-09.C: the page may hand over a signed assertion for its logged-in customer. */
  customer_verification: boolean
}
export type Source = { document_name: string; page: number | null }
export type WidgetReply = {
  conversation_id: string; message_id: string; status: 'answered' | 'answer_not_found' | 'handed_off' | 'with_staff' | 'away'; answer: string; sources: Source[]
  /** AQ-02: false under a greeting, which is not an answer. */
  rateable: boolean
}

/** EXT-03.B: a staff reply in this visitor's conversation. */
export type StaffMessage = { id: string; sequence: number; text: string }
export type StaffUpdate = { handoff: 'bot' | 'waiting_for_staff' | 'staff' | 'closed'; messages: StaffMessage[] }

/** EXT-09.D: the chat this tab had on an earlier page, as the visitor saw it. */
export type SavedMessage = { id: string; sequence: number; role: 'user' | 'assistant' | 'staff'; text: string
  reply?: WidgetReply; rating?: Rating['rating'] | null }
export type ResumedChat = { config: WidgetConfig; handoff: StaffUpdate['handoff']; messages: SavedMessage[]
  /** Seconds left of the signed-in customer's proof; null when nobody is signed in. */
  verifiedFor: number | null }

/** EXT-07.A: the visitor's rating of one answer; reason and comment only explain a down rating. */
export type FeedbackReason = 'wrong' | 'not_answered' | 'unclear' | 'other'
export type Rating = { rating: 'up' } | { rating: 'down'; reason?: FeedbackReason; comment?: string }

export class WidgetError extends Error {
  /** EXT-09.B: the public Turnstile site key, when the server asks for a bot check. */
  constructor(readonly status: number, readonly code: string, readonly siteKey?: string) { super(code) }
}
const SITE_KEY = /^[0-9A-Za-z_-]{1,100}$/
const HANDOFF = ['bot', 'waiting_for_staff', 'staff', 'closed']
/** An answer the previous page asked for may still be on its way: a little longer than the server's own deadline. */
const PENDING_MS = 100_000

type Transport = typeof fetch
type Options = {
  saved?: ChatStore
  /** A fresh signed assertion from the page, or null when no customer is signed in there. */
  identity?: () => Promise<string | null>
  /** The session had ended and was reopened behind the scenes (a sleeping phone, the same chat on a newer page). */
  onResumed?: (chat: ResumedChat) => void
}
type Send = { body?: unknown; credential?: string | null; signal?: AbortSignal; method?: string; keepalive?: boolean }
const text = (v: unknown, max: number, min = 0) => typeof v === 'string' && v.length >= min && v.length <= max

function config(value: unknown): WidgetConfig {
  const c = value as WidgetConfig
  if (!c || !text(c.name, 60, 1) || !text(c.welcome_message ?? '', 300) || !COLOR.test(c.primary_color ?? '') ||
      !['right', 'left'].includes(c.position) || !['none', 'title', 'page'].includes(c.citations) ||
      !(c.customer_verification === undefined || typeof c.customer_verification === 'boolean')) throw new WidgetError(502, 'bad_response')
  return { name: c.name, welcome_message: c.welcome_message ?? '', primary_color: c.primary_color, position: c.position,
    language: c.language === 'ar' ? 'ar' : 'en', citations: c.citations, customer_verification: c.customer_verification === true }
}

function reply(value: unknown): WidgetReply {
  const r = value as WidgetReply
  if (!r || !UUID.test(r.conversation_id) || !UUID.test(r.message_id) || !['answered', 'answer_not_found', 'handed_off', 'with_staff', 'away'].includes(r.status) ||
      !text(r.answer, 200000) || !Array.isArray(r.sources) || r.sources.length > 50) throw new WidgetError(502, 'bad_response')
  const sources = r.sources.map(s => {
    if (!s || !text(s.document_name, 255, 1) || !(s.page === undefined || s.page === null || (Number.isInteger(s.page) && s.page > 0)))
      throw new WidgetError(502, 'bad_response')
    return { document_name: s.document_name, page: s.page ?? null }
  })
  return { conversation_id: r.conversation_id, message_id: r.message_id, status: r.status, answer: r.answer, sources, rateable: r.rateable !== false }
}

function resumedChat(value: unknown): ResumedChat {
  const v = value as { config: unknown; handoff: StaffUpdate['handoff']; verified_for: number | null; conversation_id: string; messages: any[] }
  if (!v || !HANDOFF.includes(v.handoff) || !Array.isArray(v.messages) || v.messages.length > 100 ||
      !(v.verified_for === null || (Number.isInteger(v.verified_for) && v.verified_for > 0))) throw new WidgetError(502, 'bad_response')
  let last = 0
  const messages = v.messages.map((m): SavedMessage => {
    if (!m || !UUID.test(m.id) || !Number.isInteger(m.sequence) || m.sequence <= last || !['user', 'assistant', 'staff'].includes(m.role) ||
        !text(m.text, 200000)) throw new WidgetError(502, 'bad_response')
    last = m.sequence
    return { id: m.id, sequence: m.sequence, role: m.role, text: m.text, ...(m.role === 'assistant' ? {
      reply: reply({ ...m, conversation_id: v.conversation_id, message_id: m.id, answer: m.text }),
      rating: m.rating === 'up' || m.rating === 'down' ? m.rating : null } : {}) }
  })
  return { config: config(v.config), handoff: v.handoff, verifiedFor: v.verified_for, messages }
}

export class WidgetClient {
  #token: string | null = null
  #timer: ReturnType<typeof setTimeout> | undefined
  #renewing: Promise<boolean> | null = null
  #closed = false
  conversationId: string | null = null

  constructor(private widgetId: string, private parentOrigin: string, private transport: Transport = fetch.bind(globalThis),
              private options: Options = {}) {
    if (!WIDGET_ID.test(widgetId)) throw new WidgetError(400, 'invalid_widget')
  }

  async #post(path: string, { body, credential, signal, method = 'POST', keepalive }: Send = {}): Promise<unknown> {
    let response: Response
    try {
      response = await this.transport(`/api/v1/widget/${path}`, {
        method, credentials: 'omit', cache: 'no-store', signal, keepalive, body: body === undefined ? undefined : JSON.stringify(body),
        headers: { 'Content-Type': 'application/json', ...(credential ? { Authorization: `Bearer ${credential}` } : {}) },
      })
    } catch (error) {
      if (signal?.aborted) throw error
      throw new WidgetError(0, 'network_error')
    }
    let payload: any = null
    try { payload = await response.json() } catch { /* empty or invalid body */ }
    if (!response.ok) {
      const code = typeof payload?.error?.code === 'string' && /^[a-z_]{1,64}$/.test(payload.error.code) ? payload.error.code : 'unavailable'
      const siteKey = code === 'bot_check_required' ? response.headers.get('X-Bot-Check-Site-Key') ?? '' : ''
      throw new WidgetError(response.status, code, SITE_KEY.test(siteKey) ? siteKey : undefined)
    }
    return payload
  }

  #accept(value: unknown) {
    const v = value as { session_token?: unknown; expires_in?: unknown; conversation_id?: unknown }
    if (typeof v?.session_token !== 'string' || !TOKEN.test(v.session_token) || !Number.isInteger(v.expires_in) ||
        (v.expires_in as number) < 1 || (v.expires_in as number) > 86400 || typeof v.conversation_id !== 'string' ||
        !UUID.test(v.conversation_id)) throw new WidgetError(502, 'bad_response')
    if (this.#closed) throw new WidgetError(401, 'session_ended')  // the visitor moved on while this was on its way
    this.#token = v.session_token
    this.conversationId = v.conversation_id
    clearTimeout(this.#timer)
    // Renew a minute early; the server bounds total lifetime, after which renewal fails. If the server cannot be
    // reached now, the next message tries again.
    this.#timer = setTimeout(() => void this.refresh().catch(() => {}), Math.max(5, (v.expires_in as number) - 60) * 1000)
  }

  /** Start a new visitor session and conversation. */
  async open(signal?: AbortSignal, botToken?: string): Promise<WidgetConfig> {
    if (botToken !== undefined && !/^[\x21-\x7e]{1,2048}$/.test(botToken)) throw new WidgetError(403, 'bot_check_failed')
    const body = { widget_id: this.widgetId, parent_origin: this.parentOrigin, ...(botToken ? { bot_token: botToken } : {}) }
    const value = await this.#post('session', { body, signal }) as { config?: unknown; resume_key?: unknown }
    const parsed = config(value?.config)
    this.#accept(value)
    this.options.saved?.start(value.resume_key)
    return parsed
  }

  /**
   * EXT-09.D: continue the chat this tab had on an earlier page. Null: there is none any more. Throws when it cannot
   * continue right now (offline, busy, or the customer must sign in first); the chat is still there.
   */
  async resume(): Promise<ResumedChat | null> {
    const { saved, identity } = this.options
    const key = saved?.read()?.key
    if (!key) return null
    const ask = (assertion?: string) => this.#post('session/resume', { credential: key,
      body: { widget_id: this.widgetId, parent_origin: this.parentOrigin, ...(assertion ? { assertion } : {}) } })
    try {
      const value = await ask().catch(async error => {
        // A customer was signed in during this chat: it continues only for that customer, so the page says who it is.
        const assertion = error instanceof WidgetError && error.code === 'customer_verification_required' ? await identity?.() : null
        if (!assertion) throw error
        return ask(assertion)
      })
      const chat = resumedChat(value)
      this.#accept(value)
      return chat
    } catch (error) {
      if (!(error instanceof WidgetError) || !['invalid_session', 'session_expired', 'customer_changed'].includes(error.code)) throw error
      if (saved?.read()?.key === key) saved.clear()
      return null
    }
  }

  /** A working session token (concurrent callers share the attempt): renewed, or by reopening the saved chat. False when the chat ended. */
  refresh(): Promise<boolean> {
    if (this.#closed) return Promise.resolve(false)
    this.#renewing ??= this.#renew().finally(() => { this.#renewing = null })
    return this.#renewing
  }

  async #renew(): Promise<boolean> {
    if (this.#token) {
      try {
        this.#accept(await this.#post('session/refresh', { credential: this.#token }))
        return true
      } catch (error) {
        if (!(error instanceof WidgetError) || error.status !== 401) throw error
        this.#token = null
      }
    }
    const chat = await this.resume()
    if (chat) this.options.onResumed?.(chat)
    return chat !== null
  }

  /** Send with the session token; if it stopped working, get a new one and send once more. */
  async #send(path: string, options: Send = {}): Promise<unknown> {
    const send = () => this.#post(path, { ...options, credential: this.#token })
    if (!this.#token && !await this.refresh()) throw new WidgetError(401, 'session_ended')
    try {
      return await send()
    } catch (error) {
      if (!(error instanceof WidgetError) || error.status !== 401 || error.code === 'verification_failed') throw error
      if (!await this.refresh()) throw new WidgetError(401, 'session_ended')
      return await send()
    }
  }

  /** Send one message. Retrying with the same clientMessageId replays instead of re-running. */
  async chat(message: string, clientMessageId: string, signal?: AbortSignal): Promise<WidgetReply> {
    const body = { message: message.trim(), client_message_id: clientMessageId }
    if (!body.message || body.message.length > 1000 || !/^[A-Za-z0-9_.:-]{1,128}$/.test(clientMessageId)) throw new WidgetError(422, 'invalid_message')
    for (let waited = 0; ;) {
      try {
        return reply(await this.#send('chat', { body, signal }))
      } catch (error) {
        // The previous page already asked this and the answer is being written: wait for it instead of asking again.
        if (!(error instanceof WidgetError) || error.code !== 'request_pending' || waited >= PENDING_MS) throw error
        const pause = waited < 6000 ? 2000 : 5000
        await new Promise(done => setTimeout(done, pause))
        if (this.#closed) throw error
        waited += pause
      }
    }
  }

  /** EXT-07.A: save or change the rating of one answer in this conversation. Safe to repeat. */
  async rate(messageId: string, value: Rating, signal?: AbortSignal): Promise<void> {
    if (!UUID.test(messageId)) throw new WidgetError(422, 'invalid_request')
    await this.#send('feedback', { body: { message_id: messageId, ...value }, signal })
  }

  /** EXT-03.B: staff replies after `after` (a message sequence); polled only while the chat is with staff. */
  async staffMessages(after: number, signal?: AbortSignal): Promise<StaffUpdate> {
    if (!Number.isInteger(after) || after < 0) throw new WidgetError(400, 'invalid_request')
    const value = await this.#send(`messages?after=${after}`, { signal, method: 'GET' }) as StaffUpdate
    if (!value || !HANDOFF.includes(value.handoff) || !Array.isArray(value.messages) ||
        value.messages.length > 20) throw new WidgetError(502, 'bad_response')
    let last = after
    const messages = value.messages.map(m => {
      if (!m || !UUID.test(m.id) || !Number.isInteger(m.sequence) || m.sequence <= last || !text(m.text, 2000, 1))
        throw new WidgetError(502, 'bad_response')
      last = m.sequence
      return { id: m.id, sequence: m.sequence, text: m.text }
    })
    return { handoff: value.handoff, messages }
  }

  /** EXT-09.C: exchange the page's assertion; resolves to the proof lifetime in seconds. */
  async verify(assertion: string, signal?: AbortSignal): Promise<number> {
    if (!ASSERTION.test(assertion)) throw new WidgetError(422, 'verification_failed')
    const value = await this.#send('verification', { body: { assertion }, signal }) as { verified?: unknown; expires_in?: unknown }
    if (value?.verified !== true || !Number.isInteger(value.expires_in) || (value.expires_in as number) < 1 ||
        (value.expires_in as number) > 86400) throw new WidgetError(502, 'bad_response')
    return value.expires_in as number
  }

  /** The customer signed out on the page: end this conversation's proof, and no later page reopens it. */
  async signOut(): Promise<void> {
    this.options.saved?.clear()
    // keepalive: the page usually navigates away at this very moment.
    if (this.#token) await this.#post('verification/revoke', { credential: this.#token, keepalive: true })
  }

  /** EXT-09.D: the visitor starts over. The server ends this chat too, so nothing can reopen it. */
  async finish(): Promise<void> {
    const key = this.options.saved?.read()?.key
    this.options.saved?.clear()
    this.end()
    if (key) await this.#post('session/end', { credential: key, keepalive: true })
  }

  get active() { return this.#token !== null }

  end() {
    clearTimeout(this.#timer)
    this.#closed = true
    this.#token = null
  }
}
