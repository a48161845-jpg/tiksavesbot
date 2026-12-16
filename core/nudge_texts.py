"""
Тексты напоминаний после скачивания и шаблонов рассылок — на всех языках.

Формат — готовый HTML для Telegram. Структура у всех языков одинаковая (проверяет tests/test_nudges.py).
В напоминаниях есть подстановка {m} (во сколько раз Premium увеличивает лимиты) — её заполняет tr(..., m=...);
в шаблонах рассылок {m} подставляется сразу при загрузке модуля.
"""
from core.config import PREMIUM_LIMIT_MULT

LANGS = ("ru", "en", "uk", "kk", "uz", "ky")


def _d(ru, en, uk, kk, uz, ky):
    return dict(zip(LANGS, (ru, en, uk, kk, uz, ky)))


# ------------------------------------------------------------------ спокойные напоминания про поддержку проекта
DONATE_NUDGES = [
    _d(
        "Если TikSaves вам полезен, можно поддержать проект добровольным донатом. Любая сумма помогает оплачивать сервер и дальнейшую работу бота.\n\nДоступные способы: ⭐ Telegram Stars, 🏦 СБП или 💳 карта.",
        "If TikSaves is useful to you, you can support the project with a voluntary donation. Any amount helps cover server costs and ongoing development.\n\nAvailable methods: ⭐ Telegram Stars, 🏦 local bank transfer or 💳 card.",
        "Якщо TikSaves корисний для вас, проєкт можна підтримати добровільним донатом. Будь-яка сума допомагає оплачувати сервер і подальшу роботу бота.\n\nДоступні способи: ⭐ Telegram Stars, 🏦 СБП або 💳 картка.",
        "TikSaves сізге пайдалы болса, жобаны ерікті донатпен қолдауға болады. Кез келген сома сервер мен боттың әрі қарайғы жұмысын қаржыландыруға көмектеседі.\n\nҚолжетімді тәсілдер: ⭐ Telegram Stars, 🏦 СБП немесе 💳 карта.",
        "TikSaves sizga foydali boʻlsa, loyihani ixtiyoriy xayriya bilan qoʻllab-quvvatlashingiz mumkin. Har bir summa server va botning keyingi ishini moliyalashtirishga yordam beradi.\n\nUsullar: ⭐ Telegram Stars, 🏦 bank oʻtkazmasi yoki 💳 karta.",
        "TikSaves сизге пайдалуу болсо, долбоорду ыктыярдуу донат менен колдоо берсеңиз болот. Ар кандай сумма серверди жана боттун андан кийинки ишин каржылоого жардам берет.\n\nЖолдор: ⭐ Telegram Stars, 🏦 СБП же 💳 карта.",
    ),
    _d(
        "Поддержка проекта необязательна, но благодарна за помощь. Если хотите, откройте раздел доната и выберите удобный способ.",
        "Supporting the project is optional, but always appreciated. If you'd like to help, open the donation section and choose a convenient method.",
        "Підтримка проєкту необов’язкова, але ми вдячні за допомогу. Якщо хочете допомогти, відкрийте розділ донату та оберіть зручний спосіб.",
        "Жобаны қолдау міндетті емес, бірақ көмегіңіз үшін рақмет. Қалаған жағдайда донат бөлімін ашып, ыңғайлы тәсілді таңдаңыз.",
        "Loyihani qoʻllab-quvvatlash majburiy emas, ammo yordam uchun minnatdormiz. Xohlov boʻlsa, xayriya boʻlimini ochib, qulay usulni tanlang.",
        "Долбоорду колдоо милдеттүү эмес, бирок жардам үчүн рахмат. Каалаңызча донат бөлүмүн ачып, ыңгайлуу ыкманы тандаңыз.",
    ),
    _d(
        "TikSaves экономит время на скачиваниях. Если хотите выразить благодарность, доступен добровольный донат: ⭐ Stars, СБП или банковская карта.",
        "TikSaves saves time on downloads. If you'd like to say thank you, you can use a voluntary donation: ⭐ Stars, a local bank transfer or a card.",
        "TikSaves економить час під час завантажень. Якщо хочете подякувати, доступний добровільний донат: ⭐ Stars, СБП або банківська картка.",
        "TikSaves жүктеулер кезінде уақытты үнемдейді. Рахмет айтқыңыз келсе, ерікті донат қолжетімді: ⭐ Stars, СБП немесе банк картасы.",
        "TikSaves yuklashda vaqt tejaydi. Minnatdorchilik bildirishni xohlasangiz, ixtiyoriy xayriya mavjud: ⭐ Stars, bank oʻtkazmasi yoki karta.",
        "TikSaves жүктөөлөрдө убакыт үнөмдөйт. Рахмат айткыңыз келсе, ыктыярдуу донат бар: ⭐ Stars, СБП же банк карты.",
    ),
    _d(
        "Бот продолжит работу благодаря сообществу. Если хотите поддержать сервер и развитие, откройте /donate.",
        "The bot relies on community support to keep running. If you'd like to help with hosting and development, open /donate.",
        "Бот продовжує працювати завдяки спільноті. Якщо хочете підтримати сервер і розвиток, відкрийте /donate.",
        "Бот қауымдастықтың қолдауымен жұмысын жалғастырады. Сервер мен дамуды қолдағыңыз келсе, /donate бөлімін ашыңыз.",
        "Bot hamjamiyat koʻmagida ishlashni davom ettiradi. Server va rivojlanishni qoʻllab-quvvatlamoqchi boʻlsangiz, /donate boʻlimini oching.",
        "Бот коомчулуктун колдоосу менен иштөөдө. Серверди жана өнүгүүнү колдогуңуз келсе, /donate бөлүмүн ачыңыз.",
    ),
    _d(
        "TikSaves остаётся доступным без рекламы. Можно поддержать проект добровольным донатом — это помогает сохранить стабильную работу.",
        "TikSaves remains available without advertising. You can support the project with an optional donation to help maintain reliable operation.",
        "TikSaves залишаються доступними без реклами. Проєкт можна підтримати добровільним донатом — це допоможе зберегти стабільну роботу.",
        "TikSaves жарнамасыз жұмысын жалғастыруда. Жобаға ерікті донатпен қолдау көрсетіп, тұрақты жұмысты сақтауға көмектесе аласыз.",
        "TikSaves reklamasiz ishlashda davom etadi. Loyihani ixtiyoriy xayriya bilan qoʻllab-quvvatlab, barqaror ishini saqlab qolishga yordam berishingiz mumkin.",
        "TikSaves рекламасыз иштей берет. Долбоорду ыктыярдуу донат менен колдоп, туруктуу ишин сактап калууга жардам бере аласыз.",
    ),
    _d(
        "Спасибо за использование TikSaves. Поддержать проект можно через Telegram Stars, СБП или доступную карточную систему.",
        "Thank you for using TikSaves. You can support the project through Telegram Stars, a local bank transfer or a card.",
        "Дякуємо за використання TikSaves. Підтримати проєкт можна через Telegram Stars, СБП або доступну карткову систему.",
        "TikSaves-ті пайдаланғаныңыз үшін рақмет. Жобаны Telegram Stars, СБП немесе қолжетімді карта жүйесі арқылы қолдай аласыз.",
        "TikSaves-dan foydalanganingiz uchun rahmat. Loyihani Telegram Stars, bank oʻtkazmasi yoki mavjud karta tizimi orqali qoʻllab-quvvatlashingiz mumkin.",
        "TikSaves колдонуганыңыз үчүн рахмат. Долбоорду Telegram Stars, СБП же жеткиликтүү карта системасы аркылуу колдоно аласыз.",
    ),
]

# ------------------------------------------------------------------ промо Premium и напоминание про поддержку
PREMIUM_NUDGE = _d(
    "💎 <b>ХОЧЕШЬ БЕЗ ЭТИХ СООБЩЕНИЙ?</b> 💎\n\nБери <b>PREMIUM</b>: 🔕 никаких напоминаний, ⚡ лимиты ×{m}, 🛡 мягкий антифлуд и значок 💎 — всего за ⭐ Stars!\n\n👇 <b>ПОДРОБНЕЕ</b>",
    "💎 <b>WANT NO MORE OF THESE MESSAGES?</b> 💎\n\nGet <b>PREMIUM</b>: 🔕 no reminders, ⚡ limits ×{m}, 🛡 softer anti-flood and a 💎 badge — just for ⭐ Stars!\n\n👇 <b>LEARN MORE</b>",
    "💎 <b>ХОЧЕШ БЕЗ ЦИХ ПОВІДОМЛЕНЬ?</b> 💎\n\nБери <b>PREMIUM</b>: 🔕 жодних нагадувань, ⚡ ліміти ×{m}, 🛡 м’який антифлуд і значок 💎 — лише за ⭐ Stars!\n\n👇 <b>ДОКЛАДНІШЕ</b>",
    "💎 <b>БҰЛ ХАБАРЛАМАЛАРСЫЗ ҚАЛАЙСЫЗ БА?</b> 💎\n\n<b>PREMIUM</b> алыңыз: 🔕 еске салулар жоқ, ⚡ лимиттер ×{m}, 🛡 жұмсақ флудқа қарсы жүйе және 💎 белгісі — тек ⭐ Stars-қа!\n\n👇 <b>ТОЛЫҒЫРАҚ</b>",
    "💎 <b>BU XABARLARSIZ XOHLAYSIZMI?</b> 💎\n\n<b>PREMIUM</b> oling: 🔕 eslatmalarsiz, ⚡ limitlar ×{m}, 🛡 yumshoq antiflud va 💎 belgisi — faqat ⭐ Stars evaziga!\n\n👇 <b>BATAFSIL</b>",
    "💎 <b>БУЛ КАБАРЛАРСЫЗ КАЛАЙСЫЗБЫ?</b> 💎\n\n<b>PREMIUM</b> алыңыз: 🔕 эскертмелерсиз, ⚡ лимиттер ×{m}, 🛡 жумшак антифлуд жана 💎 белгиси — болгону ⭐ Stars үчүн!\n\n👇 <b>КЕҢИРИ</b>",
)

SUPPORT_NUDGE = _d(
    "📌 <b>НЕ ЗАБЫВАЙ!</b>\n\nЧто-то не работает или есть идея? Команда <b>/support</b> — и админ ответит прямо в чате. 🙌",
    "📌 <b>DON'T FORGET!</b>\n\nSomething broken or have an idea? The <b>/support</b> command — and the admin will reply right in the chat. 🙌",
    "📌 <b>НЕ ЗАБУВАЙ!</b>\n\nЩось не працює або є ідея? Команда <b>/support</b> — і адмін відповість прямо в чаті. 🙌",
    "📌 <b>ЕСТЕН ШЫҒАРМАҢЫЗ!</b>\n\nБір нәрсе жұмыс істемей ме немесе идеяңыз бар ма? <b>/support</b> командасы — әкімші чатта жауап береді. 🙌",
    "📌 <b>ESDAN CHIQARMANG!</b>\n\nNimadir ishlamayaptimi yoki gʻoyangiz bormi? <b>/support</b> buyrugʻi — administrator chatda javob beradi. 🙌",
    "📌 <b>УНУТПАҢЫЗ!</b>\n\nБир нерсе иштебей жатабы же идеяңыз барбы? <b>/support</b> буйругу — администратор чатта жооп берет. 🙌",
)

# ------------------------------------------------------------------ шаблоны рассылок для админ-меню
_DONATE_BROADCAST = _d(
    "Поддержите развитие TikSaves добровольным донатом.\n\nКоманда /donate позволяет выбрать Telegram Stars, СБП или доступный способ оплаты. Любая сумма помогает поддерживать сервер и безрекламную работу бота.\n\nСпасибо за использование сервиса.",
    "Support TikSaves development with an optional donation.\n\nUse /donate to choose Telegram Stars, a local bank transfer or another available payment method. Any amount helps maintain the server and an ad-free experience.\n\nThank you for using the service.",
    "Підтримайте розвиток TikSaves добровільним донатом.\n\nКоманда /donate дозволяє обрати Telegram Stars, СБП або інший доступний спосіб оплати. Будь-яка сума допомагає підтримувати сервер і безрекламну роботу бота.\n\nДякуємо за користування сервісом.",
    "TikSaves дамуын ерікті донатпен қолдаңыз.\n\n/donate командасы Telegram Stars, СБП немесе басқа қолжетімді төлем тәсілін таңдауға мүмкіндік береді. Кез келген сома сервер мен боттың жарнамасыз жұмысын сақтауға көмектеседі.\n\nҚызметті пайдаланғаныңыз үшін рақмет.",
    "TikSaves rivojlanishini ixtiyoriy xayriya bilan qoʻllab-quvvatlang.\n\n/donate buyrugʻi Telegram Stars, bank oʻtkazmasi yoki boshqa mavjud toʻlov usulini tanlash imkonini beradi. Har qanday summa server va botning reklamasiz ishlashini taʼminlashga yordam beradi.\n\nXizmatdan foydalanganingiz uchun rahmat.",
    "TikSaves өнүгүүсүн ыктыярдуу донат менен колдоңуз.\n\n/donate буйругу Telegram Stars, СБП же башка жеткиликтүү төлөм ыкмасын тандоо мүмкүнчүлүгүн берет. Ар кандай сумма серверди жана боттун рекламасыз ишин сактоого жардам берет.\n\nКызматты колдонуганыңыз үчүн рахмат.",
)

_PREMIUM_BROADCAST = _d(
    "💎 <b>ВСТРЕЧАЙТЕ: TIKSAVES PREMIUM!</b> 💎\n\n🔕 Никаких напоминаний о донате\n⚡ Лимиты ×{m}\n🛡 Мягкий антифлуд\n💎 Значок в /me\n\nОплата Telegram Stars прямо в боте: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
    "💎 <b>MEET TIKSAVES PREMIUM!</b> 💎\n\n🔕 No donation reminders\n⚡ Limits ×{m}\n🛡 Softer anti-flood\n💎 A badge in /me\n\nPay with Telegram Stars right in the bot: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
    "💎 <b>ЗУСТРІЧАЙТЕ: TIKSAVES PREMIUM!</b> 💎\n\n🔕 Жодних нагадувань про донат\n⚡ Ліміти ×{m}\n🛡 М’який антифлуд\n💎 Значок у /me\n\nОплата Telegram Stars прямо в боті: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
    "💎 <b>КЕЗДЕСІҢІЗ: TIKSAVES PREMIUM!</b> 💎\n\n🔕 Донат туралы еске салулар жоқ\n⚡ Лимиттер ×{m}\n🛡 Жұмсақ флудқа қарсы жүйе\n💎 /me ішінде белгі\n\nТөлем Telegram Stars арқылы тікелей ботта: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
    "💎 <b>TANISHING: TIKSAVES PREMIUM!</b> 💎\n\n🔕 Xayriya haqida eslatmalarsiz\n⚡ Limitlar ×{m}\n🛡 Yumshoq antiflud\n💎 /me da belgi\n\nToʻlov Telegram Stars orqali bevosita botda: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
    "💎 <b>ТАНЫШЫҢЫЗ: TIKSAVES PREMIUM!</b> 💎\n\n🔕 Донат жөнүндө эскертмелерсиз\n⚡ Лимиттер ×{m}\n🛡 Жумшак антифлуд\n💎 /me ичинде белги\n\nТөлөм Telegram Stars аркылуу түз ботто: <b>/donate</b> → <b>💎 Premium</b>. 🚀",
)


def _fill(d: dict) -> dict:
    return {lg: t.replace("{m}", str(PREMIUM_LIMIT_MULT)) for lg, t in d.items()}


# id -> (подпись кнопки в админ-меню, тексты по языкам)
BROADCAST_PRESETS = {
    "donate": ("💛 Поддержка проекта", _fill(_DONATE_BROADCAST)),
    "premium": ("💎 Premium", _fill(_PREMIUM_BROADCAST)),
}

# Все тексты, которым нужны переводы: [{ru, en, uk, kk, uz, ky}, ...]
ALL_TRANSLATED = [*DONATE_NUDGES, PREMIUM_NUDGE, SUPPORT_NUDGE, *(v[1] for v in BROADCAST_PRESETS.values())]
