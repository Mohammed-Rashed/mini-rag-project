import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'

export type WidgetTheme = { name: string; welcome_message: string; primary_color: string; position: 'right' | 'left' }
export type WidgetSettings = {
  id: string; assistant_id: string; public_id: string; enabled: boolean; allowed_origins: string[];
  theme: WidgetTheme; citations: 'none' | 'title' | 'page'; revision: number
  /** EXT-09.A: UTC-day caps; null means only the organization limits apply. */
  daily_message_limit: number | null; daily_cost_limit_micro: number | null
  today: { day: string; messages: number; cost_micro: number }
  /** EXT-09.C: verification issuer for identified visitors; null keeps the widget anonymous-only. */
  verification_issuer_id: string | null
  /** EXT-09.B: invisible Cloudflare Turnstile before each new visitor session; available once the operator sets keys. */
  bot_check: boolean; bot_check_available: boolean
}
export type WidgetChanges = Partial<Pick<WidgetSettings, 'enabled' | 'allowed_origins' | 'theme' | 'citations' | 'verification_issuer_id' | 'bot_check' |
  'daily_message_limit' | 'daily_cost_limit_micro'>>

export const PUBLIC_ID = /^w_[A-Za-z0-9_-]{2,80}$/
const COLOR = /^#[0-9a-fA-F]{6}$/
export const MAX_DAILY_MESSAGES = 1_000_000
export const MAX_DAILY_COST_MICRO = 1_000_000_000_000
const count = (v: unknown): v is number => Number.isSafeInteger(v) && (v as number) >= 0
const cap = (v: unknown, max: number) => v === null || (Number.isSafeInteger(v) && (v as number) >= 1 && (v as number) <= max)

/** Blank means no cap. Whole messages only. */
export function messageCap(text: string): number | null | undefined {
  const v = text.trim()
  if (!v) return null
  if (!/^\d{1,7}$/.test(v)) return undefined
  const n = Number(v)
  return n >= 1 && n <= MAX_DAILY_MESSAGES ? n : undefined
}

/** Dollars (up to 4 decimals) to micro-USD; blank means no cap. */
export function costCap(text: string): number | null | undefined {
  const v = text.trim()
  if (!v) return null
  const m = /^(\d{1,6})(?:\.(\d{1,4}))?$/.exec(v)
  if (!m) return undefined
  const micro = Number(m[1]) * 1e6 + Number((m[2] ?? '').padEnd(4, '0')) * 100
  return micro >= 1 && micro <= MAX_DAILY_COST_MICRO ? micro : undefined
}

export function dollars(micro: number | null): string {
  return micro === null ? '' : String(micro / 1e6)
}

function decode(value: unknown): WidgetSettings {
  const w = value as WidgetSettings
  const t = w?.theme
  if (!w || !uuid(w.id) || !uuid(w.assistant_id) || typeof w.public_id !== 'string' || !PUBLIC_ID.test(w.public_id) ||
      typeof w.enabled !== 'boolean' || !Array.isArray(w.allowed_origins) || w.allowed_origins.length > 20 ||
      !w.allowed_origins.every(o => typeof o === 'string' && /^https?:\/\/[^/?#\s]+$/.test(o)) ||
      !t || typeof t.name !== 'string' || typeof t.welcome_message !== 'string' || !COLOR.test(t.primary_color) ||
      !['right', 'left'].includes(t.position) || !['none', 'title', 'page'].includes(w.citations) ||
      !Number.isSafeInteger(w.revision) || w.revision < 1 || !cap(w.daily_message_limit, MAX_DAILY_MESSAGES) ||
      !cap(w.daily_cost_limit_micro, MAX_DAILY_COST_MICRO) || !w.today || typeof w.today.day !== 'string' ||
      !/^\d{4}-\d{2}-\d{2}$/.test(w.today.day) || !count(w.today.messages) || !count(w.today.cost_micro) ||
      !(w.verification_issuer_id == null || uuid(w.verification_issuer_id)) ||
      !(w.bot_check === undefined || typeof w.bot_check === 'boolean') ||
      !(w.bot_check_available === undefined || typeof w.bot_check_available === 'boolean')) throw new ApiError(502)
  return { id: w.id, assistant_id: w.assistant_id, public_id: w.public_id, enabled: w.enabled,
    allowed_origins: [...w.allowed_origins], citations: w.citations, revision: w.revision,
    daily_message_limit: w.daily_message_limit, daily_cost_limit_micro: w.daily_cost_limit_micro,
    today: { day: w.today.day, messages: w.today.messages, cost_micro: w.today.cost_micro },
    verification_issuer_id: w.verification_issuer_id ?? null,
    bot_check: w.bot_check === true, bot_check_available: w.bot_check_available === true,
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

/** EXT-09.C: what the customer's page adds for logged-in shoppers; the assertion is signed on their server. */
export function identitySnippet(): string {
  return `<script>
  // Only for logged-in customers. Your server signs a fresh assertion each call (see the claims example);
  // never put the issuer secret in the page.
  window.SanadIdentity = function () {
    return fetch('/sanad/identity', { credentials: 'same-origin' }).then(function (r) { return r.text(); });
  };
  // On logout: SanadWidget.signOut();
</script>`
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
