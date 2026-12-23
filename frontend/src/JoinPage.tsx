/* EXT-03.G: where an invitation link opens. The person joins with a new password, or with the one of the account they have.
 * EXT-03.H: an invited owner opens a company of their own, which starts then. */
import { useEffect, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { roleNames } from './app-copy'
import type { AppLabels } from './app-copy'
import type { Locale } from './format'
import { Link } from './router'
import { ApiError } from './session'
import type { DashboardSession, Invitation } from './session'
import { Entrance } from './SignIn'
import { Icon, Loading } from './ui'

const copy = {
  en: {
    opening: 'Opening your invitation…', title: 'Join', role: 'Your role in the team:', join: 'Join the team', joining: 'Joining…',
    fresh: 'Choose a password, and your account is ready.', choose: 'Choose a password', rule: 'At least 12 characters.', repeat: 'Repeat the password',
    known: 'You already have a Sanad Connect account with this email. Enter its password to join.',
    lost: 'Don’t remember it? Ask for an invitation to another email address.',
    here: 'This browser is signed in as', leaves: 'Joining here signs that account out.',
    different: 'The two passwords are not the same.', wrong: 'Check your password.',
    gone: 'This link doesn’t work', goneHint: 'It may be incomplete, out of date, cancelled, or replaced by a newer one. Ask the person who invited you for a new link.',
    used: 'This link was already used', usedHint: 'If you joined with it, sign in with your email and password. If not, ask the person who invited you for a new link.',
    failed: 'The invitation did not open', signIn: 'Go to sign in',
    owner: { title: 'Open your company:', join: 'Open my company', joining: 'Opening your company…', fresh: 'Choose a password, and your company is ready.',
      known: 'You already have a Sanad Connect account with this email. Enter its password to open your company.' },
  },
  ar: {
    opening: 'جاري فتح الدعوة…', title: 'انضم لفريق', role: 'دورك في الفريق:', join: 'انضم للفريق', joining: 'جاري الانضمام…',
    fresh: 'اختار كلمة مرور، وحسابك يبقى جاهز.', choose: 'اختار كلمة مرور', rule: '12 حرف على الأقل.', repeat: 'اكتب كلمة المرور تاني',
    known: 'عندك حساب على سَنَد كونكت بالإيميل ده. اكتب كلمة مروره عشان تنضم.',
    lost: 'مش فاكرها؟ اطلب دعوة على إيميل تاني.',
    here: 'المتصفح ده داخل بحساب', leaves: 'لو انضميت من هنا، الحساب ده هيخرج.',
    different: 'كلمة المرور مش زي بعضها في الخانتين.', wrong: 'راجع كلمة المرور.',
    gone: 'الرابط ده مش شغال', goneHint: 'ممكن يكون ناقص، أو مدته خلصت، أو اتلغى، أو اتعمل بداله رابط أحدث. اطلب رابط جديد من اللي دعاك.',
    used: 'الرابط ده اتستخدم قبل كده', usedHint: 'لو إنت اللي انضميت بيه، سجّل الدخول بإيميلك وكلمة المرور. لو لأ، اطلب رابط جديد من اللي دعاك.',
    failed: 'الدعوة مفتحتش', signIn: 'روح لتسجيل الدخول',
    owner: { title: 'افتح شركتك:', join: 'افتح شركتي', joining: 'جاري تجهيز شركتك…', fresh: 'اختار كلمة مرور، وشركتك تبقى جاهزة.',
      known: 'عندك حساب على سَنَد كونكت بالإيميل ده. اكتب كلمة مروره عشان تفتح شركتك.' },
  },
}

/** `me` is whoever this browser is signed in as. `joined` opens the team's page. */
export function JoinPage({ t, locale, session, token, me, language, joined }: { t: AppLabels; locale: Locale; session: DashboardSession; token?: string;
  me?: string; language: ReactNode; joined: (slug: string) => Promise<void> }) {
  const c = copy[locale]
  const [invitation, setInvitation] = useState<Invitation | null>(null)
  const [refused, setRefused] = useState(token ? null : 404)  // the answer that left nothing to join
  const [turn, setTurn] = useState(0)
  const [password, setPassword] = useState(''), [again, setAgain] = useState('')
  const [busy, setBusy] = useState(false)
  const [alert, setAlert] = useState('')

  useEffect(() => {
    if (!token) return
    const controller = new AbortController()
    session.invitation(token, controller.signal).then(value => { if (!controller.signal.aborted) setInvitation(value) },
      (error: ApiError) => { if (!controller.signal.aborted) setRefused(error.status) })
    return () => controller.abort()
  }, [session, token, turn])

  if (refused !== null) {
    const used = refused === 410, ended = used || refused === 404
    return <Entrance t={t} locale={locale} language={language}>
      <h2>{used ? c.used : ended ? c.gone : c.failed}</h2>
      <p className="muted" role="alert">{used ? c.usedHint : ended ? c.goneHint : refused === 429 ? t.limited : t.unavailable}</p>
      {ended ? <Link className="button primary" to="/">{me ? t.toHome : c.signIn}</Link>
        : <button className="primary" onClick={() => { setRefused(null); setTurn(turn + 1) }}>{t.retry}</button>}
    </Entrance>
  }
  if (!token || !invitation) return <Entrance t={t} locale={locale} language={language}><Loading text={c.opening} /></Entrance>
  const { organization, email, role, has_account: known } = invitation, own = role === 'OWNER', w = own ? c.owner : c

  async function join(event: FormEvent) {
    event.preventDefault()
    if (!known && password !== again) return setAlert(c.different)
    setBusy(true); setAlert('')
    try {
      await session.join(token!, password)
      await joined(organization.slug)
    } catch (error) {
      const status = error instanceof ApiError ? error.status : 0
      setBusy(false); setPassword(''); setAgain('')
      if (status === 404 || status === 410) return setRefused(status)
      if (status === 401) setTurn(turn + 1)  // the account may be newer than this page, which then asks for its password
      setAlert(status === 401 ? c.wrong : status === 422 ? c.rule : status === 429 ? t.limited : t.unavailable)
    }
  }

  return <Entrance t={t} locale={locale} language={language}>
    <h2>{w.title} <bdi>{organization.name}</bdi></h2>
    <p className="muted">{!own && <>{c.role} <strong>{roleNames[locale][role]}</strong>. </>}{known ? w.known : w.fresh}</p>
    {me && me !== email && <p className="warning"><Icon name="alert" /><span>{c.here} <bdi>{me}</bdi>. {c.leaves}</span></p>}
    {alert && <p className="alert" role="alert">{alert}</p>}
    <form onSubmit={join}>
      <label htmlFor="join-email">{t.email}</label><input id="join-email" type="email" autoComplete="username" dir="ltr" readOnly value={email} />
      <label htmlFor="join-password">{known ? t.password : c.choose}</label><input id="join-password" type="password" aria-describedby="join-hint"
        autoComplete={known ? 'current-password' : 'new-password'} required minLength={known ? undefined : 12} maxLength={1024}
        value={password} onChange={e => setPassword(e.target.value)} disabled={busy} />
      <small className="muted" id="join-hint">{known ? c.lost : c.rule}</small>
      {!known && <><label htmlFor="join-again">{c.repeat}</label><input id="join-again" type="password" autoComplete="new-password"
        required maxLength={1024} value={again} onChange={e => setAgain(e.target.value)} disabled={busy} /></>}
      <button className="primary" disabled={busy}>{busy ? w.joining : w.join}</button>
    </form><p className="privacy"><Icon name="lock" size={15} />{t.session}</p>
  </Entrance>
}
