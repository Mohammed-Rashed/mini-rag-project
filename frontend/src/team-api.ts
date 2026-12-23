/* EXT-03.B/G: organization members and invitations (the owner manages; admins read the members). */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'

export const ROLES = ['OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT'] as const
export type Role = typeof ROLES[number]
export type AssignableRole = Exclude<Role, 'OWNER'>
export type TeamMember = { id: string; email: string; role: Role }
/** Somebody whose link was not used yet, whatever it opens. */
export type Invited = { id: string; email: string; expires_at: string; expired: boolean }
export type SentInvitation = Invited & { role: AssignableRole }
const assignable = (role: Role) => ROLES.includes(role) && role !== 'OWNER'

function member(value: unknown): TeamMember {
  const m = value as TeamMember
  if (!m || !uuid(m.id) || typeof m.email !== 'string' || m.email.length > 254 || !ROLES.includes(m.role)) throw new ApiError(502)
  return { id: m.id, email: m.email, role: m.role }
}

export function invited(value: unknown): Invited {
  const i = value as Invited
  if (!i || !uuid(i.id) || typeof i.email !== 'string' || i.email.length > 254 || typeof i.expires_at !== 'string' ||
      Number.isNaN(Date.parse(i.expires_at)) || typeof i.expired !== 'boolean') throw new ApiError(502)
  return { id: i.id, email: i.email, expires_at: i.expires_at, expired: i.expired }
}

/** The secret part of a link to send. It comes once. */
export function linkToken(value: unknown): string {
  const { token } = value as { token: string }
  if (typeof token !== 'string' || !/^[\w-]{43}$/.test(token)) throw new ApiError(502)
  return token
}

export function emailToSend(typed: string): string {
  const email = typed.trim().toLowerCase()
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email) || email.length > 254) throw new ApiError(422)
  return email
}

function invitation(value: unknown): SentInvitation {
  const one = invited(value), { role } = value as SentInvitation
  if (!assignable(role)) throw new ApiError(502)
  return { ...one, role }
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

  /** The new link replaces the one sent to this email before. */
  async invite(email: string, role: AssignableRole): Promise<SentInvitation & { token: string }> {
    if (!assignable(role)) throw new ApiError(422)
    const r = await this.session.request(this.#invitations, 'POST', { email: emailToSend(email), role })
    return { ...invitation(r), token: linkToken(r) }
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
