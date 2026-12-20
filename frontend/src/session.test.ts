import { describe, expect, it, vi } from 'vitest'
import { ApiError, DashboardSession, StaleSession } from './session'

const token = (letter: string) => letter.repeat(43)
const pair = (letter = 'a') => ({ access_token: token(letter), refresh_token: token(letter.toUpperCase()), token_type: 'bearer', expires_in: 900 })
const user = { id: '00000000-0000-4000-8000-000000000001', email: 'user@example.test', memberships: [] }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const deferred = <T,>() => { let resolve!: (value: T) => void; const promise = new Promise<T>(r => { resolve = r }); return { promise, resolve } }

describe('dashboard session (memory access token, HttpOnly refresh cookie)', () => {
  it('uses only same-origin API paths, no cookies/cache/redirects and bounded requests', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair())).mockResolvedValueOnce(json(user))
    const session = new DashboardSession(transport)
    await session.signIn('user@example.test', 'password')
    expect(await session.me()).toEqual(user)
    expect(transport.mock.calls[0][0]).toBe('/api/v1/auth/login')
    expect(transport.mock.calls[1][1]).toMatchObject({ credentials: 'omit', cache: 'no-store', redirect: 'error',
      headers: { Authorization: `Bearer ${token('a')}` } })
    expect(transport.mock.calls[1][1]?.signal).toBeInstanceOf(AbortSignal)
    expect(transport.mock.calls[1][1]?.headers).not.toHaveProperty('X-Auth-Mode')
    // Only auth endpoints send the refresh cookie, and only with the CSRF opt-in header.
    expect(transport.mock.calls[0][1]).toMatchObject({ credentials: 'same-origin', headers: { 'X-Auth-Mode': 'cookie' } })
  })

  it('never keeps or sends a refresh token from JavaScript', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair()))
      .mockResolvedValueOnce(json({}, 401)).mockResolvedValueOnce(json(pair('b'))).mockResolvedValueOnce(json(user))
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    expect(await session.me()).toEqual(user)
    const refresh = transport.mock.calls.find(c => String(c[0]).endsWith('/auth/refresh'))
    expect(refresh?.[1]).toMatchObject({ method: 'POST', credentials: 'same-origin' })
    expect(refresh?.[1]?.body).toBeUndefined()
    expect(JSON.stringify(transport.mock.calls.map(c => c[1]?.body))).not.toContain(token('A'))
  })

  it('restores access after a reload from the cookie, once for concurrent callers', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair('b'))).mockResolvedValueOnce(json(user))
    const session = new DashboardSession(transport)
    expect(await Promise.all([session.restore(), session.restore()])).toEqual([true, true])
    expect(await session.me()).toEqual(user)
    expect(transport.mock.calls.filter(c => String(c[0]).endsWith('/auth/refresh'))).toHaveLength(1)
    expect(transport.mock.calls[1][1]?.headers).toMatchObject({ Authorization: `Bearer ${token('b')}` })
  })

  it('shows sign-in when there is no valid cookie or the server is unreachable', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({}, 401)).mockRejectedValueOnce(new Error('offline'))
    const session = new DashboardSession(transport)
    expect(await session.restore()).toBe(false)
    expect(await session.restore()).toBe(false)
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
  })

  it('a restore that finishes after sign-out revokes its new session', async () => {
    const gate = deferred<Response>()
    const transport = vi.fn<typeof fetch>().mockImplementation(async path =>
      String(path).endsWith('/refresh') ? gate.promise : new Response(null, { status: 204 }))
    const session = new DashboardSession(transport)
    const restoring = session.restore()
    await session.signOut()
    gate.resolve(json(pair('b')))
    expect(await restoring).toBe(false)
    expect(transport.mock.calls.filter(c => String(c[0]).endsWith('/logout'))).toHaveLength(2)
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
  })

  it('rotates once for concurrent expired reads and retries with the new access token', async () => {
    const gate = deferred<Response>()
    const transport = vi.fn<typeof fetch>().mockImplementation(async (path, init) => {
      if (String(path).endsWith('/login')) return json(pair())
      if (String(path).endsWith('/refresh')) return gate.promise
      const auth = (init?.headers as Record<string, string>).Authorization
      return auth === `Bearer ${token('a')}` ? json({}, 401) : json(user)
    })
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    const reads = [session.me(), session.me()]
    await vi.waitFor(() => expect(transport.mock.calls.filter(c => String(c[0]).endsWith('/refresh'))).toHaveLength(1))
    gate.resolve(json(pair('b')))
    expect(await Promise.all(reads)).toEqual([user, user])
    expect(transport.mock.calls.filter(c => String(c[0]).endsWith('/refresh'))).toHaveLength(1)
  })

  it('does not refresh forbidden reads or retry failed logins', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({}, 401))
    const session = new DashboardSession(transport)
    await expect(session.signIn('x', 'x')).rejects.toMatchObject({ status: 401 })
    expect(transport).toHaveBeenCalledTimes(1)
    transport.mockResolvedValueOnce(json(pair())).mockResolvedValueOnce(json({}, 403))
    await session.signIn('x', 'x')
    await expect(session.me()).rejects.toMatchObject({ status: 403 })
    expect(transport).toHaveBeenCalledTimes(3)
  })

  it('rejects refresh expiry, discards credentials and never loops', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair()))
      .mockResolvedValueOnce(json({}, 401)).mockResolvedValueOnce(json({}, 401))
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
    expect(transport).toHaveBeenCalledTimes(3)
  })

  it('never persists an access token in JavaScript between client instances', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValue(json(pair()))
    await new DashboardSession(transport).signIn('x', 'x')
    await expect(new DashboardSession(transport).me()).rejects.toMatchObject({ status: 401 })
    expect(transport).toHaveBeenCalledTimes(1)
  })

  it('clears local access even if server logout fails', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair())).mockRejectedValueOnce(new Error('private diagnostic'))
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    expect(await session.signOut()).toBe(false)
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
  })

  it('discards late reads after logout', async () => {
    const gate = deferred<Response>()
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair()))
      .mockImplementationOnce(() => gate.promise).mockResolvedValueOnce(new Response(null, { status: 204 }))
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    const read = session.me()
    const rejected = expect(read).rejects.toBeInstanceOf(StaleSession)
    await session.signOut()
    gate.resolve(json(user))
    await rejected
  })

  it('revokes a rotated token returned after logout without restoring the session', async () => {
    const gate = deferred<Response>()
    const transport = vi.fn<typeof fetch>().mockImplementation(async path => {
      if (String(path).endsWith('/login')) return json(pair())
      if (String(path).endsWith('/refresh')) return gate.promise
      if (String(path).endsWith('/logout')) return new Response(null, { status: 204 })
      return json({}, 401)
    })
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    const read = session.me()
    const rejected = expect(read).rejects.toBeInstanceOf(StaleSession)
    await vi.waitFor(() => expect(transport.mock.calls.some(c => String(c[0]).endsWith('/refresh'))).toBe(true))
    await session.signOut()
    gate.resolve(json(pair('b')))
    await rejected
    // signOut's logout, then the late rotation revokes the session it just extended.
    expect(transport.mock.calls.filter(c => String(c[0]).endsWith('/logout'))).toHaveLength(2)
    await expect(session.me()).rejects.toMatchObject({ status: 401 })
  })

  it('sanitizes network and malformed response errors', async () => {
    const transport = vi.fn<typeof fetch>().mockRejectedValueOnce(new Error('secret-password'))
      .mockResolvedValueOnce(json({ access_token: 'malformed' }))
    const session = new DashboardSession(transport)
    await expect(session.signIn('x', 'x')).rejects.toEqual(new ApiError(0))
    await expect(session.signIn('x', 'x')).rejects.toEqual(new ApiError(502))
  })

  it('rejects malformed or duplicated memberships', async () => {
    const org = { id: user.id, name: 'Company', slug: 'company', role: 'OWNER' }
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair()))
      .mockResolvedValueOnce(json({ ...user, memberships: [org, org] }))
    const session = new DashboardSession(transport)
    await session.signIn('x', 'x')
    await expect(session.me()).rejects.toMatchObject({ status: 502 })
  })
})
