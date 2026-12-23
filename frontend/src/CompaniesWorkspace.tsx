/* EXT-03.H: the companies on this platform. The owner of the company that runs it starts a new one with a link for its owner. */
import { useCallback, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import { CompaniesApi, suggestedSlug } from './companies-api'
import { day } from './format'
import type { Locale } from './format'
import { Avatar, LinkToSend, NotJoined, useInvitations } from './invitations'
import type { DashboardSession, Organization } from './session'
import { Icon, Loading, PageHead } from './ui'

const copy = {
  en: {
    title: 'Companies', intro: 'The companies on Sanad Connect. Only you see this page.', add: 'New company', cancel: 'Cancel', loading: 'Loading…',
    name: 'Company name', email: 'Owner’s email', slug: 'Its name in links', slugHint: 'Small English letters, numbers and dashes, like nour-store. It does not change later.',
    hint: 'You get a link to send to the owner. The company starts when they open it and join, with the same usage limits as yours.', make: 'Create the link',
    anybody: 'Whoever has it becomes the owner of the company, so send it to nobody else.', yours: 'yours', since: 'Since',
    taken: 'This name in links is taken. Choose another one.', promised: 'This name in links is kept for an invitation in the list. Choose another one, or cancel that invitation first.',
    limits: 'Your own company has no active usage limits. Set them first: a new company starts with the same ones.', invalid: 'Check the company name and the email address.',
  },
  ar: {
    title: 'الشركات', intro: 'الشركات اللي شغالة على سَنَد كونكت. الصفحة دي بتظهرلك إنت بس.', add: 'شركة جديدة', cancel: 'إلغاء', loading: 'جاري التحميل…',
    name: 'اسم الشركة', email: 'إيميل صاحب الشركة', slug: 'اسمها في الرابط', slugHint: 'حروف إنجليزي صغيرة وأرقام وشرطة، زي nour-store. مش بيتغير بعد كده.',
    hint: 'هيطلعلك رابط تبعته لصاحب الشركة. الشركة هتتعمل لما يفتحه وينضم، وهتبدأ بنفس حدود الاستهلاك بتاعة شركتك.', make: 'اعمل الرابط',
    anybody: 'اللي معاه الرابط هيبقى صاحب الشركة، فمتبعتوش لحد غيره.', yours: 'شركتك', since: 'من',
    taken: 'الاسم ده في الرابط مستخدم. اختار اسم تاني.', promised: 'الاسم ده في الرابط محجوز لدعوة في القايمة. اختار اسم تاني، أو الغي الدعوة دي الأول.',
    limits: 'شركتك ملهاش حدود استهلاك شغالة. ظبطها الأول، لأن الشركة الجديدة بتبدأ بنفس الحدود.', invalid: 'راجع اسم الشركة والإيميل.',
  },
}
const about = (person: string, slug: string) => <small className="muted"><bdi>{person}</bdi> · <bdi dir="ltr">/app/{slug}</bdi></small>

export function CompaniesWorkspace({ session, organization, locale, onFailure }: { session: DashboardSession; organization: Organization; locale: Locale; onFailure: (error: unknown) => void }) {
  const t = copy[locale]
  const api = useMemo(() => new CompaniesApi(session, organization.id), [session, organization.id])
  const list = useInvitations(useCallback((signal: AbortSignal) => api.list(signal), [api]), locale, onFailure)
  const { rows: companies, busy, notice } = list
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState(''), [email, setEmail] = useState('')
  const [typed, setTyped] = useState<string | null>(null)  // until somebody types one, the name in links follows the name
  const slug = typed ?? suggestedSlug(name)

  const invite = (name: string, slug: string, email: string) => list.send(() => api.invite(name, slug, email), { company_slug: t.slugHint, limits_not_set: t.limits,
    409: list.invitations.some(i => i.slug === slug) ? t.promised : t.taken, 422: t.invalid })
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (await invite(name, slug, email)) { setName(''); setEmail(''); setTyped(null); setAdding(false) }
  }

  return <section className="team" aria-label={t.title}>
    <PageHead icon="company" title={t.title} intro={t.intro}>
      <button className={adding ? '' : 'primary'} aria-expanded={adding} disabled={busy} onClick={() => { list.clear(); setAdding(!adding) }}>
        {!adding && <Icon name="plus" size={16} />}{adding ? t.cancel : t.add}</button>
    </PageHead>
    {adding && <form className="card create-form" aria-label={t.add} onSubmit={submit}>
      <div className="settings-grid">
        <div><label htmlFor="company-name">{t.name}</label><input id="company-name" dir="auto" required maxLength={100} autoFocus
          autoComplete="off" value={name} disabled={busy} onChange={e => setName(e.target.value)} /></div>
        <div><label htmlFor="company-slug">{t.slug}</label><input id="company-slug" dir="ltr" required maxLength={63} aria-describedby="company-slug-hint"
          autoComplete="off" autoCapitalize="none" spellCheck={false} value={slug} disabled={busy}
          onChange={e => setTyped(e.target.value.toLowerCase().replace(/[\s_]+/g, '-'))} /><small className="muted" id="company-slug-hint">{t.slugHint}</small></div>
        <div><label htmlFor="company-email">{t.email}</label><input id="company-email" type="email" dir="ltr" required maxLength={254}
          autoComplete="off" value={email} disabled={busy} onChange={e => setEmail(e.target.value)} /></div>
      </div>
      <small className="muted">{t.hint}</small>
      <button className="primary" disabled={busy || !name.trim() || !email.trim() || !slug}>{t.make}</button>
    </form>}
    <LinkToSend list={list} locale={locale} warning={t.anybody} />
    {notice && <p className={notice.error ? 'alert' : 'notice'} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    {companies === null ? <Loading text={t.loading} /> : companies.length > 0 && <ul className="card team-list" aria-label={t.title}>{companies.map(c => <li key={c.id} className="team-row">
      <Avatar of={c.name} />
      <div className="team-person"><strong dir="auto">{c.name}</strong>{c.id === organization.id && <span className="badge">{t.yours}</span>}{about(c.owner, c.slug)}</div>
      <small className="muted">{t.since} {day(c.created_at, locale)}</small>
    </li>)}</ul>}
    <NotJoined list={list} locale={locale} letter={i => i.name} renew={i => void invite(i.name, i.slug, i.email)} cancel={id => api.cancel(id)}>
      {i => <><strong dir="auto">{i.name}</strong>{about(i.email, i.slug)}</>}
    </NotJoined>
  </section>
}
