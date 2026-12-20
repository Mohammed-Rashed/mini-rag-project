import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'
import type { Page } from './knowledge-api'

export type ApiKey = {
  id: string; name: string; prefix: string; scopes: 'chat:write'[]; assistant_ids: string[];
  created_at: string; revoked_at: string | null; last_used_at: string | null;
}
/** Returned only by create. The secret must never be stored, logged or put in snippets. */
export type IssuedKey = ApiKey & { api_key: string }

export const SECRET = /^mr_live_([a-f0-9]{12})_[A-Za-z0-9_-]{43}$/
const PREFIX = /^[a-f0-9]{12}$/
const time = (v: unknown) => typeof v === 'string' && v.length <= 64 && !Number.isNaN(Date.parse(v))
const optionalTime = (v: unknown) => v === null || time(v)

function decode(value: unknown): ApiKey {
  const k = value as ApiKey
  if (!k || !uuid(k.id) || typeof k.name !== 'string' || !k.name.trim() || k.name.length > 100 ||
      typeof k.prefix !== 'string' || !PREFIX.test(k.prefix) ||
      !Array.isArray(k.scopes) || k.scopes.some(s => s !== 'chat:write') ||
      !Array.isArray(k.assistant_ids) || k.assistant_ids.length > 100 || !k.assistant_ids.every(uuid) ||
      new Set(k.assistant_ids).size !== k.assistant_ids.length ||
      !time(k.created_at) || !optionalTime(k.revoked_at) || !optionalTime(k.last_used_at)) throw new ApiError(502)
  return { id: k.id, name: k.name, prefix: k.prefix, scopes: [...k.scopes], assistant_ids: [...k.assistant_ids],
    created_at: k.created_at, revoked_at: k.revoked_at, last_used_at: k.last_used_at }
}

function part(id: string) { if (!uuid(id)) throw new ApiError(400); return id }

export class IntegrationApi {
  readonly prefix: string
  constructor(private session: DashboardSession, private orgId: string) { this.prefix = `/organizations/${part(orgId)}/api-keys` }

  async list(page: number, signal: AbortSignal): Promise<Page<ApiKey>> {
    if (!Number.isInteger(page) || page < 1 || page > 100000) throw new ApiError(400)
    const r = await this.session.request(`${this.prefix}?page=${page}&page_size=20`, 'GET', undefined, signal) as Page<unknown>
    if (!r || !Array.isArray(r.items) || r.items.length > 20 || r.page !== page || r.page_size !== 20 ||
        !Number.isSafeInteger(r.total_pages) || r.total_pages < 0) throw new ApiError(502)
    const items = r.items.map(decode)
    if (new Set(items.map(k => k.id)).size !== items.length) throw new ApiError(502)
    return { ...r, items }
  }

  /** Never retried automatically: a lost response may still have issued a key. */
  async create(body: { name: string; assistant_ids: string[] }, signal: AbortSignal): Promise<IssuedKey> {
    const name = body.name.trim()
    if (!name || name.length > 100 || body.assistant_ids.length < 1 || body.assistant_ids.length > 100 ||
        new Set(body.assistant_ids).size !== body.assistant_ids.length) throw new ApiError(422)
    body.assistant_ids.forEach(part)
    const value = await this.session.request(this.prefix, 'POST', { name, scopes: ['chat:write'], assistant_ids: body.assistant_ids }, signal) as IssuedKey
    const key = decode(value)
    const secret = value?.api_key
    const match = typeof secret === 'string' ? SECRET.exec(secret) : null
    if (!match || match[1] !== key.prefix || key.revoked_at !== null) throw new ApiError(502)
    return { ...key, api_key: secret }
  }

  async revoke(id: string, signal: AbortSignal) {
    await this.session.request(`${this.prefix}/${part(id)}`, 'DELETE', undefined, signal)
  }
}
