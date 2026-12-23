import { useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import type { AppLabels } from './app-copy'
import type { Locale } from './format'
import { Icon, Logo, Wordmark } from './ui'

/** The brand beside a card: what everybody sees before they are in. */
export function Entrance({ t, locale, language, children }: { t: AppLabels; locale: Locale; language: ReactNode; children: ReactNode }) {
  return <main className="login-layout">
    <section className="brand-panel"><div className="aurora" aria-hidden="true" />
      <a className="brand" href="/"><Logo /><Wordmark locale={locale} /></a>
      <div className="brand-copy"><p className="eyebrow">{t.eyebrow}</p><h1>{t.tagline}</h1><p>{t.intro}</p>
        <ul className="pillars">{t.pillars.map(item => <li key={item}><Icon name="check" size={15} />{item}</li>)}</ul>
        <ChatPreview locale={locale} /></div>
      <small>{t.footer}</small></section>
    <section className="login-panel">{language}<div className="login-card"><p className="eyebrow">{t.product}</p>{children}</div></section>
  </main>
}

/** Shown at whatever address was asked for; that page opens after signing in. */
export function SignIn({ t, locale, hint, busy, alert, language, submit }: { t: AppLabels; locale: Locale; hint: string; busy: boolean;
  alert: ReactNode; language: ReactNode; submit: (email: string, password: string) => void }) {
  const [email, setEmail] = useState(''), [password, setPassword] = useState('')
  function send(event: FormEvent) {
    event.preventDefault()
    setPassword('')
    submit(email.trim(), password)
  }
  return <Entrance t={t} locale={locale} language={language}>
    <h2>{t.welcome}</h2><p className="muted">{hint}</p>
    {alert}<form onSubmit={send}>
      <label htmlFor="email">{t.email}</label><input id="email" type="email" autoComplete="username" dir="ltr"
        required maxLength={254} value={email} onChange={e => setEmail(e.target.value)} disabled={busy} />
      <label htmlFor="password">{t.password}</label><input id="password" type="password" autoComplete="current-password"
        required maxLength={1024} value={password} onChange={e => setPassword(e.target.value)} disabled={busy} />
      <button className="primary" disabled={busy}>{busy ? t.loading : t.signIn}</button>
    </form><p className="privacy"><Icon name="lock" size={15} />{t.session}</p>
  </Entrance>
}

function ChatPreview({ locale }: { locale: Locale }) {
  const ar = locale === 'ar'
  return <div className="chat-preview" aria-hidden="true">
    <p className="bubble-user">{ar ? 'هل يمكنني إرجاع المنتج بعد أسبوع؟' : 'Can I return an item after a week?'}</p>
    <div className="bubble-bot"><p>{ar ? 'نعم، يمكنك طلب الإرجاع خلال 14 يومًا من الاستلام.' : 'Yes, returns are accepted within 14 days of delivery.'}</p>
      <span className="source-chip"><Icon name="doc" size={13} />refund-policy.pdf · {ar ? 'صفحة' : 'page'} 2</span></div>
  </div>
}
