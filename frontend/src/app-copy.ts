import { inboxCopy } from './inbox-copy'
import { insightsCopy } from './insights-copy'
import { integrationCopy } from './integration-copy'
import { knowledgeCopy } from './knowledge-copy'
import { assistantCopy } from './assistant-copy'
import { questionsReportCopy } from './questions-report-copy'
import type { Locale } from './format'
import type { PageId } from './routes'

const pages = (locale: Locale, home: string, team: string, companies: string): Record<PageId, string> => ({ home, inbox: inboxCopy[locale].inbox,
  conversations: insightsCopy[locale].conversations, questions: questionsReportCopy[locale].title, knowledge: knowledgeCopy[locale].title,
  assistants: assistantCopy[locale].title, playground: assistantCopy[locale].playground, integrations: integrationCopy[locale].title,
  usage: insightsCopy[locale].usage, team, companies })

export const roleNames = {
  en: { OWNER: 'Owner', ADMIN: 'Admin', EDITOR: 'Editor', VIEWER: 'Viewer', AGENT: 'Support agent' },
  ar: { OWNER: 'المالك', ADMIN: 'مسؤول', EDITOR: 'محرر', VIEWER: 'مشاهد', AGENT: 'موظف دعم' },
}

export const appCopy = {
  en: {
    product: 'Sanad Connect', pages: pages('en', 'Home', 'Team', 'Companies'),
    eyebrow: 'KNOWLEDGE · CITATIONS · CLARITY', tagline: 'Answers your team can trust.', intro: 'Sanad Connect turns your documents into an AI assistant that answers in Arabic and English, and shows the source behind every answer.',
    signIn: 'Sign in', email: 'Email address', password: 'Password', welcome: 'Welcome back',
    credentials: 'Sign in with your Sanad Connect account.', toOpen: 'Sign in to open the page you asked for.',
    loading: 'Loading your workspace…', restoring: 'Restoring your session…',
    invalid: 'Check your email and password.', expired: 'Your session expired. Please sign in again.',
    unavailable: 'Unable to connect. Please try again.', limited: 'Too many requests. Please wait and try again.',
    denied: 'Access unavailable. Contact your administrator.', retry: 'Try again',
    organization: 'Organization', refresh: 'Refresh access', logout: 'Sign out',
    logoutFailed: 'Signed out on this device. Server sign-out could not be confirmed; the session may remain active until expiry.',
    empty: 'No organizations yet', emptyHint: 'Ask the owner of your organization for an invitation link.',
    session: 'You stay signed in on this browser until you sign out or the session expires (7 days).',
    footer: 'SANAD CONNECT · GROUNDED AI WORKSPACE', pillars: ['Grounded answers', 'Arabic & English', 'Every source cited'],
    choose: 'Choose your organization', chooseHint: 'Each organization has its own knowledge, assistants and conversations.',
    menu: 'Menu', closeMenu: 'Close the menu', skip: 'Skip to the page', trail: 'You are here',
    groups: { daily: 'Every day', assistant: 'Your assistant', manage: 'Connect and manage' },
    unknown: 'This page does not exist', unknownHint: 'The address may be mistyped, or what it showed is gone.', toHome: 'Go to the home page',
    outside: 'This organization is not in your account', outsideHint: 'Ask its owner for an invitation link. Or open one of yours:',
  },
  ar: {
    product: 'سَنَد كونكت', pages: pages('ar', 'الرئيسية', 'الفريق', 'الشركات'),
    eyebrow: 'معرفة · مصادر · وضوح', tagline: 'إجابات يثق بها فريقك.', intro: 'سَنَد كونكت يحوّل مستنداتك إلى مساعد ذكي يجيب بالعربية والإنجليزية، ويُظهر مصدر كل إجابة.',
    signIn: 'تسجيل الدخول', email: 'البريد الإلكتروني', password: 'كلمة المرور', welcome: 'أهلًا بعودتك',
    credentials: 'سجّل الدخول بحسابك في سَنَد كونكت.', toOpen: 'سجّل الدخول عشان تفتح الصفحة اللي طلبتها.',
    loading: 'جارٍ تحميل مساحة العمل…', restoring: 'جارٍ استعادة جلستك…',
    invalid: 'راجع البريد الإلكتروني وكلمة المرور.', expired: 'انتهت الجلسة. سجّل الدخول مرة أخرى.',
    unavailable: 'تعذّر الاتصال. حاول مرة أخرى.', limited: 'طلبات كثيرة. انتظر قليلًا وحاول مرة أخرى.',
    denied: 'الوصول غير متاح. تواصل مع المسؤول.', retry: 'إعادة المحاولة',
    organization: 'الشركة', refresh: 'تحديث الصلاحيات', logout: 'تسجيل الخروج',
    logoutFailed: 'تم الخروج على هذا الجهاز. تعذّر تأكيد الخروج من الخادم؛ قد تظل الجلسة نشطة حتى انتهاء صلاحيتها.',
    empty: 'لا توجد شركات بعد', emptyHint: 'اطلب من مالك الشركة رابط دعوة.',
    session: 'تظل مسجّل الدخول على هذا المتصفح حتى تسجّل الخروج أو تنتهي الجلسة (7 أيام).',
    footer: 'سَنَد كونكت · مساحة ذكاء اصطناعي موثّقة', pillars: ['إجابات من مستنداتك', 'عربي وإنجليزي', 'لكل إجابة مصدر'],
    choose: 'اختر شركتك', chooseHint: 'كل شركة ليها معرفتها ومساعديها ومحادثاتها.',
    menu: 'القائمة', closeMenu: 'اقفل القائمة', skip: 'روح لمحتوى الصفحة', trail: 'مكانك دلوقتي',
    groups: { daily: 'الشغل اليومي', assistant: 'المساعد', manage: 'الربط والإدارة' },
    unknown: 'الصفحة دي مش موجودة', unknownHint: 'ممكن الرابط مكتوب غلط، أو اللي كان فيه اتشال.', toHome: 'روح للصفحة الرئيسية',
    outside: 'الشركة دي مش في حسابك', outsideHint: 'اطلب من المالك رابط دعوة. أو افتح شركة من شركاتك:',
  },
}
export type AppLabels = typeof appCopy.en
