"""Диспетчер процессов Steam Deck: список (``ps``) и завершение (``kill``)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from .ssh_client import CommandResult, DeckSSHError, DeckSSH

__all__ = ["ProcessInfo", "ProcessManager", "parse_ps_output", "build_ps_command"]


@dataclass
class ProcessInfo:
    """Информация о процессе на Deck."""

    pid: int
    ppid: int
    user: str
    cpu_percent: float
    mem_percent: float
    rss_kb: int
    etimes: int
    state: str
    name: str
    args: str


def _to_float(token: str) -> Optional[float]:
    text = (token or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _to_int(token: str) -> Optional[int]:
    text = (token or "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        value = _to_float(text)
        if value is None:
            return None
        try:
            return int(round(value))
        except (ValueError, OverflowError):
            return None


def build_ps_command(limit: int = 300) -> str:
    """Команда получения списка процессов, отсортированных по CPU (убыв.)."""
    return (
        "LC_ALL=C ps -eo pid,ppid,user,pcpu,pmem,rss,etimes,stat,comm,args "
        f"--sort=-pcpu --no-headers | head -n {int(limit)}"
    )


def parse_ps_output(text: str) -> list[ProcessInfo]:
    """Разобрать вывод ``ps -eo pid,ppid,user,pcpu,pmem,rss,etimes,stat,comm,args``.

    Строка делится как ``split(None, 9)``: первые 9 полей — числа/пользователь/
    состояние/имя, десятое поле ``args`` забирает весь остаток строки (включая
    пробелы). Пустые и мусорные строки (заголовок, нечисловой PID) пропускаются;
    отрицательные/некорректные числовые значения приводятся к 0.
    """
    processes: list[ProcessInfo] = []
    for raw_line in (text or "").splitlines():
        line = raw_line.rstrip("\r\n")
        if not line.strip():
            continue
        parts = line.split(None, 9)
        if len(parts) < 9:
            continue
        pid_token, ppid_token, user, pcpu_token, pmem_token, rss_token, etimes_token, state = parts[:8]
        try:
            pid = int(pid_token)
            ppid = int(ppid_token)
        except ValueError:
            continue  # заголовок или мусорная строка
        comm = parts[8]
        args = parts[9] if len(parts) > 9 else ""

        cpu_percent = _to_float(pcpu_token)
        mem_percent = _to_float(pmem_token)
        rss_kb = _to_int(rss_token)
        etimes = _to_int(etimes_token)

        processes.append(
            ProcessInfo(
                pid=pid,
                ppid=max(ppid, 0),
                user=user,
                cpu_percent=max(cpu_percent, 0.0) if cpu_percent is not None else 0.0,
                mem_percent=max(mem_percent, 0.0) if mem_percent is not None else 0.0,
                rss_kb=max(rss_kb, 0) if rss_kb is not None else 0,
                etimes=max(etimes, 0) if etimes is not None else 0,
                state=state.strip(),
                name=comm,
                args=args,
            )
        )
    return processes


class ProcessManager:
    """Список процессов Deck и их завершение по PID."""

    def __init__(self, ssh: DeckSSH) -> None:
        self.ssh = ssh

    def list_processes(self, limit: int = 300) -> list[ProcessInfo]:
        """Вернуть до ``limit`` процессов, отсортированных по CPU (убыв.).

        Raises:
            DeckSSHError / DeckConnectionError: ошибка выполнения команды.
        """
        try:
            limit_int = int(limit)
        except (TypeError, ValueError):
            limit_int = 300
        if limit_int <= 0:
            return []
        result = self.ssh.exec(build_ps_command(limit_int), timeout=20.0)
        return parse_ps_output(result.stdout)

    def kill(self, pid: int, force: bool = False) -> CommandResult:
        """Завершить процесс: ``kill -TERM <pid>`` или ``kill -KILL <pid>``.

        PID должен быть целым числом > 1 (иначе :class:`DeckSSHError` до
        выполнения команды). Код возврата и stderr возвращаются как есть.

        Raises:
            DeckSSHError: некорректный PID или ошибка выполнения.
        """
        if isinstance(pid, bool):
            raise DeckSSHError(f"Недопустимый PID: {pid!r}")
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            raise DeckSSHError(f"Некорректный PID: {pid!r}") from None
        if pid_int <= 1:
            raise DeckSSHError(
                f"Недопустимый PID для завершения: {pid_int} (ожидается > 1)"
            )
        signal_arg = "-KILL" if force else "-TERM"
        return self.ssh.exec(f"kill {signal_arg} {pid_int}", timeout=10.0)
