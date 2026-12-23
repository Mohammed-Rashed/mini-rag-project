/* EXT-07.D: write or edit the answer to a customer's question, in the questions report and on the knowledge page. */
import { useId, useState } from 'react'
import { ApiError } from './session'
import type { AnswerText } from './knowledge-api'
import { writtenAnswerCopy } from './written-answer-copy'

const QUESTION_CHARS = 500, ANSWER_CHARS = 2000

function problem(error: unknown, t: typeof writtenAnswerCopy.en) {
  const status = error instanceof ApiError ? error.status : 0
  return status === 409 ? t.conflict : status === 404 ? t.gone : status === 403 ? t.denied : status === 422 ? t.invalid : t.uncertain
}

/** Keeps what was typed until it is saved, also when saving fails. */
export function AnswerForm({ label, initial, locale, busy, error, save, cancel }: { label: string; initial: AnswerText;
  locale: 'en' | 'ar'; busy: boolean; error: unknown; save: (text: AnswerText) => void; cancel: () => void }) {
  const t = writtenAnswerCopy[locale], id = useId()
  const [question, setQuestion] = useState(initial.question.slice(0, QUESTION_CHARS))
  const [answer, setAnswer] = useState(initial.answer)
  return <form className="answer-form" aria-label={label} onSubmit={event => { event.preventDefault(); save({ question, answer }) }}>
    <label htmlFor={`${id}q`}>{t.question}</label>
    <textarea id={`${id}q`} dir="auto" rows={2} required maxLength={QUESTION_CHARS} value={question} disabled={busy}
      onChange={e => setQuestion(e.target.value)} />
    <label htmlFor={`${id}a`}>{t.answer}</label>
    <textarea id={`${id}a`} dir="auto" rows={4} required maxLength={ANSWER_CHARS} value={answer} disabled={busy} autoFocus
      aria-describedby={`${id}h`} onChange={e => setAnswer(e.target.value)} />
    <p id={`${id}h`} className="muted small">{t.hint}</p>
    {error != null && <p role="alert" className="alert">{problem(error, t)}</p>}
    <div className="row-actions"><button className="primary" disabled={busy || !question.trim() || !answer.trim()}>{busy ? t.saving : t.save}</button>
      <button type="button" disabled={busy} onClick={cancel}>{t.cancel}</button></div>
  </form>
}
