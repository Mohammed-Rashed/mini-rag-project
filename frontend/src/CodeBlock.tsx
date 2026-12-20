import { useEffect, useRef, useState } from 'react'
import type { integrationCopy } from './integration-copy'

type Labels = Pick<typeof integrationCopy.en, 'copy' | 'copied' | 'copyFailed'>

export function CodeBlock({ code, label, t, secret = false }: { code: string; label: string; t: Labels; secret?: boolean }) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle')
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(timer.current), [])
  async function copy() {
    try { await navigator.clipboard.writeText(code); setState('copied') } catch { setState('failed') }
    clearTimeout(timer.current); timer.current = setTimeout(() => setState('idle'), 2500)
  }
  return <div className={`code-block${secret ? ' is-secret' : ''}`}>
    <pre dir="ltr" tabIndex={0} aria-label={label}><code>{code}</code></pre>
    <button type="button" className="copy" onClick={() => void copy()} aria-label={`${t.copy}: ${label}`}>{state === 'copied' ? t.copied : t.copy}</button>
    {state === 'failed' && <p role="alert" className="alert small">{t.copyFailed}</p>}
  </div>
}
