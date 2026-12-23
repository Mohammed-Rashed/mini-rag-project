/* EXT-03.B/G: the team. The owner invites people with a one-time link, changes roles and removes access; admins read. */
import { useCallback, useMemo, useState } from 'react'
import type { FormEvent } from 'react'
import type { DashboardSession, Organization } from './session'
import { roleNames } from './app-copy'
import type { Locale } from './format'
import { Avatar, LinkToSend, NotJoined, questionMark, useInvitations } from './invitations'
import { TeamApi } from './team-api'
import type { AssignableRole } from './team-api'
import { Confirm, Icon, Loading, PageHead } from './ui'

type Props = { session: DashboardSession; organization: Organization; locale: Locale; me: string; onFailure: (error: unknown) => void }
const ASSIGNABLE: AssignableRole[] = ['AGENT', 'EDITOR', 'VIEWER', 'ADMIN']

const copy = {
  en: {
    team: 'Team', intro: 'Who can use this workspace, and what each person may do.', email: 'Email address', role: 'Role', invite: 'Invite a member',
    inviteHint: 'You get a link to send them, for example on WhatsApp.', make: 'Create the link', anybody: 'Whoever has it can join, so send it to nobody else.',
    tooMany: 'Too many people have not joined yet. Cancel some invitations first.',
    remove: 'Remove', confirm: 'Remove access',
    cancel: 'Cancel', you: 'you', loading: 'Loading…', readOnly: 'Only the owner can invite people or change roles.',
    hints: { OWNER: 'Everything, including roles.', ADMIN: 'Settings, keys, integrations, conversations and the inbox.',
      EDITOR: 'Documents, assistants and the playground.', VIEWER: 'Read only.', AGENT: 'Only the inbox: reads and answers customer conversations.' },
    exists: 'Already a member. Change the role in the list.',
    invalid: 'Enter a valid email address.', saved: 'Role updated.',
    removed: 'Access removed.', confirmRemove: 'Remove access for',
  },
  ar: {
    team: 'الفريق', intro: 'مين يقدر يدخل مساحة العمل دي، وكل واحد يقدر يعمل إيه.', email: 'الإيميل', role: 'الدور', invite: 'دعوة عضو',
    inviteHint: 'هيطلعلك رابط تبعته له، مثلًا على واتساب.', make: 'اعمل الرابط', anybody: 'أي حد معاه الرابط يقدر ينضم، فمتبعتوش لحد غيره.',
    tooMany: 'فيه ناس كتير لسه منضموش. الغي شوية دعوات الأول.',
    remove: 'إزالة', confirm: 'شيل الصلاحية',
    cancel: 'إلغاء', you: 'إنت', loading: 'جاري التحميل…', readOnly: 'المالك بس اللي يقدر يدعو أعضاء أو يغيّر الأدوار.',
    hints: { OWNER: 'كل حاجة، ومنها الأدوار.', ADMIN: 'الإعدادات والمفاتيح والتكاملات والمحادثات وصندوق المحادثات.',
      EDITOR: 'المستندات والمساعدين وتجربة المحادثة.', VIEWER: 'مشاهدة بس.', AGENT: 'صندوق المحادثات بس: يقرأ محادثات العملاء ويرد عليها.' },
    exists: 'العضو ده موجود بالفعل. غيّر دوره من القايمة.',
    invalid: 'اكتب إيميل صحيح.', saved: 'اتغيّر الدور.',
    removed: 'اتشالت الصلاحية.', confirmRemove: 'شيل صلاحية',
  },
}

export function TeamWorkspace({ session, organization, locale, me, onFailure }: Props) {
  const t = copy[locale], roles = roleNames[locale]
  const api = useMemo(() => new TeamApi(session, organization.id), [session, organization.id])
  const owner = organization.role === 'OWNER'
  const list = useInvitations(useCallback((signal: AbortSignal) => Promise.all([api.members(signal), owner ? api.invitations(signal) : []]), [api, owner]), locale, onFailure)
  const { rows: members, busy, notice, asking, ask, run } = list
  const [inviting, setInviting] = useState(false)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<AssignableRole>('AGENT')

  const invite = (email: string, role: AssignableRole) => list.send(() => api.invite(email, role), { 409: t.exists, 422: t.invalid, 429: t.tooMany })
  async function submit(event: FormEvent) {
    event.preventDefault()
    if (await invite(email, role)) { setEmail(''); setInviting(false) }
  }

  return <section className="team" aria-label={t.team}>
    <PageHead icon="team" title={t.team} intro={owner ? t.intro : t.readOnly}>
      {owner && <button className={inviting ? '' : 'primary'} aria-expanded={inviting} disabled={busy} onClick={() => { list.clear(); setInviting(!inviting) }}>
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
    <LinkToSend list={list} locale={locale} warning={t.anybody} />
    {notice && <p className={notice.error ? 'alert' : 'notice'} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    {members === null ? <Loading text={t.loading} /> : <ul className="card team-list">{members.map(m => <li key={m.id} className="team-row">
      <Avatar of={m.email} />
      <div className="team-person"><strong dir="ltr">{m.email}</strong>{m.id === me && <span className="badge">{t.you}</span>}
        <small className="muted">{t.hints[m.role]}</small></div>
      {owner && m.role !== 'OWNER' ? <div className="row-actions">
        <label className="visually-hidden" htmlFor={`role-${m.id}`}>{t.role} · {m.email}</label>
        <select id={`role-${m.id}`} value={m.role} disabled={busy}
          onChange={e => void run(() => api.setRole(m.id, e.target.value as AssignableRole), t.saved)}>
          {ASSIGNABLE.map(r => <option key={r} value={r}>{roles[r]}</option>)}</select>
        <button type="button" disabled={busy} onClick={() => ask(m.id)}>{t.remove}</button>
      </div> : <span className="role-pill">{roles[m.role]}</span>}
      {asking === m.id && <Confirm title={<>{t.confirmRemove} <bdi>{m.email}</bdi>{questionMark[locale]}</>} yes={t.confirm} no={t.cancel} busy={busy}
        onYes={() => void run(() => api.remove(m.id), t.removed).then(() => ask(null))} onNo={() => ask(null)} />}
    </li>)}</ul>}
    <NotJoined list={list} locale={locale} letter={i => i.email} renew={i => void invite(i.email, i.role)} cancel={id => api.cancel(id)}>
      {i => <><strong dir="ltr">{i.email}</strong><span className="role-pill">{roles[i.role]}</span></>}
    </NotJoined>
  </section>
}
