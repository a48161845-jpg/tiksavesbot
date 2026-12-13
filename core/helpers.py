"""
Вспомогательные функции: HTML-разметка, работа с датами/временем,
парсинг и нормализация TikTok-ссылок.
"""
import asyncio
import re
import time
from typing import Optional, Dict, Any, List

import aiohttp
from datetime import datetime, timezone, timedelta

from core.config import MSK_TZ, TIKTOK_RE, TIKTOK_SHORT_RE, YOUTUBE_RE, INSTAGRAM_RE, INSTAGRAM_SHARE_RE, VK_RE, PINTEREST_RE, TWITTER_RE, RUTUBE_RE, REDDIT_RE, ADMINS

# ================== HTML FORMATTING ==================
def html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def plain(s: str) -> str:
    """Убирает HTML-теги — для мест, где разметка не поддерживается (алерты callback.answer)."""
    return re.sub(r"<[^>]+>", "", s or "")

_TAG_GLUE_RE = re.compile(r"(?<=\S)(?=[#@])")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_TRAILING_TAGS_RE = re.compile(r"[ \t]+((?:[#@]\S+[ \t]*){2,})$")

def normalize_description(text: Optional[str]) -> Optional[str]:
    """
    Скрейперы/API (tikwm, yt-dlp и т.п.) иногда отдают описание с хэштегами,
    склеенными друг с другом и с текстом без пробелов — "текст#тег1#тег2"
    вместо "текст #тег1 #тег2". Расклеиваем: вставляем пробел перед каждым
    "#"/"@", если перед ним нет пробела, и схлопываем случайные повторные
    пробелы (переносы строк не трогаем).

    Дополнительно: если в конце описания идёт "хвост" из 2+ хэштегов/упоминаний
    подряд (частый паттерн — основной текст, потом блок тегов), отделяем его
    пустой строкой от текста, как обычно и выглядит в самих приложениях.
    """
    if not text:
        return text
    t = _TAG_GLUE_RE.sub(" ", text)
    t = _MULTI_SPACE_RE.sub(" ", t)
    m = _TRAILING_TAGS_RE.search(t)
    if m:
        t = t[: m.start()] + "\n\n" + m.group(1).strip()
    return t.strip()

def code(s: Any) -> str:
    return f"<code>{html_escape(str(s))}</code>"

def bold(s: Any) -> str:
    """Жирный текст: <b>текст</b>"""
    return f"<b>{html_escape(str(s))}</b>"

def italic(s: Any) -> str:
    """Курсив: <i>текст</i>"""
    return f"<i>{html_escape(str(s))}</i>"

def underline(s: Any) -> str:
    """Подчеркивание: <u>текст</u>"""
    return f"<u>{html_escape(str(s))}</u>"

def strikethrough(s: Any) -> str:
    """Зачеркивание: <s>текст</s>"""
    return f"<s>{html_escape(str(s))}</s>"

def link(text: str, url: str) -> str:
    """Ссылка: <a href='url'>текст</a>"""
    return f'<a href="{html_escape(url)}">{html_escape(text)}</a>'

def spoiler(s: Any) -> str:
    """Спойлер (скрытый текст): <tg-spoiler>текст</tg-spoiler>"""
    return f"<tg-spoiler>{html_escape(str(s))}</tg-spoiler>"

def to_html_simple(markup: str) -> str:
    t = html_escape(markup)
    # Подчеркивание: __текст__
    t = re.sub(r"__([^_]+)__", r"<u>\1</u>", t)
    # Жирный текст: **текст**
    t = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", t)
    # Курсив: *текст*
    t = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<i>\1</i>", t)
    # Моноширинный текст (бэкстики): `код`
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    # Ссылки: [текст](url)
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', t)
    # Зачеркивание: ~~текст~~
    t = re.sub(r"~~([^~]+)~~", r"<s>\1</s>", t)
    return t

# ================== TIME / DATE ==================
def now_msk_str() -> str:
    return datetime.now(tz=MSK_TZ).strftime("%d.%m.%Y %H:%M:%S МСК")

def msk_now() -> datetime:
    return datetime.now(tz=MSK_TZ)

def period_keys(dt: datetime) -> Dict[str, str]:
    day = dt.strftime("%Y-%m-%d")
    month = dt.strftime("%Y-%m")
    year = dt.strftime("%Y")
    iso = dt.isocalendar()
    week = f"{iso.year}-W{iso.week:02d}"
    return {"d": day, "n": week, "m": month, "y": year}

def week_range_str(dt: datetime) -> str:
    iso = dt.isocalendar()
    monday = datetime.fromisocalendar(iso.year, iso.week, 1).replace(tzinfo=MSK_TZ)
    sunday = monday + timedelta(days=6)
    return f"{monday.strftime('%d.%m.%Y')} - {sunday.strftime('%d.%m.%Y')}"

def parse_stats_mode(text: str) -> str:
    t = (text or "").strip().lower()
    if t in {"d", "n", "m", "y", "all"}:
        return t
    return "all"

def parse_date_token(text: str) -> Optional[datetime]:
    s = (text or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.replace(tzinfo=MSK_TZ)
        except ValueError:
            continue
    return None

def iter_day_keys(start_dt: datetime, end_dt: datetime) -> List[str]:
    start = start_dt.date()
    end = end_dt.date()
    if end < start:
        start, end = end, start
    out: List[str] = []
    cur = start
    while cur <= end:
        out.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return out

def format_msk(ts_unix: int) -> str:
    dt = datetime.fromtimestamp(ts_unix, tz=timezone.utc).astimezone(MSK_TZ)
    return dt.strftime("%d.%m.%Y %H:%M")

def ms_since(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)

# ================== MISC / DOMAIN HELPERS ==================
def clamp_reason(e: Exception, limit: int = 220) -> str:
    s = str(e).strip() or e.__class__.__name__
    s = s.replace("\n", " ").replace("\r", " ")
    if len(s) > limit:
        s = s[:limit - 3] + "..."
    return s

def exc_type_name(e: Exception) -> str:
    """Имя класса исключения — для подробных логов ошибок."""
    return e.__class__.__name__

def is_admin(uid: int) -> bool:
    from core.storage import store
    return uid in ADMINS or uid in store.data.get("admins_extra", [])

def is_super_admin(uid: int) -> bool:
    if uid in ADMINS:
        return True
    from core.storage import store
    profile = store.get_bot_admin_profile(uid)
    return profile.get("role") == "super"

def has_bot_permission(uid: int, permission: str) -> bool:
    """Единая проверка прав бота и веб-панели по Telegram-профилю."""
    if is_super_admin(uid):
        return True
    from core.storage import store
    if uid not in store.data.get("admins_extra", []):
        return False
    profile = store.get_bot_admin_profile(uid)
    if not profile:
        return False
    if profile.get("role") == "super":
        return True
    perms = profile.get("perms") or []
    return isinstance(perms, (list, tuple, set)) and permission in perms

def is_tiktok(text: str) -> bool:
    return bool(TIKTOK_RE.search(text or ""))

def extract_tiktok_url(text: str) -> Optional[str]:
    if not text:
        return None
    # Берём первую TikTok-ссылку из текста, даже если перед ней есть другие ссылки.
    for m in re.finditer(r"https?://\S+", text):
        url = m.group(0)
        if is_tiktok(url):
            return url
    # maybe without scheme
    m2 = TIKTOK_RE.search(text)
    if m2:
        url = text[m2.start():].split()[0]
        if not url.startswith("http"):
            url = "https://" + url
        return url
    return None

def normalize_tiktok_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return u
    if u[0] in "<([" and u[-1] in ">)]":
        u = u[1:-1].strip()
    while u and u[-1] in ".,;!?)\"]}":
        u = u[:-1]
    if not u.startswith("http"):
        u = "https://" + u
    if TIKTOK_RE.search(u):
        # трекинговые параметры (?_r=1&u_code=...) tikwm/yt-dlp только мешают
        u = u.split("?", 1)[0].split("#", 1)[0]
        u = _fix_empty_tiktok_nick(u)
    return u

_TT_VIDEO_ID_RE = re.compile(r"/(?:video|photo|v)/(\d{8,})")

# Полный путь поста: /@user/video/ID, /@user/photo/ID, /video/ID (без ника) и
# мобильная форма m.tiktok.com/v/ID.html
_TT_POST_PATH_RE = re.compile(
    r"(?:tiktok\.com/@([^/?#]+)/(video|photo|v)/(\d{8,})"
    r"|tiktok\.com/(video|photo)/(\d{8,})"
    r"|tiktok\.com/v/(\d{8,})\.html)",
    re.I,
)
# Короткие/шаринговые ссылки: tiktok.com/t/CODE, tt.site/t/CODE и просто
# tiktok.com/CODE/ (так TikTok отдаёт «Поделиться» в мобильном приложении).
_TT_SHARE_PATH_RE = re.compile(
    r"^https?://(?:[a-z0-9-]+\.)?(?:tiktok\.com|tt\.site)/(?:t/)?([A-Za-z0-9_-]{5,})/?(?:[?#].*)?$",
    re.I,
)
# Служебные разделы, которые не являются постом (иначе /in/about и /404
# улетали в API как «видео» и получали Url parsing is failed).
_TT_RESERVED_PATHS = {
    "about", "in", "login", "signup", "upload", "download", "foryou", "following",
    "explore", "search", "tag", "music", "discover", "live", "trending", "settings",
    "legal", "privacy", "terms", "help", "feedback", "messages", "notifications",
    "profile", "embed", "oembed", "share", "video", "photo", "t", "api", "404",
}

def _fix_empty_tiktok_nick(url: str) -> str:
    """TikTok отдаёт битые ссылки вида /@/video/ID (пустой ник) — подставляем
    технический ник: маршрутизация у TikTok идёт по ID видео, ник косметический."""
    return re.sub(r"(tiktok\.com)/@/(?=(?:video|photo|v)/)", r"\1/@i/", url or "", flags=re.I)

def tiktok_post_parts(url: str) -> Optional[Dict[str, str]]:
    """Разбирает ссылку на пост TikTok -> {"user", "kind", "id"} или None."""
    u = _fix_empty_tiktok_nick(url or "")
    m = _TT_POST_PATH_RE.search(u)
    if not m:
        return None
    if m.group(3):
        user, kind, vid = m.group(1), m.group(2), m.group(3)
    elif m.group(5):
        user, kind, vid = "i", m.group(4), m.group(5)
    else:
        user, kind, vid = "i", "video", m.group(6)
    return {"user": user or "i", "kind": (kind or "video").lower(), "id": vid}

def canonical_tiktok_url(url: str) -> Optional[str]:
    """Приводит ссылку к каноническому виду https://www.tiktok.com/@user/video/ID.

    Возвращает None для не-постов (профиль, /in/about, /404, поиск и т.п.).
    Короткие ссылки (tiktok.com/t/…, tiktok.com/CODE/) возвращаются как есть —
    их нужно сначала раскрыть редиректом.
    """
    u = (url or "").strip()
    if not u:
        return None
    if not u.startswith("http"):
        u = "https://" + u
    if not TIKTOK_RE.search(u):
        return None
    parts = tiktok_post_parts(u)
    if parts:
        return f"https://www.tiktok.com/@{parts['user']}/{parts['kind']}/{parts['id']}"
    m = _TT_SHARE_PATH_RE.match(u)
    if m and m.group(1).lower() not in _TT_RESERVED_PATHS and not m.group(1).startswith("@"):
        return u.split("?", 1)[0].split("#", 1)[0]
    return None

def is_tiktok_post_url(url: str) -> bool:
    """Ссылка ведёт на конкретное видео/фото (или на короткую ссылку, которую можно раскрыть)."""
    return canonical_tiktok_url(url) is not None

def extract_tiktok_video_id(url: str) -> Optional[str]:
    parts = tiktok_post_parts(url)
    if parts:
        return parts["id"]
    m = _TT_VIDEO_ID_RE.search(url or "")
    return m.group(1) if m else None

def is_tiktok_short_url(url: str) -> bool:
    if TIKTOK_SHORT_RE.match(url or ""):
        return True
    m = _TT_SHARE_PATH_RE.match((url or "").strip())
    return bool(m and m.group(1).lower() not in _TT_RESERVED_PATHS and not m.group(1).startswith("@"))

def is_youtube(text: str) -> bool:
    return bool(YOUTUBE_RE.search(text or ""))

def extract_youtube_url(text: str) -> Optional[str]:
    if not text:
        return None
    m = re.search(r"https?://\S+", text)
    if m:
        url = m.group(0)
        return url if is_youtube(url) else None
    # maybe without scheme
    m2 = YOUTUBE_RE.search(text)
    if m2:
        url = text[m2.start():].split()[0]
        if not url.startswith("http"):
            url = "https://" + url
        return url
    return None

def normalize_youtube_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return u
    if u[0] in "<([" and u[-1] in ">)]":
        u = u[1:-1].strip()
    while u and u[-1] in ".,;!?)\"]}":
        u = u[:-1]
    if not u.startswith("http"):
        u = "https://" + u
    # В отличие от TikTok, у YouTube query-параметры значимы (?v=ID) —
    # обрезать их нельзя, поэтому просто возвращаем как есть после очистки.
    return u

def is_instagram(text: str) -> bool:
    return bool(INSTAGRAM_RE.search(text or ""))

def is_vk(text: str) -> bool:
    return bool(VK_RE.search(text or ""))

def is_pinterest(text: str) -> bool:
    return bool(PINTEREST_RE.search(text or ""))


def is_twitter(text: str) -> bool:
    return bool(TWITTER_RE.search(text or ""))


def is_rutube(text: str) -> bool:
    return bool(RUTUBE_RE.search(text or ""))

# (platform, regex) — порядок важен только для читаемости, паттерны не пересекаются.
_OTHER_PLATFORMS = (
    ("instagram", INSTAGRAM_RE),
    ("vk", VK_RE),
    ("pinterest", PINTEREST_RE),
    ("twitter", TWITTER_RE),
    ("rutube", RUTUBE_RE),
    ("reddit", REDDIT_RE),
)

def detect_other_platform(text: str) -> Optional[str]:
    """Платформа из набора «через yt-dlp» (кроме YouTube) или None."""
    for name, rx in _OTHER_PLATFORMS:
        if rx.search(text or ""):
            return name
    return None

def is_other_source(text: str) -> bool:
    """Instagram / VK / Pinterest / X / Rutube / Reddit — всё, что идёт через тот же движок, что и YouTube."""
    return detect_other_platform(text) is not None

_TW_MIRRORS_RE = re.compile(r"://(?:www\.|mobile\.|m\.)?(?:fxtwitter|vxtwitter|fixupx)\.com/", re.I)

_RUTUBE_ID_RE = re.compile(r"rutube\.ru/(video/private|video|play/embed|embed|shorts)/([0-9a-f]{32})", re.I)

def _norm_rutube(url: str) -> str:
    """shorts/embed -> обычная страница видео; private сохраняем вместе с ключом ?p=…"""
    m = _RUTUBE_ID_RE.search(url)
    if not m:
        return url
    kind, vid = m.group(1).lower(), m.group(2).lower()
    if kind == "video/private":
        q = re.search(r"[?&]p=([\w-]+)", url)
        return f"https://rutube.ru/video/private/{vid}/" + (f"?p={q.group(1)}" if q else "")
    return f"https://rutube.ru/video/{vid}/"

def _fix_other_url(url: str) -> str:
    # зеркала X (fxtwitter и т.п.) yt-dlp не знает — возвращаем настоящий домен
    url = _TW_MIRRORS_RE.sub("://twitter.com/", url)
    if RUTUBE_RE.search(url):
        return _norm_rutube(url)
    return url

def extract_other_source_url(text: str) -> Optional[str]:
    u = _extract_other_source_url_raw(text)
    return _fix_other_url(u) if u else u

def _extract_other_source_url_raw(text: str) -> Optional[str]:
    if not text:
        return None
    for m in re.finditer(r"https?://\S+", text):
        url = m.group(0).rstrip(").,;]>\"'")
        if is_other_source(url):
            return url
    for _name, rx in _OTHER_PLATFORMS:
        m2 = rx.search(text)
        if m2:
            url = text[m2.start():].split()[0]
            if not url.startswith("http"):
                url = "https://" + url
            return url
    return None

async def _tiktok_oembed_url(session: aiohttp.ClientSession, url: str) -> Optional[str]:
    """Запасной способ раскрыть короткую ссылку: oEmbed TikTok отдаёт id и автора даже тогда, когда
    обычный редирект с IP сервера не проходит."""
    from downloaders.tiktok_live import url_from_oembed
    try:
        async with session.get("https://www.tiktok.com/oembed", params={"url": url},
                               headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
                               timeout=aiohttp.ClientTimeout(total=10)) as r:
            if r.status != 200:
                return None
            return url_from_oembed(await r.json(content_type=None))
    except Exception:
        return None


_TT_UA_MOBILE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                 "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
_TT_UA_DESKTOP = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")


async def _tiktok_follow(session: aiohttp.ClientSession, url: str, ua: str) -> str:
    """Один заход по ссылке: возвращает ссылку на пост, если она нашлась (в редиректе или в HTML), иначе ''."""
    headers = {"User-Agent": ua, "Accept": "text/html,*/*", "Accept-Language": "en-US,en;q=0.8"}
    async with session.get(url, headers=headers, allow_redirects=True,
                           timeout=aiohttp.ClientTimeout(total=8)) as resp:
        final = str(resp.url)
        if extract_tiktok_video_id(final):
            return final
        body = (await resp.content.read(200_000)).decode("utf-8", "ignore")
        m = re.search(r"https?://(?:www\.)?tiktok\.com/@[^\"'\s<>?]+/(?:video|photo)/\d+", body)
        return m.group(0) if m else ""


async def resolve_tiktok_redirect(session: aiohttp.ClientSession, url: str) -> str:
    """Раскрывает короткую ссылку (vt./vm./tiktok.com/t/ /tt.site/t/) в полный URL видео.

    Иногда TikTok отправляет серверы на главную страницу (блок IP / капча). Поэтому пробуем несколько
    путей: сама ссылка с мобильным и десктопным User-Agent, а для /t/<код> — ещё vm./vt.-варианты с тем же
    кодом, затем oEmbed. Если пост найти не удалось — возвращаем исходную ссылку (а не главную страницу)."""
    candidates = [(url, _TT_UA_MOBILE)]
    m = re.match(r"https?://(?:[a-z0-9-]+\.)?tiktok\.com/t/([A-Za-z0-9]+)", url or "", re.I)
    if m:
        code_ = m.group(1)
        candidates += [(f"https://vm.tiktok.com/{code_}/", _TT_UA_MOBILE), (url, _TT_UA_DESKTOP),
                       (f"https://vt.tiktok.com/{code_}/", _TT_UA_DESKTOP)]
    else:
        candidates.append((url, _TT_UA_DESKTOP))
    for cand, ua in candidates:
        try:
            found = await _tiktok_follow(session, cand, ua)
        except Exception:
            continue
        if found:
            return found
    # редирект не помог (блок IP, капча) — пробуем oEmbed
    via = await _tiktok_oembed_url(session, url)
    return via if via and extract_tiktok_video_id(via) else url


def is_homepage_link(url: str) -> bool:
    """Ссылка ведёт на главную страницу сайта (https://www.pinterest.com/, tiktok.com/?_r=1), а не на пост."""
    from urllib.parse import urlparse
    u = (url or "").strip()
    if not u:
        return False
    p = urlparse(u if "://" in u else "https://" + u)
    return bool(p.netloc) and p.path.strip("/") == ""


def is_group_chat(message) -> bool:
    """Сообщение пришло из группы/супергруппы (а не из личного чата с ботом)."""
    chat = getattr(message, "chat", None)
    return getattr(chat, "type", "private") in ("group", "supergroup")


def has_supported_link(text: str) -> bool:
    """В тексте есть ссылка на любую поддерживаемую площадку."""
    return bool(is_tiktok(text) or is_youtube(text) or is_other_source(text))


def is_download_message(text: str) -> bool:
    return is_tiktok(text)

def is_chatty_message(text: str) -> bool:
    if not text:
        return False
    if text.startswith("/"):
        return False
    if is_tiktok(text):
        return False
    return True

# ================== DURATION PARSING (для /ban) ==================
_DUR_RE = re.compile(r"(?i)(\d+)\s*([dhm])")

def parse_duration(s: str) -> int:
    if not s:
        raise ValueError("empty duration")
    total = 0
    for num, unit in _DUR_RE.findall(s.replace(" ", "")):
        n = int(num)
        u = unit.lower()
        if u == "d":
            total += n * 86400
        elif u == "h":
            total += n * 3600
        elif u == "m":
            total += n * 60
    if total <= 0:
        raise ValueError("bad duration")
    return total


def _empty_period_bucket() -> dict:
    return {
        "users_new": 0,
        "downloads": {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0},
        "errors": {"total": 0, "by_stage": {}, "by_type": {}},
        "bans_total": 0,
        "stars_total": 0,
    }


async def resolve_generic_redirect(url: str, timeout: float = 10.0) -> str:
    """Раскрывает короткую ссылку — возвращает финальный URL или исходный."""
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                allow_redirects=True,
                timeout=aiohttp.ClientTimeout(total=timeout),
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36"},
            ) as resp:
                return str(resp.url) or url
    except Exception:
        return url


_IG_FINAL_RE = re.compile(r"instagram\.com/(?:[A-Za-z0-9_.]+/)?(?:reel|reels|p|tv)/[A-Za-z0-9_-]+", re.I)
_IG_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 "
          "(KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1")


async def resolve_instagram_share(url: str, timeout: float = 12.0) -> str:
    """instagram.com/share/<код> -> реальная ссылка на рилс/пост. Если раскрыть не вышло — исходная.
    Ссылку собираем вручную по редиректам (без cookies Instagram отдаёт 302 на /reel/<id>/ или /p/<id>/)."""
    if not INSTAGRAM_SHARE_RE.search(url or ""):
        return url
    try:
        async with aiohttp.ClientSession(headers={"User-Agent": _IG_UA}) as session:
            cur = url if url.startswith("http") else "https://" + url
            for _ in range(6):
                async with session.get(cur, allow_redirects=False,
                                       timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    loc = resp.headers.get("Location")
                    if resp.status in (301, 302, 303, 307, 308) and loc:
                        cur = loc if loc.startswith("http") else "https://www.instagram.com" + loc
                        # без входа Instagram иногда ведёт на /accounts/login/?next=/reel/<id>/ — берём путь из next
                        from urllib.parse import parse_qs, unquote, urlparse
                        if "/accounts/login" in cur:
                            nxt = unquote((parse_qs(urlparse(cur).query).get("next") or [""])[0])
                            if nxt:
                                cur = "https://www.instagram.com" + nxt
                        m = _IG_FINAL_RE.search(cur)
                        if m and "/share/" not in cur:
                            return "https://www." + m.group(0) + "/"
                        continue
                    body = await resp.text(errors="ignore") if resp.status == 200 else ""
                    m = re.search(r'(?:og:url"\s+content="|canonical"\s+href=")(https://www\.instagram\.com/[^"]+)', body)
                    if m and "/share/" not in m.group(1):
                        return m.group(1)
                    break
    except Exception:
        pass
    return url


async def cancel_and_wait(tasks) -> None:
    """
    Отменяет фоновые задачи и дожидается их завершения, НЕ пробрасывая их CancelledError наружу.
    Нужна при остановке бота: CancelledError — BaseException, его не ловит `suppress(Exception)`,
    и он обрывал блок finally (терялось сообщение «Бот остановлен», сохранение данных, закрытие БД).
    """
    alive = [t for t in tasks if t is not None]
    for t in alive:
        if not t.done():
            t.cancel()
    if alive:
        await asyncio.gather(*alive, return_exceptions=True)


def fmt_date_msk(ts: int) -> str:
    """Unix-время -> «ДД.ММ.ГГГГ» по Москве."""
    from datetime import datetime, timedelta, timezone
    return datetime.fromtimestamp(int(ts), tz=timezone(timedelta(hours=3))).strftime("%d.%m.%Y")


# Площадки, которые показываем в статистике «по источникам». Всё остальное (способ скачивания, запасной провайдер)
# — это деталь реализации и не должно попадать в счётчики как отдельный «источник».
SOURCE_PLATFORMS = ("tiktok", "youtube", "instagram", "vk", "twitter", "pinterest", "rutube", "reddit")


def normalize_source(src) -> str:
    """
    «tiktok_ytdlp_fallback» -> «tiktok», «instagram-mirror» -> «instagram», «twitter-fx» -> «twitter», «x» -> «twitter».
    Раньше внутренние названия способов скачивания попадали в статистику как отдельные «платформы».
    """
    s = str(src or "").strip().lower()
    if not s:
        return "unknown"
    for p in SOURCE_PLATFORMS:
        if s == p or s.startswith(p + "_") or s.startswith(p + "-"):
            return p
    if s == "x" or s.startswith(("x_", "x-")):
        return "twitter"
    return s
