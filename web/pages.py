"""
HTTP-страницы: публичный сайт и админ-панель.
"""
import asyncio
import csv
import html
import hmac
import io
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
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
from web.permissions import PERMISSIONS, SUPER_PERMS, effective_perms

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
async def users(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    q = request.query.get("q", "").strip()
    page = _parse_int(request.query.get("page", "1"), 1, 1)
    ids = store.get_all_user_ids()
    last_seen = store.data.get("last_seen", {}) or {}
    ids.sort(key=lambda u: int(last_seen.get(str(u), 0)), reverse=True)
    rows = _user_rows(ids, q)
    total = len(rows)
    start = (page - 1) * PAGE_SIZE
    rows = rows[start:start + PAGE_SIZE]
    search = f"""
    <form method="get" action="/admin/users" class="toolbar">
      <input type="search" name="q" value="{tpl.esc(q)}" placeholder="ID или имя пользователя" data-hotkey-search>
      <button class="btn small" type="submit">Найти</button>
      {f'<a class="btn ghost small" href="/admin/users">Сбросить</a>' if q else ''}
    </form>"""
    prev_link = f'<a class="btn ghost small" href="/admin/users?page={page - 1}&q={tpl.esc(q)}">← Назад</a>' if page > 1 else ""
    next_link = f'<a class="btn ghost small" href="/admin/users?page={page + 1}&q={tpl.esc(q)}">Вперёд →</a>' if start + PAGE_SIZE < total else ""
    table = tpl.table(["ID", "Имя", "Статус", "Последний визит"], rows, "Пользователи не найдены")
    pager = f'<div class="pager">{prev_link}<span>Стр. {page} · всего {tpl.fmt_num(total)}</span>{next_link}</div>'
    body = tpl.panel("Пользователи", search + table + pager)
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Пользователи", body, admin=rec, csrf=csrf, active="users",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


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

    label = store.get_user_label(uid)
    prem_until = store.premium_until(uid)
    ban = store.get_ban(uid)
    us = (store.data.get("user_stats", {}) or {}).get("downloads", {}).get(str(uid), {}) or {}
    info = (store.data.get("users_info", {}) or {}).get(str(uid), {}) or {}
    first_seen = (store.data.get("first_seen", {}) or {}).get(str(uid), 0)
    last_seen = (store.data.get("last_seen", {}) or {}).get(str(uid), 0)

    prof_rows = [
        ["ID", tpl.esc(uid)],
        ["Имя", tpl.esc(label)],
        ["Username", "@" + tpl.esc(info.get("username")) if info.get("username") else "—"],
        ["Первый визит", tpl.fmt_ts(first_seen)],
        ["Последний визит", tpl.fmt_ts(last_seen)],
        ["Premium до", tpl.fmt_ts(prem_until) if prem_until else "—"],
        ["Бан", (f'{tpl.badge("активен", "bad")} до {tpl.fmt_ts(ban.get("until"))} · {tpl.esc(ban.get("reason"))}'
                 if ban else tpl.badge("нет", "ok"))],
        ["Скачано видео", tpl.fmt_num(us.get("video_ops", 0))],
        ["Скачано фото", tpl.fmt_num(us.get("photo_ops", 0))],
        ["Отправлено файлов", tpl.fmt_num(int(us.get("video_sent", 0)) + int(us.get("photos_sent", 0)))],
    ]
    history = store.get_history(uid)[-30:][::-1]
    hist_rows = [[tpl.fmt_ts(h.get("ts")), tpl.esc(h.get("s")), tpl.esc(h.get("k")), tpl.esc(h.get("u"))] for h in history]

    ban_form = f"""
    <form method="post" action="/admin/users/{uid}" class="row end">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="ban">
      <div class="field mb-0"><label>Дней бана</label>
        <input name="days" type="number" min="1" max="3650" value="1" class="w-120"></div>
      <div class="field mb-0 grow"><label>Причина</label>
        <input name="reason" type="text" maxlength="200" value="Нарушение правил"></div>
      <button class="btn danger small" type="submit">Забанить</button>
    </form>"""
    unban_form = f"""
    <form method="post" action="/admin/users/{uid}" class="inline">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="unban">
      <button class="btn ghost small" type="submit">Разбанить</button>
    </form>"""
    prem_form = f"""
    <form method="post" action="/admin/users/{uid}" class="row end">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="grant_premium">
      <div class="field mb-0"><label>Дней Premium</label>
        <input name="days" type="number" min="1" max="3650" value="30" class="w-120"></div>
      <button class="btn small" type="submit">Выдать Premium</button>
    </form>"""
    msg_form = f"""
    <form method="post" action="/admin/users/{uid}">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="message">
      <div class="field"><label>Сообщение пользователю (обычный текст)</label>
        <textarea name="text" maxlength="3000" required placeholder="Текст сообщения…"></textarea></div>
      <button class="btn small" type="submit">Отправить</button>
    </form>"""
    ban_action = (
        unban_form if ban else
        '<p class="muted">Администраторов нельзя блокировать через панель.</p>'
        if is_admin(uid) else ban_form
    )
    actions = tpl.panel("Действия", f"""
      <div class="grid cols-3">
        <div><h3>Бан</h3>{ban_action}</div>
        <div><h3>Premium</h3>{prem_form}
          {f'<form method="post" action="/admin/users/{uid}" class="mt-1">{tpl.csrf_input(csrf)}<input type="hidden" name="action" value="revoke_premium"><button class="btn ghost small" type="submit">Снять Premium</button></form>' if prem_until else ''}
        </div>
        <div><h3>Сообщение</h3>{msg_form}</div>
      </div>""")
    body = tpl.panel("Профиль", tpl.table(["Поле", "Значение"], prof_rows))
    body += actions
    body += tpl.panel("История скачиваний", tpl.table(["Время", "Источник", "Тип", "Ссылка"], hist_rows, "История пуста"))
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout(f"Пользователь {uid}", body, admin=rec, csrf=csrf, active="users",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def user_action(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "users")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    uid = _parse_int(request.match_info.get("uid"), 0, 0)
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect(f"/admin/users/{uid}", "Сессия устарела, повторите.", "err")
    action = str(form.get("action") or "")
    actor = rec.get("username") or "web"

    if action == "ban":
        if is_admin(uid):
            return _redirect(f"/admin/users/{uid}", "Нельзя забанить администратора.", "err")
        days = _parse_int(form.get("days"), 1, 1, 3650)
        reason = str(form.get("reason") or "Нарушение правил").strip()[:200]
        store.set_ban(uid, int(time.time()) + days * 86400, reason, 0)
        store.web_audit_append(actor, "ban", f"uid={uid} days={days} reason={reason}")
        return _redirect(f"/admin/users/{uid}", f"Пользователь {uid} забанен на {days} дн.")
    if action == "unban":
        store.unban(uid)
        store.web_audit_append(actor, "unban", f"uid={uid}")
        return _redirect(f"/admin/users/{uid}", "Бан снят.")
    if action == "grant_premium":
        days = _parse_int(form.get("days"), 30, 1, 3650)
        store.grant_premium(uid, days)
        store.web_audit_append(actor, "premium_grant", f"uid={uid} days={days}")
        return _redirect(f"/admin/users/{uid}", f"Premium продлён на {days} дн.")
    if action == "revoke_premium":
        store.revoke_premium(uid)
        store.web_audit_append(actor, "premium_revoke", f"uid={uid}")
        return _redirect(f"/admin/users/{uid}", "Premium снят.")
    if action == "message":
        text = str(form.get("text") or "").strip()[:3000]
        bot = request.app.get("bot")
        if not text:
            return _redirect(f"/admin/users/{uid}", "Пустое сообщение.", "err")
        if bot is None:
            return _redirect(f"/admin/users/{uid}", "Бот ещё не готов.", "err")
        try:
            await bot.send_message(uid, text, parse_mode=None)
        except Exception as e:
            log.info("web: message to %s failed: %s", uid, e)
            return _redirect(f"/admin/users/{uid}", "Не удалось отправить: пользователь мог заблокировать бота.", "err")
        store.web_audit_append(actor, "message", f"uid={uid}")
        return _redirect(f"/admin/users/{uid}", "Сообщение отправлено.")
    return _redirect(f"/admin/users/{uid}", "Неизвестное действие.", "err")


# ------------------------------------------------------------------ bans
async def bans(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "bans")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    rows = []
    for uid, until, reason, by in store.list_bans():
        rows.append([
            f'<a href="/admin/users/{uid}">{uid}</a>',
            tpl.fmt_ts(until),
            tpl.esc(reason),
            tpl.esc(by),
            f'<form method="post" action="/admin/bans" class="inline">{tpl.csrf_input(csrf)}'
            f'<input type="hidden" name="uid" value="{uid}">'
            f'<button class="btn ghost small" type="submit">Разбанить</button></form>',
        ])
    body = tpl.panel("Активные баны", tpl.table(["ID", "До", "Причина", "Кем", ""], rows, "Банов нет"))
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Баны", body, admin=rec, csrf=csrf, active="bans",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def bans_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "bans")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/bans", "Сессия устарела, повторите.", "err")
    uid = _parse_int(form.get("uid"), 0, 0)
    if uid and store.unban(uid):
        store.web_audit_append(rec.get("username") or "web", "unban", f"uid={uid}")
        return _redirect("/admin/bans", "Бан снят.")
    return _redirect("/admin/bans", "Бан не найден.", "err")


# ------------------------------------------------------------------ premium
async def premium(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "premium")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    rows = []
    for uid in store.premium_active_ids():
        rows.append([
            f'<a href="/admin/users/{uid}">{uid}</a>',
            tpl.esc(store.get_user_label(uid)),
            tpl.fmt_ts(store.premium_until(uid)),
            f'<form method="post" action="/admin/premium" class="inline">{tpl.csrf_input(csrf)}'
            f'<input type="hidden" name="uid" value="{uid}"><input type="hidden" name="action" value="revoke">'
            f'<button class="btn ghost small" type="submit">Снять</button></form>',
        ])
    grant = f"""
    <form method="post" action="/admin/premium" class="row end mb-2">
      {tpl.csrf_input(csrf)}<input type="hidden" name="action" value="grant">
      <div class="field mb-0"><label>Telegram ID</label>
        <input name="uid" type="number" min="1" required class="w-190"></div>
      <div class="field mb-0"><label>Дней</label>
        <input name="days" type="number" min="1" max="3650" value="30" class="w-120"></div>
      <button class="btn small" type="submit">Выдать Premium</button>
    </form>"""
    body = tpl.panel("Выдать Premium", grant)
    body += tpl.panel("Активные подписки", tpl.table(["ID", "Имя", "До", ""], rows, "Активных подписок нет"))
    flash, kind = _flash(request)
    return aioweb.Response(
        text=tpl.admin_layout("Premium", body, admin=rec, csrf=csrf, active="premium",
                              flash=flash, flash_kind=kind),
        content_type="text/html",
    )


async def premium_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "premium")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/premium", "Сессия устарела, повторите.", "err")
    uid = _parse_int(form.get("uid"), 0, 0)
    action = str(form.get("action") or "")
    actor = rec.get("username") or "web"
    if not uid:
        return _redirect("/admin/premium", "Укажите Telegram ID.", "err")
    if action == "revoke":
        store.revoke_premium(uid)
        store.web_audit_append(actor, "premium_revoke", f"uid={uid}")
        return _redirect("/admin/premium", "Premium снят.")
    days = _parse_int(form.get("days"), 30, 1, 3650)
    store.grant_premium(uid, days)
    store.web_audit_append(actor, "premium_grant", f"uid={uid} days={days}")
    return _redirect("/admin/premium", f"Premium выдан на {days} дн.")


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
    aud_opts = "".join(f'<option value="{k}">{tpl.esc(l)} — {tpl.fmt_num(counts.get(k, 0))}</option>' for k, l in wb.AUDIENCES)
    kb_opts = "".join(f'<option value="{k}">{tpl.esc(l)}</option>' for k, l in wb.KEYBOARDS)
    preset_opts = '<option value="">— свой текст —</option>' + "".join(
        f'<option value="{tpl.esc(pid)}" data-text="{tpl.esc(vals[1]["ru"])}">{tpl.esc(vals[0])}</option>'
        for pid, vals in BROADCAST_PRESETS.items())
    active = [j for j in wb.JOBS.values() if j.status in ("queued", "running")]
    banner = ""
    if active:
        j = active[0]
        banner = (f'<div class="alert info">Сейчас идёт рассылка <b>{tpl.esc(j.id)}</b>: {tpl.fmt_num(j.done)} из {tpl.fmt_num(j.total)}. '
                  f'<a href="/admin/broadcast/{tpl.esc(j.id)}">Открыть прогресс →</a></div>')
    form = f"""
    <form method="post" action="/admin/broadcast" id="bc-form" data-confirm="Запустить рассылку? Остановить её можно будет на странице прогресса."
          data-confirm-ok="Запустить">
      {tpl.csrf_input(csrf)}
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
        <textarea id="txt" name="text" maxlength="3500" required class="tall" placeholder="Привет! …"></textarea>
        <div class="counter" data-counter-for="#txt"></div>
        <span class="dim small">**жирный**, *курсив*, __подчёркнутый__, ~~зачёркнутый~~, `код`, [текст](https://ссылка). Автоматически переводится на язык получателя.</span>
      </div>
      <div class="grid g2">
        <div class="field"><label for="aud">Кому</label><select id="aud" name="audience">{aud_opts}</select></div>
        <div class="field"><label for="kb">Кнопки бота под сообщением</label><select id="kb" name="kb">{kb_opts}</select></div>
        <div class="field"><label for="bt">Своя кнопка: текст</label><input id="bt" name="btn_text" type="text" maxlength="60" placeholder="Открыть сайт"></div>
        <div class="field"><label for="bu">Своя кнопка: ссылка</label><input id="bu" name="btn_url" type="text" maxlength="512" placeholder="https://…"></div>
        <div class="field"><label for="sch">Отправить позже (МСК, необязательно)</label><input id="sch" name="schedule" type="datetime-local"></div>
        <div class="field"><span class="lab">Параметры</span>
          <label class="check"><input type="checkbox" name="silent" value="1"> Без звука уведомления</label></div>
      </div>
      <div class="row mt-2">
        <button class="btn" type="submit">Запустить рассылку</button>
        <button class="btn ghost" type="submit" formaction="/admin/broadcast/test" data-no-confirm>🧪 Тест мне</button>
      </div>
    </form>"""
    preview = """
    <div class="phone-preview"><div class="bubble" id="bc-preview" data-empty="Здесь появится предпросмотр сообщения…"></div>
      <div class="bubble-btns" id="bc-preview-btns"></div></div>"""
    body = (banner + '<div class="grid g-main">' + tpl.panel("Новая рассылка", form)
            + "<div>" + tpl.panel("Предпросмотр", preview, sub="как увидит пользователь")
            + tpl.panel("Как это работает", '<ul class="muted tips"><li>Забаненные не получают рассылку.</li>'
                        '<li>Тексты переводятся на язык каждого пользователя.</li>'
                        '<li>«Тест мне» присылает сообщение только тебе в Telegram.</li>'
                        '<li>Запланированная рассылка пропадёт, если бот перезапустится до времени отправки.</li></ul>')
            + "</div></div>"
            + tpl.panel("История рассылок", f'<div id="view" data-live data-interval="15">{_bc_history_table()}</div>', flat=True))
    if _fragment(request):
        return aioweb.Response(text=_bc_history_table(), content_type="text/html")
    return _respond(request, rec, csrf, "Рассылки", body, "broadcast")


def _bc_parse_form(form, rec) -> Tuple[Optional[Dict[str, Any]], str]:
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
    btn_text = str(form.get("btn_text") or "").strip()[:60]
    btn_url = str(form.get("btn_url") or "").strip()
    if bool(btn_text) != bool(btn_url):
        return None, "Для своей кнопки нужны и текст, и ссылка."
    if btn_url and not wb.validate_url(btn_url):
        return None, "Ссылка кнопки должна начинаться с https:// и не содержать пробелов."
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
    return {"text": text, "audience": audience, "kb": kb, "btn_text": btn_text, "btn_url": btn_url,
            "silent": bool(form.get("silent")), "scheduled": scheduled}, ""


async def broadcast_post(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/broadcast", "Сессия устарела, повторите.", "err")
    data, problem = _bc_parse_form(form, rec)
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
    job = wb.create_job(actor, data["text"], data["audience"], data["kb"], data["btn_text"], data["btn_url"],
                        data["silent"], data["scheduled"])
    wb.start_job(bot, job)
    store.web_audit_append(actor, "broadcast", f"{job.id} · {wb.audience_label(job.audience)} · {data['text'][:100]}")
    msg = "Рассылка запланирована." if data["scheduled"] else "Рассылка запущена."
    return _redirect(f"/admin/broadcast/{job.id}", msg)


async def broadcast_test(request: aioweb.Request) -> aioweb.Response:
    auth, err = _guard(request, "broadcast")
    if err:
        return err
    rec, csrf = auth  # type: ignore[misc]
    form = await request.post()
    if not _csrf_ok(request, csrf, form):
        return _redirect("/admin/broadcast", "Сессия устарела, повторите.", "err")
    data, problem = _bc_parse_form(form, rec)
    if not data:
        return _redirect("/admin/broadcast", problem, "err")
    bot = request.app.get("bot")
    tg_id = _telegram_id(rec.get("telegram_id"))
    if bot is None or not tg_id:
        return _redirect("/admin/broadcast", "Тест недоступен: нет бота или Telegram ID у этой учётной записи.", "err")
    from core import web_broadcast as wb
    ok, why = await wb.send_test(bot, tg_id, data["text"], data["kb"], data["btn_text"], data["btn_url"], data["silent"])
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
        ("Кнопки", tpl.esc(dict(wb.KEYBOARDS).get(job.get("kb_kind", ""), "—") + (f" + «{job.get('btn_text')}»" if job.get("btn_text") else ""))),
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
    kind_badge = f'<span class="badge {tpl.esc(tone)}">{tpl.esc(label)}</span>' if label != title else ""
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
    status = "".join(
        f'<div class="stat-line"><span>{tpl.esc(k)}</span><b>{v}</b></div>' for k, v in [
            ("Бот", tpl.badge("подключён", "ok") if bot_ready else tpl.badge("панель автономна", "warn")),
            ("Работает", tpl.esc(uptime_text)),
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
def _user_rows(users: List[int], q: str) -> List[List[str]]:
    rows = []
    last_seen = store.data.get("last_seen", {}) or {}
    for uid in users:
        label = store.get_user_label(uid)
        if q and q not in str(uid) and q.lower() not in label.lower():
            continue
        prem = tpl.badge("Premium", "acc") if store.is_premium(uid) else ""
        ban = store.get_ban(uid)
        ban_b = tpl.badge("Бан", "bad") if ban else ""
        seen_ts = last_seen.get(str(uid), 0)
        seen = tpl.time_tag(seen_ts) if seen_ts else "—"
        ini = (label.lstrip("@")[:1] or "?").upper()
        rows.append([
            f'<a class="mono" href="/admin/users/{int(uid)}">{int(uid)}</a>',
            f'<span class="avatar sm" aria-hidden="true">{tpl.esc(ini)}</span> {tpl.esc(label)}',
            f"{prem} {ban_b}".strip(),
            seen,
        ])
    return rows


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
    chart = charts.bar_chart([b.label for b in s.buckets], [b.full for b in s.buckets],
                             [(s.title, s.values)], title=s.title)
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
    from core.log_events import meta_for, parse_event, plain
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
    app.router.add_get("/admin/users/{uid}", user_detail)
    app.router.add_post("/admin/users/{uid}", user_action)
    app.router.add_get("/admin/bans", bans)
    app.router.add_post("/admin/bans", bans_post)
    app.router.add_get("/admin/premium", premium)
    app.router.add_post("/admin/premium", premium_post)
    app.router.add_get("/admin/broadcast", broadcast)
    app.router.add_post("/admin/broadcast", broadcast_post)
    app.router.add_post("/admin/broadcast/test", broadcast_test)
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
