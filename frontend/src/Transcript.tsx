/* What was said in a conversation, oldest first: the customer on one side, the company (assistant or staff) on the other. */
import type { ComponentProps } from 'react'
import { when } from './format'
import type { Locale } from './format'
import { inboxCopy } from './inbox-copy'
import type { HistoryMessage } from './insights-api'
import { insightsCopy } from './insights-copy'
import { FeedbackView } from './message-feedback'
import { ToolEvidenceView } from './tool-evidence'

export function Transcript({ messages, locale, evidence = false, ...list }: ComponentProps<'ol'> & {
  messages: HistoryMessage[]; locale: Locale; /** What each answer was based on, for owners and admins. */ evidence?: boolean }) {
  const t = inboxCopy[locale]
  return <ol className="transcript" {...list}>{messages.map(m => <li key={m.id} className={`turn turn-${m.role}`}>
    <span className="turn-author">{m.role === 'user' ? t.customer : m.role === 'staff' ? t.staff : t.assistant}</span>
    <p dir="auto">{m.text}</p>
    {evidence && <ToolEvidenceView values={m.tool_results ?? []} arabic={locale === 'ar'} />}
    {evidence && m.status === 'FAILED' && m.role === 'assistant' && <span className="badge badge-off">{insightsCopy[locale].failedReply}</span>}
    {evidence && m.sources.length > 0 && <ul className="source-chips">{m.sources.map(s =>
      <li key={`${s.file_name}:${s.page}`}><bdi>{s.file_name}</bdi>{s.page ? ` · ${s.page}` : ''}</li>)}</ul>}
    <FeedbackView value={m.feedback} locale={locale} />
    <time dateTime={m.created_at}>{when(m.created_at, locale)}</time></li>)}</ol>
}
