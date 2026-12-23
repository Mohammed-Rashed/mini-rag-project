import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { KnowledgeApi, canRetry, pending } from './knowledge-api'
import type { DocumentRecord, KnowledgeBase, Page, WrittenAnswer } from './knowledge-api'
import { AnswerForm } from './AnswerForm'
import { knowledgeCopy } from './knowledge-copy'
import { writtenAnswerCopy } from './written-answer-copy'

type Locale = 'en' | 'ar'
type Labels = typeof knowledgeCopy.en
type Failure = (error: unknown) => void
const noPolling = () => false
const pollDocuments = (items: DocumentRecord[]) => items.some(pending)
export function errorText(error: unknown, t: Labels, write = false) {
  if (!(error instanceof ApiError)) return write ? t.uncertain : t.unavailable
  if ([401, 403, 404].includes(error.status)) return t.denied
  if (error.status === 429) return t.limited
  if (error.status === 409) return t.conflict
  if (error.status === 413) return t.large
  if (error.status === 415) return t.unsupported
  if (error.code === 'ocr_required') return t.ocr
  if (error.status === 422) return t.invalid
  return write ? t.uncertain : t.unavailable
}

// A component owns each request/timer. Switching org/KB unmounts that owner.
export function useCollection<T>(read: (signal: AbortSignal) => Promise<Page<T>>, shouldPoll: (items: T[]) => boolean, onFailure: Failure) {
  const [data, setData] = useState<Page<T> | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  const failure = useRef(onFailure)
  failure.current = onFailure
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setData(null); setLoading(true); setError(null)
    async function load() {
      try {
        const result = await read(controller.signal)
        if (controller.signal.aborted) return
        setData(result); setError(null)
        if (shouldPoll(result.items)) timer = setTimeout(load, 3000)
      } catch (problem) {
        if (controller.signal.aborted || problem instanceof StaleSession) return
        setData(null); setError(problem); failure.current(problem)
        // Stop polling on failure; retry is an explicit read, never a repeated write.
      } finally { if (!controller.signal.aborted) setLoading(false) }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [read, shouldPoll, revision])
  // Clears the list in the same step: the old rows must not come back for a moment after a change was saved.
  function refresh() { setData(null); setLoading(true); setError(null); setRevision(v => v + 1) }
  return { data, error, loading, refresh }
}

export function useMutation(onFailure: Failure) {
  const active = useRef(false)
  const lifetime = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])
  async function run<T>(action: (signal: AbortSignal) => Promise<T>, success: (value: T) => void, message: string) {
    const controller = lifetime.current
    if (active.current || !controller || controller.signal.aborted) return
    active.current = true; setBusy(true); setError(null); setNotice('')
    try {
      const result = await action(controller.signal)
      if (controller.signal.aborted) return
      success(result); setNotice(message)
    } catch (problem) {
      if (!controller.signal.aborted && !(problem instanceof StaleSession)) { setError(problem); onFailure(problem) }
    } finally {
      active.current = false
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return { run, busy, error, notice, reset: () => { setError(null); setNotice('') } }
}

export function Pager({ page, pages, change, t, disabled }: { page: number; pages: number; change: (value: number) => void; t: Pick<Labels,'previous'|'next'|'page'|'total'>; disabled: boolean }) {
  return <div className="pager" aria-label={t.page}>
    <button disabled={disabled || page <= 1} onClick={() => change(page - 1)}>{t.previous}</button>
    <span>{t.page} {page} {t.total} {Math.max(pages, 1)}</span>
    <button disabled={disabled || page >= pages} onClick={() => change(page + 1)}>{t.next}</button>
  </div>
}

export function KnowledgeWorkspace({ session, organization, locale, onFailure }: {
  session: DashboardSession; organization: Organization; locale: Locale; onFailure: Failure;
}) {
  const api = useMemo(() => new KnowledgeApi(session, organization.id), [session, organization.id])
  const [selected, setSelected] = useState<KnowledgeBase | null>(null)
  const [page, setPage] = useState(1)
  const [name, setName] = useState('')
  const [publicId, setPublicId] = useState('')
  const t = knowledgeCopy[locale]
  const read = useCallback((signal: AbortSignal) => api.knowledgeBases(page, signal), [api, page])
  // The list component is replaced while viewing documents; no background KB requests.
  if (selected) return <Documents key={selected.id} api={api} kb={selected} role={organization.role} t={t} locale={locale}
    onBack={() => setSelected(null)} onFailure={onFailure} />
  return <KnowledgeList key="list" read={read} api={api} t={t} organization={organization} onFailure={onFailure}
    page={page} setPage={setPage} name={name} setName={setName} publicId={publicId} setPublicId={setPublicId} onSelect={setSelected} />
}

function KnowledgeList({ read, api, t, organization, onFailure, page, setPage, name, setName, publicId, setPublicId, onSelect }: {
  read: (signal: AbortSignal) => Promise<Page<KnowledgeBase>>; api: KnowledgeApi; t: Labels;
  organization: Organization; onFailure: Failure; page: number; setPage: (page: number) => void;
  name: string; setName: (value: string) => void; publicId: string; setPublicId: (value: string) => void;
  onSelect: (kb: KnowledgeBase) => void;
}) {
  const collection = useCollection(read, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const editable = organization.role !== 'VIEWER'
  const blocked = mutation.busy || collection.loading || !collection.data
  function submit(event: FormEvent) {
    event.preventDefault()
    void mutation.run(signal => api.create(name.trim(), publicId.trim(), signal), () => {
      setName(''); setPublicId(''); setPage(1); collection.refresh()
    }, t.created)
  }
  return <section className="knowledge-section" aria-label={t.title}>
    <div className="section-heading"><h2>{t.title}</h2><button disabled={mutation.busy || collection.loading} onClick={collection.refresh}>{t.refresh}</button></div>
    {collection.loading && <p role="status">{t.loading}</p>}
    {collection.error != null && <div role="alert" className="alert">{errorText(collection.error, t)} <button onClick={collection.refresh}>{t.tryAgain}</button></div>}
    {mutation.error != null && <p role="alert" className="alert">{errorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {collection.data && (collection.data.items.length ? <ul className="kb-list">{collection.data.items.map(kb => <li key={kb.id} className="card">
      <div><h3>{kb.name}</h3><small className="muted">{kb.public_id}</small></div>
      <button disabled={mutation.busy} onClick={() => onSelect(kb)}>{t.open}</button></li>)}</ul> :
      <div className="card empty"><h3>{t.empty}</h3><p>{editable ? t.emptyHint : t.viewerHint}</p></div>)}
    {collection.data && <Pager page={page} pages={collection.data.total_pages} change={setPage} t={t} disabled={mutation.busy || collection.loading} />}
    {editable ? <form className="card create-kb" onSubmit={submit}><h3>{t.create}</h3>
      <label htmlFor="kb-name">{t.name}</label><input id="kb-name" required maxLength={100} value={name} disabled={blocked} onChange={e => setName(e.target.value)} />
      <label htmlFor="kb-public-id">{t.publicId}</label><input id="kb-public-id" dir="ltr" required pattern="[A-Za-z0-9]+" maxLength={63} value={publicId}
        aria-describedby="public-id-hint" disabled={blocked} onChange={e => setPublicId(e.target.value)} />
      <small id="public-id-hint" className="muted">{t.publicHint}</small>
      <button className="primary" disabled={blocked}>{mutation.busy ? t.loading : t.create}</button></form> : <p className="muted">{t.readonly}</p>}
  </section>
}

/** A written answer is stored under the neutral name that visitors see; staff recognise it by its question. */
const title = (doc: DocumentRecord) => doc.written_answer?.question ?? doc.name

function Documents({ api, kb, role, t, locale, onBack, onFailure }: {
  api: KnowledgeApi; kb: KnowledgeBase; role: string; t: Labels; locale: Locale; onBack: () => void; onFailure: Failure;
}) {
  const w = writtenAnswerCopy[locale]
  const [page, setPage] = useState(1)
  const [file, setFile] = useState<File | null>(null)
  const [fileError, setFileError] = useState(false)
  const [inputKey, setInputKey] = useState(0)
  const [confirm, setConfirm] = useState<string | null>(null)
  // The answer as it was when its form opened: the list may change under the form, and saving must notice that.
  const [opened, setOpened] = useState<WrittenAnswer | null>(null)
  const read = useCallback((signal: AbortSignal) => api.documents(kb.id, page, signal), [api, kb.id, page])
  const collection = useCollection(read, pollDocuments, onFailure)
  const editing = opened && collection.data?.items.some(item => item.document_id === opened.document_id && item.written_answer) ? opened : null
  const mutation = useMutation(onFailure)
  const editable = role !== 'VIEWER'
  const deletable = ['OWNER', 'ADMIN'].includes(role)
  const blocked = mutation.busy || collection.loading || !collection.data || editing !== null
  const target = collection.data?.items.find(item => item.document_id === confirm)
  function choose(files: FileList | null) {
    const candidate = files?.length === 1 ? files[0] : null
    const valid = candidate && candidate.size > 0 && /\.(txt|pdf)$/i.test(candidate.name)
    setFile(valid ? candidate : null); setFileError(!valid)
  }
  function upload(event: FormEvent) {
    event.preventDefault()
    if (!file) { setFileError(true); return }
    void mutation.run(signal => api.upload(kb.id, file, signal), () => {
      setFile(null); setFileError(false); setInputKey(v => v + 1); setPage(1); collection.refresh()
    }, t.uploaded)
  }
  return <section className="knowledge-section" aria-label={t.documents}>
    <button className="back-button" onClick={onBack}>{t.back}</button>
    <div className="section-heading"><div><p className="eyebrow">{t.documents}</p><h2>{kb.name}</h2></div>
      <button disabled={mutation.busy || collection.loading} onClick={() => { mutation.reset(); setOpened(null); collection.refresh() }}>{t.refresh}</button></div>
    {collection.loading && <p role="status">{t.loading}</p>}
    {collection.error != null && <div className="alert" role="alert">{errorText(collection.error, t)} <button onClick={collection.refresh}>{t.tryAgain}</button></div>}
    {mutation.error != null && !editing && <p className="alert" role="alert">{errorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p className="notice" role="status">{mutation.notice}</p>}
    {collection.data && <>
      <p className="muted poll-status">{pollDocuments(collection.data.items) ? t.polling : t.terminal}</p>
      {collection.data.items.length === 0 ? <div className="card empty"><h3>{t.noDocuments}</h3><p>{t.noDocumentsHint}</p></div> :
        <ul className="document-list">{collection.data.items.map(doc => <li key={doc.document_id} className="card document-card">
          <div className="section-heading"><h3 dir="auto">{title(doc)}</h3>
            <span className="badges">{doc.written_answer && <span className="badge">{w.badge}</span>}<span className="badge">{doc.status}</span></span></div>
          {doc.written_answer && (editing?.document_id === doc.document_id ? <AnswerForm label={w.edit} initial={editing} locale={locale}
            busy={mutation.busy} error={mutation.error} cancel={() => { mutation.reset(); setOpened(null) }}
            save={text => void mutation.run(signal => api.editAnswer(editing, text, signal), () => { setOpened(null); collection.refresh() }, w.saved)} /> :
            <p className="written-answer" dir="auto">{doc.written_answer.answer}</p>)}
          <dl><div><dt>{t.versionStatus}</dt><dd>{doc.version_status} · {t.version} {doc.version_no}</dd></div>
            <div><dt>{t.job}</dt><dd>{doc.job_status || t.none}</dd></div><div><dt>{t.attempts}</dt><dd>{doc.job_attempts}</dd></div></dl>
          {doc.active_version_id && doc.active_version_id !== doc.version_id && <p className="notice">{t.servingOld}</p>}
          {doc.error_code && <p className="document-error">{t.errorCode}: <code>{doc.error_code}</code></p>}
          <details><summary>{t.details}</summary><dl>
            <div><dt>ID</dt><dd>{doc.document_id}</dd></div><div><dt>{t.version}</dt><dd>{doc.version_id}</dd></div>
            <div><dt>{t.active}</dt><dd>{doc.active_version_id || t.none}</dd></div><div><dt>{t.job} ID</dt><dd>{doc.job_id || t.none}</dd></div>
            <div><dt>{t.checksum}</dt><dd>{doc.checksum}</dd></div></dl></details>
          <div className="row-actions">
            {doc.written_answer && editable && editing?.document_id !== doc.document_id && <button disabled={blocked || pending(doc)}
              onClick={() => { mutation.reset(); setConfirm(null); setOpened(doc.written_answer!) }}>{w.edit}</button>}
            {canRetry(doc, role) && <button disabled={blocked} onClick={() => void mutation.run(signal => api.retry(doc.document_id, signal), collection.refresh, t.retried)}>{t.retry}</button>}
            {deletable && !['DELETED', 'DELETING'].includes(doc.status) && <button className="danger" disabled={blocked} onClick={() => setConfirm(doc.document_id)}>{t.remove}</button>}
          </div>
        </li>)}</ul>}
      <Pager page={page} pages={collection.data.total_pages} change={value => { setConfirm(null); setPage(value) }} t={t} disabled={blocked} />
    </>}
    {target && <section className="card delete-confirm" role="group" aria-label={t.confirmTitle}>
      <h3>{t.confirmTitle}</h3><p dir="auto">{title(target)}</p><p>{t.confirmHint}</p><div className="row-actions">
        <button className="danger" disabled={blocked} onClick={() => void mutation.run(signal => api.remove(target.document_id, signal), () => {
          setConfirm(null); collection.refresh()
        }, t.deleted)}>{t.confirm}</button><button disabled={mutation.busy} onClick={() => setConfirm(null)}>{t.cancel}</button>
      </div></section>}
    {editable ? <form onSubmit={upload} className="card upload-form"><h3>{t.upload}</h3>
      <div className="dropzone" onDragOver={e => e.preventDefault()} onDrop={e => { e.preventDefault(); if (!blocked) choose(e.dataTransfer.files) }}>
        <p>{t.drop}</p><label htmlFor="document-file">{t.file}</label><input key={inputKey} id="document-file" type="file" accept=".pdf,.txt,application/pdf,text/plain"
          disabled={blocked} onChange={e => choose(e.target.files)} /><p className="muted">{file?.name}</p>
      </div><p className="muted file-hint">{t.fileHint}</p>{fileError && <p role="alert" className="alert">{t.fileInvalid}</p>}
      <button className="primary" disabled={blocked || !file}>{mutation.busy ? t.loading : t.upload}</button>
    </form> : <p className="muted">{t.readonly}</p>}
  </section>
}
