/** Arabic counts change the noun: one, two, three to ten, and more. */
const waitingLine = (n: number) => n === 0 ? 'مفيش حد مستني رد من فريقك دلوقتي.' : n === 1 ? 'في محادثة واحدة مستنية رد من فريقك.'
  : n === 2 ? 'في محادثتين مستنيين رد من فريقك.' : n % 100 >= 3 && n % 100 <= 10 ? `في ${n} محادثات مستنية رد من فريقك.` : `في ${n} محادثة مستنية رد من فريقك.`

export const homeCopy = {
  en: {
    greeting: (hour: number) => hour < 12 ? 'Good morning' : hour < 17 ? 'Good afternoon' : 'Good evening',
    waitingLine: (n: number) => n === 0 ? 'Nobody is waiting for your team right now.' : n === 1 ? 'One conversation is waiting for your team.' : `${n} conversations are waiting for your team.`,
    editorLine: 'Add what your assistants should know, and check how they answer.', viewerLine: 'You can read this organization’s knowledge bases and assistants.',
    openInbox: 'Open the inbox', addFiles: 'Add files', tryIt: 'Try the assistant',
    setup: 'Get your assistant live', progress: (done: number, all: number) => `${done} of ${all} done`, done: 'Done', start: 'Start',
    steps: { files: ['Add your company’s files', 'Prices, policies, opening hours: the assistant answers from them.'],
      assistant: ['Create an assistant and publish it', 'Choose its knowledge, language and tone.'],
      tryIt: ['Try it yourself', 'Ask what your customers ask, and check the source of each answer.'],
      connect: ['Connect it to your customers', 'On your website, on WhatsApp, or from your own system.'] },
    attention: 'At a glance', waiting: 'Waiting for staff', mine: 'With me', overdue: 'Overdue', none: 'None is overdue',
    late: (n: number) => `${n} overdue`, asked: 'Customer questions', answered: (share: string) => `${share} answered`, days30: 'Last 30 days',
    unanswered: 'Without an answer', writeAnswers: 'Write the answers in the report', allAnswered: 'Every question got an answer',
    usage: 'Usage', ofLimit: (name: string) => `${name}, of this period’s limit`, noLimit: 'No limit is set',
    waitingNow: 'Waiting now', nobody: 'No conversation is waiting for staff.', seeAll: 'See all', activity: 'Requests in the last 7 days', details: 'Details',
    shortcuts: 'Where to start', knowledge: 'The files and answers your assistants use.', assistants: 'Language, tone and what each assistant knows.', playground: 'Ask an assistant and check its sources.',
  },
  ar: {
    greeting: (hour: number) => hour < 12 ? 'صباح الخير' : 'مساء الخير', waitingLine,
    editorLine: 'ضيف المعلومات اللي المساعد يرد منها، وجرّب إجاباته.', viewerLine: 'تقدر تشوف قواعد المعرفة والمساعدين بتوع الشركة.',
    openInbox: 'افتح صندوق المحادثات', addFiles: 'ضيف ملفات', tryIt: 'جرّب المساعد',
    setup: 'شغّل مساعدك', progress: (done: number, all: number) => `خلصت ${done} من ${all}`, done: 'خلصت', start: 'ابدأ',
    steps: { files: ['ارفع ملفات شركتك', 'الأسعار والسياسات والمواعيد: المساعد بيرد منها.'],
      assistant: ['اعمل مساعد وانشره', 'اختار معرفته ولغته وأسلوبه.'],
      tryIt: ['جرّبه بنفسك', 'اسأله زي ما العميل بيسأل، وراجع مصدر كل إجابة.'],
      connect: ['وصّله بعملائك', 'على موقعك أو واتساب أو من نظامك.'] },
    attention: 'نظرة سريعة', waiting: 'مستنية موظف', mine: 'معايا', overdue: 'متأخرة', none: 'مفيش محادثة متأخرة',
    late: (n: number) => `${n} متأخرة`, asked: 'أسئلة العملاء', answered: (share: string) => `اترد على ${share}`, days30: 'آخر 30 يوم',
    unanswered: 'ملهاش إجابة', writeAnswers: 'اكتب إجاباتها من التقرير', allAnswered: 'كل الأسئلة اترد عليها',
    usage: 'الاستهلاك', ofLimit: (name: string) => `${name}، من حد الفترة دي`, noLimit: 'مفيش حد متظبط',
    waitingNow: 'مستنية دلوقتي', nobody: 'مفيش محادثة مستنية موظف.', seeAll: 'شوف الكل', activity: 'الطلبات في آخر 7 أيام', details: 'التفاصيل',
    shortcuts: 'ابدأ منين', knowledge: 'الملفات والإجابات اللي المساعد بيستخدمها.', assistants: 'لغة كل مساعد وأسلوبه ومعرفته.', playground: 'اسأل المساعد وراجع مصادره.',
  },
}
