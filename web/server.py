"""
Запуск и остановка веб-слоя (публичный сайт + админ-панель).

Сервер живёт в том же asyncio-цикле, что и бот: панель видит живое
хранилище (store) и может отправлять сообщения через bot. Отдельная БД
и вторая синхронизация не нужны.

Если WEB_ENABLED=0 — слой не поднимается, бот работает как раньше.
"""
import mimetypes
import secrets
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urlparse

from aiohttp import web as aioweb

from core.config import (
    ADMINS, BOT_TOKEN, WEB_ADMIN_PASSWORD, WEB_ADMIN_USER, WEB_COOKIE_SECURE, WEB_ENABLED,
    WEB_HOST, WEB_PORT, WEB_PUBLIC_URL, WEB_TRUST_PROXY, log,
)
from core.storage import store
from web import templates as tpl
from web.auth import hash_password, sessions
from web.admin_accounts import ensure_bot_admin_account
from web.pages import USERNAME_RE, add_routes

_runner: Optional[aioweb.AppRunner] = None


def _ensure_super_admin() -> None:
    """Создаёт учётку супер-админа при первом запуске.

    Пароль берётся из WEB_ADMIN_PASSWORD. Если он не задан — генерируется
    случайный и печатается в консоль один раз (в store попадает только хэш).
    Позже пароль можно сменить в панели, не трогая .env.
    """
    username = WEB_ADMIN_USER if USERNAME_RE.match(WEB_ADMIN_USER or "") else "admin"
    record = store.get_web_admin(username)
    if record and record.get("hash"):
        super_id = int(next(iter(ADMINS))) if ADMINS else 0
        if record.get("role") == "super" and not record.get("telegram_id") and super_id:
            updated = dict(record)
            updated["telegram_id"] = super_id
            store.set_web_admin(username, updated)
        _sync_bot_admin_accounts()
        return

    password = WEB_ADMIN_PASSWORD
    generated = False
    if len(password) < 12:
        if password:
            print("⚠️ WEB_ADMIN_PASSWORD короче 12 символов — генерирую надёжный пароль.")
        password = secrets.token_urlsafe(12)
        generated = True

    super_id = int(next(iter(ADMINS))) if ADMINS else 0
    rec: dict = {
        "role": "super",
        "perms": [],
        "telegram_id": super_id,
        "created": int(time.time()),
        "created_by": "bootstrap",
    }
    rec.update(hash_password(password))
    store.set_web_admin(username, rec)

    line = "=" * 68
    if generated:
        print(line)
        print("  ВЕБ-ПАНЕЛЬ: создан супер-админ (пароль сгенерирован)")
        print(f"  Логин : {username}")
        print(f"  Пароль: {password}")
        print("  Сохрани пароль и смени его в панели. Показывается один раз.")
        print(line)
    else:
        log.info("web: супер-админ %s создан из WEB_ADMIN_PASSWORD", username)
    _sync_bot_admin_accounts()


def _sync_bot_admin_accounts() -> None:
    admin_ids = set(int(uid) for uid in ADMINS)
    admin_ids.update(int(uid) for uid in store.get_extra_admins())
    for telegram_id in admin_ids:
        ensure_bot_admin_account(telegram_id)


_STATIC_DIR = (Path(__file__).parent / "static").resolve()
_STATIC_TYPES = {".css": "text/css; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                 ".woff2": "font/woff2", ".txt": "text/plain; charset=utf-8"}

# Строгая CSP: ни inline-скриптов, ни inline-стилей, ни внешних источников.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
       "frame-ancestors 'none'; object-src 'none'")


def _origin_allowed(request: aioweb.Request) -> bool:
    """Защита от межсайтовых POST помимо CSRF-токена.
    Современные браузеры присылают Sec-Fetch-Site; для старых сверяем Origin с нашим хостом."""
    site = request.headers.get("Sec-Fetch-Site")
    if site is not None:
        return site in ("same-origin", "none")
    origin = request.headers.get("Origin")
    if not origin or origin == "null":
        return origin is None  # «null» (sandbox/redirect-цепочки) не пускаем
    host = urlparse(origin).netloc.lower()
    allowed = {request.host.lower()}
    if WEB_TRUST_PROXY:
        fwd = (request.headers.get("X-Forwarded-Host") or "").split(",")[0].strip().lower()
        if fwd:
            allowed.add(fwd)
    if WEB_PUBLIC_URL:
        allowed.add(urlparse(WEB_PUBLIC_URL).netloc.lower())
    return host in allowed


async def static_handler(request: aioweb.Request) -> aioweb.StreamResponse:
    rel = request.match_info.get("path", "")
    try:
        target = (_STATIC_DIR / rel).resolve()
        target.relative_to(_STATIC_DIR)  # выход за пределы static/ -> ValueError
    except (ValueError, OSError):
        raise aioweb.HTTPNotFound()
    if not target.is_file() or target.suffix.lower() not in _STATIC_TYPES:
        raise aioweb.HTTPNotFound()
    ctype = _STATIC_TYPES[target.suffix.lower()]
    stat = target.stat()
    etag = f'"{int(stat.st_mtime)}-{stat.st_size}"'
    headers = {
        "Content-Type": ctype,
        "ETag": etag,
        # ссылки на css/js версионируются (?v=хэш), шрифты не меняются — кэшируем надолго
        "Cache-Control": "public, max-age=31536000, immutable",
        "Cross-Origin-Resource-Policy": "same-origin",
    }
    if request.headers.get("If-None-Match") == etag:
        return aioweb.Response(status=304, headers={"ETag": etag, "Cache-Control": headers["Cache-Control"]})
    return aioweb.Response(body=target.read_bytes(), headers=headers)


def build_app(bot: Any = None) -> aioweb.Application:
    @aioweb.middleware
    async def guard(request: aioweb.Request, handler):
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and not _origin_allowed(request):
            return aioweb.Response(status=403, text="Forbidden: cross-site request")
        try:
            resp = await handler(request)
        except aioweb.HTTPException as exc:
            resp = exc
        h = resp.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("X-Frame-Options", "DENY")
        h.setdefault("Referrer-Policy", "no-referrer")
        h.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=(), payment=(), usb=()")
        h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        h.setdefault("Content-Security-Policy", CSP)
        if WEB_COOKIE_SECURE:
            h.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith("/admin"):
            # Страницы панели содержат данные пользователей — не кэшируем и не индексируем.
            h.setdefault("Cache-Control", "no-store")
            h.setdefault("X-Robots-Tag", "noindex, nofollow")
        if isinstance(resp, aioweb.HTTPException):
            raise resp
        return resp

    app = aioweb.Application(middlewares=[guard], client_max_size=12 * 1024 ** 2)
    app["bot"] = bot
    app["started_ts"] = time.time()
    app.router.add_get("/static/{path:.+}", static_handler)
    add_routes(app)
    app.router.add_route("*", "/{tail:.*}", _not_found)
    return app


async def _not_found(request: aioweb.Request) -> aioweb.Response:
    return aioweb.Response(text=tpl.not_found_page(), content_type="text/html", status=404)


async def start_web(bot: Any = None) -> None:
    """Поднимает HTTP-сервер. Ошибка запуска не роняет бота."""
    global _runner
    if not WEB_ENABLED:
        log.info("web: отключён (WEB_ENABLED=0)")
        return
    if not BOT_TOKEN:
        log.info("web: пропущен — нет BOT_TOKEN")
        return
    try:
        _ensure_super_admin()
        if WEB_HOST not in ("127.0.0.1", "localhost", "::1") and not WEB_COOKIE_SECURE:
            log.warning(
                "web: панель слушает %s без HTTPS (WEB_COOKIE_SECURE=0). "
                "Ставьте reverse-proxy с TLS и WEB_COOKIE_SECURE=1, иначе "
                "пароль и cookie сессии передаются открытым текстом.",
                WEB_HOST,
            )
        app = build_app(bot)
        _runner = aioweb.AppRunner(app, access_log=None)
        await _runner.setup()
        site = aioweb.TCPSite(_runner, WEB_HOST, WEB_PORT)
        await site.start()
        log.info("web: админ-панель слушает %s:%s (вход: /admin)", WEB_HOST, WEB_PORT)
    except Exception as e:
        log.error("web: не удалось запустить сервер: %s: %s", e.__class__.__name__, e)
        await stop_web()


async def stop_web() -> None:
    global _runner
    runner, _runner = _runner, None
    if runner is None:
        return
    try:
        await runner.cleanup()
    except Exception as e:
        log.error("web: ошибка при остановке: %s: %s", e.__class__.__name__, e)
    sessions._data.clear()
