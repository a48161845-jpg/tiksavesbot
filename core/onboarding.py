"""
Онбординг новых пользователей: капча с животными, проверка профиля и опрос «откуда узнали о боте».

Порядок: первое сообщение -> капча (кнопки с животными) -> выбор языка -> приветствие и вопрос
«Откуда вы узнали о боте?» -> ОДНА запись «Новый пользователь» в журнал/канал со всеми деталями:
какая капча, с какой попытки, за сколько секунд, точность, откуда пришёл (параметр /start),
язык, и пометка «подозрительный», если профиль пустой.

Всё хранится в store.data: profiles, survey, captcha_stats, captcha_log.
"""
import asyncio
import os
import random
import secrets
import time
from typing import Any, Dict, List, Optional, Tuple

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from core.config import log
from core.storage import store

CAPTCHA_ENABLED = os.getenv("CAPTCHA_ENABLED", "1").strip() != "0"
MAX_ATTEMPTS = 3
CHALLENGE_TTL_SEC = 300
BLOCK_SEC = 600
LOG_FALLBACK_SEC = 90          # если язык так и не выбран — всё равно сообщаем о новом пользователе
LANGS = ("ru", "en", "uk", "kk", "uz", "ky")

# ---------------------------------------------------------------- животные
ANIMALS: Dict[str, Tuple[str, str]] = {   # ключ: (эмодзи, имена ru|en|uk|kk|uz|ky)
    "cat": ("🐱", "Кот|Cat|Кіт|Мысық|Mushuk|Мышык"),
    "dog": ("🐶", "Собака|Dog|Собака|Ит|It|Ит"),
    "panda": ("🐼", "Панда|Panda|Панда|Панда|Panda|Панда"),
    "fox": ("🦊", "Лиса|Fox|Лисиця|Түлкі|Tulki|Түлкү"),
    "frog": ("🐸", "Лягушка|Frog|Жаба|Бақа|Qurbaqa|Бака"),
    "monkey": ("🐵", "Обезьяна|Monkey|Мавпа|Маймыл|Maymun|Маймыл"),
    "penguin": ("🐧", "Пингвин|Penguin|Пінгвін|Пингвин|Pingvin|Пингвин"),
    "tiger": ("🐯", "Тигр|Tiger|Тигр|Жолбарыс|Yo‘lbars|Жолбарс"),
    "lion": ("🦁", "Лев|Lion|Лев|Арыстан|Sher|Арстан"),
    "rabbit": ("🐰", "Кролик|Rabbit|Кролик|Қоян|Quyon|Коён"),
    "koala": ("🐨", "Коала|Koala|Коала|Коала|Koala|Коала"),
    "cow": ("🐮", "Корова|Cow|Корова|Сиыр|Sigir|Уй"),
    "pig": ("🐷", "Свинья|Pig|Свиня|Шошқа|Cho‘chqa|Чочко"),
    "unicorn": ("🦄", "Единорог|Unicorn|Єдиноріг|Жалғыз мүйізді|Yakkashox|Жалгыз мүйүздүү"),
    "bear": ("🐻", "Медведь|Bear|Ведмідь|Аю|Ayiq|Аюу"),
    "chicken": ("🐔", "Курица|Chicken|Курка|Тауық|Tovuq|Тоок"),
}

TEXTS: Dict[str, Dict[str, str]] = {
    "again": {
        "ru": "✅ Проверка пройдена. Отправьте ссылку ещё раз.", "en": "✅ Check passed. Please send the link again.",
        "uk": "✅ Перевірку пройдено. Надішліть посилання ще раз.", "kk": "✅ Тексеру өтті. Сілтемені қайта жіберіңіз.",
        "uz": "✅ Tekshiruv o‘tdi. Havolani qayta yuboring.", "ky": "✅ Текшерүү өттү. Шилтемени кайра жөнөтүңүз."},
    "title": {
        "ru": "🛡 <b>Быстрая проверка, что вы не бот</b>", "en": "🛡 <b>Quick check that you are not a bot</b>",
        "uk": "🛡 <b>Швидка перевірка, що ви не бот</b>", "kk": "🛡 <b>Сіз бот емессіз бе — жылдам тексеру</b>",
        "uz": "🛡 <b>Bot emasligingizni tekshirish</b>", "ky": "🛡 <b>Бот эместигиңизди текшерүү</b>"},
    "animal_q": {
        "ru": "Нажмите на животное: <b>{name}</b>", "en": "Tap the animal: <b>{name}</b>",
        "uk": "Натисніть на тварину: <b>{name}</b>", "kk": "Жануарды басыңыз: <b>{name}</b>",
        "uz": "Hayvonni bosing: <b>{name}</b>", "ky": "Жаныбарды басыңыз: <b>{name}</b>"},
    "count_q": {
        "ru": "Сколько здесь {emoji}? Нажмите на число.", "en": "How many {emoji} are here? Tap the number.",
        "uk": "Скільки тут {emoji}? Натисніть на число.", "kk": "Мұнда неше {emoji} бар? Санды басыңыз.",
        "uz": "Bu yerda nechta {emoji} bor? Sonni bosing.", "ky": "Бул жерде канча {emoji} бар? Санды басыңыз."},
    "wrong": {
        "ru": "❌ Не то. Попробуйте ещё раз. Осталось попыток: {left}", "en": "❌ Not quite. Try again. Attempts left: {left}",
        "uk": "❌ Не те. Спробуйте ще раз. Залишилось спроб: {left}", "kk": "❌ Дұрыс емес. Қайталап көріңіз. Қалған талпыныс: {left}",
        "uz": "❌ Noto‘g‘ri. Qayta urinib ko‘ring. Qolgan urinish: {left}", "ky": "❌ Туура эмес. Кайра аракет кылыңыз. Калган аракет: {left}"},
    "blocked": {
        "ru": "⏳ Слишком много ошибок. Попробуйте снова через {min} мин.", "en": "⏳ Too many mistakes. Try again in {min} min.",
        "uk": "⏳ Забагато помилок. Спробуйте знову через {min} хв.", "kk": "⏳ Қате тым көп. {min} минуттан кейін қайталаңыз.",
        "uz": "⏳ Xatolar juda ko‘p. {min} daqiqadan keyin qayta urining.", "ky": "⏳ Ката өтө көп. {min} мүнөттөн кийин кайра аракет кылыңыз."},
    "ok": {
        "ru": "✅ Проверка пройдена!", "en": "✅ Check passed!", "uk": "✅ Перевірку пройдено!",
        "kk": "✅ Тексеру сәтті өтті!", "uz": "✅ Tekshiruv muvaffaqiyatli!", "ky": "✅ Текшерүү ийгиликтүү!"},
    "wait": {
        "ru": "Сначала пройдите проверку выше 👆", "en": "Please pass the check above first 👆",
        "uk": "Спершу пройдіть перевірку вище 👆", "kk": "Алдымен жоғарыдағы тексеруден өтіңіз 👆",
        "uz": "Avval yuqoridagi tekshiruvdan o‘ting 👆", "ky": "Адегенде жогорудагы текшерүүдөн өтүңүз 👆"},
}

SURVEY_OPTIONS: Tuple[Tuple[str, str, str], ...] = (   # ключ, эмодзи, названия ru|en|uk|kk|uz|ky
    ("tgc", "📢", "Telegram-канал|Telegram channel|Telegram-канал|Telegram арнасы|Telegram kanal|Telegram канал"),
    ("tgg", "👥", "Группа или чат|Group or chat|Група або чат|Топ немесе чат|Guruh yoki chat|Топ же чат"),
    ("friend", "🤝", "Знакомый, друг|A friend|Знайомий, друг|Таныс, дос|Tanish, do‘st|Тааныш, дос"),
    ("tiktok", "🎵", "TikTok|TikTok|TikTok|TikTok|TikTok|TikTok"),
    ("youtube", "▶️", "YouTube|YouTube|YouTube|YouTube|YouTube|YouTube"),
    ("instagram", "📸", "Instagram|Instagram|Instagram|Instagram|Instagram|Instagram"),
    ("search", "🔎", "Поиск в интернете|Web search|Пошук в інтернеті|Интернеттен іздеу|Internetdan qidiruv|Интернеттен издөө"),
    ("catalog", "🤖", "Каталог ботов|Bot catalog|Каталог ботів|Боттар каталогі|Botlar katalogi|Боттор каталогу"),
    ("ads", "📣", "Реклама|Advertising|Реклама|Жарнама|Reklama|Жарнама"),
    ("other", "✨", "Другое|Other|Інше|Басқа|Boshqa|Башка"),
)
SURVEY_TEXT = {
    "ru": "👋 <b>Откуда вы узнали о боте?</b>\nОдин тап поможет нам понять, где о нас рассказывают. Спасибо!",
    "en": "👋 <b>How did you find out about the bot?</b>\nOne tap helps us see where people hear about us. Thank you!",
    "uk": "👋 <b>Звідки ви дізналися про бота?</b>\nОдин тап допоможе нам зрозуміти, де про нас розповідають. Дякуємо!",
    "kk": "👋 <b>Бот туралы қайдан білдіңіз?</b>\nБір басу біз туралы қайда айтылатынын түсінуге көмектеседі. Рахмет!",
    "uz": "👋 <b>Bot haqida qayerdan bildingiz?</b>\nBitta bosish biz haqimizda qayerda aytilishini bilishga yordam beradi. Rahmat!",
    "ky": "👋 <b>Бот жөнүндө кайдан билдиңиз?</b>\nБир басуу биз тууралуу кайда айтылаарын билүүгө жардам берет. Рахмат!",
}
SURVEY_REQUIRED = os.getenv("SURVEY_REQUIRED", "1").strip() != "0"
SURVEY_REQUIRED_TEXT = {
    "ru": "🔒 <b>Чтобы продолжить, ответьте на один вопрос</b> — без этого бот не работает (кроме /support).\n\n",
    "en": "🔒 <b>To continue, please answer one question</b> — the bot is locked until then (except /support).\n\n",
    "uk": "🔒 <b>Щоб продовжити, дайте відповідь на одне запитання</b> — без цього бот не працює (крім /support).\n\n",
    "kk": "🔒 <b>Жалғастыру үшін бір сұраққа жауап беріңіз</b> — онсыз бот жұмыс істемейді (/support-тан басқа).\n\n",
    "uz": "🔒 <b>Davom etish uchun bitta savolga javob bering</b> — usiz bot ishlamaydi (/support bundan mustasno).\n\n",
    "ky": "🔒 <b>Улантуу үчүн бир суроого жооп бериңиз</b> — ансыз бот иштебейт (/support тышкары).\n\n",
}
SURVEY_UNLOCKED = {
    "ru": "🙌 Спасибо! Теперь бот доступен — отправьте ссылку на видео или фото.",
    "en": "🙌 Thank you! The bot is unlocked — send a link to a video or photo.",
    "uk": "🙌 Дякуємо! Бот знову доступний — надішліть посилання на відео або фото.",
    "kk": "🙌 Рахмет! Бот қолжетімді — бейне немесе фотоға сілтеме жіберіңіз.",
    "uz": "🙌 Rahmat! Bot ochildi — video yoki rasmga havola yuboring.",
    "ky": "🙌 Рахмат! Бот ачылды — видео же сүрөткө шилтеме жөнөтүңүз.",
}
SURVEY_THANKS = {
    "ru": "🙌 Спасибо за ответ!", "en": "🙌 Thanks for your answer!", "uk": "🙌 Дякуємо за відповідь!",
    "kk": "🙌 Жауабыңыз үшін рахмет!", "uz": "🙌 Javobingiz uchun rahmat!", "ky": "🙌 Жообуңуз үчүн рахмат!"}
SURVEY_LABELS_RU = {k: ru.split("|")[0] for k, _e, ru in SURVEY_OPTIONS}
SURVEY_EMOJI = {k: e for k, e, _ru in SURVEY_OPTIONS}

_PENDING: Dict[int, Dict[str, Any]] = {}
_BLOCKED: Dict[int, float] = {}


def _t(key: str, lang: str, **kw: Any) -> str:
    table = TEXTS[key]
    return table.get(lang, table["ru"]).format(**kw)


def lang_from_telegram(code: Optional[str]) -> str:
    c = (code or "").lower().split("-")[0]
    return c if c in LANGS else ("ru" if c in ("be", "") else "en")


def animal_name(key: str, lang: str) -> str:
    names = ANIMALS[key][1].split("|")
    return names[LANGS.index(lang)] if lang in LANGS else names[0]


# ---------------------------------------------------------------- капча
def new_challenge(lang: str, avoid: str = "") -> Dict[str, Any]:
    """Два вида: «нажми на животное» (6 эмодзи) и «сколько тут животных» (кнопки 1-6)."""
    kind = random.choice(("animal", "count"))
    keys = [k for k in ANIMALS if k != avoid]
    if kind == "animal":
        target = random.choice(keys)
        pool = random.sample([k for k in ANIMALS if k != target], 5) + [target]
        random.shuffle(pool)
        return {"kind": "animal", "target": target, "options": [ANIMALS[k][0] for k in pool],
                "correct": pool.index(target),
                "text": f"{_t('title', lang)}\n\n{_t('animal_q', lang, name=animal_name(target, lang))}"}
    target = random.choice(keys)
    n = random.randint(2, 5)
    others = random.sample([k for k in ANIMALS if k != target], random.randint(2, 4))
    seq = [target] * n + others
    random.shuffle(seq)
    line = " ".join(ANIMALS[k][0] for k in seq)
    return {"kind": "count", "target": target, "options": [str(i) for i in range(1, 7)], "correct": n - 1,
            "text": f"{_t('title', lang)}\n\n{line}\n\n{_t('count_q', lang, emoji=ANIMALS[target][0])}"}


def challenge_kb(cid: str, options: List[str]) -> InlineKeyboardMarkup:
    btns = [InlineKeyboardButton(text=o, callback_data=f"cap:{cid}:{i}") for i, o in enumerate(options)]
    return InlineKeyboardMarkup(inline_keyboard=[btns[:3], btns[3:]])


def start_payload(text: str) -> str:
    parts = (text or "").split(maxsplit=1)
    if parts and parts[0].split("@")[0].lower() == "/start" and len(parts) > 1:
        return parts[1].strip()[:64]
    return ""


def pending(uid: int) -> Optional[Dict[str, Any]]:
    st = _PENDING.get(uid)
    if st and time.time() - st["shown_at"] > CHALLENGE_TTL_SEC:
        _PENDING.pop(uid, None)
        return None
    return st


def blocked_left(uid: int) -> int:
    until = _BLOCKED.get(uid, 0)
    return max(0, int(until - time.time()))


def _bump(counter: str) -> None:
    cs = store.data.setdefault("captcha_stats", {})
    cs[counter] = int(cs.get(counter, 0)) + 1


def create_state(uid: int, lang: str, payload: str, tg_lang: str, existing: bool = False, reason: str = "") -> Dict[str, Any]:
    ch = new_challenge(lang)
    st = {"cid": secrets.token_hex(3), "lang": lang, "payload": payload, "tg_lang": tg_lang,
          "existing": existing, "reason": reason,
          "started": time.time(), "shown_at": time.time(), "attempts": 0, "kinds": [ch["kind"]], "ch": ch,
          "targets": [ch["target"]]}
    _PENDING[uid] = st
    _bump("shown")
    return st


def refresh(uid: int, st: Dict[str, Any]) -> Dict[str, Any]:
    ch = new_challenge(st["lang"], avoid=st["ch"]["target"])
    st.update(cid=secrets.token_hex(3), ch=ch, shown_at=time.time())
    st["kinds"].append(ch["kind"])
    st["targets"].append(ch["target"])
    return ch


def check_answer(uid: int, cid: str, idx: int) -> Tuple[str, Optional[Dict[str, Any]]]:
    """-> ('ok'|'wrong'|'blocked'|'expired', state). При ok состояние забирается из ожидания."""
    st = pending(uid)
    if not st or st["cid"] != cid:
        return "expired", st
    st["attempts"] += 1
    if idx == st["ch"]["correct"]:
        _PENDING.pop(uid, None)
        return "ok", st
    if st["attempts"] >= MAX_ATTEMPTS:
        _PENDING.pop(uid, None)
        _BLOCKED[uid] = time.time() + BLOCK_SEC
        _bump("blocked")
        _bump("failed")
        _remember_captcha(uid, False, st)
        return "blocked", st
    return "wrong", st


def _remember_captcha(uid: int, ok: bool, st: Dict[str, Any]) -> Dict[str, Any]:
    secs = round(time.time() - st["started"], 1)
    rec = {"ts": int(time.time()), "uid": uid, "ok": ok, "attempts": st["attempts"], "secs": secs,
           "kind": st["kinds"][-1], "kinds": st["kinds"], "accuracy": round(1 / st["attempts"] * 100) if ok and st["attempts"] else 0}
    lg = store.data.setdefault("captcha_log", [])
    lg.append(rec)
    del lg[:-3000]
    store._mark_dirty()
    return rec


# ---------------------------------------------------------------- профиль
def estimate_account_year(uid: int) -> int:
    """Грубая оценка года создания аккаунта по Telegram ID (точной даты Telegram не отдаёт)."""
    bands = ((100_000_000, 2014), (300_000_000, 2015), (500_000_000, 2016), (700_000_000, 2017),
             (1_000_000_000, 2018), (1_500_000_000, 2019), (2_000_000_000, 2020), (5_000_000_000, 2021),
             (5_500_000_000, 2022), (6_500_000_000, 2023), (7_000_000_000, 2024), (7_700_000_000, 2025))
    for limit, year in bands:
        if uid < limit:
            return year
    return 2026


async def inspect_profile(bot: Any, user: Any, st: Dict[str, Any], captcha: Dict[str, Any]) -> Dict[str, Any]:
    """Собирает сигналы и считает оценку подозрительности. Каждый запрос к Telegram — в try: сбой не критичен."""
    uid = user.id
    flags: Dict[str, Any] = {"username": bool(getattr(user, "username", None)),
                             "premium": bool(getattr(user, "is_premium", False)),
                             "photo": None, "bio": None, "gifts": None}
    try:
        photos = await bot.get_user_profile_photos(uid, limit=1)
        flags["photo"] = int(getattr(photos, "total_count", 0) or 0) > 0
    except Exception:
        pass
    try:
        chat = await bot.get_chat(uid)
        flags["bio"] = bool(getattr(chat, "bio", None))
    except Exception:
        pass
    try:
        gifts = await bot.get_user_gifts(uid, limit=1)
        flags["gifts"] = int(getattr(gifts, "total_count", 0) or 0) > 0
    except Exception:
        pass
    year = estimate_account_year(uid)
    name = f"{getattr(user, 'first_name', '') or ''} {getattr(user, 'last_name', '') or ''}".strip().lower()
    score, reasons = 0.0, []
    if flags["photo"] is False:
        score += 2; reasons.append("нет фото")
    if not flags["username"]:
        score += 1; reasons.append("нет username")
    if flags["bio"] is False:
        score += 1; reasons.append("пустое описание")
    if flags["gifts"] is False:
        score += 1; reasons.append("нет подарков")
    if not flags["premium"]:
        score += 0.5
    if year >= 2025:
        score += 1.5; reasons.append(f"аккаунт ~{year} г. (новый)")
    if not getattr(user, "language_code", None):
        score += 1; reasons.append("нет языка в профиле")
    if any(x in name for x in ("t.me", "http", ".com", ".ru", "@", "крипт", "заработ", "bonus")):
        score += 3; reasons.append("ссылка/реклама в имени")
    if captcha.get("attempts", 1) >= 3:
        score += 1; reasons.append("капча с последней попытки")
    if captcha.get("secs", 99) < 1.2:
        score += 2; reasons.append("капча решена подозрительно быстро")
    suspicious = score >= 5
    return {"flags": flags, "score": round(score, 1), "reasons": reasons, "suspicious": suspicious,
            "level": "high" if score >= 5 else ("mid" if score >= 3 else "low"), "year": year}


async def complete_captcha(bot: Any, user: Any, st: Dict[str, Any]) -> Dict[str, Any]:
    """Капча пройдена: регистрируем пользователя, сохраняем профиль/метрики. Событие в журнал — позже (finalize)."""
    uid = user.id
    _bump("passed")
    cap = _remember_captcha(uid, True, st)
    mark_verified(uid)
    insp = await inspect_profile(bot, user, st, cap)
    prof = {"captcha": cap, **insp, "source": st["payload"] or "", "lang_tg": st["tg_lang"], "ts": int(time.time()),
            "logged": False, "why": st.get("reason") or "подозрительный профиль"}
    store.data.setdefault("profiles", {})[str(uid)] = prof
    store.register(uid)
    store._mark_dirty()
    return prof


# ---------------------------------------------------------------- когда нужна капча
# Капча НЕ показывается всем подряд. Только если:
#   1) профиль новичка выглядит подозрительно (пустой, новый, имя-реклама…);
#   2) одну и ту же ссылку шлют сразу несколько аккаунтов (накрутка / бот-ферма);
#   3) аккаунт засыпает бота сообщениями (флуд).
# Прошедшие капчу не проверяются повторно 30 дней. Админы и Premium не проверяются.
SAME_LINK_USERS = int(os.getenv("CAPTCHA_SAME_LINK_USERS", "3"))
SAME_LINK_WINDOW_SEC = 90
FLOOD_MESSAGES, FLOOD_WINDOW_SEC = int(os.getenv("CAPTCHA_FLOOD_MESSAGES", "10")), 15
VERIFIED_DAYS = 30
CHALLENGE_HOURS = 1

_LINKS: Dict[str, Dict[int, float]] = {}
_RATE: Dict[int, List[float]] = {}
_CHALLENGE: Dict[int, float] = {}
_LAST_ALERT: Dict[str, float] = {}


def mark_verified(uid: int) -> None:
    store.data.setdefault("verified", {})[str(uid)] = int(time.time())
    _CHALLENGE.pop(uid, None)
    store._mark_dirty()


def verified_recently(uid: int) -> bool:
    ts = (store.data.get("verified", {}) or {}).get(str(uid))
    return bool(ts) and time.time() - int(ts) < VERIFIED_DAYS * 86400


def is_challenged(uid: int) -> bool:
    ts = _CHALLENGE.get(uid)
    if ts and time.time() - ts > CHALLENGE_HOURS * 3600:
        _CHALLENGE.pop(uid, None)
        return False
    return ts is not None


def _skip_checks(uid: int) -> bool:
    from core.helpers import is_admin
    return is_admin(uid) or verified_recently(uid) or store.is_premium(uid)


_LINK_RE = None


def link_keys(text: str) -> List[str]:
    """Нормализованные ссылки из сообщения (без параметров и хвостового слэша)."""
    import re
    global _LINK_RE
    if _LINK_RE is None:
        _LINK_RE = re.compile(r"(?:https?://)?(?:[\w-]+\.)+(?:tiktok|youtube|youtu|instagram|vk|vkvideo|pinterest|pin|twitter|x|rutube|reddit|redd)\.[a-z]{2,}/[^\s]*", re.I)
    return [m.group(0).lower().split("?")[0].split("#")[0].rstrip("/").replace("https://", "").replace("http://", "").replace("www.", "")
            for m in _LINK_RE.finditer(text or "")]


def note_activity(uid: int, text: str) -> Tuple[str, List[int], str]:
    """Учитывает сообщение. -> (причина или '', аккаунты, которым нужна капча, ссылка).
    Причины: 'same_link' (одну ссылку шлют сразу несколько аккаунтов), 'flood' (слишком частые сообщения)."""
    if _skip_checks(uid):
        return "", [], ""
    now = time.time()
    rate = [t for t in _RATE.get(uid, []) if now - t < FLOOD_WINDOW_SEC] + [now]
    _RATE[uid] = rate
    if len(_RATE) > 5000:
        _RATE.clear()
    if len(rate) >= FLOOD_MESSAGES:
        _CHALLENGE[uid] = now
        return "flood", [uid], ""
    for key in link_keys(text):
        seen = {u: t for u, t in _LINKS.get(key, {}).items() if now - t < SAME_LINK_WINDOW_SEC}
        seen[uid] = now
        _LINKS[key] = seen
        if len(_LINKS) > 3000:
            _LINKS.clear()
        group = [u for u in seen if not _skip_checks(u)]
        if len(group) >= SAME_LINK_USERS:
            for u in group:
                _CHALLENGE[u] = now
            return "same_link", group, key
    return "", [], ""


def should_alert(key: str) -> bool:
    """Не писать в журнал одно и то же чаще раза в 5 минут."""
    now = time.time()
    if now - _LAST_ALERT.get(key, 0) < 300:
        return False
    _LAST_ALERT[key] = now
    return True


async def screen_new_user(bot: Any, user: Any, payload: str) -> Dict[str, Any]:
    """Первое знакомство: профиль без капчи. suspicious=True -> дальше потребуется капча."""
    prof = await inspect_profile(bot, user, {}, {"attempts": 1, "secs": 99})
    prof.update({"captcha": None, "source": payload or "", "lang_tg": getattr(user, "language_code", "") or "",
                 "ts": int(time.time()), "logged": False})
    return prof


async def register_plain(bot: Any, user: Any, prof: Dict[str, Any]) -> None:
    """Обычный профиль: пускаем без капчи, но анкету сохраняем для статистики."""
    uid = user.id
    prof["why"] = "профиль в порядке — капча не нужна"
    store.data.setdefault("profiles", {})[str(uid)] = prof
    store.register(uid)
    store._mark_dirty()
    schedule_finalize(bot, uid)


def human_seconds(sec: float) -> str:
    return f"{sec:.1f} с" if sec < 60 else f"{int(sec // 60)} мин {int(sec % 60)} с"


async def finalize_new_user(bot: Any, uid: int, label: str = "") -> None:
    """Единственное событие «Новый пользователь». Вызывается при выборе языка или по таймеру-страховке."""
    from core.helpers import html_escape
    from core.logging_channel import format_user_for_log, log_event
    from i18n import get_lang, has_lang
    prof = (store.data.get("profiles", {}) or {}).get(str(uid))
    if prof is not None and prof.get("logged"):
        return
    if prof is not None:
        prof["logged"] = True
        prof["lang"] = get_lang(uid) if has_lang(uid) else ""
        store._mark_dirty()
    label = label or store.get_user_label(uid)
    lines = ["👋 Категория: <b>Новый пользователь</b>", f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>"]
    if prof:
        cap = prof.get("captcha") or {}
        kinds = {"animal": "найди животное", "count": "сколько животных"}
        if cap:
            lines.append(f"🛡 Капча: <b>{kinds.get(cap.get('kind'), cap.get('kind', '—'))} · попытка {cap.get('attempts', 1)} из {MAX_ATTEMPTS}"
                         f" · {human_seconds(float(cap.get('secs', 0)))} · точность {cap.get('accuracy', 0)}%</b>"
                         f" · причина: {html_escape(prof.get('why') or '—')}")
        else:
            lines.append("🛡 Капча: <b>не требовалась</b> (профиль обычный)")
        fl = prof.get("flags", {})
        mark = lambda v: "✅" if v else ("❌" if v is False else "❔")  # noqa: E731
        lines.append(f"🔎 Профиль: <b>фото {mark(fl.get('photo'))} · username {mark(fl.get('username'))} · описание {mark(fl.get('bio'))}"
                     f" · подарки {mark(fl.get('gifts'))} · Premium {mark(fl.get('premium'))} · аккаунт ~{prof.get('year')} г.</b>")
        if prof.get("suspicious"):
            lines.append(f"⚠️ Подозрительный аккаунт: <b>да (оценка {prof.get('score')}) — {html_escape(', '.join(prof.get('reasons', [])))}</b>")
        else:
            lines.append(f"🛡 Подозрительность: <b>нет (оценка {prof.get('score')})</b>")
        chosen = prof.get("lang") or "—"
        lines.append(f"🌍 Язык: <b>выбрал {chosen}</b> · в Telegram: <b>{html_escape(prof.get('lang_tg') or '—')}</b>")
        lines.append(f"📍 Откуда пришёл: <b>{html_escape(prof.get('source') or 'прямой заход (без метки)')}</b>")
    await log_event(bot, "user", lines)


def schedule_finalize(bot: Any, uid: int) -> None:
    async def _later() -> None:
        await asyncio.sleep(LOG_FALLBACK_SEC)
        try:
            await finalize_new_user(bot, uid)
        except Exception:  # noqa: BLE001
            log.exception("onboarding: fallback finalize failed")
    asyncio.create_task(_later())


# ---------------------------------------------------------------- опрос
def survey_kb(lang: str) -> InlineKeyboardMarkup:
    i = LANGS.index(lang) if lang in LANGS else 0
    btns = [InlineKeyboardButton(text=f"{e} {names.split('|')[i]}", callback_data=f"sv:{k}") for k, e, names in SURVEY_OPTIONS]
    rows = [btns[j:j + 2] for j in range(0, len(btns), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def has_answered(uid: int) -> bool:
    return str(uid) in (store.data.get("survey", {}) or {})


def save_answer(uid: int, key: str) -> bool:
    if key not in SURVEY_LABELS_RU or has_answered(uid):
        return False
    store.data.setdefault("survey", {})[str(uid)] = {"a": key, "ts": int(time.time())}
    store._mark_dirty()
    return True


async def send_survey(bot: Any, uid: int, lang: str) -> bool:
    try:
        await bot.send_message(uid, SURVEY_TEXT.get(lang, SURVEY_TEXT["ru"]), parse_mode="HTML", reply_markup=survey_kb(lang))
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- сводки для сайта
def survey_counts() -> List[Tuple[str, int]]:
    cnt: Dict[str, int] = {}
    for rec in (store.data.get("survey", {}) or {}).values():
        cnt[rec.get("a", "other")] = cnt.get(rec.get("a", "other"), 0) + 1
    return sorted(cnt.items(), key=lambda x: -x[1])


def captcha_summary() -> Dict[str, Any]:
    cs = store.data.get("captcha_stats", {}) or {}
    log_ = store.data.get("captcha_log", []) or []
    ok = [r for r in log_ if r.get("ok")]
    avg_secs = sum(r["secs"] for r in ok) / len(ok) if ok else 0
    first_try = sum(1 for r in ok if r.get("attempts") == 1)
    by_attempt: Dict[int, int] = {}
    for r in ok:
        by_attempt[r["attempts"]] = by_attempt.get(r["attempts"], 0) + 1
    by_kind: Dict[str, List[int]] = {}
    for r in log_:
        by_kind.setdefault(r.get("kind", "?"), []).append(1 if r.get("ok") else 0)
    return {"shown": int(cs.get("shown", 0)), "passed": int(cs.get("passed", 0)), "failed": int(cs.get("failed", 0)),
            "blocked": int(cs.get("blocked", 0)), "avg_secs": avg_secs,
            "first_try_pct": (first_try / len(ok) * 100) if ok else 0, "by_attempt": by_attempt,
            "by_kind": {k: (sum(v) / len(v) * 100 if v else 0, len(v)) for k, v in by_kind.items()}}
