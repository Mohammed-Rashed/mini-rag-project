/* EXT-03.B/G: the team. The owner invites people with a one-time link, changes roles and removes access; admins read. */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { roleNames } from './app-copy'
import { CodeBlock } from './CodeBlock'
import { when } from './format'
import type { Locale } from './format'
import { integrationCopy } from './integration-copy'
import { invitePath } from './routes'
import { TeamApi } from './team-api'
import type { AssignableRole, SentInvitation, TeamMember } from './team-api'
import { Confirm, Icon, Loading, PageHead } from './ui'

type Props = { session: DashboardSession; organization: Organization; locale: Locale; me: string; onFailure: (error: unknown) => void }
const ASSIGNABLE: AssignableRole[] = ['AGENT', 'EDITOR', 'VIEWER', 'ADMIN']
const focus = (element: HTMLElement | null) => element?.focus()

const copy = {
  en: {
    team: 'Team', intro: 'Who can use this workspace, and what each person may do.', email: 'Email address', role: 'Role', invite: 'Invite a member',
    inviteHint: 'You get a link to send them, for example on WhatsApp.', make: 'Create the link', link: 'Invitation link', sendTo: 'Send this link to',
    linkHint: 'It works once, for 7 days, and is not shown again. Whoever has it can join, so send it to nobody else.', done: 'Done',
    waiting: 'Not joined yet', until: 'The link works until', expired: 'The link is out of date', renew: 'New link', renewHint: 'A new link stops the earlier one.',
    withdraw: 'Cancel invitation', withdrawn: 'Invitation cancelled. Its link no longer works.', confirmWithdraw: 'Cancel the invitation for',
    withdrawHint: 'The link you sent stops working.', keep: 'Keep it', closed: 'This invitation was already used or cancelled. The list is up to date now.',
    tooMany: 'Too many people have not joined yet. Cancel some invitations first.',
    remove: 'Remove', confirm: 'Remove access',
    cancel: 'Cancel', you: 'you', loading: 'Loading…', readOnly: 'Only the owner can invite people or change roles.',
    hints: { OWNER: 'Everything, including roles.', ADMIN: 'Settings, keys, integrations, conversations and the inbox.',
      EDITOR: 'Documents, assistants and the playground.', VIEWER: 'Read only.', AGENT: 'Only the inbox: reads and answers customer conversations.' },
    exists: 'Already a member. Change the role in the list.',
    invalid: 'Enter a valid email address.', failed: 'Something went wrong. Please try again.', saved: 'Role updated.',
    removed: 'Access removed.', confirmRemove: 'Remove access for',
  },
  ar: {
    team: 'الفريق', intro: 'مين يقدر يدخل مساحة العمل دي، وكل واحد يقدر يعمل إيه.', email: 'الإيميل', role: 'الدور', invite: 'دعوة عضو',
    inviteHint: 'هيطلعلك رابط تبعته له، مثلًا على واتساب.', make: 'اعمل الرابط', link: 'رابط الدعوة', sendTo: 'ابعت الرابط ده لصاحب الإيميل',
    linkHint: 'بيشتغل مرة واحدة ولمدة 7 أيام، ومش هيظهر تاني. أي حد معاه الرابط يقدر ينضم، فمتبعتوش لحد غيره.', done: 'تمام',
    waiting: 'لسه منضموش', until: 'الرابط شغال لحد', expired: 'مدة الرابط خلصت', renew: 'رابط جديد', renewHint: 'الرابط الجديد بيوقف اللي قبله.',
    withdraw: 'إلغاء الدعوة', withdrawn: 'اتلغت الدعوة، ورابطها مبقاش شغال.', confirmWithdraw: 'تلغي دعوة',
    withdrawHint: 'الرابط اللي بعتّه هيبطل يشتغل.', keep: 'سيبها', closed: 'الدعوة دي اتستخدمت أو اتلغت قبل كده. القايمة اتحدّثت.',
    tooMany: 'فيه ناس كتير لسه منضموش. الغي شوية دعوات الأول.',
    remove: 'إزالة', confirm: 'شيل الصلاحية',
    cancel: 'إلغاء', you: 'إنت', loading: 'جاري التحميل…', readOnly: 'المالك بس اللي يقدر يدعو أعضاء أو يغيّر الأدوار.',
    hints: { OWNER: 'كل حاجة، ومنها الأدوار.', ADMIN: 'الإعدادات والمفاتيح والتكاملات والمحادثات وصندوق المحادثات.',
      EDITOR: 'المستندات والمساعدين وتجربة المحادثة.', VIEWER: 'مشاهدة بس.', AGENT: 'صندوق المحادثات بس: يقرأ محادثات العملاء ويرد عليها.' },
    exists: 'العضو ده موجود بالفعل. غيّر دوره من القايمة.',
    invalid: 'اكتب إيميل صحيح.', failed: 'حصلت مشكلة. جرّب تاني.', saved: 'اتغيّر الدور.',
    removed: 'اتشالت الصلاحية.', confirmRemove: 'شيل صلاحية',
  },
}

export function TeamWorkspace({ session, organization, locale, me, onFailure }: Props) {
  const t = copy[locale], roles = roleNames[locale]
  const api = useMemo(() => new TeamApi(session, organization.id), [session, organization.id])
  const owner = organization.role === 'OWNER'
  const [members, setMembers] = useState<TeamMember[] | null>(null)
  const [invitations, setInvitations] = useState<SentInvitation[]>([])
  const [inviting, setInviting] = useState(false)
  // The link lives only in this component's memory: leaving the page forgets it.
  const [issued, setIssued] = useState<{ id: string; email: string; link: string } | null>(null)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<AssignableRole>('AGENT')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null)
  const [removing, setRemoving] = useState<string | null>(null)
  const [reading, setReading] = useState({ quiet: false })
  const failure = useRef(onFailure)
  failure.current = onFailure

  useEffect(() => {
    const controller = new AbortController()
    Promise.all([api.members(controller.signal), owner ? api.invitations(controller.signal) : []]).then(([people, invited]) => {
      if (!controller.signal.aborted) { setMembers(people); setInvitations(invited) }
    }).catch(error => {
      if (controller.signal.aborted || error instanceof StaleSession) return
      if (!reading.quiet) { setMembers([]); setNotice({ text: t.failed, error: true }) }
      failure.current(error)
    })
    return () => controller.abort()
  }, [api, owner, reading])  // eslint-disable-line react-hooks/exhaustive-deps -- another language does not read the list again
  // Back from sending the link, or from anything else: somebody may have joined.
  useEffect(() => {
    const returned = () => setReading({ quiet: true })
    window.addEventListener('focus', returned)
    return () => window.removeEventListener('focus', returned)
  }, [])

  async function run(action: () => Promise<unknown>, done?: string, messages: Record<number, string> = {}) {
    if (busy) return false
    let quiet = false
    setBusy(true); setNotice(null)
    try {
      await action()
      if (done) setNotice({ text: done, error: false })
      return true
    } catch (error) {
      quiet = true  // the refusal is what to read; the list may have been out of date
      if (error instanceof StaleSession) return false
      const status = error instanceof ApiError ? error.status : 0
      setNotice({ text: messages[status] ?? t.failed, error: true })
      if (!messages[status]) onFailure(error)
      return false
    } finally { setBusy(false); setReading({ quiet }) }
  }

  const invite = (email: string, role: AssignableRole) => run(async () => {
    const { token, ...made } = await api.invite(email, role)
    setInvitations(list => [made, ...list.filter(i => i.id !== made.id)])
    setIssued({ ...made, link: window.location.origin + invitePath(locale, token) })
  }, undefined, { 409: t.exists, 422: t.invalid, 429: t.tooMany })
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (await invite(email, role)) { setEmail(''); setInviting(false) }
  }
  const sending = issued && invitations.some(i => i.id === issued.id) ? issued : null  // not once it is used or cancelled
  const mark = locale === 'ar' ? '؟' : '?'

  return <section className="team" aria-label={t.team}>
    <PageHead icon="team" title={t.team} intro={owner ? t.intro : t.readOnly}>
      {owner && <button className={inviting ? '' : 'primary'} aria-expanded={inviting} disabled={busy} onClick={() => { setNotice(null); setIssued(null); setInviting(!inviting) }}>
        {!inviting && <Icon name="plus" size={16} />}{inviting ? t.cancel : t.invite}</button>}
    </PageHead>
    {inviting && <form className="card create-form" aria-label={t.invite} onSubmit={submit}>
      <div className="settings-grid">
        <div><label htmlFor="member-email">{t.email}</label><input id="member-email" type="email" dir="ltr" required maxLength={254} autoFocus
          autoComplete="off" value={email} disabled={busy} onChange={e => setEmail(e.target.value)} /></div>
        <div><label htmlFor="member-role">{t.role}</label><select id="member-role" value={role} disabled={busy}
          onChange={e => setRole(e.target.value as AssignableRole)}>
          {ASSIGNABLE.map(r => <option key={r} value={r}>{roles[r]}</option>)}</select></div>
      </div>
      <small className="muted">{t.hints[role]} {t.inviteHint}</small>
      <button className="primary" disabled={busy || !email.trim()}>{t.make}</button>
    </form>}
    {sending && <section className="card secret-card" key={sending.link} aria-label={t.link} tabIndex={-1} ref={focus}>
      <h2>{t.sendTo} <bdi>{sending.email}</bdi></h2><p>{t.linkHint}</p>
      <CodeBlock code={sending.link} label={t.link} t={integrationCopy[locale]} secret />
      <button type="button" onClick={() => setIssued(null)}>{t.done}</button>
    </section>}
    {notice && <p className={notice.error ? 'alert' : 'notice'} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    {members === null ? <Loading text={t.loading} /> : <ul className="card team-list">{members.map(m => <li key={m.id} className="team-row">
      <span className="avatar" aria-hidden="true">{m.email.slice(0, 1).toUpperCase()}</span>
      <div className="team-person"><strong dir="ltr">{m.email}</strong>{m.id === me && <span className="badge">{t.you}</span>}
        <small className="muted">{t.hints[m.role]}</small></div>
      {owner && m.role !== 'OWNER' ? <div className="row-actions">
        <label className="visually-hidden" htmlFor={`role-${m.id}`}>{t.role} · {m.email}</label>
        <select id={`role-${m.id}`} value={m.role} disabled={busy}
          onChange={e => void run(() => api.setRole(m.id, e.target.value as AssignableRole), t.saved)}>
          {ASSIGNABLE.map(r => <option key={r} value={r}>{roles[r]}</option>)}</select>
        <button type="button" disabled={busy} onClick={() => setRemoving(m.id)}>{t.remove}</button>
      </div> : <span className="role-pill">{roles[m.role]}</span>}
      {removing === m.id && <Confirm title={<>{t.confirmRemove} <bdi>{m.email}</bdi>{mark}</>} yes={t.confirm} no={t.cancel} busy={busy}
        onYes={() => void run(() => api.remove(m.id), t.removed).then(() => setRemoving(null))} onNo={() => setRemoving(null)} />}
    </li>)}</ul>}
    {invitations.length > 0 && <>
      <div className="section-heading"><h2>{t.waiting}</h2><small className="muted">{t.renewHint}</small></div>
      <ul className="card team-list" aria-label={t.waiting}>{invitations.map(i => <li key={i.id} className="team-row">
        <span className="avatar" aria-hidden="true">{i.email.slice(0, 1).toUpperCase()}</span>
        <div className="team-person"><strong dir="ltr">{i.email}</strong><span className="role-pill">{roles[i.role]}</span>
          <small className="muted">{i.expired ? <span className="badge badge-off">{t.expired}</span> : `${t.until} ${when(i.expires_at, locale)}`}</small></div>
        <div className="row-actions">
          <button type="button" disabled={busy} onClick={() => void invite(i.email, i.role)}>{t.renew}</button>
          <button type="button" disabled={busy} onClick={() => setRemoving(i.id)}>{t.withdraw}</button></div>
        {removing === i.id && <Confirm title={<>{t.confirmWithdraw} <bdi>{i.email}</bdi>{mark}</>} hint={t.withdrawHint} yes={t.withdraw} no={t.keep} busy={busy}
          onYes={() => void run(() => api.cancel(i.id), t.withdrawn, { 404: t.closed }).then(() => setRemoving(null))} onNo={() => setRemoving(null)} />}
      </li>)}</ul></>}
  </section>
}
