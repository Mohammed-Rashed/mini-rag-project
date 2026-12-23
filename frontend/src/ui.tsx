/* The dashboard's shared pieces: icons, the brand, the head of a page, and what shows while there is nothing to show. */
import { useCallback, useEffect, useId, useLayoutEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import type { Locale } from './format'
import { Link } from './router'

const paths = {
  home: 'M3.5 11 12 4l8.5 7M6 9.5V20h12V9.5M10 20v-5.5h4V20',
  inbox: 'M4 13.5h4l2 3h4l2-3h4M4 13.5 6.5 5h11l2.5 8.5V19H4z',
  chats: 'M4 5h11v8H8.5L5 16v-3H4zM18 9.5h2.5v8H19v3l-3.5-3H10v-1.5',
  question: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM9.6 9.3a2.5 2.5 0 1 1 3.5 2.6c-.8.4-1.1.9-1.1 1.8M12 16.6h.01',
  book: 'M5 5a2 2 0 0 1 2-2h12v18H7a2 2 0 0 1-2-2zM5 18.5A2 2 0 0 1 7 16.5h12M9 7.5h6',
  bot: 'M12 3v3M6 8h12a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2zM9 12.5h.01M15 12.5h.01M9.5 16h5',
  chat: 'M4 5h16v11.5h-8L7.5 20v-3.5H4zM8 9.5h8M8 12.5h5',
  plug: 'M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0zM12 17v4',
  chart: 'M4 4v16h16M8.5 16v-4M12.5 16V8M16.5 16v-6',
  team: 'M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20a6.5 6.5 0 0 1 13 0M16 4.3a3.5 3.5 0 0 1 0 6.4M18 13.8a6.5 6.5 0 0 1 3.5 6.2',
  globe: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c2.5 2.7 3.5 5.7 3.5 9s-1 6.3-3.5 9c-2.5-2.7-3.5-5.7-3.5-9s1-6.3 3.5-9z',
  logout: 'M15 4h3a2 2 0 0 1 2 2v12a2 2 0 0 1-2 2h-3M10 16l-4-4 4-4M6 12h10',
  refresh: 'M20 11a8 8 0 0 0-14.6-4.5L4 8M4 4v4h4M4 13a8 8 0 0 0 14.6 4.5L20 16M20 20v-4h-4',
  check: 'M5 12.5 10 17l9-10',
  lock: 'M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3',
  spark: 'M12 3.5 13.9 9.6 20 11.5l-6.1 1.9L12 19.5l-1.9-6.1L4 11.5l6.1-1.9zM19 3v3.5M17.3 4.7h3.4',
  doc: 'M7 3h7l4 4v14H7zM14 3v4h4M10 12h5M10 15.5h5',
  chevron: 'M9 6l6 6-6 6',
  arrow: 'M5 12h14M13 6l6 6-6 6',
  back: 'M19 12H5M11 6l-6 6 6 6',
  menu: 'M4 7h16M4 12h16M4 17h10',
  close: 'M6 6l12 12M18 6 6 18',
  plus: 'M12 5v14M5 12h14',
  upload: 'M12 16V5M7.5 9.5 12 5l4.5 4.5M5 19h14',
  bell: 'M6 16.5V11a6 6 0 0 1 12 0v5.5l1.5 1.5h-15zM10 21h4',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7.5V12l3 2',
  alert: 'M12 4 2.8 19.5h18.4zM12 10v4.5M12 17h.01',
  bubble: 'M5.5 4.5h13A1.5 1.5 0 0 1 20 6v9a1.5 1.5 0 0 1-1.5 1.5H13L8.5 20v-3.5h-3A1.5 1.5 0 0 1 4 15V6a1.5 1.5 0 0 1 1.5-1.5zM8.5 10.5h.01M12 10.5h.01M15.5 10.5h.01',
  phone: 'M4 20l1.3-4A8.3 8.3 0 1 1 8.4 19zM9 8.8c0 3.4 2.8 6.2 6.2 6.2l.8-1.8-2.1-1-1 .8a5.6 5.6 0 0 1-2-2l.8-1-1-2.1z',
  code: 'M8.5 7l-5 5 5 5M15.5 7l5 5-5 5M13.5 5l-3 14',
  tool: 'M14.5 6.5a4 4 0 0 1 5-1.2l-2.8 2.8.4 2.2 2.2.4 2.1-2.2a4 4 0 0 1-5.5 4.7L9 20.1a2 2 0 0 1-2.9-2.9l6.9-6.9a4 4 0 0 1 1.5-3.8z',
  shield: 'M12 3l7.5 3v5.5c0 4.6-3 8-7.5 9.5-4.5-1.5-7.5-4.9-7.5-9.5V6zM8.8 12l2.3 2.3 4.2-4.4',
  company: 'M4 20V6.5L12 4v16M12 9l8 2v9M3 20h18M7 9.5h2M7 13h2M7 16.5h2M15 14h2M15 17h2',
}
export type IconName = keyof typeof paths

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return <svg className={`icon icon-${name}`} width={size} height={size} viewBox="0 0 24 24" aria-hidden="true" focusable="false">
    <path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" /></svg>
}

/** Product name: "Connect" is lighter so "Sanad" stays the familiar part. Code names (SanadWidget, SANAD_API_KEY) stay unchanged. */
export function Wordmark({ locale }: { locale: Locale }) {
  return <span className="wordmark">{locale === 'ar' ? <>سَنَد <span className="wordmark-sub">كونكت</span></> : <>Sanad <span className="wordmark-sub">Connect</span></>}</span>
}

/** Mark: three linked nodes, a chain of sources (isnad) behind every answer. */
export function Logo({ size = 40 }: { size?: number }) {
  return <svg className="logo" width={size} height={size} viewBox="0 0 40 40" aria-hidden="true" focusable="false">
    <defs><linearGradient id="sanad-g" x1="0" y1="0" x2="40" y2="40" gradientUnits="userSpaceOnUse">
      <stop offset="0" stopColor="#34d399" /><stop offset=".55" stopColor="#22d3ee" /><stop offset="1" stopColor="#818cf8" /></linearGradient></defs>
    <rect width="40" height="40" rx="12" fill="url(#sanad-g)" />
    <path d="M11 26 L20 13 L29 26" fill="none" stroke="#06231d" strokeOpacity=".55" strokeWidth="2.6" strokeLinecap="round" strokeLinejoin="round" />
    <circle cx="11" cy="26" r="4" fill="#fff" /><circle cx="20" cy="13" r="4" fill="#fff" /><circle cx="29" cy="26" r="4" fill="#fff" />
  </svg>
}

/** Every page starts the same way: what it is, what it is for, and its main action. */
export function PageHead({ icon, title, intro, children }: { icon: IconName; title: ReactNode; intro?: ReactNode; children?: ReactNode }) {
  return <div className="page-head"><span className="page-icon"><Icon name={icon} size={22} /></span>
    <div className="page-title"><h1 dir="auto">{title}</h1>{intro && <p className="muted">{intro}</p>}</div>
    {children && <div className="page-actions">{children}</div>}</div>
}

export function BackLink({ to, children }: { to: string; children: ReactNode }) {
  return <Link className="back-link" to={to}><Icon name="back" size={16} />{children}</Link>
}

/** A whole card that opens a page. */
export function LinkCard({ to, icon, title, children }: { to: string; icon: IconName; title: ReactNode; children?: ReactNode }) {
  return <Link className="card link-card" to={to}><span className="page-icon"><Icon name={icon} size={22} /></span>
    <span className="link-card-text"><strong dir="auto">{title}</strong><span className="muted">{children}</span></span><Icon name="arrow" /></Link>
}

/** Settings most people leave alone. A wrong value inside opens it, so the browser can point at the field. */
export function More({ title, children }: { title: string; children: ReactNode }) {
  return <details className="more" onInvalidCapture={event => { event.currentTarget.open = true }}><summary>{title}</summary>{children}</details>
}

/** "Are you sure?", right where it was asked. The keyboard moves to it, which also brings it into view; Escape says no. */
export function Confirm({ title, hint, yes, no, busy, onYes, onNo }: { title: ReactNode; hint?: string; yes: string; no: string; busy: boolean;
  onYes: () => void; onNo: () => void }) {
  const id = useId(), box = useRef<HTMLDivElement>(null)
  useEffect(() => box.current?.focus(), [])
  return <div className="delete-confirm" role="group" aria-labelledby={id} tabIndex={-1} ref={box} onKeyDown={event => { if (event.key === 'Escape' && !busy) onNo() }}>
    <strong id={id}>{title}</strong>{hint && <p className="small">{hint}</p>}
    <div className="row-actions"><button type="button" className="danger" disabled={busy} onClick={onYes}>{yes}</button>
      <button type="button" disabled={busy} onClick={onNo}>{no}</button></div></div>
}

export function Loading({ text }: { text: string }) {
  return <div role="status" className="loading"><span className="visually-hidden">{text}</span><i /><i /><i /></div>
}

/** Keeps a chat at its newest message, unless the reader has scrolled up to an older one. */
export function useNewest<T extends HTMLElement>(...changes: unknown[]) {
  const list = useRef<T>(null), following = useRef(true)
  const follow = () => { if (list.current && following.current) list.current.scrollTop = list.current.scrollHeight }
  useLayoutEffect(follow, changes) // eslint-disable-line react-hooks/exhaustive-deps
  const ref = useCallback((element: T | null) => {
    list.current = element
    if (!element) return
    const resized = new ResizeObserver(follow)  // the window, the phone's keyboard, or a line more above it
    resized.observe(element)
    return () => { resized.disconnect(); list.current = null }
  }, [])  // eslint-disable-line react-hooks/exhaustive-deps -- it only reads the two refs
  return { ref, onScroll: () => { const at = list.current!; following.current = at.scrollHeight - at.scrollTop - at.clientHeight < 60 } }
}

/** Nothing to show, and what to do about it. `alone` when it is all there is on the page. */
export function Empty({ icon, title, alone, children }: { icon: IconName; title: string; alone?: boolean; children?: ReactNode }) {
  const Title = alone ? 'h1' : 'h2'
  return <div className="card empty"><span className="empty-icon"><Icon name={icon} size={24} /></span><Title>{title}</Title>{children}</div>
}
