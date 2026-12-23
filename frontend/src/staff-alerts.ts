/* EXT-03.F: polls the inbox summary for the badge and turns new events into browser notifications and a sound.
 * Works while the dashboard is open in a tab. Nothing is stored in the browser. */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { DashboardSession } from './session'
import { InboxApi } from './inbox-api'
import type { AlertPreferences, InboxAlert, InboxSummary } from './inbox-api'
import { inboxCopy } from './inbox-copy'

export const POLL_MS = 20000
const OFF: AlertPreferences = { browser: false, sound: false }

/** Alerts not seen before. The first poll is only a baseline: opening the dashboard announces nothing old. */
export class AlertTracker {
  #seen: Set<string> | null = null
  next(alerts: InboxAlert[]): InboxAlert[] {
    const fresh = this.#seen ? alerts.filter(a => !this.#seen!.has(a.key)) : []
    this.#seen ??= new Set()
    // Re-adding keeps live keys newest, so trimming only forgets events that are long gone.
    for (const { key } of alerts) { this.#seen.delete(key); this.#seen.add(key) }
    for (const key of this.#seen) { if (this.#seen.size <= 1000) break; this.#seen.delete(key) }
    // A conversation that is both new and overdue is one alert.
    return fresh.filter((a, i) => fresh.findIndex(b => b.conversation_id === a.conversation_id) === i)
  }
}

export type Permission = NotificationPermission | 'unsupported'
export function permission(): Permission {
  return typeof Notification === 'undefined' ? 'unsupported' : Notification.permission
}

let audio: AudioContext | null = null
export async function chime() {
  try {
    audio ??= new AudioContext()
    const asked = Date.now()
    if (audio.state !== 'running') await audio.resume()
    // Browsers hold audio until the first click; do not play an old alert late.
    if (Date.now() - asked > 2000) return
    const start = audio.currentTime
    for (const [offset, pitch] of [[0, 660], [0.16, 880]]) {
      const tone = audio.createOscillator(), volume = audio.createGain()
      tone.frequency.value = pitch
      volume.gain.setValueAtTime(0.15, start + offset)
      volume.gain.exponentialRampToValueAtTime(0.001, start + offset + 0.3)
      tone.connect(volume).connect(audio.destination)
      tone.start(start + offset); tone.stop(start + offset + 0.3)
    }
  } catch { /* no audio device or blocked: the badge still updates */ }
}

function announce(alerts: InboxAlert[], locale: 'en' | 'ar', open: (id: string | null) => void) {
  const t = inboxCopy[locale]
  // A burst becomes one notification instead of a wall of them.
  const shown = alerts.length > 3
    ? [{ tag: alerts[0].key, title: t.alertMany(alerts.length), id: null as string | null }]
    : alerts.map(a => ({ tag: a.key, title: t.alerts[a.kind], id: a.conversation_id as string | null }))
  for (const { tag, title, id } of shown) {
    try {
      const notification = new Notification(title, { body: t.alertBody, tag, lang: locale, dir: locale === 'ar' ? 'rtl' : 'ltr' })
      notification.onclick = () => { window.focus(); notification.close(); open(id) }
    } catch { /* some mobile browsers only allow notifications from a service worker */ }
  }
}

export type StaffAlerts = {
  waiting: number; /** Null until it is known. */ summary: InboxSummary | null; preferences: AlertPreferences | null; permission: Permission
  /** With `ask`, first requests browser permission (needs a click) and saves nothing when it is not granted. */
  save: (value: AlertPreferences, ask: boolean) => Promise<void>
}

export function useStaffAlerts(session: DashboardSession, orgId: string | null, locale: 'en' | 'ar',
  open: (conversationId: string | null) => void): StaffAlerts {
  const api = useMemo(() => orgId ? new InboxApi(session, orgId) : null, [session, orgId])
  const [summary, setSummary] = useState<InboxSummary | null>(null)
  const [preferences, setPreferences] = useState<AlertPreferences | null>(null)
  const [allowed, setAllowed] = useState<Permission>(permission)
  const live = useRef({ preferences: OFF, locale, open, api })
  live.current = { preferences: preferences ?? OFF, locale, open, api }

  useEffect(() => {
    setSummary(null); setPreferences(null)
    if (!api) return
    const controller = new AbortController()
    const tracker = new AlertTracker()
    const read = () => api.summary(controller.signal).then(summary => {
      if (controller.signal.aborted) return
      setSummary(summary)
      const fresh = tracker.next(summary.alerts)
      if (!fresh.length) return
      const now = live.current
      if (now.preferences.browser && permission() === 'granted') announce(fresh, now.locale, now.open)
      if (now.preferences.sound) void chime()
    }).catch(() => undefined)
    api.preferences(controller.signal).then(value => { if (!controller.signal.aborted) setPreferences(value) }).catch(() => undefined)
    void read()
    const timer = setInterval(read, POLL_MS)
    return () => { controller.abort(); clearInterval(timer) }
  }, [api])

  async function save(value: AlertPreferences, ask: boolean) {
    if (!api) return
    if (ask && permission() !== 'granted') {
      if (permission() === 'unsupported') return
      const answer = await Notification.requestPermission()
      setAllowed(answer)
      if (answer !== 'granted') return
    }
    const saved = await api.savePreferences(value)
    if (live.current.api === api) setPreferences(saved)
  }
  return { waiting: summary?.waiting ?? 0, summary, preferences, permission: allowed, save }
}
