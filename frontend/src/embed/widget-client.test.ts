import { afterEach, expect, it, vi } from 'vitest'
import { WidgetClient, WidgetError } from './widget-client'
import { chatStore } from './session-store'
import { identityMessage, isEarlySignOut, isInit, widgetIdFrom } from './handshake'

const token = (c: string) => `mr_ws_${c.repeat(43)}`
const conv = '00000000-0000-4000-8000-000000000001'
const msg = '00000000-0000-4000-8000-000000000002'
const config = { name: 'Nour', welcome_message: 'Hi', primary_color: '#123456', position: 'left', language: 'ar', citations: 'title' }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
const session = (t = token('a'), expires_in = 900) => json({ session_token: t, expires_in, conversation_id: conv, config }, 201)
const answer = { conversation_id: conv, message_id: msg, status: 'answered', answer: 'Sunday', sources: [{ document_name: 'faq.pdf', page: 2 }] }
const resumeKey = (c: string) => `mr_wr_${c.repeat(43)}`
/** One browser tab's sessionStorage. */
const tab = () => {
  const values = new Map<string, string>()
  return { getItem: (k: string) => values.get(k) ?? null, setItem: (k: string, v: string) => { values.set(k, v) },
    removeItem: (k: string) => { values.delete(k) } } as Storage
}
const savedIn = (storage: Storage) => chatStore('w_demo01', 'https://a.com', () => storage)
const problem = (code: string, status: number) => json({ error: { code } }, status)
const auth = (call: Parameters<typeof fetch>) => (call[1]!.headers as Record<string, string>).Authorization ?? null
afterEach(() => vi.useRealTimers())

it('opens with the browser-verified parent origin and never sends credentials or storage', async () => {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session())
  const client = new WidgetClient('w_demo01', 'https://shop.example.com', transport)
  expect(await client.open()).toMatchObject({ name: 'Nour', language: 'ar', position: 'left' })
  const [url, init] = transport.mock.calls[0]
  expect(url).toBe('/api/v1/widget/session')
  expect(JSON.parse(init!.body as string)).toEqual({ widget_id: 'w_demo01', parent_origin: 'https://shop.example.com' })
  expect(init!.credentials).toBe('omit')
  expect(init!.headers).not.toHaveProperty('Authorization')
  expect(client.conversationId).toBe(conv)
  client.end()
})

it('rejects malformed session, config and replies', async () => {
  for (const bad of [{ session_token: 'mr_live_x' }, { session_token: token('a'), expires_in: 900, conversation_id: conv, config: { ...config, primary_color: 'red' } }]) {
    const client = new WidgetClient('w_demo01', 'https://a.com', vi.fn<typeof fetch>().mockResolvedValueOnce(json(bad, 201)))
    await expect(client.open()).rejects.toMatchObject({ status: 502 })
  }
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session()).mockResolvedValueOnce(json({ ...answer, sources: [{ text: 'excerpt' }] }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  await expect(client.chat('q', 'm1')).rejects.toMatchObject({ status: 502 })
  client.end()
})

it('sends the bearer token, keeps one message id and renews once after a 401', async () => {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session(token('a')))
    .mockResolvedValueOnce(json({ error: { code: 'invalid_session' } }, 401))
    .mockResolvedValueOnce(json({ session_token: token('b'), expires_in: 900, conversation_id: conv }))
    .mockResolvedValueOnce(json(answer))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  expect((await client.chat(' When? ', 'm-1')).sources).toEqual([{ document_name: 'faq.pdf', page: 2 }])
  const calls = transport.mock.calls.map(([url, init]) => [url, (init!.headers as Record<string, string>).Authorization ?? null, init!.body ?? null])
  expect(calls[1]).toEqual(['/api/v1/widget/chat', `Bearer ${token('a')}`, JSON.stringify({ message: 'When?', client_message_id: 'm-1' })])
  expect(calls[2]).toEqual(['/api/v1/widget/session/refresh', `Bearer ${token('a')}`, null])
  expect(calls[3]).toEqual(['/api/v1/widget/chat', `Bearer ${token('b')}`, JSON.stringify({ message: 'When?', client_message_id: 'm-1' })])
  client.end()
})

it('reports an ended session when renewal fails and maps server codes', async () => {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session())
    .mockResolvedValueOnce(json({ error: { code: 'session_expired' } }, 401))
    .mockResolvedValueOnce(json({ error: { code: 'session_expired' } }, 401))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  await expect(client.chat('q', 'm1')).rejects.toEqual(new WidgetError(401, 'session_ended'))
  expect(client.active).toBe(false)
  const busy = new WidgetClient('w_demo01', 'https://a.com', vi.fn<typeof fetch>().mockResolvedValueOnce(json({ error: { code: 'rate_limited' } }, 429)))
  await expect(busy.open()).rejects.toMatchObject({ status: 429, code: 'rate_limited' })
  const offline = new WidgetClient('w_demo01', 'https://a.com', vi.fn<typeof fetch>().mockRejectedValueOnce(new TypeError('Failed')))
  await expect(offline.open()).rejects.toMatchObject({ status: 0, code: 'network_error' })
})

it('renews before expiry on a timer, sharing one in-flight refresh', async () => {
  vi.useFakeTimers()
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session(token('a'), 120))
    .mockResolvedValue(json({ session_token: token('c'), expires_in: 900, conversation_id: conv }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  await vi.advanceTimersByTimeAsync(59_000)
  expect(transport).toHaveBeenCalledTimes(1)
  await vi.advanceTimersByTimeAsync(2_000)
  expect(transport).toHaveBeenCalledTimes(2)
  expect(String(transport.mock.calls[1][0])).toContain('session/refresh')
  client.end()
})

it('validates input locally before any request', async () => {
  const transport = vi.fn<typeof fetch>()
  expect(() => new WidgetClient('nope', 'https://a.com', transport)).toThrow()
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await expect(client.chat('q', 'm1')).rejects.toMatchObject({ code: 'session_ended' })
  await expect(client.chat(' ', 'm1')).rejects.toMatchObject({ status: 422 })
  await expect(client.chat('q', 'bad id/')).rejects.toMatchObject({ status: 422 })
  expect(transport).not.toHaveBeenCalled()
})

it('accepts INIT only once-shaped, from the real parent, and reads a valid widget id', () => {
  const parent = {}
  const ok = { data: { type: 'SANAD_INIT', v: 1 }, source: parent, origin: 'https://shop.example.com' }
  expect(isInit(ok, parent)).toBe(true)
  expect(isInit({ ...ok, source: {} }, parent)).toBe(false)
  expect(isInit({ ...ok, origin: 'null' }, parent)).toBe(false)
  expect(isInit({ ...ok, data: { type: 'SANAD_INIT', v: 1, parent_origin: 'https://evil.com' } }, parent)).toBe(false)
  expect(isInit({ ...ok, data: 'SANAD_INIT' }, parent)).toBe(false)
  expect(widgetIdFrom('?widget=w_demo01&lang=ar')).toBe('w_demo01')
  expect(widgetIdFrom('?widget=<script>')).toBeNull()
  const signOut = { ...ok, data: { type: 'SANAD_SIGN_OUT', v: 1 } }  // EXT-09.D: may come before INIT
  expect([isEarlySignOut(signOut, parent), isEarlySignOut(ok, parent), isEarlySignOut({ ...signOut, source: {} }, parent), isInit(signOut, parent)])
    .toEqual([true, false, false, false])
})

it('exchanges a page assertion with the session token and signs out (EXT-09.C)', async () => {
  const jws = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl'
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...JSON.parse(await session().text()), config: { ...config, customer_verification: true } }, 201))
    .mockResolvedValueOnce(json({ verified: true, expires_in: 1800 }, 201)).mockResolvedValueOnce(json({ verified: false }))
  const client = new WidgetClient('w_demo01', 'https://shop.example.com', transport)
  expect((await client.open()).customer_verification).toBe(true)
  expect(await client.verify(jws)).toBe(1800)
  const [url, init] = transport.mock.calls[1]
  expect(url).toBe('/api/v1/widget/verification')
  expect(JSON.parse(init!.body as string)).toEqual({ assertion: jws })
  expect((init!.headers as Record<string, string>).Authorization).toBe(`Bearer ${token('a')}`)
  await client.signOut()
  expect(transport.mock.calls[2][0]).toBe('/api/v1/widget/verification/revoke')
  await expect(client.verify('not-a-jws')).rejects.toMatchObject({ code: 'verification_failed' })
  expect(transport).toHaveBeenCalledTimes(3)
  client.end()
})

it('accepts identity messages only from the parent at the verified origin', () => {
  const parent = {}
  const ok = { source: parent, origin: 'https://shop.example.com', data: { type: 'SANAD_IDENTITY', v: 1, assertion: 'a.b.c' } }
  expect(identityMessage(ok, parent, 'https://shop.example.com')).toEqual(ok.data)
  expect(identityMessage({ ...ok, data: { type: 'SANAD_SIGN_OUT', v: 1 } }, parent, 'https://shop.example.com')).toEqual({ type: 'SANAD_SIGN_OUT', v: 1 })
  expect(identityMessage({ ...ok, data: { type: 'SANAD_NO_IDENTITY', v: 1 } }, parent, 'https://shop.example.com')).toEqual({ type: 'SANAD_NO_IDENTITY', v: 1 })
  expect(identityMessage(ok, parent, null)).toBeNull()
  expect(identityMessage({ ...ok, origin: 'https://evil.example' }, parent, 'https://shop.example.com')).toBeNull()
  expect(identityMessage({ ...ok, source: {} }, parent, 'https://shop.example.com')).toBeNull()
  expect(identityMessage({ ...ok, data: { ...ok.data, extra: 1 } }, parent, 'https://shop.example.com')).toBeNull()
})

it('polls staff replies with the bearer token and validates their order (EXT-03.B)', async () => {
  const staff = (sequence: number, text = 'أهلاً') => ({ id: `00000000-0000-4000-8000-${String(sequence).padStart(12, '0')}`, sequence, text,
    created_at: '2026-12-21T10:00:00Z' })
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session())
    .mockResolvedValueOnce(json({ handoff: 'staff', messages: [staff(3), staff(5)] }))
  const client = new WidgetClient('w_demo01', 'https://shop.example.com', transport)
  await client.open()
  const update = await client.staffMessages(2)
  expect(update).toEqual({ handoff: 'staff', messages: [{ id: staff(3).id, sequence: 3, text: 'أهلاً' }, { id: staff(5).id, sequence: 5, text: 'أهلاً' }] })
  const [url, init] = transport.mock.calls[1]
  expect(url).toBe('/api/v1/widget/messages?after=2')
  expect(init!.method).toBe('GET')
  expect(init!.headers).toHaveProperty('Authorization', `Bearer ${token('a')}`)
  for (const bad of [{ handoff: 'human', messages: [] }, { handoff: 'staff', messages: [staff(2)] }, { handoff: 'staff', messages: [staff(4), staff(3)] },
                     { handoff: 'staff', messages: [staff(3, '')] }]) {
    transport.mockResolvedValueOnce(json(bad))
    await expect(client.staffMessages(2)).rejects.toMatchObject({ status: 502 })
  }
  await expect(client.staffMessages(-1)).rejects.toMatchObject({ status: 400 })
  client.end()
  await expect(client.staffMessages(0)).rejects.toMatchObject({ status: 401 })
})

it('sends a bot proof when given and reads the public site key from a bot-check response (EXT-09.B)', async () => {
  const transport = vi.fn<typeof fetch>()
    .mockResolvedValueOnce(new Response(JSON.stringify({ error: { code: 'bot_check_required' } }), { status: 403,
      headers: { 'X-Bot-Check-Site-Key': '0x4AAAAAAA' } }))
    .mockResolvedValueOnce(session())
    .mockResolvedValueOnce(new Response(JSON.stringify({ error: { code: 'bot_check_required' } }), { status: 403,
      headers: { 'X-Bot-Check-Site-Key': '<script>' } }))
  const client = new WidgetClient('w_demo01', 'https://shop.example.com', transport)
  await expect(client.open()).rejects.toMatchObject({ status: 403, code: 'bot_check_required', siteKey: '0x4AAAAAAA' })
  await client.open(undefined, 'proof.token-1')
  expect(JSON.parse(transport.mock.calls[1][1]!.body as string)).toEqual({ widget_id: 'w_demo01',
    parent_origin: 'https://shop.example.com', bot_token: 'proof.token-1' })
  await expect(client.open()).rejects.toMatchObject({ code: 'bot_check_required', siteKey: undefined })
  await expect(client.open(undefined, 'has space')).rejects.toMatchObject({ code: 'bot_check_failed' })
  client.end()
})

it('accepts the away notice sent while a conversation waits for staff (EXT-03.D)', async () => {
  const away = { ...answer, status: 'away', answer: 'Our team is away; we will reply here.', sources: [] }
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session()).mockResolvedValueOnce(json(away))
    .mockResolvedValueOnce(json({ ...answer, status: 'sleeping' }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  expect(await client.chat('still there?', 'm-1')).toMatchObject({ status: 'away', answer: away.answer })
  await expect(client.chat('again', 'm-2')).rejects.toMatchObject({ status: 502 })
  client.end()
})

it('knows which replies can be rated: every answer except a greeting (AQ-02)', async () => {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session()).mockResolvedValueOnce(json(answer))
    .mockResolvedValueOnce(json({ ...answer, answer: 'Hello! How can I help you?', sources: [], rateable: false }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  expect(await client.chat('q', 'm-1')).toMatchObject({ status: 'answered', rateable: true })
  expect(await client.chat('hi', 'm-2')).toMatchObject({ status: 'answered', rateable: false })
  client.end()
})

it('rates one answer with the session token, renewing once after a 401 (EXT-07.A)', async () => {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session(token('a')))
    .mockResolvedValueOnce(json({ error: { code: 'session_expired' } }, 401))
    .mockResolvedValueOnce(json({ session_token: token('b'), expires_in: 900, conversation_id: conv }))
    .mockResolvedValueOnce(json({ message_id: msg, rating: 'down' }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await expect(client.rate(msg, { rating: 'up' })).rejects.toMatchObject({ status: 401 })
  await client.open()
  await expect(client.rate('../chat', { rating: 'up' })).rejects.toMatchObject({ status: 422 })
  await client.rate(msg, { rating: 'down', reason: 'unclear' })
  const [url, init] = transport.mock.calls[3]
  expect(url).toBe('/api/v1/widget/feedback')
  expect((init!.headers as Record<string, string>).Authorization).toBe(`Bearer ${token('b')}`)
  expect(JSON.parse(init!.body as string)).toEqual({ message_id: msg, rating: 'down', reason: 'unclear' })
  client.end()
})

// EXT-09.D: the chat continues on the next page of the same tab.
const page = { ...JSON.parse(JSON.stringify({ session_token: token('n'), expires_in: 900, conversation_id: conv, config, handoff: 'staff', verified_for: null })),
  messages: [
    { id: '00000000-0000-4000-8000-000000000011', sequence: 1, role: 'user', text: 'When?' },
    { id: msg, sequence: 2, role: 'assistant', text: 'Sunday', status: 'answered', sources: [{ document_name: 'faq.pdf', page: 2 }], rateable: true, rating: 'up' },
    { id: '00000000-0000-4000-8000-000000000013', sequence: 5, role: 'staff', text: 'أهلاً' }] }

it('keeps only the resume key for the next page, which continues the same chat (EXT-09.D)', async () => {
  const storage = tab()
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...JSON.parse(await session().text()), resume_key: resumeKey('k') }, 201))
    .mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json(answer))
  const first = new WidgetClient('w_demo01', 'https://a.com', transport, { saved: savedIn(storage) })
  expect(await first.resume()).toBeNull()             // nothing saved yet: no request
  await first.open()
  expect(savedIn(storage).read()).toEqual({ key: resumeKey('k'), seen: 0 })
  expect(storage.getItem('sanad:w_demo01:https://a.com')).not.toContain('mr_ws_')
  first.end()
  const second = new WidgetClient('w_demo01', 'https://a.com', transport, { saved: savedIn(storage) })
  const chat = await second.resume()
  expect(chat).toMatchObject({ handoff: 'staff', verifiedFor: null, config: { name: 'Nour' } })
  expect(chat!.messages.map(m => [m.role, m.text, m.reply?.sources ?? null, m.rating])).toEqual([['user', 'When?', null, undefined],
    ['assistant', 'Sunday', [{ document_name: 'faq.pdf', page: 2 }], 'up'], ['staff', 'أهلاً', null, undefined]])
  const [url, init] = transport.mock.calls[1]
  expect([url, auth(transport.mock.calls[1]), JSON.parse(init!.body as string)]).toEqual(['/api/v1/widget/session/resume', `Bearer ${resumeKey('k')}`,
    { widget_id: 'w_demo01', parent_origin: 'https://a.com' }])
  await second.chat('And?', 'm-9')
  expect(auth(transport.mock.calls[2])).toBe(`Bearer ${token('n')}`)
  second.end()
})

it('starts clean only when the saved chat is really gone (EXT-09.D)', async () => {
  for (const [code, status, gone] of [['invalid_session', 401, true], ['session_expired', 401, true], ['customer_changed', 409, true],
    ['rate_limited', 429, false], ['unavailable', 503, false], ['customer_verification_required', 403, false]] as const) {
    const saved = savedIn(tab())
    saved.start(resumeKey('k'))
    const client = new WidgetClient('w_demo01', 'https://a.com', vi.fn<typeof fetch>().mockResolvedValueOnce(problem(code, status)), { saved })
    if (gone) expect(await client.resume()).toBeNull()
    else await expect(client.resume()).rejects.toMatchObject({ code, status })
    expect(saved.read()?.key ?? null).toBe(gone ? null : resumeKey('k'))
  }
  for (const bad of [{ messages: [{ ...page.messages[0], role: 'system' }] }, { messages: [page.messages[1], page.messages[0]] },
    { messages: [{ ...page.messages[1], sources: [{ text: 'excerpt' }] }] }, { handoff: 'human' }, { verified_for: 0 }, { session_token: 'mr_live_x' }]) {
    const saved = savedIn(tab())
    saved.start(resumeKey('k'))
    const client = new WidgetClient('w_demo01', 'https://a.com', vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...page, ...bad })), { saved })
    await expect(client.resume()).rejects.toMatchObject({ status: 502 })
    expect(client.active).toBe(false)
  }
})

it('asks the page who is signed in before reopening a signed-in chat (EXT-09.D)', async () => {
  const jws = 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl'
  const saved = savedIn(tab())
  saved.start(resumeKey('k'))
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(problem('customer_verification_required', 403)).mockResolvedValueOnce(json({ ...page, verified_for: 1800 }))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport, { saved, identity: async () => jws })
  expect((await client.resume())!.verifiedFor).toBe(1800)
  expect(transport.mock.calls.map(([, init]) => JSON.parse(init!.body as string).assertion ?? null)).toEqual([null, jws])
  client.end()
})

it('recovers a chat whose token stopped working, without asking twice (EXT-09.D)', async () => {
  const saved = savedIn(tab()), onResumed = vi.fn()
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ ...JSON.parse(await session().text()), resume_key: resumeKey('k') }, 201))
    .mockResolvedValueOnce(problem('session_expired', 401)).mockResolvedValueOnce(problem('session_expired', 401))  // the phone slept
    .mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json(answer))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport, { saved, onResumed })
  await client.open()
  expect(await client.chat('q', 'm-1')).toMatchObject({ answer: 'Sunday' })
  expect(transport.mock.calls.map(([url]) => String(url).split('/widget/')[1])).toEqual(['session', 'chat', 'session/refresh', 'session/resume', 'chat'])
  expect(transport.mock.calls[4][1]!.body).toBe(transport.mock.calls[1][1]!.body)
  expect(onResumed).toHaveBeenCalledTimes(1)
  // Offline while recovering: the error is reported, the chat is kept and the next message tries again.
  transport.mockResolvedValueOnce(problem('session_expired', 401)).mockResolvedValueOnce(problem('session_expired', 401))
    .mockRejectedValueOnce(new TypeError('Failed')).mockResolvedValueOnce(json(page)).mockResolvedValueOnce(json(answer))
  await expect(client.chat('q2', 'm-2')).rejects.toMatchObject({ code: 'network_error' })
  expect(await client.chat('q2', 'm-2')).toMatchObject({ answer: 'Sunday' })
  client.end()
  await expect(client.chat('q3', 'm-3')).rejects.toMatchObject({ code: 'session_ended' })  // a replaced client never reopens the chat
  expect(transport).toHaveBeenCalledTimes(10)
})

it('waits for the answer an earlier page asked for, with the same id (EXT-09.D)', async () => {
  vi.useFakeTimers()
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(session()).mockResolvedValueOnce(problem('request_pending', 409))
    .mockResolvedValueOnce(problem('request_pending', 409)).mockResolvedValueOnce(json(answer))
  const client = new WidgetClient('w_demo01', 'https://a.com', transport)
  await client.open()
  const waiting = client.chat('q', 'm-1')
  await vi.advanceTimersByTimeAsync(1900)
  expect(transport).toHaveBeenCalledTimes(2)
  await vi.advanceTimersByTimeAsync(2200)
  expect(await waiting).toMatchObject({ answer: 'Sunday' })
  expect(new Set(transport.mock.calls.slice(1).map(([, init]) => init!.body)).size).toBe(1)
  transport.mockImplementation(async () => problem('request_pending', 409))  // it never arrives: give up, the visitor can retry
  const never = expect(client.chat('q', 'm-2')).rejects.toMatchObject({ code: 'request_pending' })
  await vi.advanceTimersByTimeAsync(110_000)
  await never
  client.end()
})

it('starting over and signing out leave nothing to reopen (EXT-09.D)', async () => {
  const saved = savedIn(tab())
  const transport = vi.fn<typeof fetch>().mockImplementation(async url => String(url).endsWith('/session')
    ? json({ ...JSON.parse(await session().text()), resume_key: resumeKey('k') }, 201) : json({}))
  const over = new WidgetClient('w_demo01', 'https://a.com', transport, { saved })
  await over.open()
  await over.finish()
  expect(saved.read()).toBeNull()
  expect(over.active).toBe(false)
  const [url, init] = transport.mock.calls[1]
  expect([url, auth(transport.mock.calls[1]), init!.keepalive]).toEqual(['/api/v1/widget/session/end', `Bearer ${resumeKey('k')}`, true])
  const left = new WidgetClient('w_demo01', 'https://a.com', transport, { saved })
  await left.open()
  await left.signOut()
  expect(saved.read()).toBeNull()
  expect([transport.mock.calls[3][0], transport.mock.calls[3][1]!.keepalive]).toEqual(['/api/v1/widget/verification/revoke', true])
  expect(left.active).toBe(true)                      // the page on screen keeps working
  left.end()
})

it('the saved chat is separate per widget and website, and survives nothing it cannot trust (EXT-09.D)', () => {
  const storage = tab(), saved = savedIn(storage)
  saved.update({ seen: 4 })                           // nothing saved: nothing appears
  expect(saved.read()).toBeNull()
  saved.start('mr_ws_' + 'a'.repeat(43))              // an older server sends no resume key
  expect(saved.read()).toBeNull()
  saved.start(resumeKey('k'))
  saved.update({ seen: 4, pending: { id: 'm-1', text: 'When?' } })
  expect(saved.read()).toEqual({ key: resumeKey('k'), seen: 4, pending: { id: 'm-1', text: 'When?' } })
  saved.update({ pending: undefined })
  expect(saved.read()).toEqual({ key: resumeKey('k'), seen: 4 })
  expect(chatStore('w_other01', 'https://a.com', () => storage).read()).toBeNull()
  expect(chatStore('w_demo01', 'https://b.com', () => storage).read()).toBeNull()
  for (const damaged of ['', '{', '5', '{"key":"x"}']) {
    storage.setItem('sanad:w_demo01:https://a.com', damaged)
    expect(saved.read()).toBeNull()
  }
  const blocked = chatStore('w_demo01', 'https://a.com', () => { throw new DOMException('denied', 'SecurityError') })
  blocked.start(resumeKey('k')); blocked.update({ seen: 1 }); blocked.clear()
  expect(blocked.read()).toBeNull()
})
