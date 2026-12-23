/* UX-01: every page has its own address, /app/<company>[/<page>[/<item>]]. */
import type { Locale } from './format'

export const SLUG = /^[a-z0-9]+(?:-[a-z0-9]+)*$/
const UUID = /^[\da-f]{8}-[\da-f]{4}-[\da-f]{4}-[\da-f]{4}-[\da-f]{12}$/i
export const integrationPages = ['widget', 'whatsapp', 'api', 'tools', 'verification'] as const
export type IntegrationPage = typeof integrationPages[number]

/** Each page, and what may follow it: nothing, the item that is open, or one of its sub-pages. */
const items = { home: null, inbox: UUID, conversations: UUID, questions: UUID, knowledge: UUID, assistants: UUID, playground: UUID,
  integrations: { test: (id: string) => (integrationPages as readonly string[]).includes(id) }, usage: null, team: null, companies: null }
export type PageId = keyof typeof items
export type Route = { slug: string; page: PageId; id?: string }

/** 'start' is the address without a company, 'invite' an invitation's; null is an address this dashboard does not have. */
export function parseRoute(path: string): Route | 'start' | 'invite' | null {
  if (['/', '/app', '/app/'].includes(path)) return 'start'
  if (path === '/invite') return 'invite'
  const [root, app, slug = '', page = 'home', id, ...rest] = path.replace(/\/$/, '').split('/')
  if (root || app !== 'app' || !SLUG.test(slug) || !Object.hasOwn(items, page) || rest.length) return null
  if (id !== undefined && !items[page as PageId]?.test(id)) return null
  return { slug, page: page as PageId, ...(id ? { id: id.toLowerCase() } : {}) }
}

export const routePath = (slug: string, page: PageId = 'home', id?: string) =>
  `/app/${slug}${page === 'home' ? '' : `/${page}`}${id ? `/${id}` : ''}`

/** EXT-03.G: an invitation link. Browsers send no server what follows the #, so its token stays out of logs and link previews. */
export const invitePath = (locale: Locale, token: string) => `/invite#${locale}.${token}`
export function parseInvite(hash: string) {
  const [, locale, token] = /^#(ar|en)\.([\w-]{43})$/.exec(hash) ?? []
  return token ? { locale: locale as Locale, token } : null
}
