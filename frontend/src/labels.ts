/* What the server's codes mean to a person. The codes themselves stay in the technical details. */
import type { Assistant } from './assistant-api'
import { pending } from './knowledge-api'
import type { DocumentRecord } from './knowledge-api'

export type DocumentState = 'ready' | 'preparing' | 'failed' | 'deleting' | 'deleted'
export function documentState(doc: DocumentRecord): DocumentState {
  if (doc.status === 'DELETED') return 'deleted'
  if (doc.job_status === 'FAILED' || doc.version_status === 'FAILED') return 'failed'
  if (doc.status === 'DELETING') return 'deleting'
  return pending(doc) || doc.version_status !== 'READY' ? 'preparing' : 'ready'
}

/** Staff know a WhatsApp customer by the phone number, which reads from left to right in Arabic too. */
export const customerId = (id: string) => id.replace(/^(\d+)@s\.whatsapp\.net$/, '\u2066+$1\u2069')

/** The look of a badge: good, waiting, or needs somebody. */
export const documentBadge: Record<DocumentState, string> = { ready: 'badge-on', preparing: 'badge-wait', failed: 'badge-off', deleting: '', deleted: '' }
export const assistantBadge = (status: Assistant['status']) => status === 'PUBLISHED' ? 'badge-on' : 'badge-wait'
