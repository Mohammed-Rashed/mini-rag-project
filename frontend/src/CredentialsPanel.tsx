import { useCallback, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { when } from './format'
import type { Locale } from './format'
import type { DashboardSession, Organization } from './session'
import { useCollection, useMutation } from './data'
import { CREDENTIAL_NAME, CREDENTIAL_TOKEN, CredentialsApi, originOf } from './credentials-api'
import type { OrgCredential } from './credentials-api'
import { toolErrorText } from './ToolsPanel'
import { toolsCopy } from './tools-copy'
import type { ToolsLabels } from './tools-copy'
import { Confirm, Empty, Icon, Loading } from './ui'

type Failure = (error: unknown) => void
const noPolling = () => false

/** EXT-01.3.D: write-only API credentials (OWNER/ADMIN; Integration is already admin-only). */
export function CredentialsPanel({ session, organization, locale, onFailure, onChange }: {
  session: DashboardSession; organization: Organization; locale: Locale; onFailure: Failure; onChange?: () => void
}) {
  const t = toolsCopy[locale]
  const api = useMemo(() => new CredentialsApi(session, organization.id), [session, organization.id])
  const read = useCallback(async (signal: AbortSignal) => {
    const items = await api.list(signal)
    return { items, page: 1, page_size: items.length, total_pages: 1 }
  }, [api])
  const list = useCollection(read, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const [creating, setCreating] = useState(false)
  const [rotating, setRotating] = useState<string | null>(null)
  const [confirming, setConfirming] = useState<string | null>(null)
  const done = () => { setCreating(false); setRotating(null); setConfirming(null); list.refresh(); onChange?.() }
  const busy = mutation.busy || list.loading

  return <section aria-label={t.credentialsTitle}>
    <div className="section-heading">
      <div><h2>{t.credentialsTitle}</h2><p className="muted">{t.credentialsIntro}</p></div>
      <div className="row-actions">
        <button disabled={busy} onClick={() => { mutation.reset(); list.refresh() }}><Icon name="refresh" size={16} />{t.refresh}</button>
        <button className={creating ? '' : 'primary'} disabled={busy} onClick={() => { mutation.reset(); setCreating(!creating) }}>{creating ? t.cancel : t.newCredential}</button>
      </div>
    </div>
    {list.loading && <Loading text={t.loading} />}
    {list.error != null && <p role="alert" className="alert">{toolErrorText(list.error, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{toolErrorText(mutation.error, t, true)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {creating && <CreateCredential t={t} busy={mutation.busy} onCancel={() => setCreating(false)}
      onCreate={(name, origin, token) => void mutation.run(signal => api.create(name, origin, token, signal), done, t.credentialSaved)} />}
    {list.data && (list.data.items.length ? <ul className="key-list">{list.data.items.map((c: OrgCredential) =>
      <li key={c.id} className={`card key-card${c.status === 'revoked' ? ' is-revoked' : ''}`}>
        <div className="key-main">
          <div><h3 dir="ltr">{c.name}</h3><code dir="ltr" className="key-prefix">{c.origin}</code></div>
          <span className={`badge ${c.status === 'active' ? 'badge-on' : 'badge-off'}`}>{c.status === 'active' ? t.active : t.revokedBadge}</span>
        </div>
        <dl className="key-meta">
          <div><dt>{t.version}</dt><dd>{c.version}</dd></div>
          <div><dt>{t.updated}</dt><dd>{when(c.updated_at, locale)}</dd></div>
        </dl>
        {c.status === 'active' && rotating !== c.id && confirming !== c.id && <div className="row-actions">
          <button disabled={busy} onClick={() => { mutation.reset(); setRotating(c.id) }}>{t.rotate}</button>
          <button className="danger" disabled={busy} onClick={() => { mutation.reset(); setConfirming(c.id) }}>{t.revoke}</button>
        </div>}
        {rotating === c.id && <SecretForm label={`${t.rotate} ${c.name}`} t={t} busy={mutation.busy} submit={t.rotate}
          onCancel={() => setRotating(null)} onSubmit={token => void mutation.run(signal => api.rotate(c.id, c.version, token, signal), done, t.rotated)} />}
        {confirming === c.id && <Confirm title={t.confirmRevoke} hint={t.confirmRevokeHint} yes={t.confirm} no={t.cancel} busy={mutation.busy}
          onYes={() => void mutation.run(signal => api.revoke(c.id, c.version, signal), done, t.revoked)} onNo={() => setConfirming(null)} />}
      </li>)}</ul> : <Empty icon="lock" title={t.credentialsEmpty}><p>{t.credentialsEmptyHint}</p></Empty>)}
  </section>
}

// The secret lives only in this form's state; it is cleared on submit and dropped on unmount.
function CreateCredential({ t, busy, onCreate, onCancel }: {
  t: ToolsLabels; busy: boolean; onCreate: (name: string, origin: string, token: string) => void; onCancel: () => void
}) {
  const [name, setName] = useState('')
  const [host, setHost] = useState('')
  const [token, setToken] = useState('')
  const [problem, setProblem] = useState('')
  function submit(e: FormEvent) {
    e.preventDefault()
    const origin = originOf(host)
    if (!CREDENTIAL_NAME.test(name.trim())) return setProblem(t.badName)
    if (!origin) return setProblem(t.badOrigin)
    if (!CREDENTIAL_TOKEN.test(token)) return setProblem(t.badToken)
    onCreate(name.trim(), origin, token)
    setToken('')
  }
  return <form className="card create-key" onSubmit={submit} aria-label={t.newCredential} noValidate>
    <fieldset disabled={busy}>
      <label htmlFor="credential-name">{t.credentialName}</label>
      <input id="credential-name" dir="ltr" maxLength={64} autoComplete="off" value={name} onChange={e => { setProblem(''); setName(e.target.value) }} />
      <small className="muted">{t.credentialNameHint}</small>
      <label htmlFor="credential-origin">{t.credentialOrigin}</label>
      <input id="credential-origin" dir="ltr" maxLength={262} autoComplete="off" placeholder="api.example.com" value={host} onChange={e => { setProblem(''); setHost(e.target.value) }} />
      <small className="muted">{t.credentialOriginHint}</small>
      <label htmlFor="credential-token">{t.credentialToken}</label>
      <input id="credential-token" dir="ltr" type="password" maxLength={2048} autoComplete="new-password" spellCheck={false}
        value={token} onChange={e => { setProblem(''); setToken(e.target.value) }} />
      <small className="muted">{t.credentialTokenHint}</small>
      {problem && <p role="alert" className="alert">{problem}</p>}
      <div className="row-actions"><button className="primary">{t.saveCredential}</button><button type="button" onClick={onCancel}>{t.cancel}</button></div>
    </fieldset>
  </form>
}

function SecretForm({ label, t, busy, submit: action, onSubmit, onCancel }: {
  label: string; t: ToolsLabels; busy: boolean; submit: string; onSubmit: (token: string) => void; onCancel: () => void
}) {
  const [token, setToken] = useState('')
  const [problem, setProblem] = useState('')
  const id = `rotate-${label.replace(/[^A-Za-z0-9_-]/g, '')}`
  function submit(e: FormEvent) {
    e.preventDefault()
    if (!CREDENTIAL_TOKEN.test(token)) return setProblem(t.badToken)
    onSubmit(token)
    setToken('')
  }
  return <form className="card" onSubmit={submit} aria-label={label} noValidate>
    <fieldset disabled={busy}>
      <label htmlFor={id}>{t.credentialToken}</label>
      <input id={id} dir="ltr" type="password" maxLength={2048} autoComplete="new-password" spellCheck={false}
        value={token} onChange={e => { setProblem(''); setToken(e.target.value) }} />
      {problem && <p role="alert" className="alert">{problem}</p>}
      <div className="row-actions"><button className="primary">{action}</button><button type="button" onClick={onCancel}>{t.cancel}</button></div>
    </fieldset>
  </form>
}
