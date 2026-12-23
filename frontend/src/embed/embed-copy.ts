export const embedCopy = {
  en: {
    close: 'Close chat', placeholder: 'Type your question…', send: 'Send', typing: 'Assistant is typing…',
    connecting: 'Connecting…', sources: 'Sources', page: 'page', notFound: 'Not found in the documents', staff: 'Support team', withStaff: 'With our team', checking: 'Checking your browser…', botCheck: 'We could not confirm this browser. Please try again.',
    you: 'You', assistant: 'Assistant', retry: 'Try again', newChat: 'New conversation',
    newChatConfirm: 'Start a new conversation? This one will close and will not come back.', newChatYes: 'Yes, start', cancel: 'Cancel',
    signIn: 'Sign in on this website to continue your conversation.',
    unavailable: 'Chat is not available on this website.', busy: 'The assistant is busy. Please try again in a minute.',
    failed: 'Something went wrong. Please try again.', ended: 'This conversation has ended.', offline: 'You appear to be offline.',
    verified: 'Signed in', limit: 'This conversation reached its message limit.', daily: 'The assistant reached its limit for today. Please try again tomorrow.', powered: 'Answers come from this website’s documents and may be imperfect.',
    feedback: 'Rate this answer', helpful: 'Helpful', notHelpful: 'Not helpful', feedbackWhy: 'What was wrong? (optional)',
    feedbackReasons: { wrong: 'Wrong information', not_answered: 'Did not answer my question', unclear: 'Not clear', other: 'Other' },
    feedbackComment: 'Tell us more (optional)', feedbackThanks: 'Thank you for your feedback.', feedbackFailed: 'Not saved. Please try again.',
  },
  ar: {
    close: 'إغلاق المحادثة', placeholder: 'اكتب سؤالك…', send: 'إرسال', typing: 'المساعد يكتب…',
    connecting: 'جارٍ الاتصال…', sources: 'المصادر', page: 'صفحة', notFound: 'غير موجود في المستندات', staff: 'فريق الدعم', withStaff: 'مع فريق الدعم', checking: 'جارٍ التحقق من المتصفح…', botCheck: 'لم نتمكن من التحقق من هذا المتصفح. حاول مرة أخرى.',
    you: 'أنت', assistant: 'المساعد', retry: 'حاول مرة أخرى', newChat: 'محادثة جديدة',
    newChatConfirm: 'هل تريد بدء محادثة جديدة؟ ستُغلق هذه المحادثة ولن تعود.', newChatYes: 'نعم، ابدأ', cancel: 'إلغاء',
    signIn: 'سجّل الدخول في الموقع لمتابعة محادثتك.',
    unavailable: 'المحادثة غير متاحة على هذا الموقع.', busy: 'المساعد مشغول. حاول مرة أخرى بعد دقيقة.',
    failed: 'حدث خطأ. حاول مرة أخرى.', ended: 'انتهت هذه المحادثة.', offline: 'يبدو أنك غير متصل بالإنترنت.',
    verified: 'تم تسجيل الدخول', limit: 'وصلت هذه المحادثة إلى الحد الأقصى للرسائل.', daily: 'وصل المساعد إلى حده اليومي. حاول مرة أخرى غدًا.', powered: 'الإجابات من مستندات هذا الموقع وقد لا تكون دقيقة دائمًا.',
    feedback: 'قيّم الإجابة', helpful: 'إجابة مفيدة', notHelpful: 'إجابة غير مفيدة', feedbackWhy: 'ما المشكلة؟ (اختياري)',
    feedbackReasons: { wrong: 'معلومة خاطئة', not_answered: 'لم يجب عن سؤالي', unclear: 'غير واضحة', other: 'سبب آخر' },
    feedbackComment: 'أخبرنا بالمزيد (اختياري)', feedbackThanks: 'شكرًا على رأيك.', feedbackFailed: 'لم يُحفظ التقييم. حاول مرة أخرى.',
  },
}
export type EmbedLabels = typeof embedCopy.en
