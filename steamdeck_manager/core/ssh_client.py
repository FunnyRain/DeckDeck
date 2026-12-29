"""SSH/SFTP-клиент для управления Steam Deck.

Модуль инкапсулирует Paramiko и предоставляет класс :class:`DeckSSH`:
подключение по паролю или ключу, выполнение команд, работу с файлами
(листинг, создание/удаление/переименование каталогов, потоковую загрузку и
скачивание с докачкой, прогрессом и отменой).

Все публичные методы при сетевых/файловых ошибках выбрасывают
:class:`DeckSSHError` (или его подклассы) с понятным текстом сообщения.
"""

from __future__ import annotations

import errno
import os
import posixpath
import shlex
import socket
import stat
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

import paramiko

__all__ = [
    "DeckSSHError",
    "DeckConnectionError",
    "TransferCancelled",
    "CommandResult",
    "RemoteEntry",
    "ProgressCallback",
    "DeckSSH",
]


# ---------------------------------------------------------------------------
# Константы
# ---------------------------------------------------------------------------

#: Размер чанка при передаче файлов (512 КиБ).
TRANSFER_CHUNK_SIZE = 512 * 1024
#: Минимальный интервал между вызовами ``progress()`` в секундах (~5 раз/с).
PROGRESS_INTERVAL = 0.2
#: Размер порции при чтении stdout/stderr команды.
_EXEC_READ_SIZE = 32768


# ---------------------------------------------------------------------------
# Исключения
# ---------------------------------------------------------------------------

class DeckSSHError(Exception):
    """Базовая ошибка при работе с Steam Deck по SSH/SFTP."""


class DeckConnectionError(DeckSSHError):
    """Ошибка подключения к Steam Deck или потери соединения."""


class TransferCancelled(DeckSSHError):
    """Передача файла отменена пользователем (установлен ``cancel_event``)."""


# ---------------------------------------------------------------------------
# Модели данных
# ---------------------------------------------------------------------------

@dataclass
class CommandResult:
    """Результат выполнения команды на Deck."""

    command: str
    stdout: str
    stderr: str
    exit_code: int

    @property
    def ok(self) -> bool:
        """``True``, если команда завершилась с кодом возврата 0."""
        return self.exit_code == 0


@dataclass
class RemoteEntry:
    """Элемент каталога на Deck (файл, каталог или символическая ссылка)."""

    name: str
    path: str          # полный POSIX-путь на Deck
    is_dir: bool
    is_link: bool
    size: int          # 0 для каталогов и символических ссылок
    mtime: float       # unix time (0 если неизвестно)
    mode: int = 0


#: Колбэк прогресса: ``(transferred, total|None, bytes_per_sec)``.
#: ``transferred`` — сколько байт файла уже передано (с учётом докачки),
#: ``total`` — полный размер файла, ``bytes_per_sec`` — сглаженная скорость.
ProgressCallback = Callable[[int, Optional[int], float], None]


# ---------------------------------------------------------------------------
# Вспомогательные элементы
# ---------------------------------------------------------------------------

def _is_not_found(exc: BaseException) -> bool:
    """Проверяет, что исключение означает «файл/путь не найден» (ENOENT)."""
    return isinstance(exc, FileNotFoundError) or getattr(exc, "errno", None) == errno.ENOENT


def _normalize_remote_path(path: str) -> str:
    """Нормализует POSIX-путь на Deck; пустой путь — ошибка."""
    if not path:
        raise DeckSSHError("Путь не указан")
    return posixpath.normpath(path)


class _ProgressTracker:
    """Ограничитель частоты вызовов прогресса и сглаживание скорости.

    Колбэк вызывается не чаще одного раза в ``interval`` секунд (и принудительно
    в конце передачи). Скорость сглаживается экспоненциальным средним.
    """

    def __init__(
        self,
        callback: Optional[ProgressCallback],
        total: int,
        interval: float = PROGRESS_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._callback = callback
        self._total = total
        self._interval = interval
        self._clock = clock
        self._session_start = clock()
        self._last_emit_time: Optional[float] = None
        self._last_emit_bytes = 0
        self._speed = 0.0

    def emit(self, transferred: int, force: bool = False) -> None:
        """Сообщить о прогрессе (с учётом троттлинга)."""
        callback = self._callback
        if callback is None:
            return
        now = self._clock()
        if (
            not force
            and self._last_emit_time is not None
            and (now - self._last_emit_time) < self._interval
        ):
            return

        if self._last_emit_time is None:
            elapsed = now - self._session_start
            self._speed = (transferred / elapsed) if (elapsed > 0 and transferred > 0) else 0.0
        else:
            dt = now - self._last_emit_time
            delta = transferred - self._last_emit_bytes
            if dt > 0 and delta >= 0:
                instant = delta / dt
                if self._speed <= 0:
                    self._speed = instant
                else:
                    self._speed = self._speed * 0.7 + instant * 0.3
            # Если dt <= 0 (например, принудительный вызов сразу после
            # предыдущего) — оставляем прежнюю сглаженную оценку.

        self._last_emit_time = now
        self._last_emit_bytes = transferred
        try:
            callback(int(transferred), self._total, float(max(self._speed, 0.0)))
        except Exception:
            # Ошибка в пользовательском колбэке не должна ломать передачу.
            pass


# ---------------------------------------------------------------------------
# Основной класс
# ---------------------------------------------------------------------------

class DeckSSH:
    """SSH/SFTP-клиент Steam Deck (обёртка над Paramiko)."""

    def __init__(
        self,
        host: str,
        port: int = 22,
        username: str = "deck",
        password: Optional[str] = None,
        key_filename: Optional[str] = None,
        timeout: float = 15.0,
        keepalive: int = 15,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.key_filename = key_filename
        self.timeout = timeout
        self.keepalive = keepalive

        self._client: Optional[paramiko.SSHClient] = None
        self._sftp: Optional[paramiko.SFTPClient] = None
        self._home_dir: Optional[str] = None
        self._sftp_lock = threading.RLock()

    # -- состояние ---------------------------------------------------------

    @property
    def connected(self) -> bool:
        """``True``, если SSH-транспорт установлен и активен."""
        client = self._client
        if client is None:
            return False
        try:
            transport = client.get_transport()
            return bool(transport is not None and transport.is_active())
        except Exception:
            return False

    # -- подключение -------------------------------------------------------

    def connect(self) -> None:
        """Установить SSH-соединение с Deck.

        Raises:
            DeckConnectionError: при любой ошибке подключения/аутентификации.
        """
        if self.connected:
            return
        # Подчистим возможные «остатки» предыдущего соединения.
        self.disconnect()

        host = (self.host or "").strip()
        if not host:
            raise DeckConnectionError("Не указан адрес (хост) Steam Deck.")
        try:
            port = int(self.port)
        except (TypeError, ValueError):
            raise DeckConnectionError(f"Некорректный порт SSH: {self.port!r}") from None
        if not 1 <= port <= 65535:
            raise DeckConnectionError(f"Порт SSH вне допустимого диапазона: {port}")
        if not self.username:
            raise DeckConnectionError("Не указано имя пользователя SSH.")

        kwargs: dict = {
            "hostname": host,
            "port": port,
            "username": self.username,
            "timeout": self.timeout,
            "banner_timeout": self.timeout,
            "auth_timeout": self.timeout,
        }
        if self.key_filename:
            key_path = os.path.expanduser(self.key_filename)
            if not os.path.isfile(key_path):
                raise DeckConnectionError(f"Файл SSH-ключа не найден: {key_path}")
            kwargs["key_filename"] = key_path
        if self.password is not None:
            kwargs["password"] = self.password
        if not self.key_filename:
            # Если задан только пароль — не перебираем локальные ключи и агента.
            # Если не задано ничего — разрешаем стандартный поиск ключей/агента.
            kwargs["look_for_keys"] = self.password is None
            kwargs["allow_agent"] = self.password is None

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        try:
            client.connect(**kwargs)
        except paramiko.AuthenticationException as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Ошибка аутентификации на {host}:{port} (пользователь «{self.username}»): "
                "неверный пароль, имя пользователя или ключ."
            ) from exc
        except paramiko.BadHostKeyException as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Ключ хоста {host}:{port} не совпадает с сохранённым: {exc}"
            ) from exc
        except paramiko.PasswordRequiredException as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                "SSH-ключ защищён парольной фразой. Укажите незашифрованный ключ "
                "или используйте авторизацию по паролю."
            ) from exc
        except (socket.timeout, TimeoutError) as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Превышено время ожидания подключения к {host}:{port} ({self.timeout:g} с). "
                "Проверьте, что Steam Deck включён, SSH разрешён "
                "(sudo systemctl enable --now sshd) и устройство доступно по сети."
            ) from exc
        except socket.gaierror as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Не удалось найти хост «{host}». Проверьте имя или IP-адрес Steam Deck."
            ) from exc
        except paramiko.ssh_exception.NoValidConnectionsError as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Не удалось подключиться к {host}:{port}: соединение отклонено или хост недоступен. "
                "Убедитесь, что Steam Deck включён и SSH-сервер запущен."
            ) from exc
        except paramiko.SSHException as exc:
            self._close_quietly(client)
            raise DeckConnectionError(f"Ошибка SSH-подключения к {host}:{port}: {exc}") from exc
        except ConnectionRefusedError as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Соединение с {host}:{port} отклонено. Возможно, SSH-сервер на Deck не запущен."
            ) from exc
        except OSError as exc:
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Сетевая ошибка при подключении к {host}:{port}: {exc}"
            ) from exc
        except Exception as exc:  # pragma: no cover - защита от неожиданностей
            self._close_quietly(client)
            raise DeckConnectionError(f"Не удалось подключиться к {host}:{port}: {exc}") from exc

        transport = client.get_transport()
        if transport is None or not transport.is_active():
            self._close_quietly(client)
            raise DeckConnectionError(
                f"Не удалось установить SSH-сеанс с {host}:{port}: сервер закрыл соединение."
            )
        try:
            keepalive = int(self.keepalive or 0)
            if keepalive > 0:
                transport.set_keepalive(keepalive)
        except Exception:
            pass

        self._client = client
        self._sftp = None
        self._home_dir = None

    def disconnect(self) -> None:
        """Безопасно закрыть SFTP- и SSH-соединение (никогда не выбрасывает)."""
        sftp, self._sftp = self._sftp, None
        client, self._client = self._client, None
        self._home_dir = None
        if sftp is not None:
            try:
                sftp.close()
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    # -- внутренние помощники ---------------------------------------------

    @staticmethod
    def _close_quietly(obj: object) -> None:
        try:
            obj.close()  # type: ignore[attr-defined]
        except Exception:
            pass

    def _close_remote_file(self, remote_f: object) -> None:
        """Закрыть удалённый файл, не давая ошибке закрытия замаскировать итог."""
        for _ in range(2):
            try:
                remote_f.close()  # type: ignore[attr-defined]
                return
            except Exception:
                continue

    def _wrap_error(self, action: str, exc: BaseException) -> DeckSSHError:
        """Преобразовать исключение в DeckSSHError/DeckConnectionError."""
        if isinstance(exc, DeckSSHError):
            return exc
        connection_lost = isinstance(exc, (paramiko.SSHException, EOFError)) or not self.connected
        if connection_lost:
            return DeckConnectionError(
                f"{action}: соединение с {self.host}:{self.port} потеряно или прервано ({exc})"
            )
        return DeckSSHError(f"{action}: {exc}")

    def _require_client(self) -> paramiko.SSHClient:
        """Вернуть активный SSH-клиент или выбросить DeckConnectionError."""
        client = self._client
        if client is None:
            raise DeckConnectionError(
                "Нет подключения к Steam Deck. Сначала выполните подключение."
            )
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise DeckConnectionError(
                f"Соединение с {self.host}:{self.port} потеряно. Переподключитесь к Steam Deck."
            )
        return client

    def _get_sftp(self) -> paramiko.SFTPClient:
        """Лениво открыть (или переоткрыть) SFTP-канал."""
        with self._sftp_lock:
            client = self._require_client()
            sftp = self._sftp
            if sftp is not None:
                try:
                    channel = sftp.get_channel()
                    if channel is not None and not channel.closed:
                        return sftp
                except Exception:
                    pass
                try:
                    sftp.close()
                except Exception:
                    pass
                self._sftp = None
            try:
                sftp = client.open_sftp()
            except Exception as exc:
                raise self._wrap_error("Не удалось открыть SFTP-подсистему", exc) from exc
            self._sftp = sftp
            return sftp

    def _stat_optional(self, sftp: paramiko.SFTPClient, path: str) -> Optional[object]:
        """``sftp.stat(path)`` или ``None``, если путь не существует."""
        try:
            return sftp.stat(path)
        except Exception as exc:
            if _is_not_found(exc):
                return None
            raise self._wrap_error(f"Не удалось получить информацию о «{path}»", exc) from exc

    @staticmethod
    def _emit_final(
        callback: Optional[ProgressCallback], transferred: int, total: int
    ) -> None:
        """Разовый вызов прогресса (например, файл уже полностью передан)."""
        if callback is None:
            return
        try:
            callback(int(transferred), int(total), 0.0)
        except Exception:
            pass

    # -- выполнение команд -------------------------------------------------

    @staticmethod
    def _drain_channel(
        chan: paramiko.Channel, out_chunks: list[bytes], err_chunks: list[bytes]
    ) -> None:
        """Вычитать все доступные в данный момент данные из stdout/stderr канала."""
        while chan.recv_ready():
            data = chan.recv(_EXEC_READ_SIZE)
            if not data:
                break
            out_chunks.append(data)
        while chan.recv_stderr_ready():
            data = chan.recv_stderr(_EXEC_READ_SIZE)
            if not data:
                break
            err_chunks.append(data)

    def exec(
        self,
        command: str,
        timeout: Optional[float] = None,
        stdin_text: Optional[str] = None,
    ) -> CommandResult:
        """Выполнить команду на Deck и вернуть полный результат.

        stdout и stderr читаются параллельно (через один канал), поэтому
        большой вывод не приводит к взаимной блокировке. Кодировка — UTF-8
        с заменой некорректных последовательностей.

        Args:
            command: shell-команда (интерпретируется удалённым shell).
            timeout: максимальное время ожидания в секундах (``None`` — без предела).
            stdin_text: если задан — текст записывается в stdin команды (UTF-8),
                после чего поток ввода закрывается (удобно для ``sudo -S``).
                При ``None`` stdin не трогаем (поведение как раньше).

        Raises:
            DeckConnectionError: нет соединения или оно потеряно.
            DeckSSHError: таймаут или иная ошибка выполнения.
        """
        client = self._require_client()
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise DeckConnectionError(
                f"Соединение с {self.host}:{self.port} потеряно. Переподключитесь к Steam Deck."
            )

        chan: Optional[paramiko.Channel] = None
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        try:
            chan = transport.open_session(timeout=timeout)
            if timeout is not None:
                chan.settimeout(timeout)
            chan.exec_command(command)

            if stdin_text is not None:
                # Передаём данные в stdin команды (например, пароль для sudo -S)
                # и закрываем поток ввода, чтобы команда получила EOF.
                try:
                    payload = stdin_text.encode("utf-8")
                    if payload:
                        chan.sendall(payload)
                except Exception:
                    # Команда могла завершиться, не дочитав stdin — не ошибка.
                    pass
                finally:
                    try:
                        chan.shutdown_write()
                    except Exception:
                        pass

            deadline = (time.monotonic() + timeout) if timeout is not None else None
            while True:
                self._drain_channel(chan, out_chunks, err_chunks)
                if chan.exit_status_ready() or chan.closed:
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError
                time.sleep(0.005)

            exit_code = chan.recv_exit_status()
            # Дочитываем данные, которые могли прийти вместе с кодом возврата.
            self._drain_channel(chan, out_chunks, err_chunks)

            stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
            stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
            return CommandResult(
                command=command,
                stdout=stdout,
                stderr=stderr,
                exit_code=int(exit_code),
            )
        except DeckSSHError:
            raise
        except (socket.timeout, TimeoutError) as exc:
            limit = f" ({timeout:g} с)" if timeout is not None else ""
            preview = command if len(command) <= 120 else command[:117] + "..."
            raise DeckSSHError(
                f"Превышено время ожидания выполнения команды{limit}: {preview}"
            ) from exc
        except (paramiko.SSHException, EOFError, OSError) as exc:
            preview = command if len(command) <= 120 else command[:117] + "..."
            raise self._wrap_error(f"Ошибка выполнения команды «{preview}»", exc) from exc
        finally:
            if chan is not None:
                try:
                    chan.close()
                except Exception:
                    pass

    def open_shell(
        self, term: str = "xterm-256color", width: int = 120, height: int = 32
    ) -> paramiko.Channel:
        """Открыть интерактивную PTY-сессию (shell) на Deck.

        Возвращает ``paramiko.Channel`` с запущенным удалённым shell. Таймаут
        на канал не устанавливается: чтение обычно выполняется в отдельном
        потоке через ``recv_ready()``/``recv()``, а ввод — через ``send()`` /
        ``sendall()``; размер меняется через ``channel.resize_pty(width, height)``.
        Канал нужно закрыть самостоятельно (``channel.close()``) или
        через :meth:`disconnect`.

        Args:
            term: значение переменной TERM для PTY.
            width: ширина PTY в символах.
            height: высота PTY в строках.

        Raises:
            DeckConnectionError: нет соединения или оно потеряно.
            DeckSSHError: не удалось открыть PTY/shell или некорректный размер.
        """
        client = self._require_client()
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise DeckConnectionError(
                f"Соединение с {self.host}:{self.port} потеряно. Переподключитесь к Steam Deck."
            )
        try:
            cols = int(width)
            rows = int(height)
        except (TypeError, ValueError):
            raise DeckSSHError(
                f"Некорректный размер PTY: {width!r}×{height!r}"
            ) from None
        try:
            channel = client.invoke_shell(
                term=term, width=max(1, cols), height=max(1, rows)
            )
        except Exception as exc:
            raise self._wrap_error(
                "Не удалось открыть интерактивную PTY-сессию на Deck", exc
            ) from exc
        return channel

    # -- домашний каталог --------------------------------------------------

    def home_dir(self) -> str:
        """Домашний каталог пользователя на Deck (POSIX-путь без завершающего «/»).

        Результат кэшируется до переподключения.
        """
        cached = self._home_dir
        if cached:
            return cached

        path = ""
        try:
            sftp = self._get_sftp()
            raw = sftp.normalize(".")
            if raw:
                path = posixpath.normpath(raw)
        except Exception:
            path = ""

        if not path or path == ".":
            # Резервный вариант — спросить у shell.
            result = self.exec('printf "%s" "$HOME"')
            raw = result.stdout.strip() if result.exit_code == 0 else ""
            if raw:
                path = posixpath.normpath(raw)

        if not path or path in (".", ".."):
            raise DeckSSHError("Не удалось определить домашний каталог на Steam Deck.")

        if len(path) > 1:
            path = path.rstrip("/") or "/"
        self._home_dir = path
        return path

    # -- работа с файлами (SFTP) -------------------------------------------

    def list_dir(self, path: str) -> list[RemoteEntry]:
        """Содержимое каталога на Deck.

        Каталоги идут первыми, затем файлы; внутри групп — сортировка по имени
        без учёта регистра (casefold). Скрытые элементы также показываются.

        Raises:
            DeckSSHError: каталог не найден/недоступен или нет соединения.
        """
        sftp = self._get_sftp()
        norm = _normalize_remote_path(os.fspath(path))
        try:
            attrs_list = sftp.listdir_attr(norm)
        except Exception as exc:
            raise self._wrap_error(f"Не удалось прочитать каталог «{norm}»", exc) from exc

        entries: list[RemoteEntry] = []
        for attr in attrs_list:
            name = attr.filename
            full_path = posixpath.join(norm, name)
            mode = int(attr.st_mode or 0)
            is_link = stat.S_ISLNK(mode) if mode else False
            mtime = float(attr.st_mtime or 0.0)

            if is_link:
                # Переходим по ссылке, чтобы понять, каталог ли это.
                try:
                    target = sftp.stat(full_path)
                    target_mode = int(target.st_mode or 0)
                    is_dir = stat.S_ISDIR(target_mode)
                    if target.st_mtime:
                        mtime = float(target.st_mtime)
                except Exception:
                    # Битая ссылка или нет доступа к цели.
                    is_dir = False
                size = 0  # для символических ссылок размер не показываем
            else:
                is_dir = stat.S_ISDIR(mode) if mode else False
                size = 0 if is_dir else max(int(attr.st_size or 0), 0)

            entries.append(
                RemoteEntry(
                    name=name,
                    path=full_path,
                    is_dir=is_dir,
                    is_link=is_link,
                    size=int(size),
                    mtime=mtime,
                    mode=mode,
                )
            )

        entries.sort(key=lambda e: (not e.is_dir, e.name.casefold()))
        return entries

    def mkdir(self, path: str, parents: bool = True) -> None:
        """Создать каталог на Deck.

        Args:
            path: POSIX-путь каталога.
            parents: если ``True``, создаются все недостающие родительские каталоги
                (аналогично ``mkdir -p``); если ``False`` — только последний сегмент.
        """
        sftp = self._get_sftp()
        norm = _normalize_remote_path(os.fspath(path))
        if norm in (".", "/"):
            return

        if not parents:
            try:
                sftp.mkdir(norm)
            except Exception as exc:
                if _is_not_found(exc):
                    raise DeckSSHError(
                        f"Не удалось создать каталог «{norm}»: родительский каталог не существует."
                    ) from exc
                raise self._wrap_error(f"Не удалось создать каталог «{norm}»", exc) from exc
            return

        current = "/" if norm.startswith("/") else ""
        for part in (p for p in norm.split("/") if p):
            current = posixpath.join(current, part) if current else part
            attrs = self._stat_optional(sftp, current)
            if attrs is not None:
                if not stat.S_ISDIR(int(getattr(attrs, "st_mode", 0) or 0)):
                    raise DeckSSHError(
                        f"Не удалось создать каталог «{norm}»: «{current}» существует и не является каталогом."
                    )
                continue
            try:
                sftp.mkdir(current)
            except Exception as exc:
                # Гонка: каталог мог появиться параллельно — проверим ещё раз.
                try:
                    check = sftp.stat(current)
                    if stat.S_ISDIR(int(check.st_mode or 0)):
                        continue
                except Exception:
                    pass
                raise self._wrap_error(f"Не удалось создать каталог «{current}»", exc) from exc

    def delete(self, path: str, recursive: bool = False) -> None:
        """Удалить файл, символическую ссылку или каталог на Deck.

        Файлы и ссылки удаляются через SFTP (``remove``), пустые каталоги —
        через ``rmdir``. Непустой каталог при ``recursive=True`` удаляется
        командой ``rm -rf --`` с безопасным экранированием пути.
        """
        sftp = self._get_sftp()
        norm = _normalize_remote_path(os.fspath(path))
        if norm in ("/", ".", ".."):
            raise DeckSSHError(f"Недопустимый путь для удаления: «{norm}»")

        try:
            attrs = sftp.lstat(norm)
        except Exception as exc:
            if _is_not_found(exc):
                raise DeckSSHError(f"Путь не найден: «{norm}»") from exc
            raise self._wrap_error(f"Не удалось получить информацию о «{norm}»", exc) from exc

        mode = int(attrs.st_mode or 0)
        if stat.S_ISDIR(mode):
            if recursive:
                result = self.exec(f"rm -rf -- {shlex.quote(norm)}")
                if result.exit_code != 0:
                    details = (result.stderr or result.stdout or "").strip()
                    suffix = f": {details}" if details else f" (код возврата {result.exit_code})"
                    raise DeckSSHError(f"Не удалось удалить каталог «{norm}»{suffix}")
            else:
                try:
                    sftp.rmdir(norm)
                except Exception as exc:
                    raise self._wrap_error(
                        f"Не удалось удалить каталог «{norm}» "
                        "(возможно, он не пуст — используйте рекурсивное удаление)",
                        exc,
                    ) from exc
        else:
            try:
                sftp.remove(norm)
            except Exception as exc:
                raise self._wrap_error(f"Не удалось удалить «{norm}»", exc) from exc

    def rename(self, old_path: str, new_path: str) -> None:
        """Переименовать (или переместить) файл/каталог на Deck."""
        sftp = self._get_sftp()
        old = _normalize_remote_path(os.fspath(old_path))
        new = _normalize_remote_path(os.fspath(new_path))
        try:
            sftp.rename(old, new)
        except Exception as exc:
            raise self._wrap_error(f"Не удалось переименовать «{old}» в «{new}»", exc) from exc

    def read_remote_bytes(self, remote_path: str, max_bytes: int = 20_000_000) -> bytes:
        """Прочитать файл с Deck через SFTP в память (не более ``max_bytes`` байт).

        Предназначен для небольших файлов (например, кадров экрана). Если файл
        больше лимита, читаются только первые ``max_bytes`` байт. Файл читается
        чанками, без загрузки «лишнего» объёма.

        Args:
            remote_path: POSIX-путь к файлу на Deck.
            max_bytes: максимальное число читаемых байт (по умолчанию 20 МБ).

        Raises:
            DeckConnectionError: нет соединения или оно потеряно.
            DeckSSHError: файл не найден/недоступен или иная ошибка SFTP.
        """
        sftp = self._get_sftp()
        path = _normalize_remote_path(os.fspath(remote_path))
        if not path.startswith("/"):
            # Относительный путь трактуем от домашнего каталога пользователя.
            path = posixpath.normpath(posixpath.join(self.home_dir(), path))
        try:
            limit = max(0, int(max_bytes))
        except (TypeError, ValueError):
            limit = 20_000_000
        remote_f = None
        try:
            remote_f = sftp.open(path, "rb")
            chunks: list[bytes] = []
            remaining = limit
            while remaining > 0:
                chunk = remote_f.read(min(remaining, TRANSFER_CHUNK_SIZE))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            return b"".join(chunks)
        except DeckSSHError:
            raise
        except Exception as exc:
            raise self._wrap_error(f"Не удалось прочитать файл «{path}»", exc) from exc
        finally:
            if remote_f is not None:
                self._close_remote_file(remote_f)

    # -- передача файлов ---------------------------------------------------

    def upload_file(
        self,
        local_path: str,
        remote_path: str,
        progress: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
        resume: bool = True,
    ) -> None:
        """Потоково загрузить локальный файл на Deck (SFTP, чанками по 512 КиБ).

        Недостающие родительские каталоги на Deck создаются автоматически.
        При ``resume=True`` уже загруженная часть файла (если удалённый файл
        меньше локального и больше нуля) не передаётся повторно; если размеры
        совпадают, файл считается загруженным; если удалённый файл больше —
        загрузка начинается с нуля. При ``resume=False`` файл всегда
        перезаписывается.

        Args:
            local_path: путь к локальному файлу.
            remote_path: путь на Deck (или существующий каталог / путь с «/» на конце —
                тогда файл кладётся внутрь него с тем же именем).
            progress: колбэк ``(transferred, total, speed)`` не чаще ~5 раз/сек.
            cancel_event: событие отмены; при установке выбрасывается TransferCancelled.
            resume: докачивать ли существующий файл.

        Raises:
            TransferCancelled: передача отменена пользователем.
            DeckConnectionError: нет соединения или оно потеряно.
            DeckSSHError: любая иная ошибка передачи.
        """
        local_path = os.fspath(local_path)
        remote_raw = os.fspath(remote_path)
        if not remote_raw:
            raise DeckSSHError("Не указан путь на Deck для загрузки.")
        if not local_path:
            raise DeckSSHError("Не указан локальный файл для загрузки.")
        if not os.path.isfile(local_path):
            raise DeckSSHError(f"Локальный файл не найден: «{local_path}»")
        try:
            local_size = os.path.getsize(local_path)
        except OSError as exc:
            raise DeckSSHError(
                f"Не удалось определить размер локального файла «{local_path}»: {exc}"
            ) from exc

        sftp = self._get_sftp()
        remote_path = _normalize_remote_path(remote_raw)

        # Если указан каталог (с «/» на конце или существующий) — кладём файл внутрь.
        if remote_raw.endswith("/"):
            remote_path = posixpath.join(remote_path, os.path.basename(local_path))
        else:
            existing_attrs = self._stat_optional(sftp, remote_path)
            if existing_attrs is not None and stat.S_ISDIR(
                int(getattr(existing_attrs, "st_mode", 0) or 0)
            ):
                remote_path = posixpath.join(remote_path, os.path.basename(local_path))

        parent = posixpath.dirname(remote_path)
        if parent:
            self.mkdir(parent, parents=True)

        existing = self._stat_optional(sftp, remote_path)
        if existing is not None and stat.S_ISDIR(int(getattr(existing, "st_mode", 0) or 0)):
            raise DeckSSHError(f"Удалённый путь является каталогом: «{remote_path}»")

        remote_size: Optional[int] = (
            max(int(getattr(existing, "st_size", 0) or 0), 0) if existing is not None else None
        )

        if resume and remote_size is not None and remote_size == local_size:
            # Файл уже полностью загружен.
            self._emit_final(progress, local_size, local_size)
            return

        if resume and remote_size is not None and 0 < remote_size < local_size:
            offset = remote_size
        else:
            offset = 0

        tracker = _ProgressTracker(progress, local_size)
        local_f = None
        remote_f = None
        try:
            try:
                local_f = open(local_path, "rb")
            except OSError as exc:
                raise DeckSSHError(
                    f"Не удалось открыть локальный файл «{local_path}»: {exc}"
                ) from exc

            try:
                if offset > 0:
                    # Докачка: открываем без усечения и продолжаем с offset.
                    remote_f = sftp.open(remote_path, "r+b")
                    remote_f.seek(offset)
                    local_f.seek(offset)
                else:
                    remote_f = sftp.open(remote_path, "wb")
            except Exception as exc:
                raise self._wrap_error(
                    f"Не удалось открыть файл на Deck «{remote_path}»", exc
                ) from exc

            transferred = offset
            tracker.emit(transferred)

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TransferCancelled(
                        f"Загрузка файла «{os.path.basename(local_path)}» отменена."
                    )
                chunk = local_f.read(TRANSFER_CHUNK_SIZE)
                if not chunk:
                    break
                try:
                    remote_f.write(chunk)
                except Exception as exc:
                    raise self._wrap_error(
                        f"Ошибка записи на Deck «{remote_path}»", exc
                    ) from exc
                transferred += len(chunk)
                tracker.emit(transferred)

            # Закрываем файлы до финального вызова прогресса, чтобы ошибки
            # закрытия не были потеряны.
            try:
                remote_f.close()
                remote_f = None
            except Exception as exc:
                raise self._wrap_error(
                    f"Ошибка завершения записи на Deck «{remote_path}»", exc
                ) from exc
            local_f.close()
            local_f = None

            tracker.emit(transferred, force=True)

            # По возможности сохраняем время изменения файла (не критично).
            try:
                st = os.stat(local_path)
                sftp.utime(remote_path, (st.st_atime, st.st_mtime))
            except Exception:
                pass
        except TransferCancelled:
            raise
        except DeckSSHError:
            raise
        except Exception as exc:
            raise self._wrap_error(
                f"Ошибка загрузки «{local_path}» → «{remote_path}»", exc
            ) from exc
        finally:
            if remote_f is not None:
                self._close_remote_file(remote_f)
            if local_f is not None:
                try:
                    local_f.close()
                except Exception:
                    pass

    def download_file(
        self,
        remote_path: str,
        local_path: str,
        progress: Optional[ProgressCallback] = None,
        cancel_event: Optional[threading.Event] = None,
        resume: bool = True,
    ) -> None:
        """Потоково скачать файл с Deck (SFTP, чанками по 512 КиБ).

        Локальные родительские каталоги создаются автоматически. При
        ``resume=True`` докачка идёт с размера уже существующего локального
        файла (если он меньше удалённого и больше нуля); при равенстве размеров
        файл считается скачанным; если локальный файл больше — он
        перезаписывается с нуля. При ``resume=False`` — всегда с нуля.

        Args:
            remote_path: путь к файлу на Deck.
            local_path: локальный путь (или существующий каталог / путь с разделителем
                на конце — тогда файл сохраняется внутрь него с тем же именем).
            progress: колбэк ``(transferred, total, speed)`` не чаще ~5 раз/сек.
            cancel_event: событие отмены; при установке выбрасывается TransferCancelled.
            resume: докачивать ли существующий локальный файл.

        Raises:
            TransferCancelled: передача отменена пользователем.
            DeckConnectionError: нет соединения или оно потеряно.
            DeckSSHError: любая иная ошибка передачи.
        """
        remote_raw = os.fspath(remote_path)
        local_path = os.fspath(local_path)
        if not remote_raw:
            raise DeckSSHError("Не указан путь на Deck для скачивания.")
        if not local_path:
            raise DeckSSHError("Не указан локальный путь для сохранения.")

        sftp = self._get_sftp()
        remote_path = _normalize_remote_path(remote_raw)

        attrs = self._stat_optional(sftp, remote_path)
        if attrs is None:
            raise DeckSSHError(f"Удалённый файл не найден: «{remote_path}»")
        if stat.S_ISDIR(int(getattr(attrs, "st_mode", 0) or 0)):
            raise DeckSSHError(f"Удалённый путь является каталогом: «{remote_path}»")
        remote_size = max(int(getattr(attrs, "st_size", 0) or 0), 0)

        # Если локальный путь — существующий каталог или оканчивается разделителем,
        # сохраняем файл внутрь него с именем удалённого файла.
        if os.path.isdir(local_path) or local_path.endswith(("/", "\\")):
            local_path = os.path.join(local_path, posixpath.basename(remote_path))
        local_path = os.path.abspath(local_path)

        parent_dir = os.path.dirname(local_path)
        try:
            if parent_dir:
                os.makedirs(parent_dir, exist_ok=True)
        except OSError as exc:
            raise DeckSSHError(
                f"Не удалось создать локальный каталог «{parent_dir}»: {exc}"
            ) from exc

        local_size: Optional[int] = None
        if os.path.isfile(local_path):
            try:
                local_size = os.path.getsize(local_path)
            except OSError as exc:
                raise DeckSSHError(
                    f"Не удалось определить размер локального файла «{local_path}»: {exc}"
                ) from exc
        elif os.path.exists(local_path) and not os.path.isdir(local_path):
            # Существует, но не обычный файл (например, устройство) — не трогаем.
            raise DeckSSHError(f"Локальный путь не является обычным файлом: «{local_path}»")

        if resume and local_size is not None and local_size == remote_size:
            # Файл уже полностью скачан.
            self._emit_final(progress, remote_size, remote_size)
            return

        if resume and local_size is not None and 0 < local_size < remote_size:
            offset = local_size
        else:
            offset = 0

        tracker = _ProgressTracker(progress, remote_size)
        remote_f = None
        local_f = None
        try:
            try:
                remote_f = sftp.open(remote_path, "rb")
            except Exception as exc:
                raise self._wrap_error(
                    f"Не удалось открыть файл на Deck «{remote_path}»", exc
                ) from exc

            try:
                if offset > 0:
                    # Докачка: продолжаем запись с offset, не усекая файл.
                    local_f = open(local_path, "r+b")
                    local_f.seek(offset)
                    remote_f.seek(offset)
                else:
                    local_f = open(local_path, "wb")
            except OSError as exc:
                raise DeckSSHError(
                    f"Не удалось открыть локальный файл «{local_path}»: {exc}"
                ) from exc
            except Exception as exc:
                raise self._wrap_error(
                    f"Не удалось перейти к позиции {offset} в «{remote_path}»", exc
                ) from exc

            transferred = offset
            tracker.emit(transferred)

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise TransferCancelled(
                        f"Скачивание файла «{posixpath.basename(remote_path)}» отменено."
                    )
                try:
                    chunk = remote_f.read(TRANSFER_CHUNK_SIZE)
                except Exception as exc:
                    raise self._wrap_error(
                        f"Ошибка чтения с Deck «{remote_path}»", exc
                    ) from exc
                if not chunk:
                    break
                try:
                    local_f.write(chunk)
                except OSError as exc:
                    raise DeckSSHError(
                        f"Ошибка записи в локальный файл «{local_path}»: {exc}"
                    ) from exc
                transferred += len(chunk)
                tracker.emit(transferred)

            try:
                local_f.flush()
                try:
                    os.fsync(local_f.fileno())
                except OSError:
                    pass
                local_f.close()
                local_f = None
            except OSError as exc:
                raise DeckSSHError(
                    f"Ошибка сохранения локального файла «{local_path}»: {exc}"
                ) from exc

            # Файл только читался — ошибка закрытия не критична, но закрыть
            # дескриптор нужно в любом случае.
            self._close_remote_file(remote_f)
            remote_f = None

            tracker.emit(transferred, force=True)

            # По возможности сохраняем время изменения файла (не критично).
            try:
                mtime = float(getattr(attrs, "st_mtime", 0) or 0)
                if mtime > 0:
                    os.utime(local_path, (time.time(), mtime))
            except Exception:
                pass
        except TransferCancelled:
            raise
        except DeckSSHError:
            raise
        except Exception as exc:
            raise self._wrap_error(
                f"Ошибка скачивания «{remote_path}» → «{local_path}»", exc
            ) from exc
        finally:
            if local_f is not None:
                try:
                    local_f.close()
                except Exception:
                    pass
            if remote_f is not None:
                self._close_remote_file(remote_f)
