"""
Персистентное хранилище данных бота через PostgreSQL (asyncpg).
При первом запуске автоматически создаёт таблицы.
Если рядом лежит data.json — мигрирует данные из него один раз.

Публичный интерфейс максимально совместим со старым JSON-хранилищем,
чтобы минимально менять остальной код.
"""
import asyncio
import json
import time
from typing import Optional, Dict, Any, List, Tuple

import asyncpg

from core.config import DATABASE_URL, DATA_FILE, HISTORY_MAX_PER_USER, log

# Если DATABASE_URL не задан, fallback на JSON-файл (для локальной разработки)
_USE_DB = bool(DATABASE_URL)

# =================== DDL ===================
_DDL = """
CREATE TABLE IF NOT EXISTS bot_kv (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL
);
"""

# =================== POOL ===================
_pool: Optional[asyncpg.Pool] = None


async def init_db() -> None:
    """Вызывается один раз при старте бота."""
    global _pool
    if not _USE_DB:
        log.warning("DATABASE_URL не задан, используется data.json (fallback)")
        return
    _pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5, command_timeout=120)
    async with _pool.acquire() as conn:
        await conn.execute(_DDL)
    log.info("DB: подключено к PostgreSQL")
    await _maybe_migrate()


async def close_db() -> None:
    global _pool
    if _pool:
        await _pool.close()
        _pool = None


# =================== LOW-LEVEL KV ===================
async def _db_get(key: str) -> Any:
    async with _pool.acquire() as conn:
        row = await conn.fetchrow("SELECT value FROM bot_kv WHERE key=$1", key)
        return json.loads(row["value"]) if row else None


async def _db_set(key: str, value: Any, blob: Optional[str] = None) -> None:
    v = blob if blob is not None else json.dumps(value, ensure_ascii=False)
    async with _pool.acquire() as conn:
        await conn.execute(
            "INSERT INTO bot_kv(key,value) VALUES($1,$2::jsonb) "
            "ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value",
            key, v
        )


async def _db_get_all() -> Dict[str, Any]:
    """Загружает ВСЁ содержимое таблицы в словарь."""
    async with _pool.acquire() as conn:
        rows = await conn.fetch("SELECT key, value FROM bot_kv")
        return {r["key"]: json.loads(r["value"]) for r in rows}


# =================== MIGRATION ===================
async def _maybe_migrate() -> None:
    """Одноразовый перенос data.json в ПУСТУЮ базу.

    Если в bot_kv уже есть хоть одна строка — ничего не трогаем, чтобы не
    затереть живые данные PostgreSQL старым JSON-файлом. Файл читается только
    при самом первом запуске с пустой базой.
    """
    try:
        async with _pool.acquire() as conn:
            count = await conn.fetchval("SELECT count(*) FROM bot_kv")
    except Exception as e:
        log.error("DB: не удалось проверить наличие данных: %s", e)
        return
    if count:
        return
    if not DATA_FILE.exists():
        log.info("DB: пустая база, data.json нет — начинаем с чистых данных")
        return
    try:
        raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        log.error("DB: data.json не прочитан (%s) — старт с чистой базы", e)
        return
    if not isinstance(raw, dict) or not raw:
        return
    migrated = 0
    for key, value in raw.items():
        if str(key).startswith("__"):
            continue
        try:
            await _db_set(key, value)
            migrated += 1
        except Exception as e:
            log.error("DB: миграция ключа %s не удалась: %s", key, e)
    log.info("DB: перенесено %d разделов из data.json", migrated)


# =================== STORAGE CLASS ===================
def _atomic_write(path, payload: str) -> None:
    import os
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(payload)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


class Storage:
    """
    Синхронная обёртка поверх asyncpg-пула.
    Данные кешируются в памяти; грязный флаг → периодический flush.
    """

    SAVE_MIN_INTERVAL_SEC = 0.6

    def __init__(self):
        self.data: Dict[str, Any] = self._default_data()
        self._dirty = False
        self._last_save_ts = 0.0
        self._users_set: set = set()
        self._loaded = False  # станет True после async load

    # ---------- defaults ----------
    def _default_data(self) -> Dict[str, Any]:
        return {
            "users": [],
            "downloads": 0,  # legacy counter, kept for migration compatibility
            "bans": {},
            "users_map": {},
            "log_seq_map": {},
            "first_seen": {},
            "last_seen": {},
            "admins_extra": [],  # дополнительные админы (кроме ADMINS из config)
            "users_info": {},    # актуальные данные профиля: {uid: {username, first_name, last_name}}
            "stats": {
                "d": {}, "n": {}, "m": {}, "y": {},
                "all": {
                    "users_new": 0,
                    "downloads": {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0},
                    "errors": {"total": 0, "by_stage": {}, "by_type": {}},
                    "bans_total": 0,
                    "stars_total": 0,
                },
            },
            "user_stats": {"downloads": {}, "stars": {}},
            "user_stats_period": {"d": {}, "n": {}, "m": {}, "y": {}},
            "download_counters": {},  # uid_str -> общее кол-во скачиваний (для периодических напоминаний)
            "inline_cache": {},  # url_hash -> {"file_id","kind","ts"} — кэш для inline-режима
            "maintenance": {"enabled": False, "text": ""},  # технический режим (/tex)
            "user_lang": {},  # uid_str -> "ru" | "en" | "uk" (язык интерфейса бота)
            "history": {},  # uid_str -> [{"ts","k","s","n","u","t"}, ...] — последние скачивания (для /history)
            # Веб-панель: аккаунты администраторов (логин/пароль/права).
            # Пароли хранятся только как pbkdf2-хэш + соль, никогда в открытом виде.
            "web_admins": {},
            "web_audit": [],  # последние действия в веб-панели (кто, что, когда)
            "bot_admin_profiles": {},  # uid -> роль/права/связанный веб-логин
            "system_events": [],  # системный журнал для панели
            "runtime_settings": {},  # проверяемые переопределения настроек из админ-панели
        }

    # ---------- async load ----------
    async def load_from_db(self) -> None:
        if not _USE_DB:
            # fallback: JSON
            if DATA_FILE.exists():
                try:
                    raw = json.loads(DATA_FILE.read_text(encoding="utf-8"))
                    self._apply_raw(raw)
                except Exception as e:
                    log.error("Storage: load JSON error: %s", e)
        else:
            rows = await _db_get_all()
            merged: Dict[str, Any] = {}
            for k, v in rows.items():
                if not k.startswith("__"):
                    merged[k] = v
            if merged:
                self._apply_raw(merged)
        self._users_set = set(int(x) for x in self.data.get("users", []) if str(x).isdigit())
        self._loaded = True
        fixed = self.merge_legacy_sources()
        if fixed:
            log.info("Storage: объединил %d «служебных» источников со статистикой платформ", fixed)
        log.info("Storage: загружено %d пользователей", len(self._users_set))

    def merge_legacy_sources(self) -> int:
        """
        Одноразовая «починка» старых данных: счётчики вида «tiktok_ytdlp_fallback» / «instagram-mirror» вливаются в
        настоящие платформы (tiktok / instagram) во ВСЕХ by_source (общая, по периодам, по пользователям).
        Безопасно запускать сколько угодно раз. Возвращает, сколько ключей переименовано.
        """
        from core.helpers import normalize_source
        changed = 0

        def walk(o: Any) -> None:
            nonlocal changed
            if isinstance(o, dict):
                bs = o.get("by_source")
                if isinstance(bs, dict):
                    fixed: Dict[str, int] = {}
                    for k, v in bs.items():
                        nk = normalize_source(k)
                        if nk != k:
                            changed += 1
                        fixed[nk] = fixed.get(nk, 0) + (int(v) if isinstance(v, (int, float)) else 0)
                    if fixed != bs:
                        o["by_source"] = fixed
                for v in list(o.values()):
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(self.data.get("stats", {}))
        walk(self.data.get("user_stats", {}))
        walk(self.data.get("user_stats_period", {}))
        if changed:
            self._mark_dirty()
        return changed

    def _apply_raw(self, d: Dict[str, Any]) -> None:
        base = self._default_data()
        # Merge ALL keys from loaded data (not just known ones), so nothing is lost
        base.update(d)
        # ensure nested structure integrity
        base.setdefault("stats", {})
        for p in ("d", "n", "m", "y"):
            base["stats"].setdefault(p, {})
        base["stats"].setdefault("all", self._default_data()["stats"]["all"])
        base.setdefault("user_stats", {})
        base["user_stats"].setdefault("downloads", {})
        base["user_stats"].setdefault("stars", {})
        base.setdefault("user_stats_period", {})
        for p in ("d", "n", "m", "y"):
            base["user_stats_period"].setdefault(p, {})
        self.data = base

    # ---------- save ----------
    def _mark_dirty(self) -> None:
        self._dirty = True

    def save(self, force: bool = False) -> None:
        """Синхронная заглушка — реальный flush делает save_async."""
        self._dirty = True

    async def save_async(self, force: bool = False) -> None:
        if not self._dirty and not force:
            return
        now = time.time()
        if not force and (now - self._last_save_ts) < self.SAVE_MIN_INTERVAL_SEC:
            return
        await self._flush()

    async def _flush(self) -> None:
        if not self._dirty:
            return
        try:
            self.data["users"] = sorted(self._users_set)
            if _USE_DB:
                # Пишем только изменившиеся ключи (сравниваем хэш) и не даём одному тяжёлому ключу
                # заблокировать остальные: ошибки собираем и сообщаем с именем ключа и размером.
                import hashlib
                failed: List[str] = []
                for key, value in list(self.data.items()):
                    blob = json.dumps(value, ensure_ascii=False)
                    digest = hashlib.md5(blob.encode("utf-8")).hexdigest()
                    if self._db_digest.get(key) == digest:
                        continue
                    try:
                        await _db_set(key, value, blob)
                        self._db_digest[key] = digest
                    except Exception as exc:  # noqa: BLE001
                        failed.append(f"{key} ({len(blob) // 1024} КБ): {type(exc).__name__} {exc}".strip())
                if failed:
                    raise RuntimeError("не записаны ключи: " + "; ".join(failed))
            else:
                # Сериализация — в цикле событий (быстро, данные не меняются под рукой), а запись на диск —
                # в потоке и атомарно (tmp + replace): бот не «замирает» на сохранении и файл не бьётся при сбое.
                payload = json.dumps(self.data, ensure_ascii=False, separators=(",", ":"))
                await asyncio.to_thread(_atomic_write, DATA_FILE, payload)
            self._dirty = False
            self._last_save_ts = time.time()
        except Exception as e:
            log.error("Storage flush error: %s: %s", type(e).__name__, e or "без текста (вероятно, таймаут записи)", exc_info=True)

    async def save_unthrottled(self) -> None:
        await self._flush()

    # ---------- inline mode cache ----------
    def get_inline_cache(self, key: str) -> Optional[Dict[str, Any]]:
        """Кэш file_id для inline-режима (по хэшу нормализованной ссылки) — чтобы не качать повторно."""
        rec = self.data.get("inline_cache", {}).get(key)
        return dict(rec) if rec else None

    def set_inline_cache(self, key: str, file_id: str, kind: str = "video", ids: Optional[List[str]] = None) -> None:
        """ids — список file_id для постов из нескольких файлов (фото-слайдшоу в inline)."""
        cache = self.data.setdefault("inline_cache", {})
        rec: Dict[str, Any] = {"file_id": file_id, "kind": kind, "ts": int(time.time())}
        if ids:
            rec["ids"] = list(ids)
        cache[key] = rec
        # Не даём кэшу расти бесконечно — грубое ограничение размера
        if len(cache) > 5000:
            oldest = sorted(cache.items(), key=lambda kv: kv[1].get("ts", 0))[:1000]
            for k, _ in oldest:
                cache.pop(k, None)
        self._mark_dirty()

    def bump_download_counter(self, uid: int) -> int:
        """Общий счётчик скачиваний пользователя (любой тип/источник) — для периодических напоминаний."""
        dc = self.data.setdefault("download_counters", {})
        dc[str(uid)] = int(dc.get(str(uid), 0)) + 1
        self._mark_dirty()
        return dc[str(uid)]

    def get_users_count(self) -> int:
        """
        Актуальное количество пользователей ПРЯМО СЕЙЧАС — из живого набора
        в памяти, а не из data["users"], который синхронизируется с ним только
        во время сохранения (раз в AUTO_SAVE_INTERVAL_SEC). Использовать это,
        а не len(store.data.get("users", [])), везде где важна точность.
        """
        return len(self._users_set)

    def get_all_user_ids(self) -> List[int]:
        """Актуальный список всех зарегистрированных uid (см. get_users_count)."""
        return sorted(self._users_set)

    def user_exists(self, uid: int) -> bool:
        """Писал ли пользователь боту хотя бы раз (/start и т.п.). В отличие
        от get_user_label (которая всегда возвращает непустую строку — с
        фолбэком на str(uid) для неизвестных uid), это настоящая проверка
        регистрации — используется, например, при вводе получателя подарка."""
        return int(uid) in self._users_set

    # ---------- users ----------
    def set_user_label(self, uid: int, label: str) -> None:
        self.data.setdefault("users_map", {})
        self.data["users_map"][str(uid)] = str(label)
        self._mark_dirty()

    def get_user_label(self, uid: int) -> str:
        return str(self.data.get("users_map", {}).get(str(uid), f"{uid}"))

    # ---------- stats helpers ----------
    def _ensure_bucket(self, mode: str, key: str) -> Dict[str, Any]:
        from core.helpers import _empty_period_bucket
        stats = self.data.setdefault("stats", {})
        if mode == "all":
            return stats.setdefault("all", {})
        mp = stats.setdefault(mode, {})
        if key not in mp or not isinstance(mp.get(key), dict):
            mp[key] = _empty_period_bucket()
        return mp[key]

    def _touch_seen(self, uid: int) -> None:
        now_ts = int(time.time())
        self.data.setdefault("last_seen", {})
        self.data["last_seen"][str(uid)] = now_ts
        self.data.setdefault("first_seen", {})
        if str(uid) not in self.data["first_seen"]:
            self.data["first_seen"][str(uid)] = now_ts
        self._mark_dirty()

    def _user_period_rec(self, uid: int, mode: str, key: str) -> Dict[str, Any]:
        mp = self.data.setdefault("user_stats_period", {}).setdefault(mode, {})
        rec = mp.setdefault(str(uid), {})
        return rec.setdefault(
            key,
            {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0, "stars": 0},
        )

    def register(self, uid: int) -> bool:
        from core.helpers import msk_now, period_keys
        is_new = uid not in self._users_set
        if is_new:
            self._users_set.add(uid)
            now_dt = msk_now()
            now_ts = int(time.time())
            self.data.setdefault("first_seen", {})[str(uid)] = now_ts
            self.data.setdefault("last_seen", {})[str(uid)] = now_ts
            keys = period_keys(now_dt)
            for mode, key in keys.items():
                b = self._ensure_bucket(mode, key)
                b["users_new"] = int(b.get("users_new", 0)) + 1
            self.data["stats"]["all"]["users_new"] = int(self.data["stats"]["all"].get("users_new", 0)) + 1
            self._mark_dirty()
            return True
        self._touch_seen(uid)
        return False

    # ---------- история скачиваний (/history) ----------
    def _add_history(self, uid: int, kind: str, source: str, items: int, url: str = "", title: str = "") -> None:
        """Короткая запись о скачивании; хранится не больше HISTORY_MAX_PER_USER последних на человека."""
        try:
            hist = self.data.setdefault("history", {}).setdefault(str(uid), [])
            hist.append({
                "ts": int(time.time()),
                "k": kind,
                "s": source,
                "n": int(items),
                "u": (url or "")[:300],
                "t": " ".join((title or "").split())[:100],
            })
            cap = max(1, int(HISTORY_MAX_PER_USER))
            if len(hist) > cap:
                del hist[: len(hist) - cap]
        except Exception as e:  # история — вспомогательная, не должна ронять скачивание
            log.warning("Storage: history add error: %s", e)

    def get_history(self, uid: int) -> List[Dict[str, Any]]:
        return list(self.data.get("history", {}).get(str(uid), []))

    def inc_download(self, uid: int, kind: str, items: int = 1, source: str = "tiktok",
                     url: str = "", title: str = "") -> None:
        from core.helpers import msk_now, period_keys, normalize_source
        source = normalize_source(source)
        now_dt = msk_now()
        keys = period_keys(now_dt)
        items = int(max(0, items))
        if kind == "video":
            items = max(1, items)

        def apply_bucket(b: Dict[str, Any]) -> None:
            d = b.setdefault("downloads", {})
            if kind == "video":
                d["video_ops"] = int(d.get("video_ops", 0)) + 1
                d["video_sent"] = int(d.get("video_sent", 0)) + items
            else:
                d["photo_ops"] = int(d.get("photo_ops", 0)) + 1
                d["photos_sent"] = int(d.get("photos_sent", 0)) + items
            by_source = d.setdefault("by_source", {})
            by_source[source] = int(by_source.get(source, 0)) + 1

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("downloads", {})
        rec = us.setdefault(str(uid), {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0})
        if kind == "video":
            rec["video_ops"] = int(rec.get("video_ops", 0)) + 1
            rec["video_sent"] = int(rec.get("video_sent", 0)) + items
        else:
            rec["photo_ops"] = int(rec.get("photo_ops", 0)) + 1
            rec["photos_sent"] = int(rec.get("photos_sent", 0)) + items
        rec_by_source = rec.setdefault("by_source", {})
        rec_by_source[source] = int(rec_by_source.get(source, 0)) + 1

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            if kind == "video":
                bucket["video_ops"] = int(bucket.get("video_ops", 0)) + 1
                bucket["video_sent"] = int(bucket.get("video_sent", 0)) + items
            else:
                bucket["photo_ops"] = int(bucket.get("photo_ops", 0)) + 1
                bucket["photos_sent"] = int(bucket.get("photos_sent", 0)) + items
            bucket_by_source = bucket.setdefault("by_source", {})
            bucket_by_source[source] = int(bucket_by_source.get(source, 0)) + 1

        self._add_history(uid, kind, source, items, url, title)
        self._touch_seen(uid)
        self._mark_dirty()

    def inc_description(self, uid: int, items: int = 1) -> None:
        """Учёт скачанных описаний (кнопка «📝 Описание»)."""
        from core.helpers import msk_now, period_keys
        now_dt = msk_now()
        keys = period_keys(now_dt)
        items = int(max(0, items))
        if items <= 0:
            return

        def apply_bucket(b: Dict[str, Any]) -> None:
            d = b.setdefault("downloads", {})
            d["desc_sent"] = int(d.get("desc_sent", 0)) + items

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("downloads", {})
        rec = us.setdefault(str(uid), {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0})
        rec["desc_sent"] = int(rec.get("desc_sent", 0)) + items

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["desc_sent"] = int(bucket.get("desc_sent", 0)) + items

        self._mark_dirty()

    def inc_error(self, stage: str, err: Exception) -> None:
        from core.helpers import msk_now, period_keys
        now_dt = msk_now()
        keys = period_keys(now_dt)
        etype = err.__class__.__name__
        stage = (stage or "unknown").strip().lower()

        def apply_bucket(b: Dict[str, Any]) -> None:
            e = b.setdefault("errors", {})
            e["total"] = int(e.get("total", 0)) + 1
            e.setdefault("by_stage", {})[stage] = int(e["by_stage"].get(stage, 0)) + 1
            e.setdefault("by_type", {})[etype] = int(e["by_type"].get(etype, 0)) + 1

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])
        self._mark_dirty()

    def inc_ban(self) -> None:
        from core.helpers import msk_now, period_keys
        now_dt = msk_now()
        keys = period_keys(now_dt)

        def apply_bucket(b: Dict[str, Any]) -> None:
            b["bans_total"] = int(b.get("bans_total", 0)) + 1

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])
        self._mark_dirty()

    def add_stars(self, uid: int, stars: int) -> None:
        """Начисляет донат звёздами (обычная оплата Stars в боте)."""
        from core.helpers import msk_now, period_keys
        stars = int(max(0, stars))
        if stars <= 0:
            return
        now_dt = msk_now()
        keys = period_keys(now_dt)

        def apply_bucket(b: Dict[str, Any]) -> None:
            b["stars_total"] = int(b.get("stars_total", 0)) + stars

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("stars", {})
        us[str(uid)] = int(us.get(str(uid), 0)) + stars

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["stars"] = int(bucket.get("stars", 0)) + stars

        self._mark_dirty()

    def add_money(self, uid: int, rub: int) -> None:
        """Начисляет донат в рублях (крипто/DonationAlerts)."""
        from core.helpers import msk_now, period_keys
        rub = int(max(0, rub))
        if rub <= 0:
            return
        now_dt = msk_now()
        keys = period_keys(now_dt)

        def apply_bucket(b: Dict[str, Any]) -> None:
            b["money_total"] = int(b.get("money_total", 0)) + rub

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("money", {})
        us[str(uid)] = int(us.get(str(uid), 0)) + rub

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["money"] = int(bucket.get("money", 0)) + rub

        self._mark_dirty()

    def get_user_stars(self, uid: int) -> int:
        return int(self.data.get("user_stats", {}).get("stars", {}).get(str(uid), 0))

    def get_user_money(self, uid: int) -> int:
        return int(self.data.get("user_stats", {}).get("money", {}).get(str(uid), 0))

    def set_user_stars(self, uid: int, value: int) -> int:
        """Ручная (админская) правка суммы доната звёздами: УСТАНАВЛИВАЕТ
        абсолютное значение (не добавляет). Разница (дельта) применяется к
        общей статистике /stats."""
        value = int(max(0, value))
        old = self.get_user_stars(uid)
        delta = value - old
        if delta == 0:
            return value

        from core.helpers import msk_now, period_keys
        now_dt = msk_now()
        keys = period_keys(now_dt)

        def apply_bucket(b: Dict[str, Any]) -> None:
            b["stars_total"] = max(0, int(b.get("stars_total", 0)) + delta)

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("stars", {})
        us[str(uid)] = value

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["stars"] = max(0, int(bucket.get("stars", 0)) + delta)

        self._mark_dirty()
        return value

    def set_user_money(self, uid: int, value: int) -> int:
        """Ручная (админская) правка суммы доната в рублях: УСТАНАВЛИВАЕТ
        абсолютное значение (не добавляет). Разница (дельта) применяется к
        общей статистике /stats."""
        value = int(max(0, value))
        old = self.get_user_money(uid)
        delta = value - old
        if delta == 0:
            return value

        from core.helpers import msk_now, period_keys
        now_dt = msk_now()
        keys = period_keys(now_dt)

        def apply_bucket(b: Dict[str, Any]) -> None:
            b["money_total"] = max(0, int(b.get("money_total", 0)) + delta)

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("money", {})
        us[str(uid)] = value

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["money"] = max(0, int(bucket.get("money", 0)) + delta)

        self._mark_dirty()
        return value

    def inc_audio(self, uid: int, items: int = 1, url: str = "", source: str = "") -> None:
        from core.helpers import msk_now, period_keys, normalize_source
        source = normalize_source(source) if source else source
        now_dt = msk_now()
        keys = period_keys(now_dt)
        items = int(max(0, items))
        if items <= 0:
            return

        def apply_bucket(b: Dict[str, Any]) -> None:
            d = b.setdefault("downloads", {})
            d["audio_sent"] = int(d.get("audio_sent", 0)) + items

        for mode, key in keys.items():
            apply_bucket(self._ensure_bucket(mode, key))
        apply_bucket(self.data["stats"]["all"])

        us = self.data.setdefault("user_stats", {}).setdefault("downloads", {})
        rec = us.setdefault(str(uid), {"video_ops": 0, "photo_ops": 0, "video_sent": 0, "photos_sent": 0, "audio_sent": 0})
        rec["audio_sent"] = int(rec.get("audio_sent", 0)) + items

        for mode, key in keys.items():
            bucket = self._user_period_rec(uid, mode, key)
            bucket["audio_sent"] = int(bucket.get("audio_sent", 0)) + items

        self._add_history(uid, "audio", source, items, url)
        self._touch_seen(uid)
        self._mark_dirty()

    # ---------- bans ----------
    def _cleanup_expired_bans(self) -> None:
        bans = self.data.get("bans", {})
        now = int(time.time())
        dead = [k for k, v in bans.items() if int(v.get("until", 0)) <= now]
        if dead:
            for k in dead:
                bans.pop(k, None)
            self._mark_dirty()

    # ---------- технический режим (/tex) ----------
    def is_maintenance(self) -> bool:
        return bool((self.data.get("maintenance") or {}).get("enabled"))

    def get_maintenance_text(self) -> str:
        return str((self.data.get("maintenance") or {}).get("text") or "🛠 Ведутся технические работы. Возвращайтесь чуть позже!")

    def set_maintenance(self, enabled: bool, text: str = "") -> None:
        m = self.data.setdefault("maintenance", {})
        m["enabled"] = bool(enabled)
        if text:
            m["text"] = text
        self._mark_dirty()

    def get_runtime_settings(self) -> Dict[str, Any]:
        settings = self.data.get("runtime_settings", {})
        return dict(settings) if isinstance(settings, dict) else {}

    def set_runtime_settings(self, updates: Dict[str, Any]) -> None:
        settings = self.data.setdefault("runtime_settings", {})
        if not isinstance(settings, dict):
            settings = {}
            self.data["runtime_settings"] = settings
        settings.update(updates)
        self._mark_dirty()

    # ---------------------------------------------------------------- Premium
    def premium_until(self, uid: int) -> int:
        """Unix-время окончания Premium (0 — нет)."""
        return int(self.data.get("premium", {}).get(str(uid), 0) or 0)

    def is_premium(self, uid: int) -> bool:
        return self.premium_until(uid) > int(time.time())

    def grant_premium(self, uid: int, days: int) -> int:
        """Продлевает Premium на days дней (если уже активен — добавляет к оставшемуся). Возвращает новую дату окончания."""
        now = int(time.time())
        base = max(now, self.premium_until(uid))
        until = base + int(days) * 86400
        self.data.setdefault("premium", {})[str(uid)] = until
        self._mark_dirty()
        return until

    def revoke_premium(self, uid: int) -> bool:
        existed = str(uid) in self.data.get("premium", {})
        if existed:
            self.data["premium"].pop(str(uid), None)
            self._mark_dirty()
        return existed

    def premium_active_ids(self) -> List[int]:
        now = int(time.time())
        return [int(u) for u, t in self.data.get("premium", {}).items() if int(t or 0) > now]

    def get_ban(self, uid: int) -> Optional[Dict[str, Any]]:
        self._cleanup_expired_bans()
        return self.data.get("bans", {}).get(str(uid))

    def set_ban(self, uid: int, until: int, reason: str, by: int) -> None:
        self.data.setdefault("bans", {})[str(uid)] = {"until": int(until), "reason": str(reason), "by": int(by)}
        self._mark_dirty()

    def unban(self, uid: int) -> bool:
        self._cleanup_expired_bans()
        bans = self.data.get("bans", {})
        existed = str(uid) in bans
        if existed:
            bans.pop(str(uid), None)
            self._mark_dirty()
        return existed

    def list_bans(self) -> List[Tuple[int, int, str, int]]:
        self._cleanup_expired_bans()
        out: List[Tuple[int, int, str, int]] = []
        for uid_str, rec in self.data.get("bans", {}).items():
            try:
                out.append((int(uid_str), int(rec.get("until", 0)), str(rec.get("reason", "")), int(rec.get("by", 0))))
            except Exception:
                continue
        out.sort(key=lambda x: x[1])
        return out

    # ---------- admins ----------
    def get_extra_admins(self) -> list:
        return list(self.data.get("admins_extra", []))

    def add_extra_admin(self, uid: int) -> bool:
        lst = self.data.setdefault("admins_extra", [])
        if uid in lst:
            return False
        lst.append(uid)
        self._mark_dirty()
        return True

    def del_extra_admin(self, uid: int) -> bool:
        lst = self.data.get("admins_extra", [])
        if uid not in lst:
            return False
        lst.remove(uid)
        self._mark_dirty()
        return True

    # ---------- единые профили администраторов (бот + веб-панель) ----------
    def get_bot_admin_profile(self, uid: int) -> Dict[str, Any]:
        profiles = self.data.setdefault("bot_admin_profiles", {})
        rec = profiles.get(str(int(uid)))
        return dict(rec) if isinstance(rec, dict) else {}

    def set_bot_admin_profile(self, uid: int, profile: Dict[str, Any]) -> None:
        profiles = self.data.setdefault("bot_admin_profiles", {})
        profiles[str(int(uid))] = dict(profile)
        self._mark_dirty()

    def del_bot_admin_profile(self, uid: int) -> None:
        profiles = self.data.setdefault("bot_admin_profiles", {})
        profiles.pop(str(int(uid)), None)
        self._mark_dirty()

    # ---------- web-админы (панель) ----------
    def get_web_admin(self, username: str) -> Optional[Dict[str, Any]]:
        rec = self.data.get("web_admins", {}).get(str(username).lower())
        return dict(rec) if isinstance(rec, dict) else None

    def list_web_admins(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        try:
            from core.config import ADMINS
        except Exception:
            ADMINS = set()
        unified_ids = set(int(x) for x in ADMINS)
        unified_ids.update(int(x) for x in self.get_extra_admins())
        for name, rec in (self.data.get("web_admins", {}) or {}).items():
            if isinstance(rec, dict):
                tid = rec.get("telegram_id")
                try:
                    if int(tid or 0) not in unified_ids:
                        continue
                except Exception:
                    continue
                item = {"username": name}
                item.update(rec)
                out.append(item)
        out.sort(key=lambda x: (x.get("role") != "super", x["username"]))
        return out

    def set_web_admin(self, username: str, record: Dict[str, Any]) -> None:
        self.data.setdefault("web_admins", {})[str(username).lower()] = dict(record)
        self._mark_dirty()

    def del_web_admin(self, username: str) -> bool:
        admins = self.data.get("web_admins", {})
        key = str(username).lower()
        if key not in admins:
            return False
        admins.pop(key, None)
        self._mark_dirty()
        return True

    def mark_web_admin_login(self, username: str) -> None:
        rec = self.data.get("web_admins", {}).get(str(username).lower())
        if isinstance(rec, dict):
            rec["last_login"] = int(time.time())
            self._mark_dirty()

    def web_audit_append(self, actor: str, action: str, detail: str = "") -> None:
        log_list = self.data.setdefault("web_audit", [])
        log_list.append({"ts": int(time.time()), "actor": str(actor)[:64], "action": str(action)[:40], "detail": str(detail)[:300]})
        del log_list[:-1000]
        self._mark_dirty()

    def web_audit_list(self, limit: int = 100) -> List[Dict[str, Any]]:
        return list(self.data.get("web_audit", []))[-int(limit):][::-1]

    # Шумные события (каждое скачивание, каждое открытие экрана) вытесняются первыми,
    # чтобы ошибки, платежи и баны жили в журнале дольше, а не пропадали за час.
    _NOISY_EVENTS = frozenset({"videodl", "audiodl", "photodl", "userstats", "help", "donate_open", "gate_ban"})
    SYSTEM_EVENTS_CAP = 4000
    _db_digest: Dict[str, str] = {}   # хэш последнего записанного значения каждого ключа (только режим БД)

    def system_event_append(self, category: str, actor: str, action: str, detail: str = "") -> None:
        events = self.data.setdefault("system_events", [])
        events.append({
            "ts": int(time.time()),
            "category": str(category)[:40],
            "actor": str(actor)[:64],
            "action": str(action)[:60],
            "detail": str(detail)[:(9000 if str(category) == "pyerror" else 3000)],
        })
        cap = self.SYSTEM_EVENTS_CAP
        if len(events) > cap + 200:  # режем пачкой, а не на каждое событие
            excess = len(events) - cap
            keep: List[Dict[str, Any]] = []
            for ev in events:
                if excess > 0 and ev.get("category") in self._NOISY_EVENTS:
                    excess -= 1
                    continue
                keep.append(ev)
            if excess > 0:  # шумных не хватило — режем самые старые
                keep = keep[excess:]
            events[:] = keep
        self._mark_dirty()

    def system_events_list(self, limit: int = 100) -> List[Dict[str, Any]]:
        return list(self.data.get("system_events", []))[-int(limit):][::-1]

    # ---------- полное удаление пользователя ----------
    _KEEP_TOP = frozenset({"stats", "system_events", "web_audit", "broadcast_history", "broadcast_templates",
                           "captcha_stats", "web_admins", "log_seq_map"})

    def delete_user(self, uid: int) -> Dict[str, int]:
        """Стирает ВСЕ данные пользователя (профиль, язык, Premium, баны, историю, опрос, капчу…),
        чтобы он мог зайти как совершенно новый. Общая статистика (агрегаты по дням) не меняется."""
        key = str(int(uid))
        removed: Dict[str, int] = {}

        def purge(obj: Any, path: str, depth: int) -> None:
            if isinstance(obj, dict):
                if key in obj:
                    obj.pop(key, None)
                    removed[path] = removed.get(path, 0) + 1
                if int(uid) in obj:
                    obj.pop(int(uid), None)
                    removed[path] = removed.get(path, 0) + 1
                if depth < 3:
                    for k, v in list(obj.items()):
                        if isinstance(v, (dict, list)):
                            purge(v, f"{path}.{k}" if depth else str(k), depth + 1)
            elif isinstance(obj, list):
                before = len(obj)
                obj[:] = [x for x in obj if not (isinstance(x, (int, str)) and str(x) == key)
                          and not (isinstance(x, dict) and str(x.get("uid", "")) == key)]
                if len(obj) != before:
                    removed[path] = removed.get(path, 0) + before - len(obj)

        for top, value in list(self.data.items()):
            if top in self._KEEP_TOP or top == "users":
                continue
            if isinstance(value, (dict, list)):
                purge(value, top, 0)
        if int(uid) in self._users_set:
            self._users_set.discard(int(uid))
            removed["users"] = 1
        self.data["users"] = sorted(self._users_set)
        # состояния в памяти
        try:
            from core import onboarding as ob
            for d in (ob._PENDING, ob._BLOCKED):
                d.pop(int(uid), None)
            from core import user_label
            user_label._label_cache.pop(int(uid), None)
            from ui.support_state import waiting_support_message
            waiting_support_message.pop(int(uid), None)
        except Exception:
            pass
        self._mark_dirty()
        return removed

    # ---------- log seq ----------
    def next_seq(self, category: str) -> int:
        mp = self.data.setdefault("log_seq_map", {})
        mp[category] = int(mp.get(category, 0)) + 1
        self._mark_dirty()
        return int(mp[category])

    # ---- совместимость: убраны strikes, оставлены заглушки ----
    def strikes_count(self, uid: int, kind: str = "spam") -> int:
        return 0

    def add_strikes(self, uid: int, kind: str, n: int = 1, reason: str = "") -> int:
        return 0

    def del_strikes(self, uid: int, kind: str, n: int = 1) -> int:
        return 0

    def clear_strikes(self, uid: int) -> None:
        pass

    def strikes_list(self, uid: int, kind: str) -> List[Dict[str, Any]]:
        return []

    def strikes_total(self, uid: int) -> int:
        return 0

    def inc_strike(self, kind: str, n: int = 1) -> None:
        pass


store = Storage()
