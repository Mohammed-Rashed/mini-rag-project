/* EXT-07.A: a website visitor's rating of one answer, as staff see it in history and the inbox. */
import { ApiError } from './session'

const REASONS = ['wrong', 'not_answered', 'unclear', 'other'] as const
export type Feedback = { rating: 'up' | 'down'; reason: (typeof REASONS)[number] | null; comment: string | null }

export function readFeedback(value: unknown): Feedback | null {
  if (value === undefined || value === null) return null
  const f = value as Feedback
  if (!['up', 'down'].includes(f.rating) || !(f.reason === null || REASONS.includes(f.reason)) ||
      !(f.comment === null || (typeof f.comment === 'string' && f.comment.length <= 300))) throw new ApiError(502)
  return { rating: f.rating, reason: f.reason, comment: f.comment }
}

const copy = {
  en: { up: 'Customer found this helpful', down: 'Customer did not find this helpful',
    reasons: { wrong: 'Wrong information', not_answered: 'Did not answer the question', unclear: 'Not clear', other: 'Other' } },
  ar: { up: 'الإجابة عجبت العميل', down: 'الإجابة معجبتش العميل',
    reasons: { wrong: 'معلومة غلط', not_answered: 'مردّش على السؤال', unclear: 'مش واضحة', other: 'سبب تاني' } },
}

export const feedbackReasons = { en: copy.en.reasons, ar: copy.ar.reasons }

export function FeedbackView({ value, locale }: { value: Feedback | null | undefined; locale: 'en' | 'ar' }) {
  if (!value) return null
  const t = copy[locale]
  return <div className={`feedback-note feedback-${value.rating}`}>
    <span><span aria-hidden="true">{value.rating === 'up' ? '👍' : '👎'}</span> {t[value.rating]}
      {value.reason && <> · {t.reasons[value.reason]}</>}</span>
    {value.comment && <q dir="auto">{value.comment}</q>}
  </div>
}
