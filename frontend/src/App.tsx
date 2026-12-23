import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiError, DashboardSession, StaleSession } from './session'
import type { Identity, Organization } from './session'
import { appCopy, roleNames } from './app-copy'
import { AssistantWorkspace } from './AssistantWorkspace'
import { CompaniesWorkspace } from './CompaniesWorkspace'
import type { Locale } from './format'
import { HomePage } from './HomePage'
import { InboxWorkspace } from './InboxWorkspace'
import { inboxCopy } from './inbox-copy'
import { ConversationsWorkspace, UsageWorkspace } from './InsightsWorkspace'
import { integrationCopy } from './integration-copy'
import { IntegrationWorkspace } from './IntegrationWorkspace'
import { JoinPage } from './JoinPage'
import { KnowledgeWorkspace } from './KnowledgeWorkspace'
import { QuestionsReport } from './QuestionsReport'
import { Link, navigate, useHash, usePath } from './router'
import { integrationPages, parseInvite, parseRoute, routePath } from './routes'
import type { IntegrationPage, PageId } from './routes'
import { SignIn } from './SignIn'
import { useStaffAlerts } from './staff-alerts'
import type { StaffAlerts } from './staff-alerts'
import { TeamWorkspace } from './TeamWorkspace'
import { Empty, Icon, Loading, Logo, Wordmark } from './ui'
import type { IconName } from './ui'

type Role = Organization['role']
type Message = 'invalid' | 'expired' | 'unavailable' | 'limited' | 'denied' | 'logoutFailed'
const managers: Role[] = ['OWNER', 'ADMIN'], readers: Role[] = [...managers, 'EDITOR', 'VIEWER']
/** The pages in the order of the menu, and who may open each. The server checks the same on every request. */
const pages: Record<PageId, { icon: IconName; roles: Role[] }> = {
  home: { icon: 'home', roles: [...readers, 'AGENT'] },
  inbox: { icon: 'inbox', roles: [...managers, 'AGENT'] },  // EXT-03.B: a support agent works the inbox only
  conversations: { icon: 'chats', roles: managers }, questions: { icon: 'question', roles: managers },
  knowledge: { icon: 'book', roles: readers }, assistants: { icon: 'bot', roles: readers }, playground: { icon: 'chat', roles: [...managers, 'EDITOR'] },
  integrations: { icon: 'plug', roles: managers }, usage: { icon: 'chart', roles: managers }, team: { icon: 'team', roles: managers },
  companies: { icon: 'company', roles: ['OWNER'] },  // EXT-03.H: and only in the company that runs the platform
}
const menuGroups: { name?: 'daily' | 'assistant' | 'manage'; pages: PageId[] }[] = [{ pages: ['home'] },
  { name: 'daily', pages: ['inbox', 'conversations', 'questions'] }, { name: 'assistant', pages: ['knowledge', 'assistants', 'playground'] },
  { name: 'manage', pages: ['integrations', 'usage', 'team', 'companies'] }]

const session = new DashboardSession(undefined, 'BroadcastChannel' in window ? new BroadcastChannel('sanad.session') : undefined,
  () => window.location.reload())  // somebody signed in or out in another tab: start over as that account
// Only the language preference is stored on the device (never tokens or account data).
const LOCALE_KEY = 'sanad.locale'
/** Without one, an invitation opens in the language of whoever sent it. */
function savedLocale(): Locale {
  const sent = parseInvite(window.location.hash)?.locale ?? 'en'
  try { return (localStorage.getItem(LOCALE_KEY) ?? sent) === 'ar' ? 'ar' : 'en' } catch { return sent }
}
function saveLocale(locale: Locale) {
  try { localStorage.setItem(LOCALE_KEY, locale) } catch { /* private mode: language resets on reload */ }
}

export function App() {
  const [locale, setLocale] = useState<Locale>(savedLocale)
  const t = appCopy[locale]
  const path = usePath(), hash = useHash(), route = useMemo(() => parseRoute(path), [path])
  const [account, setAccount] = useState<Identity | null>(null)
  const [signedIn, setSignedIn] = useState(false)
  const [busy, setBusy] = useState(false)
  // A reload first tries to restore the session from the HttpOnly cookie. Until that
  // settles we show a neutral splash, never the sign-in form (no login flash).
  const [restoring, setRestoring] = useState(true)
  const [message, setMessage] = useState<Message | null>(null)
  const request = useRef(0)
  const place = typeof route === 'object' ? route : null, page = place?.page ?? 'home'
  const slug = /^\/app\/([^/]+)/.exec(path)?.[1]  // a mistyped page still belongs to its company
  const selected = account?.memberships.find(o => o.slug === slug)

  // EXT-03.B/F: the waiting badge, the tab counter and staff notifications share one poll.
  const staffOrg = selected && pages.inbox.roles.includes(selected.role) ? selected : null
  const alerts = useStaffAlerts(session, staffOrg?.id ?? null, locale,
    id => { if (staffOrg) navigate(routePath(staffOrg.slug, 'inbox', id ?? undefined)) })

  useEffect(() => {
    document.documentElement.lang = locale
    document.documentElement.dir = locale === 'ar' ? 'rtl' : 'ltr'
  }, [locale])
  const pageName = page === 'integrations' && place?.id ? integrationCopy[locale].pages[place.id as IntegrationPage] : t.pages[page]
  useEffect(() => {
    document.title = (alerts.waiting ? `(${alerts.waiting}) ` : '') +
      [...(selected ? [...(page === 'home' ? [] : [pageName]), selected.name] : []), t.product].join(' · ')
  }, [alerts.waiting, page, pageName, selected, t])

  // One company opens at once; with more, the address without a company asks which.
  const only = route === 'start' && account?.memberships.length === 1 ? account.memberships[0] : null
  useEffect(() => { if (only) navigate(routePath(only.slug), true) }, [only])

  const fail = useCallback((error: unknown, login = false) => {
    if (error instanceof ApiError && (error.status === 401 || (login && error.status === 422))) {
      setSignedIn(false); setAccount(null)
      setMessage(login ? 'invalid' : 'expired')
    } else {
      setMessage(error instanceof ApiError && error.status === 429 ? 'limited' :
        error instanceof ApiError && [403, 404].includes(error.status) ? 'denied' : 'unavailable')
    }
  }, [])
  const onFailure = useCallback((error: unknown) => { if (error instanceof ApiError && error.status === 401) fail(error) }, [fail])

  async function loadAccess() {
    const id = ++request.current
    setBusy(true); setMessage(null); setAccount(null)
    try {
      const user = await session.me()
      if (id === request.current) setAccount(user)
    } catch (error) {
      if (id === request.current && !(error instanceof StaleSession)) fail(error)
    } finally { if (id === request.current) setBusy(false) }
  }

  useEffect(() => {
    const id = ++request.current
    void session.restore().then(restored => {
      if (id !== request.current) return
      if (restored) { setSignedIn(true); void loadAccess() }
      setRestoring(false)
    })
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps

  async function signIn(email: string, password: string) {
    const id = ++request.current
    setRestoring(false); setBusy(true); setMessage(null)
    try {
      await session.signIn(email, password)
      if (id !== request.current) return
      setSignedIn(true)
      await loadAccess()
    } catch (error) {
      if (id === request.current && !(error instanceof StaleSession)) fail(error, true)
    } finally { if (id === request.current) setBusy(false) }
  }

  /** EXT-03.G: whoever accepted an invitation is signed in by it. */
  async function joined(slug: string) {
    saveLocale(locale); setSignedIn(true)
    await loadAccess()
    navigate(routePath(slug), true)  // going back does not return to a used link
  }

  async function signOut() {
    const id = ++request.current
    setSignedIn(false); setAccount(null); setBusy(false); setMessage(null)
    navigate('/', true)  // whoever signs in next on this device starts at their own first page
    const confirmed = await session.signOut()
    if (id === request.current && !confirmed) setMessage('logoutFailed')
  }

  function switchLocale() {
    const next: Locale = locale === 'en' ? 'ar' : 'en'
    setLocale(next); saveLocale(next)
  }
  const language = <button className="language" type="button" lang={locale === 'en' ? 'ar' : 'en'} onClick={switchLocale}>
    <Icon name="globe" />{locale === 'en' ? 'العربية' : 'English'}</button>
  const alert = message && <p className="alert" role="alert">{t[message]}</p>

  // The phone menu belongs to the page it was opened on, so following a link in it closes it.
  const [menuAt, setMenuAt] = useState<string | null>(null)
  const menu = menuAt === path
  const main = useRef<HTMLElement>(null), menuButton = useRef<HTMLButtonElement>(null), sidebar = useRef<HTMLElement>(null)
  const last = useRef({ path, page, menu })
  useEffect(() => {
    const before = last.current
    last.current = { path, page, menu }
    const at = document.activeElement
    // Like a new page in the browser: reading continues at its content. An item opened beside its list keeps the list's place.
    if (before.path !== path) { if (before.page !== page || before.menu || !at || at === document.body || !at.checkVisibility()) main.current?.focus({ preventScroll: true }) }
    else if (menu) sidebar.current?.querySelector<HTMLElement>('nav a')?.focus()
    else if (before.menu) menuButton.current?.focus()
  }, [path, page, menu])
  useEffect(() => { [...sidebar.current?.querySelectorAll('nav [aria-current]') ?? []].at(-1)?.scrollIntoView({ block: 'nearest' }) }, [path, selected])
  useEffect(() => {
    if (!menu) return
    const close = () => setMenuAt(null), key = (event: KeyboardEvent) => { if (event.key === 'Escape') close() }
    const wide = window.matchMedia('(min-width: 901px)')
    wide.addEventListener('change', close); document.addEventListener('keydown', key)
    return () => { wide.removeEventListener('change', close); document.removeEventListener('keydown', key) }
  }, [menu])

  if (restoring) return <main className="splash" aria-busy="true">
    <div className="splash-mark"><Logo size={56} /></div>
    <p role="status">{t.restoring}</p>
  </main>

  if (route === 'invite') return <JoinPage key={hash} t={t} locale={locale} session={session} token={parseInvite(hash)?.token} me={account?.email}
    language={language} joined={joined} />

  if (!signedIn) return <SignIn t={t} locale={locale} hint={place ? t.toOpen : t.credentials} busy={busy} alert={alert} language={language}
    submit={(email, password) => void signIn(email, password)} />

  const allowed = (id: PageId, org = selected) => !!org && pages[id].roles.includes(org.role) && (id !== 'companies' || !!org.platform)
  /** The same page in another company. The open item belongs to this one. */
  const sameIn = (org: Organization) => routePath(org.slug, allowed(page, org) ? page : 'home', page === 'integrations' && allowed(page, org) ? place?.id : undefined)
  const companies = account?.memberships ?? []
  const cards = <ul className="link-cards">{companies.map(org => <li key={org.id}><Link className="card link-card" to={routePath(org.slug)}>
    <span className="company-mark" aria-hidden="true">{[...org.name][0]}</span>
    <span className="link-card-text"><strong dir="auto">{org.name}</strong><span className="muted">{roleNames[locale][org.role]}</span></span><Icon name="arrow" /></Link></li>)}</ul>

  return <div className="dashboard">
    <button className="skip" onClick={() => main.current?.focus()}>{t.skip}</button>
    <aside className={`sidebar${menu ? ' is-open' : ''}`} id="menu" ref={sidebar}><div className="aurora" aria-hidden="true" />
      <div className="sidebar-top"><Link className="brand" to={selected ? routePath(selected.slug) : '/'}><Logo size={34} /><Wordmark locale={locale} /></Link>
        <button className="menu-close" type="button" aria-label={t.closeMenu} onClick={() => setMenuAt(null)}><Icon name="close" /></button></div>
      {companies.length > 0 && <div className="company"><span className="company-mark" aria-hidden="true">{selected ? [...selected.name][0] : <Icon name="company" />}</span>
        <div>{companies.length > 1 || !selected ? <><label className="visually-hidden" htmlFor="organization">{t.organization}</label>
          <select id="organization" value={selected?.id ?? ''} onChange={e => { const org = companies.find(o => o.id === e.target.value); if (org) navigate(sameIn(org)) }}>
            {!selected && <option value="">{t.choose}</option>}
            {companies.map(org => <option key={org.id} value={org.id}>{org.name}</option>)}</select><Icon name="chevron" size={14} /></> : <strong dir="auto">{selected.name}</strong>}
          {selected && <small>{roleNames[locale][selected.role]}</small>}</div></div>}
      <nav aria-label={t.menu}>{selected && menuGroups.map(({ name, pages: ids }) => ids.some(id => allowed(id)) && <div key={name ?? ''} className="nav-group" role="group"
        aria-label={name && t.groups[name]}>{name && <p aria-hidden="true">{t.groups[name]}</p>}
        {ids.filter(id => allowed(id)).map(id => <Fragment key={id}>
          <Link to={routePath(selected.slug, id)} aria-current={page === id && route ? 'page' : undefined}><Icon name={pages[id].icon} /><span>{t.pages[id]}</span>
            {id === 'inbox' && alerts.waiting > 0 && <span className="nav-badge" aria-label={`${alerts.waiting} ${inboxCopy[locale].newWaiting}`}>{alerts.waiting}</span>}</Link>
          {id === 'integrations' && page === id && <div className="subnav" role="group" aria-label={t.pages[id]}>{integrationPages.map(sub =>
            <Link key={sub} to={routePath(selected.slug, id, sub)} aria-current={place?.id === sub ? 'page' : undefined}>{integrationCopy[locale].pages[sub]}</Link>)}</div>}
        </Fragment>)}</div>)}</nav>
      <div className="sidebar-user">{account && <div className="account"><span className="avatar" aria-hidden="true">{account.email.slice(0, 1).toUpperCase()}</span>
        <span dir="ltr" title={account.email}>{account.email}</span></div>}
        <div className="account-actions"><button type="button" disabled={busy} onClick={() => void loadAccess()}><Icon name="refresh" size={15} />{t.refresh}</button>
          <button type="button" onClick={() => void signOut()}><Icon name="logout" size={15} />{t.logout}</button></div></div>
    </aside>
    {menu && <div className="scrim" onClick={() => setMenuAt(null)} />}
    <div className="main-column" inert={menu}>
      <header className="topbar"><button className="menu-button" type="button" ref={menuButton} aria-label={t.menu} aria-expanded={menu} aria-controls="menu"
        onClick={() => setMenuAt(path)}><Icon name="menu" size={20} />{alerts.waiting > 0 && <span className="menu-dot" />}</button>
        <nav className="trail" aria-label={t.trail}>{selected ? <ol>
          <li>{place && page === 'home' ? <b aria-current="page">{selected.name}</b> : <Link to={routePath(selected.slug)}>{selected.name}</Link>}</li>
          {place && page !== 'home' && <li>{place.id ? <Link to={routePath(selected.slug, page)}>{t.pages[page]}</Link> : <b aria-current="page">{t.pages[page]}</b>}</li>}
          {page === 'integrations' && place?.id && <li><b aria-current="page">{pageName}</b></li>}</ol> : <b>{t.product}</b>}</nav>
        {language}</header>
      <main className="workspace-main" ref={main} tabIndex={-1}>
        {alert}{(busy || only) && <Loading text={t.loading} />}
        {!busy && !account && <button onClick={() => void loadAccess()}>{t.retry}</button>}
        {account && !only && (route === null ? <Empty alone icon="question" title={t.unknown}><p>{t.unknownHint}</p>
            <Link className="button primary" to={selected ? routePath(selected.slug) : '/'}>{t.toHome}</Link></Empty> :
          companies.length === 0 ? <Empty alone icon="company" title={t.empty}><p>{t.emptyHint}</p></Empty> :
          !selected ? <section className="choose"><h1>{place ? t.outside : t.choose}</h1><p className="muted">{place ? t.outsideHint : t.chooseHint}</p>{cards}</section> :
          !allowed(page) ? <Empty alone icon="lock" title={t.pages[page]}><p>{t.denied}</p></Empty> :
          <PageView key={`${selected.id}:${selected.role}`} organization={selected} page={page} id={place?.id} locale={locale} me={account.id}
            alerts={alerts} onFailure={onFailure} />)}
      </main>
    </div>
  </div>
}

function PageView({ page, id, alerts, me, ...props }: { page: PageId; id?: string; alerts: StaffAlerts; me: string
  organization: Organization; locale: Locale; onFailure: (error: unknown) => void }) {
  const shared = { ...props, session }
  switch (page) {
    case 'inbox': return <InboxWorkspace {...shared} openId={id} alerts={alerts} />
    case 'conversations': return <ConversationsWorkspace {...shared} openId={id} me={me} />
    case 'questions': return <QuestionsReport {...shared} openId={id} />
    case 'knowledge': return <KnowledgeWorkspace {...shared} openId={id} />
    case 'assistants': case 'playground': return <AssistantWorkspace {...shared} openId={id} playground={page === 'playground'} />
    case 'integrations': return <IntegrationWorkspace {...shared} page={id as IntegrationPage | undefined} />
    case 'usage': return <UsageWorkspace {...shared} />
    case 'team': return <TeamWorkspace {...shared} me={me} />
    case 'companies': return <CompaniesWorkspace {...shared} />
    default: return <HomePage {...shared} alerts={alerts} />
  }
}
