"""
Административные команды: баны, информация о пользователе, рассылки.
"""
import time
from typing import Optional

from aiogram.filters import Command
from aiogram.types import Message

from core.globals_state import dp
from core.helpers import (
    html_escape, code, is_admin, is_super_admin,
    has_bot_permission, parse_duration, format_msk,
)
from core.storage import store
from core.user_label import resolve_user_label, resolve_uid_from_arg
from core.gates import gate_message
from core.logging_channel import log_event, log_admin_action_to_channel, format_user_for_log
from core.admin_log_file import log_admin
from ui.keyboards import admin_broadcast_confirm_kb
from core.broadcast import (
    pending_admin_broadcast,
    pending_admin_broadcast_text,
    pending_admin_broadcast_source,
)
from web.admin_accounts import ensure_bot_admin_account, issue_admin_password
from core.config import WEB_PUBLIC_URL
















def _extract_broadcast_html(message: Message) -> Optional[str]:
    """
    Достаёт текст рассылки из "/broadcast <текст>" с сохранением форматирования
    (жирный/курсив/моно/ссылки и т.п.), применённого через выделение текста.

    Раньше здесь сдвиг entity считался неверно: entity.offset/length у Telegram
    заданы в UTF-16 code units, а код сравнивал/резал их как обычные питоновские
    индексы символов. Из-за этого на текстах с эмодзи (они занимают 2 UTF-16
    unit, а не 1 символ) разметка съезжала или отсекалась совсем — рассылка
    вместо форматированного текста уходила голым текстом или падала с ошибкой.
    Теперь весь сдвиг считается в UTF-16 units, как и положено.
    """
    from aiogram.utils.text_decorations import html_decoration

    msg_text = message.text or ""
    msg_entities = message.entities or []

    cmd_end = msg_text.find(" ")
    if cmd_end == -1:
        return None

    # "/broadcast" и пробелы до текста — чистый ASCII, поэтому питоновский
    # индекс здесь совпадает с UTF-16 offset (1 символ = 1 unit).
    text_offset_units = cmd_end + 1
    broadcast_raw = msg_text[text_offset_units:]
    lstripped = broadcast_raw.lstrip()
    if not lstripped:
        return None
    text_offset_units += len(broadcast_raw) - len(lstripped)
    broadcast_raw = lstripped

    # Длина итогового текста в UTF-16 code units (а не в питоновских символах!) —
    # нужна, чтобы правильно обрезать entity, которые вылезают за конец текста.
    raw_len_units = len(broadcast_raw.encode("utf-16-le")) // 2

    shifted_entities = []
    for ent in msg_entities:
        ent_start = ent.offset
        ent_end = ent.offset + ent.length
        if ent_end <= text_offset_units:
            continue  # entity целиком внутри "/broadcast ", пропускаем
        new_offset = max(0, ent_start - text_offset_units)
        new_length = min(ent.length, raw_len_units - new_offset)
        if new_length <= 0:
            continue
        shifted_ent = type(ent)(**{**ent.model_dump(), "offset": new_offset, "length": new_length})
        shifted_entities.append(shifted_ent)

    try:
        return html_decoration.unparse(broadcast_raw, shifted_entities)
    except Exception:
        return html_escape(broadcast_raw)








@dp.message(Command("dbfile"))
async def dbfile_cmd(message: Message):
    """Отправить полный JSON-дамп базы данных прямо в этот чат."""
    admin_id = message.from_user.id
    admin_label = await resolve_user_label(message.bot, admin_id)
    store.set_user_label(admin_id, admin_label)

    if not is_admin(admin_id):
        return
    if not await gate_message(message, admin_label):
        return
    if not has_bot_permission(admin_id, "errors"):
        await message.answer("❌ Нет права «Ошибки».")
        return

    from core.db_report import send_db_json
    log_admin(admin_id, "dbfile", "manual db dump requested")
    await log_admin_action_to_channel(
        message.bot,
        "Запрошен дамп БД",
        [f"👤 Кто: <b>{format_user_for_log(admin_label, admin_id)}</b>"],
    )
    await message.answer("🗄 Формирую дамп БД…")
    await send_db_json(message.bot, admin_id)
    await message.answer("✅ Файл отправлен.")




@dp.message(Command("adminpass"))
async def adminpass_cmd(message: Message):
    admin_id = message.from_user.id
    admin_label = await resolve_user_label(message.bot, admin_id)
    if not is_admin(admin_id):
        return
    if getattr(message.chat, "type", "") != "private":
        await message.answer("Для безопасности открой личный чат с ботом и отправь /adminpass.")
        return
    if not await gate_message(message, admin_label):
        return

    credentials = issue_admin_password(admin_id)
    if credentials is None:
        await message.answer("❌ Не удалось создать веб-аккаунт. Обратитесь к суперадминистратору.")
        return
    username, password = credentials
    login_url = f"{WEB_PUBLIC_URL}/admin/login" if WEB_PUBLIC_URL else ""
    await message.answer(
        "🔐 <b>Данные для входа в админ-панель</b>\n\n"
        f"Логин: <code>{html_escape(username)}</code>\n"
        f"Пароль: <code>{html_escape(password)}</code>\n"
        + (f"Адрес: {html_escape(login_url)}\n" if login_url else "")
        + "\nПароль показан только сейчас. Сохраните его в надёжном месте.",
        parse_mode="HTML",
    )








# ================================================================== сообщения пользователю от админа
ADMIN_MSG_HEADER = "📩 <b>Сообщение от администрации</b>"


async def deliver_admin_message(bot, admin_id: int, admin_label: str, target_uid: int, *,
                                html_body: str = None, source: Message = None) -> tuple:
    """
    Отправляет пользователю сообщение от администрации (с кнопкой «💬 Ответить», которая открывает поддержку).
    html_body — готовый HTML-текст; source — исходное сообщение админа (фото/файл/голос…), оно уйдёт копией.
    Возвращает (успех, пояснение для админа).
    """
    import re as _re
    from aiogram.types import LinkPreviewOptions
    from i18n import tr, get_lang
    from ui.keyboards import admin_reply_kb

    kb = admin_reply_kb(get_lang(target_uid))
    try:
        if html_body is not None:
            await bot.send_message(target_uid, f"{tr(target_uid, ADMIN_MSG_HEADER)}\n\n{html_body}", parse_mode="HTML",
                                   reply_markup=kb, link_preview_options=LinkPreviewOptions(is_disabled=True))
            preview = _re.sub(r"<[^>]+>", "", html_body)
        else:
            await bot.send_message(target_uid, tr(target_uid, ADMIN_MSG_HEADER), parse_mode="HTML")
            await source.copy_to(target_uid, reply_markup=kb)
            preview = f"[{source.content_type}]"
    except Exception as e:
        low = str(e).lower()
        if any(h in low for h in ("blocked", "deactivated", "chat not found", "forbidden")):
            return False, "Пользователь заблокировал бота или не запускал его — доставить нельзя."
        return False, f"Не удалось отправить: {e.__class__.__name__}"
    who = format_user_for_log(store.get_user_label(target_uid), target_uid)
    await log_admin_action_to_channel(
        bot, "Сообщение пользователю",
        [f"👤 Кто: <b>{format_user_for_log(admin_label, admin_id)}</b>", f"🎯 Кому: <b>{who}</b>", f"💬 Текст: {html_escape(preview[:300])}"],
    )
    return True, who


@dp.message(Command("msg"))
async def msg_cmd(message: Message):
    """/msg ID_или_@username текст — написать пользователю от имени администрации."""
    import re as _re
    admin_id = message.from_user.id
    admin_label = await resolve_user_label(message.bot, admin_id)
    store.set_user_label(admin_id, admin_label)
    if not is_admin(admin_id):
        return
    if not await gate_message(message, admin_label):
        return
    if not has_bot_permission(admin_id, "users"):
        await message.answer("❌ Нет права «Пользователи».")
        return

    parts = (message.text or "").split(maxsplit=2)
    body = _re.sub(r"^\s*/msg(?:@\w+)?\s+\S+\s*", "", message.html_text or "", count=1).strip()
    if len(parts) < 3 or not body:
        await message.answer(
            "✉️ <b>Написать пользователю</b>\n"
            f"{code('/msg ID текст')}\n{code('/msg @username текст')}\n\n"
            "Или кнопка «✉️ Написать пользователю» в /admin — там можно отправить и фото/файл.",
            parse_mode="HTML")
        return

    uid = await resolve_uid_from_arg(message.bot, parts[1])
    if uid is None:
        await message.answer("❌ Пользователь не найден. Проверь ID или username (он должен был хоть раз писать боту).", parse_mode="HTML")
        return
    ok, info = await deliver_admin_message(message.bot, admin_id, admin_label, uid, html_body=body)
    await message.answer(f"✅ Отправлено: <b>{info}</b>" if ok else f"⚠️ {info}", parse_mode="HTML")


def _admin_msg_pending(message: Message) -> bool:
    """Фильтр: админ в режиме «написать пользователю» из панели (команды не перехватываем)."""
    from ui.support_state import pending_admin_msg
    u = message.from_user
    return bool(u and u.id in pending_admin_msg and not (message.text or "").startswith("/"))


@dp.message(_admin_msg_pending)
async def admin_msg_capture(message: Message):
    from ui.support_state import pending_admin_msg
    from ui.keyboards import admin_msg_cancel_kb
    import time as _time

    admin_id = message.from_user.id
    st = pending_admin_msg.get(admin_id)
    if not st or not is_admin(admin_id):
        pending_admin_msg.pop(admin_id, None)
        return
    if not has_bot_permission(admin_id, "users"):
        pending_admin_msg.pop(admin_id, None)
        await message.answer("❌ Нет права «Пользователи».")
        return
    st["ts"] = _time.time()

    if st["step"] == "target":
        uid = await resolve_uid_from_arg(message.bot, (message.text or "").strip())
        if uid is None:
            await message.answer("❌ Не нашёл такого пользователя. Пришли ID или @username ещё раз (он должен был хоть раз писать боту).",
                                 reply_markup=admin_msg_cancel_kb())
            return
        st["uid"], st["step"] = uid, "text"
        who = format_user_for_log(store.get_user_label(uid), uid)
        await message.answer(f"✉️ Кому: <b>{who}</b>\nТеперь пришли сообщение — текст, фото, файл или голосовое. Отправлю сразу.",
                             parse_mode="HTML", reply_markup=admin_msg_cancel_kb())
        return

    # step == "text"
    admin_label = await resolve_user_label(message.bot, admin_id)
    pending_admin_msg.pop(admin_id, None)
    if message.text:
        ok, info = await deliver_admin_message(message.bot, admin_id, admin_label, st["uid"], html_body=message.html_text)
    else:
        ok, info = await deliver_admin_message(message.bot, admin_id, admin_label, st["uid"], source=message)
    await message.answer(f"✅ Отправлено: <b>{info}</b>\nЕщё одно — «✉️ Написать пользователю» в /admin." if ok else f"⚠️ {info}", parse_mode="HTML")


