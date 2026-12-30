"""Команда перезапуска DeckDeck (применение нового языка интерфейса).

Вынесена в отдельный модуль без зависимостей от PySide6, чтобы её было
удобно покрывать unit-тестами. Поддерживаются три способа запуска:

* собранный PyInstaller exe (``sys.frozen``) — перезапускаем тот же exe;
* ``python run.py`` — перезапускаем ``python <путь к run.py>``;
* ``python -m steamdeck_manager`` — перезапускаем ``python -m steamdeck_manager``.
"""

from __future__ import annotations

import os
import sys
from typing import Optional

__all__ = ["build_restart_command"]


def build_restart_command(
    argv: Optional[list[str]] = None,
    frozen: Optional[bool] = None,
    executable: Optional[str] = None,
    cwd: Optional[str] = None,
) -> tuple[list[str], str]:
    """Вернуть ``(команда, рабочий_каталог)`` для запуска новой копии DeckDeck."""
    args = list(sys.argv if argv is None else argv)
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    exe = sys.executable if executable is None else executable
    workdir = os.getcwd() if cwd is None else cwd
    if frozen:
        return [exe, *args[1:]], workdir
    script = args[0] if args else ""
    rest = args[1:]
    base = os.path.basename(script).lower()
    if not script or base in ("__main__.py", "-m"):
        return [exe, "-m", "steamdeck_manager", *rest], workdir
    if not os.path.isabs(script):
        script = os.path.normpath(os.path.join(workdir, script))
    return [exe, script, *rest], workdir
