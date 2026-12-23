import type { Page } from '@playwright/test'

/** Opens a page by its own link (UX-01) and signs in there. */
export async function signIn(page: Page, path: string, email = 'owner@example.test') {
  await page.goto(path)
  await page.getByLabel('Email address').fill(email)
  await page.getByLabel('Password', { exact: true }).fill('synthetic-password')
  await page.getByRole('button', { name: 'Sign in', exact: true }).click()
}
