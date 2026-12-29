"""Операции с файлами на Deck: хэши, архивы, чтение/запись текста.

* :func:`hash_local` / :func:`hash_remote` — MD5/SHA1/SHA256;
* :func:`extract_remote` / :func:`compress_remote` — zip и tar.* через
  удалённый ``python3`` (zipfile/tarfile) с защитой от path traversal;
* :func:`read_remote_text` / :func:`write_remote_text` — чтение и атомарная
  запись текстовых файлов через SFTP (временный файл ``*.ddtmp`` + rename).
"""

from __future__ import annotations

import base64
import hashlib
import os
import posixpath
import shlex
from typing import Iterable, Optional

from .ssh_client import CommandResult, DeckSSHError, DeckSSH

__all__ = [
    "hash_local",
    "hash_remote",
    "extract_remote",
    "compress_remote",
    "read_remote_text",
    "write_remote_text",
    "build_hash_command",
    "build_python_command",
    "HASH_ALGOS",
    "ARCHIVE_EXTRACT_SCRIPT",
    "ARCHIVE_COMPRESS_SCRIPT",
]

#: Алгоритм -> утилита на Deck.
HASH_ALGOS = {"md5": "md5sum", "sha1": "sha1sum", "sha256": "sha256sum"}
_HEX_LENGTHS = {"md5": 32, "sha1": 40, "sha256": 64}
_LOCAL_HASH_CHUNK = 1024 * 1024
_REMOTE_READ_CHUNK = 256 * 1024
_PYTHON_TIMEOUT = 1800.0
_HASH_TIMEOUT = 600.0


def _normalize_algo(algo: str) -> str:
    key = str(algo or "").strip().lower().replace("-", "")
    if key not in HASH_ALGOS:
        raise ValueError(
            f"Неподдерживаемый алгоритм хеширования: {algo!r} "
            "(допустимо: md5, sha1, sha256)"
        )
    return key


def _abs_remote(ssh: DeckSSH, path: str) -> str:
    """Привести путь на Deck к абсолютному POSIX-пути (``~`` раскрывается в home)."""
    raw = os.fspath(path) if path is not None else ""
    raw = raw.strip()
    if not raw:
        raise DeckSSHError("Путь не указан")
    if raw == "~":
        raw = ssh.home_dir()
    elif raw.startswith("~/"):
        raw = posixpath.join(ssh.home_dir(), raw[2:])
    norm = posixpath.normpath(raw)
    if not norm.startswith("/"):
        norm = posixpath.normpath(posixpath.join(ssh.home_dir(), norm))
    return norm


# ---------------------------------------------------------------------------
# Хэши
# ---------------------------------------------------------------------------

def hash_local(path: str, algo: str = "sha256") -> str:
    """Посчитать хэш локального файла (чтение чанками по 1 МиБ).

    Args:
        path: путь к локальному файлу.
        algo: ``"md5"`` | ``"sha1"`` | ``"sha256"``.

    Returns:
        Hex-строка в нижнем регистре.

    Raises:
        ValueError: неподдерживаемый алгоритм.
        OSError: ошибка чтения файла.
    """
    key = _normalize_algo(algo)
    digest = hashlib.new(key)
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_LOCAL_HASH_CHUNK)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def build_hash_command(remote_path: str, algo: str = "sha256") -> str:
    """Команда хэширования удалённого файла: ``cd <dir> && <tool> -- <basename>``.

    ``remote_path`` должен быть абсолютным POSIX-путём; ``cd`` + ``basename``
    безопасны для путей с пробелами и спецсимволами (``shlex.quote``).
    """
    key = _normalize_algo(algo)
    tool = HASH_ALGOS[key]
    norm = posixpath.normpath(remote_path)
    base = posixpath.basename(norm)
    directory = posixpath.dirname(norm) or "/"
    if not base or base in (".", ".."):
        raise DeckSSHError(f"Некорректный путь для хеширования: {remote_path!r}")
    return f"cd {shlex.quote(directory)} && {tool} -- {shlex.quote(base)}"


def hash_remote(ssh: DeckSSH, remote_path: str, algo: str = "sha256") -> str:
    """Посчитать хэш файла на Deck через ``sha256sum``/``md5sum``/``sha1sum``.

    Raises:
        ValueError: неподдерживаемый алгоритм (до выполнения команды).
        DeckSSHError: файл не найден/недоступен или вывод не распознан.
    """
    key = _normalize_algo(algo)
    absolute = _abs_remote(ssh, remote_path)
    command = build_hash_command(absolute, key)
    result = ssh.exec(command, timeout=_HASH_TIMEOUT)
    if result.exit_code != 0:
        details = (result.stderr or result.stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось вычислить хэш «{remote_path}»: {suffix}")
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    token = lines[0].split()[0] if lines and lines[0].split() else ""
    expected_len = _HEX_LENGTHS[key]
    valid_hex = len(token) == expected_len and all(ch in "0123456789abcdefABCDEF" for ch in token)
    if not valid_hex:
        raise DeckSSHError(
            f"Не удалось разобрать вывод {HASH_ALGOS[key]} для «{remote_path}»"
        )
    return token.lower()


# ---------------------------------------------------------------------------
# Удалённый python3 (архивы)
# ---------------------------------------------------------------------------

#: Python-скрипт распаковки zip/tar (tarfile сам определяет сжатие).
#: Аргументы: ``<archive> <dest_dir>``. При ошибке печатает причину в stderr и
#: завершается с кодом 1; все итоговые пути проверяются на выход за dest_dir.
ARCHIVE_EXTRACT_SCRIPT = r'''
import os
import shutil
import sys
import tarfile
import zipfile


def safe_target(dest, name):
    raw = name.replace("\\", "/")
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise ValueError("unsafe absolute path in archive: " + name)
    while raw.startswith("./"):
        raw = raw[2:]
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("path traversal in archive: " + name)
    target = os.path.realpath(os.path.join(dest, *parts)) if parts else dest
    if target != dest and not target.startswith(dest + os.sep):
        raise ValueError("path traversal in archive: " + name)
    return target


def extract(archive, dest):
    dest = os.path.realpath(dest)
    os.makedirs(dest, exist_ok=True)
    low = archive.lower()
    count = 0
    if low.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            plan = [(info, safe_target(dest, info.filename)) for info in zf.infolist()]
            for info, target in plan:
                if info.is_dir() or info.filename.endswith("/"):
                    os.makedirs(target, exist_ok=True)
                else:
                    parent = os.path.dirname(target)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
                    count += 1
        return count
    if low.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")):
        with tarfile.open(archive, "r:*") as tf:
            members = tf.getmembers()
            plan = []
            for member in members:
                target = safe_target(dest, member.name)
                if member.issym():
                    link = member.linkname
                    if os.path.isabs(link):
                        raise ValueError("unsafe symlink in archive: " + member.name)
                    resolved = os.path.realpath(os.path.join(os.path.dirname(target), link))
                    if resolved != dest and not resolved.startswith(dest + os.sep):
                        raise ValueError("unsafe symlink in archive: " + member.name)
                elif member.islnk():
                    link = member.linkname
                    if os.path.isabs(link):
                        raise ValueError("unsafe hardlink in archive: " + member.name)
                    resolved = os.path.realpath(os.path.join(dest, link))
                    if resolved != dest and not resolved.startswith(dest + os.sep):
                        raise ValueError("unsafe hardlink in archive: " + member.name)
                plan.append((member, target))
            for member, target in plan:
                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                elif member.isfile():
                    parent = os.path.dirname(target)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, open(target, "wb") as out:
                        shutil.copyfileobj(src, out, 1024 * 1024)
                    try:
                        os.chmod(target, member.mode & 0o777)
                    except OSError:
                        pass
                    count += 1
                elif member.issym():
                    parent = os.path.dirname(target)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    if os.path.lexists(target):
                        os.unlink(target)
                    os.symlink(member.linkname, target)
                    count += 1
                elif member.islnk():
                    parent = os.path.dirname(target)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    if os.path.lexists(target):
                        os.unlink(target)
                    src = tf.extractfile(member)
                    if src is not None:
                        with src, open(target, "wb") as out:
                            shutil.copyfileobj(src, out, 1024 * 1024)
                        count += 1
        return count
    raise ValueError("unsupported archive format: " + os.path.basename(archive))


def main():
    if len(sys.argv) != 3:
        sys.stderr.write("usage: extract <archive> <dest_dir>\n")
        return 2
    archive, dest = sys.argv[1], sys.argv[2]
    try:
        count = extract(archive, dest)
    except Exception as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    print("Extracted %d file(s) to %s" % (count, dest))
    return 0


sys.exit(main())
'''

#: Python-скрипт упаковки в zip или tar.gz.
#: Аргументы: ``<archive> <zip|tar.gz> <path>...``. Имена внутри архива —
#: basename исходных путей. Запись идёт во временный ``<archive>.ddtmp`` с
#: последующим ``os.replace``.
ARCHIVE_COMPRESS_SCRIPT = r'''
import os
import sys
import tarfile
import zipfile


def inner_name(src):
    cleaned = src.rstrip("/\\")
    base = os.path.basename(cleaned)
    if not base:
        raise ValueError("cannot determine archive name for: " + src)
    return base


def compress(archive, fmt, paths):
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        raise FileNotFoundError("not found: " + ", ".join(missing))
    parent = os.path.dirname(os.path.abspath(archive))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = archive + ".ddtmp"
    try:
        if fmt == "zip":
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                for src in paths:
                    src_abs = os.path.abspath(src)
                    base = inner_name(src_abs)
                    if os.path.isdir(src_abs):
                        zf.writestr(base + "/", b"")
                        for root, dirs, files in os.walk(src_abs):
                            rel = os.path.relpath(root, src_abs)
                            rel = "" if rel == "." else rel.replace(os.sep, "/") + "/"
                            dirs.sort()
                            for d in dirs:
                                zf.writestr(base + "/" + rel + d + "/", b"")
                            for f in sorted(files):
                                zf.write(os.path.join(root, f), base + "/" + rel + f)
                    else:
                        zf.write(src_abs, base)
        elif fmt == "tar.gz":
            with tarfile.open(tmp, "w:gz") as tf:
                for src in paths:
                    src_abs = os.path.abspath(src)
                    base = inner_name(src_abs)
                    tf.add(src_abs, arcname=base, recursive=True)
        else:
            raise ValueError("unsupported archive format: " + str(fmt))
        os.replace(tmp, archive)
    except Exception:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    return len(paths)


def main():
    if len(sys.argv) < 4:
        sys.stderr.write("usage: compress <archive> <zip|tar.gz> <path>...\n")
        return 2
    archive, fmt = sys.argv[1], sys.argv[2]
    try:
        count = compress(archive, fmt, sys.argv[3:])
    except Exception as exc:
        sys.stderr.write(str(exc) + "\n")
        return 1
    print("Compressed %d path(s) to %s" % (count, archive))
    return 0


sys.exit(main())
'''


def build_python_command(script: str, args: Iterable[str] = ()) -> str:
    """Собрать команду запуска python-скрипта на Deck: base64 → ``python3 -``.

    ``echo <base64> | base64 -d | python3 - <args>`` — не зависит от кавычек в
    тексте скрипта; аргументы экранируются ``shlex.quote``.
    """
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    arg_str = " ".join(shlex.quote(str(arg)) for arg in args)
    command = f"echo {shlex.quote(encoded)} | base64 -d | python3 -"
    if arg_str:
        command += " " + arg_str
    return command


def _run_python(
    ssh: DeckSSH, script: str, args: Iterable[str] = (), timeout: float = _PYTHON_TIMEOUT
) -> CommandResult:
    """Выполнить python-скрипт на Deck (см. :func:`build_python_command`)."""
    return ssh.exec(build_python_command(script, args), timeout=timeout)


def extract_remote(
    ssh: DeckSSH, archive_path: str, dest_dir: Optional[str] = None
) -> CommandResult:
    """Распаковать архив на Deck (zip, tar, tar.gz/tgz, tar.bz2, tar.xz).

    Распаковка выполняется удалённым ``python3`` (zipfile/tarfile) с проверкой
    всех итоговых путей на выход за пределы ``dest_dir`` (защита от path
    traversal и опасных ссылок). Ошибки не выбрасываются исключением, а
    возвращаются как ``CommandResult`` с ``exit_code != 0`` и понятным
    текстом в ``stderr``.

    Args:
        ssh: подключённый клиент Deck.
        archive_path: путь к архиву на Deck.
        dest_dir: каталог назначения; по умолчанию — каталог архива.
    """
    archive_abs = _abs_remote(ssh, archive_path)
    if dest_dir is None or not str(dest_dir).strip():
        dest_abs = posixpath.dirname(archive_abs) or "/"
    else:
        dest_abs = _abs_remote(ssh, dest_dir)
    return _run_python(ssh, ARCHIVE_EXTRACT_SCRIPT, [archive_abs, dest_abs])


def compress_remote(
    ssh: DeckSSH, archive_path: str, remote_paths: list[str], fmt: str = "zip"
) -> CommandResult:
    """Упаковать файлы/каталоги Deck в ``zip`` или ``tar.gz`` через ``python3``.

    Имена внутри архива — basename исходных путей. Архив пишется во временный
    файл ``<archive>.ddtmp`` и атомарно переименовывается; при ошибке
    возвращается ``CommandResult`` с ``exit_code != 0`` и текстом в ``stderr``.

    Raises:
        DeckSSHError: неподдерживаемый формат или пустой список путей
            (до выполнения команды).
    """
    fmt_norm = str(fmt or "").strip().lower()
    if fmt_norm not in ("zip", "tar.gz"):
        raise DeckSSHError(
            f"Неподдерживаемый формат архива: {fmt!r} (допустимо: zip, tar.gz)"
        )
    paths = [os.fspath(p) for p in (remote_paths or []) if os.fspath(p).strip()]
    if not paths:
        raise DeckSSHError("Не выбраны файлы для архивации")
    archive_abs = _abs_remote(ssh, archive_path)
    abs_paths = [_abs_remote(ssh, p) for p in paths]
    return _run_python(ssh, ARCHIVE_COMPRESS_SCRIPT, [archive_abs, fmt_norm, *abs_paths])


# ---------------------------------------------------------------------------
# Чтение/запись текста через SFTP
# ---------------------------------------------------------------------------

def read_remote_text(ssh: DeckSSH, remote_path: str, max_bytes: int = 2_000_000) -> str:
    """Прочитать текстовый файл с Deck через SFTP (не более ``max_bytes`` байт).

    Данные декодируются как UTF-8 с заменой некорректных последовательностей
    (``errors="replace"``). Файл не загружается в память целиком сверх лимита.

    Raises:
        DeckSSHError / DeckConnectionError: файл не найден/недоступен и т.п.
    """
    sftp = ssh._get_sftp()  # noqa: SLF001 - внутренний помощник пакета core
    absolute = _abs_remote(ssh, remote_path)
    try:
        limit = max(0, int(max_bytes))
    except (TypeError, ValueError):
        limit = 2_000_000
    remote_f = None
    try:
        remote_f = sftp.open(absolute, "rb")
        chunks: list[bytes] = []
        remaining = limit
        while remaining > 0:
            chunk = remote_f.read(min(remaining, _REMOTE_READ_CHUNK))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")
    except DeckSSHError:
        raise
    except Exception as exc:
        raise ssh._wrap_error(f"Не удалось прочитать файл «{absolute}»", exc) from exc  # noqa: SLF001
    finally:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass


def write_remote_text(ssh: DeckSSH, remote_path: str, text: str) -> None:
    """Записать текст в файл на Deck через SFTP атомарно.

    Текст (UTF-8) пишется во временный файл ``<path>.ddtmp`` в том же каталоге,
    затем переименовывается в целевой путь (``sftp.rename``). При ошибке
    временный файл удаляется.

    Raises:
        DeckSSHError / DeckConnectionError: ошибка записи/переименования.
    """
    sftp = ssh._get_sftp()  # noqa: SLF001
    absolute = _abs_remote(ssh, remote_path)
    tmp_path = absolute + ".ddtmp"
    payload = str(text).encode("utf-8")
    remote_f = None
    try:
        remote_f = sftp.open(tmp_path, "wb")
        remote_f.write(payload)
        remote_f.close()
        remote_f = None
        sftp.rename(tmp_path, absolute)
    except DeckSSHError:
        raise
    except Exception as exc:
        if remote_f is not None:
            try:
                remote_f.close()
            except Exception:
                pass
        try:
            sftp.remove(tmp_path)
        except Exception:
            pass
        raise ssh._wrap_error(f"Не удалось записать файл «{absolute}»", exc) from exc  # noqa: SLF001
