/* EXT-03.B: organization members (owners manage; admins read). */
import { ApiError } from './session'
import type { DashboardSession } from './session'
import { uuid } from './knowledge-api'

export const ROLES = ['OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT'] as const
export type Role = typeof ROLES[number]
export type AssignableRole = Exclude<Role, 'OWNER'>
export type TeamMember = { id: string; email: string; role: Role }
const EMAIL = /^[^@\s]+@[^@\s]+\.[^@\s]+$/

function member(value: unknown): TeamMember {
  const m = value as TeamMember
  if (!m || !uuid(m.id) || typeof m.email !== 'string' || m.email.length > 254 || !ROLES.includes(m.role)) throw new ApiError(502)
  return { id: m.id, email: m.email, role: m.role }
}

export class TeamApi {
  #prefix: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.#prefix = `/organizations/${orgId}/members`
  }

  async list(signal?: AbortSignal): Promise<TeamMember[]> {
    const r = await this.session.request(this.#prefix, 'GET', undefined, signal)
    if (!Array.isArray(r) || r.length > 1000) throw new ApiError(502)
    return r.map(member)
  }

  async add(email: string, role: AssignableRole): Promise<TeamMember> {
    const value = email.trim().toLowerCase()
    if (!EMAIL.test(value) || value.length > 254 || !ROLES.includes(role) || role === ('OWNER' as Role)) throw new ApiError(422)
    return member(await this.session.request(this.#prefix, 'POST', { email: value, role }))
  }

  async setRole(id: string, role: AssignableRole): Promise<void> {
    if (!uuid(id) || !ROLES.includes(role) || role === ('OWNER' as Role)) throw new ApiError(400)
    await this.session.request(`${this.#prefix}/${id}`, 'PUT', { role })
  }

  async remove(id: string): Promise<void> {
    if (!uuid(id)) throw new ApiError(400)
    await this.session.request(`${this.#prefix}/${id}`, 'DELETE')
  }
}
