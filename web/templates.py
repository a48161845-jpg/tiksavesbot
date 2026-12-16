"""
HTML-шаблоны сайта и админ-панели. Без Jinja2: всё собирается строками, а любые
пользовательские данные проходят через esc().

Стили и скрипты лежат в web/static (app.css, app.js, theme.js) и подключаются как внешние
файлы — поэтому в CSP нет 'unsafe-inline', а шрифты Inter / Unbounded / JetBrains Mono отдаются
с самого сервера (раньше шрифтов не было вовсе).
"""
import hashlib
import html
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Sequence

from core.config import (
    BOT_SHARE_URL, BOT_USERNAME, MSK_TZ, PREMIUM_PLANS, SUPPORT_USERNAME,
    WEB_PUBLIC_URL,
)
from web.permissions import effective_perms

_STATIC = Path(__file__).with_name("static")


def asset_version() -> str:
    """Короткий хэш app.css/app.js — браузер перекачает файлы только после правок."""
    h = hashlib.sha1()
    for name in ("app.css", "app.js", "theme.js"):
        try:
            h.update((_STATIC / name).read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:10]


_ASSET_V = asset_version()


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def fmt_ts(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(int(ts), MSK_TZ).strftime("%d.%m.%Y %H:%M")
    except Exception:
        return "—"


def fmt_num(value: Any) -> str:
    try:
        return f"{int(value):,}".replace(",", " ")
    except Exception:
        return "0"


# ------------------------------------------------------------------ иконки
_ICONS = {
    "dashboard": '<rect x="3" y="3" width="7" height="9" rx="1.5"/><rect x="14" y="3" width="7" height="5" rx="1.5"/><rect x="14" y="12" width="7" height="9" rx="1.5"/><rect x="3" y="16" width="7" height="5" rx="1.5"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.6-3.6 3.2-5.5 6.5-5.5s5.9 1.9 6.5 5.5"/><circle cx="17.5" cy="9" r="2.5"/><path d="M17 14.2c2.4.3 4 1.9 4.5 4.8"/>',
    "bans": '<circle cx="12" cy="12" r="9"/><path d="m5.6 5.6 12.8 12.8"/>',
    "premium": '<path d="M6 3h12l4 6-10 12L2 9z"/><path d="M2 9h20M9 3l3 6 3-6M12 21 9 9m3 12 3-12"/>',
    "broadcast": '<path d="M3 11v2a1 1 0 0 0 1 1h2l5 4V6L6 10H4a1 1 0 0 0-1 1z"/><path d="M15 9a4 4 0 0 1 0 6M18 6.5a8 8 0 0 1 0 11"/>',
    "stats": '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
    "errors": '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
    "settings": '<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>',
    "logs": '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
    "admins": '<path d="M12 3 4 6v6c0 4.5 3.3 8.3 8 9 4.7-.7 8-4.5 8-9V6z"/><path d="m9 12 2 2 4-4"/>',
    "account": '<circle cx="12" cy="8" r="4"/><path d="M4 21c.8-4 4-6 8-6s7.2 2 8 6"/>',
    "search": '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>',
    "sun": '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',
    "menu": '<path d="M4 6h16M4 12h16M4 18h16"/>',
    "copy": '<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V6a2 2 0 0 1 2-2h9"/>',
    "link": '<path d="M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"/><path d="M14 10a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 18.7l1-1"/>',
    "logout": '<path d="M9 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4M16 17l5-5-5-5M21 12H9"/>',
    "download": '<path d="M12 3v12M7 10l5 5 5-5M4 21h16"/>',
    "eye": '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
    "lock": '<rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V8a4 4 0 0 1 8 0v3"/>',
    "bolt": '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
}


def icon(name: str, cls: str = "") -> str:
    body = _ICONS.get(name, "")
    return f'<svg class="i {esc(cls)}" viewBox="0 0 24 24" aria-hidden="true">{body}</svg>'


_LOGO = ('<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v10"/><path d="m7.5 10.5 4.5 4.5 4.5-4.5"/>'
         '<path d="M5 19h14"/></svg>')


# ------------------------------------------------------------------ мелкие блоки
def badge(text: str, kind: str = "") -> str:
    cls = f"badge {kind}".strip()
    return f'<span class="{esc(cls)}">{esc(text)}</span>'


def table(headers: Sequence[str], rows: Iterable[Sequence[str]], empty: str = "Пока нет данных", *,
          sortable: bool = False, num: Sequence[int] = (), ident: str = "") -> str:
    """Ячейки передаются готовым HTML (экранирование — на стороне вызывающего)."""
    rows = list(rows)
    if not rows:
        return f'<div class="empty"><b>Пусто</b>{esc(empty)}</div>'
    heads = []
    for i, h in enumerate(headers):
        cls = ' class="num"' if i in num else ""
        srt = " data-sort" if sortable and h else ""
        heads.append(f"<th{cls}{srt}>{esc(h)}</th>")
    body_rows = []
    for row in rows:
        cells = [f'<td class="num">{c}</td>' if i in num else f"<td>{c}</td>" for i, c in enumerate(row)]
        plain_row = html.unescape(re.sub(r"<[^>]+>", " ", " ".join(str(c) for c in row))).lower()
        body_rows.append(f'<tr data-search="{esc(" ".join(plain_row.split()))}">' + "".join(cells) + "</tr>")
    cls = ' class="wide"' if len(headers) > 2 else ""
    ident_attr = f' id="{esc(ident)}"' if ident else ""
    return (f'<div class="table-wrap"><table{cls}{ident_attr}><thead><tr>{"".join(heads)}</tr></thead>'
            f'<tbody>{"".join(body_rows)}</tbody></table></div>')


def kpis(items: Sequence[tuple]) -> str:
    """Простые карточки: (значение, подпись)."""
    return '<div class="kpis">' + "".join(
        f'<div class="kpi"><div class="lab">{esc(label)}</div><div class="val">{esc(v)}</div></div>'
        for v, label in items
    ) + "</div>"


def kpi_card(label: str, value: Any, *, delta: str = "", delta_tone: str = "", spark: str = "",
             foot: str = "", tone: str = "", icon_name: str = "") -> str:
    """Карточка метрики: счётчик с анимацией, дельта к прошлому периоду и мини-график."""
    ico = icon(icon_name, "sm") if icon_name else ""
    try:
        raw = int(value)
        val_html = f'<span data-count="{raw}">{esc(fmt_num(raw))}</span>'
    except (TypeError, ValueError):
        val_html = esc(value)
    d = f'<span class="delta {esc(delta_tone)}">{esc(delta)}</span>' if delta else ""
    f = f"<span>{esc(foot)}</span>" if foot else ""
    return (f'<div class="kpi {esc(tone)}"><div class="lab">{ico}{esc(label)}</div>'
            f'<div class="val">{val_html}</div><div class="foot">{d}{f}</div>{spark}</div>')


def kpi_grid(cards: Sequence[str]) -> str:
    return '<div class="kpis">' + "".join(cards) + "</div>"


def panel(title: str, content: str, actions: str = "", *, sub: str = "", flat: bool = False) -> str:
    act = f'<div class="row">{actions}</div>' if actions else ""
    sub_html = f'<span class="sub">{esc(sub)}</span>' if sub else ""
    cls = "panel flat" if flat else "panel"
    return (f'<section class="{cls}"><div class="panel-head"><h2>{esc(title)}{sub_html}</h2>{act}</div>'
            f"{content}</section>")


def csrf_input(csrf: str) -> str:
    return f'<input type="hidden" name="csrf" value="{esc(csrf)}">'


def tabs(items: Sequence[tuple], active: str, make_href, *, swap: str = "") -> str:
    """Сегментный переключатель. items — [(key, label)]; make_href(key) -> url."""
    sw = f' data-swap="{esc(swap)}"' if swap else ""
    links = "".join(
        f'<a href="{esc(make_href(k))}"{sw} class="{"active" if k == active else ""}">{esc(label)}</a>'
        for k, label in items
    )
    return f'<nav class="seg" aria-label="Период">{links}</nav>'


def time_tag(ts: Any, fmt: str = "%d.%m.%Y %H:%M") -> str:
    try:
        t = int(ts)
        dt = datetime.fromtimestamp(t, MSK_TZ)
    except Exception:
        return "—"
    return (f'<time data-ts="{t}" datetime="{dt.isoformat()}" '
            f'title="{esc(dt.strftime("%d.%m.%Y %H:%M:%S"))} МСК">{esc(dt.strftime(fmt))}</time>')


def dropzone(input_id: str = "img", name: str = "image", hint: str = "Перетащи фото сюда") -> str:
    """Зона загрузки фото: перетаскивание на страницу, клик, вставка из буфера (Ctrl+V). Предпросмотр рисует app.js."""
    return (f'<div class="dropzone" data-dropzone><input id="{esc(input_id)}" name="{esc(name)}" type="file" accept="image/jpeg,image/png,image/webp">'
            f'<div class="dz-empty"><span class="dz-ico" aria-hidden="true">🖼</span><b>{esc(hint)}</b>'
            f'<span>или нажми, чтобы выбрать · можно вставить из буфера (Ctrl+V) · JPG, PNG, WEBP до 10 МБ</span></div>'
            f'<div class="dz-preview hidden"><img alt=""><div class="grow"><b class="dz-name"></b><span class="dim small dz-size"></span></div>'
            f'<button type="button" class="btn ghost small" data-dz-clear>Убрать</button></div></div>')


def empty_state(title: str, text: str = "") -> str:
    return f'<div class="empty"><b>{esc(title)}</b>{esc(text)}</div>'


# ------------------------------------------------------------------ навигация панели
ADMIN_NAV = [
    ("dashboard", "dashboard", "Дашборд", "/admin"),
    ("users", "users", "Пользователи", "/admin/users"),
    ("bans", "bans", "Баны", "/admin/bans"),
    ("premium", "premium", "Premium", "/admin/premium"),
    ("broadcast", "broadcast", "Рассылки", "/admin/broadcast"),
    ("stats", "stats", "Статистика", "/admin/stats"),
    ("audience", "users", "Аудитория", "/admin/audience"),
    ("errors", "errors", "Ошибки", "/admin/errors"),
    ("settings", "settings", "Настройки", "/admin/settings"),
    ("logs", "logs", "Логи", "/admin/logs"),
    ("console", "logs", "Консоль", "/admin/console"),
    ("admins", "admins", "Администраторы", "/admin/admins"),
]

ADMIN_CONTEXT = {
    "dashboard": "Состояние бота, ключевые показатели и свежая активность.",
    "users": "Поиск пользователей, активность и управление доступом.",
    "bans": "Действующие блокировки и их снятие.",
    "premium": "Активные подписки и выдача Premium.",
    "broadcast": "Рассылка сообщения всем пользователям бота.",
    "stats": "Динамика пользователей, загрузок и платежей по периодам.",
    "audience": "Откуда приходят пользователи, как проходят капчу, какие у них профили и языки.",
    "errors": "Ошибки бота по дням, неделям, месяцам, годам и за всё время.",
    "settings": "Режимы, цены и рабочие лимиты бота.",
    "logs": "Все события бота и действия панели в удобном виде.",
    "console": "Живой вывод консоли бота: все строки логов, поиск, фильтр по уровню, скачивание.",
    "admins": "Учётные записи и права администраторов.",
    "account": "Пароль и параметры текущей сессии.",
}

_GROUPS = {"dashboard": "Обзор", "users": "Люди", "stats": "Аналитика", "settings": "Система"}


def _nav_badges() -> Dict[str, tuple]:
    out: Dict[str, tuple] = {}
    try:
        from web import analytics
        today = analytics.buckets("day", count=1)[0].data
        errs = int(((today.get("errors") or {}).get("total")) or 0)
        if errs:
            out["errors"] = (errs, "bad")
        from core.storage import store
        bans = len(store.list_bans())
        if bans:
            out["bans"] = (bans, "")
    except Exception:
        pass
    return out


def _admin_nav(perms: set, active: str) -> str:
    badges = _nav_badges()
    out: List[str] = []
    perm_of = {"console": "logs"}
    for key, ico, label, href in ADMIN_NAV:
        if perm_of.get(key, key) not in perms:
            continue
        if key in _GROUPS:
            out.append(f'<div class="nav-group">{esc(_GROUPS[key])}</div>')
        cls = ' class="active"' if key == active else ""
        cur = ' aria-current="page"' if key == active else ""
        cnt = ""
        if key in badges:
            n, tone = badges[key]
            cnt = f'<span class="count {tone}">{fmt_num(n)}</span>'
        out.append(f'<a href="{href}"{cls}{cur}>{icon(ico)}<span>{esc(label)}</span>{cnt}</a>')
    return "".join(out)


# ------------------------------------------------------------------ <head>
_FAVICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'%3E%3Cdefs%3E"
            "%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%235eead4'/%3E"
            "%3Cstop offset='1' stop-color='%23fe2c55'/%3E%3C/linearGradient%3E%3C/defs%3E"
            "%3Crect width='64' height='64' rx='16' fill='url(%23g)'/%3E%3Cpath d='M32 14v22M22 28l10 10 10-10M18 48h28' "
            "fill='none' stroke='%2304201c' stroke-width='5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E")


def _head(title: str, description: str = "", path: str = "/", *, csrf: str = "", noindex: bool = False) -> str:
    public = f"{WEB_PUBLIC_URL}{path}" if WEB_PUBLIC_URL and path else ""
    canonical = f'<link rel="canonical" href="{esc(public)}">' if public else ""
    og_url = f'<meta property="og:url" content="{esc(public)}">' if public else ""
    desc = description or ("TikSaves — Telegram-бот для скачивания видео и фото из TikTok, YouTube, Instagram, VK, "
                           "Pinterest, X, Rutube и Reddit без водяных знаков.")
    robots = '<meta name="robots" content="noindex,nofollow">' if noindex else ""
    csrf_meta = f'<meta name="csrf" content="{esc(csrf)}">' if csrf else ""
    return f"""<!doctype html>
<html lang="ru" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light">
<meta name="theme-color" content="#07070f">
<title>{esc(title)}</title>
<meta name="description" content="{esc(desc)}">
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(desc)}">
<meta property="og:type" content="website">
{canonical}
{og_url}
{robots}
{csrf_meta}
<link rel="icon" href="{_FAVICON}">
<link rel="preload" href="/static/fonts/inter-cyrillic-wght-normal.woff2" as="font" type="font/woff2" crossorigin>
<link rel="preload" href="/static/fonts/inter-latin-wght-normal.woff2" as="font" type="font/woff2" crossorigin>
<script src="/static/theme.js?v={_ASSET_V}"></script>
<link rel="stylesheet" href="/static/app.css?v={_ASSET_V}">
</head>
"""


_SCRIPT = f'<script src="/static/app.js?v={_ASSET_V}" defer></script>'

_DIALOGS = """
<dialog id="confirm-dialog" aria-labelledby="cd-title">
  <form method="dialog">
    <div class="dialog-body"><h3 id="cd-title">Подтвердите действие</h3><p class="muted" data-text></p></div>
    <div class="dialog-actions">
      <button class="btn ghost" value="cancel">Отмена</button>
      <button class="btn danger" value="ok" data-ok>Подтвердить</button>
    </div>
  </form>
</dialog>
<dialog id="palette" class="palette" aria-label="Быстрый переход">
  <input type="search" placeholder="Куда перейти? Раздел, ID пользователя или поиск по логам…" autocomplete="off" aria-label="Быстрый переход">
  <ul></ul>
  <div class="hint"><span><kbd>↑</kbd> <kbd>↓</kbd> выбрать</span><span><kbd>Enter</kbd> открыть</span><span><kbd>Esc</kbd> закрыть</span></div>
</dialog>
<div class="toasts" aria-live="polite"></div>
"""


# ------------------------------------------------------------------ публичная часть
def public_layout(title: str, body: str, *, active: str = "", description: str = "",
                  path: str = "/") -> str:
    bot = esc(BOT_SHARE_URL)
    nav_items = [
        ("features", "Возможности", "#features"),
        ("platforms", "Платформы", "#platforms"),
        ("how", "Как это работает", "#how"),
        ("faq", "FAQ", "#faq"),
    ]
    nav = "".join(
        '<a href="%s"%s>%s</a>' % (href, ' class="active"' if key == active else "", esc(label))
        for key, label, href in nav_items
    )
    return _head(title, description, path) + f"""<body>
<header class="site-header">
  <div class="wrap">
    <a class="brand" href="/"><span class="logo">{_LOGO}</span><span>TikSaves</span></a>
    <nav class="site-nav" aria-label="Основная навигация">
      {nav}
      <button class="icon-btn" id="theme-toggle" type="button" aria-label="Сменить тему">{icon("sun")}</button>
      <a class="btn small" href="{bot}" rel="noopener">Открыть бота</a>
    </nav>
  </div>
</header>
<main id="main">
{body}
</main>
<footer class="footer">
  <div class="wrap">
    <div>
      <strong>TikSaves</strong> · скачивание видео и фото из соцсетей через Telegram.<br>
      <span class="dim">Скачивай только свой контент или тот, на который есть разрешение автора.</span>
    </div>
    <div class="row">
      <a href="/privacy">Конфиденциальность</a>
      <a href="/terms">Условия</a>
      <a href="https://t.me/{esc(SUPPORT_USERNAME.lstrip('@'))}">Поддержка</a>
      <a href="/healthz">Статус</a>
    </div>
  </div>
</footer>
{_SCRIPT}
</body></html>"""


def home_page() -> str:
    bot = esc(BOT_SHARE_URL)
    support = esc(SUPPORT_USERNAME.lstrip("@"))
    plans = " · ".join(f"{d} дней — {p} ⭐" for d, p in PREMIUM_PLANS)
    platforms = [
        ("🎵", "TikTok"), ("▶️", "YouTube"), ("📸", "Instagram"), ("🔵", "VK"),
        ("📌", "Pinterest"), ("🐦", "X / Twitter"), ("🟣", "Rutube"), ("👽", "Reddit"),
    ]
    chips = "".join(f'<span class="chip"><span aria-hidden="true">{e}</span>{esc(n)}</span>'
                    for e, n in platforms)
    features = [
        ("🚫", "Без водяных знаков", "TikTok-видео приходят в чистом виде, если исходный CDN отдаёт файл без overlay."),
        ("🎚", "Выбор качества", "1080p, 720p, 480p или только звук — кнопками, без команд и настроек."),
        ("🖼", "Фото и слайдшоу", "Фото-посты TikTok: выбери кадры, формат кадра и при необходимости добавь музыку."),
        ("🎵", "Музыка из поста", "Отдельная кнопка «Музыка» под видео: оригинальный звук или трек из описания."),
        ("👥", "Работа в группах", "Добавь бота в чат — он отвечает на ссылки участников, не мешая разговору."),
        ("🌍", "6 языков", "Русский, английский, украинский, казахский, узбекский и киргизский интерфейсы."),
        ("💎", "Premium по желанию", f"{plans}. Premium увеличивает лимиты, но базовые функции остаются бесплатными."),
        ("🔒", "Приватность", "Бот не просит аккаунт и пароль. Скачиваются только публичные ссылки."),
    ]
    cards = "".join(
        f'<div class="card reveal"><span class="emoji" aria-hidden="true">{e}</span><h3>{esc(t)}</h3><p>{esc(d)}</p></div>'
        for e, t, d in features
    )
    faq = [
        ("Это правда бесплатно?", "Да. Базовые скачивания бесплатны и не требуют подписки. Premium и Telegram Stars — добровольная поддержка проекта и способ поднять личные лимиты."),
        ("Нужна регистрация или установка приложения?", "Нет. Достаточно открыть бота в Telegram и отправить ссылку. Аккаунты, пароли и номера телефонов не нужны."),
        ("Почему некоторые видео не скачиваются?", "Бот работает только с публичным контентом. Приватные профили, закрытые посты, возрастные ограничения и удалённые видео площадки не отдают без авторизации."),
        ("Есть ли водяные знаки?", "TikTok-видео скачиваются без водяного знака, если источник отдаёт чистый файл. У YouTube и других площадок файлы приходят в том виде, в котором их отдаёт сервис."),
        ("Какой максимальный размер файла?", "На стандартном Telegram Bot API — около 50 МБ, большие видео бот аккуратно сжимает. При подключённом локальном Bot API лимит поднимается до 2 ГБ."),
        ("Можно добавить бота в группу?", "Да. В группах бот реагирует на ссылки и не отвечает на обычные сообщения. Чтобы он видел все сообщения, отключи Privacy Mode в @BotFather."),
    ]
    faq_html = "".join(
        f'<details{" open" if i == 0 else ""}><summary>{esc(q)}</summary><p>{esc(a)}</p></details>'
        for i, (q, a) in enumerate(faq)
    )
    body = f"""
<div class="wrap">
  <section class="hero">
    <div>
      <span class="eyebrow">● Бесплатно · без рекламы · без подписок</span>
      <h1>Скачивай видео и фото из соцсетей <span class="grad">прямо в Telegram</span></h1>
      <p class="lead">Пришли ссылку боту — получи чистый файл без водяных знаков. TikTok, YouTube,
      Instagram, VK, Pinterest, X, Rutube и Reddit в одном чате. Без установки приложений и регистрации.</p>
      <div class="cta-row">
        <a class="btn" href="{bot}" rel="noopener">Открыть @{esc(BOT_USERNAME)} в Telegram</a>
        <a class="btn ghost" href="#how">Как это работает</a>
      </div>
      <p class="dim small mt-2">Работает в личных сообщениях и группах. Скачивай только свой контент или тот, на который есть разрешение автора.</p>
    </div>
    <div class="phone" aria-label="Пример диалога с ботом">
      <div class="chat">
        <div class="msg user">https://www.tiktok.com/@creator/video/7300000000000000000</div>
        <div class="msg bot">⏳ Скачиваю…
          <div class="file-card"><span class="file-icon" aria-hidden="true">🎬</span>
            <span><strong>video.mp4</strong><br><span class="dim">без водяного знака · оригинальное качество</span></span>
          </div>
        </div>
        <div class="msg user">https://youtu.be/dQw4w9WgXcQ</div>
        <div class="msg bot">Выбери качество: 1080p · 720p · 480p · 🎵 только звук</div>
      </div>
    </div>
  </section>

  <section class="stats-strip" aria-label="Коротко о боте">
    <div class="stat"><b>8</b><span>платформ в одном боте</span></div>
    <div class="stat"><b>6</b><span>языков интерфейса</span></div>
    <div class="stat"><b>0 ₽</b><span>за базовые скачивания</span></div>
    <div class="stat"><b>24/7</b><span>работает в Telegram</span></div>
  </section>

  <section class="section" id="platforms">
    <div class="section-head"><h2>Одна ссылка — один файл</h2>
    <p>Бот сам определяет площадку. Для YouTube можно выбрать качество, а для TikTok — скачать видео, фото-слайдшоу, live-фото или звук.</p></div>
    <div class="platforms">{chips}</div>
  </section>

  <section class="section" id="features">
    <div class="section-head"><h2>Что умеет TikSaves</h2>
    <p>Не только «скачать видео»: бот аккуратно собирает описание, музыку и обложки, умеет работать в группах и помнит историю.</p></div>
    <div class="grid cols-4">{cards}</div>
  </section>

  <section class="section" id="how">
    <div class="section-head"><h2>Как это работает</h2><p>Три шага, никакой установки.</p></div>
    <div class="steps">
      <div class="step reveal"><span class="n">1</span><h3>Открой бота</h3><p class="muted">Нажми «Открыть бота» — Telegram откроет чат с @{esc(BOT_USERNAME)}.</p></div>
      <div class="step reveal"><span class="n">2</span><h3>Пришли ссылку</h3><p class="muted">Скопируй ссылку на видео или пост и отправь её в чат. Можно несколько ссылок подряд.</p></div>
      <div class="step reveal"><span class="n">3</span><h3>Забери файл</h3><p class="muted">Бот скачает медиа и пришлёт его сообщением. Для YouTube сначала предложит качество.</p></div>
    </div>
  </section>

  <section class="section faq" id="faq">
    <div class="section-head"><h2>Частые вопросы</h2><p>Коротко о том, что важно знать до первого скачивания.</p></div>
    {faq_html}
    <details><summary>Куда писать, если что-то сломалось?</summary>
      <p>В поддержку: <a href="https://t.me/{support}">@{support}</a>. Приложи ссылку, на которой произошла ошибка — так быстрее найти причину.</p></details>
  </section>

  <section class="section">
    <div class="card row between">
      <div><h2 class="mb-1">Попробуй прямо сейчас</h2><p class="muted mb-0">Открой бота, отправь первую ссылку — файл придёт через несколько секунд.</p></div>
      <a class="btn" href="{bot}" rel="noopener">Открыть @{esc(BOT_USERNAME)}</a>
    </div>
  </section>
</div>"""
    return public_layout(
        "TikSaves — скачать видео и фото из TikTok, YouTube, Instagram и других соцсетей",
        body, active="features",
        description="Telegram-бот TikSaves: скачивание видео и фото из TikTok без водяных знаков, YouTube, Instagram, VK, Pinterest, X, Rutube и Reddit. Бесплатно, без регистрации.",
    )


def policy_page(title: str, paragraphs: List[str], path: str = "/") -> str:
    body = f"""
<div class="wrap maxw-860">
  <h1 class="policy-title">{esc(title)}</h1>
  <div class="card">
    {''.join(f'<p class="muted mb-2">{p}</p>' for p in paragraphs)}
  </div>
</div>"""
    return public_layout(title, body, path=path)


def privacy_page() -> str:
    return policy_page("Политика конфиденциальности", [
        "Бот TikSaves не требует аккаунта, пароля или номера телефона. Для работы бот хранит "
        "Telegram ID пользователя, язык интерфейса, историю последних скачиваний и агрегированную статистику.",
        "Ссылки, которые вы отправляете боту, используются только для получения медиафайла. "
        "Мы не публикуем личные сообщения и не передаём данные третьим лицам, кроме сервисов, "
        "необходимых для скачивания (Telegram Bot API и источники медиа).",
        "Администраторы могут видеть Telegram ID, имя/username и историю действий в служебных целях: "
        "защита от спама, разбор ошибок и поддержка.",
        "Вы можете запросить удаление своих данных, написав в поддержку. Технические логи и агрегированная "
        "статистика могут храниться ограниченное время.",
    ], path="/privacy")


def terms_page() -> str:
    return policy_page("Условия использования", [
        "Скачивайте только свой контент или материалы, на использование которых у вас есть разрешение. "
        "Бот не даёт прав на чужой контент и не заменяет лицензию правообладателя.",
        "Запрещено использовать бота для массового спама, обхода ограничений площадок и распространения "
        "противозаконного контента. За нарушения доступ может быть ограничен без предупреждения.",
        "Сервис предоставляется «как есть». Площадки меняют защиту и правила, поэтому отдельные ссылки "
        "могут перестать работать — мы стараемся чинить такие случаи, но не гарантируем 100% доступность.",
        "Premium и добровольные донаты не являются подпиской на контент: это поддержка проекта и "
        "дополнительные лимиты. Возврат рассматривается индивидуально через поддержку.",
    ], path="/terms")


def not_found_page() -> str:
    body = """
<div class="wrap center nf">
  <h1 class="nf-code grad">404</h1>
  <p class="lead nf-lead">Такой страницы нет. Возможно, ссылка устарела.</p>
  <a class="btn" href="/">На главную</a>
</div>"""
    return public_layout("Страница не найдена", body, path="")


# ------------------------------------------------------------------ вход
def login_page(error: str = "", notice: str = "") -> str:
    err = f'<div class="alert err" role="alert">{esc(error)}</div>' if error else ""
    note = f'<div class="alert ok">{esc(notice)}</div>' if notice else ""
    return _head("Вход в панель · TikSaves", path="", noindex=True) + f"""<body>
<div class="auth">
  <section class="auth-hero">
    <div class="orb a"></div><div class="orb b"></div>
    <a class="brand" href="/admin/login"><span class="logo">{_LOGO}</span><span>TikSaves<small>панель управления</small></span></a>
    <div>
      <h1>Всё про бота <em>в одном месте</em></h1>
      <p>Пользователи, ошибки, платежи и журнал событий — с графиками по дням, неделям, месяцам и годам.</p>
      <div class="auth-points">
        <div>{icon("lock")}<span>PBKDF2-пароли, защита от подбора и CSRF-токен на каждое действие.</span></div>
        <div>{icon("bolt")}<span>Журнал обновляется на лету, а <kbd>Ctrl</kbd>+<kbd>K</kbd> открывает быстрый переход.</span></div>
        <div>{icon("stats")}<span>Статистика ошибок и скачиваний по любому периоду.</span></div>
      </div>
    </div>
    <p class="dim small mb-0">Доступ только для администраторов бота.</p>
  </section>
  <section class="auth-form">
    <div class="auth-card">
      <h2>Безопасный вход</h2>
      <p>Логин и пароль выдаются в боте командой <code>/adminpass</code>.</p>
      {note}
      {err}
      <form method="post" action="/admin/login" autocomplete="on">
        <div class="field"><label for="u">Логин</label>
          <input id="u" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" required autofocus></div>
        <div class="field"><label for="p">Пароль</label>
          <div class="input-wrap">
            <input id="p" name="password" type="password" autocomplete="current-password" required>
            <button class="icon-btn" type="button" data-toggle-password="#p" aria-label="Показать пароль">{icon("eye", "sm")}</button>
          </div>
          <span class="caps">⇪ Включён Caps Lock</span></div>
        <button class="btn block" type="submit">Войти</button>
      </form>
    </div>
  </section>
</div>
{_DIALOGS}
{_SCRIPT}
</body></html>"""


def login_required_page() -> str:
    return login_page("Сессия истекла — войдите снова.")


# ------------------------------------------------------------------ каркас панели
def admin_layout(title: str, body: str, *, admin: Dict, active: str = "", csrf: str = "",
                 flash: str = "", flash_kind: str = "info", subtitle: str = "",
                 actions: str = "") -> str:
    perms = effective_perms(admin)
    role = "супер-админ" if admin.get("role") == "super" else "администратор"
    account_cls = ' class="active"' if active == "account" else ""
    kind = flash_kind if flash_kind in ("ok", "err", "info", "warn") else "info"
    flash_html = (f'<div class="alert {esc(kind)}" data-flash="{esc(kind)}" role="status">{esc(flash)}</div>'
                  if flash else "")
    page_context = subtitle or ADMIN_CONTEXT.get(active, "Панель управления TikSaves.")
    uname = str(admin.get("username") or "A")
    head_actions = f'<div class="row">{actions}</div>' if actions else ""
    return _head(f"{title} · TikSaves", path="", csrf=csrf, noindex=True) + f"""<body data-page="{esc(active)}">
<a class="skip" href="#main">К содержимому</a>
<div class="shell">
  <aside class="sidebar" id="sidebar" aria-label="Меню">
    <a class="brand" href="/admin"><span class="logo">{_LOGO}</span><span>TikSaves<small>панель управления</small></span></a>
    <nav class="nav" aria-label="Навигация панели">
      {_admin_nav(perms, active)}
    </nav>
    <div class="side-foot">
      <nav class="nav"><a href="/admin/account"{account_cls}>{icon("account")}<span>Мой аккаунт</span></a></nav>
      <div class="side-card">
        <span class="avatar" aria-hidden="true">{esc(uname[:1].upper())}</span>
        <div class="grow"><b>{esc(uname)}</b><span>{esc(role)}</span></div>
        <form method="post" action="/admin/logout" class="inline">
          <input type="hidden" name="csrf" value="{esc(csrf)}">
          <button class="icon-btn" type="submit" title="Выйти" aria-label="Выйти">{icon("logout", "sm")}</button>
        </form>
      </div>
    </div>
  </aside>
  <div class="scrim" aria-hidden="true"></div>
  <div class="main">
    <header class="topbar">
      <button class="icon-btn menu-btn" id="menu-btn" type="button" aria-label="Меню">{icon("menu")}</button>
      <button class="search-trigger" id="palette-open" type="button" aria-label="Быстрый переход">{icon("search", "sm")}<span>Быстрый переход…</span><kbd>Ctrl K</kbd></button>
      <span class="spacer"></span>
      <button class="live-pill" id="live-pill" type="button" aria-pressed="true" title="Автообновление"><i class="pulse"></i><span class="txt">Онлайн</span></button>
      <button class="icon-btn" id="theme-toggle" type="button" aria-label="Сменить тему" title="Тема">{icon("sun")}</button>
    </header>
    <main class="page" id="main">
      <div class="page-head">
        <div><div class="crumbs">TikSaves <span>/</span> {esc(title)}</div><h1>{esc(title)}</h1><p>{esc(page_context)}</p></div>
        {head_actions}
      </div>
      {flash_html}
      {body}
    </main>
  </div>
</div>
{_DIALOGS}
{_SCRIPT}
</body></html>"""
