"""Профили пользователей Steam на Steam Deck (``loginusers.vdf``).

Возможности:

* :func:`parse_loginusers` — чистый разбор ``loginusers.vdf`` в список
  :class:`SteamAccount` (SteamID64, account id, имена, флаги, timestamp);
* :func:`pick_active_account` — определить активный аккаунт (AutoLogin →
  MostRecent → Timestamp);
* :func:`render_loginusers` — чистое безопасное изменение текста файла:
  переключение аккаунта (MostRecent/AutoLogin) или выход (AutoLogin=0) с
  сохранением структуры, комментариев и форматирования;
* :func:`list_steam_accounts` — чтение профилей с Deck по SFTP;
* :func:`switch_steam_account` / :func:`logout_steam_account` — резервная
  копия ``loginusers.vdf.bak-*`` и атомарная запись изменённого файла;
  возвращают путь резервной копии на Deck.

Сеть напрямую не используется — только переданный :class:`DeckSSH`.
Steam применяет изменения ``loginusers.vdf`` только после перезапуска.
"""

from __future__ import annotations

import posixpath
import re
import stat
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .games import STEAM_REL_PATH, parse_vdf
from .ssh_client import DeckSSH, DeckSSHError

__all__ = [
    "SteamAccountsError",
    "SteamAccount",
    "STEAMID64_BASE",
    "loginusers_path",
    "steamid64_to_account_id",
    "parse_loginusers",
    "pick_active_account",
    "render_loginusers",
    "list_steam_accounts",
    "switch_steam_account",
    "logout_steam_account",
    "LOGINUSERS_REL_PATH",
]

#: База, из которой получается account id: ``steamid64 - base``.
STEAMID64_BASE = 76561197960265728
#: Путь ``loginusers.vdf`` относительно домашнего каталога на Deck.
LOGINUSERS_REL_PATH = f"{STEAM_REL_PATH}/config/loginusers.vdf"
#: Максимальный размер читаемого ``loginusers.vdf`` (защита от гигантских файлов).
_LOGINUSERS_MAX_BYTES = 2 * 1024 * 1024
#: Блок аккаунта: ``"<steamid64>" { ... }`` (внутри нет вложенных блоков).
_USER_BLOCK_RE = re.compile(r'("(\d{15,20})"(\s*)\{)([^{}]*)(\})')
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


class SteamAccountsError(Exception):
    """Ошибка чтения/изменения профилей Steam (``loginusers.vdf``)."""


@dataclass
class SteamAccount:
    """Профиль пользователя Steam из ``loginusers.vdf``."""

    steamid64: str
    account_id: str = ""
    account_name: str = ""
    persona_name: str = ""
    most_recent: bool = False
    auto_login: bool = False
    remember_password: bool = False
    timestamp: int = 0
    is_active: bool = False

    @property
    def display_name(self) -> str:
        """Отображаемое имя: PersonaName → AccountName → SteamID64."""
        return self.persona_name or self.account_name or self.steamid64

    def to_dict(self) -> dict:
        return {
            "steamid64": self.steamid64,
            "account_id": self.account_id,
            "account_name": self.account_name,
            "persona_name": self.persona_name,
            "most_recent": self.most_recent,
            "auto_login": self.auto_login,
            "remember_password": self.remember_password,
            "timestamp": self.timestamp,
            "is_active": self.is_active,
        }


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _ci_get(mapping: Any, key: str, default: Any = None) -> Any:
    """Регистронезависимо получить значение из словаря VDF."""
    if not isinstance(mapping, dict):
        return default
    if key in mapping:
        return mapping[key]
    low = key.lower()
    for k, v in mapping.items():
        if str(k).lower() == low:
            return v
    return default


def _to_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        try:
            number = float(text)
        except ValueError:
            return default
        return int(number) if number == number and abs(number) != float("inf") else default


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return str(value if value is not None else "").strip().lower() in _TRUE_VALUES


def steamid64_to_account_id(steamid64: Any) -> str:
    """Перевести SteamID64 в account id (``steamid64 - 76561197960265728``).

    Нецифровое/слишком маленькое значение → ``""``.
    """
    if isinstance(steamid64, bool) or steamid64 is None:
        return ""
    text = str(steamid64).strip()
    if not text.isascii() or not text.isdigit():
        return ""
    account_id = int(text) - STEAMID64_BASE
    return str(account_id) if account_id > 0 else ""


def _active_key(account: SteamAccount) -> tuple[int, int, int, int]:
    """Ключ выбора активного аккаунта: AutoLogin → MostRecent → Timestamp."""
    return (
        1 if account.auto_login else 0,
        1 if account.most_recent else 0,
        int(account.timestamp or 0),
        int(account.steamid64) if str(account.steamid64).isdigit() else 0,
    )


def pick_active_account(accounts: Iterable[SteamAccount]) -> Optional[SteamAccount]:
    """Выбрать активный аккаунт: ``AutoLogin=1``, затем ``MostRecent=1``, затем свежий Timestamp."""
    items = [a for a in (accounts or []) if isinstance(a, SteamAccount)]
    if not items:
        return None
    return max(items, key=_active_key)


# ---------------------------------------------------------------------------
# Чистый разбор loginusers.vdf
# ---------------------------------------------------------------------------

def parse_loginusers(vdf_text: str) -> list[SteamAccount]:
    """Разобрать текст ``loginusers.vdf`` в список :class:`SteamAccount`.

    Активный аккаунт (см. :func:`pick_active_account`) помечается
    ``is_active=True`` и идёт первым; остальные сортируются по убыванию
    ``timestamp``, затем по имени и SteamID64. Пустой/битый текст → ``[]``.
    """
    if not isinstance(vdf_text, str) or not vdf_text.strip():
        return []
    root = parse_vdf(vdf_text)
    users = _ci_get(root, "users", None)
    if not isinstance(users, dict):
        return []

    accounts: list[SteamAccount] = []
    seen: set[str] = set()
    for raw_key, raw_value in users.items():
        if not isinstance(raw_value, dict):
            continue
        steamid = str(raw_key or "").strip()
        if not steamid.isascii() or not steamid.isdigit() or steamid in seen:
            continue
        seen.add(steamid)
        account_name = str(_ci_get(raw_value, "AccountName", "") or "").strip()
        persona_name = str(_ci_get(raw_value, "PersonaName", "") or "").strip()
        accounts.append(
            SteamAccount(
                steamid64=steamid,
                account_id=steamid64_to_account_id(steamid),
                account_name=account_name,
                persona_name=persona_name,
                most_recent=_to_bool(_ci_get(raw_value, "MostRecent", "0")),
                auto_login=_to_bool(_ci_get(raw_value, "AutoLogin", "0")),
                remember_password=_to_bool(_ci_get(raw_value, "RememberPassword", "0")),
                timestamp=max(_to_int(_ci_get(raw_value, "Timestamp", 0), 0), 0),
            )
        )
    if not accounts:
        return []

    active = pick_active_account(accounts)
    for account in accounts:
        account.is_active = account is active
    accounts.sort(
        key=lambda a: (
            0 if a.is_active else 1,
            -int(a.timestamp),
            a.display_name.casefold(),
            int(a.steamid64),
        )
    )
    return accounts


# ---------------------------------------------------------------------------
# Чистое изменение текста loginusers.vdf
# ---------------------------------------------------------------------------

def _set_field_in_body(body: str, key: str, value: str) -> str:
    """Установить ``"key" "value"`` в теле блока, сохранив форматирование.

    Если ключ уже есть — заменяется только значение (в т.ч. регистр ключа и
    отступы сохраняются). Если ключа нет — строка добавляется перед закрывающей
    скобкой блока с тем же отступом.
    """
    value_text = f'"{value}"'
    pattern = re.compile(
        r'^([ \t]*"' + re.escape(key) + r'"[ \t]+)(?:"[^"]*"|[^\s\r\n]+)',
        re.MULTILINE | re.IGNORECASE,
    )
    if pattern.search(body):
        return pattern.sub(lambda m: m.group(1) + value_text, body, count=1)
    # Ключа нет — вставляем перед закрывающей скобкой (в конце тела блока).
    nl = body.rfind("\n")
    if nl >= 0:
        closing_indent = body[nl + 1:]
        if closing_indent.strip():
            closing_indent = ""
        indent = closing_indent + "\t"
        inserted = f'{indent}"{key}"\t\t{value_text}\n'
        return body[: nl + 1] + inserted + body[nl + 1:]
    inserted = f'\n\t\t\t"{key}"\t\t{value_text}\n'
    return body + inserted


def _transform_user_blocks(text: str, transform) -> tuple[str, list[str]]:
    """Применить ``transform(steamid, body) -> new_body`` ко всем блокам аккаунтов.

    Возвращает ``(новый_текст, список_найденных_steamid)``. Текст вне блоков
    (комментарии, заголовок ``"users"``, пробелы) остаётся без изменений.
    """
    seen: list[str] = []

    def _replace(match: re.Match) -> str:
        steamid = match.group(2)
        body = match.group(4)
        seen.append(steamid)
        new_body = transform(steamid, body)
        return match.group(1) + new_body + match.group(5)

    new_text = _USER_BLOCK_RE.sub(_replace, text)
    return new_text, seen


def render_loginusers(
    vdf_text: str,
    target_steamid: Optional[str] = None,
    *,
    logout: bool = False,
) -> str:
    """Вернуть изменённый текст ``loginusers.vdf`` (структура сохраняется).

    * ``logout=False`` (переключение): для выбранного ``target_steamid``
      выставляются ``MostRecent=1`` и ``AutoLogin=1``, у остальных —
      ``MostRecent=0`` и ``AutoLogin=0`` (отсутствующие ключи добавляются).
      Остальные поля (Timestamp, AccountName, комментарии, порядок) не
      меняются.
    * ``logout=True``: ``AutoLogin=0``. Если ``target_steamid`` задан — только
      у этого аккаунта; если ``None`` — у всех. ``MostRecent`` не меняется.

    Raises:
        SteamAccountsError: в тексте нет блоков аккаунтов или выбранный
            аккаунт не найден.
    """
    if not isinstance(vdf_text, str) or not vdf_text.strip():
        raise SteamAccountsError("Файл loginusers.vdf пуст или не найден")
    target = str(target_steamid or "").strip()
    if not logout:
        if not target or not target.isdigit():
            raise SteamAccountsError(
                f"Некорректный SteamID64 для переключения: {target_steamid!r}"
            )

        def _switch(steamid: str, body: str) -> str:
            is_target = steamid == target
            new_body = _set_field_in_body(body, "MostRecent", "1" if is_target else "0")
            new_body = _set_field_in_body(new_body, "AutoLogin", "1" if is_target else "0")
            return new_body

        new_text, seen = _transform_user_blocks(vdf_text, _switch)
        if not seen:
            raise SteamAccountsError("В loginusers.vdf не найдено ни одного аккаунта")
        if target not in seen:
            raise SteamAccountsError(
                f"Аккаунт со SteamID64 {target} не найден в loginusers.vdf"
            )
        return new_text

    # Выход из аккаунта: только AutoLogin=0.
    logout_target = target

    def _logout(steamid: str, body: str) -> str:
        if logout_target and steamid != logout_target:
            return body
        return _set_field_in_body(body, "AutoLogin", "0")

    new_text, seen = _transform_user_blocks(vdf_text, _logout)
    if not seen:
        raise SteamAccountsError("В loginusers.vdf не найдено ни одного аккаунта")
    if logout_target and logout_target not in seen:
        raise SteamAccountsError(
            f"Аккаунт со SteamID64 {logout_target} не найден в loginusers.vdf"
        )
    return new_text


# ---------------------------------------------------------------------------
# SFTP: чтение, бэкап, запись
# ---------------------------------------------------------------------------

def _home_dir(ssh: Any) -> str:
    try:
        home = str(ssh.home_dir() or "").strip()
    except Exception as exc:  # noqa: BLE001
        raise SteamAccountsError(
            f"Не удалось определить домашний каталог на Steam Deck: {exc}"
        ) from exc
    if not home:
        raise SteamAccountsError("Не удалось определить домашний каталог на Steam Deck")
    norm = posixpath.normpath(home)
    if not norm.startswith("/"):
        raise SteamAccountsError(
            f"Домашний каталог на Steam Deck должен быть абсолютным путём: {home!r}"
        )
    return norm.rstrip("/") or "/"


def loginusers_path(ssh: Any) -> str:
    """Путь к ``loginusers.vdf`` на Deck (``<home>/.local/share/Steam/config/loginusers.vdf``)."""
    home = _home_dir(ssh)
    return posixpath.join(home, LOGINUSERS_REL_PATH)


def _raise_sftp_error(ssh: Any, action: str, exc: BaseException) -> None:
    """Преобразовать ошибку SFTP в DeckSSHError/SteamAccountsError (не возвращает)."""
    if isinstance(exc, (DeckSSHError, SteamAccountsError)):
        raise exc
    wrap = getattr(ssh, "_wrap_error", None)
    if callable(wrap):
        try:
            wrapped = wrap(action, exc)
        except Exception:  # noqa: BLE001
            wrapped = None
        if isinstance(wrapped, BaseException):
            raise wrapped from exc
    raise SteamAccountsError(f"{action}: {exc}") from exc


def _get_sftp(ssh: Any) -> Any:
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001 — внутренний помощник пакета core
    except Exception as exc:  # noqa: BLE001
        _raise_sftp_error(ssh, "Не удалось открыть SFTP-сеанс", exc)
    if sftp is None:
        raise SteamAccountsError("Не удалось открыть SFTP-сеанс")
    return sftp


def _read_remote_bytes(ssh: Any, sftp: Any, path: str, max_bytes: int = _LOGINUSERS_MAX_BYTES) -> bytes:
    handle = None
    try:
        handle = sftp.open(path, "rb")
        data = handle.read(max_bytes)
    except Exception as exc:  # noqa: BLE001
        _raise_sftp_error(ssh, f"Не удалось прочитать файл «{path}»", exc)
    finally:
        if handle is not None:
            try:
                handle.close()
            except Exception:  # noqa: BLE001
                pass
    if isinstance(data, str):
        return data.encode("utf-8")
    return bytes(data or b"")


def _read_remote_text(ssh: Any, sftp: Any, path: str) -> str:
    raw = _read_remote_bytes(ssh, sftp, path)
    return raw.decode("utf-8-sig", errors="replace")


def _exists(sftp: Any, path: str) -> bool:
    try:
        sftp.stat(path)
        return True
    except Exception:  # noqa: BLE001
        return False


def _file_mode(sftp: Any, path: str, default: int = 0o644) -> int:
    try:
        mode = int(getattr(sftp.stat(path), "st_mode", 0) or 0)
    except Exception:  # noqa: BLE001
        return default
    perm = stat.S_IMODE(mode) & 0o777 if mode else 0
    return perm or default


def _replace_remote_file(sftp: Any, tmp_path: str, target_path: str) -> None:
    """Атомарно заменить ``target_path`` файлом ``tmp_path`` (tmp + rename)."""
    posix_rename = getattr(sftp, "posix_rename", None)
    if callable(posix_rename):
        try:
            posix_rename(tmp_path, target_path)
            return
        except Exception:  # noqa: BLE001
            pass
    try:
        sftp.rename(tmp_path, target_path)
        return
    except Exception:  # noqa: BLE001
        try:
            sftp.remove(target_path)
        except Exception:  # noqa: BLE001
            pass
        sftp.rename(tmp_path, target_path)


def _write_remote_bytes(ssh: Any, sftp: Any, path: str, data: bytes, mode: int = 0o644) -> None:
    """Записать файл на Deck через SFTP атомарно (временный файл + rename)."""
    tmp_path = path + ".ddtmp"
    remote_f = None
    try:
        remote_f = sftp.open(tmp_path, "wb")
        remote_f.write(data)
        remote_f.close()
        remote_f = None
        try:
            sftp.chmod(tmp_path, int(mode) or 0o644)
        except Exception:  # noqa: BLE001
            pass
        _replace_remote_file(sftp, tmp_path, path)
    except Exception as exc:  # noqa: BLE001
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:  # noqa: BLE001
                pass
        try:
            sftp.remove(tmp_path)
        except Exception:  # noqa: BLE001
            pass
        if isinstance(exc, (DeckSSHError, SteamAccountsError)):
            raise
        _raise_sftp_error(ssh, f"Не удалось записать файл «{path}»", exc)


def _backup_loginusers(ssh: Any, sftp: Any, path: str, raw: bytes, mode: int) -> str:
    """Сохранить резервную копию ``loginusers.vdf.bak-<время>`` и вернуть её путь."""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup_path = f"{path}.bak-{stamp}"
    counter = 2
    while _exists(sftp, backup_path):
        backup_path = f"{path}.bak-{stamp}-{counter}"
        counter += 1
    try:
        handle = sftp.open(backup_path, "wb")
        try:
            handle.write(raw)
        finally:
            handle.close()
        try:
            sftp.chmod(backup_path, mode)
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        try:
            sftp.remove(backup_path)
        except Exception:  # noqa: BLE001
            pass
        _raise_sftp_error(ssh, f"Не удалось создать резервную копию «{backup_path}»", exc)
    return backup_path


def _apply_loginusers_change(ssh: Any, mutate) -> str:
    """Прочитать loginusers.vdf, сделать бэкап, записать результат ``mutate(text)``."""
    path = loginusers_path(ssh)
    sftp = _get_sftp(ssh)
    raw = _read_remote_bytes(ssh, sftp, path)
    text = raw.decode("utf-8-sig", errors="replace")
    new_text = mutate(text)
    mode = _file_mode(sftp, path, 0o644)
    backup_path = _backup_loginusers(ssh, sftp, path, raw, mode)
    _write_remote_bytes(ssh, sftp, path, new_text.encode("utf-8"), mode)
    return backup_path


# ---------------------------------------------------------------------------
# Публичные операции с Deck
# ---------------------------------------------------------------------------

def list_steam_accounts(ssh: DeckSSH) -> list[SteamAccount]:
    """Прочитать список профилей Steam с Deck (SFTP).

    Ошибки чтения/отсутствие файла не выбрасываются — возвращается ``[]``.
    """
    if ssh is None:
        return []
    try:
        path = loginusers_path(ssh)
        sftp = _get_sftp(ssh)
        text = _read_remote_text(ssh, sftp, path)
    except Exception:  # noqa: BLE001
        return []
    return parse_loginusers(text)


def switch_steam_account(ssh: DeckSSH, steamid64: str) -> str:
    """Сделать аккаунт активным для автовхода и вернуть путь резервной копии.

    Создаёт копию ``loginusers.vdf.bak-YYYYMMDD-HHMMSS`` рядом с оригиналом,
    затем атомарно записывает файл, где у выбранного аккаунта
    ``MostRecent=1`` и ``AutoLogin=1``, а у остальных — ``0``. Steam применит
    изменения только после перезапуска.

    Raises:
        SteamAccountsError: некорректный SteamID64, аккаунт не найден, ошибка
            чтения/записи без признаков потери соединения.
        DeckSSHError / DeckConnectionError: ошибки SSH/SFTP.
    """
    target = str(steamid64 if steamid64 is not None else "").strip()
    if not target or not target.isascii() or not target.isdigit():
        raise SteamAccountsError(f"Некорректный SteamID64: {steamid64!r}")
    return _apply_loginusers_change(
        ssh, lambda text: render_loginusers(text, target_steamid=target, logout=False)
    )


def logout_steam_account(ssh: DeckSSH, steamid64: Optional[str] = None) -> str:
    """Снять автовход (``AutoLogin=0``) и вернуть путь резервной копии.

    Если ``steamid64`` задан — только у этого аккаунта; если ``None`` — у всех.
    Перед изменением создаётся резервная копия ``loginusers.vdf.bak-*``.
    Steam применит изменения только после перезапуска.

    Raises:
        SteamAccountsError: некорректный SteamID64, аккаунт не найден, ошибка
            чтения/записи без признаков потери соединения.
        DeckSSHError / DeckConnectionError: ошибки SSH/SFTP.
    """
    target: Optional[str] = None
    if steamid64 is not None and str(steamid64).strip() != "":
        target = str(steamid64).strip()
        if not target.isascii() or not target.isdigit():
            raise SteamAccountsError(f"Некорректный SteamID64: {steamid64!r}")
    return _apply_loginusers_change(
        ssh, lambda text: render_loginusers(text, target_steamid=target, logout=True)
    )
