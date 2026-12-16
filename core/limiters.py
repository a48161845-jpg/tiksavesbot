"""
Рейт-лимиты: флуд сообщений/кнопок, лимит скачиваний, лимит объёма фото.
Плюс глобальный семафор на одновременные скачивания.
"""
import time
import asyncio
from collections import defaultdict, deque
from typing import Dict, Tuple

from core.config import EVENT_WINDOW_SEC, EVENT_MAX, PHOTO_WINDOW_SEC
from core.live_settings import get_live_setting


class Limiters:
    def __init__(self):
        self.events: Dict[int, deque] = defaultdict(deque)
        self.spam_cd_until: Dict[int, float] = {}
        self.spam_cd_striked: Dict[int, bool] = {}
        self.last_warn_ts: Dict[int, float] = {}

        self.dl: Dict[int, deque] = defaultdict(deque)
        self.photo: Dict[int, deque] = defaultdict(deque)
        self._user_dl_locks: Dict[int, asyncio.Lock] = {}

    @staticmethod
    def _mult(uid: int) -> int:
        """Premium-пользователям лимиты увеличены в PREMIUM_LIMIT_MULT раз."""
        from core.storage import store
        try:
            return get_live_setting("premium_limit_mult") if store.is_premium(uid) else 1
        except Exception:
            return 1

    def _cleanup(self, dq: deque, now: float, window: int) -> None:
        while dq and now - dq[0] > window:
            dq.popleft()

    def spam_left(self, uid: int) -> int:
        now = time.time()
        until = self.spam_cd_until.get(uid, 0.0)
        if now >= until:
            self.spam_cd_until.pop(uid, None)
            self.spam_cd_striked.pop(uid, None)
            return 0
        return int(until - now) if until - now >= 1 else 1

    def spam_can_warn(self, uid: int, gap: float = 1.2) -> bool:
        now = time.time()
        last = self.last_warn_ts.get(uid, 0.0)
        if now - last < gap:
            return False
        self.last_warn_ts[uid] = now
        return True

    def spam_hit_or_cd(self, uid: int) -> Tuple[bool, int, bool]:
        now = time.time()
        left = self.spam_left(uid)
        if left > 0:
            return False, left, False

        dq = self.events[uid]
        self._cleanup(dq, now, EVENT_WINDOW_SEC)

        if len(dq) >= EVENT_MAX * self._mult(uid):
            cooldown = get_live_setting("spam_cooldown_sec")
            self.spam_cd_until[uid] = now + cooldown
            self.spam_cd_striked[uid] = False
            return False, cooldown, True

        dq.append(now)
        return True, 0, False

    def spam_should_strike_once(self, uid: int) -> bool:
        if self.spam_cd_until.get(uid, 0.0) <= time.time():
            return False
        if self.spam_cd_striked.get(uid):
            return False
        self.spam_cd_striked[uid] = True
        return True

    def dl_hit(self, uid: int) -> Tuple[bool, int]:
        now = time.time()
        dq = self.dl[uid]
        window = get_live_setting("dl_window_sec")
        max_actions = get_live_setting("dl_max_actions")
        self._cleanup(dq, now, window)
        if len(dq) >= max_actions * self._mult(uid):
            wait = int(max(1, window - (now - dq[0]))) if dq else window
            return False, wait
        dq.append(now)
        return True, 0

    def user_dl_lock(self, uid: int) -> asyncio.Lock:
        """
        Личная очередь на скачивание: даже если лимит (DL_MAX_ACTIONS запросов за DL_WINDOW_SEC сек)
        позволяет прислать несколько ссылок подряд, сами скачивания одного
        пользователя выполняются строго по одному, а не параллельно.
        """
        if len(self._user_dl_locks) > 2000:
            for k in [k for k, v in self._user_dl_locks.items() if not v.locked()]:
                self._user_dl_locks.pop(k, None)
        lock = self._user_dl_locks.get(uid)
        if lock is None:
            lock = asyncio.Lock()
            self._user_dl_locks[uid] = lock
        return lock

    def photo_hit(self, uid: int, count: int) -> Tuple[bool, int]:
        now = time.time()
        dq = self.photo[uid]
        self._cleanup(dq, now, PHOTO_WINDOW_SEC)
        if len(dq) + count > get_live_setting("photo_limit_per_min") * self._mult(uid):
            wait = int(max(1, PHOTO_WINDOW_SEC - (now - dq[0]))) if dq else PHOTO_WINDOW_SEC
            return False, wait
        for _ in range(count):
            dq.append(now)
        return True, 0


lim = Limiters()
download_sem = asyncio.Semaphore(get_live_setting("global_concurrency"))
