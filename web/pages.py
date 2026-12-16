"""
HTTP-страницы: публичный сайт и админ-панель.
"""
import asyncio
import json
import csv
import html
import hmac
import io
import re
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

from aiohttp import web as aioweb

from core import config
from core.config import (
    ADMIN_LOG_FILE, ADMINS, BOT_USERNAME, WEB_ADMIN_PASSWORD, WEB_ADMIN_USER,
    WEB_COOKIE_SECURE, WEB_SESSION_TTL_SEC, WEB_TRUST_PROXY, YTDLP_AUTOUPDATE,
    YTDLP_UPDATE_PRE, log,
)
from core.helpers import is_admin, msk_now, period_keys, iter_day_keys
from core.live_settings import (
    SETTING_SPECS, get_live_setting, get_premium_plans,
    validate_setting_updates,
)
from core.storage import store
from web import templates as tpl
from web.auth import burn_verify, cookie_name, hash_password, sessions, throttle, verify_password
from web.permissions import PERMISSIONS, effective_perms

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,32}$")
PAGE_SIZE = 50

# ------------------------------------------------------------------ helpers
def _ip(request: aioweb.Request) -> str:
    if WEB_TRUST_PROXY:
        fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        if fwd:
            return fwd
    return request.remote or ""


def _current(request: aioweb.Request) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    token = request.cookies.get(cookie_name(WEB_COOKIE_SECURE))
    sess = sessions.get(token, _ip(request), request.headers.get("User-Agent", "")[:512])
    if not sess:
        return None, token
    record = store.get_web_admin(sess["username"])
    if not record:
        sessions.drop(token)
        return None, token
    telegram_id = _telegram_id(record.get("telegram_id"))
    if telegram_id not in ADMINS and telegram_id not in store.get_extra_admins():
        sessions.drop(token)
        return None, token
    record = dict(record, username=sess["username"])
    return record, token


def _forbidden(rec: Dict[str, Any]) -> aioweb.Response:
    body = '<div class="panel"><h2>Недостаточно прав</h2><p class="muted">У вашей учётной записи нет доступа к этому разделу. Попросите супер-админа выдать право в разделе «Администраторы».</p></div>'
    return aioweb.Response(
        text=tpl.admin_layout("Доступ запрещён", body, admin=rec, csrf=""),
        content_type="text/html", status=403,
    )


def _guard(request: aioweb.Request, perm: str) -> Tuple[Optional[Tuple[Dict[str, Any], str]], Optional[aioweb.Response]]:
    rec, token = _current(request)
    if not rec:
        return None, aioweb.HTTPFound("/admin/login")
    if perm and perm not in effective_perms(rec):
        return None, _forbidden(rec)
    # В страницы попадает производный CSRF-токен, а не сам cookie сессии.
    return (rec, sessions.csrf(token)), None


def _redirect(path: str, msg: str = "", kind: str = "ok") -> aioweb.HTTPFound:
    if msg:
        from urllib.parse import urlencode
        path = f"{path}?{urlencode({'msg': msg, 'kind': kind})}"
    return aioweb.HTTPFound(path)


def _flash(request: aioweb.Request) -> Tuple[str, str]:
    return (request.query.get("msg", ""), request.query.get("kind", "info"))


def _csrf_ok(request: aioweb.Request, token: Optional[str], form: Dict[str, Any]) -> bool:
    got = str(form.get("csrf") or "")
    return bool(token) and hmac.compare_digest(got, token or "")


def _parse_int(value: Any, default: int = 0, lo: Optional[int] = None, hi: Optional[int] = None) -> int:
    try:
        n = int(str(value).strip())
    except Exception:
        return default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n

def _telegram_id(value: Any) -> int:
    try:
        n = int(str(value or "").strip())
        return n if n > 0 else 0
    except Exception:
        return 0


def _bucket(mode: str, key: str) -> Dict[str, Any]:
    return (((store.data.get("stats", {}) or {}).get(mode, {}) or {}).get(key, {}) or {})


def _day_bucket(offset_days: int = 0) -> Dict[str, Any]:
    dt = msk_now() - timedelta(days=offset_days)
    return _bucket("d", period_keys(dt)["d"])


def _range_bucket(days: int) -> Dict[str, Any]:
    from core.stats import _sum_range_bucket
    end = msk_now()
    start = end - timedelta(days=max(0, days - 1))
    return _sum_range_bucket(iter_day_keys(start, end))


def _dl(d: Dict[str, Any]) -> Dict[str, int]:
    return (d.get("downloads", {}) or {})


def _source_rows(by_source: Dict[str, Any]) -> List[List[str]]:
    from core.stats import _SOURCE_LABELS
    rows = []
    for src, cnt in sorted((by_source or {}).items(), key=lambda x: -int(x[1] or 0)):
        rows.append([tpl.esc(_SOURCE_LABELS.get(src, src)), tpl.fmt_num(cnt)])
    return rows


def _metrics_rows(today: Dict[str, Any], week: Dict[str, Any], all_time: Dict[str, Any]) -> List[List[str]]:
    def g(d, key):
        return int((_dl(d).get(key) if key in ("video_ops", "photo_ops", "video_sent", "photos_sent", "audio_sent") else d.get(key)) or 0)

    metrics = [
        ("🎬 Видео отправлено", "video_sent"),
        ("🖼 Фото отправлено", "photos_sent"),
        ("🎵 Звук отправлено", "audio_sent"),
        ("📥 Скачиваний видео", "video_ops"),
        ("📥 Скачиваний фото", "photo_ops"),
        ("👤 Новых пользователей", "users_new"),
        ("💥 Ошибок", None),
        ("🚫 Банов", "bans_total"),
        ("⭐ Stars", "stars_total"),
    ]
    rows = []
    for label, key in metrics:
        if key == "users_new":
            vals = [int(today.get("users_new", 0)), int(week.get("users_new", 0)), int(all_time.get("users_new", 0))]
        elif key is None:
            vals = [int((today.get("errors") or {}).get("total", 0)),
                    int((week.get("errors") or {}).get("total", 0)),
                    int((all_time.get("errors") or {}).get("total", 0))]
        elif key == "bans_total":
            vals = [int(today.get("bans_total", 0)), int(week.get("bans_total", 0)), int(all_time.get("bans_total", 0))]
        elif key == "stars_total":
            vals = [int(today.get("stars_total", 0)), int(week.get("stars_total", 0)), int(all_time.get("stars_total", 0))]
        else:
            vals = [g(today, key), g(week, key), g(all_time, key)]
        rows.append([tpl.esc(label)] + [tpl.fmt_num(v) for v in vals])
    return rows


# ------------------------------------------------------------------ служебные эндпоинты
async def healthz(request: aioweb.Request) -> aioweb.Response:
    started = request.app.get("started_ts", time.time())
    # Публичный эндпоинт для мониторинга: без числа пользователей и прочих
    # внутренних деталей — только «жив» и сколько работает.
    return aioweb.json_response({
        "ok": True,
        "uptime_sec": int(time.time() - started),
    })


async def robots(request: aioweb.Request) -> aioweb.Response:
    if config.WEB_PUBLIC_SITE:
        text = "User-agent: *\nDisallow: /admin\nAllow: /\n"
    else:
        text = "User-agent: *\nDisallow: /\n"
    return aioweb.Response(text=text, content_type="text/plain")


# ------------------------------------------------------------------ auth
async def login_form(request: aioweb.Request) -> aioweb.Response:
    rec, _ = _current(request)
    if rec:
        return aioweb.HTTPFound("/admin")
    return aioweb.Response(
        text=tpl.login_page(notice=request.query.get("msg", "")),
        content_type="text/html",
    )


async def login_post(request: aioweb.Request) -> aioweb.Response:
    ip = _ip(request)
    form = await request.post()
    username = str(form.get("username") or "").strip().lower()[:64]
    password = str(form.get("password") or "")[:512]
    user_key = f"u:{username}"
    if throttle.blocked(ip) or (username and throttle.blocked(user_key)):
        return aioweb.Response(text=tpl.login_page("Слишком много попыток входа. Подождите 10 минут."),
                               content_type="text/html", status=429)
    record = store.get_web_admin(username)
    telegram_id = _telegram_id(record.get("telegram_id")) if record else 0
    is_unified_admin = telegram_id in ADMINS or telegram_id in store.get_extra_admins()
    if record and record.get("role") == "super" and username == WEB_ADMIN_USER:
        is_unified_admin = True
    if record:
        password_ok = verify_password(record, password)
    else:
        burn_verify(password)  # одинаковое время ответа для существующего и несуществующего логина
        password_ok = False
    if (record and record.get("role") == "super" and username == WEB_ADMIN_USER
            and WEB_ADMIN_PASSWORD and hmac.compare_digest(password, WEB_ADMIN_PASSWORD)):
        password_ok = True
        if not verify_password(record, password):
            new_record = dict(record)
            new_record.update(hash_password(password))
            store.set_web_admin(username, new_record)
    if not record or not is_unified_admin or not password_ok:
        throttle.fail(ip)
        if username:
            throttle.fail(user_key)
        store.web_audit_append(username or "—", "login_failed", f"IP {ip}")
        return aioweb.Response(text=tpl.login_page("Неверный логин или пароль."),
                               content_type="text/html", status=401)
    throttle.reset(ip)
    throttle.reset(user_key)
    # Старую сессию (если была) гасим: после входа выдаётся новый токен.
    sessions.drop(request.cookies.get(cookie_name(WEB_COOKIE_SECURE)))
    token = sessions.create(username, WEB_SESSION_TTL_SEC, ip,
                            request.headers.get("User-Agent", "")[:512])
    store.mark_web_admin_login(username)
    store.web_audit_append(username, "login", f"IP {ip}")
    resp = _redirect("/admin", "Добро пожаловать!")
    resp.set_cookie(cookie_name(WEB_COOKIE_SECURE), token, httponly=True, samesite="Strict",
                    secure=WEB_COOKIE_SECURE, max_age=WEB_SESSION_TTL_SEC, path="/")
    return resp


async def logout(request: aioweb.Request) -> aioweb.Response:
    token = request.cookies.get(cookie_name(WEB_COOKIE_SECURE))
    if token and sessions.get(token, _ip(request), request.headers.get("User-Agent", "")[:512]):
        form = await request.post()
        if not _csrf_ok(request, sessions.csrf(token), form):
            return _redirect("/admin", "Сессия устарела, повторите.", "err")
    sessions.drop(token)
    resp = _redirect("/admin/login", "Вы вышли из панели.")
    resp.del_cookie(cookie_name(WEB_COOKIE_SECURE), path="/")
    return resp


async def account(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    body = tpl.panel(
        "Смена пароля",
        f"""
        <form method="post" action="/admin/account" class="maxw-520">
          {tpl.csrf_input(csrf)}
          <div class="field"><label for="old">Текущий пароль</label>
            <input id="old" name="old" type="password" autocomplete="current-password" required></div>
          <div class="field"><label for="new">Новый пароль (минимум 12 символов)</label>
            <input id="new" name="new" type="password" autocomplete="new-password" minlength="12" required></div>
          <div class="field"><label for="new2">Повторите новый пароль</label>
            <input id="new2" name="new2" type="password" autocomplete="new-password" minlength="12" required></div>
          <button class="btn" type="submit">Сохранить пароль</button>
        </form>""",
    )
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Мой аккаунт", body, admin=rec, csrf=csrf, active="account",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def account_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/account", "Сессия устарела, повторите.", "err")
    old, new, new2 = (str(form.get(k) or "") for k in ("old", "new", "new2"))
    if not verify_password(rec, old):
        return _redirect("/admin/account", "Текущий пароль неверен.", "err")
    if len(new) < 12:
        return _redirect("/admin/account", "Новый пароль слишком короткий (минимум 12 символов).", "err")
    if new != new2:
        return _redirect("/admin/account", "Пароли не совпадают.", "err")
    username = rec.get("username") or ""
    new_rec = {k: v for k, v in rec.items() if k != "username"}
    new_rec.update(hash_password(new))
    store.set_web_admin(username, new_rec)
    store.web_audit_append(username, "password_changed", "")
    # Смена пароля должна выкидывать все старые сессии, включая текущую:
    # украденная cookie иначе продолжит работать до истечения TTL.
    sessions.drop_user(username)
    resp = _redirect("/admin/login", "Пароль обновлён. Войдите заново.")
    resp.del_cookie(cookie_name(WEB_COOKIE_SECURE), path="/")
    return resp


# ------------------------------------------------------------------ users
USERS_PER_PAGE = 25
USER_FILTERS = (("all", "Все"), ("premium", "Premium"), ("banned", "Забанены"), ("today", "Были сегодня"),
                ("week", "Новые за 7 дней"), ("inactive", "Давно не были"))
USER_SORTS = (("seen", "По последнему визиту"), ("new", "Сначала новые"), ("dl", "По загрузкам"), ("id", "По ID"))


def _dl_total(uid: int) -> int:
    us = ((store.data.get("user_stats", {}) or {}).get("downloads", {}) or {}).get(str(uid), {}) or {}
    return int(us.get("video_ops", 0) or 0) + int(us.get("photo_ops", 0) or 0)


def _user_username(uid: int) -> str:
    return str(((store.data.get("users_info", {}) or {}).get(str(uid), {}) or {}).get("username") or "")


def _filtered_users(q: str, flt: str, sort: str) -> List[int]:
    ids = [int(u) for u in store.get_all_user_ids()]
    last = store.data.get("last_seen", {}) or {}
    first = store.data.get("first_seen", {}) or {}
    now = time.time()
    day0 = msk_now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    prem = set(store.premium_active_ids())
    banned = {u for u, _t, _r, _b in store.list_bans()}
    if flt == "premium":
        ids = [u for u in ids if u in prem]
    elif flt == "banned":
        ids = [u for u in ids if u in banned]
    elif flt == "today":
        ids = [u for u in ids if float(last.get(str(u), 0) or 0) >= day0]
    elif flt == "week":
        ids = [u for u in ids if float(first.get(str(u), 0) or 0) >= now - 7 * 86400]
    elif flt == "inactive":
        ids = [u for u in ids if float(last.get(str(u), 0) or 0) < now - 30 * 86400]
    if q:
        ql = q.lower().lstrip("@")
        ids = [u for u in ids if ql in str(u) or ql in store.get_user_label(u).lower() or ql in _user_username(u).lower()]
    if sort == "new":
        ids.sort(key=lambda u: float(first.get(str(u), 0) or 0), reverse=True)
    elif sort == "dl":
        ids.sort(key=_dl_total, reverse=True)
    elif sort == "id":
        ids.sort()
    else:
        ids.sort(key=lambda u: float(last.get(str(u), 0) or 0), reverse=True)
    return ids


def _user_cell(uid: int) -> str:
    label = store.get_user_label(uid) or str(uid)
    uname = _user_username(uid)
    ini = (label.lstrip("@")[:1] or "?").upper()
    sub = f'<span class="dim small">@{tpl.esc(uname)}</span>' if uname and f"@{uname}" != label else ""
    return (f'<div class="user-cell"><span class="avatar sm" aria-hidden="true">{tpl.esc(ini)}</span>'
            f'<div><a href="/admin/users/{uid}">{tpl.esc(label)}</a>{(" " + sub) if sub else ""}'
            f'<div class="dim small mono">{uid}</div></div></div>')


def _status_cell(uid: int) -> str:
    out = []
    if store.is_premium(uid):
        out.append(tpl.badge("Premium " + _left(store.premium_until(uid)), "acc"))
    ban = store.get_ban(uid)
    if ban:
        out.append(tpl.badge("Бан " + _left(int(ban.get("until", 0))), "bad"))
    if is_admin(uid):
        out.append(tpl.badge("админ", "gold"))
    return " ".join(out) or '<span class="dim">—</span>'


async def users(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    q = request.query.get("q", "").strip()[:64]
    flt = request.query.get("f", "all")
    flt = flt if flt in dict(USER_FILTERS) else "all"
    sort = request.query.get("s", "seen")
    sort = sort if sort in dict(USER_SORTS) else "seen"
    page = _parse_int(request.query.get("page", "1"), 1, 1)
    ids = _filtered_users(q, flt, sort)
    total = len(ids)
    pages = max(1, (total + USERS_PER_PAGE - 1) // USERS_PER_PAGE)
    page = min(page, pages)
    chunk = ids[(page - 1) * USERS_PER_PAGE: page * USERS_PER_PAGE]
    last = store.data.get("last_seen", {}) or {}
    first = store.data.get("first_seen", {}) or {}

    def link(**over):
        args = {"q": q, "f": flt, "s": sort, "page": page}
        args.update(over)
        args = {k: v for k, v in args.items() if v not in ("", None, "all", "seen", 1)}
        return "/admin/users" + (("?" + urlencode(args)) if args else "")

    all_ids = [int(u) for u in store.get_all_user_ids()]
    day0 = msk_now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    cards = tpl.kpi_grid([
        tpl.kpi_card("Всего пользователей", len(all_ids), icon_name="users"),
        tpl.kpi_card("Premium", len(store.premium_active_ids()), tone="gold", icon_name="premium"),
        tpl.kpi_card("Забанены", len(store.list_bans()), tone="bad", icon_name="bans"),
        tpl.kpi_card("Были сегодня", sum(1 for u in all_ids if float(last.get(str(u), 0) or 0) >= day0), foot="по МСК"),
    ])
    chips = "".join(f'<a class="chip{" active" if k == flt else ""}" href="{tpl.esc(link(f=k, page=1))}">{tpl.esc(l)}</a>'
                    for k, l in USER_FILTERS)
    sort_opts = "".join(f'<option value="{k}"{" selected" if k == sort else ""}>{tpl.esc(l)}</option>' for k, l in USER_SORTS)
    toolbar = f"""
    <form method="get" action="/admin/users" class="toolbar" role="search">
      <label class="search-box"><span class="vh">Поиск</span>{tpl.icon("search", "sm")}
        <input type="search" name="q" value="{tpl.esc(q)}" maxlength="64" data-hotkey-search placeholder="ID, имя или @username… (нажми /)"></label>
      <select name="s" aria-label="Сортировка">{sort_opts}</select>
      <input type="hidden" name="f" value="{tpl.esc(flt)}">
      <button class="btn small" type="submit">Найти</button>
      <a class="btn ghost small" href="{tpl.esc('/admin/users/export?' + urlencode({k: v for k, v in (('q', q), ('f', flt), ('s', sort)) if v}))}">{tpl.icon("download", "sm")} CSV</a>
    </form>
    <div class="chips mb-2">{chips}</div>"""
    rows = []
    for uid in chunk:
        seen = last.get(str(uid), 0)
        fs = first.get(str(uid), 0)
        rows.append([
            f'<input type="checkbox" name="uid" value="{uid}" aria-label="Выбрать {uid}" data-bulk>',
            _user_cell(uid), _status_cell(uid),
            f'<span data-v="{_dl_total(uid)}">{tpl.fmt_num(_dl_total(uid))}</span>',
            tpl.time_tag(fs, "%d.%m.%Y") if fs else "—",
            f'<span data-v="{int(seen or 0)}">{tpl.time_tag(seen) if seen else "—"}</span>',
        ])
    table = tpl.table(["", "Пользователь", "Статус", "Загрузок", "Первый визит", "Последний визит"], rows,
                      "Никого не нашлось — попробуй другой фильтр или запрос", sortable=True, num=(3,))
    pager = ""
    if pages > 1:
        prev = f'<a class="btn ghost small" href="{tpl.esc(link(page=page - 1))}">← Назад</a>' if page > 1 else "<span></span>"
        nxt = f'<a class="btn ghost small" href="{tpl.esc(link(page=page + 1))}">Вперёд →</a>' if page < pages else "<span></span>"
        pager = f'<div class="pager">{prev}<span>Стр. {page} из {pages} · найдено {tpl.fmt_num(total)}</span>{nxt}</div>'
    else:
        pager = f'<div class="pager"><span></span><span>Найдено: {tpl.fmt_num(total)}</span><span></span></div>'
    plan_opts = "".join(f'<option value="{v}">{l}</option>' for v, l in PREMIUM_PLANS_DAYS)
    dur_opts = "".join(f'<option value="{v}">{l}</option>' for v, l in BAN_DURATIONS)
    reason_opts = "".join(f'<option>{tpl.esc(r)}</option>' for r in BAN_REASONS)
    bulk = f"""
    <form method="post" action="/admin/users/bulk" id="bulk-form" class="bulk-bar" data-confirm="Применить действие к выбранным пользователям?" data-confirm-ok="Применить">
      {tpl.csrf_input(csrf)}<input type="hidden" name="back" value="{tpl.esc(link())}">
      <div class="row between"><b><span data-bulk-count>0</span> выбрано</b>
        <label class="check mb-0"><input type="checkbox" data-bulk-all> выбрать всех на странице</label></div>
      <div class="bulk-grid">
        <div class="bulk-card"><h4>💎 Premium</h4><select name="plan">{plan_opts}</select>
          <div class="row"><button class="btn small" name="action" value="premium" type="submit">Выдать</button>
          <button class="btn ghost small" name="action" value="unpremium" type="submit">Снять</button></div></div>
        <div class="bulk-card"><h4>🚫 Бан</h4><select name="hours">{dur_opts}</select><select name="reason_preset">{reason_opts}</select>
          <div class="row"><button class="btn danger small" name="action" value="ban" type="submit">Забанить</button>
          <button class="btn ghost small" name="action" value="unban" type="submit">Разбанить</button></div></div>
        <div class="bulk-card"><h4>✉️ Сообщение</h4><textarea name="text" maxlength="3000" class="short" placeholder="Текст (обычный)…"></textarea>
          <button class="btn small" name="action" value="message" type="submit">Отправить</button></div>
      </div>
      <label class="check"><input type="checkbox" name="notify" value="1" checked> Сообщить пользователям о бане / Premium</label>
    </form>"""
    table_form = f'<div class="bulk-wrap">{table}</div>'
    body = cards + tpl.panel("Пользователи", toolbar + table_form + pager) + tpl.panel("Действия с выбранными", bulk,
                                                                                         sub="отметь галочками в таблице")
    return _respond(request, rec, csrf, "Пользователи", body, "users")


async def users_export(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    ids = _filtered_users(request.query.get("q", "").strip()[:64], request.query.get("f", "all"), request.query.get("s", "seen"))
    last = store.data.get("last_seen", {}) or {}
    first = store.data.get("first_seen", {}) or {}
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["id", "username", "name", "premium_until", "banned_until", "downloads", "first_seen", "last_seen"])
    for uid in ids:
        ban = store.get_ban(uid)
        w.writerow([uid, _csv_log_cell(_user_username(uid)), _csv_log_cell(store.get_user_label(uid)),
                    tpl.fmt_ts(store.premium_until(uid)) if store.is_premium(uid) else "",
                    tpl.fmt_ts(ban.get("until")) if ban else "", _dl_total(uid),
                    tpl.fmt_ts(first.get(str(uid))) if first.get(str(uid)) else "",
                    tpl.fmt_ts(last.get(str(uid))) if last.get(str(uid)) else ""])
    return aioweb.Response(text="\ufeff" + out.getvalue(), content_type="text/csv",
                           headers={"Content-Disposition": 'attachment; filename="tiksaves-users.csv"'})


async def users_bulk(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    back = str(form.get("back") or "/admin/users")
    if not back.startswith("/admin/users") or "//" in back:
        back = "/admin/users"
    if not _csrf_ok(request, csrf, form):
        return _redirect(back, "Сессия устарела, повторите.", "err")
    ids = [_parse_int(v, 0, 0) for v in form.getall("uid", [])][:200]
    ids = [u for u in ids if u]
    if not ids:
        return _redirect(back, "Никого не выбрано — отметь пользователей галочками.", "err")
    action = str(form.get("action") or "")
    actor = rec.get("username") or "web"
    notify = bool(form.get("notify"))
    done = skipped = notified = 0
    if action == "premium":
        days = _parse_int(form.get("plan"), 30, 1, 3650)
        for uid in ids:
            until = store.grant_premium(uid, days)
            done += 1
            if notify and await _notify_user(request, uid, PREMIUM_NOTICE, until=tpl.fmt_ts(until)):
                notified += 1
        store.web_audit_append(actor, "premium_grant", f"{done} чел. на {days} дн. (список пользователей)")
        msg = f"Premium выдан: {done} чел. на {days} дн." + (f", уведомлено: {notified}" if notified else "")
    elif action == "unpremium":
        done = sum(1 for u in ids if store.revoke_premium(u))
        store.web_audit_append(actor, "premium_revoke", f"{done} чел. (список пользователей)")
        msg = f"Premium снят: {done} чел."
    elif action == "ban":
        hours = _parse_int(form.get("hours"), 24, 1, 87600)
        reason = str(form.get("reason_preset") or "Нарушение правил")[:200]
        until = int(time.time()) + hours * 3600
        for uid in ids:
            if is_admin(uid):
                skipped += 1
                continue
            store.set_ban(uid, until, reason, 0)
            done += 1
            if notify and await _notify_user(request, uid, BAN_NOTICE, until=tpl.fmt_ts(until), reason=html.escape(reason)):
                notified += 1
        store.web_audit_append(actor, "ban", f"{done} чел., {hours} ч, причина: {reason} (список пользователей)")
        msg = f"Забанено: {done}" + (f", администраторов пропущено: {skipped}" if skipped else "") + (f", уведомлено: {notified}" if notified else "")
    elif action == "unban":
        done = sum(1 for u in ids if store.unban(u))
        store.web_audit_append(actor, "unban", f"{done} чел. (список пользователей)")
        msg = f"Разбанено: {done}"
    elif action == "message":
        text = str(form.get("text") or "").strip()[:3000]
        bot = request.app.get("bot")
        if not text:
            return _redirect(back, "Пустое сообщение.", "err")
        if bot is None:
            return _redirect(back, "Бот ещё не готов.", "err")
        failed = 0
        for uid in ids[:50]:
            try:
                await bot.send_message(uid, text, parse_mode=None)
                done += 1
            except Exception:  # noqa: BLE001
                failed += 1
            await asyncio.sleep(0.05)
        store.web_audit_append(actor, "message", f"{done} чел. (список пользователей)")
        msg = f"Отправлено: {done}" + (f", не доставлено: {failed}" if failed else "") + (" (лимит 50 за раз)" if len(ids) > 50 else "")
    else:
        return _redirect(back, "Неизвестное действие.", "err")
    return _redirect(back, msg, "ok" if done else "err")


def _read_image(form) -> Tuple[Optional[bytes], str, str]:
    """Картинка из multipart-формы: проверка размера и типа по сигнатуре. -> (байты, имя, ошибка)."""
    from core import web_broadcast as wb
    up = form.get("image")
    if up is None or not getattr(up, "filename", ""):
        return None, "image.jpg", ""
    data = up.file.read(wb.MAX_IMAGE_BYTES + 1)
    if len(data) > wb.MAX_IMAGE_BYTES:
        return None, "image.jpg", "Картинка больше 10 МБ."
    kind = wb.sniff_image(data)
    if not kind:
        return None, "image.jpg", "Картинка должна быть JPG, PNG или WEBP."
    return data, f"image.{kind}", ""


def _find_user(uid: int) -> Optional[int]:
    return uid if store.user_exists(uid) else None


async def user_detail(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    uid = _parse_int(request.match_info.get("uid"), 0, 0)
    if not _find_user(uid):
        return _redirect("/admin/users", "Пользователь не найден.", "err")

    label = store.get_user_label(uid) or str(uid)
    uname = _user_username(uid)
    prem_until = store.premium_until(uid)
    ban = store.get_ban(uid)
    us = ((store.data.get("user_stats", {}) or {}).get("downloads", {}) or {}).get(str(uid), {}) or {}
    first_seen = (store.data.get("first_seen", {}) or {}).get(str(uid), 0)
    last_seen = (store.data.get("last_seen", {}) or {}).get(str(uid), 0)
    from i18n import get_lang
    ini = (label.lstrip("@")[:1] or "?").upper()

    hero = (f'<div class="hero-ev"><span class="avatar big" aria-hidden="true">{tpl.esc(ini)}</span><div class="grow">'
            f'<h2>{tpl.esc(label)}</h2><div class="row">{_status_cell(uid)} <span class="mono dim">{uid}</span>'
            f'{(" <a href=\"https://t.me/" + tpl.esc(uname) + "\" target=\"_blank\" rel=\"noopener noreferrer\">@" + tpl.esc(uname) + "</a>") if uname else ""}'
            f' <button class="copy" type="button" data-copy="{uid}" aria-label="Копировать ID">{tpl.icon("copy", "sm")}</button></div></div>'
            f'<div class="row"><a class="btn ghost small" href="/admin/logs?q={uid}">События в журнале →</a></div></div>')
    cards = tpl.kpi_grid([
        tpl.kpi_card("Видео", us.get("video_ops", 0), icon_name="download"),
        tpl.kpi_card("Фото", us.get("photo_ops", 0)),
        tpl.kpi_card("Отправлено файлов", int(us.get("video_sent", 0) or 0) + int(us.get("photos_sent", 0) or 0)),
        tpl.kpi_card("Язык", get_lang(uid)),
    ])
    info_rows = [
        ("Первый визит", tpl.time_tag(first_seen) if first_seen else "—"),
        ("Последний визит", tpl.time_tag(last_seen) if last_seen else "—"),
        ("Premium до", f"{tpl.esc(tpl.fmt_ts(prem_until))} <span class='dim'>· осталось {tpl.esc(_left(prem_until))}</span>" if store.is_premium(uid) else "—"),
        ("Бан", (f'{tpl.badge("активен", "bad")} до {tpl.esc(tpl.fmt_ts(ban.get("until")))} · осталось {tpl.esc(_left(int(ban.get("until", 0))))}'
                 f' · {tpl.esc(ban.get("reason"))}') if ban else tpl.badge("нет", "ok")),
    ]
    profile = tpl.panel("Профиль", _kv(info_rows))

    plan_opts = "".join(f'<option value="{v}"{" selected" if v == "30" else ""}>{l}</option>' for v, l in PREMIUM_PLANS_DAYS)
    dur_opts = "".join(f'<option value="{v}"{" selected" if v == "24" else ""}>{l}</option>' for v, l in BAN_DURATIONS)
    reason_opts = "".join(f'<option>{tpl.esc(r)}</option>' for r in BAN_REASONS)
    notify = '<label class="check"><input type="checkbox" name="notify" value="1" checked> Сообщить пользователю</label>'
    if ban:
        ext = "".join(f'<button class="btn ghost small" name="extend" value="{h}" type="submit">+{t}</button>' for h, t in (("24", "1д"), ("168", "7д"), ("720", "30д")))
        ban_block = (f'<form method="post" action="/admin/users/{uid}" class="row">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="extend_ban">{ext}</form>'
                     f'<form method="post" action="/admin/users/{uid}" class="mt-1">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="unban">'
                     f'<button class="btn small" type="submit">Разбанить</button></form>')
    elif is_admin(uid):
        ban_block = '<p class="muted">Администраторов нельзя блокировать через панель.</p>'
    else:
        ban_block = (f'<form method="post" action="/admin/users/{uid}" data-confirm="Забанить пользователя?" data-confirm-ok="Забанить">'
                     f'{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="ban">'
                     f'<div class="field"><label>Срок</label><select name="hours">{dur_opts}</select></div>'
                     f'<div class="field"><label>Причина</label><select name="reason_preset">{reason_opts}</select></div>'
                     f'<div class="field"><label>Своя причина</label><input name="reason" type="text" maxlength="200"></div>{notify}'
                     f'<button class="btn danger small" type="submit">Забанить</button></form>')
    ext_p = "".join(f'<button class="btn ghost small" name="days" value="{d}" type="submit">+{d}д</button>' for d in (7, 30, 90))
    prem_block = (f'<form method="post" action="/admin/users/{uid}">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="grant_premium">'
                  f'<div class="field"><label>Срок</label><select name="days">{plan_opts}</select></div>{notify}'
                  f'<button class="btn small" type="submit">Выдать Premium</button></form>')
    if store.is_premium(uid):
        prem_block += (f'<form method="post" action="/admin/users/{uid}" class="row mt-1">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="grant_premium">{ext_p}</form>'
                       f'<form method="post" action="/admin/users/{uid}" class="mt-1" data-confirm="Снять Premium?" data-confirm-ok="Снять">{tpl.csrf_input(csrf)}'
                       f'<input type="hidden" name="action" value="revoke_premium"><button class="btn ghost small" type="submit">Снять Premium</button></form>')
    msg_block = (f'<form method="post" action="/admin/users/{uid}" enctype="multipart/form-data">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="message">'
                 f'<div class="field"><label>Фото (необязательно)</label>{tpl.dropzone("uimg", "image", "Перетащи фото сюда")}</div>'
                 f'<div class="field"><label>Сообщение (обычный текст)</label><textarea name="text" maxlength="3000" required class="short" placeholder="Текст сообщения…"></textarea></div>'
                 f'<button class="btn small" type="submit">Отправить</button></form>')
    actions = tpl.panel("Действия", f'<div class="grid g3"><div><h3 class="mb-1">🚫 Бан</h3>{ban_block}</div>'
                                    f'<div><h3 class="mb-1">💎 Premium</h3>{prem_block}</div><div><h3 class="mb-1">✉️ Сообщение</h3>{msg_block}</div></div>')

    history = store.get_history(uid)[::-1]

    def _hist_row(h: Dict[str, Any]) -> List[str]:
        url = str(h.get("u") or "")
        return [tpl.esc(tpl.fmt_ts(h.get("ts"))), tpl.esc(h.get("s")), tpl.esc(h.get("k")),
                f'<a href="{tpl.esc(url)}" target="_blank" rel="noopener noreferrer" class="mono">{tpl.esc(_short_url(url))}</a>' if url else "—"]

    head_n = 8
    hist_html = tpl.table(["Время", "Источник", "Тип", "Ссылка"], [_hist_row(h) for h in history[:head_n]], "История пуста")
    if len(history) > head_n:
        rest = [_hist_row(h) for h in history[head_n:head_n + 40]]
        hist_html += (f'<details class="more-block"><summary>Показать ещё {len(rest)} из {tpl.fmt_num(len(history) - head_n)}</summary>'
                      + tpl.table(["Время", "Источник", "Тип", "Ссылка"], rest, "") + "</details>")
    recs, _fe = _log_records(limit_bot=6000, limit_web=0, with_file=False)
    mine_all = [r for r in recs if str(uid) in r.get("detail", "") and r["category"] not in ("userstats", "videodl", "audiodl", "photodl")]
    events_html = _rel_list(mine_all[:6]) + (
        f'<p class="mt-1 mb-0"><a href="/admin/logs?q={uid}">Все события пользователя ({tpl.fmt_num(len(mine_all))}) →</a></p>' if mine_all else "")
    danger = tpl.panel("Опасная зона", f'''
      <p class="muted">Полностью удалить пользователя: профиль, язык, Premium, баны, историю скачиваний, ответ на опрос, результаты капчи.
      После этого он сможет зайти в бота как совершенно новый (капча → язык → опрос). Общая статистика по дням не меняется. <b>Действие необратимо.</b></p>
      <form method="post" action="/admin/users/{uid}" class="row end" data-confirm="Удалить пользователя {uid} и все его данные без возможности восстановления?" data-confirm-ok="Удалить навсегда">
        {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="delete_user">
        <div class="field mb-0"><label for="cid">Для подтверждения введи ID: <code>{uid}</code></label><input id="cid" name="confirm_id" type="text" inputmode="numeric" autocomplete="off" placeholder="{uid}" required></div>
        <button class="btn danger" type="submit">Удалить пользователя полностью</button>
      </form>''')
    body = (tpl.panel("", hero).replace('<div class="panel-head"><h2></h2></div>', "") + cards
            + '<div class="grid g-main">' + profile + tpl.panel("Важные события", events_html, sub="баны, Premium, ошибки, донаты") + "</div>"
            + actions + tpl.panel("Последние скачивания", hist_html, sub=f"всего в истории: {tpl.fmt_num(len(history))}") + danger)
    return _respond(request, rec, csrf, f"Пользователь {uid}", body, "users", subtitle=f"{label}")


async def user_action(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    uid = _parse_int(request.match_info.get("uid"), 0, 0)
    form = await request.post()
    back = f"/admin/users/{uid}"
    if not _csrf_ok(request, csrf, form):
        return _redirect(back, "Сессия устарела, повторите.", "err")
    action = str(form.get("action") or "")
    actor = rec.get("username") or "web"
    notify = bool(form.get("notify"))

    if action == "ban":
        if is_admin(uid):
            return _redirect(back, "Нельзя забанить администратора.", "err")
        hours = _parse_int(form.get("hours"), 24, 1, 87600)
        reason = (str(form.get("reason") or "").strip() or str(form.get("reason_preset") or "Нарушение правил"))[:200]
        until = int(time.time()) + hours * 3600
        store.set_ban(uid, until, reason, 0)
        store.web_audit_append(actor, "ban", f"uid={uid} {hours} ч, причина: {reason}")
        sent = notify and await _notify_user(request, uid, BAN_NOTICE, until=tpl.fmt_ts(until), reason=html.escape(reason))
        return _redirect(back, f"Пользователь {uid} забанен на {_left(until)}." + (" Уведомление отправлено." if sent else ""))
    if action == "extend_ban":
        cur = store.get_ban(uid)
        if not cur:
            return _redirect(back, "Бан не найден.", "err")
        add = _parse_int(form.get("extend"), 24, 1, 87600)
        store.set_ban(uid, int(cur.get("until", 0)) + add * 3600, str(cur.get("reason", "")), int(cur.get("by", 0)))
        store.web_audit_append(actor, "ban", f"uid={uid} продлён на {add} ч")
        return _redirect(back, "Бан продлён.")
    if action == "unban":
        store.unban(uid)
        store.web_audit_append(actor, "unban", f"uid={uid}")
        return _redirect(back, "Бан снят.")
    if action == "grant_premium":
        days = _parse_int(form.get("days"), 30, 1, 3650)
        until = store.grant_premium(uid, days)
        store.web_audit_append(actor, "premium_grant", f"uid={uid} days={days}")
        sent = notify and await _notify_user(request, uid, PREMIUM_NOTICE, until=tpl.fmt_ts(until))
        return _redirect(back, f"Premium выдан на {days} дн. (до {tpl.fmt_ts(until)})." + (" Уведомление отправлено." if sent else ""))
    if action == "revoke_premium":
        store.revoke_premium(uid)
        store.web_audit_append(actor, "premium_revoke", f"uid={uid}")
        return _redirect(back, "Premium снят.")
    if action == "delete_user":
        if str(form.get("confirm_id") or "").strip() != str(uid):
            return _redirect(back, "ID для подтверждения не совпал — пользователь не удалён.", "err")
        removed = store.delete_user(uid)
        store.web_audit_append(actor, "delete_user", f"uid={uid}; удалено разделов: {len(removed)}")
        return _redirect("/admin/users", f"Пользователь {uid} удалён полностью ({sum(removed.values())} записей). Теперь он может зайти заново.")
    if action == "message":
        text = str(form.get("text") or "").strip()[:3000]
        bot = request.app.get("bot")
        image, image_name, problem = _read_image(form)
        if problem:
            return _redirect(back, problem, "err")
        if not text and not image:
            return _redirect(back, "Пустое сообщение.", "err")
        if bot is None:
            return _redirect(back, "Бот ещё не готов.", "err")
        try:
            if image:
                from aiogram.types import BufferedInputFile
                await bot.send_photo(uid, BufferedInputFile(image, filename=image_name), caption=text[:1024] or None, parse_mode=None)
            else:
                await bot.send_message(uid, text, parse_mode=None)
        except Exception as e:
            log.info("web: message to %s failed: %s", uid, e)
            return _redirect(back, "Не удалось отправить: пользователь мог заблокировать бота.", "err")
        store.web_audit_append(actor, "message", f"uid={uid}")
        return _redirect(back, "Сообщение отправлено.")
    return _redirect(back, "Неизвестное действие.", "err")


# ------------------------------------------------------------------ bans
def _left(ts: int) -> str:
    """Сколько осталось до момента ts: «3 д 4 ч», «5 ч 10 мин», «меньше минуты»."""
    sec = int(ts) - int(time.time())
    if sec <= 0:
        return "истёк"
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d >= 365:
        return f"{d // 365} г {d % 365 // 30} мес"
    if d:
        return f"{d} д {h} ч"
    if h:
        return f"{h} ч {m} мин"
    return f"{m} мин" if m else "меньше минуты"


def _parse_ids(raw: Any, limit: int = 200) -> List[int]:
    """Telegram ID из произвольного текста: через пробел, запятую, перенос строки."""
    seen: Dict[int, None] = {}
    for m in re.finditer(r"\d{5,15}", str(raw or "")):
        seen.setdefault(int(m.group(0)), None)
        if len(seen) >= limit:
            break
    return list(seen)


async def _notify_user(request: aioweb.Request, uid: int, key: str, **kw: Any) -> bool:
    bot = request.app.get("bot")
    if bot is None:
        return False
    try:
        from i18n import tr
        await bot.send_message(uid, tr(uid, key, **kw), parse_mode="HTML")
        return True
    except Exception as exc:  # noqa: BLE001
        log.info("web: notify %s failed: %s", uid, exc)
        return False


BAN_NOTICE = "🚫 Доступ к боту ограничен до {until}.\nПричина: {reason}"
PREMIUM_NOTICE = "💎 Тебе выдан Premium до {until}. Спасибо, что ты с нами!"
BAN_DURATIONS = (("1", "1 час"), ("24", "1 день"), ("72", "3 дня"), ("168", "7 дней"), ("720", "30 дней"), ("87600", "Навсегда"))
BAN_REASONS = ("Нарушение правил", "Спам / флуд", "Злоупотребление ботом", "Мошенничество", "Запрещённый контент", "По просьбе пользователя")
PREMIUM_PLANS_DAYS = (("7", "7 дней"), ("30", "30 дней"), ("90", "90 дней"), ("180", "180 дней"), ("365", "1 год"))


async def bans(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "bans")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    now = int(time.time())
    bans_list = store.list_bans()
    soon = sum(1 for _u, until, _r, _b in bans_list if until - now < 86400)
    forever = sum(1 for _u, until, _r, _b in bans_list if until - now > 5 * 365 * 86400)
    cards = tpl.kpi_grid([
        tpl.kpi_card("Активных банов", len(bans_list), icon_name="bans", tone=("bad" if bans_list else "")),
        tpl.kpi_card("Снимутся за сутки", soon, foot="истекают < 24 ч"),
        tpl.kpi_card("Бессрочные", forever, foot="больше 5 лет"),
        tpl.kpi_card("Всего пользователей", store.get_users_count(), icon_name="users"),
    ])
    dur_opts = "".join(f'<option value="{v}"{" selected" if v == "24" else ""}>{l}</option>' for v, l in BAN_DURATIONS)
    reason_opts = "".join(f'<option>{tpl.esc(r)}</option>' for r in BAN_REASONS)
    form = f"""
    <form method="post" action="/admin/bans" data-confirm="Забанить выбранных пользователей?" data-confirm-ok="Забанить">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="ban">
      <div class="field"><label for="ids">Telegram ID (можно несколько — через пробел, запятую или с новой строки)</label>
        <textarea id="ids" name="ids" required class="short" placeholder="123456789&#10;987654321"></textarea></div>
      <div class="grid g3">
        <div class="field"><label for="dur">Срок</label><select id="dur" name="hours">{dur_opts}</select></div>
        <div class="field"><label for="rs">Причина</label><select id="rs" name="reason_preset">{reason_opts}</select></div>
        <div class="field"><label for="rc">Своя причина (вместо списка)</label><input id="rc" name="reason" type="text" maxlength="200"></div>
      </div>
      <label class="check"><input type="checkbox" name="notify" value="1" checked> Сообщить пользователю о блокировке</label>
      <div class="row mt-1"><button class="btn danger" type="submit">Забанить</button></div>
    </form>"""
    rows = []
    for uid, until, reason, by in bans_list:
        label = store.get_user_label(uid) or str(uid)
        left = _left(until)
        extend = "".join(
            f'<button class="btn ghost small" type="submit" name="extend" value="{h}">+{t}</button>'
            for h, t in (("24", "1д"), ("168", "7д"), ("720", "30д")))
        rows.append([
            f'<input type="checkbox" name="uid" value="{uid}" form="bulk" aria-label="Выбрать {uid}">',
            f'<a href="/admin/users/{uid}">{tpl.esc(label)}</a><div class="dim small mono">{uid}</div>',
            f'<span data-v="{until}">{tpl.esc(left)}</span><div class="dim small">{tpl.esc(tpl.fmt_ts(until))}</div>',
            tpl.esc(reason or "—"),
            tpl.esc("панель/админ" if not by else str(by)),
            f'<form method="post" action="/admin/bans" class="inline row">{tpl.csrf_input(csrf)}<input type="hidden" name="uid" value="{uid}">'
            f'<input type="hidden" name="action" value="extend">{extend}'
            f'<button class="btn ghost small" type="submit" name="action" value="unban">Разбанить</button></form>',
        ])
    table = tpl.table(["", "Пользователь", "Осталось", "Причина", "Кем", ""], rows, "Банов нет", sortable=True)
    bulk = (f'<form id="bulk" method="post" action="/admin/bans" class="row mb-2" data-confirm="Снять бан у выбранных?" data-confirm-ok="Разбанить">'
            f'{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="unban_many">'
            f'<div class="search-box grow">{tpl.icon("search", "sm")}<input type="search" data-filter="#bans-table" data-hotkey-search placeholder="Найти по имени, ID или причине…"></div>'
            f'<button class="btn ghost small" type="submit">Разбанить выбранных</button></form>')
    body = (cards + tpl.panel("Забанить", form)
            + tpl.panel("Активные баны", bulk + f'<div id="bans-table">{table}</div>', flat=False))
    return _respond(request, rec, csrf, "Баны", body, "bans")


async def bans_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "bans")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/bans", "Сессия устарела, повторите.", "err")
    actor = rec.get("username") or "web"
    action = str(form.get("action") or "unban")

    if action == "ban":
        ids = _parse_ids(form.get("ids"))
        if not ids:
            return _redirect("/admin/bans", "Укажи хотя бы один Telegram ID.", "err")
        hours = _parse_int(form.get("hours"), 24, 1, 87600)
        reason = (str(form.get("reason") or "").strip() or str(form.get("reason_preset") or "Нарушение правил"))[:200]
        until = int(time.time()) + hours * 3600
        done, skipped, notified = 0, 0, 0
        for uid in ids:
            if is_admin(uid):
                skipped += 1
                continue
            store.set_ban(uid, until, reason, 0)
            done += 1
            if form.get("notify") and await _notify_user(request, uid, BAN_NOTICE, until=tpl.fmt_ts(until), reason=html.escape(reason)):
                notified += 1
        store.web_audit_append(actor, "ban", f"{done} чел., {hours} ч, причина: {reason}; ids={','.join(map(str, ids[:20]))}")
        msg = f"Забанено: {done}" + (f", администраторов пропущено: {skipped}" if skipped else "") + (f", уведомлено: {notified}" if notified else "")
        return _redirect("/admin/bans", msg, "ok" if done else "err")

    if action == "extend":
        uid = _parse_int(form.get("uid"), 0, 0)
        add = _parse_int(form.get("extend"), 24, 1, 87600)
        cur = store.get_ban(uid)
        if not cur:
            return _redirect("/admin/bans", "Бан не найден.", "err")
        store.set_ban(uid, int(cur.get("until", 0)) + add * 3600, str(cur.get("reason", "")), int(cur.get("by", 0)))
        store.web_audit_append(actor, "ban", f"uid={uid} продлён на {add} ч")
        return _redirect("/admin/bans", f"Бан продлён на {add // 24 or 1} дн.")

    if action == "unban_many":
        ids = [_parse_int(v, 0, 0) for v in form.getall("uid", [])]
        n = sum(1 for u in ids if u and store.unban(u))
        store.web_audit_append(actor, "unban", f"{n} чел.")
        return _redirect("/admin/bans", f"Разбанено: {n}" if n else "Никого не выбрано.", "ok" if n else "err")

    uid = _parse_int(form.get("uid"), 0, 0)
    if uid and store.unban(uid):
        store.web_audit_append(actor, "unban", f"uid={uid}")
        return _redirect("/admin/bans", "Бан снят.")
    return _redirect("/admin/bans", "Бан не найден.", "err")


async def premium(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "premium")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    now = int(time.time())
    active = sorted(store.premium_active_ids(), key=lambda u: store.premium_until(u))
    soon = [u for u in active if store.premium_until(u) - now < 7 * 86400]
    total_users = max(1, store.get_users_count())
    cards = tpl.kpi_grid([
        tpl.kpi_card("Активных Premium", len(active), icon_name="premium", tone="gold"),
        tpl.kpi_card("Истекают за 7 дней", len(soon), foot="можно напомнить продлить"),
        tpl.kpi_card("Доля Premium", f"{len(active) / total_users * 100:.1f}%", foot=f"из {tpl.fmt_num(total_users)}"),
        tpl.kpi_card("Всего подписок выдано", len(store.data.get("premium", {}) or {}), foot="включая истёкшие"),
    ])
    plan_opts = "".join(f'<option value="{v}"{" selected" if v == "30" else ""}>{l}</option>' for v, l in PREMIUM_PLANS_DAYS)
    grant = f"""
    <form method="post" action="/admin/premium" data-confirm="Выдать Premium выбранным пользователям?" data-confirm-ok="Выдать">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="grant">
      <div class="field"><label for="pids">Telegram ID (можно несколько — через пробел, запятую или с новой строки)</label>
        <textarea id="pids" name="ids" required class="short" placeholder="123456789&#10;987654321"></textarea></div>
      <div class="grid g3">
        <div class="field"><label for="plan">Срок</label><select id="plan" name="days_preset">{plan_opts}<option value="custom">Другой срок…</option></select></div>
        <div class="field"><label for="cd">Свой срок, дней</label><input id="cd" name="days" type="number" min="1" max="3650" placeholder="например 45"></div>
        <div class="field"><span class="lab">Параметры</span><label class="check"><input type="checkbox" name="notify" value="1" checked> Сообщить пользователю</label></div>
      </div>
      <button class="btn" type="submit">Выдать Premium</button>
    </form>"""
    rows = []
    for uid in active:
        until = store.premium_until(uid)
        left_days = max(0, (until - now) // 86400)
        label = store.get_user_label(uid) or str(uid)
        tone = "bad" if until - now < 3 * 86400 else ("warn" if until - now < 7 * 86400 else "ok")
        extend = "".join(f'<button class="btn ghost small" type="submit" name="days" value="{d}">+{d}д</button>' for d in (7, 30, 90))
        rows.append([
            f'<a href="/admin/users/{uid}">{tpl.esc(label)}</a><div class="dim small mono">{uid}</div>',
            f'<span data-v="{until}">{tpl.badge(_left(until), tone)}</span><div class="dim small">{tpl.esc(tpl.fmt_ts(until))}</div>',
            f'<form method="post" action="/admin/premium" class="inline row">{tpl.csrf_input(csrf)}<input type="hidden" name="uid" value="{uid}">'
            f'<input type="hidden" name="action" value="grant_one">{extend}'
            f'<button class="btn ghost small" type="submit" name="action" value="revoke" data-no-confirm>Снять</button></form>',
        ])
    table = tpl.table(["Пользователь", "Осталось", "Продлить"], rows, "Активных подписок нет", sortable=True)
    search = (f'<div class="search-box mb-2">{tpl.icon("search", "sm")}<input type="search" data-filter="#prem-table" data-hotkey-search '
              f'placeholder="Найти по имени или ID…"></div>')
    body = cards + tpl.panel("Выдать Premium", grant) + tpl.panel("Активные подписки", search + f'<div id="prem-table">{table}</div>')
    return _respond(request, rec, csrf, "Premium", body, "premium")


async def premium_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "premium")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/premium", "Сессия устарела, повторите.", "err")
    action = str(form.get("action") or "")
    actor = rec.get("username") or "web"

    if action == "revoke":
        uid = _parse_int(form.get("uid"), 0, 0)
        if not uid:
            return _redirect("/admin/premium", "Укажи Telegram ID.", "err")
        store.revoke_premium(uid)
        store.web_audit_append(actor, "premium_revoke", f"uid={uid}")
        return _redirect("/admin/premium", "Premium снят.")

    if action == "grant_one":  # быстрое продление из таблицы
        uid = _parse_int(form.get("uid"), 0, 0)
        days = _parse_int(form.get("days"), 30, 1, 3650)
        if not uid:
            return _redirect("/admin/premium", "Укажи Telegram ID.", "err")
        until = store.grant_premium(uid, days)
        store.web_audit_append(actor, "premium_grant", f"uid={uid} +{days} дн.")
        return _redirect("/admin/premium", f"Premium продлён на {days} дн. (до {tpl.fmt_ts(until)}).")

    ids = _parse_ids(form.get("ids") or form.get("uid"))
    if not ids:
        return _redirect("/admin/premium", "Укажи хотя бы один Telegram ID.", "err")
    preset = str(form.get("days_preset") or "30")
    days = _parse_int(form.get("days"), 0, 0, 3650) if preset == "custom" or form.get("days") else int(preset) if preset.isdigit() else 30
    days = max(1, min(3650, days or 30))
    notified = 0
    for uid in ids:
        until = store.grant_premium(uid, days)
        if form.get("notify") and await _notify_user(request, uid, PREMIUM_NOTICE, until=tpl.fmt_ts(until)):
            notified += 1
    store.web_audit_append(actor, "premium_grant", f"{len(ids)} чел. на {days} дн.; ids={','.join(map(str, ids[:20]))}")
    return _redirect("/admin/premium", f"Premium выдан: {len(ids)} чел. на {days} дн." + (f", уведомлено: {notified}" if notified else ""))


# ------------------------------------------------------------------ broadcast
_STATUS_BADGE = {
    "scheduled": ("запланирована", "info"), "queued": ("в очереди", "info"), "running": ("идёт", "warn"),
    "done": ("завершена", "ok"), "stopped": ("остановлена", "mute"), "failed": ("сбой", "bad"),
}


def _bc_fmt_dt(ts: Any) -> str:
    return tpl.fmt_ts(ts) if ts else "—"


def _bc_history_table(limit: int = 15) -> str:
    from core import web_broadcast as wb
    rows = []
    for h in wb.history()[:limit]:
        label, tone = _STATUS_BADGE.get(h.get("status"), (h.get("status"), "mute"))
        total = int(h.get("total") or 0)
        rate = f"{(int(h.get('ok') or 0) / total * 100):.0f}%" if total else "—"
        rows.append([
            f'<a href="/admin/broadcast/{tpl.esc(h["id"])}">{tpl.esc(_bc_fmt_dt(h.get("created_ts")))}</a>',
            tpl.esc(wb.audience_label(h.get("audience", ""))),
            tpl.badge(label, tone),
            f'{tpl.fmt_num(h.get("ok", 0))} / {tpl.fmt_num(total)}',
            rate,
            tpl.esc((h.get("text") or "")[:60]),
        ])
    return tpl.table(["Создана", "Аудитория", "Статус", "Доставлено", "%", "Текст"], rows, "Рассылок ещё не было")


async def broadcast(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from core import web_broadcast as wb
    from core.nudge_texts import BROADCAST_PRESETS
    counts = wb.audience_counts()
    bot_chips = "".join(f'<button type="button" class="chip" data-insert="@{k}" title="Добавить кнопку @{k}">{tpl.esc(v[1])}</button>'
                        for k, v in wb.BOT_BUTTONS.items())
    mine = wb.list_templates()
    preset_opts = ('<option value="">— написать свой текст —</option>'
                   + "".join(f'<option value="{tpl.esc(pid)}" data-text="{tpl.esc(vals[1]["ru"])}">{tpl.esc(vals[0])}</option>'
                             for pid, vals in BROADCAST_PRESETS.items())
                   + ('<optgroup label="Мои шаблоны">' + "".join(
                       f'<option value="my:{tpl.esc(t["name"])}" data-text="{tpl.esc(t["text"])}" data-buttons="{tpl.esc(t.get("buttons", ""))}">{tpl.esc(t["name"])}</option>'
                       for t in mine) + "</optgroup>" if mine else ""))
    aud_cards = "".join(
        f'<label class="aud-card"><input type="radio" name="audience" value="{k}" data-count="{counts.get(k, 0)}"{" checked" if k == "all" else ""}>'
        f'<b>{tpl.esc(l)}</b><span>{tpl.fmt_num(counts.get(k, 0))} чел.</span></label>' for k, l in wb.AUDIENCES)
    active = [j for j in wb.JOBS.values() if j.status in ("queued", "running")]
    banner = ""
    if active:
        j = active[0]
        banner = (f'<div class="alert info">Сейчас идёт рассылка <b>{tpl.esc(j.id)}</b>: {tpl.fmt_num(j.done)} из {tpl.fmt_num(j.total)}. '
                  f'<a href="/admin/broadcast/{tpl.esc(j.id)}">Открыть прогресс →</a></div>')

    def step(n: int, title: str, hint: str, inner: str) -> str:
        return (f'<section class="step-card"><div class="step-head"><span class="step-n">{n}</span>'
                f'<div><h3>{tpl.esc(title)}</h3><p>{tpl.esc(hint)}</p></div></div>{inner}</section>')

    s1 = step(1, "Что написать", "Можно взять готовый шаблон или написать своё. Текст сам переведётся на язык каждого получателя.", f"""
      <div class="field"><label for="preset">Шаблон</label><select id="preset" data-bc-preset>{preset_opts}</select></div>
      <div class="field"><label for="txt">Текст сообщения</label>
        <div class="fmt-bar" role="toolbar" aria-label="Форматирование">
          <button type="button" class="chip" data-wrap="**" title="Жирный"><b>Ж</b></button>
          <button type="button" class="chip" data-wrap="*" title="Курсив"><i>К</i></button>
          <button type="button" class="chip" data-wrap="__" title="Подчёркнутый"><u>П</u></button>
          <button type="button" class="chip" data-wrap="~~" title="Зачёркнутый"><s>З</s></button>
          <button type="button" class="chip" data-wrap="`" title="Код"><code>{{}}</code></button>
          <button type="button" class="chip" data-link title="Ссылка">🔗 Ссылка</button>
        </div>
        <textarea id="txt" name="text" maxlength="3500" required class="tall" placeholder="Напиши сообщение…"></textarea>
        <div class="counter" data-counter-for="#txt"></div>
      </div>
      <div class="field"><label for="tname">Сохранить как мой шаблон (необязательно)</label>
        <input id="tname" name="tpl_name" type="text" maxlength="40" placeholder="Название шаблона, например «Новая функция»">
        <span class="dim small">Текст и кнопки сохранятся при запуске или тесте. Такое же название — перезапишет шаблон.</span></div>""")
    s2 = step(2, "Картинка и кнопки", "Это необязательно. Картинка идёт над текстом, кнопки — под ним.", f"""
      <div class="field"><label>Картинка (необязательно)</label>{tpl.dropzone("img", "image", "Перетащи фото в это окно")}</div>
      <div class="field"><label for="btns">Кнопки</label>
        <div class="chips mb-1" role="group" aria-label="Готовые кнопки бота">{bot_chips}</div>
        <textarea id="btns" name="buttons" class="short" data-defaults="{tpl.esc(json.dumps({k: v[1] for k, v in wb.BOT_BUTTONS.items()}, ensure_ascii=False))}"
          placeholder="@donate | Поддержать проект&#10;@premium&#10;Открыть сайт | https://example.com&#10;Канал | https://t.me/channel && Чат | https://t.me/chat"></textarea>
        <span class="dim small"><b>Готовые кнопки бота</b> (с настоящим функционалом) — нажми на нужную выше, она добавится строкой <code>@ключ</code>.
        Своё название: <code>@donate | Новое название</code> (без названия — на языке пользователя).<br>
        <b>Ссылки</b>: <code>Текст | https://ссылка</code>. Каждая строка — отдельный ряд, несколько кнопок в ряду — через <code>&amp;&amp;</code>.</span></div>
""")
    s3 = step(3, "Кому отправить", "Забаненные не получают рассылку ни при каком выборе.", f'<div class="aud-grid">{aud_cards}</div>')
    s4 = step(4, "Когда отправить", "По умолчанию — сразу после нажатия кнопки «Запустить».", """
      <div class="grid g2">
        <div class="field"><label for="sch">Запланировать на (МСК)</label><input id="sch" name="schedule" type="datetime-local"><span class="dim small">Оставь пустым, чтобы отправить сразу.</span></div>
        <div class="field"><span class="lab">Уведомление</span><label class="check"><input type="checkbox" name="silent" value="1"> Без звука</label></div>
      </div>""")
    preview = f"""
    <div class="phone-preview"><div class="bubble" id="bc-preview" data-empty="Здесь появится предпросмотр сообщения…"></div>
      <div class="bubble-btns" id="bc-preview-btns"></div></div>"""
    summary = f"""
    <div class="bc-summary" id="bc-summary" data-delay="{wb.BROADCAST_DELAY_SEC}">
      <div class="stat-line"><span>Получателей</span><b data-sum-count>—</b></div>
      <div class="stat-line"><span>Примерно займёт</span><b data-sum-time>—</b></div>
      <div class="stat-line"><span>Картинка</span><b data-sum-img>нет</b></div>
      <div class="row mt-2"><button class="btn grow" type="submit">🚀 Запустить рассылку</button></div>
      <div class="row mt-1"><button class="btn ghost grow" type="submit" formaction="/admin/broadcast/test" data-no-confirm>🧪 Прислать тест мне</button></div>
      <p class="dim small mt-1 mb-0">Сначала жми «Прислать тест» — сообщение придёт только тебе в Telegram.</p>
    </div>"""
    form = f"""
    <form method="post" action="/admin/broadcast" id="bc-form" enctype="multipart/form-data" class="bc-layout"
          data-confirm="Запустить рассылку? Остановить её можно будет на странице прогресса." data-confirm-ok="Запустить">
      {tpl.csrf_input(csrf)}
      <div class="bc-main">{s1}{s2}{s3}{s4}</div>
      <aside class="bc-side">{tpl.panel("Предпросмотр", preview, sub="как увидит пользователь")}{tpl.panel("Итог", summary)}</aside>
    </form>"""
    tpl_rows = [[tpl.esc(t["name"]), tpl.esc(t["text"][:70]), tpl.esc(tpl.fmt_ts(t.get("ts"))),
                 f'<form method="post" action="/admin/broadcast/template/delete" class="inline" data-confirm="Удалить шаблон «{tpl.esc(t["name"])}»?" data-confirm-ok="Удалить">'
                 f'{tpl.csrf_input(csrf)}<input type="hidden" name="name" value="{tpl.esc(t["name"])}"><button class="btn ghost small" type="submit">Удалить</button></form>']
                for t in mine]
    templates_panel = tpl.panel("Мои шаблоны", tpl.table(["Название", "Текст", "Сохранён", ""], tpl_rows, "Пока нет шаблонов — введи название в шаге 1 при запуске"), sub="выбираются в шаге 1", flat=True) if mine else ""
    body = (banner + form + templates_panel + tpl.panel("История рассылок", f'<div id="view" data-live data-interval="15">{_bc_history_table()}</div>', flat=True))
    if _fragment(request):
        return aioweb.Response(text=_bc_history_table(), content_type="text/html")
    return _respond(request, rec, csrf, "Рассылки", body, "broadcast")


async def _bc_parse_form(form, rec) -> Tuple[Optional[Dict[str, Any]], str]:
    from core import web_broadcast as wb
    text = str(form.get("text") or "").strip()
    if not text:
        return None, "Текст пустой."
    if len(text) > wb.MAX_TEXT:
        return None, f"Слишком длинный текст (максимум {wb.MAX_TEXT})."
    audience = str(form.get("audience") or "all")
    if audience not in dict(wb.AUDIENCES):
        return None, "Неизвестная аудитория."
    kb = str(form.get("kb") or "")
    if kb not in dict(wb.KEYBOARDS):
        return None, "Неизвестный набор кнопок."
    buttons, problem = wb.parse_buttons(str(form.get("buttons") or ""))
    if problem:
        return None, problem
    image, image_name = None, "image.jpg"
    up = form.get("image")
    if up is not None and getattr(up, "filename", ""):
        data = up.file.read(wb.MAX_IMAGE_BYTES + 1)
        if len(data) > wb.MAX_IMAGE_BYTES:
            return None, "Картинка больше 10 МБ."
        kind = wb.sniff_image(data)
        if not kind:
            return None, "Картинка должна быть JPG, PNG или WEBP."
        image, image_name = data, f"image.{kind}"
    scheduled = 0
    sched = str(form.get("schedule") or "").strip()
    if sched:
        try:
            dt = datetime.strptime(sched, "%Y-%m-%dT%H:%M").replace(tzinfo=config.MSK_TZ)
        except ValueError:
            return None, "Неверная дата отправки."
        scheduled = int(dt.timestamp())
        if scheduled < time.time() + 30 or scheduled > time.time() + 30 * 86400:
            return None, "Время отправки — от 30 секунд до 30 дней вперёд."
    tname = str(form.get("tpl_name") or "").strip()
    if tname:
        wb.save_template(tname, text, str(form.get("buttons") or ""))
    return {"text": text, "audience": audience, "kb": kb, "buttons": buttons, "image": image, "image_name": image_name,
            "silent": bool(form.get("silent")), "scheduled": scheduled}, ""


async def broadcast_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/broadcast", "Сессия устарела, повторите.", "err")
    data, problem = await _bc_parse_form(form, rec)
    if not data:
        return _redirect("/admin/broadcast", problem, "err")
    bot = request.app.get("bot")
    if bot is None:
        return _redirect("/admin/broadcast", "Бот ещё не готов.", "err")
    from core import web_broadcast as wb
    if any(j.status in ("queued", "running") for j in wb.JOBS.values()) and not data["scheduled"]:
        return _redirect("/admin/broadcast", "Уже идёт другая рассылка — дождись её окончания или останови.", "err")
    if not wb.audience_ids(data["audience"]):
        return _redirect("/admin/broadcast", "В выбранной аудитории нет получателей.", "err")
    actor = rec.get("username") or "web"
    job = wb.create_job(actor, data["text"], data["audience"], data["kb"], data["buttons"], data["silent"],
                        data["scheduled"], data["image"], data["image_name"])
    wb.start_job(bot, job)
    store.web_audit_append(actor, "broadcast", f"{job.id} · {wb.audience_label(job.audience)} · {data['text'][:100]}")
    msg = "Рассылка запланирована." if data["scheduled"] else "Рассылка запущена."
    return _redirect(f"/admin/broadcast/{job.id}", msg)


async def broadcast_template_delete(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/broadcast", "Сессия устарела, повторите.", "err")
    from core import web_broadcast as wb
    ok = wb.delete_template(str(form.get("name") or ""))
    return _redirect("/admin/broadcast", "Шаблон удалён." if ok else "Шаблон не найден.", "ok" if ok else "err")


async def broadcast_test(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/broadcast", "Сессия устарела, повторите.", "err")
    data, problem = await _bc_parse_form(form, rec)
    if not data:
        return _redirect("/admin/broadcast", problem, "err")
    bot = request.app.get("bot")
    tg_id = _telegram_id(rec.get("telegram_id"))
    if bot is None or not tg_id:
        return _redirect("/admin/broadcast", "Тест недоступен: нет бота или Telegram ID у этой учётной записи.", "err")
    from core import web_broadcast as wb
    ok, why = await wb.send_test(bot, tg_id, data["text"], data["kb"], data["buttons"], data["silent"],
                                 data["image"], data["image_name"])
    if ok:
        return _redirect("/admin/broadcast", "Тестовое сообщение отправлено тебе в Telegram.")
    return _redirect("/admin/broadcast", f"Не удалось отправить тест: {why or 'ошибка Telegram'}", "err")


def _bc_job_inner(job: Dict[str, Any], csrf: str) -> str:
    from core import web_broadcast as wb
    label, tone = _STATUS_BADGE.get(job.get("status"), (job.get("status"), "mute"))
    total, done = int(job.get("total") or 0), int(job.get("done") or 0)
    ok, blocked, fail = int(job.get("ok") or 0), int(job.get("blocked") or 0), int(job.get("fail") or 0)
    started = int(job.get("started_ts") or 0)
    finished = int(job.get("finished_ts") or 0)
    elapsed = (finished or int(time.time())) - started if started else 0
    eta = ""
    if job.get("status") == "running" and done and total > done:
        eta = f"≈ {int(elapsed / done * (total - done)) // 60} мин {int(elapsed / done * (total - done)) % 60} с"
    pct = (done / total * 100) if total else 0
    running = job.get("status") in ("queued", "running", "scheduled")
    stop = ""
    if running:
        stop = (f'<form method="post" action="/admin/broadcast/{tpl.esc(job["id"])}/stop" data-confirm="Остановить рассылку? Уже отправленные сообщения останутся." '
                f'data-confirm-ok="Остановить">{tpl.csrf_input(csrf)}<button class="btn danger small" type="submit">Остановить</button></form>')
    cards = tpl.kpi_grid([
        tpl.kpi_card("Доставлено", ok, foot=f"из {tpl.fmt_num(total)}", icon_name="broadcast"),
        tpl.kpi_card("Заблокировали бота", blocked, foot="не получили"),
        tpl.kpi_card("Ошибки", fail, tone=("bad" if fail else "")),
        tpl.kpi_card("Прошло", f"{elapsed // 60}м {elapsed % 60}с" if elapsed else "—", foot=(f"осталось {eta}" if eta else "")),
    ])
    progress = (f'<div class="row between"><span>{tpl.badge(label, tone)} <span class="muted small">{tpl.fmt_num(done)} из {tpl.fmt_num(total)} · {pct:.0f}%</span></span>{stop}</div>'
                f'<progress class="bar-progress" max="{max(total, 1)}" value="{done}"></progress>')
    langs = " · ".join(f"{k}: {v}" for k, v in sorted((job.get("langs") or {}).items(), key=lambda x: -x[1])) or "—"
    info = "".join(f'<div class="stat-line"><span>{k}</span><b>{v}</b></div>' for k, v in [
        ("Аудитория", tpl.esc(wb.audience_label(job.get("audience", "")))),
        ("Автор", tpl.esc(job.get("created_by", ""))),
        ("Создана", tpl.esc(_bc_fmt_dt(job.get("created_ts")))),
        ("Отправка", tpl.esc(_bc_fmt_dt(job.get("scheduled_ts") or job.get("started_ts")))),
        ("Завершена", tpl.esc(_bc_fmt_dt(job.get("finished_ts")))),
        ("Языки", tpl.esc(langs)),
        ("Кнопки", tpl.esc(dict(wb.KEYBOARDS).get(job.get("kb_kind", ""), "—") + "".join(f" · [{' | '.join(t for t, _u in row)}]" for row in (job.get("buttons") or [])))),
        ("Картинка", "да" if job.get("has_image") else "нет"),
        ("Без звука", "да" if job.get("silent") else "нет"),
    ])
    errs = job.get("errors") or []
    err_html = (tpl.panel("Ошибки отправки", "<pre class=\"code-block\">" + tpl.esc("\n".join(errs)) + "</pre>") if errs else "")
    return (tpl.panel("Прогресс", progress) + cards
            + '<div class="grid g2">' + tpl.panel("Параметры", info)
            + tpl.panel("Текст", f'<pre class="code-block">{tpl.esc(job.get("text", ""))}</pre>') + "</div>" + err_html)


async def broadcast_job(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from core import web_broadcast as wb
    job = wb.get_job_public(request.match_info["job_id"])
    if not job:
        return _redirect("/admin/broadcast", "Такой рассылки нет.", "err")
    inner = _bc_job_inner(job, csrf)
    body = inner if _fragment(request) else f'<div id="view" class="live-box" data-live data-interval="3">{inner}</div>'
    return _respond(request, rec, csrf, "Рассылка", body, "broadcast",
                    actions='<a class="btn ghost small" href="/admin/broadcast">← Все рассылки</a>',
                    subtitle=f"Рассылка {job['id']} — прогресс и итоги.")


async def broadcast_stop(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    job_id = request.match_info["job_id"]
    if not _csrf_ok(request, csrf, form):
        return _redirect(f"/admin/broadcast/{job_id}", "Сессия устарела, повторите.", "err")
    from core import web_broadcast as wb
    if wb.stop_job(job_id):
        store.web_audit_append(rec.get("username") or "web", "broadcast", f"{job_id} остановлена")
        return _redirect(f"/admin/broadcast/{job_id}", "Останавливаю рассылку…")
    return _redirect(f"/admin/broadcast/{job_id}", "Рассылка уже не идёт.", "err")


# ------------------------------------------------------------------ settings
async def settings(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "settings")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    enabled = store.is_maintenance()
    text = store.get_maintenance_text()
    maintenance_form = f"""
    <form method="post" action="/admin/settings">
      {tpl.csrf_input(csrf)}
      <input type="hidden" name="action" value="maintenance">
      <label class="check"><input type="checkbox" name="maintenance" value="1" {'checked' if enabled else ''}>
        Технический режим включён</label>
      <div class="field mt-2"><label for="mt">Текст для пользователей в тех. режиме</label>
        <textarea id="mt" name="maintenance_text" maxlength="1000">{tpl.esc(text)}</textarea></div>
      <button class="btn" type="submit">Сохранить</button>
    </form>"""
    setting_groups = {
        "Цены и донат": [],
        "Лимиты и защита": [],
    }
    for key, label, minimum, maximum, unit, restart in SETTING_SPECS:
        limit = min(maximum, config.MAX_VIDEO_MB) \
            if key == "max_video_mb" else maximum
        hint = f"{minimum}–{limit} {unit}"
        if restart:
            hint += " · вступит в силу после перезапуска"
        field = f"""
          <label class="field setting-field">
            <span>{tpl.esc(label)}</span>
            <input name="{tpl.esc(key)}" type="number" min="{minimum}" max="{limit}"
              value="{get_live_setting(key)}" required>
            <small class="muted">{tpl.esc(hint)}</small>
          </label>"""
        group = "Цены и донат" if key.startswith(("premium_stars_", "donation_preset_", "stars_")) \
            else "Лимиты и защита"
        setting_groups[group].append(field)
    group_descriptions = {
        "Цены и донат": "Укажите стоимость тарифов Premium и быстрых сумм Stars. Быстрые суммы должны быть уникальными и попадать в диапазон пользовательского доната.",
        "Лимиты и защита": "Настройте размер отправляемых файлов, ограничения скачиваний и антифлуд. Для параллельности требуется перезапуск.",
    }
    grouped_fields = "".join(
        f'<section class="settings-group"><h3>{tpl.esc(title)}</h3>'
        f'<p>{tpl.esc(group_descriptions[title])}</p>'
        f'<div class="settings-grid">{"".join(fields)}</div></section>'
        for title, fields in setting_groups.items()
    )
    runtime_form = f"""
    <form method="post" action="/admin/settings">
      {tpl.csrf_input(csrf)}
      <input type="hidden" name="action" value="runtime_settings">
      {grouped_fields}
      <p class="muted">Цены Premium и лимиты пользователей применяются сразу.
      Параллельность загрузок обновится после перезапуска бота.</p>
      <button class="btn" type="submit">Сохранить настройки</button>
    </form>"""
    plans_rows = [[f"{days} дней", f"{stars} ⭐"] for days, stars in get_premium_plans()]
    info_rows = [
        ["Бот", f"@{tpl.esc(BOT_USERNAME)}"],
        ["Веб-логин супер-админа", tpl.esc(WEB_ADMIN_USER)],
        ["Лимит файла", f"~{get_live_setting('max_video_mb')} МБ"],
        ["Потолок скачивания", f"{get_live_setting('download_hard_cap_mb')} МБ"],
        ["Параллельных скачиваний", tpl.fmt_num(get_live_setting("global_concurrency"))],
        ["Premium-множитель лимитов", f"×{get_live_setting('premium_limit_mult')}"],
        ["Автообновление yt-dlp", ("включено" if YTDLP_AUTOUPDATE else "выключено") + (" (pre)" if YTDLP_UPDATE_PRE else "")],
        ["Telegram-супер-админы", tpl.esc(", ".join(str(x) for x in sorted(ADMINS)))],
    ]
    body = tpl.panel("Цены и лимиты бота", runtime_form)
    body += tpl.panel("Технический режим", maintenance_form)
    body += tpl.panel("Тарифы Premium", tpl.table(["Срок", "Цена"], plans_rows))
    body += tpl.panel("Параметры", tpl.table(["Параметр", "Значение"], info_rows))
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Настройки", body, admin=rec, csrf=csrf, active="settings",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def settings_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "settings")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/settings", "Сессия устарела, повторите.", "err")
    action = str(form.get("action") or "maintenance")
    actor = rec.get("username") or "web"
    if action == "runtime_settings":
        try:
            values = {key: form.get(key) for key, *_ in SETTING_SPECS}
            updates = validate_setting_updates(values)
        except ValueError as exc:
            return _redirect("/admin/settings", str(exc), "err")
        store.set_runtime_settings(updates)
        store.web_audit_append(actor, "runtime_settings_update",
                               ", ".join(f"{key}={value}" for key, value in updates.items()))
        restart_notice = " Перезапустите бота, чтобы применить число параллельных загрузок." \
            if "global_concurrency" in updates else ""
        return _redirect("/admin/settings", "Настройки сохранены." + restart_notice)
    if action != "maintenance":
        return _redirect("/admin/settings", "Неизвестный тип настроек.", "err")
    enabled = form.get("maintenance") == "1"
    text = str(form.get("maintenance_text") or "").strip()[:1000]
    store.set_maintenance(enabled, text)
    store.web_audit_append(actor, "settings",
                           f"maintenance={'on' if enabled else 'off'}")
    return _redirect("/admin/settings", "Настройки сохранены.")


# ------------------------------------------------------------------ admins
def _perms_checkboxes(name: str, selected: set) -> str:
    out = []
    for key, label in PERMISSIONS.items():
        checked = " checked" if key in selected else ""
        out.append(f'<label class="check"><input type="checkbox" name="{name}" value="{tpl.esc(key)}"{checked}>'
                   f' {tpl.esc(label)}</label>')
    return "".join(out)


def _admins_panel(rec: Dict[str, Any], csrf: str, is_super: bool) -> str:
    body = tpl.panel("Единый список администраторов", """
      <p class="muted">Список синхронизируется с администраторами бота. Добавляйте и удаляйте
      администраторов командами <code>/adminadd ID</code> и <code>/admindel ID</code>.
      Каждый администратор получает логин и новый пароль лично через <code>/adminpass</code>.</p>
    """)

    for a in store.list_web_admins():
        name = a.get("username", "")
        role = a.get("role", "admin")
        perms = effective_perms(a)
        last = tpl.fmt_ts(a.get("last_login", 0)) if a.get("last_login") else "—"
        header = (f'<h3>{tpl.esc(name)} '
                  f'{tpl.badge("супер-админ", "warn") if role == "super" else tpl.badge("администратор", "acc")} '
                  f'<span class="muted small">· последний вход: {last}</span></h3>')
        if not is_super:
            body += tpl.panel(name, header + '<p class="muted">Права: ' +
                              tpl.esc(", ".join(PERMISSIONS.get(p, p) for p in perms)) + "</p>")
            continue
        edit_form = f"""
        <p class="muted">Telegram ID: <code>{tpl.esc(a.get('telegram_id'))}</code></p>
        <form method="post" action="/admin/admins">
          {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="update">
          <input type="hidden" name="username" value="{tpl.esc(name)}">
          <div class="field"><label>Права в боте и панели</label>{_perms_checkboxes('perms', perms)}</div>
          <button class="btn small" type="submit">Сохранить права</button>
        </form>""" if is_super and role != "super" else (
            '<p class="muted">Права суперадминистратора задаются конфигурацией владельца.</p>'
            if is_super else '<p class="muted">Изменять права может только суперадминистратор.</p>'
        )
        body += tpl.panel(name, header + edit_form)

    return body


async def admins(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "admins")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    is_super = rec.get("role") == "super"
    body = _admins_panel(rec, csrf, is_super)
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Администраторы", body, admin=rec, csrf=csrf, active="admins",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def admins_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "admins")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    if rec.get("role") != "super":
        return _forbidden(rec)
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/admins", "Сессия устарела, повторите.", "err")
    action = str(form.get("action") or "")
    username = str(form.get("username") or "").strip().lower()
    actor = rec.get("username") or "web"

    if action in ("create", "delete"):
        return _redirect("/admin/admins", "Список администраторов изменяется только командами бота.", "err")

    if not username or not store.get_web_admin(username):
        return _redirect("/admin/admins", "Администратор не найден.", "err")
    existing = store.get_web_admin(username) or {}

    if action == "update":
        telegram_id = _telegram_id(existing.get("telegram_id"))
        if not is_admin(telegram_id):
            return _redirect("/admin/admins", "Администратор уже удалён из списка бота.", "err")
        if telegram_id in ADMINS:
            return _redirect("/admin/admins", "Права владельца задаются конфигурацией.", "err")
        perms = [p for p in form.getall("perms", []) if p in PERMISSIONS]
        new_record = dict(existing)
        new_record.update({"role": "admin", "perms": perms})
        store.set_web_admin(username, new_record)
        store.set_bot_admin_profile(telegram_id, {
            **store.get_bot_admin_profile(telegram_id),
            "role": "admin", "perms": perms, "web_username": username,
        })
        store.web_audit_append(actor, "admin_permissions_update", f"{username}, perms={len(perms)}")
        return _redirect("/admin/admins", f"Права администратора {username} обновлены.")

    return _redirect("/admin/admins", "Неизвестное действие.", "err")


# ------------------------------------------------------------------ общие куски отображения
STAGE_NAMES = {
    "api": "API / провайдер", "handler": "Обработчик", "video": "Видео", "audio": "Звук",
    "photo": "Фото", "send": "Отправка", "download": "Скачивание", "compress": "Сжатие",
    "inline": "Inline", "youtube": "YouTube", "unknown": "Не определено", "python": "Сбой в коде",
}
ACTION_LABELS = {
    "login": "Вход в панель", "login_failed": "Неудачный вход", "ban": "Бан из панели",
    "unban": "Разбан из панели", "premium_grant": "Выдан Premium", "premium_revoke": "Снят Premium",
    "message": "Сообщение пользователю", "broadcast": "Рассылка из панели", "settings": "Тех. режим",
    "runtime_settings_update": "Изменены настройки", "password_changed": "Смена пароля",
    "password_issued_by_bot": "Пароль выдан в боте", "admin_permissions_update": "Права администратора",
}
SOURCE_LABELS = {"bot": "бот", "web": "панель", "file": "admin.log"}


def _stage_name(key: str) -> str:
    return STAGE_NAMES.get(key, key)


def _fragment(request: aioweb.Request) -> bool:
    return str(request.query.get("fragment", "")) == "1"


def _respond(request: aioweb.Request, rec: Dict[str, Any], csrf: str, title: str, body: str,
             active: str, *, actions: str = "", subtitle: str = "") -> aioweb.Response:
    """Целая страница либо только содержимое (?fragment=1) — для плавной подмены без перезагрузки."""
    if _fragment(request):
        return aioweb.Response(text=body, content_type="text/html")
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout(title, body, admin=rec, csrf=csrf, active=active,
                              flash=flash, flash_kind=kind, actions=actions, subtitle=subtitle),
        content_type="text/html",
    )


def _short_url(url: str, limit: int = 46) -> str:
    try:
        p = urlparse(url)
        text = (p.netloc.replace("www.", "") + p.path).rstrip("/")
        if p.query and len(text) < limit - 6:
            text += "?" + p.query
    except Exception:
        text = url
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _user_pill(user: Optional[Dict[str, Any]]) -> str:
    if not user:
        return ""
    uid = user.get("id")
    name = user.get("name") or (f"id {uid}" if uid else "")
    ini = (name.lstrip("@")[:1] or "?").upper()
    inner = (f'<span class="avatar sm" aria-hidden="true">{tpl.esc(ini)}</span>'
             f'<span class="t">{tpl.esc(name)}</span>'
             + (f'<span class="uid">{tpl.esc(uid)}</span>' if uid else ""))
    if uid:
        return f'<a class="pill user" href="/admin/users/{int(uid)}" title="Открыть профиль">{inner}</a>'
    return f'<span class="pill user">{inner}</span>'


def _link_pill(url: str) -> str:
    if not url:
        return ""
    safe = tpl.esc(url)
    return (f'<a class="pill link" href="{safe}" target="_blank" rel="noopener noreferrer" title="{safe}">'
            f'{tpl.icon("link", "sm")}<span class="t">{tpl.esc(_short_url(url))}</span></a>'
            f'<button class="copy" type="button" data-copy="{safe}" title="Копировать ссылку" aria-label="Копировать ссылку">'
            f'{tpl.icon("copy", "sm")}</button>')


def _day_label(ts: int) -> str:
    from web.analytics import MONTHS_GEN, WEEKDAYS
    dt = datetime.fromtimestamp(ts, config.MSK_TZ) if ts else None
    if not dt:
        return "Без даты"
    today = msk_now().date()
    if dt.date() == today:
        return "Сегодня"
    if dt.date() == today - timedelta(days=1):
        return "Вчера"
    return f"{dt.day} {MONTHS_GEN[dt.month - 1]} {dt.year}, {WEEKDAYS[dt.weekday()]}"


def _event_html(item: Dict[str, Any]) -> str:
    """Одна запись журнала: иконка по типу, пользователь, ссылка и поля вместо сырого HTML."""
    from core.log_events import meta_for, parse_event
    source = str(item.get("source") or "bot")
    category = str(item.get("category") or "")
    action = str(item.get("action") or "")
    ts = _parse_int(item.get("ts"), 0)
    detail = str(item.get("detail") or "")
    raw = str(item.get("raw") or detail)

    if source == "bot":
        parsed = parse_event(category, raw)
        icon_e, label, tone = meta_for(category)
        notes = [v for _i, lbl, v in parsed["fields"] if not lbl and v]
        title = parsed["title"] or (notes.pop(0).lstrip("🚀🛑⏹▶️ ") if notes else label)
        fields = [(i, lbl, v) for i, lbl, v in parsed["fields"] if lbl]
        user, url = parsed["user"], parsed["url"]
        if category == "dlerr" and "лимит" in title.lower():
            tone = "warn"
        if category in ("user", "botstart", "botstop", "pyerror"):
            title = label  # один заголовок вместо «Приход пользователя» + бейдж «Новый пользователь»
    else:
        icon_e, tone = ("🖥", "info") if source == "web" else ("📄", "mute")
        label = ACTION_LABELS.get(action, action or "Событие")
        title = label
        if action == "login_failed":
            tone = "bad"
        actor = str(item.get("actor") or "")
        user = None
        fields = [("", "Кто", actor)] if actor and actor != "—" else []
        url, notes = "", ([detail] if detail else [])
        parsed = {"text": f"{actor} {detail}"}

    pills: List[str] = [_user_pill(user), _link_pill(url)]
    for _i, lbl, val in fields:
        low = lbl.lower()
        if low == "причина":
            pills.append(f'<span class="pill reason"><span class="k">{tpl.esc(lbl)}</span>{tpl.esc(val)}</span>')
        else:
            pills.append(f'<span class="pill"><span class="k">{tpl.esc(lbl)}</span>{tpl.esc(val)}</span>')
    for note in notes[:3]:
        pills.append(f'<span class="pill">{tpl.esc(note)}</span>')
    if source == "bot" and category == "dlerr":
        try:
            from core.log_events import plain
            from i18n.error_explain import explain_log_line
            hint = plain(explain_log_line(raw.split("\n")) or "")
            if hint and "unknown" not in hint.lower():
                pills.append(f'<span class="pill hint">{tpl.esc(hint)}</span>')
        except Exception:
            pass

    text = str(parsed.get("text") or detail)
    search = f"{title} {label} {category} {action} {item.get('actor', '')} {text}".lower()
    src_badge = f'<span class="badge mute src">{tpl.esc(SOURCE_LABELS.get(source, source))}</span>'
    kind_badge = f'<span class="badge {tpl.esc(tone)}">{tpl.esc(label)}</span>' if label != title and category not in ("user",) else ""
    hhmm = datetime.fromtimestamp(ts, config.MSK_TZ).strftime("%H:%M") if ts else "—"
    eid = str(item.get("id") or "")
    href = f"/admin/logs/{tpl.esc(eid)}" if eid else ""
    title_html = (f'<a class="t" href="{href}">{tpl.esc(title)}</a>' if href else tpl.esc(title))
    more = f'<a class="more" href="{href}">Подробнее →</a>' if href else ""
    href_attr = f' data-href="{href}"' if href else ""
    return (
        f'<article class="ev {tpl.esc(tone)}" data-kind="{tpl.esc(source)}" data-search="{tpl.esc(search)}"{href_attr}>'
        f'<div class="ev-time">{tpl.time_tag(ts, "%H:%M") if ts else hhmm}</div>'
        f'<div class="ev-ico" aria-hidden="true">{tpl.esc(icon_e)}</div>'
        f'<div class="ev-body"><div class="ev-title">{title_html} {kind_badge}{src_badge}{more}</div>'
        f'<div class="ev-meta">{"".join(p for p in pills if p)}</div>'
        f'<details class="raw"><summary>Исходный текст</summary><pre>{tpl.esc(text)}</pre></details></div></article>'
    )


def _feed_html(records: List[Dict[str, Any]], empty: str = "Событий пока нет") -> str:
    if not records:
        return tpl.empty_state("Событий нет", empty)
    out: List[str] = []
    last_day = None
    counts: Dict[str, int] = {}
    for r in records:
        counts[_day_label(_parse_int(r.get("ts"), 0))] = counts.get(_day_label(_parse_int(r.get("ts"), 0)), 0) + 1
    for r in records:
        day = _day_label(_parse_int(r.get("ts"), 0))
        if day != last_day:
            out.append(f'<div class="day-sep">{tpl.esc(day)} <span class="ev-day-count">· {counts[day]} на странице</span></div>')
            last_day = day
        out.append(_event_html(r))
    return f'<div class="feed">{"".join(out)}</div>'


# ------------------------------------------------------------------ dashboard
def _delta_chip(cur: int, prev: Optional[int], bad_up: bool):
    from web import analytics
    if prev is None:
        return "", ""
    pct = ((cur - prev) / prev * 100.0) if prev else (None if cur == 0 else 100.0)
    text, tone = analytics.delta_view(pct, bad_up)
    return text, ("" if tone == "mute" else tone)


def _dashboard_inner(request: aioweb.Request) -> str:
    from web import analytics, charts
    days = analytics.buckets("day", count=14)
    today, yday = days[-1].data, days[-2].data
    fn = analytics.METRICS
    vid_t, vid_y = fn["video"][1](today), fn["video"][1](yday)
    pho_t, pho_y = fn["photo"][1](today), fn["photo"][1](yday)
    err_t, err_y = fn["errors"][1](today), fn["errors"][1](yday)
    new_t, new_y = fn["users"][1](today), fn["users"][1](yday)
    sent_t, sent_y = vid_t + pho_t, vid_y + pho_y
    users_total = store.get_users_count()

    d1, t1 = _delta_chip(sent_t, sent_y, False)
    d2, t2 = _delta_chip(err_t, err_y, True)
    d3, t3 = _delta_chip(new_t, new_y, False)
    spark_sent = [fn["video"][1](b.data) + fn["photo"][1](b.data) for b in days]
    cards = [
        tpl.kpi_card("Пользователей", users_total, delta=(f"+{new_t} сегодня" if new_t else ""), delta_tone="ok" if new_t else "",
                     foot="", spark=charts.sparkline([fn["users"][1](b.data) for b in days], tone="c1"), icon_name="users"),
        tpl.kpi_card("Файлов сегодня", sent_t, delta=d1, delta_tone=t1, foot="к вчера",
                     spark=charts.sparkline(spark_sent, tone="c0"), icon_name="download"),
        tpl.kpi_card("Ошибок сегодня", err_t, delta=d2, delta_tone=t2, foot="к вчера", tone=("bad" if err_t else ""),
                     spark=charts.sparkline([fn["errors"][1](b.data) for b in days], tone="c2"), icon_name="errors"),
        tpl.kpi_card("Stars сегодня", fn["stars"][1](today), foot=f"за 14 дней: {tpl.fmt_num(sum(fn['stars'][1](b.data) for b in days))}",
                     tone="gold", spark=charts.sparkline([fn["stars"][1](b.data) for b in days], tone="c3"), icon_name="premium"),
    ]

    chart = charts.bar_chart(
        [b.label for b in days], [b.full for b in days],
        [("Видео", [fn["video"][1](b.data) for b in days]),
         ("Фото", [fn["photo"][1](b.data) for b in days]),
         ("Звук", [fn["audio"][1](b.data) for b in days])],
        unit="шт.", title="Отправлено файлов за 14 дней",
    ) + charts.legend(["Видео", "Фото", "Звук"])

    bot_ready = request.app.get("bot") is not None
    uptime = max(0, int(time.time() - float(request.app.get("started_ts", time.time()))))
    uptime_text = (f"{uptime // 86400} д {uptime % 86400 // 3600} ч" if uptime >= 86400
                   else f"{uptime // 3600} ч {uptime % 3600 // 60} мин")
    try:
        from core import local_bot_api
        api_mode = "локальный (до 2 ГБ)" if local_bot_api.STATE.get("mode") == "local" else "облачный (~50 МБ)"
    except Exception:
        api_mode = "—"
    last_start = last_stop = 0
    for _ev in reversed(store.data.get("system_events", []) or []):
        if not last_start and _ev.get("category") == "botstart":
            last_start = int(_ev.get("ts") or 0)
        if not last_stop and _ev.get("category") == "botstop":
            last_stop = int(_ev.get("ts") or 0)
        if last_start and last_stop:
            break
    status = "".join(
        f'<div class="stat-line"><span>{tpl.esc(k)}</span><b>{v}</b></div>' for k, v in [
            ("Бот", tpl.badge("подключён", "ok") if bot_ready else tpl.badge("панель автономна", "warn")),
            ("Работает", tpl.esc(uptime_text)),
            ("Последний запуск", tpl.time_tag(last_start) if last_start else "—"),
            ("Последняя остановка", tpl.time_tag(last_stop) if last_stop else "—"),
            ("Bot API", tpl.esc(api_mode)),
            ("Premium активен", tpl.fmt_num(len(store.premium_active_ids()))),
            ("Активных банов", tpl.fmt_num(len(store.list_bans()))),
            ("Тех. режим", tpl.badge("ВКЛ", "warn") if store.is_maintenance() else tpl.badge("выкл", "ok")),
            ("Лимит файла", f"~{tpl.esc(get_live_setting('max_video_mb'))} МБ"),
            ("Параллельных загрузок", tpl.fmt_num(get_live_setting("global_concurrency"))),
        ]
    )

    recent_all, _err = _log_records(limit_bot=40, limit_web=10, with_file=False)
    feed = _feed_html(recent_all[:8], "Событий пока нет")

    by_stage, _by_type, total_week = analytics.error_distribution("week")
    stage_block = charts.donut([(_stage_name(k), v) for k, v in sorted(by_stage.items(), key=lambda x: -x[1])],
                               center_label="за неделю") if total_week else tpl.empty_state("Ошибок за неделю нет", "Так держать 🎉")

    quick = ('<div class="quick">'
             f'<a href="/admin/errors">{tpl.icon("errors")}<span>Ошибки по периодам</span></a>'
             f'<a href="/admin/logs?category=dlerr">{tpl.icon("logs")}<span>Журнал ошибок</span></a>'
             f'<a href="/admin/users">{tpl.icon("users")}<span>Пользователи</span></a>'
             f'<a href="/admin/stats">{tpl.icon("stats")}<span>Статистика</span></a></div>')

    return (
        tpl.kpi_grid(cards)
        + '<div class="grid g-main">'
        + tpl.panel("Активность за 14 дней", f'<div class="chart-box">{chart}</div>', sub="файлов отправлено")
        + tpl.panel("Состояние бота", status)
        + "</div>"
        + '<div class="grid g-main">'
        + tpl.panel("Последние события", feed,
                    actions='<a class="btn ghost small" href="/admin/logs">Весь журнал →</a>')
        + '<div>' + tpl.panel("Ошибки за неделю", stage_block, actions='<a class="btn ghost small" href="/admin/errors">Подробнее</a>')
        + tpl.panel("Быстрый переход", quick) + "</div></div>"
    )


async def dashboard(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "dashboard")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    inner = _dashboard_inner(request)
    body = inner if _fragment(request) else f'<div id="view" class="live-box" data-live data-interval="12">{inner}</div>'
    return _respond(request, rec, csrf, "Дашборд", body, "dashboard")


# ------------------------------------------------------------------ users
# ------------------------------------------------------------------ stats
METRIC_ORDER = ("video", "photo", "audio", "users", "stars", "bans", "errors")


async def stats(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "stats")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from web import analytics, charts
    period = request.query.get("p", "day")
    period = period if period in analytics.PERIOD_KEYS else "day"
    metric = request.query.get("m", "video")
    metric = metric if metric in analytics.METRICS else "video"
    s = analytics.series(period, metric)

    def href(p=None, m=None):
        return "/admin/stats?" + urlencode({"p": p or period, "m": m or metric})

    metric_chips = "".join(
        f'<a class="chip{" active" if k == metric else ""}" href="{tpl.esc(href(m=k))}" data-swap="#view">'
        f'{tpl.esc(analytics.METRICS[k][0])}</a>' for k in METRIC_ORDER)
    dtext, dtone = analytics.delta_view(s.delta_pct, s.bad_when_up)
    cur_name = analytics.CURRENT_NAME[period]
    prev_name = analytics.PREVIOUS_NAME[period]
    cards = [
        tpl.kpi_card(f"{cur_name}", s.current, delta=(dtext if s.previous is not None else ""), delta_tone=("" if dtone == "mute" else dtone),
                     foot=(f"к {prev_name}" if prev_name else ""), icon_name="stats"),
        tpl.kpi_card("Сумма на графике", s.total, foot=f"{len(s.buckets)} точек"),
        tpl.kpi_card("В среднем", round(s.average), foot="на точку"),
        tpl.kpi_card("Пик", s.peak_value, foot=s.peak_label, tone="gold"),
    ]
    bp = "month" if period == "all" else period
    drill = [f"/admin/stats/detail?p={bp}&k={b.key}" for b in s.buckets]
    chart = charts.bar_chart([b.label for b in s.buckets], [b.full for b in s.buckets],
                             [(s.title, s.values)], title=s.title, hrefs=drill)
    table_rows = []
    for r in analytics.rows_table(period, metric):
        table_rows.append([tpl.esc(r["full"]), tpl.fmt_num(r["video"]), tpl.fmt_num(r["photo"]), tpl.fmt_num(r["audio"]),
                           tpl.fmt_num(r["users"]), tpl.fmt_num(r["stars"]), tpl.fmt_num(r["errors"])])
    table_html = tpl.table(["Период", "Видео", "Фото", "Звук", "Новых", "Stars", "Ошибок"], table_rows, "Данных нет",
                           sortable=True, num=(1, 2, 3, 4, 5, 6))
    all_t = analytics.all_time()
    from core.stats import _SOURCE_LABELS
    src = sorted(((_SOURCE_LABELS.get(k, k), int(v or 0)) for k, v in (_dl(all_t).get("by_source", {}) or {}).items()),
                 key=lambda x: -x[1])
    ud = (store.data.get("user_stats", {}) or {}).get("downloads", {}) or {}
    top = sorted(((u, int(r.get("video_ops", 0)) + int(r.get("photo_ops", 0))) for u, r in ud.items()), key=lambda x: -x[1])[:8]
    top_rows = [[f'<span class="rank">{i + 1}</span>', f'<a href="/admin/users/{int(u)}">{tpl.esc(store.get_user_label(int(u)) or u)}</a>', tpl.fmt_num(n)]
                for i, (u, n) in enumerate(top) if n]
    inner = (
        '<div class="row between mb-2">' + tpl.tabs(analytics.PERIODS, period, lambda k: href(p=k), swap="#view")
        + f'<div class="chips">{metric_chips}</div></div>'
        + tpl.kpi_grid(cards)
        + tpl.panel(f"{s.title}: динамика", f'<div class="chart-box">{chart}</div>',
                    sub={"day": "последние 30 дней", "week": "последние 12 недель", "month": "последние 12 месяцев",
                         "year": "по годам", "all": "помесячно с начала учёта"}[period])
        + '<div class="grid g2">'
        + tpl.panel("По платформам (всё время)", charts.hbars(src, empty="Платформы ещё не накоплены"))
        + tpl.panel("Топ пользователей", tpl.table(["#", "Пользователь", "Загрузок"], top_rows, "Нет данных", num=(2,)))
        + "</div>"
        + _activity_panels(90)
        + tpl.panel("Таблица по периодам", table_html, flat=True)
    )
    body = inner if _fragment(request) else f'<div id="view" class="live-box" data-live data-interval="30">{inner}</div>'
    return _respond(request, rec, csrf, "Статистика", body, "stats")


# ------------------------------------------------------------------ errors
async def errors(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "errors")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from web import analytics, charts
    period = request.query.get("p", "day")
    period = period if period in analytics.PERIOD_KEYS else "day"
    s = analytics.series(period, "errors")
    bs, stages, per_stage = analytics.error_stage_series(period)
    by_stage, by_type, dist_total = analytics.error_distribution(period)
    all_err = int(((analytics.all_time().get("errors") or {}).get("total")) or 0)

    def href(p):
        return "/admin/errors?" + urlencode({"p": p})

    dtext, dtone = analytics.delta_view(s.delta_pct, True)
    attempts = sum(analytics.attempts(b.data) for b in s.buckets) if period != "all" else \
        analytics.attempts(analytics.all_time())
    shown_errs = s.total if period != "all" else all_err
    rate = analytics.error_rate(shown_errs, attempts)
    top_stage = max(by_stage.items(), key=lambda x: x[1])[0] if by_stage else ""
    cards = [
        tpl.kpi_card(analytics.CURRENT_NAME[period], s.current, delta=(dtext if s.previous is not None else ""),
                     delta_tone=("" if dtone == "mute" else dtone), foot=(f"к {analytics.PREVIOUS_NAME[period]}" if analytics.PREVIOUS_NAME[period] else ""),
                     tone="bad" if s.current else "", icon_name="errors",
                     spark=charts.sparkline(s.values[-14:], tone="c2")),
        tpl.kpi_card("Ошибок на графике" if period != "all" else "Всего за всё время", shown_errs if period != "all" else all_err,
                     foot=f"{len(s.buckets)} точек" if period != "all" else "с начала учёта"),
        tpl.kpi_card("Ошибок на 100 загрузок", f"{rate:.1f}" if rate is not None else "—",
                     foot=f"попыток: {tpl.fmt_num(attempts)}"),
        tpl.kpi_card("Чаще всего", _stage_name(top_stage) if top_stage else "—",
                     foot=(f"{tpl.fmt_num(by_stage.get(top_stage, 0))} шт." if top_stage else "нет ошибок"), tone="gold"),
    ]
    stacked = charts.bar_chart(
        [b.label for b in bs], [b.full for b in bs],
        [(_stage_name(st), per_stage[st]) for st in stages] or [("Ошибки", s.values)],
        unit="", title="Ошибки по стадиям",
        empty_text="Ошибок за этот период нет — отличная работа 🎉",
        hrefs=[f"/admin/stats/detail?p={'month' if period == 'all' else period}&k={b.key}" for b in bs],
    ) + charts.legend([_stage_name(st) for st in stages])
    peak_note = (f'<p class="dim small mt-1 mb-0">Пик: <b>{tpl.fmt_num(s.peak_value)}</b> — {tpl.esc(s.peak_label)}</p>'
                 if s.peak_value else "")

    # таблица по периодам
    rows = []
    for r in analytics.rows_table(period):
        rate_txt = f'{r["rate"]:.1f}%' if r["rate"] is not None else "—"
        rows.append([
            tpl.esc(r["full"]), tpl.fmt_num(r["errors"]),
            tpl.fmt_num(r["attempts"]), rate_txt, tpl.esc(_stage_name(r["top_stage"]) if r["top_stage"] else "—"),
        ])
    table_html = tpl.table(["Период", "Ошибок", "Попыток", "% ошибок", "Главная стадия"], rows, "Данных пока нет",
                           sortable=True, num=(1, 2, 3))

    type_items = sorted(by_type.items(), key=lambda x: -x[1])
    dist = ('<div class="grid g2">'
            + tpl.panel("По стадиям", charts.donut([(_stage_name(k), v) for k, v in sorted(by_stage.items(), key=lambda x: -x[1])],
                                                    center_label="ошибок"))
            + tpl.panel("По типам исключений", charts.hbars(type_items, empty="Ошибок нет", total=dist_total or None))
            + "</div>")

    all_recs, _fe = _log_records(limit_bot=6000, limit_web=0, with_file=False)
    err_cats = {"dlerr", "pyerror", "providerfallback", "yt_dlp_outdated"}
    recent = _feed_html([r for r in all_recs if r["category"] in err_cats][:25], "Свежих ошибок в журнале нет")

    inner = (
        '<div class="row between mb-2">' + tpl.tabs(analytics.PERIODS, period, href, swap="#view")
        + '<a class="btn ghost small" href="/admin/logs?category=dlerr">Открыть в журнале →</a></div>'
        + tpl.kpi_grid(cards)
        + tpl.panel("Ошибки по стадиям", f'<div class="chart-box">{stacked}</div>{peak_note}',
                    sub={"day": "последние 30 дней", "week": "последние 12 недель", "month": "последние 12 месяцев",
                         "year": "по годам", "all": "помесячно с начала учёта"}[period])
        + dist
        + tpl.panel("Таблица по периодам", table_html, flat=True)
        + tpl.panel("Последние ошибки", recent, sub="из журнала событий")
    )
    body = inner if _fragment(request) else f'<div id="view" class="live-box" data-live data-interval="20">{inner}</div>'
    return _respond(request, rec, csrf, "Ошибки", body, "errors")


def _error_raw(e: Dict[str, Any]) -> str:
    """Собирает HTML-строки в том же формате, что пишет бот, — единый рендер событий."""
    lines = [f"❌ Категория: <b>{html.escape(e.get('title') or 'Ошибка')}</b>"]
    u = e.get("user")
    if u:
        lines.append(f"👤 User/id: <b>{html.escape(u.get('name') or '')} (<code>{u.get('id') or ''}</code>)</b>")
    if e.get("stage"):
        lines.append(f"🧩 Стадия: <b>{html.escape(e['stage'])}</b>")
    if e.get("type"):
        lines.append(f"🧬 Тип: <b>{html.escape(e['type'])}</b>")
    if e.get("url"):
        lines.append(f"🔗 Ссылка: <code>{html.escape(e['url'])}</code>")
    if e.get("reason"):
        lines.append(f"🧨 Причина: <b>{html.escape(e['reason'])}</b>")
    return "\n".join(lines)


# ------------------------------------------------------------------ logs
def _event_id(source: str, ts: int, category: str, actor: str, action: str, raw: str) -> str:
    """Стабильный адрес записи: не требует хранить id в базе, работает и для старых событий."""
    import hashlib
    h = hashlib.sha1(f"{source}|{ts}|{category}|{actor}|{action}|{raw}".encode("utf-8", "ignore")).hexdigest()[:8]
    return f"{source[0]}{ts}-{h}"


def _log_records(limit_bot: int = 4000, limit_web: int = 1000, with_file: bool = True
                 ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
    records: List[Dict[str, Any]] = []
    for event in store.system_events_list(limit_bot):
        if not isinstance(event, dict):
            continue
        raw = str(event.get("detail") or "")
        _ts = _parse_int(event.get("ts"), 0)
        records.append({
            "ts": _ts, "source": "bot",
            "category": _plain_log_text(event.get("category") or "system"),
            "actor": _plain_log_text(event.get("actor") or "bot"),
            "action": _plain_log_text(event.get("action") or ""),
            "detail": _plain_log_text(raw.split("\n[traceback]\n", 1)[0]), "raw": raw,
            "id": _event_id("bot", _ts, str(event.get("category") or ""), str(event.get("actor") or ""),
                            str(event.get("action") or ""), raw),
        })
    for event in store.web_audit_list(limit_web):
        if not isinstance(event, dict):
            continue
        _ts = _parse_int(event.get("ts"), 0)
        records.append({
            "ts": _ts, "source": "web", "category": "web",
            "actor": _plain_log_text(event.get("actor") or ""),
            "action": _plain_log_text(event.get("action") or ""),
            "detail": _plain_log_text(event.get("detail") or ""),
            "id": _event_id("web", _ts, "web", str(event.get("actor") or ""), str(event.get("action") or ""),
                            str(event.get("detail") or "")),
        })

    file_error = None
    if with_file:
        try:
            if ADMIN_LOG_FILE.exists():
                with ADMIN_LOG_FILE.open("rb") as file:
                    file.seek(0, 2)
                    size = file.tell()
                    file.seek(max(0, size - 512 * 1024))
                    content = file.read(512 * 1024).decode("utf-8", errors="replace")
                lines = content.splitlines()[-1000:]
                for line in lines:
                    parts = line.split(" | ", 3)
                    try:
                        ts = int(datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S").timestamp())
                    except (ValueError, IndexError):
                        ts = 0
                    actor = parts[1].replace("admin=", "", 1) if len(parts) > 1 else "—"
                    records.append({
                        "ts": ts, "source": "file", "category": "admin_file",
                        "actor": _plain_log_text(actor),
                        "action": _plain_log_text(parts[2] if len(parts) > 2 else "admin_action"),
                        "detail": _plain_log_text(parts[3] if len(parts) > 3 else line),
                        "id": _event_id("file", ts, "admin_file", actor, "", line),
                    })
        except OSError:
            log.exception("web: cannot read admin action log")
            file_error = "Не удалось прочитать локальный admin.log; остальные журналы доступны."
    records.sort(key=lambda item: int(item["ts"]), reverse=True)
    return records, file_error


def _plain_log_text(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:p|div|li)\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]*>", "", text)
    return html.unescape(text).strip()


def _filter_log_records(records: List[Dict[str, Any]], query: str,
                        source: str, category: str) -> List[Dict[str, Any]]:
    needle = query.casefold()
    return [
        item for item in records
        if (not source or item["source"] == source)
        and (not category or item["category"] == category)
        and (not needle or needle in " ".join(
            str(item[key]) for key in ("source", "category", "actor", "action", "detail")
        ).casefold())
    ]


def _csv_log_cell(value: Any) -> str:
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + text
    return text


def _logs_response(request: aioweb.Request, rec: Dict[str, Any], csrf: str,
                   *, export: bool = False) -> aioweb.Response:
    from core.log_events import meta_for
    all_records, file_error = _log_records()
    query = str(request.query.get("q") or "").strip()[:100]
    source = str(request.query.get("source") or "")
    if source not in ("", "bot", "web", "file"):
        source = ""
    category = str(request.query.get("category") or "")[:40]
    categories = sorted({str(item["category"]) for item in all_records})
    if category not in categories:
        category = ""
    when = str(request.query.get("when") or "")
    if when not in ("", "today", "week"):
        when = ""
    pool = all_records
    if when:
        floor = int(time.time()) - (86400 if when == "today" else 7 * 86400)
        if when == "today":
            floor = int(msk_now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        pool = [r for r in all_records if int(r["ts"]) >= floor]
    filtered = _filter_log_records(pool, query, source, category)

    if export:
        output = io.StringIO()
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(["timestamp", "source", "category", "actor", "action", "detail"])
        for item in filtered:
            writer.writerow([tpl.fmt_ts(item["ts"])] + [
                _csv_log_cell(item[key]) for key in ("source", "category", "actor", "action", "detail")
            ])
        return aioweb.Response(
            text="\ufeff" + output.getvalue(),
            content_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="tiksaves-logs.csv"'},
        )

    page = _parse_int(request.query.get("page"), 1, 1, 100000)
    page_size = 60
    page_count = max(1, (len(filtered) + page_size - 1) // page_size)
    page = min(page, page_count)
    shown = filtered[(page - 1) * page_size:page * page_size]

    def link(**over):
        args = {"q": query, "source": source, "category": category, "when": when}
        args.update(over)
        args = {k: v for k, v in args.items() if v not in ("", None)}
        return "/admin/logs" + (("?" + urlencode(args)) if args else "")

    # быстрые категории (по количеству событий)
    cat_counts: Dict[str, int] = {}
    for r in pool:
        cat_counts[r["category"]] = cat_counts.get(r["category"], 0) + 1
    top_cats = sorted(cat_counts.items(), key=lambda x: -x[1])[:10]
    chips = [f'<a class="chip{" active" if not category else ""}" href="{tpl.esc(link(category="", page=""))}" data-swap="#view">Все</a>']
    for cat, n in top_cats:
        e, label, _t = meta_for(cat)
        chips.append(f'<a class="chip{" active" if cat == category else ""}" href="{tpl.esc(link(category=cat, page=""))}" data-swap="#view">'
                     f'{tpl.esc(e)} {tpl.esc(label)} <span class="n">{tpl.fmt_num(n)}</span></a>')

    source_opts = "".join(
        f'<option value="{v}"{" selected" if source == v else ""}>{l}</option>'
        for v, l in (("", "Все источники"), ("bot", "Бот"), ("web", "Веб-панель"), ("file", "admin.log")))
    when_tabs = tpl.tabs((("", "Всё"), ("today", "Сегодня"), ("week", "7 дней")), when,
                         lambda k: link(when=k, page=""), swap="#view")
    filter_args = {k: v for k, v in (("q", query), ("source", source), ("category", category), ("when", when)) if v}
    export_href = tpl.esc("/admin/logs/export" + (("?" + urlencode(filter_args)) if filter_args else ""))
    category_opts = '<option value="">Все категории</option>' + "".join(
        f'<option value="{tpl.esc(c)}"{" selected" if c == category else ""}>{tpl.esc(meta_for(c)[1])} ({tpl.esc(c)})</option>'
        for c in categories)

    toolbar = f"""
    <form method="get" action="/admin/logs" class="toolbar" role="search">
      <label class="search-box"><span class="vh">Поиск</span>{tpl.icon("search", "sm")}
        <input type="search" name="q" value="{tpl.esc(query)}" maxlength="100" data-hotkey-search
          placeholder="Поиск по ID, ссылке, тексту… (нажми /)"></label>
      <select name="source" aria-label="Источник">{source_opts}</select>
      <select name="category" aria-label="Категория">{category_opts}</select>
      <input type="hidden" name="when" value="{tpl.esc(when)}">
      <button class="btn small" type="submit">Найти</button>
      <a class="btn ghost small" href="/admin/logs">Сбросить</a>
      <a class="btn ghost small" href="{export_href}">{tpl.icon("download", "sm")} Экспорт CSV</a>
    </form>"""

    n_bot = sum(1 for r in all_records if r["source"] == "bot")
    n_web = sum(1 for r in all_records if r["source"] == "web")
    n_err = sum(1 for r in all_records if r["category"] == "dlerr")
    kp = tpl.kpi_grid([
        tpl.kpi_card("Записей в журнале", len(all_records), icon_name="logs"),
        tpl.kpi_card("Найдено по фильтру", len(filtered), foot=f"страница {page} из {page_count}"),
        tpl.kpi_card("Событий бота", n_bot, icon_name="bolt"),
        tpl.kpi_card("Ошибок в журнале", n_err, tone=("bad" if n_err else ""), icon_name="errors"),
    ])

    pager = ""
    if page_count > 1:
        newer = (f'<a class="btn ghost small" href="{tpl.esc(link(page=page - 1))}" data-swap="#view">← Новее</a>'
                 if page > 1 else "<span></span>")
        older = (f'<a class="btn ghost small" href="{tpl.esc(link(page=page + 1))}" data-swap="#view">Старее →</a>'
                 if page < page_count else "<span></span>")
        pager = f'<div class="pager">{newer}<span>Страница {page} из {page_count}</span>{older}</div>'

    shown_range = f"{(page - 1) * page_size + 1}–{min(page * page_size, len(filtered))}" if filtered else "0"
    feed = _feed_html(shown, "По заданным условиям записей нет")
    err_html = f'<div class="alert err">{tpl.esc(file_error)}</div>' if file_error else ""
    inner = (
        kp
        + tpl.panel("Журнал событий",
                    toolbar + f'<div class="row between mb-2">{when_tabs}<span class="dim small">записи {shown_range} из {len(filtered)}</span></div>'
                    + f'<div class="chips mb-2">{"".join(chips)}</div>' + feed + pager)
        + err_html
    )
    body = inner if _fragment(request) else f'<div id="view" class="live-box" data-live data-interval="12">{inner}</div>'
    flash, kind = _flash(request)
    if _fragment(request):
        return aioweb.Response(text=body, content_type="text/html")
    return aioweb.Response(
        text=tpl.admin_layout("Логи", body, admin=rec, csrf=csrf, active="logs", flash=flash, flash_kind=kind),
        content_type="text/html",
    )


def _find_record(eid: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]], int]:
    records, _fe = _log_records(limit_bot=6000, limit_web=1000, with_file=True)
    for i, r in enumerate(records):
        if r.get("id") == eid:
            return r, records, i
    return None, records, -1


def _kv(rows: List[Tuple[str, str]]) -> str:
    return '<div class="kv">' + "".join(f'<div class="k">{tpl.esc(k)}</div><div>{v}</div>' for k, v in rows if v not in ("", None)) + "</div>"


def _rel_list(items: List[Dict[str, Any]]) -> str:
    if not items:
        return '<div class="dim small">Ничего похожего поблизости нет.</div>'
    from core.log_events import meta_for
    out = []
    for r in items:
        e, label, _t = meta_for(r["category"])
        out.append(f'<a href="/admin/logs/{tpl.esc(r["id"])}"><time>{tpl.esc(tpl.fmt_ts(r["ts"]))}</time>'
                   f'<span>{tpl.esc(e)} {tpl.esc(label if r["source"] == "bot" else ACTION_LABELS.get(r["action"], r["action"]))}</span></a>')
    return '<div class="rel-list">' + "".join(out) + "</div>"


async def log_detail(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "logs")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from core.log_events import meta_for, parse_event
    eid = request.match_info["eid"]
    item, records, idx = _find_record(eid)
    if not item:
        return _redirect("/admin/logs", "Такой записи уже нет: старые события вытесняются новыми.", "err")
    source, category = item["source"], item["category"]
    raw = str(item.get("raw") or item.get("detail") or "")
    parsed = parse_event(category, raw) if source == "bot" else {"title": "", "user": None, "url": "", "fields": [], "text": item.get("detail", ""), "traceback": ""}
    icon_e, label, tone = meta_for(category) if source == "bot" else (("🖥", "Действие в панели", "info") if source == "web" else ("📄", "admin.log", "mute"))
    notes = [v for _i, lbl, v in parsed["fields"] if not lbl and v]
    title = parsed["title"] or (notes[0].lstrip("🚀🛑⏹▶️ ") if notes else (ACTION_LABELS.get(item["action"], item["action"]) if source != "bot" else label))
    user, url = parsed["user"], parsed["url"]
    ts = int(item["ts"])
    fields = [(i, l, v) for i, l, v in parsed["fields"] if l]

    # --- общая информация
    when = tpl.fmt_ts(ts)
    main_rows = [
        ("Когда (МСК)", f'{tpl.time_tag(ts, "%d.%m.%Y %H:%M:%S")} <span class="dim">· {tpl.esc(when)}</span>'),
        ("Источник", tpl.esc(SOURCE_LABELS.get(source, source))),
        ("Категория", f'{tpl.esc(label)} <span class="dim mono">{tpl.esc(category)}</span>'),
        ("Действие", tpl.esc(item.get("action") or "")),
        ("Кто", tpl.esc(item.get("actor") or "")),
    ]
    for _i, lbl, val in fields:
        main_rows.append((lbl, f'<span class="mono">{tpl.esc(val)}</span>' if lbl.lower() in ("тип", "стадия", "модуль", "где") else tpl.esc(val)))
    for n in notes:
        main_rows.append(("Заметка", tpl.esc(n)))
    if source != "bot" and item.get("detail"):
        main_rows.append(("Детали", tpl.esc(item["detail"])))

    # --- пояснение к ошибке
    hint_html = ""
    if category in ("dlerr", "providerfallback"):
        try:
            from i18n.error_explain import explain_admin
            reason = next((v for _i, l, v in fields if l.lower() == "причина"), "")
            plat_m = re.search(r"\(([a-z0-9_]+)\)", parsed["title"] or "")
            hint = explain_admin(reason, plat_m.group(1) if plat_m else "", url or "") if reason else ""
            if hint:
                hint_html = f'<div class="hint-box"><b>💡 Что это значит</b>{tpl.esc(hint)}</div>'
        except Exception:
            pass
    elif category == "pyerror":
        hint_html = ('<div class="hint-box"><b>🐞 Ошибка в коде бота</b>Это баг, а не проблема площадки. Скопируй traceback ниже и '
                     'отправь разработчику (или мне) — по строке «Где» видно, какой файл и функция упали.</div>')

    # --- traceback / исходник
    tb_html = ""
    if parsed.get("traceback"):
        tb_html = tpl.panel("Traceback", f'<pre class="code-block tb">{tpl.esc(parsed["traceback"])}</pre>',
                            actions=f'<button class="btn ghost small" type="button" data-copy="{tpl.esc(parsed["traceback"])}">{tpl.icon("copy", "sm")} Копировать</button>')
    full_text = f"[{when}] {title}\n" + str(parsed.get("text") or item.get("detail") or "") + (("\n\n" + parsed["traceback"]) if parsed.get("traceback") else "")
    raw_html = tpl.panel("Исходная запись", f'<pre class="code-block">{tpl.esc(parsed.get("text") or item.get("detail") or "")}</pre>'
                         f'<details class="raw"><summary>Как сохранено в базе (с HTML-разметкой)</summary><pre>{tpl.esc(raw)}</pre></details>',
                         actions=f'<button class="btn ghost small" type="button" data-copy="{tpl.esc(full_text)}">{tpl.icon("copy", "sm")} Копировать всё</button>')

    # --- пользователь
    side: List[str] = []
    uid = user.get("id") if user else None
    if user and uid:
        ban = store.get_ban(int(uid))
        seen_ts = (store.data.get("last_seen", {}) or {}).get(str(uid), 0)
        ud = ((store.data.get("user_stats", {}) or {}).get("downloads", {}) or {}).get(str(uid), {}) or {}
        from i18n import get_lang
        ini = ((user.get("name") or "?").lstrip("@")[:1] or "?").upper()
        urows = [
            ("Профиль", f'<a href="/admin/users/{int(uid)}">Открыть в панели →</a>'),
            ("Telegram ID", f'<span class="mono">{int(uid)}</span> <button class="copy" type="button" data-copy="{int(uid)}" aria-label="Копировать ID">{tpl.icon("copy", "sm")}</button>'),
            ("Username", (f'<a href="https://t.me/{tpl.esc(user["username"])}" target="_blank" rel="noopener noreferrer">@{tpl.esc(user["username"])}</a>' if user.get("username") else "—")),
            ("Статус", " ".join(x for x in (tpl.badge("Premium", "acc") if store.is_premium(int(uid)) else "", tpl.badge("Бан", "bad") if ban else tpl.badge("активен", "ok")) if x)),
            ("Язык", tpl.esc(get_lang(int(uid)))),
            ("Загрузок", f'{tpl.fmt_num(int(ud.get("video_ops", 0)) + int(ud.get("photo_ops", 0)))}'),
            ("Был(а) в боте", tpl.time_tag(seen_ts) if seen_ts else "—"),
        ]
        side.append(tpl.panel("Пользователь", f'<div class="hero-ev"><span class="avatar">{tpl.esc(ini)}</span><div><b>{tpl.esc(user.get("name") or uid)}</b></div></div>' + _kv(urows),
                              actions=f'<a class="btn ghost small" href="/admin/logs?q={int(uid)}">Все события →</a>'))
    if url:
        plat = detect_platform_name(url)
        side.append(tpl.panel("Ссылка", _kv([
            ("Платформа", tpl.esc(plat)),
            ("Адрес", f'<a href="{tpl.esc(url)}" target="_blank" rel="noopener noreferrer" class="mono">{tpl.esc(url)}</a>'),
        ]) + f'<div class="row mt-2"><a class="btn small" href="{tpl.esc(url)}" target="_blank" rel="noopener noreferrer">Открыть ссылку</a>'
            f'<button class="btn ghost small" type="button" data-copy="{tpl.esc(url)}">Копировать</button>'
            f'<a class="btn ghost small" href="/admin/logs?q={tpl.esc(urlencode({"": _url_key(url)})[1:])}">События по ссылке →</a></div>'))

    # --- связанные события
    related_user, related_url, same_err = [], [], 0
    key = _url_key(url) if url else ""
    sig = (title, next((v for _i, l, v in fields if l.lower() == "причина"), ""))
    for r in records:
        if r["id"] == eid:
            continue
        txt = r.get("detail", "")
        if uid and str(uid) in txt and abs(int(r["ts"]) - ts) <= 900 and len(related_user) < 12:
            related_user.append(r)
        if key and key in (r.get("raw") or txt) and len(related_url) < 8:
            related_url.append(r)
        if category in ("dlerr", "pyerror") and r["category"] == category and sig[1] and sig[1] in txt:
            same_err += 1
    if uid:
        side.append(tpl.panel("Рядом по времени (±15 мин)", _rel_list(related_user), sub="этот пользователь"))
    if key:
        side.append(tpl.panel("Та же ссылка", _rel_list(related_url)))
    if same_err:
        side.append(tpl.panel("Повторы", f'<p class="mb-0">Такая же ошибка встречалась в журнале ещё <b>{tpl.fmt_num(same_err)}</b> раз(а). '
                              f'<a href="/admin/logs?category={tpl.esc(category)}">Открыть все →</a></p>'))

    prev_l = records[idx + 1] if idx + 1 < len(records) else None   # старее
    next_l = records[idx - 1] if idx > 0 else None                  # новее
    nav = ('<div class="row">'
           + (f'<a class="btn ghost small" href="/admin/logs/{tpl.esc(next_l["id"])}">← Новее</a>' if next_l else "")
           + (f'<a class="btn ghost small" href="/admin/logs/{tpl.esc(prev_l["id"])}">Старее →</a>' if prev_l else "")
           + '<a class="btn ghost small" href="/admin/logs">К журналу</a></div>')

    hero = (f'<div class="hero-ev"><div class="ev-ico {tpl.esc(tone)}" aria-hidden="true">{tpl.esc(icon_e)}</div>'
            f'<div><h2>{tpl.esc(title)}</h2><div class="row">{tpl.badge(label, tone)} <span class="badge mute">{tpl.esc(SOURCE_LABELS.get(source, source))}</span>'
            f' <span class="muted small">{tpl.time_tag(ts, "%d.%m.%Y %H:%M:%S")}</span></div></div></div>')
    body = (nav + '<div class="mt-2"></div>' + '<div class="detail-grid"><div>'
            + tpl.panel("Что произошло", hero + hint_html + '<div class="mt-2"></div>' + _kv(main_rows))
            + tb_html + raw_html + "</div><div>" + "".join(side) + "</div></div>")
    return _respond(request, rec, csrf, "Событие", body, "logs", subtitle=f"{label} · {when}")


def _url_key(url: str) -> str:
    """Короткий кусок ссылки для поиска повторов (id видео / код поста)."""
    m = re.search(r"/(?:video|reel|reels|p|tv|shorts|status|pin|share)/([A-Za-z0-9_.-]{5,})", url) or re.search(r"youtu\.be/([A-Za-z0-9_-]{6,})", url)
    return m.group(1) if m else url[-40:]


def detect_platform_name(url: str) -> str:
    from core.helpers import detect_other_platform, is_tiktok, is_youtube
    if is_tiktok(url):
        return "TikTok"
    if is_youtube(url):
        return "YouTube"
    plat = detect_other_platform(url)
    return {"instagram": "Instagram", "vk": "VK", "pinterest": "Pinterest", "twitter": "X / Twitter",
            "rutube": "Rutube", "reddit": "Reddit"}.get(plat or "", "Другая площадка")


async def logs(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "logs")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    return _logs_response(request, rec, csrf)


async def logs_export(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "logs")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    return _logs_response(request, rec, csrf, export=True)


def _activity_panels(days: int) -> str:
    """Когда активнее всего + топы за последние N дней (по истории скачиваний)."""
    from web import activity, charts
    a = activity.analyze(time.time() - days * 86400)
    heat = charts.heatmap(a["heat"], ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"])
    wd_max = max(range(7), key=lambda i: a["weekdays"][i]) if a["total"] else 0
    peaks = ('<div class="peak-row">'
             f'{tpl.badge("Пик: " + activity.peak_text(a["hours"]), "acc")} '
             f'{tpl.badge("Лучшее окно для рассылки: " + activity.best_window(a["hours"]), "gold")} '
             f'{tpl.badge("Самый активный день: " + ["понедельник", "вторник", "среда", "четверг", "пятница", "суббота", "воскресенье"][wd_max], "info")}</div>') if a["total"] else ""
    hours_chart = charts.bar_chart([f"{h:02d}" for h in range(24)], [f"{h:02d}:00–{(h + 1) % 24:02d}:00" for h in range(24)],
                                   [("Скачиваний", a["hours"])], title="Активность по часам", unit="шт.")
    top_users = [[f'<span class="rank">{i + 1}</span>', f'<a href="/admin/users/{u}">{tpl.esc(store.get_user_label(u) or u)}</a>', tpl.fmt_num(n)]
                 for i, (u, n) in enumerate(activity.top(a["users"], 15))]
    link_rows = [[tpl.esc(_short_url(u, 52)), tpl.fmt_num(n)] for u, n in activity.top(a["links"], 10) if n > 1]
    return (
        tpl.panel("Когда бот активнее всего", f'<div class="chart-box">{heat}</div>{peaks}', sub=f"последние {days} дней, время МСК")
        + '<div class="grid g2">'
        + tpl.panel("Активность по часам", f'<div class="chart-box">{hours_chart}</div>')
        + tpl.panel("Топ платформ", charts.hbars(activity.top(a["sources"], 8), empty="Данных пока нет") + '<div class="mt-2">' + charts.donut(
            [({"video": "Видео", "photo": "Фото", "audio": "Звук"}.get(k, k), v) for k, v in a["kinds"].items()], center_label="скачиваний") + "</div>")
        + "</div>"
        + '<div class="grid g2">'
        + tpl.panel("Топ пользователей", tpl.table(["#", "Пользователь", "Скачиваний"], top_users, "Данных пока нет", num=(2,)), sub=f"{days} дней")
        + tpl.panel("Самые частые ссылки", tpl.table(["Ссылка", "Раз"], link_rows, "Повторяющихся ссылок нет", num=(1,)), sub="что качают чаще всего")
        + "</div>"
    )


def _neighbor_key(period: str, key: str, step: int) -> Optional[str]:
    from datetime import datetime as _dt
    try:
        if period == "day":
            return (_dt.strptime(key, "%Y-%m-%d") + timedelta(days=step)).strftime("%Y-%m-%d")
        if period == "week":
            y, w = key.split("-W")
            d = _dt.fromisocalendar(int(y), int(w), 1) + timedelta(weeks=step)
            iso = d.isocalendar()
            return f"{iso.year}-W{iso.week:02d}"
        if period == "month":
            y, m = (int(x) for x in key.split("-"))
            m += step
            y += (m - 1) // 12
            m = (m - 1) % 12 + 1
            return f"{y}-{m:02d}"
        if period == "year":
            return str(int(key) + step)
    except (ValueError, KeyError):
        return None
    return None


async def stats_detail(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "stats")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from web import activity, analytics, charts
    period = request.query.get("p", "day")
    key = request.query.get("k", "")
    rng = activity.bucket_range(period, key) if period in ("day", "week", "month", "year") else None
    if not rng:
        return _redirect("/admin/stats", "Не удалось открыть этот период.", "err")
    start, end, label = rng
    a = activity.analyze(start, end)
    data = analytics._get(analytics.STORE_MODE[period], key)
    fn = analytics.METRICS
    err_data = (data.get("errors") or {})
    cards = tpl.kpi_grid([
        tpl.kpi_card("Видео", fn["video"][1](data), icon_name="download"), tpl.kpi_card("Фото", fn["photo"][1](data)),
        tpl.kpi_card("Новых пользователей", fn["users"][1](data), icon_name="users"),
        tpl.kpi_card("Ошибок", fn["errors"][1](data), tone=("bad" if fn["errors"][1](data) else ""), icon_name="errors"),
    ])
    prev_k, next_k = _neighbor_key(period, key, -1), _neighbor_key(period, key, 1)
    nav = ('<div class="row mb-2">'
           + f'<a class="btn ghost small" href="/admin/stats/detail?p={period}&k={prev_k}">← Раньше</a>' if prev_k else "")
    nav += (f'<a class="btn ghost small" href="/admin/stats/detail?p={period}&k={next_k}">Позже →</a>' if next_k and end < time.time() else "")
    nav += '<a class="btn ghost small" href="/admin/stats">К статистике</a></div>'

    hours_chart = charts.bar_chart([f"{h:02d}" for h in range(24)], [f"{h:02d}:00–{(h + 1) % 24:02d}:00" for h in range(24)],
                                   [("Скачиваний", a["hours"])], title="Активность по часам", unit="шт.",
                                   empty_text="По этому периоду нет записей истории скачиваний")
    peaks = (f'<div class="peak-row">{tpl.badge("Пик: " + activity.peak_text(a["hours"]), "acc")} '
             f'{tpl.badge("Окно из 3 часов: " + activity.best_window(a["hours"]), "gold")} '
             f'{tpl.badge("Уникальных людей: " + tpl.fmt_num(len(a["users"])), "info")}</div>') if a["total"] else ""
    extra = ""
    if end - start > 86400 * 1.5:
        wd = charts.bar_chart(list(analytics.WEEKDAYS), ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"],
                              [("Скачиваний", a["weekdays"])], title="По дням недели", unit="шт.")
        dkeys = sorted(a["days"])
        daily = charts.bar_chart([k[8:] for k in dkeys], [k for k in dkeys], [("Скачиваний", [a["days"][k] for k in dkeys])], title="По дням",
                                 unit="шт.", hrefs=[f"/admin/stats/detail?p=day&k={k}" for k in dkeys])
        extra = ('<div class="grid g2">' + tpl.panel("По дням недели", f'<div class="chart-box">{wd}</div>')
                 + tpl.panel("По дням периода", f'<div class="chart-box">{daily}</div>', sub="нажми на день") + "</div>")
    top_users = [[f'<span class="rank">{i + 1}</span>', f'<a href="/admin/users/{u}">{tpl.esc(store.get_user_label(u) or u)}</a>', tpl.fmt_num(n)]
                 for i, (u, n) in enumerate(activity.top(a["users"], 15))]
    link_rows = [[tpl.esc(_short_url(u, 56)), tpl.fmt_num(n)] for u, n in activity.top(a["links"], 10)]
    stage_items = [(_stage_name(k), v) for k, v in sorted((err_data.get("by_stage") or {}).items(), key=lambda x: -x[1])]
    body = (nav + cards
            + tpl.panel("Когда был активнее", f'<div class="chart-box">{hours_chart}</div>{peaks}', sub="время МСК · по истории скачиваний (до 300 последних у каждого человека)")
            + extra
            + '<div class="grid g2">' + tpl.panel("Топ пользователей", tpl.table(["#", "Пользователь", "Скачиваний"], top_users, "Нет записей", num=(2,)))
            + tpl.panel("Платформы", charts.hbars(activity.top(a["sources"], 8), empty="Нет записей")) + "</div>"
            + '<div class="grid g2">' + tpl.panel("Самые частые ссылки", tpl.table(["Ссылка", "Раз"], link_rows, "Нет записей", num=(1,)))
            + tpl.panel("Ошибки по стадиям", charts.hbars(stage_items, empty="Ошибок не было 🎉")) + "</div>")
    return _respond(request, rec, csrf, "Детали периода", body, "stats", subtitle=label)


# ------------------------------------------------------------------ console
_CONSOLE_LEVELS = (("INFO", "INFO+"), ("WARNING", "WARNING+"), ("ERROR", "ERROR"), ("DEBUG", "Всё"))


def _console_lines_html(lines: List[Dict[str, Any]]) -> str:
    out = []
    for l in lines:
        t = datetime.fromtimestamp(l["ts"], config.MSK_TZ).strftime("%d.%m %H:%M:%S")
        lv = str(l["level"])
        out.append(f'<div class="cl {tpl.esc(lv.lower())}"><span class="ct">{tpl.esc(t)}</span><b class="cv">{tpl.esc(lv)}</b>'
                   f'<span class="cn">{tpl.esc(l["name"])}</span><span class="cm">{tpl.esc(l["msg"])}</span></div>')
    return "".join(out)


async def console(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "logs")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from core import console_buffer
    level = request.query.get("level", "INFO")
    level = level if level in dict(_CONSOLE_LEVELS) else "INFO"
    q = request.query.get("q", "").strip()[:80]
    n = _parse_int(request.query.get("n", "300"), 300, 50, 2000)
    buf = console_buffer.get()
    lines = buf.tail(n, level, q)
    empty_row = '<div class="cl info"><span class="cm">Пока нет строк: они появятся по мере работы бота.</span></div>'
    inner_lines = _console_lines_html(lines) or empty_row
    box = (f'<div class="console" data-autoscroll>{inner_lines}</div>'
           f'<div class="dim small mt-1">Показано {len(lines)} из {len(buf.lines)} строк в буфере (хранятся последние {console_buffer.MAX_LINES}).</div>')
    if _fragment(request):
        return aioweb.Response(text=box, content_type="text/html")
    level_chips = "".join(f'<a class="chip{" active" if k == level else ""}" href="{tpl.esc("/admin/console?" + urlencode({"level": k, "q": q, "n": n}))}">{tpl.esc(l)}</a>'
                          for k, l in _CONSOLE_LEVELS)
    n_opts = "".join(f'<option value="{v}"{" selected" if v == n else ""}>{v} строк</option>' for v in (100, 300, 700, 2000))
    toolbar = f"""
    <form method="get" action="/admin/console" class="toolbar" role="search">
      <label class="search-box"><span class="vh">Поиск</span>{tpl.icon("search", "sm")}
        <input type="search" name="q" value="{tpl.esc(q)}" maxlength="80" data-hotkey-search placeholder="Поиск по консоли… (нажми /)"></label>
      <select name="n" aria-label="Сколько строк">{n_opts}</select><input type="hidden" name="level" value="{tpl.esc(level)}">
      <button class="btn small" type="submit">Найти</button>
      <a class="btn ghost small" href="{tpl.esc("/admin/console/download?" + urlencode({"level": level, "q": q}))}">{tpl.icon("download", "sm")} Скачать .txt</a>
    </form><div class="chips mb-2">{level_chips}</div>"""
    body = tpl.panel("Консоль бота", toolbar + f'<div id="view" class="live-box" data-live data-interval="2">{box}</div>',
                     sub="живой вывод · кнопка «Онлайн» вверху ставит на паузу")
    return _respond(request, rec, csrf, "Консоль", body, "console")


async def console_download(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "logs")
    if err:
        return err
    from core import console_buffer
    level = request.query.get("level", "INFO")
    lines = console_buffer.get().tail(5000, level if level in dict(_CONSOLE_LEVELS) else "INFO", request.query.get("q", "").strip()[:80])
    return aioweb.Response(text="\n".join(console_buffer.fmt_line(l) for l in lines) + "\n", content_type="text/plain",
                           headers={"Content-Disposition": 'attachment; filename="tiksaves-console.txt"'})


async def audience_testmode(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "audience")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/audience", "Сессия устарела, повторите.", "err")
    on = not bool(store.data.get("test_mode_admins"))
    store.data["test_mode_admins"] = on
    store._mark_dirty()
    store.web_audit_append(rec.get("username") or "web", "settings", f"режим теста капчи для админов: {'вкл' if on else 'выкл'}")
    return _redirect("/admin/audience", "Режим теста включён: капча и опрос теперь работают и для админов." if on else "Режим теста выключен.")


# ------------------------------------------------------------------ audience
async def audience(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "audience")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    from core import onboarding as ob
    from web import analytics, charts
    from i18n import LANGUAGES, get_lang
    profiles = store.data.get("profiles", {}) or {}
    all_ids = [int(u) for u in store.get_all_user_ids()]
    total = max(1, len(all_ids))
    cap = ob.captcha_summary()
    answers = ob.survey_counts()
    answered = sum(n for _k, n in answers)
    susp = [(u, p) for u, p in profiles.items() if p.get("suspicious")]
    pass_rate = (cap["passed"] / cap["shown"] * 100) if cap["shown"] else 0

    cards = tpl.kpi_grid([
        tpl.kpi_card("Прошли капчу", f"{pass_rate:.0f}%", foot=f"{tpl.fmt_num(cap['passed'])} из {tpl.fmt_num(cap['shown'])}", icon_name="admins"),
        tpl.kpi_card("С первой попытки", f"{cap['first_try_pct']:.0f}%", foot=f"в среднем {ob.human_seconds(cap['avg_secs'])}"),
        tpl.kpi_card("Подозрительные", len(susp), tone=("bad" if susp else ""), foot=f"из {tpl.fmt_num(len(profiles))} проверенных", icon_name="errors"),
        tpl.kpi_card("Ответили на опрос", answered, foot=f"{answered / total * 100:.0f}% базы", icon_name="users"),
    ])

    survey_items = [(f"{ob.SURVEY_EMOJI.get(k, '')} {ob.SURVEY_LABELS_RU.get(k, k)}", n) for k, n in answers]
    pending_n = len(wb_audience("survey"))
    send_btn = (f'<form method="post" action="/admin/audience/survey" data-confirm="Отправить опрос {pending_n} пользователям, которые ещё не ответили?" data-confirm-ok="Отправить">'
                f'{tpl.csrf_input(csrf)}<button class="btn small" type="submit"{" disabled" if not pending_n else ""}>Отправить опрос тем, кто не ответил ({tpl.fmt_num(pending_n)})</button></form>')
    survey_html = (charts.donut(survey_items, center_label="ответов") if survey_items else tpl.empty_state("Ответов пока нет", "Опрос показывается новым пользователям после выбора языка. Остальным его можно разослать кнопкой справа."))
    survey_panel = tpl.panel("Откуда узнали о боте", survey_html + ('<div class="mt-2">' + charts.hbars(survey_items, total=answered or None) + "</div>" if survey_items else ""),
                             actions=send_btn, sub="ответы кнопками")

    srcs: Dict[str, int] = {}
    for p in profiles.values():
        k = p.get("source") or "прямой заход"
        srcs[k] = srcs.get(k, 0) + 1
    src_panel = tpl.panel("Метки /start (откуда пришли)", charts.hbars(sorted(srcs.items(), key=lambda x: -x[1]), empty="Меток пока нет — используй ссылки вида t.me/бот?start=метка"),
                          sub="параметр после /start")

    att = cap["by_attempt"]
    att_items = [(f"{i} попытка" if i == 1 else f"{i} попытки", att.get(i, 0)) for i in (1, 2, 3)]
    kind_names = {"animal": "Найди животное", "count": "Сколько животных"}
    kind_rows = [[tpl.esc(kind_names.get(k, k)), tpl.fmt_num(n), f"{pct:.0f}%"] for k, (pct, n) in cap["by_kind"].items()]
    cap_panel = tpl.panel("Капча", tpl.kpi_grid([
        tpl.kpi_card("Показано", cap["shown"]), tpl.kpi_card("Провалили", cap["failed"], tone=("bad" if cap["failed"] else "")),
        tpl.kpi_card("Блокировок", cap["blocked"]), tpl.kpi_card("Среднее время", ob.human_seconds(cap["avg_secs"]))])
        + '<div class="grid g2"><div><h3 class="mb-1">С какой попытки прошли</h3>' + charts.hbars(att_items, empty="Данных пока нет") + "</div>"
        + '<div><h3 class="mb-1">По видам капчи</h3>' + tpl.table(["Капча", "Показов", "Успех"], kind_rows, "Данных пока нет", num=(1, 2)) + "</div></div>")

    chosen: Dict[str, int] = {}
    for u in all_ids:
        chosen[get_lang(u)] = chosen.get(get_lang(u), 0) + 1
    lang_panel = tpl.panel("Языки пользователей", charts.donut([(LANGUAGES.get(k, k), v) for k, v in sorted(chosen.items(), key=lambda x: -x[1])], center_label="человек"))
    tg_langs: Dict[str, int] = {}
    for p in profiles.values():
        k = p.get("lang_tg") or "не указан"
        tg_langs[k] = tg_langs.get(k, 0) + 1
    tglang_panel = tpl.panel("Язык в Telegram у новичков", charts.hbars(sorted(tg_langs.items(), key=lambda x: -x[1]), empty="Данных пока нет"))

    years: Dict[int, int] = {}
    for u in all_ids:
        y = ob.estimate_account_year(u)
        years[y] = years.get(y, 0) + 1
    ys = sorted(years)
    age_panel = tpl.panel("Возраст аккаунтов (по ID, примерно)",
                          charts.bar_chart([str(y) for y in ys], [f"~{y} год" for y in ys], [("Пользователей", [years[y] for y in ys])], title="Возраст аккаунтов"),
                          sub="Telegram не отдаёт дату регистрации — это оценка по номеру ID")

    levels = {"low": 0, "mid": 0, "high": 0}
    for p in profiles.values():
        levels[p.get("level", "low")] = levels.get(p.get("level", "low"), 0) + 1
    flag_counts = {"нет фото": 0, "нет username": 0, "нет описания": 0, "нет подарков": 0}
    for p in profiles.values():
        fl = p.get("flags", {})
        flag_counts["нет фото"] += 1 if fl.get("photo") is False else 0
        flag_counts["нет username"] += 1 if fl.get("username") is False else 0
        flag_counts["нет описания"] += 1 if fl.get("bio") is False else 0
        flag_counts["нет подарков"] += 1 if fl.get("gifts") is False else 0
    prof_panel = tpl.panel("Качество профилей новичков", '<div class="grid g2"><div>' + charts.donut(
        [("Обычные", levels["low"]), ("Сомнительные", levels["mid"]), ("Подозрительные", levels["high"])], center_label="профилей")
        + "</div><div>" + charts.hbars(sorted(flag_counts.items(), key=lambda x: -x[1]), empty="Данных пока нет") + "</div></div>")

    srows = []
    for u, p in sorted(susp, key=lambda x: -int(x[1].get("ts", 0)))[:25]:
        srows.append([f'<a href="/admin/users/{int(u)}">{tpl.esc(store.get_user_label(int(u)))}</a><div class="dim small mono">{u}</div>',
                      tpl.badge(str(p.get("score")), "bad"), tpl.esc(", ".join(p.get("reasons", [])) or "—"),
                      tpl.time_tag(p.get("ts")) if p.get("ts") else "—"])
    susp_panel = tpl.panel("Подозрительные аккаунты", tpl.table(["Пользователь", "Оценка", "Почему", "Когда"], srows, "Подозрительных нет"), flat=True,
                           sub="оценка ≥ 5: пустой профиль, новый аккаунт, быстрая капча…")

    nd = analytics.buckets("day", count=30)
    new_chart = charts.bar_chart([b.label for b in nd], [b.full for b in nd], [("Новых", [int(b.data.get("users_new", 0)) for b in nd])], title="Новые пользователи")
    test_on = bool(store.data.get("test_mode_admins"))
    my_id = _telegram_id(rec.get("telegram_id"))
    my_link = f'<a href="/admin/users/{my_id}">открыть свой профиль</a>' if my_id and store.user_exists(my_id) else "найди себя в «Пользователях»"
    test_panel = tpl.panel("Проверка капчи и опроса на себе", f"""
      <p class="muted">Админы обычно обходят капчу и опрос. Включи режим теста — и они сработают для тебя тоже:</p>
      <ol class="tips"><li>Нажми «{'Выключить' if test_on else 'Включить'} режим теста» ниже.</li>
        <li>{my_link[0].upper() + my_link[1:]} → «Опасная зона» → «Удалить пользователя полностью».</li>
        <li>Напиши боту <code>/start</code>: капча → язык → опрос — как у настоящего новичка.</li></ol>
      <form method="post" action="/admin/audience/testmode" class="mt-2">{tpl.csrf_input(csrf)}
        <button class="btn {'danger' if test_on else ''}" type="submit">{'Выключить' if test_on else 'Включить'} режим теста</button>
        <span class="muted small">Сейчас: {tpl.badge('включён', 'warn') if test_on else tpl.badge('выключен', 'ok')}</span></form>""")
    body = (cards + test_panel + tpl.panel("Новые пользователи по дням", f'<div class="chart-box">{new_chart}</div>', sub="30 дней")
            + '<div class="grid g2">' + survey_panel + src_panel + "</div>" + cap_panel
            + '<div class="grid g2">' + lang_panel + tglang_panel + "</div>" + prof_panel + age_panel + susp_panel)
    return _respond(request, rec, csrf, "Аудитория", body, "audience")


def wb_audience(key: str) -> List[int]:
    from core import web_broadcast as wb
    return wb.audience_ids(key)


async def audience_survey(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/audience", "Сессия устарела, повторите.", "err")
    bot = request.app.get("bot")
    if bot is None:
        return _redirect("/admin/audience", "Бот ещё не готов.", "err")
    from core import web_broadcast as wb
    if any(j.status in ("queued", "running") for j in wb.JOBS.values()):
        return _redirect("/admin/audience", "Уже идёт другая рассылка — дождись её окончания.", "err")
    if not wb.audience_ids("survey"):
        return _redirect("/admin/audience", "Все уже ответили.", "err")
    actor = rec.get("username") or "web"
    job = wb.create_survey_job(actor)
    wb.start_job(bot, job)
    store.web_audit_append(actor, "broadcast", f"{job.id} · опрос «Откуда узнали»")
    return _redirect(f"/admin/broadcast/{job.id}", "Опрос рассылается.")


# ------------------------------------------------------------------ setup
async def public_home(request: aioweb.Request) -> aioweb.Response:
    return aioweb.Response(text=tpl.home_page(), content_type="text/html")


async def public_privacy(request: aioweb.Request) -> aioweb.Response:
    return aioweb.Response(text=tpl.privacy_page(), content_type="text/html")


async def public_terms(request: aioweb.Request) -> aioweb.Response:
    return aioweb.Response(text=tpl.terms_page(), content_type="text/html")


def add_routes(app: aioweb.Application) -> None:
    if config.WEB_PUBLIC_SITE:
        app.router.add_get("/", public_home)
        app.router.add_get("/privacy", public_privacy)
        app.router.add_get("/terms", public_terms)
    else:
        app.router.add_get("/", lambda r: aioweb.HTTPFound("/admin"))
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/robots.txt", robots)
    app.router.add_get("/favicon.ico", lambda r: aioweb.Response(status=204))

    app.router.add_get("/admin/login", login_form)
    app.router.add_post("/admin/login", login_post)
    app.router.add_post("/admin/logout", logout)
    app.router.add_get("/admin", dashboard)
    app.router.add_get("/admin/account", account)
    app.router.add_post("/admin/account", account_post)
    app.router.add_get("/admin/users", users)
    app.router.add_get("/admin/users/export", users_export)
    app.router.add_post("/admin/users/bulk", users_bulk)
    app.router.add_get("/admin/users/{uid}", user_detail)
    app.router.add_post("/admin/users/{uid}", user_action)
    app.router.add_get("/admin/bans", bans)
    app.router.add_post("/admin/bans", bans_post)
    app.router.add_get("/admin/premium", premium)
    app.router.add_post("/admin/premium", premium_post)
    app.router.add_get("/admin/broadcast", broadcast)
    app.router.add_get("/admin/stats/detail", stats_detail)
    app.router.add_get("/admin/console", console)
    app.router.add_get("/admin/console/download", console_download)
    app.router.add_post("/admin/audience/testmode", audience_testmode)
    app.router.add_get("/admin/audience", audience)
    app.router.add_post("/admin/audience/survey", audience_survey)
    app.router.add_post("/admin/broadcast", broadcast_post)
    app.router.add_post("/admin/broadcast/test", broadcast_test)
    app.router.add_post("/admin/broadcast/template/delete", broadcast_template_delete)
    app.router.add_get("/admin/broadcast/{job_id}", broadcast_job)
    app.router.add_post("/admin/broadcast/{job_id}/stop", broadcast_stop)
    app.router.add_get("/admin/stats", stats)
    app.router.add_get("/admin/errors", errors)
    app.router.add_get("/admin/settings", settings)
    app.router.add_post("/admin/settings", settings_post)
    app.router.add_get("/admin/logs", logs)
    app.router.add_get("/admin/logs/export", logs_export)
    app.router.add_get("/admin/logs/{eid}", log_detail)
    app.router.add_get("/admin/admins", admins)
    app.router.add_post("/admin/admins", admins_post)
