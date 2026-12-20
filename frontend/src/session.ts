export type Organization = { id: string; name: string; slug: string; role: 'OWNER' | 'ADMIN' | 'EDITOR' | 'VIEWER' }
export type Identity = { id: string; email: string; memberships: Organization[] }
type Tokens = { access_token: string; refresh_token: string; token_type: string; expires_in: number }
export class ApiError extends Error {
  constructor(public status: number, public code = '') { super(`Request failed (${status})`) }
}
export class StaleSession extends Error {}

function tokens(value: unknown): Tokens {
  const data = value as Tokens
  if (!data || typeof data.access_token !== 'string' || typeof data.refresh_token !== 'string' ||
      !/^[A-Za-z0-9_-]{43}$/.test(data.access_token) ||
      !/^[A-Za-z0-9_-]{43}$/.test(data.refresh_token) || data.token_type !== 'bearer' ||
      !Number.isFinite(data.expires_in) || data.expires_in <= 0) throw new ApiError(502)
  return data
}

function identity(value: unknown): Identity {
  const data = value as Identity
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i
  if (!data || !uuid.test(data.id) || typeof data.email !== 'string' || !Array.isArray(data.memberships) ||
      data.memberships.some(o => !o || !uuid.test(o.id) || typeof o.name !== 'string' ||
        typeof o.slug !== 'string' || !['OWNER', 'ADMIN', 'EDITOR', 'VIEWER'].includes(o.role)) ||
      new Set(data.memberships.map(o => o.id)).size !== data.memberships.length) throw new ApiError(502)
  return data
}

// Tokens never enter URLs, browser storage, analytics or React state.
export class DashboardSession {
  #tokens: Tokens | null = null
  #epoch = 0
  #rotation: Promise<void> | null = null
  constructor(private transport: typeof fetch = (...args) => fetch(...args)) {}

  private async send(path: string, method = 'GET', body?: unknown, access?: string, signal?: AbortSignal, operationKey?: string) {
    const multipart = body instanceof FormData
    let response: Response
    try {
      response = await this.transport(`/api/v1${path}`, {
        method, credentials: 'omit', cache: 'no-store', redirect: 'error',
        signal: AbortSignal.any([AbortSignal.timeout(operationKey || multipart ? 120000 : 15000), ...(signal ? [signal] : [])]),
        headers: { Accept: 'application/json', ...(body && !multipart ? { 'Content-Type': 'application/json' } : {}),
          ...(access ? { Authorization: `Bearer ${access}` } : {}), ...(operationKey ? { 'Idempotency-Key': operationKey } : {}) },
        ...(body ? { body: multipart ? body : JSON.stringify(body) } : {}),
      })
    } catch { throw new ApiError(0) }
    if (!response.ok) {
      const detail = await response.json().then(value => value?.detail).catch(() => '')
      const code = ['invalid_file', 'ocr_required', 'unsupported_file_type', 'invalid_filename', 'file_too_large'].includes(detail) ? detail : ''
      throw new ApiError(response.status, code)
    }
    if (response.status === 204) return null
    try { return await response.json() as unknown } catch { throw new ApiError(502) }
  }

  async signIn(email: string, password: string) {
    const epoch = ++this.#epoch
    this.#tokens = null
    this.#rotation = null
    const result = tokens(await this.send('/auth/login', 'POST', { email, password }))
    if (epoch !== this.#epoch) {
      await this.send('/auth/logout', 'POST', { refresh_token: result.refresh_token }).catch(() => {})
      throw new StaleSession()
    }
    this.#tokens = result
  }

  private async rotate(epoch: number) {
    if (!this.#rotation) {
      const refresh = this.#tokens?.refresh_token
      const rotation = (async () => {
        try {
          if (!refresh) throw new ApiError(401)
          const result = tokens(await this.send('/auth/refresh', 'POST', { refresh_token: refresh }))
          if (epoch !== this.#epoch) {
            await this.send('/auth/logout', 'POST', { refresh_token: result.refresh_token }).catch(() => {})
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
    const refresh = this.#tokens?.refresh_token
    ++this.#epoch
    this.#tokens = null
    this.#rotation = null
    // A rotation in progress revokes its own returned token after the epoch changes.
    if (!refresh) return true
    try { await this.send('/auth/logout', 'POST', { refresh_token: refresh }); return true }
    catch { return false }
  }
}
