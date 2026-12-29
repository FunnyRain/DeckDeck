"""Общие лёгкие заглушки для unit-тестов core (без сети)."""

from __future__ import annotations

from typing import Iterable, Optional

from steamdeck_manager.core import CommandResult


class RecordingSSH:
    """Поддельный DeckSSH: записывает команды и возвращает заранее заданные ответы.

    ``responses`` — список объектов :class:`CommandResult` или исключений
    (будут выброшены при соответствующем вызове ``exec``). Когда ответы
    заканчиваются, возвращается успешный пустой результат.
    """

    def __init__(
        self,
        responses: Optional[Iterable[object]] = None,
        home: str = "/home/deck",
    ) -> None:
        self.commands: list[tuple[str, Optional[float], Optional[str]]] = []
        self.responses: list[object] = list(responses or [])
        self.home = home

    def home_dir(self) -> str:
        return self.home

    def exec(
        self,
        command: str,
        timeout: Optional[float] = None,
        stdin_text: Optional[str] = None,
    ) -> CommandResult:
        self.commands.append((command, timeout, stdin_text))
        item = self.responses.pop(0) if self.responses else CommandResult(command, "", "", 0)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]

    @property
    def calls(self) -> list[str]:
        return [entry[0] for entry in self.commands]
