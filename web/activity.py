"""
Глубокая аналитика активности: часы, дни недели, топы пользователей / платформ / ссылок.
Источник — история скачиваний (store.data["history"], до 300 записей на человека, с точным временем).
"""
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from core.config import MSK_TZ
from core.storage import store
from web.analytics import MONTHS_FULL, MONTHS_GEN, WEEKDAYS

SOURCE_RU = {"tiktok": "TikTok", "youtube": "YouTube", "instagram": "Instagram", "vk": "VK", "pinterest": "Pinterest",
             "twitter": "X / Twitter", "rutube": "Rutube", "reddit": "Reddit"}


def iter_downloads(start: float = 0, end: float = 1e18):
    """(ts, uid, source, kind, url) за период. Время — МСК-часы считаются на стороне вызывающего."""
    for uid, items in (store.data.get("history", {}) or {}).items():
        for h in items:
            ts = int(h.get("ts") or 0)
            if start <= ts < end:
                yield ts, int(uid), str(h.get("s") or "other"), str(h.get("k") or "video"), str(h.get("u") or "")


def bucket_range(period: str, key: str) -> Optional[Tuple[float, float, str]]:
    """Ключ корзины статистики -> (начало, конец, подпись). None — ключ не разобран."""
    try:
        if period == "day":
            d = datetime.strptime(key, "%Y-%m-%d").replace(tzinfo=MSK_TZ)
            return d.timestamp(), (d + timedelta(days=1)).timestamp(), f"{d.day} {MONTHS_GEN[d.month - 1]} {d.year}, {WEEKDAYS[d.weekday()]}"
        if period == "week":
            y, w = key.split("-W")
            d = datetime.fromisocalendar(int(y), int(w), 1).replace(tzinfo=MSK_TZ)
            e = d + timedelta(days=7)
            return d.timestamp(), e.timestamp(), f"Неделя {int(w)}: {d.day}.{d.month:02d} – {(e - timedelta(days=1)).day}.{(e - timedelta(days=1)).month:02d}.{e.year}"
        if period == "month":
            y, m = key.split("-")
            d = datetime(int(y), int(m), 1, tzinfo=MSK_TZ)
            e = datetime(int(y) + (int(m) == 12), int(m) % 12 + 1, 1, tzinfo=MSK_TZ)
            return d.timestamp(), e.timestamp(), f"{MONTHS_FULL[int(m) - 1].capitalize()} {y}"
        if period == "year":
            d = datetime(int(key), 1, 1, tzinfo=MSK_TZ)
            return d.timestamp(), datetime(int(key) + 1, 1, 1, tzinfo=MSK_TZ).timestamp(), f"{key} год"
    except (ValueError, KeyError):
        return None
    return None


def analyze(start: float = 0, end: float = 1e18) -> Dict[str, Any]:
    hours = [0] * 24
    weekdays = [0] * 7
    heat = [[0] * 24 for _ in range(7)]
    days: Dict[str, int] = {}
    users: Dict[int, int] = {}
    sources: Dict[str, int] = {}
    kinds: Dict[str, int] = {}
    links: Dict[str, int] = {}
    total = 0
    for ts, uid, src, kind, url in iter_downloads(start, end):
        dt = datetime.fromtimestamp(ts, MSK_TZ)
        hours[dt.hour] += 1
        weekdays[dt.weekday()] += 1
        heat[dt.weekday()][dt.hour] += 1
        dk = dt.strftime("%Y-%m-%d")
        days[dk] = days.get(dk, 0) + 1
        users[uid] = users.get(uid, 0) + 1
        sources[SOURCE_RU.get(src, src)] = sources.get(SOURCE_RU.get(src, src), 0) + 1
        kinds[kind] = kinds.get(kind, 0) + 1
        if url:
            m = re.search(r"/(?:video|photo|reel|reels|p|tv|shorts|status|pin|clip)/?([\w.-]{4,})", url) or re.search(r"youtu\.be/([\w-]{6,})", url)
            key = url.split("?")[0] if not m else url.split("?")[0]
            links[key] = links.get(key, 0) + 1
        total += 1
    return {"total": total, "hours": hours, "weekdays": weekdays, "heat": heat, "days": days, "users": users,
            "sources": sources, "kinds": kinds, "links": links}


def top(d: Dict[Any, int], n: int = 10) -> List[Tuple[Any, int]]:
    return sorted(d.items(), key=lambda x: -x[1])[:n]


def peak_text(hours: List[int]) -> str:
    if not any(hours):
        return "данных пока нет"
    h = max(range(24), key=lambda i: hours[i])
    return f"{h:02d}:00–{(h + 1) % 24:02d}:00 (МСК)"


def best_window(hours: List[int], width: int = 3) -> str:
    """Три самых людных часа подряд — удобно выбирать время для рассылки."""
    if not any(hours):
        return "—"
    best = max(range(24), key=lambda i: sum(hours[(i + j) % 24] for j in range(width)))
    return f"{best:02d}:00–{(best + width) % 24:02d}:00"
