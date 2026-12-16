"""Капча на входе (животные), анти-спам проверка профиля и опрос «откуда узнали о боте»."""
import contextlib
import math
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware, F
from aiogram.types import CallbackQuery, Message

from core import onboarding as ob
from core.globals_state import dp
from core.helpers import is_admin
from core.user_label import resolve_user_label
from core.storage import store
from ui.keyboards import START_TEXT
from i18n import get_lang, has_lang, tr


def _exempt_admin(uid: int) -> bool:
    """Админы обходят капчу и опрос — кроме режима теста (включается на сайте в «Аудитории»)."""
    return is_admin(uid) and not store.data.get("test_mode_admins")


def _kb_of(st: Dict[str, Any]):
    return ob.challenge_kb(st["cid"], st["ch"]["options"])


async def _send_challenge(message: Message, st: Dict[str, Any], prefix: str = "") -> None:
    await message.answer(prefix + st["ch"]["text"], parse_mode="HTML", reply_markup=_kb_of(st))


class CaptchaMiddleware(BaseMiddleware):
    """Пока новичок не прошёл проверку, остальные хендлеры бота ему недоступны."""

    async def __call__(self, handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]], event: Any, data: Dict[str, Any]) -> Any:
        if not ob.CAPTCHA_ENABLED:
            return await handler(event, data)
        user = getattr(event, "from_user", None)
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        chat = getattr(msg, "chat", None)
        if (not user or user.is_bot or (chat is not None and chat.type != "private")
                or _exempt_admin(user.id) or store.user_exists(user.id)):
            return await handler(event, data)
        lang = ob.lang_from_telegram(user.language_code)
        if isinstance(event, CallbackQuery):
            if (event.data or "").startswith("cap:"):
                return await handler(event, data)
            with contextlib.suppress(Exception):
                await event.answer(ob.TEXTS["wait"].get(lang, ob.TEXTS["wait"]["ru"]), show_alert=False)
            return None
        return await self._on_message(event, lang)

    async def _on_message(self, message: Message, lang: str) -> None:
        uid = message.from_user.id
        left = ob.blocked_left(uid)
        if left:
            await message.answer(ob.TEXTS["blocked"].get(lang, ob.TEXTS["blocked"]["ru"]).format(min=max(1, math.ceil(left / 60))))
            return
        payload = ob.start_payload(message.text or "")
        st = ob.pending(uid)
        if st is None:
            st = ob.create_state(uid, lang, payload, message.from_user.language_code or "")
        elif payload and not st["payload"]:
            st["payload"] = payload
        await _send_challenge(message, st)


_LAST_PROMPT: Dict[int, float] = {}
_ALLOWED_CALLBACKS = ("sv:", "cap:", "lang:", "support:")


def _survey_locked(user: Any) -> bool:
    """Зарегистрирован, но ещё не ответил на опрос (админы и забаненные — вне замка)."""
    return (ob.SURVEY_REQUIRED and not user.is_bot and not _exempt_admin(user.id) and store.user_exists(user.id)
            and not ob.has_answered(user.id) and not store.get_ban(user.id))


class SurveyGateMiddleware(BaseMiddleware):
    """Опрос обязателен: пока не ответил — бот недоступен, кроме /support (и самой заявки в поддержку)."""

    async def __call__(self, handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]], event: Any, data: Dict[str, Any]) -> Any:
        user = getattr(event, "from_user", None)
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        chat = getattr(msg, "chat", None)
        if not user or (chat is not None and chat.type != "private") or not _survey_locked(user):
            return await handler(event, data)
        if isinstance(event, CallbackQuery):
            if (event.data or "").startswith(_ALLOWED_CALLBACKS):
                return await handler(event, data)
            with contextlib.suppress(Exception):
                await event.answer("🔒", show_alert=False)
            await self._prompt(event.bot, user.id, event.message)
            return None
        text = (event.text or "").strip()
        if getattr(event, "successful_payment", None) or text.split("@")[0].split(" ")[0].lower() == "/support":
            return await handler(event, data)
        from ui.support_state import waiting_support_message
        if user.id in waiting_support_message:   # человек уже пишет заявку в поддержку — не мешаем
            return await handler(event, data)
        await self._prompt(event.bot, user.id, event)
        return None

    async def _prompt(self, bot: Any, uid: int, anchor: Any) -> None:
        import time
        if time.time() - _LAST_PROMPT.get(uid, 0) < 8:   # не заваливаем повторами при спаме
            return
        _LAST_PROMPT[uid] = time.time()
        lang = get_lang(uid)
        with contextlib.suppress(Exception):
            await bot.send_message(uid, ob.SURVEY_REQUIRED_TEXT.get(lang, ob.SURVEY_REQUIRED_TEXT["ru"])
                                   + ob.SURVEY_TEXT.get(lang, ob.SURVEY_TEXT["ru"]), parse_mode="HTML", reply_markup=ob.survey_kb(lang))


dp.message.outer_middleware(CaptchaMiddleware())
dp.callback_query.outer_middleware(CaptchaMiddleware())
dp.message.outer_middleware(SurveyGateMiddleware())
dp.callback_query.outer_middleware(SurveyGateMiddleware())


@dp.callback_query(F.data.startswith("cap:"))
async def captcha_cb(call: CallbackQuery) -> None:
    parts = (call.data or "").split(":")
    uid = call.from_user.id
    if len(parts) != 3 or not parts[2].isdigit():
        await call.answer()
        return
    lang0 = ob.lang_from_telegram(call.from_user.language_code)
    res, st = ob.check_answer(uid, parts[1], int(parts[2]))
    lang = st["lang"] if st else lang0
    if res == "expired":
        st = ob.pending(uid) or ob.create_state(uid, lang0, "", call.from_user.language_code or "")
        await call.answer()
        if call.message:
            with contextlib.suppress(Exception):
                await call.message.edit_text(st["ch"]["text"], parse_mode="HTML", reply_markup=_kb_of(st))
        return
    if res == "blocked":
        await call.answer()
        if call.message:
            with contextlib.suppress(Exception):
                await call.message.edit_text(ob.TEXTS["blocked"].get(lang, ob.TEXTS["blocked"]["ru"]).format(min=ob.BLOCK_SEC // 60))
        return
    if res == "wrong":
        ch = ob.refresh(uid, st)
        left = ob.MAX_ATTEMPTS - st["attempts"]
        await call.answer("❌", show_alert=False)
        if call.message:
            with contextlib.suppress(Exception):
                await call.message.edit_text(ob.TEXTS["wrong"].get(lang, ob.TEXTS["wrong"]["ru"]).format(left=left) + "\n\n" + ch["text"],
                                             parse_mode="HTML", reply_markup=_kb_of(st))
        return

    # --- проверка пройдена
    await call.answer(ob.TEXTS["ok"].get(lang, ob.TEXTS["ok"]["ru"]))
    if call.message:
        with contextlib.suppress(Exception):
            await call.message.delete()
    label = await resolve_user_label(call.bot, uid)
    store.set_user_label(uid, label)
    await ob.complete_captcha(call.bot, call.from_user, st)
    ob.schedule_finalize(call.bot, uid)   # страховка: если язык так и не выберут
    if not call.message:
        return
    if not has_lang(uid):
        from handlers.settings_handler import send_language_prompt
        await send_language_prompt(call.message)
        return
    await call.message.answer(tr(uid, START_TEXT), parse_mode="HTML")
    await ob.finalize_new_user(call.bot, uid, label)
    if not ob.has_answered(uid):
        await ob.send_survey(call.bot, uid, get_lang(uid))


@dp.callback_query(F.data.startswith("sv:"))
async def survey_cb(call: CallbackQuery) -> None:
    key = (call.data or "")[3:]
    uid = call.from_user.id
    lang = get_lang(uid)
    saved = ob.save_answer(uid, key)
    await call.answer("✅")
    if call.message:
        with contextlib.suppress(Exception):
            if saved:
                await call.message.edit_text(ob.SURVEY_UNLOCKED.get(lang, ob.SURVEY_UNLOCKED["ru"]) if ob.SURVEY_REQUIRED
                                             else ob.SURVEY_THANKS.get(lang, ob.SURVEY_THANKS["ru"]))
            else:
                await call.message.delete()
