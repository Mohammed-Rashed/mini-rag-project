import { expect, it } from 'vitest'
import { AlertTracker } from './staff-alerts'
import type { AlertKind } from './inbox-api'

const alert = (kind: AlertKind, conversation: string, version = 1) =>
  ({ key: `${kind}:${conversation}:${version}`, kind, conversation_id: conversation })

it('announces nothing old, each event once, and a changed event again', () => {
  const tracker = new AlertTracker()
  const old = alert('waiting', 'a'), added = alert('waiting', 'b')
  expect(tracker.next([old])).toEqual([])  // baseline
  expect(tracker.next([old, added])).toEqual([added])
  expect(tracker.next([old, added])).toEqual([])
  expect(tracker.next([])).toEqual([])
  expect(tracker.next([old])).toEqual([])  // briefly missing from a poll is not a new event
  expect(tracker.next([alert('waiting', 'a', 2)])).toEqual([alert('waiting', 'a', 2)])
})

it('announces the first event after an empty baseline and one alert per conversation', () => {
  const tracker = new AlertTracker()
  expect(tracker.next([])).toEqual([])
  expect(tracker.next([alert('waiting', 'a'), alert('overdue', 'a')])).toEqual([alert('waiting', 'a')])
  expect(tracker.next([alert('waiting', 'a'), alert('overdue', 'a')])).toEqual([])
})
