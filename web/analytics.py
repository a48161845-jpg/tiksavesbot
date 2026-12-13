"""
Аналитика панели: ряды по дням, неделям, месяцам, годам и за всё время.

Источник — готовые счётчики из store.data["stats"] (режимы d/n/m/y/all, их ведёт бот при
каждом событии), поэтому пересчитывать ничего не нужно: страница строится из словарей в памяти.
"""
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.helpers import msk_now
from core.storage import store

PERIODS: Tuple[Tuple[str, str], ...] = (
    ("day", "Дни"),
    ("week", "Недели"),
    ("month", "Месяцы"),
    ("year", "Годы"),
    ("all", "Всё время"),
)
PERIOD_KEYS = tuple(k for k, _ in PERIODS)

MONTHS_SHORT = ("янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек")
MONTHS_FULL = ("январь", "февраль", "март", "апрель", "май", "июнь",
               "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь")
MONTHS_GEN = ("января", "февраля", "марта", "апреля", "мая", "июня",
              "июля", "августа", "сентября", "октября", "ноября", "декабря")
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")

# сколько корзин показывать
DEFAULT_COUNTS = {"day": 30, "week": 12, "month": 12, "year": 6, "all": 36}
# в какой режим хранилища смотреть для периода
STORE_MODE = {"day": "d", "week": "n", "month": "m", "year": "y", "all": "m"}
# как называется «текущий» период
CURRENT_NAME = {"day": "Сегодня", "week": "Эта неделя", "month": "Этот месяц", "year": "Этот год", "all": "За всё время"}
PREVIOUS_NAME = {"day": "вчера", "week": "прошлой недели", "month": "прошлого месяца", "year": "прошлого года", "all": ""}


@dataclass
class Bucket:
    key: str
    label: str        # короткая подпись под столбцом
    full: str         # подпись для подсказки
    data: Dict[str, Any] = field(default_factory=dict)


def _dl(b: Dict[str, Any]) -> Dict[str, Any]:
    return (b or {}).get("downloads", {}) or {}


def _err(b: Dict[str, Any]) -> Dict[str, Any]:
    return (b or {}).get("errors", {}) or {}


def _int(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# метрика -> (название, функция(bucket) -> число, «рост — это плохо»)
METRICS: Dict[str, Tuple[str, Callable[[Dict[str, Any]], int], bool]] = {
    "errors": ("Ошибки", lambda b: _int(_err(b).get("total")), True),
    "video": ("Видео отправлено", lambda b: _int(_dl(b).get("video_sent")), False),
    "photo": ("Фото отправлено", lambda b: _int(_dl(b).get("photos_sent")), False),
    "audio": ("Звук отправлен", lambda b: _int(_dl(b).get("audio_sent")), False),
    "users": ("Новые пользователи", lambda b: _int((b or {}).get("users_new")), False),
    "stars": ("Stars", lambda b: _int((b or {}).get("stars_total")), False),
    "bans": ("Баны", lambda b: _int((b or {}).get("bans_total")), True),
}


def _stats_root() -> Dict[str, Any]:
    return store.data.get("stats", {}) or {}


def _get(mode: str, key: str) -> Dict[str, Any]:
    return ((_stats_root().get(mode, {}) or {}).get(key, {}) or {})


def _fmt_day(d: date, with_year: bool = True) -> str:
    base = f"{d.day} {MONTHS_GEN[d.month - 1]}"
    return f"{base} {d.year}" if with_year else base


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _iso_key(d: date) -> str:
    iso = d.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _first_month_with_data() -> Optional[Tuple[int, int]]:
    months = sorted((_stats_root().get("m", {}) or {}).keys())
    if months:
        try:
            y, m = months[0].split("-")
            return int(y), int(m)
        except ValueError:
            pass
    days = sorted((_stats_root().get("d", {}) or {}).keys())
    if days:
        try:
            y, m, _ = days[0].split("-")
            return int(y), int(m)
        except ValueError:
            pass
    return None


def _month_list(now: datetime, count: int) -> List[Tuple[int, int]]:
    out: List[Tuple[int, int]] = []
    y, m = now.year, now.month
    for _ in range(count):
        out.append((y, m))
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    out.reverse()
    return out


def buckets(period: str, now: Optional[datetime] = None, count: Optional[int] = None) -> List[Bucket]:
    """Корзины периода от старой к новой (последняя — текущая)."""
    now = now or msk_now()
    period = period if period in PERIOD_KEYS else "day"
    n = count or DEFAULT_COUNTS[period]
    today = now.date()
    out: List[Bucket] = []

    if period == "day":
        for i in range(n - 1, -1, -1):
            d = today - timedelta(days=i)
            key = d.strftime("%Y-%m-%d")
            label = str(d.day) if (d.day != 1 and i != n - 1) else f"{d.day} {MONTHS_SHORT[d.month - 1]}"
            full = f"{_fmt_day(d)}, {WEEKDAYS[d.weekday()]}"
            out.append(Bucket(key, label, full, _get("d", key)))
    elif period == "week":
        start = _week_start(today)
        for i in range(n - 1, -1, -1):
            mon = start - timedelta(weeks=i)
            sun = mon + timedelta(days=6)
            key = _iso_key(mon)
            label = f"{mon.day}.{mon.month:02d}"
            full = f"Неделя {mon.isocalendar().week}: {mon.day}.{mon.month:02d} – {sun.day}.{sun.month:02d}.{sun.year}"
            out.append(Bucket(key, label, full, _get("n", key)))
    elif period == "month":
        for (y, m) in _month_list(now, n):
            key = f"{y}-{m:02d}"
            out.append(Bucket(key, MONTHS_SHORT[m - 1], f"{MONTHS_FULL[m - 1].capitalize()} {y}", _get("m", key)))
    elif period == "year":
        years = sorted((_stats_root().get("y", {}) or {}).keys())
        first = now.year - n + 1
        if years:
            try:
                first = max(first, min(int(y) for y in years))
            except ValueError:
                pass
        for y in range(min(first, now.year), now.year + 1):
            key = str(y)
            out.append(Bucket(key, str(y), f"{y} год", _get("y", key)))
    else:  # all — помесячный тренд от первого месяца с данными
        first = _first_month_with_data()
        months = _month_list(now, n)
        if first:
            months = [ym for ym in months if ym >= first] or months[-1:]
        for (y, m) in months:
            key = f"{y}-{m:02d}"
            label = f"{MONTHS_SHORT[m - 1]} {str(y)[2:]}" if (m == 1 or ym_is_first(months, (y, m))) else MONTHS_SHORT[m - 1]
            out.append(Bucket(key, label, f"{MONTHS_FULL[m - 1].capitalize()} {y}", _get("m", key)))
    return out


def ym_is_first(months: List[Tuple[int, int]], ym: Tuple[int, int]) -> bool:
    return bool(months) and months[0] == ym


def all_time() -> Dict[str, Any]:
    return (_stats_root().get("all", {}) or {})


@dataclass
class Series:
    metric: str
    title: str
    buckets: List[Bucket]
    values: List[int]
    total: int                  # сумма по показанным корзинам
    current: int                # текущая корзина (для all — итог за всё время)
    previous: Optional[int]     # предыдущая корзина
    delta_pct: Optional[float]  # изменение к предыдущей, % (None — не с чем сравнивать)
    peak_label: str
    peak_value: int
    average: float
    bad_when_up: bool


def series(period: str, metric: str, now: Optional[datetime] = None) -> Series:
    title, fn, bad_up = METRICS.get(metric, METRICS["errors"])
    bs = buckets(period, now)
    vals = [fn(b.data) for b in bs]
    if period == "all":
        current = fn(all_time())
        previous = None
    else:
        current = vals[-1] if vals else 0
        previous = vals[-2] if len(vals) > 1 else None
    delta: Optional[float] = None
    if previous is not None:
        delta = ((current - previous) / previous * 100.0) if previous else (None if current == 0 else 100.0)
    peak_i = max(range(len(vals)), key=lambda i: vals[i]) if vals else 0
    shown_total = sum(vals)
    avg = (shown_total / len(vals)) if vals else 0.0
    return Series(
        metric=metric, title=title, buckets=bs, values=vals, total=shown_total,
        current=current, previous=previous, delta_pct=delta,
        peak_label=(bs[peak_i].full if bs else "—"), peak_value=(vals[peak_i] if vals else 0),
        average=avg, bad_when_up=bad_up,
    )


def delta_view(delta: Optional[float], bad_when_up: bool) -> Tuple[str, str]:
    """-> (текст, тон: ok|bad|mute)"""
    if delta is None:
        return "—", "mute"
    if abs(delta) < 0.5:
        return "без изменений", "mute"
    arrow = "▲" if delta > 0 else "▼"
    text = f"{arrow} {abs(delta):.0f}%"
    good = (delta < 0) if bad_when_up else (delta > 0)
    return text, ("ok" if good else "bad")


# ---------------------------------------------------------------- ошибки
def error_stage_series(period: str, now: Optional[datetime] = None) -> Tuple[List[Bucket], List[str], Dict[str, List[int]]]:
    """-> (корзины, стадии по убыванию, {стадия: [значение по корзинам]})."""
    bs = buckets(period, now)
    totals: Dict[str, int] = {}
    for b in bs:
        for stage, cnt in (_err(b.data).get("by_stage", {}) or {}).items():
            totals[stage] = totals.get(stage, 0) + _int(cnt)
    stages = [s for s, _ in sorted(totals.items(), key=lambda x: -x[1])]
    per_stage = {s: [_int((_err(b.data).get("by_stage", {}) or {}).get(s)) for b in bs] for s in stages}
    return bs, stages, per_stage


def error_distribution(period: str, now: Optional[datetime] = None) -> Tuple[Dict[str, int], Dict[str, int], int]:
    """Распределение по стадиям и типам исключений за выбранный период.
    Для «всё время» берутся настоящие итоговые счётчики, а не только показанные месяцы."""
    by_stage: Dict[str, int] = {}
    by_type: Dict[str, int] = {}
    if period == "all":
        e = _err(all_time())
        by_stage = {k: _int(v) for k, v in (e.get("by_stage", {}) or {}).items()}
        by_type = {k: _int(v) for k, v in (e.get("by_type", {}) or {}).items()}
        return by_stage, by_type, _int(e.get("total"))
    total = 0
    for b in buckets(period, now):
        e = _err(b.data)
        total += _int(e.get("total"))
        for k, v in (e.get("by_stage", {}) or {}).items():
            by_stage[k] = by_stage.get(k, 0) + _int(v)
        for k, v in (e.get("by_type", {}) or {}).items():
            by_type[k] = by_type.get(k, 0) + _int(v)
    return by_stage, by_type, total


def attempts(b: Dict[str, Any]) -> int:
    d = _dl(b)
    return _int(d.get("video_ops")) + _int(d.get("photo_ops"))


def error_rate(errors: int, attempts_count: int) -> Optional[float]:
    """Ошибок на 100 попыток скачивания; None — попыток не было."""
    if attempts_count <= 0:
        return None
    return errors / attempts_count * 100.0


def rows_table(period: str, metric: str = "errors", now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """Строки таблицы по корзинам (новые сверху) с долей ошибок."""
    out: List[Dict[str, Any]] = []
    for b in reversed(buckets(period, now)):
        errs = _int(_err(b.data).get("total"))
        att = attempts(b.data)
        stages = _err(b.data).get("by_stage", {}) or {}
        top_stage = max(stages.items(), key=lambda x: _int(x[1]))[0] if stages else ""
        out.append({
            "key": b.key, "full": b.full, "label": b.label,
            "errors": errs, "attempts": att, "rate": error_rate(errs, att),
            "top_stage": top_stage, "value": METRICS.get(metric, METRICS["errors"])[1](b.data),
            "users": _int(b.data.get("users_new")), "video": _int(_dl(b.data).get("video_sent")),
            "photo": _int(_dl(b.data).get("photos_sent")), "audio": _int(_dl(b.data).get("audio_sent")),
            "stars": _int(b.data.get("stars_total")), "bans": _int(b.data.get("bans_total")),
        })
    return out


def sparkline_values(metric: str, days: int = 14) -> List[int]:
    fn = METRICS[metric][1]
    return [fn(b.data) for b in buckets("day", count=days)]


# ---------------------------------------------------------------- последние ошибки
_ERR_CATS = ("dlerr", "pyerror", "providerfallback", "yt_dlp_outdated")


def recent_errors(limit: int = 30) -> List[Dict[str, Any]]:
    from core.log_events import parse_event, plain
    out: List[Dict[str, Any]] = []
    for ev in reversed(store.data.get("system_events", []) or []):
        if not isinstance(ev, dict) or ev.get("category") not in _ERR_CATS:
            continue
        parsed = parse_event(ev.get("category") or "", ev.get("detail") or "")
        fields = {lbl.lower(): val for _i, lbl, val in parsed["fields"] if lbl}
        title = parsed["title"] or ev.get("category", "")
        hint = ""
        try:
            from i18n.error_explain import explain_log_line
            hint = plain(explain_log_line(str(ev.get("detail") or "").split("\n")) or "")
        except Exception:
            hint = ""
        out.append({
            "ts": _int(ev.get("ts")), "category": ev.get("category"), "title": title,
            "is_limit": "лимит" in title.lower(),
            "user": parsed["user"], "url": parsed["url"],
            "stage": fields.get("стадия", ""), "type": fields.get("тип", ""),
            "reason": fields.get("причина", "") or parsed["text"][:200],
            "hint": hint,
        })
        if len(out) >= limit:
            break
    return out
