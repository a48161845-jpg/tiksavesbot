"""Консоль бота на сайте: все строки логов (INFO и выше) хранятся в памяти кольцом и показываются в панели."""
import logging
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional

MAX_LINES = 5000
_LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}


class ConsoleBuffer(logging.Handler):
    def __init__(self) -> None:
        super().__init__(level=logging.INFO)
        self.lines: Deque[Dict[str, Any]] = deque(maxlen=MAX_LINES)
        self._seq = 0
        self._fmt = logging.Formatter()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._seq += 1
            msg = record.getMessage()
            if record.exc_info:
                msg += "\n" + self._fmt.formatException(record.exc_info)
            self.lines.append({"id": self._seq, "ts": record.created, "level": record.levelname,
                               "name": record.name, "msg": msg})
        except Exception:  # обработчик логов не должен ронять бота
            pass

    def tail(self, limit: int = 300, min_level: str = "INFO", query: str = "") -> List[Dict[str, Any]]:
        floor = _LEVELS.get(min_level, 20)
        q = query.lower()
        out = [l for l in self.lines if _LEVELS.get(l["level"], 20) >= floor
               and (not q or q in l["msg"].lower() or q in l["name"].lower())]
        return out[-limit:]

    def clear(self) -> None:
        self.lines.clear()


_buffer: Optional[ConsoleBuffer] = None


def install() -> ConsoleBuffer:
    global _buffer
    if _buffer is None:
        _buffer = ConsoleBuffer()
        root = logging.getLogger()
        root.addHandler(_buffer)
        if root.level == logging.NOTSET or root.level > logging.INFO:
            root.setLevel(logging.INFO)
    return _buffer


def get() -> ConsoleBuffer:
    return _buffer or install()


def fmt_line(l: Dict[str, Any]) -> str:
    t = time.strftime("%d.%m %H:%M:%S", time.localtime(l["ts"]))
    return f"{t} | {l['level']:<7} | {l['name']} | {l['msg']}"
