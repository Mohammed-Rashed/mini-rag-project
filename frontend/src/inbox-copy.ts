export const inboxCopy = {
  en: {
    inbox: 'Inbox', intro: 'Customer conversations that need a person. Claim one, reply, then return it to the assistant or close it.',
    waiting: 'Waiting', mine: 'With staff', empty: 'Nothing here right now.', choose: 'Choose a conversation.',
    claim: 'Take over', reply: 'Send reply', replyLabel: 'Your reply to the customer', resume: 'Return to assistant',
    close: 'Close conversation', release: 'Back to the queue', assign: 'Assigned to', nobody: 'Nobody', you: 'You',
    someone: 'Another team member', customer: 'Customer', assistant: 'Assistant', staff: 'Staff', visitor: 'Website visitor',
    reasons: { customer_request: 'Customer asked for a person', unanswered: 'Assistant could not answer', staff: 'Moved by staff',
      claimed: 'Taken over', released: 'Back in the queue', assigned: 'Assigned', unassigned: 'Unassigned' } as Record<string, string>,
    conflict: 'This conversation changed. It has been reloaded; please try again.', failed: 'Something went wrong. Please try again.',
    noReplies: 'Replies reach website chat and WhatsApp only. For API conversations, change the state here and answer through your own system.',
    loading: 'Loading…', back: 'Back', newWaiting: 'waiting',
  },
  ar: {
    inbox: 'صندوق المحادثات', intro: 'محادثات العملاء اللي محتاجة موظف. استلم المحادثة، رد على العميل، وبعدين رجّعها للمساعد أو اقفلها.',
    waiting: 'مستنية موظف', mine: 'مع الموظفين', empty: 'مفيش محادثات هنا دلوقتي.', choose: 'اختار محادثة.',
    claim: 'استلم المحادثة', reply: 'ابعت الرد', replyLabel: 'ردك على العميل', resume: 'رجّعها للمساعد',
    close: 'اقفل المحادثة', release: 'رجّعها للانتظار', assign: 'مسؤول عنها', nobody: 'محدش', you: 'إنت',
    someone: 'موظف تاني', customer: 'العميل', assistant: 'المساعد', staff: 'الموظف', visitor: 'زائر الموقع',
    reasons: { customer_request: 'العميل طلب يكلم موظف', unanswered: 'المساعد معرفش يرد', staff: 'اتحولت من موظف',
      claimed: 'موظف استلمها', released: 'رجعت للانتظار', assigned: 'اتعيّنت لموظف', unassigned: 'اتشال التعيين' } as Record<string, string>,
    conflict: 'المحادثة اتغيرت، وعملنا لها تحديث. جرّب تاني.', failed: 'حصلت مشكلة. جرّب تاني.',
    noReplies: 'الردود بتوصل لفقاعة الموقع وواتساب بس. في محادثات الـ API غيّر الحالة من هنا ورد من نظامك.',
    loading: 'جاري التحميل…', back: 'رجوع', newWaiting: 'مستنية',
  },
}
export type InboxLabels = typeof inboxCopy.en
