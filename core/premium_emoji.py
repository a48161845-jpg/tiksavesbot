"""
Премиум-эмодзи в сообщениях бота.

Заполни файл emoji/premium_emoji.txt: напротив обычного эмодзи впиши ID премиум-эмодзи
(ID достаёт команда /emojiid). Бот сам заменит эмодзи в тексте и подписях на
<tg-emoji emoji-id="…">…</tg-emoji>. Если ID не указан — остаётся обычный эмодзи.

Ограничение Telegram: премиум-эмодзи от бота работают в личках, группах и супергруппах, если у владельца
бота есть Telegram Premium (или у бота куплены доп. юзернеймы на Fragment). В каналах не работают.
Если Telegram откажет — запрос уйдёт повторно без замены, пользователь ничего не заметит.
"""
import logging
import re
from pathlib import Path
from typing import Dict, List, Optional

log = logging.getLogger("tiksaves")

EMOJI_FILE = Path(__file__).resolve().parent.parent / "emoji" / "premium_emoji.txt"
_VS16 = "\ufe0f"

_MAP: Dict[str, str] = {}
_BUTTONS = False
_LOADED = False

_TAG = re.compile(r"(<[^>]+>)")
_NO_EMOJI_INSIDE = ("code", "pre", "tg-emoji")


def _norm(e: str) -> str:
    return e.replace(_VS16, "")


def load(path: Path = EMOJI_FILE) -> int:
    """Читает emoji/premium_emoji.txt. Строки: «🎬 = 5368324170671202286», «buttons = on/off»."""
    global _BUTTONS, _LOADED
    _MAP.clear()
    _BUTTONS = False
    _LOADED = True
    if not path.exists():
        return 0
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        left, right = (p.strip() for p in line.split("=", 1))
        if left.lower() == "buttons":
            _BUTTONS = right.lower() in ("on", "1", "yes", "да", "вкл")
            continue
        right = right.split("#", 1)[0].strip()
        if left and right.isdigit():
            _MAP[_norm(left)] = right
    return len(_MAP)


def _ensure() -> None:
    if not _LOADED:
        load()


def enabled() -> bool:
    _ensure()
    return bool(_MAP)


def buttons_enabled() -> bool:
    _ensure()
    return bool(_MAP) and _BUTTONS


def _emoji_spans(text: str):
    try:
        import emoji as emoji_lib
        return [(m["match_start"], m["match_end"], m["emoji"]) for m in emoji_lib.emoji_list(text)]
    except Exception:
        return []


def apply_html(text: str) -> str:
    """Заменяет сопоставленные эмодзи в HTML-тексте Telegram (теги и <code>/<pre> не трогает)."""
    _ensure()
    if not _MAP or not text:
        return text
    out: List[str] = []
    stack: List[str] = []
    for part in _TAG.split(text):
        if not part:
            continue
        if part.startswith("<") and part.endswith(">"):
            m = re.match(r"<(/?)([a-zA-Z-]+)", part)
            if m:
                closing, name = m.group(1), m.group(2).lower()
                if closing and name in stack:
                    while stack and stack.pop() != name:
                        pass
                elif not closing and not part.endswith("/>"):
                    stack.append(name)
            out.append(part)
            continue
        if any(t in stack for t in _NO_EMOJI_INSIDE):
            out.append(part)
            continue
        pos, buf = 0, []
        for start, end, em in _emoji_spans(part):
            eid = _MAP.get(_norm(em))
            if not eid:
                continue
            buf.append(part[pos:start])
            buf.append(f'<tg-emoji emoji-id="{eid}">{em}</tg-emoji>')
            pos = end
        buf.append(part[pos:])
        out.append("".join(buf))
    return "".join(out)


def button_icon(text: str) -> Optional[tuple]:
    """Если текст кнопки начинается с эмодзи из файла -> (id, текст_без_эмодзи)."""
    _ensure()
    if not buttons_enabled() or not text:
        return None
    for start, end, em in _emoji_spans(text):
        if start != 0:
            break
        eid = _MAP.get(_norm(em))
        rest = text[end:].lstrip()
        if eid and rest:
            return eid, rest
        break
    return None
