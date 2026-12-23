/* EXT-03.D: working hours, away message and "overdue after" for the inbox (owner/admin). One period per day in
 * the form; extra periods saved through the API are kept as they are. */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession } from './session'
import { DAYS, SupportApi } from './support-api'
import type { Day, Period, SupportSettings } from './support-api'
import type { InboxLabels } from './inbox-copy'
import { Icon, Loading } from './ui'

type Row = { open: boolean; from: string; to: string; extra: Period[] }
type Form = { enabled: boolean; timezone: string; days: Record<Day, Row>; ar: string; en: string; overdue: string }
const FALLBACK_ZONES = ['Africa/Cairo', 'Asia/Riyadh', 'Asia/Dubai', 'Asia/Kuwait', 'Asia/Qatar', 'Africa/Casablanca',
  'Europe/London', 'UTC']

function zones(current: string) {
  let list: string[] = FALLBACK_ZONES
  try { list = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.('timeZone') ?? list } catch { /* old browser */ }
  return list.includes(current) ? list : [current, ...list]
}

function formFrom(value: SupportSettings): Form {
  const days = Object.fromEntries(DAYS.map(day => {
    const [first, ...extra] = value.weekly[day] ?? []
    return [day, { open: !!first, from: first?.open ?? '09:00', to: first?.close ?? '17:00', extra }]
  })) as Record<Day, Row>
  return { enabled: value.hours_enabled, timezone: value.timezone, days, ar: value.away_message_ar ?? '',
    en: value.away_message_en ?? '', overdue: String(value.overdue_minutes) }
}

export function SupportSettingsPanel({ session, orgId, t, onFailure, close }: {
  session: DashboardSession; orgId: string; t: InboxLabels; onFailure: (error: unknown) => void; close: () => void }) {
  const api = useMemo(() => new SupportApi(session, orgId), [session, orgId])
  const [settings, setSettings] = useState<SupportSettings | null>(null)
  const [form, setForm] = useState<Form | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const failure = useRef(onFailure)
  failure.current = onFailure

  useEffect(() => {
    const controller = new AbortController()
    api.get(controller.signal).then(value => { if (!controller.signal.aborted) { setSettings(value); setForm(formFrom(value)) } })
      .catch(error => { if (!controller.signal.aborted && !(error instanceof StaleSession)) { setNotice({ kind: 'error', text: t.failed }); failure.current(error) } })
    return () => controller.abort()
  }, [api, t])

  if (!form || !settings) return <section className="card support-settings" aria-label={t.hours}>
    {notice ? <p className="alert" role="alert">{notice.text}</p> : <Loading text={t.loading} />}</section>

  const setDay = (day: Day, change: Partial<Row>) => setForm(f => f && { ...f, days: { ...f.days, [day]: { ...f.days[day], ...change } } })
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!form || !settings || busy) return
    const overdue = Number(form.overdue)
    const weekly: Partial<Record<Day, Period[]>> = {}
    for (const day of DAYS) {
      const row = form.days[day]
      if (!row.open) continue
      const to = row.to === '00:00' ? '24:00' : row.to  // midnight closes the day
      if (to <= row.from) { setNotice({ kind: 'error', text: t.hoursInvalid }); return }
      weekly[day] = [{ open: row.from, close: to }, ...row.extra]
    }
    if (!Number.isInteger(overdue) || overdue < 1 || overdue > 1440) { setNotice({ kind: 'error', text: t.overdueInvalid }); return }
    setBusy(true); setNotice(null)
    try {
      const value = await api.save(settings.revision, { hours_enabled: form.enabled, timezone: form.timezone, weekly,
        away_message_ar: form.ar, away_message_en: form.en, overdue_minutes: overdue })
      setSettings(value); setForm(formFrom(value)); setNotice({ kind: 'ok', text: t.hoursSaved })
    } catch (error) {
      if (error instanceof StaleSession) return
      if (error instanceof ApiError && error.status === 409) setNotice({ kind: 'error', text: t.conflict })
      else if (error instanceof ApiError && error.status === 422) setNotice({ kind: 'error', text: t.hoursInvalid })
      else { setNotice({ kind: 'error', text: t.failed }); onFailure(error) }
    } finally { setBusy(false) }
  }

  return <form className="card support-settings" aria-label={t.hours} onSubmit={save}>
    <div className="section-heading"><div><h3>{t.hours}</h3><p className="muted small">{t.hoursIntro}</p></div>
      <button type="button" className="icon-button" aria-label={t.closePanel} onClick={close}><Icon name="close" /></button></div>
    <p className={`status-pill ${settings.open_now ? 'ok' : 'off'}`} role="status">{settings.open_now ? t.openNow : t.closedNow}</p>
    <label className="check"><input type="checkbox" checked={form.enabled}
      onChange={e => setForm({ ...form, enabled: e.target.checked })} /><span>{t.hoursEnabled}</span></label>
    <fieldset disabled={!form.enabled} className="support-hours">
      <label htmlFor="support-zone">{t.timezone}</label>
      <select id="support-zone" value={form.timezone} onChange={e => setForm({ ...form, timezone: e.target.value })}>
        {zones(form.timezone).map(zone => <option key={zone} value={zone}>{zone}</option>)}</select>
      <table className="hours-table"><tbody>{DAYS.map(day => {
        const row = form.days[day]
        return <tr key={day}>
          <th scope="row"><label className="check"><input type="checkbox" checked={row.open}
            onChange={e => setDay(day, { open: e.target.checked })} /><span>{t.days[day]}</span></label></th>
          <td>{row.open ? <span className="hours-range" dir="ltr">
            <input type="time" aria-label={`${t.days[day]} ${t.from}`} value={row.from} onChange={e => setDay(day, { from: e.target.value })} />
            <span aria-hidden="true">–</span>
            <input type="time" aria-label={`${t.days[day]} ${t.to}`} value={row.to === '24:00' ? '00:00' : row.to}
              onChange={e => setDay(day, { to: e.target.value })} />
            {row.extra.length > 0 && <span className="muted small"> +{row.extra.length}</span>}
          </span> : <span className="muted">{t.closedDay}</span>}</td></tr>
      })}</tbody></table>
    </fieldset>
    <label htmlFor="support-away-ar">{t.awayAr}</label>
    <textarea id="support-away-ar" dir="rtl" rows={2} maxLength={500} value={form.ar} placeholder={settings.default_away_message.ar}
      onChange={e => setForm({ ...form, ar: e.target.value })} />
    <label htmlFor="support-away-en">{t.awayEn}</label>
    <textarea id="support-away-en" dir="ltr" rows={2} maxLength={500} value={form.en} placeholder={settings.default_away_message.en}
      onChange={e => setForm({ ...form, en: e.target.value })} />
    <p className="muted small">{t.awayHint}</p>
    <label htmlFor="support-overdue">{t.overdueAfter}</label>
    <input id="support-overdue" type="number" min={1} max={1440} step={1} value={form.overdue}
      onChange={e => setForm({ ...form, overdue: e.target.value })} />
    {notice && <p className={notice.kind === 'ok' ? 'notice' : 'alert'} role={notice.kind === 'ok' ? 'status' : 'alert'}>{notice.text}</p>}
    <div className="row-actions"><button className="primary" disabled={busy}>{t.hoursSave}</button></div>
  </form>
}
