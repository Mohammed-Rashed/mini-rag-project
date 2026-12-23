/* Reading and changing data on a page: loading, polling, errors and pages of a list. */
import { useEffect, useRef, useState } from 'react'
import { ApiError, StaleSession } from './session'
import type { Page } from './knowledge-api'
import type { knowledgeCopy } from './knowledge-copy'

type Labels = typeof knowledgeCopy.en
type Failure = (error: unknown) => void

export function errorText(error: unknown, t: Labels, write = false) {
  if (!(error instanceof ApiError)) return write ? t.uncertain : t.unavailable
  if ([401, 403, 404].includes(error.status)) return t.denied
  if (error.status === 429) return t.limited
  if (error.status === 409) return t.conflict
  if (error.status === 413) return t.large
  if (error.status === 415) return t.unsupported
  if (error.code === 'ocr_required') return t.ocr
  if (error.status === 422) return t.invalid
  return write ? t.uncertain : t.unavailable
}

// A component owns each request/timer. Switching org/KB unmounts that owner.
export function useCollection<T>(read: (signal: AbortSignal) => Promise<Page<T>>, shouldPoll: (items: T[]) => boolean, onFailure: Failure) {
  const [data, setData] = useState<Page<T> | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [revision, setRevision] = useState(0)
  const failure = useRef(onFailure)
  failure.current = onFailure
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    setData(null); setLoading(true); setError(null)
    async function load() {
      try {
        const result = await read(controller.signal)
        if (controller.signal.aborted) return
        setData(result); setError(null)
        if (shouldPoll(result.items)) timer = setTimeout(load, 3000)
      } catch (problem) {
        if (controller.signal.aborted || problem instanceof StaleSession) return
        setData(null); setError(problem); failure.current(problem)
        // Stop polling on failure; retry is an explicit read, never a repeated write.
      } finally { if (!controller.signal.aborted) setLoading(false) }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [read, shouldPoll, revision])
  // Clears the list in the same step: the old rows must not come back for a moment after a change was saved.
  function refresh() { setData(null); setLoading(true); setError(null); setRevision(v => v + 1) }
  return { data, error, loading, refresh }
}

export function useMutation(onFailure: Failure) {
  const active = useRef(false)
  const lifetime = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [notice, setNotice] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    return () => controller.abort()
  }, [])
  async function run<T>(action: (signal: AbortSignal) => Promise<T>, success: (value: T) => void, message: string) {
    const controller = lifetime.current
    if (active.current || !controller || controller.signal.aborted) return
    active.current = true; setBusy(true); setError(null); setNotice('')
    try {
      const result = await action(controller.signal)
      if (controller.signal.aborted) return
      success(result); setNotice(message)
    } catch (problem) {
      if (!controller.signal.aborted && !(problem instanceof StaleSession)) { setError(problem); onFailure(problem) }
    } finally {
      active.current = false
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return { run, busy, error, notice, reset: () => { setError(null); setNotice('') } }
}

export function Pager({ page, pages, change, t, disabled }: { page: number; pages: number; change: (value: number) => void; t: Pick<Labels,'previous'|'next'|'page'|'total'>; disabled: boolean }) {
  if (pages <= 1 && page === 1) return null
  return <div className="pager" role="group" aria-label={t.page}>
    <button disabled={disabled || page <= 1} onClick={() => change(page - 1)}>{t.previous}</button>
    <span>{t.page} {page} {t.total} {Math.max(pages, 1)}</span>
    <button disabled={disabled || page >= pages} onClick={() => change(page + 1)}>{t.next}</button>
  </div>
}

/** Reads once, and again when `read` changes. Without one it waits. */
export function useLoad<T>(read: ((signal: AbortSignal) => Promise<T>) | null, onFailure: Failure) {
  const [state, setState] = useState<{ data: T | null; error: unknown; loading: boolean }>({ data: null, error: null, loading: true })
  const failure = useRef(onFailure)
  failure.current = onFailure
  useEffect(() => {
    if (!read) return
    const controller = new AbortController()
    setState({ data: null, error: null, loading: true })
    read(controller.signal).then(data => { if (!controller.signal.aborted) setState({ data, error: null, loading: false }) })
      .catch(error => {
        if (controller.signal.aborted || error instanceof StaleSession) return
        setState({ data: null, error, loading: false }); failure.current(error)
      })
    return () => controller.abort()
  }, [read])
  return state
}
