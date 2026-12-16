"""
Веб-слой TikSaves: только админ-панель.

Поднимается в том же процессе, что и Telegram-бот (см. bot.py), чтобы панель
работала с живым хранилищем (store) без отдельной БД и второй синхронизации.

Тяжёлый aiohttp-сервер импортируется только при запуске: шаблоны и проверки
можно тестировать без поднятия HTTP-слоя.
"""
__all__ = ["start_web", "stop_web"]


async def start_web(bot=None) -> None:
    from .server import start_web as _start

    await _start(bot)


async def stop_web() -> None:
    from .server import stop_web as _stop

    await _stop()
