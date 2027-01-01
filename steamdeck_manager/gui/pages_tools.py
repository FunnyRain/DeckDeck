"""Страница «Инструменты»: компактный хаб расширений, справки и интеграций.

После редизайна 4.6.1/4.7 большая часть инструментов переехала на страницы
своей категории (Устройство, Обслуживание, Игры, Экран, Файлы, Сеть, Команды,
Процессы). В хабе остались только «Расширения» (Плагины DeckDeck, Макросы
геймпада), «Справка» (Справочник по Deck, Сообщить о проблеме), карточка
«Где что теперь» и компактная панель «Интеграции» (виджет и Discord RPC).

Все 19 обработчиков инструментов сохранены: :func:`open_tool` открывает любой
инструмент по ключу из любой страницы (кнопки на страницах-получателях и ссылки
«Где что теперь» используют этот же Helper).
"""

from __future__ import annotations

import importlib
import traceback
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from .theme import (
    BLUE,
    CYAN,
    MUTED,
    PINK,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
)
from .widgets import Card, CheckBox, IconBadge, make_label


class HubTile(QFrame):
    """Кликабельная плитка-инструмент с иконкой, заголовком и описанием."""

    clicked = Signal(str)

    def __init__(
        self,
        key: str,
        title: str,
        description: str,
        icon_name: str,
        accent: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.key = str(key)
        self._title = tr(title)
        self._description = tr(description)
        self.setObjectName("HubTile")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMinimumHeight(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QFrame#HubTile { background-color: rgba(255,255,255,9); border: 1px solid rgba(255,255,255,22); border-radius: 12px; }"
            "QFrame#HubTile:hover { background-color: rgba(34,211,238,16); border: 1px solid rgba(34,211,238,110); }"
            "QFrame#HubTile:focus { border: 1px solid rgba(34,211,238,170); background-color: rgba(34,211,238,12); }"
        )
        self.setToolTip(f"{self._title}\n{self._description}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(10)
        lay.addWidget(IconBadge(icon_name, accent, 32, 17), 0, Qt.AlignmentFlag.AlignVCenter)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title_label = make_label(self._title, 13, 600, TEXT)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        col.addWidget(self.title_label)
        self.desc_label = make_label(self._description, 11, 500, MUTED, wrap=True)
        self.desc_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.desc_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.desc_label)
        lay.addLayout(col, 1)
        arrow = make_label("›", 20, 600, TEXT2)
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.key)
            event.accept()
            return
        super().keyPressEvent(event)


class WhereRow(QFrame):
    """Строка-ссылка в карточке «Где что теперь»: открывает страницу-получатель."""

    clicked = Signal(str)

    def __init__(self, what: str, where: str, page_key: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.page_key = str(page_key)
        self._what = tr(what)
        self._where = tr(where)
        self.setObjectName("WhereRow")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip(tr(f"Открыть: {where}"))
        self.setStyleSheet(
            "QFrame#WhereRow { background: transparent; border-radius: 6px; }"
            "QFrame#WhereRow:hover { background-color: rgba(34,211,238,14); }"
            "QFrame#WhereRow:focus { border: 1px solid rgba(34,211,238,120); }"
        )
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 2, 6, 2)
        lay.setSpacing(6)
        self.what_label = make_label(self._what, 11, 500, TEXT2)
        self.what_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.what_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        lay.addWidget(self.what_label, 1)
        arrow = make_label("→", 11, 600, MUTED)
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(arrow, 0)
        self.where_label = make_label(self._where, 11, 600, CYAN)
        self.where_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(self.where_label, 0)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self.page_key)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit(self.page_key)
            event.accept()
            return
        super().keyPressEvent(event)


#: Полный реестр 19 инструментов: ключ → (название, описание, иконка, акцент).
#: Используется обработчиками :func:`open_tool`, карточкой «Где что теперь» и тестами.
TOOL_INFO: dict[str, tuple[str, str, str, str]] = {
    "deck_tools": ("Инструменты Deck", "Decky Loader, Flatseal, Lutris, Heroic, MoonDeck, Chiaki, ProtonUp-Qt, EmuDeck, CryoUtilities", "package-open", CYAN),
    "deck_settings": ("Системные настройки Deck", "SSH, имя хоста, часовой пояс, локаль и пароль пользователя deck", "settings", CYAN),
    "doctor": ("Доктор Deck", "Проверка типовых проблем (SSH, Steam, Decky, звук, сеть, диск) и исправление в один клик", "shield-check", SUCCESS),
    "journal": ("Журнал системы", "journalctl с фильтрами по юниту, уровню, периоду и поиску", "terminal", TEXT2),
    "parental": ("Родительский контроль", "PIN на запуск игр, дневной лимит, время тишины и лимиты по играм", "lock", VIOLET),
    "automation": ("Автоматизации", "Правила «триггер → действие»: заряд, подключение, запуск игры", "bolt", WARNING),
    "tracker": ("Трекер прохождения", "Статусы «прохожу / пройдено / брошено», оценки, заметки и очередь «во что играть»", "star", WARNING),
    "steam_stats": ("Игровая статистика", "Наигранное время по играм, любимые игры и последние сессии", "activity", CYAN),
    "steam_accounts": ("Профили Steam на Deck", "Аккаунты в loginusers.vdf: активный, автологин и безопасное переключение", "user", VIOLET),
    "autonomy": ("Калькулятор автономности", "Сколько часов проживёт Deck при выбранном TDP и заряде батареи", "battery", SUCCESS),
    "remote_panel": ("Пульт и медиа", "Медиа, яркость, громкость, уведомления, буфер обмена, Bluetooth, зарядка и скорость сети", "monitor", VIOLET),
    "folder_sync": ("Синхронизация папок", "Пары папок ПК ↔ Deck: двусторонняя синхронизация, расписание и исключения", "sync", CYAN),
    "controller_test": ("Контроллер и экран", "Живой тест кнопок, стиков, триггеров и касаний, вибрация, тест динамиков и битых пикселей", "gamepad", WARNING),
    "process_tree": ("Дерево процессов", "Иерархия процессов Deck: родитель → потомки, поиск и суммарная нагрузка", "cpu", CYAN),
    "plugins": ("Плагины DeckDeck", "Конструктор, импорт и шаринг расширений: действия на Deck, на ПК и ссылки", "puzzle", PINK),
    "macros": ("Макросы геймпада", "Запись и воспроизведение последовательностей кнопок виртуального геймпада", "play", CYAN),
    "guide": ("Справочник по Deck", "Пошаговые инструкции и чек-лист: SSH, Proton, ярлыки, эмуляторы, безопасность", "info", BLUE),
    "report": ("Сообщить о проблеме", "Собрать диагностический архив без паролей и открыть GitHub Issue", "alert", WARNING),
    "preferences": ("Оформление и интерфейс", "Темы, акценты, масштаб UI, размер шрифта, компактный режим и анимации", "settings", CYAN),
}

#: Секции компактного хаба: (id, заголовок, описание, иконка, акцент, ключи плиток).
HUB_SECTIONS: tuple[tuple[str, str, str, str, str, tuple[str, ...]], ...] = (
    (
        "extensions",
        "Расширения",
        "Плагины и макросы — то, что расширяет саму программу",
        "puzzle",
        PINK,
        ("plugins", "macros"),
    ),
    (
        "help",
        "Справка",
        "Руководство по Deck и обратная связь",
        "info",
        BLUE,
        ("guide", "report"),
    ),
)

#: «Где что теперь»: (что, куда, ключ страницы PAGES). 12 ссылок-переходов.
WHERE_LINKS: tuple[tuple[str, str, str], ...] = (
    ("Доктор Deck, Журнал", "Обслуживание", "health"),
    ("Автономность, Зарядка, Bluetooth", "Устройство", "device"),
    ("Трекер, Статистика, Профили", "Игры", "games"),
    ("Синхронизация папок", "Файлы", "files"),
    ("Скорость интернета", "Сеть", "network"),
    ("Автоматизации", "Команды", "commands"),
    ("Пульт и медиа", "Экран", "screen"),
    ("Контроллер и экран", "Устройство", "device"),
    ("Дерево процессов", "Процессы", "processes"),
    ("Инструменты Deck", "Обслуживание", "health"),
    ("Настройки Deck", "Устройство", "device"),
    ("Настройки интерфейса и темы", "⋯", "preferences"),
)


# --------------------------------------------------------------------------- общий Helper
def _games_from_host(host) -> list:
    provider = getattr(host, "games_provider", None)
    if callable(provider):
        try:
            return list(provider() or [])
        except Exception:
            return []
    page = getattr(host, "games_page", None)
    return list(getattr(page, "_all_games", []) or [])


def _load_dialog(module_name: str, class_name: str):
    module = importlib.import_module(f".{module_name}", package=__package__)
    return getattr(module, class_name)


def _exec_dialog(dlg):
    if hasattr(dlg, "exec"):
        return dlg.exec()
    return dlg


def _open_preferences(host, parent=None) -> None:
    """Открыть «Оформление и интерфейс» через MainWindow, если он умеет, иначе напрямую."""
    opener = getattr(host, "open_preferences", None)
    if callable(opener):
        try:
            opener()
            return
        except Exception:
            traceback.print_exc()
    from ..core.settings import SettingsStore
    from ..core.ui_prefs import load_ui_prefs, save_ui_prefs

    store = getattr(host, "_settings", None) or SettingsStore()
    apply = getattr(host, "apply_ui_prefs", None)
    current = load_ui_prefs(store)
    cls = _load_dialog("preferences_dialog", "PreferencesDialog")
    dlg = cls(parent, current, settings=store, persist=False)
    dlg.exec()
    if getattr(dlg, "is_accepted", lambda: False)():
        prefs = dlg.current_prefs() if callable(getattr(dlg, "current_prefs", None)) else current
        save_ui_prefs(store, prefs)
        if callable(apply):
            apply(prefs)


def _open_report(host, parent=None) -> None:
    kwargs: dict = {}
    settings = getattr(host, "_settings", None)
    if settings is not None:
        kwargs["settings"] = settings
    if bool(getattr(host, "connected", False)) and isinstance(getattr(host, "status", None), dict):
        kwargs["deck_status"] = dict(host.status or {})
    profiles = getattr(host, "profiles", None)
    if profiles:
        kwargs["profiles"] = list(profiles)
    usage_store = getattr(host, "_usage_store", None)
    if usage_store is not None:
        kwargs["usage_store"] = usage_store
    cls = _load_dialog("report_problem_dialog", "ReportProblemDialog")
    return _exec_dialog(cls(parent, **kwargs))


def open_tool(host, key: str, parent: Optional[QWidget] = None, *, tab: str = "") -> object:
    """Открыть инструмент DeckDeck по ключу (общий Helper для страниц и хаба)."""
    key = str(key)
    opener: Optional[Callable[[], object]] = None
    if key == "remote_panel":
        cls = _load_dialog("remote_panel_dialog", "RemotePanelDialog")
        if tab:
            opener = lambda: _exec_dialog(cls(parent, host, initial_tab=tab))
        else:
            opener = lambda: _exec_dialog(cls(parent, host))
    elif key == "preferences":
        opener = lambda: _open_preferences(host, parent)
    elif key == "guide":
        def _guide():
            cls = _load_dialog("guide_dialog", "GuideDialog")
            return _exec_dialog(cls(parent, settings=getattr(host, "_settings", None)))
        opener = _guide
    elif key == "report":
        opener = lambda: _open_report(host, parent)
    elif key in ("tracker", "steam_stats"):
        module_name, class_name = (
            ("tracker_dialog", "TrackerDialog") if key == "tracker" else ("steam_stats_dialog", "SteamStatsDialog")
        )
        cls = _load_dialog(module_name, class_name)
        games = _games_from_host(host)
        opener = lambda: _exec_dialog(cls(parent, host, games))
    elif key in TOOL_INFO:
        module_name, class_name = {
            "deck_tools": ("deck_tools_dialog", "DeckToolsDialog"),
            "deck_settings": ("deck_settings_dialog", "DeckSettingsDialog"),
            "doctor": ("doctor_dialog", "DoctorDialog"),
            "journal": ("journal_dialog", "JournalDialog"),
            "parental": ("parental_dialog", "ParentalDialog"),
            "automation": ("automation_dialog", "AutomationDialog"),
            "steam_accounts": ("steam_accounts_dialog", "SteamAccountsDialog"),
            "autonomy": ("autonomy_dialog", "AutonomyDialog"),
            "folder_sync": ("folder_sync_dialog", "FolderSyncDialog"),
            "controller_test": ("controller_test_dialog", "ControllerTestDialog"),
            "process_tree": ("process_tree_dialog", "ProcessTreeDialog"),
            "plugins": ("plugins_dialog", "PluginsDialog"),
            "macros": ("macros_dialog", "MacrosDialog"),
        }[key]
        cls = _load_dialog(module_name, class_name)
        opener = lambda: _exec_dialog(cls(parent, host))
    if opener is None:
        return None
    try:
        return opener()
    except Exception:
        traceback.print_exc()
        try:
            host.msg_error("Инструменты", "Не удалось открыть инструмент — подробности в консоли.")
        except Exception:
            pass
        return None


class ToolsPage(QWidget):
    """Компактный хаб расширений, справки и интеграций DeckDeck."""

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self.tiles: dict[str, HubTile] = {}
        self.where_rows: list[WhereRow] = []
        self._toggle_loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 8, 24, 14)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; } "
            "QScrollArea > QWidget > QWidget { background: transparent; }"
        )
        scroll.viewport().setAutoFillBackground(False)

        content = QWidget()
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(8)

        # --- две компактные секции: «Расширения» и «Справка» (4 плитки)
        for _sid, title, desc, icon_name, accent, keys in HUB_SECTIONS:
            card = Card(padding=(14, 8, 14, 9), radius=16)
            head = QHBoxLayout()
            head.setSpacing(8)
            head.addWidget(IconBadge(icon_name, accent, 26, 14), 0, Qt.AlignmentFlag.AlignVCenter)
            hcol = QVBoxLayout()
            hcol.setSpacing(0)
            hcol.addWidget(make_label(title, 13, 600, TEXT))
            hcol.addWidget(make_label(desc, 11, 500, MUTED, wrap=True))
            head.addLayout(hcol, 1)
            card.body.addLayout(head)
            card.body.addSpacing(5)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(6)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for idx, key in enumerate(keys):
                t_title, t_desc, t_icon, t_accent = TOOL_INFO[key]
                tile = HubTile(key, t_title, t_desc, t_icon, t_accent, card)
                tile.clicked.connect(self._open_key)
                grid.addWidget(tile, idx // 2, idx % 2)
                self.tiles[key] = tile
            card.body.addLayout(grid)
            v.addWidget(card)

        # --- «Где что теперь»: 12 ссылок-переходов на страницы-получатели
        where_card = Card(padding=(14, 8, 14, 8), radius=16)
        whead = QHBoxLayout()
        whead.setSpacing(8)
        whead.addWidget(IconBadge("compass" if False else "info", CYAN, 26, 14), 0, Qt.AlignmentFlag.AlignVCenter)
        wcol = QVBoxLayout()
        wcol.setSpacing(0)
        wcol.addWidget(make_label("Где что теперь", 13, 600, TEXT))
        wcol.addWidget(
            make_label(
                "Остальные инструменты переехали на страницы своей категории — нажмите, чтобы перейти",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        whead.addLayout(wcol, 1)
        where_card.body.addLayout(whead)
        where_card.body.addSpacing(3)
        wgrid = QGridLayout()
        wgrid.setContentsMargins(0, 0, 0, 0)
        wgrid.setHorizontalSpacing(14)
        wgrid.setVerticalSpacing(0)
        wgrid.setColumnStretch(0, 1)
        wgrid.setColumnStretch(1, 1)
        for idx, (what, where, page_key) in enumerate(WHERE_LINKS):
            row = WhereRow(what, where, page_key, where_card)
            row.clicked.connect(self._go_where)
            wgrid.addWidget(row, idx // 2, idx % 2)
            self.where_rows.append(row)
        where_card.body.addLayout(wgrid)
        v.addWidget(where_card)

        # --- «Интеграции»: компактная панель в одну строку (58 px)
        integ = Card(padding=(14, 8, 14, 8), radius=16)
        integ.setMinimumHeight(58)
        irow = QHBoxLayout()
        irow.setSpacing(14)
        irow.addWidget(IconBadge("monitor", SUCCESS, 26, 14), 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_widget = CheckBox("Виджет DeckDeck на рабочем столе")
        self.chk_widget.setToolTip("Компактная always-on-top панель с зарядом, температурой и режимом Deck")
        self.chk_widget.toggled.connect(self._on_widget_toggled)
        irow.addWidget(self.chk_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        self.chk_discord = CheckBox("Discord Rich Presence")
        self.chk_discord.setToolTip(
            "Показывает в Discord статус DeckDeck: сверху «Играет в <игра>» (или «Играет в Steam Deck»), "
            "ниже батарея и режим Deck, внизу кнопка «Установить DeckDeck». "
            "Нужен запущенный Discord на этом ПК; приложение Discord уже встроено в DeckDeck."
        )
        self.chk_discord.toggled.connect(self._on_discord_toggled)
        irow.addWidget(self.chk_discord, 0, Qt.AlignmentFlag.AlignVCenter)
        self.integration_hint = make_label(
            "RPC включён по умолчанию · ID встроен; галочка включает или выключает статус",
            11,
            500,
            MUTED,
        )
        self.integration_hint.setToolTip(
            "Виджет можно перетаскивать по экрану; двойной клик возвращает окно DeckDeck. "
            "Discord Rich Presence работает, только если Discord запущен на этом ПК; "
            "Application ID уже встроен в DeckDeck — галочка выше включает или выключает статус."
        )
        irow.addWidget(self.integration_hint, 1, Qt.AlignmentFlag.AlignVCenter)
        integ.body.addLayout(irow)
        v.addWidget(integ)
        v.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

    # ------------------------------------------------------------------ публичные действия
    def _games(self) -> list:
        return _games_from_host(self.host)

    def _open_key(self, key: str) -> None:
        open_tool(self.host, key, parent=self)

    def _go_where(self, page_key: str) -> None:
        if page_key == "preferences":
            self._open_key("preferences")
            return
        if page_key == "games" and hasattr(self.host, "games_page"):
            try:
                self.host.games_page.set_install_tab(0)
            except Exception:
                pass
        go = getattr(self.host, "_go_to", None)
        if callable(go):
            try:
                from .app import PAGES

                if page_key in PAGES:
                    go(PAGES.index(page_key))
                    return
            except Exception:
                traceback.print_exc()
        # Fallback для тестов/заглушек: открыть ближайший инструмент страницы.
        fallback = {
            "health": "doctor",
            "device": "autonomy",
            "games": "tracker",
            "files": "folder_sync",
            "network": "remote_panel",
            "commands": "automation",
            "screen": "remote_panel",
            "processes": "process_tree",
        }.get(page_key, "")
        if fallback:
            self._open_key(fallback)

    # ------------------------------------------------------------------ интеграции
    def on_shown(self) -> None:
        self._sync_toggles()

    def _sync_toggles(self) -> None:
        self._toggle_loading = True
        try:
            enabled_widget = False
            getter = getattr(self.host, "desktop_widget_enabled", None)
            if callable(getter):
                try:
                    enabled_widget = bool(getter())
                except Exception:
                    enabled_widget = False
            self.chk_widget.setChecked(enabled_widget)
            enabled_discord = False
            getter = getattr(self.host, "discord_rpc_enabled", None)
            if callable(getter):
                try:
                    enabled_discord = bool(getter())
                except Exception:
                    enabled_discord = False
            self.chk_discord.setChecked(enabled_discord)
        finally:
            self._toggle_loading = False

    def _on_widget_toggled(self, checked: bool) -> None:
        if self._toggle_loading:
            return
        setter = getattr(self.host, "set_desktop_widget_enabled", None)
        if callable(setter):
            try:
                setter(bool(checked))
            except Exception:
                traceback.print_exc()

    def _on_discord_toggled(self, checked: bool) -> None:
        if self._toggle_loading:
            return
        setter = getattr(self.host, "set_discord_rpc_enabled", None)
        if callable(setter):
            try:
                setter(bool(checked))
            except Exception:
                traceback.print_exc()
