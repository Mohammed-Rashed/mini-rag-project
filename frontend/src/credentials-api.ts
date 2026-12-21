import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'

// EXT-01.3.D: write-only org credentials. Secrets go up once and never come back down;
// the decoder rejects any response that carries a token-like field.
export type OrgCredential = {
  id: string; name: string; origin: string; version: number; status: 'active' | 'revoked'
  created_at: string; updated_at: string; revoked_at: string | null
}
export const CREDENTIAL_NAME = /^[A-Za-z0-9_-]{1,64}$/
export const CREDENTIAL_ORIGIN = /^https:\/\/[a-z0-9.-]{1,253}$/
export const CREDENTIAL_TOKEN = /^[\x21-\x7e]{1,2048}$/
const KEYS = ['id', 'name', 'origin', 'version', 'status', 'created_at', 'updated_at', 'revoked_at']

export function decodeCredential(value: unknown): OrgCredential {
  const c = value as OrgCredential
  if (!c || typeof c !== 'object' || Object.keys(c).some(k => !KEYS.includes(k)) || !uuid(c.id) ||
      typeof c.name !== 'string' || !CREDENTIAL_NAME.test(c.name) || typeof c.origin !== 'string' || !CREDENTIAL_ORIGIN.test(c.origin) ||
      !Number.isSafeInteger(c.version) || c.version < 1 || !['active', 'revoked'].includes(c.status) ||
      typeof c.created_at !== 'string' || typeof c.updated_at !== 'string' ||
      !(c.revoked_at === null || typeof c.revoked_at === 'string') || (c.status === 'revoked') !== (c.revoked_at !== null))
    throw new ApiError(502)
  return { id: c.id, name: c.name, origin: c.origin, version: c.version, status: c.status,
    created_at: c.created_at, updated_at: c.updated_at, revoked_at: c.revoked_at }
}

/** Normalizes "api.example.com" or "https://API.example.com/" to "https://api.example.com". */
export function originOf(text: string): string | null {
  const value = text.trim().toLowerCase().replace(/\/+$/, '')
  const candidate = value.startsWith('https://') ? value : value.includes('://') ? '' : `https://${value}`
  return CREDENTIAL_ORIGIN.test(candidate) ? candidate : null
}

export class CredentialsApi {
  constructor(private session: DashboardSession, private orgId: string) { if (!uuid(orgId)) throw new ApiError(400) }
  #base() { return `/organizations/${this.orgId}/credentials` }
  #item(id: string) { if (!uuid(id)) throw new ApiError(400); return `${this.#base()}/${id}` }

  async list(signal: AbortSignal): Promise<OrgCredential[]> {
    const value = await this.session.request(this.#base(), 'GET', undefined, signal) as { items?: unknown }
    if (!Array.isArray(value?.items) || value.items.length > 50) throw new ApiError(502)
    return value.items.map(decodeCredential)
  }

  async create(name: string, origin: string, token: string, signal: AbortSignal): Promise<OrgCredential> {
    if (!CREDENTIAL_NAME.test(name) || !CREDENTIAL_ORIGIN.test(origin) || !CREDENTIAL_TOKEN.test(token)) throw new ApiError(400)
    return decodeCredential(await this.session.request(this.#base(), 'POST', { name, origin, token }, signal))
  }

  async rotate(id: string, expectedVersion: number, token: string, signal: AbortSignal): Promise<OrgCredential> {
    if (!Number.isSafeInteger(expectedVersion) || expectedVersion < 1 || !CREDENTIAL_TOKEN.test(token)) throw new ApiError(400)
    return decodeCredential(await this.session.request(`${this.#item(id)}/rotate`, 'POST', { expected_version: expectedVersion, token }, signal))
  }

  async revoke(id: string, expectedVersion: number, signal: AbortSignal): Promise<OrgCredential> {
    if (!Number.isSafeInteger(expectedVersion) || expectedVersion < 1) throw new ApiError(400)
    return decodeCredential(await this.session.request(`${this.#item(id)}/revoke`, 'POST', { expected_version: expectedVersion }, signal))
  }
}
