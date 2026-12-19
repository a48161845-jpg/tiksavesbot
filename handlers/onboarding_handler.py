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
    return is_admin(uid)


def _kb_of(st: Dict[str, Any]):
    return ob.challenge_kb(st["cid"], st["ch"]["options"])


async def _send_challenge(message: Message, st: Dict[str, Any], prefix: str = "") -> None:
    await message.answer(prefix + st["ch"]["text"], parse_mode="HTML", reply_markup=_kb_of(st))


class CaptchaMiddleware(BaseMiddleware):
    """Капча — только подозрительным: странный профиль новичка, одна ссылка с нескольких аккаунтов, флуд.
    Обычный новичок регистрируется без капчи."""

    async def __call__(self, handler: Callable[[Any, Dict[str, Any]], Awaitable[Any]], event: Any, data: Dict[str, Any]) -> Any:
        if not ob.CAPTCHA_ENABLED:
            return await handler(event, data)
        user = getattr(event, "from_user", None)
        msg = event if isinstance(event, Message) else getattr(event, "message", None)
        chat = getattr(msg, "chat", None)
        if not user or user.is_bot or (chat is not None and chat.type != "private") or _exempt_admin(user.id):
            return await handler(event, data)
        lang = ob.lang_from_telegram(user.language_code)
        if isinstance(event, CallbackQuery):
            if (event.data or "").startswith("cap:") or not (ob.is_challenged(user.id) or ob.pending(user.id)):
                return await handler(event, data)
            with contextlib.suppress(Exception):
                await event.answer(ob.TEXTS["wait"].get(lang, ob.TEXTS["wait"]["ru"]), show_alert=False)
            return None
        return await self._on_message(event, lang, handler, data)

    async def _on_message(self, message: Message, lang: str, handler: Any, data: Dict[str, Any]) -> Any:
        user = message.from_user
        uid = user.id
        left = ob.blocked_left(uid)
        if left:
            await message.answer(ob.TEXTS["blocked"].get(lang, ob.TEXTS["blocked"]["ru"]).format(min=max(1, math.ceil(left / 60))))
            return None
        payload = ob.start_payload(message.text or "")
        text = message.text or message.caption or ""

        # --- идёт проверка: просто показываем её снова
        st = ob.pending(uid)
        if st is not None:
            if payload and not st["payload"]:
                st["payload"] = payload
            await _send_challenge(message, st)
            return None

        if not store.user_exists(uid):
            # --- первый контакт: смотрим профиль; капча только если он подозрительный
            prof = await ob.screen_new_user(message.bot, user, payload)
            if prof.get("suspicious"):
                st = ob.create_state(uid, lang, payload, user.language_code or "", reason="подозрительный профиль: " + ", ".join(prof.get("reasons", [])[:3]))
                await _send_challenge(message, st)
                return None
            label = await resolve_user_label(message.bot, uid)
            store.set_user_label(uid, label)
            await ob.register_plain(message.bot, user, prof)
            return await handler(message, data)

        # --- уже зарегистрирован: проверяем поведение
        if not ob.is_challenged(uid):
            reason, group, key = ob.note_activity(uid, text)
            if reason and ob.should_alert(f"{reason}:{key or uid}"):
                from core.logging_channel import format_user_for_log, log_event
                who = ", ".join(str(u) for u in group[:8])
                lines = ["⚠️ Категория: <b>Подозрительная активность</b>",
                         f"👤 User/id: <b>{format_user_for_log(store.get_user_label(uid), uid)}</b>"]
                if reason == "same_link":
                    lines += [f"🔗 Ссылка: <code>{key}</code>", f"👥 Аккаунтов за {ob.SAME_LINK_WINDOW_SEC} с: <b>{len(group)}</b> ({who})"]
                else:
                    lines.append(f"⚡ Флуд: <b>{ob.FLOOD_MESSAGES}+ сообщений за {ob.FLOOD_WINDOW_SEC} с</b>")
                lines.append("🛡 Действие: <b>запрошена капча</b>")
                with contextlib.suppress(Exception):
                    await log_event(message.bot, "gate_spam", lines)
        if ob.is_challenged(uid):
            st = ob.create_state(uid, lang, "", user.language_code or "", existing=True, reason="подозрительная активность")
            await _send_challenge(message, st)
            return None
        return await handler(message, data)


_LAST_PROMPT: Dict[int, float] = {}
_ALLOWED_CALLBACKS = ("sv:", "cap:", "lang:", "support:")


def _in_onboarding(uid: int) -> bool:
    """Новичок ещё выбирает язык (анкета есть, событие «Новый пользователь» не отправлено) — опрос не мешает."""
    prof = (store.data.get("profiles", {}) or {}).get(str(uid))
    return bool(prof) and not prof.get("logged")


def _survey_locked(user: Any) -> bool:
    """Зарегистрирован, но ещё не ответил на опрос (админы и забаненные — вне замка)."""
    return (ob.SURVEY_REQUIRED and not user.is_bot and not _exempt_admin(user.id) and store.user_exists(user.id)
            and not ob.has_answered(user.id) and not store.get_ban(user.id) and not _in_onboarding(user.id))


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
    if st.get("existing"):   # проверка за подозрительную активность: человек уже в боте
        ob._remember_captcha(uid, True, st)
        ob._bump("passed")
        ob.mark_verified(uid)
        if call.message:
            await call.message.answer(ob.TEXTS["again"].get(lang, ob.TEXTS["again"]["ru"]))
        return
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
