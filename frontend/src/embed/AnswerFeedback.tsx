/* EXT-07.A: 👍/👎 under one assistant answer. A 👎 is saved at once; its reason and comment are optional. */
import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import type { EmbedLabels } from './embed-copy'
import type { FeedbackReason, Rating } from './widget-client'

const REASONS: FeedbackReason[] = ['wrong', 'not_answered', 'unclear', 'other']

export function AnswerFeedback({ t, save, initial = null }: {
  t: EmbedLabels; save: (value: Rating) => Promise<void>; initial?: Rating['rating'] | null }) {
  const [rating, setRating] = useState<Rating['rating'] | null>(initial)
  const [asking, setAsking] = useState(false)
  const [reason, setReason] = useState<FeedbackReason | null>(null)
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  const form = useRef<HTMLFormElement>(null)

  useEffect(() => { if (asking) form.current?.scrollIntoView({ block: 'nearest' }) }, [asking])

  async function submit(value: Rating, more: boolean) {
    if (busy) return
    setBusy(true); setNote('')
    try {
      await save(value)
      setRating(value.rating); setAsking(more)
      if (value.rating === 'up') { setReason(null); setComment('') }
      if (!more) setNote(t.feedbackThanks)
    } catch { setNote(t.feedbackFailed) } finally { setBusy(false) }
  }
  function details(event: FormEvent) {
    event.preventDefault()
    void submit({ rating: 'down', ...(reason ? { reason } : {}), ...(comment.trim() ? { comment: comment.trim() } : {}) }, false)
  }

  return <div className="embed-feedback">
    <div role="group" aria-label={t.feedback}>
      <button type="button" aria-pressed={rating === 'up'} aria-label={t.helpful} title={t.helpful} disabled={busy}
        onClick={() => { if (rating !== 'up') void submit({ rating: 'up' }, false) }}><span aria-hidden="true">👍</span></button>
      <button type="button" aria-pressed={rating === 'down'} aria-label={t.notHelpful} title={t.notHelpful} disabled={busy}
        onClick={() => { if (rating === 'down') setAsking(true); else void submit({ rating: 'down' }, true) }}><span aria-hidden="true">👎</span></button>
      <span role="status">{note}</span>
    </div>
    {asking && <form ref={form} onSubmit={details}>
      <fieldset disabled={busy}><legend>{t.feedbackWhy}</legend>
        <div className="embed-reasons">{REASONS.map(id => <button key={id} type="button" aria-pressed={reason === id}
          onClick={() => setReason(reason === id ? null : id)}>{t.feedbackReasons[id]}</button>)}</div>
        <textarea rows={2} maxLength={300} dir="auto" aria-label={t.feedbackComment} placeholder={t.feedbackComment}
          value={comment} onChange={event => setComment(event.target.value)} />
        <button className="embed-feedback-send" disabled={!reason && !comment.trim()}>{t.send}</button>
      </fieldset></form>}
  </div>
}
