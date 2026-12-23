/* UX-01: a small router on the browser's own History API. Addresses hold only the company, the page and the open item. */
import { useSyncExternalStore } from 'react'
import type { ComponentProps } from 'react'

const listeners = new Set<() => void>()
const changed = () => listeners.forEach(listener => listener())
function subscribe(listener: () => void) {
  if (!listeners.size) window.addEventListener('popstate', changed)
  listeners.add(listener)
  return () => { listeners.delete(listener); if (!listeners.size) window.removeEventListener('popstate', changed) }
}

/** The current address; the page follows it, also on back and forward. */
export const usePath = () => useSyncExternalStore(subscribe, () => window.location.pathname)
export const useHash = () => useSyncExternalStore(subscribe, () => window.location.hash)

/** `replace` corrects the current entry, so going back does not return to it. */
export function navigate(to: string, replace = false) {
  if (to === window.location.pathname) return
  window.history[replace ? 'replaceState' : 'pushState'](null, '', to)
  if (!replace) window.scrollTo(0, 0)
  changed()
}

/** A real link: a plain click stays in the page, and "open in a new tab" or "copy link" work as on any site. */
export function Link({ to, onClick, ...props }: Omit<ComponentProps<'a'>, 'href'> & { to: string }) {
  return <a {...props} href={to} onClick={event => {
    onClick?.(event)
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
    event.preventDefault()
    navigate(to)
  }} />
}
