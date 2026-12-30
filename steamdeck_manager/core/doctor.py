"""«Доктор Deck»: диагностика типичных проблем Steam Deck и безопасные исправления.

Проверки (одним SSH-вызовом, :func:`run_checks`):
* ``ssh_service`` — служба SSH (``sshd``);
* ``steam`` — запущен ли клиент Steam;
* ``decky_loader`` — наличие и состояние службы Decky PluginLoader;
* ``audio_server`` — запущен ли PipeWire/PulseAudio;
* ``network`` — маршрут по умолчанию и DNS;
* ``gamescope`` — наличие и запуск gamescope (чёрный экран / игровой режим);
* ``disk_space`` — свободное место на ``/home``;
* ``sudo_access`` — доступен ли sudo без пароля.

Каждая проверка описывается :class:`DoctorCheckSpec` (ключ, заголовок, описание,
важность, необходимость sudo, название исправления). Результат проверки —
:class:`DoctorCheck` со статусом ``ok`` / ``warn`` / ``bad`` и деталями.
Исправления (:func:`apply_fix`) выполняются только по явному ключу, команды
безопасны и не требуют интерактивного ввода; для sudo-исправлений пароль
передаётся в stdin (``sudo -S -p ''``). Модуль не зависит от GUI.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .disk import parse_df_output
from .ssh_client import CommandResult, DeckSSH

__all__ = [
    "DoctorError",
    "DoctorCheckSpec",
    "DoctorCheck",
    "CHECKS",
    "FIX_COMMANDS",
    "FIX_TIMEOUTS",
    "DOCTOR_TIMEOUT",
    "DISK_WARN_FREE_GB",
    "DISK_BAD_FREE_GB",
    "SSH_FIX_COMMAND",
    "STEAM_FIX_COMMAND",
    "DECKY_FIX_COMMAND",
    "AUDIO_FIX_COMMAND",
    "NETWORK_FIX_COMMAND",
    "DISK_CLEANUP_COMMAND",
    "list_checks",
    "get_check_spec",
    "build_checks_command",
    "parse_checks_output",
    "run_checks",
    "build_fix_command",
    "apply_fix",
]

#: Таймаут сбора диагностики (секунды).
DOCTOR_TIMEOUT = 30.0
#: Пороги свободного места на /home (ГБ): меньше — «мало», ещё меньше — «критично».
DISK_WARN_FREE_GB = 5.0
DISK_BAD_FREE_GB = 2.0

#: Команды исправлений (без паролей; для sudo пароль идёт в stdin).
SSH_FIX_COMMAND = "sudo -S -p '' systemctl enable --now sshd"
STEAM_FIX_COMMAND = "nohup steam steam://open/games >/dev/null 2>&1 </dev/null &"
DECKY_FIX_COMMAND = "sudo -S -p '' systemctl restart plugin_loader.service"
AUDIO_FIX_COMMAND = (
    "systemctl --user restart pipewire pipewire-pulse wireplumber 2>/dev/null "
    "|| systemctl --user restart pipewire 2>/dev/null "
    "|| systemctl --user restart pulseaudio"
)
NETWORK_FIX_COMMAND = "sudo -S -p '' nmcli networking on"
DISK_CLEANUP_COMMAND = (
    'for d in "$HOME/.local/share/Steam/logs" "$HOME/.cache"; do '
    '[ -d "$d" ] || continue; '
    'find "$d" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + 2>/dev/null || true; '
    "done; "
    'for p in /tmp/deckdeck-*; do [ -e "$p" ] || continue; '
    'rm -rf -- "$p" 2>/dev/null || true; done; true'
)


class DoctorError(Exception):
    """Ошибка «Доктора Deck» (неизвестная проверка, нет автоисправления и т.п.)."""


@dataclass(frozen=True)
class DoctorCheckSpec:
    """Описание проверки «Доктора Deck»."""

    key: str
    title: str
    description: str
    severity: str              # "critical" | "warning" | "info"
    needs_sudo: bool = False
    fix_title: str = ""


@dataclass
class DoctorCheck:
    """Результат одной проверки (со статусом и деталями)."""

    key: str
    title: str
    description: str
    severity: str
    status: str                # "ok" | "warn" | "bad"
    detail: str = ""
    needs_sudo: bool = False
    fix_title: str = ""
    fixable: bool = False      # доступно ли автоматическое исправление сейчас


CHECKS: tuple[DoctorCheckSpec, ...] = (
    DoctorCheckSpec(
        key="ssh_service",
        title="Служба SSH",
        description=(
            "Проверяет, активна ли служба sshd (удалённый доступ к Deck). Если служба "
            "остановлена или в состоянии failed, её можно включить и запустить."
        ),
        severity="critical",
        needs_sudo=True,
        fix_title="Включить и запустить SSH",
    ),
    DoctorCheckSpec(
        key="steam",
        title="Steam",
        description=(
            "Проверяет, запущен ли клиент Steam. Если Steam не запущен, его можно "
            "попробовать запустить в фоне (если активен сеанс рабочего стола)."
        ),
        severity="warning",
        needs_sudo=False,
        fix_title="Запустить Steam",
    ),
    DoctorCheckSpec(
        key="decky_loader",
        title="Decky Loader (PluginLoader)",
        description=(
            "Проверяет наличие ~/homebrew/services/PluginLoader и состояние службы "
            "plugin_loader. Если Decky не установлен, это не считается сбоем; если служба "
            "не активна — её можно перезапустить."
        ),
        severity="warning",
        needs_sudo=True,
        fix_title="Перезапустить службу Decky",
    ),
    DoctorCheckSpec(
        key="audio_server",
        title="Звуковой сервер",
        description=(
            "Проверяет, запущен ли PipeWire или PulseAudio в сеансе пользователя. "
            "Если звука нет, службы можно перезапустить без sudo."
        ),
        severity="warning",
        needs_sudo=False,
        fix_title="Перезапустить звуковые службы",
    ),
    DoctorCheckSpec(
        key="network",
        title="Сеть и DNS",
        description=(
            "Проверяет наличие маршрута по умолчанию (ip route) и настроек DNS "
            "(/etc/resolv.conf). Если сети нет, можно включить управление сетью через nmcli."
        ),
        severity="critical",
        needs_sudo=True,
        fix_title="Включить сеть (nmcli)",
    ),
    DoctorCheckSpec(
        key="gamescope",
        title="Gamescope и экран",
        description=(
            "Проверяет, установлен ли gamescope (компонент игрового режима SteamOS) и "
            "запущен ли он. При чёрном экране перезагрузите Deck и проверьте обновления "
            "SteamOS — автоматическое исправление не выполняется."
        ),
        severity="critical",
        needs_sudo=False,
        fix_title="",
    ),
    DoctorCheckSpec(
        key="disk_space",
        title="Свободное место",
        description=(
            "Проверяет свободное место на /home. Если места меньше 5 ГБ — стоит обратить "
            "внимание, меньше 2 ГБ — критично. Можно безопасно очистить логи Steam и кэш."
        ),
        severity="critical",
        needs_sudo=False,
        fix_title="Очистить логи Steam и кэш",
    ),
    DoctorCheckSpec(
        key="sudo_access",
        title="Права sudo",
        description=(
            "Проверяет, доступен ли sudo без пароля (sudo -n true). Если требуется пароль, "
            "DeckDeck запросит его при исправлениях; автоматическое исправление не нужно."
        ),
        severity="info",
        needs_sudo=False,
        fix_title="",
    ),
)

#: Команды автоматических исправлений по ключу проверки.
FIX_COMMANDS: dict[str, str] = {
    "ssh_service": SSH_FIX_COMMAND,
    "steam": STEAM_FIX_COMMAND,
    "decky_loader": DECKY_FIX_COMMAND,
    "audio_server": AUDIO_FIX_COMMAND,
    "network": NETWORK_FIX_COMMAND,
    "disk_space": DISK_CLEANUP_COMMAND,
}

#: Таймауты исправлений (секунды).
FIX_TIMEOUTS: dict[str, float] = {
    "ssh_service": 60.0,
    "steam": 30.0,
    "decky_loader": 60.0,
    "audio_server": 60.0,
    "network": 60.0,
    "disk_space": 300.0,
}

_SPECS_BY_KEY: dict[str, DoctorCheckSpec] = {spec.key: spec for spec in CHECKS}


def list_checks() -> list[DoctorCheckSpec]:
    """Список описаний проверок (копия)."""
    return list(CHECKS)


def get_check_spec(key: str) -> DoctorCheckSpec:
    """Описание проверки по ключу (регистр и пробелы игнорируются)."""
    wanted = str(key or "").strip().lower()
    spec = _SPECS_BY_KEY.get(wanted)
    if spec is None:
        raise DoctorError(f"Неизвестная проверка: {key!r}")
    return spec


# ---------------------------------------------------------------------------
# Команда сбора диагностики и разбор вывода
# ---------------------------------------------------------------------------

def build_checks_command() -> str:
    """Одна SSH-команда: собрать маркеры состояния для всех проверок."""
    return "\n".join(
        [
            "ssh_state=$(systemctl is-active sshd 2>/dev/null | head -n 1)",
            "case \"$ssh_state\" in active|activating|reloading) ;; *) "
            "alt=$(systemctl is-active ssh 2>/dev/null | head -n 1); "
            "case \"$alt\" in active|activating|reloading) ssh_state=$alt ;; esac ;; esac",
            "printf '@@SSH_ACTIVE@@%s\\n' \"$ssh_state\"",
            "if pgrep -x steam >/dev/null 2>&1 || pgrep -f '[s]teamwebhelper' >/dev/null 2>&1; "
            "then printf '@@STEAM@@running\\n'; else printf '@@STEAM@@stopped\\n'; fi",
            "if [ -f \"$HOME/homebrew/services/PluginLoader\" ]; "
            "then printf '@@DECKY_BIN@@1\\n'; else printf '@@DECKY_BIN@@0\\n'; fi",
            "printf '@@DECKY_ACTIVE@@%s\\n' "
            "\"$(systemctl is-active plugin_loader.service 2>/dev/null | head -n 1)\"",
            "if pgrep -u \"$USER\" -x pipewire >/dev/null 2>&1 || "
            "pgrep -u \"$USER\" -x pulseaudio >/dev/null 2>&1; "
            "then printf '@@AUDIO@@running\\n'; else printf '@@AUDIO@@stopped\\n'; fi",
            "printf '@@ROUTE@@%s\\n' \"$(ip route show default 2>/dev/null | head -n 1)\"",
            "printf '@@DNS@@%s\\n' \"$(grep -E '^[[:space:]]*nameserver[[:space:]]+' "
            "/etc/resolv.conf 2>/dev/null | head -n 1)\"",
            "printf '@@GAMESCOPE@@%s\\n' \"$(command -v gamescope 2>/dev/null)\"",
            "if pgrep -x gamescope >/dev/null 2>&1; "
            "then printf '@@GAMESCOPE_RUN@@1\\n'; else printf '@@GAMESCOPE_RUN@@0\\n'; fi",
            "printf '@@DF@@%s\\n' \"$(df -Pk /home 2>/dev/null | tail -n 1)\"",
            "if sudo -n true 2>/dev/null; "
            "then printf '@@SUDO_NOPASS@@1\\n'; else printf '@@SUDO_NOPASS@@0\\n'; fi",
            "true",
        ]
    )


def _parse_markers(raw: object) -> dict[str, list[str]]:
    """Разобрать строки ``@@KEY@@value`` в словарь списков значений."""
    markers: dict[str, list[str]] = {}
    text = raw if isinstance(raw, str) else str(raw or "")
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line.startswith("@@"):
            continue
        key, sep, value = line[2:].partition("@@")
        if not sep:
            continue
        key = key.strip().upper()
        if key:
            markers.setdefault(key, []).append(value.strip())
    return markers


def _has(markers: dict[str, list[str]], key: str) -> bool:
    return key in markers


def _first(markers: dict[str, list[str]], key: str) -> Optional[str]:
    values = markers.get(key)
    if values is None:
        return None
    return values[0] if values else ""


def _fmt_gb(value: float) -> str:
    return f"{max(0.0, float(value)):.1f} ГБ"


def _make_result(
    spec: DoctorCheckSpec,
    status: str,
    detail: str,
    fixable: bool = False,
) -> DoctorCheck:
    return DoctorCheck(
        key=spec.key,
        title=spec.title,
        description=spec.description,
        severity=spec.severity,
        status=status,
        detail=detail,
        needs_sudo=spec.needs_sudo if spec.key in FIX_COMMANDS else False,
        fix_title=spec.fix_title,
        fixable=bool(fixable and status != "ok" and spec.key in FIX_COMMANDS),
    )


def parse_checks_output(stdout: object) -> list[DoctorCheck]:
    """Разобрать вывод :func:`build_checks_command` в список :class:`DoctorCheck`.

    Fail-safe: отсутствующие/битые маркеры не приводят к исключению — проверка
    получает статус ``warn`` с пояснением «нет данных». Порядок результатов
    совпадает с :data:`CHECKS`.
    """
    markers = _parse_markers(stdout)
    results: list[DoctorCheck] = []

    # --- SSH ---------------------------------------------------------------
    spec = _SPECS_BY_KEY["ssh_service"]
    if not _has(markers, "SSH_ACTIVE"):
        results.append(_make_result(spec, "warn", "Нет данных о службе SSH", False))
    else:
        state = (_first(markers, "SSH_ACTIVE") or "").strip().lower()
        if state in ("active", "activating", "reloading", "refreshing"):
            results.append(_make_result(spec, "ok", f"Служба SSH активна ({state})"))
        else:
            shown = state or "состояние неизвестно"
            results.append(
                _make_result(spec, "bad", f"Служба SSH не активна: {shown}", True)
            )

    # --- Steam -------------------------------------------------------------
    spec = _SPECS_BY_KEY["steam"]
    steam = _first(markers, "STEAM")
    if steam is None:
        results.append(_make_result(spec, "warn", "Нет данных о процессе Steam", False))
    elif steam.strip().lower() in ("running", "1", "active"):
        results.append(_make_result(spec, "ok", "Steam запущен"))
    else:
        results.append(_make_result(spec, "warn", "Steam не запущен", True))

    # --- Decky Loader ------------------------------------------------------
    spec = _SPECS_BY_KEY["decky_loader"]
    decky_bin = _first(markers, "DECKY_BIN")
    decky_state = _first(markers, "DECKY_ACTIVE")
    decky_bin_ok = (decky_bin or "").strip() == "1"
    decky_state_norm = (decky_state or "").strip().lower()
    decky_active = decky_state_norm in (
        "active",
        "activating",
        "reloading",
        "refreshing",
    )
    if decky_bin is None and decky_state is None:
        results.append(_make_result(spec, "warn", "Нет данных о Decky Loader", False))
    elif decky_bin_ok and decky_active:
        results.append(
            _make_result(
                spec,
                "ok",
                "Служба PluginLoader активна (Decky Loader установлен)",
            )
        )
    elif decky_bin_ok:
        shown = decky_state_norm or "состояние неизвестно"
        results.append(
            _make_result(
                spec,
                "warn",
                f"Служба PluginLoader не активна: {shown}",
                True,
            )
        )
    elif decky_active:
        results.append(
            _make_result(spec, "ok", "Служба PluginLoader активна (Decky Loader установлен)")
        )
    else:
        results.append(
            _make_result(
                spec,
                "warn",
                "Decky Loader не установлен (нет ~/homebrew/services/PluginLoader)",
                False,
            )
        )

    # --- Звук --------------------------------------------------------------
    spec = _SPECS_BY_KEY["audio_server"]
    audio = _first(markers, "AUDIO")
    if audio is None:
        results.append(_make_result(spec, "warn", "Нет данных о звуковом сервере", False))
    elif audio.strip().lower() in ("running", "1", "active"):
        results.append(_make_result(spec, "ok", "PipeWire или PulseAudio запущен"))
    else:
        results.append(
            _make_result(
                spec,
                "warn",
                "Звуковой сервер (PipeWire/PulseAudio) не запущен",
                True,
            )
        )

    # --- Сеть --------------------------------------------------------------
    spec = _SPECS_BY_KEY["network"]
    if not _has(markers, "ROUTE") and not _has(markers, "DNS"):
        results.append(_make_result(spec, "warn", "Нет данных о сети", False))
    else:
        route = (_first(markers, "ROUTE") or "").strip()
        dns = (_first(markers, "DNS") or "").strip()
        has_route = bool(route)
        has_dns = bool(dns) and "nameserver" in dns.lower()
        if has_route and has_dns:
            results.append(
                _make_result(spec, "ok", "Маршрут по умолчанию есть · DNS настроен")
            )
        elif not has_route and not has_dns:
            results.append(
                _make_result(
                    spec,
                    "bad",
                    "Нет маршрута по умолчанию и не настроен DNS",
                    True,
                )
            )
        elif not has_route:
            results.append(
                _make_result(spec, "warn", "Нет маршрута по умолчанию (DNS настроен)", True)
            )
        else:
            results.append(
                _make_result(
                    spec,
                    "warn",
                    "Не настроен DNS (маршрут по умолчанию есть)",
                    True,
                )
            )

    # --- Gamescope ---------------------------------------------------------
    spec = _SPECS_BY_KEY["gamescope"]
    gs_path = _first(markers, "GAMESCOPE")
    gs_run = (_first(markers, "GAMESCOPE_RUN") or "").strip()
    if gs_path is None:
        results.append(_make_result(spec, "warn", "Нет данных о gamescope", False))
    elif not gs_path.strip():
        results.append(
            _make_result(
                spec,
                "bad",
                "gamescope не найден — игровой режим может запускаться с чёрным экраном",
                False,
            )
        )
    elif gs_run == "1":
        results.append(
            _make_result(spec, "ok", f"gamescope установлен ({gs_path.strip()}) и запущен")
        )
    else:
        results.append(
            _make_result(
                spec,
                "ok",
                f"gamescope установлен ({gs_path.strip()}), процесс не запущен "
                "(нормально для режима рабочего стола)",
            )
        )

    # --- Диск --------------------------------------------------------------
    spec = _SPECS_BY_KEY["disk_space"]
    df_raw = _first(markers, "DF")
    if df_raw is None:
        results.append(_make_result(spec, "warn", "Нет данных о свободном месте на /home", False))
    elif not df_raw.strip():
        results.append(
            _make_result(spec, "warn", "Не удалось определить свободное место на /home", True)
        )
    else:
        df_info = parse_df_output(df_raw)
        free_gb = df_info.get("free_gb")
        total_gb = df_info.get("total_gb")
        if free_gb is None:
            results.append(
                _make_result(
                    spec, "warn", "Не удалось определить свободное место на /home", True
                )
            )
        else:
            if total_gb is not None:
                size_text = f"Свободно {_fmt_gb(free_gb)} из {_fmt_gb(total_gb)}"
            else:
                size_text = f"Свободно {_fmt_gb(free_gb)}"
            if free_gb < DISK_BAD_FREE_GB:
                results.append(
                    _make_result(spec, "bad", f"{size_text} — диск почти заполнен", True)
                )
            elif free_gb < DISK_WARN_FREE_GB:
                results.append(
                    _make_result(spec, "warn", f"{size_text} — свободного места мало", True)
                )
            else:
                results.append(_make_result(spec, "ok", size_text))

    # --- sudo --------------------------------------------------------------
    spec = _SPECS_BY_KEY["sudo_access"]
    sudo_flag = _first(markers, "SUDO_NOPASS")
    if sudo_flag is None:
        results.append(_make_result(spec, "warn", "Не удалось проверить sudo", False))
    elif sudo_flag.strip() == "1":
        results.append(_make_result(spec, "ok", "sudo доступен без пароля"))
    else:
        results.append(
            _make_result(
                spec,
                "warn",
                "sudo требует пароль — исправления запросят его",
                False,
            )
        )

    return results


def run_checks(ssh: DeckSSH, timeout: float = DOCTOR_TIMEOUT) -> list[DoctorCheck]:
    """Выполнить все проверки «Доктора Deck» одним SSH-вызовом."""
    result = ssh.exec(build_checks_command(), timeout=timeout)
    return parse_checks_output(getattr(result, "stdout", "") or "")


# ---------------------------------------------------------------------------
# Исправления
# ---------------------------------------------------------------------------

def build_fix_command(key: str) -> str:
    """Shell-команда исправления по ключу проверки (без паролей)."""
    wanted = str(key or "").strip().lower()
    command = FIX_COMMANDS.get(wanted)
    if command is None:
        raise DoctorError(f"Для проверки {key!r} нет автоматического исправления")
    return command


def apply_fix(
    ssh: DeckSSH, key: str, sudo_password: Optional[str] = None
) -> CommandResult:
    """Выполнить безопасное исправление по ключу проверки.

    * Неизвестный ключ или проверка без автоисправления (``gamescope``,
      ``sudo_access``) → :class:`DoctorError` до выполнения команд.
    * Если нужен sudo, а пароль не передан (или пуст) → возвращается
      :class:`CommandResult` с ``exit_code=1`` без SSH-вызова.
    * Пароль sudo с переводом строки/нулевым байтом → :class:`DoctorError`
      до выполнения команд.
    * Иначе — ``ssh.exec(команда, timeout=..., stdin_text=пароль + "\\n")``.
    """
    wanted = str(key or "").strip().lower()
    command = build_fix_command(wanted)
    spec = get_check_spec(wanted)
    needs_sudo = bool(spec.needs_sudo)
    stdin_text: Optional[str] = None
    if needs_sudo:
        if not sudo_password:
            return CommandResult(
                command=command,
                stdout="",
                stderr="Для исправления нужен пароль sudo",
                exit_code=1,
            )
        password = str(sudo_password)
        if "\n" in password or "\r" in password or "\x00" in password:
            raise DoctorError("Недопустимые символы в пароле sudo")
        stdin_text = password + "\n"
    timeout = FIX_TIMEOUTS.get(wanted, 60.0)
    return ssh.exec(command, timeout=timeout, stdin_text=stdin_text)
