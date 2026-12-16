"""
Все ошибки кода — на сайт.

Раньше исключения вроде «UnboundLocalError в обработчике» видны были только в консоли хостинга: ни в логах панели,
ни в статистике ошибок их не было. Этот обработчик ловит любой logging.ERROR (в том числе «Cause exception while
process update» от aiogram) и сохраняет событие `pyerror` с полным traceback. В Telegram-канал уходит короткое
сообщение без traceback (не чаще раза в 20 секунд, одинаковые ошибки подряд — без повторов).
"""
import asyncio
import logging
import time
import traceback
from typing import Any, Dict, Optional, Tuple

from core.helpers import html_escape, now_msk_str

_SKIP_PREFIXES = ("core.logging_channel", "tiksaves.errorcapture")
_DEDUP_SEC = 30
_CHANNEL_GAP_SEC = 20


class PanelErrorHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.ERROR)
        self.bot: Any = None
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self._busy = False
        self._seen: Dict[Tuple[str, str, str], float] = {}
        self._last_channel = 0.0

    def emit(self, record: logging.LogRecord) -> None:  # noqa: C901
        if self._busy or record.name.startswith(_SKIP_PREFIXES):
            return
        self._busy = True
        try:
            from core.storage import store
            exc = record.exc_info
            etype = exc[0].__name__ if exc and exc[0] else "—"
            evalue = str(exc[1]) if exc and exc[1] else ""
            where = ""
            tb_text = ""
            if exc and exc[0]:
                tb_text = "".join(traceback.format_exception(*exc))
                frames = traceback.extract_tb(exc[2])
                if frames:
                    f = frames[-1]
                    where = f"{f.filename.replace(chr(92), '/')}:{f.lineno} в {f.name}"
            msg = record.getMessage()
            sig = (record.name, etype, where or msg[:80])
            now = time.time()
            if now - self._seen.get(sig, 0) < _DEDUP_SEC:
                return
            self._seen[sig] = now
            if len(self._seen) > 500:
                self._seen = {k: v for k, v in self._seen.items() if now - v < _DEDUP_SEC}

            lines = [
                "🐞 Категория: <b>Сбой в коде</b>",
                f"📦 Модуль: <b>{html_escape(record.name)}</b>",
                f"🧬 Тип: <b>{html_escape(etype)}</b>",
            ]
            if where:
                lines.append(f"📍 Где: <b>{html_escape(where)}</b>")
            lines.append(f"🧨 Причина: <b>{html_escape((evalue or msg)[:300])}</b>")
            if evalue and msg:
                lines.append(f"💬 Сообщение: <b>{html_escape(msg[:300])}</b>")
            raw = "\n".join(lines)
            if tb_text:
                raw += "\n[traceback]\n" + html_escape(tb_text)
            store.system_event_append("pyerror", "bot", "pyerror", raw[:9000])
            try:
                store.inc_error("python", exc[1] if exc and exc[1] else RuntimeError(msg))
            except Exception:
                pass
            self._forward(lines, now)
        except Exception:  # обработчик логов не имеет права ронять бота
            pass
        finally:
            self._busy = False

    def _forward(self, lines, now: float) -> None:
        if not self.bot or not self.loop or now - self._last_channel < _CHANNEL_GAP_SEC:
            return
        self._last_channel = now
        from core.logging_channel import send_channel_log
        text = "\n".join([f"🧾 Лог: <b>pyerror</b>\n🕒 {now_msk_str()}", *lines])
        try:
            self.loop.call_soon_threadsafe(lambda: self.loop.create_task(send_channel_log(self.bot, text)))
        except RuntimeError:
            pass


_handler: Optional[PanelErrorHandler] = None


def install(bot: Any = None, loop: Optional[asyncio.AbstractEventLoop] = None) -> PanelErrorHandler:
    global _handler
    if _handler is None:
        _handler = PanelErrorHandler()
        logging.getLogger().addHandler(_handler)  # корневой логгер: ловим и aiogram, и наш код
    _handler.bot, _handler.loop = bot, loop
    return _handler
