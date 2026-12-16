"""Validated runtime overrides for settings managed from the admin panel."""
from typing import Any, Dict, List, Tuple

from core import config


SETTING_SPECS: Tuple[Tuple[str, str, int, int, str, bool], ...] = (
    ("premium_stars_30", "Premium · 30 дней", 1, 100000, "⭐", False),
    ("premium_stars_90", "Premium · 90 дней", 1, 100000, "⭐", False),
    ("premium_stars_365", "Premium · 365 дней", 1, 100000, "⭐", False),
    ("donation_preset_1", "Донат · кнопка 1", 1, 100000, "⭐", False),
    ("donation_preset_2", "Донат · кнопка 2", 1, 100000, "⭐", False),
    ("donation_preset_3", "Донат · кнопка 3", 1, 100000, "⭐", False),
    ("donation_preset_4", "Донат · кнопка 4", 1, 100000, "⭐", False),
    ("donation_preset_5", "Донат · кнопка 5", 1, 100000, "⭐", False),
    ("donation_preset_6", "Донат · кнопка 6", 1, 100000, "⭐", False),
    ("stars_min", "Минимум пользовательского доната", 1, 100000, "⭐", False),
    ("stars_max", "Максимум пользовательского доната", 1, 100000, "⭐", False),
    ("max_video_mb", "Максимальный размер отправки", 1, 1990, "МБ", False),
    ("download_hard_cap_mb", "Потолок загрузки перед сжатием", 1, 10000, "МБ", False),
    ("global_concurrency", "Параллельные загрузки", 1, 64, "задач", True),
    ("premium_limit_mult", "Множитель лимитов Premium", 1, 20, "×", False),
    ("spam_cooldown_sec", "Пауза при флуде", 1, 3600, "сек", False),
    ("dl_max_actions", "Скачиваний за окно", 1, 1000, "запросов", False),
    ("dl_window_sec", "Окно лимита скачиваний", 1, 3600, "сек", False),
    ("photo_limit_per_min", "Лимит фото за окно", 1, 10000, "фото", False),
    ("nudge_every", "Напоминать о донате каждые N скачиваний", 1, 10000, "скачиваний", False),
)

SETTING_LABELS = {key: (label, unit, restart) for key, label, _, _, unit, restart in SETTING_SPECS}


def setting_defaults() -> Dict[str, Any]:
    plans = dict(config.PREMIUM_PLANS)
    return {
        "premium_stars_30": plans[30],
        "premium_stars_90": plans[90],
        "premium_stars_365": plans[365],
        "donation_preset_1": 10,
        "donation_preset_2": 50,
        "donation_preset_3": 100,
        "donation_preset_4": 250,
        "donation_preset_5": 500,
        "donation_preset_6": 1000,
        "stars_min": config.STARS_MIN,
        "stars_max": config.STARS_MAX,
        "max_video_mb": config.MAX_VIDEO_MB,
        "download_hard_cap_mb": config.DOWNLOAD_HARD_CAP_MB,
        "global_concurrency": config.GLOBAL_CONCURRENCY,
        "premium_limit_mult": config.PREMIUM_LIMIT_MULT,
        "spam_cooldown_sec": config.SPAM_COOLDOWN_SEC,
        "dl_max_actions": config.DL_MAX_ACTIONS,
        "dl_window_sec": config.DL_WINDOW_SEC,
        "photo_limit_per_min": config.PHOTO_LIMIT_PER_MIN,
        "nudge_every": config.NUDGE_EVERY,
    }


def get_live_setting(key: str) -> Any:
    defaults = setting_defaults()
    if key not in defaults:
        raise KeyError(f"Unknown runtime setting: {key}")
    from core.storage import store
    value = store.get_runtime_settings().get(key, defaults[key])
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = defaults[key]

    if key == "max_video_mb":
        value = min(value, config.MAX_VIDEO_MB)
    return value


def get_premium_plans() -> List[Tuple[int, int]]:
    return [(days, get_live_setting(f"premium_stars_{days}")) for days in (30, 90, 365)]


def validate_setting_updates(values: Dict[str, Any]) -> Dict[str, int]:
    specs = {key: (minimum, maximum) for key, _, minimum, maximum, _, _ in SETTING_SPECS}
    updates: Dict[str, int] = {}
    for key, value in values.items():
        if key not in specs:
            raise ValueError(f"Неизвестная настройка: {key}")
        try:
            parsed = int(str(value).strip())
        except (TypeError, ValueError):
            raise ValueError(f"Поле «{SETTING_LABELS[key][0]}» должно быть целым числом.")
        minimum, maximum = specs[key]
        if not minimum <= parsed <= maximum:
            raise ValueError(f"Поле «{SETTING_LABELS[key][0]}»: допустимо от {minimum} до {maximum}.")
        updates[key] = parsed

    current = setting_defaults()
    from core.storage import store
    current.update(store.get_runtime_settings())
    current.update(updates)
    if current["stars_min"] > current["stars_max"]:
        raise ValueError("Минимум пользовательского доната не может быть выше максимума.")
    presets = [current[f"donation_preset_{index}"] for index in range(1, 7)]
    if any(value < current["stars_min"] or value > current["stars_max"] for value in presets):
        raise ValueError("Все быстрые суммы доната должны попадать в установленный диапазон.")
    if len(set(presets)) != len(presets):
        raise ValueError("Быстрые суммы доната должны отличаться друг от друга.")
    if current["max_video_mb"] > config.MAX_VIDEO_MB:
        raise ValueError(f"Для текущего режима отправки максимум — {config.MAX_VIDEO_MB} МБ.")
    if current["download_hard_cap_mb"] < current["max_video_mb"]:
        raise ValueError("Потолок загрузки не может быть меньше максимального размера отправки.")
    return updates
