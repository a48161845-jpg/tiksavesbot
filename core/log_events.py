"""
Каталог событий бота и разбор их текста в структуру.

Зачем: события пишутся как HTML-строки для Telegram («🎬 Категория: <b>…</b>», ссылки,
<code>…</code>). Для сайта это нечитаемо, поэтому здесь строка превращается в поля:
заголовок, пользователь (id + имя), ссылка и остальные «ключ — значение».
Разбор работает и для старых записей, сохранённых до появления этого модуля.

Здесь же — единый список того, что уходит в Telegram-канал логов. Всё остальное
остаётся только на сайте.
"""
import html
import re
from typing import Any, Dict, List, Optional, Tuple

# категория -> (иконка, название, тон: ok|info|warn|bad|gold|mute)
EVENT_META: Dict[str, Tuple[str, str, str]] = {
    "user": ("👋", "Новый пользователь", "ok"),
    "userstats": ("📊", "Статистика пользователя", "mute"),
    "help": ("❓", "Открыта помощь", "mute"),
    "support": ("🆘", "Поддержка", "info"),
    "donate_open": ("💛", "Открыт донат", "gold"),
    "stars": ("⭐", "Оплата Stars", "gold"),
    "ownergift": ("🎁", "Подарок владельцу", "gold"),
    "videodl": ("🎬", "Скачивание видео", "info"),
    "audiodl": ("🎵", "Скачивание музыки", "info"),
    "photodl": ("🖼", "Скачивание фото", "info"),
    "dlerr": ("💥", "Ошибка", "bad"),
    "pyerror": ("🐞", "Сбой в коде", "bad"),
    "providerfallback": ("🔀", "Смена провайдера", "warn"),
    "yt_dlp_outdated": ("🧩", "yt-dlp устарел", "warn"),
    "gate_ban": ("🚫", "Сообщение от забаненного", "mute"),
    "gate_spam": ("⚠️", "Спам / флуд", "warn"),
    "spamstrike": ("⚠️", "Страйк за спам", "warn"),
    "dlstrike": ("⚠️", "Страйк за скачивания", "warn"),
    "photostrike": ("⚠️", "Страйк за фото", "warn"),
    "autoban": ("⛔", "Авто-бан", "bad"),
    "userban": ("🔨", "Бан", "bad"),
    "userunban": ("🕊", "Разбан", "ok"),
    "adminadd": ("🛡", "Админ добавлен", "info"),
    "admindel": ("🛡", "Админ удалён", "warn"),
    "broadcast": ("📣", "Рассылка", "info"),
    "admin": ("👑", "Действие админа", "info"),
    "runtime": ("📟", "Служебное сообщение", "mute"),
    "botstart": ("🚀", "Бот запущен", "ok"),
    "botstop": ("🛑", "Бот остановлен", "warn"),
    "web": ("🖥", "Веб-панель", "info"),
}

# Что уходит в Telegram-канал логов: донат, новые пользователи, ошибки, запуск и остановка бота.
# Всё остальное (скачивания, баны, рассылки, открытие экранов) — только на сайте.
CHANNEL_CATEGORIES = frozenset({
    "user",       # кто-то пришёл (новый пользователь)
    "stars",      # кто-то задонатил / купил Premium
    "ownergift",  # кто-то подарил подарок владельцу
    "dlerr",      # ошибки скачивания
    "pyerror",    # падения кода (traceback — только на сайте)
})
# Запуск и остановка бота приходят в канал (False — только в журнал на сайте).
CHANNEL_RUNTIME_NOTICES = True

TONES = ("ok", "info", "warn", "bad", "gold", "mute")

_TAG_RE = re.compile(r"<[^>]*>")
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>\"']+")
_CODE_NUM_RE = re.compile(r"<code>\s*(-?\d{4,})\s*</code>")
_TME_RE = re.compile(r"https?://t\.me/([A-Za-z0-9_]{3,})")
_TGUSER_RE = re.compile(r"tg://user\?id=(\d+)")
_LINE_RE = re.compile(r"^\s*(?P<icon>[^\w\s<>]{1,8}(?:\ufe0f)?)?\s*(?P<label>[^:<>\n]{1,40}?):\s*(?P<value>.*)$")


def plain(text: Any) -> str:
    """HTML-строка лога -> обычный текст (теги убраны, сущности раскодированы)."""
    value = str(text or "")
    value = _BR_RE.sub("\n", value)
    value = re.sub(r"</(?:p|div|li)\s*>", "\n", value, flags=re.IGNORECASE)
    value = _TAG_RE.sub("", value)
    return html.unescape(value).strip()


def meta_for(category: str) -> Tuple[str, str, str]:
    cat = (category or "").strip()
    return EVENT_META.get(cat, ("📄", cat or "Событие", "mute"))


def tone_for(category: str) -> str:
    return meta_for(category)[2]


def _split_user(raw_html: str) -> Dict[str, Any]:
    """Достаёт id / @username / имя из куска вида <a href=…>@name</a> (<code>123</code>)."""
    uid: Optional[int] = None
    m = _CODE_NUM_RE.search(raw_html)
    if m:
        uid = int(m.group(1))
    else:
        m2 = _TGUSER_RE.search(raw_html)
        if m2:
            uid = int(m2.group(1))
    username = ""
    m3 = _TME_RE.search(raw_html)
    if m3:
        username = m3.group(1)
    name = plain(raw_html)
    name = re.sub(r"\(\s*-?\d{4,}\s*\)\s*$", "", name).strip()
    if not name and username:
        name = "@" + username
    return {"id": uid, "username": username, "name": name}


def parse_event(category: str, detail: Any) -> Dict[str, Any]:
    """
    -> {"title", "user": {...}|None, "url", "fields": [(icon, label, text)], "text"}
    `text` — полностью очищенный текст (для поиска и CSV), `fields` — остальные пары.
    """
    raw = str(detail or "")
    traceback_text = ""
    if "\n[traceback]\n" in raw:  # полный traceback хранится после маркера
        raw, traceback_text = raw.split("\n[traceback]\n", 1)
    raw = _BR_RE.sub("\n", raw)
    title = ""
    user: Optional[Dict[str, Any]] = None
    url = ""
    fields: List[Tuple[str, str, str]] = []
    free: List[str] = []

    for line in raw.split("\n"):
        if not line.strip():
            continue
        m = _LINE_RE.match(plain(line)) if ":" in line else None
        if not m:
            text = plain(line)
            if text:
                free.append(text)
            continue
        icon = (m.group("icon") or "").strip()
        label = m.group("label").strip()
        # значение берём из исходного HTML строки — там ссылки и <code>
        html_value = line.split(":", 1)[1] if ":" in line else ""
        # для строк с URL двоеточие встречается в самом адресе: делим по первой паре «label:»
        lm = re.match(r"^\s*[^<>:\n]*?" + re.escape(label) + r"\s*:\s*(.*)$", line, re.DOTALL)
        if lm:
            html_value = lm.group(1)
        value = plain(html_value)
        low = label.lower()
        if low == "категория":
            title = value
        elif "user" in low or low in ("кто", "от кого (реально)", "пользователь", "админ"):
            parsed = _split_user(html_value)
            if user is None and (parsed["id"] or parsed["name"]):
                user = parsed
            else:
                fields.append((icon, label, value))
        elif low in ("ссылка", "url", "link"):
            found = _URL_RE.search(value)
            if found and not url:
                url = found.group(0)
            elif value and value != "-":
                fields.append((icon, label, value))
        else:
            if value and value != "-":
                fields.append((icon, label, value))
            elif not value and icon:
                free.append(f"{icon} {label}")
    # строки без «ключ: значение» (например «🚀 Старт») — как отдельные заметки
    for note in free:
        fields.append(("", "", note))

    text = plain(raw)
    return {"title": title, "user": user, "url": url, "fields": fields, "text": text,
            "traceback": html.unescape(traceback_text).strip()}


def summarize(category: str, detail: Any, limit: int = 160) -> str:
    """Короткая одна строка для списков и уведомлений."""
    parsed = parse_event(category, detail)
    bits: List[str] = []
    if parsed["title"]:
        bits.append(parsed["title"])
    user = parsed["user"]
    if user:
        bits.append(user["name"] or str(user["id"] or ""))
    for _icon, label, value in parsed["fields"]:
        if label and value:
            bits.append(f"{label}: {value}")
        elif value:
            bits.append(value)
    if parsed["url"]:
        bits.append(parsed["url"])
    out = " · ".join(b for b in bits if b)
    return out if len(out) <= limit else out[: limit - 1] + "…"
