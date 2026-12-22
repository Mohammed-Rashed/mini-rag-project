import { useEffect, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import type { Assistant } from './assistant-api'
import { CodeBlock } from './CodeBlock'
import { errorText, useMutation } from './KnowledgeWorkspace'
import type { integrationCopy } from './integration-copy'
import { costCap, dollars, identitySnippet, installSnippet, messageCap, originList, WidgetAdminApi } from './widget-admin-api'
import { VerificationApi } from './verification-api'
import type { VerificationIssuer } from './verification-api'
import { money } from './insights-api'
import type { WidgetSettings } from './widget-admin-api'

type Labels = typeof integrationCopy.en
type Form = { enabled: boolean; origins: string; name: string; welcome: string; color: string; position: 'right' | 'left';
  citations: 'none' | 'title' | 'page'; dailyMessages: string; dailyCost: string; issuer: string; botCheck: boolean }

function formFrom(value: WidgetSettings | null, assistant?: Assistant): Form {
  return value ? { enabled: value.enabled, origins: value.allowed_origins.join('\n'), name: value.theme.name,
      welcome: value.theme.welcome_message, color: value.theme.primary_color, position: value.theme.position, citations: value.citations,
      dailyMessages: value.daily_message_limit === null ? '' : String(value.daily_message_limit), dailyCost: dollars(value.daily_cost_limit_micro),
      issuer: value.verification_issuer_id ?? '', botCheck: value.bot_check }
    : { enabled: false, origins: '', name: (assistant?.name || 'Support').slice(0, 60), welcome: '', color: '#0e7490',
      position: 'right', citations: 'none', dailyMessages: '500', dailyCost: '', issuer: '', botCheck: false }
}

export function testPage(snippet: string) {
  return `<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Widget test</title></head>
<body>
  <h1>My test store</h1>
  <p>The chat button should appear in the corner.</p>
  ${snippet}
</body>
</html>
`
}

export function WidgetPanel({ session, organization, assistants, locale, t, onFailure }: {
  session: DashboardSession; organization: Organization; assistants: Assistant[]; locale: 'en' | 'ar'; t: Labels;
  onFailure: (error: unknown) => void
}) {
  const api = useMemo(() => new WidgetAdminApi(session, organization.id), [session, organization.id])
  const [chosen, setChosen] = useState('')
  const assistantId = chosen || assistants.find(a => a.status === 'PUBLISHED')?.id || assistants[0]?.id || ''
  const assistant = assistants.find(a => a.id === assistantId)
  const [settings, setSettings] = useState<WidgetSettings | null | undefined>(undefined)
  const [form, setForm] = useState<Form>(formFrom(null))
  const [loadError, setLoadError] = useState<unknown>(null)
  const [revision, setRevision] = useState(0)
  const [confirming, setConfirming] = useState(false)
  const [revoked, setRevoked] = useState<number | null>(null)
  const [budgetError, setBudgetError] = useState(false)
  const mutation = useMutation(onFailure)
  const [issuers, setIssuers] = useState<VerificationIssuer[]>([])

  useEffect(() => {
    // EXT-09.C: issuers for identified visitors; failure just leaves the option off.
    const controller = new AbortController()
    new VerificationApi(session, organization.id).list(controller.signal)
      .then(items => { if (!controller.signal.aborted) setIssuers(items) }).catch(() => undefined)
    return () => controller.abort()
  }, [session, organization.id, revision])

  useEffect(() => {
    if (!assistantId) return
    const controller = new AbortController()
    setSettings(undefined); setLoadError(null); setConfirming(false); setRevoked(null); mutation.reset()
    api.get(assistantId, controller.signal).then(value => {
      if (controller.signal.aborted) return
      setSettings(value); setForm(formFrom(value, assistants.find(a => a.id === assistantId)))
    }).catch(error => {
      if (controller.signal.aborted || error instanceof StaleSession) return
      setLoadError(error); onFailure(error)
    })
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, assistantId, revision])

  const set = <K extends keyof Form>(key: K, value: Form[K]) => setForm(v => ({ ...v, [key]: value }))
  function save(event: FormEvent) {
    event.preventDefault()
    if (settings === undefined || !assistantId) return
    const daily_message_limit = messageCap(form.dailyMessages), daily_cost_limit_micro = costCap(form.dailyCost)
    if (daily_message_limit === undefined || daily_cost_limit_micro === undefined) { setBudgetError(true); return }
    setBudgetError(false)
    void mutation.run(signal => api.save(assistantId, settings?.revision ?? 0, {
      enabled: form.enabled, allowed_origins: originList(form.origins), citations: form.citations,
      daily_message_limit, daily_cost_limit_micro, verification_issuer_id: form.issuer || null,
      ...(form.botCheck !== (settings?.bot_check ?? false) ? { bot_check: form.botCheck } : {}),
      theme: { name: form.name.trim(), welcome_message: form.welcome.trim(), primary_color: form.color, position: form.position },
    }, signal), value => { setSettings(value); setForm(formFrom(value)) }, t.widgetSaved)
  }
  function revoke() {
    setRevoked(null)
    void mutation.run(signal => api.revokeSessions(assistantId, signal), count => { setConfirming(false); setRevoked(count) }, '')
  }

  const snippet = settings ? installSnippet(window.location.origin, settings, assistant?.settings.language ?? locale) : ''
  const failure = mutation.error instanceof ApiError
    ? mutation.error.status === 422 ? t.widgetInvalid : mutation.error.status === 409 ? t.widgetConflict : errorText(mutation.error, t, true)
    : mutation.error != null ? errorText(mutation.error, t, true) : ''

  return <section className="card widget-panel" aria-label={t.widget}>
    <h3>{t.widget}</h3>
    <p className="muted">{t.widgetIntro}</p>
    {!assistants.length ? <p className="notice">{t.noAssistants}</p> : <>
      <div className="settings-grid">
        <div><label htmlFor="widget-assistant">{t.widgetAssistant}</label>
          <select id="widget-assistant" value={assistantId} disabled={mutation.busy} onChange={e => setChosen(e.target.value)}>
            {assistants.map(a => <option key={a.id} value={a.id}>{a.name} · {a.status === 'PUBLISHED' ? t.published : t.draft}</option>)}
          </select></div>
      </div>
      {assistant?.status !== 'PUBLISHED' && <p className="notice">{t.widgetDraft}</p>}
      {settings === undefined && !loadError && <p role="status">{t.loading}</p>}
      {loadError != null && <p role="alert" className="alert">{errorText(loadError, t)}
        <button type="button" onClick={() => setRevision(v => v + 1)}>{t.widgetReload}</button></p>}
      {settings !== undefined && <form className="widget-form" onSubmit={save} aria-label={t.widget}>
        <fieldset disabled={mutation.busy}>
          {settings === null && <p className="muted">{t.widgetNone}</p>}
          <label className="check"><input type="checkbox" checked={form.enabled} onChange={e => set('enabled', e.target.checked)} />
            <span>{t.widgetEnabled}</span></label>
          <label htmlFor="widget-origins">{t.widgetOrigins}</label>
          <textarea id="widget-origins" dir="ltr" rows={3} value={form.origins} placeholder="https://shop.example.com"
            onChange={e => set('origins', e.target.value)} />
          <small className="muted">{t.widgetOriginsHint}</small>
          <div className="settings-grid">
            <div><label htmlFor="widget-name">{t.widgetName}</label>
              <input id="widget-name" required maxLength={60} value={form.name} onChange={e => set('name', e.target.value)} /></div>
            <div><label htmlFor="widget-color">{t.widgetColor}</label>
              <input id="widget-color" type="color" value={form.color} onChange={e => set('color', e.target.value)} /></div>
            <div><label htmlFor="widget-position">{t.widgetPosition}</label>
              <select id="widget-position" value={form.position} onChange={e => set('position', e.target.value as Form['position'])}>
                <option value="right">{t.right}</option><option value="left">{t.left}</option></select></div>
            <div><label htmlFor="widget-citations">{t.widgetCitations}</label>
              <select id="widget-citations" value={form.citations} onChange={e => set('citations', e.target.value as Form['citations'])}>
                <option value="none">{t.citeNone}</option><option value="title">{t.citeTitle}</option><option value="page">{t.citePage}</option>
              </select></div>
          </div>
          <label htmlFor="widget-welcome">{t.widgetWelcome}</label>
          <textarea id="widget-welcome" dir="auto" rows={2} maxLength={300} value={form.welcome} onChange={e => set('welcome', e.target.value)} />
          <fieldset className="widget-budget">
            <legend>{t.widgetBudget}</legend>
            <p className="muted small">{t.widgetBudgetHint}</p>
            <div className="settings-grid">
              <div><label htmlFor="widget-daily-messages">{t.widgetDailyMessages}</label>
                <input id="widget-daily-messages" inputMode="numeric" dir="ltr" placeholder={t.widgetNoCap} value={form.dailyMessages}
                  aria-invalid={budgetError && messageCap(form.dailyMessages) === undefined}
                  onChange={e => set('dailyMessages', e.target.value)} /></div>
              <div><label htmlFor="widget-daily-cost">{t.widgetDailyCost}</label>
                <input id="widget-daily-cost" inputMode="decimal" dir="ltr" placeholder={t.widgetNoCap} value={form.dailyCost}
                  aria-invalid={budgetError && costCap(form.dailyCost) === undefined}
                  onChange={e => set('dailyCost', e.target.value)} /></div>
            </div>
            {budgetError && <p role="alert" className="alert">{t.widgetBudgetInvalid}</p>}
            {settings && <p className="muted small" role="status">{t.widgetToday} {settings.today.messages}
              {settings.daily_message_limit !== null && ` / ${settings.daily_message_limit}`} · {money(settings.today.cost_micro, locale)}
              {settings.daily_cost_limit_micro !== null && ` / ${money(settings.daily_cost_limit_micro, locale)}`}</p>}
          </fieldset>
          <fieldset className="widget-identity">
            <legend>{t.widgetIdentity}</legend>
            <p className="muted small">{t.widgetIdentityHint}</p>
            <label htmlFor="widget-issuer">{t.widgetIdentity}</label>
            <select id="widget-issuer" value={form.issuer} onChange={e => set('issuer', e.target.value)}>
              <option value="">{t.widgetIdentityOff}</option>
              {issuers.filter(i => i.status === 'active' || i.id === form.issuer).map(i =>
                <option key={i.id} value={i.id} disabled={i.status !== 'active'}>{i.name} ({i.issuer})</option>)}
            </select>
            {!issuers.some(i => i.status === 'active') && <p className="muted small">{t.widgetIdentityNone}</p>}
            {settings?.verification_issuer_id && <>
              <p className="muted small">{t.widgetIdentityPage} <code dir="ltr">{settings.public_id}</code></p>
              <CodeBlock code={identitySnippet()} label={t.widgetIdentity} t={t} />
            </>}
          </fieldset>
          <fieldset className="widget-bot-check">
            <legend>{t.widgetBotCheck}</legend>
            <label className="check"><input type="checkbox" checked={form.botCheck}
              disabled={!form.botCheck && !settings?.bot_check_available} onChange={e => set('botCheck', e.target.checked)} />
              <span>{t.widgetBotCheckLabel}</span></label>
            <p className="muted small">{settings?.bot_check_available || form.botCheck ? t.widgetBotCheckHint : t.widgetBotCheckOff}</p>
          </fieldset>
          <div className="row-actions">
            <button className="primary">{settings === null ? t.widgetCreate : t.widgetSave}</button>
            {settings && !confirming && <button type="button" className="danger" onClick={() => { mutation.reset(); setRevoked(null); setConfirming(true) }}>{t.widgetRevoke}</button>}
          </div>
        </fieldset>
      </form>}
      {confirming && <div className="delete-confirm card" role="group" aria-label={t.widgetRevoke}>
        <strong>{t.widgetRevokeConfirm}</strong>
        <div className="row-actions"><button className="danger" disabled={mutation.busy} onClick={revoke}>{t.widgetRevoke}</button>
          <button disabled={mutation.busy} onClick={() => setConfirming(false)}>{t.cancel}</button></div>
      </div>}
      {failure && <p role="alert" className="alert">{failure}
        {mutation.error instanceof ApiError && mutation.error.status === 409 &&
          <button type="button" onClick={() => setRevision(v => v + 1)}>{t.widgetReload}</button>}</p>}
      {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
      {revoked !== null && <p role="status" className="notice">{t.widgetRevoked} {revoked}</p>}
      {settings && <div className="widget-install">
        <h4>{t.widgetInstall}</h4>
        <p className="muted small">{settings.enabled ? t.widgetInstallHint : t.widgetDisabledHint}</p>
        <div className="snippet"><div className="snippet-file" dir="ltr">HTML</div><CodeBlock code={snippet} label={t.widgetInstall} t={t} /></div>
        <h4>{t.widgetTest}</h4>
        <p className="muted small">{t.widgetTestHint}</p>
        <div className="snippet"><div className="snippet-file" dir="ltr">index.html</div><CodeBlock code={testPage(snippet)} label={t.widgetTest} t={t} /></div>
      </div>}
    </>}
  </section>
}
