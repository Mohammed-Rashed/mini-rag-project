/*
 * EXT-09.D (owner decision 2026-12-23): what lets the bubble continue its chat on the next page. It is kept in this
 * iframe's own sessionStorage: one browser tab, not readable by the customer's page, gone when the tab closes. The key
 * opens only this conversation, and the server stops accepting it after a day at most. When the browser blocks
 * storage, the chat ends with the page, as before.
 */
const RESUME_KEY = /^mr_wr_[A-Za-z0-9_-]{43}$/

/** A question still without an answer. Sent again with the same id, it returns its answer instead of asking twice. */
export type Pending = { id: string; text: string }
/** seen: sequence of the newest message this tab has shown, so that a later staff reply counts as unread. */
export type SavedChat = { key: string; seen: number; pending?: Pending }

export function chatStore(widgetId: string, parentOrigin: string, storage: () => Storage = () => window.sessionStorage) {
  const name = `sanad:${widgetId}:${parentOrigin}`
  const store = {
    read(): SavedChat | null {
      try {
        const value = JSON.parse(storage().getItem(name) ?? 'null')
        if (!value || !RESUME_KEY.test(value.key)) return null
        const { pending } = value
        return { key: value.key, seen: Number.isInteger(value.seen) && value.seen > 0 ? value.seen : 0,
          ...(typeof pending?.id === 'string' && typeof pending.text === 'string' ? { pending: { id: pending.id, text: pending.text } } : {}) }
      } catch { return null }
    },
    /** Remember a new conversation in place of the previous one. */
    start(key: unknown) {
      store.clear()
      if (typeof key === 'string' && RESUME_KEY.test(key)) store.write({ key, seen: 0 })
    },
    update(changes: Partial<Omit<SavedChat, 'key'>>) {
      const value = store.read()
      if (value) store.write({ ...value, ...changes })
    },
    write(value: SavedChat) {
      try { storage().setItem(name, JSON.stringify(value)) } catch { /* blocked or full: this page only */ }
    },
    clear() {
      try { storage().removeItem(name) } catch { /* nothing was stored */ }
    },
  }
  return store
}
export type ChatStore = ReturnType<typeof chatStore>
