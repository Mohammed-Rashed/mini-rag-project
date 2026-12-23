import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import { embedCopy } from './embed-copy'
import type { EmbedLabels } from './embed-copy'
import { identityMessage, isEarlySignOut, isInit, widgetIdFrom } from './handshake'
import { WidgetClient, WidgetError } from './widget-client'
import { chatStore } from './session-store'
import type { ChatStore } from './session-store'
import { solveBotCheck } from './turnstile'
import { AnswerFeedback } from './AnswerFeedback'
import type { Rating, ResumedChat, SavedMessage, StaffUpdate, WidgetConfig, WidgetReply } from './widget-client'

/** A visitor turn, or (EXT-03.B) a staff reply that arrived while the chat was with the support team. */
type Turn = { id: string; question: string; reply?: WidgetReply; failed?: boolean; staff?: string; rating?: Rating['rating'] | null }
const POLL_MS = 5000
const IDENTITY_MS = 6000
/** retry: the chat of the previous page is still there but cannot continue right now (EXT-09.D). */
type Phase = 'waiting' | 'connecting' | 'checking' | 'ready' | 'unavailable' | 'ended' | 'retry'

/** EXT-09.D: the conversation as this tab showed it on the previous page. */
function turnsFrom(messages: SavedMessage[]): Turn[] {
  const rows: Turn[] = []
  for (const message of messages) {
    const last = rows[rows.length - 1]
    if (message.role === 'staff') rows.push({ id: message.id, question: '', staff: message.text })
    else if (message.role === 'user') rows.push({ id: message.id, question: message.text })
    else if (last && last.staff === undefined && !last.reply) { last.reply = message.reply; last.rating = message.rating }
    else rows.push({ id: message.id, question: '', reply: message.reply, rating: message.rating })
  }
  return rows
}

const put = (rows: Turn[], turn: Turn, id = turn.id) =>
  rows.some(row => row.id === id) ? rows.map(row => row.id === id ? turn : row) : [...rows, turn]

/** Show a reply once: a question sent again after a page change may already be on screen with this very answer. */
function withReply(rows: Turn[], turn: Turn, reply: WidgetReply): Turn[] {
  const shown = rows.some(row => row.id !== turn.id && (row.id === reply.message_id || row.reply?.message_id === reply.message_id))
  return shown ? rows.filter(row => row.id !== turn.id) : put(rows, { ...turn, reply, failed: false })
}

/**
 * Asking again keeps the message id while the answer may still exist or the question was never accepted. After any
 * other failure the server repeats that same failure for the id, so only a new id really asks again.
 */
const keepsId = (failure: unknown) => !(failure instanceof WidgetError) ||
  ['network_error', 'request_pending', 'rate_limited', 'concurrency_limited'].includes(failure.code)

function problem(error: unknown, t: EmbedLabels) {
  if (!(error instanceof WidgetError)) return t.failed
  if (error.status === 0) return t.offline
  if (error.code.startsWith('bot_check')) return t.botCheck
  if (error.code === 'session_limit_reached') return t.limit
  if (error.code === 'widget_daily_limit') return t.daily
  if (error.code === 'customer_verification_required' || error.code === 'verification_failed') return t.signIn
  if (error.status === 429 || error.status === 503) return t.busy
  if (error.status === 401) return t.ended
  return t.failed
}

export function EmbedApp() {
  const widgetId = useRef(widgetIdFrom(window.location.search))
  const hinted = new URLSearchParams(window.location.search).get('lang') === 'ar' ? 'ar' : 'en'
  const [config, setConfig] = useState<WidgetConfig | null>(null)
  const [phase, setPhase] = useState<Phase>('waiting')
  const [turns, setTurns] = useState<Turn[]>([])
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [verified, setVerified] = useState(false)
  const [handoff, setHandoff] = useState<StaffUpdate['handoff']>('bot')
  const [confirming, setConfirming] = useState(false)
  const lastStaff = useRef(0)
  const store = useRef<ChatStore | null>(null)
  const resuming = useRef(false)
  const asked = useRef<{ answer: Promise<string | null>; settle: (assertion: string | null) => void } | null>(null)
  const identityTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const client = useRef<WidgetClient | null>(null)
  const parentOrigin = useRef<string | null>(null)
  const body = useRef<HTMLElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const startAgain = useRef<HTMLButtonElement>(null)
  const challenge = useRef<HTMLDivElement>(null)
  const locale = (config?.language ?? hinted) === 'ar' ? 'ar' : 'en'
  const t = embedCopy[locale]

  /** Only presentation data and plain signals go to the page, and only to its verified origin. */
  function tell(message: { type: string } & Record<string, unknown>) {
    if (parentOrigin.current) window.parent.postMessage({ v: 1, ...message }, parentOrigin.current)
  }

  /** EXT-09.C: ask the page for a fresh signed assertion. Null: no customer is signed in there. */
  function askIdentity(): Promise<string | null> {
    if (!asked.current) {
      let settle!: (assertion: string | null) => void
      const answer = new Promise<string | null>(resolve => { settle = resolve })
      const timer = setTimeout(() => settle(null), IDENTITY_MS)
      void answer.then(() => { clearTimeout(timer); asked.current = null })
      asked.current = { answer, settle }
      tell({ type: 'SANAD_IDENTITY_REQUEST' })
    }
    return asked.current.answer
  }

  function proven(seconds: number | null) {
    setVerified(seconds !== null)
    clearTimeout(identityTimer.current)
    // Ask again a minute before the proof ends, so a long conversation keeps its private answers.
    if (seconds !== null) identityTimer.current = setTimeout(() => void askForCustomer(), Math.max(30, seconds - 60) * 1000)
  }

  /** Without an assertion the visitor stays (or becomes) anonymous. */
  async function askForCustomer() {
    const current = client.current
    const assertion = await askIdentity()
    if (client.current !== current) return
    if (assertion) await identify(assertion)
    else proven(null)
  }

  async function identify(assertion: string) {
    const current = client.current
    if (!current?.active) return
    try {
      const seconds = await current.verify(assertion)
      if (client.current === current) proven(seconds)
    } catch (failure) {
      if (client.current !== current) return
      // Another customer is signed in now: what is on screen belongs to the previous one.
      if (failure instanceof WidgetError && failure.code === 'customer_changed') { setDraft(''); startOver() }
      else proven(null)
    }
  }

  function signOut() {
    proven(null)
    asked.current?.settle(null)
    void client.current?.signOut().catch(() => { /* the proof also expires on its own */ })
    tell({ type: 'SANAD_SIGNED_OUT' })
    if (resuming.current) void start()  // the signed-out customer's chat was just being reopened
  }

  /** The visitor wants a new conversation; the current one ends for good. */
  function startOver() {
    void client.current?.finish().catch(() => { /* its key is gone from this tab, and it also ends on its own */ })
    void start()
  }

  /**
   * EXT-09.D: continue the chat this tab already had, or open a new one. auto: the page change opened the bubble
   * ('open') or only loaded it in the background ('waiting' for staff). That alone never replaces a chat with a new
   * one and never takes the focus; the visitor decides.
   */
  async function start(auto: string | null = null) {
    const origin = parentOrigin.current
    if (!origin || !widgetId.current) return
    client.current?.end()
    proven(null)
    const saved = store.current = chatStore(widgetId.current, origin)
    const earlier = saved.read()
    const next = new WidgetClient(widgetId.current, origin, undefined, { saved, identity: askIdentity,
      onResumed: chat => { if (client.current === next) { setHandoff(chat.handoff); proven(chat.verifiedFor) } } })
    client.current = next
    setPhase('connecting'); setTurns([]); setError(''); setBusy(false); setConfirming(false); setHandoff('bot'); lastStaff.current = 0
    let resumed: ResumedChat | null
    resuming.current = true
    try {
      resumed = await next.resume()
    } catch (failure) {
      if (client.current === next) { resuming.current = false; setPhase('retry'); setError(problem(failure, t)) }
      return
    }
    if (client.current !== next) return
    resuming.current = false
    if (!resumed && (auto === 'waiting' || (auto && earlier))) { setPhase('ended'); setError(t.ended); return }
    try {
      const value = resumed?.config ?? await openChecked(next)
      if (client.current !== next) return
      setConfig(value); setPhase('ready')
      tell({ type: 'SANAD_THEME', primary_color: value.primary_color, position: value.position })
      const pending = resumed && earlier?.pending
      let shown = false
      if (resumed) {
        const rows = turnsFrom(resumed.messages)
        shown = !!pending && rows[rows.length - 1]?.question === pending.text
        setTurns(pending && !shown ? [...rows, { id: pending.id, question: pending.text }] : rows)
        setHandoff(resumed.handoff); proven(resumed.verifiedFor)
        lastStaff.current = resumed.messages[resumed.messages.length - 1]?.sequence ?? 0
        if (resumed.messages.some(m => m.role === 'staff' && m.sequence > earlier!.seen)) tell({ type: 'SANAD_UNREAD' })
        saved.update({ seen: lastStaff.current })
      }
      if (!auto) setTimeout(() => input.current?.focus(), 0)
      if (pending) setBusy(true)
      const known = value.customer_verification && !resumed?.verifiedFor ? askForCustomer() : null
      if (pending) {
        // The page changed before the answer arrived. The same id returns that answer, or asks if it was never received.
        await known
        if (client.current === next) await ask({ id: pending.id, question: pending.text }, shown)
      }
    } catch (failure) {
      if (client.current !== next) return
      const blocked = failure instanceof WidgetError && [403, 404].includes(failure.status) && !failure.code.startsWith('bot_check')
      setPhase(blocked ? 'unavailable' : 'ended')
      setError(blocked ? t.unavailable : problem(failure, t))
    }
  }

  async function openChecked(next: WidgetClient) {
    try {
      return await next.open()
    } catch (failure) {
      // EXT-09.B: the widget asks for a bot check; solve it (usually invisibly) and retry once with the proof.
      if (!(failure instanceof WidgetError) || failure.code !== 'bot_check_required' || !failure.siteKey || !challenge.current) throw failure
      setPhase('checking')
      let token: string
      try { token = await solveBotCheck(challenge.current, failure.siteKey, widgetId.current!, hinted) }
      catch { throw new WidgetError(403, 'bot_check_failed') }
      if (client.current !== next) throw failure
      try {
        return await next.open(undefined, token)
      } catch (retry) {
        // A lost response: the same proof safely returns the same session instead of opening another one.
        if (retry instanceof WidgetError && retry.status === 0) return await next.open(undefined, token)
        throw retry
      }
    }
  }

  useEffect(() => {
    if (!widgetId.current || window.parent === window) { setPhase('unavailable'); return }
    let started = false
    function onMessage(event: MessageEvent) {
      const message = identityMessage(event, window.parent, parentOrigin.current)
      if (message?.type === 'SANAD_SIGN_OUT') { signOut(); return }
      if (message) {
        const assertion = message.type === 'SANAD_IDENTITY' ? message.assertion : null
        if (asked.current) asked.current.settle(assertion)
        else if (assertion) void identify(assertion)  // a slow page answered after we stopped waiting
        return
      }
      if (started) return
      if (isEarlySignOut(event, window.parent)) {
        chatStore(widgetId.current!, event.origin).clear()
        window.parent.postMessage({ type: 'SANAD_SIGNED_OUT', v: 1 }, event.origin)
        return
      }
      if (!isInit(event, window.parent)) return
      started = true
      parentOrigin.current = event.origin
      void start(new URLSearchParams(window.location.search).get('auto'))
    }
    window.addEventListener('message', onMessage)
    // Subscribe first, then announce. READY carries no data, so '*' is safe here only.
    window.parent.postMessage({ type: 'SANAD_READY', v: 1 }, '*')
    return () => { window.removeEventListener('message', onMessage); clearTimeout(identityTimer.current); client.current?.end() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  function newest() { if (body.current) body.current.scrollTop = body.current.scrollHeight }
  useEffect(newest, [turns, busy, error])
  useEffect(() => {
    // Nothing scrolls while the bubble is closed: show the newest message when it opens (or a phone keyboard resizes it).
    const watch = new ResizeObserver(newest)
    if (body.current) watch.observe(body.current)
    return () => watch.disconnect()
  }, [])

  const withStaff = handoff === 'waiting_for_staff' || handoff === 'staff'
  useEffect(() => {
    // EXT-09.D: on the next pages the loader keeps the bubble listening only while a person may still answer.
    if (phase === 'ready' || phase === 'ended' || phase === 'unavailable') tell({ type: 'SANAD_STATE', waiting: phase === 'ready' && withStaff })
  }, [phase, withStaff])

  useEffect(() => {
    // EXT-03.B: only while a person owns the chat, ask for their replies every few seconds.
    if (phase !== 'ready' || !withStaff) return
    const current = client.current
    let stopped = false
    async function poll() {
      if (!current || stopped || document.hidden) return  // a background tab asks nothing and catches up when it is shown
      try {
        const update = await current.staffMessages(lastStaff.current)
        if (stopped || client.current !== current) return
        if (update.messages.length) {
          lastStaff.current = update.messages[update.messages.length - 1].sequence
          setTurns(rows => [...rows, ...update.messages.filter(m => !rows.some(r => r.id === m.id))
            .map(m => ({ id: m.id, question: '', staff: m.text }))])
          store.current?.update({ seen: lastStaff.current })
          tell({ type: 'SANAD_UNREAD' })
        }
        setHandoff(update.handoff)
      } catch (failure) {
        // The next tick retries, except when the chat itself has ended.
        if (!stopped && client.current === current && failure instanceof WidgetError && failure.status === 401) { setPhase('ended'); setError(t.ended) }
      }
    }
    const timer = setInterval(() => void poll(), POLL_MS)
    const shown = () => void poll()
    document.addEventListener('visibilitychange', shown)
    return () => { stopped = true; clearInterval(timer); document.removeEventListener('visibilitychange', shown) }
  }, [phase, withStaff])

  useEffect(() => {
    // Escape anywhere in the iframe (even with focus on its body) asks the parent to close.
    function onKey(event: globalThis.KeyboardEvent) { if (event.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function close() { tell({ type: 'SANAD_CLOSE' }) }

  /** shown: a question of the previous page that the server already returned with the conversation. */
  async function ask(turn: Turn, shown = false) {
    const current = client.current
    if (!current) return
    setBusy(true); setError('')
    setTurns(rows => rows.map(row => row.id === turn.id ? { ...row, failed: false } : row))
    store.current?.update({ pending: { id: turn.id, text: turn.question } })  // the next page finishes it if this one is left
    try {
      const reply = await current.chat(turn.question, turn.id)
      if (client.current !== current) return
      store.current?.update({ pending: undefined })
      setTurns(rows => withReply(rows, turn, reply))
      if (reply.status === 'handed_off' || reply.status === 'with_staff' || reply.status === 'away') setHandoff(h => h === 'staff' ? h : 'waiting_for_staff')
    } catch (failure) {
      if (client.current !== current) return
      if (shown && failure instanceof WidgetError && failure.code === 'replay_context_changed') {
        // It was answered, but the customer's sign-in or the company's settings changed since: nothing to ask again.
        store.current?.update({ pending: undefined })
        return
      }
      const again = { ...turn, failed: true, id: keepsId(failure) ? turn.id : crypto.randomUUID() }
      store.current?.update({ pending: { id: again.id, text: again.question } })
      setTurns(rows => put(rows, again, turn.id))
      setError(problem(failure, t))
      if (failure instanceof WidgetError && (failure.status === 401 || failure.code === 'session_limit_reached')) setPhase('ended')
    } finally { if (client.current === current) setBusy(false) }
  }

  function send(event?: FormEvent) {
    event?.preventDefault()
    const question = draft.trim()
    if (!question || busy || phase !== 'ready' || turns.some(turn => turn.failed)) return
    // One id per message: retrying it replays the stored answer instead of charging again.
    const turn = { id: crypto.randomUUID(), question }
    setTurns(rows => [...rows, turn]); setDraft('')
    void ask(turn)
  }

  function keys(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); send() }
  }

  const failed = turns.find(turn => turn.failed)
  const color = config?.primary_color ?? '#0e7490'
  return <div className="embed" dir={locale === 'ar' ? 'rtl' : 'ltr'} lang={locale} style={{ ['--brand' as string]: color }}>
    <header className="embed-head">
      <span className="embed-avatar" aria-hidden="true">{(config?.name ?? 'S').slice(0, 1)}</span>
      <h1 dir="auto">{config?.name ?? '\u00a0'}</h1>
      {verified && <span className="embed-verified" role="status">{t.verified}</span>}
      {phase === 'ready' && turns.length > 0 && <button type="button" className="embed-new" ref={startAgain} aria-expanded={confirming}
        onClick={() => setConfirming(!confirming)} aria-label={t.newChat} title={t.newChat}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5H5v14h14v-7M17.5 3.5l3 3L12 15H9v-3z" /></svg></button>}
      <button type="button" className="embed-close" onClick={close} aria-label={t.close}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg></button>
    </header>
    {confirming && phase === 'ready' && <div className="embed-confirm" role="group" aria-label={t.newChat}
      onKeyDown={event => { if (event.key === 'Escape') { event.stopPropagation(); setConfirming(false); startAgain.current?.focus() } }}>
      <p>{t.newChatConfirm}</p>
      <button type="button" autoFocus onClick={startOver}>{t.newChatYes}</button>
      <button type="button" onClick={() => { setConfirming(false); startAgain.current?.focus() }}>{t.cancel}</button>
    </div>}
    <main className="embed-body" ref={body}>
      {(phase === 'waiting' || phase === 'connecting') && <p className="embed-status" role="status">{t.connecting}</p>}
      {phase === 'checking' && <p className="embed-status" role="status">{t.checking}</p>}
      <div className="embed-challenge" ref={challenge} />
      {phase === 'unavailable' && <p className="embed-status" role="alert">{error || t.unavailable}</p>}
      {config && phase !== 'unavailable' && <ol className="embed-list" aria-live="polite" aria-label={config.name}>
        {config.welcome_message && <li className="bubble bot" dir="auto">{config.welcome_message}</li>}
        {turns.map(turn => turn.staff !== undefined ? <li key={turn.id} className="bubble bot staff">
          <span className="embed-tag">{t.staff}</span><p dir="auto">{turn.staff}</p></li> : <li key={turn.id} className="embed-turn">
          {turn.question && <p className="bubble me" dir="auto"><span className="sr-only">{t.you}: </span>{turn.question}</p>}
          {turn.reply && <div className="bubble bot">
            <span className="sr-only">{t.assistant}: </span>
            {turn.reply.status === 'answer_not_found' && <span className="embed-tag">{t.notFound}</span>}
            {(turn.reply.status === 'handed_off' || turn.reply.status === 'with_staff' || turn.reply.status === 'away') && <span className="embed-tag">{t.withStaff}</span>}
            <p dir="auto">{turn.reply.answer}</p>
            {turn.reply.sources.length > 0 && <ul className="embed-sources" aria-label={t.sources}>
              {turn.reply.sources.map((s, i) => <li key={i} dir="auto">{s.document_name}{s.page !== null ? ` · ${t.page} ${s.page}` : ''}</li>)}
            </ul>}
          </div>}
          {(turn.reply?.status === 'answered' || turn.reply?.status === 'answer_not_found') && turn.reply.rateable && phase === 'ready' &&
            <AnswerFeedback t={t} initial={turn.rating} save={value => client.current!.rate(turn.reply!.message_id, value)} />}
        </li>)}
        {busy && <li className="bubble bot typing" role="status"><span className="sr-only">{t.typing}</span><i /><i /><i /></li>}
      </ol>}
      {error && phase !== 'unavailable' && <div className="embed-error" role="alert"><p>{error}</p>
        {phase === 'ready' && failed && <button type="button" disabled={busy} onClick={() => void ask(failed)}>{t.retry}</button>}
        {phase === 'retry' && <button type="button" onClick={() => void start()}>{t.retry}</button>}
        {(phase === 'ended' || phase === 'retry') && <button type="button" onClick={startOver}>{t.newChat}</button>}
      </div>}
    </main>
    {phase === 'ready' && <form className="embed-composer" onSubmit={send}>
      <label className="sr-only" htmlFor="embed-message">{t.placeholder}</label>
      <textarea id="embed-message" ref={input} rows={1} maxLength={1000} dir="auto" placeholder={t.placeholder} value={draft}
        disabled={!!failed} onChange={event => setDraft(event.target.value)} onKeyDown={keys} />
      <button className="embed-send" disabled={busy || !draft.trim() || !!failed} aria-label={t.send}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 12h14M13 6l6 6-6 6" /></svg></button>
    </form>}
    <footer className="embed-foot">{t.powered}</footer>
  </div>
}
