"""
Рассылки из веб-панели.

Что умеет: аудитории (все / Premium / без Premium / активные за 7 и 30 дней / по языку), тест себе,
кнопки под сообщением (готовые или своя ссылка), «без звука», отправка сейчас или по расписанию,
живой прогресс, остановка, история с итогами. Текст на языке каждого получателя (готовый перевод
или автоперевод — как у рассылки из бота). Забаненным не отправляется никогда.
"""
import asyncio
import contextlib
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

from core.config import BROADCAST_DELAY_SEC, BROADCAST_MAX_USERS, log
from core.helpers import html_escape, to_html_simple
from core.storage import store

MAX_TEXT = 3500
HISTORY_LIMIT = 60

AUDIENCES: Tuple[Tuple[str, str], ...] = (
    ("all", "Все пользователи"),
    ("premium", "Только Premium"),
    ("free", "Без Premium"),
    ("active7", "Активные за 7 дней"),
    ("active30", "Активные за 30 дней"),
    ("lang:ru", "Язык: русский"),
    ("lang:en", "Язык: English"),
    ("lang:uk", "Язык: українська"),
    ("lang:kk", "Язык: қазақша"),
    ("lang:uz", "Язык: oʻzbekcha"),
    ("lang:ky", "Язык: кыргызча"),
)
KEYBOARDS: Tuple[Tuple[str, str], ...] = (
    ("", "Без кнопок"),
    ("donate", "Донат"),
    ("premium", "Premium"),
    ("support", "Поддержка + донат"),
)
_BLOCKED_HINTS = ("bot was blocked", "user is deactivated", "chat not found", "bot can't initiate", "forbidden")


@dataclass
class Job:
    id: str
    created_by: str
    text: str
    audience: str
    kb_kind: str = ""
    btn_text: str = ""
    btn_url: str = ""
    silent: bool = False
    status: str = "queued"          # scheduled | queued | running | done | stopped | failed
    total: int = 0
    done: int = 0
    ok: int = 0
    blocked: int = 0
    fail: int = 0
    created_ts: int = field(default_factory=lambda: int(time.time()))
    scheduled_ts: int = 0
    started_ts: int = 0
    finished_ts: int = 0
    langs: Dict[str, int] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    stop: bool = False
    task: Optional["asyncio.Task"] = None

    def public(self) -> Dict[str, Any]:
        d = {k: getattr(self, k) for k in (
            "id", "created_by", "text", "audience", "kb_kind", "btn_text", "btn_url", "silent", "status",
            "total", "done", "ok", "blocked", "fail", "created_ts", "scheduled_ts", "started_ts",
            "finished_ts", "langs", "errors")}
        return d


JOBS: Dict[str, Job] = {}


def audience_label(key: str) -> str:
    return dict(AUDIENCES).get(key, key)


def audience_ids(key: str) -> List[int]:
    """Список получателей для аудитории. Забаненные исключаются всегда."""
    from i18n import get_lang
    everyone = [int(u) for u in store.get_all_user_ids()]
    premium = {int(u) for u in store.premium_active_ids()}
    seen = store.data.get("last_seen", {}) or {}
    now = time.time()

    if key == "premium":
        ids = [u for u in everyone if u in premium]
    elif key == "free":
        ids = [u for u in everyone if u not in premium]
    elif key in ("active7", "active30"):
        horizon = now - (7 if key == "active7" else 30) * 86400
        ids = [u for u in everyone if float(seen.get(str(u), 0) or 0) >= horizon]
    elif key.startswith("lang:"):
        lang = key.split(":", 1)[1]
        ids = [u for u in everyone if get_lang(u) == lang]
    else:
        ids = everyone
    return [u for u in ids if not store.get_ban(u)]


def audience_counts() -> Dict[str, int]:
    return {key: len(audience_ids(key)) for key, _ in AUDIENCES}


def validate_url(url: str) -> bool:
    return url.startswith(("https://", "http://", "tg://")) and len(url) <= 512 and " " not in url


def build_markup(lang: str, kb_kind: str, btn_text: str, btn_url: str) -> Optional[InlineKeyboardMarkup]:
    rows: List[List[InlineKeyboardButton]] = []
    if kb_kind:
        from ui.keyboards import nudge_kb
        rows.extend(nudge_kb(lang, kb_kind).inline_keyboard)
    if btn_text and btn_url:
        rows.append([InlineKeyboardButton(text=btn_text[:60], url=btn_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _send(bot, uid: int, text: str, markup, silent: bool) -> Tuple[str, str]:
    """-> ('ok'|'blocked'|'fail', причина). FloodWait пережидаем."""
    last = ""
    for _ in range(3):
        try:
            await bot.send_message(uid, text, parse_mode="HTML", reply_markup=markup,
                                   disable_notification=silent,
                                   link_preview_options=LinkPreviewOptions(is_disabled=True))
            return "ok", ""
        except TelegramRetryAfter as exc:
            await asyncio.sleep(int(getattr(exc, "retry_after", 3)) + 1)
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            low = last.lower()
            return ("blocked" if any(h in low for h in _BLOCKED_HINTS) else "fail"), last[:160]
    return "fail", last or "flood-wait"


async def send_test(bot, admin_tg_id: int, text: str, kb_kind: str, btn_text: str, btn_url: str, silent: bool) -> Tuple[bool, str]:
    from i18n import get_lang
    html = to_html_simple(text)
    status, why = await _send(bot, admin_tg_id, "🧪 <b>Тест рассылки</b>\n\n" + html,
                              build_markup(get_lang(admin_tg_id), kb_kind, btn_text, btn_url), silent)
    return status == "ok", why


def create_job(created_by: str, text: str, audience: str, kb_kind: str, btn_text: str, btn_url: str,
               silent: bool, scheduled_ts: int = 0) -> Job:
    job = Job(id=secrets.token_hex(4), created_by=created_by, text=text, audience=audience, kb_kind=kb_kind,
              btn_text=btn_text, btn_url=btn_url, silent=silent, scheduled_ts=scheduled_ts,
              status="scheduled" if scheduled_ts else "queued")
    JOBS[job.id] = job
    return job


def start_job(bot, job: Job) -> None:
    job.task = asyncio.create_task(_execute(bot, job))


def stop_job(job_id: str) -> bool:
    job = JOBS.get(job_id)
    if not job or job.status not in ("queued", "running", "scheduled"):
        return False
    job.stop = True
    return True


def _remember(job: Job) -> None:
    hist = store.data.setdefault("broadcast_history", [])
    hist[:] = [h for h in hist if h.get("id") != job.id]
    hist.insert(0, job.public())
    del hist[HISTORY_LIMIT:]
    store._mark_dirty()


def history() -> List[Dict[str, Any]]:
    """Живые задачи + сохранённая история (новые сверху)."""
    live = {j.id: j.public() for j in JOBS.values()}
    saved = [h for h in (store.data.get("broadcast_history", []) or []) if h.get("id") not in live]
    return sorted(list(live.values()) + saved, key=lambda h: -int(h.get("created_ts") or 0))


def get_job_public(job_id: str) -> Optional[Dict[str, Any]]:
    job = JOBS.get(job_id)
    if job:
        return job.public()
    for h in store.data.get("broadcast_history", []) or []:
        if h.get("id") == job_id:
            return h
    return None


async def _execute(bot, job: Job) -> None:
    from core.broadcast import build_lang_variants
    from core.logging_channel import log_event
    from i18n import get_lang, DEFAULT_LANG
    try:
        if job.scheduled_ts:
            while time.time() < job.scheduled_ts and not job.stop:
                await asyncio.sleep(min(20, max(1, job.scheduled_ts - time.time())))
        if job.stop:
            job.status, job.finished_ts = "stopped", int(time.time())
            _remember(job)
            return
        users = audience_ids(job.audience)
        if len(users) > BROADCAST_MAX_USERS:
            raise RuntimeError(f"слишком много получателей: {len(users)} > {BROADCAST_MAX_USERS}")
        job.total, job.status, job.started_ts = len(users), "running", int(time.time())
        for u in users:
            lg = get_lang(u)
            job.langs[lg] = job.langs.get(lg, 0) + 1
        _remember(job)
        html = to_html_simple(job.text)
        variants = await build_lang_variants(users, job.text, html)
        await log_event(bot, "broadcast", [
            "📣 Категория: <b>Рассылка из панели</b>", "🚀 Старт",
            f"👤 Кто: <b>{html_escape(job.created_by)}</b>",
            f"👥 Аудитория: <b>{html_escape(audience_label(job.audience))}</b> · {len(users)}",
            f"🆔 Рассылка: <code>{job.id}</code>"])
        for u in users:
            if job.stop:
                break
            lang = get_lang(u)
            res, why = await _send(bot, u, variants.get(lang, variants.get(DEFAULT_LANG, html)),
                                   build_markup(lang, job.kb_kind, job.btn_text, job.btn_url), job.silent)
            job.done += 1
            if res == "ok":
                job.ok += 1
            elif res == "blocked":
                job.blocked += 1
            else:
                job.fail += 1
                if len(job.errors) < 30:
                    job.errors.append(f"{u}: {why}")
            if job.done % 20 == 0:
                _remember(job)
            await asyncio.sleep(BROADCAST_DELAY_SEC)
        job.status = "stopped" if job.stop else "done"
    except Exception as exc:  # noqa: BLE001
        log.exception("web broadcast failed")
        job.status = "failed"
        job.errors.append(f"{type(exc).__name__}: {exc}"[:200])
    finally:
        job.finished_ts = int(time.time())
        _remember(job)
        with contextlib.suppress(Exception):
            await log_event(bot, "broadcast", [
                "📣 Категория: <b>Рассылка из панели</b>",
                {"done": "🏁 Завершена", "stopped": "⛔ Остановлена", "failed": "💥 Сбой"}.get(job.status, job.status),
                f"✅ Доставлено: <b>{job.ok}/{job.total}</b> · 🚫 заблокировали: <b>{job.blocked}</b> · ⚠️ ошибки: <b>{job.fail}</b>",
                f"🆔 Рассылка: <code>{job.id}</code>"])
