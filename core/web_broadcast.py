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
from aiogram.types import BufferedInputFile, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions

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
    buttons: List[List[Tuple[str, str]]] = field(default_factory=list)   # ряды своих кнопок (текст, ссылка)
    image: Optional[bytes] = None
    image_name: str = "image.jpg"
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
    had_image: bool = False
    kind: str = "message"            # message | survey
    task: Optional["asyncio.Task"] = None

    def public(self) -> Dict[str, Any]:
        d = {k: getattr(self, k) for k in (
            "id", "created_by", "text", "audience", "kb_kind", "buttons", "silent", "status", "kind",
            "total", "done", "ok", "blocked", "fail", "created_ts", "scheduled_ts", "started_ts",
            "finished_ts", "langs", "errors")}
        d["has_image"] = bool(self.image) or self.had_image
        return d


JOBS: Dict[str, Job] = {}


def audience_label(key: str) -> str:
    if key == "survey":
        return "Опрос: кто ещё не ответил"
    return dict(AUDIENCES).get(key, key)


def audience_ids(key: str) -> List[int]:
    """Список получателей для аудитории. Забаненные исключаются всегда."""
    from i18n import get_lang
    everyone = [int(u) for u in store.get_all_user_ids()]
    premium = {int(u) for u in store.premium_active_ids()}
    seen = store.data.get("last_seen", {}) or {}
    now = time.time()

    if key == "survey":
        from core import onboarding as ob
        ids = [u for u in everyone if not ob.has_answered(u)]
    elif key == "premium":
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


# Готовые кнопки бота с настоящим функционалом: нажатие открывает тот же экран, что и в самом боте.
# ключ -> (callback_data, название по умолчанию; на языке пользователя берётся через tr()).
BOT_BUTTONS: Dict[str, Tuple[str, str]] = {
    "donate": ("donate:open", "💛 Донат"),
    "donate_stars": ("donate:stars", "⭐ Донат звёздами"),
    "donate_rub": ("donate:rub", "🏦 Любой банк (СБП)"),
    "gifts": ("donate:gifts", "🎁 Подарить подарок"),
    "premium": ("premium:open", "💎 Premium"),
    "support": ("donate:support", "🆘 Поддержка"),
}
MAX_BUTTON_ROWS, MAX_BUTTONS_PER_ROW = 8, 3
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def parse_buttons(raw: str) -> Tuple[List[List[Tuple[str, str]]], str]:
    """Строки вида «Текст | https://ссылка»; несколько кнопок в одном ряду — через « && ».
    -> (ряды, текст ошибки)."""
    rows: List[List[Tuple[str, str]]] = []
    for line in (raw or "").splitlines():
        line = line.strip()
        if not line:
            continue
        row: List[Tuple[str, str]] = []
        for part in line.split("&&"):
            if part.strip().startswith("@"):   # готовая кнопка бота: «@donate» или «@donate | Своё название»
                key, _sep, label = part.strip()[1:].partition("|")
                key, label = key.strip().lower(), label.strip()
                if key not in BOT_BUTTONS:
                    return [], f"Неизвестная кнопка «@{key}». Доступны: " + ", ".join("@" + k for k in BOT_BUTTONS) + "."
                if len(label) > 60:
                    return [], "Название кнопки — не длиннее 60 символов."
                row.append((label, "cb:" + key))
                continue
            if "|" not in part:
                return [], f"Кнопка «{part.strip()[:40]}»: нужен формат «Текст | https://ссылка»."
            text, url = (x.strip() for x in part.rsplit("|", 1))
            if not text or len(text) > 60:
                return [], "Текст кнопки — от 1 до 60 символов."
            if not validate_url(url):
                return [], f"Кнопка «{text[:30]}»: ссылка должна начинаться с https:// и не содержать пробелов."
            row.append((text, url))
        if len(row) > MAX_BUTTONS_PER_ROW:
            return [], f"В одном ряду — не больше {MAX_BUTTONS_PER_ROW} кнопок."
        rows.append(row)
    if len(rows) > MAX_BUTTON_ROWS:
        return [], f"Не больше {MAX_BUTTON_ROWS} рядов кнопок."
    return rows, ""


def sniff_image(data: bytes) -> str:
    """Тип картинки по сигнатуре (расширению и content-type не верим). '' — не подходит."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return ""


def build_markup(lang: str, kb_kind: str, buttons: List[List[Tuple[str, str]]]) -> Optional[InlineKeyboardMarkup]:
    rows: List[List[InlineKeyboardButton]] = []
    if kb_kind:
        from ui.keyboards import nudge_kb
        rows.extend(nudge_kb(lang, kb_kind).inline_keyboard)
    from i18n import tr
    for row in buttons or []:
        line: List[InlineKeyboardButton] = []
        for t, u in row:
            if u.startswith("cb:") and u[3:] in BOT_BUTTONS:
                cb, default = BOT_BUTTONS[u[3:]]
                line.append(InlineKeyboardButton(text=t or tr(lang, default), callback_data=cb))
            else:
                line.append(InlineKeyboardButton(text=t, url=u))
        rows.append(line)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _send(bot, uid: int, text: str, markup, silent: bool, photo: Any = None) -> Tuple[str, str, str]:
    """-> ('ok'|'blocked'|'fail', причина, file_id_картинки). FloodWait пережидаем.
    Картинка уходит один раз файлом, дальше — по file_id (быстро и без лишней нагрузки на Telegram)."""
    last = ""
    for _ in range(3):
        try:
            if photo is not None:
                caption_ok = len(text) <= 1024
                msg = await bot.send_photo(uid, photo, caption=text if caption_ok else None, parse_mode="HTML",
                                           reply_markup=markup if caption_ok else None, disable_notification=silent)
                fid = msg.photo[-1].file_id if getattr(msg, "photo", None) else ""
                if not caption_ok:  # длинный текст не влезает в подпись — отдельным сообщением
                    await bot.send_message(uid, text, parse_mode="HTML", reply_markup=markup, disable_notification=silent,
                                           link_preview_options=LinkPreviewOptions(is_disabled=True))
                return "ok", "", fid
            await bot.send_message(uid, text, parse_mode="HTML", reply_markup=markup, disable_notification=silent,
                                   link_preview_options=LinkPreviewOptions(is_disabled=True))
            return "ok", "", ""
        except TelegramRetryAfter as exc:
            await asyncio.sleep(int(getattr(exc, "retry_after", 3)) + 1)
        except Exception as exc:  # noqa: BLE001
            last = str(exc)
            low = last.lower()
            return ("blocked" if any(h in low for h in _BLOCKED_HINTS) else "fail"), last[:160], ""
    return "fail", last or "flood-wait", ""


async def send_test(bot, admin_tg_id: int, text: str, kb_kind: str, buttons, silent: bool,
                    image: Optional[bytes] = None, image_name: str = "image.jpg") -> Tuple[bool, str]:
    from i18n import get_lang
    html = to_html_simple(text)
    photo = BufferedInputFile(image, filename=image_name) if image else None
    status, why, _fid = await _send(bot, admin_tg_id, "🧪 <b>Тест рассылки</b>\n\n" + html,
                                    build_markup(get_lang(admin_tg_id), kb_kind, buttons), silent, photo)
    return status == "ok", why


def create_job(created_by: str, text: str, audience: str, kb_kind: str, buttons, silent: bool,
               scheduled_ts: int = 0, image: Optional[bytes] = None, image_name: str = "image.jpg") -> Job:
    job = Job(id=secrets.token_hex(4), created_by=created_by, text=text, audience=audience, kb_kind=kb_kind,
              buttons=list(buttons or []), image=image, image_name=image_name, silent=silent,
              scheduled_ts=scheduled_ts, status="scheduled" if scheduled_ts else "queued")
    JOBS[job.id] = job
    return job


def start_job(bot, job: Job) -> None:
    job.task = asyncio.create_task(_execute_survey(bot, job) if job.kind == "survey" else _execute(bot, job))


def create_survey_job(created_by: str) -> Job:
    job = Job(id=secrets.token_hex(4), created_by=created_by, text="Опрос «Откуда вы узнали о боте?» (кнопки, 6 языков)",
              audience="survey", kind="survey", silent=True)
    JOBS[job.id] = job
    return job


async def _execute_survey(bot, job: Job) -> None:
    """Рассылка опроса всем, кто ещё не ответил: текст и кнопки — на языке пользователя."""
    from core import onboarding as ob
    from core.logging_channel import log_event
    from i18n import get_lang
    try:
        users = audience_ids("survey")
        job.total, job.status, job.started_ts = len(users), "running", int(time.time())
        _remember(job)
        for u in users:
            if job.stop:
                break
            lg = get_lang(u)
            job.langs[lg] = job.langs.get(lg, 0) + 1
            try:
                await bot.send_message(u, ob.SURVEY_TEXT.get(lg, ob.SURVEY_TEXT["ru"]), parse_mode="HTML",
                                       reply_markup=ob.survey_kb(lg), disable_notification=True)
                job.ok += 1
            except TelegramRetryAfter as exc:
                await asyncio.sleep(int(getattr(exc, "retry_after", 3)) + 1)
                job.fail += 1
            except Exception as exc:  # noqa: BLE001
                low = str(exc).lower()
                if any(h in low for h in _BLOCKED_HINTS):
                    job.blocked += 1
                else:
                    job.fail += 1
                    if len(job.errors) < 30:
                        job.errors.append(f"{u}: {str(exc)[:120]}")
            job.done += 1
            if job.done % 20 == 0:
                _remember(job)
            await asyncio.sleep(BROADCAST_DELAY_SEC)
        job.status = "stopped" if job.stop else "done"
    except Exception as exc:  # noqa: BLE001
        log.exception("survey broadcast failed")
        job.status = "failed"
        job.errors.append(f"{type(exc).__name__}: {exc}"[:200])
    finally:
        job.finished_ts = int(time.time())
        _remember(job)
        with contextlib.suppress(Exception):
            await log_event(bot, "broadcast", ["📣 Категория: <b>Опрос «Откуда узнали»</b>",
                                                f"✅ Доставлено: <b>{job.ok}/{job.total}</b> · 🚫 заблокировали: <b>{job.blocked}</b>",
                                                f"🆔 Рассылка: <code>{job.id}</code>"])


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
        photo: Any = BufferedInputFile(job.image, filename=job.image_name) if job.image else None
        for u in users:
            if job.stop:
                break
            lang = get_lang(u)
            res, why, fid = await _send(bot, u, variants.get(lang, variants.get(DEFAULT_LANG, html)),
                                        build_markup(lang, job.kb_kind, job.buttons), job.silent, photo)
            if fid:
                photo = fid  # дальше шлём по file_id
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
        job.had_image = bool(job.image)
        job.image = None  # память освобождаем: в истории картинка не хранится
        _remember(job)
        with contextlib.suppress(Exception):
            await log_event(bot, "broadcast", [
                "📣 Категория: <b>Рассылка из панели</b>",
                {"done": "🏁 Завершена", "stopped": "⛔ Остановлена", "failed": "💥 Сбой"}.get(job.status, job.status),
                f"✅ Доставлено: <b>{job.ok}/{job.total}</b> · 🚫 заблокировали: <b>{job.blocked}</b> · ⚠️ ошибки: <b>{job.fail}</b>",
                f"🆔 Рассылка: <code>{job.id}</code>"])


# ---------------------------------------------------------------- свои шаблоны
MAX_TEMPLATES = 40


def list_templates() -> List[Dict[str, Any]]:
    return list(store.data.get("broadcast_templates", []) or [])


def save_template(name: str, text: str, buttons_raw: str) -> bool:
    """Сохраняет (или перезаписывает по названию) шаблон: текст + строки с кнопками."""
    name = " ".join((name or "").split())[:40]
    if not name or not text.strip():
        return False
    tpls = store.data.setdefault("broadcast_templates", [])
    tpls[:] = [t for t in tpls if t.get("name") != name]
    tpls.insert(0, {"name": name, "text": text[:MAX_TEXT], "buttons": (buttons_raw or "")[:2000], "ts": int(time.time())})
    del tpls[MAX_TEMPLATES:]
    store._mark_dirty()
    return True


def delete_template(name: str) -> bool:
    tpls = store.data.setdefault("broadcast_templates", [])
    before = len(tpls)
    tpls[:] = [t for t in tpls if t.get("name") != name]
    store._mark_dirty()
    return len(tpls) != before
