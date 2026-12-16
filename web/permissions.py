"""Права веб-панели. Хранятся в записи веб-админа; super-админ получает всё."""
from collections import OrderedDict

PERMISSIONS = OrderedDict([
    ("dashboard", "Дашборд"),
    ("users", "Пользователи"),
    ("bans", "Баны"),
    ("premium", "Premium"),
    ("broadcast", "Рассылки"),
    ("stats", "Статистика"),
    ("audience", "Аудитория"),
    ("errors", "Ошибки"),
    ("settings", "Настройки"),
    ("logs", "Логи"),
    ("admins", "Администраторы"),
])

SUPER_PERMS = tuple(PERMISSIONS.keys())


def effective_perms(record: dict) -> set:
    if not isinstance(record, dict):
        return set()
    if record.get("role") == "super":
        return set(SUPER_PERMS)
    perms = record.get("perms") or []
    telegram_id = record.get("telegram_id")
    if telegram_id:
        try:
            from core.config import ADMINS
            if int(telegram_id) in ADMINS:
                return set(SUPER_PERMS)
            from core.storage import store
            profile = store.get_bot_admin_profile(int(telegram_id))
            if profile:
                perms = profile.get("perms") or perms
                if profile.get("role") == "super":
                    return set(SUPER_PERMS)
        except Exception:
            pass
    if not isinstance(perms, (list, tuple, set)):
        return set()
    return {p for p in perms if p in PERMISSIONS}


def perm_label(key: str) -> str:
    return PERMISSIONS.get(key, key)
