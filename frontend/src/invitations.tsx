/* EXT-03.G/H: what the Team and Companies pages share: a link to send, and those whose link nobody used yet. */
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { CodeBlock } from './CodeBlock'
import { when } from './format'
import type { Locale } from './format'
import { integrationCopy } from './integration-copy'
import { invitePath } from './routes'
import { ApiError, StaleSession } from './session'
import type { Invited } from './team-api'
import { Confirm } from './ui'

const copy = {
  en: {
    link: 'Invitation link', sendTo: 'Send this link to', once: 'It works once, for 7 days, and is not shown again.', done: 'Done',
    waiting: 'Not joined yet', until: 'The link works until', expired: 'The link is out of date', renew: 'New link', renewHint: 'A new link stops the earlier one.',
    withdraw: 'Cancel invitation', withdrawn: 'Invitation cancelled. Its link no longer works.', confirmWithdraw: 'Cancel the invitation for',
    withdrawHint: 'The link you sent stops working.', keep: 'Keep it', closed: 'This invitation was already used or cancelled. The list is up to date now.',
    failed: 'Something went wrong. Please try again.',
  },
  ar: {
    link: 'رابط الدعوة', sendTo: 'ابعت الرابط ده لصاحب الإيميل', once: 'بيشتغل مرة واحدة ولمدة 7 أيام، ومش هيظهر تاني.', done: 'تمام',
    waiting: 'لسه منضموش', until: 'الرابط شغال لحد', expired: 'مدة الرابط خلصت', renew: 'رابط جديد', renewHint: 'الرابط الجديد بيوقف اللي قبله.',
    withdraw: 'إلغاء الدعوة', withdrawn: 'اتلغت الدعوة، ورابطها مبقاش شغال.', confirmWithdraw: 'تلغي دعوة',
    withdrawHint: 'الرابط اللي بعتّه هيبطل يشتغل.', keep: 'سيبها', closed: 'الدعوة دي اتستخدمت أو اتلغت قبل كده. القايمة اتحدّثت.',
    failed: 'حصلت مشكلة. جرّب تاني.',
  },
}
const focus = (element: HTMLElement | null) => element?.focus()
export const questionMark = { en: '?', ar: '؟' }

/** `rows` are those who are in, `invitations` those who are not yet. Both are read again after every action, and when
 *  somebody comes back to the page. `asking` is the row that waits for "are you sure?". */
export function useInvitations<Row, Sent extends Invited>(read: (signal: AbortSignal) => Promise<[Row[], Sent[]]>, locale: Locale, onFailure: (error: unknown) => void) {
  const t = copy[locale]
  const [rows, setRows] = useState<Row[] | null>(null)
  const [invitations, setInvitations] = useState<Sent[]>([])
  // The link lives only in the page's memory: leaving the page forgets it.
  const [made, setMade] = useState<{ id: string; email: string; link: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<{ text: string; error: boolean } | null>(null)
  const [asking, ask] = useState<string | null>(null)
  const [reading, setReading] = useState({ quiet: false })
  const failure = useRef(onFailure)
  failure.current = onFailure

  useEffect(() => {
    const controller = new AbortController()
    read(controller.signal).then(([people, invited]) => {
      if (!controller.signal.aborted) { setRows(people); setInvitations(invited) }
    }).catch(error => {
      if (controller.signal.aborted || error instanceof StaleSession) return
      if (!reading.quiet) { setRows([]); setNotice({ text: t.failed, error: true }) }
      failure.current(error)
    })
    return () => controller.abort()
  }, [read, reading])  // eslint-disable-line react-hooks/exhaustive-deps -- another language does not read the list again
  // Back from sending the link, or from anything else: somebody may have joined.
  useEffect(() => {
    const returned = () => setReading({ quiet: true })
    window.addEventListener('focus', returned)
    return () => window.removeEventListener('focus', returned)
  }, [])

  /** `messages` explain a refusal, by its code or its status. */
  async function run(action: () => Promise<unknown>, done?: string, messages: Record<string, string> = {}) {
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
      const known = error instanceof ApiError ? messages[error.code] ?? messages[error.status] : undefined
      setNotice({ text: known ?? t.failed, error: true })
      if (!known) onFailure(error)
      return false
    } finally { setBusy(false); setReading({ quiet }) }
  }

  const send = (make: () => Promise<Sent & { token: string }>, messages: Record<string, string>) => run(async () => {
    const { token, ...rest } = await make(), sent = rest as unknown as Sent
    setInvitations(list => [sent, ...list.filter(i => i.id !== sent.id)])
    setMade({ id: sent.id, email: sent.email, link: window.location.origin + invitePath(locale, token) })
  }, undefined, messages)

  const issued = made && invitations.some(i => i.id === made.id) ? made : null  // not once it is used or cancelled
  return { rows, invitations, issued, busy, notice, asking, ask, run, send, forget: () => setMade(null), clear: () => { setNotice(null); setMade(null) } }
}
type List<Sent extends Invited> = Omit<ReturnType<typeof useInvitations<unknown, Sent>>, 'rows'>

/** Shown once, right after it was made. `warning` is what somebody else could do with it. */
export function LinkToSend<Sent extends Invited>({ list: { issued, forget }, locale, warning }: { list: List<Sent>; locale: Locale; warning: string }) {
  const t = copy[locale]
  return issued && <section className="card secret-card" key={issued.link} aria-label={t.link} tabIndex={-1} ref={focus}>
    <h2>{t.sendTo} <bdi>{issued.email}</bdi></h2><p>{t.once} {warning}</p>
    <CodeBlock code={issued.link} label={t.link} t={integrationCopy[locale]} secret />
    <button type="button" onClick={forget}>{t.done}</button>
  </section>
}

export function Avatar({ of }: { of: string }) { return <span className="avatar" aria-hidden="true">{[...of][0]}</span> }

/** `children` say who or what each link is for. */
export function NotJoined<Sent extends Invited>({ list: { invitations, busy, asking, ask, run }, locale, letter, renew, cancel, children }: { list: List<Sent>; locale: Locale;
  letter: (i: Sent) => string; renew: (i: Sent) => void; cancel: (id: string) => Promise<void>; children: (i: Sent) => ReactNode }) {
  const t = copy[locale]
  return invitations.length > 0 && <>
    <div className="section-heading"><h2>{t.waiting}</h2><small className="muted">{t.renewHint}</small></div>
    <ul className="card team-list" aria-label={t.waiting}>{invitations.map(i => <li key={i.id} className="team-row">
      <Avatar of={letter(i)} />
      <div className="team-person">{children(i)}
        <small className="muted">{i.expired ? <span className="badge badge-off">{t.expired}</span> : `${t.until} ${when(i.expires_at, locale)}`}</small></div>
      <div className="row-actions">
        <button type="button" disabled={busy} onClick={() => renew(i)}>{t.renew}</button>
        <button type="button" disabled={busy} onClick={() => ask(i.id)}>{t.withdraw}</button></div>
      {asking === i.id && <Confirm title={<>{t.confirmWithdraw} <bdi>{i.email}</bdi>{questionMark[locale]}</>} hint={t.withdrawHint} yes={t.withdraw} no={t.keep} busy={busy}
        onYes={() => void run(() => cancel(i.id), t.withdrawn, { 404: t.closed }).then(() => ask(null))} onNo={() => ask(null)} />}
    </li>)}</ul></>
}
