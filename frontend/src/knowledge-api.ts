import { ApiError, DashboardSession } from './session'

export type KnowledgeBase = { id: string; public_id: string; name: string; status: string; content_epoch: number }
/** EXT-07.D: what staff wrote for a question without an answer. It is a document like any other. */
export type AnswerText = { question: string; answer: string }
export type WrittenAnswer = AnswerText & { document_id: string; version_no: number; state: 'preparing' | 'ready' | 'failed' }
export type DocumentRecord = {
  document_id: string; kb_id: string; name: string; mime: string; checksum: string; status: string;
  active_version_id: string | null; version_id: string; version_no: number; version_status: string;
  job_id: string | null; job_status: string | null; job_attempts: number; error_code: string | null;
  written_answer?: WrittenAnswer | null;
}
export type Page<T> = { items: T[]; page: number; page_size: number; total_pages: number }
export const uuid = (value: unknown): value is string => typeof value === 'string' && /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i.test(value)
const text = (value: unknown): value is string => typeof value === 'string' && value.length > 0
function kb(value: unknown): KnowledgeBase {
  const item = value as KnowledgeBase
  if (!item || !uuid(item.id) || !text(item.name) || !text(item.public_id) || !text(item.status) ||
      !Number.isSafeInteger(item.content_epoch) || item.content_epoch < 0) throw new ApiError(502)
  return item
}
export function writtenAnswer(value: unknown): WrittenAnswer {
  const item = value as WrittenAnswer
  if (!item || !uuid(item.document_id) || !Number.isSafeInteger(item.version_no) || item.version_no < 1 || !text(item.question) ||
      !text(item.answer) || !['preparing', 'ready', 'failed'].includes(item.state)) throw new ApiError(502)
  return item
}
function document(value: unknown, kbId: string): DocumentRecord {
  const item = value as DocumentRecord
  if (!item || !uuid(item.document_id) || item.kb_id !== kbId || !uuid(item.version_id) ||
      !text(item.name) || !text(item.mime) || !text(item.checksum) || !text(item.status) || !text(item.version_status) ||
      !Number.isSafeInteger(item.version_no) || item.version_no < 1 || !Number.isSafeInteger(item.job_attempts) || item.job_attempts < 0 ||
      !(item.active_version_id === null || uuid(item.active_version_id)) || !(item.job_id === null || uuid(item.job_id)) ||
      !(item.job_status === null || text(item.job_status)) || !(item.error_code === null || text(item.error_code))) throw new ApiError(502)
  if (item.written_answer) writtenAnswer(item.written_answer)
  return item
}
function page<T>(value: unknown, decode: (item: unknown) => T, id: (item: T) => string, expectedPage: number): Page<T> {
  const result = value as Page<unknown>
  if (!result || !Array.isArray(result.items) || result.items.length > 20 || result.page !== expectedPage ||
      result.page_size !== 20 || !Number.isSafeInteger(result.total_pages) || result.total_pages < 0) throw new ApiError(502)
  const items = result.items.map(decode)
  if (new Set(items.map(id)).size !== items.length) throw new ApiError(502)
  return { ...result, items }
}
function part(id: string) { if (!uuid(id)) throw new ApiError(400); return id }
function pageNumber(value: number) { if (!Number.isInteger(value) || value < 1 || value > 100000) throw new ApiError(400); return value }

export class KnowledgeApi {
  readonly prefix: string
  constructor(private session: DashboardSession, orgId: string) { this.prefix = `/organizations/${part(orgId)}` }
  async knowledgeBases(number: number, signal: AbortSignal) {
    return page(await this.session.request(`${this.prefix}/knowledge-bases?page=${pageNumber(number)}&page_size=20`, 'GET', undefined, signal), kb, item => item.id, number)
  }
  async knowledgeBase(id: string, signal: AbortSignal) {
    const item = kb(await this.session.request(`${this.prefix}/knowledge-bases/${part(id)}`, 'GET', undefined, signal))
    if (item.id !== id) throw new ApiError(502)
    return item
  }
  async create(name: string, publicId: string, signal: AbortSignal) {
    return kb(await this.session.request(`${this.prefix}/knowledge-bases`, 'POST', { name, public_id: publicId }, signal))
  }
  async documents(kbId: string, number: number, signal: AbortSignal) {
    return page(await this.session.request(`${this.prefix}/knowledge-bases/${part(kbId)}/documents?page=${pageNumber(number)}&page_size=20`, 'GET', undefined, signal),
      item => document(item, kbId), item => item.document_id, number)
  }
  async upload(kbId: string, file: File, signal: AbortSignal) {
    const extension = file.name.toLowerCase().split('.').pop()
    if (!['txt', 'pdf'].includes(extension || '') || !file.size) throw new ApiError(415)
    const data = new FormData()
    data.append('file', new Blob([file], { type: extension === 'pdf' ? 'application/pdf' : 'text/plain' }), file.name)
    return document(await this.session.request(`${this.prefix}/knowledge-bases/${part(kbId)}/documents`, 'POST', data, signal), kbId)
  }
  async retry(documentId: string, signal: AbortSignal) {
    await this.session.request(`${this.prefix}/documents/${part(documentId)}/retry`, 'POST', {}, signal)
  }
  async remove(documentId: string, signal: AbortSignal) {
    await this.session.request(`${this.prefix}/documents/${part(documentId)}`, 'DELETE', undefined, signal)
  }
  /** Answers the question behind an unanswered reply of the assistant, from the questions report. */
  async answerQuestion(messageId: string, body: AnswerText, signal: AbortSignal) {
    return writtenAnswer(await this.session.request(`${this.prefix}/reports/questions/unanswered/${part(messageId)}/answer`, 'POST', body, signal))
  }
  async editAnswer(current: WrittenAnswer, body: AnswerText, signal: AbortSignal) {
    return writtenAnswer(await this.session.request(`${this.prefix}/documents/${part(current.document_id)}/answer`, 'PUT',
      { ...body, version_no: current.version_no }, signal))
  }
  /** The answer as it is now, or null after its document was deleted. */
  async answer(documentId: string, signal: AbortSignal) {
    const record = await this.session.request(`${this.prefix}/documents/${part(documentId)}`, 'GET', undefined, signal) as DocumentRecord | null
    return record?.written_answer ? writtenAnswer(record.written_answer) : null
  }
}

/** The server wants a Latin name that is unique in the company. Nobody needs to see it, so it is made up from the shown name. */
export const newPublicId = (name: string) => name.replace(/[^A-Za-z0-9]/g, '').slice(0, 50) + crypto.randomUUID().slice(0, 6)

export const pending = (document: DocumentRecord) => ['QUEUED', 'PROCESSING', 'RETRY_WAIT'].includes(document.job_status || '') ||
  document.status === 'DELETING' && document.job_status !== 'FAILED'
export const canRetry = (document: DocumentRecord, role: string) => document.status !== 'DELETED' && document.job_status === 'FAILED' &&
  (document.status === 'DELETING' ? ['OWNER', 'ADMIN'].includes(role) : ['OWNER', 'ADMIN', 'EDITOR'].includes(role))
