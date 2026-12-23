/* MR-31: every conversation of the company, and what it used. The address says which conversation is open. */
import { useCallback, useMemo, useState } from 'react'
import type { ReactNode } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { AssistantApi } from './assistant-api'
import type { Assistant } from './assistant-api'
import { errorText, Pager, useCollection, useLoad, useMutation } from './data'
import { number, when } from './format'
import type { Locale } from './format'
import { InsightsApi, money, share, sinceFor } from './insights-api'
import type { Channel, ConversationDetail, ConversationSummary, DailyUsage, HistoryFilter, Member, UsageSummary } from './insights-api'
import { insightsCopy } from './insights-copy'
import { knowledgeCopy } from './knowledge-copy'
import { customerId } from './labels'
import { Link, navigate } from './router'
import { routePath } from './routes'
import { Transcript } from './Transcript'
import { BackLink, Empty, Icon, Loading, PageHead } from './ui'

type Failure = (error: unknown) => void
type Props = { session: DashboardSession; organization: Organization; locale: Locale; onFailure: Failure }
type Labels = typeof insightsCopy.en
const noPolling = () => false

export function actorLabel(item: ConversationSummary, members: Map<string, string>, me: string | undefined, t: Labels) {
  if (item.actor_kind === 'USER') return item.actor_id === me ? t.you : members.get(item.actor_id) ?? t.teamMember
  if (item.actor_kind === 'EXTERNAL') return `${t.customer} · ${customerId(item.actor_id)}`
  return t.visitor
}

export function ConversationsWorkspace({ session, organization, openId, locale, onFailure, me }: Props & { openId?: string; me: string }) {
  const t = insightsCopy[locale], k = knowledgeCopy[locale]
  const api = useMemo(() => new InsightsApi(session, organization.id), [session, organization.id])
  const assistantsApi = useMemo(() => new AssistantApi(session, organization.id), [session, organization.id])
  const [assistantId, setAssistantId] = useState('')
  const [channel, setChannel] = useState<Channel | ''>('')
  const [range, setRange] = useState<'day' | 'week' | 'month' | 'all'>('month')
  const [page, setPage] = useState(1)
  const assistants = useLoad(useCallback((signal: AbortSignal) => assistantsApi.list(1, signal), [assistantsApi]), onFailure)
  const members = useLoad(useCallback((signal: AbortSignal) => api.members(signal), [api]), () => undefined)
  const memberNames = useMemo(() => new Map((members.data ?? []).map((m: Member) => [m.id, m.email])), [members.data])
  // The time window is fixed when filters change, so paging stays stable.
  const filter = useMemo<HistoryFilter>(() => ({ assistantId: assistantId || undefined, channel: channel || undefined,
    since: sinceFor(range) }), [assistantId, channel, range])
  const read = useCallback((signal: AbortSignal) => api.conversations(page, filter, signal), [api, page, filter])
  const list = useCollection(read, noPolling, onFailure)
  const total = (list.data as { total?: number } | null)?.total ?? 0
  const to = (id?: string) => routePath(organization.slug, 'conversations', id)
  /** Another part of the list: the open conversation may not be in it. */
  const show = (page: number) => { setPage(page); if (openId) navigate(to(), true) }

  return <section className="insights" aria-label={t.conversations}>
    <PageHead icon="chats" title={t.conversations} intro={t.historyIntro}>
      <button disabled={list.loading} onClick={list.refresh}><Icon name="refresh" size={16} />{k.refresh}</button></PageHead>
    <div className="filters" role="group" aria-label={t.conversations}>
      <label>{t.assistant}<select value={assistantId} onChange={e => { setAssistantId(e.target.value); show(1) }}>
        <option value="">{t.allAssistants}</option>
        {(assistants.data?.items ?? []).map((a: Assistant) => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
      <label>{t.channel}<select value={channel} onChange={e => { setChannel(e.target.value as Channel | ''); show(1) }}>
        <option value="">{t.allChannels}</option><option value="dashboard">{t.dashboard}</option>
        <option value="api">{t.api}</option><option value="widget">{t.widget}</option><option value="whatsapp">{t.whatsapp}</option></select></label>
      <label>{t.period}<select value={range} onChange={e => { setRange(e.target.value as typeof range); show(1) }}>
        <option value="day">{t.day}</option><option value="week">{t.week}</option><option value="month">{t.month}</option>
        <option value="all">{t.all}</option></select></label>
    </div>
    <div className={`history-layout${openId ? ' has-detail' : ''}`}>
      <div className="history-list">
        {list.loading && <Loading text={k.loading} />}
        {list.error != null && <p role="alert" className="alert">{errorText(list.error, k)}</p>}
        {list.data && <>
          <p className="muted small">{number(total, locale)} {t.results}</p>
          {!list.data.items.length ? <p className="muted empty-line"><Icon name="chats" size={22} />{t.noConversations}</p> :
            <ul className="conversation-list">{list.data.items.map(item => <li key={item.id}>
              <Link className="conversation-row" to={to(item.id)} aria-current={openId === item.id ? 'true' : undefined}>
                <span className="row-top"><strong dir="auto">{actorLabel(item, memberNames, me, t)}</strong>
                  <span className={`channel channel-${item.channel}`}>{t[item.channel]}</span>
                  <time dateTime={item.updated_at}>{when(item.updated_at, locale)}</time></span>
                <span className="preview" dir="auto">{item.preview ?? t.none}</span>
                <span className="row-meta"><span dir="auto">{item.assistant_name}</span>
                  {item.source && <span dir="ltr">{item.source}</span>}
                  <span>{number(item.message_count, locale)} {t.messages}</span>
                  {item.failed_replies > 0 && <span className="badge badge-off">{number(item.failed_replies, locale)} {t.failed}</span>}</span>
              </Link></li>)}</ul>}
          <Pager page={page} pages={list.data.total_pages} change={show} t={k} disabled={list.loading} />
        </>}
      </div>
      <div className="history-detail">
        {openId ? <ConversationView key={openId} api={api} id={openId} locale={locale} t={t} onFailure={onFailure}
          actor={item => actorLabel(item, memberNames, me, t)} back={<BackLink to={to()}>{t.back}</BackLink>} /> :
          <p className="muted empty-line"><Icon name="chats" size={22} />{t.pick}</p>}
      </div>
    </div>
  </section>
}

export function ConversationView({ api, id, locale, t, onFailure, actor, back }: { api: InsightsApi; id: string; locale: Locale; t: Labels;
  onFailure: Failure; actor: (item: ConversationSummary) => string; back: ReactNode }) {
  const k = knowledgeCopy[locale]
  const first = useLoad(useCallback((signal: AbortSignal) => api.conversation(id, 0, signal), [api, id]), onFailure)
  const [extra, setExtra] = useState<ConversationDetail[]>([])
  const more = useMutation(onFailure)
  if (first.loading) return <>{back}<Loading text={k.loading} /></>
  if (!first.data) return <>{back}{first.error instanceof ApiError && first.error.status === 404 ? <Empty icon="chats" title={t.gone}><p>{t.goneHint}</p></Empty> :
    <p role="alert" className="alert">{errorText(first.error, k)}</p>}</>
  const c = first.data, pages = [c, ...extra], { next_after: next } = pages[pages.length - 1]
  return <article className="conversation" aria-label={t.conversations}>
    {back}
    <div className="conversation-head"><div><h2 dir="auto" title={actor(c)}>{actor(c)}</h2>
      <p className="muted small"><span className={`channel channel-${c.channel}`}>{t[c.channel]}</span> {c.assistant_name}
        {c.assistant_status === 'ARCHIVED' && <> <span className="badge">{t.archived}</span></>}
        {c.source && <> · {t.from} <span dir="ltr">{c.source}</span></>} · {when(c.created_at, locale)}</p></div></div>
    <Transcript messages={pages.flatMap(p => p.messages)} locale={locale} evidence />
    {more.error != null && <p role="alert" className="alert">{errorText(more.error, k)}</p>}
    {next !== null && <button disabled={more.busy} onClick={() => void more.run(signal => api.conversation(id, next, signal),
      value => setExtra(v => [...v, value]), '')}>{more.busy ? k.loading : t.loadMore}</button>}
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

  return <section className="insights" aria-label={t.usage}>
    <PageHead icon="chart" title={t.usage} intro={t.usageIntro}>
      <label className="inline">{t.window}<select value={days} onChange={e => setDays(Number(e.target.value))}>
        <option value={7}>{t.days7}</option><option value={30}>{t.days30}</option><option value={90}>{t.days90}</option></select></label>
      <button onClick={() => setRevision(v => v + 1)} disabled={state.loading}><Icon name="refresh" size={16} />{k.refresh}</button></PageHead>
    {state.loading && <Loading text={k.loading} />}
    {state.error != null && <p role="alert" className="alert">{errorText(state.error, k)}</p>}
    {data && <UsageBody data={data} t={t} locale={locale} />}
  </section>
}

/** One bar a day; the numbers show on the bar, in its title, and in the table of the usage page. */
export function DailyBars({ daily, locale, days }: { daily: DailyUsage[]; locale: Locale; /** A name under each bar. */ days?: string[] }) {
  const t = insightsCopy[locale], peak = Math.max(1, ...daily.map(d => d.operations))
  return <>
    <div className="bars" role="img" aria-label={`${t.daily}: ${daily.map((d, i) => `${days?.[i] ?? d.date} ${number(d.operations, locale)}`).join('، ')}`}>
      {daily.map(d => <div key={d.date} className="bar-slot" title={`${d.date}: ${number(d.operations, locale)} ${t.operations}`}>
        <div className="bar" style={{ blockSize: `${(d.operations / peak) * 100}%` }} />
        <span className="bar-tip" role="tooltip"><bdi>{d.date}</bdi><br />{number(d.operations, locale)} {t.operations}
          <br /><bdi>{money(d.estimated_cost_micro)}</bdi></span>
      </div>)}</div>
    <div className={`bar-axis${days ? ' bar-days' : ''}`} aria-hidden="true">{(days ?? [daily[0]?.date, daily[daily.length - 1]?.date]).map((name, i) => <span key={i}>{name}</span>)}</div>
  </>
}

function UsageBody({ data, t, locale }: { data: UsageSummary; t: Labels; locale: Locale }) {
  const p = data.policy, c = data.current_period
  const meters = p && c ? [
    { key: 'operations', label: t.operations, used: c.admitted_operations, limit: p.request_limit, show: (v: number) => number(v, locale) },
    { key: 'tokens', label: t.tokens, used: c.accounted_tokens_including_reservations, limit: p.token_limit, show: (v: number) => number(v, locale) },
    { key: 'cost', label: t.cost, used: c.estimated_cost_micro_including_reservations, limit: p.cost_limit_micro, show: money },
  ].map(m => ({ ...m, percent: share(m.used, m.limit) })) : []
  const alerts = meters.filter(m => level(m.percent) !== 'ok')
  return <>
    {!p && <p className="notice">{t.noPolicy}</p>}
    {p && !p.enabled && <p role="alert" className="alert">{t.disabled}</p>}
    {alerts.length > 0 && <div role="alert" className="usage-alerts">{alerts.map(m =>
      <p key={m.key} className={`status status-${level(m.percent)}`}><span aria-hidden="true">{STATUS_ICON[level(m.percent)]}</span>
        <b>{m.label}</b> {level(m.percent) === 'over' ? t.overAlert : t.nearAlert}</p>)}</div>}
    {c && p && <section className="card usage-period" aria-label={t.currentPeriod}>
      <h2>{t.currentPeriod}</h2>
      <p className="muted small">{when(c.period_start, locale)} – {t.endsAt} {when(c.period_end, locale)}
        {c.pending_operations > 0 && <> · {number(c.pending_operations, locale)} {t.pending}</>}</p>
      <div className="meters">{meters.map(m => { const l = level(m.percent); return <div key={m.key} className="meter">
        <div className="meter-head"><span>{m.label}</span>
          <span className={`status status-${l}`}><span aria-hidden="true">{STATUS_ICON[l]}</span> {t[l]}</span></div>
        <strong>{m.show(m.used)}</strong> <span className="muted small">{t.of} <bdi>{m.show(m.limit)}</bdi></span>
        <div className="meter-track" role="progressbar" aria-label={m.label} aria-valuemin={0} aria-valuemax={100}
          aria-valuenow={Math.min(100, m.percent ?? 0)} aria-valuetext={`${m.percent ?? 0}%`}>
          <div className={`meter-fill fill-${l}`} style={{ inlineSize: `${Math.min(100, m.percent ?? 0)}%` }} /></div>
      </div> })}</div>
      <p className="muted small">{t.reservedNote}{p.pricing_version && <> · {t.pricing}: <span dir="ltr">{p.pricing_version}</span></>}</p>
    </section>}
    <section className="card usage-daily" aria-label={t.daily}>
      <h2>{t.daily}</h2>
      <DailyBars daily={data.daily} locale={locale} />
      <details><summary>{t.table}</summary><div className="table-scroll"><table>
        <thead><tr><th scope="col">{t.date}</th><th scope="col">{t.operations}</th><th scope="col">{t.failedOps}</th>
          <th scope="col">{t.reported}</th><th scope="col">{t.accounted}</th><th scope="col">{t.cost}</th><th scope="col">{t.unreported}</th></tr></thead>
        <tbody>{[...data.daily].reverse().map(d => <tr key={d.date}><th scope="row" dir="ltr">{d.date}</th>
          <td>{number(d.operations, locale)}</td><td>{number(d.failed_operations, locale)}</td><td>{number(d.reported_tokens, locale)}</td>
          <td>{number(d.accounted_tokens, locale)}</td><td>{money(d.estimated_cost_micro)}</td><td>{number(d.unreported_calls, locale)}</td></tr>)}</tbody>
      </table></div></details>
      <p className="muted small">{t.tokenNote}</p>
    </section>
    <section className="card" aria-label={t.bySource}>
      <h2>{t.bySource}</h2>
      {!data.sources.length ? <p className="muted">{t.none}</p> : <div className="table-scroll"><table>
        <thead><tr><th scope="col">{t.source}</th><th scope="col">{t.operations}</th><th scope="col">{t.failedOps}</th>
          <th scope="col">{t.accounted}</th><th scope="col">{t.cost}</th></tr></thead>
        <tbody>{data.sources.map(s => <tr key={s.source}><th scope="row">{t.sourceNames[s.source] ?? s.source}</th>
          <td>{number(s.operations, locale)}</td><td>{number(s.failed_operations, locale)}</td>
          <td>{number(s.accounted_tokens, locale)}</td><td>{money(s.estimated_cost_micro)}</td></tr>)}</tbody></table></div>}
    </section>
  </>
}
