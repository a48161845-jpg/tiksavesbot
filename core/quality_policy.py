"""
Когда показывать выбор качества, а когда просто качать в лучшем.

Короткие ролики (YouTube Shorts, VK клипы, Reels, Pinterest, любые видео до AUTO_BEST_MAX_SEC секунд) —
сразу в лучшем качестве, без лишнего тапа. Длинные видео (YouTube, VK Видео, Rutube и т.п.) — с выбором.
"""
import os

AUTO_BEST_MAX_SEC = int(os.getenv("AUTO_BEST_MAX_SEC", "90"))
# платформы, где контент почти всегда короткий — выбора нет никогда
ALWAYS_AUTO = frozenset({"pinterest", "instagram"})
_SHORT_MARKERS = ("/shorts/", "/clip-", "/clips/", "/clip/", "vkvideo.ru/clip", "/reel/", "/reels/", "/yappy", "/shorts")


def wants_quality_choice(platform: str, url: str, duration: int = 0) -> bool:
    low = (url or "").lower()
    if (platform or "") in ALWAYS_AUTO:
        return False
    if any(m in low for m in _SHORT_MARKERS):
        return False
    if duration and duration <= AUTO_BEST_MAX_SEC:
        return False
    return True
