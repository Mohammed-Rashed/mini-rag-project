/* EXT-07.B: what customers asked and how it went (owners and admins). Every share shows what it is a share of.
 * A conversation opens over the report, at its own address. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { MouseEvent, ReactNode } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { AnswerForm } from './AnswerForm'
import { AssistantApi } from './assistant-api'
import { number, numberLang, when } from './format'
import type { Locale } from './format'
import { InsightsApi } from './insights-api'
import { actorLabel, ConversationView } from './InsightsWorkspace'
import { insightsCopy } from './insights-copy'
import { inboxCopy } from './inbox-copy'
import { KnowledgeApi } from './knowledge-api'
import type { AnswerText } from './knowledge-api'
import { knowledgeCopy } from './knowledge-copy'
import { errorText, Pager, useLoad, useMutation } from './data'
import { feedbackReasons } from './message-feedback'
import { percent, QuestionsReportApi, reportPeriod } from './questions-report-api'
import type { QuestionsSummary, ReportPeriod, UnansweredQuestion } from './questions-report-api'
import { questionsReportCopy } from './questions-report-copy'
import { Link } from './router'
import { routePath } from './routes'
import { BackLink, Empty, Icon, Loading, PageHead } from './ui'
import { writtenAnswerCopy } from './written-answer-copy'

type Failure = (error: unknown) => void
/** The link to a conversation, which remembers where in the report it was. */
type Open = (id: string) => { to: string; onClick: (event: MouseEvent<HTMLElement>) => void }
type ListProps = { api: QuestionsReportApi; knowledge: KnowledgeApi; period: ReportPeriod; locale: Locale; onFailure: Failure; open: Open }

export function QuestionsReport({ session, organization, openId, locale, onFailure }: {
  session: DashboardSession; organization: Organization; openId?: string; locale: Locale; onFailure: Failure }) {
  const t = questionsReportCopy[locale], k = knowledgeCopy[locale], i = insightsCopy[locale]
  const api = useMemo(() => new QuestionsReportApi(session, organization.id), [session, organization.id])
  const knowledge = useMemo(() => new KnowledgeApi(session, organization.id), [session, organization.id])
  const history = useMemo(() => new InsightsApi(session, organization.id), [session, organization.id])
  const assistantsApi = useMemo(() => new AssistantApi(session, organization.id), [session, organization.id])
  const [filter, setFilter] = useState({ assistantId: '', days: 30, revision: 0 })
  const opener = useRef<HTMLElement | null>(null), panel = useRef<HTMLDivElement | null>(null)
  const assistants = useLoad(useCallback((signal: AbortSignal) => assistantsApi.list(1, signal), [assistantsApi]), onFailure)
  const period = useMemo(() => reportPeriod(filter.days, filter.assistantId || undefined), [filter])
  const summary = useLoad(useCallback(async (signal: AbortSignal) => {
    const data = await api.summary(period, signal)
    return { data, period: { ...period, since: data.since, until: data.until } }  // one period for every section and page
  }, [api, period]), onFailure)
  // The report stays mounted behind an open conversation, so closing it returns to the same page and place.
  useEffect(() => { (openId ? panel : opener).current?.focus() }, [openId])
  const open: Open = id => ({ to: routePath(organization.slug, 'questions', id), onClick: event => { opener.current = event.currentTarget } })

  return <>
    <section className="insights" aria-label={t.title} hidden={!!openId}>
      <PageHead icon="question" title={t.title} intro={t.intro}>
        <button disabled={summary.loading} onClick={() => setFilter({ ...filter, revision: filter.revision + 1 })}><Icon name="refresh" size={16} />{k.refresh}</button>
      </PageHead>
      <div className="filters" role="group" aria-label={t.title}>
        <label>{i.assistant}<select value={filter.assistantId} onChange={e => setFilter({ ...filter, assistantId: e.target.value })}>
          <option value="">{i.allAssistants}</option>
          {(assistants.data?.items ?? []).map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
        <label>{i.period}<select value={filter.days} onChange={e => setFilter({ ...filter, days: Number(e.target.value) })}>
          <option value={7}>{i.days7}</option><option value={30}>{i.days30}</option><option value={90}>{i.days90}</option></select></label>
      </div>
      {summary.loading && <Loading text={k.loading} />}
      {summary.error != null && <Problem error={summary.error} locale={locale} />}
      {summary.data && (summary.data.data.questions.total === 0 ? <Empty icon="question" title={t.noData}><p>{t.noQuestions}</p></Empty> :
        <Report key={summary.data.period.until} data={summary.data.data} api={api} knowledge={knowledge} period={summary.data.period} locale={locale}
          onFailure={onFailure} open={open} toKnowledge={routePath(organization.slug, 'knowledge')} />)}
    </section>
    {openId && <section className="insights" aria-label={i.conversations}>
      <div className="history-detail report-conversation" ref={panel} tabIndex={-1}>
        <ConversationView key={openId} api={history} id={openId} locale={locale} t={i} onFailure={onFailure} actor={item => actorLabel(item, new Map(), undefined, i)}
          back={<BackLink to={routePath(organization.slug, 'questions')}>{t.back}</BackLink>} /></div>
    </section>}
  </>
}

function Problem({ error, locale }: { error: unknown; locale: Locale }) {
  const slow = error instanceof ApiError && error.code === 'report_timeout'
  return <p role="alert" className="alert">{slow ? questionsReportCopy[locale].slow : errorText(error, knowledgeCopy[locale])}</p>
}

function Report({ data, toKnowledge, ...list }: ListProps & { data: QuestionsSummary; toKnowledge: string }) {
  const { locale } = list
  const t = questionsReportCopy[locale]
  const { questions: q, feedback: f, handoffs: h } = data
  const n = (value: number) => number(value, locale), p = (value: number | null) => percent(value, numberLang[locale])
  const rated = f.up + f.down
  const ofQuestions = (part: number) => q.recorded > 0 && t.ofQuestions(n(part), n(q.recorded), q.recorded)
  return <>
    <p className="muted small">{when(data.since, locale)} – {when(data.until, locale)}</p>
    <dl className="report-tiles">
      <Tile label={t.asked} value={n(q.total)} empty={t.noData}>{q.unknown > 0 && t.older(n(q.unknown))}</Tile>
      <Tile label={t.answered} value={p(q.answered_rate)} empty={t.noData}>{ofQuestions(q.answered + q.tool)}
        {q.tool > 0 && <><br />{t.fromTools(n(q.tool))}</>}</Tile>
      <Tile label={t.notFound} value={p(q.not_found_rate)} empty={t.noData}>{ofQuestions(q.not_found)}</Tile>
      <Tile label={t.straight} value={p(q.handoff_rate)} empty={t.noData}>{ofQuestions(q.handoff)}</Tile>
      <Tile label={t.rated} value={p(f.rate)} empty={t.noData}>{f.answers > 0 && t.ofAnswers(n(rated), n(f.answers), f.answers)}
        {rated > 0 && <span className="ratings"><span><span aria-hidden="true">👍</span><span className="visually-hidden">{t.up}</span> {n(f.up)}</span>
          <span><span aria-hidden="true">👎</span><span className="visually-hidden">{t.down}</span> {n(f.down)}</span></span>}</Tile>
    </dl>

    <section className="card" aria-label={t.unanswered}>
      <div className="section-heading"><h2>{t.unanswered}</h2><Link className="button" to={toKnowledge}><Icon name="book" size={16} />{t.openKnowledge}</Link></div>
      {q.recorded === 0 ? <p className="muted">{t.noData}</p> : q.not_found === 0 ? <p className="muted">{t.noUnanswered}</p> : <>
        <p className="muted small">{ofQuestions(q.not_found)} ({p(q.not_found_rate)})</p>
        <p className="notice">{t.hint}</p>
        <Unanswered {...list} /></>}
    </section>

    <section className="card" aria-label={t.negative}>
      <h2>{t.negative}</h2>
      {rated === 0 ? <p className="muted">{f.answers === 0 ? t.noData : t.noRatings}</p> : f.down === 0 ? <p className="muted">{t.noNegative}</p> : <>
        <p className="muted small">{t.ofRatings(n(f.down), n(rated), rated)} ({p(f.down / rated)})</p>
        <Breakdown label={t.reasons} total={f.down} locale={locale} rows={f.reasons.map(r => ({ key: r.reason ?? 'none', count: r.count,
          name: r.reason ? feedbackReasons[locale][r.reason] : t.reasonNone }))} />
        <Negative {...list} /></>}
    </section>

    <section className="card" aria-label={t.handoffs}>
      <h2>{t.handoffs}</h2>
      {h.total === 0 ? <p className="muted">{t.noHandoffs}</p> : <>
        <p className="muted small">{t.moved(h.total, n(h.total), n(q.total), q.total)}</p>
        <Breakdown label={t.handoffs} total={h.total} locale={locale} rows={h.reasons.map(r => ({ key: r.reason, count: r.count,
          name: inboxCopy[locale].reasons[r.reason] ?? r.reason }))} /></>}
    </section>

    <details><summary>{t.how}</summary><ul className="muted small">{t.rules.map(rule => <li key={rule}>{rule}</li>)}</ul></details>
  </>
}

function Tile({ label, value, empty, children }: { label: string; value: string | null; empty: string; children?: ReactNode }) {
  return <div className="report-tile"><dt>{label}</dt>
    <dd>{value === null ? <strong className="no-data">{empty}</strong> : <strong>{value}</strong>}<span className="muted small">{children}</span></dd></div>
}

function Breakdown({ label, rows, total, locale }: { label: string; rows: { key: string; name: string; count: number }[]; total: number; locale: Locale }) {
  return <ul className="breakdown" aria-label={label}>{rows.map(row => <li key={row.key}>
    <span>{row.name}</span>
    <div className="meter-track" aria-hidden="true"><div className="meter-fill" style={{ inlineSize: `${row.count / total * 100}%` }} /></div>
    <span className="breakdown-value"><strong>{number(row.count, locale)}</strong> <span className="muted small">{percent(row.count / total, numberLang[locale])}</span></span>
  </li>)}</ul>
}

function Unanswered({ api, knowledge, period, locale, onFailure, open }: ListProps) {
  const t = questionsReportCopy[locale], k = knowledgeCopy[locale], i = insightsCopy[locale]
  const [page, setPage] = useState(1)
  const list = useLoad(useCallback((signal: AbortSignal) => api.unanswered(period, page, signal), [api, period, page]), onFailure)
  if (list.loading) return <Loading text={k.loading} />
  if (!list.data) return <Problem error={list.error} locale={locale} />
  return <>
    <ol className="report-list">{list.data.items.map(item => <li key={item.message_id}>
      <p className="report-question" dir="auto">{item.question}</p>
      <span className="row-meta"><strong>{t.times(item.times, number(item.times, locale))}</strong>
        <span className={`channel channel-${item.channel}`}>{i[item.channel]}</span><span dir="auto">{item.assistant_name}</span>
        <time dateTime={item.last_asked_at}>{when(item.last_asked_at, locale)}</time>
        <Link {...open(item.conversation_id)}>{t.open}</Link></span>
      <QuestionAnswer item={item} api={knowledge} locale={locale} onFailure={onFailure} /></li>)}</ol>
    {list.data.limited && <p className="muted small">{t.limited(number(list.data.questions, locale))}</p>}
    <Pager page={page} pages={list.data.total_pages} change={setPage} t={k} disabled={list.loading} />
  </>
}

/** The answer staff wrote for one question. The list keeps its order while they work; a new load sorts it again. */
function QuestionAnswer({ item, api, locale, onFailure }: { item: UnansweredQuestion; api: KnowledgeApi; locale: Locale; onFailure: Failure }) {
  const t = writtenAnswerCopy[locale]
  const [current, setCurrent] = useState({ answer: item.answer, again: item.asked_again })
  const [editing, setEditing] = useState(false)
  const saving = useMutation(onFailure)
  const box = useRef<HTMLDivElement | null>(null), failure = useRef(onFailure)
  failure.current = onFailure
  const { answer, again } = current
  useEffect(() => {
    if (answer?.state !== 'preparing') return
    const controller = new AbortController()
    const timer = setTimeout(() => api.answer(answer.document_id, controller.signal)
      .then(next => { if (!controller.signal.aborted) setCurrent({ answer: next, again: false }) })
      .catch(error => {
        if (controller.signal.aborted || error instanceof StaleSession) return
        failure.current(error)
        setCurrent({ answer: { ...answer }, again: false })  // one failed look is not the last one
      }), 3000)
    return () => { clearTimeout(timer); controller.abort() }
  }, [api, answer])
  function close() { setEditing(false); box.current?.focus() }
  function save(text: AnswerText) {
    void saving.run(signal => answer ? api.editAnswer(answer, text, signal) : api.answerQuestion(item.message_id, text, signal),
      saved => { setCurrent({ answer: saved, again: false }); close() }, '')
  }
  const state = !answer ? '' : again ? 'again' : answer.state
  return <div className="question-answer" ref={box} tabIndex={-1}>
    {answer && !editing && <div className="report-answer"><span className="visually-hidden">{t.answer}</span><p dir="auto">{answer.answer}</p></div>}
    <div className="answer-state"><span role="status" className={state && `answer-${state}`}>{state && t[state]}</span>
      {!editing && answer?.state !== 'preparing' && <button onClick={() => { saving.reset(); setEditing(true) }}>{answer ? t.edit : t.write}</button>}</div>
    {editing && <AnswerForm label={answer ? t.edit : t.write} initial={answer ?? { question: item.question, answer: '' }} locale={locale}
      busy={saving.busy} error={saving.error} save={save} cancel={close} />}
  </div>
}

function Negative({ api, period, locale, onFailure, open }: ListProps) {
  const t = questionsReportCopy[locale], k = knowledgeCopy[locale]
  const [page, setPage] = useState(1)
  const list = useLoad(useCallback((signal: AbortSignal) => api.negative(period, page, signal), [api, period, page]), onFailure)
  if (list.loading) return <Loading text={k.loading} />
  if (!list.data) return <Problem error={list.error} locale={locale} />
  return <>
    <ol className="report-list">{list.data.items.map(item => <li key={item.message_id}>
      <p className="report-question" dir="auto">{item.question}</p>
      <div className="report-answer"><span className="visually-hidden">{t.yourAnswer}</span><p dir="auto">{item.answer}{item.answer_cut && '…'}</p></div>
      {item.comment && <q dir="auto">{item.comment}</q>}
      <span className="row-meta"><span className="reason-chip">{item.reason ? feedbackReasons[locale][item.reason] : t.reasonNone}</span>
        <span dir="auto">{item.assistant_name}</span><time dateTime={item.answered_at}>{when(item.answered_at, locale)}</time>
        <Link {...open(item.conversation_id)}>{t.open}</Link></span></li>)}</ol>
    <Pager page={page} pages={list.data.total_pages} change={setPage} t={k} disabled={list.loading} />
  </>
}
