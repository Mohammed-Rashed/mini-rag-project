/* EXT-03.F: each staff member chooses browser notifications and sound; the choice is saved on the server. */
import { useState } from 'react'
import { StaleSession } from './session'
import type { AlertPreferences } from './inbox-api'
import type { InboxLabels } from './inbox-copy'
import { chime } from './staff-alerts'
import type { StaffAlerts } from './staff-alerts'

export function AlertSettings({ alerts, t }: { alerts: StaffAlerts; t: InboxLabels }) {
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const value = alerts.preferences
  if (!value) return null

  async function change(next: AlertPreferences, ask = next.browser && !value!.browser) {
    setBusy(true); setFailed(false)
    if (next.sound && !value!.sound) void chime()  // plays a sample and unlocks audio on this click
    try { await alerts.save(next, ask) }
    catch (error) { if (!(error instanceof StaleSession)) setFailed(true) }
    finally { setBusy(false) }
  }
  const blocked = alerts.permission === 'denied', unsupported = alerts.permission === 'unsupported'
  return <fieldset className="alert-settings" disabled={busy} aria-label={t.alertsTitle}>
    <label className="check"><input type="checkbox" checked={value.browser} disabled={!value.browser && (blocked || unsupported)}
      onChange={e => void change({ ...value, browser: e.target.checked })} /><span>{t.alertsBrowser}</span></label>
    <label className="check"><input type="checkbox" checked={value.sound}
      onChange={e => void change({ ...value, sound: e.target.checked })} /><span>{t.alertsSound}</span></label>
    {value.browser && alerts.permission === 'default' && <button type="button" onClick={() => void change(value, true)}>{t.alertsAllow}</button>}
    {(blocked || unsupported) && <p className="muted small">{blocked ? t.alertsBlocked : t.alertsUnsupported}</p>}
    {failed && <p className="alert" role="alert">{t.failed}</p>}
    {!value.browser && !value.sound && <p className="muted small">{t.alertsHint}</p>}
  </fieldset>
}
