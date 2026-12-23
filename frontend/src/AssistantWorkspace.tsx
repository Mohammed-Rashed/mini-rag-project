/* Assistants and the Playground. They share one component, so moving between the two tabs of an assistant reloads nothing. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent, KeyboardEvent } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { AssistantApi, defaults, fallbacks } from './assistant-api'
import type { Assistant, AssistantSettings, Reply, Turn } from './assistant-api'
import { assistantCopy } from './assistant-copy'
import { errorText, Pager, useCollection, useLoad, useMutation } from './data'
import type { Locale } from './format'
import { KnowledgeApi, newPublicId } from './knowledge-api'
import { assistantBadge } from './labels'
import { Link, navigate } from './router'
import { routePath } from './routes'
import { ToolEvidenceView } from './tool-evidence'
import { ToolGrants } from './ToolsPanel'
import { BackLink, Empty, Icon, Loading, More, PageHead, useNewest } from './ui'

type Labels = typeof assistantCopy.en
type Failure = (error: unknown) => void
type FormBody = { name: string; kb_id: string; settings: AssistantSettings }
type Shared = { api: AssistantApi; session: DashboardSession; organization: Organization; locale: Locale; playground: boolean; onFailure: Failure }
const noPolling = () => false

export function AssistantWorkspace({ openId, ...props }: Omit<Shared, 'api'> & { openId?: string }) {
  const { session, organization } = props
  const api = useMemo(() => new AssistantApi(session, organization.id), [session, organization.id])
  return openId ? <AssistantDetail key={openId} id={openId} api={api} {...props} /> : <AssistantList api={api} {...props} />
}

function AssistantList({ api, session, organization, locale, playground, onFailure }: Shared) {
  const t = assistantCopy[locale], page = playground ? 'playground' : 'assistants', editable = organization.role !== 'VIEWER' && !playground
  const [number, setNumber] = useState(1), [creating, setCreating] = useState(false)
  const list = useCollection(useCallback((signal: AbortSignal) => api.list(number, signal), [api, number]), noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const to = (id: string) => routePath(organization.slug, page, id)
  const empty = list.data?.items.length === 0
  // With one assistant there is nothing to choose: the Playground opens it.
  const only = playground && list.data?.total_pages === 1 && list.data.items.length === 1 ? list.data.items[0].id : null
  useEffect(() => { if (only) navigate(routePath(organization.slug, 'playground', only), true) }, [only, organization.slug])
  return <section aria-label={t[playground ? 'playground' : 'title']}>
    <PageHead icon={playground ? 'chat' : 'bot'} title={playground ? t.playground : t.title} intro={playground ? t.playgroundIntro : t.intro}>
      <button disabled={list.loading || mutation.busy} onClick={() => { mutation.reset(); list.refresh() }}><Icon name="refresh" size={16} />{t.refresh}</button>
      {editable && !empty && <button className={creating ? '' : 'primary'} aria-expanded={creating} disabled={mutation.busy}
        onClick={() => setCreating(!creating)}>{!creating && <Icon name="plus" size={16} />}{creating ? t.cancel : t.add}</button>}
    </PageHead>
    {empty && <Empty icon="bot" title={t.empty}><p>{organization.role === 'VIEWER' ? t.viewerHint : t.emptyHint}</p>
      {playground && <Link className="button primary" to={routePath(organization.slug, 'assistants')}>{t.create}</Link>}</Empty>}
    {editable && (creating || empty) && <AssistantForm session={session} organization={organization} t={t} locale={locale} busy={mutation.busy}
      error={mutation.error} onFailure={onFailure} onSave={body => void mutation.run(signal => api.create({ ...body, public_id: newPublicId(body.name) }, signal),
        value => navigate(to(value.id)), t.saved)} />}
    {list.loading && <Loading text={t.loading} />}
    {list.error != null && <p role="alert" className="alert">{errorText(list.error, t)}</p>}
    {!empty && !only && list.data && <ul className="card-grid">{list.data.items.map(a => <li key={a.id}>
      <Link className="card link-card" to={to(a.id)}><span className="page-icon"><Icon name="bot" size={22} /></span>
        <div className="link-card-text"><h3 dir="auto">{a.name}</h3><span className="muted">{a.settings.language === 'ar' ? t.arabic : t.english} · {t[a.settings.tone]}</span>
          <span className={`badge ${assistantBadge(a.status)}`}>{t.statuses[a.status]}</span></div><Icon name="arrow" /></Link></li>)}</ul>}
    {list.data && <Pager page={number} pages={list.data.total_pages} change={setNumber} t={t} disabled={mutation.busy || list.loading} />}
  </section>
}

function AssistantDetail({ id, api, session, organization, locale, playground, onFailure }: Shared & { id: string }) {
  const t = assistantCopy[locale], { role, slug } = organization, manager = role === 'OWNER' || role === 'ADMIN'
  const [revision, setRevision] = useState(0)
  const [changed, setChanged] = useState<Assistant | null>(null)  // the answer to the last save
  const [dirty, setDirty] = useState(false)
  const mutation = useMutation(onFailure)
  const loaded = useLoad(useCallback((signal: AbortSignal) => api.get(id, signal), [api, id, revision]), onFailure)  // eslint-disable-line react-hooks/exhaustive-deps
  const assistant = loaded.data && (changed ?? loaded.data)
  const back = <BackLink to={routePath(slug, 'assistants')}>{t.back}</BackLink>
  if (loaded.error instanceof ApiError && loaded.error.status === 404) return <>{back}<Empty alone icon="bot" title={t.gone}><p>{t.goneHint}</p></Empty></>
  const update = (body: Omit<Parameters<AssistantApi['update']>[1], 'expected_revision'>, message: string) =>
    void mutation.run(signal => api.update(id, { ...body, expected_revision: assistant!.revision }, signal), setChanged, message)
  const live = assistant?.status === 'PUBLISHED'
  const tab = (page: 'assistants' | 'playground', label: string) => (page === 'playground') === playground
    ? <Link to={routePath(slug, page, id)} aria-current="page">{label}</Link>
    : dirty || mutation.busy ? <button disabled title={t.saveFirst}>{label}</button> : <Link to={routePath(slug, page, id)}>{label}</Link>
  return <section aria-label={t.title}>
    {back}
    {assistant && <PageHead icon="bot" title={assistant.name} intro={<span className={`badge ${assistantBadge(assistant.status)}`}>{t.statuses[assistant.status]}</span>}>
      <button disabled={mutation.busy} onClick={() => { mutation.reset(); setChanged(null); setRevision(v => v + 1) }}><Icon name="refresh" size={16} />{t.refresh}</button>
      {manager && <button className={live ? '' : 'primary'} disabled={mutation.busy || dirty} title={dirty ? t.saveFirst : undefined}
        onClick={() => update({ status: live ? 'DRAFT' : 'PUBLISHED' }, t.published)}>{live ? t.unpublish : t.publish}</button>}
    </PageHead>}
    {loaded.error != null && <p role="alert" className="alert">{errorText(loaded.error, t)}</p>}
    {loaded.loading && <Loading text={t.loading} />}
    {mutation.error != null && <p role="alert" className="alert">{errorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {assistant && <>
      {role !== 'VIEWER' && <nav className="tabs" aria-label={assistant.name}>{tab('assistants', t.configuration)}{tab('playground', t.playground)}</nav>}
      {playground ? <Playground key={assistant.revision} api={api} assistant={assistant} locale={locale} t={t} onFailure={onFailure} /> : <>
        <AssistantForm key={assistant.revision} initial={assistant} session={session} organization={organization} t={t} locale={locale} busy={mutation.busy}
          onFailure={onFailure} onDirty={setDirty} onSave={(body, publish) => update({ ...body, ...(publish ? { status: 'PUBLISHED' } : {}) }, t.saved)} />
        {manager && <ToolGrants session={session} organization={organization} assistantId={id} locale={locale} onFailure={onFailure} />}</>}
    </>}
  </section>
}

function AssistantForm({ initial, session, organization, t, locale, busy, error, onSave, onFailure, onDirty }: {
  initial?: Assistant; session: DashboardSession; organization: Organization; t: Labels; locale: Locale; busy: boolean; error?: unknown;
  onSave: (body: FormBody, publish: boolean) => void; onFailure: Failure; onDirty?: (value: boolean) => void;
}) {
  const { role, slug } = organization, editable = role !== 'VIEWER', manager = role === 'OWNER' || role === 'ADMIN', live = initial?.status === 'PUBLISHED'
  const knowledge = useMemo(() => new KnowledgeApi(session, organization.id), [session, organization.id])
  const [name, setName] = useState(initial?.name || '')
  const [chosenKb, setKbId] = useState(initial?.kb_id || '')
  // A new assistant starts in the language its owner works in.
  const [settings, setSettings] = useState<AssistantSettings>({ ...initial?.settings ?? { ...defaults, language: locale, fallback: fallbacks[locale] } })
  const [page, setPage] = useState(1)
  const bases = useCollection(useCallback((signal: AbortSignal) => knowledge.knowledgeBases(page, signal), [knowledge, page]), noPolling, onFailure)
  const kbId = chosenKb || (bases.data?.total_pages === 1 && bases.data.items.length === 1 ? bases.data.items[0].id : '')
  const dirty = !!initial && (name !== initial.name || kbId !== initial.kb_id || JSON.stringify(settings) !== JSON.stringify(initial.settings))
  useEffect(() => { onDirty?.(dirty); return () => onDirty?.(false) }, [dirty, onDirty])
  const change = <K extends keyof AssistantSettings>(key: K, value: AssistantSettings[K]) => setSettings(s => ({ ...s, [key]: value }))
  const speak = (language: Locale) => setSettings(s => ({ ...s, language, fallback: s.fallback === fallbacks[s.language] ? fallbacks[language] : s.fallback }))
  // EXT-03.E: one phrase per line; the raw text keeps what is being typed, the settings keep clean phrases.
  const [phrases, setPhrases] = useState((initial?.settings.handoff_phrases ?? []).join('\n'))
  const topics = settings.handoff_topics ?? []
  const toggleTopic = (topic: 'complaint' | 'refund', on: boolean) => change('handoff_topics', on ? [...topics.filter(v => v !== topic), topic] : topics.filter(v => v !== topic))
  const none = !initial && bases.data?.items.length === 0
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement | null
    onSave({ name: name.trim(), kb_id: kbId, settings }, button?.value === 'publish')
  }
  return <form className="card assistant-form" onSubmit={submit} aria-label={initial ? t.configuration : t.create}>
    {bases.error != null && <p role="alert" className="alert">{errorText(bases.error, t)} <button type="button" onClick={bases.refresh}>{t.tryAgain}</button></p>}
    {none && <p className="notice">{t.noKb} <Link to={routePath(slug, 'knowledge')}>{t.toKnowledge}</Link></p>}
    <fieldset disabled={!editable || busy || bases.loading || !bases.data}>
      <div className="settings-grid">
        <div><label htmlFor="assistant-name">{t.name}</label><input id="assistant-name" required maxLength={100} value={name} placeholder={t.nameHint} onChange={e => setName(e.target.value)} /></div>
        <div><label htmlFor="assistant-kb">{t.kb}</label><select id="assistant-kb" required value={kbId} onChange={e => setKbId(e.target.value)}>
          <option value="">{t.kbHint}</option>{initial && !bases.data?.items.some(k => k.id === initial.kb_id) && <option value={initial.kb_id}>{t.currentKb}</option>}
          {bases.data?.items.map(k => <option key={k.id} value={k.id}>{k.name}</option>)}</select>
          <Pager page={page} pages={bases.data?.total_pages || 0} change={setPage} t={t} disabled={bases.loading} /></div>
        <div><label htmlFor="answer-language">{t.language}</label><select id="answer-language" value={settings.language} onChange={e => speak(e.target.value as Locale)}>
          <option value="ar">{t.arabic}</option><option value="en">{t.english}</option></select></div>
        <div><label htmlFor="answer-tone">{t.tone}</label><select id="answer-tone" value={settings.tone} onChange={e => change('tone', e.target.value as AssistantSettings['tone'])}>
          <option value="professional">{t.professional}</option><option value="friendly">{t.friendly}</option><option value="concise">{t.concise}</option></select></div>
      </div>
      <label htmlFor="assistant-fallback">{t.fallback}</label><textarea id="assistant-fallback" dir="auto" required maxLength={500} rows={2} value={settings.fallback}
        aria-describedby="fallback-hint" onChange={e => change('fallback', e.target.value)} />
      <small className="muted" id="fallback-hint">{t.fallbackHint}</small>
      <label className="check"><input type="checkbox" checked={settings.handoff === true} aria-describedby="handoff-hint" onChange={e => change('handoff', e.target.checked)} />
        <span>{t.handoff}</span></label>
      <small className="muted" id="handoff-hint">{t.handoffHint}</small>
      {settings.handoff === true && <fieldset className="handoff-topics">
        <legend>{t.handoffTopics}</legend>
        <label className="check"><input type="checkbox" checked={topics.includes('complaint')} onChange={e => toggleTopic('complaint', e.target.checked)} />
          <span>{t.topicComplaint}</span></label>
        <label className="check"><input type="checkbox" checked={topics.includes('refund')} onChange={e => toggleTopic('refund', e.target.checked)} />
          <span>{t.topicRefund}</span></label>
        <label htmlFor="assistant-phrases">{t.handoffPhrases}</label>
        <textarea id="assistant-phrases" rows={3} dir="auto" value={phrases} onChange={e => {
          setPhrases(e.target.value)
          change('handoff_phrases', e.target.value.split('\n').map(v => v.trim().replace(/\s+/g, ' ')).filter(Boolean).slice(0, 20).map(v => v.slice(0, 80)))
        }} />
        <small className="muted">{t.handoffPhrasesHint}</small>
      </fieldset>}
      <More title={t.advanced}>
        <div className="settings-grid">
          <div><label htmlFor="assistant-top-k">{t.topK}</label><input id="assistant-top-k" type="number" min={1} max={100} step={1} required value={settings.top_k}
            aria-describedby="top-k-hint" onChange={e => change('top_k', Number(e.target.value))} /><small className="muted" id="top-k-hint">{t.topKHint}</small></div>
          <div><label htmlFor="assistant-threshold">{t.threshold}</label><input id="assistant-threshold" type="number" min={-1} max={1} step="any" value={settings.score_threshold ?? ''}
            aria-describedby="threshold-hint" onChange={e => change('score_threshold', e.target.value === '' ? null : Number(e.target.value))} />
            <small className="muted" id="threshold-hint">{t.thresholdHint}</small></div>
        </div>
        <label className="check"><input type="checkbox" checked={settings.answer_cache === true} aria-describedby="cache-hint" onChange={e => change('answer_cache', e.target.checked)} />
          <span>{t.answerCache}</span></label>
        <small className="muted" id="cache-hint">{t.answerCacheHint}</small>
      </More>
      {error != null && <p role="alert" className="alert">{errorText(error, t, true)}</p>}
      {editable && <div className="form-actions">
        {live && manager ? <><button className="primary" value="publish" disabled={!dirty}>{busy ? t.loading : t.saveAndPublish}</button>
          <button disabled={!dirty} aria-describedby="draft-warning">{t.saveDraft}</button><small className="muted" id="draft-warning">{t.draftWarning}</small></>
          : <><button className="primary" disabled={!kbId || !!initial && !dirty}>{busy ? t.loading : initial ? t.save : t.create}</button>
            {live && <small className="muted">{t.editorWarning}</small>}</>}</div>}
    </fieldset>
  </form>
}

function Playground({ api, assistant, locale, t, onFailure }: { api: AssistantApi; assistant: Assistant; locale: Locale; t: Labels; onFailure: Failure }) {
  const [message, setMessage] = useState('')
  const [conversation, setConversation] = useState<string | undefined>()
  const [turns, setTurns] = useState<{ question: string; reply?: Reply }[]>([])
  const [pending, setPending] = useState<{ body: Turn; key: string } | null>(null)
  const mutation = useMutation(onFailure)
  const chat = useNewest<HTMLOListElement>(turns, mutation.busy), box = useRef<HTMLTextAreaElement>(null)
  function run(operation: { body: Turn; key: string }) {
    void mutation.run(signal => api.chat(operation.body, operation.key, signal), reply => {
      setConversation(reply.conversation_id); setPending(null)
      setTurns(rows => rows.map((row, index) => index === rows.length - 1 ? { ...row, reply } : row))
    }, '')
  }
  function send(event: FormEvent) {
    event.preventDefault()
    if (!message.trim() || pending) return
    const body: Turn = { assistant_id: assistant.id, message: message.trim(), ...(conversation ? { conversation_id: conversation } : {}) }
    const operation = { body, key: crypto.randomUUID() }
    setPending(operation); setTurns(rows => [...rows, { question: body.message }]); setMessage(''); run(operation)
    box.current?.focus()  // the next question can be typed at once
  }
  const onEnter = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); event.currentTarget.form?.requestSubmit() }
  }
  const problem = mutation.error instanceof ApiError ? mutation.error.status : 0
  return <section className="card playground" aria-label={t.playground}>
    {(turns.length > 0 || assistant.status === 'DRAFT') && <div className="playground-head">
      {assistant.status === 'DRAFT' && <p className="muted small">{t.draftChat}</p>}
      {turns.length > 0 && <button disabled={mutation.busy} onClick={() => {
        setConversation(undefined); setTurns([]); setPending(null); setMessage(''); mutation.reset(); box.current?.focus()
      }}><Icon name="plus" size={16} />{t.newChat}</button>}</div>}
    {!turns.length && <div className="chat-start"><span className="page-icon"><Icon name="spark" size={24} /></span><h2>{t.tryIt}</h2><p className="muted">{t.tryHint}</p>
      <div>{t.examples.map(example => <button key={example} onClick={() => { setMessage(example); box.current?.focus() }}>{example}</button>)}</div></div>}
    <ol className="chat-turns" aria-label={t.playground} {...chat}>{turns.map((turn, index) => <li key={index}>
      <p className="chat-user" dir="auto">{turn.question}</p>{turn.reply && <article className="chat-answer">
        {turn.reply.status === 'answer_not_found' && <p className="badge badge-wait">{t.notFound}</p>}<p className="answer-text" dir="auto">{turn.reply.answer}</p>
        <ToolEvidenceView values={turn.reply.tool_results || []} arabic={locale === 'ar'} />
        {turn.reply.sources.length > 0 && <section aria-label={t.sources}><h4>{t.sources}</h4>{turn.reply.sources.map((source, i) => <details key={`${source.chunk_id}:${i}`}>
          <summary><bdi>{source.document_name}</bdi>{source.page !== null ? ` · ${t.page} ${source.page}` : ''} · {t.excerpt}</summary><p className="source-text" dir="auto">{source.text}</p>
        </details>)}</section>}
        <small className="muted">{t.tokens}: {turn.reply.usage.total_tokens ?? t.unknown} · {t.retrieval}: {turn.reply.timing.retrieval_ms.toFixed(0)} ms · {t.generation}: {turn.reply.timing.generation_ms.toFixed(0)} ms</small>
      </article>}
      {mutation.busy && index === turns.length - 1 && <div className="typing" role="status"><span className="visually-hidden">{t.thinking}</span><i /><i /><i /></div>}</li>)}</ol>
    {mutation.error != null && <div role="alert" className="alert"><p>{problem === 503 ? t.chatUnavailable : problem === 409 ? t.chatConflict :
      [403, 404, 429].includes(problem) ? errorText(mutation.error, t) : t.chatFailed}</p>
      {pending && <button disabled={mutation.busy} onClick={() => run(pending)}>{t.retryRequest}</button>}</div>}
    <form className="composer" onSubmit={send}><label className="visually-hidden" htmlFor="playground-message">{t.question}</label>
      <textarea id="playground-message" ref={box} dir="auto" rows={1} maxLength={1000} placeholder={t.question} value={message}
        onChange={e => setMessage(e.target.value)} onKeyDown={onEnter} />
      <button className="primary" disabled={mutation.busy || !!pending || !message.trim()} aria-label={t.send}><Icon name="arrow" size={20} /></button></form>
  </section>
}
