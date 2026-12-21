import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { Pager, useCollection, useMutation } from './KnowledgeWorkspace'
import type { Assistant } from './assistant-api'
import { DraftError, emptyField, emptyParameter, fromDraft, previewArguments, toDraft, ToolsApi } from './tools-api'
import type { FieldDraft, ParameterDraft, PreviewResult, Tool, ToolDraft } from './tools-api'
import { toolsCopy } from './tools-copy'
import { CredentialsApi } from './credentials-api'
import type { ToolsLabels } from './tools-copy'

type Failure = (error: unknown) => void
const noPolling = () => false

/** Explains an error using only known codes; server text is never rendered. */
export function toolErrorText(error: unknown, t: ToolsLabels, write = false): string {
  if (error instanceof DraftError) return `${t.problems[error.problem]}${error.where ? ` (${error.where})` : ''}`
  if (!(error instanceof ApiError)) return write ? t.uncertain : t.unavailable
  if (error.code && t.errors[error.code]) return t.errors[error.code]
  if ([401, 403, 404].includes(error.status)) return t.denied
  if (error.status === 429) return t.limited
  if (error.status === 409) return t.conflict
  if (error.status === 422) return t.invalid
  return write ? t.uncertain : t.unavailable
}

/** A transport failure or 5xx without a known code leaves the outcome unknown: retry must replay, not re-run. */
function uncertain(error: unknown) {
  return !(error instanceof ApiError) || error.status === 0 || (error.status >= 500 && !error.code)
}

export function ToolsPanel({ session, organization, assistants, locale, onFailure, credentialRevision = 0 }: {
  session: DashboardSession; organization: Organization; assistants: Assistant[]; locale: 'en' | 'ar'; onFailure: Failure; credentialRevision?: number
}) {
  const t = toolsCopy[locale]
  const api = useMemo(() => new ToolsApi(session, organization.id), [session, organization.id])
  const [page, setPage] = useState(1)
  const read = useCallback((signal: AbortSignal) => api.list(page, signal), [api, page])
  const list = useCollection(read, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  // One open panel at a time: the editor (new or existing tool) or the test panel.
  const [open, setOpen] = useState<{ mode: 'edit' | 'test'; tool: Tool | null } | null>(null)
  const busy = list.loading || mutation.busy
  // Suggestions only (EXT-01.3.D): active credential names for the editor; failures just hide them.
  const [credentialNames, setCredentialNames] = useState<string[]>([])
  useEffect(() => {
    const controller = new AbortController()
    void new CredentialsApi(session, organization.id).list(controller.signal)
      .then(items => { if (!controller.signal.aborted) setCredentialNames(items.filter(c => c.status === 'active').map(c => c.name)) })
      .catch(() => { if (!controller.signal.aborted) setCredentialNames([]) })
    return () => controller.abort()
  }, [session, organization.id, credentialRevision])
  const replace = (tool: Tool) => { setOpen(o => o && o.tool?.id === tool.id ? { ...o, tool } : o); list.refresh() }

  return <section className="card tools-panel" aria-label={t.title}>
    <div className="section-heading">
      <h3>{t.title}</h3>
      <div className="row-actions">
        <button disabled={busy} onClick={() => { mutation.reset(); list.refresh() }}>{t.refresh}</button>
        <button className="accent" disabled={busy} onClick={() => { mutation.reset(); setOpen(open?.mode === 'edit' && !open.tool ? null : { mode: 'edit', tool: null }) }}>
          {open?.mode === 'edit' && !open.tool ? t.cancel : t.newTool}</button>
      </div>
    </div>
    <p className="muted">{t.intro}</p>
    {list.loading && <p role="status">{t.loading}</p>}
    {list.error != null && <p role="alert" className="alert">{toolErrorText(list.error, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{toolErrorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {open?.mode === 'edit' && !open.tool && <ToolEditor key="new" t={t} credentials={credentialNames} busy={mutation.busy} onCancel={() => setOpen(null)}
      onSubmit={body => void mutation.run(signal => api.create(body, signal), () => { setOpen(null); setPage(1); list.refresh() }, t.created)} />}
    {list.data && (list.data.items.length ? <ul className="tool-list">{list.data.items.map(tool => <li key={tool.id} className="card tool-card">
      <div className="key-main">
        <div><h4 dir="ltr">{tool.name}</h4><p className="muted small" dir="auto">{tool.description}</p></div>
        <span className="row-actions">
          {tool.definition.customer && <span className="badge">{t.privateBadge}</span>}
          <span className={`badge ${tool.enabled ? 'badge-on' : 'badge-off'}`}>{tool.enabled ? t.enabled : t.disabled}</span>
        </span>
      </div>
      <dl className="key-meta">
        <div><dt>{t.endpoint}</dt><dd><code dir="ltr">{tool.definition.url}</code></dd></div>
        <div><dt>{t.revision}</dt><dd>{tool.revision}</dd></div>
        <div><dt>{t.inputs}</dt><dd dir="ltr">{tool.definition.parameters.map(p => p.name).join(', ') || '—'}</dd></div>
      </dl>
      <p className={`small ${tool.destination === 'approved' ? 'muted' : 'notice'}`}>{tool.destination === 'approved' ? t.approved : t.pendingHint}</p>
      {tool.definition.customer && <p className="small muted" dir="auto">{t.privateNoTest} <code dir="ltr">{tool.definition.customer.operation}</code></p>}
      <div className="row-actions">
        <button disabled={mutation.busy} aria-pressed={open?.mode === 'edit' && open.tool?.id === tool.id}
          onClick={() => { mutation.reset(); setOpen(open?.mode === 'edit' && open.tool?.id === tool.id ? null : { mode: 'edit', tool }) }}>{t.edit}</button>
        <button disabled={mutation.busy || tool.destination !== 'approved' || !tool.enabled || tool.definition.customer !== null} aria-pressed={open?.mode === 'test' && open.tool?.id === tool.id}
          onClick={() => { mutation.reset(); setOpen(open?.mode === 'test' && open.tool?.id === tool.id ? null : { mode: 'test', tool }) }}>{t.test}</button>
        <button disabled={mutation.busy} onClick={() => void mutation.run(signal => api.update(tool.id, tool.revision, { enabled: !tool.enabled }, signal),
          replace, t.saved)}>{tool.enabled ? t.disable : t.enable}</button>
      </div>
      {open?.tool?.id === tool.id && open.mode === 'edit' && <ToolEditor key={`${tool.id}:${tool.revision}`} tool={tool} t={t} credentials={credentialNames} busy={mutation.busy}
        onCancel={() => setOpen(null)} onSubmit={body => void mutation.run(signal => api.update(tool.id, tool.revision, body, signal), next => { setOpen(null); replace(next) }, t.saved)} />}
      {open?.tool?.id === tool.id && open.mode === 'test' && <ToolPreview key={`${tool.id}:${tool.revision}`} api={api} tool={tool} assistants={assistants} t={t} onFailure={onFailure} />}
    </li>)}</ul> : <section className="card empty"><h3>{t.empty}</h3><p className="muted">{t.emptyHint}</p></section>)}
    {list.data && <Pager page={page} pages={list.data.total_pages} change={setPage} t={t} disabled={busy} />}
  </section>
}

function ToolEditor({ tool, t, credentials, busy, onSubmit, onCancel }: {
  tool?: Tool; t: ToolsLabels; credentials: string[]; busy: boolean; onSubmit: (body: ReturnType<typeof fromDraft>) => void; onCancel: () => void
}) {
  const [draft, setDraft] = useState<ToolDraft>(() => toDraft(tool))
  const [problem, setProblem] = useState<unknown>(null)
  const set = <K extends keyof ToolDraft>(key: K, value: ToolDraft[K]) => { setProblem(null); setDraft(d => ({ ...d, [key]: value })) }
  const param = (i: number, change: Partial<ParameterDraft>) => set('parameters', draft.parameters.map((p, j) => j === i ? { ...p, ...change } : p))
  const id = tool?.id.slice(0, 8) || 'new'
  function submit(e: FormEvent) {
    e.preventDefault()
    try { onSubmit(fromDraft(draft)) } catch (error) { setProblem(error) }
  }
  return <form className="card tool-editor" onSubmit={submit} aria-label={tool ? `${t.edit} ${tool.name}` : t.newTool} noValidate>
    <fieldset disabled={busy}>
      <div className="settings-grid">
        <div><label htmlFor={`tool-name-${id}`}>{t.name}</label>
          <input id={`tool-name-${id}`} dir="ltr" maxLength={64} value={draft.name} onChange={e => set('name', e.target.value)} />
          <small className="muted">{t.nameHint}</small></div>
        <div><label className="check"><input type="checkbox" checked={draft.enabled} onChange={e => set('enabled', e.target.checked)} />{t.enabled}</label></div>
      </div>
      <label htmlFor={`tool-description-${id}`}>{t.description}</label>
      <textarea id={`tool-description-${id}`} dir="auto" rows={2} maxLength={500} value={draft.description} onChange={e => set('description', e.target.value)} />
      <small className="muted">{t.descriptionHint}</small>

      <h4>{t.endpoint}</h4>
      <label htmlFor={`tool-url-${id}`}>{t.url}</label>
      <input id={`tool-url-${id}`} dir="ltr" type="url" maxLength={2048} value={draft.url} onChange={e => set('url', e.target.value)} />
      <small className="muted">{t.urlHint}</small>
      <div className="settings-grid">
        <div><label htmlFor={`tool-timeout-${id}`}>{t.timeout}</label>
          <input id={`tool-timeout-${id}`} inputMode="numeric" value={draft.timeout} onChange={e => set('timeout', e.target.value)} /></div>
        <div><label htmlFor={`tool-bytes-${id}`}>{t.maxBytes}</label>
          <input id={`tool-bytes-${id}`} inputMode="numeric" value={draft.max_bytes} onChange={e => set('max_bytes', e.target.value)} /></div>
      </div>
      <label htmlFor={`tool-credential-${id}`}>{t.credential}</label>
      <input id={`tool-credential-${id}`} dir="ltr" maxLength={64} autoComplete="off" list={`tool-credentials-${id}`} value={draft.credential_ref} onChange={e => set('credential_ref', e.target.value)} />
      <datalist id={`tool-credentials-${id}`}>{credentials.map(name => <option key={name} value={name} />)}</datalist>
      <small className="muted">{t.credentialHint}</small>
      <fieldset className="tool-private" aria-label={t.private}>
        <label className="check"><input type="checkbox" checked={draft.private} onChange={e => set('private', e.target.checked)} />
          <span>{t.private}</span></label>
        <small className="muted">{t.privateHint}</small>
        {draft.private && <div className="settings-grid">
          <div><label htmlFor={`tool-operation-${id}`}>{t.operation}</label>
            <input id={`tool-operation-${id}`} dir="ltr" maxLength={64} autoComplete="off" value={draft.operation} onChange={e => set('operation', e.target.value)} /></div>
          <div><label htmlFor={`tool-customer-${id}`}>{t.customerParam}</label>
            <input id={`tool-customer-${id}`} dir="ltr" maxLength={64} autoComplete="off" value={draft.customer_param} onChange={e => set('customer_param', e.target.value)} /></div>
        </div>}
      </fieldset>

      <h4>{t.inputs}</h4><p className="muted small">{t.inputsHint}</p>
      {draft.parameters.map((p, i) => <fieldset key={i} className="tool-row" aria-label={`${t.inputs} ${i + 1}`}>
        <div className="settings-grid">
          <div><label htmlFor={`p-name-${id}-${i}`}>{t.paramName}</label><input id={`p-name-${id}-${i}`} dir="ltr" maxLength={32} value={p.name} onChange={e => param(i, { name: e.target.value })} /></div>
          <div><label htmlFor={`p-type-${id}-${i}`}>{t.type}</label><select id={`p-type-${id}-${i}`} value={p.type} onChange={e => param(i, { type: e.target.value as ParameterDraft['type'] })}>
            <option value="string">{t.string}</option><option value="integer">{t.integer}</option><option value="boolean">{t.boolean}</option></select></div>
          <div><label htmlFor={`p-query-${id}-${i}`}>{t.queryName}</label><input id={`p-query-${id}-${i}`} dir="ltr" maxLength={64} value={p.query_name} onChange={e => param(i, { query_name: e.target.value })} /></div>
          <div><label htmlFor={`p-default-${id}-${i}`}>{t.defaultValue}</label><input id={`p-default-${id}-${i}`} dir="ltr" value={p.default} onChange={e => param(i, { default: e.target.value })} /></div>
          {p.type !== 'boolean' && <>
            <div><label htmlFor={`p-min-${id}-${i}`}>{t.min}</label><input id={`p-min-${id}-${i}`} inputMode="numeric" value={p.min} onChange={e => param(i, { min: e.target.value })} /></div>
            <div><label htmlFor={`p-max-${id}-${i}`}>{t.max}</label><input id={`p-max-${id}-${i}`} inputMode="numeric" value={p.max} onChange={e => param(i, { max: e.target.value })} /></div>
            <div><label htmlFor={`p-enum-${id}-${i}`}>{t.allowed}</label><input id={`p-enum-${id}-${i}`} dir="ltr" value={p.enum} onChange={e => param(i, { enum: e.target.value })} /></div>
          </>}
        </div>
        <label htmlFor={`p-description-${id}-${i}`}>{t.paramDescription}</label>
        <input id={`p-description-${id}-${i}`} dir="auto" maxLength={200} value={p.description} onChange={e => param(i, { description: e.target.value })} />
        <div className="row-actions"><label className="check"><input type="checkbox" checked={p.required} onChange={e => param(i, { required: e.target.checked })} />{t.required}</label>
          <button type="button" className="danger" onClick={() => set('parameters', draft.parameters.filter((_, j) => j !== i))}>{t.remove}</button></div>
      </fieldset>)}
      {draft.parameters.length < 10 && <button type="button" onClick={() => set('parameters', [...draft.parameters, emptyParameter()])}>{t.addInput}</button>}
      <label htmlFor={`tool-fixed-${id}`}>{t.fixedQuery}</label>
      <textarea id={`tool-fixed-${id}`} dir="ltr" rows={2} value={draft.fixed_query} onChange={e => set('fixed_query', e.target.value)} />
      <small className="muted">{t.fixedHint}</small>

      <h4>{t.outputs}</h4><p className="muted small">{t.outputsHint}</p>
      <FieldList fields={draft.fields} change={fields => set('fields', fields)} t={t} prefix={id} nested={false} />

      {problem != null && <p role="alert" className="alert">{toolErrorText(problem, t)}</p>}
      <div className="row-actions"><button className="primary">{tool ? t.save : t.create}</button>
        <button type="button" onClick={onCancel}>{t.cancel}</button></div>
    </fieldset>
  </form>
}

function FieldList({ fields, change, t, prefix, nested }: {
  fields: FieldDraft[]; change: (fields: FieldDraft[]) => void; t: ToolsLabels; prefix: string; nested: boolean
}) {
  const edit = (i: number, value: Partial<FieldDraft>) => change(fields.map((f, j) => j === i ? { ...f, ...value } : f))
  const limit = nested ? 16 : 32
  return <>
    {fields.map((f, i) => {
      const key = `${prefix}-${i}`
      return <fieldset key={i} className="tool-row" aria-label={`${nested ? t.itemFields : t.outputs} ${i + 1}`}>
        <div className="settings-grid">
          <div><label htmlFor={`f-name-${key}`}>{t.fieldName}</label><input id={`f-name-${key}`} dir="ltr" maxLength={32} value={f.name} onChange={e => edit(i, { name: e.target.value })} /></div>
          <div><label htmlFor={`f-path-${key}`}>{t.path}</label><input id={`f-path-${key}`} dir="ltr" value={f.path} onChange={e => edit(i, { path: e.target.value })} /></div>
          <div><label htmlFor={`f-type-${key}`}>{t.type}</label><select id={`f-type-${key}`} value={f.type} onChange={e => edit(i, { type: e.target.value as FieldDraft['type'] })}>
            <option value="string">{t.string}</option><option value="integer">{t.integer}</option><option value="number">{t.number}</option>
            <option value="boolean">{t.boolean}</option>{!nested && <option value="array">{t.array}</option>}</select></div>
          {f.type === 'string' && <div><label htmlFor={`f-len-${key}`}>{t.maxLength}</label><input id={`f-len-${key}`} inputMode="numeric" value={f.max_length} onChange={e => edit(i, { max_length: e.target.value })} /></div>}
          {f.type === 'array' && <>
            <div><label htmlFor={`f-items-${key}`}>{t.maxItems}</label><input id={`f-items-${key}`} inputMode="numeric" value={f.max_items} onChange={e => edit(i, { max_items: e.target.value })} /></div>
            <div><label htmlFor={`f-itype-${key}`}>{t.itemType}</label><select id={`f-itype-${key}`} value={f.item_type} onChange={e => edit(i, { item_type: e.target.value as FieldDraft['item_type'],
              items: e.target.value || f.items.length ? f.items : [emptyField()] })}>
              <option value="">{t.objectRows}</option><option value="string">{t.string}</option><option value="integer">{t.integer}</option>
              <option value="number">{t.number}</option><option value="boolean">{t.boolean}</option></select></div>
          </>}
        </div>
        {f.type === 'array' && !f.item_type && <div className="tool-nested"><p className="small">{t.itemFields}</p>
          <FieldList fields={f.items} change={items => edit(i, { items })} t={t} prefix={`${key}-n`} nested /></div>}
        <div className="row-actions"><label className="check"><input type="checkbox" checked={f.required} onChange={e => edit(i, { required: e.target.checked })} />{t.required}</label>
          <button type="button" className="danger" onClick={() => change(fields.filter((_, j) => j !== i))}>{t.remove}</button></div>
      </fieldset>
    })}
    {fields.length < limit && <button type="button" onClick={() => change([...fields, emptyField()])}>{nested ? t.addItemField : t.addOutput}</button>}
  </>
}

function ToolPreview({ api, tool, assistants, t, onFailure }: {
  api: ToolsApi; tool: Tool; assistants: Assistant[]; t: ToolsLabels; onFailure: Failure
}) {
  const [values, setValues] = useState<Record<string, string>>(() => Object.fromEntries(tool.definition.parameters.map(p =>
    [p.name, p.default === null ? '' : String(p.default)])))
  const [assistantId, setAssistantId] = useState('')
  const [problem, setProblem] = useState<unknown>(null)
  const [result, setResult] = useState<PreviewResult | null>(null)
  const mutation = useMutation(onFailure)
  // The same key is reused only to retry an unknown outcome with identical inputs, so the
  // server replays the stored result instead of calling the endpoint (and charging) twice.
  const pending = useRef<{ fingerprint: string; key: string } | null>(null)
  const change = (name: string, value: string) => { setProblem(null); setValues(v => ({ ...v, [name]: value })) }

  function run(e: FormEvent) {
    e.preventDefault()
    let args: Record<string, string | number | boolean>
    try { args = previewArguments(tool.definition.parameters, values) } catch (error) { setProblem(error); return }
    const assistant = assistantId || null
    const fingerprint = JSON.stringify([tool.revision, assistant, args])
    if (pending.current?.fingerprint !== fingerprint) pending.current = { fingerprint, key: crypto.randomUUID() }
    const key = pending.current.key
    setResult(null)
    void mutation.run(async signal => {
      try { return await api.preview(tool.id, args, assistant, key, signal) }
      catch (error) { if (!uncertain(error)) pending.current = null; throw error }
    }, value => { pending.current = null; setResult(value) }, '')
  }

  return <form className="card tool-preview" onSubmit={run} aria-label={`${t.preview} ${tool.name}`}>
    <h4>{t.preview}</h4><p className="muted small">{t.previewHint}</p>
    <fieldset disabled={mutation.busy}>
      {tool.definition.parameters.map(p => <div key={p.name}>
        <label htmlFor={`run-${tool.id}-${p.name}`}>{p.name}{p.required ? ' *' : ''}{p.description ? ` — ${p.description}` : ''}</label>
        {p.type === 'boolean' || p.enum ? <select id={`run-${tool.id}-${p.name}`} value={values[p.name] ?? ''} onChange={e => change(p.name, e.target.value)}>
          <option value="">{t.unset}</option>
          {(p.type === 'boolean' ? ['true', 'false'] : (p.enum || []).map(String)).map(v => <option key={v} value={v}>{p.type === 'boolean' ? (v === 'true' ? t.yes : t.no) : v}</option>)}
        </select> : <input id={`run-${tool.id}-${p.name}`} dir="auto" inputMode={p.type === 'integer' ? 'numeric' : undefined}
          maxLength={p.max_length ?? 256} value={values[p.name] ?? ''} onChange={e => change(p.name, e.target.value)} />}
      </div>)}
      <label htmlFor={`run-${tool.id}-assistant`}>{t.asAssistant}</label>
      <select id={`run-${tool.id}-assistant`} value={assistantId} onChange={e => setAssistantId(e.target.value)}>
        <option value="">{t.anyAssistant}</option>{assistants.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
      </select>
      <button className="primary">{mutation.busy ? t.running : t.run}</button>
    </fieldset>
    {mutation.busy && <p role="status">{t.running}</p>}
    {problem != null && <p role="alert" className="alert">{toolErrorText(problem, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{toolErrorText(mutation.error, t, true)}</p>}
    {result && <section className="tool-result" aria-label={t.result}>
      <h5>{t.result}</h5>
      {/* Rendered as text only; the result came from a third-party endpoint. */}
      <pre dir="ltr">{JSON.stringify(result.result, null, 2)}</pre>
      {result.truncated.length > 0 && <p className="notice small">{t.truncated} <span dir="ltr">{result.truncated.join(', ')}</span></p>}
    </section>}
  </form>
}

/** Per-assistant tool access, for OWNER/ADMIN in the assistant configuration tab. */
export function ToolGrants({ session, organization, assistantId, locale, onFailure }: {
  session: DashboardSession; organization: Organization; assistantId: string; locale: 'en' | 'ar'; onFailure: Failure
}) {
  const t = toolsCopy[locale]
  const api = useMemo(() => new ToolsApi(session, organization.id), [session, organization.id])
  // The catalog is capped at 100 tools, so one page of 100 lists all of them.
  const readTools = useCallback((signal: AbortSignal) => api.list(1, signal, 100), [api])
  const tools = useCollection(readTools, noPolling, onFailure)
  const readGrants = useCallback(async (signal: AbortSignal) => {
    const items = await api.grants(assistantId, signal)
    return { items, page: 1, page_size: items.length, total_pages: 1 }
  }, [api, assistantId])
  const grants = useCollection(readGrants, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const granted = new Set((grants.data?.items || []).map(g => g.tool.id))
  const busy = mutation.busy || tools.loading || grants.loading
  const toggle = (tool: Tool) => void mutation.run(signal => granted.has(tool.id) ? api.revoke(assistantId, tool.id, signal)
    : api.grant(assistantId, tool.id, signal), () => grants.refresh(), t.grantUpdated)
  const error = tools.error ?? grants.error

  return <section className="card tool-grants" aria-label={t.grantsTitle}>
    <h3>{t.grantsTitle}</h3><p className="muted small">{t.grantsHint}</p>
    {(tools.loading || grants.loading) && <p role="status">{t.loading}</p>}
    {error != null && <p role="alert" className="alert">{toolErrorText(error, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{toolErrorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {tools.data && grants.data && (tools.data.items.length ? <div className="grant-list">{tools.data.items.map(tool =>
      <label key={tool.id} className="check">
        <input type="checkbox" checked={granted.has(tool.id)} disabled={busy} onChange={() => toggle(tool)} />
        <span><strong dir="ltr">{tool.name}</strong>{!tool.enabled && <> <span className="badge badge-off">{t.disabled}</span></>}
          {tool.destination !== 'approved' && <> <span className="badge">{t.pending}</span></>}
          <br /><small className="muted" dir="auto">{tool.description}</small></span>
      </label>)}</div> : <p className="notice">{t.grantsEmpty}</p>)}
  </section>
}
