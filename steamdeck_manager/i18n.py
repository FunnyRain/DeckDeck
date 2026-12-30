"""Локализация интерфейса DeckDeck (русский → английский).

Русский язык — исходный: все строки в коде написаны по-русски. При выбранном
английском языке :func:`tr` переводит текст по каталогу
``assets/locales/en.json``:

* ``exact`` — точные переводы статических строк;
* ``patterns`` — шаблоны для строк с подстановками (``{0}``, ``{1}``…):
  шаблон русского текста компилируется в регулярное выражение, а английский
  шаблон получает те же значения-подстановки.

Каталог не зависит от PySide6; модуль можно использовать и в ядре, и в тестах.
Язык хранится в ``%APPDATA%\\SteamDeckManager\\settings.json`` под ключом
``language`` (``"ru"`` или ``"en"``). Переключение языка в приложении
сохраняет настройку и перезапускает DeckDeck — при старте
:func:`init_language` вызывается до создания интерфейса.

Перевод идемпотентен: английский текст, не найденный в каталоге, возвращается
как есть, поэтому повторный вызов :func:`tr` безопасен.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Optional

DEFAULT_LANGUAGE = "ru"
SUPPORTED_LANGUAGES = ("ru", "en")
LANGUAGE_NAMES = {"ru": "Русский", "en": "English"}
LANGUAGE_SETTING_KEY = "language"

_SETTINGS_DIR_NAME = "SteamDeckManager"
_SETTINGS_FILE_NAME = "settings.json"
_CYR_RE = re.compile("[\u0410-\u044f\u0401\u0451]")
_TPL_TOKEN_RE = re.compile(r"\{\{|\}\}|\{(\d+)\}")

_lock = threading.RLock()
_language = DEFAULT_LANGUAGE
_catalog_loaded = False
_exact: dict[str, str] = {}
_patterns: list[tuple[re.Pattern[str], list[tuple[str, Any]], int, list[int], bool]] = []
_cache: dict[str, str] = {}
_missing: set[str] = set()

# Короткие шаблоны-единицы измерения: применяем, только если в подстановках
# есть цифры (чтобы «{0} с» не превращал случайное «вместе с» в «вместе s»).
_DIGIT_PATTERNS = {
    "{0} с", "({0} с)", " ({0} с)", "−{0} с", "{0} мс", "{0} мкс",
    "{0} Б", "{0} КБ", "{0} МБ", "{0} ГБ", "{0} ТБ", "{0} Вт",
    "{0} ГГц", "{0} МГц", "{0} кГц", "{0} мин", "{0} млн", "{0} тыс.", "{0} шт.",
    "{0} Б/с", "{0} КБ/с", "{0} МБ/с", "{0} ГБ/с", "{0} об/мин",
    "{0} д {1} ч", "{0} мин {1} с", "{0} ч {1} мин", "{0} / {1} ГБ", "{0}: {1} мс",
    "{0}  ·  {1}/с", "мин {0}", "{0} дн.", "{0} дн", "{0} %", "{0}%",
    "{0} А", "{0} В", "{0} мА", "{0} мВт", "{0} Вт·ч",
    "{0} Гц", "~{0} ч", "~{0} ч {1} мин", "{0} ч", "{0} д",
}


# ---------------------------------------------------------------------------
# Язык
# ---------------------------------------------------------------------------


def normalize_language(value: Any) -> str:
    """Привести код языка к ``"ru"`` / ``"en"`` (неизвестное → ``"ru"``)."""
    text = str(value or "").strip().lower().replace("_", "-")
    if text.startswith("en"):
        return "en"
    if text.startswith("ru"):
        return "ru"
    return DEFAULT_LANGUAGE


def current_language() -> str:
    """Текущий язык интерфейса (``"ru"`` или ``"en"``)."""
    return _language


# Псевдоним на случай использования в коде/документации как get_language().
get_language = current_language


def set_language(lang: Any) -> str:
    """Установить язык интерфейса и вернуть нормализованный код."""
    global _language
    code = normalize_language(lang)
    with _lock:
        _language = code
    return code


def default_settings_path() -> str:
    """Путь к ``settings.json`` (``%APPDATA%\\SteamDeckManager\\settings.json``)."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, _SETTINGS_DIR_NAME, _SETTINGS_FILE_NAME)


def init_language(settings_path: Optional[str] = None) -> str:
    """Прочитать язык из настроек и применить его (ошибки → русский)."""
    path = settings_path or default_settings_path()
    lang = DEFAULT_LANGUAGE
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            lang = raw.get(LANGUAGE_SETTING_KEY, DEFAULT_LANGUAGE)
    except Exception:
        lang = DEFAULT_LANGUAGE
    return set_language(lang)


# ---------------------------------------------------------------------------
# Каталог
# ---------------------------------------------------------------------------


def catalog_path() -> Path:
    """Путь к ``assets/locales/en.json`` (учитывает ``sys._MEIPASS`` PyInstaller)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = Path(meipass) / "assets" / "locales" / "en.json"
        if bundled.is_file():
            return bundled
    return Path(__file__).resolve().parent.parent / "assets" / "locales" / "en.json"


def reload_catalog() -> None:
    """Сбросить кэш каталога и переводов (для тестов и горячей перезагрузки)."""
    global _catalog_loaded
    with _lock:
        _catalog_loaded = False
        _exact.clear()
        _patterns.clear()
        _cache.clear()
        _missing.clear()


def _parse_template(template: str) -> list[tuple[str, Any]]:
    """Разобрать шаблон с ``{{``, ``}}`` и ``{N}`` в список частей."""
    parts: list[tuple[str, Any]] = []
    pos = 0
    for m in _TPL_TOKEN_RE.finditer(template):
        if m.start() > pos:
            parts.append(("lit", template[pos:m.start()]))
        token = m.group(0)
        if token == "{{":
            parts.append(("lit", "{"))
        elif token == "}}":
            parts.append(("lit", "}"))
        else:
            parts.append(("ph", int(m.group(1))))
        pos = m.end()
    if pos < len(template):
        parts.append(("lit", template[pos:]))
    return parts


def _compile_ru_template(template: str) -> tuple[re.Pattern[str], list[int], int]:
    """Скомпилировать русский шаблон в regex; вернуть (regex, порядок индексов, длина литералов)."""
    parts = _parse_template(template)
    regex_parts = ["^"]
    ph_order: list[int] = []
    literal_len = 0
    for kind, value in parts:
        if kind == "lit":
            regex_parts.append(re.escape(value))
            literal_len += len(value)
        else:
            regex_parts.append("(.*?)")
            ph_order.append(int(value))
    regex_parts.append("$")
    return re.compile("".join(regex_parts), re.DOTALL), ph_order, literal_len


def _compile_en_template(template: str) -> list[tuple[str, Any]]:
    return _parse_template(template)


def _ensure_catalog() -> None:
    global _catalog_loaded
    if _catalog_loaded:
        return
    with _lock:
        if _catalog_loaded:
            return
        exact: dict[str, str] = {}
        patterns: list[tuple[re.Pattern[str], list[tuple[str, Any]], int, list[int], bool]] = []
        raw: Any = {}
        try:
            path = catalog_path()
            if path.is_file():
                with open(path, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
        except Exception:
            raw = {}
        if isinstance(raw, dict):
            raw_exact = raw.get("exact")
            if isinstance(raw_exact, dict):
                for ru, en in raw_exact.items():
                    if isinstance(ru, str) and isinstance(en, str) and ru:
                        exact[ru] = en
                # Варианты без крайних переводов строки: строки, собранные
                # через конкатенацию ("...:\n" + text), при построчном
                # переводе приходят без завершающего "\n".
                for ru, en in list(exact.items()):
                    if ru.startswith("\n") or ru.endswith("\n"):
                        ru2, en2 = ru.strip("\n"), en.strip("\n")
                        if ru2 and en2 and ru2 not in exact:
                            exact[ru2] = en2
            raw_patterns = raw.get("patterns")
            items = raw_patterns.items() if isinstance(raw_patterns, dict) else ()
            pairs: list[tuple[str, str]] = []
            for ru, en in items:
                if not (isinstance(ru, str) and isinstance(en, str) and ru and en):
                    continue
                pairs.append((ru, en))
                # Варианты без крайних переводов строки/разделителей « · »:
                # шаблоны вида "\nИзменён: {0}" или " · swap {0} / {1} ГБ"
                # должны срабатывать при построчном переводе и при разборе
                # составных строк, склеенных через « · ».
                for edge in ("\n", " \n·—"):
                    ru2, en2 = ru.strip(edge), en.strip(edge)
                    if ru2 and en2 and ru2 != ru:
                        pairs.append((ru2, en2))
            for ru, en in pairs:
                try:
                    rx, ph_order, literal_len = _compile_ru_template(ru)
                except Exception:
                    continue
                if not ph_order:
                    # Шаблон без подстановок — обычная точная строка.
                    exact.setdefault(ru, en)
                    continue
                needs_digits = ru.strip() in _DIGIT_PATTERNS
                patterns.append((rx, _compile_en_template(en), literal_len, ph_order, needs_digits))
        # Сначала более специфичные шаблоны (длиннее литеральная часть).
        patterns.sort(key=lambda item: -item[2])
        _exact.clear()
        _exact.update(exact)
        _patterns.clear()
        _patterns.extend(patterns)
        _catalog_loaded = True


def _render_en(parts: list[tuple[str, Any]], values: dict[int, str]) -> str:
    out: list[str] = []
    for kind, value in parts:
        if kind == "lit":
            out.append(value)
        else:
            out.append(values.get(int(value), ""))
    return "".join(out)


def _match_patterns(text: str, depth: int = 0) -> Optional[str]:
    for rx, en_parts, _literal_len, ph_order, needs_digits in _patterns:
        m = rx.match(text)
        if not m:
            continue
        groups = [m.group(i) or "" for i in range(1, len(ph_order) + 1)]
        if needs_digits and not any(ch.isdigit() for g in groups for ch in g):
            continue
        values: dict[int, str] = {}
        for group_index, ph_index in enumerate(ph_order):
            raw_val = groups[group_index]
            # Подстановки тоже переводим (название категории, вердикт, статус
            # внутри шаблона сообщения), но с ограничением глубины.
            if raw_val and depth < 4:
                values[ph_index] = _translate_en(raw_val, depth + 1)
            else:
                values[ph_index] = raw_val
        return _render_en(en_parts, values)
    return None


def _translate_core(text: str, depth: int = 0) -> str:
    """Перевести строку без ведущих/замыкающих пробелов и переносов."""
    hit = _exact.get(text)
    if hit is not None:
        return hit
    matched = _match_patterns(text, depth)
    if matched is not None:
        return matched
    return text


def _translate_line(line: str, depth: int = 0) -> str:
    if not line or depth > 4:
        return line
    hit = _exact.get(line)
    if hit is not None:
        return hit
    matched = _match_patterns(line, depth)
    if matched is not None and matched != line:
        return matched
    if "·" in line and depth < 4:
        # Разделитель « · » — обязательно с пробелами (чтобы не резать «Вт·ч»).
        pieces = re.split(r"(\s+·\s+)", line)
        changed = False
        out_parts: list[str] = []
        for idx, piece in enumerate(pieces):
            if idx % 2 == 1 or not piece.strip():
                out_parts.append(piece)
                continue
            translated = _translate_line(piece, depth + 1)
            if translated != piece:
                changed = True
            out_parts.append(translated)
        if changed:
            return "".join(out_parts)
    # Составные подписи вида «Proton: по умолчанию: …»: переводим хвост
    # после первого «: », если целиком шаблон не нашёлся.
    if ": " in line and depth < 4:
        head, sep, tail = line.partition(": ")
        if tail and _CYR_RE.search(tail):
            translated_tail = _translate_line(tail, depth + 1)
            if translated_tail != tail:
                return head + sep + translated_tail
    stripped = line.strip()
    if not stripped:
        return line
    core = _translate_core(stripped, depth)
    if core == stripped:
        return line
    lead = line[: len(line) - len(line.lstrip())]
    trail = line[len(line.rstrip()):]
    return lead + core + trail


def _translate_en(text: str, depth: int = 0) -> str:
    _ensure_catalog()
    hit = _exact.get(text)
    if hit is not None:
        return hit
    if "\n" in text or "\r" in text:
        matched = _match_patterns(text, depth)
        if matched is not None:
            return matched
        out: list[str] = []
        for raw_line in text.splitlines(keepends=True):
            body = raw_line.rstrip("\r\n")
            ending = raw_line[len(body):]
            out.append(_translate_line(body, depth) + ending)
        return "".join(out)
    return _translate_line(text, depth)


# ---------------------------------------------------------------------------
# Публичный перевод
# ---------------------------------------------------------------------------


def tr(text: str) -> str:
    """Перевести текст на текущий язык интерфейса (русский → без изменений)."""
    if _language != "en" or not isinstance(text, str) or not text:
        return text
    cached = _cache.get(text)
    if cached is not None:
        return cached
    with _lock:
        result = _translate_en(text)
        _cache[text] = result
    if _CYR_RE.search(result) and os.environ.get("DECK_I18N_DEBUG"):
        _missing.add(text)
    return result


# Псевдоним на случай использования как translate().
translate = tr


def missing_texts() -> list[str]:
    """Непереведённые русские строки, замеченные при ``DECK_I18N_DEBUG=1``."""
    with _lock:
        return sorted(_missing)


def clear_missing() -> None:
    with _lock:
        _missing.clear()


__all__ = [
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "LANGUAGE_NAMES",
    "LANGUAGE_SETTING_KEY",
    "normalize_language",
    "current_language",
    "get_language",
    "set_language",
    "default_settings_path",
    "init_language",
    "catalog_path",
    "reload_catalog",
    "tr",
    "translate",
    "missing_texts",
    "clear_missing",
]
