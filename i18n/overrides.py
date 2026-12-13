"""
Правки текстов без изменения кода.

Файл texts/bot_texts.txt (его создаёт `python tools/texts.py export`) содержит все фразы бота на всех
языках. Меняешь текст под нужным языком, перезапускаешь бота — правка применяется. Ключом остаётся
исходная русская строка из кода (она хранится в texts/index.json), поэтому переводы и логика не ломаются.

Формат файла:
    ===== 0042 | handlers/commands.py:46 =====
    --- ru ---
    текст (можно в несколько строк, HTML-теги Telegram разрешены)
    --- en ---
    ...
Если оставить язык пустым, будет показан исходный (русский или прежний) вариант.
"""
import json
import os
import re
from pathlib import Path
from string import Formatter
from typing import Dict, Iterator, List, Tuple

TEXTS_DIR = Path(__file__).resolve().parent.parent / "texts"
TEXTS_FILE = TEXTS_DIR / "bot_texts.txt"
INDEX_FILE = TEXTS_DIR / "index.json"

_HEAD = re.compile(r"^===== (\d+) \|.*=====\s*$")
_LANG = re.compile(r"^--- ([a-z]{2}) ---\s*$")


def placeholders(text: str) -> List[str]:
    try:
        return sorted({f for _, f, _, _ in Formatter().parse(text) if f is not None})
    except ValueError:
        return ["<ошибка-формата>"]


def parse_file(path: Path = TEXTS_FILE) -> Dict[str, Dict[str, str]]:
    """-> {id: {lang: text}}"""
    out: Dict[str, Dict[str, str]] = {}
    cur_id, cur_lang, buf = None, None, []

    def flush() -> None:
        if cur_id and cur_lang is not None:
            out.setdefault(cur_id, {})[cur_lang] = "\n".join(buf).strip("\n")

    for line in path.read_text(encoding="utf-8").splitlines():
        m = _HEAD.match(line)
        if m:
            flush(); cur_id, cur_lang, buf = m.group(1), None, []
            continue
        m = _LANG.match(line)
        if m and cur_id:
            flush(); cur_lang, buf = m.group(1), []
            continue
        if cur_lang is not None:
            buf.append(line)
    flush()
    return out


def iter_changes(texts: Dict[str, Dict[str, str]], index: Dict[str, str],
                 current: Dict[str, Dict[str, str]]) -> Iterator[Tuple[str, str, str, str]]:
    """Отдаёт (lang, ключ, новый_текст, причина_пропуска). Пустая причина — правку можно применять."""
    for tid, langs in texts.items():
        key = index.get(tid)
        if key is None:
            continue
        for lang, new in langs.items():
            new = new.strip("\n")
            if not new:
                continue
            old = key if lang == "ru" else current.get(lang, {}).get(key, key)
            if new == old:
                continue
            if placeholders(new) != placeholders(key):
                yield lang, key, new, f"в тексте {tid}/{lang} не совпадают {{плейсхолдеры}}: нужны {placeholders(key)}"
            else:
                yield lang, key, new, ""


def load(translations: Dict[str, Dict[str, str]], ru_overrides: Dict[str, str], log=None) -> int:
    """Применяет файл правок. Возвращает число применённых строк."""
    if os.environ.get("TIKSAVES_NO_TEXT_OVERRIDES") or not TEXTS_FILE.exists() or not INDEX_FILE.exists():
        return 0
    try:
        index = json.loads(INDEX_FILE.read_text(encoding="utf-8"))
        texts = parse_file()
    except Exception as exc:  # битый файл не должен ронять бота
        if log:
            log.warning("texts: не удалось прочитать %s: %s", TEXTS_FILE.name, exc)
        return 0
    applied = 0
    for lang, key, new, problem in iter_changes(texts, index, translations):
        if problem:
            if log:
                log.warning("texts: пропущено — %s", problem)
            continue
        if lang == "ru":
            ru_overrides[key] = new
        else:
            translations.setdefault(lang, {})[key] = new
        applied += 1
    return applied
