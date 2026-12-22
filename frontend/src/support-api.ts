/* EXT-03.D: working hours, away message and overdue threshold (owner/admin). Responses are validated. */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'

export const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const
export type Day = typeof DAYS[number]
export type Period = { open: string; close: string }
export type SupportSettings = {
  revision: number; hours_enabled: boolean; timezone: string; weekly: Partial<Record<Day, Period[]>>
  away_message_ar: string | null; away_message_en: string | null; overdue_minutes: number; open_now: boolean
  default_away_message: { ar: string; en: string }
}
export type SupportChanges = Omit<SupportSettings, 'revision' | 'open_now' | 'default_away_message'>
export const TIME = /^([01]\d|2[0-3]):[0-5]\d$|^24:00$/
const text = (v: unknown, max: number) => v === null || (typeof v === 'string' && v.length <= max)

function periods(value: unknown): Partial<Record<Day, Period[]>> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new ApiError(502)
  const result: Partial<Record<Day, Period[]>> = {}
  for (const [day, list] of Object.entries(value)) {
    if (!(DAYS as readonly string[]).includes(day) || !Array.isArray(list) || list.length > 3 ||
        !list.every(p => p && TIME.test(p.open) && TIME.test(p.close))) throw new ApiError(502)
    result[day as Day] = list.map(p => ({ open: p.open, close: p.close }))
  }
  return result
}

export function supportSettings(value: unknown): SupportSettings {
  const s = value as SupportSettings
  if (!s || !Number.isSafeInteger(s.revision) || s.revision < 0 || typeof s.hours_enabled !== 'boolean' ||
      typeof s.timezone !== 'string' || s.timezone.length > 64 || !text(s.away_message_ar, 500) || !text(s.away_message_en, 500) ||
      !Number.isSafeInteger(s.overdue_minutes) || s.overdue_minutes < 1 || s.overdue_minutes > 1440 ||
      typeof s.open_now !== 'boolean' || !s.default_away_message || typeof s.default_away_message.ar !== 'string' ||
      typeof s.default_away_message.en !== 'string') throw new ApiError(502)
  return { revision: s.revision, hours_enabled: s.hours_enabled, timezone: s.timezone, weekly: periods(s.weekly),
    away_message_ar: s.away_message_ar, away_message_en: s.away_message_en, overdue_minutes: s.overdue_minutes,
    open_now: s.open_now, default_away_message: { ar: s.default_away_message.ar, en: s.default_away_message.en } }
}

export class SupportApi {
  #path: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#path = `/organizations/${orgId}/support-settings`
  }

  async get(signal?: AbortSignal) {
    return supportSettings(await this.session.request(this.#path, 'GET', undefined, signal))
  }

  async save(revision: number, changes: SupportChanges, signal?: AbortSignal) {
    for (const list of Object.values(changes.weekly))
      if (list?.some(p => !TIME.test(p.open) || !TIME.test(p.close) || p.close <= p.open)) throw new ApiError(422)
    if (!Number.isSafeInteger(changes.overdue_minutes) || changes.overdue_minutes < 1 || changes.overdue_minutes > 1440)
      throw new ApiError(422)
    const body = { expected_revision: revision, ...changes,
      away_message_ar: changes.away_message_ar?.trim() || null, away_message_en: changes.away_message_en?.trim() || null }
    return supportSettings(await this.session.request(this.#path, 'PUT', body, signal))
  }
}
