#!/usr/bin/env python3
"""
Все тексты бота в одном файле.

    python tools/texts.py export   # создать texts/bot_texts.txt (+ texts/index.json)
    python tools/texts.py check    # проверить свои правки: плейсхолдеры {…} и HTML-теги

После правки файла просто перезапусти бота — изменения подхватятся (см. i18n/overrides.py).
"""
import ast
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOT_TOKEN", "123456:ABCdefGhIJKlmNoPQRsTUVwxyZ0123456789")  # заглушка: бот не запускается
os.environ["TIKSAVES_NO_TEXT_OVERRIDES"] = "1"  # выгружаем оригиналы, без уже применённых правок

LANG_ORDER = ["ru", "en", "uk", "kk", "uz", "ky"]
LANG_NAMES = {"ru": "русский", "en": "English", "uk": "українська", "kk": "қазақша", "uz": "oʻzbekcha", "ky": "кыргызча"}
SKIP_DIRS = {"tests", "__pycache__", ".git", "legacy", "tools", "i18n"}


def find_locations(keys):
    """Строка из кода -> 'файл:строка' (первое вхождение вне словарей переводов)."""
    wanted, found = set(keys), {}
    for path in sorted(ROOT.rglob("*.py")):
        rel = path.relative_to(ROOT)
        if rel.parts[0] in SKIP_DIRS and not (rel.parts[0] == "i18n" and rel.name in ("keyboards.py",)):
            if rel.parts[0] != "i18n" or rel.name not in ("screens_text.py",):
                continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in wanted:
                found.setdefault(node.value, f"{rel.as_posix()}:{node.lineno}")
    return found


def sync() -> bool:
    """Файл уже есть: ничего не перезаписываем, а дописываем в конец только НОВЫЕ тексты (с новыми номерами)."""
    import json
    from i18n import LANGUAGES, TRANSLATIONS, _ensure_loaded
    index_path, txt_path = ROOT / "texts" / "index.json", ROOT / "texts" / "bot_texts.txt"
    if not (index_path.exists() and txt_path.exists()):
        return False
    _ensure_loaded()
    index = json.loads(index_path.read_text(encoding="utf-8"))
    known = set(index.values())
    new = [k for k in TRANSLATIONS["en"] if k not in known]
    if not new:
        print("Новых текстов нет — файл актуален.")
        return True
    locs = find_locations(new)
    nxt = max(int(i) for i in index) + 1
    out = []
    for key in new:
        tid = f"{nxt:04d}"; nxt += 1
        index[tid] = key
        out.append(f"===== {tid} | {locs.get(key, 'экран/клавиатура')} =====")
        for lang in LANG_ORDER:
            if lang in LANGUAGES:
                out.append(f"--- {lang} ---")
                out.append(key if lang == "ru" else TRANSLATIONS.get(lang, {}).get(key, ""))
        out.append("")
    txt_path.write_text(txt_path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + "\n".join(out) + "\n", encoding="utf-8")
    index_path.write_text(json.dumps(index, ensure_ascii=False, indent=0), encoding="utf-8")
    print(f"Добавлено новых текстов: {len(new)} (твои правки не тронуты)")
    return True


def export() -> None:
    if sync():
        return
    from i18n import LANGUAGES, TRANSLATIONS, _ensure_loaded
    _ensure_loaded()
    keys = list(TRANSLATIONS["en"].keys())
    locs = find_locations(keys)
    keys.sort(key=lambda k: (locs.get(k, "~"), k))
    index, out = {}, []
    out.append("# ТЕКСТЫ БОТА TikSaves — правь любые строки под нужным языком и перезапускай бота.")
    out.append("# Правила: не трогай строки ===== и --- xx ---; {плейсхолдеры} в фигурных скобках оставляй как есть;")
    out.append("# HTML-теги (<b>, <i>, <code>, <a href=\"…\">) закрывай. Пустой язык = остаётся прежний текст.")
    out.append("# Проверка перед запуском:  python tools/texts.py check")
    out.append("")
    for n, key in enumerate(keys, 1):
        tid = f"{n:04d}"
        index[tid] = key
        out.append(f"===== {tid} | {locs.get(key, 'экран/клавиатура')} =====")
        for lang in LANG_ORDER:
            if lang not in LANGUAGES:
                continue
            text = key if lang == "ru" else TRANSLATIONS.get(lang, {}).get(key, "")
            out.append(f"--- {lang} ---")
            out.append(text if text else "")
        out.append("")
    (ROOT / "texts").mkdir(exist_ok=True)
    import json
    (ROOT / "texts" / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=0), encoding="utf-8")
    (ROOT / "texts" / "bot_texts.txt").write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"Готово: {len(keys)} текстов -> texts/bot_texts.txt")


TAG = re.compile(r"<(/?)(b|i|u|s|code|pre|a|tg-spoiler|blockquote|tg-emoji)\b[^>]*>", re.I)


def tags_ok(text: str) -> bool:
    stack = []
    for m in TAG.finditer(text):
        closing, name = m.group(1), m.group(2).lower()
        if closing:
            if not stack or stack.pop() != name:
                return False
        else:
            stack.append(name)
    return not stack


def check() -> int:
    import json
    from i18n import overrides
    index = json.loads(overrides.INDEX_FILE.read_text(encoding="utf-8"))
    texts = overrides.parse_file()
    bad = 0
    for tid, langs in texts.items():
        key = index.get(tid)
        if key is None:
            print(f"[{tid}] неизвестный номер — блок не из этого файла"); bad += 1; continue
        for lang, text in langs.items():
            if not text.strip():
                continue
            if overrides.placeholders(text) != overrides.placeholders(key):
                print(f"[{tid}/{lang}] плейсхолдеры не совпадают: нужны {overrides.placeholders(key)}"); bad += 1
            if not tags_ok(text):
                print(f"[{tid}/{lang}] незакрытый или лишний HTML-тег"); bad += 1
    print("Всё в порядке ✅" if not bad else f"Найдено проблем: {bad}")
    return 1 if bad else 0


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "export"
    sys.exit(check() if cmd == "check" else export() or 0)
