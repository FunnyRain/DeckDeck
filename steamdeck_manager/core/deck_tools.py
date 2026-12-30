"""Каталог полезных инструментов Steam Deck: описание, статус и установка.

Инструменты:
* Decky Loader — загрузчик плагинов для Gaming Mode (``~/homebrew``);
* EmuDeck — настройщик эмуляторов (``~/.config/EmuDeck``, ``~/Emulation``);
* CryoUtilities — тюнинг swap/TRIM (``~/.cryo_utilities``);
* Flatseal — менеджер прав Flatpak-приложений (``com.github.tchx84.Flatseal``).

Модуль не зависит от GUI: только stdlib и переданный :class:`DeckSSH`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .ssh_client import CommandResult, DeckSSH

__all__ = [
    "DeckToolsError",
    "DeckTool",
    "DeckToolStatus",
    "TOOLS",
    "FLATSEAL_APP_ID",
    "DECKY_INSTALL_SCRIPT_URL",
    "CRYO_INSTALL_SCRIPT_URL",
    "list_tools",
    "get_tool",
    "build_detect_command",
    "parse_detect_output",
    "detect_tools",
    "build_install_command",
    "install_tool",
]

DETECT_TIMEOUT = 30.0
FLATSEAL_APP_ID = "com.github.tchx84.Flatseal"
DECKY_INSTALL_SCRIPT_URL = (
    "https://github.com/SteamDeckHomebrew/decky-installer/releases/latest/"
    "download/install_release.sh"
)
CRYO_INSTALL_SCRIPT_URL = (
    "https://raw.githubusercontent.com/CryoByte33/steam-deck-utilities/main/install.sh"
)

_FLATSEAL_INSTALL_COMMAND = (
    "sudo -S -p '' flatpak install -y --noninteractive flathub " + FLATSEAL_APP_ID
)
_DECKY_INSTALL_COMMAND = (
    "sudo -S -p '' sh -c '"
    "f=$(mktemp /tmp/deckdeck-decky.XXXXXX.sh) || exit 1; "
    "curl -fsSL --proto \"=https\" --proto-redir \"=https\" "
    f"{DECKY_INSTALL_SCRIPT_URL} -o \"$f\" && bash \"$f\"; "
    "rc=$?; rm -f \"$f\"; exit $rc'"
)


class DeckToolsError(Exception):
    """Ошибка каталога инструментов Deck (неизвестный ключ, ручная установка и т.п.)."""


@dataclass(frozen=True)
class DeckTool:
    """Описание одного инструмента Deck."""

    key: str
    name: str
    description: str
    url: str
    install_kind: str          # "script" | "flatpak" | "manual"
    needs_sudo: bool = False
    needs_desktop: bool = False
    unattended: bool = False   # можно ли ставить одной командой из DeckDeck
    note: str = ""


@dataclass
class DeckToolStatus:
    """Результат проверки наличия инструмента на Deck."""

    key: str
    installed: bool = False
    version: str = ""
    detail: str = ""


TOOLS: tuple[DeckTool, ...] = (
    DeckTool(
        key="decky",
        name="Decky Loader",
        description=(
            "Загрузчик плагинов для игрового режима Steam (Gaming Mode): ProtonDB-бейджи, "
            "HowLongToBeat, темы оформления, батарея и температура в шапке и другие плагины "
            "в меню Quick Access."
        ),
        url="https://deckbrew.xyz/",
        install_kind="script",
        needs_sudo=True,
        needs_desktop=False,
        unattended=True,
        note=(
            "Нужен sudo-пароль. Установщик пишет службу в /etc/systemd/system и папку "
            "~/homebrew; после установки перезапустите Steam. После крупных обновлений "
            "SteamOS установщик иногда приходится запускать заново."
        ),
    ),
    DeckTool(
        key="emudeck",
        name="EmuDeck",
        description=(
            "Установщик и настройщик эмуляторов (RetroArch, Dolphin, PCSX2, PPSSPP, RPCS3 и др.): "
            "настраивает управление, горячие клавиши и добавляет игры в Steam через "
            "Steam ROM Manager. Нужны собственные ROM-ы и при необходимости BIOS."
        ),
        url="https://www.emudeck.com/",
        install_kind="manual",
        needs_sudo=False,
        needs_desktop=True,
        unattended=False,
        note=(
            "Устанавливается вручную в режиме рабочего стола (мастер с выбором папок, "
            "эмуляторов и интеграций). Для обычных Steam-игр не нужен."
        ),
    ),
    DeckTool(
        key="cryoutilities",
        name="CryoUtilities",
        description=(
            "Скрипт CryoByte33 для тюнинга SteamOS под игры: размер swap-файла, swappiness, "
            "TRIM и другие параметры. На новых версиях SteamOS часть настроек уже изменена "
            "Valve, поэтому польза спорна — ставьте осознанно."
        ),
        url="https://github.com/CryoByte33/steam-deck-utilities",
        install_kind="manual",
        needs_sudo=True,
        needs_desktop=True,
        unattended=False,
        note=(
            "Устанавливается вручную в режиме рабочего стола (install.sh / InstallCryoUtilities.desktop); "
            "меняет системные настройки, для твиков нужен sudo-пароль."
        ),
    ),
    DeckTool(
        key="flatseal",
        name="Flatseal",
        description=(
            "Графический менеджер прав Flatpak-приложений: доступ к папкам (microSD, ~/Games, "
            "Downloads), сети, устройствам и переменным окружения. Полезен, если Flatpak-программа "
            "«не видит» папку или не запускается из-за sandbox."
        ),
        url="https://flathub.org/apps/com.github.tchx84.Flatseal",
        install_kind="flatpak",
        needs_sudo=True,
        needs_desktop=False,
        unattended=True,
        note=(
            "Ставится Flatpak-пакетом из Flathub (нужен sudo-пароль). На Steam и игры через "
            "Proton не влияет — нужен только для Flatpak-программ."
        ),
    ),
)


def list_tools() -> list[DeckTool]:
    """Список инструментов каталога (копия)."""
    return list(TOOLS)


def get_tool(key: str) -> DeckTool:
    """Инструмент по ключу (регистр и пробелы вокруг игнорируются)."""
    wanted = str(key or "").strip().lower()
    for tool in TOOLS:
        if tool.key == wanted:
            return tool
    raise DeckToolsError(f"Неизвестный инструмент: {key!r}")


def build_detect_command() -> str:
    """Одна SSH-команда: проверить наличие всех инструментов и вернуть маркеры."""
    return "\n".join(
        [
            "printf '@@FLATPAK@@%s\\n' \"$(command -v flatpak 2>/dev/null)\"",
            "if command -v flatpak >/dev/null 2>&1; then "
            "flatpak list --app --columns=application,version 2>/dev/null | sed 's/^/@@APP@@/'; fi",
            "[ -f \"$HOME/homebrew/services/PluginLoader\" ] && printf '@@DECKY_BIN@@1\\n' || true",
            "printf '@@DECKY_VER@@%s\\n' \"$(cat \"$HOME/homebrew/services/.loader.version\" 2>/dev/null)\"",
            "printf '@@DECKY_PLUGINS@@%s\\n' \"$(find \"$HOME/homebrew/plugins\" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | wc -l | tr -d ' ')\"",
            "[ -f \"$HOME/.cryo_utilities/cryo_utilities\" ] && printf '@@CRYO_BIN@@1\\n' || true",
            "[ -d \"$HOME/.config/EmuDeck\" ] && printf '@@EMUDECK_CFG@@1\\n' || true",
            "[ -d \"$HOME/Emulation\" ] && printf '@@EMUDECK_DIR@@1\\n' || true",
            "[ -f \"$HOME/Applications/EmuDeck.AppImage\" ] && printf '@@EMUDECK_APP@@1\\n' || true",
            "true",
        ]
    )


def parse_detect_output(stdout: str) -> list[DeckToolStatus]:
    """Разобрать вывод :func:`build_detect_command` в статусы в порядке каталога."""
    flatpak_apps: dict[str, str] = {}
    markers: dict[str, str] = {}
    text = stdout if isinstance(stdout, str) else str(stdout or "")
    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line.startswith("@@"):
            continue
        body = line[2:]
        marker, sep, value = body.partition("@@")
        if not sep:
            continue
        marker = marker.strip().upper()
        payload = value.strip()
        if marker == "APP":
            parts = payload.split(None, 1)
            if parts:
                flatpak_apps[parts[0].strip()] = parts[1].strip() if len(parts) > 1 else ""
            continue
        markers[marker] = payload

    version = markers.get("DECKY_VER", "").strip()
    try:
        plugins_count = max(0, int(markers.get("DECKY_PLUGINS", "0") or 0))
    except (TypeError, ValueError):
        plugins_count = 0
    decky_installed = markers.get("DECKY_BIN", "") == "1"
    decky_detail_parts = []
    if version:
        decky_detail_parts.append(f"версия {version}")
    if plugins_count:
        decky_detail_parts.append(f"плагинов: {plugins_count}")
    if decky_installed:
        decky_detail_parts.append("~/homebrew/services/PluginLoader")

    emudeck_components: list[str] = []
    emudeck_core = False
    if markers.get("EMUDECK_CFG", "") == "1":
        emudeck_components.append("~/.config/EmuDeck")
        emudeck_core = True
    if markers.get("EMUDECK_APP", "") == "1":
        emudeck_components.append("~/Applications/EmuDeck.AppImage")
        emudeck_core = True
    if markers.get("EMUDECK_DIR", "") == "1" and emudeck_core:
        emudeck_components.append("~/Emulation")
    emudeck_installed = emudeck_core

    cryo_installed = markers.get("CRYO_BIN", "") == "1"

    flatseal_version = flatpak_apps.get(FLATSEAL_APP_ID, "")
    flatseal_installed = FLATSEAL_APP_ID in flatpak_apps
    flatseal_detail = "flatpak: " + FLATSEAL_APP_ID
    if flatseal_version:
        flatseal_detail += f" {flatseal_version}"

    statuses: list[DeckToolStatus] = []
    for tool in TOOLS:
        if tool.key == "decky":
            statuses.append(
                DeckToolStatus(
                    key=tool.key,
                    installed=decky_installed,
                    version=version,
                    detail=" · ".join(decky_detail_parts),
                )
            )
        elif tool.key == "emudeck":
            statuses.append(
                DeckToolStatus(
                    key=tool.key,
                    installed=emudeck_installed,
                    detail="найдено: " + ", ".join(emudeck_components) if emudeck_components else "",
                )
            )
        elif tool.key == "cryoutilities":
            statuses.append(
                DeckToolStatus(
                    key=tool.key,
                    installed=cryo_installed,
                    detail="$HOME/.cryo_utilities/cryo_utilities" if cryo_installed else "",
                )
            )
        elif tool.key == "flatseal":
            statuses.append(
                DeckToolStatus(
                    key=tool.key,
                    installed=flatseal_installed,
                    version=flatseal_version,
                    detail=flatseal_detail if flatseal_installed else "",
                )
            )
        else:  # pragma: no cover - защита на случай расширения каталога
            statuses.append(DeckToolStatus(key=tool.key, installed=False))
    return statuses


def detect_tools(ssh: DeckSSH) -> list[DeckToolStatus]:
    """Проверить наличие всех инструментов на Deck одним SSH-вызовом."""
    result = ssh.exec(build_detect_command(), timeout=DETECT_TIMEOUT)
    return parse_detect_output(getattr(result, "stdout", "") or "")


def build_install_command(key: str) -> str:
    """Shell-команда установки инструмента (только для ``unattended=True``)."""
    tool = get_tool(key)
    if tool.key == "flatseal":
        return _FLATSEAL_INSTALL_COMMAND
    if tool.key == "decky":
        return _DECKY_INSTALL_COMMAND
    if tool.key == "cryoutilities":
        raise DeckToolsError(
            "CryoUtilities устанавливается вручную в режиме рабочего стола (нужен zenity/графика)"
        )
    if tool.key == "emudeck":
        raise DeckToolsError(
            "EmuDeck устанавливается вручную через мастер в режиме рабочего стола"
        )
    raise DeckToolsError(f"У инструмента {tool.key!r} нет команды установки")


_INSTALL_TIMEOUTS = {
    "flatseal": 900.0,
    "decky": 600.0,
    "cryoutilities": 300.0,
}


def install_tool(
    ssh: DeckSSH, key: str, sudo_password: Optional[str] = None
) -> CommandResult:
    """Установить инструмент на Deck и вернуть результат команды.

    Для инструментов с ``needs_sudo`` пароль передаётся через stdin для
    ``sudo -S -p ''``. Исключения :class:`DeckToolsError` — до выполнения команд;
    ошибки SSH пробрасываются как есть.
    """
    tool = get_tool(key)
    command = build_install_command(tool.key)
    stdin_text = None
    if tool.needs_sudo:
        # Пустой пароль (или None) отправляем как пустую строку + EOF, чтобы
        # sudo -S завершился ошибкой сразу, а не ждал ввода до таймаута.
        stdin_text = (str(sudo_password) if sudo_password else "") + "\n"
    timeout = _INSTALL_TIMEOUTS.get(tool.key, 600.0)
    return ssh.exec(command, timeout=timeout, stdin_text=stdin_text)
