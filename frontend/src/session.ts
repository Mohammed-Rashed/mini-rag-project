export type Organization = { id: string; name: string; slug: string; role: 'OWNER' | 'ADMIN' | 'EDITOR' | 'VIEWER' | 'AGENT' }
export type Identity = { id: string; email: string; memberships: Organization[] }
type Tokens = { access_token: string; token_type: string; expires_in: number }
/** Error-envelope codes the dashboard can explain (EXT-01.3.B tools). */
export const ERROR_CODES = new Set(['tool_not_found', 'tool_not_granted', 'tool_disabled', 'tool_destination_denied',
  'tool_credentials_unavailable', 'tool_arguments_invalid', 'tool_definition_invalid', 'tool_name_taken', 'tool_revision_changed',
  'tool_limit_reached', 'tool_grant_limit_reached', 'tool_timeout', 'tool_upstream_error', 'tool_invalid_response',
  'tool_schema_mismatch', 'tool_output_too_large', 'tool_already_attempted', 'replay_context_changed', 'request_budget_exceeded',
  'quota_disabled', 'tool_pricing_unavailable', 'credential_invalid', 'credential_name_taken', 'credential_limit_reached',
  'credential_not_found', 'credential_revoked', 'credential_version_changed', 'credential_encryption_unavailable',
  'issuer_invalid', 'issuer_name_taken', 'issuer_limit_reached', 'issuer_not_found', 'issuer_revoked', 'issuer_version_changed',
  'tool_requires_verified_customer', 'customer_verification_required'])

export class ApiError extends Error {
  constructor(public status: number, public code = '') { super(`Request failed (${status})`) }
}
export class StaleSession extends Error {}

function tokens(value: unknown): Tokens {
  const data = value as Tokens
  if (!data || typeof data.access_token !== 'string' ||
      !/^[A-Za-z0-9_-]{43}$/.test(data.access_token) || data.token_type !== 'bearer' ||
      !Number.isFinite(data.expires_in) || data.expires_in <= 0) throw new ApiError(502)
  // The refresh token lives only in the server's HttpOnly cookie; never keep one in JS.
  return { access_token: data.access_token, token_type: data.token_type, expires_in: data.expires_in }
}

function identity(value: unknown): Identity {
  const data = value as Identity
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
  if (!data || !uuid.test(data.id) || typeof data.email !== 'string' || !Array.isArray(data.memberships) ||
      data.memberships.some(o => !o || !uuid.test(o.id) || typeof o.name !== 'string' ||
        typeof o.slug !== 'string' || !['OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT'].includes(o.role)) ||
      new Set(data.memberships.map(o => o.id)).size !== data.memberships.length) throw new ApiError(502)
  return data
}

// The access token stays in memory only; it never enters URLs, browser storage,
// analytics or React state. The refresh token is an HttpOnly, SameSite=Strict cookie
// scoped to /api/v1/auth, so JavaScript cannot read it and a reload can restore access.
export class DashboardSession {
  #tokens: Tokens | null = null
  #epoch = 0
  #rotation: Promise<void> | null = null
  #restoring: Promise<boolean> | null = null
  constructor(private transport: typeof fetch = (...args) => fetch(...args)) {}

  private async send(path: string, method = 'GET', body?: unknown, access?: string, signal?: AbortSignal, operationKey?: string) {
    const multipart = body instanceof FormData
    // Only the auth endpoints carry the refresh cookie; every other call omits cookies.
    const auth = path.startsWith('/auth/')
    let response: Response
    try {
      response = await this.transport(`/api/v1${path}`, {
        method, credentials: auth ? 'same-origin' : 'omit', cache: 'no-store', redirect: 'error',
        signal: AbortSignal.any([AbortSignal.timeout(operationKey || multipart ? 120000 : 15000), ...(signal ? [signal] : [])]),
        headers: { Accept: 'application/json', ...(auth ? { 'X-Auth-Mode': 'cookie' } : {}),
          ...(body && !multipart ? { 'Content-Type': 'application/json' } : {}),
          ...(access ? { Authorization: `Bearer ${access}` } : {}), ...(operationKey ? { 'Idempotency-Key': operationKey } : {}) },
        ...(body ? { body: multipart ? body : JSON.stringify(body) } : {}),
      })
    } catch { throw new ApiError(0) }
    if (!response.ok) {
      const value = await response.json().catch(() => null)
      const detail = value?.detail
      // Only known machine codes are kept; server text is never shown to users.
      const envelope = value?.error?.code
      const code = ['invalid_file', 'ocr_required', 'unsupported_file_type', 'invalid_filename', 'file_too_large', 'report_timeout'].includes(detail) ? detail
        : typeof envelope === 'string' && ERROR_CODES.has(envelope) ? envelope : ''
      throw new ApiError(response.status, code)
    }
    if (response.status === 204) return null
    try { return await response.json() as unknown } catch { throw new ApiError(502) }
  }

  async signIn(email: string, password: string) {
    // Let a pending reload restore settle first, so its rotated cookie cannot race the login's.
    if (this.#restoring) await this.#restoring
    const epoch = ++this.#epoch
    this.#tokens = null
    this.#rotation = null
    const result = tokens(await this.send('/auth/login', 'POST', { email, password }))
    if (epoch !== this.#epoch) {
      await this.send('/auth/logout', 'POST').catch(() => {})
      throw new StaleSession()
    }
    this.#tokens = result
  }

  /** After a reload: exchange the HttpOnly refresh cookie for a new in-memory access token. */
  restore(): Promise<boolean> {
    if (this.#tokens) return Promise.resolve(true)
    if (!this.#restoring) {
      const epoch = this.#epoch
      const restoring = this.rotate(epoch).then(() => epoch === this.#epoch && !!this.#tokens, () => false)
        .finally(() => { if (this.#restoring === restoring) this.#restoring = null })
      this.#restoring = restoring
    }
    return this.#restoring
  }

  private async rotate(epoch: number) {
    if (!this.#rotation) {
      const rotation = (async () => {
        try {
          const result = tokens(await this.send('/auth/refresh', 'POST'))
          if (epoch !== this.#epoch) {
            // Signed out meanwhile: revoke the session this rotation just extended.
            await this.send('/auth/logout', 'POST').catch(() => {})
            throw new StaleSession()
          }
          this.#tokens = result
        } catch (error) {
          if (epoch === this.#epoch) this.#tokens = null
          throw error
        }
      })().finally(() => { if (this.#rotation === rotation) this.#rotation = null })
      this.#rotation = rotation
    }
    await this.#rotation
  }

  async request(path: string, method = 'GET', body?: unknown, signal?: AbortSignal, operationKey?: string): Promise<unknown> {
    if (path !== '/me' && !path.startsWith('/organizations/')) throw new ApiError(400)
    if (operationKey !== undefined && !/^[A-Za-z0-9_.:-]{1,128}$/.test(operationKey)) throw new ApiError(400)
    const epoch = this.#epoch
    const access = this.#tokens?.access_token
    if (!access) throw new ApiError(401)
    try {
      let result: unknown
      try { result = await this.send(path, method, body, access, signal, operationKey) }
      catch (error) {
        if (epoch !== this.#epoch) throw new StaleSession()
        if (!(error instanceof ApiError) || error.status !== 401 || method !== 'GET' || signal?.aborted) throw error
        // Another concurrent request may already have rotated these tokens.
        if (this.#tokens?.access_token === access) await this.rotate(epoch)
        if (epoch !== this.#epoch || !this.#tokens) throw new StaleSession()
        result = await this.send(path, method, body, this.#tokens.access_token, signal)
      }
      if (epoch !== this.#epoch) throw new StaleSession()
      return result
    } catch (error) {
      if (epoch !== this.#epoch) throw new StaleSession()
      if (epoch === this.#epoch && error instanceof ApiError && error.status === 401) this.#tokens = null
      throw error
    }
  }

  async me(): Promise<Identity> { return identity(await this.request('/me')) }

  async signOut(): Promise<boolean> {
    ++this.#epoch
    this.#tokens = null
    this.#rotation = null
    this.#restoring = null
    // Always ask the server to revoke and clear the cookie; JS cannot see whether one exists.
    // A rotation in progress revokes its own returned session after the epoch changes.
    try { await this.send('/auth/logout', 'POST'); return true }
    catch { return false }
  }
}
