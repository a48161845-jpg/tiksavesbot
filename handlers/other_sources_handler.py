"""
Обработчик ссылок на Instagram (Reels/посты), VK (видео/клипы), Pinterest
(видео-пины), X (Twitter), Rutube и Reddit — через тот же движок, что и YouTube (yt-dlp, см.
youtube_provider.py). Регистрируется раньше main_handler.py (см.
handlers/__init__.py), поэтому такие ссылки перехватываются здесь и не
долетают до TikTok-хендлера.

Важная честная оговорка: все три площадки отдают только ПУБЛИЧНЫЙ контент
без входа в аккаунт — закрытые профили, приватные посты и некоторые Reels
могут не скачаться. Это ограничение самих площадок, а не бота. Pinterest
в основном картинки: видео-пины скачиваются как видео, обычные фото-пины —
как фото.
"""
import contextlib
import re
from pathlib import Path
from typing import Optional

from aiogram import F
from aiogram.types import Message

from core.globals_state import dp
from core.config import (
    MSG_DL,
    YOUTUBE_MAX_DURATION_SEC,
    GROUP_AUTO_LINKS,
    CAPTION_PHOTO,
)
from core.helpers import (
    html_escape,
    code,
    clamp_reason,
    exc_type_name,
    detect_other_platform,
    resolve_generic_redirect,
    resolve_instagram_share,
    is_homepage_link,
    extract_other_source_url,
    is_group_chat,
)
from core.storage import store
from i18n import tr, get_lang
from core.user_label import resolve_user_label
from core.gates import gate_message
from core.limiters import lim, download_sem
from core.logging_channel import log_event, format_user_for_log
from core.strikes import add_download_strike
from downloaders.youtube_provider import probe_media, list_qualities, ffmpeg_available
from ui.quality_state import save_quality_pending
from downloaders.quality_diagnostics import maybe_report_limited_quality
from ui.picker_state import new_req_id
from ui.keyboards import quality_choice_kb, QUALITY_CHOICE_TEXT

PLATFORM_LABELS = {
    "instagram": ("📸", "Instagram"),
    "vk": ("🔵", "VK"),
    "pinterest": ("📌", "Pinterest"),
    "twitter": ("🐦", "X (Twitter)"),
    "rutube": ("🟣", "Rutube"),
    "reddit": ("👽", "Reddit"),
}


async def _log_err(bot, platform: str, stage: str, uid: int, label: str, url: str, e: Exception) -> None:
    with contextlib.suppress(Exception):
        store.inc_error(f"{platform}_{stage}", e)
    await log_event(
        bot,
        "dlerr",
        [
            f"❌ Категория: <b>Ошибка скачивания ({platform})</b>",
            f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
            f"🧩 Стадия: <b>{html_escape(stage)}</b>",
            f"🧬 Тип: <b>{html_escape(exc_type_name(e))}</b>",
            f"🔗 Ссылка: {code(url)}",
            f"🧨 Причина: <b>{html_escape(clamp_reason(e))}</b>",
        ],
    )


def _detect_platform(text: str) -> Optional[str]:
    return detect_other_platform(text)


async def _send_image_pin(message: Message, status: Message, uid: int, label: str, url: str, image_url: str) -> bool:
    """Фото-пин Pinterest: пробуем отдать URL Telegram напрямую, иначе качаем и шлём файлом."""
    import aiohttp
    from aiogram.types import FSInputFile

    caption = CAPTION_PHOTO
    try:
        await message.answer_photo(image_url, caption=caption)
    except Exception:
        tmp = Path(f"pin_{new_req_id()}.jpg")
        try:
            from downloaders.media_fetch import download_url
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=40)) as s:
                await download_url(s, image_url, tmp, kind="photo", bot=message.bot, chat_id=message.chat.id)
            await message.answer_photo(FSInputFile(tmp), caption=caption)
        except Exception as e:
            with contextlib.suppress(Exception):
                await status.edit_text(tr(message, "❌ Проблема с сетью/сервисом. Попробуй позже."))
            await _log_err(message.bot, "pinterest", "image", uid, label, url, e)
            return False
        finally:
            tmp.unlink(missing_ok=True)
    store.inc_download(uid, "photo", items=1, source="pinterest", url=url)
    with contextlib.suppress(Exception):
        await status.delete()
    return True


def _is_other_source_message(message: Message) -> bool:
    text = (message.text or "").strip()
    if not text or text.startswith("/"):
        return False
    if is_group_chat(message) and not GROUP_AUTO_LINKS:
        return False
    return _detect_platform(text) is not None


@dp.message(F.text, _is_other_source_message)
async def other_sources_handler(message: Message):
    uid = message.from_user.id
    text = (message.text or "").strip()
    platform = _detect_platform(text) or "other"
    emoji, platform_name = PLATFORM_LABELS.get(platform, ("📎", "источника"))

    label = await resolve_user_label(message.bot, uid)
    store.set_user_label(uid, label)

    if not await gate_message(message, label):
        return

    store.register(uid)

    url = extract_other_source_url(text) or text
    if is_homepage_link(url):
        # главная страница площадки — не пост: отвечаем подсказкой, а не «ошибкой скачивания»
        if not is_group_chat(message):
            await message.answer(tr(message, "🔗 Это ссылка на главную страницу, а не на конкретный пост. "
                                              "Пришли ссылку на видео, фото или пост."))
        return
    if re.search(r"(?:vk\.cc|pin\.it)/", url, re.I):
        url = await resolve_generic_redirect(url)  # короткие vk.cc / pin.it -> настоящая ссылка
    if platform == "instagram":
        url = await resolve_instagram_share(url)  # instagram.com/share/… -> настоящая ссылка на рилс/пост

    ok_dl, wait_dl = lim.dl_hit(uid)
    if not ok_dl:
        await message.answer(tr(message, MSG_DL, n=wait_dl))
        await add_download_strike(message.bot, uid, label, "Лимит скачиваний", src=url)
        return

    status = await message.answer(tr(message, "⏳ Смотрю {p}…", p=platform_name))
    tmp_path: Optional[Path] = None

    try:
        async with lim.user_dl_lock(uid), download_sem:
            try:
                info = await probe_media(url)
            except Exception as e:
                await _log_err(message.bot, platform, "probe", uid, label, url, e)
                with contextlib.suppress(Exception):
                    from i18n.error_explain import explain_user
                    await status.edit_text(tr(message, explain_user(clamp_reason(e), platform, url)))
                return

            image_url = info.get("_image_url")
            if image_url:
                await _send_image_pin(message, status, uid, label, url, image_url)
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
            if not wants_quality_choice(platform, url, duration):
                from handlers.quality_callbacks import auto_best_download
                await auto_best_download(message, status, uid, url, platform, platform_name, emoji, duration)
                return

            qualities = list_qualities(info)
            with contextlib.suppress(Exception):
                await maybe_report_limited_quality(message.bot, platform, url, info, qualities)
            req_id = new_req_id()
            save_quality_pending(
                req_id,
                uid=uid,
                url=url,
                platform=platform,
                platform_name=platform_name,
                emoji=emoji,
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
