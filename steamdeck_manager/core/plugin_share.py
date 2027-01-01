"""Шаринг плагинов DeckDeck: экспорт и импорт файла ``.deckplugin``.

``.deckplugin`` — обычный ZIP (deflate) с фиксированной структурой:

* ``plugin.json`` в корне архива (обязателен, ≤ 256 КБ, схема
  :func:`steamdeck_manager.core.plugins.parse_plugin_manifest`);
* ``README.md`` (необязателен, ≤ 64 КБ; при экспорте генерируется, если его нет);
* ``preview.png`` (необязателен, PNG ≤ 512 КБ);
* прочие безопасные файлы плагина в пределах лимитов.

Модуль не зависит от Qt и ничего не исполняет. Проверка архива выполняется
целиком в памяти до записи на диск; распаковка идёт только в
``plugins_dir/<id>`` через временную папку и ``os.replace``.
"""

from __future__ import annotations

import copy
import io
import json
import os
import re
import secrets
import shutil
import stat
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from .plugins import (
    MAX_MANIFEST_BYTES,
    PLUGIN_ID_RE,
    PluginError,
    PluginManifest,
    PluginStateStore,
    generate_readme,
    load_plugin_manifest,
    parse_plugin_manifest,
    serialize_manifest_json,
)

EXPORT_SUFFIX = ".deckplugin"
MAX_PACKAGE_BYTES = 1_048_576
MAX_UNPACKED_BYTES = 10_485_760
MAX_FILES = 64
MAX_README_BYTES = 65_536
MAX_PREVIEW_BYTES = 524_288
#: Предел размера одного «прочего» файла плагина (как у самого пакета).
MAX_FILE_BYTES = MAX_PACKAGE_BYTES
#: Предел длины относительного пути внутри архива.
MAX_PATH_CHARS = 200

_MANIFEST_NAME = "plugin.json"
_README_NAME = "README.md"
_PREVIEW_NAME = "preview.png"
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_FIXED_ZIP_DATE = (2020, 1, 1, 0, 0, 0)
_NESTED_ARCHIVE_SUFFIXES = (".zip", ".deckplugin")
_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

__all__ = [
    "EXPORT_SUFFIX",
    "MAX_PACKAGE_BYTES",
    "MAX_UNPACKED_BYTES",
    "MAX_FILES",
    "MAX_README_BYTES",
    "MAX_PREVIEW_BYTES",
    "MAX_FILE_BYTES",
    "MAX_PATH_CHARS",
    "ArchiveFile",
    "ImportPreview",
    "ExportResult",
    "InstallResult",
    "share_file_name",
    "build_share_zip",
    "export_plugin",
    "inspect_deckplugin",
    "install_deckplugin",
    "unique_plugin_id",
    "unique_action_id",
    "slugify_plugin_text",
    "build_manifest",
    "manifest_to_json",
]


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------


@dataclass
class ArchiveFile:
    """Файл из архива (кроме plugin.json / README.md / preview.png)."""

    name: str
    size: int
    data: bytes = field(repr=False, default=b"")


@dataclass
class ImportPreview:
    """Результат проверки ``.deckplugin`` / одиночного ``plugin.json``."""

    source_path: str
    source_name: str
    is_zip: bool
    size: int
    manifest: PluginManifest
    raw_manifest: dict[str, Any]
    manifest_bytes: bytes = field(repr=False, default=b"")
    readme: Optional[str] = None
    preview_png: Optional[bytes] = field(repr=False, default=None)
    files: list[ArchiveFile] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    readme_bytes: Optional[bytes] = field(repr=False, default=None)

    @property
    def unpacked_size(self) -> int:
        total = len(self.manifest_bytes)
        if self.readme_bytes is not None:
            total += len(self.readme_bytes)
        elif self.readme is not None:
            total += len(self.readme.encode("utf-8"))
        if self.preview_png is not None:
            total += len(self.preview_png)
        total += sum(len(item.data) for item in self.files)
        return total


@dataclass
class ExportResult:
    """Результат :func:`export_plugin`."""

    dest_path: str
    file_name: str
    size: int
    entries: list[str]
    skipped: list[str] = field(default_factory=list)
    readme_generated: bool = False
    preview_included: bool = False
    manifest: Optional[PluginManifest] = None

    @property
    def skipped_names(self) -> list[str]:
        return [item.split(" (", 1)[0] for item in self.skipped]


@dataclass
class InstallResult:
    """Результат :func:`install_deckplugin`."""

    plugin_id: str
    name: str
    path: str
    enabled: bool
    mode: str
    replaced: bool = False


# ---------------------------------------------------------------------------
# Slug-помощники (D.4)
# ---------------------------------------------------------------------------

_TRANSLIT: dict[str, str] = {
    "а": "a",
    "б": "b",
    "в": "v",
    "г": "g",
    "д": "d",
    "е": "e",
    "ё": "e",
    "ж": "zh",
    "з": "z",
    "и": "i",
    "й": "y",
    "к": "k",
    "л": "l",
    "м": "m",
    "н": "n",
    "о": "o",
    "п": "p",
    "р": "r",
    "с": "s",
    "т": "t",
    "у": "u",
    "ф": "f",
    "х": "h",
    "ц": "c",
    "ч": "ch",
    "ш": "sh",
    "щ": "sch",
    "ъ": "",
    "ы": "y",
    "ь": "",
    "э": "e",
    "ю": "yu",
    "я": "ya",
    "і": "i",
    "ї": "yi",
    "є": "ye",
    "ґ": "g",
}


def _slug_base(text: str) -> str:
    lowered = str(text or "").lower()
    chars: list[str] = []
    for ch in lowered:
        chars.append(_TRANSLIT.get(ch, ch))
    raw = "".join(chars)
    raw = re.sub(r"[^a-z0-9._-]+", "-", raw)
    raw = re.sub(r"-{2,}", "-", raw)
    raw = raw.strip("-").rstrip(".")
    raw = raw[:64].strip("-").rstrip(".")
    return raw


def slugify_plugin_text(text: str, fallback: str = "plugin") -> str:
    """Сделать слаг из произвольного текста (транслитерация RU→EN, D.4).

    Нижний регистр, только ``[a-z0-9._-]``, дефисы схлопываются, края
    очищаются, длина ≤ 64; если результат короче 2 символов — ``fallback``;
    если первый символ не ``[a-z0-9]`` — добавляется префикс ``p-``.
    """
    candidate = _slug_base(text)
    if len(candidate) < 2:
        candidate = _slug_base(fallback) or "plugin"
        if len(candidate) < 2:
            candidate = "plugin"
    if candidate[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
        candidate = "p-" + candidate
        candidate = candidate[:64].strip("-").rstrip(".")
    if not PLUGIN_ID_RE.match(candidate):
        # Страховка на случай экзотических краевых случаев.
        if candidate[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
            candidate = "p-" + candidate
        candidate = candidate[:64].strip("-").rstrip(".")
        if len(candidate) < 2:
            candidate = "plugin"
    return candidate


def unique_action_id(title: str, existing_ids: Iterable[str] = ()) -> str:
    """Уникальный id действия из заголовка: слаг + суффикс ``-2``, ``-3``, …"""
    used = {str(item).strip() for item in (existing_ids or ()) if str(item).strip()}
    base = slugify_plugin_text(title, fallback="action")
    if base not in used:
        return base
    index = 2
    while True:
        suffix = f"-{index}"
        candidate = base[: 64 - len(suffix)].rstrip("-.") + suffix
        if len(candidate) < 2:
            candidate = "action" + suffix
        if candidate not in used:
            return candidate
        index += 1


def unique_plugin_id(plugins_dir: str, base_id: str) -> str:
    """Свободный id плагина: ``base_id``, иначе ``base_id-2``, ``base_id-3``, …"""
    base = slugify_plugin_text(base_id, fallback="plugin")
    directory = os.path.abspath(os.fspath(plugins_dir)) if plugins_dir else ""
    existing: set[str] = set()
    if directory and os.path.isdir(directory):
        try:
            existing = {name.casefold() for name in os.listdir(directory)}
        except OSError:
            existing = set()

    def taken(candidate: str) -> bool:
        if candidate.casefold() in existing:
            return True
        if directory and os.path.lexists(os.path.join(directory, candidate)):
            return True
        return False

    if not taken(base):
        return base
    index = 2
    while True:
        suffix = f"-{index}"
        candidate = base[: 64 - len(suffix)].rstrip("-.") + suffix
        if len(candidate) < 2:
            candidate = "plugin" + suffix
        if not taken(candidate):
            return candidate
        index += 1


# ---------------------------------------------------------------------------
# Генератор манифеста для конструктора (D.6)
# ---------------------------------------------------------------------------


def build_manifest(
    plugin_id: str,
    name: str,
    version: str = "1.0.0",
    description: str = "",
    author: str = "",
    actions: Iterable[Any] = (),
) -> dict[str, Any]:
    """Собрать манифест в каноническом порядке ключей (D.6).

    Ключи: ``id, name, version, description, author, actions``; действие:
    ``id, title, kind, description, confirm, needs_connection, command|url``.
    Для ``deck_command`` ``needs_connection`` всегда ``True``.
    """
    out_actions: list[dict[str, Any]] = []
    for item in actions or ():
        if isinstance(item, dict):
            get = item.get
        else:
            get = lambda key, default=None, _item=item: getattr(_item, key, default)  # noqa: E731
        kind = str(get("kind", "") or "").strip().lower()
        action: dict[str, Any] = {
            "id": str(get("id", "") or "").strip(),
            "title": str(get("title", "") or "").strip(),
            "kind": kind,
            "description": str(get("description", "") or ""),
            "confirm": bool(get("confirm", False)),
            "needs_connection": True if kind == "deck_command" else bool(get("needs_connection", False)),
        }
        if kind == "url":
            action["url"] = str(get("url", "") or "").strip()
        else:
            action["command"] = str(get("command", "") or "").strip()
        out_actions.append(action)
    return {
        "id": str(plugin_id or "").strip(),
        "name": str(name or "").strip(),
        "version": str(version or "").strip(),
        "description": str(description or "").strip(),
        "author": str(author or "").strip(),
        "actions": out_actions,
    }


def manifest_to_json(manifest: dict[str, Any]) -> str:
    """JSON-текст манифеста как в ``plugin.json`` (``indent=2``, UTF-8, ``\\n``)."""
    return serialize_manifest_json(manifest)


# ---------------------------------------------------------------------------
# Общие проверки
# ---------------------------------------------------------------------------


def share_file_name(plugin_id: str, version: str) -> str:
    """Имя файла для шаринга: ``<id>-<версия>.deckplugin`` (версия санитизируется)."""
    pid = str(plugin_id or "").strip().lower()
    if not PLUGIN_ID_RE.match(pid):
        pid = slugify_plugin_text(pid, fallback="plugin")
    ver = str(version or "").strip()
    ver = re.sub(r"[^0-9A-Za-z._+-]+", "_", ver)
    ver = ver.strip("._")[:32] or "0"
    return f"{pid}-{ver}{EXPORT_SUFFIX}"


def _is_within(base: str, path: str) -> bool:
    try:
        common = os.path.commonpath([base, path])
    except ValueError:
        return False
    return os.path.normcase(common) == os.path.normcase(base)


def _validate_member_name(name: str) -> tuple[str, bool]:
    """Проверить имя файла/папки в архиве; вернуть ``(имя без '/', это_папка)``."""
    raw = str(name or "")
    bad = PluginError(f"Найден недопустимый путь {raw or '<пусто>'} — архив отклонён целиком.")
    if not raw:
        raise bad
    if "\x00" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise bad
    if raw.startswith("/") or raw.startswith("\\") or "\\" in raw:
        raise bad
    if re.match(r"^[A-Za-z]:", raw):
        raise bad
    is_dir = raw.endswith("/")
    trimmed = raw.rstrip("/") if is_dir else raw
    if not trimmed:
        raise bad
    for part in trimmed.split("/"):
        if part in ("", ".", ".."):
            raise bad
        if part != part.rstrip(" ."):
            raise bad
        stem = part.split(".", 1)[0].casefold()
        if stem in _WINDOWS_RESERVED:
            raise bad
    if len(trimmed) > MAX_PATH_CHARS:
        raise PluginError(
            f"Слишком длинный путь в архиве ({len(trimmed)} символов, максимум {MAX_PATH_CHARS}): "
            f"{trimmed[:60]}…"
        )
    return trimmed, is_dir


def _per_file_limit(name: str) -> tuple[int, str]:
    lower = name.casefold()
    if lower == _MANIFEST_NAME:
        return MAX_MANIFEST_BYTES, "256 КБ"
    if lower == _README_NAME:
        return MAX_README_BYTES, "64 КБ"
    if lower == _PREVIEW_NAME:
        return MAX_PREVIEW_BYTES, "512 КБ"
    return MAX_FILE_BYTES, "1 МБ"


def _decode_and_parse_manifest(data: bytes) -> tuple[dict[str, Any], PluginManifest]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PluginError(f"Не удалось прочитать plugin.json: {exc}") from None
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PluginError(f"plugin.json: некорректный JSON ({exc.msg})") from None
    try:
        manifest = parse_plugin_manifest(raw)
    except PluginError as exc:
        raise PluginError(str(exc)) from None
    return raw, manifest


# ---------------------------------------------------------------------------
# Экспорт
# ---------------------------------------------------------------------------


@dataclass
class _ShareBuild:
    data: bytes
    entries: list[str]
    skipped: list[str]
    readme_generated: bool
    preview_included: bool
    manifest: PluginManifest


def _zip_info(name: str) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(filename=name, date_time=_FIXED_ZIP_DATE)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.create_system = 3
    info.external_attr = 0o100644 << 16
    return info


def _read_regular_file(path: str, limit: int) -> Optional[bytes]:
    """Прочитать обычный файл (не ссылку) не больше ``limit`` байт; иначе ``None``."""
    if os.path.islink(path) or not os.path.isfile(path):
        return None
    try:
        if os.path.getsize(path) > limit:
            return None
        with open(path, "rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return None
    if len(data) > limit:
        return None
    return data


def _build_share(folder: str) -> _ShareBuild:
    folder_abs = os.path.abspath(os.fspath(folder))
    if os.path.islink(folder_abs):
        raise PluginError("Папка плагина не может быть символической ссылкой")
    if not os.path.isdir(folder_abs):
        raise PluginError(f"Папка плагина не найдена: {folder_abs}")
    manifest = load_plugin_manifest(folder_abs)
    manifest_path = os.path.join(folder_abs, _MANIFEST_NAME)
    if os.path.islink(manifest_path):
        raise PluginError("plugin.json не должен быть символической ссылкой")
    try:
        with open(manifest_path, "rb") as fh:
            manifest_bytes = fh.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise PluginError(f"не удалось прочитать plugin.json: {exc}") from None
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
        )
    raw_manifest = json.loads(manifest_bytes.decode("utf-8-sig"))

    entries: list[tuple[str, bytes]] = [(_MANIFEST_NAME, manifest_bytes)]
    skipped: list[str] = []

    # --- README.md (как есть, либо генерируется)
    readme_bytes: Optional[bytes] = None
    readme_path = os.path.join(folder_abs, _README_NAME)
    if os.path.islink(readme_path):
        skipped.append("README.md (символическая ссылка — сгенерирован новый)")
    elif os.path.isfile(readme_path):
        readme_bytes = _read_regular_file(readme_path, MAX_README_BYTES)
        if readme_bytes is None:
            skipped.append("README.md (превышен лимит 64 КБ — сгенерирован новый)")
    readme_generated = False
    if readme_bytes is None:
        readme_bytes = generate_readme(raw_manifest).encode("utf-8")
        readme_generated = True
    entries.append((_README_NAME, readme_bytes))

    # --- preview.png (необязателен)
    preview_included = False
    preview_path = os.path.join(folder_abs, _PREVIEW_NAME)
    if os.path.islink(preview_path):
        skipped.append("preview.png (символическая ссылка)")
    elif os.path.isfile(preview_path):
        preview_bytes = _read_regular_file(preview_path, MAX_PREVIEW_BYTES)
        if preview_bytes is None:
            skipped.append("preview.png (превышен лимит 512 КБ)")
        elif not preview_bytes.startswith(_PNG_SIGNATURE):
            skipped.append("preview.png (не PNG-изображение)")
        else:
            entries.append((_PREVIEW_NAME, preview_bytes))
            preview_included = True

    # --- прочие безопасные файлы
    others: list[tuple[str, bytes]] = []
    for dirpath, dirnames, filenames in os.walk(folder_abs, topdown=True, followlinks=False):
        keep: list[str] = []
        for dirname in sorted(dirnames):
            full = os.path.join(dirpath, dirname)
            rel = os.path.relpath(full, folder_abs).replace(os.sep, "/")
            if os.path.islink(full):
                skipped.append(f"{rel} (символическая ссылка)")
                continue
            keep.append(dirname)
        dirnames[:] = keep
        for filename in sorted(filenames):
            full = os.path.join(dirpath, filename)
            rel = os.path.relpath(full, folder_abs).replace(os.sep, "/")
            if rel in (_MANIFEST_NAME, _README_NAME, _PREVIEW_NAME):
                continue
            if os.path.islink(full):
                skipped.append(f"{rel} (символическая ссылка)")
                continue
            if not os.path.isfile(full):
                skipped.append(f"{rel} (не обычный файл)")
                continue
            try:
                checked, is_dir = _validate_member_name(rel)
            except PluginError:
                skipped.append(f"{rel} (недопустимое имя)")
                continue
            if is_dir:
                continue
            if checked.casefold().endswith(_NESTED_ARCHIVE_SUFFIXES):
                skipped.append(f"{checked} (вложенный архив)")
                continue
            try:
                size = os.path.getsize(full)
            except OSError:
                skipped.append(f"{checked} (не удалось прочитать)")
                continue
            if size > MAX_FILE_BYTES:
                skipped.append(f"{checked} (превышен лимит)")
                continue
            file_bytes = _read_regular_file(full, MAX_FILE_BYTES)
            if file_bytes is None:
                skipped.append(f"{checked} (превышен лимит)")
                continue
            others.append((checked, file_bytes))
    others.sort(key=lambda item: item[0].casefold())

    total_unpacked = sum(len(data) for _, data in entries)
    for rel, file_bytes in others:
        if len(entries) >= MAX_FILES:
            skipped.append(f"{rel} (превышен лимит файлов: максимум {MAX_FILES})")
            continue
        if total_unpacked + len(file_bytes) > MAX_UNPACKED_BYTES:
            skipped.append(f"{rel} (превышен общий размер 10 МБ)")
            continue
        entries.append((rel, file_bytes))
        total_unpacked += len(file_bytes)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, payload in entries:
            zf.writestr(_zip_info(name), payload)
    data = buffer.getvalue()
    if len(data) > MAX_PACKAGE_BYTES:
        raise PluginError(
            "Архив плагина больше 1 МБ — уменьшите команды или уберите лишние файлы"
        )
    return _ShareBuild(
        data=data,
        entries=[name for name, _ in entries],
        skipped=skipped,
        readme_generated=readme_generated,
        preview_included=preview_included,
        manifest=manifest,
    )


def build_share_zip(folder: str) -> bytes:
    """Собрать детерминированный ``.deckplugin`` (ZIP) в память."""
    return _build_share(folder).data


def export_plugin(folder: str, dest_path: str) -> ExportResult:
    """Сохранить плагин в файл ``.deckplugin`` (атомарно) и вернуть :class:`ExportResult`."""
    built = _build_share(folder)
    dest = os.path.abspath(os.fspath(dest_path))
    file_name = os.path.basename(dest)
    parent = os.path.dirname(dest) or "."
    tmp_path = ""
    try:
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="share.", suffix=".tmp", dir=parent)
        with os.fdopen(fd, "wb") as fh:
            fh.write(built.data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest)
        tmp_path = ""
    except OSError as exc:
        raise PluginError(f"Не удалось сохранить файл: {exc}") from None
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return ExportResult(
        dest_path=dest,
        file_name=file_name,
        size=len(built.data),
        entries=list(built.entries),
        skipped=list(built.skipped),
        readme_generated=built.readme_generated,
        preview_included=built.preview_included,
        manifest=built.manifest,
    )


# ---------------------------------------------------------------------------
# Проверка (импорт в память, без записи на диск)
# ---------------------------------------------------------------------------


def _read_zip_entry(
    zf: zipfile.ZipFile, info: zipfile.ZipInfo, name: str, limit: int, label: str
) -> bytes:
    try:
        with zf.open(info, "r") as fh:
            chunk = fh.read(limit + 1)
    except (zipfile.BadZipFile, RuntimeError, OSError, EOFError, zlib.error) as exc:
        raise PluginError(f"Не удалось прочитать {name} из архива: {exc}") from None
    if len(chunk) > limit:
        raise PluginError(f"Файл {name} слишком большой (лимит: {label}).")
    return chunk


def _inspect_zip(data: bytes, source_path: str, source_name: str, size: int) -> ImportPreview:
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, ValueError):
        raise PluginError("Не удалось прочитать архив: файл не является ZIP-архивом.") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES * 4:
            raise PluginError(f"В архиве больше {MAX_FILES} файлов.")
        seen: dict[str, bool] = {}
        file_entries: list[tuple[zipfile.ZipInfo, str]] = []
        total_declared = 0
        for info in infos:
            if info.flag_bits & 0x1:
                raise PluginError("Архив защищён паролем — это не поддерживается.")
            # orig_filename — «сырое» имя из архива: zipfile на Windows заменяет
            # обратные слэши в filename на «/», поэтому проверяем исходное имя.
            raw_member_name = getattr(info, "orig_filename", "") or info.filename
            if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                raise PluginError(
                    f"Неподдерживаемый способ сжатия в архиве ({raw_member_name}): "
                    "разрешены только stored и deflate."
                )
            name, is_dir = _validate_member_name(raw_member_name)
            key = name.casefold()
            if key in seen:
                raise PluginError(f"Архив содержит повторяющиеся имена файлов: {name}")
            seen[key] = is_dir
            mode = info.external_attr >> 16
            if stat.S_ISLNK(mode):
                raise PluginError(f"Символические ссылки в архиве запрещены: {name}")
            fmt = stat.S_IFMT(mode)
            if fmt not in (0, stat.S_IFREG, stat.S_IFDIR):
                raise PluginError(f"Специальные файлы в архиве запрещены: {name}")
            if is_dir:
                continue
            if fmt == stat.S_IFDIR:
                raise PluginError(
                    f"Найден недопустимый путь {raw_member_name} — архив отклонён целиком."
                )
            if name.casefold().endswith(_NESTED_ARCHIVE_SUFFIXES):
                raise PluginError(f"Вложенные архивы запрещены: {name}")
            limit, label = _per_file_limit(name)
            if info.file_size > limit:
                if name == _MANIFEST_NAME:
                    raise PluginError(
                        f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
                    )
                raise PluginError(f"Файл {name} слишком большой (лимит: {label}).")
            total_declared += int(info.file_size)
            if total_declared > MAX_UNPACKED_BYTES:
                raise PluginError(
                    "Распакованный размер больше 10 МБ (лимит 10 МБ; один файл — до 1 МБ)."
                )
            file_entries.append((info, name))
        if len(file_entries) > MAX_FILES:
            raise PluginError(f"В архиве больше {MAX_FILES} файлов.")

        by_name = {name: info for info, name in file_entries}
        file_keys_cf = {name.casefold() for name in by_name}
        # Файл не может быть одновременно папкой для другого файла (a и a/b).
        for name in by_name:
            parts = name.split("/")
            for depth in range(1, len(parts)):
                prefix = "/".join(parts[:depth]).casefold()
                if (prefix in seen and not seen[prefix]) or prefix in file_keys_cf:
                    raise PluginError(f"Конфликт имён файлов в архиве: {prefix} и {name}")

        if _MANIFEST_NAME not in by_name:
            raise PluginError("В архиве нет plugin.json — это не плагин DeckDeck.")
        manifest_bytes = _read_zip_entry(
            zf, by_name[_MANIFEST_NAME], _MANIFEST_NAME, MAX_MANIFEST_BYTES, "256 КБ"
        )
        raw_manifest, manifest = _decode_and_parse_manifest(manifest_bytes)

        readme_text: Optional[str] = None
        readme_bytes: Optional[bytes] = None
        if _README_NAME in by_name:
            readme_bytes = _read_zip_entry(
                zf, by_name[_README_NAME], _README_NAME, MAX_README_BYTES, "64 КБ"
            )
            readme_text = readme_bytes.decode("utf-8-sig", errors="replace")

        preview_png: Optional[bytes] = None
        if _PREVIEW_NAME in by_name:
            preview_png = _read_zip_entry(
                zf, by_name[_PREVIEW_NAME], _PREVIEW_NAME, MAX_PREVIEW_BYTES, "512 КБ"
            )
            if not preview_png.startswith(_PNG_SIGNATURE):
                raise PluginError("preview.png не является PNG-изображением.")

        files: list[ArchiveFile] = []
        for info, name in file_entries:
            if name in (_MANIFEST_NAME, _README_NAME, _PREVIEW_NAME):
                continue
            payload = _read_zip_entry(zf, info, name, MAX_FILE_BYTES, "1 МБ")
            files.append(ArchiveFile(name=name, size=len(payload), data=payload))

    return ImportPreview(
        source_path=source_path,
        source_name=source_name,
        is_zip=True,
        size=size,
        manifest=manifest,
        raw_manifest=raw_manifest,
        manifest_bytes=manifest_bytes,
        readme=readme_text,
        preview_png=preview_png,
        files=files,
        errors=[],
        readme_bytes=readme_bytes,
    )


def inspect_deckplugin(path: str) -> ImportPreview:
    """Проверить ``.deckplugin`` (ZIP) или одиночный ``plugin.json`` без записи на диск."""
    source = os.path.abspath(os.fspath(path))
    if not os.path.exists(source):
        raise PluginError(f"Файл не найден: {source}")
    if not os.path.isfile(source):
        raise PluginError("Ожидается файл .deckplugin или plugin.json")
    try:
        size = os.path.getsize(source)
    except OSError as exc:
        raise PluginError(f"Не удалось прочитать файл: {exc}") from None
    source_name = os.path.basename(source)
    lower = source_name.casefold()
    try:
        is_zip = zipfile.is_zipfile(source)
    except OSError as exc:
        raise PluginError(f"Не удалось прочитать файл: {exc}") from None
    if is_zip:
        if size > MAX_PACKAGE_BYTES:
            raise PluginError("Файл больше 1 МБ — это не .deckplugin.")
        try:
            with open(source, "rb") as fh:
                data = fh.read(MAX_PACKAGE_BYTES + 1)
        except OSError as exc:
            raise PluginError(f"Не удалось прочитать файл: {exc}") from None
        if len(data) > MAX_PACKAGE_BYTES:
            raise PluginError("Файл больше 1 МБ — это не .deckplugin.")
        return _inspect_zip(data, source, source_name, size)
    if lower.endswith(EXPORT_SUFFIX) or lower.endswith(".zip"):
        raise PluginError("Не удалось прочитать архив: файл не является ZIP-архивом.")
    if lower != _MANIFEST_NAME and not lower.endswith(".json"):
        raise PluginError("Ожидается файл .deckplugin или plugin.json")
    if size > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
        )
    try:
        with open(source, "rb") as fh:
            raw_bytes = fh.read(MAX_MANIFEST_BYTES + 1)
    except OSError as exc:
        raise PluginError(f"Не удалось прочитать файл: {exc}") from None
    if len(raw_bytes) > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
        )
    raw, manifest = _decode_and_parse_manifest(raw_bytes)
    return ImportPreview(
        source_path=source,
        source_name=source_name,
        is_zip=False,
        size=size,
        manifest=manifest,
        raw_manifest=raw,
        manifest_bytes=raw_bytes,
        readme=None,
        preview_png=None,
        files=[],
        errors=[],
        readme_bytes=None,
    )


# ---------------------------------------------------------------------------
# Установка
# ---------------------------------------------------------------------------


def default_state_store_for(plugins_dir: str) -> PluginStateStore:
    """Хранилище состояния рядом с папкой плагинов (``<parent>/plugins_state.json``)."""
    base = os.path.abspath(os.fspath(plugins_dir))
    parent = os.path.dirname(base)
    if not parent or os.path.normcase(parent) == os.path.normcase(base):
        return PluginStateStore()
    return PluginStateStore(os.path.join(parent, "plugins_state.json"))


def _safe_relative_file(name: str) -> str:
    checked, is_dir = _validate_member_name(name)
    if is_dir:
        raise PluginError(f"Найден недопустимый путь {name} — архив отклонён целиком.")
    if checked.casefold() in (_MANIFEST_NAME, _README_NAME, _PREVIEW_NAME):
        raise PluginError(f"Недопустимое имя файла в архиве: {checked}")
    if checked.casefold().endswith(_NESTED_ARCHIVE_SUFFIXES):
        raise PluginError(f"Вложенные архивы запрещены: {checked}")
    return checked


def install_deckplugin(
    preview: ImportPreview,
    plugins_dir: str,
    *,
    mode: str = "install",
    new_id: Optional[str] = None,
    enable: bool = False,
    state_store: Optional[PluginStateStore] = None,
) -> InstallResult:
    """Установить проверенный плагин в ``plugins_dir`` (атомарно, через staging).

    ``mode``: ``"install"`` (новый id, конфликт → ошибка), ``"replace"``
    (заменить папку, сохранив состояние «включён»), ``"rename"`` (установить
    под другим id: ``new_id`` или следующий свободный ``<id>-2``, ``id`` в
    манифесте переписывается).
    """
    if not isinstance(preview, ImportPreview):
        raise PluginError("Ожидается результат проверки архива (ImportPreview)")
    if mode not in ("install", "replace", "rename"):
        raise PluginError(f"Неизвестный режим установки: {mode!r}")
    base = os.path.abspath(os.fspath(plugins_dir))
    raw = copy.deepcopy(preview.raw_manifest)
    original_id = preview.manifest.id
    if mode == "rename":
        if new_id is None:
            target_id = unique_plugin_id(base, original_id)
        else:
            target_id = str(new_id).strip().lower()
            if not PLUGIN_ID_RE.match(target_id):
                raise PluginError(
                    "ID плагина: 2–64 символа, строчные латинские буквы, цифры, «.», «_», «-»; "
                    "начинается с буквы или цифры"
                )
        raw["id"] = target_id
    else:
        target_id = original_id
        if new_id is not None and str(new_id).strip().lower() != target_id:
            raise PluginError("Новый id допустим только в режиме «Установить как …»")
    try:
        manifest_check = parse_plugin_manifest(raw)
    except PluginError as exc:
        raise PluginError(str(exc)) from None
    if manifest_check.id != target_id:
        raise PluginError("Некорректный id плагина после переименования")
    target_dir = os.path.join(base, target_id)
    if not _is_within(base, target_dir) or os.path.normcase(target_dir) == os.path.normcase(base):
        raise PluginError("Папка плагина должна находиться внутри папки плагинов")
    exists = os.path.lexists(target_dir)
    if exists and (os.path.islink(target_dir) or not os.path.isdir(target_dir)):
        raise PluginError(f"Путь «{target_id}» уже занят файлом или ссылкой")
    if mode == "install" and exists:
        raise PluginError(
            f"Плагин с id «{target_id}» уже установлен — выберите «Заменить» или "
            f"«Установить как {unique_plugin_id(base, target_id)}»"
        )
    if mode == "rename" and exists:
        raise PluginError(f"ID «{target_id}» уже занят — выберите другой")

    store = state_store if state_store is not None else default_state_store_for(base)
    previous_enabled = False
    if mode == "replace" and exists:
        try:
            previous_enabled = bool(store.is_enabled(target_id))
        except Exception:  # noqa: BLE001
            previous_enabled = False
    new_enabled = bool(enable or previous_enabled)

    manifest_bytes = serialize_manifest_json(raw).encode("utf-8")
    if len(manifest_bytes) > MAX_MANIFEST_BYTES:
        raise PluginError(
            f"plugin.json слишком большой (максимум {MAX_MANIFEST_BYTES // 1024} КБ)"
        )
    if preview.readme_bytes is not None:
        readme_bytes = preview.readme_bytes
    elif preview.readme is not None:
        readme_bytes = preview.readme.encode("utf-8")
    else:
        readme_bytes = generate_readme(raw).encode("utf-8")
    if len(readme_bytes) > MAX_README_BYTES:
        raise PluginError("README.md слишком большой (лимит: 64 КБ).")
    if preview.preview_png is not None:
        if len(preview.preview_png) > MAX_PREVIEW_BYTES:
            raise PluginError("Файл preview.png слишком большой (лимит: 512 КБ).")
        if not preview.preview_png.startswith(_PNG_SIGNATURE):
            raise PluginError("preview.png не является PNG-изображением.")
    if len(preview.files) + 3 > MAX_FILES:
        raise PluginError(f"В архиве больше {MAX_FILES} файлов.")
    total_size = len(manifest_bytes) + len(readme_bytes) + (
        len(preview.preview_png) if preview.preview_png is not None else 0
    )
    for item in preview.files:
        if len(item.data) > MAX_FILE_BYTES:
            raise PluginError(f"Файл {item.name} слишком большой (лимит: 1 МБ).")
        total_size += len(item.data)
    if total_size > MAX_UNPACKED_BYTES:
        raise PluginError(
            "Распакованный размер больше 10 МБ (лимит 10 МБ; один файл — до 1 МБ)."
        )

    try:
        os.makedirs(base, exist_ok=True)
        staging = tempfile.mkdtemp(prefix=f".tmp-{target_id}-", dir=base)
    except OSError as exc:
        raise PluginError(f"Не удалось создать папку плагина «{target_id}»: {exc}") from None
    backup: Optional[str] = None
    try:
        try:
            with open(os.path.join(staging, _MANIFEST_NAME), "wb") as fh:
                fh.write(manifest_bytes)
            with open(os.path.join(staging, _README_NAME), "wb") as fh:
                fh.write(readme_bytes)
            if preview.preview_png is not None:
                with open(os.path.join(staging, _PREVIEW_NAME), "wb") as fh:
                    fh.write(preview.preview_png)
            for item in preview.files:
                rel = _safe_relative_file(item.name)
                dest = os.path.abspath(os.path.join(staging, *rel.split("/")))
                if not _is_within(staging, dest) or os.path.normcase(dest) == os.path.normcase(staging):
                    raise PluginError(
                        f"Найден недопустимый путь {item.name} — архив отклонён целиком."
                    )
                parent_dir = os.path.dirname(dest)
                os.makedirs(parent_dir, exist_ok=True)
                if os.path.isdir(dest):
                    raise PluginError(f"Конфликт имён файлов в архиве: {item.name}")
                with open(dest, "xb") as fh:
                    fh.write(item.data)
            if exists:
                backup = os.path.join(base, f".old-{target_id}-{secrets.token_hex(4)}")
                os.replace(target_dir, backup)
                try:
                    os.replace(staging, target_dir)
                except OSError:
                    # Возвращаем старую папку на место.
                    try:
                        os.replace(backup, target_dir)
                        backup = None
                    except OSError:
                        pass
                    raise
                staging = ""
                if backup:
                    shutil.rmtree(backup, ignore_errors=True)
                    backup = None
            else:
                os.replace(staging, target_dir)
                staging = ""
        except PluginError:
            raise
        except OSError as exc:
            raise PluginError(f"Не удалось установить плагин «{target_id}»: {exc}") from None
    finally:
        if staging:
            shutil.rmtree(staging, ignore_errors=True)
        if backup and os.path.lexists(backup) and os.path.lexists(target_dir):
            # target уже на месте (успех или откат) — подчищаем резервную копию
            if os.path.isdir(backup) and not os.path.islink(backup):
                shutil.rmtree(backup, ignore_errors=True)

    store.set_enabled(target_id, new_enabled)
    return InstallResult(
        plugin_id=target_id,
        name=manifest_check.name,
        path=target_dir,
        enabled=new_enabled,
        mode=mode,
        replaced=bool(exists),
    )
