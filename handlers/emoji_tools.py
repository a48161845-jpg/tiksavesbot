"""/emojiid — достаёт ID премиум-эмодзи из сообщения, чтобы вписать их в emoji/premium_emoji.txt."""
from aiogram.filters import Command
from aiogram.types import Message

from core.globals_state import dp
from core.helpers import html_escape, is_admin


def _collect(message: Message):
    text = message.text or message.caption or ""
    ents = message.entities or message.caption_entities or []
    seen = {}
    for e in ents:
        if e.type == "custom_emoji" and e.custom_emoji_id:
            # Telegram считает смещения в UTF-16: переводим в индекс Python-строки
            raw = text.encode("utf-16-le")
            sym = raw[e.offset * 2:(e.offset + e.length) * 2].decode("utf-16-le", errors="ignore")
            seen.setdefault(e.custom_emoji_id, sym or "❓")
    return seen


@dp.message(Command("emojiid"))
async def emojiid(message: Message) -> None:
    if not message.from_user or not is_admin(message.from_user.id):
        return
    found = _collect(message)
    if not found and message.reply_to_message:
        found = _collect(message.reply_to_message)
    if not found:
        await message.answer(
            "💎 <b>ID премиум-эмодзи</b>\n\n"
            "Отправь <code>/emojiid</code> вместе с премиум-эмодзи в одном сообщении "
            "(например <code>/emojiid 🔥</code> с премиум-огоньком) или ответь этой командой на сообщение с ними.\n"
            "Я пришлю готовые строки для файла <code>emoji/premium_emoji.txt</code>."
        )
        return
    lines = "\n".join(f"{html_escape(sym)} = {eid}" for eid, sym in found.items())
    await message.answer(f"💎 <b>Вставь в emoji/premium_emoji.txt:</b>\n<pre>{lines}</pre>")
