/* Dates and numbers, written one way everywhere. Arabic keeps its month names and uses the digits of the text around it. */
export type Locale = 'en' | 'ar'
export const numberLang = { en: 'en-US', ar: 'ar-EG-u-nu-latn' }
const dateLang = { ...numberLang, en: 'en-GB' }

export const when = (value: string, locale: Locale) =>
  new Intl.DateTimeFormat(dateLang[locale], { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(value))
export const day = (value: string, locale: Locale) => new Intl.DateTimeFormat(dateLang[locale], { dateStyle: 'long' }).format(new Date(value))
export const number = (value: number, locale: Locale) => new Intl.NumberFormat(numberLang[locale]).format(value)
/** The name of a calendar day ("2026-12-23"), which has no time zone of its own. */
export const weekday = (date: string, locale: Locale) =>
  new Intl.DateTimeFormat(dateLang[locale], { weekday: 'short', timeZone: 'UTC' }).format(new Date(`${date}T00:00:00Z`))
