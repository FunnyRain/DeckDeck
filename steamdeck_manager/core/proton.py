"""GE-Proton и версии Proton на Steam Deck (SPEC_v11 §1.3).

* :func:`list_proton_tools` — официальные (``steamapps/common/Proton*``) и
  кастомные/GE (``compatibilitytools.d/*``) инструменты Proton с версиями и
  размерами;
* :func:`get_proton_mapping` — выбор Proton в Steam
  (``config/config.vdf`` → ``CompatToolMapping``);
* :func:`proton_latest_release` — последний релиз GE-Proton с GitHub
  (ассет ``*-x86_64.tar.gz`` + ``*.sha512sum``), кэш 6 ч, устаревший кэш при
  403/rate limit;
* :func:`download_ge_proton` — скачать архив с прогрессом/отменой и проверкой
  SHA-512;
* :func:`install_ge_proton_from_file` — проверить tar.gz локально (один
  корневой каталог, без абсолютных путей/``..``/опасных ссылок) и залить
  tar-потоком в ``compatibilitytools.d`` на Deck;
* :func:`remove_proton_tool` — удалить кастомный инструмент, если он не
  используется в Steam.

Реальный Deck/сеть напрямую не используются — только переданный
:class:`DeckSSH` и stdlib ``urllib``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import posixpath
import re
import shlex
import socket
import stat
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Optional

import paramiko

from .games import parse_vdf
from .ssh_client import DeckConnectionError, DeckSSHError, DeckSSH

__all__ = [
    "ProtonError",
    "ProtonTool",
    "ProtonRelease",
    "list_proton_tools",
    "get_proton_mapping",
    "proton_latest_release",
    "download_ge_proton",
    "install_ge_proton_from_file",
    "remove_proton_tool",
    "default_cache_dir",
]

_MAIN_STEAM_REL = ".local/share/Steam"
_GITHUB_LATEST_URL = (
    "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
)
_USER_AGENT = "DeckDeck/4.0 (Steam Deck Manager)"
_HTTP_TIMEOUT = 12.0
_DOWNLOAD_TIMEOUT = 60.0
_DOWNLOAD_CHUNK = 256 * 1024
_HASH_CHUNK = 1024 * 1024
_UPLOAD_CHUNK = 512 * 1024
_UPLOAD_TIMEOUT = 600.0
_EXEC_TIMEOUT = 30.0
_POLL_INTERVAL = 0.005
_LATEST_TTL = 6 * 3600.0
_MAX_CONFIG_BYTES = 8 * 1024 * 1024
_SHA512_HEX_LEN = 128
_UNSAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._+-]+")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


# ---------------------------------------------------------------------------
# Модели и исключение
# ---------------------------------------------------------------------------

class ProtonError(Exception):
    """Ошибка работы с Proton/GE-Proton (GitHub, архив, Deck)."""


class _GitHubRateLimitError(ProtonError):
    """Внутренняя ошибка: GitHub API ограничил число запросов (403/429)."""


class _Cancelled(Exception):
    """Внутренний сигнал отмены загрузки."""


@dataclass
class ProtonTool:
    """Инструмент Proton (официальный, кастомный или GE-Proton)."""

    name: str
    path: str
    kind: str       # "official" | "custom" | "ge"
    version: str = ""
    size_bytes: int = 0


@dataclass
class ProtonRelease:
    """Релиз GE-Proton с GitHub."""

    tag: str
    name: str
    download_url: str
    checksum_url: str = ""
    size_bytes: int = 0
    published_at: str = ""
    sha512: str = ""


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------

def _text(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value).strip()


def _to_nonneg_int(value: Any, default: int = 0) -> int:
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


def _short(text: Any, limit: int = 300) -> str:
    value = " ".join(str(text or "").split())
    if len(value) > limit:
        value = value[: limit - 3].rstrip() + "..."
    return value


def _is_not_found(exc: BaseException) -> bool:
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def _emit_progress(
    progress: Optional[Callable[[int, int], None]], done: int, total: int
) -> None:
    if progress is None:
        return
    try:
        progress(int(done), int(total))
    except Exception:
        pass


def _content_length(response: Any) -> int:
    headers = getattr(response, "headers", None)
    if headers is None:
        return 0
    raw = None
    try:
        raw = headers.get("Content-Length")
        if raw is None:
            raw = headers.get("content-length")
    except Exception:
        raw = None
    if raw is None:
        return 0
    try:
        value = int(str(raw).strip())
    except (TypeError, ValueError):
        return 0
    return max(value, 0)


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _sanitize_filename(name: Any) -> str:
    cleaned = _UNSAFE_FILENAME_RE.sub("_", str(name or "").strip())
    cleaned = re.sub(r"\.{2,}", ".", cleaned).strip(".")
    if not cleaned:
        cleaned = "GE-Proton"
    return cleaned[:180]


def _wrap_deck_error(ssh: Any, action: str, exc: BaseException) -> DeckSSHError:
    """Обернуть ошибку канала/SSH в DeckSSHError/DeckConnectionError."""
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


def _main_steam_dir(ssh: Any) -> str:
    """``~/.local/share/Steam`` на Deck (ошибки → ProtonError)."""
    try:
        home = str(ssh.home_dir() or "").strip()
    except Exception as exc:
        raise ProtonError(f"Не удалось определить домашний каталог на Deck: {exc}") from exc
    if not home or not home.startswith("/"):
        raise ProtonError("Не удалось определить домашний каталог на Deck")
    return posixpath.join(posixpath.normpath(home), _MAIN_STEAM_REL)


# ---------------------------------------------------------------------------
# Кэш и GitHub API
# ---------------------------------------------------------------------------

def default_cache_dir() -> str:
    """Каталог кэша Proton: ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\proton``."""
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        local = os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(local, "SteamDeckManager", "cache", "proton")


def _read_json_file(path: str) -> Optional[dict]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _best_effort_write_json(path: str, payload: dict) -> None:
    directory = os.path.dirname(path) or "."
    tmp_path = ""
    try:
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix="protoncache.", suffix=".tmp", dir=directory)
        try:
            fh = os.fdopen(fd, "w", encoding="utf-8", newline="\n")
        except Exception:
            os.close(fd)
            raise
        with fh:
            json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
        tmp_path = ""
    except Exception:
        pass
    finally:
        if tmp_path:
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _is_fresh(data: Optional[dict], ttl: float) -> bool:
    if not isinstance(data, dict):
        return False
    saved_at = data.get("saved_at")
    if isinstance(saved_at, bool) or not isinstance(saved_at, (int, float)):
        return False
    saved = float(saved_at)
    if not math.isfinite(saved) or saved <= 0:
        return False
    age = time.time() - saved
    return 0 <= age < ttl


def _github_get(
    url: str, *, accept: str = "application/vnd.github+json", timeout: float = _HTTP_TIMEOUT
) -> bytes:
    """GET к GitHub API с обязательным User-Agent; 403/429 → _GitHubRateLimitError."""
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept": accept}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            if isinstance(raw, (bytes, bytearray)):
                return bytes(raw)
            return str(raw).encode("utf-8")
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise _GitHubRateLimitError(
                f"GitHub API ограничил число запросов (HTTP {exc.code}, лимит GitHub)"
            ) from exc
        raise ProtonError(f"Ошибка GitHub API (HTTP {exc.code}): {url}") from exc
    except ProtonError:
        raise
    except Exception as exc:
        raise ProtonError(f"Не удалось обратиться к GitHub API: {exc}") from exc


def _release_from_cache(data: Any) -> Optional[ProtonRelease]:
    if not isinstance(data, dict):
        return None
    tag = _text(data.get("tag"))
    name = _text(data.get("name"))
    download_url = _text(data.get("download_url"))
    if not tag or not name or not download_url:
        return None
    return ProtonRelease(
        tag=tag,
        name=name,
        download_url=download_url,
        checksum_url=_text(data.get("checksum_url")),
        size_bytes=_to_nonneg_int(data.get("size_bytes"), 0),
        published_at=_text(data.get("published_at")),
        sha512=_text(data.get("sha512")).lower(),
    )


def proton_latest_release(
    force: bool = False, cache_dir: Optional[str] = None
) -> ProtonRelease:
    """Последний релиз GE-Proton с GitHub (кэш 6 ч в ``<cache_dir>/latest.json``).

    Ассет ``*-x86_64.tar.gz`` (не ``aarch64``) + ``*-x86_64.sha512sum``;
    ``name`` — имя ассета без ``.tar.gz``. При HTTP 403/429 (лимит GitHub)
    возвращается устаревший кэш, если он есть; иначе :class:`ProtonError`.
    """
    cache_path = os.path.join(
        os.fspath(cache_dir) if cache_dir else default_cache_dir(), "latest.json"
    )
    cached_raw = _read_json_file(cache_path)
    cached_release = _release_from_cache(cached_raw) if cached_raw is not None else None
    if not force and cached_release is not None and _is_fresh(cached_raw, _LATEST_TTL):
        return cached_release

    rate_limit_message = (
        "GitHub API ограничил число запросов (лимит GitHub, HTTP 403/429). "
        "Повторите попытку позже."
    )
    try:
        raw = _github_get(_GITHUB_LATEST_URL)
    except _GitHubRateLimitError as exc:
        if cached_release is not None:
            return cached_release
        raise ProtonError(rate_limit_message) from exc
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as exc:
        raise ProtonError(f"GitHub вернул некорректный JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ProtonError("GitHub вернул неожиданный ответ")

    tag = _text(data.get("tag_name"))
    if not tag:
        raise ProtonError("GitHub не вернул tag_name релиза GE-Proton")
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise ProtonError("GitHub не вернул список ассетов релиза GE-Proton")

    main_asset: Optional[dict] = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        asset_name = _text(asset.get("name"))
        if asset_name.endswith("-x86_64.tar.gz") and "aarch64" not in asset_name.lower():
            main_asset = asset
            break
    if main_asset is None:
        raise ProtonError("В релизе GE-Proton не найден ассет *-x86_64.tar.gz")

    asset_name = _text(main_asset.get("name"))
    download_url = _text(main_asset.get("browser_download_url")) or _text(
        main_asset.get("url")
    )
    if not download_url:
        raise ProtonError("У ассета GE-Proton нет ссылки на скачивание")
    release_name = asset_name[: -len(".tar.gz")]
    checksum_name = f"{release_name}.sha512sum"

    checksum_url = ""
    for asset in assets:
        if isinstance(asset, dict) and _text(asset.get("name")) == checksum_name:
            checksum_url = _text(asset.get("browser_download_url")) or _text(
                asset.get("url")
            )
            break

    sha512 = ""
    if checksum_url:
        try:
            checksum_raw = _github_get(checksum_url, accept="application/octet-stream")
        except _GitHubRateLimitError as exc:
            if cached_release is not None:
                return cached_release
            raise ProtonError(rate_limit_message) from exc
        checksum_text = checksum_raw.decode("utf-8", errors="replace")
        tokens = checksum_text.split()
        token = tokens[0].lower() if tokens else ""
        if len(token) != _SHA512_HEX_LEN or any(
            ch not in "0123456789abcdef" for ch in token
        ):
            raise ProtonError(
                "Не удалось разобрать контрольную сумму SHA-512 из ассета релиза"
            )
        sha512 = token

    release = ProtonRelease(
        tag=tag,
        name=release_name,
        download_url=download_url,
        checksum_url=checksum_url,
        size_bytes=_to_nonneg_int(main_asset.get("size"), 0),
        published_at=_text(data.get("published_at")),
        sha512=sha512,
    )
    _best_effort_write_json(
        cache_path,
        {
            "saved_at": time.time(),
            "tag": release.tag,
            "name": release.name,
            "download_url": release.download_url,
            "checksum_url": release.checksum_url,
            "size_bytes": release.size_bytes,
            "published_at": release.published_at,
            "sha512": release.sha512,
        },
    )
    return release


# ---------------------------------------------------------------------------
# Скачивание и установка GE-Proton
# ---------------------------------------------------------------------------

def _sha512_file(path: str) -> str:
    digest = hashlib.sha512()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def download_ge_proton(
    release: ProtonRelease,
    dest_dir: str,
    *,
    progress: Optional[Callable[[int, int], None]] = None,
    cancel_event: Any = None,
) -> str:
    """Скачать архив GE-Proton в ``<dest_dir>/<release.name>.tar.gz``.

    Потоково (чанки 256 КБ), ``progress(done, total)`` (total из
    ``Content-Length`` или ``release.size_bytes``), отмена через
    ``cancel_event.is_set()`` → удалить частичный файл и :class:`ProtonError`.
    Если задан ``release.sha512`` — проверить SHA-512 (не совпало → удалить
    файл, :class:`ProtonError("Контрольная сумма SHA-512 не совпала…")`).

    Returns:
        Абсолютный путь к скачанному архиву.
    """
    url = _text(getattr(release, "download_url", ""))
    if not url:
        raise ProtonError("У релиза GE-Proton нет ссылки на скачивание")
    dest = os.fspath(dest_dir) if dest_dir is not None else ""
    if not str(dest).strip():
        raise ProtonError("Не указан каталог для сохранения архива GE-Proton")
    dest_abs = os.path.abspath(dest)
    try:
        os.makedirs(dest_abs, exist_ok=True)
    except OSError as exc:
        raise ProtonError(f"Не удалось создать каталог «{dest_abs}»: {exc}") from exc
    if cancel_event is not None and cancel_event.is_set():
        raise ProtonError("Загрузка отменена")

    raw_name = _text(getattr(release, "name", "")) or "GE-Proton"
    filename = f"{_sanitize_filename(raw_name)}.tar.gz"
    target = os.path.join(dest_abs, filename)
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/octet-stream,*/*",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=_DOWNLOAD_TIMEOUT) as response:
            total = _content_length(response)
            if total <= 0:
                total = _to_nonneg_int(getattr(release, "size_bytes", 0), 0)
            done = 0
            _emit_progress(progress, 0, total)
            with open(target, "wb") as fh:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _Cancelled()
                    chunk = response.read(_DOWNLOAD_CHUNK)
                    if not chunk:
                        break
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    fh.write(chunk)
                    done += len(chunk)
                    _emit_progress(progress, done, total)
    except _Cancelled:
        _remove_quietly(target)
        raise ProtonError("Загрузка отменена") from None
    except ProtonError:
        _remove_quietly(target)
        raise
    except Exception as exc:
        _remove_quietly(target)
        raise ProtonError(f"Не удалось скачать GE-Proton: {exc}") from exc

    try:
        size = os.path.getsize(target)
    except OSError:
        size = 0
    if size <= 0:
        _remove_quietly(target)
        raise ProtonError("Загруженный архив GE-Proton пуст")

    expected = _text(getattr(release, "sha512", "")).lower()
    if expected:
        try:
            actual = _sha512_file(target)
        except OSError as exc:
            _remove_quietly(target)
            raise ProtonError(
                f"Не удалось вычислить SHA-512 скачанного архива: {exc}"
            ) from exc
        if actual != expected:
            _remove_quietly(target)
            raise ProtonError(
                "Контрольная сумма SHA-512 не совпала для "
                f"«{filename}» (ожидалось {expected[:16]}…, получено {actual[:16]}…)"
            )
    return target


def _is_safe_root(root: str) -> bool:
    return bool(root) and root not in (".", "..") and not any(
        ch in root for ch in ("/", "\\", "\x00")
    )


def _validate_proton_archive(archive_path: str) -> str:
    """Проверить tar.gz локально и вернуть имя единственного корневого каталога."""
    try:
        tf = tarfile.open(archive_path, "r:gz")
    except Exception as exc:
        raise ProtonError(f"Файл не является корректным tar.gz: {exc}") from exc

    root = ""
    members = 0
    try:
        with tf:
            for member in tf.getmembers():
                members += 1
                raw_name = str(member.name or "")
                name = raw_name.replace("\\", "/")
                if name.startswith("/") or _DRIVE_RE.match(name):
                    raise ProtonError(f"Архив содержит абсолютный путь: «{raw_name}»")
                while name.startswith("./"):
                    name = name[2:]
                parts = [p for p in name.split("/") if p not in ("", ".")]
                if any(p == ".." for p in parts):
                    raise ProtonError(f"Архив содержит небезопасный путь: «{raw_name}»")
                if not parts:
                    # Запись «.» / «./» — сам корень архива, пропускаем.
                    continue
                top = parts[0]
                if not _is_safe_root(top):
                    raise ProtonError(f"Недопустимый корневой каталог архива: «{top}»")
                if not root:
                    root = top
                elif top != root:
                    raise ProtonError(
                        "Архив должен содержать один корневой каталог "
                        f"(найдены «{root}» и «{top}»)"
                    )
                if member.issym() or member.islnk():
                    link = str(member.linkname or "")
                    if not link or "\x00" in link:
                        raise ProtonError(f"Пустая ссылка в архиве: «{raw_name}»")
                    link_norm = link.replace("\\", "/")
                    if link_norm.startswith("/") or _DRIVE_RE.match(link_norm):
                        raise ProtonError(
                            f"Ссылка в архиве ведёт по абсолютному пути: "
                            f"«{raw_name}» → «{link}»"
                        )
                    if member.issym():
                        # Симлинк: относительно каталога самой ссылки. Внутренние
                        # «..», нормализующиеся внутрь корня архива (например
                        # симлинки Wine), допустимы.
                        target = posixpath.normpath(
                            posixpath.join(posixpath.dirname(name), link_norm)
                        )
                    else:
                        # Жёсткая ссылка: linkname трактуется от корня архива.
                        target = posixpath.normpath(link_norm)
                    if (
                        not target
                        or target == "."
                        or target == ".."
                        or target.startswith("../")
                        or target.startswith("/")
                        or _DRIVE_RE.match(target)
                    ):
                        raise ProtonError(
                            f"Ссылка в архиве выходит за пределы корня архива: "
                            f"«{raw_name}» → «{link}»"
                        )
                    # Выход за пределы единственного корневого каталога архива
                    # (например ROOT/link → ../outside нормализуется в outside).
                    if root and target != root and not target.startswith(root + "/"):
                        raise ProtonError(
                            f"Ссылка в архиве выходит за пределы корня архива: "
                            f"«{raw_name}» → «{link}»"
                        )
    except ProtonError:
        raise
    except Exception as exc:
        raise ProtonError(f"Не удалось прочитать архив tar.gz: {exc}") from exc

    if members == 0:
        raise ProtonError("Архив GE-Proton пуст")
    if not root or not _is_safe_root(root):
        raise ProtonError("Архив GE-Proton не содержит корневого каталога")
    return root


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


def _upload_proton_tar(ssh: Any, compat_dir: str, archive_path: str) -> None:
    """``mkdir -p compat_dir && tar -xzf - -C compat_dir`` через exec-канал (поток)."""
    quoted = shlex.quote(compat_dir)
    command = f"mkdir -p -- {quoted} && tar -xzf - -C {quoted}"
    try:
        client = ssh._require_client()  # noqa: SLF001
        transport = client.get_transport()
    except Exception as exc:
        raise _wrap_deck_error(ssh, "Не удалось открыть SSH-канал для установки Proton", exc) from exc
    if transport is None or not transport.is_active():
        raise DeckConnectionError(
            "Соединение с Steam Deck потеряно. Переподключитесь к Steam Deck."
        )
    chan = None
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    try:
        try:
            chan = transport.open_session(timeout=_UPLOAD_TIMEOUT)
            chan.exec_command(command)
        except Exception as exc:
            raise _wrap_deck_error(ssh, "Не удалось запустить распаковку Proton на Deck", exc) from exc
        try:
            local_f = open(archive_path, "rb")
        except OSError as exc:
            raise ProtonError(f"Не удалось открыть архив «{archive_path}»: {exc}") from exc
        try:
            with local_f:
                while True:
                    chunk = local_f.read(_UPLOAD_CHUNK)
                    if not chunk:
                        break
                    try:
                        chan.sendall(chunk)
                    except Exception as exc:
                        raise _wrap_deck_error(
                            ssh, "Не удалось передать архив Proton на Deck", exc
                        ) from exc
        finally:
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
                raise ProtonError(
                    f"Превышено время ожидания распаковки Proton на Deck "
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
            details = _short(stderr.strip() or stdout.strip(), 300) or f"код возврата {exit_code}"
            raise ProtonError(
                f"Не удалось распаковать GE-Proton на Deck в «{compat_dir}»: {details}"
            )
    except (ProtonError, DeckSSHError):
        raise
    except (socket.timeout, TimeoutError) as exc:
        raise ProtonError(
            f"Превышено время ожидания распаковки Proton на Deck ({_UPLOAD_TIMEOUT:g} с)"
        ) from exc
    except Exception as exc:
        raise _wrap_deck_error(
            ssh, f"Не удалось распаковать Proton на Deck в «{compat_dir}»", exc
        ) from exc
    finally:
        if chan is not None:
            try:
                chan.close()
            except Exception:
                pass


def install_ge_proton_from_file(
    ssh: DeckSSH, archive_path: str, expected_sha512: str = ""
) -> str:
    """Установить локальный tar.gz GE-Proton в ``compatibilitytools.d`` на Deck.

    Проверки локально: файл существует и открывается как tar.gz; если задан
    ``expected_sha512`` — SHA-512 совпадает; все элементы архива внутри одного
    корневого каталога, нет абсолютных путей и ``..``, symlink/hardlink не
    ведут по абсолютному пути и не содержат ``..``. На Deck: существующий
    ``<compat_dir>/<root>`` удаляется (переустановка), затем tar-поток
    заливается через exec-канал ``mkdir -p -- <compat_dir> && tar -xzf - -C
    <compat_dir>`` (таймаут 600 с).

    Returns:
        Имя корневого каталога установленного инструмента (``root``).

    Raises:
        ProtonError: ошибки валидации/архива/распаковки.
        DeckSSHError / DeckConnectionError: ошибки SSH-канала/соединения.
    """
    path = os.fspath(archive_path) if archive_path is not None else ""
    if not path or not os.path.isfile(path):
        raise ProtonError(f"Файл архива GE-Proton не найден: «{archive_path}»")
    expected = _text(expected_sha512).lower()
    if expected:
        try:
            actual = _sha512_file(path)
        except OSError as exc:
            raise ProtonError(f"Не удалось вычислить SHA-512 архива: {exc}") from exc
        if actual != expected:
            raise ProtonError(
                "Контрольная сумма SHA-512 не совпала — установка GE-Proton отменена"
            )
    root = _validate_proton_archive(path)

    main_steam = _main_steam_dir(ssh)
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001
    except Exception as exc:
        raise ProtonError(f"Не удалось открыть SFTP на Deck: {exc}") from exc
    compat_dir = posixpath.join(main_steam, "compatibilitytools.d")
    target_root = posixpath.join(compat_dir, root)

    # Переустановка: удалить существующий <compat_dir>/<root> (root — безопасный basename).
    exists = False
    try:
        sftp.stat(target_root)
        exists = True
    except Exception as exc:
        if not _is_not_found(exc):
            raise ProtonError(f"Не удалось проверить «{target_root}»: {exc}") from exc
    if exists:
        if not _is_safe_root(root):
            raise ProtonError(f"Недопустимый корневой каталог архива: «{root}»")
        rm_cmd = f"rm -rf -- {shlex.quote(target_root)}"
        try:
            result = ssh.exec(rm_cmd, timeout=_EXEC_TIMEOUT)
        except Exception as exc:
            raise ProtonError(
                f"Не удалось удалить существующую версию Proton «{root}»: {exc}"
            ) from exc
        raw_code = getattr(result, "exit_code", None)
        exit_code = 1 if raw_code is None else int(raw_code)
        if exit_code != 0:
            stderr = str(getattr(result, "stderr", "") or "").strip()
            stdout = str(getattr(result, "stdout", "") or "").strip()
            details = _short(stderr or stdout) or f"код возврата {exit_code}"
            raise ProtonError(
                f"Не удалось удалить существующую версию Proton «{root}»: {details}"
            )

    _upload_proton_tar(ssh, compat_dir, path)
    return root


# ---------------------------------------------------------------------------
# Инструменты Proton на Deck и mapping
# ---------------------------------------------------------------------------

def _read_version_file(sftp: Any, tool_path: str, fallback: str) -> str:
    remote_f = None
    try:
        remote_f = sftp.open(posixpath.join(tool_path, "version"), "rb")
        raw = remote_f.read(4096)
        text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        lines = text.splitlines()
        first = lines[0].strip() if lines else ""
        return first or fallback
    except Exception:
        return fallback
    finally:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass


def list_proton_tools(ssh: DeckSSH) -> list[ProtonTool]:
    """Список инструментов Proton на Deck.

    Официальные — ``<main_steam>/steamapps/common/Proton*`` (каталоги с файлом
    ``proton``); кастомные/GE — ``<main_steam>/compatibilitytools.d/*/``
    (каталоги с файлом ``proton``; ``ge``, если имя начинается с ``GE-Proton``).
    Версия — первая строка файла ``version`` (иначе имя); размеры — одним
    ``du -sb`` (ошибки → 0). Сортировка: официальные по имени, затем
    кастомные/GE по имени. Нет каталогов → ``[]``.
    """
    main_steam = _main_steam_dir(ssh)
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001
    except Exception as exc:
        raise ProtonError(f"Не удалось открыть SFTP на Deck: {exc}") from exc
    common_dir = posixpath.join(main_steam, "steamapps", "common")
    compat_dir = posixpath.join(main_steam, "compatibilitytools.d")

    def list_entries(directory: str) -> list:
        try:
            attrs = sftp.listdir_attr(directory)
        except Exception as exc:
            if _is_not_found(exc):
                return []
            raise ProtonError(f"Не удалось прочитать каталог «{directory}»: {exc}") from exc
        return list(attrs or [])

    def is_dir_entry(directory: str, attr: Any) -> bool:
        name = str(getattr(attr, "filename", "") or "")
        mode = int(getattr(attr, "st_mode", 0) or 0)
        if stat.S_ISDIR(mode):
            return True
        if mode == 0 or stat.S_ISLNK(mode):
            try:
                target = sftp.stat(posixpath.join(directory, name))
                return stat.S_ISDIR(int(getattr(target, "st_mode", 0) or 0))
            except Exception:
                return False
        return False

    def has_proton_file(tool_path: str) -> bool:
        try:
            attrs = sftp.stat(posixpath.join(tool_path, "proton"))
        except Exception:
            return False
        mode = int(getattr(attrs, "st_mode", 0) or 0)
        return not (mode and stat.S_ISDIR(mode))

    tools: list[ProtonTool] = []
    for attr in list_entries(common_dir):
        name = str(getattr(attr, "filename", "") or "")
        if not name.startswith("Proton"):
            continue
        if not is_dir_entry(common_dir, attr):
            continue
        tool_path = posixpath.join(common_dir, name)
        if not has_proton_file(tool_path):
            continue
        tools.append(
            ProtonTool(
                name=name,
                path=tool_path,
                kind="official",
                version=_read_version_file(sftp, tool_path, name),
            )
        )
    for attr in list_entries(compat_dir):
        name = str(getattr(attr, "filename", "") or "")
        if not name or name in (".", ".."):
            continue
        if not is_dir_entry(compat_dir, attr):
            continue
        tool_path = posixpath.join(compat_dir, name)
        if not has_proton_file(tool_path):
            continue
        kind = "ge" if name.lower().startswith("ge-proton") else "custom"
        tools.append(
            ProtonTool(
                name=name,
                path=tool_path,
                kind=kind,
                version=_read_version_file(sftp, tool_path, name),
            )
        )

    if tools:
        cmd = "du -sb -- " + " ".join(shlex.quote(tool.path) for tool in tools)
        try:
            result = ssh.exec(cmd, timeout=_EXEC_TIMEOUT)
            stdout = getattr(result, "stdout", "") or ""
            sizes: dict[str, int] = {}
            for raw_line in str(stdout).splitlines():
                line = raw_line.rstrip("\r")
                if not line.strip():
                    continue
                if "\t" in line:
                    size_part, path_part = line.split("\t", 1)
                else:
                    split = line.split(None, 1)
                    if len(split) != 2:
                        continue
                    size_part, path_part = split
                try:
                    size = int(size_part.strip())
                except ValueError:
                    continue
                if size >= 0:
                    sizes[path_part] = size
            for tool in tools:
                tool.size_bytes = sizes.get(tool.path, 0)
        except Exception:
            pass

    official = sorted((t for t in tools if t.kind == "official"), key=lambda t: t.name)
    custom = sorted((t for t in tools if t.kind != "official"), key=lambda t: t.name)
    return official + custom


def get_proton_mapping(ssh: DeckSSH) -> dict[str, str]:
    """Прочитать ``CompatToolMapping`` из ``config/config.vdf`` на Deck.

    Возвращает ``{appid: name}`` (``"0"`` — глобальный выбор); файла нет или
    секции нет → ``{}``; ошибки SFTP → :class:`ProtonError`.
    """
    main_steam = _main_steam_dir(ssh)
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001
    except Exception as exc:
        raise ProtonError(f"Не удалось открыть SFTP на Deck: {exc}") from exc
    config_path = posixpath.join(main_steam, "config", "config.vdf")
    remote_f = None
    try:
        remote_f = sftp.open(config_path, "rb")
        chunks: list[bytes] = []
        remaining = _MAX_CONFIG_BYTES
        while remaining > 0:
            chunk = remote_f.read(min(remaining, 256 * 1024))
            if not chunk:
                break
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            chunks.append(bytes(chunk))
            remaining -= len(chunk)
        text = b"".join(chunks).decode("utf-8", errors="replace")
    except Exception as exc:
        if _is_not_found(exc):
            return {}
        raise ProtonError(f"Не удалось прочитать «{config_path}»: {exc}") from exc
    finally:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass

    node: Any = parse_vdf(text)
    for key in ("InstallConfigStore", "Software", "Valve", "Steam", "CompatToolMapping"):
        if not isinstance(node, dict):
            return {}
        node = _ci_get(node, key)
    if not isinstance(node, dict):
        return {}
    mapping: dict[str, str] = {}
    for appid, value in node.items():
        if not isinstance(value, dict):
            continue
        name = _ci_get(value, "name")
        if isinstance(name, str) and name.strip():
            mapping[str(appid)] = name.strip()
    return mapping


def remove_proton_tool(
    ssh: DeckSSH, name: str, mapping: Optional[dict[str, str]] = None
) -> None:
    """Удалить кастомный инструмент Proton из ``compatibilitytools.d``.

    Только кастомный/GE (официальные лежат в ``steamapps/common`` и не
    трогаются): ``name`` — безопасный basename; путь
    ``<main_steam>/compatibilitytools.d/<name>`` должен существовать (иначе
    :class:`ProtonError("Не найден…")`). Если ``name`` используется в
    ``mapping`` (переданном или из :func:`get_proton_mapping`) →
    :class:`ProtonError("Proton «…» используется (appid …) — сначала выберите
    другой в Steam")`. Удаление — ``rm -rf -- <path>`` (exit_code != 0 →
    :class:`ProtonError`).
    """
    raw = str(name or "")
    if (
        not raw.strip()
        or raw in (".", "..")
        or "/" in raw
        or "\\" in raw
        or "\x00" in raw
    ):
        raise ProtonError(f"Некорректное имя инструмента Proton: {name!r}")

    main_steam = _main_steam_dir(ssh)
    try:
        sftp = ssh._get_sftp()  # noqa: SLF001
    except Exception as exc:
        raise ProtonError(f"Не удалось открыть SFTP на Deck: {exc}") from exc
    compat_dir = posixpath.join(main_steam, "compatibilitytools.d")
    tool_path = posixpath.join(compat_dir, raw)
    try:
        sftp.stat(tool_path)
    except Exception as exc:
        if _is_not_found(exc):
            raise ProtonError(f"Не найден инструмент Proton: «{raw}»") from exc
        raise ProtonError(f"Не удалось проверить «{tool_path}»: {exc}") from exc

    if mapping is None:
        mapping = get_proton_mapping(ssh)
    if isinstance(mapping, dict):
        used = [
            str(appid)
            for appid, value in mapping.items()
            if str(value or "").strip() == raw
        ]
        if used:
            raise ProtonError(
                f"Proton «{raw}» используется (appid {', '.join(used)}) — "
                "сначала выберите другой в Steam"
            )

    rm_cmd = f"rm -rf -- {shlex.quote(tool_path)}"
    try:
        result = ssh.exec(rm_cmd, timeout=_EXEC_TIMEOUT)
    except Exception as exc:
        raise ProtonError(f"Не удалось удалить Proton «{raw}»: {exc}") from exc
    raw_code = getattr(result, "exit_code", None)
    exit_code = 1 if raw_code is None else int(raw_code)
    if exit_code != 0:
        stderr = str(getattr(result, "stderr", "") or "").strip()
        stdout = str(getattr(result, "stdout", "") or "").strip()
        details = _short(stderr or stdout) or f"код возврата {exit_code}"
        raise ProtonError(f"Не удалось удалить Proton «{raw}»: {details}")
