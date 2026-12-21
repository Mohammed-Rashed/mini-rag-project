import { ApiError, DashboardSession } from './session'
import { uuid } from './knowledge-api'
import type { Page } from './knowledge-api'

// EXT-01.3.B: client for the EXT-01.3.A org tool catalog. The server is the authority for
// every rule; these checks only give early, field-level feedback in the editor.
export type Scalar = 'string' | 'integer' | 'boolean'
export type OutputType = 'string' | 'integer' | 'number' | 'boolean' | 'array'
export type ToolParameter = {
  name: string; query_name: string | null; type: Scalar; description: string; required: boolean
  default: string | number | boolean | null; enum: (string | number)[] | null
  min_length: number | null; max_length: number | null; minimum: number | null; maximum: number | null
}
export type OutputField = {
  name: string; path: string[]; type: OutputType; required: boolean; max_length: number | null
  max_items: number | null; item_type: Exclude<OutputType, 'array'> | null; items: OutputField[] | null
}
export type ToolDefinition = {
  url: string; credential_ref: string | null; timeout_seconds: number; max_response_bytes: number
  parameters: ToolParameter[]; fixed_query: Record<string, string>; output: { fields: OutputField[] }
  /** EXT-02.B: private tool; the verified customer's id is added server-side as query_name. */
  customer: { operation: string; query_name: string } | null
}
export type Tool = {
  id: string; name: string; description: string; enabled: boolean; revision: number; created_at: string
  destination: 'approved' | 'pending_approval'; definition: ToolDefinition
}
export type Grant = { grant_id: string; granted_at: string; tool: Tool }
export type PreviewResult = {
  request_id: string; tool_name: string; tool_revision: number; assistant_id: string | null
  result: Record<string, unknown>; truncated: string[]
}
export type ToolBody = { name: string; description: string; enabled: boolean; definition: ToolDefinition }

export const TOOL_NAME = /^[a-z][a-z0-9_]{0,63}$/
export const FIELD_NAME = /^[a-z][a-z0-9_]{0,31}$/
export const QUERY_NAME = /^[A-Za-z0-9_.-]{1,64}$/
const SCALARS = ['string', 'integer', 'boolean']
const OUTPUTS = ['string', 'integer', 'number', 'boolean', 'array']
const int = (v: unknown) => Number.isSafeInteger(v)
const intOrNull = (v: unknown) => v === null || int(v)
const text = (v: unknown, max: number) => typeof v === 'string' && v.length <= max

function decodeParameter(value: unknown): ToolParameter {
  const p = value as ToolParameter
  if (!p || typeof p.name !== 'string' || !FIELD_NAME.test(p.name) || !(p.query_name === null || (typeof p.query_name === 'string' && QUERY_NAME.test(p.query_name))) || !SCALARS.includes(p.type) || !text(p.description, 200) ||
      typeof p.required !== 'boolean' || !(p.default === null || ['string', 'number', 'boolean'].includes(typeof p.default)) ||
      !(p.enum === null || (Array.isArray(p.enum) && p.enum.length >= 1 && p.enum.length <= 20 && p.enum.every(e => typeof e === 'string' || int(e)))) ||
      ![p.min_length, p.max_length, p.minimum, p.maximum].every(intOrNull)) throw new ApiError(502)
  return { name: p.name, query_name: p.query_name, type: p.type, description: p.description, required: p.required, default: p.default,
    enum: p.enum && [...p.enum], min_length: p.min_length, max_length: p.max_length, minimum: p.minimum, maximum: p.maximum }
}

function decodeField(value: unknown, depth = 0): OutputField {
  const f = value as OutputField
  if (!f || typeof f.name !== 'string' || !FIELD_NAME.test(f.name) || !Array.isArray(f.path) || f.path.length < 1 || f.path.length > 6 ||
      !f.path.every(k => text(k, 64) && k.length > 0) || !OUTPUTS.includes(f.type) || typeof f.required !== 'boolean' ||
      ![f.max_length, f.max_items].every(intOrNull) || !(f.item_type === null || OUTPUTS.slice(0, 4).includes(f.item_type)) ||
      !(f.items === null || (Array.isArray(f.items) && depth === 0 && f.items.length <= 16))) throw new ApiError(502)
  return { name: f.name, path: [...f.path], type: f.type, required: f.required, max_length: f.max_length, max_items: f.max_items,
    item_type: f.item_type, items: f.items && f.items.map(item => decodeField(item, depth + 1)) }
}

export const OPERATION = /^[a-z0-9][a-z0-9_.:-]{0,63}$/

export function decodeTool(value: unknown): Tool {
  const t = value as Tool
  const d = t?.definition
  const c = d?.customer
  if (!t || !uuid(t.id) || !TOOL_NAME.test(t.name) || !text(t.description, 500) || typeof t.enabled !== 'boolean' ||
      !int(t.revision) || t.revision < 1 || typeof t.created_at !== 'string' || !['approved', 'pending_approval'].includes(t.destination) ||
      !d || !text(d.url, 2048) || !d.url.startsWith('https://') || !(d.credential_ref === null || text(d.credential_ref, 64)) ||
      !int(d.timeout_seconds) || !int(d.max_response_bytes) || !Array.isArray(d.parameters) || d.parameters.length > 10 ||
      !d.fixed_query || typeof d.fixed_query !== 'object' || Array.isArray(d.fixed_query) ||
      !Object.entries(d.fixed_query).every(([k, v]) => QUERY_NAME.test(k) && text(v, 200)) ||
      !Array.isArray(d.output?.fields) || d.output.fields.length < 1 || d.output.fields.length > 32 ||
      !(c == null || (typeof c === 'object' && typeof c.operation === 'string' && OPERATION.test(c.operation) &&
        typeof c.query_name === 'string' && QUERY_NAME.test(c.query_name)))) throw new ApiError(502)
  return { id: t.id, name: t.name, description: t.description, enabled: t.enabled, revision: t.revision, created_at: t.created_at,
    destination: t.destination, definition: { url: d.url, credential_ref: d.credential_ref, timeout_seconds: d.timeout_seconds,
      max_response_bytes: d.max_response_bytes, parameters: d.parameters.map(decodeParameter), fixed_query: { ...d.fixed_query },
      output: { fields: d.output.fields.map(f => decodeField(f)) },
      customer: c ? { operation: c.operation, query_name: c.query_name } : null } }
}

function decodePage(value: unknown, expectedPage: number): Page<Tool> {
  const p = value as Page<unknown>
  if (!p || !Array.isArray(p.items) || p.page !== expectedPage || !int(p.page_size) || !int(p.total_pages) || p.total_pages < 0)
    throw new ApiError(502)
  const items = p.items.map(decodeTool)
  if (new Set(items.map(i => i.id)).size !== items.length) throw new ApiError(502)
  return { items, page: p.page, page_size: p.page_size, total_pages: p.total_pages }
}

function decodeGrant(value: unknown): Grant {
  const g = value as Grant
  if (!g || !uuid(g.grant_id) || typeof g.granted_at !== 'string') throw new ApiError(502)
  return { grant_id: g.grant_id, granted_at: g.granted_at, tool: decodeTool(g.tool) }
}

function decodePreview(value: unknown): PreviewResult {
  const r = value as PreviewResult
  if (!r || !uuid(r.request_id) || !TOOL_NAME.test(r.tool_name) || !int(r.tool_revision) || !(r.assistant_id === null || uuid(r.assistant_id)) ||
      !r.result || typeof r.result !== 'object' || Array.isArray(r.result) || !Array.isArray(r.truncated) ||
      !r.truncated.every(v => text(v, 80))) throw new ApiError(502)
  return { request_id: r.request_id, tool_name: r.tool_name, tool_revision: r.tool_revision, assistant_id: r.assistant_id,
    result: r.result, truncated: [...r.truncated] }
}

// ---- Editor drafts: every input is text so partially typed values never crash the form.
export type ParameterDraft = { name: string; query_name: string; type: Scalar; description: string; required: boolean
  default: string; enum: string; min: string; max: string }
export type FieldDraft = { name: string; path: string; type: OutputType; required: boolean; max_length: string
  max_items: string; item_type: '' | Exclude<OutputType, 'array'>; items: FieldDraft[] }
export type ToolDraft = { name: string; description: string; enabled: boolean; url: string; credential_ref: string
  timeout: string; max_bytes: string; parameters: ParameterDraft[]; fixed_query: string; fields: FieldDraft[]
  private: boolean; operation: string; customer_param: string }
/** A field-level problem: which entry, and a copy key the editor translates. */
export class DraftError extends Error { constructor(public problem: DraftProblem, public where = '') { super(problem) } }
export type DraftProblem = 'name' | 'description' | 'url' | 'number' | 'parameter' | 'enum' | 'default' | 'fixedQuery' | 'field' | 'path' | 'noFields' | 'duplicate' | 'customer'

export const emptyParameter = (): ParameterDraft => ({ name: '', query_name: '', type: 'string', description: '', required: false, default: '', enum: '', min: '', max: '' })
export const emptyField = (): FieldDraft => ({ name: '', path: '', type: 'string', required: false, max_length: '', max_items: '', item_type: '', items: [] })
const show = (v: number | null) => v === null ? '' : String(v)

function fieldDraft(f: OutputField): FieldDraft {
  return { name: f.name, path: f.path.join('.'), type: f.type, required: f.required, max_length: show(f.max_length),
    max_items: show(f.max_items), item_type: f.item_type || '', items: (f.items || []).map(fieldDraft) }
}

export function toDraft(tool?: Tool): ToolDraft {
  if (!tool) return { name: '', description: '', enabled: false, url: 'https://', credential_ref: '', timeout: '5', max_bytes: '8192',
    parameters: [], fixed_query: '', fields: [emptyField()], private: false, operation: '', customer_param: '' }
  const d = tool.definition
  return { name: tool.name, description: tool.description, enabled: tool.enabled, url: d.url, credential_ref: d.credential_ref || '',
    timeout: String(d.timeout_seconds), max_bytes: String(d.max_response_bytes),
    parameters: d.parameters.map(p => ({ name: p.name, query_name: p.query_name === null || p.query_name === p.name ? '' : p.query_name, type: p.type,
      description: p.description, required: p.required, default: p.default === null ? '' : String(p.default),
      enum: (p.enum || []).join(', '), min: show(p.type === 'integer' ? p.minimum : p.min_length),
      max: show(p.type === 'integer' ? p.maximum : p.max_length) })),
    fixed_query: Object.entries(d.fixed_query).map(([k, v]) => `${k}=${v}`).join('\n'), fields: d.output.fields.map(fieldDraft),
    private: d.customer !== null, operation: d.customer?.operation || '', customer_param: d.customer?.query_name || '' }
}

function whole(value: string, where: string, min: number, max: number): number | null {
  const v = value.trim()
  if (!v) return null
  if (!/^-?\d+$/.test(v) || Number(v) < min || Number(v) > max) throw new DraftError('number', where)
  return Number(v)
}

function typed(type: Scalar, value: string, where: string, problem: DraftProblem): string | number | boolean {
  if (type === 'integer') { if (!/^-?\d+$/.test(value) || !Number.isSafeInteger(Number(value))) throw new DraftError(problem, where); return Number(value) }
  if (type === 'boolean') { if (value !== 'true' && value !== 'false') throw new DraftError(problem, where); return value === 'true' }
  return value
}

function buildField(f: FieldDraft, nested: boolean): OutputField {
  const where = f.name || '?'
  if (!FIELD_NAME.test(f.name.trim())) throw new DraftError('field', where)
  const path = f.path.split('.').map(k => k.trim())
  if (!f.path.trim() || path.length > 6 || path.some(k => !k || k.length > 64)) throw new DraftError('path', where)
  if (f.type === 'array' && nested) throw new DraftError('field', where)
  const array = f.type === 'array'
  const items = array && !f.item_type ? f.items.map(item => buildField(item, true)) : null
  if (array && !f.item_type && !items?.length) throw new DraftError('field', where)
  if (items && new Set(items.map(i => i.name)).size !== items.length) throw new DraftError('duplicate', where)
  return { name: f.name.trim(), path, type: f.type, required: f.required,
    max_length: f.type === 'string' ? whole(f.max_length, where, 1, 2000) : null,
    max_items: array ? whole(f.max_items, where, 1, 50) : null, item_type: array && f.item_type ? f.item_type : null, items }
}

/** Converts the editor draft into the request body; throws DraftError for the first problem found. */
export function fromDraft(draft: ToolDraft): ToolBody {
  if (!TOOL_NAME.test(draft.name.trim())) throw new DraftError('name')
  if (!draft.description.trim() || draft.description.length > 500) throw new DraftError('description')
  let url: URL
  try { url = new URL(draft.url.trim()) } catch { throw new DraftError('url') }
  if (url.protocol !== 'https:' || url.search || url.hash || url.username || url.password || (url.port && url.port !== '443'))
    throw new DraftError('url')
  const parameters = draft.parameters.map((p): ToolParameter => {
    const where = p.name || '?'
    if (!FIELD_NAME.test(p.name.trim()) || (p.query_name.trim() && !QUERY_NAME.test(p.query_name.trim()))) throw new DraftError('parameter', where)
    const enumValues = p.enum.trim() ? p.enum.split(',').map(v => v.trim()).filter(Boolean).map(v => typed(p.type, v, where, 'enum') as string | number) : null
    if (enumValues && (p.type === 'boolean' || enumValues.length > 20)) throw new DraftError('enum', where)
    const fallback = p.default.trim() ? typed(p.type, p.default.trim(), where, 'default') : null
    if (fallback !== null && p.required) throw new DraftError('default', where)
    const integer = p.type === 'integer', string = p.type === 'string'
    if (!integer && !string && (p.min.trim() || p.max.trim())) throw new DraftError('number', where)
    const min = whole(p.min, where, integer ? -1e12 : 0, integer ? 1e12 : 256)
    const max = whole(p.max, where, integer ? -1e12 : 1, integer ? 1e12 : 256)
    return { name: p.name.trim(), query_name: p.query_name.trim() || null, type: p.type, description: p.description.trim(),
      required: p.required, default: fallback, enum: enumValues, min_length: string ? min : null, max_length: string ? max : null,
      minimum: integer ? min : null, maximum: integer ? max : null }
  })
  if (new Set(parameters.map(p => p.name)).size !== parameters.length) throw new DraftError('duplicate')
  const fixed: Record<string, string> = {}
  for (const line of draft.fixed_query.split('\n').map(l => l.trim()).filter(Boolean)) {
    const at = line.indexOf('=')
    const key = line.slice(0, at).trim(), value = line.slice(at + 1).trim()
    if (at < 1 || !QUERY_NAME.test(key) || value.length > 200 || key in fixed) throw new DraftError('fixedQuery', line)
    fixed[key] = value
  }
  const customer = draft.private ? { operation: draft.operation.trim(), query_name: draft.customer_param.trim() } : null
  if (customer && (!OPERATION.test(customer.operation) || !QUERY_NAME.test(customer.query_name))) throw new DraftError('customer')
  const queryNames = [...parameters.map(p => p.query_name || p.name), ...Object.keys(fixed), ...(customer ? [customer.query_name] : [])]
  if (new Set(queryNames).size !== queryNames.length) throw new DraftError('duplicate')
  if (!draft.fields.length) throw new DraftError('noFields')
  const fields = draft.fields.map(f => buildField(f, false))
  if (new Set(fields.map(f => f.name)).size !== fields.length) throw new DraftError('duplicate')
  return { name: draft.name.trim(), description: draft.description.trim(), enabled: draft.enabled, definition: {
    url: url.href, credential_ref: draft.credential_ref.trim() || null,
    timeout_seconds: whole(draft.timeout, 'timeout', 1, 10) ?? 5, max_response_bytes: whole(draft.max_bytes, 'max_bytes', 256, 32768) ?? 8192,
    parameters, fixed_query: fixed, output: { fields }, customer } }
}

/** Preview inputs arrive as text; empty means "not provided" so server defaults apply. */
export function previewArguments(parameters: ToolParameter[], values: Record<string, string>): Record<string, string | number | boolean> {
  const result: Record<string, string | number | boolean> = {}
  for (const p of parameters) {
    const raw = values[p.name] ?? ''
    if (raw === '') { if (p.required) throw new DraftError('parameter', p.name); continue }
    result[p.name] = typed(p.type, p.type === 'string' ? raw : raw.trim(), p.name, 'parameter')
  }
  return result
}

export class ToolsApi {
  constructor(private session: DashboardSession, private orgId: string) { if (!uuid(orgId)) throw new ApiError(400) }
  #tool(id: string) { if (!uuid(id)) throw new ApiError(400); return `/organizations/${this.orgId}/tools/${id}` }
  #grants(assistantId: string) {
    if (!uuid(assistantId)) throw new ApiError(400)
    return `/organizations/${this.orgId}/assistants/${assistantId}/tool-grants`
  }

  async list(page: number, signal: AbortSignal, pageSize = 20): Promise<Page<Tool>> {
    if (!Number.isSafeInteger(page) || page < 1 || !Number.isSafeInteger(pageSize) || pageSize < 1 || pageSize > 100) throw new ApiError(400)
    return decodePage(await this.session.request(`/organizations/${this.orgId}/tools?page=${page}&page_size=${pageSize}`, 'GET', undefined, signal), page)
  }

  async create(body: ToolBody, signal: AbortSignal): Promise<Tool> {
    return decodeTool(await this.session.request(`/organizations/${this.orgId}/tools`, 'POST', body, signal))
  }

  /** A stale expectedRevision fails with 409 tool_revision_changed instead of overwriting. */
  async update(id: string, expectedRevision: number, changes: Partial<ToolBody>, signal: AbortSignal): Promise<Tool> {
    if (!Number.isSafeInteger(expectedRevision) || expectedRevision < 1) throw new ApiError(400)
    return decodeTool(await this.session.request(this.#tool(id), 'PATCH', { expected_revision: expectedRevision, ...changes }, signal))
  }

  async grants(assistantId: string, signal: AbortSignal): Promise<Grant[]> {
    const value = await this.session.request(this.#grants(assistantId), 'GET', undefined, signal) as { assistant_id?: unknown; items?: unknown }
    if (value?.assistant_id !== assistantId || !Array.isArray(value.items) || value.items.length > 10) throw new ApiError(502)
    return value.items.map(decodeGrant)
  }

  async grant(assistantId: string, toolId: string, signal: AbortSignal): Promise<void> {
    if (!uuid(toolId)) throw new ApiError(400)
    await this.session.request(`${this.#grants(assistantId)}/${toolId}`, 'PUT', undefined, signal)
  }

  async revoke(assistantId: string, toolId: string, signal: AbortSignal): Promise<void> {
    if (!uuid(toolId)) throw new ApiError(400)
    await this.session.request(`${this.#grants(assistantId)}/${toolId}`, 'DELETE', undefined, signal)
  }

  /** One explicit, metered test call. The caller supplies a fresh operation key per click. */
  async preview(id: string, args: Record<string, unknown>, assistantId: string | null, operationKey: string, signal: AbortSignal): Promise<PreviewResult> {
    if (assistantId !== null && !uuid(assistantId)) throw new ApiError(400)
    return decodePreview(await this.session.request(`${this.#tool(id)}/preview`, 'POST',
      { arguments: args, ...(assistantId ? { assistant_id: assistantId } : {}) }, signal, operationKey))
  }
}
