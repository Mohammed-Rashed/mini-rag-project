import { afterEach, describe, expect, it, vi } from 'vitest'
import { ApiError, DashboardSession, StaleSession } from './session'

const token = (letter: string) => letter.repeat(43)
const pair = (letter = 'a') => ({ access_token: token(letter), refresh_token: token(letter.toUpperCase()), token_type: 'bearer', expires_in: 900 })
const user = { id: '00000000-0000-4000-8000-000000000001', email: 'user@example.test', memberships: [] }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
afterEach(() => vi.unstubAllGlobals())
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

  it('reads an invitation without using it, and joins with it as a sign-in', async () => {
    const invitation = { organization: { name: 'متجر نور', slug: 'nour' }, email: 'mona@example.test', role: 'AGENT', has_account: false }
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(invitation)).mockResolvedValueOnce(json(pair())).mockResolvedValueOnce(json(user))
    const session = new DashboardSession(transport)
    expect(await session.invitation(token('i'))).toEqual(invitation)
    await session.join(token('i'), 'a long password')
    expect(await session.me()).toEqual(user)
    expect(transport.mock.calls.slice(0, 2).map(([path, init]) => [path, JSON.parse(String(init?.body))])).toEqual([
      ['/api/v1/auth/invitations/preview', { token: token('i') }], ['/api/v1/auth/invitations/accept', { token: token('i'), password: 'a long password' }]])
    expect(transport.mock.calls[1][1]).toMatchObject({ method: 'POST', credentials: 'same-origin', headers: { 'X-Auth-Mode': 'cookie' } })
    for (const wrong of [null, {}, { ...invitation, organization: null }, { ...invitation, role: 'ROOT' }, { ...invitation, has_account: 'no' }]) {
      transport.mockResolvedValueOnce(json(wrong))
      await expect(session.invitation(token('i'))).rejects.toMatchObject({ status: 502 })
    }
  })

  it('keeps whoever is signed in when joining as somebody else is refused', async () => {
    const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json(pair())).mockResolvedValueOnce(json({}, 401)).mockResolvedValueOnce(json(user))
      .mockResolvedValueOnce(json(pair('b'))).mockResolvedValueOnce(json(user))
    const session = new DashboardSession(transport)
    const used = () => (transport.mock.lastCall![1]!.headers as Record<string, string>).Authorization
    await session.signIn('owner@example.test', 'password')
    await expect(session.join(token('i'), 'wrong')).rejects.toMatchObject({ status: 401 })
    await session.me()
    expect(used()).toBe(`Bearer ${token('a')}`)
    await session.join(token('i'), 'right')
    await session.me()
    expect(used()).toBe(`Bearer ${token('b')}`)
    expect(transport).toHaveBeenCalledTimes(5)  // and nothing was renewed in between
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

describe('tabs of one browser share one sign-in', () => {
  /** The server's rule: a renewal ends the access token before it, and each refresh cookie works once. */
  function server() {
    let access: string | null = null, cookie = 0, letter = 97
    const calls: string[] = []
    const issue = () => { access = token(String.fromCharCode(letter++)); cookie++; return json({ access_token: access, token_type: 'bearer', expires_in: 900 }) }
    const transport: typeof fetch = async (path, init) => {
      const auth = (init?.headers as Record<string, string>).Authorization, call = `${init?.method} ${String(path).slice(7)}`
      calls.push(call)
      if (/\/(login|accept)$/.test(call)) return issue()
      if (call.endsWith('/auth/logout')) { access = null; cookie = 0; return new Response(null, { status: 204 }) }
      if (call.endsWith('/auth/refresh')) {
        const sent = cookie
        await new Promise(resolve => setTimeout(resolve, 5))
        if (!sent || sent !== cookie) { cookie = 0; return json({}, 401) }  // refused, and the browser's cookie is cleared
        return issue()
      }
      return access && auth === `Bearer ${access}` ? json(user) : json({}, 401)
    }
    return { transport, calls, expire: () => { access = null } }
  }
  function browser() {
    const open: BroadcastChannel[] = []
    let last: Promise<unknown> = Promise.resolve()
    vi.stubGlobal('navigator', { locks: { request: (_: string, run: () => Promise<unknown>) => last = last.then(run, run) } })
    return () => {
      const tab = new EventTarget() as BroadcastChannel
      tab.postMessage = data => { for (const other of open) if (other !== tab)
        setTimeout(() => other.dispatchEvent(new MessageEvent('message', { data: structuredClone(data) }))) }
      open.push(tab)
      return tab
    }
  }
  const renewals = (calls: string[]) => calls.filter(call => call.endsWith('/auth/refresh')).length

  it('opens a new tab with the token of an open one, and both keep saving', async () => {
    const { transport, calls } = server(), tab = browser()
    const first = new DashboardSession(transport, tab()), second = new DashboardSession(transport, tab())
    await first.signIn('x', 'x')
    expect(await second.restore()).toBe(true)
    expect(await second.request('/organizations/1/a', 'POST', {})).toEqual(user)
    expect(await first.request('/organizations/1/b', 'POST', {})).toEqual(user)
    expect(renewals(calls)).toBe(0)
  })

  it('hands a renewed token to the other tabs at once: their next change is not refused first', async () => {
    const { transport, calls, expire } = server(), tab = browser()
    const first = new DashboardSession(transport, tab()), second = new DashboardSession(transport, tab())
    await first.signIn('x', 'x')
    await second.restore()
    expire()
    await first.me()
    await new Promise(resolve => setTimeout(resolve))  // the message arrives
    calls.length = 0
    expect(await second.request('/organizations/1/a', 'POST', {})).toEqual(user)
    expect(calls).toEqual(['POST /organizations/1/a'])
  })

  it('renews once when every tab finds the token expired at the same moment', async () => {
    const { transport, calls, expire } = server(), tab = browser()
    const open = [1, 2, 3].map(() => new DashboardSession(transport, tab()))
    await open[0].signIn('x', 'x')
    await Promise.all(open.map(session => session.restore()))
    expire()
    expect(await Promise.all(open.map(session => session.me()))).toEqual([user, user, user])
    expect(renewals(calls)).toBe(1)
    expect(await Promise.all(open.map(session => session.request('/organizations/1/a', 'POST', {})))).toEqual([user, user, user])
  })

  it('sends a refused write again after renewing, with the same operation key', async () => {
    const { transport, calls, expire } = server(), sent: unknown[] = []
    const session = new DashboardSession(async (path, init) => {
      if (String(path).endsWith('/chat')) sent.push((init?.headers as Record<string, string>)['Idempotency-Key'])
      return transport(path, init)
    })
    await session.signIn('x', 'x')
    expire()
    expect(await session.request('/organizations/1/chat', 'POST', { message: 'hi' }, undefined, 'key-1')).toEqual(user)
    expect(sent).toEqual(['key-1', 'key-1'])
    expect(renewals(calls)).toBe(1)
  })

  it('keeps the sign-in when a chat that was cut off halfway repeats its refusal', async () => {
    const { transport, calls } = server()
    const session = new DashboardSession(async (path, init) => String(path).endsWith('/chat') ? json({}, 401) : transport(path, init))
    await session.signIn('x', 'x')
    await expect(session.request('/organizations/1/chat', 'POST', { message: 'hi' }, undefined, 'key-1')).rejects.toMatchObject({ status: 503 })
    expect(renewals(calls)).toBe(1)
    expect(await session.me()).toEqual(user)
  })

  it('joins a team only after another tab has renewed its sign-in, so the browser keeps the cookie of whoever joined', async () => {
    const { transport, expire } = server(), tab = browser(), log: string[] = []
    let joining: Promise<void> | undefined
    const watched: typeof fetch = async (path, init) => {
      log.push(`sent ${String(path).slice(7)}`)
      if (log.at(-1) === 'sent /auth/refresh') joining ??= second.join(token('i'), 'x')  // while the renewal is on its way
      const answer = await transport(path, init)
      log.push(`answered ${String(path).slice(7)}`)
      return answer
    }
    const first = new DashboardSession(watched, tab()), second = new DashboardSession(watched, tab())
    await first.signIn('x', 'x')
    await second.restore()
    expire()
    await Promise.allSettled([first.me()])
    await joining
    expect(log.filter(line => line.includes('/auth/')).slice(2, 6)).toEqual(['sent /auth/refresh', 'answered /auth/refresh',
      'sent /auth/invitations/accept', 'answered /auth/invitations/accept'])
  })

  it('tells the other tabs when somebody signs in or out, and they stop using the old token', async () => {
    const { transport } = server(), tab = browser(), changed = vi.fn()
    const first = new DashboardSession(transport, tab()), second = new DashboardSession(transport, tab(), changed)
    await first.signIn('x', 'x')
    await vi.waitFor(() => expect(changed).toHaveBeenCalledTimes(1))
    await second.restore()
    await first.signOut()
    await vi.waitFor(() => expect(changed).toHaveBeenCalledTimes(2))
    await expect(second.me()).rejects.toMatchObject({ status: 401 })
    expect(await second.restore()).toBe(false)
  })
})
