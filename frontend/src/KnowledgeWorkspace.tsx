/* Knowledge bases and what is in them. The address says which one is open. */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { AnswerForm } from './AnswerForm'
import { errorText, Pager, useCollection, useLoad, useMutation } from './data'
import type { Locale } from './format'
import { KnowledgeApi, canRetry, newPublicId, pending } from './knowledge-api'
import type { DocumentRecord, WrittenAnswer } from './knowledge-api'
import { knowledgeCopy } from './knowledge-copy'
import { documentBadge, documentState } from './labels'
import { Link, navigate } from './router'
import { routePath } from './routes'
import { BackLink, Confirm, Empty, Icon, Loading, PageHead } from './ui'
import { writtenAnswerCopy } from './written-answer-copy'

type Failure = (error: unknown) => void
type Shared = { api: KnowledgeApi; organization: Organization; locale: Locale; onFailure: Failure }
const noPolling = () => false
const pollDocuments = (items: DocumentRecord[]) => items.some(pending)

export function KnowledgeWorkspace({ session, openId, ...props }: {
  session: DashboardSession; organization: Organization; openId?: string; locale: Locale; onFailure: Failure;
}) {
  const api = useMemo(() => new KnowledgeApi(session, props.organization.id), [session, props.organization.id])
  const [page, setPage] = useState(1)  // kept here, so closing a knowledge base returns to the same page of the list
  // The list is replaced while its documents show; no background requests for it.
  return openId ? <Documents key={openId} id={openId} api={api} {...props} /> : <KnowledgeList api={api} page={page} setPage={setPage} {...props} />
}

function KnowledgeList({ api, organization, locale, onFailure, page, setPage }: Shared & { page: number; setPage: (page: number) => void }) {
  const t = knowledgeCopy[locale], editable = organization.role !== 'VIEWER'
  const list = useCollection(useCallback((signal: AbortSignal) => api.knowledgeBases(page, signal), [api, page]), noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const [creating, setCreating] = useState(false), [name, setName] = useState('')
  const to = (id: string) => routePath(organization.slug, 'knowledge', id)
  const empty = list.data?.items.length === 0
  function submit(event: FormEvent) {
    event.preventDefault()
    void mutation.run(signal => api.create(name.trim(), newPublicId(name), signal), kb => navigate(to(kb.id)), t.created)
  }
  return <section aria-label={t.title}>
    <PageHead icon="book" title={t.title} intro={t.intro}>
      <button disabled={mutation.busy || list.loading} onClick={() => { mutation.reset(); list.refresh() }}><Icon name="refresh" size={16} />{t.refresh}</button>
      {editable && !empty && <button className={creating ? '' : 'primary'} aria-expanded={creating} disabled={mutation.busy}
        onClick={() => setCreating(!creating)}>{!creating && <Icon name="plus" size={16} />}{creating ? t.cancel : t.add}</button>}
    </PageHead>
    {empty && <Empty icon="book" title={t.empty}><p>{editable ? t.emptyHint : t.viewerHint}</p></Empty>}
    {editable && (creating || empty) && <form className="card create-form" onSubmit={submit} aria-label={t.create}>
      <label htmlFor="kb-name">{t.name}</label><input id="kb-name" required maxLength={100} value={name} disabled={mutation.busy} autoFocus={creating}
        placeholder={t.nameHint} onChange={e => setName(e.target.value)} />
      {mutation.error != null && <p role="alert" className="alert">{errorText(mutation.error, t, true)}</p>}
      <button className="primary" disabled={mutation.busy || !name.trim()}>{mutation.busy ? t.loading : t.create}</button></form>}
    {list.loading && <Loading text={t.loading} />}
    {list.error != null && <div role="alert" className="alert">{errorText(list.error, t)} <button onClick={list.refresh}>{t.tryAgain}</button></div>}
    {!empty && list.data && <ul className="card-grid">{list.data.items.map(kb => <li key={kb.id}>
      <Link className="card link-card" to={to(kb.id)}><span className="page-icon"><Icon name="book" size={22} /></span>
        <div className="link-card-text"><h3 dir="auto">{kb.name}</h3>{kb.content_epoch === 0 && <span className="badge badge-wait">{t.blank}</span>}</div><Icon name="arrow" /></Link></li>)}</ul>}
    {list.data && <Pager page={page} pages={list.data.total_pages} change={setPage} t={t} disabled={mutation.busy || list.loading} />}
  </section>
}

/** A written answer is stored under the neutral name that visitors see; staff recognise it by its question. */
const title = (doc: DocumentRecord) => doc.written_answer?.question ?? doc.name

function Documents({ id, api, organization, locale, onFailure }: Shared & { id: string }) {
  const t = knowledgeCopy[locale], w = writtenAnswerCopy[locale], { role } = organization
  const [page, setPage] = useState(1)
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState(false)
  const [over, setOver] = useState(false)
  const [inputKey, setInputKey] = useState(0)
  const [confirm, setConfirm] = useState<string | null>(null)
  // The answer as it was when its form opened: the list may change under the form, and saving must notice that.
  const [opened, setOpened] = useState<WrittenAnswer | null>(null)
  const kb = useLoad(useCallback((signal: AbortSignal) => api.knowledgeBase(id, signal), [api, id]), onFailure)
  const collection = useCollection(useCallback((signal: AbortSignal) => api.documents(id, page, signal), [api, id, page]), pollDocuments, onFailure)
  const editing = opened && collection.data?.items.some(item => item.document_id === opened.document_id && item.written_answer) ? opened : null
  const mutation = useMutation(onFailure)
  const editable = role !== 'VIEWER', deletable = role === 'OWNER' || role === 'ADMIN'
  const blocked = mutation.busy || collection.loading || !collection.data || editing !== null
  // A file may be dropped anywhere on the page. Missing the box would otherwise open the file in place of the dashboard.
  const drop = useRef(choose)
  drop.current = blocked ? () => {} : choose
  useEffect(() => {
    if (!editable) return
    const files = (event: DragEvent) => {
      if (!event.dataTransfer?.types.includes('Files')) return
      event.preventDefault(); setOver(event.type === 'dragover')
      if (event.type === 'drop') drop.current(event.dataTransfer.files)
    }
    const events = ['dragover', 'dragleave', 'drop'] as const
    events.forEach(name => window.addEventListener(name, files))
    return () => events.forEach(name => window.removeEventListener(name, files))
  }, [editable])
  const back = <BackLink to={routePath(organization.slug, 'knowledge')}>{t.back}</BackLink>
  if (kb.error instanceof ApiError && kb.error.status === 404) return <>{back}<Empty alone icon="book" title={t.gone}><p>{t.goneHint}</p></Empty></>
  function choose(files: FileList | null) {
    const candidate = files?.length === 1 ? files[0] : null
    const valid = candidate && candidate.size > 0 && /\.(txt|pdf)$/i.test(candidate.name)
    setFile(valid ? candidate : null); setFileError(!valid && !!files?.length)
  }
  function upload(event: FormEvent) {
    event.preventDefault()
    if (file) void mutation.run(signal => api.upload(id, file, signal), () => {
      setFile(null); setFileError(false); setInputKey(v => v + 1); setPage(1); collection.refresh()
    }, t.uploaded)
  }
  return <section aria-label={t.documents}>
    {back}
    <PageHead icon="book" title={kb.data?.name ?? t.documents} intro={editable ? undefined : t.readonly}>
      <button disabled={mutation.busy || collection.loading} onClick={() => { mutation.reset(); setOpened(null); collection.refresh() }}><Icon name="refresh" size={16} />{t.refresh}</button>
    </PageHead>
    {editable && <form onSubmit={upload} className={`card dropzone${over ? ' is-over' : ''}`} aria-label={t.upload}>
      <span className="page-icon"><Icon name="upload" size={22} /></span>
      <div><p>{file ? <b dir="auto">{file.name}</b> : t.drop} <input key={inputKey} id="document-file" className="visually-hidden" type="file"
        accept=".pdf,.txt,application/pdf,text/plain" disabled={blocked} onChange={e => choose(e.target.files)} />
        <label className="button" htmlFor="document-file">{t.file}</label></p><p className="muted small">{t.fileHint}</p></div>
      <button className="primary" disabled={blocked || !file}>{mutation.busy ? t.loading : t.upload}</button>
      {fileError && <p role="alert" className="alert">{t.fileInvalid}</p>}
    </form>}
    {mutation.error != null && !editing && <p className="alert" role="alert">{errorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p className="notice" role="status">{mutation.notice}</p>}
    {collection.loading && <Loading text={t.loading} />}
    {collection.error != null && <div className="alert" role="alert">{errorText(collection.error, t)} <button onClick={collection.refresh}>{t.tryAgain}</button></div>}
    {collection.data && <>
      {pollDocuments(collection.data.items) && <p className="poll-status muted small"><span className="spinner" aria-hidden="true" />{t.polling}</p>}
      {collection.data.items.length === 0 ? <Empty icon="doc" title={t.noDocuments}>{editable && <p>{t.noDocumentsHint}</p>}</Empty> :
        <ul className="document-list">{collection.data.items.map(doc => { const state = documentState(doc), answer = doc.written_answer
          return <li key={doc.document_id} className="card document-card">
            <span className="page-icon"><Icon name={answer ? 'question' : 'doc'} size={20} /></span>
            <div className="document-main">
              <div className="document-title"><h3 dir="auto">{title(doc)}</h3>{answer && <span className="badge">{w.badge}</span>}
                <span className={`badge ${documentBadge[state]}`}>{t.states[state]}</span></div>
              {answer && (editing?.document_id === doc.document_id ? <AnswerForm label={w.edit} initial={editing} locale={locale}
                busy={mutation.busy} error={mutation.error} cancel={() => { mutation.reset(); setOpened(null) }}
                save={text => void mutation.run(signal => api.editAnswer(editing, text, signal), () => { setOpened(null); collection.refresh() }, w.saved)} /> :
                <p className="written-answer" dir="auto">{answer.answer}</p>)}
              {doc.active_version_id && doc.active_version_id !== doc.version_id ? <p className="notice">{t.servingOld}</p> :
                state === 'failed' && (doc.status === 'DELETING' || !doc.active_version_id) &&
                  <p className="document-problem">{doc.status === 'DELETING' ? t.deleteFailed : doc.error_code === 'ocr_required' ? t.ocr : t.failed}</p>}
              <details><summary>{t.details}</summary><p className="small">{t.version} {doc.version_no}</p><dl className="technical">
                <div><dt>{t.status}</dt><dd>{doc.version_status}</dd></div><div><dt>{t.job}</dt><dd>{doc.job_status || t.none}</dd></div>
                <div><dt>{t.attempts}</dt><dd>{doc.job_attempts}</dd></div>{doc.error_code && <div><dt>{t.errorCode}</dt><dd>{doc.error_code}</dd></div>}
                <div><dt>ID</dt><dd>{doc.document_id}</dd></div><div><dt>{t.version} ID</dt><dd>{doc.version_id}</dd></div>
                <div><dt>{t.active}</dt><dd>{doc.active_version_id || t.none}</dd></div><div><dt>{t.job} ID</dt><dd>{doc.job_id || t.none}</dd></div>
                <div><dt>{t.checksum}</dt><dd>{doc.checksum}</dd></div></dl></details>
              {confirm === doc.document_id && <Confirm title={t.confirmTitle} hint={t.confirmHint} yes={t.confirm} no={t.cancel} busy={blocked}
                onYes={() => void mutation.run(signal => api.remove(doc.document_id, signal), () => { setConfirm(null); collection.refresh() }, t.deleted)}
                onNo={() => setConfirm(null)} />}
            </div>
            <div className="row-actions">
              {answer && editable && editing?.document_id !== doc.document_id && <button disabled={blocked || pending(doc)}
                onClick={() => { mutation.reset(); setConfirm(null); setOpened(answer) }}>{w.edit}</button>}
              {canRetry(doc, role) && <button disabled={blocked} onClick={() => void mutation.run(signal => api.retry(doc.document_id, signal), collection.refresh, t.retried)}>{t.retry}</button>}
              {deletable && confirm !== doc.document_id && !['DELETED', 'DELETING'].includes(doc.status) &&
                <button className="danger" disabled={blocked} onClick={() => setConfirm(doc.document_id)}>{t.remove}</button>}
            </div></li> })}</ul>}
      <Pager page={page} pages={collection.data.total_pages} change={value => { setConfirm(null); setPage(value) }} t={t} disabled={blocked} />
    </>}
  </section>
}
