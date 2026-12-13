"""
Аутентификация веб-панели: PBKDF2-хэши паролей, сессии в памяти, защита от
подбора. Ничего не пишет пароли в открытом виде — в store попадают только
соль и хэш.
"""
import hashlib
import hmac
import secrets
import time
from typing import Dict, Optional

PBKDF2_ITERATIONS = 200_000
COOKIE_NAME = "tiksaves_panel"
# Под HTTPS cookie получает префикс __Host-: браузер не примет её с чужого поддомена и без Secure.
SECURE_COOKIE_NAME = "__Host-tiksaves_panel"


def cookie_name(secure: bool) -> str:
    return SECURE_COOKIE_NAME if secure else COOKIE_NAME


# Ложный хэш: проверяем пароль даже для несуществующего логина, чтобы по времени ответа
# нельзя было понять, есть ли такой пользователь.
_DUMMY_RECORD = {"salt": "00" * 16, "hash": "00" * 32}


def burn_verify(password: str) -> None:
    try:
        verify_password(_DUMMY_RECORD, password or "x")
    except Exception:
        pass


def hash_password(password: str, salt: Optional[str] = None) -> Dict[str, str]:
    """Возвращает {'salt': hex, 'hash': hex} для сохранения в store."""
    if not isinstance(password, str) or not password:
        raise ValueError("пустой пароль")
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS
    )
    return {"salt": salt, "hash": dk.hex()}


def verify_password(record: Optional[Dict], password: str) -> bool:
    """Постоянное по времени сравнение; False при любой повреждённой записи."""
    if not isinstance(record, dict) or not password:
        return False
    salt, expected = record.get("salt"), record.get("hash")
    if not isinstance(salt, str) or not isinstance(expected, str):
        return False
    try:
        got = hash_password(password, salt)["hash"]
    except Exception:
        return False
    return hmac.compare_digest(got, expected)


class SessionStore:
    """Сессии панели: случайный токен -> {username, exp, ip}. Живут в памяти,
    поэтому рестарт бота разлогинивает админов (это нормально и безопасно)."""

    def __init__(self, idle_ttl_sec: Optional[int] = None) -> None:
        self._data: Dict[str, Dict] = {}
        if idle_ttl_sec is None:
            try:
                from core.config import WEB_IDLE_TTL_SEC
                idle_ttl_sec = WEB_IDLE_TTL_SEC
            except Exception:
                idle_ttl_sec = 0
        self.idle_ttl = int(idle_ttl_sec or 0)
        # Секрет живёт только в памяти процесса — как и сами сессии.
        self._csrf_key = secrets.token_bytes(32)

    def csrf(self, token: Optional[str]) -> str:
        """CSRF-токен, производный от сессии. В HTML попадает именно он, а не сам cookie-токен:
        даже при XSS в страницу не утекает значение, которым можно угнать сессию."""
        if not token:
            return ""
        return hmac.new(self._csrf_key, token.encode("utf-8"), hashlib.sha256).hexdigest()

    def create(self, username: str, ttl_sec: int, ip: str = "", user_agent: str = "") -> str:
        self._gc()
        token = secrets.token_urlsafe(32)
        ua = hashlib.sha256(user_agent.encode("utf-8")).hexdigest() if user_agent else ""
        now = time.time()
        self._data[token] = {"username": username, "exp": now + int(ttl_sec),
                             "ip": ip, "user_agent": ua, "created": now, "seen": now}
        return token

    def get(self, token: Optional[str], ip: str = "", user_agent: str = "") -> Optional[Dict]:
        if not token:
            return None
        self._gc()
        rec = self._data.get(token)
        now = time.time()
        if not rec or rec["exp"] <= now:
            self._data.pop(token, None)
            return None
        if self.idle_ttl and now - rec.get("seen", now) > self.idle_ttl:
            self._data.pop(token, None)
            return None
        if ip and rec.get("ip") and rec["ip"] != ip:
            self._data.pop(token, None)
            return None
        if user_agent and rec.get("user_agent") and rec["user_agent"] != user_agent:
            ua_hash = hashlib.sha256(user_agent.encode("utf-8")).hexdigest()
            if rec["user_agent"] != ua_hash:
                self._data.pop(token, None)
                return None
        rec["seen"] = now
        return rec

    def drop(self, token: Optional[str]) -> None:
        if token:
            self._data.pop(token, None)

    def drop_user(self, username: str) -> None:
        for tok in [k for k, v in self._data.items() if v.get("username") == username]:
            self._data.pop(tok, None)

    def _gc(self) -> None:
        now = time.time()
        for tok in [k for k, v in self._data.items() if v.get("exp", 0) <= now]:
            self._data.pop(tok, None)


sessions = SessionStore()


class LoginThrottle:
    """Ограничение попыток входа: 8 неудач за 10 минут отдельно по IP и отдельно по логину
    (ключи вида «u:<логин>»), чтобы подбор с ротацией адресов тоже упирался в лимит."""

    WINDOW_SEC = 600
    MAX_FAILS = 8
    MAX_KEYS = 5000

    def __init__(self) -> None:
        self._fails: Dict[str, list] = {}

    def blocked(self, ip: str) -> bool:
        now = time.time()
        arr = [t for t in self._fails.get(ip, []) if now - t < self.WINDOW_SEC]
        self._fails[ip] = arr
        return len(arr) >= self.MAX_FAILS

    def fail(self, ip: str) -> None:
        if len(self._fails) > self.MAX_KEYS:  # защита памяти от спама разными ключами
            now = time.time()
            for k in [k for k, v in self._fails.items() if not v or now - v[-1] > self.WINDOW_SEC]:
                self._fails.pop(k, None)
        self._fails.setdefault(ip, []).append(time.time())

    def reset(self, ip: str) -> None:
        self._fails.pop(ip, None)


throttle = LoginThrottle()
