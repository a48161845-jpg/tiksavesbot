"""
Обработчик ссылок на YouTube (обычные видео и Shorts) — качаем через yt-dlp.

Отдельно от TikTok-пайплайна (main_handler.py): у YouTube другая природа —
нет пикера фото, нет отдельного "музыка из TikTok", видео может быть куда
длиннее и тяжелее. Регистрируется РАНЬШЕ main_handler.py (см. handlers/__init__.py),
поэтому YouTube-ссылки перехватываются здесь и не долетают до TikTok-хендлера.
"""
import contextlib
from pathlib import Path
from typing import Optional

from aiogram import F
from aiogram.types import Message

from core.globals_state import dp
from core.config import (
    MSG_DL,
    YOUTUBE_MAX_DURATION_SEC,
    GROUP_AUTO_LINKS,
)
from core.helpers import html_escape, code, clamp_reason, exc_type_name, is_youtube, extract_youtube_url, normalize_youtube_url
from core.storage import store
from i18n import tr, get_lang
from core.user_label import resolve_user_label
from core.gates import gate_message
from core.limiters import lim, download_sem
from core.logging_channel import log_event, format_user_for_log
from core.strikes import add_download_strike
from downloaders.youtube_provider import probe_youtube, list_qualities, ffmpeg_available
from ui.quality_state import save_quality_pending
from downloaders.quality_diagnostics import maybe_report_limited_quality
from ui.picker_state import new_req_id
from ui.keyboards import quality_choice_kb, QUALITY_CHOICE_TEXT


async def _log_yt_err(bot, stage: str, uid: int, label: str, url: str, e: Exception) -> None:
    with contextlib.suppress(Exception):
        store.inc_error(f"youtube_{stage}", e)
    await log_event(
        bot,
        "dlerr",
        [
            "❌ Категория: <b>Ошибка скачивания (YouTube)</b>",
            f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
            f"🧩 Стадия: <b>{html_escape(stage)}</b>",
            f"🧬 Тип: <b>{html_escape(exc_type_name(e))}</b>",
            f"🔗 Ссылка: {code(url)}",
            f"🧨 Причина: <b>{html_escape(clamp_reason(e))}</b>",
        ],
    )


def _is_youtube_message(message: Message) -> bool:
    text = (message.text or "").strip()
    if getattr(getattr(message, "chat", None), "type", "private") in ("group", "supergroup") and not GROUP_AUTO_LINKS:
        return False
    return bool(text) and not text.startswith("/") and is_youtube(text)


@dp.message(F.text, _is_youtube_message)
async def youtube_handler(message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()

    label = await resolve_user_label(message.bot, uid)
    store.set_user_label(uid, label)

    if not await gate_message(message, label):
        return

    store.register(uid)

    url = normalize_youtube_url(extract_youtube_url(text) or text)

    ok_dl, wait_dl = lim.dl_hit(uid)
    if not ok_dl:
        await message.answer(tr(message, MSG_DL, n=wait_dl))
        await add_download_strike(message.bot, uid, label, "Лимит скачиваний", src=url)
        return

    status = await message.answer(tr(message, "⏳ Смотрю видео на YouTube…"))
    tmp_path: Optional[Path] = None

    try:
        async with lim.user_dl_lock(uid), download_sem:
            try:
                info = await probe_youtube(url)
            except Exception as e:
                await _log_yt_err(message.bot, "probe", uid, label, url, e)
                with contextlib.suppress(Exception):
                    from i18n.error_explain import classify, explain_user
                    from core.helpers import clamp_reason
                    if classify(clamp_reason(e), "youtube", url) == "unknown":
                        await status.edit_text(tr(message, "❌ Не удалось получить это видео. Проверь ссылку — может, оно приватное/удалено."))
                    else:
                        await status.edit_text(tr(message, explain_user(clamp_reason(e), "youtube", url)))
                return

            duration = int(info.get("duration") or 0)
            if duration and duration > YOUTUBE_MAX_DURATION_SEC:
                with contextlib.suppress(Exception):
                    await status.edit_text(
                        tr(message, "❌ Видео слишком длинное ({m} мин). Лимит: {l} мин.",
                           m=duration // 60, l=YOUTUBE_MAX_DURATION_SEC // 60)
                    )
                return

            from core.quality_policy import wants_quality_choice
            if not wants_quality_choice("youtube", url, duration):
                from handlers.quality_callbacks import auto_best_download
                await auto_best_download(message, status, uid, url, "youtube", "YouTube", "🎬", duration)
                return

            qualities = list_qualities(info)
            with contextlib.suppress(Exception):
                await maybe_report_limited_quality(message.bot, "youtube", url, info, qualities)
            req_id = new_req_id()
            save_quality_pending(
                req_id,
                uid=uid,
                url=url,
                platform="youtube",
                platform_name="YouTube",
                emoji="🎬",
                duration=duration,
                qualities=qualities,
            )

            with contextlib.suppress(Exception):
                note = (
                    ""
                    if ffmpeg_available()
                    else tr(message, "\n\n⚠️ На сервере не найден ffmpeg — реально скачается максимум ~720p, даже если выбрать качество выше.")
                )
                await status.edit_text(
                    tr(message, QUALITY_CHOICE_TEXT)
                    + note,
                    parse_mode="HTML",
                    reply_markup=quality_choice_kb(req_id, qualities, get_lang(uid)),
                )

    finally:
        if tmp_path:
            with contextlib.suppress(Exception):
                tmp_path.unlink(missing_ok=True)
