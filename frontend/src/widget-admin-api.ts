import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'

export type WidgetTheme = { name: string; welcome_message: string; primary_color: string; position: 'right' | 'left' }
export type WidgetSettings = {
  id: string; assistant_id: string; public_id: string; enabled: boolean; allowed_origins: string[];
  theme: WidgetTheme; citations: 'none' | 'title' | 'page'; revision: number
}
export type WidgetChanges = Partial<Pick<WidgetSettings, 'enabled' | 'allowed_origins' | 'theme' | 'citations'>>

export const PUBLIC_ID = /^w_[A-Za-z0-9_-]{2,80}$/
const COLOR = /^#[0-9a-fA-F]{6}$/

function decode(value: unknown): WidgetSettings {
  const w = value as WidgetSettings
  const t = w?.theme
  if (!w || !uuid(w.id) || !uuid(w.assistant_id) || typeof w.public_id !== 'string' || !PUBLIC_ID.test(w.public_id) ||
      typeof w.enabled !== 'boolean' || !Array.isArray(w.allowed_origins) || w.allowed_origins.length > 20 ||
      !w.allowed_origins.every(o => typeof o === 'string' && /^https?:\/\/[^/?#\s]+$/.test(o)) ||
      !t || typeof t.name !== 'string' || typeof t.welcome_message !== 'string' || !COLOR.test(t.primary_color) ||
      !['right', 'left'].includes(t.position) || !['none', 'title', 'page'].includes(w.citations) ||
      !Number.isSafeInteger(w.revision) || w.revision < 1) throw new ApiError(502)
  return { id: w.id, assistant_id: w.assistant_id, public_id: w.public_id, enabled: w.enabled,
    allowed_origins: [...w.allowed_origins], citations: w.citations, revision: w.revision,
    theme: { name: t.name, welcome_message: t.welcome_message, primary_color: t.primary_color, position: t.position } }
}

/** Splits free text (one origin per line or comma) into trimmed, de-duplicated entries. */
export function originList(text: string): string[] {
  return [...new Set(text.split(/[\s,]+/).map(v => v.trim().replace(/\/+$/, '')).filter(Boolean))]
}

export function installSnippet(host: string, widget: WidgetSettings, language: string): string {
  const base = new URL(host).origin
  if (!PUBLIC_ID.test(widget.public_id) || !COLOR.test(widget.theme.primary_color)) throw new Error('Invalid widget')
  return `<script src="${base}/widget/v1/widget.js" data-widget-id="${widget.public_id}" ` +
    `data-color="${widget.theme.primary_color}" data-position="${widget.theme.position}" ` +
    `data-lang="${language === 'ar' ? 'ar' : 'en'}" defer></script>`
}

export class WidgetAdminApi {
  constructor(private session: DashboardSession, private orgId: string) { if (!uuid(orgId)) throw new ApiError(400) }

  #path(assistantId: string) {
    if (!uuid(assistantId)) throw new ApiError(400)
    return `/organizations/${this.orgId}/assistants/${assistantId}/widget`
  }

  /** null when the assistant has no widget yet. */
  async get(assistantId: string, signal: AbortSignal): Promise<WidgetSettings | null> {
    try { return decode(await this.session.request(this.#path(assistantId), 'GET', undefined, signal)) }
    catch (error) { if (error instanceof ApiError && error.status === 404) return null; throw error }
  }

  /** expected_revision 0 creates; a stale revision fails with 409 instead of overwriting. */
  async save(assistantId: string, expectedRevision: number, changes: WidgetChanges, signal: AbortSignal): Promise<WidgetSettings> {
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 0) throw new ApiError(400)
    return decode(await this.session.request(this.#path(assistantId), 'PATCH', { expected_revision: expectedRevision, ...changes }, signal))
  }

  async revokeSessions(assistantId: string, signal: AbortSignal): Promise<number> {
    const value = await this.session.request(`${this.#path(assistantId)}/sessions/revoke`, 'POST', undefined, signal) as { revoked?: unknown }
    if (!Number.isSafeInteger(value?.revoked) || (value.revoked as number) < 0) throw new ApiError(502)
    return value.revoked as number
  }
}
