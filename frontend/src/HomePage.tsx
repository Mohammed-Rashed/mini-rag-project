/* UX-01: the first page of a company. What needs attention now, and the setup steps still missing. Each part loads by
 * itself and stays away when it cannot: nothing here is needed to work on the other pages. */
import { useCallback, useMemo } from 'react'
import type { ReactNode } from 'react'
import { useLoad } from './data'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { AssistantApi } from './assistant-api'
import { number, numberLang, weekday, when } from './format'
import type { Locale } from './format'
import { homeCopy } from './home-copy'
import { InboxApi } from './inbox-api'
import { inboxCopy } from './inbox-copy'
import { InsightsApi, share } from './insights-api'
import { insightsCopy } from './insights-copy'
import { DailyBars } from './InsightsWorkspace'
import { IntegrationApi } from './integration-api'
import { KnowledgeApi } from './knowledge-api'
import { appCopy } from './app-copy'
import { percent, QuestionsReportApi, reportPeriod } from './questions-report-api'
import { Link } from './router'
import { routePath } from './routes'
import type { PageId } from './routes'
import type { StaffAlerts } from './staff-alerts'
import { Icon, LinkCard } from './ui'
import type { IconName } from './ui'
import { WhatsAppApi } from './whatsapp-api'
import { WidgetAdminApi } from './widget-admin-api'

type Props = { session: DashboardSession; organization: Organization; locale: Locale; onFailure: (error: unknown) => void }

export function HomePage({ alerts, ...props }: Props & { alerts: StaffAlerts }) {
  const { organization, locale } = props, { role } = organization, t = homeCopy[locale]
  const to = (page: PageId, id?: string) => routePath(organization.slug, page, id)
  const manager = role === 'OWNER' || role === 'ADMIN', staff = manager || role === 'AGENT'
  return <div className="home">
    <section className="hero"><div className="aurora" aria-hidden="true" />
      <p className="hero-hello">{t.greeting(new Date().getHours())}</p>
      <h1 dir="auto">{organization.name}</h1>
      <p>{staff ? alerts.summary && t.waitingLine(alerts.waiting) : role === 'EDITOR' ? t.editorLine : t.viewerLine}</p>
      <div className="hero-actions">
        {staff && <Link className="button bright" to={to('inbox')}><Icon name="inbox" />{t.openInbox}</Link>}
        {(manager || role === 'EDITOR') && <Link className="button" to={to('knowledge')}><Icon name="upload" />{t.addFiles}</Link>}
        {(manager || role === 'EDITOR') && <Link className="button" to={to('playground')}><Icon name="chat" />{t.tryIt}</Link>}
      </div>
    </section>
    {manager && <Setup {...props} />}
    {staff && <Attention {...props} alerts={alerts} manager={manager} />}
    {!staff && <section aria-label={t.shortcuts}><h2>{t.shortcuts}</h2><ul className="link-cards">
      {(['knowledge', 'assistants', 'playground'] as const).filter(page => page !== 'playground' || role === 'EDITOR').map(page =>
        <li key={page}><LinkCard to={to(page)} icon={page === 'knowledge' ? 'book' : page === 'assistants' ? 'bot' : 'chat'}
          title={appCopy[locale].pages[page]}>{t[page]}</LinkCard></li>)}</ul></section>}
  </div>
}

function Setup({ session, organization, locale, onFailure }: Props) {
  const t = homeCopy[locale], org = organization.id
  const steps = useLoad(useCallback(async (signal: AbortSignal) => {
    const [bases, assistants, tests, keys, numbers] = await Promise.all([
      new KnowledgeApi(session, org).knowledgeBases(1, signal), new AssistantApi(session, org).list(1, signal),
      new InsightsApi(session, org).conversations(1, { channel: 'dashboard' }, signal), new IntegrationApi(session, org).list(1, signal),
      new WhatsAppApi(session, org).list(signal).catch(error => {
        if (error instanceof ApiError && error.status === 503) return []  // this server has no WhatsApp
        throw error
      })])
    const published = assistants.items.filter(a => a.status === 'PUBLISHED')
    const connected = keys.items.some(key => key.revoked_at === null) || numbers.some(n => n.status === 'connected') ||
      (await Promise.all(published.map(a => new WidgetAdminApi(session, org).get(a.id, signal)))).some(widget => widget?.enabled)
    return [
      { key: 'files' as const, page: 'knowledge' as const, id: bases.items[0]?.id, done: bases.items.some(kb => kb.content_epoch > 0) },
      { key: 'assistant' as const, page: 'assistants' as const, id: assistants.items[0]?.id, done: published.length > 0 },
      { key: 'tryIt' as const, page: 'playground' as const, id: (published[0] ?? assistants.items[0])?.id, done: tests.total > 0 },
      { key: 'connect' as const, page: 'integrations' as const, id: undefined, done: connected },
    ]
  }, [session, org]), onFailure).data
  const done = steps?.filter(step => step.done).length
  if (!steps || done === undefined || done === steps.length) return null
  const next = steps.find(step => !step.done)
  return <section className="card setup" aria-label={t.setup}>
    <div className="section-heading"><h2>{t.setup}</h2><span className="muted small">{t.progress(done, steps.length)}</span></div>
    <div className="meter-track" aria-hidden="true"><div className="meter-fill" style={{ inlineSize: `${done / steps.length * 100}%` }} /></div>
    <ol>{steps.map((step, i) => { const [title, text] = t.steps[step.key]
      return <li key={step.key} className={step.done ? 'is-done' : step === next ? 'is-next' : ''}>
        <span className="step-mark">{step.done ? <><Icon name="check" size={16} /><span className="visually-hidden">{t.done}</span></> : i + 1}</span>
        <span><strong>{title}</strong><span className="muted">{text}</span></span>
        {!step.done && <Link className={`button${step === next ? ' primary' : ''}`} to={routePath(organization.slug, step.page, step.id)}
          aria-label={`${t.start}: ${title}`}>{t.start}</Link>}</li> })}</ol>
  </section>
}

function Attention({ session, organization, locale, onFailure, alerts, manager }: Props & { alerts: StaffAlerts; manager: boolean }) {
  const t = homeCopy[locale], inbox = inboxCopy[locale], u = insightsCopy[locale], org = organization.id
  const to = (page: PageId, id?: string) => routePath(organization.slug, page, id)
  const insights = useMemo(() => new InsightsApi(session, org), [session, org])
  const { waiting, summary } = alerts
  const queue = useLoad(useCallback((signal: AbortSignal) => new InboxApi(session, org).list('waiting_for_staff', signal),
    [session, org, waiting]), onFailure)  // eslint-disable-line react-hooks/exhaustive-deps -- read again when the count changes
  const report = useLoad(useMemo(() => manager ? (signal: AbortSignal) => new QuestionsReportApi(session, org).summary(reportPeriod(30), signal) : null,
    [manager, session, org]), onFailure)
  const usage = useLoad(useMemo(() => manager ? (signal: AbortSignal) => insights.usage(7, signal) : null, [manager, insights]), onFailure)
  const questions = report.data?.questions, policy = usage.data?.policy, now = usage.data?.current_period
  const nearest = policy && now ? [
    { name: u.operations, percent: share(now.admitted_operations, policy.request_limit) },
    { name: u.tokens, percent: share(now.accounted_tokens_including_reservations, policy.token_limit) },
    { name: u.cost, percent: share(now.estimated_cost_micro_including_reservations, policy.cost_limit_micro) },
  ].reduce((a, b) => (b.percent ?? 0) > (a.percent ?? 0) ? b : a) : null
  const n = (value: number) => number(value, locale)
  return <>
    <section aria-label={t.attention}><h2>{t.attention}</h2><ul className="tiles">
      <Tile to={to('inbox')} icon="clock" label={t.waiting} value={summary && n(summary.waiting)} tone={summary?.overdue ? 'bad' : waiting ? 'wait' : ''}>
        {summary && (summary.overdue ? t.late(summary.overdue) : t.none)}</Tile>
      {manager ? <>
        <Tile to={to('questions')} icon="question" label={t.asked} value={report.error != null ? undefined : questions ? n(questions.total) : null}>
          {questions?.answered_rate != null ? t.answered(percent(questions.answered_rate, numberLang[locale])!) : t.days30}</Tile>
        <Tile to={to('questions')} icon="alert" label={t.unanswered} value={report.error != null ? undefined : questions ? n(questions.not_found) : null}
          tone={questions?.not_found ? 'wait' : ''}>{questions && (questions.not_found ? t.writeAnswers : questions.recorded ? t.allAnswered : t.days30)}</Tile>
        <Tile to={to('usage')} icon="chart" label={t.usage} tone={(nearest?.percent ?? 0) >= 100 ? 'bad' : (nearest?.percent ?? 0) >= 80 ? 'wait' : ''}
          value={usage.error != null ? undefined : !usage.data ? null : nearest ? percent((nearest.percent ?? 0) / 100, numberLang[locale]) ?? undefined : undefined}>
          {usage.data && (nearest ? t.ofLimit(nearest.name) : t.noLimit)}</Tile>
      </> : <>
        <Tile to={to('inbox')} icon="alert" label={t.overdue} value={summary && n(summary.overdue)} tone={summary?.overdue ? 'bad' : ''} />
        <Tile to={to('inbox')} icon="chats" label={t.mine} value={summary && n(summary.mine)} />
      </>}
    </ul></section>
    <div className="home-columns">
      {queue.error == null && <section className="card" aria-label={t.waitingNow}>
        <div className="section-heading"><h2>{t.waitingNow}</h2><Link to={to('inbox')}>{t.seeAll}</Link></div>
        {queue.data && (!queue.data.length ? <p className="muted all-clear"><Icon name="check" />{t.nobody}</p> :
          <ul className="conversation-list">{queue.data.slice(0, 4).map(item => <li key={item.id}>
            <Link className="conversation-row" to={to('inbox', item.id)}>
              <span className="row-top"><span className={`channel channel-${item.channel}`}>{u[item.channel]}</span>
                <span className="preview" dir="auto">{item.preview}</span>
                {item.handoff.overdue && <span className="overdue-tag">{inbox.overdue}</span>}</span>
              <span className="row-meta">{inbox.reasons[item.handoff.reason ?? ''] ?? ''}{item.handoff.at && <time dateTime={item.handoff.at}>{when(item.handoff.at, locale)}</time>}</span>
            </Link></li>)}</ul>)}
      </section>}
      {manager && usage.data && <section className="card" aria-label={t.activity}>
        <div className="section-heading"><h2>{t.activity}</h2><Link to={to('usage')}>{t.details}</Link></div>
        <DailyBars daily={usage.data.daily} locale={locale} days={usage.data.daily.map(d => weekday(d.date, locale))} /></section>}
    </div>
  </>
}

/** `value` is null while it loads, and undefined when there is none to show. */
function Tile({ to, icon, label, value, tone = '', children }: { to: string; icon: IconName; label: string; value: string | null | undefined;
  tone?: string; children?: ReactNode }) {
  return <li><Link className={`card tile${tone && ` tile-${tone}`}`} to={to}><Icon name={icon} size={20} />
    <span>{label}</span><strong className={value === null ? 'is-loading' : ''}>{value === undefined ? '—' : value}</strong><small className="muted">{children}</small></Link></li>
}
