import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { StaleSession } from './session'
import { ToolEvidenceView } from './tool-evidence'
import { FeedbackView } from './message-feedback'
import type { DashboardSession, Organization } from './session'
import { AssistantApi } from './assistant-api'
import type { Assistant } from './assistant-api'
import { errorText, Pager, useCollection } from './KnowledgeWorkspace'
import { knowledgeCopy } from './knowledge-copy'
import { insightsCopy } from './insights-copy'
import { InsightsApi, money, share, sinceFor } from './insights-api'
import type { Channel, ConversationDetail, ConversationSummary, HistoryFilter, Member, UsageSummary } from './insights-api'

type Locale = 'en' | 'ar'
type Failure = (error: unknown) => void
type Props = { session: DashboardSession; organization: Organization; locale: Locale; onFailure: Failure }
type Labels = typeof insightsCopy.en
const noPolling = () => false

export function useLoad<T>(read: ((signal: AbortSignal) => Promise<T>) | null, onFailure: Failure) {
  const [state, setState] = useState<{ data: T | null; error: unknown; loading: boolean }>({ data: null, error: null, loading: true })
  const failure = useRef(onFailure)
  failure.current = onFailure
  useEffect(() => {
    if (!read) return
    const controller = new AbortController()
    setState({ data: null, error: null, loading: true })
    read(controller.signal).then(data => { if (!controller.signal.aborted) setState({ data, error: null, loading: false }) })
      .catch(error => {
        if (controller.signal.aborted || error instanceof StaleSession) return
        setState({ data: null, error, loading: false }); failure.current(error)
      })
    return () => controller.abort()
  }, [read])
  return state
}

export const when = (value: string, locale: Locale) =>
  new Intl.DateTimeFormat(locale === 'ar' ? 'ar-EG' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
export const number = (value: number, locale: Locale) => new Intl.NumberFormat(locale === 'ar' ? 'ar-EG' : 'en-US').format(value)

export function actorLabel(item: ConversationSummary, members: Map<string, string>, me: string | undefined, t: Labels) {
  if (item.actor_kind === 'USER') return item.actor_id === me ? t.you : members.get(item.actor_id) ?? t.teamMember
  if (item.actor_kind === 'EXTERNAL') return `${t.customer} · ${item.actor_id}`
  return t.visitor
}

export function ConversationsWorkspace({ session, organization, locale, onFailure, me }: Props & { me?: string }) {
  const t = insightsCopy[locale], k = knowledgeCopy[locale]
  const api = useMemo(() => new InsightsApi(session, organization.id), [session, organization.id])
  const assistantsApi = useMemo(() => new AssistantApi(session, organization.id), [session, organization.id])
  const [assistantId, setAssistantId] = useState('')
  const [channel, setChannel] = useState<Channel | ''>('')
  const [range, setRange] = useState<'day' | 'week' | 'month' | 'all'>('month')
  const [page, setPage] = useState(1)
  const [openId, setOpenId] = useState<string | null>(null)
  const assistants = useLoad(useCallback((signal: AbortSignal) => assistantsApi.list(1, signal), [assistantsApi]), onFailure)
  const members = useLoad(useCallback((signal: AbortSignal) => api.members(signal), [api]), () => undefined)
  const memberNames = useMemo(() => new Map((members.data ?? []).map((m: Member) => [m.id, m.email])), [members.data])
  // The time window is fixed when filters change, so paging stays stable.
  const filter = useMemo<HistoryFilter>(() => ({ assistantId: assistantId || undefined, channel: channel || undefined,
    since: sinceFor(range) }), [assistantId, channel, range])
  const read = useCallback((signal: AbortSignal) => api.conversations(page, filter, signal), [api, page, filter])
  const list = useCollection(read, noPolling, onFailure)
  const total = (list.data as { total?: number } | null)?.total ?? 0
  const change = (apply: () => void) => { apply(); setPage(1); setOpenId(null) }

  return <section className="insights" aria-label={t.conversations}>
    <div className="section-heading"><div><h2>{t.conversations}</h2><p className="muted">{t.historyIntro}</p></div></div>
    <div className="filters" role="group" aria-label={t.conversations}>
      <label>{t.assistant}<select value={assistantId} onChange={e => change(() => setAssistantId(e.target.value))}>
        <option value="">{t.allAssistants}</option>
        {(assistants.data?.items ?? []).map((a: Assistant) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
      <label>{t.channel}<select value={channel} onChange={e => change(() => setChannel(e.target.value as Channel | ''))}>
        <option value="">{t.allChannels}</option><option value="dashboard">{t.dashboard}</option>
        <option value="api">{t.api}</option><option value="widget">{t.widget}</option><option value="whatsapp">{t.whatsapp}</option></select></label>
      <label>{t.period}<select value={range} onChange={e => change(() => setRange(e.target.value as typeof range))}>
        <option value="day">{t.day}</option><option value="week">{t.week}</option><option value="month">{t.month}</option>
        <option value="all">{t.all}</option></select></label>
    </div>
    <div className={`history-layout${openId ? ' has-detail' : ''}`}>
      <div className="history-list">
        {list.loading && <p role="status">{k.loading}</p>}
        {list.error != null && <p role="alert" className="alert">{errorText(list.error, k)}<button onClick={list.refresh}>{k.refresh}</button></p>}
        {list.data && <>
          <p className="muted small">{number(total, locale)} {t.results}</p>
          {!list.data.items.length ? <p className="empty-line">{t.noConversations}</p> :
            <ul className="conversation-list">{list.data.items.map(item => <li key={item.id}>
              <button className="conversation-row" aria-current={openId === item.id ? 'true' : undefined} onClick={() => setOpenId(item.id)}>
                <span className="row-top"><span className={`channel channel-${item.channel}`}>{t[item.channel]}</span>
                  <strong>{item.assistant_name}</strong>
                  <time dateTime={item.updated_at}>{when(item.updated_at, locale)}</time></span>
                <span className="preview" dir="auto">{item.preview ?? t.none}</span>
                <span className="row-meta"><span dir="auto">{actorLabel(item, memberNames, me, t)}</span>
                  {item.source && <span dir="ltr">{item.source}</span>}
                  <span>{number(item.message_count, locale)} {t.messages}</span>
                  {item.failed_replies > 0 && <span className="badge badge-off">{number(item.failed_replies, locale)} {t.failed}</span>}</span>
              </button></li>)}</ul>}
          <Pager page={page} pages={list.data.total_pages} change={value => { setPage(value); setOpenId(null) }} t={k} disabled={list.loading} />
        </>}
      </div>
      <div className="history-detail">
        {openId ? <ConversationView key={openId} api={api} id={openId} locale={locale} t={t} onFailure={onFailure}
          actor={item => actorLabel(item, memberNames, me, t)} close={() => setOpenId(null)} /> :
          <p className="muted empty-line">{t.pick}</p>}
      </div>
    </div>
  </section>
}

export function ConversationView({ api, id, locale, t, onFailure, actor, close }: { api: InsightsApi; id: string; locale: Locale; t: Labels;
  onFailure: Failure; actor: (item: ConversationSummary) => string; close: () => void }) {
  const k = knowledgeCopy[locale]
  const first = useLoad(useCallback((signal: AbortSignal) => api.conversation(id, 0, signal), [api, id]), onFailure)
  const [extra, setExtra] = useState<ConversationDetail[]>([])
  const [more, setMore] = useState<{ busy: boolean; error: unknown }>({ busy: false, error: null })
  const lifetime = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])
  const pages = first.data ? [first.data, ...extra] : []
  const last = pages[pages.length - 1]
  async function loadMore() {
    const controller = lifetime.current
    if (!controller || controller.signal.aborted || !last?.has_more || last.next_after === null || more.busy) return
    setMore({ busy: true, error: null })
    try {
      const next = await api.conversation(id, last.next_after, controller.signal)
      if (!controller.signal.aborted) { setExtra(v => [...v, next]); setMore({ busy: false, error: null }) }
    } catch (error) {
      if (controller.signal.aborted || error instanceof StaleSession) return
      setMore({ busy: false, error }); onFailure(error)
    }
  }
  if (first.loading) return <p role="status">{k.loading}</p>
  if (!first.data) return <p role="alert" className="alert">{errorText(first.error, k)}</p>
  const c = first.data
  return <article className="conversation-detail" aria-label={t.conversations}>
    <header><button className="link-button back" onClick={close}>{t.back}</button>
      <h3>{c.assistant_name}{c.assistant_status === 'ARCHIVED' && <span className="badge">{t.archived}</span>}</h3>
      <p className="muted small"><span className={`channel channel-${c.channel}`}>{t[c.channel]}</span> · <span dir="auto">{actor(c)}</span>
        {c.source && <> · {t.from} <span dir="ltr">{c.source}</span></>} · {when(c.created_at, locale)}</p></header>
    <ol className="transcript">{pages.flatMap(p => p.messages).map(m => <li key={m.id} className={`turn turn-${m.role}`}>
      <span className="visually-hidden">{m.role === 'user' ? t.question : t.answer}</span>
      <p dir="auto">{m.text}</p>
      <ToolEvidenceView values={m.tool_results||[]} arabic={locale==='ar'}/>
      {m.status === 'FAILED' && m.role === 'assistant' && <span className="badge badge-off">{t.failedReply}</span>}
      {m.sources.length > 0 && <ul className="source-chips">{m.sources.map(s =>
        <li key={`${s.file_name}:${s.page}`} dir="auto">{s.file_name}{s.page ? ` · ${s.page}` : ''}</li>)}</ul>}
      <FeedbackView value={m.feedback} locale={locale} />
      <time dateTime={m.created_at}>{when(m.created_at, locale)}</time>
    </li>)}</ol>
    {more.error != null && <p role="alert" className="alert">{errorText(more.error, k)}</p>}
    {last?.has_more && <button disabled={more.busy} onClick={loadMore}>{more.busy ? k.loading : t.loadMore}</button>}
    <p className="muted small">{t.sourcesNote}</p>
  </article>
}

type Level = 'ok' | 'near' | 'over'
const level = (percent: number | null): Level => percent === null || percent < 80 ? 'ok' : percent < 100 ? 'near' : 'over'
const STATUS_ICON: Record<Level, string> = { ok: '✓', near: '!', over: '■' }

export function UsageWorkspace({ session, organization, locale, onFailure }: Props) {
  const t = insightsCopy[locale], k = knowledgeCopy[locale]
  const api = useMemo(() => new InsightsApi(session, organization.id), [session, organization.id])
  const [days, setDays] = useState(7)
  const [revision, setRevision] = useState(0)
  const read = useCallback((signal: AbortSignal) => api.usage(days, signal), [api, days, revision]) // eslint-disable-line react-hooks/exhaustive-deps
  const state = useLoad(read, onFailure)
  const data = state.data
  const lang = locale === 'ar' ? 'ar-EG' : 'en-US'

  return <section className="insights" aria-label={t.usage}>
    <div className="section-heading"><div><h2>{t.usage}</h2><p className="muted">{t.usageIntro}</p></div>
      <div className="filters"><label>{t.window}<select value={days} onChange={e => setDays(Number(e.target.value))}>
        <option value={7}>{t.days7}</option><option value={30}>{t.days30}</option><option value={90}>{t.days90}</option></select></label>
        <button onClick={() => setRevision(v => v + 1)} disabled={state.loading}>{k.refresh}</button></div></div>
    {state.loading && <p role="status">{k.loading}</p>}
    {state.error != null && <p role="alert" className="alert">{errorText(state.error, k)}</p>}
    {data && <UsageBody data={data} t={t} locale={locale} lang={lang} />}
  </section>
}

function UsageBody({ data, t, locale, lang }: { data: UsageSummary; t: Labels; locale: Locale; lang: string }) {
  const p = data.policy, c = data.current_period
  const meters = p && c ? [
    { key: 'operations', label: t.operations, used: c.admitted_operations, limit: p.request_limit, show: (v: number) => number(v, locale) },
    { key: 'tokens', label: t.tokens, used: c.accounted_tokens_including_reservations, limit: p.token_limit, show: (v: number) => number(v, locale) },
    { key: 'cost', label: t.cost, used: c.estimated_cost_micro_including_reservations, limit: p.cost_limit_micro, show: (v: number) => money(v, lang) },
  ].map(m => ({ ...m, percent: share(m.used, m.limit) })) : []
  const alerts = meters.filter(m => level(m.percent) !== 'ok')
  const peak = Math.max(1, ...data.daily.map(d => d.operations))
  return <>
    {!p && <p className="notice">{t.noPolicy}</p>}
    {p && !p.enabled && <p role="alert" className="alert">{t.disabled}</p>}
    {alerts.length > 0 && <div role="alert" className="usage-alerts">{alerts.map(m =>
      <p key={m.key} className={`status status-${level(m.percent)}`}><span aria-hidden="true">{STATUS_ICON[level(m.percent)]}</span>
        <b>{m.label}</b> {level(m.percent) === 'over' ? t.overAlert : t.nearAlert}</p>)}</div>}
    {c && p && <section className="card usage-period" aria-label={t.currentPeriod}>
      <h3>{t.currentPeriod}</h3>
      <p className="muted small">{when(c.period_start, locale)} – {t.endsAt} {when(c.period_end, locale)}
        {c.pending_operations > 0 && <> · {number(c.pending_operations, locale)} {t.pending}</>}</p>
      <div className="meters">{meters.map(m => { const l = level(m.percent); return <div key={m.key} className="meter">
        <div className="meter-head"><span>{m.label}</span>
          <span className={`status status-${l}`}><span aria-hidden="true">{STATUS_ICON[l]}</span> {t[l]}</span></div>
        <strong>{m.show(m.used)}</strong> <span className="muted small">{t.of} {m.show(m.limit)}</span>
        <div className="meter-track" role="progressbar" aria-label={m.label} aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={Math.min(100, m.percent ?? 0)} aria-valuetext={`${m.percent ?? 0}%`}>
          <div className={`meter-fill fill-${l}`} style={{ inlineSize: `${Math.min(100, m.percent ?? 0)}%` }} /></div>
      </div> })}</div>
      <p className="muted small">{t.reservedNote}{p.pricing_version && <> · {t.pricing}: <span dir="ltr">{p.pricing_version}</span></>}</p>
    </section>}
    <section className="card usage-daily" aria-label={t.daily}>
      <h3>{t.daily}</h3>
      <div className="bars" role="img" aria-label={t.daily}>{data.daily.map(d =>
        <div key={d.date} className="bar-slot" title={`${d.date}: ${number(d.operations, locale)} ${t.operations}`}>
          <div className="bar" style={{ blockSize: `${(d.operations / peak) * 100}%` }} />
          <span className="bar-tip" role="tooltip">{d.date}<br />{number(d.operations, locale)} {t.operations}
            <br />{money(d.estimated_cost_micro, lang)}</span>
        </div>)}</div>
      <div className="bar-axis" aria-hidden="true"><span>{data.daily[0]?.date}</span><span>{data.daily[data.daily.length - 1]?.date}</span></div>
      <details><summary>{t.table}</summary><div className="table-scroll"><table>
        <thead><tr><th scope="col">{t.date}</th><th scope="col">{t.operations}</th><th scope="col">{t.failedOps}</th>
          <th scope="col">{t.reported}</th><th scope="col">{t.accounted}</th><th scope="col">{t.cost}</th><th scope="col">{t.unreported}</th></tr></thead>
        <tbody>{[...data.daily].reverse().map(d => <tr key={d.date}><th scope="row" dir="ltr">{d.date}</th>
          <td>{number(d.operations, locale)}</td><td>{number(d.failed_operations, locale)}</td><td>{number(d.reported_tokens, locale)}</td>
          <td>{number(d.accounted_tokens, locale)}</td><td>{money(d.estimated_cost_micro, lang)}</td><td>{number(d.unreported_calls, locale)}</td></tr>)}</tbody>
      </table></div></details>
      <p className="muted small">{t.tokenNote}</p>
    </section>
    <section className="card" aria-label={t.bySource}>
      <h3>{t.bySource}</h3>
      {!data.sources.length ? <p className="muted">{t.none}</p> : <div className="table-scroll"><table>
        <thead><tr><th scope="col">{t.source}</th><th scope="col">{t.operations}</th><th scope="col">{t.failedOps}</th>
          <th scope="col">{t.accounted}</th><th scope="col">{t.cost}</th></tr></thead>
        <tbody>{data.sources.map(s => <tr key={s.source}><th scope="row">{t.sourceNames[s.source] ?? s.source}</th>
          <td>{number(s.operations, locale)}</td><td>{number(s.failed_operations, locale)}</td>
          <td>{number(s.accounted_tokens, locale)}</td><td>{money(s.estimated_cost_micro, lang)}</td></tr>)}</tbody></table></div>}
    </section>
  </>
}
