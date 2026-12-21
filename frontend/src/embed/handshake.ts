/*
 * postMessage protocol between the customer's page (loader) and the hosted iframe.
 * Iframe -> parent: SANAD_READY (target '*', carries nothing), then SANAD_THEME / SANAD_CLOSE
 * only to the verified parent origin. Parent -> iframe: SANAD_INIT, accepted once, only from
 * window.parent. The parent origin comes from the browser (event.origin), never the payload.
 */
export const PROTOCOL = 1
export type ParentMessage = { type: 'SANAD_INIT'; v: 1 }

export function isInit(event: { data: unknown; source: unknown; origin: string }, parent: unknown): boolean {
  const data = event.data as ParentMessage
  return event.source === parent && parent !== null && typeof data === 'object' && data !== null &&
    data.type === 'SANAD_INIT' && data.v === PROTOCOL && Object.keys(data).length === 2 &&
    /^https?:\/\/[^/?#\s]+$/.test(event.origin)
}

/**
 * EXT-09.C: identity messages. Iframe -> parent: SANAD_IDENTITY_REQUEST (to the verified origin only).
 * Parent -> iframe: SANAD_IDENTITY {assertion} or SANAD_SIGN_OUT, only from window.parent at that origin.
 */
export type IdentityMessage = { type: 'SANAD_IDENTITY'; v: 1; assertion: string } | { type: 'SANAD_SIGN_OUT'; v: 1 }

export function identityMessage(event: { data: unknown; source: unknown; origin: string }, parent: unknown,
                                parentOrigin: string | null): IdentityMessage | null {
  const data = event.data as IdentityMessage
  if (event.source !== parent || parent === null || !parentOrigin || event.origin !== parentOrigin ||
      typeof data !== 'object' || data === null || data.v !== PROTOCOL) return null
  if (data.type === 'SANAD_SIGN_OUT' && Object.keys(data).length === 2) return { type: 'SANAD_SIGN_OUT', v: 1 }
  if (data.type === 'SANAD_IDENTITY' && Object.keys(data).length === 3 && typeof data.assertion === 'string' &&
      data.assertion.length <= 4096) return { type: 'SANAD_IDENTITY', v: 1, assertion: data.assertion }
  return null
}

export function widgetIdFrom(search: string): string | null {
  const id = new URLSearchParams(search).get('widget')
  return id && /^w_[A-Za-z0-9_-]{2,80}$/.test(id) ? id : null
}
