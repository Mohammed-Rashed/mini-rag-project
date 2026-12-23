/* EXT-03.B: the staff queue. Who is waiting, who is with staff, and one conversation: take it over, reply, return it, close it, assign it. */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { AlertSettings } from './AlertSettings'
import { useMutation } from './data'
import { when } from './format'
import type { Locale } from './format'
import { InboxApi, MAX_REPLY } from './inbox-api'
import type { InboxDetail, InboxItem } from './inbox-api'
import { inboxCopy } from './inbox-copy'
import type { InboxLabels } from './inbox-copy'
import { InsightsApi } from './insights-api'
import type { Member } from './insights-api'
import { insightsCopy } from './insights-copy'
import { customerId } from './labels'
import { Link, navigate } from './router'
import { routePath } from './routes'
import type { StaffAlerts } from './staff-alerts'
import { SupportSettingsPanel } from './SupportSettingsPanel'
import { Transcript } from './Transcript'
import { BackLink, Empty, Icon, Loading, PageHead, useNewest } from './ui'

type Failure = (error: unknown) => void
const REFRESH_MS = 10000

function waited(item: InboxItem, now: number) {
  return item.handoff.at ? Math.max(0, Math.floor((now - Date.parse(item.handoff.at)) / 60000)) : null
}

function who(item: InboxItem, t: InboxLabels) {
  return item.actor_kind === 'VISITOR' ? t.visitor : `${t.customer} · ${customerId(item.actor_id)}`
}

function holder(item: InboxItem, members: Map<string, string>, t: InboxLabels) {
  const id = item.handoff.assigned_user_id
  if (!id) return t.nobody
  return item.handoff.assigned_to_me ? t.you : members.get(id) ?? t.someone
}

export function InboxWorkspace({ session, organization, openId, locale, onFailure, alerts }: {
  session: DashboardSession; organization: Organization; openId?: string; locale: Locale; onFailure: Failure; alerts: StaffAlerts }) {
  const t = inboxCopy[locale]
  const api = useMemo(() => new InboxApi(session, organization.id), [session, organization.id])
  const manager = organization.role === 'OWNER' || organization.role === 'ADMIN'
  const [tab, setTab] = useState<'waiting_for_staff' | 'staff'>('waiting_for_staff')
  const [items, setItems] = useState<InboxItem[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [members, setMembers] = useState<Member[]>([])
  const [tick, setTick] = useState(0)
  const [hoursOpen, setHoursOpen] = useState(false)
  const [alertsOpen, setAlertsOpen] = useState<boolean | null>(null)
  const failure = useRef(onFailure)
  failure.current = onFailure
  const now = Date.now()

  useEffect(() => {
    const controller = new AbortController()
    api.list(tab, controller.signal).then(value => { if (!controller.signal.aborted) { setItems(value); setFailed(false) } })
      .catch(error => { if (!controller.signal.aborted && !(error instanceof StaleSession)) { setFailed(true); failure.current(error) } })
    return () => controller.abort()
  }, [api, tab, tick])

  // The alert choices show by themselves until there is one that works; after that they are behind their button.
  const { preferences, permission } = alerts
  useEffect(() => {
    if (preferences) setAlertsOpen(open => open ?? !(preferences.sound || preferences.browser && permission === 'granted'))
  }, [preferences, permission])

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
  const to = (id?: string) => routePath(organization.slug, 'inbox', id)
  return <section className="inbox" aria-label={t.inbox}>
    <PageHead icon="inbox" title={t.inbox} intro={t.intro}>
      {preferences && <button aria-expanded={!!alertsOpen} onClick={() => setAlertsOpen(!alertsOpen)}><Icon name="bell" size={16} />{t.alertsTitle}</button>}
      {manager && <button aria-expanded={hoursOpen} onClick={() => setHoursOpen(!hoursOpen)}><Icon name="clock" size={16} />{t.hoursOpen}</button>}
    </PageHead>
    {alertsOpen && <AlertSettings alerts={alerts} t={t} />}
    {manager && hoursOpen && <SupportSettingsPanel session={session} orgId={organization.id} t={t} onFailure={onFailure}
      close={() => setHoursOpen(false)} />}
    <div className={`history-layout${openId ? ' has-detail' : ''}`}>
      <div className="history-list">
        <div className="segmented" role="tablist" aria-label={t.inbox}>
          {(['waiting_for_staff', 'staff'] as const).map(id => <button key={id} role="tab" aria-selected={tab === id}
            onClick={() => { if (tab !== id) { setTab(id); setItems(null); setFailed(false) } }}>{id === 'staff' ? t.mine : t.waiting}</button>)}</div>
        {failed && <p role="alert" className="alert">{t.failed}</p>}
        {items === null ? !failed && <Loading text={t.loading} /> : items.length === 0 ? <p className="muted empty-line"><Icon name="check" size={22} />{t.empty}</p> :
          <ul className="conversation-list">{items.map(item => { const { state, reason, at, overdue } = item.handoff
            return <li key={item.id}><Link className="conversation-row" to={to(item.id)} aria-current={openId === item.id ? 'true' : undefined}>
              <span className="row-top"><strong dir="auto">{who(item, t)}</strong>
                <span className={`channel channel-${item.channel}`}>{insightsCopy[locale][item.channel]}</span>
                {overdue && <span className="overdue-tag">{t.overdue}</span>}</span>
              {item.preview && <span className="preview" dir="auto">{item.preview}</span>}
              <span className="row-meta">{reason && t.reasons[reason] && <span className={reason.startsWith('topic:') ? 'reason-chip' : ''}>{t.reasons[reason]}</span>}
                {at && <span>{state === 'waiting_for_staff' ? t.waitingFor(waited(item, now)!) : when(at, locale)}</span>}
                {item.handoff.assigned_user_id && <span>{t.assign}: {holder(item, names, t)}</span>}</span>
            </Link></li> })}</ul>}
      </div>
      {openId ? <Conversation key={openId} api={api} id={openId} list={to()} locale={locale} t={t} manager={manager} members={members}
        names={names} onChange={() => setTick(v => v + 1)} onFailure={onFailure} /> :
        <div className="history-detail"><p className="muted empty-line"><Icon name="chats" size={22} />{t.choose}</p></div>}
    </div>
  </section>
}

function Conversation({ api, id, list, locale, t, manager, members, names, onChange, onFailure }: {
  api: InboxApi; id: string; list: string; locale: Locale; t: InboxLabels; manager: boolean; members: Member[]; names: Map<string, string>
  onChange: () => void; onFailure: Failure }) {
  const [detail, setDetail] = useState<InboxDetail | null>(null)
  const [problem, setProblem] = useState<'gone' | 'failed' | null>(null)
  const [draft, setDraft] = useState('')
  // Every change is read back before the next one: the buttons wait for the conversation as it is now.
  const [asked, setAsked] = useState(0), [read, setRead] = useState(0)
  const failure = useRef(onFailure), known = useRef<InboxDetail['messages']>([])
  failure.current = onFailure
  const newest = useNewest<HTMLOListElement>(detail?.messages.at(-1)?.id)
  const change = useMutation(error => {
    if (error instanceof ApiError && [404, 409].includes(error.status)) setAsked(v => v + 1)  // somebody else was faster
    onFailure(error)
  })
  const busy = change.busy || read !== asked

  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    async function load() {
      try {
        const value = await api.detail(id, controller.signal, known.current)
        if (controller.signal.aborted) return
        known.current = value.messages
        setDetail(value); setProblem(null)
      } catch (error) {
        if (controller.signal.aborted || error instanceof StaleSession) return
        setProblem(error instanceof ApiError && error.status === 404 ? 'gone' : 'failed'); failure.current(error)
      }
      setRead(asked)
      timer = setTimeout(load, REFRESH_MS)
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [api, id, asked])

  const act = (run: (revision: number) => Promise<unknown>, after: () => void = () => setAsked(v => v + 1)) => {
    if (detail && !busy) void change.run(() => run(detail.handoff.revision), () => { onChange(); after() }, '')
  }
  const finish = (state: 'bot' | 'closed') => act(revision => api.move(id, revision, state), () => navigate(list, true))  // on to the next one
  function send(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    event.currentTarget.querySelector('textarea')?.focus()  // the button waits while the reply is sent; typing goes on here
    const text = draft.trim()
    if (text) act(revision => api.reply(id, revision, text), () => { setDraft(''); setAsked(v => v + 1) })
  }

  const back = <BackLink to={list}>{t.back}</BackLink>
  if (problem === 'gone') return <div className="history-detail">{back}<Empty icon="inbox" title={t.gone}><p>{t.goneHint}</p></Empty></div>
  if (!detail) return <div className="history-detail">{back}{problem ? <p className="alert" role="alert">{t.failed}</p> : <Loading text={t.loading} />}</div>
  const { state, assigned_user_id: assigned, assigned_to_me: mine } = detail.handoff
  const withStaff = state === 'waiting_for_staff' || state === 'staff', delivered = detail.channel === 'widget' || detail.channel === 'whatsapp'
  const conflict = change.error instanceof ApiError && [404, 409].includes(change.error.status)
  return <article className="history-detail conversation" aria-label={who(detail, t)}>
    {back}
    <div className="conversation-head"><div><h2 dir="auto" title={who(detail, t)}>{who(detail, t)}</h2>
      <p className="muted small"><span className={`channel channel-${detail.channel}`}>{insightsCopy[locale][detail.channel]}</span> {detail.assistant_name}
        {withStaff && !manager && ` · ${t.assign}: ${holder(detail, names, t)}`}</p></div>
      {withStaff && manager && <label className="inline">{t.assign}<select value={assigned ?? ''} disabled={busy}
        onChange={e => act(revision => api.assign(id, revision, e.target.value || null))}>
        <option value="">{t.nobody}</option>
        {assigned && !names.has(assigned) && <option value={assigned}>{holder(detail, names, t)}</option>}
        {members.map(m => <option key={m.id} value={m.id}>{m.email}</option>)}</select></label>}
      {withStaff && <div className="row-actions">
        {!assigned && <button className="primary" disabled={busy} onClick={() => act(revision => api.claim(id, revision))}>{t.claim}</button>}
        {(mine || manager) && <>
          <button disabled={busy} onClick={() => finish('bot')}>{t.resume}</button>
          <button disabled={busy} onClick={() => finish('closed')}>{t.close}</button>
          {state === 'staff' && <button disabled={busy} onClick={() => act(revision => api.move(id, revision, 'waiting_for_staff'))}>{t.release}</button>}
        </>}
      </div>}
    </div>
    <Transcript messages={detail.messages} locale={locale} {...newest} />
    {(change.error != null || problem) && <p className="alert" role="alert">{conflict ? t.conflict : t.failed}</p>}
    {withStaff && delivered && (mine || !assigned) ? <form className="composer" onSubmit={send}>
      <label className="visually-hidden" htmlFor="inbox-reply">{t.replyLabel}</label>
      <textarea id="inbox-reply" rows={2} maxLength={MAX_REPLY} dir="auto" placeholder={t.replyLabel} value={draft} readOnly={busy}
        onChange={e => setDraft(e.target.value)} />
      <button className="primary" disabled={busy || !draft.trim()}>{t.reply}</button>
    </form> : <p className="muted small composer-note">{!withStaff ? t.states[state] : !delivered ? t.noReplies : t.taken}</p>}
  </article>
}
