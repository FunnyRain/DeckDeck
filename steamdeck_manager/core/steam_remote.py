"""Steam Remote Install: поиск в Steam Store (с ПК), установка/удаление на Deck.

* :func:`store_search` / :func:`app_details` — запросы к Steam Store API с ПК
  (``urllib``, User-Agent, timeout 12 с); ошибки → :class:`SteamStoreError`;
* :func:`parse_appid` — извлечь AppID из числа, ссылки на магазин или
  ``steam://``-ссылки;
* :func:`build_install_url` / :func:`build_uninstall_url` —
  ``steam://install/<appid>`` / ``steam://uninstall/<appid>``;
* :func:`remote_install` / :func:`remote_uninstall` — отправить Steam на Deck
  команду установки/удаления (``nohup setsid /usr/bin/steam "steam://…"``),
  не дожидаясь Steam;
* :func:`parse_install_status` / :func:`get_install_status` — статус установки
  по ``appmanifest_<appid>.acf`` (SFTP; при отсутствии — поиск в дополнительных
  библиотеках из ``libraryfolders.vdf``) и каталогу
  ``steamapps/downloading/<appid>``.
"""

from __future__ import annotations

import errno
import json
import math
import posixpath
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Optional

import paramiko

from .deck_ops import REMOTE_ENV_PREFIX
from .games import parse_acf, parse_library_folders
from .ssh_client import CommandResult, DeckConnectionError, DeckSSH

__all__ = [
    "SteamStoreError",
    "StoreItem",
    "InstallStatus",
    "parse_appid",
    "store_search",
    "app_details",
    "build_install_url",
    "build_uninstall_url",
    "remote_install",
    "remote_uninstall",
    "parse_install_status",
    "get_install_status",
    "build_remote_steam_command",
    "IMAGE_URL_TEMPLATE",
    "format_price_cents",
]

#: Шаблон стандартной обложки игры в Steam Store.
IMAGE_URL_TEMPLATE = (
    "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
)
_STORE_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
_APP_DETAILS_URL = "https://store.steampowered.com/api/appdetails"
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0 Safari/537.36 DeckDeck/3.1"
)
_HTTP_TIMEOUT = 12.0
_MAX_MANIFEST_BYTES = 4_000_000
#: Регион/язык запросов к Steam Store API. Для региона RU Steam может не отдавать
#: цены и детали приложений, поэтому запрашиваем US/English (цены в USD).
_STORE_CC = "us"
_STORE_LANG = "english"
#: Символы валют для не-USD цен (USD форматируется отдельно: ``$59.99``).
_CURRENCY_SYMBOLS = {"RUB": "₽", "EUR": "€"}

_APPID_RE = re.compile(
    r"(?:store\.steampowered\.com/app/(\d+)(?=$|[^0-9A-Za-z])"
    r"|steam://(?:install|run|uninstall)/(\d+)(?=$|[^0-9A-Za-z]))",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Модели и исключения
# ---------------------------------------------------------------------------

class SteamStoreError(Exception):
    """Ошибка обращения к Steam Store API или неожиданный формат ответа."""


@dataclass
class StoreItem:
    """Результат поиска/деталей игры в Steam Store."""

    appid: str
    name: str
    price: str          # "Бесплатно" | "1 999 ₽" | "" (если цена неизвестна)
    is_free: bool
    image_url: str      # https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/<appid>/header.jpg
    platforms: str = ""  # "Win, Mac, Linux" (если есть в ответе)


@dataclass
class InstallStatus:
    """Статус установки игры на Deck."""

    appid: str
    found: bool             # есть манифест (appmanifest_<appid>.acf)
    name: str
    state: str              # "not_installed" | "starting" | "downloading" | "installed" | "updating" | "unknown"
    bytes_downloaded: int
    bytes_total: int
    percent: Optional[float]   # 0..100, None если неизвестно
    size_on_disk: int
    buildid: str
    raw_state_flags: int = 0


# ---------------------------------------------------------------------------
# AppID, ссылки, форматирование
# ---------------------------------------------------------------------------

def _validate_appid(appid: Any) -> str:
    """Проверить, что AppID — только цифры; вернуть строку без пробелов."""
    if isinstance(appid, bool) or appid is None:
        raise ValueError(f"AppID должен состоять только из цифр: {appid!r}")
    text = str(appid).strip()
    if not text or not text.isdigit():
        raise ValueError(f"AppID должен состоять только из цифр: {appid!r}")
    return text


def parse_appid(text: str) -> Optional[str]:
    """Извлечь AppID из числа, ссылки на Steam Store или ``steam://``-ссылки.

    Примеры: ``"990080"``, ``"https://store.steampowered.com/app/990080/Hogwarts_Legacy/"``,
    ``"store.steampowered.com/app/620"``, ``"steam://install/620"``,
    ``"steam://run/620"`` → ``"990080"`` / ``"620"``; иначе ``None``.
    """
    if not isinstance(text, str):
        return None
    value = text.strip()
    if not value:
        return None
    if value.isdigit():
        return value
    match = _APPID_RE.search(value)
    if not match:
        return None
    return match.group(1) or match.group(2)


def build_install_url(appid: str) -> str:
    """``steam://install/<appid>`` (appid только цифры, иначе :class:`ValueError`)."""
    return f"steam://install/{_validate_appid(appid)}"


def build_uninstall_url(appid: str) -> str:
    """``steam://uninstall/<appid>`` (appid только цифры, иначе :class:`ValueError`)."""
    return f"steam://uninstall/{_validate_appid(appid)}"


def _group_thousands(value: int) -> str:
    """Целое с разделением разрядов пробелом: 1999 → ``"1 999"``."""
    return f"{value:,}".replace(",", " ")


def format_price_cents(final_cents: Any, currency: str) -> Optional[str]:
    """Цена из минорных единиц: USD → ``"$59.99"``, RUB → ``"1 999 ₽"``.

    * **USD** (как в Steam Store с ``cc=us``): знак ``$`` перед числом, точка и
      всегда два знака после неё (``5999`` → ``"$59.99"``, ``599`` → ``"$5.99"``,
      ``50000`` → ``"$500.00"``; разряды через запятую: ``"$1,234.56"``).
    * Прочие валюты: дробная часть (если есть) через запятую с двумя знаками;
      символ валюты: RUB→₽, EUR→€, иначе код валюты (``"12,34 GBP"``).

    Некорректное/отрицательное значение → ``None``.
    """
    if isinstance(final_cents, bool) or final_cents is None:
        return None
    try:
        value = float(final_cents)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value < 0:
        return None
    cents = int(round(value))
    whole, frac = divmod(cents, 100)
    code = str(currency or "").strip().upper()
    if code == "USD":
        return f"${whole:,}.{frac:02d}"
    number = _group_thousands(whole)
    if frac:
        number = f"{number},{frac:02d}"
    symbol = _CURRENCY_SYMBOLS.get(code)
    if symbol:
        return f"{number} {symbol}"
    if code:
        return f"{number} {code}"
    return number


def _parse_platforms(raw: Any) -> str:
    """``{"windows": true, "mac": false, "linux": true}`` → ``"Win, Linux"``."""
    if not isinstance(raw, dict):
        return ""
    names: list[str] = []
    for key, label in (("windows", "Win"), ("mac", "Mac"), ("linux", "Linux")):
        if raw.get(key):
            names.append(label)
    return ", ".join(names)


# ---------------------------------------------------------------------------
# Steam Store API (запросы с ПК)
# ---------------------------------------------------------------------------

def _http_get_json(url: str) -> dict:
    """GET JSON с Steam API (User-Agent, timeout 12 с); ошибки → SteamStoreError."""
    request = urllib.request.Request(
        url,
        headers={"User-Agent": _USER_AGENT, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=_HTTP_TIMEOUT) as response:
            raw = response.read()
    except Exception as exc:
        raise SteamStoreError(f"Не удалось обратиться к Steam API: {exc}") from exc
    try:
        if isinstance(raw, (bytes, bytearray)):
            text = bytes(raw).decode("utf-8", errors="replace")
        else:
            text = str(raw)
        payload = json.loads(text)
    except Exception as exc:
        raise SteamStoreError(f"Steam API вернул некорректный JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise SteamStoreError("Steam API вернул неожиданный ответ")
    return payload


def _item_from_search(raw: Any) -> Optional[StoreItem]:
    """Преобразовать элемент ответа storesearch в :class:`StoreItem` (или None)."""
    if not isinstance(raw, dict):
        return None
    raw_id = raw.get("id")
    appid = ""
    if isinstance(raw_id, bool) or raw_id is None:
        return None
    if isinstance(raw_id, int):
        if raw_id <= 0:
            return None
        appid = str(raw_id)
    elif isinstance(raw_id, float):
        if not math.isfinite(raw_id) or raw_id <= 0 or raw_id != int(raw_id):
            return None
        appid = str(int(raw_id))
    elif isinstance(raw_id, str):
        text = raw_id.strip()
        if not text.isdigit():
            return None
        appid = text
    else:
        return None

    name = str(raw.get("name") or "").strip() or appid
    price_obj = raw.get("price")
    if price_obj is None:
        price_text, is_free = "Бесплатно", True
    elif isinstance(price_obj, dict):
        final = price_obj.get("final")
        if isinstance(final, bool) or final is None:
            price_text, is_free = "", False
        else:
            try:
                final_num = float(final)
            except (TypeError, ValueError):
                final_num = None
            if final_num is None or not math.isfinite(final_num) or final_num < 0:
                price_text, is_free = "", False
            elif final_num == 0:
                price_text, is_free = "Бесплатно", True
            else:
                formatted = format_price_cents(
                    final_num, str(price_obj.get("currency") or "")
                )
                price_text, is_free = (formatted or ""), False
    else:
        price_text, is_free = "", False

    return StoreItem(
        appid=appid,
        name=name,
        price=price_text,
        is_free=is_free,
        image_url=IMAGE_URL_TEMPLATE.format(appid=appid),
        platforms=_parse_platforms(raw.get("platforms")),
    )


def store_search(query: str, limit: int = 12) -> list[StoreItem]:
    """Поиск игр в Steam Store (запрос с ПК, не через Deck).

    GET ``https://store.steampowered.com/api/storesearch/?term=<query>&cc=us&l=english``
    (User-Agent, timeout 12 с). Регион US/English: для RU Steam может не отдавать
    цены. Элементы без числового ``id`` пропускаются. Цена: ``price.final / 100``
    в USD → ``$59.99`` (если API вернул другую валюту — символ по валюте:
    RUB→₽, EUR→€, иначе код); нет ``price`` или ``final == 0`` →
    «Бесплатно» / ``is_free=True``. ``image_url`` — стандартная обложка ``header.jpg``.

    Returns:
        До ``limit`` результатов (пустой запрос / ``limit <= 0`` → ``[]`` без сети).

    Raises:
        SteamStoreError: сетевые/HTTP/JSON ошибки и неожиданный формат ответа.
    """
    text = str(query or "").strip()
    try:
        limit_int = int(limit)
    except (TypeError, ValueError):
        limit_int = 12
    if not text or limit_int <= 0:
        return []
    params = urllib.parse.urlencode({"term": text, "cc": _STORE_CC, "l": _STORE_LANG})
    payload = _http_get_json(f"{_STORE_SEARCH_URL}?{params}")
    items_raw = payload.get("items")
    if not isinstance(items_raw, list):
        raise SteamStoreError("Steam API вернул неожиданный ответ (нет списка items)")
    result: list[StoreItem] = []
    for raw in items_raw:
        item = _item_from_search(raw)
        if item is not None:
            result.append(item)
    return result[:limit_int]


def app_details(appid: str) -> StoreItem:
    """Детали приложения из Steam Store API (запрос с ПК).

    GET ``https://store.steampowered.com/api/appdetails?appids=<appid>&cc=us&l=english``
    (регион US/English: для RU Steam может вернуть ``success=false``); берёт
    ``data[name]``, ``is_free``, ``price_overview.final_formatted`` (USD, напр.
    ``"$5.99"``; или «Бесплатно»), ``header_image``, ``platforms``.

    Raises:
        ValueError: appid не состоит из цифр (до сетевого запроса).
        SteamStoreError: сетевые/HTTP/JSON ошибки, ``success=false`` или нет данных.
    """
    appid_str = _validate_appid(appid)
    url = f"{_APP_DETAILS_URL}?appids={appid_str}&cc={_STORE_CC}&l={_STORE_LANG}"
    payload = _http_get_json(url)
    entry = payload.get(appid_str)
    if not isinstance(entry, dict) or not entry.get("success"):
        raise SteamStoreError(f"Steam API не вернул данные для AppID {appid_str}")
    data = entry.get("data")
    if not isinstance(data, dict):
        raise SteamStoreError(f"Steam API вернул пустые данные для AppID {appid_str}")

    name = str(data.get("name") or "").strip() or f"AppID {appid_str}"
    is_free = bool(data.get("is_free"))
    price_text = ""
    overview = data.get("price_overview")
    if is_free:
        price_text = "Бесплатно"
    elif isinstance(overview, dict):
        final = overview.get("final")
        final_num: Optional[float] = None
        if not isinstance(final, bool) and isinstance(final, (int, float)):
            final_num = float(final)
        # final == 0 → «Бесплатно» (даже если API прислал final_formatted вроде "$0.00")
        if final_num is not None and math.isfinite(final_num) and final_num == 0:
            price_text, is_free = "Бесплатно", True
        else:
            formatted = str(overview.get("final_formatted") or "").strip()
            if formatted:
                price_text = formatted
            else:
                price_text = (
                    format_price_cents(final, str(overview.get("currency") or "")) or ""
                )

    header = str(data.get("header_image") or "").strip()
    image_url = header or IMAGE_URL_TEMPLATE.format(appid=appid_str)
    return StoreItem(
        appid=appid_str,
        name=name,
        price=price_text,
        is_free=is_free,
        image_url=image_url,
        platforms=_parse_platforms(data.get("platforms")),
    )


# ---------------------------------------------------------------------------
# Установка/удаление на Deck
# ---------------------------------------------------------------------------

def build_remote_steam_command(url: str) -> str:
    """Shell-команда отправки steam-URL в Steam на Deck (в фоне, без ожидания)."""
    return (
        f"{REMOTE_ENV_PREFIX}"
        "export DISPLAY=:0; "
        f'nohup setsid /usr/bin/steam "{url}" >/dev/null 2>&1 < /dev/null & echo ok'
    )


def remote_install(ssh: DeckSSH, appid: str) -> CommandResult:
    """Запустить установку игры в Steam на Deck (``steam "steam://install/<appid>"``).

    Команда выполняется в фоне (``nohup setsid ... >/dev/null 2>&1 < /dev/null &
    echo ok``) и не ждёт Steam; возвращается :class:`CommandResult`.

    Примечание: Steam на Deck показывает диалог подтверждения (совместимость/EULA) —
    установка начнётся только после подтверждения на Deck.

    Raises:
        ValueError: appid не состоит из цифр (до выполнения команды).
        DeckSSHError / DeckConnectionError: ошибка выполнения команды.
    """
    url = build_install_url(appid)
    return ssh.exec(build_remote_steam_command(url), timeout=10.0)


def remote_uninstall(ssh: DeckSSH, appid: str) -> CommandResult:
    """Запустить удаление игры в Steam на Deck (``steam "steam://uninstall/<appid>"``).

    Raises:
        ValueError: appid не состоит из цифр (до выполнения команды).
        DeckSSHError / DeckConnectionError: ошибка выполнения команды.
    """
    url = build_uninstall_url(appid)
    return ssh.exec(build_remote_steam_command(url), timeout=10.0)


# ---------------------------------------------------------------------------
# Статус установки
# ---------------------------------------------------------------------------

def _ci_get(mapping: Any, key: str, default: Any = None) -> Any:
    """Регистронезависимо получить значение из словаря AppState."""
    if not isinstance(mapping, dict):
        return default
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if str(k).lower() == low:
            return v
    return default


def _to_nonneg_int(value: Any) -> int:
    """Аккуратно привести значение ACF к неотрицательному int (мусор → 0)."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return max(value, 0)
    if isinstance(value, float):
        return max(int(value), 0) if math.isfinite(value) else 0
    text = str(value if value is not None else "").strip()
    if not text:
        return 0
    try:
        return max(int(text), 0)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return 0
        return max(int(number), 0) if math.isfinite(number) else 0


def _clamp_percent(value: float) -> float:
    return round(max(0.0, min(100.0, value)), 2)


def parse_install_status(
    appid: str,
    acf_text: Optional[str],
    downloading_present: bool,
    downloading_size: int = 0,
) -> InstallStatus:
    """Определить статус установки по манифесту и наличию каталога downloading.

    Чистая функция:
    * нет манифеста и нет ``downloading`` → ``not_installed`` (``found=False``);
    * нет манифеста, но есть ``downloading`` → ``downloading`` (``found=False``,
      ``percent=None``, ``bytes_downloaded=downloading_size``);
    * есть манифест: ``installed``, если ``(StateFlags & 4) != 0``, нет
      ``downloading`` и (``BytesToDownload == 0`` или ``BytesDownloaded >=
      BytesToDownload``) → ``percent=100.0``;
    * иначе ``downloading``, если есть ``downloading`` или
      ``BytesDownloaded < BytesToDownload`` → ``percent`` = доля загруженного
      (0..100, округление до 0.01; ``None`` при ``BytesToDownload == 0``);
    * иначе ``starting`` (манифест только что создан: все флаги/байты нулевые)
      или ``updating`` → ``percent=None``.
    """
    appid_str = str(appid).strip()
    downloading = bool(downloading_present)
    downloading_bytes = _to_nonneg_int(downloading_size)
    app = parse_acf(acf_text) if acf_text else {}
    if not isinstance(app, dict) or not app:
        if downloading:
            return InstallStatus(
                appid=appid_str,
                found=False,
                name="",
                state="downloading",
                bytes_downloaded=downloading_bytes,
                bytes_total=0,
                percent=None,
                size_on_disk=0,
                buildid="",
                raw_state_flags=0,
            )
        return InstallStatus(
            appid=appid_str,
            found=False,
            name="",
            state="not_installed",
            bytes_downloaded=0,
            bytes_total=0,
            percent=None,
            size_on_disk=0,
            buildid="",
            raw_state_flags=0,
        )

    name = str(_ci_get(app, "name", "") or "").strip()
    bytes_downloaded = _to_nonneg_int(_ci_get(app, "BytesDownloaded", 0))
    bytes_total = _to_nonneg_int(_ci_get(app, "BytesToDownload", 0))
    size_on_disk = _to_nonneg_int(_ci_get(app, "SizeOnDisk", 0))
    raw_state_flags = _to_nonneg_int(_ci_get(app, "StateFlags", 0))
    buildid = str(_ci_get(app, "buildid", "") or "").strip()

    installed = (
        (raw_state_flags & 4) != 0
        and not downloading
        and (bytes_total == 0 or bytes_downloaded >= bytes_total)
    )
    percent: Optional[float]
    if installed:
        state = "installed"
        percent = 100.0
    elif downloading or (bytes_total > 0 and bytes_downloaded < bytes_total):
        state = "downloading"
        if bytes_total > 0:
            percent = _clamp_percent(bytes_downloaded / bytes_total * 100.0)
        else:
            percent = None
    elif (raw_state_flags & 4) != 0:
        # Ветка по формуле SPEC (приведённые выше условия делают её
        # недостижимой; оставлена для полноты).
        state = "starting"
        percent = None
    elif raw_state_flags == 0 and bytes_total == 0 and bytes_downloaded == 0:
        # Манифест только что создан Steam: ни флагов, ни данных о загрузке ещё нет.
        state = "starting"
        percent = None
    else:
        state = "updating"
        percent = None

    return InstallStatus(
        appid=appid_str,
        found=True,
        name=name,
        state=state,
        bytes_downloaded=bytes_downloaded,
        bytes_total=bytes_total,
        percent=percent,
        size_on_disk=size_on_disk,
        buildid=buildid,
        raw_state_flags=raw_state_flags,
    )


def _is_not_found(exc: BaseException) -> bool:
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def _connection_lost(ssh: DeckSSH, exc: BaseException) -> bool:
    if isinstance(exc, (paramiko.SSHException, EOFError)):
        return True
    try:
        return not bool(ssh.connected)
    except Exception:
        return False


def _read_text_optional(ssh: DeckSSH, sftp: Any, path: str) -> Optional[str]:
    """Прочитать текстовый файл через SFTP; нет файла/нет прав → None.

    Обрыв соединения (SSHException/EOFError или неактивное соединение) →
    :class:`DeckConnectionError`.
    """
    remote_f = None
    try:
        remote_f = sftp.open(path, "rb")
        chunks: list[bytes] = []
        remaining = _MAX_MANIFEST_BYTES
        while remaining > 0:
            chunk = remote_f.read(min(remaining, 256 * 1024))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")
    except Exception as exc:
        if _is_not_found(exc):
            return None
        if _connection_lost(ssh, exc):
            raise DeckConnectionError(
                f"Соединение с Deck потеряно при чтении «{path}»: {exc}"
            ) from exc
        # Прочие ошибки чтения (нет прав и т.п.) не роняют проверку статуса.
        return None
    finally:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass


def _dir_exists(ssh: DeckSSH, sftp: Any, path: str) -> bool:
    """``True``, если путь существует и является каталогом (ошибки → False)."""
    try:
        attrs = sftp.stat(path)
    except Exception as exc:
        if _is_not_found(exc):
            return False
        if _connection_lost(ssh, exc):
            raise DeckConnectionError(
                f"Соединение с Deck потеряно при проверке «{path}»: {exc}"
            ) from exc
        return False
    try:
        return stat.S_ISDIR(int(attrs.st_mode or 0))
    except Exception:
        return False


def get_install_status(ssh: DeckSSH, appid: str) -> InstallStatus:
    """Получить статус установки игры на Deck.

    Читает ``~/.local/share/Steam/steamapps/appmanifest_<appid>.acf`` через SFTP;
    если манифеста нет — ищет его в дополнительных библиотеках из
    ``libraryfolders.vdf`` (парсер :func:`steamdeck_manager.core.games.parse_library_folders`).
    Наличие загрузки проверяется по каталогу ``steamapps/downloading/<appid>``
    (в основной библиотеке, а также в библиотеке с найденным манифестом).
    Ошибки чтения отдельных файлов игнорируются (статус ``not_installed`` /
    ``unknown`` без падения); :class:`DeckConnectionError` выбрасывается только
    при обрыве связи.

    Raises:
        ValueError: appid не состоит из цифр.
        DeckConnectionError: обрыв SSH/SFTP-соединения.
    """
    appid_str = _validate_appid(appid)
    home = ssh.home_dir()
    main_library = posixpath.normpath(posixpath.join(home, ".local/share/Steam"))
    main_steamapps = posixpath.join(main_library, "steamapps")
    sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core

    manifest_name = f"appmanifest_{appid_str}.acf"
    acf_text = _read_text_optional(
        ssh, sftp, posixpath.join(main_steamapps, manifest_name)
    )
    found_steamapps = main_steamapps

    if acf_text is None:
        vdf_text = (
            _read_text_optional(
                ssh, sftp, posixpath.join(main_steamapps, "libraryfolders.vdf")
            )
            or ""
        )
        for library in parse_library_folders(vdf_text, main_library)[1:]:
            candidate_steamapps = posixpath.join(library, "steamapps")
            candidate_text = _read_text_optional(
                ssh, sftp, posixpath.join(candidate_steamapps, manifest_name)
            )
            if candidate_text is not None:
                acf_text = candidate_text
                found_steamapps = candidate_steamapps
                break

    downloading_present = _dir_exists(
        ssh, sftp, posixpath.join(main_steamapps, "downloading", appid_str)
    )
    if not downloading_present and found_steamapps != main_steamapps:
        downloading_present = _dir_exists(
            ssh, sftp, posixpath.join(found_steamapps, "downloading", appid_str)
        )

    return parse_install_status(appid_str, acf_text, downloading_present)
