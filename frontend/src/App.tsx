import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, DashboardSession, StaleSession } from './session'
import type { Identity } from './session'
import { KnowledgeWorkspace } from './KnowledgeWorkspace'
import { AssistantWorkspace } from './AssistantWorkspace'

const copy = {
  en: {
    tagline: 'Your knowledge. One workspace.', intro: 'A focused place for your team’s knowledge and AI support.',
    signIn: 'Sign in', email: 'Email address', password: 'Password', welcome: 'Welcome back',
    credentials: 'Use your existing Mini RAG account.', loading: 'Loading your workspace…',
    invalid: 'Check your email and password.', expired: 'Your session expired. Please sign in again.',
    unavailable: 'Unable to connect. Please try again.', limited: 'Too many requests. Please wait and try again.',
    denied: 'Access unavailable. Contact your administrator.', retry: 'Try again',
    workspace: 'Workspace', organization: 'Organization', refresh: 'Refresh access', logout: 'Sign out',
    logoutFailed: 'Signed out on this device. Server sign-out could not be confirmed; the session may remain active until expiry.',
    empty: 'No organizations yet', emptyHint: 'Ask your administrator to add this account to an organization, then refresh access.',
    ready: 'Your workspace is ready', readyHint: 'You are signed in to the organization below.',
    role: 'Your role', name: 'Organization name', slug: 'Workspace identifier',
    next: 'What’s next', nextHint: 'Manage documents, configure an assistant and test its saved answers in the playground.',
    knowledge: 'Knowledge bases', assistants: 'Assistants', playground: 'Playground', soon: 'Coming soon',
    session: 'For your privacy, reloading this page requires signing in again.',
    footer: 'MINI RAG / TEAM WORKSPACE', choose: 'Choose your organization',
  },
  ar: {
    tagline: 'معرفة فريقك في مكان واحد.', intro: 'مساحة واضحة لإدارة معرفة فريقك وخدمة العملاء بالذكاء الاصطناعي.',
    signIn: 'تسجيل الدخول', email: 'البريد الإلكتروني', password: 'كلمة المرور', welcome: 'أهلًا بعودتك',
    credentials: 'استخدم حسابك الحالي في Mini RAG.', loading: 'جارٍ تحميل مساحة العمل…',
    invalid: 'راجع البريد الإلكتروني وكلمة المرور.', expired: 'انتهت الجلسة. سجّل الدخول مرة أخرى.',
    unavailable: 'تعذّر الاتصال. حاول مرة أخرى.', limited: 'طلبات كثيرة. انتظر قليلًا وحاول مرة أخرى.',
    denied: 'الوصول غير متاح. تواصل مع المسؤول.', retry: 'إعادة المحاولة',
    workspace: 'مساحة العمل', organization: 'الشركة', refresh: 'تحديث الصلاحيات', logout: 'تسجيل الخروج',
    logoutFailed: 'تم الخروج على هذا الجهاز. تعذّر تأكيد الخروج من الخادم؛ قد تظل الجلسة نشطة حتى انتهاء صلاحيتها.',
    empty: 'لا توجد شركات بعد', emptyHint: 'اطلب من المسؤول إضافة حسابك إلى شركة، ثم حدّث الصلاحيات.',
    ready: 'مساحة عملك جاهزة', readyHint: 'أنت مسجّل الدخول إلى الشركة الموضّحة أدناه.',
    role: 'دورك', name: 'اسم الشركة', slug: 'معرّف مساحة العمل',
    next: 'الخطوة القادمة', nextHint: 'أدِر المستندات واضبط مساعدًا واختبر إجاباته المحفوظة في تجربة المحادثة.',
    knowledge: 'قواعد المعرفة', assistants: 'المساعدون', playground: 'تجربة المحادثة', soon: 'قريبًا',
    session: 'لحماية خصوصيتك، إعادة تحميل الصفحة تتطلب تسجيل الدخول مجددًا.',
    footer: 'MINI RAG / مساحة الفريق', choose: 'اختر شركتك',
  },
}

type Message = 'invalid' | 'expired' | 'unavailable' | 'limited' | 'denied' | 'logoutFailed'
const session = new DashboardSession()

export function App() {
  const [locale, setLocale] = useState<'en' | 'ar'>('en')
  const t = copy[locale]
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [account, setAccount] = useState<Identity | null>(null)
  const [orgId, setOrgId] = useState('')
  const [signedIn, setSignedIn] = useState(false)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState<Message | null>(null)
  const [view, setView] = useState<'home' | 'knowledge' | 'assistants' | 'playground'>('home')
  const request = useRef(0)
  const selected = account?.memberships.find(o => o.id === orgId)

  useEffect(() => {
    document.documentElement.lang = locale
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr'
  }, [locale])

  function fail(error: unknown, login: boolean) {
    if (error instanceof ApiError && (error.status === 401 || (login && error.status === 422))) {
      setSignedIn(false); setAccount(null); setOrgId('')
      setMessage(login ? 'invalid' : 'expired')
    } else {
      setMessage(error instanceof ApiError && error.status === 429 ? 'limited' :
        error instanceof ApiError && [403, 404].includes(error.status) ? 'denied' : 'unavailable')
    }
  }

  async function loadAccess() {
    const id = ++request.current
    setBusy(true); setMessage(null); setAccount(null)
    try {
      const user = await session.me()
      if (id !== request.current) return
      setAccount(user)
      setOrgId(previous => user.memberships.some(o => o.id === previous) ? previous : '')
    } catch (error) {
      if (id === request.current && !(error instanceof StaleSession)) fail(error, false)
    } finally { if (id === request.current) setBusy(false) }
  }

  async function signIn(event: FormEvent) {
    event.preventDefault()
    const id = ++request.current
    setBusy(true); setMessage(null)
    const submittedPassword = password
    setPassword('')
    try {
      await session.signIn(email.trim(), submittedPassword)
      if (id !== request.current) return
      setSignedIn(true)
      await loadAccess()
    } catch (error) {
      if (id === request.current && !(error instanceof StaleSession)) fail(error, true)
    } finally { if (id === request.current) setBusy(false) }
  }

  async function signOut() {
    const id = ++request.current
    setSignedIn(false); setAccount(null); setOrgId(''); setPassword(''); setBusy(false); setMessage(null)
    const confirmed = await session.signOut()
    if (id === request.current && !confirmed) setMessage('logoutFailed')
  }

  const language = <button className="language" type="button" onClick={() => setLocale(locale === 'en' ? 'ar' : 'en')}>
    {locale === 'en' ? 'العربية' : 'English'}</button>
  const alert = message && <p className="alert" role="alert">{t[message]}</p>

  if (!signedIn) return <main className="login-layout">
    <section className="brand-panel"><a className="brand" href="/">mini<span>rag</span><i> / workspace</i></a>
      <div><p className="eyebrow">KNOWLEDGE · CONNECTION · CLARITY</p><h1>{t.tagline}</h1><p>{t.intro}</p></div>
      <small>{t.footer}</small></section>
    <section className="login-panel">{language}<div className="login-card">
      <p className="eyebrow">MINI RAG</p><h2>{t.welcome}</h2><p className="muted">{t.credentials}</p>
      {alert}<form onSubmit={signIn}>
        <label htmlFor="email">{t.email}</label><input id="email" type="email" autoComplete="username" dir="ltr"
          required maxLength={254} value={email} onChange={e => setEmail(e.target.value)} disabled={busy} />
        <label htmlFor="password">{t.password}</label><input id="password" type="password" autoComplete="current-password"
          required maxLength={1024} value={password} onChange={e => setPassword(e.target.value)} disabled={busy} />
        <button className="primary" disabled={busy}>{busy ? t.loading : t.signIn}</button>
      </form><p className="privacy">{t.session}</p></div></section>
  </main>

  return <div className="dashboard">
    <aside className="sidebar"><div className="brand">mini<span>rag</span></div>
      <p className="eyebrow">{t.workspace}</p><nav aria-label={t.workspace}>
        <button aria-current={view === 'home' ? 'page' : undefined} onClick={() => setView('home')}>{t.workspace}<span>↗</span></button>
        <button disabled={!selected} aria-current={view === 'knowledge' ? 'page' : undefined} onClick={() => setView('knowledge')}>{t.knowledge}</button>
        <button disabled={!selected} aria-current={view==='assistants'?'page':undefined} onClick={()=>setView('assistants')}>{t.assistants}</button>
        <button disabled={!selected||selected.role==='VIEWER'} aria-current={view==='playground'?'page':undefined} onClick={()=>setView('playground')}>{t.playground}</button>
      </nav><p className="sidebar-note">{t.session}</p></aside>
    <div className="main-column"><header><span className="header-label">{t.workspace}</span><div className="header-actions">
      {language}<button type="button" onClick={signOut}>{t.logout}</button></div></header>
      <main className="workspace-main"><div className="workspace-heading"><div><p className="eyebrow">{t.organization}</p>
        <h1>{t.workspace}</h1></div><button type="button" disabled={busy} onClick={loadAccess}>{t.refresh}</button></div>
        {alert}{busy && <p role="status">{t.loading}</p>}
        {!busy && !account && <button onClick={loadAccess}>{t.retry}</button>}
        {account && <><p className="muted account" dir="ltr">{account.email}</p>
          {account.memberships.length === 0 ? <section className="card empty"><h2>{t.empty}</h2><p>{t.emptyHint}</p></section> :
            <><label htmlFor="organization">{t.organization}</label><select id="organization" value={orgId}
              onChange={e => setOrgId(e.target.value)}><option value="">{t.choose}</option>
              {account.memberships.map(org => <option key={org.id} value={org.id}>{org.name} · {org.role}</option>)}</select>
              {selected ? view === 'knowledge' ? <KnowledgeWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                locale={locale} onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view==='assistants'||view==='playground' ? <AssistantWorkspace key={`${selected.id}:${selected.role}:${view}`} session={session} organization={selected}
                  locale={locale} initialPlayground={view==='playground'} onFailure={error=>{if(error instanceof ApiError&&error.status===401)fail(error,false)}}/> :
                <section className="card" key={selected.id}><div className="status-dot">{t.ready}</div>
                <h2>{selected.name}</h2><p className="muted">{t.readyHint}</p><dl>
                  <div><dt>{t.name}</dt><dd>{selected.name}</dd></div>
                  <div><dt>{t.slug}</dt><dd dir="ltr">{selected.slug}</dd></div>
                  <div><dt>{t.role}</dt><dd>{selected.role}</dd></div></dl></section> :
                <section className="card empty"><h2>{t.choose}</h2></section>}
            </>}
          {view === 'home' && <section className="next-card"><p className="eyebrow">{t.next}</p><p>{t.nextHint}</p></section>}
        </>}
      </main><footer>{t.footer}</footer>
    </div>
  </div>
}
