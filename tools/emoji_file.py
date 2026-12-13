#!/usr/bin/env python3
"""Собирает emoji/premium_emoji.txt: все эмодзи, которые бот показывает пользователям, по частоте.
Уже вписанные ID сохраняются. Запуск:  python tools/emoji_file.py"""
import os
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOT_TOKEN", "123456:ABCdefGhIJKlmNoPQRsTUVwxyZ0123456789")  # заглушка: бот не запускается
os.environ["TIKSAVES_NO_TEXT_OVERRIDES"] = "1"

import emoji as emoji_lib  # noqa: E402

from core import premium_emoji  # noqa: E402

TARGET = ROOT / "emoji" / "premium_emoji.txt"
SKIP_DIRS = {"tests", "__pycache__", ".git", "legacy", "tools", "web"}


def user_texts():
    from i18n import TRANSLATIONS, _ensure_loaded
    _ensure_loaded()
    for key in TRANSLATIONS["en"]:
        yield key, "тексты бота (texts/bot_texts.txt)"
    import ast
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in SKIP_DIRS or rel.parts[0] == "i18n" and rel.name in ("cis.py", "extra.py", "gifts.py"):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                yield node.value, rel.as_posix()


def build() -> None:
    old = {}
    if TARGET.exists():
        premium_emoji.load(TARGET)
        old = dict(premium_emoji._MAP)
    uses, where, example = Counter(), {}, {}
    for text, src in user_texts():
        for m in emoji_lib.emoji_list(text):
            e = premium_emoji._norm(m["emoji"])
            if not e.strip() or e.isascii():
                continue
            uses[e] += 1
            where.setdefault(e, src)
            if e not in example:
                example[e] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", text)).strip()[:70]
    lines = [
        "# ПРЕМИУМ-ЭМОДЗИ БОТА",
        "# Как заполнить:",
        "#  1. Отправь боту (от админа) команду /emojiid вместе с нужным премиум-эмодзи, например:  /emojiid 🔥 (премиум-огонёк)",
        "#  2. Бот пришлёт строку вида «🔥 = 5368324170671202286» — впиши число справа от «=» у нужного эмодзи ниже.",
        "#  3. Перезапусти бота. Пустые строки (без числа) остаются обычными эмодзи.",
        "# Работает в личках, группах и супергруппах, если у владельца бота есть Telegram Premium (в каналах — нет).",
        "# Кнопки: buttons = on — тогда эмодзи в начале текста inline-кнопки станет иконкой кнопки (нужен тот же Premium).",
        "",
        "buttons = off",
        "",
    ]
    for e, n in uses.most_common():
        eid = old.get(e, "")
        lines.append(f"# {n}× · {where[e]} · «{example[e]}»")
        lines.append(f"{e} = {eid}")
    TARGET.parent.mkdir(exist_ok=True)
    TARGET.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Готово: {len(uses)} эмодзи -> {TARGET.relative_to(ROOT)}")


if __name__ == "__main__":
    build()
