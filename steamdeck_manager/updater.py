"""Автообновление DeckDeck: проверка релизов GitHub, загрузка и проверка SHA-256.

Модуль не зависит от PySide6 и ядра DeckDeck — только стандартная библиотека,
поэтому полностью тестируется без сети (параметр ``opener``) и без Qt.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable, Iterable, Optional

__all__ = [
    "ReleaseInfo",
    "DEFAULT_REPO",
    "RELEASES_API_URL",
    "DEFAULT_CHECK_TTL",
    "UPDATE_LAST_CHECK_KEY",
    "CHUNK_SIZE",
    "parse_version",
    "is_newer",
    "check_latest_release",
    "fetch_checksums",
    "download_update",
    "download_portable_update",
    "default_updates_dir",
    "cleanup_updates_dir",
    "cleanup_stale_mei",
    "is_installed_copy",
    "current_runtime_kind",
    "build_portable_update_script",
    "launch_portable_update",
    "should_check",
    "mark_checked",
    "launch_installer",
    "clean_release_notes",
    "format_release_date",
    "format_download_status",
]

DEFAULT_REPO = "FunnyRain/DeckDeck"
RELEASES_API_URL = "https://api.github.com/repos/{repo}/releases/latest"
UPDATE_LAST_CHECK_KEY = "update_last_check"
# Проверка обновлений — не чаще раза в 30 минут (раньше было 6 часов: если релиз
# выходил вскоре после прошлой проверки, кнопка «Обновление» не появлялась часами).
DEFAULT_CHECK_TTL = 30 * 60
#: Интервал фоновой перепроверки, пока приложение открыто (мс).
PERIODIC_CHECK_INTERVAL_MS = 31 * 60 * 1000
CHUNK_SIZE = 64 * 1024

PORTABLE_ASSET_NAME = "SteamDeckManager.exe"
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"
INSTALLER_RE = re.compile(r"^DeckDeck-Setup-.*\.exe$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Модель релиза
# ---------------------------------------------------------------------------


@dataclass
class ReleaseInfo:
    """Информация о более новом релизе DeckDeck на GitHub."""

    version: str
    tag: str
    name: str = ""
    notes: str = ""
    published_at: str = ""
    html_url: str = ""
    installer_name: Optional[str] = None
    installer_url: Optional[str] = None
    installer_size: int = 0
    portable_url: Optional[str] = None
    checksums_url: Optional[str] = None


# ---------------------------------------------------------------------------
# Версии
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(r"^\s*[vV]?\s*(\d+(?:\.\d+)*)(.*)$")
_PRE_RE = re.compile(r"^[-._\s]?(alpha|beta|rc|pre|preview|dev|snapshot)", re.IGNORECASE)
_PRE_RANK = {
    "dev": -5,
    "snapshot": -5,
    "alpha": -4,
    "pre": -3,
    "preview": -3,
    "beta": -2,
    "rc": -1,
}


def parse_version(text: Any) -> tuple[int, ...]:
    """Разобрать версию в кортеж чисел.

    Понимает ``v4.4.0``, ``4.4.0``, ``4.4.0-beta.1``. Для предварительных
    версий (alpha/beta/rc/pre/dev) после числовых частей добавляется
    отрицательный маркер и номер сборки, поэтому ``4.4.0-beta.1`` меньше
    ``4.4.0`` (сравнивайте через :func:`is_newer`). Мусор → пустой кортеж.
    """
    if text is None:
        return ()
    raw = str(text).strip()
    if not raw:
        return ()
    m = _VERSION_RE.match(raw)
    if not m:
        return ()
    try:
        nums = tuple(int(part) for part in m.group(1).split("."))
    except ValueError:
        return ()
    rest = (m.group(2) or "").strip()
    if not rest or rest.startswith("+"):
        return nums
    pm = _PRE_RE.match(rest)
    if pm:
        rank = _PRE_RANK.get(pm.group(1).lower(), -1)
        tail_nums = tuple(int(n) for n in re.findall(r"\d+", rest))
        return nums + (-1, rank) + tail_nums
    # Неизвестный хвост (например, «4.4.0xyz») считаем пререлизом,
    # чтобы он не выглядел новее финального 4.4.0.
    return nums + (-1, -1)


def is_newer(latest: Any, current: Any) -> bool:
    """Строго ли версия ``latest`` новее ``current`` (мусор → ``False``)."""
    a = parse_version(latest)
    b = parse_version(current)
    if not a or not b:
        return False
    width = max(len(a), len(b))
    pa = a + (0,) * (width - len(a))
    pb = b + (0,) * (width - len(b))
    return pa > pb


# ---------------------------------------------------------------------------
# HTTP-помощники
# ---------------------------------------------------------------------------


def _opener(opener: Optional[Callable[..., Any]]) -> Callable[..., Any]:
    return opener if opener is not None else urllib.request.urlopen


def _read_url(
    url: str,
    *,
    timeout: float,
    opener: Optional[Callable[..., Any]],
    headers: dict[str, str],
) -> bytes:
    """Прочитать URL целиком (``opener`` — как ``urllib.request.urlopen``)."""
    request = urllib.request.Request(str(url), headers=headers, method="GET")
    response = _opener(opener)(request, timeout=timeout)
    try:
        data = response.read()
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
    if isinstance(data, str):
        return data.encode("utf-8")
    return bytes(data or b"")


def _response_total(response: Any) -> int:
    """Content-Length ответа (0, если неизвестен)."""
    headers = getattr(response, "headers", None)
    value = None
    if headers is not None:
        try:
            value = headers.get("Content-Length")
            if value is None:
                value = headers.get("content-length")
        except Exception:
            value = None
    try:
        total = int(value) if value is not None else 0
        if total > 0:
            return total
    except (TypeError, ValueError):
        pass
    try:
        total = int(getattr(response, "length", 0) or 0)
        if total > 0:
            return total
    except (TypeError, ValueError):
        pass
    return 0


def _remove_quiet(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Проверка релиза
# ---------------------------------------------------------------------------


def check_latest_release(
    current_version: Any,
    repo: str = DEFAULT_REPO,
    timeout: float = 6.0,
    opener: Optional[Callable[..., Any]] = None,
    *,
    raise_errors: bool = False,
) -> Optional[ReleaseInfo]:
    """Проверить последний релиз на GitHub и вернуть :class:`ReleaseInfo`.

    Возвращает ``None``, если релиз не новее установленного или является
    черновиком/пререлизом. При сетевой/форматной ошибке возвращает ``None``
    (или пробрасывает исключение, если ``raise_errors=True`` — нужно для
    ручной проверки, чтобы отличить «нет обновлений» от «нет связи»).
    """
    try:
        version_now = str(current_version or "").strip()
        url = RELEASES_API_URL.format(repo=str(repo or DEFAULT_REPO))
        raw = _read_url(
            url,
            timeout=timeout,
            opener=opener,
            headers={
                "User-Agent": f"DeckDeck/{version_now}",
                "Accept": "application/vnd.github+json",
            },
        )
        data = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            if raise_errors:
                raise ValueError("unexpected releases/latest response")
            return None
        if data.get("draft") or data.get("prerelease"):
            return None
        tag = str(data.get("tag_name") or "").strip()
        if not tag and raise_errors:
            raise ValueError("releases/latest response has no tag_name")
        version = tag[1:].strip() if tag[:1] in ("v", "V") else tag
        if not version or not is_newer(version, version_now):
            return None

        assets: list[tuple[str, str, int]] = []
        for item in data.get("assets") or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            asset_url = str(item.get("browser_download_url") or "").strip()
            if not name or not asset_url:
                continue
            try:
                size = int(item.get("size") or 0)
            except (TypeError, ValueError):
                size = 0
            assets.append((name, asset_url, max(0, size)))

        installer = next((a for a in assets if INSTALLER_RE.match(a[0])), None)
        if installer is None:
            installer = next(
                (a for a in assets if a[0].lower().endswith(".exe") and "setup" in a[0].lower()),
                None,
            )
        portable = next((a for a in assets if a[0].lower() == PORTABLE_ASSET_NAME.lower()), None)
        checksums = next((a for a in assets if a[0].lower() == CHECKSUMS_ASSET_NAME.lower()), None)

        return ReleaseInfo(
            version=version,
            tag=tag or f"v{version}",
            name=str(data.get("name") or tag or version),
            notes=str(data.get("body") or ""),
            published_at=str(data.get("published_at") or ""),
            html_url=str(data.get("html_url") or ""),
            installer_name=installer[0] if installer else None,
            installer_url=installer[1] if installer else None,
            installer_size=installer[2] if installer else 0,
            portable_url=portable[1] if portable else None,
            checksums_url=checksums[1] if checksums else None,
        )
    except Exception:
        if raise_errors:
            raise
        return None


_CHECKSUM_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$")


def fetch_checksums(
    url: Optional[str],
    timeout: float = 6.0,
    opener: Optional[Callable[..., Any]] = None,
) -> dict[str, str]:
    """Скачать и распарсить ``SHA256SUMS.txt`` (ошибки → ``{}``)."""
    if not url:
        return {}
    result: dict[str, str] = {}
    try:
        raw = _read_url(
            str(url),
            timeout=timeout,
            opener=opener,
            headers={"User-Agent": "DeckDeck", "Accept": "text/plain, */*"},
        )
        text = raw.decode("utf-8", errors="replace")
        for line in text.splitlines():
            m = _CHECKSUM_RE.match(line)
            if not m:
                continue
            digest = m.group(1).lower()
            name = m.group(2).strip()
            if name.startswith("./"):
                name = name[2:]
            if name:
                result[name] = digest
    except Exception:
        return {}
    return result


# ---------------------------------------------------------------------------
# Загрузка обновления
# ---------------------------------------------------------------------------


def default_updates_dir() -> str:
    """Каталог загрузок обновлений: ``%TEMP%\\DeckDeck\\updates``."""
    base = os.environ.get("TEMP") or os.environ.get("TMP") or tempfile.gettempdir()
    return os.path.join(base, "DeckDeck", "updates")


def cleanup_updates_dir(
    dest_dir: Optional[str] = None, keep: Iterable[str] = ()
) -> list[str]:
    """Удалить старые скачанные установщики и ``.part`` из каталога обновлений.

    ``keep`` — имена файлов, которые трогать нельзя (например, только что
    скачанный установщик). Удаляются только обычные файлы
    ``DeckDeck-Setup-*.exe`` и ``*.part``; пустой каталог тоже убирается.
    Ошибки (файл занят, нет прав) игнорируются. Возвращает список удалённых путей.
    """
    directory = os.fspath(dest_dir) if dest_dir else default_updates_dir()
    try:
        keep_names = {os.path.basename(str(name)) for name in (keep or ())}
    except Exception:
        keep_names = set()
    removed: list[str] = []
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return removed
    for entry in entries:
        try:
            if not entry.is_file(follow_symlinks=False):
                continue
            name = entry.name
            if name in keep_names:
                continue
            low = name.lower()
            if not (
                INSTALLER_RE.match(name)
                or low.endswith(".part")
                or low.startswith("steamdeckmanager.exe")
            ):
                continue
            os.remove(entry.path)
            removed.append(entry.path)
        except OSError:
            continue
    try:
        os.rmdir(directory)
    except OSError:
        pass
    return removed


_MEI_MARKER_NAME = "icon.ico"
_MEI_MARKER_ASSET = "icon.png"


def _looks_like_deckdeck_mei(directory: str) -> bool:
    """Узнать распаковку PyInstaller именно DeckDeck (assets/icon.*, paramiko, python*.dll)."""
    assets = os.path.join(directory, "assets")
    if not (
        os.path.isfile(os.path.join(assets, _MEI_MARKER_NAME))
        and os.path.isfile(os.path.join(assets, _MEI_MARKER_ASSET))
    ):
        return False
    try:
        entries = os.listdir(directory)
    except OSError:
        return False
    has_paramiko = any(
        name.lower().startswith("paramiko-") and name.lower().endswith(".dist-info")
        for name in entries
    )
    has_python = any(
        name.lower().startswith("python") and name.lower().endswith(".dll")
        for name in entries
    )
    return has_paramiko and has_python


def cleanup_stale_mei(
    tmp_dir: Optional[str] = None,
    current: Optional[str] = None,
    min_age_sec: float = 3600.0,
    now: Optional[float] = None,
) -> list[str]:
    """Удалить старые распаковки PyInstaller ``_MEI*`` от прошлых версий DeckDeck.

    Однофайловый exe распаковывает себя в ``%TEMP%\\_MEIxxxx`` и удаляет
    каталог только при штатном выходе. После принудительного закрытия старой
    версии установщиком (или падения) каталоги копятся (~110–125 МБ каждый).
    Удаляем только каталоги с признаками DeckDeck, старше ``min_age_sec`` и не
    совпадающие с ``current`` (текущий ``sys._MEIPASS``). Ошибки игнорируются.
    """
    base = os.fspath(tmp_dir) if tmp_dir else tempfile.gettempdir()
    now_ts = time.time() if now is None else float(now)
    current_path = os.fspath(current) if current else ""
    current_norm = os.path.normcase(os.path.abspath(current_path)) if current_path else ""
    removed: list[str] = []
    try:
        entries = list(os.scandir(base))
    except OSError:
        return removed
    for entry in entries:
        try:
            if not entry.name.startswith("_MEI"):
                continue
            if not entry.is_dir(follow_symlinks=False):
                continue
            full = os.path.abspath(entry.path)
            if current_norm and os.path.normcase(full) == current_norm:
                continue
            try:
                mtime = float(entry.stat(follow_symlinks=False).st_mtime)
            except OSError:
                continue
            if now_ts - mtime < float(min_age_sec):
                continue
            if not _looks_like_deckdeck_mei(full):
                continue
            shutil.rmtree(full, ignore_errors=True)
            if not os.path.exists(full):
                removed.append(full)
        except Exception:
            continue
    return removed


def is_installed_copy(executable: Optional[str] = None) -> bool:
    """True, если exe установлен установщиком Inno Setup (рядом есть ``unins000.exe``)."""
    exe = os.fspath(executable) if executable else sys.executable
    try:
        directory = os.path.dirname(os.path.abspath(exe))
        return os.path.isfile(os.path.join(directory, "unins000.exe"))
    except Exception:
        return False


def current_runtime_kind(executable: Optional[str] = None) -> str:
    """Как запущен DeckDeck: ``"installed"`` (Inno), ``"portable"`` (frozen exe) или ``"source"``."""
    exe = os.fspath(executable) if executable else sys.executable
    if is_installed_copy(exe):
        return "installed"
    if executable is not None or getattr(sys, "frozen", False):
        return "portable"
    return "source"


def _ps_quote(path: str) -> str:
    """Строка в одинарных кавычках PowerShell (``'`` удваивается)."""
    return "'" + os.fspath(path).replace("'", "''") + "'"


def build_portable_update_script(
    new_exe: str, target_exe: str, pid: int, parent_pid: int = 0
) -> str:
    """PowerShell-скрипт безопасной замены portable-exe после выхода DeckDeck.

    Ждёт завершения дочернего (``pid``) и родительского (``parent_pid``)
    процессов с именем целевого exe, копирует новый файл рядом с целевым
    (та же файловая система), делает резервную копию ``.old`` и подменяет
    exe; при ошибке откатывается и не запускает старую/дублирующую копию.
    """
    try:
        pid_int = max(0, int(pid))
    except (TypeError, ValueError):
        pid_int = 0
    try:
        parent_int = max(0, int(parent_pid))
    except (TypeError, ValueError):
        parent_int = 0
    proc_name = os.path.splitext(os.path.basename(os.fspath(target_exe)))[0] or "SteamDeckManager"
    new_q = _ps_quote(new_exe)
    target_q = _ps_quote(target_exe)
    proc_q = _ps_quote(proc_name)
    lines = [
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$updatePids = @({pid_int}, {parent_int}) | Where-Object {{ $_ -gt 0 }}",
        f"$procName = {proc_q}",
        "$deadline = (Get-Date).AddSeconds(90)",
        "while ((Get-Date) -lt $deadline) {",
        "    $alive = $false",
        "    foreach ($procId in $updatePids) {",
        "        $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue",
        "        if ($proc -and $proc.ProcessName -eq $procName) { $alive = $true; break }",
        "    }",
        "    if (-not $alive) { break }",
        "    Start-Sleep -Milliseconds 200",
        "}",
        "Start-Sleep -Milliseconds 700",
        f"$newFile = {new_q}",
        f"$targetFile = {target_q}",
        "$stagedFile = $targetFile + '.new'",
        "$backupFile = $targetFile + '.old'",
        "$ok = $false",
        "for ($i = 0; $i -lt 240; $i++) {",
        "    try {",
        "        if (-not (Test-Path -LiteralPath $newFile)) { throw 'new file missing' }",
        "        Copy-Item -LiteralPath $newFile -Destination $stagedFile -Force -ErrorAction Stop",
        "        if ((Get-Item -LiteralPath $stagedFile).Length -ne (Get-Item -LiteralPath $newFile).Length) { throw 'size mismatch' }",
        "        if (Test-Path -LiteralPath $targetFile) {",
        "            Remove-Item -LiteralPath $backupFile -Force -ErrorAction SilentlyContinue",
        "            Move-Item -LiteralPath $targetFile -Destination $backupFile -Force -ErrorAction Stop",
        "        }",
        "        try {",
        "            Move-Item -LiteralPath $stagedFile -Destination $targetFile -Force -ErrorAction Stop",
        "        } catch {",
        "            if (Test-Path -LiteralPath $backupFile) {",
        "                Move-Item -LiteralPath $backupFile -Destination $targetFile -Force -ErrorAction SilentlyContinue",
        "            }",
        "            throw",
        "        }",
        "        $ok = $true",
        "        break",
        "    } catch {",
        "        Start-Sleep -Milliseconds 250",
        "    }",
        "}",
        "if ($ok) {",
        "    Remove-Item -LiteralPath $backupFile -Force -ErrorAction SilentlyContinue",
        "    Remove-Item -LiteralPath $newFile -Force -ErrorAction SilentlyContinue",
        "    Start-Process -FilePath $targetFile",
        "} else {",
        "    $logDir = Join-Path $env:TEMP 'DeckDeck'",
        "    New-Item -ItemType Directory -Path $logDir -Force -ErrorAction SilentlyContinue | Out-Null",
        "    Set-Content -LiteralPath (Join-Path $logDir 'portable_update_error.txt') -Value ('Could not replace ' + $targetFile) -Encoding UTF8 -ErrorAction SilentlyContinue",
        "}",
        "",
    ]
    return "\n".join(lines)


def launch_portable_update(
    new_exe: Optional[str],
    target_exe: Optional[str],
    pid: Optional[int] = None,
    parent_pid: Optional[int] = None,
    launcher: Optional[Callable[[list[str]], Any]] = None,
) -> bool:
    """Запустить фоновый PowerShell-скрипт замены portable-exe (после выхода приложения).

    ``launcher(command)`` можно подменить в тестах; по умолчанию
    ``subprocess.Popen(command, creationflags=CREATE_NO_WINDOW)``.
    """
    if not new_exe or not target_exe:
        return False
    try:
        script = build_portable_update_script(
            str(new_exe),
            str(target_exe),
            os.getpid() if pid is None else int(pid),
            os.getppid() if parent_pid is None else int(parent_pid),
        )
        encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
        command = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-EncodedCommand",
            encoded,
        ]
        if launcher is not None:
            launcher(command)
            return True
        flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
        return True
    except Exception:
        return False


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_release_asset(
    release: Optional[ReleaseInfo],
    asset_url: Optional[str],
    safe_name: str,
    checksum_name: str,
    dest_dir: Optional[str],
    progress: Optional[Callable[[int, Optional[int]], None]],
    timeout: float,
    opener: Optional[Callable[..., Any]],
    verify: bool,
) -> Optional[str]:
    target_dir = os.fspath(dest_dir) if dest_dir else default_updates_dir()
    target_path = os.path.join(target_dir, safe_name)
    part_path = target_path + ".part"
    # Старые установщики/portable-файлы прошлых версий больше не нужны.
    cleanup_updates_dir(target_dir, keep=(safe_name,))

    try:
        expected: Optional[str] = None
        if verify and getattr(release, "checksums_url", None):
            checksums = fetch_checksums(release.checksums_url, timeout=timeout, opener=opener)
            expected = checksums.get(checksum_name) or checksums.get(safe_name)
            if not expected:
                lowered = {str(key).lower(): value for key, value in checksums.items()}
                expected = lowered.get(checksum_name.lower()) or lowered.get(safe_name.lower())
            if not expected:
                return None

        os.makedirs(target_dir, exist_ok=True)
        request = urllib.request.Request(
            str(asset_url),
            headers={"User-Agent": "DeckDeck", "Accept": "application/octet-stream"},
            method="GET",
        )
        response = _opener(opener)(request, timeout=timeout)
        downloaded = 0
        try:
            total = _response_total(response)
            if progress is not None:
                progress(downloaded, total)
            with open(part_path, "wb") as fh:
                while True:
                    chunk = response.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    if isinstance(chunk, str):
                        chunk = chunk.encode("utf-8")
                    fh.write(chunk)
                    downloaded += len(chunk)
                    if progress is not None:
                        progress(downloaded, total)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass

        if expected is not None:
            actual = _sha256_file(part_path)
            if actual.lower() != expected.lower():
                _remove_quiet(part_path)
                return None
        os.replace(part_path, target_path)
        return target_path
    except Exception:
        _remove_quiet(part_path)
        return None


def download_update(
    release: Optional[ReleaseInfo],
    dest_dir: Optional[str] = None,
    progress: Optional[Callable[[int, Optional[int]], None]] = None,
    timeout: float = 30.0,
    opener: Optional[Callable[..., Any]] = None,
    verify: bool = True,
) -> Optional[str]:
    """Скачать установщик релиза в ``dest_dir`` (по умолчанию ``%TEMP%\\DeckDeck\\updates``).

    Потоковая запись чанками по 64 КБ в ``.part`` с последующим ``os.replace``.
    Если ``verify`` и у релиза есть ``checksums_url`` — SHA-256 сверяется с
    ``SHA256SUMS.txt``; при несовпадении (или если контрольная сумма не
    найдена) файл удаляется и возвращается ``None``. Любая ошибка → ``None``.
    """
    if release is None:
        return None
    installer_url = getattr(release, "installer_url", None)
    installer_name = getattr(release, "installer_name", None)
    if not installer_url or not installer_name:
        return None
    safe_name = os.path.basename(str(installer_name).replace("\\", "/")).strip()
    if not safe_name or safe_name in (".", ".."):
        return None
    return _download_release_asset(
        release,
        str(installer_url),
        safe_name,
        str(installer_name),
        dest_dir,
        progress,
        timeout,
        opener,
        verify,
    )


def download_portable_update(
    release: Optional[ReleaseInfo],
    dest_dir: Optional[str] = None,
    progress: Optional[Callable[[int, Optional[int]], None]] = None,
    timeout: float = 30.0,
    opener: Optional[Callable[..., Any]] = None,
    verify: bool = True,
) -> Optional[str]:
    """Скачать portable-сборку релиза (``SteamDeckManager.exe``) как ``SteamDeckManager.exe.new``.

    Нужна для самообновления portable-версии: после выхода приложения фоновый
    скрипт :func:`launch_portable_update` заменит текущий exe и перезапустит его.
    SHA-256 сверяется с ``SHA256SUMS.txt`` (ключ ``SteamDeckManager.exe``).
    """
    if release is None:
        return None
    portable_url = getattr(release, "portable_url", None)
    if not portable_url:
        return None
    return _download_release_asset(
        release,
        str(portable_url),
        PORTABLE_ASSET_NAME + ".new",
        PORTABLE_ASSET_NAME,
        dest_dir,
        progress,
        timeout,
        opener,
        verify,
    )


# ---------------------------------------------------------------------------
# Троттлинг проверок
# ---------------------------------------------------------------------------


def _now_ts(now: Any = None) -> float:
    if now is None:
        return time.time()
    if hasattr(now, "timestamp"):
        try:
            return float(now.timestamp())
        except Exception:
            pass
    return float(now)


def should_check(store: Any, now: Any = None, ttl: float = DEFAULT_CHECK_TTL) -> bool:
    """Пора ли проверять обновления (не чаще ``ttl`` секунд)."""
    try:
        now_ts = _now_ts(now)
        last_raw = store.get(UPDATE_LAST_CHECK_KEY, 0)
        last = float(last_raw) if last_raw is not None else 0.0
    except Exception:
        return True
    if last <= 0:
        return True
    try:
        ttl_f = float(ttl)
    except (TypeError, ValueError):
        ttl_f = float(DEFAULT_CHECK_TTL)
    delta = now_ts - last
    return delta >= ttl_f or delta < 0


def mark_checked(store: Any, now: Any = None) -> None:
    """Запомнить время последней проверки обновлений (unix ts)."""
    try:
        store.set(UPDATE_LAST_CHECK_KEY, int(_now_ts(now)))
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Запуск установщика
# ---------------------------------------------------------------------------


def launch_installer(
    path: Optional[str],
    launcher: Optional[Callable[[str], Any]] = None,
) -> bool:
    """Запустить скачанный установщик (в GUI используется ``QProcess.startDetached``)."""
    if not path:
        return False
    try:
        if launcher is not None:
            return bool(launcher(str(path)))
        exe = os.fspath(path)
        subprocess.Popen([exe])
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Чистые функции для текста обновления
# ---------------------------------------------------------------------------

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]*)\)")
_MD_AUTOLINK_RE = re.compile(r"<((?:https?|mailto):[^>\s]+)>", re.IGNORECASE)
_MD_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*", re.MULTILINE)
_MD_QUOTE_RE = re.compile(r"^[ \t]*>[ \t]?", re.MULTILINE)
_MD_RULE_RE = re.compile(r"^[ \t]*([-*_][ \t]*){3,}$", re.MULTILINE)
_MD_BULLET_RE = re.compile(r"^([ \t]*)[-*+][ \t]+", re.MULTILINE)
_MD_BOLD_RE = re.compile(r"(\*\*|__)(?=\S)(.+?)(?<=\S)\1", re.DOTALL)
_MD_STRIKE_RE = re.compile(r"~~(?=\S)(.+?)(?<=\S)~~", re.DOTALL)
_MD_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_ITALIC_RE = re.compile(r"(?<![\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])")
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")


def clean_release_notes(text: Any) -> str:
    """Превратить Markdown-описание релиза в читаемый обычный текст."""
    if not text:
        return ""
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    raw = _HTML_COMMENT_RE.sub("", raw)
    raw = _MD_IMAGE_RE.sub(r"\1", raw)
    raw = _MD_LINK_RE.sub(lambda m: m.group(1) or m.group(2), raw)
    raw = _MD_AUTOLINK_RE.sub(r"\1", raw)
    raw = _MD_RULE_RE.sub("", raw)
    raw = _MD_HEADING_RE.sub("", raw)
    raw = _MD_QUOTE_RE.sub("", raw)
    raw = _MD_BULLET_RE.sub(r"\1• ", raw)
    raw = _MD_BOLD_RE.sub(r"\2", raw)
    raw = _MD_STRIKE_RE.sub(r"\1", raw)
    raw = _MD_CODE_RE.sub(r"\1", raw)
    raw = _MD_ITALIC_RE.sub(r"\1", raw)
    raw = _HTML_TAG_RE.sub("", raw)
    lines = [line.rstrip() for line in raw.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def format_release_date(published_at: Any) -> str:
    """Дата публикации релиза в формате ``ДД.ММ.ГГГГ`` (или пустая строка)."""
    text = str(published_at or "").strip()
    if not text:
        return ""
    try:
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        return datetime.fromisoformat(iso).strftime("%d.%m.%Y")
    except Exception:
        pass
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return f"{m.group(3)}.{m.group(2)}.{m.group(1)}"
    return text[:10]


def format_download_status(downloaded: Any, total: Any) -> str:
    """Текст статуса загрузки: «Скачивание обновления… X% · Y МБ»."""
    try:
        dl = max(0, int(downloaded or 0))
    except (TypeError, ValueError):
        dl = 0
    try:
        tot = int(total or 0)
    except (TypeError, ValueError):
        tot = 0
    mb = dl / (1024.0 * 1024.0)
    if tot > 0:
        pct = max(0, min(100, int(dl * 100 / tot)))
        return f"Скачивание обновления… {pct}% · {mb:.1f} МБ"
    return f"Скачивание обновления… {mb:.1f} МБ"
