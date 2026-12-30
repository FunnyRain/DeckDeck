"""Чистая логика мастера первого запуска DeckDeck (без Qt и без сети).

Валидация полей подключения, нормализация, сводка для последнего шага и
сокращение текста ошибок. Используется в ``gui/wizard_dialog.py`` и тестах.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ONBOARDING_SETTING_KEY",
    "validate_connection_fields",
    "normalize_connection",
    "format_connection_summary",
    "shorten_error",
]

ONBOARDING_SETTING_KEY = "onboarding_done"

ERR_HOST_EMPTY = "Укажите хост (имя или IP-адрес Steam Deck)."
ERR_HOST_SPACES = "Хост не должен содержать пробелы."
ERR_PORT = "Некорректный порт: введите целое число от 1 до 65535."
ERR_USER_SPACES = "Имя пользователя не должно содержать пробелы."


def validate_connection_fields(host: Any, port: Any, username: Any = "deck") -> tuple[bool, str]:
    """Проверить поля подключения. Возвращает ``(ok, текст_ошибки)``."""
    host_text = str(host or "").strip()
    if not host_text:
        return False, ERR_HOST_EMPTY
    if any(ch.isspace() for ch in host_text):
        return False, ERR_HOST_SPACES
    port_text = str(port if port is not None else "").strip()
    if not port_text:
        return False, ERR_PORT
    try:
        port_num = int(port_text)
    except (TypeError, ValueError):
        return False, ERR_PORT
    if not 1 <= port_num <= 65535:
        return False, ERR_PORT
    user_text = str(username or "").strip()
    if any(ch.isspace() for ch in user_text):
        return False, ERR_USER_SPACES
    return True, ""


def normalize_connection(
    host: Any,
    port: Any,
    username: Any = "deck",
    password: Any = "",
    save_password: Any = False,
    connect_now: Any = False,
) -> dict[str, Any]:
    """Проверить и нормализовать параметры подключения из мастера.

    Raises:
        ValueError: с понятным пользователю текстом ошибки.
    """
    ok, error = validate_connection_fields(host, port, username)
    if not ok:
        raise ValueError(error)
    user = str(username or "").strip() or "deck"
    return {
        "host": str(host).strip(),
        "port": int(str(port).strip()),
        "username": user,
        "password": str(password or ""),
        "save_password": bool(save_password),
        "connect_now": bool(connect_now),
    }


def format_connection_summary(data: dict[str, Any], verified: bool = False) -> str:
    """Многострочная сводка подключения для шага «Готово»."""
    host = str(data.get("host") or "").strip() or "—"
    try:
        port = int(data.get("port") or 22)
    except (TypeError, ValueError):
        port = 22
    user = str(data.get("username") or "deck").strip() or "deck"
    password = str(data.get("password") or "")
    save_password = bool(data.get("save_password"))
    if not password:
        password_line = "Пароль: не указан"
    elif save_password:
        password_line = "Пароль: сохраняется (DPAPI)"
    else:
        password_line = "Пароль: не сохраняется"
    check_line = (
        "Проверка подключения: выполнена" if verified else "Проверка подключения: не выполнялась"
    )
    return "\n".join(
        [
            f"Хост: {host}:{port}",
            f"Пользователь: {user}",
            password_line,
            check_line,
        ]
    )


def shorten_error(message: Any, limit: int = 160) -> str:
    """Сжать сообщение об ошибке в одну строку и ограничить длину."""
    text = " ".join(str(message or "").split())
    if not text:
        return ""
    try:
        lim = max(16, int(limit))
    except (TypeError, ValueError):
        lim = 160
    if len(text) <= lim:
        return text
    cut = text[: max(1, lim - 1)].rstrip()
    # По возможности не режем слово посередине: отступаем к последнему пробелу,
    # если перед ним остаётся достаточно текста.
    if " " in cut and not text[len(cut): len(cut) + 1].isspace():
        head = cut.rsplit(" ", 1)[0].rstrip()
        if len(head) >= max(8, lim // 3):
            cut = head
    return cut + "…"
