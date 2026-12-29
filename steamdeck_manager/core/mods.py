"""Универсальные моды для любых игр: каталог Nexus Mods (GraphQL) и установка архивов.

Каталог (запросы с ПК, без API-ключа):
* :func:`nexus_search_games` — поиск игр Nexus Mods;
* :func:`nexus_search_mods` — поиск модов (по игре или по всем играм);
* :func:`nexus_mod_details` — детали мода (описание как есть — BBCode/HTML);
* :func:`nexus_mod_url` — ссылка на страницу файлов мода;
* :func:`clean_bbcode_description` — очистка BBCode/HTML-описания до текста.

Установка архивов модов в папку любой игры на Deck:
* :class:`ModInstallRecord` / :class:`ModInstallStore` — журнал установок
  (``%APPDATA%\\SteamDeckManager\\mods_installed.json``);
* :func:`safe_extract_archive` — безопасная распаковка архива на ПК
  (zip/tar/tar.gz/tgz/tar.bz2/tar.xz — stdlib, .7z/.rar — через 7z.exe);
* :func:`install_mod_archive` — распаковать локально, поднять содержимое из
  единственной корневой папки, загрузить tar-потоком на Deck в
  ``game_dir/target_subdir`` и записать установку в журнал;
* :func:`uninstall_mod_record` — удалить файлы записи (только внутри
  ``target_dir``) через SFTP и подчистить опустевшие подкаталоги;
* :func:`find_latest_downloaded_archive` — последний скачанный архив в
  ``~/Downloads`` (опционально по ключевым словам);
* :func:`target_presets_for` — пресеты папки установки для игры;
* :func:`find_7zip` — поиск ``7z.exe`` для .7z/.rar.

Автодетект папки установки модов (SPEC_v8 §1):
* :class:`ModTargetSuggestion` — результат автодетекта (папка, подпись,
  причина, уверенность, кандидаты);
* :func:`build_target_scan_command` / :func:`parse_target_scan` — одна
  POSIX-sh команда сканирования папки игры на Deck и разбор её маркеров;
* :func:`suggest_mod_target` — чистая эвристика выбора папки по результатам
  сканирования (BepInEx, CET, REDengine, WoW, MelonLoader, Mods/Data, UE
  ``~mods``, Unity-фолбэк, пресеты);
* :func:`detect_mod_target` — скан через ``DeckSSH.exec`` с fallback без
  выбрасывания исключений.

Реальный Deck/сеть напрямую не используются — только переданный
:class:`DeckSSH` и stdlib ``urllib``.
"""

from __future__ import annotations

import errno
import html
import io
import json
import math
import os
import posixpath
import re
import shlex
import shutil
import socket
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

import paramiko

from .ssh_client import DeckConnectionError, DeckSSHError, DeckSSH

__all__ = [
    "ModsError",
    "NexusGame",
    "NexusMod",
    "nexus_search_games",
    "nexus_search_mods",
    "nexus_mod_details",
    "nexus_mod_url",
    "clean_bbcode_description",
    "ModInstallRecord",
    "ModInstallStore",
    "ModConflict",
    "ModInstallPreview",
    "preview_mod_archive",
    "find_7zip",
    "safe_extract_archive",
    "install_mod_archive",
    "uninstall_mod_record",
    "find_latest_downloaded_archive",
    "target_presets_for",
    "ModTargetSuggestion",
    "build_target_scan_command",
    "parse_target_scan",
    "suggest_mod_target",
    "detect_mod_target",
    "default_mods_store_path",
    "SEVEN_ZIP_CANDIDATES",
    "TARGET_SCAN_MISSING",
]

_GRAPHQL_URL = "https://api.nexusmods.com/v2/graphql"
_USER_AGENT = "DeckDeck/3.2 (Steam Deck Manager)"
_HTTP_TIMEOUT = 12.0

#: Таймаут загрузки tar-потока модов на Deck (секунды).
_UPLOAD_TIMEOUT = 300.0
_POLL_INTERVAL = 0.005

#: Относительный каталог резервных копий перезаписываемых файлов (в ~ на Deck).
_MOD_BACKUP_REL_DIR = ".local/share/deckdeck/mod_backups"
#: Таймауты операций безопасной установки/удаления (секунды).
_CONFLICT_SCAN_TIMEOUT = 15.0
_BACKUP_TIMEOUT = 300.0
_CLEANUP_TIMEOUT = 15.0

#: Расширения архивов модов (нижний регистр).
_ARCHIVE_EXTENSIONS = (
    ".zip",
    ".7z",
    ".rar",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".tar.bz2",
    ".tar.xz",
)
_TAR_EXTENSIONS = (".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")
_SEVEN_ZIP_EXTENSIONS = (".7z", ".rar")
#: Кандидаты расположения 7-Zip на Windows.
SEVEN_ZIP_CANDIDATES = (
    r"C:\Program Files\7-Zip\7z.exe",
    r"C:\Program Files (x86)\7-Zip\7z.exe",
)

_SORT_FIELDS = {
    "downloads": "downloads",
    "endorsements": "endorsements",
    "updated": "updatedAt",
    "relevance": "relevance",
}

_GAMES_QUERY = """
query ($filter: GamesSearchFilter, $count: Int) {
  games(filter: $filter, count: $count) {
    totalCount
    nodes { id name domainName }
  }
}
""".strip()

_MODS_QUERY = """
query ($filter: ModsFilter, $facets: ModsFacet, $sort: [ModsSort!], $count: Int, $offset: Int) {
  mods(filter: $filter, facets: $facets, sort: $sort, count: $count, offset: $offset) {
    totalCount
    nodes {
      modId
      name
      summary
      version
      author
      downloads
      endorsements
      pictureUrl
      thumbnailUrl
      category
      createdAt
      updatedAt
      game { id domainName name }
    }
  }
}
""".strip()

_MOD_QUERY = """
query ($gameId: ID!, $modId: ID!) {
  mod(gameId: $gameId, modId: $modId) {
    modId
    name
    summary
    description
    version
    author
    downloads
    endorsements
    pictureUrl
    thumbnailUrl
    category
    createdAt
    updatedAt
    adultContent
    game { id domainName name }
  }
}
""".strip()


# ---------------------------------------------------------------------------
# Модели и исключение
# ---------------------------------------------------------------------------

class ModsError(Exception):
    """Ошибка каталога Nexus Mods, распаковки/установки архива модов."""


@dataclass
class NexusGame:
    """Игра в каталоге Nexus Mods."""

    id: int
    name: str
    domain_name: str


@dataclass
class NexusMod:
    """Мод Nexus Mods."""

    mod_id: int
    game_id: int
    game_domain: str
    game_name: str
    name: str
    summary: str
    description: str = ""
    version: str = ""
    author: str = ""
    category: str = ""
    downloads: int = 0
    endorsements: int = 0
    picture_url: str = ""
    thumbnail_url: str = ""
    created_at: str = ""
    updated_at: str = ""
    adult_content: bool = False
    url: str = ""   # https://www.nexusmods.com/{domain}/mods/{mod_id}?tab=files


@dataclass
class ModInstallRecord:
    """Запись журнала об установленном моде (архиве, распакованном в игру)."""

    id: str
    appid: str
    game_name: str
    game_dir: str
    target_subdir: str
    target_dir: str
    title: str
    source: str = "archive"
    archive_name: str = ""
    files: list[str] = field(default_factory=list)
    installed_at: float = 0.0
    created_files: list[str] = field(default_factory=list)      # созданные модом файлы (отн. target_dir)
    overwritten_files: list[str] = field(default_factory=list)  # существовавшие до мода и перезаписанные им
    backup_path: str = ""        # путь к tar.gz бэкапу перезаписанных на Deck ("" если не было конфликтов)
    package_id: str = ""         # "Namespace-Name" для Thunderstore (иначе "")
    version: str = ""            # версия пакета Thunderstore (иначе "")


@dataclass
class ModConflict:
    """Существующий на Deck файл, который будет перезаписан модом."""

    path: str
    size: int = 0
    mtime: float = 0.0


@dataclass
class ModInstallPreview:
    """Предпросмотр установки архива мода (до заливки на Deck)."""

    archive_name: str
    title: str
    target_dir: str
    files: list[str]                 # все итоговые относительные пути (после flatten_single_root)
    created: list[str]               # будут созданы (файла ещё нет)
    overwritten: list[ModConflict]   # будут перезаписаны (файл уже есть на Deck)
    total_bytes: int = 0             # суммарный размер файлов мода
    overwritten_bytes: int = 0       # суммарный размер перезаписываемых файлов

    @property
    def backup_needed(self) -> bool:
        return bool(self.overwritten)


# ---------------------------------------------------------------------------
# Вспомогательные преобразования
# ---------------------------------------------------------------------------

def _to_nonneg_int(value: Any, default: int = 0) -> int:
    """Аккуратно привести значение к неотрицательному int (мусор → default)."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float):
        return max(int(value), 0) if math.isfinite(value) else default
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return max(int(text), 0)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return max(int(number), 0) if math.isfinite(number) else default


def _positive_int(value: Any, name: str = "значение") -> int:
    """Проверить положительный целочисленный идентификатор."""
    if isinstance(value, bool) or value is None:
        raise ValueError(f"Некорректный {name}: {value!r}")
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and math.isfinite(value) and value == int(value):
        number = int(value)
    else:
        text = str(value).strip()
        if not text or not text.isdigit():
            raise ValueError(f"Некорректный {name}: {value!r}")
        number = int(text)
    if number <= 0:
        raise ValueError(f"Некорректный {name}: {value!r}")
    return number


def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


# ---------------------------------------------------------------------------
# Nexus Mods GraphQL (запросы с ПК)
# ---------------------------------------------------------------------------

def _gql_error_messages(payload: Any) -> list[str]:
    """Извлечь тексты ошибок GraphQL из ответа (``errors``)."""
    if not isinstance(payload, dict):
        return []
    errors = payload.get("errors")
    if not errors:
        return []
    items = errors if isinstance(errors, list) else [errors]
    messages: list[str] = []
    for err in items:
        if isinstance(err, dict):
            msg = str(err.get("message") or "").strip()
            if msg:
                messages.append(msg)
        elif err:
            messages.append(str(err))
    return messages


def _decode_body(raw: Any) -> str:
    if isinstance(raw, (bytes, bytearray)):
        return bytes(raw).decode("utf-8", errors="replace")
    return str(raw)


def _graphql(query: str, variables: dict[str, Any]) -> dict[str, Any]:
    """POST-запрос к Nexus Mods GraphQL API; вернуть словарь ``data``.

    Переменные передаются отдельно (``variables``), без интерполяции в текст
    запроса. Ошибки сети/HTTP/JSON/GraphQL → :class:`ModsError`.
    """
    body = json.dumps(
        {"query": query, "variables": variables}, ensure_ascii=False
    ).encode("utf-8")
    request = urllib.request.Request(
        _GRAPHQL_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        details = ""
        try:
            err_raw = exc.read()
            if err_raw:
                err_payload = json.loads(_decode_body(err_raw))
                msgs = _gql_error_messages(err_payload)
                if msgs:
                    details = ": " + "; ".join(msgs)
        except Exception:
            pass
        raise ModsError(f"Ошибка Nexus Mods API (HTTP {exc.code}){details}") from exc
    except Exception as exc:
        raise ModsError(f"Не удалось обратиться к Nexus Mods API: {exc}") from exc

    try:
        payload = json.loads(_decode_body(raw))
    except Exception as exc:
        raise ModsError(f"Nexus Mods API вернул некорректный JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ModsError("Nexus Mods API вернул неожиданный ответ")
    messages = _gql_error_messages(payload)
    if messages:
        raise ModsError("Nexus Mods API вернул ошибку: " + "; ".join(messages))
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ModsError("Nexus Mods API вернул неожиданный ответ")
    return data


def _game_ref(raw: Any) -> tuple[int, str, str]:
    """Разобрать вложенный объект ``game`` → ``(id, domain_name, name)``."""
    if not isinstance(raw, dict):
        return 0, "", ""
    raw_id = raw.get("id")
    game_id = _to_nonneg_int(raw_id, 0) if not isinstance(raw_id, bool) else 0
    return game_id, _text(raw.get("domainName")), _text(raw.get("name"))


def _mod_from_node(raw: Any, with_description: bool = False) -> Optional[NexusMod]:
    """Преобразовать узел/объект мода Nexus в :class:`NexusMod` (или None)."""
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("modId")
    mod_id = _to_nonneg_int(raw_id, 0) if not isinstance(raw_id, bool) else 0
    if mod_id <= 0:
        return None
    game_id, game_domain, game_name = _game_ref(raw.get("game"))
    name = _text(raw.get("name")) or f"Mod {mod_id}"
    description = str(raw.get("description") or "") if with_description else ""
    url = nexus_mod_url(game_domain, mod_id) if game_domain else ""
    return NexusMod(
        mod_id=mod_id,
        game_id=game_id,
        game_domain=game_domain,
        game_name=game_name,
        name=name,
        summary=_text(raw.get("summary")),
        description=description,
        version=_text(raw.get("version")),
        author=_text(raw.get("author")),
        category=_text(raw.get("category")),
        downloads=_to_nonneg_int(raw.get("downloads"), 0),
        endorsements=_to_nonneg_int(raw.get("endorsements"), 0),
        picture_url=_text(raw.get("pictureUrl")),
        thumbnail_url=_text(raw.get("thumbnailUrl")),
        created_at=_text(raw.get("createdAt")),
        updated_at=_text(raw.get("updatedAt")),
        adult_content=bool(raw.get("adultContent")),
        url=url,
    )


def nexus_mod_url(game_domain: str, mod_id: int) -> str:
    """Ссылка на страницу файлов мода: ``https://www.nexusmods.com/{domain}/mods/{id}?tab=files``.

    Raises:
        ValueError: пустой домен или некорректный ``mod_id``.
    """
    domain = _text(game_domain).strip("/")
    if not domain:
        raise ValueError("Не указан домен игры Nexus Mods")
    mid = _positive_int(mod_id, "mod_id")
    return f"https://www.nexusmods.com/{domain}/mods/{mid}?tab=files"


def nexus_search_games(query: str, limit: int = 10) -> list[NexusGame]:
    """Найти игры в Nexus Mods (GraphQL ``games`` с фильтром WILDCARD по имени).

    Пустой запрос или ``limit <= 0`` → ``[]`` без сетевого запроса.

    Raises:
        ModsError: сетевые/HTTP/JSON/GraphQL ошибки и неожиданный формат ответа.
    """
    text = _text(query)
    if not text:
        return []
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = 10
    if count <= 0:
        return []
    variables = {
        "filter": {"name": [{"value": text, "op": "WILDCARD"}]},
        "count": count,
    }
    data = _graphql(_GAMES_QUERY, variables)
    games = data.get("games")
    if not isinstance(games, dict):
        raise ModsError("Nexus Mods API вернул неожиданный ответ (нет games)")
    nodes = games.get("nodes")
    if nodes is None:
        nodes = []
    if not isinstance(nodes, list):
        raise ModsError("Nexus Mods API вернул неожиданный ответ (nodes)")
    result: list[NexusGame] = []
    for raw in nodes:
        if not isinstance(raw, dict):
            continue
        raw_id = raw.get("id")
        game_id = _to_nonneg_int(raw_id, 0) if not isinstance(raw_id, bool) else 0
        domain = _text(raw.get("domainName"))
        if game_id <= 0 or not domain:
            continue
        result.append(
            NexusGame(id=game_id, name=_text(raw.get("name")) or domain, domain_name=domain)
        )
    return result[:count]


def nexus_search_mods(
    query: str,
    game_domain: Optional[str] = None,
    limit: int = 20,
    offset: int = 0,
    sort: str = "downloads",
) -> tuple[list[NexusMod], int]:
    """Найти моды в Nexus Mods (GraphQL ``mods``); вернуть ``(список, totalCount)``.

    Фильтр: ``name`` WILDCARD (если запрос не пустой) и ``adultContent = false``;
    ``facets.gameDomainName`` добавляется только при заданном ``game_domain``
    (иначе поиск по всем играм). Сортировка ``sort``: ``"downloads"`` |
    ``"endorsements"`` | ``"updated"`` | ``"relevance"`` (неизвестное →
    ``downloads``). ``limit <= 0`` → ``([], 0)`` без сетевого запроса.

    Raises:
        ModsError: сетевые/HTTP/JSON/GraphQL ошибки и неожиданный формат ответа.
    """
    text = _text(query)
    try:
        count = int(limit)
    except (TypeError, ValueError):
        count = 20
    try:
        start = int(offset)
    except (TypeError, ValueError):
        start = 0
    if count <= 0:
        return [], 0
    if start < 0:
        start = 0

    filter_obj: dict[str, Any] = {
        "adultContent": [{"value": False, "op": "EQUALS"}],
    }
    if text:
        filter_obj["name"] = [{"value": text, "op": "WILDCARD"}]

    domain = _text(game_domain)
    sort_field = _SORT_FIELDS.get(_text(sort).lower(), "downloads")
    variables: dict[str, Any] = {
        "filter": filter_obj,
        "sort": [{sort_field: {"direction": "DESC"}}],
        "count": count,
        "offset": start,
    }
    if domain:
        variables["facets"] = {"gameDomainName": domain}

    data = _graphql(_MODS_QUERY, variables)
    mods = data.get("mods")
    if not isinstance(mods, dict):
        raise ModsError("Nexus Mods API вернул неожиданный ответ (нет mods)")
    nodes = mods.get("nodes")
    if nodes is None:
        nodes = []
    if not isinstance(nodes, list):
        raise ModsError("Nexus Mods API вернул неожиданный ответ (nodes)")
    total = _to_nonneg_int(mods.get("totalCount"), 0)
    result: list[NexusMod] = []
    for raw in nodes:
        mod = _mod_from_node(raw)
        if mod is not None:
            result.append(mod)
    return result, total


def nexus_mod_details(game_id: int, mod_id: int) -> NexusMod:
    """Детали мода Nexus Mods (GraphQL ``mod(gameId, modId)``).

    ``description`` возвращается как есть (BBCode/HTML) — для показа
    используйте :func:`clean_bbcode_description`.

    Raises:
        ValueError: некорректный ``game_id``/``mod_id`` (до сетевого запроса).
        ModsError: ``data.mod == null`` («Мод не найден») или ошибки API/сети.
    """
    gid = _positive_int(game_id, "game_id")
    mid = _positive_int(mod_id, "mod_id")
    try:
        data = _graphql(_MOD_QUERY, {"gameId": gid, "modId": mid})
    except ModsError as exc:
        low = str(exc).lower()
        if "not found" in low or "не найден" in low:
            raise ModsError("Мод не найден") from exc
        raise
    raw = data.get("mod")
    if raw is None:
        raise ModsError("Мод не найден")
    if not isinstance(raw, dict):
        raise ModsError("Nexus Mods API вернул неожиданный ответ (mod)")
    mod = _mod_from_node(raw, with_description=True)
    if mod is None:
        raise ModsError("Мод не найден")
    return mod


# ---------------------------------------------------------------------------
# Очистка описания (BBCode + HTML)
# ---------------------------------------------------------------------------

_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BR_RE = re.compile(r"\[br\s*/?\]|<br\s*/?>", re.IGNORECASE)
_HTML_BLOCK_RE = re.compile(
    r"</(?:p|div|li|ul|ol|tr|table|h[1-6]|blockquote|pre|section|article)\s*>|<hr\s*/?>",
    re.IGNORECASE,
)
_IMG_RE = re.compile(r"\[img(?:[=\s][^\]]*)?\].*?\[/img\]", re.IGNORECASE | re.DOTALL)
_IMG_OPEN_RE = re.compile(r"\[/?img(?:[=\s][^\]]*)?\]", re.IGNORECASE)
_YOUTUBE_RE = re.compile(
    r"\[youtube(?:[=\s][^\]]*)?\].*?\[/youtube\]", re.IGNORECASE | re.DOTALL
)
_YOUTUBE_OPEN_RE = re.compile(r"\[/?youtube(?:[=\s][^\]]*)?\]", re.IGNORECASE)
_URL_WITH_ARG_RE = re.compile(r"\[url=([^\]]*)\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_URL_PLAIN_RE = re.compile(r"\[url\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
#: Закрывающие блочные BBCode-теги (→ перевод строки) и [hr].
_BLOCK_BB_RE = re.compile(
    r"\[/(?:p|div|center|list|quote|spoiler|code|left|right|table|tr|td|th|"
    r"ul|ol|li|h[1-6]|indent)\s*\]|\[hr\s*/?\]",
    re.IGNORECASE,
)
_STAR_RE = re.compile(r"\[\*\]", re.IGNORECASE)
_BB_TAG_RE = re.compile(r"\[/?[a-zA-Z*][a-zA-Z0-9*]*(?:=[^\[\]\n]*)?\]")
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9:-]*(?:\s[^<>]*)?/?>")
_SEP_LINE_RE = re.compile(r"^[\s\-=_*~—–•·.#]+$")
_MULTI_NL_RE = re.compile(r"\n{3,}")


def _url_caption(url: str, caption: str) -> str:
    cap = str(caption or "").strip()
    if cap:
        return cap
    return str(url or "").strip().strip('"').strip("'").strip()


def clean_bbcode_description(text: str, max_chars: int = 6000) -> str:
    """Очистить описание Nexus (BBCode + HTML + сущности) до читаемого текста.

    * ``[br]``/``<br>`` → перевод строки; закрывающие блочные теги
      (``[/p]``, ``[/div]``, ``[/center]``, ``[/list]`` и т.п.) → перевод строки;
    * ``[img]…[/img]``, ``[youtube]…[/youtube]`` удаляются целиком;
    * ``[url=…]подпись[/url]`` → подпись (или сама ссылка, если подписи нет);
    * ``[b]``, ``[i]``, ``[u]``, ``[color=…]``, ``[size=…]``, ``[font=…]``,
      ``[center]``, ``[quote]``, ``[spoiler]``, ``[code]`` и т.п. — теги
      снимаются, содержимое остаётся; ``[*]`` → маркер списка «• »;
    * HTML-теги убираются, ``html.unescape``; ``&nbsp;`` → пробел;
    * строки из одних разделителей/пробелов удаляются, 3+ переводов строки
      схлопываются до 2, результат обрезается по краям;
    * при длине больше ``max_chars`` текст обрезается с добавлением «…».

    Пустой/пробельный текст → ``""``.
    """
    raw = str(text or "")
    if not raw.strip():
        return ""
    s = raw.replace("\r\n", "\n").replace("\r", "\n")
    s = _COMMENT_RE.sub("", s)
    s = _BR_RE.sub("\n", s)
    s = _HTML_BLOCK_RE.sub("\n", s)
    # Медиа удаляем целиком (вместе с содержимым).
    s = _IMG_RE.sub("", s)
    s = _YOUTUBE_RE.sub("", s)
    # Ссылки: оставить подпись (или саму ссылку, если подписи нет).
    s = _URL_WITH_ARG_RE.sub(lambda m: _url_caption(m.group(1), m.group(2)), s)
    s = _URL_PLAIN_RE.sub(lambda m: m.group(1).strip(), s)
    s = _IMG_OPEN_RE.sub("", s)
    s = _YOUTUBE_OPEN_RE.sub("", s)
    # Блочные BBCode-теги → перевод строки; элементы списка → «• ».
    s = _BLOCK_BB_RE.sub("\n", s)
    s = _STAR_RE.sub("\n• ", s)
    # Оставшиеся BBCode-теги (b/i/u/color/size/font/quote/spoiler/code/...).
    s = _BB_TAG_RE.sub("", s)
    # HTML-теги и сущности.
    s = _HTML_TAG_RE.sub("", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")

    cleaned_lines: list[str] = []
    for line in s.split("\n"):
        line = line.strip()
        if line and _SEP_LINE_RE.match(line):
            # Строка только из разделителей/пробелов/маркеров — выбросить.
            continue
        cleaned_lines.append(line)
    s = "\n".join(cleaned_lines)
    s = re.sub(r"[ \t]+\n", "\n", s)
    s = _MULTI_NL_RE.sub("\n\n", s)
    s = s.strip()

    try:
        limit = int(max_chars)
    except (TypeError, ValueError):
        limit = 6000
    if limit <= 0:
        return ""
    if len(s) > limit:
        if limit == 1:
            return "…"
        s = s[: limit - 1].rstrip() + "…"
    return s


# ---------------------------------------------------------------------------
# Журнал установок
# ---------------------------------------------------------------------------

def default_mods_store_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\mods_installed.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "mods_installed.json")


def _str_list(value: Any) -> list[str]:
    """Список непустых строк из JSON-значения (иначе [])."""
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item]


def _record_to_dict(record: ModInstallRecord) -> dict[str, Any]:
    return {
        "id": str(record.id),
        "appid": str(record.appid),
        "game_name": str(record.game_name),
        "game_dir": str(record.game_dir),
        "target_subdir": str(record.target_subdir),
        "target_dir": str(record.target_dir),
        "title": str(record.title),
        "source": str(record.source),
        "archive_name": str(record.archive_name),
        "files": [str(f) for f in (record.files or [])],
        "installed_at": float(record.installed_at or 0.0),
        "created_files": [str(f) for f in (record.created_files or [])],
        "overwritten_files": [str(f) for f in (record.overwritten_files or [])],
        "backup_path": str(record.backup_path or ""),
        "package_id": str(record.package_id or ""),
        "version": str(record.version or ""),
    }


def _record_from_dict(data: Any) -> Optional[ModInstallRecord]:
    if not isinstance(data, dict):
        return None
    record_id = _text(data.get("id"))
    if not record_id:
        return None
    files_raw = data.get("files")
    files: list[str] = []
    if isinstance(files_raw, list):
        files = [str(item) for item in files_raw if isinstance(item, str) and item]
    installed_at = data.get("installed_at", 0.0)
    try:
        ts = float(installed_at)
    except (TypeError, ValueError):
        ts = 0.0
    if not math.isfinite(ts):
        ts = 0.0
    return ModInstallRecord(
        id=record_id,
        appid=_text(data.get("appid")),
        game_name=_text(data.get("game_name")),
        game_dir=_text(data.get("game_dir")),
        target_subdir=_text(data.get("target_subdir")),
        target_dir=_text(data.get("target_dir")),
        title=_text(data.get("title")),
        source=_text(data.get("source")) or "archive",
        archive_name=_text(data.get("archive_name")),
        files=files,
        installed_at=ts,
        # Поля v4.0.0: в старых файлах их нет — берутся значения по умолчанию.
        created_files=_str_list(data.get("created_files")),
        overwritten_files=_str_list(data.get("overwritten_files")),
        backup_path=_text(data.get("backup_path")),
        package_id=_text(data.get("package_id")),
        version=_text(data.get("version")),
    )


class ModInstallStore:
    """Журнал установленных модов (JSON-файл, атомарная запись)."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_mods_store_path()
        self.path: str = os.path.abspath(os.fspath(path))
        self._lock = threading.RLock()

    def load(self) -> list[ModInstallRecord]:
        """Загрузить записи; отсутствующий/битый JSON → ``[]``."""
        with self._lock:
            try:
                if not os.path.isfile(self.path):
                    return []
                with open(self.path, "r", encoding="utf-8-sig") as fh:
                    raw = json.load(fh)
            except Exception:
                return []
        if isinstance(raw, dict):
            items = raw.get("records")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None
        if not isinstance(items, list):
            return []
        records: list[ModInstallRecord] = []
        for item in items:
            record = _record_from_dict(item)
            if record is not None:
                records.append(record)
        return records

    def save(self, records: list[ModInstallRecord]) -> None:
        """Атомарно сохранить записи (UTF-8, ``ensure_ascii=False``)."""
        payload = {
            "version": self.FORMAT_VERSION,
            "records": [_record_to_dict(r) for r in (records or [])],
        }
        with self._lock:
            directory = os.path.dirname(self.path) or "."
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix="mods_installed.", suffix=".tmp", dir=directory
            )
            try:
                try:
                    fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
                except Exception:
                    os.close(fd)
                    raise
                with fh:
                    json.dump(payload, fh, ensure_ascii=False, indent=2)
                    fh.write("\n")
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, self.path)
                tmp_path = ""
            finally:
                if tmp_path:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass

    def add(self, record: ModInstallRecord) -> None:
        """Добавить запись (или заменить существующую с тем же ``id``)."""
        with self._lock:
            records = self.load()
            for index, existing in enumerate(records):
                if existing.id == record.id:
                    records[index] = record
                    break
            else:
                records.append(record)
            self.save(records)

    def remove(self, record_id: str) -> Optional[ModInstallRecord]:
        """Удалить запись по ``id``; вернуть удалённую или ``None``."""
        target = str(record_id)
        with self._lock:
            records = self.load()
            removed: Optional[ModInstallRecord] = None
            kept: list[ModInstallRecord] = []
            for record in records:
                if removed is None and record.id == target:
                    removed = record
                else:
                    kept.append(record)
            if removed is None:
                return None
            self.save(kept)
            return removed

    def for_game(self, appid: Optional[str] = None) -> list[ModInstallRecord]:
        """Записи игры ``appid`` (``None`` → все), сортировка ``installed_at`` убыв."""
        with self._lock:
            records = self.load()
        if appid is not None:
            target = str(appid).strip()
            records = [r for r in records if r.appid == target]
        records.sort(key=lambda r: r.installed_at, reverse=True)
        return records


# ---------------------------------------------------------------------------
# 7-Zip и безопасная распаковка архивов (на ПК)
# ---------------------------------------------------------------------------

def find_7zip() -> Optional[str]:
    """Найти ``7z.exe``: ``shutil.which("7z")``, затем Program Files (x86)."""
    found = shutil.which("7z")
    if found:
        return found
    for candidate in SEVEN_ZIP_CANDIDATES:
        try:
            if os.path.isfile(candidate):
                return candidate
        except OSError:
            continue
    return None


def _normalize_archive_rel(name: Any) -> Optional[str]:
    """Безопасный относительный posix-путь из имени в архиве (или None)."""
    raw = str(name or "")
    if not raw or "\x00" in raw:
        return None
    raw = raw.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _safe_join(dest_abs: str, rel: str) -> str:
    """``dest_abs + rel`` с проверкой, что путь не выходит за ``dest_abs``."""
    target = os.path.abspath(os.path.join(dest_abs, *rel.split("/")))
    if target != dest_abs and not target.startswith(dest_abs + os.sep):
        raise ModsError(f"Небезопасный путь в архиве: «{rel}»")
    return target


def _extract_zip(archive_path: str, dest_abs: str) -> set[str]:
    files: set[str] = set()
    try:
        with zipfile.ZipFile(archive_path) as zf:
            for info in zf.infolist():
                if info.is_dir() or info.filename.endswith("/"):
                    continue
                rel = _normalize_archive_rel(info.filename)
                if rel is None:
                    continue
                mode = (info.external_attr >> 16) & 0xFFFF
                if mode and stat.S_ISLNK(mode):
                    # Символические ссылки из zip не создаём (выход за dest).
                    continue
                target = _safe_join(dest_abs, rel)
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                files.add(rel)
    except ModsError:
        raise
    except Exception as exc:
        raise ModsError(
            f"Не удалось распаковать архив «{os.path.basename(archive_path)}»: {exc}"
        ) from exc
    return files


def _extract_tar(archive_path: str, dest_abs: str) -> set[str]:
    files: set[str] = set()
    try:
        with tarfile.open(archive_path, "r:*") as tf:
            for member in tf.getmembers():
                # Только обычные файлы: каталоги создаются по мере надобности,
                # ссылки/устройства/FIFO пропускаем (защита от выхода за dest).
                if not member.isfile():
                    continue
                rel = _normalize_archive_rel(member.name)
                if rel is None:
                    continue
                src = tf.extractfile(member)
                if src is None:
                    continue
                target = _safe_join(dest_abs, rel)
                parent = os.path.dirname(target)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                files.add(rel)
    except ModsError:
        raise
    except Exception as exc:
        raise ModsError(
            f"Не удалось распаковать архив «{os.path.basename(archive_path)}»: {exc}"
        ) from exc
    return files


def _proc_text(data: Any) -> str:
    if data is None:
        return ""
    if isinstance(data, (bytes, bytearray)):
        return bytes(data).decode("utf-8", errors="replace")
    return str(data)


def _run_7zip(exe: str, args: list[str], timeout: float) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [exe, *args],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ModsError("7-Zip не завершил работу вовремя") from exc
    except OSError as exc:
        raise ModsError(f"Не удалось запустить 7-Zip ({exe}): {exc}") from exc


def _extract_with_7zip(archive_path: str, dest_abs: str) -> set[str]:
    exe = find_7zip()
    if not exe:
        raise ModsError(
            "Не найден 7-Zip (7z.exe). Установите 7-Zip для распаковки архивов "
            ".7z/.rar или распакуйте архив вручную (zip/tar)."
        )
    archive_name = os.path.basename(archive_path)
    # Сначала список файлов: проверяем пути до распаковки (защита от path traversal).
    listing = _run_7zip(exe, ["l", "-slt", archive_path], 120.0)
    if listing.returncode != 0:
        details = (
            _proc_text(listing.stderr).strip()
            or _proc_text(listing.stdout).strip()
            or f"код возврата {listing.returncode}"
        )
        raise ModsError(f"7-Zip не смог прочитать архив «{archive_name}»: {details[-300:]}")
    listed_rels: list[str] = []
    after_sep = False
    for line in _proc_text(listing.stdout).splitlines():
        if line.strip() == "----------":
            after_sep = True
            continue
        if after_sep and line.startswith("Path = "):
            entry = line[len("Path = "):]
            rel = _normalize_archive_rel(entry)
            if rel is None:
                raise ModsError(
                    "Архив содержит небезопасные пути (абсолютные или с «..») — "
                    "распаковка отменена"
                )
            listed_rels.append(rel)

    extract = _run_7zip(
        exe, ["x", "-y", "-bd", f"-o{dest_abs}", archive_path], 600.0
    )
    if extract.returncode != 0:
        details = (
            _proc_text(extract.stderr).strip()
            or _proc_text(extract.stdout).strip()
            or f"код возврата {extract.returncode}"
        )
        raise ModsError(f"7-Zip не смог распаковать архив «{archive_name}»: {details[-300:]}")

    files: set[str] = set()
    if listed_rels:
        for rel in listed_rels:
            full = _safe_join(dest_abs, rel)
            if os.path.islink(full):
                try:
                    os.remove(full)
                except OSError:
                    pass
                continue
            if os.path.isfile(full):
                files.add(rel)
    else:
        for root, _dirs, names in os.walk(dest_abs):
            for fname in names:
                full = os.path.join(root, fname)
                if os.path.islink(full):
                    continue
                files.add(os.path.relpath(full, dest_abs).replace(os.sep, "/"))
    return files


def safe_extract_archive(archive_path: str, dest_dir: str) -> list[str]:
    """Безопасно распаковать архив модов на ПК в ``dest_dir`` (создаётся).

    Поддерживаются ``.zip``, ``.tar``, ``.tar.gz``/``.tgz``, ``.tar.bz2``,
    ``.tar.xz`` (stdlib ``zipfile``/``tarfile``) и ``.7z``/``.rar`` (через
    ``7z.exe``; если его нет — :class:`ModsError` с понятным текстом).
    Абсолютные пути, компоненты ``..`` и символические/жёсткие ссылки
    пропускаются (для .7z/.rar архив с небезопасными путями отклоняется
    целиком). Возвращает отсортированный список относительных путей файлов
    (posix-разделители).

    Raises:
        ModsError: архив не найден/неподдерживаемый формат/ошибка распаковки.
    """
    src = os.fspath(archive_path) if archive_path is not None else ""
    if not src or not os.path.isfile(src):
        raise ModsError(f"Архив не найден: «{archive_path}»")
    dest = os.fspath(dest_dir) if dest_dir is not None else ""
    if not str(dest).strip():
        raise ModsError("Не указан каталог для распаковки архива")
    dest_abs = os.path.abspath(dest)
    try:
        os.makedirs(dest_abs, exist_ok=True)
    except OSError as exc:
        raise ModsError(f"Не удалось создать каталог распаковки «{dest_abs}»: {exc}") from exc
    if not os.path.isdir(dest_abs):
        raise ModsError(f"Путь распаковки не является каталогом: «{dest_abs}»")

    lower = src.lower()
    if lower.endswith(".zip"):
        files = _extract_zip(src, dest_abs)
    elif lower.endswith(_TAR_EXTENSIONS):
        files = _extract_tar(src, dest_abs)
    elif lower.endswith(_SEVEN_ZIP_EXTENSIONS):
        files = _extract_with_7zip(src, dest_abs)
    else:
        raise ModsError(
            f"Неподдерживаемый формат архива: «{os.path.basename(src)}» "
            "(поддерживаются .zip, .7z, .rar, .tar, .tar.gz, .tgz, .tar.bz2, .tar.xz)"
        )
    return sorted(files)


# ---------------------------------------------------------------------------
# Установка/удаление на Deck
# ---------------------------------------------------------------------------

def _is_not_found(exc: BaseException) -> bool:
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def _wrap_sftp_error(ssh: Any, action: str, exc: BaseException) -> DeckSSHError:
    """Обернуть ошибку Deck/SFTP в DeckSSHError/DeckConnectionError."""
    if isinstance(exc, DeckSSHError):
        return exc
    wrap = getattr(ssh, "_wrap_error", None)
    if callable(wrap):
        try:
            wrapped = wrap(action, exc)
            if isinstance(wrapped, DeckSSHError):
                return wrapped
        except Exception:
            pass
    if isinstance(exc, (paramiko.SSHException, EOFError)):
        return DeckConnectionError(f"{action}: соединение с Deck потеряно ({exc})")
    try:
        connected = bool(getattr(ssh, "connected", True))
    except Exception:
        connected = True
    if not connected:
        return DeckConnectionError(f"{action}: соединение с Deck потеряно ({exc})")
    return DeckSSHError(f"{action}: {exc}")


def _normalize_game_dir(game_dir: Any) -> str:
    raw = str(game_dir or "").strip()
    if not raw:
        raise ModsError("Не указан каталог игры на Deck")
    if "\x00" in raw:
        raise ModsError("Некорректный каталог игры на Deck")
    norm = posixpath.normpath(raw)
    if not norm.startswith("/"):
        raise ModsError(f"Каталог игры должен быть абсолютным путём: «{game_dir}»")
    if norm.startswith("//"):
        norm = "/" + norm.lstrip("/")
    return norm


def _normalize_target_subdir(target_subdir: Any) -> str:
    """Нормализовать папку установки: posix, без ведущего '/', без '..'."""
    raw = str(target_subdir or "").replace("\\", "/").strip()
    if "\x00" in raw:
        raise ModsError("Недопустимая папка установки мода (нулевой символ)")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ModsError(
                f"Недопустимая папка установки «{target_subdir}»: выход за пределы каталога игры запрещён"
            )
        parts.append(part)
    return "/".join(parts)


def _common_root_prefix(rel_files: list[str]) -> str:
    """Общий корневой каталог всех файлов (``"Root/"``) или ``""``."""
    if not rel_files:
        return ""
    roots: set[str] = set()
    for rel in rel_files:
        if "/" not in rel:
            return ""
        roots.add(rel.split("/", 1)[0])
    if len(roots) != 1:
        return ""
    prefix = next(iter(roots)) + "/"
    if all(rel.startswith(prefix) and len(rel) > len(prefix) for rel in rel_files):
        return prefix
    return ""


def _target_dir_for(game_dir_norm: str, subdir_norm: str) -> str:
    """Итоговый каталог установки: ``game_dir`` + ``target_subdir``."""
    base = game_dir_norm.rstrip("/")
    if subdir_norm:
        return f"{base}/{subdir_norm}" if base else f"/{subdir_norm}"
    return base or "/"


def _prepare_archive_entries(
    rel_files: list[str], extract_dir: str, flatten_single_root: bool
) -> tuple[list[tuple[str, str]], list[str], int]:
    """Применить ``flatten_single_root``; вернуть ``(entries, files, total_bytes)``.

    ``entries`` — ``[(относительный путь на Deck, локальный абсолютный путь)]``,
    ``files`` — отсортированные относительные пути (posix).
    """
    if not rel_files:
        raise ModsError("Архив не содержит файлов для установки")
    prefix = _common_root_prefix(rel_files) if flatten_single_root else ""
    entries: list[tuple[str, str]] = []
    total_bytes = 0
    for rel in rel_files:
        deck_rel = rel[len(prefix):] if prefix else rel
        local_abs = os.path.join(extract_dir, *rel.split("/"))
        entries.append((deck_rel, local_abs))
        try:
            total_bytes += max(int(os.path.getsize(local_abs)), 0)
        except OSError:
            pass
    entries.sort(key=lambda item: item[0])
    files = [deck_rel for deck_rel, _ in entries]
    return entries, files, total_bytes


def _filter_excluded_root_files(
    rel_files: list[str], exclude_root_files: Iterable[str]
) -> list[str]:
    """Исключить файлы верхнего уровня архива (в пути нет ``/``).

    Имя файла сравнивается с ``exclude_root_files`` без учёта регистра
    (casefold). Вложенные файлы с такими именами (например
    ``Mod/README.md``) не исключаются.
    """
    excluded: set[str] = set()
    for name in exclude_root_files or ():
        text = str(name or "").strip()
        if text:
            excluded.add(text.casefold())
    if not excluded:
        return list(rel_files)
    result: list[str] = []
    for rel in rel_files:
        if "/" not in rel and rel.casefold() in excluded:
            continue
        result.append(rel)
    return result


def _build_conflict_scan_command(target_dir: str) -> str:
    """Одна POSIX-sh команда: для каждого пути из stdin вывести ``path|size|mtime``."""
    return (
        f"cd -- {shlex.quote(target_dir)} 2>/dev/null || exit 0; "
        'while IFS= read -r f; do [ -n "$f" ] && [ -e "$f" ] && '
        "stat -c '%n|%s|%Y' -- \"$f\"; done"
    )


def _scan_existing_files(
    ssh: Any, target_dir: str, files: list[str]
) -> dict[str, tuple[int, float]]:
    """Проверить существующие файлы в ``target_dir`` одним ``ssh.exec``.

    Список путей передаётся в ``stdin_text`` (по строке). Возвращает
    ``{относительный путь: (size, mtime)}``; битые строки игнорируются.
    Ошибки SSH пробрасываются.
    """
    if not files:
        return {}
    command = _build_conflict_scan_command(target_dir)
    stdin_text = "\n".join(files) + "\n"
    result = ssh.exec(command, timeout=_CONFLICT_SCAN_TIMEOUT, stdin_text=stdin_text)
    stdout = getattr(result, "stdout", "") or ""
    if not isinstance(stdout, str):
        stdout = str(stdout)
    files_set = set(files)
    existing: dict[str, tuple[int, float]] = {}
    for raw_line in stdout.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        try:
            path, size_str, mtime_str = line.rsplit("|", 2)
        except ValueError:
            continue
        if path not in files_set:
            continue
        try:
            size = int(size_str.strip())
            mtime = float(mtime_str.strip())
        except ValueError:
            continue
        if size < 0 or not math.isfinite(mtime):
            continue
        existing[path] = (size, mtime)
    return existing


def _short_details(text: Any, limit: int = 300) -> str:
    """Схлопнуть пробелы/переводы строк и ограничить длину текста ошибки."""
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 3].rstrip() + "..."
    return value


def _cleanup_backup_file(ssh: Any, backup_path: str) -> None:
    """Best-effort удалить файл резервной копии на Deck (ошибки игнорируются)."""
    if not backup_path:
        return
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001
        sftp.remove(backup_path)
        return
    except Exception as exc:
        if _is_not_found(exc):
            return
    try:
        exec_fn = getattr(ssh, "exec", None)
        if callable(exec_fn):
            exec_fn(f"rm -f -- {shlex.quote(backup_path)}", timeout=_CLEANUP_TIMEOUT)
    except Exception:
        pass


def _create_overwrite_backup(ssh: Any, target_dir: str, overwritten_files: list[str]) -> str:
    """Создать tar.gz-бэкап перезаписываемых файлов в ``~/.local/share/deckdeck/mod_backups``.

    Raises:
        ModsError: ошибка создания/проверки бэкапа (установка должна быть отменена).
    """
    prefix = "Не удалось создать резервную копию перезаписываемых файлов — установка отменена: "
    backup_path = ""
    try:
        home_raw = ssh.home_dir()
        home = str(home_raw or "").strip()
        if not home or not home.startswith("/"):
            raise ModsError("не удалось определить домашний каталог на Deck")
        backup_dir = posixpath.join(posixpath.normpath(home), _MOD_BACKUP_REL_DIR)
        backup_path = posixpath.join(backup_dir, f"{uuid.uuid4().hex}.tar.gz")
        stdin_text = "\n".join(overwritten_files) + "\n"
        command = (
            f"mkdir -p -- {shlex.quote(backup_dir)} && "
            f"cd -- {shlex.quote(target_dir)} && "
            f"tar -czf {shlex.quote(backup_path)} -T -"
        )
        result = ssh.exec(command, timeout=_BACKUP_TIMEOUT, stdin_text=stdin_text)
        raw_code = getattr(result, "exit_code", None)
        exit_code = 1 if raw_code is None else int(raw_code)
        if exit_code != 0:
            stderr = str(getattr(result, "stderr", "") or "").strip()
            stdout = str(getattr(result, "stdout", "") or "").strip()
            details = stderr or stdout or f"код возврата {exit_code}"
            raise ModsError(_short_details(details))
        try:
            sftp = ssh._get_sftp()  # noqa: SLF001
            attrs = sftp.stat(backup_path)
        except Exception as exc:
            raise ModsError(
                _short_details(f"не удалось проверить файл резервной копии ({exc})")
            ) from exc
        mode = int(getattr(attrs, "st_mode", 0) or 0)
        if mode and stat.S_ISDIR(mode):
            raise ModsError("резервная копия не является файлом")
        size = int(getattr(attrs, "st_size", 0) or 0)
        if size <= 0:
            raise ModsError("файл резервной копии пуст")
        return backup_path
    except ModsError as exc:
        if backup_path:
            _cleanup_backup_file(ssh, backup_path)
        message = str(exc)
        if message.startswith("Не удалось создать резервную копию"):
            raise
        raise ModsError(prefix + message) from exc
    except Exception as exc:
        if backup_path:
            _cleanup_backup_file(ssh, backup_path)
        details = _short_details(str(exc)) or type(exc).__name__
        raise ModsError(prefix + details) from exc


def _build_tar_gz(entries: list[tuple[str, str]]) -> bytes:
    """Упаковать ``[(arcname, local_abs), …]`` в tar.gz в памяти."""
    buffer = io.BytesIO()
    try:
        with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
            for arcname, local_abs in entries:
                tf.add(local_abs, arcname=arcname, recursive=False)
    except Exception as exc:
        raise ModsError(f"Не удалось упаковать файлы модов в tar: {exc}") from exc
    return buffer.getvalue()


def _drain_channel(chan: Any) -> tuple[list[bytes], list[bytes]]:
    out: list[bytes] = []
    err: list[bytes] = []
    while chan.recv_ready():
        chunk = chan.recv(32768)
        if not chunk:
            break
        out.append(chunk)
    while chan.recv_stderr_ready():
        chunk = chan.recv_stderr(32768)
        if not chunk:
            break
        err.append(chunk)
    return out, err


def _upload_tar_to_deck(ssh: DeckSSH, target_dir: str, tar_bytes: bytes) -> None:
    """``mkdir -p target_dir`` + ``tar -xzf - -C target_dir`` через exec-канал."""
    quoted = shlex.quote(target_dir)
    command = f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}"
    client = ssh._require_client()  # noqa: SLF001 — внутренний помощник пакета core
    transport = client.get_transport()
    if transport is None or not transport.is_active():
        raise DeckConnectionError(
            "Соединение с Steam Deck потеряно. Переподключитесь к Steam Deck."
        )
    chan = None
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    try:
        chan = transport.open_session(timeout=_UPLOAD_TIMEOUT)
        chan.exec_command(command)
        try:
            chan.sendall(tar_bytes)
        except Exception as exc:
            raise _wrap_sftp_error(
                ssh, f"Не удалось передать файлы модов в «{target_dir}»", exc
            ) from exc
        try:
            chan.shutdown_write()
        except Exception:
            pass

        deadline = time.monotonic() + _UPLOAD_TIMEOUT
        while True:
            out, err = _drain_channel(chan)
            out_chunks.extend(out)
            err_chunks.extend(err)
            if chan.exit_status_ready():
                break
            if time.monotonic() >= deadline:
                raise DeckSSHError(
                    f"Превышено время ожидания распаковки модов на Deck "
                    f"({_UPLOAD_TIMEOUT:g} с)"
                )
            if getattr(chan, "closed", False) and not chan.exit_status_ready():
                break
            time.sleep(_POLL_INTERVAL)

        try:
            exit_code = int(chan.recv_exit_status())
        except Exception:
            exit_code = -1
        out, err = _drain_channel(chan)
        out_chunks.extend(out)
        err_chunks.extend(err)
        stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
        if exit_code != 0:
            details = stderr.strip() or stdout.strip() or f"код возврата {exit_code}"
            raise DeckSSHError(
                f"Не удалось распаковать моды на Deck в «{target_dir}»: {details}"
            )
    except DeckSSHError:
        raise
    except (socket.timeout, TimeoutError) as exc:
        raise DeckSSHError(
            f"Превышено время ожидания распаковки модов на Deck ({_UPLOAD_TIMEOUT:g} с)"
        ) from exc
    except Exception as exc:
        raise _wrap_sftp_error(
            ssh, f"Не удалось распаковать моды на Deck в «{target_dir}»", exc
        ) from exc
    finally:
        if chan is not None:
            try:
                chan.close()
            except Exception:
                pass


def preview_mod_archive(
    ssh: DeckSSH,
    game_dir: str,
    archive_path: str,
    target_subdir: str = "",
    *,
    title: str = "",
    flatten_single_root: bool = True,
    exclude_root_files: Iterable[str] = (),
) -> ModInstallPreview:
    """Предпросмотр установки архива мода: какие файлы будут созданы/перезаписаны.

    Архив распаковывается локально во временный каталог
    (:func:`safe_extract_archive`). Файлы верхнего уровня архива (в пути нет
    ``/``), имя которых без учёта регистра входит в ``exclude_root_files``
    (например метаданные Thunderstore: ``manifest.json``, ``icon.png``,
    ``README.md``), исключаются до вычисления общего корня и размеров — они
    не попадают в ``files``/``created``/``overwritten`` и ``total_bytes``.
    Затем применяется ``flatten_single_root``, и одним ``ssh.exec``
    проверяется наличие итоговых файлов в ``target_dir`` на Deck
    (``stat -c '%n|%s|%Y'``; список путей передаётся через stdin). Каталога
    нет — все файлы считаются создаваемыми.

    Raises:
        ModsError: недопустимый ``game_dir``/``target_subdir``, архив не
            найден/пуст (в т.ч. после исключения ``exclude_root_files``) /битый.
        DeckSSHError / DeckConnectionError: ошибки SSH при проверке файлов.
    """
    game_dir_norm = _normalize_game_dir(game_dir)
    subdir_norm = _normalize_target_subdir(target_subdir)
    target_dir = _target_dir_for(game_dir_norm, subdir_norm)
    archive_str = os.fspath(archive_path) if archive_path is not None else ""
    archive_name = os.path.basename(archive_str)
    title_text = _text(title) or archive_name

    tmp_root = tempfile.mkdtemp(prefix="deckdeck_mod_")
    try:
        extract_dir = os.path.join(tmp_root, "x")
        rel_files = safe_extract_archive(archive_str, extract_dir)
        rel_files = _filter_excluded_root_files(rel_files, exclude_root_files)
        if not rel_files:
            raise ModsError(f"Архив «{archive_name}» не содержит файлов для установки")
        _entries, files, total_bytes = _prepare_archive_entries(
            rel_files, extract_dir, flatten_single_root
        )
        existing = _scan_existing_files(ssh, target_dir, files)
        created = [rel for rel in files if rel not in existing]
        overwritten = [
            ModConflict(path=rel, size=existing[rel][0], mtime=existing[rel][1])
            for rel in files
            if rel in existing
        ]
        return ModInstallPreview(
            archive_name=archive_name,
            title=title_text,
            target_dir=target_dir,
            files=files,
            created=created,
            overwritten=overwritten,
            total_bytes=total_bytes,
            overwritten_bytes=sum(item.size for item in overwritten),
        )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def install_mod_archive(
    ssh: DeckSSH,
    appid: str,
    game_name: str,
    game_dir: str,
    archive_path: str,
    target_subdir: str = "",
    *,
    title: str = "",
    source: str = "archive",
    flatten_single_root: bool = True,
    store: Optional[ModInstallStore] = None,
    package_id: str = "",
    version: str = "",
    exclude_root_files: Iterable[str] = (),
) -> ModInstallRecord:
    """Безопасно установить архив мода в папку игры на Deck.

    1. Архив распаковывается локально во временный каталог
       (:func:`safe_extract_archive`); файлы верхнего уровня архива (без ``/``
       в пути), имя которых без учёта регистра входит в ``exclude_root_files``,
       исключаются до вычисления общего корня/размеров (не попадают в
       ``files``/``created_files``/``overwritten_files`` и на Deck). При
       ``flatten_single_root=True`` общий корневой каталог оставшихся файлов
       убирается.
    2. ``target_subdir`` нормализуется (posix, без ведущего ``/``, ``..``
       запрещены); ``target_dir = game_dir.rstrip('/') + '/' + target_subdir``
       (пустой subdir = корень игры).
    3. До заливки одним ``ssh.exec`` проверяется, какие файлы уже существуют в
       ``target_dir`` (конфликты).
    4. Если есть перезаписываемые файлы — они сохраняются в tar.gz-бэкап
       ``~/.local/share/deckdeck/mod_backups/<uuid4hex>.tar.gz`` (``tar -czf …
       -T -``, список файлов в stdin) и проверяется непустой наличие бэкапа.
       Ошибка бэкапа → :class:`ModsError`, установка отменяется (ничего не
       заливается).
    5. Заливка tar-потока: ``mkdir -p target_dir && tar -xzf - -C target_dir``
       через exec-канал. При ошибке заливки созданный бэкап удаляется
       (best-effort).
    6. Создаётся :class:`ModInstallRecord` (``created_files``,
       ``overwritten_files``, ``backup_path``, ``package_id``, ``version``) и
       добавляется в ``store`` (переданный или ``ModInstallStore()``).

    Returns:
        Созданная запись :class:`ModInstallRecord`.

    Raises:
        ModsError: архив не найден/пуст/ошибка распаковки, недопустимый
            ``game_dir``/``target_subdir``, не указан ``appid``, ошибка
            создания резервной копии.
        DeckSSHError / DeckConnectionError: ошибки SSH/распаковки на Deck.
    """
    appid_str = _text(appid)
    if not appid_str:
        raise ModsError("Не указан AppID игры")
    game_dir_norm = _normalize_game_dir(game_dir)
    subdir_norm = _normalize_target_subdir(target_subdir)
    target_dir = _target_dir_for(game_dir_norm, subdir_norm)
    archive_str = os.fspath(archive_path) if archive_path is not None else ""
    archive_name = os.path.basename(archive_str)

    tmp_root = tempfile.mkdtemp(prefix="deckdeck_mod_")
    try:
        extract_dir = os.path.join(tmp_root, "x")
        rel_files = safe_extract_archive(archive_str, extract_dir)
        rel_files = _filter_excluded_root_files(rel_files, exclude_root_files)
        if not rel_files:
            raise ModsError(f"Архив «{archive_name}» не содержит файлов для установки")
        entries, files, _total_bytes = _prepare_archive_entries(
            rel_files, extract_dir, flatten_single_root
        )

        # 2. Скан конфликтов до заливки.
        existing = _scan_existing_files(ssh, target_dir, files)
        created_files = [rel for rel in files if rel not in existing]
        overwritten_files = [rel for rel in files if rel in existing]

        # 3. Бэкап перезаписываемых файлов (до заливки).
        backup_path = ""
        if overwritten_files:
            backup_path = _create_overwrite_backup(ssh, target_dir, overwritten_files)

        # 4. Заливка tar-потоком; при ошибке — удалить созданный бэкап.
        try:
            tar_bytes = _build_tar_gz(entries)
            _upload_tar_to_deck(ssh, target_dir, tar_bytes)
        except Exception:
            if backup_path:
                _cleanup_backup_file(ssh, backup_path)
            raise

        record = ModInstallRecord(
            id=uuid.uuid4().hex,
            appid=appid_str,
            game_name=_text(game_name),
            game_dir=game_dir_norm,
            target_subdir=subdir_norm,
            target_dir=target_dir,
            title=_text(title) or archive_name,
            source=_text(source) or "archive",
            archive_name=archive_name,
            files=files,
            installed_at=time.time(),
            created_files=sorted(created_files),
            overwritten_files=overwritten_files,
            backup_path=backup_path,
            package_id=_text(package_id),
            version=_text(version),
        )
        target_store = store if store is not None else ModInstallStore()
        target_store.add(record)
        return record
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def _clean_record_rel(rel: Any) -> Optional[str]:
    """Безопасный относительный путь файла из записи (или None)."""
    if not isinstance(rel, str):
        return None
    raw = rel.replace("\\", "/").strip()
    if not raw or "\x00" in raw:
        return None
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return None
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        parts.append(part)
    if not parts:
        return None
    return "/".join(parts)


def _full_target_path(target_dir: str, rel: Any) -> Optional[str]:
    """Полный нормализованный путь файла внутри ``target_dir`` (или None)."""
    clean = _clean_record_rel(rel)
    if clean is None:
        return None
    full = posixpath.normpath(f"{target_dir}/{clean}")
    if not full.startswith(target_dir + "/"):
        return None
    return full


def _record_file_sets(record: ModInstallRecord) -> tuple[list[str], list[str]]:
    """Вернуть ``(created_files, overwritten_files)`` с учётом legacy-записей.

    Legacy-запись (``created_files`` и ``overwritten_files`` пусты, ``files``
    непуст) — все ``files`` считаются созданными модом.
    """
    raw_created = getattr(record, "created_files", None)
    raw_overwritten = getattr(record, "overwritten_files", None)
    created = _str_list(raw_created) if isinstance(raw_created, list) else []
    overwritten = _str_list(raw_overwritten) if isinstance(raw_overwritten, list) else []
    if not created and not overwritten:
        raw_files = getattr(record, "files", None)
        if isinstance(raw_files, list):
            return _str_list(raw_files), []
        return [], []
    return created, overwritten


def _normalize_record_target_dir(record: Any) -> str:
    """Проверить и нормализовать ``record.target_dir`` (абсолютный, не «/»)."""
    raw_target = _text(getattr(record, "target_dir", ""))
    if not raw_target or "\x00" in raw_target:
        raise ModsError("Некорректная запись установки: не указан target_dir")
    target_norm = posixpath.normpath(raw_target)
    if not target_norm.startswith("/") or target_norm in ("/", "//"):
        raise ModsError(f"Некорректный target_dir в записи установки: «{raw_target}»")
    target_dir = ("/" + target_norm.lstrip("/")).rstrip("/")
    if not target_dir:
        raise ModsError(f"Некорректный target_dir в записи установки: «{raw_target}»")
    return target_dir


def _delete_record_files(ssh: Any, sftp: Any, target_dir: str, rels: list[Any]) -> int:
    """Удалить безопасные относительные файлы внутри ``target_dir`` + пустые подкаталоги.

    Отсутствующие файлы игнорируются; возвращает число удалённых файлов.
    """
    deleted = 0
    candidate_dirs: set[str] = set()
    for rel in rels:
        clean = _clean_record_rel(rel)
        if clean is None:
            continue
        norm_full = posixpath.normpath(f"{target_dir}/{clean}")
        if not norm_full.startswith(target_dir + "/"):
            continue
        parent = posixpath.dirname(clean)
        if parent:
            parts = parent.split("/")
            for index in range(1, len(parts) + 1):
                candidate_dirs.add("/".join(parts[:index]))
        try:
            sftp.remove(norm_full)
            deleted += 1
        except Exception as exc:
            if _is_not_found(exc):
                continue
            raise _wrap_sftp_error(
                ssh, f"Не удалось удалить файл мода «{norm_full}»", exc
            ) from exc

    # Попытка удалить опустевшие подкаталоги (сначала самые глубокие).
    for rel_dir in sorted(candidate_dirs, key=lambda d: (d.count("/"), d), reverse=True):
        norm_dir = posixpath.normpath(f"{target_dir}/{rel_dir}")
        if not norm_dir.startswith(target_dir + "/"):
            continue
        try:
            sftp.rmdir(norm_dir)
        except Exception:
            pass
    return deleted


def uninstall_mod_record(ssh: DeckSSH, record: ModInstallRecord) -> int:
    """Удалить мод с Deck: созданные файлы удалить, перезаписанные восстановить.

    * **Legacy-запись** (``created_files`` и ``overwritten_files`` пусты):
      как раньше — удалить все безопасные относительные ``files`` внутри
      ``target_dir``, подчистить опустевшие подкаталоги, вернуть число удалённых.
    * **Новая запись**:
      1. Если ``overwritten_files`` непуст — проверить ``backup_path``
         (абсолютный, существует на Deck; иначе :class:`ModsError`, созданные
         файлы ещё не удаляются), восстановить перезаписанные файлы командой
         ``tar -xzf <backup_path> -C <target_dir> --no-same-owner`` (ошибка →
         :class:`ModsError`) и убедиться, что все перезаписанные файлы
         существуют после восстановления.
      2. Удалить ``created_files`` (безопасные относительные пути; отсутствующие
         игнорируются) и опустевшие подкаталоги в пределах ``target_dir``.
      3. Best-effort удалить файл бэкапа (ошибки игнорируются).
      4. Вернуть число удалённых созданных файлов.

    Журнал установок не изменяется — это делает вызывающий
    (:meth:`ModInstallStore.remove`).

    Raises:
        ModsError: некорректная запись, отсутствие резервной копии, ошибка
            восстановления/проверки перезаписанных файлов.
        DeckSSHError / DeckConnectionError: ошибки SFTP (кроме «файл не найден»).
    """
    target_dir = _normalize_record_target_dir(record)
    raw_created = getattr(record, "created_files", None)
    raw_overwritten = getattr(record, "overwritten_files", None)
    created_list = _str_list(raw_created) if isinstance(raw_created, list) else []
    overwritten_list = _str_list(raw_overwritten) if isinstance(raw_overwritten, list) else []
    legacy = not created_list and not overwritten_list

    if legacy:
        raw_files = getattr(record, "files", None)
        files = raw_files if isinstance(raw_files, list) else []
        sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
        return _delete_record_files(ssh, sftp, target_dir, files)

    # Новые записи: небезопасные пути в списках игнорируются.
    overwritten_rels = [rel for rel in overwritten_list if _clean_record_rel(rel) is not None]
    created_rels = [rel for rel in created_list if _clean_record_rel(rel) is not None]

    sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
    backup_path = _text(getattr(record, "backup_path", ""))
    backup_valid = bool(backup_path) and "\x00" not in backup_path and backup_path.startswith("/")
    backup_norm = ""
    if backup_valid:
        backup_norm = posixpath.normpath(backup_path)
        if backup_norm in ("/", "//"):
            backup_valid = False

    if overwritten_rels:
        # 1. Проверить бэкап и восстановить перезаписанные файлы (до удаления created).
        if not backup_valid:
            raise ModsError(
                "Не указан абсолютный путь к резервной копии перезаписанных файлов (backup_path)"
            )
        try:
            sftp.stat(backup_norm)
        except Exception as exc:
            if _is_not_found(exc):
                raise ModsError(
                    f"Резервная копия перезаписанных файлов не найдена на Deck: {backup_norm}"
                ) from exc
            raise _wrap_sftp_error(
                ssh, f"Не удалось проверить резервную копию «{backup_norm}»", exc
            ) from exc
        restore_cmd = (
            f"tar -xzf {shlex.quote(backup_norm)} -C {shlex.quote(target_dir)} --no-same-owner"
        )
        try:
            result = ssh.exec(restore_cmd, timeout=_BACKUP_TIMEOUT)
        except Exception as exc:
            raise ModsError(
                "Не удалось восстановить перезаписанные файлы из резервной копии: "
                + (_short_details(str(exc)) or type(exc).__name__)
            ) from exc
        raw_code = getattr(result, "exit_code", None)
        exit_code = 1 if raw_code is None else int(raw_code)
        if exit_code != 0:
            stderr = str(getattr(result, "stderr", "") or "").strip()
            stdout = str(getattr(result, "stdout", "") or "").strip()
            details = _short_details(stderr or stdout) or f"код возврата {exit_code}"
            raise ModsError(
                f"Не удалось восстановить перезаписанные файлы из резервной копии: {details}"
            )
        for rel in overwritten_rels:
            clean = _clean_record_rel(rel)
            full = _full_target_path(target_dir, rel)
            if clean is None or full is None:
                continue
            try:
                sftp.stat(full)
            except Exception as exc:
                if _is_not_found(exc):
                    raise ModsError(
                        f"После восстановления не найден перезаписанный файл: «{clean}»"
                    ) from exc
                raise _wrap_sftp_error(
                    ssh, f"Не удалось проверить восстановленный файл «{full}»", exc
                ) from exc

    # 2. Удалить созданные модом файлы и пустые подкаталоги.
    deleted = _delete_record_files(ssh, sftp, target_dir, created_rels)

    # 3. Удалить файл бэкапа (ошибки не критичны).
    if backup_valid and backup_norm:
        try:
            sftp.remove(backup_norm)
        except Exception:
            pass
    return deleted


# ---------------------------------------------------------------------------
# Последний скачанный архив и пресеты папок
# ---------------------------------------------------------------------------

def _default_downloads_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Downloads")


def _keyword_tokens(keywords: Optional[Iterable[str]]) -> Optional[list[str]]:
    """Слова-ключи (casefold, длина >= 3).

    ``None``/пустой список → ``None`` (фильтра нет); непустой список без слов
    длиной >= 3 → ``[]`` (ничего не подходит).
    """
    if keywords is None:
        return None
    if isinstance(keywords, str):
        raw_items = [keywords]
    else:
        try:
            raw_items = [str(item) for item in keywords]
        except TypeError:
            raw_items = []
    if not raw_items:
        return None
    tokens: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        for token in raw.casefold().split():
            token = token.strip()
            if len(token) < 3 or token in seen:
                continue
            seen.add(token)
            tokens.append(token)
    return tokens


def find_latest_downloaded_archive(
    downloads_dir: Optional[str] = None, keywords: Optional[list[str]] = None
) -> Optional[str]:
    """Найти последний по mtime архив модов в каталоге загрузок.

    Расширения: ``.zip .7z .rar .tar .tar.gz .tgz .tar.bz2 .tar.xz``
    (без учёта регистра). ``downloads_dir`` по умолчанию — ``~/Downloads``.
    Если ``keywords`` заданы (непустой список/строка) — имя файла должно
    содержать хотя бы одно ключевое слово (casefold, слова длиной >= 3;
    короткие слова игнорируются). Если по ключам ничего не найдено (в т.ч.
    все слова короче 3 символов) — ``None``.

    Returns:
        Полный путь к файлу или ``None`` (нет каталога/архивов/ошибка).
    """
    directory = os.fspath(downloads_dir) if downloads_dir else _default_downloads_dir()
    try:
        tokens = _keyword_tokens(keywords)
        if tokens is not None and not tokens:
            return None
        if not directory or not os.path.isdir(directory):
            return None
        best_path: Optional[str] = None
        best_key: Optional[tuple[float, str]] = None
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    name = entry.name
                    low = name.casefold()
                    if not low.endswith(_ARCHIVE_EXTENSIONS):
                        continue
                    if not entry.is_file():
                        continue
                    if tokens is not None and not any(tok in low for tok in tokens):
                        continue
                    mtime = float(entry.stat().st_mtime)
                    if not math.isfinite(mtime):
                        mtime = 0.0
                    key = (mtime, low)
                except OSError:
                    continue
                if best_key is None or key > best_key:
                    best_key = key
                    best_path = entry.path
        return best_path
    except Exception:
        return None


_COMPACT_RE = re.compile(r"[^0-9a-z]+")


def _compact(text: str) -> str:
    return _COMPACT_RE.sub("", text.casefold())


def target_presets_for(game_name: str, nexus_domain: str = "") -> list[dict]:
    """Пресеты папки установки мода для игры (первый — по умолчанию).

    Эвристики по домену Nexus и названию игры (casefold, подстроки; для
    названий дополнительно сравнивается «сжатая» форма без пробелов и
    знаков):

    * wow / worldofwarcraft → ``Interface/AddOns``;
    * stardewvalley / stardew → ``Mods``;
    * skyrim / fallout / starfield / oblivion / morrowind / enderal →
      ``""`` (корень игры, подпись «Корень игры (Data/...)»);
    * cyberpunk → ``""``, ``archive/pc/mod``,
      ``bin/x64/plugins/cyber_engine_tweaks/mods``;
    * baldursgate3 → ``""``, ``Mods``;
    * sims4 → ``Mods``;
    * bepinex / lethalcompany / riskofrain / valheim / vrising /
      contentwarning / repo → ``BepInEx/plugins``;
    * иначе универсальный набор: ``""``, ``Mods``, ``mods``, ``Data``,
      ``BepInEx/plugins``.

    Возвращает список словарей ``{"label": ..., "subdir": ...}`` без дублей
    ``subdir``.
    """
    name = _text(game_name)
    domain_cf = _text(nexus_domain).casefold().strip("/")
    name_cf = name.casefold()
    name_compact = _compact(name)

    def has(*tokens: str) -> bool:
        for token in tokens:
            if token == "wow":
                if (
                    domain_cf == "wow"
                    or name_compact.startswith("worldofwarcraft")
                    or re.search(r"\bwow\b", name_cf)
                ):
                    return True
                continue
            if token == "repo":
                if (
                    domain_cf == "repo"
                    or name_compact == "repo"
                    or re.search(r"\brepo\b", name_cf)
                ):
                    return True
                continue
            if token in domain_cf or token in name_cf or token in name_compact:
                return True
        return False

    if has("wow", "worldofwarcraft"):
        table = [("Interface/AddOns — аддоны", "Interface/AddOns")]
    elif has("stardewvalley", "stardew"):
        table = [("Mods — моды SMAPI", "Mods")]
    elif has("skyrim", "fallout", "starfield", "oblivion", "morrowind", "enderal"):
        table = [("Корень игры (Data/...)", "")]
    elif has("cyberpunk"):
        table = [
            ("Корень игры", ""),
            ("archive/pc/mod — архивные моды", "archive/pc/mod"),
            (
                "bin/x64/plugins/cyber_engine_tweaks/mods — CET-моды",
                "bin/x64/plugins/cyber_engine_tweaks/mods",
            ),
        ]
    elif has("baldursgate3"):
        table = [
            ("Корень игры", ""),
            ("Mods — моды (BG3 Mod Manager)", "Mods"),
        ]
    elif has("sims4"):
        table = [("Mods — моды и CC", "Mods")]
    elif has(
        "bepinex",
        "lethalcompany",
        "riskofrain",
        "valheim",
        "vrising",
        "contentwarning",
        "repo",
    ):
        table = [("BepInEx/plugins — плагины BepInEx", "BepInEx/plugins")]
    else:
        table = [
            ("Корень игры", ""),
            ("Mods", "Mods"),
            ("mods", "mods"),
            ("Data", "Data"),
            ("BepInEx/plugins — плагины BepInEx", "BepInEx/plugins"),
        ]

    result: list[dict] = []
    seen: set[str] = set()
    for label, subdir in table:
        if subdir in seen:
            continue
        seen.add(subdir)
        result.append({"label": label, "subdir": subdir})
    return result


# ---------------------------------------------------------------------------
# Автодетект папки установки модов (SPEC_v8 §1)
# ---------------------------------------------------------------------------

#: Маркер «папка игры недоступна/не найдена» в выводе команды сканирования.
TARGET_SCAN_MISSING = "@@DD_MISSING@@"

#: Таймаут сканирования папки игры на Deck (секунды).
_TARGET_SCAN_TIMEOUT = 15.0

#: Фиксированные относительные пути, проверяемые в папке игры.
#: Файлы (F-маркер): winhttp.dll, doorstop_config.ini, version.dll,
#: GameAssembly.dll (IL2CPP); остальные — каталоги (D-маркер).
_TARGET_SCAN_FIXED_PATHS = (
    "BepInEx",
    "BepInEx/plugins",
    "BepInEx/patchers",
    "winhttp.dll",
    "doorstop_config.ini",
    "version.dll",
    "GameAssembly.dll",
    "Mods",
    "mods",
    "Mod",
    "Data",
    "data",
    "Interface/AddOns",
    "archive/pc/mod",
    "bin/x64/plugins/cyber_engine_tweaks/mods",
    "bin/x64/plugins/cyber_engine_tweaks",
    "r6",
    "Content/Mods",
    "Content/mods",
    "user/mods",
    "Plugins",
    "plugins",
    "ModLoader",
    "MelonLoader",
    "Patches",
    "patches",
    "~mods",
    "Content/Paks/~mods",
    "StreamingAssets/Mods",
)

#: Универсальный набор пресетов (для проверки «общих» пресетов Unity-фолбэка).
_UNIVERSAL_PRESET_SUBDIRS = ["", "Mods", "mods", "Data", "BepInEx/plugins"]

#: Подписи кандидатов автодетекта (subdir → label).
_TARGET_LABELS = {
    "BepInEx/plugins": "BepInEx/plugins — плагины BepInEx",
    "bin/x64/plugins/cyber_engine_tweaks/mods": (
        "bin/x64/plugins/cyber_engine_tweaks/mods — CET-моды"
    ),
    "archive/pc/mod": "archive/pc/mod — архивные моды",
    "Interface/AddOns": "Interface/AddOns — аддоны",
    "Mods": "Mods — моды",
    "mods": "mods — моды",
    "Data": "Data — моды и плагины",
    "data": "data — моды и плагины",
    "user/mods": "user/mods — моды",
    "Content/Mods": "Content/Mods — моды",
    "Content/mods": "Content/mods — моды",
    "Plugins": "Plugins — плагины",
    "plugins": "plugins — плагины",
    "ModLoader": "ModLoader — моды",
    "Patches": "Patches — патчи",
    "patches": "patches — патчи",
}


@dataclass
class ModTargetSuggestion:
    """Результат автодетекта папки установки модов в папке игры на Deck."""

    subdir: str                 # относительный путь внутри папки игры ("" — корень)
    label: str                  # читаемая подпись папки (без префикса «Авто:»)
    reason: str = ""            # почему выбрано (для подсказки/тултипа)
    confidence: str = "none"    # "high" | "medium" | "low" | "none"
    exists: bool = False        # папка уже существует на Deck
    entries: int = 0            # число элементов в существующей папке (0 если нет/пусто)
    candidates: list[dict] = field(default_factory=list)
    # candidates: [{"subdir","label","reason","score","confidence","exists","entries"}, ...]
    # по убыванию score
    il2cpp: bool = False        # в папке игры найден GameAssembly.dll (Unity IL2CPP)


def _empty_target_scan() -> dict:
    """Пустой результат сканирования (ok=False)."""
    return {
        "ok": False,
        "dirs": {},
        "files": [],
        "unity_data": [],
        "paks": [],
        "esm": False,
    }


def build_target_scan_command(game_dir: str) -> str:
    """Собрать одну POSIX-sh команду сканирования папки игры на Deck.

    Команда переходит в ``game_dir`` (при ошибке печатает ``@@DD_MISSING@@``
    и выходит с кодом 0) и печатает маркеры (разделитель — табуляция,
    пути относительные, имена с пробелами допустимы):

    * ``D<TAB><entries><TAB><path>`` — существующий каталог из фиксированного
      списка (``entries = ls -A -- "$path" | wc -l``);
    * ``F<TAB>0<TAB><path>`` — существующий файл (``winhttp.dll``,
      ``doorstop_config.ini``, ``version.dll``, ``GameAssembly.dll``);
    * ``U<TAB>0<TAB><name>`` — Unity-каталоги данных ``*_Data``;
    * ``P<TAB><entries><TAB><mods_entries|-><TAB><path>`` — Unreal Engine
      ``Content/Paks`` в корне и ``*/Content/Paks`` (кроме ``Engine``);
      ``mods_entries`` — элементов в ``~mods`` или ``-``, если её нет;
    * ``E<TAB>1<TAB>Data`` — в ``Data`` есть хотя бы один ``*.esm``.

    Для пустого или относительного ``game_dir`` возвращается команда,
    печатающая только ``@@DD_MISSING@@``.
    """
    raw = str(game_dir or "").strip()
    missing_cmd = f"printf '{TARGET_SCAN_MISSING}\\n'"
    if not raw or not raw.startswith("/"):
        return missing_cmd
    quoted = shlex.quote(raw)
    fixed_paths = " ".join(shlex.quote(path) for path in _TARGET_SCAN_FIXED_PATHS)
    lines = [
        f"cd -- {quoted} 2>/dev/null || {{ printf '{TARGET_SCAN_MISSING}\\n'; exit 0; }}",
        f"for p in {fixed_paths}; do",
        '  if [ -d "$p" ]; then printf \'D\\t%s\\t%s\\n\' '
        '"$(ls -A -- "$p" 2>/dev/null | wc -l | tr -d \' \')" "$p";',
        "  elif [ -f \"$p\" ]; then printf 'F\\t0\\t%s\\n' \"$p\"; fi",
        "done",
        'for d in *_Data; do [ -d "$d" ] && printf \'U\\t0\\t%s\\n\' "$d"; done',
        'for p in "Content/Paks" */Content/Paks; do',
        '  [ -d "$p" ] || continue',
        '  case "$p" in Engine/*) continue ;; esac',
        '  n=$(ls -A -- "$p" 2>/dev/null | wc -l | tr -d \' \')',
        '  if [ -d "$p/~mods" ]; then m=$(ls -A -- "$p/~mods" 2>/dev/null | wc -l | tr -d \' \'); '
        "else m=-; fi",
        "  printf 'P\\t%s\\t%s\\t%s\\n' \"$n\" \"$m\" \"$p\"",
        "done",
        "if [ -d Data ]; then for f in Data/*.esm; do "
        "if [ -f \"$f\" ]; then printf 'E\\t1\\tData\\n'; break; fi; done; fi",
    ]
    return "\n".join(lines)


def _parse_scan_nonneg_int(value: Any) -> Optional[int]:
    """Неотрицательное целое из поля маркера (иначе None)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    text = str(value if value is not None else "").strip()
    if not text or not text.isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def parse_target_scan(stdout: str) -> dict:
    """Терпимо разобрать вывод :func:`build_target_scan_command`.

    Возвращает словарь::

        {"ok": bool,            # False если @@DD_MISSING@@ / пусто / нет маркеров
         "dirs": {path: int},   # D-маркеры
         "files": [path, ...],  # F-маркеры
         "unity_data": [name, ...],
         "paks": [{"path": str, "entries": int, "mods_entries": Optional[int]}, ...],
         "esm": bool}

    Неизвестные и битые строки игнорируются; исключений не бросает.
    """
    result = _empty_target_scan()
    if not isinstance(stdout, str) or not stdout:
        return result
    missing = False
    for raw_line in stdout.split("\n"):
        line = raw_line.rstrip("\r")
        if not line.strip():
            continue
        if line.strip() == TARGET_SCAN_MISSING:
            missing = True
            break
        parts = line.split("\t")
        kind = parts[0]
        if kind == "D":
            if len(parts) < 3:
                continue
            entries = _parse_scan_nonneg_int(parts[1])
            path = "\t".join(parts[2:])
            if entries is None or not path.strip():
                continue
            result["dirs"][path] = entries
        elif kind == "F":
            if len(parts) < 3:
                continue
            path = "\t".join(parts[2:])
            if not path.strip():
                continue
            if path not in result["files"]:
                result["files"].append(path)
        elif kind == "U":
            if len(parts) < 3:
                continue
            name = "\t".join(parts[2:])
            if not name.strip():
                continue
            if name not in result["unity_data"]:
                result["unity_data"].append(name)
        elif kind == "P":
            if len(parts) < 4:
                continue
            entries = _parse_scan_nonneg_int(parts[1])
            if entries is None:
                continue
            mods_raw = parts[2].strip()
            if mods_raw == "-":
                mods_entries: Optional[int] = None
            else:
                mods_entries = _parse_scan_nonneg_int(mods_raw)
                if mods_entries is None:
                    continue
            path = "\t".join(parts[3:])
            if not path.strip():
                continue
            result["paks"].append(
                {"path": path, "entries": entries, "mods_entries": mods_entries}
            )
        elif kind == "E":
            if len(parts) >= 2 and parts[1].strip() == "1":
                result["esm"] = True
        # Прочие/неизвестные строки игнорируются.
    if missing:
        return _empty_target_scan()
    result["ok"] = bool(
        result["dirs"]
        or result["files"]
        or result["unity_data"]
        or result["paks"]
        or result["esm"]
    )
    return result


def _confidence_for_score(score: int) -> str:
    if score >= 80:
        return "high"
    if score >= 55:
        return "medium"
    if score >= 40:
        return "low"
    return "none"


def _scan_int(value: Any, default: int = 0) -> int:
    """Неотрицательное целое из значения scan (мусор → default)."""
    parsed = _parse_scan_nonneg_int(value)
    if parsed is not None:
        return parsed
    if isinstance(value, float) and math.isfinite(value):
        return max(int(value), 0)
    return default


def _scan_str_list(value: Any) -> list[str]:
    """Список непустых строк из значения scan (не-list/мусор → [])."""
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if isinstance(item, str) and item.strip() and item not in result:
            result.append(item)
    return result


def _normalize_target_scan(scan: Any) -> tuple[bool, dict[str, int], set[str], list[str], list[dict], bool]:
    """Терпимо нормализовать scan (не бросает исключений на мусоре)."""
    if not isinstance(scan, dict):
        return False, {}, set(), [], [], False
    ok = bool(scan.get("ok"))
    dirs: dict[str, int] = {}
    dirs_raw = scan.get("dirs")
    if isinstance(dirs_raw, dict):
        for key, value in dirs_raw.items():
            if isinstance(key, str) and key:
                dirs[key] = _scan_int(value, 0)
    files = set(_scan_str_list(scan.get("files")))
    unity_data = _scan_str_list(scan.get("unity_data"))
    paks: list[dict] = []
    paks_raw = scan.get("paks")
    if isinstance(paks_raw, (list, tuple)):
        for item in paks_raw:
            if not isinstance(item, dict):
                continue
            path = item.get("path")
            if not isinstance(path, str) or not path.strip():
                continue
            entries = _scan_int(item.get("entries"), 0)
            mods_raw = item.get("mods_entries")
            if mods_raw is None:
                mods_entries: Optional[int] = None
            else:
                parsed = _parse_scan_nonneg_int(mods_raw)
                if parsed is None and isinstance(mods_raw, float) and math.isfinite(mods_raw):
                    parsed = max(int(mods_raw), 0)
                mods_entries = parsed
                if mods_entries is None and mods_raw != "-":
                    # Некорректное значение — считаем, что ~mods нет.
                    mods_entries = None
            paks.append({"path": path, "entries": entries, "mods_entries": mods_entries})
    esm = bool(scan.get("esm"))
    return ok, dirs, files, unity_data, paks, esm


def _preset_candidate(preset: dict, index: int, dirs: dict[str, int]) -> dict:
    subdir = str(preset.get("subdir") or "")
    exists = True if subdir == "" else (subdir in dirs)
    entries = 0 if subdir == "" else (dirs.get(subdir, 0) if exists else 0)
    score = 25 if index == 0 else 18
    return {
        "subdir": subdir,
        "label": str(preset.get("label") or subdir or "Корень игры"),
        "reason": "пресет по умолчанию для игры" if index == 0 else "пресет для игры",
        "score": score,
        "exists": exists,
        "entries": entries,
    }


def _finalize_candidates(candidates: dict[str, dict]) -> list[dict]:
    """Отсортировать кандидатов по ``(-score, subdir)`` и добавить confidence."""
    result: list[dict] = []
    for cand in sorted(candidates.values(), key=lambda c: (-c["score"], c["subdir"])):
        result.append(
            {
                "subdir": cand["subdir"],
                "label": cand["label"],
                "reason": cand["reason"],
                "score": cand["score"],
                "confidence": _confidence_for_score(cand["score"]),
                "exists": bool(cand["exists"]),
                "entries": int(cand["entries"]),
            }
        )
    return result


def suggest_mod_target(
    scan: dict, game_name: str = "", nexus_domain: str = ""
) -> ModTargetSuggestion:
    """Выбрать папку установки модов по результатам сканирования папки игры.

    Чистая функция: правила (баллы) для BepInEx/plugins, CET-модов,
    ``archive/pc/mod`` (+ ``r6``), ``Interface/AddOns``, MelonLoader, ``Mods``,
    ``mods``, ``user/mods``, ``Content/Mods``/``Content/mods``, ``Data``
    (+ ``.esm``), ``Plugins``/``ModLoader``/``Patches``, UE ``~mods``,
    Unity-фолбэк (только для «общих» пресетов) и пресеты игры
    (:func:`target_presets_for`). Лучший кандидат — максимум по
    ``(score, exists, entries)``, при равенстве — лексикографически меньший
    ``subdir``. На мусорном ``scan`` не бросает исключений и возвращает
    fallback — первый пресет с ``confidence="none"``.
    """
    ok, dirs, files, unity_data, paks, esm = _normalize_target_scan(scan)
    il2cpp = bool(ok and "GameAssembly.dll" in files)
    presets = target_presets_for(game_name, nexus_domain)
    candidates: dict[str, dict] = {}

    def add(subdir: str, reason: str, score: int, exists: bool = False,
            entries: int = 0, label: Optional[str] = None) -> None:
        cand = {
            "subdir": subdir,
            "label": label if label is not None else _TARGET_LABELS.get(subdir, subdir),
            "reason": reason,
            "score": int(score),
            "exists": bool(exists),
            "entries": max(int(entries), 0),
        }
        old = candidates.get(subdir)
        if old is None or (
            cand["score"], cand["exists"], cand["entries"]
        ) > (old["score"], old["exists"], old["entries"]):
            candidates[subdir] = cand

    if ok:
        # 1. BepInEx/plugins
        plugins_dir = "BepInEx/plugins"
        if plugins_dir in dirs:
            n = dirs[plugins_dir]
            if n > 0:
                add(
                    plugins_dir,
                    f"найдена папка BepInEx/plugins (элементов: {n})",
                    100,
                    exists=True,
                    entries=n,
                )
            else:
                add(
                    plugins_dir,
                    "найдена папка BepInEx/plugins (пусто)",
                    86,
                    exists=True,
                    entries=0,
                )
        elif "BepInEx" in dirs or "winhttp.dll" in files or "doorstop_config.ini" in files:
            add(
                plugins_dir,
                "BepInEx установлен — плагины кладутся в BepInEx/plugins",
                86,
                exists=False,
                entries=0,
            )

        # 2. CET-моды (Cyberpunk 2077)
        cet_mods = "bin/x64/plugins/cyber_engine_tweaks/mods"
        cet_root = "bin/x64/plugins/cyber_engine_tweaks"
        if cet_mods in dirs:
            n = dirs[cet_mods]
            if n > 0:
                add(
                    cet_mods,
                    f"найдена папка {cet_mods} (элементов: {n})",
                    98,
                    exists=True,
                    entries=n,
                )
            else:
                add(
                    cet_mods,
                    f"найдена папка {cet_mods} (пусто)",
                    84,
                    exists=True,
                    entries=0,
                )
        elif cet_root in dirs:
            add(
                cet_mods,
                "CET установлен — моды в …/mods",
                80,
                exists=False,
                entries=0,
            )

        # 3. archive/pc/mod (+ REDengine r6)
        pc_mod = "archive/pc/mod"
        if pc_mod in dirs:
            n = dirs[pc_mod]
            if n > 0:
                add(
                    pc_mod,
                    f"найдена папка archive/pc/mod (элементов: {n})",
                    96,
                    exists=True,
                    entries=n,
                )
            else:
                add(pc_mod, "найдена папка archive/pc/mod (пусто)", 82, exists=True, entries=0)
        elif "r6" in dirs:
            add(
                pc_mod,
                "REDengine (r6): архивные моды кладутся в archive/pc/mod (папка будет создана)",
                68,
                exists=False,
                entries=0,
            )

        # 4. Interface/AddOns (WoW)
        addons = "Interface/AddOns"
        if addons in dirs:
            n = dirs[addons]
            if n > 0:
                add(
                    addons,
                    f"найдена папка Interface/AddOns (элементов: {n}) — аддоны WoW",
                    95,
                    exists=True,
                    entries=n,
                )
            else:
                add(
                    addons,
                    "найдена папка Interface/AddOns (пусто) — аддоны WoW",
                    82,
                    exists=True,
                    entries=0,
                )

        # 5. MelonLoader → Mods
        if "MelonLoader" in dirs:
            add(
                "Mods",
                "найден MelonLoader — моды кладутся в Mods",
                84,
                exists="Mods" in dirs,
                entries=dirs.get("Mods", 0),
            )

        # 6–7. Mods / mods
        if "Mods" in dirs:
            n = dirs["Mods"]
            if n > 0:
                add("Mods", f"найдена папка Mods (элементов: {n})", 90, exists=True, entries=n)
            else:
                add("Mods", "найдена папка Mods (пусто)", 66, exists=True, entries=0)
        if "mods" in dirs:
            n = dirs["mods"]
            if n > 0:
                add("mods", f"найдена папка mods (элементов: {n})", 76, exists=True, entries=n)
            else:
                add("mods", "найдена папка mods (пусто)", 56, exists=True, entries=0)

        # 8. user/mods
        if "user/mods" in dirs:
            n = dirs["user/mods"]
            if n > 0:
                add(
                    "user/mods",
                    f"найдена папка user/mods (элементов: {n})",
                    88,
                    exists=True,
                    entries=n,
                )
            else:
                add("user/mods", "найдена папка user/mods (пусто)", 76, exists=True, entries=0)

        # 9. Content/Mods / Content/mods
        for content_mods in ("Content/Mods", "Content/mods"):
            if content_mods in dirs:
                n = dirs[content_mods]
                if n > 0:
                    add(
                        content_mods,
                        f"найдена папка {content_mods} (элементов: {n})",
                        84,
                        exists=True,
                        entries=n,
                    )
                else:
                    add(
                        content_mods,
                        f"найдена папка {content_mods} (пусто)",
                        66,
                        exists=True,
                        entries=0,
                    )

        # 10. Data (Bethesda .esm) / data
        if "Data" in dirs:
            n = dirs["Data"]
            if esm:
                add(
                    "Data",
                    "найдена папка Data с плагинами (.esm)",
                    88,
                    exists=True,
                    entries=n,
                )
            else:
                add("Data", "найдена папка Data", 52, exists=True, entries=n)
        if "data" in dirs:
            add("data", "найдена папка data", 46, exists=True, entries=dirs["data"])

        # 11. Plugins/plugins, ModLoader, Patches/patches
        for subdir in ("Plugins", "plugins"):
            if subdir in dirs:
                n = dirs[subdir]
                if n > 0:
                    add(
                        subdir,
                        f"найдена папка {subdir} (элементов: {n})",
                        54,
                        exists=True,
                        entries=n,
                    )
                else:
                    add(subdir, f"найдена папка {subdir} (пусто)", 40, exists=True, entries=0)
        if "ModLoader" in dirs:
            n = dirs["ModLoader"]
            if n > 0:
                add(
                    "ModLoader",
                    f"найдена папка ModLoader (элементов: {n})",
                    58,
                    exists=True,
                    entries=n,
                )
            else:
                add("ModLoader", "найдена папка ModLoader (пусто)", 44, exists=True, entries=0)
        for subdir in ("Patches", "patches"):
            if subdir in dirs:
                n = dirs[subdir]
                if n > 0:
                    add(
                        subdir,
                        f"найдена папка {subdir} (элементов: {n})",
                        48,
                        exists=True,
                        entries=n,
                    )
                else:
                    add(subdir, f"найдена папка {subdir} (пусто)", 36, exists=True, entries=0)

        # 12. Unreal Engine: Content/Paks и */Content/Paks
        for pak in sorted(paks, key=lambda p: p["path"]):
            raw_path = pak["path"].strip()
            path = raw_path.rstrip("/")
            if not path:
                continue
            subdir = f"{path}/~mods"
            label = f"{subdir} — UE-моды (.pak)"
            mods_entries = pak.get("mods_entries")
            if mods_entries is not None:
                m = max(int(mods_entries), 0)
                add(
                    subdir,
                    f"UE-игра: найдена папка {path}/~mods (элементов: {m})",
                    92 if m > 0 else 78,
                    exists=True,
                    entries=m,
                    label=label,
                )
            else:
                add(
                    subdir,
                    f"UE-игра: {path} — моды .pak/.utoc/.ucas кладутся в ~mods "
                    "(папка будет создана)",
                    64,
                    exists=False,
                    entries=0,
                    label=label,
                )

        # 13. Unity-фолбэк (только для «общих» пресетов игры)
        preset_subdirs = [str(p.get("subdir") or "") for p in presets]
        if (
            unity_data
            and "BepInEx/plugins" not in candidates
            and preset_subdirs == _UNIVERSAL_PRESET_SUBDIRS
        ):
            add(
                "BepInEx/plugins",
                f"Unity-игра ({unity_data[0]}): плагины BepInEx кладутся в "
                "BepInEx/plugins (BepInEx не обнаружен; сам BepInEx ставится в "
                "корень игры)",
                46,
                exists=False,
                entries=0,
            )

    # 14. Пресеты игры (только если для subdir ещё нет кандидата с большим score)
    for index, preset in enumerate(presets):
        cand = _preset_candidate(preset, index, dirs)
        old = candidates.get(cand["subdir"])
        if old is not None and old["score"] >= cand["score"]:
            continue
        candidates[cand["subdir"]] = cand

    has_rule_candidate = any(c["score"] > 25 for c in candidates.values())
    first_preset = presets[0]
    first_subdir = str(first_preset.get("subdir") or "")
    first_label = str(first_preset.get("label") or first_subdir or "Корень игры")

    if not ok or not has_rule_candidate:
        # Ничего не найдено (или scan пуст/невалиден) → первый пресет.
        ordered = _finalize_candidates(candidates)
        return ModTargetSuggestion(
            subdir=first_subdir,
            label=first_label,
            reason="Типовые папки модов не найдены — выбран пресет по умолчанию",
            confidence="none",
            exists=(first_subdir == ""),
            entries=0,
            candidates=ordered,
            il2cpp=il2cpp,
        )

    ordered = _finalize_candidates(candidates)
    best = min(
        ordered,
        key=lambda c: (
            -c["score"],
            -1 if c["exists"] else 0,
            -c["entries"],
            c["subdir"],
        ),
    )
    return ModTargetSuggestion(
        subdir=best["subdir"],
        label=best["label"],
        reason=best["reason"],
        confidence=best["confidence"],
        exists=bool(best["exists"]),
        entries=int(best["entries"]),
        candidates=ordered,
        il2cpp=il2cpp,
    )


def detect_mod_target(
    ssh: DeckSSH, game_name: str, game_dir: str, nexus_domain: str = ""
) -> ModTargetSuggestion:
    """Просканировать папку игры на Deck и предложить папку установки модов.

    Выполняет :func:`build_target_scan_command` через ``ssh.exec`` (timeout 15 с),
    разбирает вывод :func:`parse_target_scan` и выбирает папку
    :func:`suggest_mod_target`. Никогда не выбрасывает исключений:

    * пустой/относительный ``game_dir`` → fallback-пресет с причиной
      «Папка игры неизвестна — …» (без выполнения команды);
    * любая ошибка SSH/таймаут и т.п. → fallback-пресет с причиной
      «Не удалось просканировать папку игры: <короткий текст>».
    """
    raw_dir = str(game_dir or "").strip()
    if not raw_dir or not raw_dir.startswith("/"):
        suggestion = suggest_mod_target(_empty_target_scan(), game_name, nexus_domain)
        suggestion.reason = "Папка игры неизвестна — выбран пресет по умолчанию"
        return suggestion
    try:
        command = build_target_scan_command(game_dir)
        result = ssh.exec(command, timeout=_TARGET_SCAN_TIMEOUT)
        stdout = getattr(result, "stdout", "") or ""
        scan = parse_target_scan(stdout)
        return suggest_mod_target(scan, game_name, nexus_domain)
    except Exception as exc:
        suggestion = suggest_mod_target(_empty_target_scan(), game_name, nexus_domain)
        text = " ".join(str(exc).split()) or type(exc).__name__
        if len(text) > 140:
            text = text[:137].rstrip() + "..."
        suggestion.reason = f"Не удалось просканировать папку игры: {text}"
        return suggestion
