/* EXT-03.B: minimal staff queue — waiting / with staff lists, one conversation, claim, reply, resume, close, assign. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { InboxApi, MAX_REPLY } from './inbox-api'
import type { InboxDetail, InboxItem } from './inbox-api'
import { InsightsApi } from './insights-api'
import type { Member } from './insights-api'
import { inboxCopy } from './inbox-copy'
import type { InboxLabels } from './inbox-copy'
import { SupportSettingsPanel } from './SupportSettingsPanel'
import { AlertSettings } from './AlertSettings'
import { FeedbackView } from './message-feedback'
import type { StaffAlerts } from './staff-alerts'

type Locale = 'en' | 'ar'
type Props = { session: DashboardSession; organization: Organization; locale: Locale; onFailure: (error: unknown) => void
  alerts: StaffAlerts; /** Conversation opened from a notification. */ target: { id: string } | null }
const REFRESH_MS = 10000
const when = (value: string, locale: Locale) =>
  new Intl.DateTimeFormat(locale === 'ar' ? 'ar-EG' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))

function waited(item: InboxItem, now: number) {
  return item.handoff.at ? Math.max(0, Math.floor((now - Date.parse(item.handoff.at)) / 60000)) : null
}

function who(item: InboxItem, t: InboxLabels) {
  return item.actor_kind === 'VISITOR' ? t.visitor : `${t.customer} · ${item.actor_id}`
}

function holder(item: InboxItem, members: Map<string, string>, t: InboxLabels) {
  const id = item.handoff.assigned_user_id
  if (!id) return t.nobody
  return item.handoff.assigned_to_me ? t.you : members.get(id) ?? t.someone
}

export function InboxWorkspace({ session, organization, locale, onFailure, alerts, target }: Props) {
  const t = inboxCopy[locale]
  const api = useMemo(() => new InboxApi(session, organization.id), [session, organization.id])
  const manager = organization.role === 'OWNER' || organization.role === 'ADMIN'
  const [tab, setTab] = useState<'waiting_for_staff' | 'staff'>('waiting_for_staff')
  const [items, setItems] = useState<InboxItem[] | null>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [members, setMembers] = useState<Member[]>([])
  const [tick, setTick] = useState(0)
  const [hoursOpen, setHoursOpen] = useState(false)
  const failure = useRef(onFailure)
  failure.current = onFailure
  const now = Date.now()

  useEffect(() => { if (target) setOpenId(target.id) }, [target])

  useEffect(() => {
    const controller = new AbortController()
    api.list(tab, controller.signal).then(value => { if (!controller.signal.aborted) setItems(value) })
      .catch(error => { if (!controller.signal.aborted && !(error instanceof StaleSession)) { setItems([]); failure.current(error) } })
    return () => controller.abort()
  }, [api, tab, tick])

  useEffect(() => {
    const timer = setInterval(() => setTick(v => v + 1), REFRESH_MS)
    return () => clearInterval(timer)
  }, [])

  useEffect(() => {
    if (!manager) return
    const controller = new AbortController()
    new InsightsApi(session, organization.id).members(controller.signal)
      .then(value => { if (!controller.signal.aborted) setMembers(value.filter(m => ['OWNER', 'ADMIN', 'AGENT'].includes(m.role))) })
      .catch(() => { /* assignment falls back to "another team member" */ })
    return () => controller.abort()
  }, [manager, session, organization.id])

  const names = useMemo(() => new Map(members.map(m => [m.id, m.email])), [members])
  return <section className="inbox" aria-label={t.inbox}>
    <div className="section-heading"><div><h2>{t.inbox}</h2><p className="muted">{t.intro}</p></div>
      {manager && !hoursOpen && <button onClick={() => setHoursOpen(true)}>{t.hoursOpen}</button>}</div>
    <AlertSettings alerts={alerts} t={t} />
    {manager && hoursOpen && <SupportSettingsPanel session={session} orgId={organization.id} t={t} onFailure={onFailure}
      close={() => setHoursOpen(false)} />}
    <div className="history-layout inbox-layout">
      <div className="history-list inbox-list">
        <div className="segmented" role="tablist" aria-label={t.inbox}>
          {(['waiting_for_staff', 'staff'] as const).map(id => <button key={id} role="tab" aria-selected={tab === id}
            onClick={() => { setTab(id); setItems(null) }}>{id === 'staff' ? t.mine : t.waiting}</button>)}</div>
        {items === null ? <p role="status">{t.loading}</p> : items.length === 0 ? <p className="muted">{t.empty}</p> :
          <ul className="conversation-list">{items.map(item => <li key={item.id}>
            <button className="conversation-row" aria-current={openId === item.id ? 'true' : undefined} onClick={() => setOpenId(item.id)}>
              <span className="row-top"><span className={`channel channel-${item.channel}`}>{item.channel}</span>
                <span dir="auto">{who(item, t)}</span>
                {item.handoff.overdue && <span className="overdue-tag">{t.overdue}</span>}</span>
              {item.preview && <span className="preview" dir="auto">{item.preview}</span>}
              <span className="row-meta">{item.handoff.reason?.startsWith('topic:') ? <span className="reason-chip">{t.reasons[item.handoff.reason] ?? ''}</span>
                : t.reasons[item.handoff.reason ?? ''] ?? ''}{item.handoff.at && <> · {item.handoff.state === 'waiting_for_staff' && waited(item, now) !== null
                  ? t.waitingFor(waited(item, now)!) : when(item.handoff.at, locale)}</>}
                {' · '}{t.assign}: {holder(item, names, t)}</span>
            </button></li>)}</ul>}
      </div>
      {openId ? <Conversation key={openId} api={api} id={openId} locale={locale} t={t} manager={manager} members={members}
        names={names} onChange={() => setTick(v => v + 1)} onFailure={onFailure} close={() => setOpenId(null)} /> :
        <p className="muted inbox-empty">{t.choose}</p>}
    </div>
  </section>
}

function Conversation({ api, id, locale, t, manager, members, names, onChange, onFailure, close }: {
  api: InboxApi; id: string; locale: Locale; t: InboxLabels; manager: boolean; members: Member[]; names: Map<string, string>
  onChange: () => void; onFailure: (error: unknown) => void; close: () => void }) {
  const [detail, setDetail] = useState<InboxDetail | null>(null)
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [tick, setTick] = useState(0)
  const failure = useRef(onFailure)
  failure.current = onFailure

  const load = useCallback((signal?: AbortSignal) => api.detail(id, signal).then(value => {
    if (!signal?.aborted) setDetail(value)
  }), [api, id])

  useEffect(() => {
    const controller = new AbortController()
    load(controller.signal).catch(error => {
      if (!controller.signal.aborted && !(error instanceof StaleSession)) { setNotice(t.failed); failure.current(error) }
    })
    return () => controller.abort()
  }, [load, tick, t])

  useEffect(() => {
    const timer = setInterval(() => setTick(v => v + 1), REFRESH_MS)
    return () => clearInterval(timer)
  }, [])

  async function act(run: (revision: number) => Promise<unknown>, after?: () => void) {
    if (!detail || busy) return
    setBusy(true); setNotice('')
    try {
      await run(detail.handoff.revision)
      after?.()
      await load()
      onChange()
    } catch (error) {
      if (error instanceof StaleSession) return
      if (error instanceof ApiError && error.status === 409) { setNotice(t.conflict); await load().catch(() => undefined) }
      else if (error instanceof ApiError && error.status === 404) { onChange(); close() }
      else { setNotice(t.failed); onFailure(error) }
    } finally { setBusy(false) }
  }

  function send(event: FormEvent) {
    event.preventDefault()
    const text = draft.trim()
    if (text) void act(revision => api.reply(id, revision, text), () => setDraft(''))
  }

  if (!detail) return <div className="history-detail inbox-detail">{notice ? <p className="alert" role="alert">{notice}</p> : <p role="status">{t.loading}</p>}</div>
  const h = detail.handoff
  const withStaff = h.state === 'waiting_for_staff' || h.state === 'staff'
  const mine = h.assigned_to_me
  const canReply = withStaff && (mine || h.assigned_user_id === null) && (detail.channel === 'widget' || detail.channel === 'whatsapp')
  return <article className="history-detail inbox-detail" aria-label={who(detail, t)}>
    <header><button className="link-button back" onClick={close}>{t.back}</button>
      <h3 dir="auto">{who(detail, t)}</h3>
      <p className="muted small"><span className={`channel channel-${detail.channel}`}>{detail.channel}</span> · {detail.assistant_name}
        {' · '}{t.assign}: {holder(detail, names, t)}</p></header>
    {notice && <p className="alert" role="alert">{notice}</p>}
    <ol className="transcript">{detail.messages.map(m => <li key={m.id} className={`turn turn-${m.role}`}>
      <span className="turn-author">{m.role === 'user' ? t.customer : m.role === 'staff' ? t.staff : t.assistant}</span>
      <p dir="auto">{m.text}</p><FeedbackView value={m.feedback} locale={locale} /><time dateTime={m.created_at}>{when(m.created_at, locale)}</time></li>)}</ol>
    <div className="inbox-actions">
      {withStaff && !mine && h.assigned_user_id === null && <button className="primary" disabled={busy}
        onClick={() => void act(revision => api.claim(id, revision))}>{t.claim}</button>}
      {withStaff && (mine || manager) && <>
        <button disabled={busy} onClick={() => void act(revision => api.move(id, revision, 'bot'))}>{t.resume}</button>
        <button disabled={busy} onClick={() => void act(revision => api.move(id, revision, 'closed'))}>{t.close}</button>
        {h.state === 'staff' && <button disabled={busy} onClick={() => void act(revision => api.move(id, revision, 'waiting_for_staff'))}>{t.release}</button>}
      </>}
      {manager && withStaff && <label className="inline">{t.assign}
        <select value={h.assigned_user_id ?? ''} disabled={busy}
          onChange={e => void act(revision => api.assign(id, revision, e.target.value || null))}>
          <option value="">{t.nobody}</option>
          {members.map(m => <option key={m.id} value={m.id}>{m.email}</option>)}</select></label>}
    </div>
    {withStaff && (detail.channel === 'widget' || detail.channel === 'whatsapp') ? canReply && <form className="inbox-reply" onSubmit={send}>
      <label htmlFor="inbox-reply">{t.replyLabel}</label>
      <textarea id="inbox-reply" rows={3} maxLength={MAX_REPLY} dir="auto" value={draft} disabled={busy}
        onChange={e => setDraft(e.target.value)} />
      <button className="primary" disabled={busy || !draft.trim()}>{t.reply}</button>
    </form> : withStaff && <p className="muted small">{t.noReplies}</p>}
  </article>
}
