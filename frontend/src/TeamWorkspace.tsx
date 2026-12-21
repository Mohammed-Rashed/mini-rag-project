/* EXT-03.B: team members — owners add people by email and change roles (including support agent); admins read. */
import { useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import { TeamApi } from './team-api'
import type { AssignableRole, TeamMember } from './team-api'

type Locale = 'en' | 'ar'
type Props = { session: DashboardSession; organization: Organization; locale: Locale; me?: string; onFailure: (error: unknown) => void }
const ASSIGNABLE: AssignableRole[] = ['AGENT', 'EDITOR', 'VIEWER', 'ADMIN']

const copy = {
  en: {
    team: 'Team', intro: 'Who can use this workspace and what they may do.', email: 'Email address', role: 'Role', add: 'Add member',
    addHint: 'The person must already have a Sanad Connect account with this email.', remove: 'Remove', confirm: 'Remove access',
    cancel: 'Cancel', you: 'you', loading: 'Loading…', readOnly: 'Only the owner can add people or change roles.',
    roles: { OWNER: 'Owner', ADMIN: 'Admin', EDITOR: 'Editor', VIEWER: 'Viewer', AGENT: 'Support agent' },
    hints: { OWNER: 'Everything, including roles.', ADMIN: 'Settings, keys, integrations, conversations and the inbox.',
      EDITOR: 'Documents, assistants and the playground.', VIEWER: 'Read only.', AGENT: 'Only the inbox: reads and answers customer conversations.' },
    missing: 'No account uses this email yet. Ask them to register first.', exists: 'Already a member. Change the role in the list.',
    invalid: 'Enter a valid email address.', failed: 'Something went wrong. Please try again.', added: 'Member added.', saved: 'Role updated.',
    removed: 'Access removed.', confirmRemove: 'Remove access for',
  },
  ar: {
    team: 'الفريق', intro: 'مين يقدر يدخل مساحة العمل دي، وكل واحد يقدر يعمل إيه.', email: 'الإيميل', role: 'الدور', add: 'أضف عضو',
    addHint: 'لازم الشخص يكون عامل حساب على سَنَد كونكت بنفس الإيميل ده.', remove: 'إزالة', confirm: 'شيل الصلاحية',
    cancel: 'إلغاء', you: 'إنت', loading: 'جاري التحميل…', readOnly: 'المالك بس اللي يقدر يضيف أعضاء أو يغيّر الأدوار.',
    roles: { OWNER: 'المالك', ADMIN: 'أدمن', EDITOR: 'محرر', VIEWER: 'مشاهد', AGENT: 'موظف دعم' },
    hints: { OWNER: 'كل حاجة، ومنها الأدوار.', ADMIN: 'الإعدادات والمفاتيح والتكاملات والمحادثات وصندوق المحادثات.',
      EDITOR: 'المستندات والمساعدين وتجربة المحادثة.', VIEWER: 'مشاهدة بس.', AGENT: 'صندوق المحادثات بس: يقرأ محادثات العملاء ويرد عليها.' },
    missing: 'مفيش حساب بالإيميل ده لسه. خلّيه يعمل حساب الأول.', exists: 'العضو ده موجود بالفعل. غيّر دوره من القايمة.',
    invalid: 'اكتب إيميل صحيح.', failed: 'حصلت مشكلة. جرّب تاني.', added: 'اتضاف العضو.', saved: 'اتغيّر الدور.',
    removed: 'اتشالت الصلاحية.', confirmRemove: 'شيل صلاحية',
  },
}

export function TeamWorkspace({ session, organization, locale, me, onFailure }: Props) {
  const t = copy[locale]
  const api = useMemo(() => new TeamApi(session, organization.id), [session, organization.id])
  const owner = organization.role === 'OWNER'
  const [members, setMembers] = useState<TeamMember[] | null>(null)
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<AssignableRole>('AGENT')
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null)
  const [removing, setRemoving] = useState<TeamMember | null>(null)
  const [tick, setTick] = useState(0)
  const failure = useRef(onFailure)
  failure.current = onFailure

  useEffect(() => {
    const controller = new AbortController()
    api.list(controller.signal).then(value => { if (!controller.signal.aborted) setMembers(value) })
      .catch(error => { if (!controller.signal.aborted && !(error instanceof StaleSession)) { setMembers([]); failure.current(error) } })
    return () => controller.abort()
  }, [api, tick])

  async function run(action: () => Promise<unknown>, done: string, messages: Record<number, string> = {}) {
    if (busy) return false
    setBusy(true); setNotice(null)
    try {
      await action()
      setNotice({ text: done, error: false }); setTick(v => v + 1)
      return true
    } catch (error) {
      if (error instanceof StaleSession) return false
      const status = error instanceof ApiError ? error.status : 0
      setNotice({ text: messages[status] ?? t.failed, error: true })
      if (!messages[status]) onFailure(error)
      return false
    } finally { setBusy(false) }
  }

  async function add(event: FormEvent) {
    event.preventDefault()
    if (await run(() => api.add(email, role), t.added, { 404: t.missing, 409: t.exists, 422: t.invalid })) setEmail('')
  }

  return <section className="team" aria-label={t.team}>
    <div className="section-heading"><div><h2>{t.team}</h2><p className="muted">{t.intro}</p></div></div>
    {notice && <p className={notice.error ? 'alert' : 'notice'} role={notice.error ? 'alert' : 'status'}>{notice.text}</p>}
    {owner ? <form className="card team-form" aria-label={t.add} onSubmit={add}>
      <div className="settings-grid">
        <div><label htmlFor="member-email">{t.email}</label><input id="member-email" type="email" dir="ltr" required maxLength={254}
          autoComplete="off" value={email} disabled={busy} onChange={e => setEmail(e.target.value)} /></div>
        <div><label htmlFor="member-role">{t.role}</label><select id="member-role" value={role} disabled={busy}
          onChange={e => setRole(e.target.value as AssignableRole)}>
          {ASSIGNABLE.map(r => <option key={r} value={r}>{t.roles[r]}</option>)}</select></div>
      </div>
      <small className="muted">{t.hints[role]} {t.addHint}</small>
      <button className="primary" disabled={busy || !email.trim()}>{t.add}</button>
    </form> : <p className="muted">{t.readOnly}</p>}
    {members === null ? <p role="status">{t.loading}</p> : <ul className="team-list">{members.map(m => <li key={m.id} className="card team-row">
      <div><strong dir="ltr">{m.email}</strong>{m.id === me && <span className="badge">{t.you}</span>}
        <small className="muted">{t.hints[m.role]}</small></div>
      {owner && m.role !== 'OWNER' ? <div className="team-actions">
        <label className="sr-only" htmlFor={`role-${m.id}`}>{t.role} · {m.email}</label>
        <select id={`role-${m.id}`} value={m.role} disabled={busy}
          onChange={e => void run(() => api.setRole(m.id, e.target.value as AssignableRole), t.saved)}>
          {ASSIGNABLE.map(r => <option key={r} value={r}>{t.roles[r]}</option>)}</select>
        <button type="button" disabled={busy} onClick={() => setRemoving(m)}>{t.remove}</button>
      </div> : <span className="role-pill">{t.roles[m.role]}</span>}
    </li>)}</ul>}
    {removing && <div className="card confirm" role="alertdialog" aria-label={t.confirm}>
      <p>{t.confirmRemove} <b dir="ltr">{removing.email}</b>?</p>
      <button className="danger" disabled={busy} onClick={() => void run(() => api.remove(removing.id), t.removed).then(() => setRemoving(null))}>{t.confirm}</button>
      <button type="button" disabled={busy} onClick={() => setRemoving(null)}>{t.cancel}</button>
    </div>}
  </section>
}
