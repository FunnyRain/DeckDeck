"""Живой захват экрана Steam Deck (Gaming Mode и Desktop Mode).

* :class:`ScreenStreamer` делает кадр одним SSH-вызовом (``gamescopectl screenshot``
  в игровом режиме или ``spectacle`` в рабочем столе — см.
  :func:`steamdeck_manager.core.deck_ops.build_screenshot_command`), читает
  временный файл ``/tmp/deckdeck_screen.png`` через SFTP и проверяет сигнатуру
  PNG/JPEG.

Временный файл на Deck каждый раз перезаписывается (в ``~/Pictures`` мусор не
копится).
"""

from __future__ import annotations

import os

from .deck_ops import REMOTE_ENV_PREFIX, build_screenshot_command
from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "SCREEN_TMP_PATH",
    "PNG_SIGNATURE",
    "JPEG_SIGNATURE",
    "ScreenStreamer",
    "is_image_data",
    "build_mode_command",
]

#: Временный файл кадра на Deck (перезаписывается при каждом capture).
SCREEN_TMP_PATH = "/tmp/deckdeck_screen.png"
#: Сигнатура PNG (8 байт).
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
#: Сигнатура JPEG (SOI + начало маркера).
JPEG_SIGNATURE = b"\xff\xd8\xff"
#: Таймаут SSH-команды захвата (spectacle ограничен внутри команды 20 с).
_CAPTURE_TIMEOUT = 30.0
#: Таймаут лёгкой команды определения режима.
_MODE_TIMEOUT = 10.0


def is_image_data(data: bytes) -> bool:
    """``True``, если данные начинаются с сигнатуры PNG или JPEG."""
    if not isinstance(data, (bytes, bytearray)):
        return False
    raw = bytes(data)
    return raw.startswith(PNG_SIGNATURE) or raw.startswith(JPEG_SIGNATURE)


def build_mode_command() -> str:
    """Shell-команда определения режима: печатает ``gaming`` или ``desktop``.

    Игровой режим определяется по активному ``gamescope-session.service``
    (пользовательский systemd) либо по процессам ``gamescope-wl`` / ``gamescope``
    (в Gaming Mode процесс gamescope называется ``gamescope-wl``). Если ничего
    из этого нет — рабочий стол (``desktop``).
    """
    return (
        f"{REMOTE_ENV_PREFIX}"
        "if systemctl --user is-active --quiet gamescope-session.service 2>/dev/null "
        "|| pgrep -x gamescope-wl >/dev/null 2>&1 "
        "|| pgrep -x gamescope >/dev/null 2>&1; then "
        "printf 'gaming'; "
        "else "
        "printf 'desktop'; "
        "fi"
    )


class ScreenStreamer:
    """Захват кадров экрана Deck для живого просмотра."""

    def __init__(self, ssh: DeckSSH, remote_path: str = SCREEN_TMP_PATH) -> None:
        self.ssh = ssh
        self.remote_path = remote_path or SCREEN_TMP_PATH

    def mode(self) -> str:
        """Режим Deck: ``"gaming"`` или ``"desktop"``; при ошибке — ``"unknown"``.

        Выполняет один лёгкий SSH-вызов (systemctl --user / pgrep). Исключения
        не выбрасываются: любая ошибка связи или ненулевой код возврата дают
        ``"unknown"``.
        """
        try:
            result = self.ssh.exec(build_mode_command(), timeout=_MODE_TIMEOUT)
        except DeckSSHError:
            return "unknown"
        if result.exit_code != 0:
            return "unknown"
        output = (result.stdout or "").strip().lower()
        if "gaming" in output:
            return "gaming"
        if "desktop" in output or not output:
            # Успешное выполнение без признаков gaming = рабочий стол.
            return "desktop"
        return "unknown"

    def capture(self) -> bytes:
        """Сделать кадр экрана Deck и вернуть его байты (PNG или JPEG).

        1. Запускает :func:`build_screenshot_command` для ``self.remote_path``
           (Gaming Mode — ``gamescopectl screenshot``, Desktop — ``spectacle``).
        2. При ненулевом коде возврата выбрасывает :class:`DeckSSHError` с
           текстом stderr/stdout.
        3. Читает файл через SFTP (:meth:`DeckSSH.read_remote_bytes`) и проверяет
           сигнатуру PNG/JPEG.

        Raises:
            DeckSSHError: команда захвата не удалась, файл не прочитан или
                получен не PNG/JPEG.
        """
        command = build_screenshot_command(self.remote_path)
        result = self.ssh.exec(command, timeout=_CAPTURE_TIMEOUT)
        if result.exit_code != 0:
            details = (result.stderr or result.stdout or "").strip()
            suffix = details if details else f"код возврата {result.exit_code}"
            raise DeckSSHError(f"Не удалось захватить экран Deck: {suffix}")

        data = self.ssh.read_remote_bytes(self.remote_path)
        if not is_image_data(data):
            raise DeckSSHError(
                "Не удалось захватить экран Deck: получен не PNG/JPEG"
            )
        return data

    def capture_to(self, local_path: str) -> str:
        """Сделать кадр и сохранить его в ``local_path`` (родительские каталоги создаются).

        Returns:
            Переданный локальный путь ``local_path``.

        Raises:
            DeckSSHError: ошибка захвата или записи локального файла.
        """
        data = self.capture()
        path = os.fspath(local_path)
        parent = os.path.dirname(os.path.abspath(path))
        try:
            if parent:
                os.makedirs(parent, exist_ok=True)
        except OSError as exc:
            raise DeckSSHError(
                f"Не удалось создать локальный каталог «{parent}»: {exc}"
            ) from exc
        try:
            with open(path, "wb") as fh:
                fh.write(data)
        except OSError as exc:
            raise DeckSSHError(f"Не удалось сохранить кадр в «{path}»: {exc}") from exc
        return path
