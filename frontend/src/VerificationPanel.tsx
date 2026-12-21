import { useCallback, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError } from './session'
import type { DashboardSession, Organization } from './session'
import { useCollection, useMutation } from './KnowledgeWorkspace'
import { CodeBlock } from './CodeBlock'
import { claimsExample, ISSUER_NAME, VerificationApi } from './verification-api'
import type { IssuedSecret, VerificationIssuer } from './verification-api'
import { verificationCopy } from './verification-copy'
import type { VerificationLabels } from './verification-copy'

const noPolling = () => false

function errorText(error: unknown, t: VerificationLabels) {
  if (error instanceof ApiError && error.code && t.errors[error.code]) return t.errors[error.code]
  if (error instanceof ApiError && [401, 403].includes(error.status)) return t.denied
  return t.failed
}

/** EXT-02.A: verification issuers (OWNER/ADMIN; Integration is already admin-only). */
export function VerificationPanel({ session, organization, locale, onFailure }: {
  session: DashboardSession; organization: Organization; locale: 'en' | 'ar'; onFailure: (error: unknown) => void
}) {
  const t = verificationCopy[locale]
  const api = useMemo(() => new VerificationApi(session, organization.id), [session, organization.id])
  const read = useCallback(async (signal: AbortSignal) => {
    const items = await api.list(signal)
    return { items, page: 1, page_size: items.length, total_pages: 1 }
  }, [api])
  const list = useCollection(read, noPolling, onFailure)
  const mutation = useMutation(onFailure)
  const [creating, setCreating] = useState(false)
  const [confirming, setConfirming] = useState<{ id: string; action: 'rotate' | 'revoke' } | null>(null)
  // The one-time secret lives only here and is dropped when dismissed or on unmount.
  const [issued, setIssued] = useState<IssuedSecret | null>(null)
  const date = useMemo(() => new Intl.DateTimeFormat(locale === 'ar' ? 'ar-EG' : 'en-GB', { dateStyle: 'medium', timeStyle: 'short' }), [locale])
  const busy = mutation.busy || list.loading
  const shown = (value: IssuedSecret) => { setCreating(false); setConfirming(null); setIssued(value); list.refresh() }

  return <section className="card verification-panel" aria-label={t.title}>
    <div className="section-heading">
      <h3>{t.title}</h3>
      <div className="row-actions">
        <button disabled={busy} onClick={() => { mutation.reset(); list.refresh() }}>{t.refresh}</button>
        <button className="accent" disabled={busy || issued !== null} onClick={() => { mutation.reset(); setCreating(!creating) }}>{creating ? t.cancel : t.create}</button>
      </div>
    </div>
    <p className="muted">{t.intro}</p>
    {list.loading && <p role="status">{t.loading}</p>}
    {list.error != null && <p role="alert" className="alert">{errorText(list.error, t)}</p>}
    {mutation.error != null && <p role="alert" className="alert">{errorText(mutation.error, t)}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    {issued && <div className="card secret-once" role="group" aria-label={t.secretTitle}>
      <h4>{t.secretTitle}</h4>
      <p className="muted small">{t.secretHint}</p>
      <CodeBlock code={issued.secret} label={t.secretLabel} t={t} secret />
      <h4>{t.claimsTitle}</h4>
      <CodeBlock code={claimsExample(issued.issuer)} label={t.claimsLabel} t={t} />
      <p className="muted small">{t.exchangeHint}</p>
      <div className="row-actions"><button className="primary" onClick={() => setIssued(null)}>{t.done}</button></div>
    </div>}
    {creating && <CreateIssuer t={t} busy={mutation.busy} onCancel={() => setCreating(false)}
      onCreate={name => void mutation.run(signal => api.create(name, signal), shown, t.created)} />}
    {list.data && (list.data.items.length ? <ul className="key-list">{list.data.items.map((v: VerificationIssuer) =>
      <li key={v.id} className={`card key-card${v.status === 'revoked' ? ' is-revoked' : ''}`}>
        <div className="key-main">
          <div><h4 dir="ltr">{v.name}</h4></div>
          <span className={`badge ${v.status === 'active' ? 'badge-on' : 'badge-off'}`}>{v.status === 'active' ? t.active : t.revokedBadge}</span>
        </div>
        <dl className="key-meta">
          <div><dt>{t.issuer}</dt><dd><code dir="ltr">{v.issuer}</code></dd></div>
          <div><dt>{t.audience}</dt><dd><code dir="ltr">{v.audience}</code></dd></div>
          <div><dt>{t.version}</dt><dd>{v.version}</dd></div>
          <div><dt>{t.updated}</dt><dd>{date.format(new Date(v.updated_at))}</dd></div>
        </dl>
        {v.status === 'active' && confirming?.id !== v.id && <div className="row-actions">
          <button disabled={busy || issued !== null} onClick={() => { mutation.reset(); setConfirming({ id: v.id, action: 'rotate' }) }}>{t.rotate}</button>
          <button className="danger" disabled={busy} onClick={() => { mutation.reset(); setConfirming({ id: v.id, action: 'revoke' }) }}>{t.revoke}</button>
        </div>}
        {confirming?.id === v.id && <div className="delete-confirm card" role="group"
          aria-label={confirming.action === 'rotate' ? t.confirmRotate : t.confirmRevoke}>
          <strong>{confirming.action === 'rotate' ? t.confirmRotate : t.confirmRevoke}</strong>
          <p className="muted">{confirming.action === 'rotate' ? t.confirmRotateHint : t.confirmRevokeHint}</p>
          <div className="row-actions">
            <button className="danger" disabled={mutation.busy} onClick={() => confirming.action === 'rotate'
              ? void mutation.run(signal => api.rotate(v.id, v.version, signal), shown, t.rotated)
              : void mutation.run(signal => api.revoke(v.id, v.version, signal), () => { setConfirming(null); list.refresh() }, t.revoked)}>{t.confirm}</button>
            <button disabled={mutation.busy} onClick={() => setConfirming(null)}>{t.cancel}</button>
          </div>
        </div>}
      </li>)}</ul> : <section className="card empty"><h4>{t.empty}</h4><p className="muted">{t.emptyHint}</p></section>)}
  </section>
}

function CreateIssuer({ t, busy, onCreate, onCancel }: {
  t: VerificationLabels; busy: boolean; onCreate: (name: string) => void; onCancel: () => void
}) {
  const [name, setName] = useState('')
  const [problem, setProblem] = useState('')
  function submit(e: FormEvent) {
    e.preventDefault()
    if (!ISSUER_NAME.test(name.trim())) return setProblem(t.badName)
    onCreate(name.trim())
  }
  return <form className="card create-key" onSubmit={submit} aria-label={t.create} noValidate>
    <fieldset disabled={busy}>
      <label htmlFor="issuer-name">{t.name}</label>
      <input id="issuer-name" dir="ltr" maxLength={64} autoComplete="off" value={name} onChange={e => { setProblem(''); setName(e.target.value) }} />
      <small className="muted">{t.nameHint}</small>
      {problem && <p role="alert" className="alert">{problem}</p>}
      <div className="row-actions"><button className="primary">{t.save}</button><button type="button" onClick={onCancel}>{t.cancel}</button></div>
    </fieldset>
  </form>
}
