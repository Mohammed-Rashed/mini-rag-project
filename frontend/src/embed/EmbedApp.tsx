import { useEffect, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import { embedCopy } from './embed-copy'
import type { EmbedLabels } from './embed-copy'
import { identityMessage, isInit, widgetIdFrom } from './handshake'
import { WidgetClient, WidgetError } from './widget-client'
import { solveBotCheck } from './turnstile'
import { AnswerFeedback } from './AnswerFeedback'
import type { StaffUpdate, WidgetConfig, WidgetReply } from './widget-client'

/** A visitor turn, or (EXT-03.B) a staff reply that arrived while the chat was with the support team. */
type Turn = { id: string; question: string; reply?: WidgetReply; failed?: boolean; staff?: string }
const POLL_MS = 5000
type Phase = 'waiting' | 'connecting' | 'checking' | 'ready' | 'unavailable' | 'ended'

function problem(error: unknown, t: EmbedLabels) {
  if (!(error instanceof WidgetError)) return t.failed
  if (error.status === 0) return t.offline
  if (error.code.startsWith('bot_check')) return t.botCheck
  if (error.code === 'session_limit_reached') return t.limit
  if (error.code === 'widget_daily_limit') return t.daily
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
  const lastStaff = useRef(0)
  const identityTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const client = useRef<WidgetClient | null>(null)
  const parentOrigin = useRef<string | null>(null)
  const list = useRef<HTMLOListElement>(null)
  const input = useRef<HTMLTextAreaElement>(null)
  const challenge = useRef<HTMLDivElement>(null)
  const locale = (config?.language ?? hinted) === 'ar' ? 'ar' : 'en'
  const t = embedCopy[locale]

  function requestIdentity() {
    // EXT-09.C: ask the verified parent page for a fresh signed assertion; without one the visitor stays anonymous.
    if (parentOrigin.current) window.parent.postMessage({ type: 'SANAD_IDENTITY_REQUEST', v: 1 }, parentOrigin.current)
  }

  async function identify(assertion: string) {
    const current = client.current
    if (!current?.active) return
    try {
      const seconds = await current.verify(assertion)
      if (client.current !== current) return
      setVerified(true)
      clearTimeout(identityTimer.current)
      // Ask again a minute before the proof ends, so a long conversation keeps its private answers.
      identityTimer.current = setTimeout(requestIdentity, Math.max(30, seconds - 60) * 1000)
    } catch {
      if (client.current === current) setVerified(false)
    }
  }

  async function signOut() {
    clearTimeout(identityTimer.current)
    setVerified(false)
    try { await client.current?.signOut() } catch { /* the proof also expires on its own */ }
  }

  async function start() {
    const origin = parentOrigin.current
    if (!origin || !widgetId.current) return
    client.current?.end()
    clearTimeout(identityTimer.current)
    setVerified(false)
    const next = new WidgetClient(widgetId.current, origin)
    client.current = next
    setPhase('connecting'); setTurns([]); setError(''); setHandoff('bot'); lastStaff.current = 0
    try {
      const value = await openChecked(next)
      if (client.current !== next) return
      setConfig(value); setPhase('ready')
      // Only non-sensitive presentation data goes to the verified parent origin.
      window.parent.postMessage({ type: 'SANAD_THEME', v: 1, primary_color: value.primary_color, position: value.position }, origin)
      if (value.customer_verification) requestIdentity()
      setTimeout(() => input.current?.focus(), 0)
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
      const identity = identityMessage(event, window.parent, parentOrigin.current)
      if (identity) { void (identity.type === 'SANAD_IDENTITY' ? identify(identity.assertion) : signOut()); return }
      if (started || !isInit(event, window.parent)) return
      started = true
      parentOrigin.current = event.origin
      void start()
    }
    window.addEventListener('message', onMessage)
    // Subscribe first, then announce. READY carries no data, so '*' is safe here only.
    window.parent.postMessage({ type: 'SANAD_READY', v: 1 }, '*')
    return () => { window.removeEventListener('message', onMessage); clearTimeout(identityTimer.current); client.current?.end() }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => { list.current?.lastElementChild?.scrollIntoView({ block: 'end' }) }, [turns, busy])

  useEffect(() => {
    // EXT-03.B: only while a person owns the chat, ask for their replies every few seconds.
    if (phase !== 'ready' || (handoff !== 'waiting_for_staff' && handoff !== 'staff')) return
    const current = client.current
    let stopped = false
    const timer = setInterval(async () => {
      if (!current?.active || stopped) return
      try {
        const update = await current.staffMessages(lastStaff.current)
        if (stopped || client.current !== current) return
        if (update.messages.length) {
          lastStaff.current = update.messages[update.messages.length - 1].sequence
          setTurns(rows => [...rows, ...update.messages.filter(m => !rows.some(r => r.id === m.id))
            .map(m => ({ id: m.id, question: '', staff: m.text }))])
        }
        setHandoff(update.handoff)
      } catch { /* the next tick retries; an ended session stops at the next send */ }
    }, POLL_MS)
    return () => { stopped = true; clearInterval(timer) }
  }, [phase, handoff])

  useEffect(() => {
    // Escape anywhere in the iframe (even with focus on its body) asks the parent to close.
    function onKey(event: globalThis.KeyboardEvent) { if (event.key === 'Escape') close() }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  function close() {
    if (parentOrigin.current) window.parent.postMessage({ type: 'SANAD_CLOSE', v: 1 }, parentOrigin.current)
  }

  async function ask(turn: Turn) {
    const current = client.current
    if (!current) return
    setBusy(true); setError('')
    setTurns(rows => rows.map(row => row.id === turn.id ? { ...row, failed: false } : row))
    try {
      const reply = await current.chat(turn.question, turn.id)
      setTurns(rows => rows.map(row => row.id === turn.id ? { ...row, reply } : row))
      if (reply.status === 'handed_off' || reply.status === 'with_staff' || reply.status === 'away') setHandoff(h => h === 'staff' ? h : 'waiting_for_staff')
    } catch (failure) {
      setTurns(rows => rows.map(row => row.id === turn.id ? { ...row, failed: true } : row))
      setError(problem(failure, t))
      if (failure instanceof WidgetError && (failure.status === 401 || failure.code === 'session_limit_reached')) setPhase('ended')
    } finally { setBusy(false) }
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
      <button type="button" className="embed-close" onClick={close} aria-label={t.close}>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg></button>
    </header>
    <main className="embed-body">
      {(phase === 'waiting' || phase === 'connecting') && <p className="embed-status" role="status">{t.connecting}</p>}
      {phase === 'checking' && <p className="embed-status" role="status">{t.checking}</p>}
      <div className="embed-challenge" ref={challenge} />
      {phase === 'unavailable' && <p className="embed-status" role="alert">{error || t.unavailable}</p>}
      {config && phase !== 'unavailable' && <ol className="embed-list" ref={list} aria-live="polite" aria-label={config.name}>
        {config.welcome_message && <li className="bubble bot" dir="auto">{config.welcome_message}</li>}
        {turns.map(turn => turn.staff !== undefined ? <li key={turn.id} className="bubble bot staff">
          <span className="embed-tag">{t.staff}</span><p dir="auto">{turn.staff}</p></li> : <li key={turn.id} className="embed-turn">
          <p className="bubble me" dir="auto"><span className="sr-only">{t.you}: </span>{turn.question}</p>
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
            <AnswerFeedback t={t} save={value => client.current!.rate(turn.reply!.message_id, value)} />}
        </li>)}
        {busy && <li className="bubble bot typing" role="status"><span className="sr-only">{t.typing}</span><i /><i /><i /></li>}
      </ol>}
      {error && phase !== 'unavailable' && <div className="embed-error" role="alert"><p>{error}</p>
        {phase === 'ready' && failed && <button type="button" disabled={busy} onClick={() => void ask(failed)}>{t.retry}</button>}
        {phase === 'ended' && <button type="button" onClick={() => void start()}>{t.newChat}</button>}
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
