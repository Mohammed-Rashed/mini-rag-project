/* MR-28 and later: how a company's assistants reach its customers and its systems. Each way has a page of its own. */
import { useCallback, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import type { DashboardSession, Organization } from './session'
import { AssistantApi } from './assistant-api'
import type { Assistant } from './assistant-api'
import { IntegrationApi } from './integration-api'
import type { ApiKey, IssuedKey } from './integration-api'
import { errorText, Pager, useCollection, useMutation } from './data'
import { integrationCopy } from './integration-copy'
import { when } from './format'
import type { Locale } from './format'
import { baseUrl, curlSnippet, laravelSnippets, nodeSnippet } from './snippets'
import { CodeBlock } from './CodeBlock'
import { WidgetPanel } from './WidgetPanel'
import { ToolsPanel } from './ToolsPanel'
import { CredentialsPanel } from './CredentialsPanel'
import { WhatsAppPanel } from './WhatsAppPanel'
import { VerificationPanel } from './VerificationPanel'
import { integrationPages, routePath } from './routes'
import type { IntegrationPage } from './routes'
import type { Snippet } from './snippets'
import { Confirm, Empty, Icon, LinkCard, Loading, PageHead } from './ui'
import type { IconName } from './ui'

type Labels = typeof integrationCopy.en
type Failure = (error: unknown) => void
type Props = { session: DashboardSession; organization: Organization; locale: Locale; onFailure: Failure }
const noPolling = () => false
const icons: Record<IntegrationPage, IconName> = { widget: 'bubble', whatsapp: 'phone', api: 'code', tools: 'tool', verification: 'shield' }

export function IntegrationWorkspace({ page, ...props }: Props & { /** Without one: the choice between them. */ page?: IntegrationPage }) {
  const t = integrationCopy[props.locale]
  if (page) return <IntegrationDetail page={page} {...props} />
  return <section aria-label={t.title}>
    <PageHead icon="plug" title={t.title} intro={t.intro} />
    <ul className="link-cards">{integrationPages.map(id => <li key={id}>
      <LinkCard to={routePath(props.organization.slug, 'integrations', id)} icon={icons[id]} title={t.pages[id]}>{t.pageIntro[id]}</LinkCard></li>)}</ul>
  </section>
}

function IntegrationDetail({ session, organization, locale, page, onFailure }: Props & { page: IntegrationPage }) {
  const t = integrationCopy[locale]
  const keys = useMemo(() => new IntegrationApi(session, organization.id), [session, organization.id])
  const assistants = useMemo(() => new AssistantApi(session, organization.id), [session, organization.id])
  // Assistant names for grants and snippets: the first page (20) covers typical orgs.
  const readAssistants = useCallback((signal: AbortSignal) => assistants.list(1, signal), [assistants])
  const assistantPage = useCollection(readAssistants, noPolling, onFailure)
  const names = useMemo(() => new Map((assistantPage.data?.items || []).map(a => [a.id, a.name])), [assistantPage.data])
  const [credentialRevision, setCredentialRevision] = useState(0)
  const items = assistantPage.data?.items || []
  return <section className="integration" aria-label={t.title}>
    <PageHead icon={icons[page]} title={t.pages[page]} intro={t.pageIntro[page]} />
    {assistantPage.error != null && <p role="alert" className="alert">{errorText(assistantPage.error, t)} <button onClick={assistantPage.refresh}>{t.tryAgain}</button></p>}
    {assistantPage.loading ? <Loading text={t.loading} /> : <>
      {page === 'api' && <>
        <KeyManager api={keys} assistants={items} names={names} locale={locale} t={t} onFailure={onFailure} />
        <Snippets assistants={items} t={t} /></>}
      {page === 'widget' && <WidgetPanel session={session} organization={organization} assistants={items} locale={locale} t={t} onFailure={onFailure} />}
      {page === 'whatsapp' && <WhatsAppPanel session={session} organization={organization} assistants={items} locale={locale} onFailure={onFailure} />}
      {page === 'tools' && <>
        <ToolsPanel session={session} organization={organization} assistants={items} locale={locale} onFailure={onFailure} credentialRevision={credentialRevision} />
        <CredentialsPanel session={session} organization={organization} locale={locale} onFailure={onFailure} onChange={() => setCredentialRevision(v => v + 1)} /></>}
      {page === 'verification' && <VerificationPanel session={session} organization={organization} locale={locale} onFailure={onFailure} />}</>}
  </section>
}

function KeyManager({ api, assistants, names, locale, t, onFailure }: {
  api: IntegrationApi; assistants: Assistant[]; names: Map<string, string>; locale: Locale; t: Labels; onFailure: Failure
}) {
  const [page, setPage] = useState(1)
  const read = useCallback((signal: AbortSignal) => api.list(page, signal), [api, page])
  const list = useCollection(read, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const [creating, setCreating] = useState(false)
  const [confirming, setConfirming] = useState<string | null>(null)
  // The one-time secret lives only in this component's memory and is dropped on dismiss/unmount.
  const [issued, setIssued] = useState<IssuedKey | null>(null)
  return <>
    {issued && <section className="card secret-card" role="alert" aria-label={t.secretTitle}>
      <h2>{t.secretTitle}</h2><p>{t.secretHint}</p>
      <CodeBlock code={issued.api_key} label={t.secretTitle} t={t} secret />
      <button className="primary" onClick={() => setIssued(null)}>{t.saved}</button>
    </section>}
    <div className="section-heading">
      <h2>{t.keys}</h2>
      <div className="row-actions">
        <button disabled={list.loading || mutation.busy} onClick={() => { mutation.reset(); list.refresh() }}><Icon name="refresh" size={16} />{t.refresh}</button>
        <button className={creating ? '' : 'primary'} disabled={mutation.busy || !!issued} onClick={() => setCreating(!creating)}>{creating ? t.cancel : t.create}</button>
      </div>
    </div>
    {list.loading && <Loading text={t.loading} />}
    {list.error != null && <p role="alert" className="alert">{errorText(list.error, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{errorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {creating && <CreateKey assistants={assistants} t={t} busy={mutation.busy}
      onCreate={body => void mutation.run(signal => api.create(body, signal), value => { setIssued(value); setCreating(false); list.refresh() }, '')} />}
    {list.data && (list.data.items.length ? <ul className="key-list">{list.data.items.map(key =>
      <KeyRow key={key.id} value={key} names={names} t={t} locale={locale} busy={mutation.busy} confirming={confirming === key.id}
        onAsk={() => { mutation.reset(); setConfirming(key.id) }} onCancel={() => setConfirming(null)}
        onRevoke={() => void mutation.run(signal => api.revoke(key.id, signal), () => { setConfirming(null); list.refresh() }, t.revokedNotice)} />)}</ul>
      : <Empty icon="code" title={t.noKeys}><p>{t.noKeysHint}</p></Empty>)}
    {list.data && <Pager page={page} pages={list.data.total_pages} change={setPage} t={t} disabled={list.loading || mutation.busy} />}
  </>
}

function KeyRow({ value, names, t, locale, busy, confirming, onAsk, onCancel, onRevoke }: {
  value: ApiKey; names: Map<string, string>; t: Labels; locale: Locale; busy: boolean; confirming: boolean;
  onAsk: () => void; onCancel: () => void; onRevoke: () => void
}) {
  const revoked = value.revoked_at !== null
  const granted = value.assistant_ids.map(id => names.get(id) || id.slice(0, 8))
  return <li className={`card key-card${revoked ? ' is-revoked' : ''}`}>
    <div className="key-main">
      <div><h3 dir="auto">{value.name}</h3><code dir="ltr" className="key-prefix">mr_live_{value.prefix}_••••</code></div>
      <span className={`badge ${revoked ? 'badge-off' : 'badge-on'}`}>{revoked ? t.revoked : t.active}</span>
    </div>
    <dl className="key-meta">
      <div><dt>{t.created}</dt><dd>{when(value.created_at, locale)}</dd></div>
      <div><dt>{t.lastUsed}</dt><dd>{value.last_used_at ? when(value.last_used_at, locale) : t.never}</dd></div>
      <div><dt>{t.grants}</dt><dd>{granted.join(' · ')}</dd></div>
    </dl>
    {!revoked && !confirming && <button className="danger" disabled={busy} onClick={onAsk}>{t.revoke}</button>}
    {confirming && <Confirm title={t.confirmRevoke} hint={t.confirmRevokeHint} yes={t.confirm} no={t.cancel} busy={busy} onYes={onRevoke} onNo={onCancel} />}
  </li>
}

function CreateKey({ assistants, t, busy, onCreate }: {
  assistants: Assistant[]; t: Labels; busy: boolean; onCreate: (body: { name: string; assistant_ids: string[] }) => void
}) {
  const [name, setName] = useState('')
  const [chosen, setChosen] = useState<string[]>([])
  function submit(e: FormEvent) { e.preventDefault(); onCreate({ name: name.trim(), assistant_ids: chosen }) }
  const toggle = (id: string) => setChosen(v => v.includes(id) ? v.filter(x => x !== id) : [...v, id])
  return <form className="card create-key" onSubmit={submit} aria-label={t.create}>
    <fieldset disabled={busy}>
      <label htmlFor="key-name">{t.keyName}</label>
      <input id="key-name" required maxLength={100} value={name} onChange={e => setName(e.target.value)} placeholder={t.keyNameHint} />
      <fieldset className="grant-list"><legend>{t.grants}</legend><p className="muted small">{t.grantsHint}</p>
        {assistants.length === 0 ? <p className="notice">{t.noAssistants}</p> : assistants.map(a =>
          <label key={a.id} className="check"><input type="checkbox" checked={chosen.includes(a.id)} onChange={() => toggle(a.id)} />
            <span>{a.name}</span><span className={`badge ${a.status === 'PUBLISHED' ? 'badge-on' : 'badge-wait'}`}>{a.status === 'PUBLISHED' ? t.published : t.draft}</span></label>)}
      </fieldset>
      <button className="primary" disabled={!name.trim() || chosen.length === 0}>{busy ? t.loading : t.create}</button>
    </fieldset>
  </form>
}

function Snippets({ assistants, t }: { assistants: Assistant[]; t: Labels }) {
  const [url, setUrl] = useState(() => window.location.origin)
  const [assistant, setAssistant] = useState('')
  const [tab, setTab] = useState<'curl' | 'laravel' | 'node'>('curl')
  const selected = assistant || assistants.find(a => a.status === 'PUBLISHED')?.id || assistants[0]?.id || ''
  const base = baseUrl(url)
  const snippets: Snippet[] = !base || !selected ? [] :
    tab === 'curl' ? [curlSnippet(base, selected)] : tab === 'node' ? [nodeSnippet(base, selected)] : laravelSnippets(base, selected)
  return <section className="card snippets" aria-label={t.connect}>
    <h2>{t.connect}</h2><p className="muted">{t.rules}</p>
    <div className="settings-grid">
      <div><label htmlFor="snippet-url">{t.baseUrl}</label><input id="snippet-url" dir="ltr" value={url} onChange={e => setUrl(e.target.value)} />
        <small className="muted">{base ? t.baseUrlHint : t.invalidUrl}</small></div>
      <div><label htmlFor="snippet-assistant">{t.snippetAssistant}</label>
        <select id="snippet-assistant" value={selected} disabled={!assistants.length} onChange={e => setAssistant(e.target.value)}>
          {assistants.map(a => <option key={a.id} value={a.id}>{a.name} · {a.status === 'PUBLISHED' ? t.published : t.draft}</option>)}
        </select></div>
    </div>
    <div className="segmented" role="group" aria-label={t.connect}>
      {(['curl', 'laravel', 'node'] as const).map(id => <button key={id} aria-pressed={tab === id} onClick={() => setTab(id)}>{t[id]}</button>)}
    </div>
    {!selected && <p className="notice">{t.pickAssistant}</p>}
    {tab === 'laravel' && selected && <p className="muted small">{t.laravelHint}</p>}
    {snippets.map(s => <div key={s.id} className="snippet"><div className="snippet-file" dir="ltr">{s.file}</div>
      <CodeBlock code={s.code} label={s.file} t={t} /></div>)}
  </section>
}
