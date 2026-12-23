import { describe, expect, it } from 'vitest'
import { invitePath, parseInvite, parseRoute, routePath } from './routes'
import type { PageId } from './routes'

const id = '00000000-0000-4000-8000-000000000001'
describe('page addresses', () => {
  it('gives every page and item one address that leads back to it', () => {
    const pages: [PageId, string?][] = [['home'], ['inbox'], ['inbox', id], ['conversations'], ['conversations', id], ['questions'], ['questions', id],
      ['knowledge'], ['knowledge', id], ['assistants'], ['assistants', id], ['playground'], ['playground', id],
      ['integrations'], ['integrations', 'widget'], ['integrations', 'verification'], ['usage'], ['team'], ['companies']]
    const paths = pages.map(([page, item]) => routePath('nour-store', page, item))
    expect(new Set(paths).size).toBe(pages.length)
    expect(paths.slice(0, 3)).toEqual(['/app/nour-store', '/app/nour-store/inbox', `/app/nour-store/inbox/${id}`])
    pages.forEach(([page, item], i) => expect(parseRoute(paths[i])).toEqual({ slug: 'nour-store', page, ...(item ? { id: item } : {}) }))
  })
  it('accepts a slash at the end and the address without a company', () => {
    expect(parseRoute('/app/acme/usage/')).toEqual({ slug: 'acme', page: 'usage' })
    for (const path of ['/', '/app', '/app/']) expect(parseRoute(path)).toBe('start')
  })
  it('reads an item in either case as the same item', () => {
    const mixed = 'ABCDEF00-0000-4000-8000-0000000000AB'
    expect(parseRoute(`/app/acme/inbox/${mixed}`)).toEqual({ slug: 'acme', page: 'inbox', id: mixed.toLowerCase() })
  })
  it('keeps the secret of an invitation link out of what is sent to a server', () => {
    const token = 'aB3-_'.padEnd(43, 'x'), link = new URL(invitePath('ar', token), 'https://sanad.test')
    expect([link.pathname, link.search]).toEqual(['/invite', ''])
    expect(parseRoute(link.pathname)).toBe('invite')
    expect(parseInvite(link.hash)).toEqual({ locale: 'ar', token })
    for (const hash of ['', '#', '#ar', '#ar.', `#fr.${token}`, `#${token}`, `#ar.${token.slice(1)}`, `#ar.${token}x`, `#ar.${token}\n`, `#ar.${token.slice(1)}/`])
      expect(parseInvite(hash), hash).toBeNull()
  })
  it('knows no other address', () => {
    for (const path of ['/index.html', '/login', '/invite/me', '/apps/acme', '/x/app/acme', '/app/Acme', '/app/acme-', '/app/a%20b', '/app/acme/nothing',
      '/app/acme/constructor', '/app/acme/toString', '/app/acme//', '/app//inbox', '//app/acme', '/app/acme/inbox/1', `/app/acme/usage/${id}`, `/app/acme/companies/${id}`,
      `/app/acme/inbox/${id}/more`, '/app/acme/integrations/other', `/app/acme/integrations/${id}`])
      expect(parseRoute(path), path).toBeNull()
  })
})
