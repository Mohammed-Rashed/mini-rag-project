/*
 * postMessage protocol between the customer's page (loader) and the hosted iframe.
 * Iframe -> parent: SANAD_READY (target '*', carries nothing), then SANAD_THEME / SANAD_CLOSE
 * only to the verified parent origin. Parent -> iframe: SANAD_INIT, accepted once, only from
 * window.parent. The parent origin comes from the browser (event.origin), never the payload.
 * EXT-09.D, iframe -> parent: SANAD_STATE {waiting} (a person may still answer), SANAD_UNREAD (a staff
 * reply arrived) and SANAD_SIGNED_OUT (the saved chat is gone). They never carry the key or any text.
 */
export const PROTOCOL = 1
export type ParentMessage = { type: 'SANAD_INIT'; v: 1 }

type Incoming = { data: unknown; source: unknown; origin: string }

function plain(event: Incoming, parent: unknown, type: string): boolean {
  const data = event.data as { type: string; v: number }
  return event.source === parent && parent !== null && typeof data === 'object' && data !== null &&
    data.type === type && data.v === PROTOCOL && Object.keys(data).length === 2 &&
    /^https?:\/\/[^/?#\s]+$/.test(event.origin)
}

export const isInit = (event: Incoming, parent: unknown) => plain(event, parent, 'SANAD_INIT')

/** EXT-09.D: the customer signed out on an earlier page. Sent before INIT, so the old chat is never reopened. */
export const isEarlySignOut = (event: Incoming, parent: unknown) => plain(event, parent, 'SANAD_SIGN_OUT')

/**
 * EXT-09.C: identity messages. Iframe -> parent: SANAD_IDENTITY_REQUEST (to the verified origin only).
 * Parent -> iframe: SANAD_IDENTITY {assertion}, SANAD_NO_IDENTITY (nobody is signed in on this page) or
 * SANAD_SIGN_OUT, only from window.parent at that origin.
 */
export type IdentityMessage = { type: 'SANAD_IDENTITY'; v: 1; assertion: string } | { type: 'SANAD_NO_IDENTITY' | 'SANAD_SIGN_OUT'; v: 1 }

export function identityMessage(event: Incoming, parent: unknown, parentOrigin: string | null): IdentityMessage | null {
  const data = event.data as IdentityMessage
  if (event.source !== parent || parent === null || !parentOrigin || event.origin !== parentOrigin ||
      typeof data !== 'object' || data === null || data.v !== PROTOCOL) return null
  if ((data.type === 'SANAD_SIGN_OUT' || data.type === 'SANAD_NO_IDENTITY') && Object.keys(data).length === 2) return { type: data.type, v: 1 }
  if (data.type === 'SANAD_IDENTITY' && Object.keys(data).length === 3 && typeof data.assertion === 'string' &&
      data.assertion.length <= 4096) return { type: 'SANAD_IDENTITY', v: 1, assertion: data.assertion }
  return null
}

export function widgetIdFrom(search: string): string | null {
  const id = new URLSearchParams(search).get('widget')
  return id && /^w_[A-Za-z0-9_-]{2,80}$/.test(id) ? id : null
}
