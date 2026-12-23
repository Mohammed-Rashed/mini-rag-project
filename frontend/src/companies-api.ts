/* EXT-03.H: the companies on this platform, for the owner of the company that runs it. */
import { uuid } from './knowledge-api'
import { SLUG } from './routes'
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { emailToSend, invited, linkToken } from './team-api'
import type { Invited } from './team-api'

export type Company = { id: string; name: string; slug: string; owner: string; created_at: string }
export type CompanyInvitation = Invited & { name: string; slug: string }
const named = (c: { name: string; slug: string }) => typeof c?.name === 'string' && c.name !== '' && SLUG.test(c.slug)

function company(value: unknown): Company {
  const c = value as Company
  if (!named(c) || !uuid(c.id) || typeof c.owner !== 'string' || typeof c.created_at !== 'string' || Number.isNaN(Date.parse(c.created_at))) throw new ApiError(502)
  return { id: c.id, name: c.name, slug: c.slug, owner: c.owner, created_at: c.created_at }
}

function invitation(value: unknown): CompanyInvitation {
  const c = value as CompanyInvitation
  if (!named(c)) throw new ApiError(502)
  return { ...invited(c), name: c.name, slug: c.slug }
}

/** The name in links that a Latin name suggests. An Arabic one suggests nothing, so somebody types it. */
export const suggestedSlug = (name: string) => name.normalize('NFKD').toLowerCase().replace(/[\u0300-\u036f'’]/g, '').replace(/[^a-z0-9]+/g, '-')
  .slice(0, 63).replace(/^-|-$/g, '')

export class CompaniesApi {
  #path: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#path = `/organizations/${orgId}/companies`
  }

  /** Those that started, and those whose owner has not joined yet. */
  async list(signal?: AbortSignal): Promise<[Company[], CompanyInvitation[]]> {
    const r = await this.session.request(this.#path, 'GET', undefined, signal) as { companies: unknown; invitations: unknown }
    if (!Array.isArray(r?.companies) || !Array.isArray(r.invitations)) throw new ApiError(502)
    return [r.companies.map(company), r.invitations.map(invitation)]
  }

  /** The token is the secret part of the link to send to whoever will own the company, which starts when they join. */
  async invite(name: string, slug: string, email: string): Promise<CompanyInvitation & { token: string }> {
    if (!SLUG.test(slug)) throw new ApiError(422, 'company_slug')
    if (!name.trim()) throw new ApiError(422)
    const r = await this.session.request(this.#path, 'POST', { name: name.trim(), slug, email: emailToSend(email) })
    return { ...invitation(r), token: linkToken(r) }
  }

  async cancel(id: string): Promise<void> {
    if (!uuid(id)) throw new ApiError(400)
    await this.session.request(`${this.#path}/invitations/${id}`, 'DELETE')
  }
}
