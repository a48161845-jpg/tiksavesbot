"""
Основной обработчик текстовых сообщений: распознаёт TikTok-ссылку,
скачивает медиа и отправляет видео/фото-пикер/музыку. Также обрабатывает
ввод кастомной суммы донат-Stars, если пользователь её ожидает.

client и switcher приходят через aiogram workflow_data (см. dp.start_polling
в bot.py: client=primary, switcher=switcher) — aiogram сам инжектирует их
в хендлер по совпадению имени параметра.
"""
import time
import contextlib
from pathlib import Path
from typing import Optional

import aiohttp
from aiogram import F
from aiogram.types import Message, LinkPreviewOptions, FSInputFile

from core.globals_state import dp
from core.config import (
    WAITING_STARS_TTL_SEC,
    MSG_DL,
    CAPTION_VIDEO,
    PHOTO_WARNING_TEXT,
    GROUP_AUTO_LINKS,
)
from core.live_settings import get_live_setting
from core.helpers import (
    html_escape,
    code,
    clamp_reason,
    exc_type_name,
    extract_tiktok_url,
    normalize_tiktok_url,
    is_tiktok_short_url,
    is_tiktok_post_url,
    is_group_chat,
    extract_tiktok_video_id,
    resolve_tiktok_redirect,
)
from core.storage import store
from i18n import tr, get_lang
from core.user_label import resolve_user_label
from core.gates import gate_message
from core.limiters import lim, download_sem
from core.logging_channel import log_event, format_user_for_log
from core.strikes import add_download_strike
from downloaders.providers import TikWMClient, ProviderSwitcher
from ui.send_helpers import send_video_smart, fit_video_to_limit
from downloaders.video_meta import prepare_video_kwargs, cleanup_video_kwargs, telegram_kwargs
from ui.picker_state import pending, cleanup_pending, video_extras, new_req_id, cleanup_video_extras, photo_mode_choice_kb
from downloaders.song_search import make_song, song_caption
from ui.keyboards import under_video_kb, PHOTO_CHOICE_TEXT
from core.donate import waiting_stars_amount, send_stars_invoice
from core.download_nudge import after_download_hooks
from downloaders.youtube_provider import download_media as ytdlp_download_media


async def _tiktok_ytdlp_fallback(message: Message, uid: int, label: str, url: str, status: Message) -> bool:
    """
    Запасной путь скачивания TikTok, когда основной провайдер (tikwm.com API)
    недоступен/вернул пустой ответ (см. лог dlerr "Empty response body from
    API" — это сбой их API, не бота). Вместо мгновенной ошибки пользователю —
    пробуем скачать это же видео через yt-dlp напрямую с TikTok. Возвращает
    True, если получилось скачать и отправить (тогда основной обработчик
    просто завершает работу), False — если и это не удалось (тогда
    показываем обычную ошибку, как раньше).
    """
    tmp_path: Optional[Path] = None
    try:
        with contextlib.suppress(Exception):
            await status.edit_text(tr(message, "⏳ Основной способ сейчас недоступен, пробую запасной…"))

        tmp_path, _info = await ytdlp_download_media(url, Path("."))

        if not tmp_path.exists() or tmp_path.stat().st_size <= 0:
            raise RuntimeError("yt-dlp: скачанный файл пустой или не найден")

        with contextlib.suppress(Exception):
            await status.edit_text(tr(message, "📤 Отправляю…"))

        orig_path = tmp_path
        tmp_path = await fit_video_to_limit(orig_path)
        if tmp_path != orig_path:
            with contextlib.suppress(Exception):
                orig_path.unlink(missing_ok=True)

        req_id = new_req_id()
        # yt-dlp тоже знает трек (track/artist) — даём «🔎 Найти песню» и в запасном пути
        song = None
        if isinstance(_info, dict):
            artist = _info.get("artist") or ", ".join(_info.get("artists") or [])
            song = make_song(_info.get("track"), artist, None, None)
        if song:
            cleanup_video_extras()
            video_extras[req_id] = {"song": song, "src": url, "uid": uid, "ts": time.time()}
        meta = await prepare_video_kwargs(tmp_path)
        try:
            try:
                await message.answer_video(
                    FSInputFile(tmp_path),
                    caption=tr(message, CAPTION_VIDEO) + song_caption(song),
                    parse_mode="HTML",
                    reply_markup=under_video_kb(has_music=False, has_description=False, req_id=req_id, lang=get_lang(uid),
                                                has_song=bool(song)),
                    **telegram_kwargs(meta),
                )
            except Exception:
                await message.answer_document(
                    FSInputFile(tmp_path),
                    caption=tr(message, CAPTION_VIDEO),
                    parse_mode="HTML",
                )
        finally:
            cleanup_video_kwargs(meta)

        store.inc_download(uid, "video", items=1, source="tiktok", url=url)
        await after_download_hooks(message.bot, uid, label)
        with contextlib.suppress(Exception):
            await status.delete()
        await log_event(
            message.bot,
            "videodl",
            [
                "🎬 Категория: <b>Скачивание TikTok (запасной способ, yt-dlp)</b>",
                f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
                f"🔗 Ссылка: {code(url)}",
            ],
        )
        return True
    except Exception as e:
        store.inc_error("tiktok_ytdlp_fallback", e)
        await log_event(
            message.bot,
            "dlerr",
            [
                "⚠️ Категория: <b>Запасной способ TikTok тоже не сработал</b>",
                f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
                f"🧬 Тип: <b>{html_escape(exc_type_name(e))}</b>",
                f"🔗 Ссылка: {code(url)}",
                f"🧨 Причина: <b>{html_escape(clamp_reason(e))}</b>",
            ],
        )
        return False
    finally:
        if tmp_path:
            with contextlib.suppress(Exception):
                tmp_path.unlink(missing_ok=True)


@dp.message(F.text)
async def main_handler(message: Message, client: TikWMClient, switcher: ProviderSwitcher):
    uid = message.from_user.id
    text = (message.text or "").strip()
    if not text:
        return

    # Группы: реагируем только на TikTok-ссылки (YouTube/Instagram/... ловят свои хендлеры).
    # Обычную болтовню молча пропускаем — до гейтов, регистрации и ответа «пришли ссылку»,
    # иначе обычные сообщения участников считались бы флудом.
    if is_group_chat(message):
        if not GROUP_AUTO_LINKS or text.startswith("/") or not extract_tiktok_url(text):
            return

    label = await resolve_user_label(message.bot, uid)
    store.set_user_label(uid, label)

    if not await gate_message(message, label):
        return

    # custom stars amount
    ts_wait = waiting_stars_amount.get(uid)
    if ts_wait:
        if time.time() - ts_wait > WAITING_STARS_TTL_SEC:
            waiting_stars_amount.pop(uid, None)
        else:
            if text.isdigit():
                stars = int(text)
                stars_min = get_live_setting("stars_min")
                stars_max = get_live_setting("stars_max")
                if not (stars_min <= stars <= stars_max):
                    await message.answer(tr(message, "❌ Сумма должна быть {a}–{b} ⭐", a=stars_min, b=stars_max))
                    return
                waiting_stars_amount.pop(uid, None)
                await send_stars_invoice(message.bot, uid, stars, get_lang(uid))
                return

    store.register(uid)

    url = extract_tiktok_url(text)
    if url:
        url = normalize_tiktok_url(url)
        # Профиль, /in/about, /404, поиск и прочие служебные страницы — это не
        # пост. Раньше такие ссылки уходили в tikwm API и получали невнятное
        # "Url parsing is failed!"; отвечаем пользователю сразу.
        if not is_tiktok_post_url(url):
            # В группе на профиль/раздел молчим, чтобы не засорять чат;
            # в личке подсказываем, что нужна ссылка именно на видео/фото.
            if not is_group_chat(message):
                await message.answer(tr(
                    message,
                    "🎬 Это ссылка на профиль или раздел TikTok, а не на видео. "
                    "Пришли ссылку на конкретное видео или фото.",
                ))
            return
    if not url and not text.startswith("/"):
        await message.answer(tr(message, "📎 Пришли ссылку на TikTok, YouTube, Instagram, VK, Pinterest, X, Rutube или Reddit."))
        return

    if text.startswith("/"):
        return

    ok_dl, wait_dl = lim.dl_hit(uid)
    if not ok_dl:
        await message.answer(tr(message, MSG_DL, n=wait_dl))
        await add_download_strike(
            message.bot,
            uid,
            label,
            "Лимит скачиваний",
            src=url or text,
        )
        return

    status = await message.answer(tr(message, "⏳ Скачиваю…"))

    try:
        async with lim.user_dl_lock(uid), download_sem:
            # Короткие ссылки (vt./vm./tiktok.com/t/, новый tt.site/t/) раскрываем
            # сразу — и tikwm, и запасной yt-dlp работают с полным URL надёжнее.
            if url and is_tiktok_short_url(url):
                with contextlib.suppress(Exception):
                    resolved = normalize_tiktok_url(await resolve_tiktok_redirect(client.session, url))
                    if resolved and extract_tiktok_video_id(resolved):
                        url = resolved
            with contextlib.suppress(Exception):
                await status.edit_text(tr(message, "⏳ Скачиваю…"))
            try:
                media, provider = await switcher.get_media(url or text, raw_url=url)
            except Exception:
                # Основной провайдер (tikwm.com) не смог отдать медиа — прежде
                # чем показывать ошибку, пробуем запасной путь через yt-dlp
                # напрямую с TikTok (см. _tiktok_ytdlp_fallback выше).
                if await _tiktok_ytdlp_fallback(message, uid, label, url or text, status):
                    return
                raise

            video, photos, music = media.video, media.photos, media.music
            description = media.description
            song = make_song(media.music_title, media.music_author, media.music_original, media.music_cover)
            req_id = new_req_id()
            cleanup_video_extras()
            if music or description or song:
                video_extras[req_id] = {
                    "music": music,
                    "song": song,
                    "description": description,
                    "src": url or text,
                    "uid": uid,
                    "ts": time.time(),
                }

            if photos:
                await message.answer(tr(message, PHOTO_WARNING_TEXT), parse_mode="HTML", link_preview_options=LinkPreviewOptions(is_disabled=True))

                cleanup_pending()
                pending[req_id] = {
                    "uid": uid,
                    "photos": photos,
                    "live": media.live or {},
                    "music": music,
                    "song": song,
                    "description": description,
                    "want_music": False,
                    "want_description": False,
                    "ratio": "orig",
                    "selected": set(),
                    "page": 0,
                    "ts": time.time(),
                    "src": url or text,
                }
                n_live = sum(1 for p in photos if (media.live or {}).get(p))
                live_line = tr(message, "\n\n🎞 Live-фото в посте: {n} (в выборе помечены 🎞)", n=n_live) if n_live else ""
                with contextlib.suppress(Exception):
                    await status.edit_text(
                        tr(message, PHOTO_CHOICE_TEXT) + live_line,
                        parse_mode="HTML",
                        reply_markup=photo_mode_choice_kb(req_id, get_lang(uid)),
                    )
                return

            if not video:
                raise RuntimeError("No media links (video/photo missing)")

            # Сразу отправляем видео; кнопка «Музыка» — под видео (если есть звук)
            try:
                await send_video_smart(
                    message,
                    provider,
                    video,
                    tr(message, CAPTION_VIDEO) + song_caption(song),
                    status_msg=status,
                    reply_markup=under_video_kb(has_music=bool(music), has_description=bool(description), req_id=req_id,
                                                lang=get_lang(uid), has_song=bool(song)),
                )
            except Exception as dl_err:
                # Ссылку получили, а файл не скачался (например, 403 от CDN) — пробуем yt-dlp напрямую с TikTok.
                # Слишком большой файл — не повод для запасного пути (он вернёт тот же размер).
                if "file too large" in clamp_reason(dl_err).lower() or await _tiktok_ytdlp_fallback(message, uid, label, url or text, status) is not True:
                    raise
                return
            store.inc_download(uid, "video", items=1, source="tiktok", url=url or text)
            await after_download_hooks(message.bot, uid, label)
            with contextlib.suppress(Exception):
                await status.delete()
            await log_event(
                message.bot,
                "videodl",
                [
                    "🎬 Категория: <b>Скачивание видео</b>",
                    f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
                    f"🔗 Ссылка: {code(url or text)}",
                ],
            )

    except aiohttp.ClientError as e:
        reason = clamp_reason(e)
        store.inc_error("handler", e)
        with contextlib.suppress(Exception):
            await status.edit_text(tr(message, "❌ Проблема с сетью/сервисом. Попробуй позже."))

        await log_event(
            message.bot,
            "dlerr",
            [
                "❌ Категория: <b>Ошибка скачивания</b>",
                f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
                "🧩 Стадия: <b>handler</b>",
                f"🧬 Тип: <b>{html_escape(exc_type_name(e))}</b>",
                f"🔗 Ссылка: {code(text)}",
                f"🧨 Причина: <b>{html_escape(reason)}</b>",
            ],
        )

    except Exception as e:
        reason = clamp_reason(e)
        low = reason.lower()

        # Видео слишком большое — тихая ошибка, не логируем в канал
        if "file too large" in low:
            with contextlib.suppress(Exception):
                await status.edit_text(tr(message, "❌ Файл больше лимита ({mb} МБ). Telegram не даёт боту отправлять файлы тяжелее.", mb=get_live_setting("max_video_mb")))
            return

        store.inc_error("handler", e)
        from i18n.error_explain import explain_user
        msg = tr(message, explain_user(reason, url=text))
        with contextlib.suppress(Exception):
            await status.edit_text(msg)

        await log_event(
            message.bot,
            "dlerr",
            [
                "❌ Категория: <b>Ошибка скачивания</b>",
                f"👤 User/id: <b>{format_user_for_log(label, uid)}</b>",
                "🧩 Стадия: <b>handler</b>",
                f"🧬 Тип: <b>{html_escape(exc_type_name(e))}</b>",
                f"🔗 Ссылка: {code(text)}",
                f"🧨 Причина: <b>{html_escape(reason)}</b>",
            ],
        )
