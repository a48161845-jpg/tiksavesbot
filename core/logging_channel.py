"""Persist bot events for the panel and forward primary events to Telegram."""
import asyncio
import contextlib
import re
import time
from typing import List, Optional, Tuple

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.types import LinkPreviewOptions

from core.config import AUTO_SAVE_INTERVAL_SEC, LOG_CHANNEL_ID, log
from core.helpers import code, html_escape, now_msk_str
from core.log_events import CHANNEL_CATEGORIES, CHANNEL_RUNTIME_NOTICES
from core.storage import store


async def autosave_loop() -> None:
    while True:
        try:
            await asyncio.sleep(AUTO_SAVE_INTERVAL_SEC)
            await store.save_unthrottled()
        except asyncio.CancelledError:
            break
        except Exception:
            log.exception("autosave_loop failed")


LOG_RATE_LIMIT_SEC = 0.25

CAT_TAG = {
    "user": "user",
    "userstats": "userstats",
    "help": "help",
    "support": "support",
    "donate_open": "donate_open",
    "gate_ban": "gate_ban",
    "gate_spam": "gate_spam",
    "photodl": "photodl",
    "videodl": "videodl",
    "audiodl": "audiodl",
    "dlerr": "dlerr",
    "spamstrike": "spamstrike",
    "dlstrike": "dlstrike",
    "photostrike": "photostrike",
    "autoban": "autoban",
    "userban": "userban",
    "userunban": "userunban",
    "adminadd": "adminadd",
    "admindel": "admindel",
    "providerfallback": "providerfallback",
    "yt_dlp_outdated": "ytdlpold",
    "stars": "stars",
    "broadcast": "broadcast",
    "ownergift": "ownergift",
    "admin": "admin",
}

# В Telegram-канал уходит только: вход в бота, ошибки, донат, запуск/остановка.
# Всё остальное хранится в журнале на сайте (см. core.log_events.CHANNEL_CATEGORIES).
ALLOWED_LOG_CATEGORIES = CHANNEL_CATEGORIES


def base_tag_for(category: str) -> str:
    return f"#{CAT_TAG.get(category, 'log')}"


def numbered_tag_for(category: str) -> str:
    seq = store.next_seq(category)
    return f"#{CAT_TAG.get(category, 'log')}{seq}"


def format_user_for_log(label: str, uid: int) -> str:
    """Make Telegram names clickable while keeping log text escaped."""
    value = (label or "").strip()
    match = re.search(r"\((\d+)\)\s*$", value)
    name = value[:match.start()].strip() if match else value
    if not name or name == str(uid):
        return code(uid)
    if name.startswith("@"):
        return f'<a href="https://t.me/{name[1:]}">{html_escape(name)}</a> ({code(uid)})'
    return f'<a href="tg://user?id={uid}">{html_escape(name)}</a> ({code(uid)})'


_log_queue: "asyncio.Queue[Tuple[int, str]]" = asyncio.Queue(maxsize=2000)
_log_worker_task: Optional[asyncio.Task] = None
_last_log_ts = 0.0


async def _log_worker(bot: Bot) -> None:
    global _last_log_ts
    while True:
        try:
            chat_id, text = await _log_queue.get()
            try:
                delay = LOG_RATE_LIMIT_SEC - (time.time() - _last_log_ts)
                if delay > 0:
                    await asyncio.sleep(delay)
                await send_channel_log_reliable(bot, text, chat_id=chat_id, attempts=3)
                _last_log_ts = time.time()
            except Exception:
                log.exception("log worker failed for chat %s", chat_id)
            finally:
                _log_queue.task_done()
        except asyncio.CancelledError:
            break


async def start_log_worker(bot: Bot) -> None:
    global _log_worker_task
    if _log_worker_task and not _log_worker_task.done():
        return
    _log_worker_task = asyncio.create_task(_log_worker(bot))


async def stop_log_worker() -> None:
    try:
        await asyncio.wait_for(_log_queue.join(), timeout=3.0)
    except asyncio.TimeoutError:
        log.warning("log queue did not drain before shutdown")
    from core.helpers import cancel_and_wait
    await cancel_and_wait([_log_worker_task])


async def send_channel_log_reliable(
    bot: Bot, text: str, chat_id: int = 0, attempts: int = 5,
) -> bool:
    """Record a runtime notice and reliably send it to the configured log channel."""
    low = text.lower()
    kind = "botstop" if "остановлен" in low else ("botstart" if "запущен" in low else "runtime")
    store.system_event_append(kind, "bot", "runtime_notice" if kind == "runtime" else kind, text[:2000])  # отдельные типы — удобно фильтровать в журнале
    if not chat_id and not CHANNEL_RUNTIME_NOTICES:
        return True  # запуск/остановка — только в журнале на сайте
    target_chat = chat_id or LOG_CHANNEL_ID
    if not target_chat:
        return True

    parse_mode = "HTML"
    last_error: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            await bot.send_message(
                target_chat,
                text,
                parse_mode=parse_mode,
                link_preview_options=LinkPreviewOptions(is_disabled=True),
            )
            return True
        except TelegramRetryAfter as exc:
            last_error = exc
            await asyncio.sleep(min(float(exc.retry_after) + 1, 60))
        except TelegramBadRequest as exc:
            last_error = exc
            if parse_mode and "parse" in str(exc).lower():
                parse_mode = None
                continue
            break
        except Exception as exc:
            last_error = exc
            await asyncio.sleep(2 * (attempt + 1))

    if last_error:
        log.error("log delivery to %s failed: %s: %s",
                  target_chat, type(last_error).__name__, last_error)
    return False


async def send_channel_log(_bot: Bot, text: str) -> None:
    if not LOG_CHANNEL_ID:
        return
    try:
        _log_queue.put_nowait((LOG_CHANNEL_ID, text))
    except asyncio.QueueFull:
        log.error("log queue is full; primary Telegram log was dropped")


async def log_event(bot: Bot, category: str, lines: List[str]) -> None:
    raw_text = "\n".join(lines)
    store.system_event_append(category, "bot", category, raw_text[:9000])
    if category not in ALLOWED_LOG_CATEGORIES:
        return

    tags = f"{base_tag_for(category)} {numbered_tag_for(category)}"
    header = f"🧾 Лог: <b>{html_escape(category)}</b>\n🕒 {now_msk_str()}"
    channel_lines = list(lines)
    if category == "dlerr":
        try:
            from i18n.error_explain import explain_log_line
            hint = explain_log_line(channel_lines)
            if hint:
                channel_lines.append(hint)
        except Exception:
            log.exception("could not enrich download error log")
    await send_channel_log(bot, f"{tags}\n" + "\n".join([header, *channel_lines]))


async def log_admin_action_to_channel(bot: Bot, title: str, lines: List[str]) -> None:
    await log_event(
        bot,
        "admin",
        [
            "👑 Категория: <b>Админ-действие</b>",
            f"🧩 Действие: <b>{html_escape(title)}</b>",
            *lines,
        ],
    )
