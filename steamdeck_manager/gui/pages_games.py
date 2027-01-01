"""Страница «Игры»: установленные игры Steam (поиск, сортировка, запуск) и вкладка «Установить на Deck»."""

from __future__ import annotations

import time
from typing import Optional

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QAction, QColor, QIcon, QPalette, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QGridLayout,  # noqa: F401
    QMenu,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..i18n import tr
from steamdeck_manager.core.appid_map import (
    clear_steam_appid,
    get_steam_appid,
    normalize_steam_appid,
    set_steam_appid,
)
from steamdeck_manager.core import (
    SGDBArt,
    SGDBGame,
    SettingsStore,
    SteamGame,
    SteamGridDBError,
    fetch_shortcut_stats,
    get_proton_mapping,
    launch_game,
    list_games,
    list_save_backups,
    list_steam_libraries,
    list_storage_devices,
    remote_uninstall,
    sgdb_fetch_art_pack,
    sgdb_search_games,
    sgdb_upload_art_pack,
    total_size,
)

from .common import format_date_short, format_mtime, format_size, plural_ru, shorten_text
from .dialogs import ask_text as _ask_text
from .covers import (
    STEAM_CAPSULE_URL,
    STEAM_HEADER_URL,
    CoverBanner,
    cover_loader,
    is_non_steam_appid,
    make_thumb_pixmap,
    read_local_cover,
)
from .game_perf_dialog import GamePerfDialog
from .pages_games_install import InstallView
from .saves_dialog import SavesDialog
from .steam_stats_dialog import SteamStatsPanel
from .sgdb_dialog import (
    SGDB_KEY_HINT,
    SGDB_KEY_SETTING,
    SGDB_RESTART_HINT,
    SteamGridDBDialog,
)
from .storage_widgets import (
    game_key,
    location_text,
    location_tooltip,
    mounted_devices,
    norm_remote_path,
    removable_game_keys,
)
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, font
from .transfer_dialog import TransferDialog
from .widgets import (
    Card,
    CheckBox,
    ComboBox,
    EmptyState,
    IconBadge,
    SegmentedControl,
    StatusChip,
    Tile,
    make_button,
    make_icon,
    make_label,
    make_search_edit,
    wrap_scroll,
)

#: Размер миниатюры обложки в списке игр (логические px, рисуется с DPR 2)
GAME_THUMB_W = 64
GAME_THUMB_H = 32
SGDB_HINT_NO_KEY = "Авто-обложка: укажите бесплатный API-ключ SteamGridDB"
SGDB_HINT_HAS_KEY = "Авто-обложка: ключ SteamGridDB сохранён — обложку можно загрузить из диалога"


class GameItem(QTreeWidgetItem):
    def __init__(self, game: SteamGame, icon: Optional[QIcon] = None) -> None:
        super().__init__(
            [
                game.name,
                format_size(game.size_bytes) if game.size_bytes else "—",
                format_date_short(game.last_updated),
                game.appid or "—",
            ]
        )
        self.game = game
        self.setIcon(0, icon if icon is not None else QIcon())
        # высота строки под миниатюру обложки 76×36 (без «прыжков» при загрузке)
        self.setSizeHint(0, QSize(220, 44))
        self.setTextAlignment(1, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        self.setTextAlignment(2, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter))
        self.setTextAlignment(3, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        tip = game.full_path or game.name
        if game.is_tool:
            tip = "Служебный компонент\n" + tip
        self.setToolTip(0, tip)
        if game.appid:
            self.setToolTip(3, game.appid)

    def __lt__(self, other) -> bool:
        if not isinstance(other, GameItem):
            return False
        tree = self.treeWidget()
        col = tree.sortColumn() if tree is not None else 0
        a, b = self.game, other.game
        if col == 1:
            return a.size_bytes < b.size_bytes
        if col == 2:
            return a.last_updated < b.last_updated
        if col == 3:
            return (int(a.appid) if a.appid.isdigit() else 0) < (
                int(b.appid) if b.appid.isdigit() else 0
            )
        return a.name.casefold() < b.name.casefold()


class GameItemDelegate(QStyledItemDelegate):
    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        from .theme import current_theme

        th = current_theme()
        col = index.column()
        if col == 0:
            color = th.text
        elif col == 1:
            color = th.text
        elif col == 2:
            color = th.text2
        else:
            color = th.muted
        option.palette.setColor(QPalette.ColorRole.Text, QColor(color))
        if option.state & QStyle.StateFlag.State_Selected:
            sel = QColor(th.selection_text)
            option.palette.setColor(QPalette.ColorRole.HighlightedText, sel)
            option.palette.setColor(QPalette.ColorRole.Text, sel)


class GamesPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._all_games: list[SteamGame] = []
        self._loading = False
        self._loaded = False
        self._detail_game: Optional[SteamGame] = None
        self._hltb_cache: dict = {}
        self._hltb_key: str = ""
        self._hltb_loading: bool = False
        self._hltb_result = None
        self._forecast_busy: bool = False
        self._deleting: bool = False
        self._launching = False
        self._updated_text = ""
        # --- v12: съёмные носители, библиотеки Steam, выбранный Proton
        self._devices: list = []
        self._devices_loaded = False
        self._libraries: Optional[list[str]] = None
        self._env_seq = 0
        self._proton_mapping: Optional[dict] = None
        self._proton_error = False
        self._proton_loading = False
        self._proton_seq = 0
        # --- размеры и дата обновления ярлыков Non-Steam (SSH find/awk)
        self._stats_seq = 0
        # --- обложки (Steam CDN + локальный арт Non-Steam через SFTP + авто SteamGridDB)
        self._cover_pixmaps: dict[str, QPixmap] = {}
        self._local_cover_requested: set[str] = set()
        self._local_cover_done: set[str] = set()
        self._sgdb_attempted: set[str] = set()
        self._sgdb_error_shown = False
        self._covers_shutdown = False
        self._covers = cover_loader()
        self._covers.ready.connect(self._on_cover_ready)
        try:
            self._settings = SettingsStore()
        except Exception:  # noqa: BLE001
            self._settings = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(8)

        # --- переключатель «Установленные | Установить на Deck | Статистика»
        top = QHBoxLayout()
        top.setSpacing(10)
        self.mode_seg = SegmentedControl(["Установленные", "Установить на Deck", "Статистика"])
        self.mode_seg.setFixedWidth(468)
        self.mode_seg.setFixedHeight(38)
        self.mode_seg.setToolTip("Установленные игры, установка на Deck и статистика Steam")
        self.mode_seg.changed.connect(self._on_mode_changed)
        top.addWidget(self.mode_seg)
        top.addStretch(1)
        self.tracker_queue_chip = StatusChip("Очередь: 0", icon_name="star", color=WARNING, font_size=11, pad_h=9, pad_v=4)
        self.tracker_queue_chip.setToolTip("Игр в очереди трекера прохождения")
        top.addWidget(self.tracker_queue_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_tracker_ctx = make_button(
            "Трекер прохождения…", "secondary", icon_name="star", icon_color=WARNING, icon_size=14, height=34,
            tooltip="Трекер прохождения: статусы, оценки, заметки и очередь «во что играть»",
        )
        self.btn_tracker_ctx.clicked.connect(self._open_tracker_dialog)
        self.btn_tracker_ctx.setVisible(False)
        top.addWidget(self.btn_tracker_ctx, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_profiles_ctx = make_button(
            "Профили Steam…", "secondary", icon_name="user", icon_color=VIOLET, icon_size=14, height=34,
            tooltip="Профили Steam на Deck: активный аккаунт, автологин и переключение",
        )
        self.btn_profiles_ctx.clicked.connect(self._open_steam_accounts_dialog)
        self.btn_profiles_ctx.setVisible(False)
        top.addWidget(self.btn_profiles_ctx, 0, Qt.AlignmentFlag.AlignVCenter)
        self.mode_hint = make_label("", 11, 500, MUTED)
        top.addWidget(self.mode_hint, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(top)

        self.view_stack = QStackedWidget()
        self.view_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.stack = QStackedWidget()
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.view_stack.addWidget(self.stack)
        root.addWidget(self.view_stack, 1)

        self.empty = EmptyState(
            "gamepad",
            VIOLET,
            "Игры Steam",
            "Подключитесь к Steam Deck — здесь появится список установленных игр, их размеры, "
            "даты обновления и быстрый запуск.",
        )
        self.stack.addWidget(self.empty)

        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(10)

        # --- панель управления
        tb = QHBoxLayout()
        tb.setSpacing(10)
        self.search = make_search_edit("Поиск игры…", min_width=190)
        self.search.setMaximumWidth(360)
        self.search.textChanged.connect(self._apply_filter)
        tb.addWidget(self.search)
        self.loc_label = make_label("Где:", 12, 600, MUTED)
        self.loc_label.setToolTip("Фильтр по расположению библиотеки игры")
        tb.addWidget(self.loc_label)
        self.loc_combo = ComboBox()
        self.loc_combo.setFixedHeight(38)
        self.loc_combo.setMinimumHeight(38)
        self.loc_combo.setFixedWidth(152)
        self.loc_combo.setToolTip("Где установлена игра: везде, только на внутреннем диске или на microSD/USB")
        self.loc_combo.addItem("Все", "all")
        self.loc_combo.addItem("Внутренний", "internal")
        self.loc_combo.currentIndexChanged.connect(self._on_location_changed)
        tb.addWidget(self.loc_combo)
        tb.addStretch(1)
        self.chk_tools = CheckBox("Показать служебные (Proton и т.п.)")
        self.chk_tools.setFont(font(13, 500))
        self.chk_tools.toggled.connect(lambda _c: self._apply_filter())
        tb.addWidget(self.chk_tools)
        self.btn_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=38)
        self.btn_refresh.clicked.connect(self._load_games)
        tb.addWidget(self.btn_refresh)
        cl.addLayout(tb)

        srow = QHBoxLayout()
        srow.setSpacing(10)
        self.summary = make_label("—", 12, 600, TEXT2)
        srow.addWidget(self.summary)
        srow.addStretch(1)
        self.loading_label = make_label("", 11, 500, MUTED)
        srow.addWidget(self.loading_label)
        cl.addLayout(srow)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(12)
        split.setChildrenCollapsible(False)

        # --- таблица игр
        tcard = Card(padding=(14, 12, 14, 10), radius=16)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["Игра", "Размер", "Обновлено", "AppID"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setMouseTracking(True)
        self.tree.setIconSize(QSize(GAME_THUMB_W, GAME_THUMB_H))
        self.tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.tree.setItemDelegate(GameItemDelegate(self.tree))
        self.tree.setSortingEnabled(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.tree.setColumnWidth(1, 84)
        self.tree.setColumnWidth(2, 84)
        self.tree.setColumnWidth(3, 72)
        self.tree.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        self.tree.itemDoubleClicked.connect(lambda _item, _col: self._launch_selected())
        tcard.body.addWidget(self.tree, 1)
        split.addWidget(tcard)

        # --- панель деталей (компактная компоновка: всё помещается без прокрутки)
        dcard = Card(padding=(14, 11, 14, 11), radius=16)
        dh = QHBoxLayout()
        dh.setSpacing(8)
        dh.addWidget(IconBadge("gamepad", VIOLET, 24, 13))
        dh.addWidget(make_label("Детали игры", 13, 600))
        dh.addStretch(1)
        dcard.body.addLayout(dh)
        dcard.body.addSpacing(3)

        self.detail_stack = QStackedWidget()
        self.detail_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        ph = QWidget()
        pl = QVBoxLayout(ph)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(0)
        pl.addStretch(1)
        pl.addWidget(IconBadge("play", MUTED, 46, 22), 0, Qt.AlignmentFlag.AlignHCenter)
        pl.addSpacing(10)
        ph_t = make_label("Выберите игру", 14, 600, TEXT2)
        ph_t.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pl.addWidget(ph_t)
        pl.addSpacing(4)
        ph_h = make_label(
            "Нажмите на строку в таблице, чтобы увидеть подробности и запустить игру.", 11, 500, MUTED, wrap=True
        )
        ph_h.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        pl.addWidget(ph_h)
        pl.addStretch(1)
        self.detail_stack.addWidget(ph)

        dw = QWidget()
        dl = QVBoxLayout(dw)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        # --- герой 46 px: миниатюра 62×40, имя, строка AppID, иконка SteamGridDB
        hero = QHBoxLayout()
        hero.setSpacing(10)
        self.d_cover = CoverBanner(height=40, radius=8.0, aspect=0.0, min_height=40, max_height=40)
        self.d_cover.setFixedSize(62, 40)
        hero.addWidget(self.d_cover, 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.d_name = make_label("—", 15, 600, TEXT)
        self.d_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.d_appid = make_label("AppID —", 11, 600, MUTED, mono=True)
        self.d_appid.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.d_name)
        hcol.addWidget(self.d_appid)
        hero.addLayout(hcol, 1)
        self.btn_sgdb = make_button(
            "", "secondary", icon_name="image", icon_color=VIOLET, icon_size=15, size=30,
            tooltip="Обложка (SteamGridDB)… Найти игру в SteamGridDB и загрузить обложки (grid/hero/logo/icon) в Steam на Deck. Нужен бесплатный API-ключ SteamGridDB.",
        )
        self.btn_sgdb.clicked.connect(self._open_sgdb_dialog)
        self.btn_sgdb.setVisible(False)
        hero.addWidget(self.btn_sgdb, 0, Qt.AlignmentFlag.AlignTop)
        dl.addLayout(hero)
        self.sgdb_hint = make_label(SGDB_HINT_NO_KEY, 11, 500, MUTED, wrap=True)
        self.sgdb_hint.setVisible(False)
        dl.addWidget(self.sgdb_hint)

        # --- прогресс: HowLongToBeat + трекер (плитка ≈66 px)
        info_tile = Tile(padding=(9, 6, 9, 6), radius=10)
        info_tile.body.setSpacing(2)
        self.d_hltb = make_label("HowLongToBeat: —", 11, 600, TEXT2)
        self.d_hltb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        info_tile.body.addWidget(self.d_hltb)
        trow = QHBoxLayout()
        trow.setSpacing(6)
        self.d_tracker = make_label("Трекер: —", 11, 600, TEXT2)
        self.d_tracker.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        trow.addWidget(self.d_tracker, 1)
        self.btn_tracker_link = make_button(
            "Трекер ›", "ghost", height=24, tooltip="Открыть трекер прохождения",
        )
        self.btn_tracker_link.setStyleSheet("padding-left: 6px; padding-right: 6px;")
        self.btn_tracker_link.clicked.connect(self._open_tracker_dialog)
        trow.addWidget(self.btn_tracker_link, 0, Qt.AlignmentFlag.AlignVCenter)
        info_tile.body.addLayout(trow)
        self.info_tile = info_tile
        dl.addWidget(info_tile)

        # --- метаданные: 2 строки по 2 пары + путь одной строкой с «Копировать»
        mgrid = QGridLayout()
        mgrid.setHorizontalSpacing(8)
        mgrid.setVerticalSpacing(2)
        mgrid.setColumnStretch(1, 1)
        mgrid.setColumnStretch(3, 1)
        self.d_size = make_label("—", 12, 600, TEXT)
        self.d_updated = make_label("—", 12, 500, TEXT2)
        self.d_location = make_label("—", 11, 600, TEXT2)
        self.d_proton = make_label("—", 11, 600, TEXT2)
        self._detail_row_captions = {}
        for caption, widget in (("Размер", self.d_size), ("Обновлено", self.d_updated), ("Расположение", self.d_location), ("Proton", self.d_proton)):
            self._detail_row_captions[caption] = make_label(caption, 11, 600, MUTED)
        mgrid.addWidget(self._detail_row_captions["Размер"], 0, 0)
        mgrid.addWidget(self.d_size, 0, 1)
        mgrid.addWidget(self._detail_row_captions["Обновлено"], 0, 2)
        mgrid.addWidget(self.d_updated, 0, 3)
        mgrid.addWidget(self._detail_row_captions["Расположение"], 1, 0)
        mgrid.addWidget(self.d_location, 1, 1)
        mgrid.addWidget(self._detail_row_captions["Proton"], 1, 2)
        mgrid.addWidget(self.d_proton, 1, 3)
        dl.addLayout(mgrid)

        prow = QHBoxLayout()
        prow.setSpacing(6)
        self._detail_row_captions["Папка"] = make_label("Папка", 11, 600, MUTED)
        prow.addWidget(self._detail_row_captions["Папка"])
        self.d_path = make_label("—", 11, 500, TEXT2, mono=True, selectable=True)
        self.d_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.d_path.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        prow.addWidget(self.d_path, 1)
        self.btn_copy_path = make_button(
            "", "ghost", icon_name="copy", icon_color=MUTED, icon_size=13, size=24,
            tooltip="Копировать путь к папке игры",
        )
        self.btn_copy_path.clicked.connect(self._copy_game_path)
        prow.addWidget(self.btn_copy_path, 0)
        dl.addLayout(prow)

        # --- Non-Steam: ручное сопоставление со Steam AppID одной строкой
        self.appid_map_box = Tile(padding=(8, 5, 8, 5), radius=10)
        amap_row = QHBoxLayout()
        amap_row.setSpacing(6)
        amap_row.addWidget(make_label("Steam AppID", 11, 600, MUTED))
        self.d_steam_map = make_label("не указан", 12, 600, TEXT)
        self.d_steam_map.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        amap_row.addWidget(self.d_steam_map, 1)
        self.d_steam_kind = make_label("", 11, 600, CYAN)
        amap_row.addWidget(self.d_steam_kind, 0)
        self.btn_appid_map = make_button(
            "Изменить", "secondary", icon_name="link", icon_color=CYAN, icon_size=12, height=26,
            tooltip="Сопоставить ярлык Non-Steam с игрой в Steam по AppID — для отчётов сообщества и FPS",
        )
        self.btn_appid_map.setStyleSheet("padding-left: 6px; padding-right: 6px;")
        self.btn_appid_map.clicked.connect(self._open_appid_dialog)
        amap_row.addWidget(self.btn_appid_map, 0)
        self.btn_appid_reset = make_button(
            "", "ghost", icon_name="close", icon_color=MUTED, icon_size=12, size=26,
            tooltip="Сбросить AppID: удалить сохранённое сопоставление со Steam",
        )
        self.btn_appid_reset.clicked.connect(self._reset_appid_map)
        amap_row.addWidget(self.btn_appid_reset, 0)
        self.appid_map_box.body.addLayout(amap_row)
        self.appid_map_box.setVisible(False)
        dl.addWidget(self.appid_map_box)

        # --- действия 2×2 по 32 px: Папка, Сохранения, FPS и настройки, Ещё ▾
        self.btn_open = make_button(
            "Папка", "secondary", icon_name="folder", icon_color=CYAN, icon_size=14, height=32,
            tooltip="Открыть папку игры на странице «Файлы»",
        )
        self.btn_open.clicked.connect(self._open_folder)
        self.btn_open.setEnabled(False)
        self.btn_saves = make_button(
            "Сохранения", "secondary", icon_name="save", icon_color=SUCCESS, icon_size=14, height=32,
            tooltip="Бэкап и восстановление сохранений игры на ПК",
        )
        self.btn_saves.clicked.connect(self._open_saves_dialog)
        self.btn_saves.setEnabled(False)
        self.btn_perf = make_button(
            "FPS и настройки", "secondary", icon_name="activity", icon_color=CYAN, icon_size=14, height=32,
            tooltip="Ожидаемый FPS (Deck Verified, ShareDeck, SteamDeckHQ, SteamFPS), ваши замеры и пресеты настроек Unreal Engine",
        )
        self.btn_perf.clicked.connect(self._open_perf_dialog)
        self.btn_perf.setEnabled(False)
        self.btn_more = make_button(
            "Ещё ▾", "secondary", icon_name=None, height=32,
            tooltip="Перенести игру, трекер прохождения, удалить игру",
        )
        self.btn_more.clicked.connect(self._show_more_menu)
        actions_grid = QGridLayout()
        actions_grid.setHorizontalSpacing(6)
        actions_grid.setVerticalSpacing(6)
        for _btn in (self.btn_open, self.btn_saves, self.btn_perf, self.btn_more):
            _btn.setStyleSheet("padding-left: 4px; padding-right: 4px;")
            _btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        actions_grid.addWidget(self.btn_open, 0, 0)
        actions_grid.addWidget(self.btn_saves, 0, 1)
        actions_grid.addWidget(self.btn_perf, 1, 0)
        actions_grid.addWidget(self.btn_more, 1, 1)
        dl.addLayout(actions_grid)

        # Скрытые кнопки для совместимости (меню «Ещё ▾» и тесты используют их состояние)
        self.btn_transfer = make_button(
            "Перенести…", "secondary", icon_name="sync", icon_color=VIOLET, icon_size=14, height=32,
            parent=dw, tooltip="Перенести игру в другую библиотеку Steam (внутренний диск ↔ microSD/USB)",
        )
        self.btn_transfer.clicked.connect(self._open_transfer_dialog)
        self.btn_transfer.setEnabled(False)
        self.btn_transfer.setVisible(False)
        self.btn_tracker = make_button(
            "Трекер…", "secondary", icon_name="star", icon_color=WARNING, icon_size=14, height=32,
            parent=dw, tooltip="Статус прохождения, оценка, заметки и очередь «во что играть»",
        )
        self.btn_tracker.clicked.connect(self._open_tracker_dialog)
        self.btn_tracker.setEnabled(False)
        self.btn_tracker.setVisible(False)
        self.btn_delete = make_button(
            "Удалить игру…", "secondary", icon_name="trash", icon_color=DANGER, icon_size=14, height=32,
            parent=dw, tooltip="Прогноз освобождаемого места (игра, compatdata, shadercache) и удаление через Steam",
        )
        self.btn_delete.clicked.connect(self._open_delete_dialog)
        self.btn_delete.setEnabled(False)
        self.btn_delete.setVisible(False)
        self.d_saves_note = make_label("", 11, 500, MUTED)
        self.d_saves_note.setVisible(False)
        dl.addWidget(self.d_saves_note)
        dl.addStretch(1)
        self.detail_scroll = wrap_scroll(dw)

        # страница деталей: прокручиваемое содержимое + закреплённая кнопка «Запустить»
        detail_page = QWidget()
        detail_page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        dpage_lay = QVBoxLayout(detail_page)
        dpage_lay.setContentsMargins(0, 0, 0, 0)
        dpage_lay.setSpacing(6)
        dpage_lay.addWidget(self.detail_scroll, 1)
        self.btn_launch = make_button("Запустить", "primary", icon_name="play", height=40)
        self.btn_launch.clicked.connect(self._launch_selected)
        self.btn_launch.setEnabled(False)
        self.btn_launch.setToolTip("Запустить игру на Deck (Steam должен быть запущен)")
        dpage_lay.addWidget(self.btn_launch)
        self.detail_stack.addWidget(detail_page)
        dcard.body.addWidget(self.detail_stack, 1)
        split.addWidget(dcard)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([552, 408])
        cl.addWidget(split, 1)

        self.stack.addWidget(content)

        # --- вкладка «Установить на Deck» (Steam Remote Install)
        self.install_view = InstallView(self.host, self)
        self.view_stack.addWidget(self.install_view)
        self.queue = self.install_view.queue
        self.queue.task_installed.connect(self._on_install_completed)

        # --- вкладка «Статистика» (наигранное время, профиль Steam и топ игр)
        self.stats_view = SteamStatsPanel(
            self, self.host, games=self._all_games, on_open_accounts=self._open_steam_accounts_dialog
        )
        self.view_stack.addWidget(self.stats_view)

        self.view_stack.setCurrentIndex(0)
        self._update_details(None)
        self._on_mode_changed(0)

    # ------------------------------------------------------------------ вкладки
    def _on_mode_changed(self, index: int) -> None:
        try:
            requested = int(index)
        except (TypeError, ValueError):
            requested = 0
        index = requested if requested in (1, 2) else 0
        self.view_stack.setCurrentIndex(index)
        if index == 1:
            self.mode_hint.setText("Steam Remote Install · очередь работает в фоне, пока открыто приложение")
            self.mode_hint.setVisible(True)
            self.btn_tracker_ctx.setVisible(False)
            self.tracker_queue_chip.setVisible(False)
            self.btn_profiles_ctx.setVisible(False)
            self.install_view.on_shown()
            self.host.set_status("Игры: установка на Deck (Steam Remote Install)", "info")
        elif index == 2:
            self.mode_hint.setText("")
            self.mode_hint.setVisible(False)
            self.btn_tracker_ctx.setVisible(False)
            self.tracker_queue_chip.setVisible(False)
            # «Профили Steam…» уже есть в шапке панели статистики — второй кнопки не нужно
            self.btn_profiles_ctx.setVisible(False)
            try:
                self.stats_view.set_games(self._all_games)
                self.stats_view.refresh()
            except Exception:
                pass
            self.host.set_status("Игры: статистика Steam", "info")
        else:
            self.mode_hint.setText("")
            self.mode_hint.setVisible(False)
            self.btn_tracker_ctx.setVisible(True)
            self.tracker_queue_chip.setVisible(True)
            self.btn_profiles_ctx.setVisible(False)
            self._refresh_tracker_queue_chip()
            self.host.set_status("Игры Steam: установленные", "info")

    def set_install_tab(self, index: int) -> None:
        """Программно переключить вкладку «Установленные | Установить на Deck | Статистика»."""
        try:
            idx = int(index)
        except (TypeError, ValueError):
            idx = 0
        self.mode_seg.set_index(idx if idx in (1, 2) else 0, animate=False, emit=True)

    def installed_appids(self) -> set[str]:
        return {str(g.appid) for g in self._all_games if getattr(g, "appid", "")}

    def _on_install_completed(self, task) -> None:
        name = task.display_name() if hasattr(task, "display_name") else str(getattr(task, "name", "") or task.appid)
        self.host.notify("DeckDeck", f"Игра установлена на Deck: {name}")
        self.host.set_status(f"Установка завершена: {name}", "ok")
        self.install_view.on_installed_changed()
        if getattr(self.host, "connected", False) and not self._loading:
            self._load_games()

    # ------------------------------------------------------------------ обложки игр
    def cover_pixmap(self, appid) -> Optional[QPixmap]:
        """Обложка из памяти/дискового кэша (без сетевых запросов)."""
        key = str(appid or "").strip()
        if not key:
            return None
        pm = self._cover_pixmaps.get(key)
        if pm is not None:
            return pm
        path = self._covers.cached(key)
        if not path:
            return None
        pm = QPixmap(path)
        if pm.isNull():
            return None
        self._cover_pixmaps[key] = pm
        return pm

    def ensure_cover(self, appid, image_url: str = "") -> Optional[QPixmap]:
        """Вернуть готовую обложку или поставить загрузку в фон (None — пока нет, будет буквенная плитка)."""
        key = str(appid or "").strip()
        if not key or not key.isdigit():
            return None
        pm = self.cover_pixmap(key)
        if pm is not None:
            return pm
        if is_non_steam_appid(key):
            # Non-Steam: сначала локальный арт с Deck через SFTP; если его нет — авто SteamGridDB (при ключе)
            if key not in self._local_cover_requested and bool(getattr(self.host, "connected", False)):
                self._local_cover_requested.add(key)
                self._request_local_cover(key)
            elif key in self._local_cover_done:
                self._maybe_sgdb_auto(key)
            return None
        urls: list[str] = []
        image_url = str(image_url or "").strip()
        if image_url:
            urls.append(image_url)
        for url in (STEAM_HEADER_URL.format(appid=key), STEAM_CAPSULE_URL.format(appid=key)):
            if url not in urls:
                urls.append(url)
        self._covers.request_url(key, urls)
        return None

    def _request_local_cover(self, appid: str) -> None:
        self.host.run_remote(
            "local-cover",
            lambda ssh, ops: read_local_cover(ssh, appid),
            on_ok=lambda data, a=appid: self._on_local_cover(a, data),
            on_err=lambda _msg, a=appid: self._on_local_cover_error(a),
            auto_reconnect=True,
        )

    def _on_local_cover_error(self, appid: str) -> None:
        if self._covers_shutdown:
            return
        self._local_cover_done.add(str(appid))
        self._maybe_sgdb_auto(appid)

    def _on_local_cover(self, appid: str, data) -> None:
        key = str(appid)
        self._local_cover_done.add(key)
        if not data:
            self._maybe_sgdb_auto(key)
            return
        path = self._covers.accept_local(key, bytes(data))
        if path:
            self._on_cover_ready(key, path)

    def _on_cover_ready(self, appid, path) -> None:
        key = str(appid or "").strip()
        if not key:
            return
        if key.startswith("mod-") or key.startswith("nexus-"):
            return  # ключи других страниц (моды), не appid игры
        if key not in self._cover_pixmaps:
            pm = QPixmap(str(path))
            if pm.isNull():
                return
            self._cover_pixmaps[key] = pm
        self._apply_cover(key)

    def _apply_cover(self, appid: str) -> None:
        pm = self._cover_pixmaps.get(appid)
        if pm is None:
            return
        for i in range(self.tree.topLevelItemCount()):
            item = self.tree.topLevelItem(i)
            if isinstance(item, GameItem) and str(item.game.appid) == appid:
                item.setIcon(0, self._icon_for_game(item.game))
        if self._detail_game is not None and str(self._detail_game.appid) == appid:
            self.d_cover.set_pixmap(pm)
            if is_non_steam_appid(appid):
                self.sgdb_hint.setVisible(False)
                self.btn_sgdb.setVisible(True)
        iv = getattr(self, "install_view", None)
        if iv is not None:
            iv.on_cover(appid)

    # ------------------------------------------------------------------ SteamGridDB (Non-Steam обложки)
    def _sgdb_key(self) -> str:
        if self._settings is None:
            return ""
        try:
            return str(self._settings.get(SGDB_KEY_SETTING, "") or "").strip()
        except Exception:  # noqa: BLE001
            return ""

    def _update_sgdb_hint(self) -> None:
        game = self._detail_game
        if game is None or not is_non_steam_appid(str(game.appid or "")):
            self.sgdb_hint.setVisible(False)
            return
        if self.cover_pixmap(str(game.appid)) is not None:
            self.sgdb_hint.setVisible(False)
            return
        self.sgdb_hint.setText(SGDB_HINT_HAS_KEY if self._sgdb_key() else SGDB_HINT_NO_KEY)
        self.sgdb_hint.setVisible(True)

    def _on_sgdb_key_saved(self, _key: str) -> None:
        if self._covers_shutdown:
            return
        self._update_sgdb_hint()

    def _maybe_sgdb_auto(self, appid) -> None:
        key = str(appid or "").strip()
        if self._covers_shutdown or not is_non_steam_appid(key):
            return
        if key in self._sgdb_attempted:
            return
        if self.cover_pixmap(key) is not None:
            return
        api_key = self._sgdb_key()
        if not api_key:
            return
        game = next((g for g in self._all_games if str(g.appid) == key), None)
        if game is None:
            return
        self._sgdb_attempted.add(key)
        self._sgdb_start_auto(key, str(game.name or ""), api_key)

    def _sgdb_start_auto(self, appid: str, name: str, api_key: str) -> None:
        def worker() -> None:
            try:
                found = list(sgdb_search_games(name, api_key) or [])
                if not found:
                    raise SteamGridDBError(f"игра «{name}» не найдена в SteamGridDB")
                pack = dict(sgdb_fetch_art_pack(int(found[0].id), api_key) or {})
                if not pack:
                    raise SteamGridDBError("SteamGridDB не вернул изображений для игры")
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda m=message: self._sgdb_auto_failed(m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda p=pack: self._sgdb_auto_upload(appid, p))
            except Exception:
                pass

        try:
            self.host.spawn(worker, "sgdb-auto")
        except Exception as exc:  # noqa: BLE001
            self._sgdb_auto_failed(str(exc) or exc.__class__.__name__)

    def _sgdb_auto_upload(self, appid: str, pack: dict) -> None:
        if self._covers_shutdown:
            return
        if not bool(getattr(self.host, "connected", False)):
            return
        try:
            self.host.run_remote(
                "sgdb-upload",
                lambda ssh, ops: sgdb_upload_art_pack(ssh, appid, pack),
                on_ok=lambda paths, a=appid, p=pack: self._sgdb_auto_done(a, p, paths),
                on_err=lambda message: self._sgdb_auto_failed(message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._sgdb_auto_failed(str(exc) or exc.__class__.__name__)

    def _sgdb_auto_done(self, appid: str, pack: dict, paths: list) -> None:
        if self._covers_shutdown:
            return
        self._on_sgdb_uploaded(appid, pack, paths)
        game = next((g for g in self._all_games if str(g.appid) == str(appid)), None)
        name = game.name if game is not None else str(appid)
        self.host.set_status(f"SteamGridDB: обложка для «{name}» загружена на Deck (файлов: {len(paths or [])})", "ok")

    def _sgdb_auto_failed(self, message: str) -> None:
        if self._covers_shutdown:
            return
        self._sgdb_report_error(message)

    def _sgdb_report_error(self, message: str) -> None:
        # ошибки авто-режима — один раз в статус, без спама
        if self._sgdb_error_shown:
            return
        self._sgdb_error_shown = True
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 100)
        self.host.set_status(f"SteamGridDB: {short}", "error")

    def _on_sgdb_uploaded(self, appid, pack: dict, paths: list, from_auto: bool = False) -> None:
        key = str(appid or "").strip()
        self._sgdb_attempted.add(key)
        data = None
        for kind in ("landscape", "portrait", "hero", "icon"):
            if pack.get(kind):
                data = pack.get(kind)
                break
        if data is None and pack:
            data = next(iter(pack.values()), None)
        if data:
            path = self._covers.accept_local(key, bytes(data))
            if path:
                self._on_cover_ready(key, path)
        if self._detail_game is not None and str(self._detail_game.appid) == key:
            self._update_sgdb_hint()

    def _make_sgdb_dialog(self, game: SteamGame) -> SteamGridDBDialog:
        appid = str(game.appid)
        return SteamGridDBDialog(
            self,
            game_name=str(game.name or ""),
            appid=appid,
            api_key=self._sgdb_key(),
            host=self.host,
            settings=self._settings,
            on_uploaded=lambda pack, paths, sg=None, a=appid: self._on_sgdb_uploaded(a, pack, paths),
            on_key_saved=self._on_sgdb_key_saved,
        )

    def _open_sgdb_dialog(self) -> None:
        game = self._detail_game
        if game is None or not is_non_steam_appid(str(game.appid or "")):
            return
        dlg = self._make_sgdb_dialog(game)
        dlg.exec()

    def _icon_for_game(self, game: SteamGame) -> QIcon:
        pm = None
        if not game.is_tool:
            pm = self._cover_pixmaps.get(str(game.appid or ""))
        return QIcon(make_thumb_pixmap(pm, game.name, GAME_THUMB_W, GAME_THUMB_H, 7.0))

    def _request_covers(self) -> None:
        for game in self._all_games:
            if game.is_tool:
                continue
            key = str(game.appid or "")
            if key.isdigit():
                # Если обложка уже в кэше (память/диск), ensure_cover вернёт её сразу —
                # сигнал ready в этом случае не придёт, поэтому применяем иконку к строке сами.
                if self.ensure_cover(key) is not None:
                    self._apply_cover(key)

    # ------------------------------------------------------------------ hooks
    def on_connected(self, ssh, ops, home: str) -> None:
        self.stack.setCurrentIndex(1)
        self._loaded = False
        self._all_games = []
        self._loading = False
        self._local_cover_requested.clear()
        self._local_cover_done.clear()
        self.tree.clear()
        self._reset_environment()
        self._update_details(None)
        self._update_summary()
        self._load_games()
        self.queue.on_connected()
        self.install_view.on_connection_changed(True)
        self.install_view.on_installed_changed()

    def on_disconnected(self) -> None:
        self._loading = False
        self._loaded = False
        self._launching = False
        self._all_games = []
        self._local_cover_requested.clear()
        self._local_cover_done.clear()
        self.tree.clear()
        self._detail_game = None
        self._reset_environment()
        self._update_details(None)
        self.loading_label.setText("")
        self.summary.setText("—")
        self.btn_refresh.setEnabled(False)
        self.btn_refresh.setText("Обновить")
        self.stack.setCurrentIndex(0)
        self.queue.on_disconnected()
        self.install_view.on_connection_changed(False)

    def on_reconnected(self, ssh, ops) -> None:
        self.btn_refresh.setEnabled(True)
        if not self._loaded and not self._loading:
            self._load_games()
        else:
            self._local_cover_requested.clear()
            self._local_cover_done.clear()
            self._request_covers()
            self._load_environment()
            self._load_proton_mapping()
        self._update_details(self._detail_game)
        self.queue.on_reconnected()
        self.install_view.on_connection_changed(True)

    def set_connected(self, conn: bool) -> None:
        self.btn_refresh.setEnabled(bool(conn) and not self._loading)
        self._update_details(self._detail_game)
        self.install_view.on_connection_changed(bool(conn))

    def on_shown(self) -> None:
        self.install_view.on_shown()
        self._refresh_tracker_queue_chip()
        if self.view_stack.currentIndex() == 2:
            try:
                self.stats_view.refresh()
            except Exception:
                pass

    def on_hidden(self) -> None:
        pass

    def shutdown(self) -> None:
        self._covers_shutdown = True
        self._env_seq += 1
        self._proton_seq += 1
        self._stats_seq += 1
        try:
            self._covers.ready.disconnect(self._on_cover_ready)
        except Exception:
            pass
        self.install_view.shutdown()
        try:
            self.stats_view._shutdown()
        except Exception:
            pass

    # ------------------------------------------------------------------ данные
    def _load_games(self) -> None:
        if self._loading or not getattr(self.host, "connected", False):
            return
        self._loading = True
        self.btn_refresh.setEnabled(False)
        self.btn_refresh.setText("Загрузка…")
        self.loading_label.setText("Загрузка списка игр…")
        self.host.set_status("Загрузка списка игр Steam…", "info")
        self.host.run_remote(
            "games",
            lambda ssh, ops: list_games(ssh, include_tools=True, include_non_steam=True),
            on_ok=self._on_games,
            on_err=self._on_games_err,
            auto_reconnect=True,
        )
        # параллельно: съёмные носители/библиотеки для фильтра «Где» и выбранный Proton
        self._load_environment()
        self._load_proton_mapping()

    # ------------------------------------------------------------------ окружение v12
    def _reset_environment(self) -> None:
        """Сбросить кэш носителей, библиотек и Proton (подключение/отключение)."""
        self._env_seq += 1
        self._proton_seq += 1
        self._stats_seq += 1
        self._devices = []
        self._devices_loaded = False
        self._libraries = None
        self._proton_mapping = None
        self._proton_error = False
        self._proton_loading = False
        self._update_location_combo()

    def _load_environment(self) -> None:
        if not getattr(self.host, "connected", False):
            return
        self._env_seq += 1
        seq = self._env_seq
        self.host.run_remote(
            "storage-devices",
            lambda ssh, ops: list_storage_devices(ssh),
            on_ok=lambda devs, s=seq: self._on_devices(s, devs),
            on_err=lambda msg, s=seq: self._on_devices_err(s, msg),
            auto_reconnect=True,
        )
        self.host.run_remote(
            "steam-libraries",
            lambda ssh, ops: list_steam_libraries(ssh),
            on_ok=lambda libs, s=seq: self._on_libraries(s, libs),
            on_err=lambda msg, s=seq: self._on_libraries_err(s, msg),
            auto_reconnect=True,
        )

    def _on_devices(self, seq: int, devices) -> None:
        if self._covers_shutdown or seq != self._env_seq or not getattr(self.host, "connected", False):
            return
        self._devices = list(devices or [])
        self._devices_loaded = True
        self._update_location_combo()
        self._apply_filter()

    def _on_devices_err(self, seq: int, _message: str) -> None:
        if self._covers_shutdown or seq != self._env_seq or not getattr(self.host, "connected", False):
            return
        self._devices = []
        self._devices_loaded = True
        self._update_location_combo()
        self._apply_filter()

    def _on_libraries(self, seq: int, libraries) -> None:
        if self._covers_shutdown or seq != self._env_seq or not getattr(self.host, "connected", False):
            return
        self._libraries = [str(lib) for lib in (libraries or []) if str(lib or "").strip()]
        self._update_details(self._detail_game)

    def _on_libraries_err(self, seq: int, _message: str) -> None:
        if self._covers_shutdown or seq != self._env_seq or not getattr(self.host, "connected", False):
            return
        self._libraries = None
        self._update_details(self._detail_game)

    def _load_proton_mapping(self) -> None:
        if self._proton_loading or not getattr(self.host, "connected", False):
            return
        self._proton_loading = True
        self._proton_seq += 1
        seq = self._proton_seq
        self._proton_error = False
        try:
            self.host.run_remote(
                "proton-mapping",
                lambda ssh, ops: get_proton_mapping(ssh),
                on_ok=lambda mapping, s=seq: self._on_proton_mapping(s, mapping),
                on_err=lambda msg, s=seq: self._on_proton_mapping_err(s, msg),
                auto_reconnect=True,
            )
        except Exception:  # noqa: BLE001
            self._proton_loading = False
            self._proton_error = True

    def _on_proton_mapping(self, seq: int, mapping) -> None:
        if self._covers_shutdown or seq != self._proton_seq:
            return
        self._proton_loading = False
        self._proton_error = False
        self._proton_mapping = dict(mapping or {})
        self._update_details(self._detail_game)

    def _on_proton_mapping_err(self, seq: int, _message: str) -> None:
        if self._covers_shutdown or seq != self._proton_seq:
            return
        self._proton_loading = False
        self._proton_error = True
        self._proton_mapping = None
        self._update_details(self._detail_game)

    def _update_location_combo(self) -> None:
        """Пересобрать пункты фильтра «Где» (microSD/USB — только если носители есть)."""
        current = str(self.loc_combo.currentData() or "all")
        has_removable = bool(mounted_devices(self._devices))
        self.loc_combo.blockSignals(True)
        self.loc_combo.clear()
        self.loc_combo.addItem("Все", "all")
        self.loc_combo.addItem("Внутренний", "internal")
        if has_removable:
            self.loc_combo.addItem("microSD/USB", "removable")
            devices = mounted_devices(self._devices)
            tip = "Съёмные носители: " + ", ".join(
                str(getattr(d, "label", "") or getattr(d, "mountpoint", "") or getattr(d, "name", "")) for d in devices
            )
        else:
            tip = "Съёмные носители microSD/USB не обнаружены"
        self.loc_combo.setToolTip(tip)
        valid = [self.loc_combo.itemData(i) for i in range(self.loc_combo.count())]
        if current not in valid:
            current = "all"
        idx = self.loc_combo.findData(current)
        self.loc_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.loc_combo.blockSignals(False)

    def _on_location_changed(self, _index: int = -1) -> None:
        if self._covers_shutdown:
            return
        self._apply_filter()

    def _on_games(self, games) -> None:
        self._loading = False
        self._loaded = True
        self.btn_refresh.setText("Обновить")
        self.btn_refresh.setEnabled(bool(getattr(self.host, "connected", False)))
        self._all_games = list(games or [])
        try:
            self.stats_view.set_games(self._all_games)
        except Exception:
            pass
        self._updated_text = f"Обновлено в {time.strftime('%H:%M:%S')}"
        self.loading_label.setText(self._updated_text)
        self._apply_filter()
        self._request_covers()
        self._load_shortcut_stats()
        visible = self._filtered_games()
        self.install_view.on_installed_changed()
        self.host.set_status(f"Игры Steam: загружено {len(self._all_games)}, показано {len(visible)}", "ok")

    def _load_shortcut_stats(self) -> None:
        """Догрузить размер и дату обновления для ярлыков Non-Steam (в фоне)."""
        if self._covers_shutdown or not getattr(self.host, "connected", False):
            return
        targets = [g for g in self._all_games if getattr(g, "is_non_steam", False) and not g.is_tool]
        if not targets:
            return
        self._stats_seq += 1
        seq = self._stats_seq
        try:
            self.host.run_remote(
                "games-shortcut-stats",
                lambda ssh, ops: fetch_shortcut_stats(ssh, targets),
                on_ok=lambda stats, s=seq: self._on_shortcut_stats(s, stats),
                on_err=lambda *_args, s=seq: None,
                auto_reconnect=False,
            )
        except Exception:  # noqa: BLE001
            pass

    def _on_shortcut_stats(self, seq: int, stats) -> None:
        if self._covers_shutdown or seq != self._stats_seq or not getattr(self.host, "connected", False):
            return
        if not stats:
            return
        changed = False
        for game in self._all_games:
            entry = (stats or {}).get(game.appid)
            if not entry:
                continue
            try:
                size, updated = int(entry[0]), int(entry[1])
            except (TypeError, ValueError, IndexError):
                continue
            if game.size_bytes != size or game.last_updated != updated:
                game.size_bytes = size
                game.last_updated = updated
                changed = True
        if changed:
            self._apply_filter()

    def _on_games_err(self, message: str) -> None:
        self._loading = False
        self.btn_refresh.setText("Обновить")
        self.btn_refresh.setEnabled(bool(getattr(self.host, "connected", False)))
        self.loading_label.setText("Ошибка загрузки")
        self.host.set_status("Не удалось загрузить список игр", "error")
        self.host.msg_error("Игры Steam", f"Не удалось получить список игр:\n{message}")

    # ------------------------------------------------------------------ фильтр/таблица
    def _current_location(self) -> str:
        return str(self.loc_combo.currentData() or "all")

    def _filtered_games(self) -> list[SteamGame]:
        text = self.search.text().strip().casefold()
        show_tools = self.chk_tools.isChecked()
        location = self._current_location()
        rem_keys = (
            removable_game_keys(self._all_games, self._devices) if location in ("removable", "internal") else set()
        )
        result = []
        for game in self._all_games:
            if game.is_tool and not show_tools:
                continue
            if text and text not in game.name.casefold() and text not in str(game.appid):
                continue
            if location == "removable" and game_key(game) not in rem_keys:
                continue
            if location == "internal" and game_key(game) in rem_keys:
                continue
            result.append(game)
        return result

    def _apply_filter(self) -> None:
        selected = self._selected_game()
        sel_appid = selected.appid if selected is not None else None
        filtered = self._filtered_games()
        header = self.tree.header()
        sort_col = header.sortIndicatorSection()
        sort_order = header.sortIndicatorOrder()
        scroll = self.tree.verticalScrollBar().value()
        self.tree.setSortingEnabled(False)
        self.tree.clear()
        items = [GameItem(g, self._icon_for_game(g)) for g in filtered]
        self.tree.addTopLevelItems(items)
        self.tree.setSortingEnabled(True)
        self.tree.sortItems(sort_col, sort_order)
        if sel_appid is not None:
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                if isinstance(item, GameItem) and item.game.appid == sel_appid:
                    self.tree.setCurrentItem(item)
                    item.setSelected(True)
                    break
        self.tree.verticalScrollBar().setValue(scroll)
        self._update_summary(filtered)
        self._update_details(self._selected_game())

    def _update_summary(self, filtered: Optional[list[SteamGame]] = None) -> None:
        if not getattr(self.host, "connected", False):
            self.summary.setText("—")
            return
        games = self._filtered_games() if filtered is None else filtered
        count = len(games)
        total = total_size(games) if games else 0
        self.summary.setText(f"{count} {plural_ru(count, 'игра', 'игры', 'игр')} · {format_size(total)}")
        if self._loaded and count == 0:
            filtered_out = (
                bool(self.search.text().strip())
                or not self.chk_tools.isChecked()
                or self._current_location() != "all"
            )
            self.loading_label.setText("Ничего не найдено" if filtered_out and self._all_games else "Игры не найдены")
        elif self._loaded and count > 0 and self.loading_label.text() in ("Ничего не найдено", "Игры не найдены"):
            # после сброса фильтра возвращаем время последнего обновления списка
            self.loading_label.setText(self._updated_text)

    def _selected_game(self) -> Optional[SteamGame]:
        items = self.tree.selectedItems()
        if items and isinstance(items[0], GameItem):
            return items[0].game
        return None

    def _on_selection(self) -> None:
        self._update_details(self._selected_game())

    def _update_details(self, game: Optional[SteamGame]) -> None:
        prev_appid = str(self._detail_game.appid) if self._detail_game is not None else None
        self._detail_game = game
        connected = bool(getattr(self.host, "connected", False))
        if game is None:
            self.detail_stack.setCurrentIndex(0)
            self.d_cover.clear()
            self.btn_sgdb.setVisible(False)
            self.sgdb_hint.setVisible(False)
            self._set_steam_map_visible(False)
            self.appid_map_box.setVisible(False)
            self.btn_launch.setEnabled(False)
            self.btn_open.setEnabled(False)
            self.btn_saves.setEnabled(False)
            self.btn_transfer.setEnabled(False)
            self.btn_perf.setEnabled(False)
            self.btn_tracker.setEnabled(False)
            self.btn_delete.setEnabled(False)
            self.d_hltb.setText("HowLongToBeat: —")
            self.d_hltb.setToolTip("")
            self.d_tracker.setText("Трекер: —")
            self.d_tracker.setToolTip("")
            self.btn_tracker_link.setEnabled(False)
            self.btn_copy_path.setEnabled(False)
            self._hltb_key = ""
            self._hltb_loading = False
            self.d_saves_note.setVisible(False)
            self.d_saves_note.setText("")
            if prev_appid is not None:
                try:
                    self.detail_scroll.verticalScrollBar().setValue(0)
                except Exception:
                    pass
            return
        self.detail_stack.setCurrentIndex(1)
        if str(game.appid) != prev_appid:
            try:
                self.detail_scroll.verticalScrollBar().setValue(0)
            except Exception:
                pass
        pm = None
        if not game.is_tool and str(game.appid or "").isdigit():
            pm = self.ensure_cover(str(game.appid))
        self.d_cover.set_name(game.name)
        self.d_cover.set_pixmap(pm)
        nonsteam = bool(game.appid) and is_non_steam_appid(str(game.appid))
        self.btn_sgdb.setVisible(nonsteam)
        if nonsteam:
            hint = SGDB_HINT_HAS_KEY if self._sgdb_key() else SGDB_HINT_NO_KEY
            self.sgdb_hint.setText(hint)
            self.btn_sgdb.setToolTip("Обложка (SteamGridDB)…\n" + hint)
        self.sgdb_hint.setVisible(False)
        self.d_name.setText(game.name)
        self.d_name.setToolTip(game.name)
        if nonsteam:
            appid_label = f"Non-Steam · AppID ярлыка {game.appid or '—'}"
        else:
            appid_label = f"AppID {game.appid or '—'}"
        if game.buildid:
            appid_label += f"  ·  Build {game.buildid}"
        if game.is_tool:
            appid_label += "  ·  служебный компонент"
        self.d_appid.setText(appid_label)
        self.d_size.setText(format_size(game.size_bytes) if game.size_bytes else "—")
        self.d_updated.setText(format_mtime(game.last_updated) or "—")
        self.d_path.setText(game.full_path or "—")
        self.d_path.setToolTip(game.full_path or "")
        self.btn_copy_path.setEnabled(bool(game.full_path))
        # --- v12: расположение (внутренний диск / microSD / USB)
        lib_path = str(game.library_path or game.full_path or "")
        self.d_location.setText(location_text(lib_path, self._devices) if (connected and lib_path) else "—")
        self.d_location.setToolTip(location_tooltip(lib_path, self._devices) if lib_path else "")
        # --- v12: выбранный Proton из config.vdf (mapping)
        proton_value = self._proton_text(game) if connected else "—"
        self.d_proton.setText(proton_value)
        self.d_proton.setToolTip(f"Proton: {proton_value}" if proton_value else "Proton")
        self._update_steam_map_details(game) if (nonsteam and not game.is_tool) else self._set_steam_map_visible(False)
        can_launch = connected and not self._launching and bool(game.appid) and game.appid.isdigit()
        self.btn_launch.setEnabled(can_launch)
        if not self._launching:
            self.btn_launch.setText("Запустить")
        self.btn_open.setEnabled(connected and bool(game.full_path))
        # --- v12: сохранения и перенос
        has_appid = bool(game.appid) and str(game.appid).isdigit()
        can_saves = connected and has_appid and not bool(game.is_tool)
        self.btn_saves.setEnabled(can_saves)
        count = self._saves_backups_count(str(game.appid)) if (can_saves and has_appid) else 0
        if not connected:
            saves_tip = "Нет подключения к Deck"
        elif not has_appid:
            saves_tip = "У игры нет AppID — сохранения недоступны"
        elif game.is_tool:
            saves_tip = "Служебные компоненты не имеют сохранений"
        else:
            saves_tip = "Бэкап и восстановление сохранений игры на ПК"
            if count > 0:
                saves_tip += f" (бэкапов на ПК: {count})"
        self.btn_saves.setToolTip(saves_tip)
        if count > 0:
            self.d_saves_note.setText(f"Бэкапов сохранений: {count}")
            self.d_saves_note.setVisible(True)
        else:
            self.d_saves_note.setVisible(False)
            self.d_saves_note.setText("")
        can_transfer = connected and has_appid and not bool(game.is_tool) and self._has_transfer_target(game)
        self.btn_transfer.setEnabled(can_transfer)
        if not connected:
            transfer_tip = "Нет подключения к Deck"
        elif not has_appid:
            transfer_tip = "У игры нет AppID — перенос доступен только для игр Steam"
        elif game.is_tool:
            transfer_tip = "Служебные компоненты не переносятся"
        elif not game.library_path:
            transfer_tip = "Неизвестна библиотека игры"
        elif not self._has_transfer_target(game):
            transfer_tip = (
                "Нет другой библиотеки Steam: подключите microSD с библиотекой Steam или добавьте её в Steam"
            )
        else:
            transfer_tip = "Перенести игру в другую библиотеку Steam (внутренний диск ↔ microSD/USB)"
        self.btn_transfer.setToolTip(transfer_tip)
        # --- v13: «FPS и настройки…»
        can_perf = connected and has_appid and not bool(game.is_tool)
        self.btn_perf.setEnabled(can_perf)
        if not connected:
            perf_tip = "Нет подключения к Deck"
        elif not has_appid:
            perf_tip = "У игры нет AppID — FPS и настройки недоступны"
        elif game.is_tool:
            perf_tip = "Служебные компоненты не имеют настроек игры"
        else:
            perf_tip = "Ожидаемый FPS (Deck Verified), ваши замеры и пресеты настроек Unreal Engine"
        self.btn_perf.setToolTip(perf_tip)
        # --- 4.6.0: трекер, HowLongToBeat и удаление с прогнозом места
        self.btn_tracker.setEnabled(has_appid and not bool(game.is_tool))
        self.btn_tracker_link.setEnabled(has_appid and not bool(game.is_tool))
        can_delete = connected and has_appid and not bool(game.is_tool) and not self._forecast_busy and not self._deleting
        self.btn_delete.setEnabled(can_delete)
        if self._deleting:
            self.btn_delete.setText("Удаление…")
        elif self._forecast_busy:
            self.btn_delete.setText("Расчёт…")
        else:
            self.btn_delete.setText("Удалить игру…")
        self._refresh_tracker_line(game)
        self._schedule_hltb(game, has_appid and not bool(game.is_tool))

    # ------------------------------------------------------------------ 4.6.0: HLTB / трекер / удаление
    def _refresh_tracker_line(self, game: Optional[SteamGame]) -> None:
        """Показать строку трекера прохождения для выбранной игры."""
        if game is None:
            self.d_tracker.setText("Трекер: —")
            self.d_tracker.setToolTip("")
            return
        try:
            from steamdeck_manager.core import game_tracker

            entry = game_tracker.get(str(game.appid))
            labels = getattr(game_tracker, "STATUS_LABELS", {})
        except Exception:
            entry = None
            labels = {}
        if entry is None:
            self.d_tracker.setText("Трекер: не добавлена — нажмите «Трекер…»")
            self.d_tracker.setToolTip("Добавьте игру в трекер прохождения: статус, оценка, заметки и очередь")
            return
        status = str(getattr(entry, "status", "") or "")
        parts = [f"Трекер: {labels.get(status, status)}"]
        rating = int(getattr(entry, "rating", 0) or 0)
        if rating > 0:
            parts.append("★" * rating + "☆" * max(0, 5 - rating))
        if getattr(entry, "queue_order", 0):
            parts.append(f"в очереди #{int(entry.queue_order)}")
        text = " · ".join(parts)
        self.d_tracker.setText(text)
        notes = str(getattr(entry, "notes", "") or "").strip()
        self.d_tracker.setToolTip(notes or text)

    def _schedule_hltb(self, game: SteamGame, allowed: bool) -> None:
        """Запустить фоновый поиск HowLongToBeat для выбранной игры (с кэшем)."""
        title = str(game.name or "").strip()
        key = f"{game.appid}|{title}"
        if not allowed or not title:
            self._hltb_key = ""
            self._hltb_loading = False
            self._hltb_result = None
            self.d_hltb.setText("HowLongToBeat: —")
            self.d_hltb.setToolTip("")
            return
        if key == self._hltb_key and (self._hltb_loading or key in self._hltb_cache):
            return
        self._hltb_key = key
        if key in self._hltb_cache:
            self._hltb_result = self._hltb_cache[key]
            self._hltb_loading = False
            self._render_hltb()
            return
        self._hltb_result = None
        self._hltb_loading = True
        self.d_hltb.setText(f"HowLongToBeat: поиск «{shorten_text(title, 38)}»…")
        self.d_hltb.setToolTip("")

        def work() -> None:
            try:
                from steamdeck_manager.core.hltb import default_hltb_cache_dir, search_hltb

                result = search_hltb(title, cache_dir=default_hltb_cache_dir())
            except Exception:
                result = None

            def done() -> None:
                self._hltb_cache[key] = result
                if key != self._hltb_key:
                    return
                self._hltb_loading = False
                self._hltb_result = result
                self._render_hltb()

            try:
                self.host.ui_post(done)
            except Exception:
                pass

        try:
            spawn = getattr(self.host, "spawn", None)
            if callable(spawn):
                spawn(work, "hltb")
            else:
                work()
        except Exception:
            self._hltb_loading = False

    def _render_hltb(self) -> None:
        res = self._hltb_result
        if res is None:
            self.d_hltb.setText("HowLongToBeat: нет данных")
            self.d_hltb.setToolTip("Не удалось найти игру на HowLongToBeat (или нет сети)")
            return
        try:
            text = (
                f"HowLongToBeat: сюжет {float(res.main_hours):.1f} ч · "
                f"побочки {float(res.main_extra_hours):.1f} ч · "
                f"100% {float(res.completionist_hours):.1f} ч"
            )
        except Exception:
            text = "HowLongToBeat: нет данных"
        self.d_hltb.setText(text)
        self.d_hltb.setToolTip(str(getattr(res, "url", "") or "HowLongToBeat"))

    def _open_tracker_dialog(self) -> None:
        game = self._detail_game
        try:
            from .tracker_dialog import TrackerDialog

            TrackerDialog(self, self.host, list(self._all_games)).exec()
        except Exception:
            import traceback

            traceback.print_exc()
        if game is not None and self._detail_game is not None:
            self._refresh_tracker_line(self._detail_game)
        self._refresh_tracker_queue_chip()

    def _open_steam_accounts_dialog(self) -> None:
        try:
            from .steam_accounts_dialog import SteamAccountsDialog

            SteamAccountsDialog(self, self.host).exec()
        except Exception:
            import traceback

            traceback.print_exc()
        if self.view_stack.currentIndex() == 2:
            try:
                self.stats_view.refresh()
            except Exception:
                pass

    def _refresh_tracker_queue_chip(self) -> None:
        try:
            from steamdeck_manager.core import game_tracker

            entries = game_tracker.load()
            queue_n = sum(1 for e in entries if int(getattr(e, "queue_order", 0) or 0) > 0)
        except Exception:
            queue_n = 0
        self.tracker_queue_chip.set_state(
            f"Очередь: {queue_n}", icon_name="star", color=WARNING if queue_n else TEXT2,
        )
        self.tracker_queue_chip.setVisible(self.view_stack.currentIndex() == 0 and queue_n > 0)

    def _copy_game_path(self) -> None:
        game = self._detail_game
        if game is None or not game.full_path:
            return
        try:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(str(game.full_path))
            self.host.set_status("Путь к папке игры скопирован", "ok")
        except Exception:
            pass

    def _show_more_menu(self) -> None:
        menu = QMenu(self)
        act_transfer = QAction(make_icon("sync", VIOLET, 14), "Перенести…", menu)
        act_transfer.setEnabled(self.btn_transfer.isEnabled())
        act_transfer.setToolTip(self.btn_transfer.toolTip())
        act_transfer.triggered.connect(self._open_transfer_dialog)
        menu.addAction(act_transfer)
        act_tracker = QAction(make_icon("star", WARNING, 14), "Трекер…", menu)
        act_tracker.setEnabled(self.btn_tracker.isEnabled())
        act_tracker.setToolTip(self.btn_tracker.toolTip())
        act_tracker.triggered.connect(self._open_tracker_dialog)
        menu.addAction(act_tracker)
        menu.addSeparator()
        act_delete = QAction(make_icon("trash", DANGER, 14), self.btn_delete.text(), menu)
        act_delete.setEnabled(self.btn_delete.isEnabled())
        act_delete.setToolTip(self.btn_delete.toolTip())
        act_delete.triggered.connect(self._open_delete_dialog)
        menu.addAction(act_delete)
        menu.exec(self.btn_more.mapToGlobal(self.btn_more.rect().bottomLeft()))

    def _open_delete_dialog(self) -> None:
        game = self._detail_game
        if game is None or self._forecast_busy or self._deleting:
            return
        if not self.host.require_connection():
            return
        appid = str(game.appid or "")
        if not (appid and appid.isdigit()):
            self.host.msg_warn("Удаление игры", "У игры не указан корректный AppID — удаление невозможно.")
            return
        self._forecast_busy = True
        self._update_details(self._detail_game)
        library_path = str(game.library_path or "")
        extra = list(getattr(self, "_libraries", None) or [])
        game_bytes = int(getattr(game, "size_bytes", 0) or 0)

        def job(ssh, ops):
            from steamdeck_manager.core.delete_forecast import fetch_delete_forecast

            return fetch_delete_forecast(
                ssh, appid, game_bytes=game_bytes, library_path=library_path, extra_libraries=extra or None
            )

        def ok(forecast) -> None:
            self._forecast_busy = False
            self._update_details(self._detail_game)
            self._confirm_delete_game(game, forecast)

        def err(message: str) -> None:
            self._forecast_busy = False
            self._update_details(self._detail_game)
            self.host.set_status("Не удалось рассчитать прогноз удаления", "error")
            self.host.msg_error("Удаление игры", f"Не удалось рассчитать освобождаемое место:\n{message}")

        self.host.set_status(f"Расчёт освобождаемого места: {game.name}…", "info")
        self.host.run_remote("delete-forecast", job, on_ok=ok, on_err=err, auto_reconnect=True)

    def _confirm_delete_game(self, game: SteamGame, forecast) -> None:
        appid = str(game.appid or "")
        show_name = str(game.name or appid)
        try:
            total = int(getattr(forecast, "total_bytes", 0) or 0)
            lines = [
                f"Удалить «{show_name}» с Steam Deck?",
                "",
                f"Прогноз освобождаемого места: {format_size(total)}",
            ]
            game_b = int(getattr(forecast, "game_bytes", 0) or 0)
            compat_b = int(getattr(forecast, "compatdata_bytes", 0) or 0)
            shader_b = int(getattr(forecast, "shadercache_bytes", 0) or 0)
            if game_b:
                lines.append(f"  • файлы игры: {format_size(game_b)}")
            if compat_b:
                lines.append(f"  • compatdata (префикс Proton): {format_size(compat_b)}")
            if shader_b:
                lines.append(f"  • shadercache: {format_size(shader_b)}")
            detail = str(getattr(forecast, "detail", "") or "").strip()
            if detail:
                lines += ["", detail]
        except Exception:
            lines = [f"Удалить «{show_name}» с Steam Deck?", "", "Прогноз места недоступен."]
        lines += [
            "",
            "На Deck будет отправлена команда Steam «Удалить игру» — подтвердите удаление в окне Steam. "
            "Файлы игры, compatdata и shadercache удалит Steam.",
        ]
        if not self.host.confirm("Удаление игры", "\n".join(lines), "Удалить игру", danger=True):
            return
        self._deleting = True
        self._update_details(self._detail_game)
        self.host.set_status(f"Отправка команды удаления: {show_name} (AppID {appid})…", "info")

        def on_ok(_result) -> None:
            self._deleting = False
            self._update_details(self._detail_game)
            self.host.set_status(f"Команда удаления отправлена в Steam: {show_name}", "ok")
            self.host.msg_info(
                "Удаление игры",
                f"Steam на Deck получил команду удаления:\n{show_name} (AppID {appid}).\n\n"
                "Подтвердите удаление в Steam на Deck, затем обновите список игр.",
            )

        def on_err(message: str) -> None:
            self._deleting = False
            self._update_details(self._detail_game)
            self.host.set_status("Не удалось отправить команду удаления", "error")
            self.host.msg_error("Удаление игры", f"Не удалось удалить «{show_name}»:\n{message}")

        self.host.run_remote(
            "uninstall-game",
            lambda ssh, ops: remote_uninstall(ssh, appid),
            on_ok=on_ok,
            on_err=on_err,
            auto_reconnect=True,
        )

    def _set_steam_map_visible(self, visible: bool) -> None:
        self.appid_map_box.setVisible(bool(visible))

    def _update_steam_map_details(self, game: SteamGame) -> None:
        self._set_steam_map_visible(True)
        mapped, manual = ("", False)
        try:
            mapped, manual = get_steam_appid(game.appid, self._settings)
        except Exception:  # noqa: BLE001
            mapped, manual = ("", False)
        if mapped:
            self.d_steam_map.setText(str(mapped))
            self.d_steam_map.setStyleSheet(f"color: {TEXT}; background: transparent;")
            self.d_steam_map.setToolTip(
                tr(f"Steam AppID {mapped} используется для отчётов сообщества этой игры")
            )
            self.d_steam_kind.setText(tr("вручную") if manual else tr("авто"))
            self.d_steam_kind.setStyleSheet(
                f"color: {SUCCESS if manual else CYAN}; background: transparent;"
            )
            self.d_steam_kind.setVisible(True)
            self.btn_appid_map.setText(tr("Изменить"))
            self.btn_appid_map.setToolTip(
                tr("Изменить Steam AppID для ярлыка (отчёты Deck Verified / ShareDeck / SteamDeckHQ / SteamFPS)")
            )
            self.btn_appid_reset.setVisible(True)
            self.btn_appid_reset.setEnabled(True)
        else:
            self.d_steam_map.setText(tr("не указан"))
            self.d_steam_map.setStyleSheet(f"color: {MUTED}; background: transparent;")
            self.d_steam_map.setToolTip(
                tr(
                    "Можно указать Steam AppID вручную — отчёты Deck Verified / ShareDeck / "
                    "SteamDeckHQ / SteamFPS подтянутся для этой игры (по умолчанию поиск по названию)"
                )
            )
            self.d_steam_kind.setVisible(False)
            self.btn_appid_map.setText(tr("Указать Steam AppID…"))
            self.btn_appid_map.setToolTip(
                tr("Сопоставить ярлык Non-Steam с игрой в Steam по AppID — для отчётов сообщества и FPS")
            )
            self.btn_appid_reset.setVisible(False)
        self.btn_appid_map.setEnabled(not bool(game.is_tool))

    def _open_appid_dialog(self) -> None:
        game = self._detail_game
        if game is None or not is_non_steam_appid(str(game.appid)):
            return
        current, _manual = ("", False)
        try:
            current, _manual = get_steam_appid(game.appid, self._settings)
        except Exception:  # noqa: BLE001
            current = ""
        label = tr(
            f"Укажите Steam AppID для «{game.name}» (например, 2582320 для Mixtape). "
            "Оставьте поле пустым, чтобы сбросить сопоставление и искать по названию."
        )
        while True:
            answer = _ask_text(self, tr("Steam AppID для ярлыка"), label, current)
            if answer is None:
                return
            raw = str(answer).strip()
            if not raw:
                self._reset_appid_map()
                return
            normalized = normalize_steam_appid(raw)
            if normalized:
                break
            current = raw
            label = tr(
                "Некорректный Steam AppID: нужны только цифры от 1 до 2147483647 "
                "(AppID ярлыков Non-Steam не подходят). Попробуйте ещё раз:"
            )
        ok = set_steam_appid(game.appid, normalized, manual=True, settings=self._settings)
        if not ok:
            self.host.msg_warn(tr("Steam AppID"), tr("Не удалось сохранить Steam AppID."))
            return
        self.host.set_status(tr(f"{game.name}: Steam AppID {normalized} сохранён"), "ok")
        self._update_details(self._detail_game)

    def _reset_appid_map(self) -> None:
        game = self._detail_game
        if game is None:
            return
        try:
            clear_steam_appid(game.appid, self._settings)
        except Exception:  # noqa: BLE001
            pass
        self.host.set_status(tr(f"{game.name}: сопоставление со Steam сброшено"), "info")
        self._update_details(self._detail_game)

    def _proton_text(self, game: SteamGame) -> str:
        """Строка «Proton: …» для деталей игры по mapping из config.vdf."""
        if self._proton_error:
            return "—"
        if self._proton_mapping is None:
            return "…" if self._proton_loading else "—"
        appid = str(game.appid or "")
        mapping = self._proton_mapping
        name = str(mapping.get(appid) or "").strip()
        if name:
            return name
        default = str(mapping.get("0") or "").strip()
        if default:
            return f"по умолчанию: {default}"
        return "не задан (Steam выберет сам)"

    def _has_transfer_target(self, game: SteamGame) -> bool:
        """Есть ли куда переносить: другая зарегистрированная библиотека или съёмный носитель."""
        lib = norm_remote_path(getattr(game, "library_path", ""))
        if not lib:
            return False
        if self._libraries is not None:
            return any(norm_remote_path(other) and norm_remote_path(other) != lib for other in self._libraries)
        # библиотеки ещё не загружены (или ошибка) — ориентируемся на смонтированные носители
        return bool(mounted_devices(self._devices))

    def _saves_backups_count(self, appid: str) -> int:
        try:
            return len(list_save_backups(appid) or [])
        except Exception:  # noqa: BLE001
            return 0

    # ------------------------------------------------------------------ действия
    def _launch_selected(self) -> None:
        game = self._detail_game
        if game is None or self._launching:
            return
        if not self.host.require_connection():
            return
        if not (game.appid and game.appid.isdigit()):
            self.host.msg_warn("Запуск игры", "У игры не указан корректный AppID — запуск невозможен.")
            return
        # Родительский контроль: лимиты/время тишины и PIN на запуск (если включён).
        try:
            from .parental_dialog import request_game_launch

            if not request_game_launch(self, self.host, str(game.appid), str(game.name or "")):
                return
        except Exception:
            import traceback

            traceback.print_exc()
        self._launching = True
        self.btn_launch.setText("Запуск…")
        self.btn_launch.setEnabled(False)
        self.host.set_status(f"Запуск игры: {game.name} (AppID {game.appid})…", "info")

        def on_ok(_result) -> None:
            self._launching = False
            self._update_details(self._detail_game)
            try:
                note = getattr(self.host, "note_game_launched", None)
                if callable(note):
                    note(game.name, str(game.appid))
            except Exception:
                pass
            self.host.set_status(f"Команда запуска отправлена: {game.name}", "ok")
            self.host.msg_info(
                "Запуск игры",
                f"Команда запуска отправлена в Steam:\n{game.name} (AppID {game.appid}).\n\n"
                "Steam должен быть запущен на Deck — игра появится в библиотеке и начнёт запускаться.",
            )

        def on_err(message: str) -> None:
            self._launching = False
            self._update_details(self._detail_game)
            self.host.set_status("Не удалось запустить игру", "error")
            self.host.msg_error("Запуск игры", f"Не удалось запустить «{game.name}»:\n{message}")

        self.host.run_remote("launch-game", lambda ssh, ops: launch_game(ssh, game.appid), on_ok=on_ok, on_err=on_err)

    def _open_folder(self) -> None:
        game = self._detail_game
        if game is None or not game.full_path:
            return
        if not self.host.require_connection():
            return
        self.host.go_to_files(game.full_path)

    # ------------------------------------------------------------------ сохранения / перенос (v12)
    def _make_saves_dialog(self, game: SteamGame) -> SavesDialog:
        return SavesDialog(self, self.host, game, settings=self._settings)

    def _open_saves_dialog(self) -> None:
        game = self._detail_game
        if game is None or not (game.appid and str(game.appid).isdigit()):
            return
        if not self.host.require_connection():
            return
        dlg = self._make_saves_dialog(game)
        dlg.exec()
        if not self._covers_shutdown:
            self._update_details(self._detail_game)

    def _make_transfer_dialog(self, game: SteamGame) -> TransferDialog:
        return TransferDialog(self, self.host, game, on_transferred=self._on_game_transferred)

    def _open_transfer_dialog(self) -> None:
        game = self._detail_game
        if game is None or not (game.appid and str(game.appid).isdigit()):
            return
        if not self.host.require_connection():
            return
        dlg = self._make_transfer_dialog(game)
        dlg.exec()
        if not self._covers_shutdown:
            self._update_details(self._detail_game)

    def _on_game_transferred(self) -> None:
        """Игра переехала в другую библиотеку: перечитать список игр, носители и библиотеки."""
        if self._covers_shutdown:
            return
        if getattr(self.host, "connected", False):
            self._load_games()

    # ------------------------------------------------------------------ FPS и настройки (v13)
    def _make_perf_dialog(self, game: SteamGame) -> GamePerfDialog:
        return GamePerfDialog(self, self.host, game, settings=self._settings)

    def _open_perf_dialog(self) -> None:
        game = self._detail_game
        if game is None or not (game.appid and str(game.appid).isdigit()):
            return
        if not self.host.require_connection():
            return
        dlg = self._make_perf_dialog(game)
        dlg.exec()
        if not self._covers_shutdown:
            self._update_details(self._detail_game)
