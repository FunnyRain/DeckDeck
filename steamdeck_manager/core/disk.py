"""Анализ дискового пространства Steam Deck.

* :meth:`DiskAnalyzer.get_overview` — общий объём/занято/свободно (``df -Pk /home``)
  и размеры основных категорий (``du -sk``) одним SSH-вызовом;
* :meth:`DiskAnalyzer.get_largest` — крупнейшие элементы каталога;
* :meth:`DiskAnalyzer.clean` — безопасная очистка содержимого «мусорных»
  категорий (shadercache / downloading / depotcache), сам каталог остаётся.
"""

from __future__ import annotations

import os
import posixpath
import shlex
from dataclasses import dataclass
from typing import Iterable, Optional

from .ssh_client import CommandResult, DeckSSHError, DeckSSH

__all__ = [
    "DiskCategory",
    "DiskEntry",
    "DiskChild",
    "DiskAnalyzer",
    "CATEGORY_DEFS",
    "category_defs",
    "parse_df_output",
    "parse_du_output",
    "build_overview_command",
    "parse_overview_output",
    "build_largest_command",
    "build_clean_command",
    "build_children_command",
    "parse_children_output",
]

#: (key, label, путь относительно ~, можно ли очищать)
CATEGORY_DEFS: tuple[tuple[str, str, str, bool], ...] = (
    ("games", "Игры Steam", ".local/share/Steam/steamapps/common", False),
    ("compatdata", "Proton-префиксы", ".local/share/Steam/steamapps/compatdata", False),
    ("shadercache", "Кэш шейдеров", ".local/share/Steam/steamapps/shadercache", True),
    ("downloading", "Недокачанное", ".local/share/Steam/steamapps/downloading", True),
    ("depotcache", "Кэш загрузок Steam", ".local/share/Steam/depotcache", True),
    ("userdata", "Данные Steam (userdata)", ".local/share/Steam/userdata", False),
    ("downloads", "Загрузки", "Downloads", False),
    ("desktop", "Рабочий стол", "Desktop", False),
    ("pictures", "Изображения", "Pictures", False),
)

_KB_PER_GB = 1024.0 * 1024.0


@dataclass
class DiskCategory:
    """Категория дискового пространства (папка на Deck)."""

    key: str
    label: str
    path: str
    size_bytes: int
    exists: bool
    cleanable: bool


@dataclass
class DiskEntry:
    """Элемент списка «крупнейших папок»."""

    path: str
    name: str
    size_bytes: int
    is_dir: bool


@dataclass
class DiskChild:
    """Непосредственный ребёнок каталога (для Treemap / ленивого обхода)."""

    name: str
    path: str
    is_dir: bool
    size_bytes: int


def category_defs(home: str) -> list[DiskCategory]:
    """Описать категории диска для домашнего каталога ``home`` (без размеров)."""
    home_norm = posixpath.normpath(home)
    result: list[DiskCategory] = []
    for key, label, relative, cleanable in CATEGORY_DEFS:
        result.append(
            DiskCategory(
                key=key,
                label=label,
                path=posixpath.join(home_norm, relative),
                size_bytes=0,
                exists=False,
                cleanable=cleanable,
            )
        )
    return result


def parse_df_output(text: str) -> dict:
    """Разобрать вывод ``df -Pk /home`` в ``{"total_gb", "used_gb", "free_gb"}``.

    Значения — в ГиБ (1024³), округлены до 0.01; при ошибке разбора — ``None``.
    """
    result: dict = {"total_gb": None, "used_gb": None, "free_gb": None}
    for raw_line in reversed((text or "").splitlines()):
        fields = raw_line.split()
        if len(fields) < 5:
            continue
        try:
            total_kb = int(fields[1])
            used_kb = int(fields[2])
            avail_kb = int(fields[3])
        except ValueError:
            continue  # заголовок или мусор
        if total_kb < 0 or used_kb < 0 or avail_kb < 0:
            continue
        result["total_gb"] = round(total_kb / _KB_PER_GB, 2)
        result["used_gb"] = round(used_kb / _KB_PER_GB, 2)
        result["free_gb"] = round(avail_kb / _KB_PER_GB, 2)
        break
    return result


def build_overview_command(categories: Iterable[DiskCategory]) -> str:
    """Собрать shell-команду обзора: ``df`` + ``du -sk`` по каждой категории.

    Формат вывода: строки ``@@DF@@<строка df>`` и ``@@CAT@@<key>|<exists 0/1>|<size_kb>``.
    """
    parts = ["df -Pk /home 2>/dev/null | sed 's/^/@@DF@@/'"]
    for cat in categories:
        q_path = shlex.quote(cat.path)
        q_key = shlex.quote(cat.key)
        parts.append(
            f"if [ -d {q_path} ]; then "
            f"SZ=\"$(du -sk -- {q_path} 2>/dev/null | awk '{{print $1}}' | head -n 1)\"; "
            f"printf '@@CAT@@%s|1|%s\\n' {q_key} \"${{SZ:-0}}\"; "
            f"else printf '@@CAT@@%s|0|0\\n' {q_key}; fi"
        )
    return "\n".join(parts)


def parse_overview_output(
    stdout: str, categories: Optional[Iterable[DiskCategory]] = None
) -> dict:
    """Разобрать вывод :func:`build_overview_command` в результат ``get_overview``.

    ``categories`` — исходные описания категорий (из :func:`category_defs`);
    если не переданы, категории строятся по ключам из вывода (label=key, path="").
    Возвращает ``{"total_gb", "used_gb", "free_gb", "categories"}``.
    """
    df_lines: list[str] = []
    parsed_cats: dict[str, tuple[bool, int]] = {}
    order: list[str] = []
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("@@DF@@"):
            df_lines.append(line[len("@@DF@@"):])
        elif line.startswith("@@CAT@@"):
            value = line[len("@@CAT@@"):]
            parts = value.split("|")
            if not parts or not parts[0].strip():
                continue
            key = parts[0].strip()
            try:
                exists = bool(int(parts[1])) if len(parts) > 1 else False
            except ValueError:
                exists = False
            try:
                size_kb = max(int(parts[2]), 0) if len(parts) > 2 else 0
            except ValueError:
                size_kb = 0
            if key not in parsed_cats:
                order.append(key)
            parsed_cats[key] = (exists, size_kb)

    df_info = parse_df_output("\n".join(df_lines))
    result_cats: list[DiskCategory] = []
    if categories is not None:
        # Строго заданный список категорий; неизвестные ключи из вывода игнорируются.
        for cat in categories:
            exists, size_kb = parsed_cats.get(cat.key, (False, 0))
            result_cats.append(
                DiskCategory(
                    key=cat.key,
                    label=cat.label,
                    path=cat.path,
                    size_bytes=size_kb * 1024,
                    exists=exists,
                    cleanable=cat.cleanable,
                )
            )
    else:
        # Категории строятся по ключам из вывода (label=key, path="").
        for key in order:
            exists, size_kb = parsed_cats[key]
            result_cats.append(
                DiskCategory(
                    key=key,
                    label=key,
                    path="",
                    size_bytes=size_kb * 1024,
                    exists=exists,
                    cleanable=False,
                )
            )
    return {
        "total_gb": df_info["total_gb"],
        "used_gb": df_info["used_gb"],
        "free_gb": df_info["free_gb"],
        "categories": result_cats,
    }


def parse_du_output(text: str) -> list[DiskEntry]:
    """Разобрать вывод ``du -sk`` (``"<size_kb>\\t<path>"``) в список :class:`DiskEntry`.

    Поддерживаются пути с пробелами (разделитель — таб; если таба нет, размер
    отделяется первым пробелом). ``name`` — basename пути, ``is_dir=True``.
    """
    entries: list[DiskEntry] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        if "\t" in line:
            size_part, path = line.split("\t", 1)
        else:
            pieces = line.strip().split(None, 1)
            if len(pieces) != 2:
                continue
            size_part, path = pieces
        path = path.rstrip("\r")
        # В конце пути может не быть разделителя; пробелы внутри пути сохраняем.
        if not path:
            continue
        try:
            size_kb = int(size_part.strip())
        except ValueError:
            continue
        if size_kb < 0:
            continue
        stripped = path.rstrip("/")
        name = posixpath.basename(stripped) if stripped else path
        entries.append(
            DiskEntry(path=path, name=name, size_bytes=size_kb * 1024, is_dir=True)
        )
    return entries


def build_largest_command(path: str, limit: int) -> str:
    """Shell-команда top-N крупнейших элементов каталога ``path`` (bash-совместимая)."""
    norm = posixpath.normpath(path)
    if norm == "/":
        prefix = "/"
    else:
        prefix = shlex.quote(norm) + "/"
    return (
        f"du -sk -- {prefix}* {prefix}.[!.]* {prefix}..?* 2>/dev/null "
        f"| sort -rn | head -n {int(limit)}"
    )


def build_clean_command(path: str) -> str:
    """Shell-команда очистки содержимого каталога (сам каталог остаётся)."""
    return f"find {shlex.quote(path)} -mindepth 1 -maxdepth 1 -exec rm -rf -- {{}} +"


def build_children_command(path: str) -> str:
    """Shell-команда обхода непосредственных детей каталога ``path``.

    Для каждого ребёнка (включая скрытые, без ``.`` и ``..``) печатается строка
    ``"<d|f>\\t<bytes>\\t<fullpath>"``: каталог (не ссылка) — ``du -sk`` × 1024,
    файл/ссылка — ``stat -c %s`` (при ошибке 0). Ошибки отдельных элементов
    подавляются; отсутствующий каталог даёт пустой вывод и код 0.
    """
    norm = posixpath.normpath(path)
    quoted = shlex.quote(norm)
    return (
        f"P={quoted}; cd -- \"$P\" 2>/dev/null || exit 0; "
        'B="${P%/}"; '
        'for p in "$B"/* "$B"/.[!.]* "$B"/..?*; do '
        '[ -e "$p" ] || continue; '
        'if [ -d "$p" ] && [ ! -L "$p" ]; then '
        'sz=$(du -sk -- "$p" 2>/dev/null | cut -f1); '
        "[ -n \"$sz\" ] && printf 'd\\t%s\\t%s\\n' \"$((sz*1024))\" \"$p\"; "
        "else "
        'sz=$(stat -c %s -- "$p" 2>/dev/null || echo 0); '
        "printf 'f\\t%s\\t%s\\n' \"$sz\" \"$p\"; "
        "fi; done"
    )


def parse_children_output(stdout: str) -> list[DiskChild]:
    """Разобрать вывод :func:`build_children_command` в список :class:`DiskChild`.

    Строки вида ``"d\\t<bytes>\\t<fullpath>"`` или ``"f\\t<bytes>\\t<fullpath>"``;
    некорректные строки (не тот тип, нечисловой/отрицательный размер, пустой
    путь) пропускаются. Сортировка: по ``size_bytes`` по убыванию, при
    равенстве — по ``name.casefold()`` (и пути для полной детерминированности).
    """
    children: list[DiskChild] = []
    for raw_line in (stdout or "").splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        kind, size_text, path = parts
        kind = kind.strip().lower()
        if kind not in ("d", "f"):
            continue
        path = path.rstrip("\r\n")
        if not path.strip():
            continue
        try:
            size_bytes = int(size_text.strip())
        except ValueError:
            continue
        if size_bytes < 0:
            continue
        stripped = path.rstrip("/")
        name = posixpath.basename(stripped) if stripped else path
        children.append(
            DiskChild(
                name=name,
                path=path,
                is_dir=(kind == "d"),
                size_bytes=size_bytes,
            )
        )
    children.sort(key=lambda child: (-child.size_bytes, child.name.casefold(), child.path))
    return children


class DiskAnalyzer:
    """Анализ диска и безопасная очистка кэшей Steam Deck."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh

    def _resolve_path(self, path: str) -> str:
        """Раскрыть ``~``/``~/...`` и относительные пути от домашнего каталога."""
        home = self.ssh.home_dir()
        raw = os.fspath(path) if path is not None else "~"
        raw = raw.strip()
        if raw in ("", "~"):
            return posixpath.normpath(home)
        if raw.startswith("~/"):
            raw = raw[2:]
        norm = posixpath.normpath(raw)
        if not norm.startswith("/"):
            norm = posixpath.normpath(posixpath.join(home, norm))
        return norm

    def get_overview(self) -> dict:
        """Обзор диска: ``{"total_gb", "used_gb", "free_gb", "categories"}``.

        Raises:
            DeckSSHError / DeckConnectionError: ошибка выполнения команды.
        """
        categories = category_defs(self.ssh.home_dir())
        command = build_overview_command(categories)
        result = self.ssh.exec(command, timeout=120.0)
        return parse_overview_output(result.stdout, categories)

    def get_largest(self, path: str = "~", limit: int = 20) -> list[DiskEntry]:
        """Крупнейшие элементы каталога ``path`` (по убыванию размера).

        ``path`` может быть ``"~"``, ``"~/..."``, абсолютным или относительным
        (от домашнего каталога) путём на Deck. ``limit <= 0`` → ``[]``.
        """
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            limit_int = 20
        if limit_int <= 0:
            return []
        resolved = self._resolve_path(path)
        command = build_largest_command(resolved, limit_int)
        result = self.ssh.exec(command, timeout=300.0)
        return parse_du_output(result.stdout)

    def list_children(self, path: str = "~", limit: int = 250) -> list[DiskChild]:
        """Дети каталога ``path`` для Treemap (один SSH-вызов).

        Каталоги оцениваются через ``du -sk`` (байты), файлы/ссылки — через
        ``stat -c %s``. Поддерживаются ``"~"``, ``"~/..."``, абсолютные и
        относительные (от домашнего каталога) пути. Результат отсортирован по
        размеру по убыванию (при равенстве — по имени) и обрезан до ``limit``.
        ``limit <= 0`` → ``[]`` (команда не выполняется). Ошибки отдельных
        элементов игнорируются; недоступный/отсутствующий каталог → ``[]``.

        Raises:
            DeckSSHError / DeckConnectionError: ошибка выполнения SSH-команды.
        """
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            limit_int = 250
        if limit_int <= 0:
            return []
        resolved = self._resolve_path(path)
        command = build_children_command(resolved)
        result = self.ssh.exec(command, timeout=300.0)
        return parse_children_output(result.stdout)[:limit_int]

    def clean(self, key: str) -> CommandResult:
        """Очистить содержимое категории ``key`` (только ``cleanable=True``).

        Каталог категории остаётся на месте; удаляются все его элементы
        (``find ... -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +``).

        Raises:
            DeckSSHError: неизвестная категория или категория не предназначена
                для очистки (до выполнения команды).
        """
        categories = {cat.key: cat for cat in category_defs(self.ssh.home_dir())}
        cat = categories.get(str(key))
        if cat is None:
            raise DeckSSHError(f"Неизвестная категория диска: {key!r}")
        if not cat.cleanable:
            raise DeckSSHError(
                f"Категория «{cat.label}» не предназначена для очистки"
            )
        return self.ssh.exec(build_clean_command(cat.path), timeout=600.0)
