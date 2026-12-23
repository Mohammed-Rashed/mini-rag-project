/** EXT-03.H: `platform` marks the company that runs the platform. Its owner adds the other companies. */
export type Organization = { id: string; name: string; slug: string; role: 'OWNER' | 'ADMIN' | 'EDITOR' | 'VIEWER' | 'AGENT'; platform?: boolean }
export type Identity = { id: string; email: string; memberships: Organization[] }
/** EXT-03.G: what an invited person sees before joining. */
export type Invitation = { organization: { name: string; slug: string }; email: string; role: Organization['role']; has_account: boolean }
type Tokens = { access_token: string; token_type: string; expires_in: number }
/** Error-envelope codes the dashboard can explain (EXT-01.3.B tools). */
export const ERROR_CODES = new Set(['tool_not_found', 'tool_not_granted', 'tool_disabled', 'tool_destination_denied',
  'tool_credentials_unavailable', 'tool_arguments_invalid', 'tool_definition_invalid', 'tool_name_taken', 'tool_revision_changed',
  'tool_limit_reached', 'tool_grant_limit_reached', 'tool_timeout', 'tool_upstream_error', 'tool_invalid_response',
  'tool_schema_mismatch', 'tool_output_too_large', 'tool_already_attempted', 'replay_context_changed', 'request_budget_exceeded',
  'quota_disabled', 'tool_pricing_unavailable', 'credential_invalid', 'credential_name_taken', 'credential_limit_reached',
  'credential_not_found', 'credential_revoked', 'credential_version_changed', 'credential_encryption_unavailable',
  'issuer_invalid', 'issuer_name_taken', 'issuer_limit_reached', 'issuer_not_found', 'issuer_revoked', 'issuer_version_changed',
  'tool_requires_verified_customer', 'customer_verification_required', 'whatsapp_disabled', 'whatsapp_credentials_unavailable'])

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

const roles = ['OWNER', 'ADMIN', 'EDITOR', 'VIEWER', 'AGENT']
function identity(value: unknown): Identity {
  const data = value as Identity
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
  if (!data || !uuid.test(data.id) || typeof data.email !== 'string' || !Array.isArray(data.memberships) ||
      data.memberships.some(o => !o || !uuid.test(o.id) || typeof o.name !== 'string' ||
        typeof o.slug !== 'string' || !roles.includes(o.role)) ||
      new Set(data.memberships.map(o => o.id)).size !== data.memberships.length) throw new ApiError(502)
  return data
}

// The access token stays in memory only; it never enters URLs, browser storage,
// analytics or React state. The refresh token is an HttpOnly, SameSite=Strict cookie
// scoped to /api/v1/auth, so JavaScript cannot read it and a reload can restore access.
//
// UX-01: the tabs of one browser share one sign-in, and the server accepts only its newest access token. So they also
// share that token, by messages between them (same origin, in memory, never stored).
export class DashboardSession {
  #tokens: Tokens | null = null
  #epoch = 0
  #rotation: Promise<void> | null = null
  #restoring: Promise<boolean> | null = null
  #answered = () => {}
  /** `changed` runs after somebody signed in or out in another tab. */
  constructor(private transport: typeof fetch = (...args) => fetch(...args), private tabs?: BroadcastChannel,
      changed: () => void = () => {}) {
    tabs?.addEventListener('message', ({ data }) => {
      if (data === 'changed') { this.#tokens = null; changed() }
      else if ('refused' in data) { if (this.#tokens && this.#tokens.access_token !== data.refused) tabs.postMessage(this.#tokens) }
      else if (this.#tokens || this.#restoring) { this.#tokens = tokens(data); this.#answered() }
    })
  }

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
      const code = ['invalid_file', 'ocr_required', 'unsupported_file_type', 'invalid_filename', 'file_too_large', 'report_timeout', 'limits_not_set'].includes(detail) ? detail
        : typeof envelope === 'string' && ERROR_CODES.has(envelope) ? envelope : ''
      throw new ApiError(response.status, code)
    }
    if (response.status === 204) return null
    try { return await response.json() as unknown } catch { throw new ApiError(502) }
  }

  signIn(email: string, password: string) { return this.enter('/auth/login', { email, password }) }

  /** EXT-03.G: an invitation, which looking does not use up; and joining with it, which also signs in. */
  async invitation(token: string, signal?: AbortSignal): Promise<Invitation> {
    const data = await this.send('/auth/invitations/preview', 'POST', { token }, undefined, signal) as Invitation
    if (typeof data?.organization?.name !== 'string' || typeof data.organization.slug !== 'string' || typeof data.email !== 'string' ||
        !roles.includes(data.role) || typeof data.has_account !== 'boolean') throw new ApiError(502)
    return data
  }
  join(token: string, password: string) { return this.enter('/auth/invitations/accept', { token, password }) }

  /** Whoever was signed in here stays until the server has accepted somebody else. */
  private async enter(path: string, body: unknown) {
    // Let a pending reload restore settle first, so its rotated cookie cannot race this one's.
    if (this.#restoring) await this.#restoring
    const epoch = ++this.#epoch
    this.#rotation = null
    const result = await this.alone(async () => tokens(await this.send(path, 'POST', body)))
    if (epoch !== this.#epoch) {
      await this.send('/auth/logout', 'POST').catch(() => {})
      throw new StaleSession()
    }
    this.#tokens = result
    this.tabs?.postMessage('changed')
  }

  /** After a reload or in a new tab: another tab's token, or a new one in exchange for the HttpOnly refresh cookie. */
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

  /** One tab at a time gets a new cookie, so the browser never keeps one account's cookie beside another's token. */
  private async alone(run: () => Promise<Tokens>): Promise<Tokens> {
    return this.tabs && navigator.locks ? navigator.locks.request('sanad.session', run) : run()
  }

  /** Only when no other tab has a working token: renewing cuts off what the others are doing, and the server takes each
   *  refresh cookie once (a second use ends the sign-in). */
  private async renew(): Promise<Tokens> {
    const old = this.#tokens
    return this.alone(async () => {
      if (this.tabs) await new Promise<void>(resolve => {
        this.#answered = resolve
        setTimeout(resolve, 150)  // no other tab
        this.tabs!.postMessage({ refused: old?.access_token })
      })
      if (this.#tokens && this.#tokens !== old) return this.#tokens
      const result = tokens(await this.send('/auth/refresh', 'POST'))
      this.tabs?.postMessage(result)
      return result
    })
  }

  private async rotate(epoch: number) {
    if (!this.#rotation) {
      const rotation = (async () => {
        try {
          const result = await this.renew()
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
    let access = this.#tokens?.access_token
    if (!access) throw new ApiError(401)
    try {
      for (let attempt = 1; ; attempt++) {
        try {
          const result = await this.send(path, method, body, access, signal, operationKey)
          if (epoch !== this.#epoch) throw new StaleSession()
          return result
        } catch (error) {
          if (epoch !== this.#epoch) throw new StaleSession()
          // The sign-in is checked before anything runs, so a refused write can be sent again. A chat checks it again on
          // the way: one that was cut off keeps its refusal for its operation key, which says nothing about the sign-in.
          if (!(error instanceof ApiError) || error.status !== 401 || attempt === 3 || signal?.aborted) throw error
          if (operationKey && attempt === 2) throw new ApiError(503)
          // Another request or tab may already have renewed the token.
          if (this.#tokens?.access_token === access) await this.rotate(epoch)
          if (epoch !== this.#epoch || !this.#tokens) throw new StaleSession()
          access = this.#tokens.access_token
        }
      }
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
    finally { this.tabs?.postMessage('changed') }
  }
}
