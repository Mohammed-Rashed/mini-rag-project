import { describe, expect, it, vi } from 'vitest'
import { DashboardSession } from './session'
import { KnowledgeApi, canRetry, newPublicId, pending } from './knowledge-api'

const org = '00000000-0000-4000-8000-000000000001'
const kb = { id: '00000000-0000-4000-8000-000000000002', name: 'Support', public_id: 'Support', status: 'ACTIVE', content_epoch: 0 }
const doc = { document_id: '00000000-0000-4000-8000-000000000003', kb_id: kb.id, name: 'policy.txt', mime: 'text/plain',
  checksum: 'abc', status: 'QUEUED', version_id: '00000000-0000-4000-8000-000000000004', active_version_id: null,
  version_no: 1, version_status: 'QUEUED', job_id: '00000000-0000-4000-8000-000000000005', job_status: 'QUEUED', job_attempts: 0, error_code: null }
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status })
async function fixture() {
  const transport = vi.fn<typeof fetch>().mockResolvedValueOnce(json({ access_token: 'a'.repeat(43), refresh_token: 'b'.repeat(43), token_type: 'bearer', expires_in: 900 }))
  const session = new DashboardSession(transport)
  await session.signIn('x', 'x')
  return { api: new KnowledgeApi(session, org), transport, session, signal: new AbortController().signal }
}

describe('tenant KB/documents API', () => {
  it('scopes paths, validates pagination and retains the caller cancellation signal', async () => {
    const { api, transport, signal } = await fixture()
    transport.mockResolvedValueOnce(json({ items: [kb], page: 2, page_size: 20, total_pages: 2 }))
    expect((await api.knowledgeBases(2, signal)).items).toEqual([kb])
    expect(transport.mock.lastCall?.[0]).toBe(`/api/v1/organizations/${org}/knowledge-bases?page=2&page_size=20`)
    const controller = new AbortController()
    transport.mockResolvedValueOnce(json({ items: [], page: 1, page_size: 20, total_pages: 0 }))
    await api.knowledgeBases(1, controller.signal)
    controller.abort()
    expect(transport.mock.lastCall?.[1]?.signal?.aborted).toBe(true)
    await expect(api.knowledgeBases(0, signal)).rejects.toMatchObject({ status: 400 })
  })

  it('rejects mismatched KBs, duplicate IDs and malformed pages', async () => {
    const { api, transport, signal } = await fixture()
    for (const payload of [
      { items: [{ ...doc, kb_id: org }], page: 1, page_size: 20, total_pages: 1 },
      { items: [doc, doc], page: 1, page_size: 20, total_pages: 1 },
      { items: [doc], page: 2, page_size: 20, total_pages: 1 },
    ]) {
      transport.mockResolvedValueOnce(json(payload))
      await expect(api.documents(kb.id, 1, signal)).rejects.toMatchObject({ status: 502 })
    }
    expect(() => new KnowledgeApi(new DashboardSession(transport), '../../auth')).toThrow()
  })

  it('sends a real multipart upload and lets fetch assign its boundary', async () => {
    const { api, transport, signal } = await fixture()
    transport.mockResolvedValueOnce(json(doc, 202))
    await api.upload(kb.id, new File(['سياسة التوصيل'], 'policy.TXT', { type: '' }), signal)
    const init = transport.mock.lastCall?.[1]
    expect(init?.method).toBe('POST')
    expect(init?.headers).not.toHaveProperty('Content-Type')
    expect(init?.body).toBeInstanceOf(FormData)
    const file = (init?.body as FormData).get('file') as File
    expect(file.type).toBe('text/plain')
    expect(file.name).toBe('policy.TXT')
    expect(await file.text()).toBe('سياسة التوصيل')
  })

  it('rejects empty and unsupported files before a request', async () => {
    const { api, transport, signal } = await fixture()
    for (const file of [new File([], 'empty.txt'), new File(['x'], 'bad.exe')]) {
      await expect(api.upload(kb.id, file, signal)).rejects.toMatchObject({ status: 415 })
    }
    expect(transport).toHaveBeenCalledTimes(1)
  })

  it('never repeats create/upload/retry/delete without a renewed sign-in, or after an uncertain failure', async () => {
    for (const action of ['create', 'upload', 'retry', 'remove']) {
      const { api, transport, signal } = await fixture()
      transport.mockResolvedValueOnce(json({}, 401)).mockResolvedValueOnce(json({}, 401))  // the write, then the renewal
      const operation = action === 'create' ? api.create('Name', 'Id', signal) :
        action === 'upload' ? api.upload(kb.id, new File(['x'], 'policy.txt'), signal) :
        action === 'retry' ? api.retry(doc.document_id, signal) : api.remove(doc.document_id, signal)
      await expect(operation).rejects.toMatchObject({ status: 401 })
      expect(transport.mock.calls.filter(([url]) => !String(url).includes('/auth/'))).toHaveLength(1)
    }
    const { api, transport, signal } = await fixture()
    transport.mockRejectedValueOnce(new Error('private storage diagnostic'))
    await expect(api.retry(doc.document_id, signal)).rejects.toMatchObject({ status: 0 })
    expect(transport).toHaveBeenCalledTimes(2)
  })

  it('gives every knowledge base and assistant an internal ID the server accepts, whatever its name', () => {
    for (const name of ['سياسة الشحن', 'Shipping policy 2', '  -- ', 'x'.repeat(100)]) {
      const id = newPublicId(name)
      expect(id).toMatch(/^[A-Za-z0-9]{6,64}$/)
      expect(newPublicId(name)).not.toBe(id)
    }
    expect(newPublicId('Shipping policy 2')).toMatch(/^Shippingpolicy2[0-9a-f]{6}$/)
  })

  it('answers a question, edits the version that was read and notices a deleted answer', async () => {
    const { api, transport, signal } = await fixture()
    const answer = { document_id: doc.document_id, version_no: 3, question: 'q', answer: 'a', state: 'ready' as const }
    const sent = () => { const [url, init] = transport.mock.lastCall!; return [init?.method, url, JSON.parse(String(init?.body))] }
    transport.mockResolvedValueOnce(json({ ...answer, version_no: 1, state: 'preparing' }, 202))
    expect(await api.answerQuestion(kb.id, { question: 'q', answer: 'a' }, signal)).toMatchObject({ version_no: 1, state: 'preparing' })
    expect(sent()).toEqual(['POST', `/api/v1/organizations/${org}/reports/questions/unanswered/${kb.id}/answer`, { question: 'q', answer: 'a' }])
    transport.mockResolvedValueOnce(json({ ...answer, version_no: 4 }, 202))
    await api.editAnswer(answer, { question: 'q2', answer: 'b' }, signal)
    expect(sent()).toEqual(['PUT', `/api/v1/organizations/${org}/documents/${doc.document_id}/answer`, { question: 'q2', answer: 'b', version_no: 3 }])
    transport.mockResolvedValueOnce(json({ ...doc, written_answer: answer }))
    expect(await api.answer(doc.document_id, signal)).toEqual(answer)
    transport.mockResolvedValueOnce(json({ ...doc, status: 'DELETED', written_answer: null }))
    expect(await api.answer(doc.document_id, signal)).toBeNull()
    for (const bad of [{ ...answer, state: 'lost' }, { ...answer, version_no: 0 }, { ...answer, answer: '' }, { ...answer, document_id: 'x' }]) {
      transport.mockResolvedValueOnce(json({ items: [{ ...doc, written_answer: bad }], page: 1, page_size: 20, total_pages: 1 }))
      await expect(api.documents(kb.id, 1, signal)).rejects.toMatchObject({ status: 502 })
    }
  })

  it('retains only allowlisted public validation codes', async () => {
    const { api, transport, signal } = await fixture()
    transport.mockResolvedValueOnce(json({ detail: 'ocr_required' }, 422))
    await expect(api.upload(kb.id, new File(['%PDF-x'], 'scan.pdf'), signal)).rejects.toMatchObject({ code: 'ocr_required' })
    transport.mockResolvedValueOnce(json({ detail: 'secret connection string' }, 503))
    await expect(api.create('Name', 'Id', signal)).rejects.toMatchObject({ code: '' })
  })

  it('matches processing and cleanup retry permissions without allowing duplicate pending work', () => {
    expect(pending(doc)).toBe(true)
    expect(canRetry(doc, 'OWNER')).toBe(false)
    const failed = { ...doc, job_status: 'FAILED' }
    expect(canRetry(failed, 'EDITOR')).toBe(true)
    expect(canRetry(failed, 'VIEWER')).toBe(false)
    expect(canRetry({ ...failed, status: 'DELETING' }, 'EDITOR')).toBe(false)
    expect(canRetry({ ...failed, status: 'DELETING' }, 'ADMIN')).toBe(true)
    expect(canRetry({ ...failed, status: 'DELETED' }, 'ADMIN')).toBe(false)
    expect(pending({ ...failed, status: 'DELETING' })).toBe(false)
  })
})
