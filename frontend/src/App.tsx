import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, DashboardSession, StaleSession } from './session'
import type { Identity } from './session'
import { KnowledgeWorkspace } from './KnowledgeWorkspace'
import { AssistantWorkspace } from './AssistantWorkspace'
import { IntegrationWorkspace, integrationPages } from './IntegrationWorkspace'
import type { IntegrationPage } from './IntegrationWorkspace'
import { integrationCopy } from './integration-copy'
import { ConversationsWorkspace, UsageWorkspace } from './InsightsWorkspace'
import { QuestionsReport } from './QuestionsReport'
import { questionsReportCopy } from './questions-report-copy'
import { InboxWorkspace } from './InboxWorkspace'
import { TeamWorkspace } from './TeamWorkspace'
import { useStaffAlerts } from './staff-alerts'
import { inboxCopy } from './inbox-copy'

const copy = {
  en: {
    eyebrow: 'KNOWLEDGE · CITATIONS · CLARITY', tagline: 'Answers your team can trust.', intro: 'Sanad Connect turns your documents into an AI assistant that answers in Arabic and English, and shows the source behind every answer.',
    signIn: 'Sign in', email: 'Email address', password: 'Password', welcome: 'Welcome back',
    credentials: 'Sign in with your Sanad Connect account.', loading: 'Loading your workspace…', restoring: 'Restoring your session…',
    invalid: 'Check your email and password.', expired: 'Your session expired. Please sign in again.',
    unavailable: 'Unable to connect. Please try again.', limited: 'Too many requests. Please wait and try again.',
    denied: 'Access unavailable. Contact your administrator.', retry: 'Try again',
    workspace: 'Workspace', organization: 'Organization', refresh: 'Refresh access', logout: 'Sign out',
    logoutFailed: 'Signed out on this device. Server sign-out could not be confirmed; the session may remain active until expiry.',
    empty: 'No organizations yet', emptyHint: 'Ask your administrator to add this account to an organization, then refresh access.',
    ready: 'Your workspace is ready', readyHint: 'You are signed in to the organization below.',
    role: 'Your role', name: 'Organization name', slug: 'Workspace identifier',
    next: 'What’s next', nextHint: 'Manage documents, configure an assistant and test its saved answers in the playground.',
    knowledge: 'Knowledge bases', assistants: 'Assistants', playground: 'Playground', integration: 'Integration', conversations: 'Conversations', usage: 'Usage', team: 'Team', soon: 'Coming soon',
    session: 'You stay signed in on this browser until you sign out or the session expires (7 days).',
    footer: 'SANAD CONNECT · GROUNDED AI WORKSPACE', choose: 'Choose your organization', home: 'Overview',
    pillars: ['Grounded answers', 'Arabic & English', 'Every source cited'],
    steps: 'Get your assistant live', stepKb: 'Upload PDFs and text files and track processing.',
    stepAssistant: 'Pick a knowledge base, language, tone and fallback.', stepPlayground: 'Ask real questions and check every cited source.', stepIntegration: 'Create an API key and connect your backend.',
    chooseHint: 'Pick a workspace above to manage its knowledge and assistants.',
  },
  ar: {
    eyebrow: 'معرفة · مصادر · وضوح', tagline: 'إجابات يثق بها فريقك.', intro: 'سَنَد كونكت يحوّل مستنداتك إلى مساعد ذكي يجيب بالعربية والإنجليزية، ويُظهر مصدر كل إجابة.',
    signIn: 'تسجيل الدخول', email: 'البريد الإلكتروني', password: 'كلمة المرور', welcome: 'أهلًا بعودتك',
    credentials: 'سجّل الدخول بحسابك في سَنَد كونكت.', loading: 'جارٍ تحميل مساحة العمل…', restoring: 'جارٍ استعادة جلستك…',
    invalid: 'راجع البريد الإلكتروني وكلمة المرور.', expired: 'انتهت الجلسة. سجّل الدخول مرة أخرى.',
    unavailable: 'تعذّر الاتصال. حاول مرة أخرى.', limited: 'طلبات كثيرة. انتظر قليلًا وحاول مرة أخرى.',
    denied: 'الوصول غير متاح. تواصل مع المسؤول.', retry: 'إعادة المحاولة',
    workspace: 'مساحة العمل', organization: 'الشركة', refresh: 'تحديث الصلاحيات', logout: 'تسجيل الخروج',
    logoutFailed: 'تم الخروج على هذا الجهاز. تعذّر تأكيد الخروج من الخادم؛ قد تظل الجلسة نشطة حتى انتهاء صلاحيتها.',
    empty: 'لا توجد شركات بعد', emptyHint: 'اطلب من المسؤول إضافة حسابك إلى شركة، ثم حدّث الصلاحيات.',
    ready: 'مساحة عملك جاهزة', readyHint: 'أنت مسجّل الدخول إلى الشركة الموضّحة أدناه.',
    role: 'دورك', name: 'اسم الشركة', slug: 'معرّف مساحة العمل',
    next: 'الخطوة القادمة', nextHint: 'أدِر المستندات واضبط مساعدًا واختبر إجاباته المحفوظة في تجربة المحادثة.',
    knowledge: 'قواعد المعرفة', assistants: 'المساعدون', playground: 'تجربة المحادثة', integration: 'التكاملات', conversations: 'المحادثات', usage: 'الاستهلاك', team: 'الفريق', soon: 'قريبًا',
    session: 'تظل مسجّل الدخول على هذا المتصفح حتى تسجّل الخروج أو تنتهي الجلسة (7 أيام).',
    footer: 'سَنَد كونكت · مساحة ذكاء اصطناعي موثّقة', choose: 'اختر شركتك', home: 'نظرة عامة',
    pillars: ['إجابات من مستنداتك', 'عربي وإنجليزي', 'لكل إجابة مصدر'],
    steps: 'شغّل مساعدك', stepKb: 'ارفع ملفات PDF والنصوص وتابع معالجتها.',
    stepAssistant: 'اختر قاعدة المعرفة واللغة والأسلوب والإجابة البديلة.', stepPlayground: 'اسأل أسئلة حقيقية وراجع كل مصدر.', stepIntegration: 'أنشئ مفتاح API واربط نظامك الخلفي.',
    chooseHint: 'اختر مساحة عمل بالأعلى لإدارة معرفتها ومساعديها.',
  },
}

type Message = 'invalid' | 'expired' | 'unavailable' | 'limited' | 'denied' | 'logoutFailed'
type Locale = 'en' | 'ar'
const session = new DashboardSession()
// Only the language preference is stored on the device (never tokens or account data).
const LOCALE_KEY = 'sanad.locale'
function savedLocale(): Locale {
  try { return localStorage.getItem(LOCALE_KEY) === 'ar' ? 'ar' : 'en' } catch { return 'en' }
}

export function App() {
  const [locale, setLocale] = useState<Locale>(savedLocale)
  const t = copy[locale]
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [account, setAccount] = useState<Identity | null>(null)
  const [orgId, setOrgId] = useState('')
  const [signedIn, setSignedIn] = useState(false)
  const [busy, setBusy] = useState(false)
  // A reload first tries to restore the session from the HttpOnly cookie. Until that
  // settles we show a neutral splash, never the sign-in form (no login flash).
  const [restoring, setRestoring] = useState(true)
  const [message, setMessage] = useState<Message | null>(null)
  const [view, setView] = useState<'home' | 'knowledge' | 'assistants' | 'playground' | 'integration' | 'conversations' | 'questions' | 'usage' | 'inbox' | 'team'>('home')
  const [integrationPage, setIntegrationPage] = useState<IntegrationPage>('api')
  const request = useRef(0)
  const selected = account?.memberships.find(o => o.id === orgId)
  const staffOrg = selected && ['OWNER', 'ADMIN', 'AGENT'].includes(selected.role) ? selected.id : null

  // EXT-03.B/F: the waiting badge, the tab counter and staff notifications share one poll.
  const [target, setTarget] = useState<{ id: string } | null>(null)
  const alerts = useStaffAlerts(session, staffOrg, locale, id => { setView('inbox'); setTarget(id ? { id } : null) })
  const waiting = alerts.waiting
  useEffect(() => setTarget(null), [staffOrg])

  useEffect(() => {
    document.documentElement.lang = locale
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr'
    document.title = (waiting ? `(${waiting}) ` : '') + (locale === 'ar' ? 'سَنَد كونكت · مساحة ذكاء اصطناعي موثّقة' : 'Sanad Connect · Grounded AI workspace')
  }, [locale, waiting])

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

  useEffect(() => {
    const id = ++request.current
    void session.restore().then(restored => {
      if (id !== request.current) return
      if (restored) { setSignedIn(true); void loadAccess() }
      setRestoring(false)
    })
  }, [])

  async function signIn(event: FormEvent) {
    event.preventDefault()
    const id = ++request.current
    setRestoring(false); setBusy(true); setMessage(null)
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

  function switchLocale() {
    const next: Locale = locale === 'en' ? 'ar' : 'en'
    setLocale(next)
    try { localStorage.setItem(LOCALE_KEY, next) } catch { /* private mode: language resets on reload */ }
  }
  const language = <button className="language" type="button" lang={locale === 'en' ? 'ar' : 'en'} onClick={switchLocale}>
    <Icon name="globe" />{locale === 'en' ? 'العربية' : 'English'}</button>
  const alert = message && <p className="alert" role="alert">{t[message]}</p>

  if (restoring) return <main className="splash" aria-busy="true">
    <div className="splash-mark"><Logo size={56} /></div>
    <p role="status">{t.restoring}</p>
  </main>

  if (!signedIn) return <main className="login-layout">
    <section className="brand-panel"><div className="aurora" aria-hidden="true" />
      <a className="brand" href="/"><Logo /><Wordmark locale={locale} /></a>
      <div className="brand-copy"><p className="eyebrow">{t.eyebrow}</p><h1>{t.tagline}</h1><p>{t.intro}</p>
        <ul className="pillars">{t.pillars.map(item => <li key={item}><Icon name="check" />{item}</li>)}</ul>
        <ChatPreview locale={locale} /></div>
      <small>{t.footer}</small></section>
    <section className="login-panel">{language}<div className="login-card">
      <p className="eyebrow">{locale === 'ar' ? 'سَنَد كونكت' : 'SANAD CONNECT'}</p><h2>{t.welcome}</h2><p className="muted">{t.credentials}</p>
      {alert}<form onSubmit={signIn}>
        <label htmlFor="email">{t.email}</label><input id="email" type="email" autoComplete="username" dir="ltr"
          required maxLength={254} value={email} onChange={e => setEmail(e.target.value)} disabled={busy} />
        <label htmlFor="password">{t.password}</label><input id="password" type="password" autoComplete="current-password"
          required maxLength={1024} value={password} onChange={e => setPassword(e.target.value)} disabled={busy} />
        <button className="primary" disabled={busy}>{busy ? t.loading : t.signIn}</button>
      </form><p className="privacy"><Icon name="lock" />{t.session}</p></div></section>
  </main>

  const sections = { home: t.home, knowledge: t.knowledge, assistants: t.assistants, playground: t.playground, integration: t.integration, conversations: t.conversations, questions: questionsReportCopy[locale].title, usage: t.usage, inbox: inboxCopy[locale].inbox, team: t.team }
  // EXT-03.B: a support agent works the inbox only; everything else stays closed to them.
  const agent = selected?.role === 'AGENT'
  const inboxBlocked = !selected || !['OWNER', 'ADMIN', 'AGENT'].includes(selected.role)
  const playgroundBlocked = !selected || !['OWNER', 'ADMIN', 'EDITOR'].includes(selected.role)
  const integrationBlocked = !selected || !['OWNER', 'ADMIN'].includes(selected.role)
  return <div className="dashboard">
    <aside className="sidebar"><div className="aurora" aria-hidden="true" />
      <div className="brand"><Logo size={34} /><Wordmark locale={locale} /></div>
      <p className="eyebrow">{t.workspace}</p><nav aria-label={t.workspace}>
        <button aria-current={view === 'home' ? 'page' : undefined} onClick={() => setView('home')}><Icon name="home" />{t.workspace}</button>
        <button disabled={inboxBlocked} aria-current={view==='inbox'?'page':undefined} onClick={()=>{ setTarget(null); setView('inbox') }}><Icon name="inbox" />{inboxCopy[locale].inbox}
          {waiting > 0 && <span className="nav-badge" aria-label={`${waiting} ${inboxCopy[locale].newWaiting}`}>{waiting}</span>}</button>
        <button disabled={!selected || agent} aria-current={view === 'knowledge' ? 'page' : undefined} onClick={() => setView('knowledge')}><Icon name="book" />{t.knowledge}</button>
        <button disabled={!selected || agent} aria-current={view==='assistants'?'page':undefined} onClick={()=>setView('assistants')}><Icon name="bot" />{t.assistants}</button>
        <button disabled={playgroundBlocked} aria-current={view==='playground'?'page':undefined} onClick={()=>setView('playground')}><Icon name="chat" />{t.playground}</button>
        <button disabled={integrationBlocked} aria-current={view==='integration'?'page':undefined} aria-expanded={view==='integration'}
          onClick={()=>setView('integration')}><Icon name="key" />{t.integration}<Icon name="chevron" /></button>
        {view === 'integration' && !integrationBlocked && <div className="subnav" role="group" aria-label={t.integration}>
          {integrationPages.map(id => <button key={id} aria-current={integrationPage === id ? 'page' : undefined}
            onClick={() => setIntegrationPage(id)}>{integrationCopy[locale].pages[id]}</button>)}</div>}
        <button disabled={integrationBlocked} aria-current={view==='conversations'?'page':undefined} onClick={()=>setView('conversations')}><Icon name="history" />{t.conversations}</button>
        <button disabled={integrationBlocked} aria-current={view==='questions'?'page':undefined} onClick={()=>setView('questions')}><Icon name="question" />{questionsReportCopy[locale].title}</button>
        <button disabled={integrationBlocked} aria-current={view==='usage'?'page':undefined} onClick={()=>setView('usage')}><Icon name="chart" />{t.usage}</button>
        <button disabled={integrationBlocked} aria-current={view==='team'?'page':undefined} onClick={()=>setView('team')}><Icon name="team" />{t.team}</button>
      </nav>
      {account && <div className="sidebar-user"><span className="avatar" aria-hidden="true">{account.email.slice(0, 1).toUpperCase()}</span>
        <span dir="ltr">{account.email}</span></div>}
      <p className="sidebar-note">{t.session}</p></aside>
    <div className="main-column"><header><span className="header-label">{selected ? <><b>{selected.name}</b><span aria-hidden="true">/</span></> : null}{sections[view]}
      {view === 'integration' && <><span aria-hidden="true">/</span>{integrationCopy[locale].pages[integrationPage]}</>}</span>
      <div className="header-actions">{language}<button type="button" onClick={signOut}><Icon name="logout" />{t.logout}</button></div></header>
      <main className="workspace-main"><div className="workspace-heading"><div><p className="eyebrow">{t.organization}</p>
        <h1>{t.workspace}</h1></div><button type="button" disabled={busy} onClick={loadAccess}><Icon name="refresh" />{t.refresh}</button></div>
        {alert}{busy && <p role="status" className="loading-line">{t.loading}</p>}
        {!busy && !account && <button onClick={loadAccess}>{t.retry}</button>}
        {account && <>
          {account.memberships.length === 0 ? <section className="card empty"><h2>{t.empty}</h2><p>{t.emptyHint}</p></section> :
            <><div className="org-picker"><label htmlFor="organization">{t.organization}</label><select id="organization" value={orgId}
              onChange={e => setOrgId(e.target.value)}><option value="">{t.choose}</option>
              {account.memberships.map(org => <option key={org.id} value={org.id}>{org.name} · {org.role}</option>)}</select></div>
              {selected ? view === 'inbox' ? inboxBlocked ? <section className="card empty"><p>{t.denied}</p></section> :
                <InboxWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                  locale={locale} alerts={alerts} target={target}
                  onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                agent && view !== 'home' ? <section className="card empty"><p>{t.denied}</p></section> :
                view === 'team' ? integrationBlocked ? <section className="card empty"><p>{t.denied}</p></section> :
                <TeamWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected} locale={locale} me={account?.id}
                  onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view === 'knowledge' ? <KnowledgeWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                locale={locale} onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view === 'integration' ? <IntegrationWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                  locale={locale} page={integrationPage} onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                (view === 'conversations' || view === 'questions' || view === 'usage') && integrationBlocked ? <section className="card empty"><p>{t.denied}</p></section> :
                view === 'conversations' ? <ConversationsWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                  locale={locale} me={account?.id} onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view === 'questions' ? <QuestionsReport key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                  locale={locale} openKnowledge={() => setView('knowledge')}
                  onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view === 'usage' ? <UsageWorkspace key={`${selected.id}:${selected.role}`} session={session} organization={selected}
                  locale={locale} onFailure={error => { if (error instanceof ApiError && error.status === 401) fail(error, false) }} /> :
                view==='assistants'||view==='playground' ? <AssistantWorkspace key={`${selected.id}:${selected.role}:${view}`} session={session} organization={selected}
                  locale={locale} initialPlayground={view==='playground'} onFailure={error=>{if(error instanceof ApiError&&error.status===401)fail(error,false)}}/> :
                <><section className="card hero" key={selected.id}><div className="status-dot">{t.ready}</div>
                <h2>{selected.name}</h2><p className="muted">{t.readyHint}</p><dl>
                  <div><dt>{t.name}</dt><dd>{selected.name}</dd></div>
                  <div><dt>{t.slug}</dt><dd dir="ltr">{selected.slug}</dd></div>
                  <div><dt>{t.role}</dt><dd><span className="role-pill">{selected.role}</span></dd></div></dl></section>
                <section className="steps" aria-label={t.steps}><h3>{t.steps}</h3><ol>
                  <li><button className="step" onClick={() => setView('knowledge')}><span className="step-icon"><Icon name="book" /></span>
                    <span className="step-index">01</span><strong>{t.knowledge}</strong><span className="step-text">{t.stepKb}</span></button></li>
                  <li><button className="step" onClick={() => setView('assistants')}><span className="step-icon"><Icon name="bot" /></span>
                    <span className="step-index">02</span><strong>{t.assistants}</strong><span className="step-text">{t.stepAssistant}</span></button></li>
                  <li><button className="step" disabled={playgroundBlocked} onClick={() => setView('playground')}><span className="step-icon"><Icon name="chat" /></span>
                    <span className="step-index">03</span><strong>{t.playground}</strong><span className="step-text">{t.stepPlayground}</span></button></li>
                  <li><button className="step" disabled={integrationBlocked} onClick={() => setView('integration')}><span className="step-icon"><Icon name="key" /></span>
                    <span className="step-index">04</span><strong>{t.integration}</strong><span className="step-text">{t.stepIntegration}</span></button></li>
                </ol></section></> :
                <section className="card empty choose-card"><span className="empty-icon"><Icon name="spark" /></span><h2>{t.choose}</h2><p className="muted">{t.chooseHint}</p></section>}
            </>}
        </>}
      </main><footer>{t.footer}</footer>
    </div>
  </div>
}

/** Product name: "Connect" is lighter so "Sanad" stays the familiar part. Code names (SanadWidget, SANAD_API_KEY) stay unchanged. */
function Wordmark({ locale }: { locale: 'en' | 'ar' }) {
  return <span className="wordmark">{locale === 'ar' ? <>سَنَد <span className="wordmark-sub">كونكت</span></> : <>Sanad <span className="wordmark-sub">Connect</span></>}</span>
}

/** Mark: three linked nodes, a chain of sources (isnad) behind every answer. */
function Logo({ size = 40 }: { size?: number }) {
  return <svg className="logo" width={size} height={size} viewBox="0 0 40 40" aria-hidden="true" focusable="false">
    <defs><linearGradient id="sanad-g" x1="0" y1="0" x2="40" y2="40" gradientUnits="userSpaceOnUse">
      <stop offset="0" stopColor="#34d399" /><stop offset=".55" stopColor="#22d3ee" /><stop offset="1" stopColor="#818cf8" /></linearGradient></defs>
    <rect width="40" height="40" rx="12" fill="url(#sanad-g)" />
    <path d="M11 26 L20 13 L29 26" fill="none" stroke="#06231d" strokeOpacity=".55" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    <circle cx="11" cy="26" r="4" fill="#fff" /><circle cx="20" cy="13" r="4" fill="#fff" /><circle cx="29" cy="26" r="4" fill="#fff" />
  </svg>
}

function ChatPreview({ locale }: { locale: 'en' | 'ar' }) {
  const ar = locale === 'ar'
  return <div className="chat-preview" aria-hidden="true">
    <p className="bubble-user">{ar ? 'هل يمكنني إرجاع المنتج بعد أسبوع؟' : 'Can I return an item after a week?'}</p>
    <div className="bubble-bot"><p>{ar ? 'نعم، يمكنك طلب الإرجاع خلال 14 يومًا من الاستلام.' : 'Yes, returns are accepted within 14 days of delivery.'}</p>
      <span className="source-chip"><Icon name="doc" />refund-policy.pdf · {ar ? 'صفحة' : 'page'} 2</span></div>
  </div>
}

const paths: Record<string, string> = {
  home: 'M3 11.5 12 4l9 7.5M5.5 9.5V20h13V9.5',
  book: 'M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5zM4 20.5A2.5 2.5 0 0 0 6.5 23H20v-5',
  bot: 'M12 3v3M6 8h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM9 13h.01M15 13h.01M9.5 16.5h5',
  chat: 'M4 5h16v11H9l-5 4zM8 9.5h8M8 12.5h5',
  globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c2.5 2.7 3.5 5.7 3.5 9s-1 6.3-3.5 9c-2.5-2.7-3.5-5.7-3.5-9s1-6.3 3.5-9z',
  logout: 'M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 16l-4-4 4-4M6 12h10',
  refresh: 'M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4',
  check: 'M5 12.5 10 17 19 7',
  inbox: 'M4 13h4l2 3h4l2-3h4M4 13l2.5-8h11L20 13v6H4z',
  team: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0M16 4.5a3.5 3.5 0 0 1 0 6.5M18 14a6 6 0 0 1 3.5 6',
  lock: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3',
  spark: 'M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M18 6l-2.5 2.5M8.5 15.5 6 18',
  doc: 'M7 3h7l4 4v14H7zM14 3v4h4',
  history: 'M3 12a9 9 0 1 0 3-6.7M3 4v4h4M12 7.5V12l3 2',
  question: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9.6 9.3a2.5 2.5 0 1 1 3.5 2.6c-.8.4-1.1.9-1.1 1.8M12 16.6h.01',
  chart: 'M4 20V4M4 20h16M8 16v-4M12 16V8M16 16v-6',
  chevron: 'M9 6l6 6-6 6',
  key: 'M14.5 9.5a4.5 4.5 0 1 1-1.3-3.2 4.5 4.5 0 0 1 1.3 3.2zM13.2 12.7 21 20.5M17.5 17l2-2M15 14.5l2-2',
}
function Icon({ name }: { name: keyof typeof paths }) {
  return <svg className="icon" width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
}
