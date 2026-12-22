import { expect, it } from 'vitest'
import { readFeedback } from './message-feedback'

it('reads a rating, accepts older servers and rejects malformed values', () => {
  expect(readFeedback(undefined)).toBeNull()
  expect(readFeedback(null)).toBeNull()
  expect(readFeedback({ rating: 'down', reason: 'wrong', comment: 'x', extra: 1 })).toEqual({ rating: 'down', reason: 'wrong', comment: 'x' })
  for (const bad of [{ rating: 'meh', reason: null, comment: null }, { rating: 'down', reason: 'rude', comment: null },
                     { rating: 'down', reason: null, comment: 'x'.repeat(301) }, { rating: 'up' }])
    expect(() => readFeedback(bad)).toThrow()
})
