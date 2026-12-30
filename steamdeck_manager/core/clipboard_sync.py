"""Общий буфер обмена ПК ↔ Steam Deck.

Локальная сторона (Windows) — ``tkinter`` (скрытый корневой окно, без показа
на экране); функции чтения/записи можно подменять в тестах.

Удалённая сторона (Deck) — одна SSH-команда с цепочкой запасных вариантов:

* Wayland: ``wl-copy`` / ``wl-paste`` (``WAYLAND_DISPLAY=wayland-0``, затем
  ``gamescope-0``) — рабочий стол KDE Plasma и игровой режим;
* X11: ``xclip -selection clipboard`` (с ``DISPLAY=:0`` и ``XAUTHORITY``);
* файл ``/tmp/deckdeck-clipboard.txt`` — всегда обновляется при отправке и
  читается как последний запасной вариант.

Текст передаётся в base64 (UTF-8), чтобы не зависеть от экранирования shell
и сохранять переводы строк. Размер ограничен :data:`MAX_CLIPBOARD_BYTES`
(100 КБ) в обе стороны.
"""

from __future__ import annotations

import base64
import binascii
import shlex
from dataclasses import dataclass
from typing import Callable, Optional

from .deck_ops import REMOTE_ENV_PREFIX
from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "MAX_CLIPBOARD_BYTES",
    "CLIPBOARD_FILE",
    "WAYLAND_DISPLAY",
    "ClipboardError",
    "ClipboardResult",
    "build_clipboard_env_prefix",
    "encode_clipboard_text",
    "decode_clipboard_text",
    "build_remote_copy_command",
    "build_remote_paste_command",
    "parse_copy_output",
    "parse_paste_output",
    "push_clipboard",
    "pull_clipboard",
    "get_local_clipboard",
    "set_local_clipboard",
    "push_local_clipboard_to_deck",
    "pull_deck_clipboard_to_local",
]

#: Максимальный размер буфера обмена в байтах UTF-8 (100 КБ).
MAX_CLIPBOARD_BYTES = 100 * 1024
#: Файл-резерв буфера обмена на Deck.
CLIPBOARD_FILE = "/tmp/deckdeck-clipboard.txt"
#: Основное имя Wayland-дисплея SteamOS (Desktop Mode).
WAYLAND_DISPLAY = "wayland-0"
#: Запасное имя Wayland-дисплея (Gaming Mode, gamescope).
GAMESCOPE_DISPLAY = "gamescope-0"

_COPY_SOURCE_MARKER = "@@CLIP_SET@@"
_PASTE_SOURCE_MARKER = "@@CLIP_SOURCE@@"
_PASTE_B64_MARKER = "@@CLIP_B64@@"
_CMD_TIMEOUT = 10.0


class ClipboardError(RuntimeError):
    """Ошибка локального буфера обмена (tkinter недоступен, нет дисплея и т.п.)."""


@dataclass
class ClipboardResult:
    """Результат чтения буфера обмена с Deck."""

    text: str = ""
    source: str = ""  # "wl-paste" | "xclip" | "file" | "none" | ""


# ---------------------------------------------------------------------------
# Кодирование/декодирование и проверка размера
# ---------------------------------------------------------------------------

def encode_clipboard_text(text: str, max_bytes: int = MAX_CLIPBOARD_BYTES) -> str:
    """UTF-8 текст → base64 (ASCII). Слишком большой текст → :class:`ValueError`."""
    raw = str(text if text is not None else "").encode("utf-8")
    limit = int(max_bytes)
    if limit >= 0 and len(raw) > limit:
        raise ValueError(
            f"Буфер обмена слишком большой: {len(raw)} байт (лимит {limit} байт)"
        )
    return base64.b64encode(raw).decode("ascii")


def decode_clipboard_text(b64: str, max_bytes: int = MAX_CLIPBOARD_BYTES) -> str:
    """base64 → UTF-8 текст. Превышение лимита или битый base64 → :class:`ValueError`."""
    payload = "".join(str(b64 or "").split())
    if not payload:
        return ""
    padding = "=" * (-len(payload) % 4)
    try:
        raw = base64.b64decode(payload + padding, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"Некорректные данные буфера обмена: {exc}") from exc
    limit = int(max_bytes)
    if limit >= 0 and len(raw) > limit:
        raise ValueError(
            f"Буфер обмена на Deck слишком большой: {len(raw)} байт (лимит {limit} байт)"
        )
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Команды для Deck
# ---------------------------------------------------------------------------

def build_clipboard_env_prefix() -> str:
    """Префикс окружения Deck для wl-clipboard/xclip из SSH-сессии."""
    return (
        f"{REMOTE_ENV_PREFIX}"
        f"export WAYLAND_DISPLAY={WAYLAND_DISPLAY}; "
        "export DISPLAY=:0; "
        'XAUTH="$(ls /run/user/1000/xauth_* 2>/dev/null | head -n 1)"; '
        'if [ -n "$XAUTH" ]; then export XAUTHORITY="$XAUTH"; fi; '
    )


def build_remote_copy_command(text: str, max_bytes: int = MAX_CLIPBOARD_BYTES) -> str:
    """Команда записи текста в буфер обмена Deck (wl-copy → xclip → файл).

    Текст кодируется в base64 и пишется в :data:`CLIPBOARD_FILE` (``umask 077``);
    затем тем же содержимым пытаются обновить системный буфер через ``wl-copy``
    или ``xclip``. В конце печатается ``@@CLIP_SET@@<источник>``.
    """
    b64 = encode_clipboard_text(text, max_bytes=max_bytes)
    q_file = shlex.quote(CLIPBOARD_FILE)
    return (
        "umask 077; "
        f"printf '%s' {shlex.quote(b64)} | base64 -d > {q_file} || exit 1; "
        f"{build_clipboard_env_prefix()}"
        "SRC=file; "
        "if command -v wl-copy >/dev/null 2>&1; then "
        f"if wl-copy < {q_file} 2>/dev/null; then SRC=wl-copy; "
        f"elif WAYLAND_DISPLAY={GAMESCOPE_DISPLAY} wl-copy < {q_file} 2>/dev/null; then SRC=wl-copy; fi; "
        "fi; "
        f"if [ \"$SRC\" = file ] && command -v xclip >/dev/null 2>&1; then "
        f"if xclip -selection clipboard -i {q_file} 2>/dev/null; then SRC=xclip; fi; "
        "fi; "
        f"printf '{_COPY_SOURCE_MARKER}%s\\n' \"$SRC\""
    )


def build_remote_paste_command() -> str:
    """Команда чтения буфера обмена Deck (wl-paste → xclip → файл).

    Содержимое сохраняется во временный файл (не теряя хвостовые переводы
    строк), кодируется в base64 и печатается с маркерами
    ``@@CLIP_SOURCE@@`` / ``@@CLIP_B64@@``.
    """
    q_file = shlex.quote(CLIPBOARD_FILE)
    return (
        f"{build_clipboard_env_prefix()}"
        "TMP=/tmp/deckdeck-clipboard-pull.$$; "
        "SRC=''; "
        "if command -v wl-paste >/dev/null 2>&1; then "
        'if wl-paste --no-newline > "$TMP" 2>/dev/null; then SRC=wl-paste; '
        f'elif WAYLAND_DISPLAY={GAMESCOPE_DISPLAY} wl-paste --no-newline > "$TMP" 2>/dev/null; then SRC=wl-paste; fi; '
        "fi; "
        "if [ -z \"$SRC\" ] && command -v xclip >/dev/null 2>&1; then "
        'if xclip -selection clipboard -o > "$TMP" 2>/dev/null; then SRC=xclip; fi; '
        "fi; "
        f"if [ -z \"$SRC\" ] && [ -f {q_file} ]; then "
        f'if cp {q_file} "$TMP" 2>/dev/null; then SRC=file; fi; '
        "fi; "
        "if [ -n \"$SRC\" ]; then "
        'B64="$(base64 < "$TMP" 2>/dev/null | tr -d \'\\n\')"; '
        'rm -f "$TMP"; '
        f"printf '{_PASTE_SOURCE_MARKER}%s\\n{_PASTE_B64_MARKER}%s\\n' \"$SRC\" \"$B64\"; "
        "else "
        'rm -f "$TMP"; '
        f"printf '{_PASTE_SOURCE_MARKER}none\\n{_PASTE_B64_MARKER}\\n'; "
        "fi"
    )


# ---------------------------------------------------------------------------
# Чистые парсеры вывода
# ---------------------------------------------------------------------------

def parse_copy_output(text: str) -> str:
    """Вытащить источник из вывода :func:`build_remote_copy_command` (``wl-copy``/``xclip``/``file``)."""
    raw = str(text or "").replace("\r", "\n")
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith(_COPY_SOURCE_MARKER):
            value = stripped[len(_COPY_SOURCE_MARKER):].strip()
            return value or "file"
    return ""


def parse_paste_output(
    text: str, max_bytes: int = MAX_CLIPBOARD_BYTES
) -> ClipboardResult:
    """Разобрать вывод :func:`build_remote_paste_command` в :class:`ClipboardResult`.

    Raises:
        ValueError: если размер буфера на Deck превышает ``max_bytes``.
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    source = ""
    b64_parts: list[str] = []
    in_b64 = False
    for line in raw.splitlines():
        if line.startswith(_PASTE_SOURCE_MARKER):
            source = line[len(_PASTE_SOURCE_MARKER):].strip()
            in_b64 = False
            continue
        if line.startswith(_PASTE_B64_MARKER):
            b64_parts.append(line[len(_PASTE_B64_MARKER):].strip())
            in_b64 = True
            continue
        if in_b64:
            # На случай, если base64 перенесён на несколько строк.
            b64_parts.append(line.strip())
    if not source and not b64_parts:
        return ClipboardResult()
    if source == "none":
        return ClipboardResult(text="", source="none")
    if not b64_parts:
        return ClipboardResult(text="", source=source)
    decoded = decode_clipboard_text("".join(b64_parts), max_bytes=max_bytes)
    return ClipboardResult(text=decoded, source=source or "file")


# ---------------------------------------------------------------------------
# Высокоуровневые операции с Deck
# ---------------------------------------------------------------------------

def push_clipboard(
    ssh: DeckSSH, text: str, max_bytes: int = MAX_CLIPBOARD_BYTES, timeout: float = _CMD_TIMEOUT
) -> str:
    """Отправить текст в буфер обмена Deck. Возвращает использованный способ.

    Returns:
        ``"wl-copy"``, ``"xclip"`` или ``"file"``.

    Raises:
        ValueError: текст слишком большой (проверяется до SSH-вызова).
        DeckSSHError: ошибка выполнения команды на Deck.
    """
    command = build_remote_copy_command(text, max_bytes=max_bytes)
    result = ssh.exec(command, timeout=timeout)
    if result.exit_code != 0:
        details = (result.stderr or result.stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось записать буфер обмена на Deck: {suffix}")
    return parse_copy_output(result.stdout or "") or "file"


def pull_clipboard(
    ssh: DeckSSH, max_bytes: int = MAX_CLIPBOARD_BYTES, timeout: float = _CMD_TIMEOUT
) -> ClipboardResult:
    """Прочитать буфер обмена с Deck.

    Raises:
        ValueError: содержимое больше ``max_bytes``.
        DeckSSHError: ошибка выполнения команды на Deck.
    """
    result = ssh.exec(build_remote_paste_command(), timeout=timeout)
    if result.exit_code != 0:
        details = (result.stderr or result.stdout or "").strip()
        suffix = details if details else f"код возврата {result.exit_code}"
        raise DeckSSHError(f"Не удалось прочитать буфер обмена с Deck: {suffix}")
    return parse_paste_output(result.stdout or "", max_bytes=max_bytes)


# ---------------------------------------------------------------------------
# Локальный буфер обмена (Windows) через tkinter
# ---------------------------------------------------------------------------

def get_local_clipboard() -> str:
    """Прочитать текстовый буфер обмена ПК (tkinter, скрытое окно).

    Пустой буфер → ``""``. Если tkinter/графическая сессия недоступны —
    :class:`ClipboardError`.
    """
    try:
        import tkinter as tk
    except Exception as exc:  # noqa: BLE001
        raise ClipboardError(f"tkinter недоступен: {exc}") from exc
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        try:
            return str(root.clipboard_get(selection="CLIPBOARD") or "")
        except tk.TclError:
            return ""
    except ClipboardError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ClipboardError(f"Не удалось прочитать буфер обмена ПК: {exc}") from exc
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass


def set_local_clipboard(text: str) -> None:
    """Записать текст в буфер обмена ПК (tkinter, скрытое окно)."""
    value = str(text if text is not None else "")
    try:
        import tkinter as tk
    except Exception as exc:  # noqa: BLE001
        raise ClipboardError(f"tkinter недоступен: {exc}") from exc
    root = None
    try:
        root = tk.Tk()
        root.withdraw()
        root.clipboard_clear()
        root.clipboard_append(value)
        root.update()
    except Exception as exc:  # noqa: BLE001
        raise ClipboardError(f"Не удалось записать буфер обмена ПК: {exc}") from exc
    finally:
        if root is not None:
            try:
                root.destroy()
            except Exception:  # noqa: BLE001
                pass


def push_local_clipboard_to_deck(
    ssh: DeckSSH,
    get_local: Optional[Callable[[], str]] = None,
    max_bytes: int = MAX_CLIPBOARD_BYTES,
) -> str:
    """Взять текст из буфера ПК и отправить его на Deck.

    ``get_local`` позволяет подменить чтение локального буфера (для тестов/UI).
    """
    getter = get_local or get_local_clipboard
    text = getter()
    if not text:
        raise ClipboardError("Буфер обмена на ПК пуст")
    return push_clipboard(ssh, text, max_bytes=max_bytes)


def pull_deck_clipboard_to_local(
    ssh: DeckSSH,
    set_local: Optional[Callable[[str], None]] = None,
    max_bytes: int = MAX_CLIPBOARD_BYTES,
) -> ClipboardResult:
    """Прочитать буфер обмена Deck и записать его в буфер ПК.

    ``set_local`` позволяет подменить запись локального буфера (для тестов/UI).
    """
    setter = set_local or set_local_clipboard
    result = pull_clipboard(ssh, max_bytes=max_bytes)
    # Если на Deck нет ни одного источника буфера (source=none), не затираем
    # локальный буфер ПК пустым значением.
    if result.source not in ("", "none"):
        setter(result.text)
    return result
