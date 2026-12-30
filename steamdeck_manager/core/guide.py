"""Встроенный справочник и чек-лист по Steam Deck (русский язык).

Чистый модуль без PySide6: структурированный контент, поиск по разделам и
хранение отметок чек-листа в :class:`SettingsStore` под ключом
``guide_checklist`` (словарь ``id пункта → bool``).

Публичный API:
    ``GUIDE_SECTIONS`` — кортеж разделов :class:`GuideSection`;
    ``search_guide(query, category=None)`` — поиск без учёта регистра по
    заголовку, тексту и тегам (все слова запроса должны встретиться);
    ``get_checklist(store)`` / ``set_checklist_item(store, item_id, checked)`` /
    ``set_checklist(store, state)`` / ``reset_checklist(store)``;
    ``progress(store)`` → ``(выполнено, всего)``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

__all__ = [
    "GuideItem",
    "GuideSection",
    "GUIDE_SECTIONS",
    "CHECKLIST_KEY",
    "GUIDE_CHECKLIST_KEY",
    "list_sections",
    "get_section",
    "all_items",
    "all_tags",
    "search_guide",
    "get_checklist",
    "load_checklist",
    "set_checklist_item",
    "set_checklist",
    "reset_checklist",
    "progress",
]

#: Ключ в SettingsStore со словарём ``{id пункта: bool}``.
CHECKLIST_KEY = "guide_checklist"
GUIDE_CHECKLIST_KEY = CHECKLIST_KEY


@dataclass(frozen=True)
class GuideItem:
    """Пункт чек-листа с неизменным идентификатором."""

    id: str
    text: str


@dataclass(frozen=True)
class GuideSection:
    """Раздел справочника."""

    id: str
    title: str
    body: str
    tags: tuple[str, ...]
    items: tuple[GuideItem, ...]


# ---------------------------------------------------------------------------
# Встроенный контент
# ---------------------------------------------------------------------------

GUIDE_SECTIONS: tuple[GuideSection, ...] = (
    GuideSection(
        id="first_steps",
        title="Первые шаги",
        tags=("старт", "начало", "первый запуск", "wi-fi", "wifi", "обновление", "steamos", "deckdeck", "setup"),
        body=(
            "Знакомство со Steam Deck занимает немного времени — главное не торопиться и сразу привести систему в порядок.\n"
            "\n"
            "1. Зарядите консоль: для первого включения нужен заряд хотя бы 20–30 %. Используйте комплектный блок питания USB-C.\n"
            "2. Включите Deck, выберите язык и подключитесь к домашней сети Wi-Fi (5 ГГц предпочтительнее — загрузки идут быстрее).\n"
            "3. Дайте SteamOS установить обновления: «Настройки → Система → Обновление ПО». После обновления консоль может перезагрузиться.\n"
            "4. Войдите в аккаунт Steam или создайте новый. Библиотека игр подтянется автоматически.\n"
            "5. Проверьте, что в «Настройки → Система → Обновления» включён канал стабильных версий — так меньше сюрпризов.\n"
            "6. Установите на компьютер DeckDeck и подключитесь к Deck по SSH (см. раздел «SSH и подключение»).\n"
            "\n"
            "Совет: первые дни держите Deck на зарядке при обновлениях — SteamOS не любит прерывать установку обновлений при низком заряде."
        ),
        items=(
            GuideItem("first_steps.charge", "Зарядить Steam Deck до 20–30 % перед первым включением"),
            GuideItem("first_steps.wifi", "Подключиться к Wi-Fi 5 ГГц"),
            GuideItem("first_steps.update", "Установить обновления SteamOS"),
            GuideItem("first_steps.steam_login", "Войти в аккаунт Steam"),
            GuideItem("first_steps.install_deckdeck", "Установить DeckDeck на компьютер"),
            GuideItem("first_steps.first_connect", "Выполнить первое подключение к Deck"),
        ),
    ),
    GuideSection(
        id="ssh",
        title="SSH и подключение",
        tags=("ssh", "подключение", "соединение", "ip", "адрес", "порт", "22", "ключ", "пароль", "профиль", "steamdeck.local", "разработчик", "developer"),
        body=(
            "DeckDeck управляет Steam Deck по SSH — через него выполняются команды, передача файлов и диагностика.\n"
            "\n"
            "Как включить SSH на Deck:\n"
            "1. Откройте «Настройки → Система → Для разработчиков» (если раздела нет, сначала включите режим разработчика в «Настройки → Система → Сведения о системе»).\n"
            "2. Включите «SSH» и при желании задайте пароль пользователя deck командой «Задать пароль».\n"
            "3. Узнайте адрес Deck: в игровом режиме «Настройки → Интернет → Свойства сети», в режиме рабочего стола — иконка сети. Обычно подходит имя steamdeck.local, но надёжнее указать IP-адрес.\n"
            "\n"
            "Подключение в DeckDeck:\n"
            "• Пользователь по умолчанию — deck, порт — 22.\n"
            "• Можно хранить пароль (шифруется средствами Windows DPAPI) или использовать SSH-ключ.\n"
            "• Профили подключения сохраняются отдельно — удобно для нескольких Deck или сетей.\n"
            "\n"
            "Если соединение не устанавливается: проверьте, что компьютер и Deck в одной сети, SSH действительно включён, а IP не изменился после перезагрузки роутера. Роутер может выдавать Deck новый адрес — тогда снова посмотрите IP или настройте статическую привязку по MAC."
        ),
        items=(
            GuideItem("ssh.developer_mode", "Включить режим разработчика на Deck"),
            GuideItem("ssh.enable", "Включить SSH в настройках для разработчиков"),
            GuideItem("ssh.password", "Задать пароль пользователя deck"),
            GuideItem("ssh.find_ip", "Узнать IP-адрес или hostname Deck"),
            GuideItem("ssh.profile", "Создать профиль подключения в DeckDeck"),
            GuideItem("ssh.test", "Проверить подключение и статус устройства"),
        ),
    ),
    GuideSection(
        id="games_proton",
        title="Игры и Proton",
        tags=("игры", "proton", "протон", "proton ge", "ge-proton", "совместимость", "fps", "tdp", "настройки", "пресеты", "gamemode", "gamescope", "deck verified", "производительность"),
        body=(
            "Windows-игры на Steam Deck запускаются через Proton — переводчик слоёв Windows API в Linux.\n"
            "\n"
            "• Стандартный Proton выбирается в «Свойства игры → Совместимость». Если игра не запускается, попробуйте Proton Experimental или GE-Proton.\n"
            "• Файлы совместимости и сохранения Windows-игр лежат в префиксе: ~/.steam/steam/steamapps/compatdata/<AppID>/pfx. Не удаляйте этот каталог вручную, если не хотите потерять сохранения.\n"
            "• Ограничение FPS и TDP (кнопка «…» → батарея) снижают нагрев и шум вентилятора. Для тяжёлых игр начните с 30–40 FPS и TDP 10–12 Вт.\n"
            "• Параметры запуска в Steam (например, gamemoderun %command%) помогают для отдельных игр, но не добавляйте их всем подряд.\n"
            "• В DeckDeck смотрите отчёты сообщества (Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS) и пресеты настроек в диалоге «FPS и настройки» — их можно применить без запуска игры.\n"
            "• Включите FPS-метр в «Мониторинге», чтобы собирать собственные замеры и понимать, где не хватает производительности.\n"
            "\n"
            "Если игра вылетает: проверьте целостность файлов в Steam, смените версию Proton, попробуйте удалить только файлы совместимости (сохранения в Steam Cloud останутся, локальные — нет)."
        ),
        items=(
            GuideItem("games_proton.check_proton", "Проверить версию Proton для игры в свойствах Steam"),
            GuideItem("games_proton.fps_limit", "Настроить ограничение FPS и TDP под игру"),
            GuideItem("games_proton.fps_meter", "Включить FPS-метр в «Мониторинге» DeckDeck"),
            GuideItem("games_proton.reports", "Посмотреть отчёты сообщества в «FPS и настройках»"),
            GuideItem("games_proton.preset", "Применить подходящий пресет настроек"),
            GuideItem("games_proton.backup_saves", "Убедиться, что сохранения игры в Steam Cloud или сохранены вручную"),
        ),
    ),
    GuideSection(
        id="non_steam",
        title="Ярлыки Non-Steam",
        tags=("non-steam", "nonsteam", "ярлык", "ярлыки", "сторонние", "appid", "shortcuts.vdf", "steamgriddb", "обложка", "epic", "gog", "лаунчер"),
        body=(
            "Игры и лаунчеры вне Steam (Epic Games, GOG, Battle.net, старые игры) добавляются в библиотеку как ярлыки Non-Steam.\n"
            "\n"
            "1. В режиме рабочего стола Steam выберите «Игры → Добавить стороннюю игру…» и укажите исполняемый файл.\n"
            "2. Для каждого ярлыка задайте совместимость: «Свойства → Совместимость → Использовать Proton». Без этого Windows-игра может не запуститься.\n"
            "3. Ярлыки хранятся в ~/.steam/steam/userdata/<ID>/config/shortcuts.vdf. Не редактируйте файл вручную при запущенном Steam.\n"
            "4. DeckDeck показывает ярлыки Non-Steam вместе с остальными играми. Чтобы для них работали отчёты сообщества и пресеты, сопоставьте ярлык с игрой Steam по AppID в диалоге «FPS и настройки».\n"
            "5. Обложки и баннеры можно загрузить из SteamGridDB — DeckDeck умеет искать и раскладывать арт в нужные папки.\n"
            "\n"
            "Совет: если лаунчер (например, Epic) установлен внутри отдельного префикса, запускайте игры через него, а ярлык создавайте на сам лаунчер."
        ),
        items=(
            GuideItem("non_steam.add", "Добавить стороннюю игру или лаунчер в Steam"),
            GuideItem("non_steam.proton", "Включить Proton в свойствах ярлыка Non-Steam"),
            GuideItem("non_steam.appid_map", "Сопоставить ярлык с Steam AppID в DeckDeck"),
            GuideItem("non_steam.cover", "Загрузить обложку из SteamGridDB"),
            GuideItem("non_steam.shortcuts_backup", "Сохранить резервную копию shortcuts.vdf"),
        ),
    ),
    GuideSection(
        id="maintenance",
        title="Обслуживание и батарея",
        tags=("обслуживание", "батарея", "аккумулятор", "зарядка", "нагрев", "температура", "вентилятор", "хранение", "диск", "ssd", "trim", "fstrim", "шейдеры", "shader", "уход"),
        body=(
            "Steam Deck — компактный компьютер с аккумулятором и активным охлаждением; несколько привычек продлят ему жизнь.\n"
            "\n"
            "• Батарея: не держите Deck постоянно на 100 % под нагрузкой. Если играете от сети, включите ограничение заряда в BIOS/настройках (если доступно) или снимайте с зарядки после 80–90 %. Полный разряд до 0 % тоже вреден.\n"
            "• Температура: следите за CPU/GPU в «Мониторинге». Длительно выше 85–90 °C — повод снизить TDP или ограничить FPS. Не перекрывайте вентиляционные решётки.\n"
            "• Хранение: держите хотя бы 10–15 % свободного места на SSD — SteamOS и игры обновляются быстрее, а SSD изнашивается меньше. Чистите кэш шейдеров и старые загрузки в Steam.\n"
            "• Периодически перезагружайте Deck: после обновлений и установки игр это освобождает память и завершает фоновые задачи.\n"
            "• Если Deck долго лежит без дела, оставляйте заряд около 50 % и выключайте его полностью, а не в ждущем режиме.\n"
            "• Для очистки корпуса используйте сухую мягкую ткань; не лейте жидкость в решётки и порты.\n"
            "\n"
            "В DeckDeck на странице «Обслуживание» можно проверить состояние системы, а на «Диске» — найти крупные папки и лишние файлы."
        ),
        items=(
            GuideItem("maintenance.battery_care", "Не держать Deck постоянно на 100 % под нагрузкой"),
            GuideItem("maintenance.temps", "Проверять температуру CPU/GPU под нагрузкой"),
            GuideItem("maintenance.free_space", "Оставлять 10–15 % свободного места на SSD"),
            GuideItem("maintenance.reboot", "Перезагружать Deck после крупных обновлений"),
            GuideItem("maintenance.storage", "Проверить диск на крупные лишние файлы в DeckDeck"),
            GuideItem("maintenance.clean", "Протирать корпус сухой мягкой тканью"),
        ),
    ),
    GuideSection(
        id="emulators",
        title="Эмуляторы",
        tags=("эмуляторы", "эмулятор", "emudeck", "retroarch", "rom", "roms", "bios", "steam rom manager", "srm", "ретро", "консоли", "psp", "nes", "snes", "dolphin", "pcsx2"),
        body=(
            "Эмуляторы превращают Steam Deck в ретро-консоль: от NES и SNES до PSP, Dreamcast и PlayStation 2.\n"
            "\n"
            "1. Самый простой старт — EmuDeck: он устанавливает эмуляторы, настраивает управление и создаёт папки для ROM в ~/Emulation. DeckDeck показывает статус EmuDeck в «Инструментах Deck».\n"
            "2. Ромы кладите в соответствующие папки ~/Emulation/roms/<система>/roms (например, snes, psx, psp). Используйте только образы, которые вы вправе копировать.\n"
            "3. BIOS-файлы нужны некоторым системам (PlayStation, Dreamcast, GBA и др.) — кладите их в ~/Emulation/bios согласно инструкции EmuDeck.\n"
            "4. Steam ROM Manager добавляет игры эмуляторов в библиотеку Steam с обложками и отдельными ярлыками. Запускайте его после добавления новых ромов.\n"
            "5. Для эмуляторов тоже работает ограничение FPS/TDP, но для лёгких ретро-систем достаточно 5–7 Вт.\n"
            "\n"
            "Если игра не запускается: проверьте формат рома (например, .chd/.rvz предпочтительнее .iso/.bin), наличие BIOS и выбранное ядро RetroArch."
        ),
        items=(
            GuideItem("emulators.emudeck", "Установить EmuDeck и проверить статус в «Инструментах Deck»"),
            GuideItem("emulators.roms", "Разложить ROM по папкам ~/Emulation/roms"),
            GuideItem("emulators.bios", "Добавить необходимые BIOS-файлы"),
            GuideItem("emulators.srm", "Запустить Steam ROM Manager и добавить игры в Steam"),
            GuideItem("emulators.tdp", "Настроить TDP/FPS для эмуляторов"),
        ),
    ),
    GuideSection(
        id="security",
        title="Безопасность",
        tags=("безопасность", "пароль", "ключ", "ssh-ключ", "шифрование", "сеть", "firewall", "брандмауэр", "decky", "flatpak", "flathub", "фишинг", "приватность", "токен"),
        body=(
            "Steam Deck по умолчанию не защищён паролем в игровом режиме, а SSH даёт полный доступ к системе — стоит позаботиться о базовой безопасности.\n"
            "\n"
            "• Задайте надёжный пароль пользователя deck. Не используйте один и тот же пароль для Steam, почты и SSH.\n"
            "• Для постоянного подключения лучше подходит SSH-ключ (ed25519), чем пароль. Приватный ключ храните только на компьютере и не пересылайте его.\n"
            "• Если SSH не нужен постоянно, выключайте его в настройках для разработчиков. Не открывайте порт 22 в интернет (проброс на роутере) — для удалённого доступа используйте только доверенные средства вроде VPN.\n"
            "• Устанавливайте Decky Loader, плагины и Flatpak-приложения только из официальных источников (Flathub, страницы проектов). Проверяйте, что скачиваете.\n"
            "• DeckDeck не отправляет пароли и ключи в статистику, а отчёт «Сообщить о проблеме» автоматически скрывает пароли, токены и ключи.\n"
            "• Делайте резервные копии сохранений и важных файлов из домашней папки deck — перед экспериментами с префиксами Proton и системными настройками.\n"
            "\n"
            "Помните: любой плагин Decky Loader и любой скрипт с sudo-правами получает доступ к вашей системе и данным."
        ),
        items=(
            GuideItem("security.strong_password", "Задать надёжный пароль пользователя deck"),
            GuideItem("security.ssh_key", "Настроить SSH-ключ вместо пароля"),
            GuideItem("security.disable_ssh", "Выключать SSH, когда он не нужен"),
            GuideItem("security.no_port_forward", "Не открывать SSH-порт в интернет"),
            GuideItem("security.official_sources", "Устанавливать плагины и Flatpak только из официальных источников"),
            GuideItem("security.backups", "Сделать резервную копию сохранений и важных файлов"),
        ),
    ),
)

_ITEM_ORDER: tuple[str, ...] = tuple(item.id for section in GUIDE_SECTIONS for item in section.items)
_ITEM_IDS = frozenset(_ITEM_ORDER)
_ITEM_BY_ID: dict[str, GuideItem] = {
    item.id: item for section in GUIDE_SECTIONS for item in section.items
}
_SECTION_BY_ID: dict[str, GuideSection] = {section.id: section for section in GUIDE_SECTIONS}


# ---------------------------------------------------------------------------
# Поиск и доступ к разделам
# ---------------------------------------------------------------------------


def _normalize(text: Any) -> str:
    """Регистронезависимая нормализация (ё → е, схлопывание пробелов)."""
    return " ".join(str(text or "").casefold().replace("ё", "е").split())


def list_sections() -> tuple[GuideSection, ...]:
    """Все разделы справочника в порядке отображения."""
    return GUIDE_SECTIONS


def get_section(section_id: str) -> Optional[GuideSection]:
    """Раздел по идентификатору (или ``None``)."""
    return _SECTION_BY_ID.get(str(section_id or "").strip())


def all_items() -> list[GuideItem]:
    """Все пункты чек-листа (в порядке разделов)."""
    return list(_ITEM_BY_ID[i] for i in _ITEM_ORDER)


def all_tags() -> list[str]:
    """Все теги справочника без повторов (в порядке появления)."""
    seen: set[str] = set()
    out: list[str] = []
    for section in GUIDE_SECTIONS:
        for tag in section.tags:
            key = _normalize(tag)
            if key and key not in seen:
                seen.add(key)
                out.append(tag)
    return out


def _section_haystack(section: GuideSection) -> str:
    return _normalize(" ".join((section.title, section.body, " ".join(section.tags))))


def search_guide(query: Any, category: Optional[str] = None) -> list[GuideSection]:
    """Найти разделы по запросу (без учёта регистра) в заголовке, тексте и тегах.

    Запрос разбивается на слова; раздел подходит, только если в нём встретились
    все слова. ``category`` ограничивает поиск одним разделом (по ``id`` или
    точному заголовку); неизвестная категория → пустой список. Пустой запрос
    возвращает все разделы (с учётом категории).
    """
    sections: list[GuideSection] = list(GUIDE_SECTIONS)
    cat_raw = str(category or "").strip()
    if cat_raw:
        cat_norm = _normalize(cat_raw)
        sections = [
            s for s in sections
            if _normalize(s.id) == cat_norm or _normalize(s.title) == cat_norm
        ]
    tokens = [token for token in _normalize(query).split(" ") if token]
    if not tokens:
        return sections
    result: list[GuideSection] = []
    for section in sections:
        haystack = _section_haystack(section)
        if all(token in haystack for token in tokens):
            result.append(section)
    return result


# ---------------------------------------------------------------------------
# Чек-лист в SettingsStore
# ---------------------------------------------------------------------------


def _to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on", "да")
    return False


def get_checklist(store: Any) -> dict[str, bool]:
    """Текущее состояние чек-листа: ``{id: bool}`` для всех пунктов справочника."""
    state: dict[str, bool] = {item_id: False for item_id in _ITEM_ORDER}
    if store is None:
        return state
    try:
        raw = store.get(CHECKLIST_KEY, None)
    except Exception:  # noqa: BLE001
        return state
    if isinstance(raw, dict):
        for key, value in raw.items():
            item_id = str(key)
            if item_id in state:
                state[item_id] = _to_bool(value)
    return state


#: Псевдоним чтения состояния чек-листа.
load_checklist = get_checklist


def _save_checklist(store: Any, state: dict[str, bool]) -> None:
    if store is None:
        return
    payload = {item_id: bool(state.get(item_id, False)) for item_id in _ITEM_ORDER}
    try:
        store.set(CHECKLIST_KEY, payload)
    except Exception:  # noqa: BLE001
        pass


def set_checklist_item(store: Any, item_id: str, checked: bool) -> dict[str, bool]:
    """Отметить пункт чек-листа и сохранить состояние; вернуть новое состояние.

    Неизвестный идентификатор игнорируется (состояние не меняется).
    """
    state = get_checklist(store)
    key = str(item_id or "").strip()
    if key not in _ITEM_IDS:
        return state
    state[key] = bool(checked)
    _save_checklist(store, state)
    return state


def set_checklist(store: Any, state: Any) -> dict[str, bool]:
    """Заменить состояние чек-листа целиком (неизвестные id отбрасываются)."""
    clean: dict[str, bool] = {item_id: False for item_id in _ITEM_ORDER}
    if isinstance(state, dict):
        for key, value in state.items():
            item_id = str(key)
            if item_id in clean:
                clean[item_id] = _to_bool(value)
    _save_checklist(store, clean)
    return clean


def reset_checklist(store: Any) -> dict[str, bool]:
    """Снять все отметки чек-листа."""
    return set_checklist(store, {})


def progress(store: Any) -> tuple[int, int]:
    """Сколько пунктов чек-листа выполнено: ``(выполнено, всего)``."""
    state = get_checklist(store)
    total = len(_ITEM_ORDER)
    done = sum(1 for item_id in _ITEM_ORDER if state.get(item_id))
    return done, total
