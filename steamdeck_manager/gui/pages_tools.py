"""Страница «Инструменты»: хаб дополнительных возможностей DeckDeck.

Собирает в одном месте диалоги, не привязанные жёстко к одной из 12 основных
страниц: инструменты и настройки Deck, доктор, журнал, родительский контроль,
автоматизации, трекер прохождения, статистика, профили Steam, пульт, синхронизация
папок, диагностика контроллера, дерево процессов, плагины, макросы, справочник,
сообщение о проблеме, настройки интерфейса, калькулятор автономности, а также
переключатели виджета на рабочий стол и Discord Rich Presence.
"""

from __future__ import annotations

import traceback
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    PINK,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
)
from .widgets import Card, CheckBox, IconBadge, make_button, make_label, make_pixmap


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
        self.setMinimumHeight(70)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QFrame#HubTile { background-color: rgba(255,255,255,9); border: 1px solid rgba(255,255,255,22); border-radius: 12px; }"
            "QFrame#HubTile:hover { background-color: rgba(34,211,238,16); border: 1px solid rgba(34,211,238,110); }"
            "QFrame#HubTile:focus { border: 1px solid rgba(34,211,238,170); background-color: rgba(34,211,238,12); }"
        )
        self.setToolTip(f"{self._title}\n{self._description}")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)
        lay.addWidget(IconBadge(icon_name, accent, 34, 18), 0, Qt.AlignmentFlag.AlignVCenter)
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


#: Секции хаба: (id, заголовок, описание, иконка, акцент, [(key, title, description, icon, accent), ...])
HUB_SECTIONS: tuple[tuple[str, str, str, str, str, tuple[tuple[str, str, str, str, str], ...]], ...] = (
    (
        "deck",
        "Deck и система",
        "Инструменты, настройки, диагностика и обслуживание Steam Deck",
        "shield-check",
        CYAN,
        (
            ("deck_tools", "Инструменты Deck", "Decky Loader, Flatseal, Lutris, Heroic, MoonDeck, Chiaki, ProtonUp-Qt, EmuDeck, CryoUtilities", "package-open", CYAN),
            ("deck_settings", "Системные настройки Deck", "SSH, имя хоста, часовой пояс, локаль и пароль пользователя deck", "settings", CYAN),
            ("doctor", "Доктор Deck", "Проверка типовых проблем (SSH, Steam, Decky, звук, сеть, диск) и исправление в один клик", "shield-check", SUCCESS),
            ("journal", "Журнал системы", "journalctl с фильтрами по юниту, уровню, периоду и поиску", "terminal", TEXT2),
            ("parental", "Родительский контроль", "PIN на запуск игр, дневной лимит, время тишины и лимиты по играм", "lock", VIOLET),
            ("automation", "Автоматизации", "Правила «триггер → действие»: заряд, подключение, запуск игры", "bolt", WARNING),
        ),
    ),
    (
        "games",
        "Игры и аккаунты",
        "Прогресс, статистика, профили Steam и автономность",
        "gamepad",
        BLUE,
        (
            ("tracker", "Трекер прохождения", "Статусы «прохожу / пройдено / брошено», оценки, заметки и очередь «во что играть»", "star", WARNING),
            ("steam_stats", "Игровая статистика", "Наигранное время по играм, любимые игры и последние сессии", "activity", CYAN),
            ("steam_accounts", "Профили Steam на Deck", "Аккаунты в loginusers.vdf: активный, автологин и безопасное переключение", "user", VIOLET),
            ("autonomy", "Калькулятор автономности", "Сколько часов проживёт Deck при выбранном TDP и заряде батареи", "battery", SUCCESS),
        ),
    ),
    (
        "remote",
        "Пульт и связь",
        "Управление Deck с ПК, буфер обмена, Bluetooth и синхронизация",
        "cast",
        VIOLET,
        (
            ("remote_panel", "Пульт и медиа", "Медиа, яркость, громкость, уведомления, буфер обмена, Bluetooth, зарядка и скорость сети", "monitor", VIOLET),
            ("folder_sync", "Синхронизация папок", "Пары папок ПК ↔ Deck: двусторонняя синхронизация, расписание и исключения", "sync", CYAN),
        ),
    ),
    (
        "diagnostics",
        "Диагностика и железо",
        "Контроллер, экран, звук и процессы",
        "cpu",
        WARNING,
        (
            ("controller_test", "Контроллер и экран", "Живой тест кнопок, стиков, триггеров и касаний, вибрация, тест динамиков и битых пикселей", "gamepad", WARNING),
            ("process_tree", "Дерево процессов", "Иерархия процессов Deck: родитель → потомки, поиск и суммарная нагрузка", "cpu", CYAN),
        ),
    ),
    (
        "extensions",
        "Расширения и помощь",
        "Плагины, макросы, справочник, интерфейс и обратная связь",
        "puzzle",
        PINK,
        (
            ("plugins", "Плагины DeckDeck", "Расширения из папки plugins: свои действия на Deck, на ПК и ссылки", "puzzle", PINK),
            ("macros", "Макросы геймпада", "Запись и воспроизведение последовательностей кнопок виртуального геймпада", "play", CYAN),
            ("guide", "Справочник по Deck", "Пошаговые инструкции и чек-лист: SSH, Proton, ярлыки, эмуляторы, безопасность", "info", BLUE),
            ("report", "Сообщить о проблеме", "Собрать диагностический архив без паролей и открыть GitHub Issue", "alert", WARNING),
            ("preferences", "Настройки интерфейса", "Масштаб UI, размер шрифта, компактный режим, анимации и высокая контрастность", "settings", CYAN),
        ),
    ),
)


class ToolsPage(QWidget):
    """Хаб дополнительных инструментов DeckDeck."""

    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self.tiles: dict[str, HubTile] = {}
        self._toggle_loading = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 8, 24, 14)
        outer.setSpacing(0)

        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; } QScrollArea > QWidget > QWidget { background: transparent; }")
        scroll.viewport().setAutoFillBackground(False)

        content = QWidget()
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        v = QVBoxLayout(content)
        v.setContentsMargins(0, 0, 6, 0)
        v.setSpacing(10)

        for _sid, title, desc, icon_name, accent, items in HUB_SECTIONS:
            card = Card(padding=(14, 8, 14, 10), radius=16)
            head = QHBoxLayout()
            head.setSpacing(8)
            head.addWidget(IconBadge(icon_name, accent, 28, 15), 0, Qt.AlignmentFlag.AlignVCenter)
            hcol = QVBoxLayout()
            hcol.setSpacing(0)
            hcol.addWidget(make_label(title, 13, 600, TEXT))
            hcol.addWidget(make_label(desc, 11, 500, MUTED, wrap=True))
            head.addLayout(hcol, 1)
            card.body.addLayout(head)
            card.body.addSpacing(6)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(8)
            grid.setColumnStretch(0, 1)
            grid.setColumnStretch(1, 1)
            for idx, (key, t_title, t_desc, t_icon, t_accent) in enumerate(items):
                tile = HubTile(key, t_title, t_desc, t_icon, t_accent, card)
                tile.clicked.connect(self._open_key)
                grid.addWidget(tile, idx // 2, idx % 2)
                self.tiles[key] = tile
            card.body.addLayout(grid)
            v.addWidget(card)

        # --- интеграции: виджет на рабочий стол и Discord RPC
        integ = Card(padding=(14, 8, 14, 10), radius=16)
        ihead = QHBoxLayout()
        ihead.setSpacing(8)
        ihead.addWidget(IconBadge("monitor", SUCCESS, 28, 15), 0, Qt.AlignmentFlag.AlignVCenter)
        icol = QVBoxLayout()
        icol.setSpacing(0)
        icol.addWidget(make_label("Интеграции", 13, 600, TEXT))
        icol.addWidget(make_label("Мини-панель на рабочем столе Windows и статус в Discord", 11, 500, MUTED, wrap=True))
        ihead.addLayout(icol, 1)
        integ.body.addLayout(ihead)
        integ.body.addSpacing(4)
        self.chk_widget = CheckBox("Показывать виджет DeckDeck на рабочем столе")
        self.chk_widget.setToolTip("Компактная always-on-top панель с зарядом, температурой и режимом Deck")
        self.chk_widget.toggled.connect(self._on_widget_toggled)
        integ.body.addWidget(self.chk_widget)
        self.chk_discord = CheckBox("Discord Rich Presence: статус Deck в Discord")
        self.chk_discord.setToolTip("Показывает в Discord, что DeckDeck подключён к Steam Deck (нужен запущенный Discord)")
        self.chk_discord.toggled.connect(self._on_discord_toggled)
        integ.body.addWidget(self.chk_discord)
        discord_row = QHBoxLayout()
        discord_row.setSpacing(8)
        self.discord_id_edit = QLineEdit()
        self.discord_id_edit.setPlaceholderText("Discord Application ID (из discord.com/developers/applications)")
        self.discord_id_edit.setToolTip(
            "Application ID приложения Discord — нужен для отображения статуса DeckDeck в Discord"
        )
        self.discord_id_edit.editingFinished.connect(self._on_discord_id_committed)
        discord_row.addWidget(self.discord_id_edit, 1)
        self.btn_discord_id = make_button("Сохранить ID", "secondary", icon_name="save", icon_color=CYAN, icon_size=13, height=34)
        self.btn_discord_id.clicked.connect(lambda _c=False: self._on_discord_id_committed())
        discord_row.addWidget(self.btn_discord_id)
        integ.body.addLayout(discord_row)
        self.integration_hint = make_label(
            "Виджет можно перетаскивать по экрану; двойной клик возвращает окно DeckDeck. "
            "Discord RPC работает, только если Discord запущен на этом ПК.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        integ.body.addWidget(self.integration_hint)
        v.addWidget(integ)
        v.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)

        # ------------------------------------------------------------------ публичные действия
    def _games(self) -> list:
        provider = getattr(self.host, "games_provider", None)
        if callable(provider):
            try:
                return list(provider() or [])
            except Exception:
                return []
        page = getattr(self.host, "games_page", None)
        return list(getattr(page, "_all_games", []) or [])

    def _open_key(self, key: str) -> None:
        openers: dict[str, Callable[[], object]] = {
            "deck_tools": lambda: self._dialog("deck_tools_dialog", "DeckToolsDialog", (self, self.host)),
            "deck_settings": lambda: self._dialog("deck_settings_dialog", "DeckSettingsDialog", (self, self.host)),
            "doctor": lambda: self._dialog("doctor_dialog", "DoctorDialog", (self, self.host)),
            "journal": lambda: self._dialog("journal_dialog", "JournalDialog", (self, self.host)),
            "parental": lambda: self._dialog("parental_dialog", "ParentalDialog", (self, self.host)),
            "automation": lambda: self._dialog("automation_dialog", "AutomationDialog", (self, self.host)),
            "tracker": lambda: self._dialog("tracker_dialog", "TrackerDialog", (self, self.host, self._games())),
            "steam_stats": lambda: self._dialog("steam_stats_dialog", "SteamStatsDialog", (self, self.host, self._games())),
            "steam_accounts": lambda: self._dialog("steam_accounts_dialog", "SteamAccountsDialog", (self, self.host)),
            "autonomy": lambda: self._dialog("autonomy_dialog", "AutonomyDialog", (self, self.host)),
            "remote_panel": lambda: self._dialog("remote_panel_dialog", "RemotePanelDialog", (self, self.host)),
            "folder_sync": lambda: self._dialog("folder_sync_dialog", "FolderSyncDialog", (self, self.host)),
            "controller_test": lambda: self._dialog("controller_test_dialog", "ControllerTestDialog", (self, self.host)),
            "process_tree": lambda: self._dialog("process_tree_dialog", "ProcessTreeDialog", (self, self.host)),
            "plugins": lambda: self._dialog("plugins_dialog", "PluginsDialog", (self, self.host)),
            "macros": lambda: self._dialog("macros_dialog", "MacrosDialog", (self, self.host)),
            "guide": lambda: self._open_guide(),
            "report": lambda: self._open_report(),
            "preferences": lambda: self._open_preferences(),
        }
        opener = openers.get(key)
        if opener is None:
            return
        try:
            opener()
        except Exception:
            traceback.print_exc()
            try:
                self.host.msg_error("Инструменты", "Не удалось открыть инструмент — подробности в консоли.")
            except Exception:
                pass

    def _dialog(self, module_name: str, class_name: str, args: tuple):
        """Лениво импортировать и открыть модальный диалог."""
        import importlib

        module = importlib.import_module(f".{module_name}", package=__package__)
        cls = getattr(module, class_name)
        dlg = cls(*args)
        if hasattr(dlg, "exec"):
            return dlg.exec()
        return dlg

    def _open_guide(self) -> None:
        import importlib

        module = importlib.import_module(".guide_dialog", package=__package__)
        settings = getattr(self.host, "_settings", None)
        dlg = module.GuideDialog(self, settings=settings)
        if hasattr(dlg, "exec"):
            return dlg.exec()
        return dlg

    def _open_report(self) -> None:
        import importlib

        module = importlib.import_module(".report_problem_dialog", package=__package__)
        kwargs: dict = {}
        settings = getattr(self.host, "_settings", None)
        if settings is not None:
            kwargs["settings"] = settings
        if bool(getattr(self.host, "connected", False)) and isinstance(getattr(self.host, "status", None), dict):
            kwargs["deck_status"] = dict(self.host.status or {})
        profiles = getattr(self.host, "profiles", None)
        if profiles:
            kwargs["profiles"] = list(profiles)
        usage_store = getattr(self.host, "_usage_store", None)
        if usage_store is not None:
            kwargs["usage_store"] = usage_store
        dlg = module.ReportProblemDialog(self, **kwargs)
        if hasattr(dlg, "exec"):
            return dlg.exec()
        return dlg

    def _open_preferences(self) -> None:
        import importlib

        from steamdeck_manager.core.settings import SettingsStore
        from steamdeck_manager.core.ui_prefs import load_ui_prefs, save_ui_prefs

        store = getattr(self.host, "_settings", None) or SettingsStore()
        apply = getattr(self.host, "apply_ui_prefs", None)
        current = load_ui_prefs(store)
        module = importlib.import_module(".preferences_dialog", package=__package__)
        dlg = module.PreferencesDialog(self, current, settings=store, persist=False)
        dlg.exec()
        if getattr(dlg, "is_accepted", lambda: False)():
            prefs = dlg.current_prefs() if callable(getattr(dlg, "current_prefs", None)) else current
            save_ui_prefs(store, prefs)
            if callable(apply):
                apply(prefs)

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
            getter = getattr(self.host, "discord_client_id", None)
            if callable(getter):
                try:
                    current_id = str(getter() or "")
                except Exception:
                    current_id = ""
                if not self.discord_id_edit.hasFocus():
                    self.discord_id_edit.setText(current_id)
        finally:
            self._toggle_loading = False

    def _on_discord_id_committed(self) -> None:
        setter = getattr(self.host, "set_discord_client_id", None)
        if callable(setter):
            try:
                setter(self.discord_id_edit.text().strip())
            except Exception:
                traceback.print_exc()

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
