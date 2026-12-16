"""Подмена эмодзи на премиум-эмодзи прямо перед отправкой запроса в Telegram."""
import logging
from typing import Any

from aiogram import Bot
from aiogram.client.session.middlewares.base import BaseRequestMiddleware, NextRequestMiddlewareType
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import TelegramMethod
from aiogram.types import InlineKeyboardMarkup

from core import premium_emoji

log = logging.getLogger("tiksaves")


def _is_html(method: Any) -> bool:
    pm = getattr(method, "parse_mode", None)
    # Default("parse_mode") у бота = HTML; явная строка — сравниваем
    return not isinstance(pm, str) or pm.upper() == "HTML"


class PremiumEmojiMiddleware(BaseRequestMiddleware):
    def __init__(self, skip_chat_id: int = 0) -> None:
        self.skip_chat_id = skip_chat_id

    async def __call__(self, make_request: NextRequestMiddlewareType, bot: Bot, method: TelegramMethod[Any]):
        if not premium_emoji.enabled() or getattr(method, "chat_id", None) == self.skip_chat_id and self.skip_chat_id:
            return await make_request(bot, method)
        saved = {}
        try:
            if _is_html(method):
                for attr in ("text", "caption"):
                    val = getattr(method, attr, None)
                    ents = getattr(method, "entities" if attr == "text" else "caption_entities", None)
                    if isinstance(val, str) and not ents:
                        new = premium_emoji.apply_html(val)
                        if new != val:
                            saved[attr] = val
                            setattr(method, attr, new)
            markup = getattr(method, "reply_markup", None)
            if isinstance(markup, InlineKeyboardMarkup) and premium_emoji.buttons_enabled():
                for row in markup.inline_keyboard:
                    for btn in row:
                        found = premium_emoji.button_icon(btn.text)
                        if found and not getattr(btn, "icon_custom_emoji_id", None):
                            saved.setdefault("_buttons", []).append((btn, btn.text))
                            btn.icon_custom_emoji_id, btn.text = found
        except Exception:
            log.exception("premium_emoji: подмена не удалась, шлю как есть")
        try:
            return await make_request(bot, method)
        except TelegramBadRequest as exc:
            if not saved:
                raise
            log.warning("premium_emoji: Telegram отклонил премиум-эмодзи (%s) — повтор без них", exc)
            for attr, val in saved.items():
                if attr == "_buttons":
                    for btn, text in val:
                        btn.icon_custom_emoji_id, btn.text = None, text
                else:
                    setattr(method, attr, val)
            return await make_request(bot, method)
