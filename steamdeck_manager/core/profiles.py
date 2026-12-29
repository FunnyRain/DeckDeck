"""Профили подключений к Steam Deck и их хранение.

Профили сохраняются в JSON (``%APPDATA%\\SteamDeckManager\\profiles.json``)
атомарно (временный файл + ``os.replace``). Пароль по желанию шифруется
средствами Windows DPAPI (``CryptProtectData``/``CryptUnprotectData`` через
``ctypes``) и хранится в поле ``password_blob`` в base64. На других ОС или
при любой ошибке DPAPI методы просто возвращают ``None`` / ничего не
сохраняют — без падения.
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
import tempfile
from dataclasses import dataclass
from typing import Any, Optional

__all__ = ["Profile", "ProfileStore", "DEFAULT_PROFILE_NAME", "default_profile_path"]

#: Имя профиля по умолчанию (когда файл профилей ещё не создан).
DEFAULT_PROFILE_NAME = "Steam Deck"
#: Флаг DPAPI: не показывать диалоги UI (шифрование/расшифровка без участия пользователя).
CRYPTPROTECT_UI_FORBIDDEN = 0x01

# ---------------------------------------------------------------------------
# DPAPI через ctypes (только Windows)
# ---------------------------------------------------------------------------

_IS_WINDOWS = sys.platform == "win32"
_crypt32: Any = None
_kernel32: Any = None
_DATA_BLOB: Any = None

if _IS_WINDOWS:
    try:
        from ctypes import wintypes

        class _DataBlob(ctypes.Structure):
            _fields_ = [
                ("cbData", wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        _DATA_BLOB = _DataBlob
        _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        _crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            wintypes.LPCWSTR,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        _crypt32.CryptProtectData.restype = wintypes.BOOL

        _crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.POINTER(_DATA_BLOB),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DATA_BLOB),
        ]
        _crypt32.CryptUnprotectData.restype = wintypes.BOOL

        _kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        _kernel32.LocalFree.restype = wintypes.HLOCAL
    except Exception:  # pragma: no cover - крайне маловероятный сбой инициализации
        _crypt32 = None
        _kernel32 = None
        _DATA_BLOB = None


def _make_blob(data: bytes) -> tuple[Any, Any]:
    """Создать структуру DATA_BLOB, указывающую на копию ``data``."""
    buffer = ctypes.create_string_buffer(data)
    blob = _DATA_BLOB()
    blob.cbData = len(data)
    blob.pbData = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))
    return blob, buffer


def _dpapi_protect(data: bytes) -> Optional[bytes]:
    """Зашифровать ``data`` через DPAPI. ``None`` при любой ошибке."""
    if not _IS_WINDOWS or not data or _crypt32 is None or _DATA_BLOB is None:
        return None
    try:
        blob_in, _buf_in = _make_blob(data)
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptProtectData(
            ctypes.byref(blob_in),
            "SteamDeckManager",
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            return None
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            _kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


def _dpapi_unprotect(blob: bytes) -> Optional[bytes]:
    """Расшифровать DPAPI-blob. ``None`` при любой ошибке."""
    if not _IS_WINDOWS or not blob or _crypt32 is None or _DATA_BLOB is None:
        return None
    try:
        blob_in, _buf_in = _make_blob(blob)
        blob_out = _DATA_BLOB()
        ok = _crypt32.CryptUnprotectData(
            ctypes.byref(blob_in),
            None,
            None,
            None,
            None,
            CRYPTPROTECT_UI_FORBIDDEN,
            ctypes.byref(blob_out),
        )
        if not ok:
            return None
        try:
            if not blob_out.pbData or blob_out.cbData == 0:
                return b""
            return ctypes.string_at(blob_out.pbData, blob_out.cbData)
        finally:
            if blob_out.pbData:
                _kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Профиль
# ---------------------------------------------------------------------------

@dataclass
class Profile:
    """Профиль подключения к Steam Deck."""

    name: str
    host: str = "steamdeck.local"
    port: int = 22
    username: str = "deck"
    auth_mode: str = "password"   # "password" | "key"
    key_filename: str = ""
    save_password: bool = False
    password_blob: str = ""       # base64(DPAPI blob), только если save_password
    mac: str = ""                 # MAC-адрес Deck для Wake-on-LAN (может быть пустым)

    @property
    def password(self) -> Optional[str]:
        """Расшифровать сохранённый пароль через DPAPI.

        Возвращает ``None``, если пароль не сохранён, blob повреждён,
        система не Windows или расшифровка не удалась.
        """
        blob_text = (self.password_blob or "").strip()
        if not blob_text:
            return None
        try:
            raw = base64.b64decode(blob_text.encode("ascii"), validate=True)
        except Exception:
            return None
        data = _dpapi_unprotect(raw)
        if data is None:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None

    @password.setter
    def password(self, value: Optional[str]) -> None:
        """Зашифровать пароль через DPAPI и положить в ``password_blob``.

        Пустая строка или ``None`` очищают сохранённый пароль. Если DPAPI
        недоступен или произошла ошибка — blob очищается (без исключения).
        """
        if not value:
            self.password_blob = ""
            return
        try:
            encrypted = _dpapi_protect(str(value).encode("utf-8"))
        except Exception:
            encrypted = None
        if encrypted:
            self.password_blob = base64.b64encode(encrypted).decode("ascii")
        else:
            self.password_blob = ""

    def to_dict(self) -> dict[str, Any]:
        """Сериализовать профиль в словарь для JSON.

        Секрет (``password_blob``) записывается только при ``save_password=True``.
        """
        save_password = bool(self.save_password)
        return {
            "name": str(self.name),
            "host": str(self.host),
            "port": int(self.port),
            "username": str(self.username),
            "auth_mode": str(self.auth_mode),
            "key_filename": str(self.key_filename),
            "save_password": save_password,
            "password_blob": str(self.password_blob) if save_password else "",
            "mac": str(self.mac),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Profile":
        """Создать профиль из словаря JSON, устойчиво приводя типы.

        Raises:
            ValueError: если отсутствует/пустое имя профиля или данные не словарь.
        """
        if not isinstance(data, dict):
            raise ValueError("Данные профиля должны быть словарём")

        raw_name = data.get("name")
        name = "" if raw_name is None else str(raw_name).strip()
        if not name:
            raise ValueError("Имя профиля не может быть пустым")

        def _text(key: str, default: str = "") -> str:
            value = data.get(key, default)
            return default if value is None else str(value)

        def _bool(value: Any, default: bool = False) -> bool:
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "yes", "on", "да")
            return default

        try:
            port = int(data.get("port", 22))
        except (TypeError, ValueError):
            port = 22
        if not 1 <= port <= 65535:
            port = 22

        auth_mode = _text("auth_mode", "password").strip().lower()
        if auth_mode not in ("password", "key"):
            auth_mode = "password"

        save_password = _bool(data.get("save_password", False), False)
        password_blob = _text("password_blob", "").strip() if save_password else ""

        return cls(
            name=name,
            host=_text("host", "steamdeck.local").strip() or "steamdeck.local",
            port=port,
            username=_text("username", "deck").strip() or "deck",
            auth_mode=auth_mode,
            key_filename=_text("key_filename", ""),
            save_password=save_password,
            password_blob=password_blob,
            # Поле добавлено в v2; в старых файлах профилей его нет — берём "".
            mac=_text("mac", "").strip(),
        )


# ---------------------------------------------------------------------------
# Хранилище профилей
# ---------------------------------------------------------------------------

def default_profile_path() -> str:
    """Путь по умолчанию: ``%APPDATA%\\SteamDeckManager\\profiles.json``."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        appdata = os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    return os.path.join(appdata, "SteamDeckManager", "profiles.json")


class ProfileStore:
    """Хранилище профилей в JSON-файле."""

    FORMAT_VERSION = 1

    def __init__(self, path: Optional[str] = None) -> None:
        if path is None:
            path = default_profile_path()
        self.path: str = os.path.abspath(os.fspath(path))

    @staticmethod
    def default_profile() -> Profile:
        """Профиль по умолчанию: «Steam Deck» (steamdeck.local, пользователь deck)."""
        return Profile(name=DEFAULT_PROFILE_NAME)

    def load(self) -> list[Profile]:
        """Загрузить профили из файла.

        Если файла нет или он повреждён (нечитаемый/битый JSON, неверная
        структура), возвращается список с одним профилем по умолчанию
        «Steam Deck». Если файл существует и содержит пустой список — вернётся
        пустой список.
        """
        try:
            if not os.path.isfile(self.path):
                return [self.default_profile()]
            with open(self.path, "r", encoding="utf-8-sig") as fh:
                raw = json.load(fh)
        except Exception:
            return [self.default_profile()]

        if isinstance(raw, dict):
            items = raw.get("profiles")
        elif isinstance(raw, list):
            items = raw
        else:
            items = None

        if not isinstance(items, list):
            return [self.default_profile()]

        profiles: list[Profile] = []
        seen_names: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            try:
                profile = Profile.from_dict(item)
            except Exception:
                continue
            if profile.name in seen_names:
                continue
            seen_names.add(profile.name)
            profiles.append(profile)

        if not profiles and items:
            # Все записи были повреждены — считаем файл битым.
            return [self.default_profile()]
        return profiles

    def save(self, profiles: list[Profile]) -> None:
        """Атомарно сохранить профили (UTF-8, ``ensure_ascii=False``).

        Запись идёт во временный файл в том же каталоге с последующим
        ``os.replace``; при ошибке временный файл удаляется.
        """
        payload = {
            "version": self.FORMAT_VERSION,
            "profiles": [profile.to_dict() for profile in profiles],
        }

        directory = os.path.dirname(self.path) or "."
        os.makedirs(directory, exist_ok=True)

        fd, tmp_path = tempfile.mkstemp(prefix="profiles.", suffix=".tmp", dir=directory)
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
            tmp_path = ""  # успешно заменено — удалять нечего
        finally:
            if tmp_path:
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def upsert(self, profile: Profile) -> list[Profile]:
        """Добавить профиль или заменить существующий с тем же именем.

        Изменения сразу сохраняются на диск. Возвращает обновлённый список.
        """
        profiles = self.load()
        for index, existing in enumerate(profiles):
            if existing.name == profile.name:
                profiles[index] = profile
                break
        else:
            profiles.append(profile)
        self.save(profiles)
        return profiles

    def delete(self, name: str) -> list[Profile]:
        """Удалить профиль(и) с указанным именем и сохранить изменения.

        Возвращает обновлённый список профилей (может быть пустым).
        """
        profiles = [p for p in self.load() if p.name != name]
        self.save(profiles)
        return profiles
