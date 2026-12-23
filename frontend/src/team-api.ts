/* EXT-03.B/G: organization members and invitations (the owner manages; admins read the members). */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'

export const ROLES = ['OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT'] as const
export type Role = typeof ROLES[number]
export type AssignableRole = Exclude<Role, 'OWNER'>
export type TeamMember = { id: string; email: string; role: Role }
export type SentInvitation = { id: string; email: string; role: AssignableRole; expires_at: string; expired: boolean }
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/
const assignable = (role: Role) => ROLES.includes(role) && role !== 'OWNER'

function member(value: unknown): TeamMember {
  const m = value as TeamMember
  if (!m || !uuid(m.id) || typeof m.email !== 'string' || m.email.length > 254 || !ROLES.includes(m.role)) throw new ApiError(502)
  return { id: m.id, email: m.email, role: m.role }
}

function invitation(value: unknown): SentInvitation {
  const { id, email, role } = member(value), { expires_at, expired } = value as SentInvitation
  if (!assignable(role) || typeof expires_at !== 'string' || Number.isNaN(Date.parse(expires_at)) || typeof expired !== 'boolean') throw new ApiError(502)
  return { id, email, role: role as AssignableRole, expires_at, expired }
}

export class TeamApi {
  #members: string
  #invitations: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#members = `/organizations/${orgId}/members`
    this.#invitations = `/organizations/${orgId}/invitations`
  }

  private async list<T>(path: string, item: (value: unknown) => T, signal?: AbortSignal): Promise<T[]> {
    const r = await this.session.request(path, 'GET', undefined, signal)
    if (!Array.isArray(r) || r.length > 1000) throw new ApiError(502)
    return r.map(item)
  }
  members(signal?: AbortSignal) { return this.list(this.#members, member, signal) }
  /** Those nobody accepted yet. Their links are never shown again. */
  invitations(signal?: AbortSignal) { return this.list(this.#invitations, invitation, signal) }

  /** The token is the secret part of the link to send. It comes once, and replaces the one sent to this email before. */
  async invite(email: string, role: AssignableRole): Promise<SentInvitation & { token: string }> {
    const value = email.trim().toLowerCase()
    if (!EMAIL.test(value) || value.length > 254 || !assignable(role)) throw new ApiError(422)
    const r = await this.session.request(this.#invitations, 'POST', { email: value, role }) as { token: string }
    if (typeof r?.token !== 'string' || !/^[\w-]{43}$/.test(r.token)) throw new ApiError(502)
    return { ...invitation(r), token: r.token }
  }

  async setRole(id: string, role: AssignableRole): Promise<void> {
    if (!uuid(id) || !assignable(role)) throw new ApiError(400)
    await this.session.request(`${this.#members}/${id}`, 'PUT', { role })
  }

  private async drop(path: string, id: string): Promise<void> {
    if (!uuid(id)) throw new ApiError(400)
    await this.session.request(`${path}/${id}`, 'DELETE')
  }
  remove(id: string) { return this.drop(this.#members, id) }
  cancel(id: string) { return this.drop(this.#invitations, id) }
}
