/*
 * EXT-09.B: Cloudflare Turnstile inside the widget iframe. Loaded only when the server asks for a bot check;
 * usually invisible ("interaction-only"). The proof goes to our server, which verifies it with the secret.
 */
type Options = {
  sitekey: string; action: string; cData: string; appearance: 'interaction-only'; language: string
  callback: (token: string) => void; 'error-callback': () => void; 'expired-callback': () => void; 'timeout-callback': () => void
}
type Turnstile = { render: (container: HTMLElement, options: Options) => string; remove: (id: string) => void }
declare global { interface Window { turnstile?: Turnstile } }

const SCRIPT = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
let loading: Promise<Turnstile> | null = null

function load(): Promise<Turnstile> {
  if (window.turnstile) return Promise.resolve(window.turnstile)
  loading ??= new Promise<Turnstile>((resolve, reject) => {
    const script = document.createElement('script')
    script.src = SCRIPT
    script.async = true
    script.onload = () => window.turnstile ? resolve(window.turnstile) : reject(new Error('bot_check_unavailable'))
    script.onerror = () => { loading = null; script.remove(); reject(new Error('bot_check_unavailable')) }
    document.head.appendChild(script)
  })
  return loading
}

/** Resolve to a single-use proof for this widget's session request. */
export async function solveBotCheck(container: HTMLElement, siteKey: string, widgetId: string, language: string): Promise<string> {
  const turnstile = await load()
  return new Promise<string>((resolve, reject) => {
    let id = ''
    const done = (fn: () => void) => { fn(); if (id) try { turnstile.remove(id) } catch { /* already gone */ } }
    id = turnstile.render(container, {
      sitekey: siteKey, action: 'widget_session', cData: widgetId, appearance: 'interaction-only', language,
      callback: token => done(() => resolve(token)),
      'error-callback': () => done(() => reject(new Error('bot_check_failed'))),
      'expired-callback': () => done(() => reject(new Error('bot_check_failed'))),
      'timeout-callback': () => done(() => reject(new Error('bot_check_failed'))),
    })
  })
}
