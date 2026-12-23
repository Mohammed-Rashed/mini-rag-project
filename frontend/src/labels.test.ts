import { expect, it } from 'vitest'
import { customerId, documentBadge, documentState } from './labels'
import type { DocumentRecord } from './knowledge-api'

it('shows a WhatsApp customer by the phone number, and leaves every other ID as it is', () => {
  expect(customerId('201000000000@s.whatsapp.net')).toBe('\u2066+201000000000\u2069')
  for (const id of ['72635412345@lid', 'customer-42', '201000000000@s.whatsapp.net.evil', 'x201000000000@s.whatsapp.net']) expect(customerId(id)).toBe(id)
})

it('gives every document state one meaning for a person', () => {
  const state = (status: string, version_status: string, job_status: string | null) =>
    documentState({ status, version_status, job_status } as DocumentRecord)
  expect(state('QUEUED', 'QUEUED', 'QUEUED')).toBe('preparing')
  expect(state('QUEUED', 'PROCESSING', 'RETRY_WAIT')).toBe('preparing')
  expect(state('READY', 'READY', 'COMPLETED')).toBe('ready')
  expect(state('READY', 'QUEUED', 'QUEUED')).toBe('preparing')  // a new version of a ready document
  expect(state('QUEUED', 'FAILED', 'FAILED')).toBe('failed')
  expect(state('DELETING', 'READY', 'PROCESSING')).toBe('deleting')
  expect(state('DELETING', 'READY', 'FAILED')).toBe('failed')
  expect(state('DELETED', 'DELETED', 'COMPLETED')).toBe('deleted')
  expect(documentBadge[state('QUEUED', 'FAILED', 'FAILED')]).toBe('badge-off')
})
