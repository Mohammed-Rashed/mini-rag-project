import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ApiError, StaleSession } from './session'
import type { DashboardSession, Organization } from './session'
import type { Assistant } from './assistant-api'
import { useCollection, useMutation } from './data'
import { Confirm, Empty, Icon, Loading } from './ui'
import { WhatsAppApi } from './whatsapp-api'
import type { WhatsAppNumber } from './whatsapp-api'

const copy = {
  en: { title: 'WhatsApp numbers', intro: 'Each number answers customers with the assistant you choose. Add a number, then connect it by scanning the QR code.',
    risk: 'Evolution is an unofficial WhatsApp connection. Numbers may be banned. Use a dedicated test number, not your main business line.',
    accept: 'I understand and accept the unofficial connection risk', name: 'Number label', assistant: 'WhatsApp assistant',
    add: 'Add number', refresh: 'Refresh numbers', connect: 'Connect / reconnect', pause: 'Pause bot', remove: 'Delete number',
    confirm: 'Delete this number and its provider connection?', cancel: 'Cancel', scan: 'Scan using WhatsApp Linked devices. QR expires; reconnect for a fresh one.',
    close: 'Hide QR', empty: 'No numbers connected yet.', loading: 'Loading numbers…', error: 'Unable to complete this action. Refresh before retrying.',
    off: 'WhatsApp is not set up yet', disabled: 'Ask the operator to enable WhatsApp and set up its private service and credential key file.',
    pending_qr: 'Waiting for QR scan', connected: 'Connected', disconnected: 'Disconnected', paused: 'Bot paused', saved: 'Saved',
    uncertain: 'If adding fails, refresh the list: the number may have been saved. Reconnect it to finish setup.', noQr: 'QR is not ready. Try reconnecting shortly.' },
  ar: { title: 'أرقام واتساب', intro: 'كل رقم يرد على العملاء بالمساعد الذي تختاره. أضف الرقم ثم اربطه بمسح رمز QR.',
    risk: 'Evolution اتصال غير رسمي بواتساب وقد يتعرض الرقم للحظر. استخدم رقم اختبار مخصصًا، وليس رقم الشركة الرئيسي.',
    accept: 'أفهم وأقبل مخاطر الاتصال غير الرسمي', name: 'اسم الرقم', assistant: 'مساعد واتساب',
    add: 'إضافة رقم', refresh: 'تحديث الأرقام', connect: 'ربط / إعادة الربط', pause: 'إيقاف البوت', remove: 'حذف الرقم',
    confirm: 'حذف الرقم واتصاله لدى المزود؟', cancel: 'إلغاء', scan: 'امسح الرمز من الأجهزة المرتبطة في واتساب. الرمز مؤقت؛ أعد الربط للحصول على رمز جديد.',
    close: 'إخفاء الرمز', empty: 'لا توجد أرقام مرتبطة بعد.', loading: 'جارٍ تحميل الأرقام…', error: 'تعذّر إكمال العملية. حدّث القائمة قبل إعادة المحاولة.',
    off: 'واتساب لسه مش متفعّل', disabled: 'اطلب من المشغّل تفعيل واتساب وضبط خدمته الداخلية وملف مفتاح التشفير.',
    pending_qr: 'بانتظار مسح الرمز', connected: 'متصل', disconnected: 'غير متصل', paused: 'البوت متوقف', saved: 'تم الحفظ',
    uncertain: 'لو فشلت الإضافة حدّث القائمة؛ ربما تم حفظ الرقم. أعد ربطه لإكمال الإعداد.', noQr: 'الرمز غير جاهز. أعد محاولة الربط بعد قليل.' },
}
const noPolling = () => false

export function WhatsAppPanel({ session, organization, assistants, locale, onFailure }: {
  session: DashboardSession; organization: Organization; assistants: Assistant[]; locale: 'en' | 'ar'; onFailure: (error: unknown) => void
}) {
  const t = copy[locale]
  const api = useMemo(() => new WhatsAppApi(session, organization.id), [session, organization.id])
  const read = useCallback(async (signal: AbortSignal) => {
    const items = await api.list(signal)
    return { items, page: 1, page_size: items.length, total_pages: 1 }
  }, [api])
  // An optional, disabled channel must not turn the entire Integration page into an error.
  const report = useCallback((error: unknown) => {
    if (!(error instanceof ApiError) || error.status !== 503) onFailure(error)
  }, [onFailure])
  const list = useCollection(read, noPolling, report)
  const mutation = useMutation(report)
  const [name, setName] = useState(''), [assistant, setAssistant] = useState(''), [accepted, setAccepted] = useState(false)
  const [requestId, setRequestId] = useState(() => crypto.randomUUID())
  const [qr, setQr] = useState<{ id: string; image: string | null; until: number } | null>(null)
  const [confirm, setConfirm] = useState<string | null>(null)
  const latest = useRef(report); latest.current = report
  const busy = mutation.busy || list.loading
  const refresh = list.refresh
  // Poll only the selected connection while its short-lived QR is visible. Abort on unmount/org change.
  useEffect(() => {
    if (!qr) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const expiry = setTimeout(() => setQr(null), Math.max(0, qr.until - Date.now()))
    const poll = async () => {
      try {
        const row = await api.status(qr.id, controller.signal)
        if (controller.signal.aborted) return
        if (row.status === 'connected' || row.status === 'paused') { setQr(null); refresh(); return }
        timer = setTimeout(poll, 4000)
      } catch (error) {
        if (!controller.signal.aborted && !(error instanceof StaleSession)) { setQr(null); latest.current(error); refresh() }
      }
    }
    timer = setTimeout(poll, 4000)
    return () => { controller.abort(); clearTimeout(timer); clearTimeout(expiry) }
  }, [api, qr])
  function submit(event: FormEvent) {
    event.preventDefault()
    if (!accepted || !assistant) return
    void mutation.run(signal => api.create(requestId, name, assistant, signal), () => {
      setName(''); setAccepted(false); setRequestId(crypto.randomUUID()); list.refresh()
    }, t.saved)
  }
  function action(row: WhatsAppNumber, value: 'connect' | 'pause' | 'delete') {
    setQr(null)
    void mutation.run(signal => api.action(row, value, signal), result => {
      setConfirm(null); list.refresh()
      if (value === 'connect' && result?.number.status === 'pending_qr')
        setQr({ id: row.id, image: result.qr, until: Date.now() + 45000 })
    }, t.saved)
  }
  const problem = list.error || mutation.error
  if (list.error instanceof ApiError && list.error.code === 'whatsapp_disabled')  // nothing here can work until then
    return <section aria-label={t.title}><Empty icon="phone" title={t.off}><p>{t.disabled}</p></Empty></section>
  return <section aria-label={t.title}>
    <div className="section-heading"><h2>{t.title}</h2><button disabled={busy} onClick={() => {
      setQr(null)
      if (!list.data?.items.length) { list.refresh(); return }
      void mutation.run(signal => Promise.all(list.data!.items.map(row => api.status(row.id, signal))), () => list.refresh(), t.saved)
    }}><Icon name="refresh" size={16} />{t.refresh}</button></div>
    {list.loading && <Loading text={t.loading} />}
    {problem != null && <p role="alert" className="alert">{problem instanceof ApiError && ['whatsapp_disabled', 'credential_encryption_unavailable',
      'whatsapp_credentials_unavailable'].includes(problem.code) ? t.disabled : t.error}</p>}
    {mutation.notice && <p role="status" className="notice">{mutation.notice}</p>}
    <form className="card whatsapp-form" aria-label={t.add} onSubmit={submit}>
      <p className="muted">{t.intro}</p>
      <div className="settings-grid">
        <label>{t.name}<input value={name} required maxLength={80} disabled={busy} onChange={e => { setName(e.target.value); setRequestId(crypto.randomUUID()) }} /></label>
        <label>{t.assistant}<select value={assistant} required disabled={busy} onChange={e => { setAssistant(e.target.value); setRequestId(crypto.randomUUID()) }}>
          <option value="">—</option>{assistants.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}
        </select></label>
      </div>
      <p className="warning"><Icon name="alert" />{t.risk}</p>
      <label className="check"><input type="checkbox" checked={accepted} disabled={busy} onChange={e => setAccepted(e.target.checked)} /><span>{t.accept}</span></label>
      <button type="submit" className="primary" disabled={busy || !accepted || !assistant || !name.trim()}>{t.add}</button>
      <p className="muted small">{t.uncertain}</p>
    </form>
    {qr && <div className="card whatsapp-qr" role="group" aria-label="WhatsApp QR"><p>{t.scan}</p>
      {qr.image ? <img src={qr.image} alt="WhatsApp QR" width={240} height={240} /> : <p role="status">{t.noQr}</p>}
      <button onClick={() => setQr(null)}>{t.close}</button></div>}
    {list.data && (list.data.items.length ? <ul className="key-list">{list.data.items.map(row => <li className="card key-card" key={row.id}>
      <div className="key-main"><div><h3 dir="auto">{row.display_name}</h3><p className="muted">{assistants.find(a => a.id === row.assistant_id)?.name || row.assistant_id}</p></div>
        <span className={`badge ${row.status === 'connected' ? 'badge-on' : row.status === 'disconnected' ? 'badge-off' : 'badge-wait'}`}>{t[row.status]}</span></div>
      <div className="row-actions"><button disabled={busy} onClick={() => action(row, 'connect')}>{t.connect}</button>
        <button disabled={busy || row.status === 'paused'} onClick={() => action(row, 'pause')}>{t.pause}</button>
        <button className="danger" disabled={busy} onClick={() => { setQr(null); setConfirm(row.id) }}>{t.remove}</button></div>
      {confirm === row.id && <Confirm title={t.confirm} yes={t.remove} no={t.cancel} busy={busy} onYes={() => action(row, 'delete')} onNo={() => setConfirm(null)} />}
    </li>)}</ul> : <Empty icon="phone" title={t.empty} />)}
  </section>
}
