"""Bluetooth-менеджер Steam Deck: обёртка над ``bluetoothctl``.

Чистые построители команд и парсеры вывода (с очисткой ANSI-последовательностей
и ``\\r``, которые bluetoothctl любит добавлять в неинтерактивном режиме), плюс
функции высокого уровня, принимающие :class:`DeckSSH`:

* :func:`fetch_controller` — состояние контроллера (``bluetoothctl show``);
* :func:`fetch_devices` — список устройств с флагами paired/connected;
* :func:`scan` — сканирование (``bluetoothctl --timeout 8 scan on``) и список
  найденных устройств; :func:`scan_off` — остановка сканирования;
* :func:`set_power` / :func:`power_on` / :func:`power_off`;
* :func:`connect_device` / :func:`disconnect_device` / :func:`remove_device`.

MAC-адреса нормализуются и проверяются (:func:`normalize_mac`), ошибки
bluetoothctl («Failed to …», «No default controller», ненулевой код возврата)
превращаются в :class:`DeckSSHError`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from .deck_ops import REMOTE_ENV_PREFIX
from .ssh_client import DeckSSHError, DeckSSH

__all__ = [
    "SCAN_TIMEOUT",
    "BtDevice",
    "BtController",
    "normalize_mac",
    "strip_ansi",
    "parse_yes_no",
    "parse_bluetoothctl_devices",
    "parse_bluetoothctl_devices_output",
    "parse_bluetoothctl_show",
    "parse_bluetoothctl_info",
    "parse_scan_output",
    "merge_devices",
    "build_show_command",
    "build_power_command",
    "build_devices_command",
    "build_info_command",
    "build_scan_command",
    "build_scan_off_command",
    "build_connect_command",
    "build_disconnect_command",
    "build_remove_command",
    "fetch_controller",
    "fetch_devices",
    "set_power",
    "power_on",
    "power_off",
    "scan",
    "scan_off",
    "connect_device",
    "disconnect_device",
    "remove_device",
]

#: Таймаут сканирования по умолчанию, секунд.
SCAN_TIMEOUT = 8
_CMD_TIMEOUT = 10.0
_CONNECT_TIMEOUT = 15.0

MAC_ADDRESS_RE = re.compile(r"^[0-9A-F]{2}(?::[0-9A-F]{2}){5}$")
_MAC_PATTERN = r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})"
_DEVICE_LINE_RE = re.compile(r"^Device\s+" + _MAC_PATTERN + r"(?:\s+(.*))?$")
_CONTROLLER_LINE_RE = re.compile(r"^Controller\s+" + _MAC_PATTERN + r"(?:\s+(.*))?$")
_PROPERTY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 _-]*):\s*(.*)$")

# ANSI/управляющие последовательности (CSI, OSC, одиночные ESC) и маркеры readline.
_OSC_RE = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_CSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_ESC_RE = re.compile(r"\x1b[@-Z\\-_]")

#: Ключи свойств bluetoothctl (чтобы не принять «[CHG] Device MAC RSSI: -50» за имя).
_PROPERTY_KEYS = {
    "name", "alias", "class", "icon", "paired", "bonded", "trusted", "blocked",
    "connected", "legacy-pairing", "adapter", "rssi", "txpower", "uuids",
    "modalias", "servicesresolved", "advertisingflags", "manufacturerdata",
    "servicedata", "wake_allowed", "battery", "percentage",
}

_MARKER_DEVICES = "@@DEVICES@@"
_MARKER_PAIRED = "@@PAIRED@@"
_MARKER_CONNECTED = "@@CONNECTED@@"


@dataclass
class BtDevice:
    """Устройство Bluetooth на Deck."""

    mac: str
    name: str = ""
    alias: str = ""
    paired: bool = False
    connected: bool = False
    trusted: bool = False

    @property
    def display_name(self) -> str:
        """Имя для показа: ``name`` → ``alias`` → MAC."""
        return self.name or self.alias or self.mac


@dataclass
class BtController:
    """Контроллер Bluetooth (адаптер) Deck."""

    address: str = ""
    name: str = ""
    alias: str = ""
    powered: bool = False
    discoverable: bool = False
    discovering: bool = False
    pairable: bool = False

    @property
    def available(self) -> bool:
        """``True``, если контроллер найден (есть MAC-адрес адаптера)."""
        return bool(self.address)


# ---------------------------------------------------------------------------
# Чистые помощники
# ---------------------------------------------------------------------------

def normalize_mac(mac: Any) -> str:
    """Нормализовать MAC-адрес к виду ``AA:BB:CC:DD:EE:FF`` (иначе :class:`ValueError`)."""
    value = str(mac or "").strip().replace("-", ":").upper()
    if not MAC_ADDRESS_RE.match(value):
        raise ValueError(f"Некорректный MAC-адрес Bluetooth: {mac!r}")
    return value


def strip_ansi(text: Any) -> str:
    """Убрать ANSI-последовательности и маркеры readline; ``\\r`` → перевод строки."""
    raw = str(text or "")
    raw = _OSC_RE.sub("", raw)
    raw = _CSI_RE.sub("", raw)
    raw = _ESC_RE.sub("", raw)
    raw = raw.replace("\x01", "").replace("\x02", "")
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    # Приглашение интерактивного bluetoothctl в начале строки.
    raw = re.sub(r"(?m)^[ \t]*\[bluetooth\]#?[ \t]*", "", raw)
    return raw


def parse_yes_no(value: Any) -> Optional[bool]:
    """``yes``/``no`` (и 1/0, true/false) → ``True``/``False``; иначе ``None``."""
    text = str(value or "").strip().lower()
    if text in ("yes", "true", "1", "y"):
        return True
    if text in ("no", "false", "0", "n"):
        return False
    return None


def _looks_like_property(rest: str) -> bool:
    """Похожа ли строка на свойство bluetoothctl (``RSSI: -50``, ``Name: Foo``)."""
    match = _PROPERTY_RE.match(rest.strip())
    if not match:
        return False
    return match.group(1).strip().lower() in _PROPERTY_KEYS


def _split_prefix(line: str) -> tuple[str, str]:
    """Выделить префикс ``[NEW]``/``[CHG]``/``[DEL]`` (если есть)."""
    for tag in ("[NEW]", "[CHG]", "[DEL]"):
        if line.startswith(tag):
            return tag, line[len(tag):].strip()
    return "", line


def _device_from_line(line: str) -> Optional[tuple[str, str, str]]:
    """Строка «Device MAC [имя]» → ``(тег, mac, имя)``; иначе ``None``."""
    tag, body = _split_prefix(line.strip())
    match = _DEVICE_LINE_RE.match(body)
    if not match:
        return None
    return tag, match.group(1).upper(), (match.group(2) or "").strip()


def _merge_into(
    order: list[str],
    devices: dict[str, BtDevice],
    mac: str,
    name: str = "",
    paired: Optional[bool] = None,
    connected: Optional[bool] = None,
    alias: str = "",
    trusted: Optional[bool] = None,
) -> BtDevice:
    device = devices.get(mac)
    if device is None:
        device = BtDevice(mac=mac)
        devices[mac] = device
        order.append(mac)
    if name:
        device.name = name
    if alias:
        device.alias = alias
    if paired:
        device.paired = True
    if connected:
        device.connected = True
        device.paired = True
    if trusted:
        device.trusted = True
    return device


# ---------------------------------------------------------------------------
# Парсеры вывода bluetoothctl
# ---------------------------------------------------------------------------

def parse_bluetoothctl_devices(text: str) -> list[BtDevice]:
    """Разобрать простой вывод ``bluetoothctl devices`` / ``devices Paired``.

    Понимает строки ``Device AA:BB:CC:DD:EE:FF Name`` и ``[NEW] Device …``;
    строки-свойства (``[CHG] Device MAC RSSI: -50``) и ``[DEL]`` игнорируются.
    """
    order: list[str] = []
    devices: dict[str, BtDevice] = {}
    for raw_line in strip_ansi(text).splitlines():
        parsed = _device_from_line(raw_line)
        if parsed is None:
            continue
        tag, mac, rest = parsed
        if tag in ("[CHG]", "[DEL]"):
            continue
        if rest and _looks_like_property(rest):
            continue
        _merge_into(order, devices, mac, name=rest)
    return [devices[mac] for mac in order]


def parse_bluetoothctl_devices_output(text: str) -> list[BtDevice]:
    """Разобрать вывод :func:`build_devices_command` (секции DEVICES/PAIRED/CONNECTED).

    Если маркеров нет — работает как :func:`parse_bluetoothctl_devices`.
    """
    raw = strip_ansi(text)
    if _MARKER_DEVICES not in raw and _MARKER_PAIRED not in raw and _MARKER_CONNECTED not in raw:
        return parse_bluetoothctl_devices(raw)
    order: list[str] = []
    devices: dict[str, BtDevice] = {}
    section = ""
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped in (_MARKER_DEVICES, _MARKER_PAIRED, _MARKER_CONNECTED):
            section = stripped
            continue
        parsed = _device_from_line(stripped)
        if parsed is None:
            continue
        tag, mac, rest = parsed
        if tag in ("[CHG]", "[DEL]"):
            continue
        name = rest if rest and not _looks_like_property(rest) else ""
        _merge_into(
            order,
            devices,
            mac,
            name=name,
            paired=section == _MARKER_PAIRED,
            connected=section == _MARKER_CONNECTED,
        )
    return [devices[mac] for mac in order]


def parse_bluetoothctl_show(text: str) -> BtController:
    """Разобрать вывод ``bluetoothctl show`` в :class:`BtController`."""
    controller = BtController()
    for raw_line in strip_ansi(text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _CONTROLLER_LINE_RE.match(line)
        if match:
            if not controller.address:
                controller.address = match.group(1).upper()
                extra = (match.group(2) or "").strip()
                if extra and not controller.name:
                    controller.name = extra
            continue
        prop = _PROPERTY_RE.match(line)
        if not prop:
            continue
        key = prop.group(1).strip().lower()
        value = prop.group(2).strip()
        if key == "name":
            controller.name = value
        elif key == "alias":
            controller.alias = value
        elif key == "powered":
            controller.powered = bool(parse_yes_no(value))
        elif key == "discoverable":
            controller.discoverable = bool(parse_yes_no(value))
        elif key == "discovering":
            controller.discovering = bool(parse_yes_no(value))
        elif key == "pairable":
            controller.pairable = bool(parse_yes_no(value))
    return controller


def parse_bluetoothctl_info(text: str) -> BtDevice:
    """Разобрать вывод ``bluetoothctl info <MAC>`` в :class:`BtDevice`."""
    device = BtDevice(mac="")
    for raw_line in strip_ansi(text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parsed = _device_from_line(line)
        if parsed is not None:
            _tag, mac, rest = parsed
            if not device.mac:
                device.mac = mac
                if rest and not _looks_like_property(rest) and not device.name:
                    device.name = rest
            continue
        prop = _PROPERTY_RE.match(line)
        if not prop:
            continue
        key = prop.group(1).strip().lower()
        value = prop.group(2).strip()
        if key == "name":
            device.name = value
        elif key == "alias":
            device.alias = value
        elif key == "paired":
            device.paired = bool(parse_yes_no(value))
        elif key == "trusted":
            device.trusted = bool(parse_yes_no(value))
        elif key == "connected":
            device.connected = bool(parse_yes_no(value))
    return device


def parse_scan_output(text: str) -> list[BtDevice]:
    """Разобрать поток сканирования (``[NEW] Device …`` / ``[CHG] Device … Name: …``)."""
    order: list[str] = []
    devices: dict[str, BtDevice] = {}
    for raw_line in strip_ansi(text).splitlines():
        parsed = _device_from_line(raw_line)
        if parsed is None:
            continue
        tag, mac, rest = parsed
        if tag == "[DEL]":
            continue
        if tag == "[CHG]":
            prop = _PROPERTY_RE.match(rest)
            if prop and prop.group(1).strip().lower() in ("name", "alias"):
                value = prop.group(2).strip()
                if value:
                    _merge_into(
                        order,
                        devices,
                        mac,
                        name=value if prop.group(1).strip().lower() == "name" else "",
                        alias=value if prop.group(1).strip().lower() == "alias" else "",
                    )
            continue
        if rest and _looks_like_property(rest):
            continue
        _merge_into(order, devices, mac, name=rest)
    return [devices[mac] for mac in order]


def merge_devices(base: list[BtDevice], extra: list[BtDevice]) -> list[BtDevice]:
    """Объединить списки устройств по MAC (флаги OR, имя из первого непустого)."""
    order: list[str] = []
    merged: dict[str, BtDevice] = {}
    for source in (base, extra):
        for item in source:
            mac = str(item.mac or "").upper()
            if not mac:
                continue
            target = _merge_into(order, merged, mac, name=item.name, alias=item.alias)
            if item.paired:
                target.paired = True
            if item.connected:
                target.connected = True
                target.paired = True
            if item.trusted:
                target.trusted = True
    return [merged[mac] for mac in order]


# ---------------------------------------------------------------------------
# Построители команд
# ---------------------------------------------------------------------------

def _ctl(args: str) -> str:
    return f"{REMOTE_ENV_PREFIX}bluetoothctl {args}"


def build_show_command() -> str:
    """Команда ``bluetoothctl show``."""
    return _ctl("show")


def build_power_command(on: bool) -> str:
    """Команда ``bluetoothctl power on|off``."""
    return _ctl("power on" if on else "power off")


def build_devices_command(paired_only: bool = False) -> str:
    """Команда списка устройств.

    При ``paired_only=True`` — ``bluetoothctl devices Paired``. Иначе один
    shell-вызов собирает все устройства, а также списки Paired и Connected
    (секции ``@@DEVICES@@`` / ``@@PAIRED@@`` / ``@@CONNECTED@@``).
    """
    if paired_only:
        return _ctl("devices Paired")
    return (
        f"{REMOTE_ENV_PREFIX}"
        f"printf '{_MARKER_DEVICES}\\n'; bluetoothctl devices 2>/dev/null; "
        f"printf '{_MARKER_PAIRED}\\n'; bluetoothctl devices Paired 2>/dev/null; "
        f"printf '{_MARKER_CONNECTED}\\n'; bluetoothctl devices Connected 2>/dev/null"
    )


def build_info_command(mac: str) -> str:
    """Команда ``bluetoothctl info <MAC>``."""
    return _ctl(f"info {shlex_quote_mac(mac)}")


def shlex_quote_mac(mac: str) -> str:
    """Проверить и вернуть MAC (без кавычек — символы ``:`` безопасны в shell)."""
    return normalize_mac(mac)


def build_scan_command(seconds: float = SCAN_TIMEOUT) -> str:
    """Команда сканирования с таймаутом: ``bluetoothctl --timeout 8 scan on``."""
    if isinstance(seconds, bool):
        raise ValueError(f"Некорректный таймаут сканирования: {seconds!r}")
    try:
        value = float(seconds)
    except (TypeError, ValueError):
        raise ValueError(f"Некорректный таймаут сканирования: {seconds!r}") from None
    if not (1.0 <= value <= 60.0):
        raise ValueError(f"Таймаут сканирования должен быть от 1 до 60 с, получено {seconds!r}")
    text = str(int(value)) if value.is_integer() else f"{value:g}"
    return _ctl(f"--timeout {text} scan on")


def build_scan_off_command() -> str:
    """Команда остановки сканирования ``bluetoothctl scan off``."""
    return _ctl("scan off")


def build_connect_command(mac: str) -> str:
    """Команда ``bluetoothctl connect <MAC>``."""
    return _ctl(f"connect {shlex_quote_mac(mac)}")


def build_disconnect_command(mac: str) -> str:
    """Команда ``bluetoothctl disconnect <MAC>``."""
    return _ctl(f"disconnect {shlex_quote_mac(mac)}")


def build_remove_command(mac: str) -> str:
    """Команда ``bluetoothctl remove <MAC>``."""
    return _ctl(f"remove {shlex_quote_mac(mac)}")


# ---------------------------------------------------------------------------
# Выполнение на Deck
# ---------------------------------------------------------------------------

def _failure_details(result: Any) -> str:
    cleaned = strip_ansi(result.stdout or "")
    stderr = strip_ansi(result.stderr or "")
    details = (stderr.strip() or cleaned.strip())
    if not details:
        details = f"код возврата {result.exit_code}"
    return details


def _ctl_failed(result: Any, cleaned_stdout: str) -> bool:
    if result.exit_code != 0:
        return True
    lowered = (cleaned_stdout or "").lower()
    stderr_low = strip_ansi(result.stderr or "").lower()
    markers = ("failed to ", "no default controller", "not available", "not found")
    return any(marker in lowered or marker in stderr_low for marker in markers)


def _run_ctl(ssh: DeckSSH, command: str, action: str, timeout: float = _CMD_TIMEOUT) -> str:
    result = ssh.exec(command, timeout=timeout)
    cleaned = strip_ansi(result.stdout or "")
    if _ctl_failed(result, cleaned):
        raise DeckSSHError(f"Bluetooth: не удалось {action}: {_failure_details(result)}")
    return cleaned


def fetch_controller(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> BtController:
    """Получить состояние контроллера Bluetooth (``bluetoothctl show``).

    Если контроллера нет или команда не удалась, возвращается пустой
    :class:`BtController` (``available == False``).
    """
    result = ssh.exec(build_show_command(), timeout=timeout)
    return parse_bluetoothctl_show(result.stdout or "")


def fetch_devices(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> list[BtDevice]:
    """Получить список известных устройств Bluetooth с флагами paired/connected."""
    result = ssh.exec(build_devices_command(), timeout=timeout)
    stdout = result.stdout or ""
    if result.exit_code != 0 and not stdout.strip():
        return []
    return parse_bluetoothctl_devices_output(stdout)


def set_power(ssh: DeckSSH, on: bool, timeout: float = _CMD_TIMEOUT) -> None:
    """Включить (``True``) или выключить (``False``) адаптер Bluetooth."""
    action = "включить Bluetooth" if on else "выключить Bluetooth"
    _run_ctl(ssh, build_power_command(bool(on)), action, timeout=timeout)


def power_on(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> None:
    """Включить Bluetooth."""
    set_power(ssh, True, timeout=timeout)


def power_off(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> None:
    """Выключить Bluetooth."""
    set_power(ssh, False, timeout=timeout)


def scan(ssh: DeckSSH, seconds: float = SCAN_TIMEOUT) -> list[BtDevice]:
    """Просканировать эфир ``seconds`` секунд и вернуть объединённый список устройств."""
    command = build_scan_command(seconds)  # ValueError на некорректный таймаут
    timeout = max(_CMD_TIMEOUT, float(seconds) + 10.0)
    result = ssh.exec(command, timeout=timeout)
    cleaned = strip_ansi(result.stdout or "")
    lowered = (cleaned + "\n" + strip_ansi(result.stderr or "")).lower()
    if "no default controller" in lowered or "no controller available" in lowered:
        raise DeckSSHError(f"Bluetooth: не удалось выполнить сканирование: {_failure_details(result)}")
    found = parse_scan_output(cleaned)
    known = fetch_devices(ssh)
    return merge_devices(known, found)


def scan_off(ssh: DeckSSH, timeout: float = _CMD_TIMEOUT) -> None:
    """Остановить сканирование Bluetooth."""
    _run_ctl(ssh, build_scan_off_command(), "остановить сканирование", timeout=timeout)


def connect_device(ssh: DeckSSH, mac: str, timeout: float = _CONNECT_TIMEOUT) -> None:
    """Подключиться к устройству по MAC-адресу."""
    normalized = normalize_mac(mac)
    _run_ctl(
        ssh,
        build_connect_command(normalized),
        f"подключиться к {normalized}",
        timeout=timeout,
    )


def disconnect_device(ssh: DeckSSH, mac: str, timeout: float = _CONNECT_TIMEOUT) -> None:
    """Отключиться от устройства по MAC-адресу."""
    normalized = normalize_mac(mac)
    _run_ctl(
        ssh,
        build_disconnect_command(normalized),
        f"отключиться от {normalized}",
        timeout=timeout,
    )


def remove_device(ssh: DeckSSH, mac: str, timeout: float = _CONNECT_TIMEOUT) -> None:
    """Удалить (забыть) спаренное устройство по MAC-адресу."""
    normalized = normalize_mac(mac)
    _run_ctl(
        ssh,
        build_remove_command(normalized),
        f"удалить {normalized}",
        timeout=timeout,
    )
