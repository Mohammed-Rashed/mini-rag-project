import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'

// EXT-02.A: verification issuers. The HS256 secret is returned only by create/rotate, once.
export type VerificationIssuer = {
  id: string; name: string; issuer: string; audience: string; version: number; status: 'active' | 'revoked'
  created_at: string; updated_at: string; revoked_at: string | null
}
export type IssuedSecret = { issuer: VerificationIssuer; secret: string }
export const ISSUER_NAME = /^[A-Za-z0-9_-]{1,64}$/
const PUBLIC_ID = /^vi_[A-Za-z0-9_-]{16,36}$/
const SECRET = /^[A-Za-z0-9_-]{32,128}$/
const KEYS = ['id', 'name', 'issuer', 'audience', 'version', 'status', 'created_at', 'updated_at', 'revoked_at']

export function decodeIssuer(value: unknown, withSecret = false): VerificationIssuer {
  const v = value as VerificationIssuer
  const allowed = withSecret ? [...KEYS, 'secret'] : KEYS
  if (!v || typeof v !== 'object' || Object.keys(v).some(k => !allowed.includes(k)) || !uuid(v.id) ||
      typeof v.name !== 'string' || !ISSUER_NAME.test(v.name) || typeof v.issuer !== 'string' || !PUBLIC_ID.test(v.issuer) ||
      v.audience !== 'sanad' || !Number.isSafeInteger(v.version) || v.version < 1 || !['active', 'revoked'].includes(v.status) ||
      typeof v.created_at !== 'string' || typeof v.updated_at !== 'string' ||
      !(v.revoked_at === null || typeof v.revoked_at === 'string') || (v.status === 'revoked') !== (v.revoked_at !== null))
    throw new ApiError(502)
  return { id: v.id, name: v.name, issuer: v.issuer, audience: v.audience, version: v.version, status: v.status,
    created_at: v.created_at, updated_at: v.updated_at, revoked_at: v.revoked_at }
}

function decodeSecret(value: unknown): IssuedSecret {
  const secret = (value as { secret?: unknown })?.secret
  if (typeof secret !== 'string' || !SECRET.test(secret)) throw new ApiError(502)
  return { issuer: decodeIssuer(value, true), secret }
}

/** Example claims the customer's backend signs with HS256 (shown next to the one-time secret). */
export function claimsExample(issuer: VerificationIssuer): string {
  return JSON.stringify({ iss: issuer.issuer, aud: issuer.audience, sub: 'CUSTOMER_ID_IN_YOUR_SYSTEM',
    external_user_id: 'SAME_VALUE_SENT_TO_/api/v1/chat', scope: ['orders.read'], iat: 'now', exp: 'now + 300',
    jti: 'UNIQUE_RANDOM_NONCE' }, null, 2)
}

export class VerificationApi {
  constructor(private session: DashboardSession, private orgId: string) { if (!uuid(orgId)) throw new ApiError(400) }
  #base() { return `/organizations/${this.orgId}/verification-issuers` }
  #item(id: string) { if (!uuid(id)) throw new ApiError(400); return `${this.#base()}/${id}` }

  async list(signal: AbortSignal): Promise<VerificationIssuer[]> {
    const value = await this.session.request(this.#base(), 'GET', undefined, signal) as { items?: unknown }
    if (!Array.isArray(value?.items) || value.items.length > 10) throw new ApiError(502)
    return value.items.map(item => decodeIssuer(item))
  }

  async create(name: string, signal: AbortSignal): Promise<IssuedSecret> {
    if (!ISSUER_NAME.test(name)) throw new ApiError(400)
    return decodeSecret(await this.session.request(this.#base(), 'POST', { name }, signal))
  }

  async rotate(id: string, expectedVersion: number, signal: AbortSignal): Promise<IssuedSecret> {
    if (!Number.isSafeInteger(expectedVersion) || expectedVersion < 1) throw new ApiError(400)
    return decodeSecret(await this.session.request(`${this.#item(id)}/rotate`, 'POST', { expected_version: expectedVersion }, signal))
  }

  async revoke(id: string, expectedVersion: number, signal: AbortSignal): Promise<VerificationIssuer> {
    if (!Number.isSafeInteger(expectedVersion) || expectedVersion < 1) throw new ApiError(400)
    return decodeIssuer(await this.session.request(`${this.#item(id)}/revoke`, 'POST', { expected_version: expectedVersion }, signal))
  }
}
