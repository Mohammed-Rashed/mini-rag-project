import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'

export type WhatsAppNumber = {
  id: string; assistant_id: string; display_name: string
  status: 'pending_qr' | 'connected' | 'disconnected' | 'paused'
  customer_identity: false; revision: number; created_at: string
}
const keys = ['id', 'assistant_id', 'display_name', 'status', 'customer_identity', 'revision', 'created_at']
export function decodeNumber(value: unknown): WhatsAppNumber {
  const v = value as WhatsAppNumber
  if (!v || typeof v !== 'object' || Object.keys(v).some(k => !keys.includes(k)) || !uuid(v.id) || !uuid(v.assistant_id) ||
    typeof v.display_name !== 'string' || !v.display_name.trim() || v.display_name.length > 80 ||
    !['pending_qr', 'connected', 'disconnected', 'paused'].includes(v.status) || v.customer_identity !== false ||
    !Number.isSafeInteger(v.revision) || v.revision < 1 || typeof v.created_at !== 'string') throw new ApiError(502)
  return { id: v.id, assistant_id: v.assistant_id, display_name: v.display_name, status: v.status,
    customer_identity: false, revision: v.revision, created_at: v.created_at }
}

export class WhatsAppApi {
  private base: string
  constructor(private session: DashboardSession, orgId: string) {
    if (!uuid(orgId)) throw new ApiError(400)
    this.base = `/organizations/${orgId}/whatsapp-numbers`
  }
  private item(id: string) { if (!uuid(id)) throw new ApiError(400); return `${this.base}/${id}` }
  async list(signal: AbortSignal) {
    const result = await this.session.request(this.base, 'GET', undefined, signal) as { items: unknown[] }
    if (!result || !Array.isArray(result.items) || result.items.length > 100) throw new ApiError(502)
    const numbers = result.items.map(decodeNumber)
    if (new Set(numbers.map(v => v.id)).size !== numbers.length) throw new ApiError(502)
    return numbers
  }
  async create(requestId: string, displayName: string, assistantId: string, signal: AbortSignal) {
    if (!uuid(requestId) || !uuid(assistantId) || !displayName.trim() || displayName.trim().length > 80) throw new ApiError(400)
    return decodeNumber(await this.session.request(this.base, 'POST', { request_id: requestId, display_name: displayName.trim(),
      assistant_id: assistantId, accept_unofficial_risk: true }, signal))
  }
  async status(id: string, signal: AbortSignal) {
    return decodeNumber(await this.session.request(this.item(id) + '/status', 'POST', undefined, signal))
  }
  async action(number: WhatsAppNumber, action: 'connect' | 'pause' | 'delete', signal: AbortSignal) {
    const path = this.item(number.id) + (action === 'delete' ? '' : '/' + action)
    const result = await this.session.request(path, action === 'delete' ? 'DELETE' : 'POST',
      { expected_revision: number.revision }, signal)
    if (action === 'delete') {
      if ((result as { deleted?: unknown })?.deleted !== true) throw new ApiError(502)
      return null
    }
    if (action === 'pause') return { number: decodeNumber(result), qr: null }
    const v = result as { number: unknown; qr: unknown }
    if (!v || !(v.qr === null || typeof v.qr === 'string' && v.qr.length <= 350000 &&
      /^data:image\/png;base64,iVBORw0KGgo[A-Za-z0-9+/=]*$/.test(v.qr))) throw new ApiError(502)
    return { number: decodeNumber(v.number), qr: v.qr as string | null }
  }
}
