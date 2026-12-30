"""Страница «Моды»: каталоги Nexus Mods и Thunderstore, предпросмотр и безопасная установка модов.

Nexus Mods (GraphQL) и Thunderstore работают с ПК в фоновых потоках; установка/удаление архивов
на Deck — через SSH (``preview_mod_archive`` → ``InstallPreviewDialog`` → ``install_mod_archive``
с резервной копией перезаписываемых файлов; ``uninstall_mod_record`` с восстановлением).
Список установленного хранится локально в ``ModInstallStore``.
"""

from __future__ import annotations

import os
import re
import webbrowser
from types import SimpleNamespace
from typing import Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QSplitter,
    QStackedWidget,
    QTextEdit,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    ModConflict,
    ModInstallPreview,
    ModInstallRecord,
    ModInstallStore,
    ModsError,
    ModTargetSuggestion,
    NexusGame,
    NexusMod,
    SettingsStore,
    SteamGame,
    TSCommunity,
    TSInstallStep,
    TSPackage,
    TSVersion,
    ThunderstoreError,
    clean_bbcode_description,
    detect_mod_target,
    find_latest_downloaded_archive,
    install_mod_archive,
    list_games,
    nexus_mod_details,
    nexus_mod_url,
    nexus_search_games,
    nexus_search_mods,
    preview_mod_archive,
    target_presets_for,
    ts_archive_layout,
    ts_download_package,
    ts_filter_packages,
    ts_find_community,
    ts_get_package,
    ts_install_plan,
    ts_is_bepinex_pack,
    ts_list_communities,
    ts_list_packages,
    uninstall_mod_record,
)

from ..i18n import tr
from .common import format_mtime, format_size, plural_ru, shorten_text, temp_subdir, user_profile_dir
from .dialogs import ask_text
from .covers import cover_loader, make_thumb_pixmap
from .mods_dialogs import InstallPreviewDialog
from .pages_games_install import ElidedLabel
from .theme import (
    BLUE,
    CYAN,
    DANGER,
    MUTED,
    SUCCESS,
    TEXT,
    TEXT2,
    VIOLET,
    WARNING,
    font,
)
from .widgets import (
    Card,
    ComboBox,
    EmptyState,
    FlowLayout,
    IconBadge,
    SegmentedControl,
    Tile,
    make_button,
    make_label,
    make_pixmap,
    make_search_edit,
    wrap_scroll,
)

TARGET_CUSTOM_LABEL = "Другая папка…"
TARGET_AUTO_DATA = "__auto__"
TARGET_DEFAULT_TOOLTIP = "Папка внутри папки игры, куда будут распакованы файлы мода"
ARCHIVE_FILTER = "Архивы модов (*.zip *.7z *.rar *.tar *.tar.gz *.tgz *.tar.bz2 *.tar.xz)"
DOWNLOAD_HINT = (
    "Скачайте архив на странице Nexus (Manual Download), затем нажмите "
    "«Установить из файла…» или «Последний скачанный»."
)
NO_ARCHIVE_MSG = "Свежий архив не найден в Загрузках"

SOURCE_NEXUS = "nexus"
SOURCE_THUNDERSTORE = "thunderstore"
TS_PLUGINS_SUBDIR = "BepInEx/plugins"
TS_BEPINEX_NAMESPACE = "BepInEx"
TS_BEPINEX_PACK = "BepInExPack"
TS_BEPINEX_PACK_IL2CPP = "BepInExPack_IL2CPP"
NEXUS_SORT_OPTIONS = (
    ("По загрузкам", "downloads"),
    ("По эндорсам", "endorsements"),
    ("Новые", "updated"),
    ("По релевантности", "relevance"),
)
TS_SORT_OPTIONS = (
    ("По загрузкам", "downloads"),
    ("По рейтингу", "rating"),
    ("Новые", "newest"),
    ("По названию", "name"),
)
TS_HINT_IDLE = "Пакеты Thunderstore ставятся в BepInEx/plugins · зависимости устанавливаются автоматически"


# ---------------------------------------------------------------------------
# Вспомогательные функции
# ---------------------------------------------------------------------------


def format_count(n) -> str:
    """Число в коротком виде: 1.2 млн, 12.3 тыс., 987."""
    try:
        v = float(n or 0)
    except (TypeError, ValueError):
        return "0"
    if v >= 1_000_000:
        text = f"{v / 1_000_000:.1f}".rstrip("0").rstrip(".")
        return tr(f"{text} млн")
    if v >= 1_000:
        text = f"{v / 1_000:.1f}".rstrip("0").rstrip(".")
        return tr(f"{text} тыс.")
    return str(int(v))


def _clip_text(text: str, limit: int = 120) -> str:
    value = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(value) <= limit:
        return value
    return value[: max(0, limit - 1)].rstrip() + "…"


def _norm_name(name: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]+", "", str(name or "").casefold())


def _plain_name(name: str) -> str:
    return re.sub(r"\s+", " ", str(name or "").strip().casefold())


# суффиксы-издания/части, которые НЕ считаются уверенным совпадением названий
# («Grand Theft Auto V Legacy» ≠ «Grand Theft Auto V», «Hades II» ≠ «Hades»)
_NEXUS_SUFFIX_TOKENS = frozenset(
    {
        "legacy", "enhanced", "definitive", "edition", "remastered", "remake", "goty",
        "complete", "deluxe", "ultimate", "classic", "redux", "anniversary", "collection",
        "trilogy", "bundle", "demo", "beta", "vr", "expanded", "extended", "gold",
        "platinum", "royal", "director", "directors", "hd", "plus",
        "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii",
    }
)


def _confident_nexus_match(game_name: str, found) -> Optional[NexusGame]:
    """Уверенное совпадение игры Steam с игрой Nexus Mods по названию.

    Учитываются только точное/compact-равенство (без пробелов и пунктуации,
    «Dead by Daylight» == «Dead By Daylight») либо префикс с разделителем
    «пробел/двоеточие» («The Witcher 3» ↔ «The Witcher 3: Wild Hunt»).
    Суффиксы-издания/части (Legacy, Enhanced, Definitive Edition, 2, II…) и
    похожие по подстроке игры («HavenCraft» для «Raft») уверенным совпадением
    не считаются.
    """
    want = _norm_name(game_name)
    if not want:
        return None
    games = [g for g in (found or []) if g is not None]
    for ng in games:
        if _norm_name(getattr(ng, "name", "")) == want:
            return ng
    plain_want = _plain_name(game_name)
    if not plain_want:
        return None
    for ng in games:
        plain = _plain_name(getattr(ng, "name", ""))
        if not plain or plain == plain_want:
            continue
        short, long_ = (plain_want, plain) if len(plain_want) < len(plain) else (plain, plain_want)
        if not long_.startswith(short):
            continue
        tail = long_[len(short):]
        if tail[:1] not in (" ", ":"):
            continue
        rest = tail.lstrip(" :").strip()
        if not rest:
            continue
        first = re.split(r"[\s:]+", rest, maxsplit=1)[0]
        if not first or first[:1].isdigit() or first in _NEXUS_SUFFIX_TOKENS:
            continue
        return ng
    return None


def normalize_subdir(value: str) -> Optional[str]:
    """Нормализовать относительный путь установки (posix). None — недопустимый путь."""
    text = str(value or "").strip().replace("\\", "/")
    text = text.strip("/")
    if not text:
        return ""
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def keywords_for(mod_name: str, game_name: str) -> list[str]:
    """Ключевые слова для поиска свежего архива в Загрузках (слова длиной >= 3)."""
    words: list[str] = []
    for source in (mod_name or "", game_name or ""):
        for word in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", str(source)):
            low = word.casefold()
            if len(low) >= 3 and low not in words:
                words.append(low)
    return words[:8]


def _join_target(game_dir: str, subdir: str) -> str:
    base = str(game_dir or "").rstrip("/")
    sub = str(subdir or "").strip("/")
    return f"{base}/{sub}" if sub else base


def _record_overwritten(rec) -> list[str]:
    return [str(x) for x in (getattr(rec, "overwritten_files", None) or [])]


def _record_created(rec) -> list[str]:
    """Созданные модом файлы; для legacy-записей — все files."""
    created = [str(x) for x in (getattr(rec, "created_files", None) or [])]
    overwritten = _record_overwritten(rec)
    files = [str(x) for x in (getattr(rec, "files", None) or [])]
    if not created and not overwritten:
        return files
    return created


def record_file_stats(record) -> tuple[int, int, int, bool]:
    """(всего файлов, создано, перезаписано, есть резервная копия на Deck)."""
    files = list(getattr(record, "files", None) or [])
    created = _record_created(record)
    overwritten = _record_overwritten(record)
    backup = str(getattr(record, "backup_path", "") or "")
    return len(files), len(created), len(overwritten), bool(overwritten and backup)


def install_summary_text(records, target: str = "") -> str:
    """Итог установки: «Установлено файлов: N (создано C, перезаписано O, резервная копия на Deck)»."""
    files = created = overwritten = 0
    backup = False
    for rec in records or []:
        r_files, r_created, r_overwritten, r_backup = record_file_stats(rec)
        files += r_files
        created += r_created
        overwritten += r_overwritten
        backup = backup or r_backup
    if overwritten:
        tail = ", резервная копия на Deck" if backup else ""
        text = f"Установлено файлов: {files} (создано {created}, перезаписано {overwritten}{tail})"
    else:
        text = f"Установлено файлов: {files}"
    if target:
        text += f" → {target}"
    return text


def _ts_version_key(value: str) -> tuple:
    return tuple(int(p) for p in re.findall(r"\d+", str(value or "")))


def ts_version_newer(latest: str, installed: str) -> bool:
    """Новее ли версия ``latest`` установленной ``installed``."""
    latest = str(latest or "").strip()
    installed = str(installed or "").strip()
    if not latest or not installed or latest == installed:
        return False
    a, b = _ts_version_key(latest), _ts_version_key(installed)
    if a and b:
        return a > b
    return True


def ts_dep_display(dep: str) -> str:
    """«BepInEx-BepInExPack-5.4.2305» → «BepInExPack 5.4.2305 (BepInEx-BepInExPack)»."""
    raw = str(dep or "").strip()
    if not raw:
        return "—"
    if "-" in raw:
        ns, _, rest = raw.partition("-")
        if "-" in rest:
            name, _, ver = rest.rpartition("-")
            if name and ver:
                return f"{name} {ver} ({ns}-{name})"
    return raw


def _ts_date_text(value: str) -> str:
    text = str(value or "").strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        return text[:10]
    return text[:16]


def _make_placeholder(icon_name: str, color: str, title: str, hint: str):
    w = QWidget()
    w.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
    lay = QVBoxLayout(w)
    lay.setContentsMargins(16, 16, 16, 16)
    lay.setSpacing(0)
    lay.addStretch(1)
    badge = IconBadge(icon_name, color, 46, 21)
    lay.addWidget(badge, 0, Qt.AlignmentFlag.AlignHCenter)
    lay.addSpacing(10)
    title_lbl = make_label(title, 14, 600, TEXT2)
    title_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    title_lbl.setWordWrap(True)
    lay.addWidget(title_lbl)
    lay.addSpacing(4)
    hint_lbl = make_label(hint, 11, 500, MUTED, wrap=True)
    hint_lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    lay.addWidget(hint_lbl)
    lay.addStretch(1)
    return w, badge, title_lbl, hint_lbl


# ---------------------------------------------------------------------------
# Строка результата поиска
# ---------------------------------------------------------------------------


class NexusModRow(Tile):
    """Карточка мода в результатах поиска Nexus Mods."""

    def __init__(
        self,
        mod: NexusMod,
        icon: Optional[QPixmap],
        on_click,
        show_game: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            parent, padding=(10, 8, 10, 8), radius=12, bg=QColor(255, 255, 255, 9), border=QColor(255, 255, 255, 18)
        )
        self.mod = mod
        self._on_click = on_click
        self._selected = False
        self._has_icon = icon is not None
        self.show_game = bool(show_game)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(66, 40)
        self.icon_label.setPixmap(make_thumb_pixmap(icon, mod.name or "?", 66, 40, 8.0))
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(2)
        self.title_label = ElidedLabel(mod.name or f"Мод {mod.mod_id}", 13, 600, TEXT)
        col.addWidget(self.title_label)
        self.desc_label = make_label(_clip_text(mod.summary, 118), 11, 500, TEXT2, wrap=True)
        self.desc_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.desc_label)
        meta = (
            f"<span style='color:{CYAN}; font-weight:600'>↓ {format_count(mod.downloads)}</span>"
            f" <span style='color:{MUTED}'>· ♥ {format_count(mod.endorsements)}</span>"
        )
        if mod.category:
            meta += f" <span style='color:{MUTED}'>· {mod.category}</span>"
        if self.show_game and mod.game_name:
            meta += f" <span style='color:{TEXT2}'>· {mod.game_name}</span>"
        self.meta_label = make_label(meta, 10, 500, TEXT2)
        self.meta_label.setTextFormat(Qt.TextFormat.RichText)
        self.meta_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.meta_label)
        row.addLayout(col, 1)
        self.body.addLayout(row)

    @property
    def icon_key(self) -> str:
        return f"nexus-{self.mod.game_id}-{self.mod.mod_id}"

    def set_icon_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is None or pixmap.isNull():
            return
        self._has_icon = True
        self.icon_label.setPixmap(make_thumb_pixmap(pixmap, self.mod.name or "?", 66, 40, 8.0))

    def set_selected(self, on: bool) -> None:
        on = bool(on)
        if on == self._selected:
            return
        self._selected = on
        self._border = QColor(CYAN) if on else QColor(255, 255, 255, 18)
        self._bg = QColor(34, 211, 238, 20) if on else QColor(255, 255, 255, 9)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_click is not None:
            self._on_click(self.mod)
            event.accept()
            return
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Карточка пакета Thunderstore
# ---------------------------------------------------------------------------


class TSPackageRow(Tile):
    """Карточка пакета Thunderstore в каталоге сообщества."""

    def __init__(
        self,
        pkg: TSPackage,
        icon: Optional[QPixmap],
        on_click,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            parent, padding=(10, 8, 10, 8), radius=12, bg=QColor(255, 255, 255, 9), border=QColor(255, 255, 255, 18)
        )
        self.pkg = pkg
        self._on_click = on_click
        self._selected = False
        self._has_icon = icon is not None
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        row = QHBoxLayout()
        row.setSpacing(10)
        self.icon_label = QLabel(self)
        self.icon_label.setFixedSize(66, 40)
        self.icon_label.setPixmap(make_thumb_pixmap(icon, pkg.name or "?", 66, 40, 8.0))
        row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(2)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.title_label = ElidedLabel(pkg.name or pkg.full_name, 13, 600, TEXT)
        top.addWidget(self.title_label, 1)
        latest = pkg.latest
        deps = list(getattr(latest, "dependencies", None) or []) if latest is not None else []
        self.deps_count = len(deps)
        self.deps_badge: Optional[QLabel] = None
        if deps:
            self.deps_badge = make_label(f"зависимости: {len(deps)}", 10, 600, "#FBBF24")
            self.deps_badge.setStyleSheet(
                "color: #FBBF24; background: rgba(245,158,11,28); border: 1px solid rgba(245,158,11,70);"
                " border-radius: 7px; padding: 1px 6px;"
            )
            self.deps_badge.setToolTip("Пакет требует зависимостей — они установятся автоматически")
            top.addWidget(self.deps_badge, 0)
        col.addLayout(top)
        self.desc_label = make_label(_clip_text(pkg.description, 118), 11, 500, TEXT2, wrap=True)
        self.desc_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.desc_label)
        cats = ", ".join(str(c) for c in (pkg.categories or [])[:2])
        meta = (
            f"<span style='color:{CYAN}; font-weight:600'>↓ {format_count(pkg.downloads)}</span>"
            f" <span style='color:{MUTED}'>· ★ {pkg.rating_score} · {pkg.namespace}</span>"
        )
        if cats:
            meta += f" <span style='color:{MUTED}'>· {cats}</span>"
        self.meta_label = make_label(meta, 10, 500, TEXT2)
        self.meta_label.setTextFormat(Qt.TextFormat.RichText)
        self.meta_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(self.meta_label)
        row.addLayout(col, 1)
        self.body.addLayout(row)

    @property
    def icon_key(self) -> str:
        return f"ts-{self.pkg.namespace}-{self.pkg.name}"

    def set_icon_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        if pixmap is None or pixmap.isNull():
            return
        self._has_icon = True
        self.icon_label.setPixmap(make_thumb_pixmap(pixmap, self.pkg.name or "?", 66, 40, 8.0))

    def set_selected(self, on: bool) -> None:
        on = bool(on)
        if on == self._selected:
            return
        self._selected = on
        self._border = QColor(CYAN) if on else QColor(255, 255, 255, 18)
        self._bg = QColor(34, 211, 238, 20) if on else QColor(255, 255, 255, 9)
        self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._on_click is not None:
            self._on_click(self.pkg)
            event.accept()
            return
        super().mousePressEvent(event)


# ---------------------------------------------------------------------------
# Страница «Моды»
# ---------------------------------------------------------------------------


class ModsPage(QWidget):
    def __init__(self, host) -> None:
        super().__init__()
        self.host = host
        self._connected = False
        self._closed = False

        try:
            self._settings = SettingsStore()
        except Exception:
            self._settings = None
        try:
            self._store = ModInstallStore()
        except Exception:
            self._store = None

        self._games: list[SteamGame] = []
        self._games_loading = False
        self._games_seq = 0
        self._combo_guard = False
        self._game: Optional[SteamGame] = None

        self._presets: list[dict] = []
        self._target_subdir = ""
        self._auto_mode = True
        self._auto_suggestion: Optional[ModTargetSuggestion] = None
        self._detecting = False
        self._detect_seq = 0

        self._nexus_games: list[NexusGame] = []
        self._nexus_game: Optional[NexusGame] = None
        self._nexus_loading = False
        self._nexus_seq = 0
        self._nexus_lookup_done = False
        self._nexus_match: Optional[NexusGame] = None
        self._auto_search_pending = False

        self._searching = False
        self._search_seq = 0
        self._last_query = ""
        self._mods: list[NexusMod] = []
        self._result_rows: list[NexusModRow] = []

        self._selected_mod: Optional[NexusMod] = None
        self._details_seq = 0

        self._installing = False
        self._install_seq = 0

        self._records: list[ModInstallRecord] = []
        self._records_by_id: dict[str, ModInstallRecord] = {}
        self._deleting = False
        self._delete_seq = 0

        self._mod_icons: dict[str, QPixmap] = {}
        self._covers = cover_loader()
        self._covers.ready.connect(self._on_cover_ready)

        # --- источник каталога: Nexus Mods | Thunderstore
        self._source = SOURCE_NEXUS
        self._source_manual = False  # ручной выбор источника для текущей игры
        self._source_guard = False
        self._sort_guard = False
        # --- Thunderstore: сообщества, каталог, выбранный пакет
        self._ts_communities: list[TSCommunity] = []
        self._ts_communities_loading = False
        self._ts_communities_error = False
        self._ts_communities_seq = 0
        self._ts_match: Optional[TSCommunity] = None
        self._ts_match_done = False
        self._ts_community: Optional[TSCommunity] = None
        self._ts_auto_seq = 0
        self._ts_catalog_loading = False
        self._ts_catalog_seq = 0
        self._ts_catalog_progress = (0, 0)
        self._ts_loaded_slug = ""
        self._ts_packages: list[TSPackage] = []
        self._ts_visible: list[TSPackage] = []
        self._ts_rows: list[TSPackageRow] = []
        self._selected_ts: Optional[TSPackage] = None
        self._ts_pending_reselect = ""
        # --- конвейер установки (архив / Thunderstore / BepInEx)
        self._install_ctx: Optional[dict] = None
        self._preview_dialog: Optional[InstallPreviewDialog] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 8, 24, 14)
        root.setSpacing(8)

        # --- строка 1: выбор установленной игры Steam
        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(make_label("Игра:", 11, 600, MUTED))
        self.game_combo = ComboBox()
        self.game_combo.setFixedHeight(38)
        self.game_combo.setMinimumHeight(38)
        self.game_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.game_combo.setToolTip("Установленная игра Steam на Deck, в папку которой ставятся моды")
        self.game_combo.activated.connect(self._on_game_activated)
        self.game_combo.setEnabled(False)
        row1.addWidget(self.game_combo, 1)
        self.btn_refresh_games = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=38)
        self.btn_refresh_games.setToolTip("Обновить список установленных игр Steam на Deck")
        self.btn_refresh_games.clicked.connect(self._load_games)
        self.btn_refresh_games.setEnabled(False)
        row1.addWidget(self.btn_refresh_games)
        root.addLayout(row1)

        # --- строка 2: папка игры и папка установки мода
        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(make_label("Папка игры:", 11, 600, MUTED))
        self.game_path_label = ElidedLabel("—", 11, 500, TEXT2)
        row2.addWidget(self.game_path_label, 1)
        row2.addSpacing(8)
        row2.addWidget(make_label("Установка в:", 11, 600, MUTED))
        self.target_combo = ComboBox()
        self.target_combo.setFixedHeight(34)
        self.target_combo.setMinimumHeight(34)
        self.target_combo.setFixedWidth(344)
        self.target_combo.setToolTip(TARGET_DEFAULT_TOOLTIP)
        self.target_combo.activated.connect(self._on_target_activated)
        self.target_combo.setEnabled(False)
        row2.addWidget(self.target_combo)
        root.addLayout(row2)

        # --- строка 3: привязка к Nexus Mods / сообществу Thunderstore + «Каталог | Установленные»
        row3 = QHBoxLayout()
        row3.setSpacing(8)
        self.bind_label = make_label("Игра на Nexus:", 11, 600, MUTED)
        row3.addWidget(self.bind_label)

        self.nexus_bind_host = QWidget()
        self.nexus_bind_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        nb = QHBoxLayout(self.nexus_bind_host)
        nb.setContentsMargins(0, 0, 0, 0)
        nb.setSpacing(8)
        self.nexus_combo = ComboBox()
        self.nexus_combo.setFixedHeight(34)
        self.nexus_combo.setMinimumHeight(34)
        self.nexus_combo.setFixedWidth(236)
        self.nexus_combo.setToolTip("Игра на Nexus Mods для поиска модов (или «Все игры»)")
        self.nexus_combo.activated.connect(self._on_nexus_activated)
        self.nexus_combo.setEnabled(False)
        nb.addWidget(self.nexus_combo)
        self.nexus_hint = ElidedLabel("", 11, 500, MUTED)
        nb.addWidget(self.nexus_hint, 1)
        row3.addWidget(self.nexus_bind_host, 1)

        self.ts_bind_host = QWidget()
        self.ts_bind_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        tb = QHBoxLayout(self.ts_bind_host)
        tb.setContentsMargins(0, 0, 0, 0)
        tb.setSpacing(8)
        self.ts_community_combo = ComboBox()
        self.ts_community_combo.setFixedHeight(34)
        self.ts_community_combo.setMinimumHeight(34)
        self.ts_community_combo.setFixedWidth(224)
        self.ts_community_combo.setToolTip("Сообщество Thunderstore для каталога пакетов")
        self.ts_community_combo.activated.connect(self._on_ts_community_activated)
        self.ts_community_combo.setEnabled(False)
        tb.addWidget(self.ts_community_combo)
        self.ts_hint = ElidedLabel("", 11, 500, MUTED)
        tb.addWidget(self.ts_hint, 1)
        self.ts_bind_host.setVisible(False)
        row3.addWidget(self.ts_bind_host, 1)

        self.mode_seg = SegmentedControl(["Каталог", "Установленные"])
        self.mode_seg.setFixedWidth(280)
        self.mode_seg.setFixedHeight(36)
        self.mode_seg.changed.connect(self._on_mode_changed)
        row3.addWidget(self.mode_seg)
        root.addLayout(row3)

        # --- плашка «Установить BepInEx (Mono/IL2CPP)»: авто-цель BepInEx/plugins, но BepInEx не найден
        self.bepinex_bar = Tile(
            padding=(10, 4, 10, 4),
            radius=11,
            bg=QColor(245, 158, 11, 20),
            border=QColor(245, 158, 11, 78),
        )
        bb = QHBoxLayout()
        bb.setSpacing(8)
        self.bepinex_badge = IconBadge("package-open", WARNING, 22, 12, parent=self.bepinex_bar)
        bb.addWidget(self.bepinex_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.bepinex_label = make_label(
            "BepInEx не найден в папке игры — без него моды Thunderstore могут не заработать.",
            11,
            600,
            "#FCD34D",
        )
        self.bepinex_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        bb.addWidget(self.bepinex_label, 1)
        self.btn_bepinex = make_button(
            "Установить BepInEx (Mono)", "primary", icon_name="download", height=32, parent=self.bepinex_bar
        )
        self.btn_bepinex.setToolTip(
            "Скачать BepInExPack с Thunderstore и установить в корень папки игры (с предпросмотром файлов)"
        )
        self.btn_bepinex.clicked.connect(self._install_bepinex)
        bb.addWidget(self.btn_bepinex, 0, Qt.AlignmentFlag.AlignVCenter)
        self.bepinex_bar.body.addLayout(bb)
        self.bepinex_bar.setVisible(False)
        root.addWidget(self.bepinex_bar)

        # --- основная область: заглушка или контент
        self.main_stack = QStackedWidget()
        self.main_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.empty_state = EmptyState(
            "puzzle",
            VIOLET,
            "Нет подключения",
            "Подключитесь к Steam Deck на странице «Подключение» — здесь появятся установленные игры, "
            "каталог модов Nexus Mods и установка архивов в папку игры.",
        )
        # фиксированная ширина подсказки — QLabel с переносом корректно считает высоту
        self.empty_state._hint.setFixedWidth(460)
        self.main_stack.addWidget(self.empty_state)

        self.content = QWidget()
        self.content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        cl = QVBoxLayout(self.content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        self.view_stack = QStackedWidget()
        self.view_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.view_stack.addWidget(self._build_catalog_view())
        self.view_stack.addWidget(self._build_installed_view())
        cl.addWidget(self.view_stack, 1)
        self.main_stack.addWidget(self.content)
        root.addWidget(self.main_stack, 1)

        self._on_mode_changed(0, announce=False)
        self._update_controls_state()

    # ================================================================== построение UI
    def _build_catalog_view(self) -> QWidget:
        split = QSplitter(Qt.Orientation.Horizontal)
        split.setHandleWidth(10)
        split.setChildrenCollapsible(False)
        split.setStyleSheet("QSplitter::handle { background: transparent; }")

        # ---------- левая колонка: источник/поиск/сортировка/результаты
        lcard = Card(padding=(12, 10, 12, 10), radius=16)
        lcard.body.setSpacing(8)
        src_row = QHBoxLayout()
        src_row.setSpacing(8)
        self.source_seg = SegmentedControl(["Nexus Mods", "Thunderstore"])
        self.source_seg.setFixedHeight(34)
        self.source_seg.setFixedWidth(236)
        self.source_seg.setToolTip("Источник каталога модов: Nexus Mods или Thunderstore (BepInEx)")
        self.source_seg.changed.connect(self._on_source_changed)
        src_row.addWidget(self.source_seg)
        src_row.addStretch(1)
        lcard.body.addLayout(src_row)

        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.search_edit = make_search_edit("Поиск модов на Nexus Mods…", min_width=140)
        self.search_edit.setFixedHeight(36)
        self.search_edit.returnPressed.connect(self._on_search_clicked)
        srow.addWidget(self.search_edit, 1)
        self.btn_search = make_button("Найти", "primary", icon_name="search", height=36)
        self.btn_search.clicked.connect(self._on_search_clicked)
        srow.addWidget(self.btn_search)
        lcard.body.addLayout(srow)

        orow = QHBoxLayout()
        orow.setSpacing(8)
        orow.addWidget(make_label("Сортировка:", 11, 600, MUTED))
        self.sort_combo = ComboBox()
        self.sort_combo.setFixedHeight(34)
        self.sort_combo.setMinimumHeight(34)
        for caption, value in NEXUS_SORT_OPTIONS:
            self.sort_combo.addItem(caption, value)
        self.sort_combo.setFixedWidth(186)
        self.sort_combo.activated.connect(self._on_sort_changed)
        orow.addWidget(self.sort_combo)
        orow.addStretch(1)
        self.results_count_label = make_label("", 11, 600, MUTED)
        orow.addWidget(self.results_count_label, 0, Qt.AlignmentFlag.AlignVCenter)
        lcard.body.addLayout(orow)

        self.results_stack = QStackedWidget()
        self.results_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        (
            self.results_placeholder,
            self.results_badge,
            self.results_title,
            self.results_hint,
        ) = _make_placeholder(
            "puzzle",
            VIOLET,
            "Каталог модов Nexus Mods",
            "Выберите игру и нажмите «Найти» (или оставьте запрос пустым для популярных модов).",
        )
        self.results_stack.addWidget(self.results_placeholder)
        self.results_inner = QWidget()
        self.results_inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.results_box = QVBoxLayout(self.results_inner)
        self.results_box.setContentsMargins(0, 0, 4, 0)
        self.results_box.setSpacing(6)
        self.results_box.addStretch(1)
        self.results_scroll = wrap_scroll(self.results_inner)
        self.results_stack.addWidget(self.results_scroll)
        lcard.body.addWidget(self.results_stack, 1)
        split.addWidget(lcard)

        # ---------- правая колонка: детали мода
        rcard = Card(padding=(14, 12, 14, 12), radius=16)
        self.details_stack = QStackedWidget()
        self.details_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        (
            self.details_placeholder,
            self.details_badge,
            self.details_ph_title,
            self.details_ph_hint,
        ) = _make_placeholder(
            "puzzle",
            VIOLET,
            "Выберите мод",
            "Описание, ссылка на Nexus и кнопки скачивания/установки появятся здесь.",
        )
        self.details_stack.addWidget(self.details_placeholder)

        dw = QWidget()
        dw.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        dl = QVBoxLayout(dw)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(10)
        self.d_icon = QLabel()
        self.d_icon.setFixedSize(64, 42)
        head.addWidget(self.d_icon, 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        self.d_title = make_label("—", 15, 600, wrap=True)
        self.d_meta = make_label("", 11, 600, MUTED, wrap=True)
        self.d_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.d_stats = make_label("", 11, 500, TEXT2, wrap=True)
        self.d_stats.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.d_title)
        hcol.addWidget(self.d_meta)
        hcol.addWidget(self.d_stats)
        hcol.addStretch(1)
        head.addLayout(hcol, 1)
        dl.addLayout(head)

        self.d_nexus_tile = Tile(
            padding=(9, 5, 9, 5), radius=10, bg=QColor(59, 130, 246, 22), border=QColor(59, 130, 246, 64)
        )
        nx_row = QHBoxLayout()
        nx_row.setSpacing(8)
        nx_row.addWidget(IconBadge("globe", BLUE, 20, 12))
        self.d_nexus_label = make_label("", 11, 600, "#B9C7DC")
        self.d_nexus_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        nx_row.addWidget(self.d_nexus_label, 1)
        self.d_nexus_tile.body.addLayout(nx_row)
        dl.addWidget(self.d_nexus_tile)

        self.d_desc = QTextEdit()
        self.d_desc.setReadOnly(True)
        self.d_desc.setFont(font(12, 500))
        self.d_desc.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.d_desc.setMinimumHeight(64)
        self.d_desc.setStyleSheet(
            "QTextEdit { background-color: rgba(255,255,255,7); border: 1px solid rgba(255,255,255,16);"
            " border-radius: 10px; padding: 6px 8px; color: #C7D2E4; selection-background-color: rgba(59,130,246,110);"
            " selection-color: #FFFFFF; }"
        )
        dl.addWidget(self.d_desc, 1)

        actions_host = QWidget()
        actions_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        flow = FlowLayout(actions_host, margin=0, spacing=6)
        self.btn_download = make_button("Скачать", "primary", icon_name="download", height=36)
        self.btn_download.setToolTip(DOWNLOAD_HINT)
        self.btn_download.clicked.connect(self._download_mod)
        flow.addWidget(self.btn_download)
        self.btn_install_file = make_button("Установить из файла…", "secondary", icon_name="upload", icon_color=CYAN, height=36)
        self.btn_install_file.setToolTip("Выбрать скачанный архив мода и установить его в папку игры на Deck")
        self.btn_install_file.clicked.connect(self._install_from_file)
        flow.addWidget(self.btn_install_file)
        self.btn_latest = make_button("Последний скачанный", "secondary", icon_name="clock", icon_color=TEXT2, height=36)
        self.btn_latest.setToolTip("Найти свежий архив мода в папке «Загрузки» на ПК и установить его на Deck")
        self.btn_latest.clicked.connect(self._install_latest)
        flow.addWidget(self.btn_latest)
        dl.addWidget(actions_host)

        self.download_hint = make_label(DOWNLOAD_HINT, 10, 500, MUTED, wrap=True)
        self.download_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        dl.addWidget(self.download_hint)

        self.install_status = make_label("", 11, 600, TEXT2, wrap=True)
        self.install_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.install_status.setVisible(False)
        dl.addWidget(self.install_status)

        self.details_stack.addWidget(dw)
        self.details_stack.addWidget(self._build_ts_details())
        rcard.body.addWidget(self.details_stack, 1)
        split.addWidget(rcard)
        split.setStretchFactor(0, 5)
        split.setStretchFactor(1, 6)
        split.setSizes([390, 560])
        return split

    def _build_ts_details(self) -> QWidget:
        """Правая колонка каталога: детали пакета Thunderstore (страница 2 details_stack)."""
        tw = QWidget()
        tw.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        tl = QVBoxLayout(tw)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.setSpacing(6)

        head = QHBoxLayout()
        head.setSpacing(10)
        self.t_icon = QLabel()
        self.t_icon.setFixedSize(64, 42)
        head.addWidget(self.t_icon, 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(2)
        self.t_title = make_label("—", 15, 600, wrap=True)
        self.t_meta = make_label("", 11, 600, MUTED, wrap=True)
        self.t_meta.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.t_stats = make_label("", 11, 500, TEXT2, wrap=True)
        self.t_stats.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.t_title)
        hcol.addWidget(self.t_meta)
        hcol.addWidget(self.t_stats)
        hcol.addStretch(1)
        head.addLayout(hcol, 1)
        tl.addLayout(head)

        self.t_state_tile = Tile(
            padding=(9, 5, 9, 5), radius=10, bg=QColor(34, 197, 94, 22), border=QColor(34, 197, 94, 64)
        )
        sr = QHBoxLayout()
        sr.setSpacing(8)
        self.t_state_badge = IconBadge("check", SUCCESS, 20, 12)
        sr.addWidget(self.t_state_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        self.t_state_label = make_label("", 11, 600, TEXT2)
        self.t_state_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        sr.addWidget(self.t_state_label, 1)
        self.t_state_tile.body.addLayout(sr)
        self.t_state_tile.setVisible(False)
        tl.addWidget(self.t_state_tile)

        self.t_deps_tile = Tile(
            padding=(9, 6, 9, 6), radius=10, bg=QColor(255, 255, 255, 7), border=QColor(255, 255, 255, 16)
        )
        dr = QHBoxLayout()
        dr.setSpacing(8)
        self.t_deps_badge = IconBadge("puzzle", CYAN, 20, 12)
        dr.addWidget(self.t_deps_badge, 0, Qt.AlignmentFlag.AlignTop)
        self.t_deps_label = make_label("", 11, 600, TEXT2, wrap=True)
        self.t_deps_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        dr.addWidget(self.t_deps_label, 1)
        self.t_deps_tile.body.addLayout(dr)
        tl.addWidget(self.t_deps_tile)

        self.t_desc = QTextEdit()
        self.t_desc.setReadOnly(True)
        self.t_desc.setFont(font(12, 500))
        self.t_desc.setLineWrapMode(QTextEdit.LineWrapMode.WidgetWidth)
        self.t_desc.setMinimumHeight(56)
        self.t_desc.setStyleSheet(
            "QTextEdit { background-color: rgba(255,255,255,7); border: 1px solid rgba(255,255,255,16);"
            " border-radius: 10px; padding: 6px 8px; color: #C7D2E4; selection-background-color: rgba(59,130,246,110);"
            " selection-color: #FFFFFF; }"
        )
        tl.addWidget(self.t_desc, 1)

        actions_host = QWidget()
        actions_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        flow = FlowLayout(actions_host, margin=0, spacing=6)
        self.btn_ts_install = make_button("Установить", "primary", icon_name="download", height=36)
        self.btn_ts_install.setToolTip(
            "Установить пакет и зависимости в BepInEx/plugins (перед установкой — предпросмотр файлов и конфликтов)"
        )
        self.btn_ts_install.clicked.connect(self._ts_install_selected)
        flow.addWidget(self.btn_ts_install)
        self.btn_ts_page = make_button("Открыть страницу", "secondary", icon_name="external", icon_color=CYAN, height=36)
        self.btn_ts_page.setToolTip("Открыть страницу пакета на Thunderstore в браузере")
        self.btn_ts_page.clicked.connect(self._ts_open_page)
        flow.addWidget(self.btn_ts_page)
        tl.addWidget(actions_host)

        self.ts_install_hint = make_label(TS_HINT_IDLE, 10, 500, MUTED, wrap=True)
        self.ts_install_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tl.addWidget(self.ts_install_hint)

        self.ts_status = make_label("", 11, 600, TEXT2, wrap=True)
        self.ts_status.setObjectName("TSInstallStatus")
        self.ts_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.ts_status.setVisible(False)
        tl.addWidget(self.ts_status)
        return tw

    def _build_installed_view(self) -> QWidget:
        icard = Card(padding=(14, 12, 14, 12), radius=16)
        icard.body.setSpacing(8)
        ihead = QHBoxLayout()
        ihead.setSpacing(8)
        ihead.addWidget(IconBadge("puzzle", VIOLET, 26, 14))
        ihead.addWidget(make_label("Установленные моды", 14, 600))
        self.records_count_label = make_label("", 11, 600, MUTED)
        self.records_count_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        ihead.addWidget(self.records_count_label, 1)
        self.btn_records_refresh = make_button("Обновить", "secondary", icon_name="refresh", icon_color=CYAN, height=34)
        self.btn_records_refresh.clicked.connect(self._on_records_refresh_clicked)
        ihead.addWidget(self.btn_records_refresh)
        self.btn_uninstall = make_button("Удалить", "danger", icon_name="trash", height=34)
        self.btn_uninstall.clicked.connect(self._delete_selected_record)
        self.btn_uninstall.setEnabled(False)
        ihead.addWidget(self.btn_uninstall)
        icard.body.addLayout(ihead)

        self.records_stack = QStackedWidget()
        self.records_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        (
            self.records_placeholder,
            self.records_badge,
            self.records_ph_title,
            self.records_ph_hint,
        ) = _make_placeholder(
            "puzzle",
            MUTED,
            "Моды ещё не устанавливались",
            "Выберите мод в каталоге, скачайте архив с Nexus Mods и нажмите «Установить из файла…» "
            "или «Последний скачанный».",
        )
        self.records_stack.addWidget(self.records_placeholder)

        self.records_tree = QTreeWidget()
        self.records_tree.setColumnCount(5)
        self.records_tree.setHeaderLabels(["Название", "Архив", "Папка", "Файлов", "Установлен"])
        self.records_tree.setRootIsDecorated(False)
        self.records_tree.setUniformRowHeights(True)
        self.records_tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.records_tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.records_tree.setIconSize(QSize(18, 18))
        self.records_tree.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        header = self.records_tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in (1, 2, 3, 4):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.records_tree.setColumnWidth(1, 146)
        self.records_tree.setColumnWidth(2, 118)
        self.records_tree.setColumnWidth(3, 62)
        self.records_tree.setColumnWidth(4, 124)
        self.records_tree.headerItem().setTextAlignment(3, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
        self.records_tree.itemSelectionChanged.connect(self._on_record_selection)
        self.records_stack.addWidget(self.records_tree)
        icard.body.addWidget(self.records_stack, 1)
        return icard

    # ================================================================== хуки MainWindow
    def on_connected(self, ssh, ops, home: str) -> None:
        self._connected = True
        self._load_games()

    def on_disconnected(self) -> None:
        self._connected = False
        self._cancel_requests()
        self._games = []
        self._game = None
        self._nexus_games = []
        self._nexus_game = None
        self._nexus_lookup_done = False
        self._nexus_match = None
        self._source_manual = False
        self._ts_match = None
        self._ts_match_done = False
        self._ts_communities_error = False
        self._combo_guard = True
        self.game_combo.clear()
        self.nexus_combo.clear()
        self.target_combo.clear()
        self._combo_guard = False
        self.game_path_label.setText("—")
        self.game_path_label.setToolTip("")
        self.nexus_hint.setText("")
        self._auto_suggestion = None
        self._auto_mode = True
        self._detecting = False
        self._target_subdir = ""
        self.target_combo.setToolTip(TARGET_DEFAULT_TOOLTIP)
        self._reset_search()
        self._reset_details()
        self._reset_records()
        self._ts_reset_all()
        self._show_empty(
            "Нет подключения",
            "Подключитесь к Steam Deck на странице «Подключение» — здесь появятся установленные игры, "
            "каталог модов Nexus Mods и установка архивов в папку игры.",
        )
        self._update_controls_state()

    def on_reconnected(self, ssh, ops) -> None:
        self._connected = True
        self._load_games()

    def set_connected(self, conn: bool) -> None:
        self._connected = bool(conn) and bool(getattr(self.host, "connected", False))
        self._update_controls_state()

    def on_shown(self) -> None:
        if self._closed or not self._connected_now():
            return
        if not self._games and not self._games_loading:
            self._load_games()
        elif self.mode_seg.current_index() == 1:
            self._refresh_records()

    def on_hidden(self) -> None:
        pass

    def shutdown(self) -> None:
        self._closed = True
        self._cancel_requests()
        try:
            self._covers.ready.disconnect(self._on_cover_ready)
        except Exception:
            pass

    # ================================================================== состояние/утилиты
    def _connected_now(self) -> bool:
        return bool(self._connected and getattr(self.host, "connected", False))

    def _show_empty(self, title: str, hint: str) -> None:
        """Показать заглушку страницы (с корректной высотой перенесённой подсказки)."""
        self.empty_state.set_state(title, hint)
        try:
            needed = int(self.empty_state._hint.heightForWidth(420))
            if needed > 0:
                self.empty_state._hint.setMinimumHeight(needed + 2)
        except Exception:  # noqa: BLE001
            pass
        self.main_stack.setCurrentIndex(0)

    def _cancel_requests(self) -> None:
        self._games_loading = False
        self._games_seq += 1
        self._nexus_loading = False
        self._nexus_seq += 1
        self._nexus_lookup_done = False
        self._nexus_match = None
        self._searching = False
        self._search_seq += 1
        self._details_seq += 1
        self._installing = False
        self._install_seq += 1
        self._deleting = False
        self._delete_seq += 1
        self._auto_search_pending = False
        self._detect_seq += 1
        self._detecting = False
        # Thunderstore / конвейер установки
        self._ts_catalog_loading = False
        self._ts_catalog_seq += 1
        self._ts_auto_seq += 1
        self._install_ctx = None
        dlg = self._preview_dialog
        if dlg is not None:
            self._preview_dialog = None
            try:
                dlg.reject()
            except Exception:  # noqa: BLE001
                pass

    def _set_setting(self, key: str, value) -> None:
        if self._settings is None:
            return
        try:
            self._settings.set(key, value)
        except Exception:
            pass

    def _get_setting(self, key: str, default=None):
        if self._settings is None:
            return default
        try:
            return self._settings.get(key, default)
        except Exception:
            return default

    def _set_install_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        text = text or ""
        self.install_status.setStyleSheet(f"color: {color}; background: transparent;")
        self.install_status.setText(text)
        self.install_status.setToolTip(tooltip or text)
        self.install_status.setVisible(bool(text))

    def _update_controls_state(self) -> None:
        conn = self._connected_now()
        has_game = bool(self._game is not None and conn)
        ts = self._source == SOURCE_THUNDERSTORE
        self.btn_refresh_games.setEnabled(conn and not self._games_loading)
        self.btn_refresh_games.setText("Загрузка…" if self._games_loading else "Обновить")
        self.game_combo.setEnabled(bool(self._games) and conn and not self._games_loading)
        self.target_combo.setEnabled(has_game and not self._installing)
        self.source_seg.setEnabled(conn and not self._installing)
        self.nexus_combo.setEnabled(has_game and not self._nexus_loading and not ts and not self._installing)
        self.ts_community_combo.setEnabled(
            has_game and ts and bool(self._ts_communities) and not self._installing
        )
        search_on = bool(has_game and not self._installing and (not ts or self._ts_community is not None))
        self.search_edit.setEnabled(search_on)
        searching = bool(self._searching and not ts)
        self.btn_search.setEnabled(search_on and not searching)
        self.btn_search.setText("Поиск…" if searching else "Найти")
        self.sort_combo.setEnabled(search_on and not searching and not (ts and self._ts_catalog_loading))
        mod = self._selected_mod
        self.btn_download.setEnabled(bool(mod))
        can_install = bool(has_game and mod is not None and not self._installing and not ts)
        self.btn_install_file.setEnabled(can_install)
        self.btn_latest.setEnabled(can_install)
        ts_pkg = self._selected_ts
        self.btn_ts_install.setEnabled(
            bool(has_game and ts and ts_pkg is not None and not self._installing and not self._ts_catalog_loading)
        )
        self.btn_ts_page.setEnabled(bool(ts_pkg is not None))
        self.btn_records_refresh.setEnabled(conn and not self._deleting)
        self.btn_uninstall.setEnabled(bool(conn and self._selected_record() is not None and not self._deleting))
        self._update_bepinex_bar()

    # ================================================================== список игр Steam
    def _load_games(self) -> None:
        if self._closed or not self._connected_now() or self._games_loading:
            return
        self._games_loading = True
        self._games_seq += 1
        seq = self._games_seq
        self._update_controls_state()
        if not self._games:
            self._show_empty("Загрузка игр Steam…", "Получаем список установленных игр с Steam Deck…")
        self.host.set_status("Моды: загрузка списка установленных игр Steam…", "info")
        self.host.run_remote(
            "mods-games",
            lambda ssh, ops: list_games(ssh, include_tools=False),
            on_ok=lambda games, s=seq: self._on_games_loaded(s, games),
            on_err=lambda msg, s=seq: self._on_games_error(s, msg),
            auto_reconnect=True,
        )

    def _on_games_loaded(self, seq: int, games) -> None:
        if self._closed or seq != self._games_seq:
            return
        self._games_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        self._games = [g for g in list(games or []) if not getattr(g, "is_tool", False)]
        self._combo_guard = True
        self.game_combo.clear()
        for game in self._games:
            self.game_combo.addItem(f"{game.name}" + (f"  (AppID {game.appid})" if game.appid else ""))
        self._combo_guard = False
        if not self._games:
            self._game = None
            self._show_empty(
                "Игры не найдены",
                "На Deck не найдено установленных игр Steam. Установите игру, затем вернитесь на эту страницу "
                "или нажмите «Обновить».",
            )
            self._reset_search()
            self._reset_details()
            self._reset_records()
            self.host.set_status("Моды: установленные игры Steam не найдены", "warn")
            self._update_controls_state()
            return
        prev_appid = str(self._game.appid) if self._game is not None else ""
        target = 0
        for i, game in enumerate(self._games):
            if str(game.appid) == prev_appid:
                target = i
                break
        self._combo_guard = True
        self.game_combo.setCurrentIndex(target)
        self._combo_guard = False
        self.main_stack.setCurrentIndex(1)
        self._apply_game(self._games[target], force=True)
        self.host.set_status(f"Моды: игр Steam — {len(self._games)}", "ok")

    def _on_games_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._games_seq:
            return
        self._games_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        self._games = []
        self._game = None
        self._combo_guard = True
        self.game_combo.clear()
        self._combo_guard = False
        self._show_empty(
            "Не удалось загрузить список игр",
            shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 200),
        )
        self.host.set_status(f"Моды: ошибка загрузки игр — {shorten_text(str(message), 90)}", "error")
        self._update_controls_state()

    def _on_game_activated(self, index: int) -> None:
        if self._combo_guard:
            return
        if 0 <= index < len(self._games):
            self._apply_game(self._games[index])

    def select_game(self, index: int) -> None:
        """Программно выбрать игру по индексу списка."""
        if 0 <= index < len(self._games):
            self._combo_guard = True
            self.game_combo.setCurrentIndex(index)
            self._combo_guard = False
            self._apply_game(self._games[index])

    # ================================================================== выбор игры / Nexus / папка
    def _apply_game(self, game: SteamGame, force: bool = False) -> None:
        if not force and self._game is not None and str(self._game.appid) == str(game.appid):
            return
        self._game = game
        self._cancel_requests()
        self._reset_search()
        self._reset_details()
        self._reset_records()
        full_path = str(game.full_path or "")
        self.game_path_label.setText(full_path or "—")
        self.game_path_label.setToolTip(full_path)
        self._nexus_games = []
        self._nexus_game = None
        self._nexus_lookup_done = False
        self._nexus_match = None
        self._source_manual = False
        self._ts_match = None
        self._ts_match_done = False
        self._ts_communities_error = False
        self._combo_guard = True
        self.nexus_combo.clear()
        self.nexus_combo.addItem("Все игры", None)
        self.nexus_combo.setCurrentIndex(0)
        self._combo_guard = False
        self.nexus_hint.setText("Поиск игры на Nexus Mods…")
        # сохранённая папка установки: ручной выбор имеет приоритет, иначе — авто-детект
        saved = self._get_setting(self._target_key(game), None)
        self._presets = list(target_presets_for(game.name, "") or [])
        if saved is None:
            self._auto_mode = True
            self._target_subdir = str(self._presets[0].get("subdir", "")) if self._presets else ""
        else:
            self._auto_mode = False
            norm = normalize_subdir(saved)
            self._target_subdir = norm if norm is not None else ""
        self._auto_suggestion = None
        self._detect_seq += 1
        self._detecting = False
        self._fill_target_combo()
        self.search_edit.clear()
        ts = self._source == SOURCE_THUNDERSTORE
        self._reset_ts_for_game()
        if ts:
            self.show_results_placeholder(
                "Каталог Thunderstore",
                f"Игра: {game.name}. Поиск сообщества Thunderstore…",
                icon="search",
            )
        else:
            self.show_results_placeholder(
                "Каталог модов Nexus Mods",
                f"Игра: {game.name}. Загрузка популярных модов…",
                icon="search",
            )
        self._details_placeholder_hint()
        self._update_controls_state()
        self._refresh_records()
        self._auto_search_pending = True
        self._start_target_detect(game)
        self._start_nexus_lookup(game)
        if ts:
            self._ts_start_for_game(game)
        else:
            self._ts_probe_for_game(game)

    def _details_placeholder_hint(self) -> None:
        self._reset_details()
        if self._source == SOURCE_THUNDERSTORE:
            self.details_ph_title.setText("Выберите пакет")
            self.details_ph_hint.setText(
                "Выберите пакет в каталоге Thunderstore — появятся описание, зависимости и кнопки установки."
            )
        else:
            self.details_ph_title.setText("Выберите мод")
            self.details_ph_hint.setText(
                "Выберите мод в результатах слева — появятся описание, ссылка на Nexus Mods и кнопки установки."
            )

    def _target_key(self, game: Optional[SteamGame]) -> str:
        return f"mods_target_{getattr(game, 'appid', '') if game is not None else ''}"

    # ---------- папка установки: авто-детект + пресеты + «Другая папка…»
    def _auto_item_text(self) -> str:
        if self._auto_suggestion is not None:
            s = self._auto_suggestion
            label = str(getattr(s, "label", "") or getattr(s, "subdir", "") or "корень игры")
            return f"Авто: {label}"
        if self._detecting:
            return "Авто: определение папки…"
        return "Авто: определить папку"

    def _fill_target_combo(self) -> None:
        self._combo_guard = True
        self.target_combo.clear()
        has_auto = bool(self._auto_suggestion is not None or self._detecting or self._auto_mode)
        if has_auto:
            if self._auto_suggestion is not None:
                tip = str(getattr(self._auto_suggestion, "reason", "") or "") or "Определено автоматически по содержимому папки игры"
            elif self._detecting:
                tip = "Сканируем папку игры на Deck…"
            else:
                tip = "Определить папку установки автоматически по содержимому папки игры"
            self.target_combo.addItem(self._auto_item_text(), TARGET_AUTO_DATA)
            self.target_combo.setItemData(self.target_combo.count() - 1, tip, Qt.ItemDataRole.ToolTipRole)
        seen: set[str] = set()
        presets = self._presets or [{"label": "Корень игры", "subdir": ""}]
        for preset in presets:
            sub = str(preset.get("subdir", "") or "")
            if sub in seen:
                continue
            seen.add(sub)
            label = str(preset.get("label") or sub or "Корень игры")
            self.target_combo.addItem(label, sub)
        auto_sub = str(getattr(self._auto_suggestion, "subdir", "") or "") if self._auto_suggestion is not None else None
        if self._target_subdir not in seen and not (self._auto_suggestion is not None and self._target_subdir == auto_sub):
            custom_label = f"Своя папка: {self._target_subdir}" if self._target_subdir else "Корень игры (вручную)"
            self.target_combo.addItem(custom_label, self._target_subdir)
        self.target_combo.addItem(TARGET_CUSTOM_LABEL, None)
        if self._auto_mode and has_auto:
            idx = 0
        else:
            idx = self.target_combo.findData(self._target_subdir)
            if idx < 0:
                idx = 0
        self.target_combo.setCurrentIndex(idx)
        if self._auto_suggestion is not None:
            reason = str(getattr(self._auto_suggestion, "reason", "") or "").strip()
            tip = f"{reason}\nПапка: {self._target_dir()}" if reason else f"Папка: {self._target_dir()}"
            self.target_combo.setToolTip(tip)
        else:
            self.target_combo.setToolTip(TARGET_DEFAULT_TOOLTIP)
        self._combo_guard = False

    def _on_target_activated(self, index: int) -> None:
        if self._combo_guard or self._game is None:
            return
        data = self.target_combo.itemData(index)
        if data == TARGET_AUTO_DATA:
            self._on_target_auto_chosen()
            return
        if data is None:
            self._ask_custom_target()
            return
        self._auto_mode = False
        self._target_subdir = str(data or "")
        self._set_setting(self._target_key(self._game), self._target_subdir)
        self._fill_target_combo()
        self._update_controls_state()
        self.host.set_status(f"Моды: папка установки выбрана вручную — {self._target_dir()}", "info")

    def _on_target_auto_chosen(self) -> None:
        game = self._game
        if game is None:
            return
        self._auto_mode = True
        self._set_setting(self._target_key(game), None)
        if self._auto_suggestion is not None:
            self._target_subdir = str(getattr(self._auto_suggestion, "subdir", "") or "")
            self._fill_target_combo()
            self._update_controls_state()
            self.host.set_status(f"Моды: папка установки — авто ({self._target_dir()})", "info")
        else:
            self._fill_target_combo()
            self._update_controls_state()
            self._start_target_detect(game)

    def _restore_target_combo_selection(self) -> None:
        # отмена/некорректный ввод «Другой папки…» — вернуть актуальный выбор (авто или ручной)
        self._fill_target_combo()
        self._update_controls_state()

    def _ask_custom_target(self) -> None:
        game = self._game
        if game is None:
            return
        current = self._target_subdir
        text = ask_text(
            self,
            "Папка установки мода",
            "Относительный путь внутри папки игры (например, Mods или BepInEx/plugins):",
            default=current,
        )
        if text is None:
            self._restore_target_combo_selection()
            return
        norm = normalize_subdir(text)
        if norm is None:
            self.host.msg_warn(
                "Папка установки",
                "Недопустимый путь: нельзя выходить за пределы папки игры (..) или использовать абсолютный путь.",
            )
            self._restore_target_combo_selection()
            return
        self._auto_mode = False
        self._target_subdir = norm
        self._set_setting(self._target_key(game), self._target_subdir)
        self._fill_target_combo()
        self._update_controls_state()
        target_dir = self._target_dir()
        self.host.set_status(f"Папка установки мода: {target_dir}", "info")

    # ---------- авто-детект папки установки на Deck
    def _start_target_detect(self, game: Optional[SteamGame]) -> None:
        if self._closed or game is None or not self._connected_now():
            return
        self._detecting = True
        self._auto_suggestion = None
        self._detect_seq += 1
        seq = self._detect_seq
        appid = str(game.appid)
        domain = self._nexus_game.domain_name if self._nexus_game is not None else ""
        self._fill_target_combo()
        self._update_controls_state()
        self.host.set_status(f"Моды: определение папки установки для «{game.name}»…", "info")
        try:
            self.host.run_remote(
                "mods-detect-target",
                lambda ssh, ops: detect_mod_target(ssh, str(game.name or ""), str(game.full_path or ""), domain),
                on_ok=lambda s, q=seq, a=appid: self._on_target_detected(q, a, s),
                on_err=lambda m, q=seq: self._on_target_detect_error(q, m),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_target_detect_error(seq, str(exc) or exc.__class__.__name__)

    def _on_target_detected(self, seq: int, appid: str, s) -> None:
        if self._closed or seq != self._detect_seq:
            return
        if self._game is None or str(self._game.appid) != str(appid):
            return
        if not self._connected_now():
            return
        self._detecting = False
        self._auto_suggestion = s
        if self._auto_mode:
            self._target_subdir = str(getattr(s, "subdir", "") or "")
        self._fill_target_combo()
        self._update_controls_state()
        if self._auto_mode:
            sub_txt = self._target_subdir or "корень игры"
            conf = str(getattr(s, "confidence", "none") or "none")
            reason = str(getattr(s, "reason", "") or "").strip()
            if conf == "high":
                self.host.set_status(f"Моды: папка установки определена автоматически — {sub_txt} (найдено на Deck)", "ok")
            elif reason:
                self.host.set_status(f"Моды: папка установки определена автоматически — {sub_txt} — {reason}", "info")
            else:
                self.host.set_status(f"Моды: папка установки определена автоматически — {sub_txt}", "info")

    def _on_target_detect_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._detect_seq:
            return
        self._detecting = False
        self._auto_suggestion = None
        self._fill_target_combo()
        self._update_controls_state()
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 110)
        self.host.set_status(f"Моды: не удалось определить папку установки — {short}; выберите папку вручную", "warn")

    def _target_dir(self) -> str:
        game = self._game
        if game is None:
            return ""
        base = str(game.full_path or "").rstrip("/")
        sub = self._target_subdir.strip("/")
        return f"{base}/{sub}" if sub else base

    # ---------- привязка к игре Nexus Mods
    def _start_nexus_lookup(self, game: SteamGame) -> None:
        self._nexus_loading = True
        self._nexus_seq += 1
        seq = self._nexus_seq
        self._update_controls_state()
        appid = str(game.appid)
        name = str(game.name or "")

        def worker() -> None:
            try:
                found = list(nexus_search_games(name, limit=10) or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, a=appid, m=message: self._on_nexus_error(s, a, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, a=appid, f=found: self._on_nexus_games(s, a, f))
            except Exception:
                pass

        self.host.spawn(worker, "nexus-games")

    def _on_nexus_games(self, seq: int, appid: str, found: list) -> None:
        if self._closed or seq != self._nexus_seq or self._game is None or str(self._game.appid) != appid:
            return
        self._nexus_loading = False
        self._nexus_lookup_done = True
        self._nexus_games = list(found or [])
        self._combo_guard = True
        self.nexus_combo.clear()
        for ng in self._nexus_games:
            self.nexus_combo.addItem(f"{ng.name}", ng)
            self.nexus_combo.setItemData(
                self.nexus_combo.count() - 1, f"{ng.name} · {ng.domain_name}", Qt.ItemDataRole.ToolTipRole
            )
        self.nexus_combo.addItem("Все игры", None)
        self.nexus_combo.setItemData(
            self.nexus_combo.count() - 1, "Поиск по всем играм Nexus Mods (без привязки к игре)", Qt.ItemDataRole.ToolTipRole
        )
        self._combo_guard = False
        # авто-привязка только при уверенном совпадении названия; похожие игры
        # остаются в списке для ручного выбора, но по умолчанию — «Все игры»
        chosen = _confident_nexus_match(self._game.name, self._nexus_games)
        self._nexus_match = chosen
        self._set_nexus_game(chosen, from_lookup=True)
        # пресеты папки установки могли уточниться по domain (сохраняем выбранный subdir)
        self._presets = list(self._presets_for_current())
        if self._auto_mode:
            # домен мог измениться — перезапускаем авто-детект папки установки
            self._start_target_detect(self._game)
        else:
            self._fill_target_combo()
            self._update_controls_state()
        self._auto_resolve_source()

    def _on_nexus_error(self, seq: int, appid: str, message: str) -> None:
        if self._closed or seq != self._nexus_seq or self._game is None or str(self._game.appid) != appid:
            return
        self._nexus_loading = False
        self._nexus_lookup_done = True
        self._nexus_match = None
        self._set_nexus_game(None, from_lookup=False)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 120)
        self.nexus_hint.setText("Не найдено на Nexus — поиск по всем играм")
        self.nexus_hint.setToolTip(f"Nexus Mods: {short}")
        self.host.set_status(f"Nexus Mods: не удалось определить игру — {shorten_text(str(message), 80)}", "warn")
        self._presets = list(self._presets_for_current())
        if self._auto_mode:
            self._start_target_detect(self._game)
        else:
            self._fill_target_combo()
            self._update_controls_state()
        self._auto_resolve_source()

    def _presets_for_current(self) -> list[dict]:
        game = self._game
        if game is None:
            return []
        domain = self._nexus_game.domain_name if self._nexus_game is not None else ""
        return list(target_presets_for(game.name, domain) or [])

    def _set_nexus_game(self, ng: Optional[NexusGame], from_lookup: bool = False) -> None:
        self._nexus_game = ng
        self._combo_guard = True
        idx = self.nexus_combo.findData(ng) if ng is not None else self.nexus_combo.count() - 1
        if idx < 0:
            idx = max(0, self.nexus_combo.count() - 1)
        self.nexus_combo.setCurrentIndex(idx)
        self._combo_guard = False
        if ng is not None:
            self.nexus_hint.setText("Совпадение выбрано автоматически" if from_lookup else "Выбрано вручную")
            self.nexus_hint.setToolTip(f"Nexus: {ng.name} · {ng.domain_name}")
        elif from_lookup:
            self.nexus_hint.setText("Не найдено на Nexus — поиск по всем играм")
            similar = [str(g.name) for g in self._nexus_games[:3] if g is not None]
            if similar:
                self.nexus_hint.setToolTip(
                    "Уверенного совпадения нет — поиск по всем играм. Похожие игры Nexus: " + ", ".join(similar)
                )
            else:
                self.nexus_hint.setToolTip("")
        else:
            self.nexus_hint.setText("Все игры (без привязки)" if self._nexus_games else "Не найдено на Nexus — поиск по всем играм")
            self.nexus_hint.setToolTip("")

    def _on_nexus_activated(self, index: int) -> None:
        if self._combo_guard or self._game is None:
            return
        data = self.nexus_combo.itemData(index)
        ng = data if isinstance(data, NexusGame) else None
        self._nexus_game = ng
        if ng is not None:
            self.nexus_hint.setText("Выбрано вручную")
            self.nexus_hint.setToolTip(f"Nexus: {ng.name} · {ng.domain_name}")
        else:
            self.nexus_hint.setText("Все игры (без привязки)")
            self.nexus_hint.setToolTip("")
        self._presets = self._presets_for_current()
        if self._auto_mode:
            self._start_target_detect(self._game)
        else:
            self._fill_target_combo()
            self._update_controls_state()

    # ================================================================== вкладки
    def _on_mode_changed(self, index: int, announce: bool = True) -> None:
        index = 1 if int(index) == 1 else 0
        self.view_stack.setCurrentIndex(index)
        if index == 1:
            if announce and self._connected_now():
                self._refresh_records()
                self.host.set_status("Моды: установленные архивы", "info")
        else:
            if announce and self._connected_now():
                self.host.set_status(
                    "Моды: каталог Thunderstore" if self._source == SOURCE_THUNDERSTORE else "Моды: каталог Nexus Mods",
                    "info",
                )

    def set_mode(self, index: int) -> None:
        self.mode_seg.set_index(1 if int(index) == 1 else 0, animate=False, emit=True)

    # ================================================================== каталог: поиск
    def show_results_placeholder(self, title: str, hint: str, icon: str = "puzzle", error: bool = False) -> None:
        self.results_badge.set_icon(icon, DANGER if error else VIOLET)
        self.results_title.setText(title)
        self.results_hint.setText(hint)
        self.results_hint.setStyleSheet(f"color: {DANGER if error else MUTED}; background: transparent;")
        self.results_stack.setCurrentIndex(0)

    def _clear_result_rows(self) -> None:
        for row in self._result_rows:
            self.results_box.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._result_rows = []

    def _reset_search(self) -> None:
        self._clear_result_rows()
        self._ts_clear_rows()
        self._last_query = ""
        self.results_count_label.setText("")
        self.sort_combo.setCurrentIndex(0)
        self._update_controls_state()

    def _do_search(self, auto: bool = False) -> None:
        if self._closed or self._searching:
            return
        inst_game = self._game
        if inst_game is None or not self._connected_now():
            if not auto:
                return
            return
        query = (self.search_edit.text() or "").strip()
        domain = self._nexus_game.domain_name if self._nexus_game is not None else None
        sort = str(self.sort_combo.currentData() or "downloads")
        self._searching = True
        self._last_query = query
        self._search_seq += 1
        seq = self._search_seq
        self._clear_result_rows()
        self.results_count_label.setText("")
        if query:
            sub = f"Запрос «{query}» · {domain or 'все игры'} · {self.sort_combo.currentText().lower()}…"
        else:
            sub = f"Популярные моды · {domain or 'все игры'} · {self.sort_combo.currentText().lower()}…"
        self.show_results_placeholder("Поиск на Nexus Mods…", sub, icon="search")
        self.host.set_status(
            f"Nexus Mods: поиск «{query}»…" if query else "Nexus Mods: загрузка популярных модов…", "info"
        )
        self._update_controls_state()

        def worker() -> None:
            try:
                mods, total = nexus_search_mods(query, game_domain=domain, limit=20, offset=0, sort=sort)
                mods = list(mods or [])
                total = int(total or 0)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, m=message: self._on_search_error(s, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, m=mods, t=total: self._on_search_ok(s, m, t))
            except Exception:
                pass

        self.host.spawn(worker, "nexus-search")

    def _on_search_ok(self, seq: int, mods: list, total: int) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._mods = list(mods or [])
        self._clear_result_rows()
        query = self._last_query
        domain = self._nexus_game.domain_name if self._nexus_game is not None else None
        if not self._mods:
            where = f"для {domain}" if domain else "по всем играм Nexus"
            if query:
                hint = f"По запросу «{query}» ничего не найдено {where}."
            else:
                hint = f"Моды не найдены {where}."
            self.show_results_placeholder(
                "Ничего не найдено",
                hint + " Попробуйте изменить запрос, сортировку или выбрать «Все игры» в привязке к Nexus.",
                icon="search",
            )
            self.results_count_label.setText("Найдено: 0")
            self.host.set_status(
                f"Nexus Mods: по запросу «{query}» ничего не найдено" if query else "Nexus Mods: моды не найдены",
                "info",
            )
            self._update_controls_state()
            return
        show_game = self._nexus_game is None
        for mod in self._mods:
            key = f"nexus-{mod.game_id}-{mod.mod_id}"
            pm = self._ensure_mod_icon(key, mod.thumbnail_url or mod.picture_url)
            row = NexusModRow(mod, pm, self._select_mod, show_game=show_game, parent=self)
            self.results_box.insertWidget(max(0, self.results_box.count() - 1), row)
            self._result_rows.append(row)
        self.results_stack.setCurrentIndex(1)
        self.results_count_label.setText(f"Найдено: {total}")
        self.host.set_status(
            f"Nexus Mods: найдено {total}" + (f" по запросу «{query}»" if query else " (популярные моды)"), "ok"
        )
        self._update_controls_state()

    def _on_search_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._clear_result_rows()
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 200)
        self.show_results_placeholder("Не удалось выполнить поиск", short, icon="alert", error=True)
        self.results_count_label.setText("")
        self.host.set_status(f"Nexus Mods: ошибка поиска — {shorten_text(str(message), 90)}", "error")
        self._update_controls_state()

    def _on_sort_changed(self, _index: int) -> None:
        if self._closed or self._game is None or not self._connected_now():
            return
        if self._source == SOURCE_THUNDERSTORE:
            if self._ts_community is None or self._ts_catalog_loading:
                return
            self._apply_ts_filter()
            return
        if self._searching:
            return
        self._do_search()

    # ================================================================== миниатюры модов
    def _mod_icon(self, key: str) -> Optional[QPixmap]:
        pm = self._mod_icons.get(key)
        if pm is not None:
            return pm
        path = self._covers.cached(key)
        if not path:
            return None
        pm = QPixmap(path)
        if pm.isNull():
            return None
        self._mod_icons[key] = pm
        return pm

    def _ensure_mod_icon(self, key: str, url: str = "") -> Optional[QPixmap]:
        pm = self._mod_icon(key)
        if pm is not None:
            return pm
        url = str(url or "").strip()
        if url:
            self._covers.request_url(key, [url])
        return None

    @staticmethod
    def _mod_icon_key(mod: NexusMod) -> str:
        return f"nexus-{mod.game_id}-{mod.mod_id}"

    def _on_cover_ready(self, key, path) -> None:
        key = str(key or "")
        if self._closed:
            return
        if key.startswith("ts-"):
            pm = QPixmap(str(path))
            if pm.isNull():
                return
            self._mod_icons[key] = pm
            for row in self._ts_rows:
                if row.icon_key == key:
                    row.set_icon_pixmap(pm)
            if self._selected_ts is not None and self._ts_icon_key(self._selected_ts) == key:
                self._set_ts_details_icon(pm)
            return
        if not key.startswith("nexus-"):
            return
        pm = QPixmap(str(path))
        if pm.isNull():
            return
        self._mod_icons[key] = pm
        for row in self._result_rows:
            if row.icon_key == key:
                row.set_icon_pixmap(pm)
        if self._selected_mod is not None and self._mod_icon_key(self._selected_mod) == key:
            self._set_details_icon(pm)

    # ================================================================== детали мода
    def _set_details_icon(self, pixmap: Optional[QPixmap]) -> None:
        name = self._selected_mod.name if self._selected_mod is not None else "?"
        self.d_icon.setPixmap(make_thumb_pixmap(pixmap, name, 64, 42, 9.0))

    def _set_details_header(self, mod: NexusMod) -> None:
        self.d_title.setText(mod.name or f"Мод {mod.mod_id}")
        parts = []
        if mod.author:
            parts.append(f"автор: {mod.author}")
        if mod.version:
            parts.append(f"версия {mod.version}")
        if mod.category:
            parts.append(mod.category)
        self.d_meta.setText(" · ".join(parts) if parts else "автор и версия не указаны")
        self.d_stats.setText(
            f"{format_count(mod.downloads)} загрузок · {format_count(mod.endorsements)} эндорсментов"
        )
        game_name = mod.game_name or (self._game.name if self._game is not None else "—")
        domain = mod.game_domain or (self._nexus_game.domain_name if self._nexus_game is not None else "—")
        self.d_nexus_label.setText(f"Игра на Nexus: {game_name} · {domain}")
        self.d_nexus_label.setToolTip(f"https://www.nexusmods.com/{domain}" if domain and domain != "—" else "")

    def _reset_details(self) -> None:
        self._selected_mod = None
        self._selected_ts = None
        self.details_stack.setCurrentIndex(0)
        self.d_title.setText("—")
        self.d_meta.setText("")
        self.d_stats.setText("")
        self.d_nexus_label.setText("")
        self.d_desc.setPlainText("")
        self.t_title.setText("—")
        self.t_meta.setText("")
        self.t_stats.setText("")
        self.t_deps_label.setText("")
        self.t_desc.setPlainText("")
        self.t_state_tile.setVisible(False)
        self._set_ts_install_status("", TEXT2)
        self._set_install_status("", MUTED)
        for row in self._result_rows:
            row.set_selected(False)
        for row in self._ts_rows:
            row.set_selected(False)

    def _select_mod(self, mod: NexusMod) -> None:
        if self._closed:
            return
        self._selected_mod = mod
        self._selected_ts = None
        for row in self._result_rows:
            row.set_selected(row.mod.game_id == mod.game_id and row.mod.mod_id == mod.mod_id)
        for row in self._ts_rows:
            row.set_selected(False)
        self.details_stack.setCurrentIndex(1)
        self._details_seq += 1
        seq = self._details_seq
        self._set_install_status("", MUTED)
        self._set_details_header(mod)
        key = self._mod_icon_key(mod)
        pm = self._ensure_mod_icon(key, mod.thumbnail_url or mod.picture_url)
        self._set_details_icon(pm)
        self.d_desc.setPlainText(tr("Загрузка описания…"))
        self._update_controls_state()
        game_id = int(mod.game_id)
        mod_id = int(mod.mod_id)

        def worker() -> None:
            try:
                full = nexus_mod_details(game_id, mod_id)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, m=message: self._on_details_error(s, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, f=full: self._on_details_loaded(s, f))
            except Exception:
                pass

        self.host.spawn(worker, "nexus-details")

    def _on_details_loaded(self, seq: int, full: NexusMod) -> None:
        if self._closed or seq != self._details_seq or self._selected_mod is None:
            return
        if int(full.mod_id) != int(self._selected_mod.mod_id) or int(full.game_id) != int(self._selected_mod.game_id):
            return
        self._selected_mod = full
        self._set_details_header(full)
        key = self._mod_icon_key(full)
        if key not in self._mod_icons and (full.picture_url or full.thumbnail_url):
            pm = self._ensure_mod_icon(key, full.thumbnail_url or full.picture_url)
            if pm is not None:
                self._set_details_icon(pm)
        text = clean_bbcode_description(full.description or "", 6000)
        self.d_desc.setPlainText(text or tr("Описание не указано."))
        self._update_controls_state()

    def _on_details_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._details_seq:
            return
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 300)
        self.d_desc.setPlainText(tr("Не удалось загрузить описание мода.\n") + short)
        self.host.set_status(f"Nexus Mods: ошибка загрузки описания — {shorten_text(str(message), 90)}", "error")

    # ================================================================== скачивание / установка архива
    def _download_mod(self) -> None:
        mod = self._selected_mod
        if mod is None:
            return
        domain = mod.game_domain or (self._nexus_game.domain_name if self._nexus_game is not None else "")
        try:
            url = nexus_mod_url(domain, int(mod.mod_id))
        except Exception:  # noqa: BLE001
            url = mod.url or f"https://www.nexusmods.com/{domain}/mods/{mod.mod_id}?tab=files"
        opened = False
        try:
            opened = bool(webbrowser.open(url))
        except Exception:  # noqa: BLE001
            opened = False
        if opened:
            self._set_install_status(
                "Открыта страница мода на Nexus Mods в браузере — скачайте архив (Manual Download).", CYAN, tooltip=url
            )
            self.host.set_status(f"Nexus Mods: открыта страница мода в браузере (mod {mod.mod_id})", "info")
        else:
            self._set_install_status(f"Не удалось открыть браузер — откройте вручную: {url}", WARNING, tooltip=url)
            self.host.set_status("Nexus Mods: не удалось открыть браузер", "warn")

    def _downloads_dir(self) -> str:
        return os.path.join(user_profile_dir(), "Downloads")

    def _install_from_file(self) -> None:
        if self._closed or self._installing:
            return
        game = self._game
        if game is None or not self._connected_now():
            self.host.msg_warn("Установка мода", "Нет подключения к Steam Deck или не выбрана игра — установка недоступна.")
            return
        path, _selected = QFileDialog.getOpenFileName(
            self, "Выбрать архив мода", self._downloads_dir(), ARCHIVE_FILTER
        )
        if not path:
            return
        mod = self._selected_mod
        title = mod.name if mod is not None else os.path.basename(path)
        self._start_install_archive(path, title)

    def _install_latest(self) -> None:
        if self._closed or self._installing:
            return
        game = self._game
        if game is None or not self._connected_now():
            self.host.msg_warn("Установка мода", "Нет подключения к Steam Deck или не выбрана игра — установка недоступна.")
            return
        mod = self._selected_mod
        kw = keywords_for(mod.name if mod is not None else "", game.name or "")
        try:
            path = find_latest_downloaded_archive(self._downloads_dir(), keywords=kw or None)
        except Exception:  # noqa: BLE001
            path = None
        if not path:
            self._set_install_status(NO_ARCHIVE_MSG, WARNING)
            self.host.set_status(f"Моды: {NO_ARCHIVE_MSG.lower()}", "warn")
            self.host.msg_info(
                "Последний скачанный",
                f"{NO_ARCHIVE_MSG}.\n\nСкачайте архив на странице Nexus Mods (Manual Download) "
                "или выберите файл вручную через «Установить из файла…».",
            )
            return
        # подтверждение и список конфликтов теперь в InstallPreviewDialog (предпросмотр установки)
        self._start_install_archive(path, mod.name if mod is not None else os.path.basename(path))

    # ---------- конвейер: предпросмотр (preview_mod_archive) → InstallPreviewDialog → установка
    def _start_install_archive(self, archive_path: str, title: str) -> None:
        if self._closed or self._installing:
            return
        game = self._game
        if game is None or not self._connected_now():
            return
        self._installing = True
        self._install_seq += 1
        seq = self._install_seq
        name = title or os.path.basename(archive_path)
        base = os.path.basename(archive_path)
        game_dir = str(game.full_path or "")
        subdir = self._target_subdir
        self._install_ctx = {
            "kind": "archive",
            "seq": seq,
            "appid": str(game.appid),
            "game_name": str(game.name or ""),
            "game_dir": game_dir,
            "title": name,
            "subtitle": f"{name} · {base}" if name != base else base,
            "ts_steps": None,
            "steps": [
                {
                    "archive_path": archive_path,
                    "title": name,
                    "source": "archive",
                    "target_subdir": subdir,
                    "package_id": "",
                    "version": "",
                    "step": None,
                    "preview": None,
                }
            ],
            "index": 0,
            "installed": [],
            "target_display": _join_target(game_dir, subdir),
        }
        self._set_install_status(f"Проверка архива: {name}…", CYAN)
        self.host.set_status(f"Моды: предпросмотр установки «{name}»…", "info")
        self._update_controls_state()
        try:
            self.host.run_remote(
                "mods-preview",
                lambda ssh, ops: preview_mod_archive(ssh, game_dir, archive_path, subdir, title=name, flatten_single_root=True),
                on_ok=lambda preview, s=seq: self._on_archive_preview_ready(s, preview),
                on_err=lambda message, s=seq: self._on_preview_error(s, message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_preview_error(seq, str(exc) or exc.__class__.__name__)

    def _on_archive_preview_ready(self, seq: int, preview) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        if ctx.get("kind") != "archive" or not ctx.get("steps"):
            return
        ctx["steps"][0]["preview"] = preview
        self._run_preview_dialog(seq, ctx)

    def _on_preview_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        self._install_ctx = None
        full = str(message or "неизвестная ошибка")
        short = shorten_text(full.replace("\n", " "), 180)
        self._set_install_status(f"Ошибка предпросмотра: {short}", DANGER, tooltip=full)
        self._set_ts_install_status(f"Ошибка предпросмотра: {short}", DANGER)
        self.host.set_status(f"Моды: ошибка предпросмотра — {shorten_text(full, 90)}", "error")
        self.host.msg_error("Установка мода", f"Не удалось проверить файлы перед установкой:\n{full}")
        self._update_controls_state()

    def _start_next_step_preview(self, seq: int) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        if ctx.get("kind") not in ("thunderstore", "bepinex"):
            return
        steps = ctx.get("steps") or []
        idx = None
        for i, st in enumerate(steps):
            if st.get("preview") is None:
                idx = i
                break
        if idx is None:
            self._run_preview_dialog(seq, ctx)
            return
        st = steps[idx]
        title = str(st.get("title") or "мод")
        game_dir = str(ctx.get("game_dir") or "")
        subdir = str(st.get("target_subdir") or "")
        archive_path = str(st.get("archive_path") or "")
        flatten = bool(st.get("flatten_single_root", True))
        exclude = tuple(st.get("exclude_root_files") or ())
        self.host.set_status(f"Моды: проверка файлов «{title}» перед установкой…", "info")
        try:
            self.host.run_remote(
                "mods-preview",
                lambda ssh, ops: preview_mod_archive(
                    ssh,
                    game_dir,
                    archive_path,
                    subdir,
                    title=title,
                    flatten_single_root=flatten,
                    exclude_root_files=exclude,
                ),
                on_ok=lambda preview, s=seq, i=idx: self._on_step_preview_ready(s, i, preview),
                on_err=lambda message, s=seq, i=idx, t=title: self._on_step_preview_error(s, i, t, message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_step_preview_error(seq, idx, title, str(exc) or exc.__class__.__name__)

    def _on_step_preview_ready(self, seq: int, idx: int, preview) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        steps = self._install_ctx.get("steps") or []
        if 0 <= idx < len(steps):
            steps[idx]["preview"] = preview
        self._start_next_step_preview(seq)

    def _on_step_preview_error(self, seq: int, idx: int, title: str, message: str) -> None:
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        self._install_ctx = None
        full = str(message or "неизвестная ошибка")
        short = shorten_text(full.replace("\n", " "), 180)
        self._set_install_status(f"Ошибка предпросмотра: {short}", DANGER, tooltip=full)
        self._set_ts_install_status(f"Ошибка предпросмотра «{title}»: {short}", DANGER, tooltip=full)
        self.host.set_status(f"Моды: ошибка предпросмотра — {shorten_text(full, 90)}", "error")
        self.host.msg_error("Установка мода", f"Не удалось проверить файлы «{title}» перед установкой:\n{full}")
        self._update_controls_state()

    def _run_preview_dialog(self, seq: int, ctx: dict) -> None:
        if self._closed or seq != self._install_seq:
            return
        steps = ctx.get("steps") or []
        previews = [st.get("preview") for st in steps]
        if not previews or any(p is None for p in previews):
            self._on_preview_error(seq, "Предпросмотр установки не сформирован")
            return
        ts_steps = ctx.get("ts_steps") if ctx.get("kind") in ("thunderstore", "bepinex") else None
        dlg = InstallPreviewDialog(
            self,
            previews,
            title="Установка мода",
            subtitle=str(ctx.get("subtitle") or ctx.get("title") or ""),
            game_name=str(ctx.get("game_name") or ""),
            target_dir=str(ctx.get("target_display") or ""),
            steps=ts_steps,
        )
        self._preview_dialog = dlg
        try:
            dlg.exec()
        finally:
            self._preview_dialog = None
        if self._closed or seq != self._install_seq or self._install_ctx is not ctx:
            return
        if dlg.confirmed:
            self._start_install_steps(seq, ctx)
        else:
            self._finish_install_cancel(seq, ctx)

    def _finish_install_cancel(self, seq: int, ctx: dict) -> None:
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        self._install_ctx = None
        kind = str(ctx.get("kind") or "archive")
        self._set_install_status("Установка отменена", TEXT2)
        if kind in ("thunderstore", "bepinex"):
            self._set_ts_install_status("Установка отменена", MUTED)
        self.host.set_status("Моды: установка отменена", "info")
        self._update_controls_state()

    def _start_install_steps(self, seq: int, ctx: dict) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is not ctx:
            return
        ctx["index"] = 0
        ctx["installed"] = []
        self._start_next_install(seq)

    def _start_next_install(self, seq: int) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        steps = ctx.get("steps") or []
        idx = int(ctx.get("index", 0))
        if idx >= len(steps):
            self._finish_install(seq, ctx)
            return
        st = steps[idx]
        kind = str(ctx.get("kind") or "archive")
        title = str(st.get("title") or "мод")
        subdir = str(st.get("target_subdir") or "")
        target_label = subdir if subdir else "корень игры"
        target = _join_target(str(ctx.get("game_dir") or ""), subdir)
        if kind in ("thunderstore", "bepinex"):
            self._set_ts_install_status(f"Установка: {title} ({idx + 1}/{len(steps)}) → {target_label}…", CYAN)
            self._set_install_status(f"Установка: {title} → {target_label}…", CYAN)
        else:
            self._set_install_status(f"Установка: {title}…", CYAN)
        self.host.set_status(f"Установка мода «{title}» → {target}…", "info")
        appid = str(ctx.get("appid") or "")
        game_name = str(ctx.get("game_name") or "")
        game_dir = str(ctx.get("game_dir") or "")
        store = self._store
        if kind in ("thunderstore", "bepinex"):
            install_kw = {
                "flatten_single_root": bool(st.get("flatten_single_root", True)),
                "exclude_root_files": tuple(st.get("exclude_root_files") or ()),
            }
        else:
            install_kw = {"flatten_single_root": True}

        def work(ssh, _ops):
            return install_mod_archive(
                ssh,
                appid,
                game_name,
                game_dir,
                st["archive_path"],
                subdir,
                title=title,
                source=str(st.get("source") or "archive"),
                store=store,
                package_id=str(st.get("package_id") or ""),
                version=str(st.get("version") or ""),
                **install_kw,
            )

        try:
            self.host.run_remote(
                "mod-install-archive",
                work,
                on_ok=lambda record, s=seq: self._on_archive_installed(s, record),
                on_err=lambda message, s=seq: self._on_archive_error(s, message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_archive_error(seq, str(exc) or exc.__class__.__name__)

    def _on_archive_installed(self, seq: int, record) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        ctx.setdefault("installed", []).append(record)
        ctx["index"] = int(ctx.get("index", 0)) + 1
        steps = ctx.get("steps") or []
        if int(ctx["index"]) < len(steps):
            self._start_next_install(seq)
            return
        self._finish_install(seq, ctx)

    def _finish_install(self, seq: int, ctx: dict) -> None:
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        self._install_ctx = None
        records = list(ctx.get("installed") or [])
        kind = str(ctx.get("kind") or "archive")
        title = str(ctx.get("title") or "мод")
        target = str(ctx.get("target_display") or "")
        if not target and records:
            target = str(getattr(records[-1], "target_dir", "") or "")
        summary = install_summary_text(records, target)
        files_n = sum(len(list(getattr(r, "files", None) or [])) for r in records)
        if kind == "bepinex":
            self._set_ts_install_status("BepInEx установлен — перезапуск автодетекта папки…", SUCCESS)
        elif kind == "thunderstore":
            self._set_ts_install_status(f"Установлено: {title}", SUCCESS)
        self._set_install_status(summary, SUCCESS, tooltip=target)
        self.host.set_status(f"Мод установлен: {title} → {target}", "ok")
        self.host.notify("DeckDeck", f"Мод установлен: {title} (файлов: {files_n})")
        self._refresh_records()
        if self._selected_ts is not None:
            self._update_ts_selected_state(self._selected_ts)
        self._update_controls_state()
        if kind == "bepinex":
            game = self._game
            if game is not None and self._connected_now():
                self._presets = list(self._presets_for_current())
                self._start_target_detect(game)

    def _on_archive_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        ctx = self._install_ctx or {}
        self._install_ctx = None
        kind = str(ctx.get("kind") or "archive")
        title = str(ctx.get("title") or "мод")
        installed = list(ctx.get("installed") or [])
        steps = ctx.get("steps") or []
        full = str(message or "неизвестная ошибка")
        short = shorten_text(full.replace("\n", " "), 180)
        self._set_install_status(f"Ошибка установки: {short}", DANGER, tooltip=full)
        if kind in ("thunderstore", "bepinex"):
            self._set_ts_install_status(f"Ошибка установки: {short}", DANGER, tooltip=full)
        self.host.set_status(f"Моды: ошибка установки — {shorten_text(full, 90)}", "error")
        if installed:
            text = (
                f"Не удалось установить «{title}»:\n{full}\n\n"
                f"Установлено шагов: {len(installed)} из {len(steps)} — уже установленные шаги остались в списке установленных."
            )
        else:
            text = f"Не удалось установить мод:\n{full}"
        self.host.msg_error("Установка мода", text)
        if installed:
            self._refresh_records()
        self._update_controls_state()

    def _on_ts_install_error(self, seq: int, message: str) -> None:
        """Ошибка подготовки установки Thunderstore/BepInEx (план, скачивание, пакет)."""
        if self._closed or seq != self._install_seq:
            return
        self._installing = False
        ctx = self._install_ctx or {}
        self._install_ctx = None
        title = str(ctx.get("title") or "пакет")
        installed = list(ctx.get("installed") or [])
        steps = ctx.get("steps") or []
        full = str(message or "неизвестная ошибка")
        short = shorten_text(full.replace("\n", " "), 180)
        self._set_install_status(f"Ошибка установки: {short}", DANGER, tooltip=full)
        self._set_ts_install_status(f"Ошибка установки: {short}", DANGER, tooltip=full)
        self.host.set_status(f"Thunderstore: ошибка установки — {shorten_text(full, 90)}", "error")
        if installed:
            text = (
                f"Не удалось установить «{title}»:\n{full}\n\n"
                f"Установлено шагов: {len(installed)} из {len(steps)} — уже установленные шаги остались в списке установленных."
            )
        else:
            text = f"Не удалось установить «{title}»:\n{full}"
        self.host.msg_error("Установка мода", text)
        if installed:
            self._refresh_records()
        self._update_controls_state()

    # ================================================================== установленные (ModInstallStore)
    def _show_records_placeholder(self, title: str, hint: str, icon: str = "puzzle", error: bool = False) -> None:
        self.records_badge.set_icon(icon, DANGER if error else MUTED)
        self.records_ph_title.setText(title)
        self.records_ph_hint.setText(hint)
        self.records_ph_hint.setStyleSheet(f"color: {DANGER if error else MUTED}; background: transparent;")
        self.records_stack.setCurrentIndex(0)

    def _reset_records(self) -> None:
        self._records = []
        self._records_by_id = {}
        self.records_tree.clear()
        self.records_count_label.setText("")
        self._show_records_placeholder(
            "Моды ещё не устанавливались",
            "Выберите мод в каталоге, скачайте архив с Nexus Mods и нажмите «Установить из файла…» "
            "или «Последний скачанный».",
        )

    def _refresh_records(self) -> None:
        if self._closed:
            return
        appid = str(self._game.appid) if self._game is not None else None
        records: list[ModInstallRecord] = []
        if self._store is not None:
            try:
                records = list(self._store.for_game(appid) or [])
            except Exception:  # noqa: BLE001
                records = []
        self._records = records
        self._records_by_id = {str(r.id): r for r in records}
        self.records_tree.clear()
        icon = QIcon(make_pixmap("file", CYAN, 16))
        for rec in records:
            subdir = str(rec.target_subdir or "")
            sub_label = subdir if subdir else tr("корень игры")
            files_n = len(rec.files or [])
            overwritten = _record_overwritten(rec)
            m_over = len(overwritten)
            pkg_id = str(getattr(rec, "package_id", "") or "")
            ver = str(getattr(rec, "version", "") or "")
            archive_text = str(rec.archive_name or rec.source or "—")
            if pkg_id:
                archive_text = f"Thunderstore · {pkg_id}" + (f" v{ver}" if ver else "")
            elif str(rec.source or "").lower() == "thunderstore" and ver:
                archive_text = f"Thunderstore · {rec.archive_name or tr('пакет')} v{ver}"
            has_update, latest_ver = self._record_update(rec)
            if m_over:
                archive_text += tr(f" · перезапись {m_over}")
            if has_update:
                archive_text += tr(" · есть обновление")
            item = QTreeWidgetItem(
                [
                    tr(str(rec.title or rec.archive_name or "мод")),
                    tr(archive_text),
                    tr(sub_label),
                    str(files_n),
                    format_mtime(rec.installed_at) or "—",
                ]
            )
            item.setIcon(0, icon)
            item.setData(0, Qt.ItemDataRole.UserRole, str(rec.id))
            tip = str(rec.target_dir or "")
            if rec.files:
                preview = "\n".join(str(f) for f in list(rec.files)[:8])
                more = f"\n… ещё {len(rec.files) - 8}" if len(rec.files) > 8 else ""
                tip += f"\n\nФайлы ({len(rec.files)}):\n{preview}{more}"
            if m_over:
                tip += (
                    f"\n\nперезаписал {m_over} {plural_ru(m_over, 'файл', 'файла', 'файлов')} игры"
                    f" · бэкап на Deck: {getattr(rec, 'backup_path', '') or '—'}"
                )
            if pkg_id:
                tip += f"\n\nThunderstore: {pkg_id} v{ver or '—'}"
            if has_update:
                tip += f"\nДоступно обновление: v{latest_ver} (установлено v{ver or '—'})"
            item.setToolTip(0, tip)
            src_tip = f"Источник: {rec.source or 'archive'} · {rec.archive_name or '—'}"
            if m_over:
                src_tip += (
                    f"\nперезаписал {m_over} {plural_ru(m_over, 'файл', 'файла', 'файлов')} · бэкап на Deck"
                    f"\n{getattr(rec, 'backup_path', '') or ''}"
                )
            if has_update:
                src_tip += f"\nЕсть обновление: v{latest_ver} (установлено v{ver or '—'})"
            item.setToolTip(1, src_tip)
            item.setToolTip(2, str(rec.target_dir or ""))
            item.setForeground(0, QBrush(QColor("#E8EEF9")))
            item.setForeground(1, QBrush(QColor(WARNING if has_update else TEXT2)))
            item.setForeground(2, QBrush(QColor(TEXT2)))
            item.setForeground(3, QBrush(QColor(TEXT)))
            item.setForeground(4, QBrush(QColor(TEXT2)))
            item.setTextAlignment(3, int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter))
            self.records_tree.addTopLevelItem(item)
        if records:
            n = len(records)
            where = f" · {self._game.name}" if self._game is not None else " · все игры"
            self.records_count_label.setText(f"{n} {plural_ru(n, 'мод', 'мода', 'модов')}{where}")
            self.records_stack.setCurrentIndex(1)
        else:
            self.records_count_label.setText("")
            self._show_records_placeholder(
                "Моды ещё не устанавливались",
                "Выберите мод в каталоге, скачайте архив с Nexus Mods и нажмите «Установить из файла…» "
                "или «Последний скачанный».",
            )
        if self._selected_ts is not None:
            self._update_ts_selected_state(self._selected_ts)
        self._update_controls_state()

    def _record_update(self, rec) -> tuple[bool, str]:
        """(есть ли обновление в загруженном каталоге Thunderstore, версия каталога)."""
        pkg_id = str(getattr(rec, "package_id", "") or "")
        if not pkg_id or not self._ts_packages:
            return False, ""
        installed = str(getattr(rec, "version", "") or "")
        for pkg in self._ts_packages:
            if str(getattr(pkg, "full_name", "") or "") == pkg_id:
                latest = getattr(pkg, "latest", None)
                latest_ver = str(getattr(latest, "version_number", "") or "") if latest is not None else ""
                if latest_ver and (ts_version_newer(latest_ver, installed) if installed else True):
                    return True, latest_ver
                return False, ""
        return False, ""

    def _on_records_refresh_clicked(self) -> None:
        self._refresh_records()
        self.host.set_status("Моды: список установленных обновлён", "info")

    def _selected_record(self) -> Optional[ModInstallRecord]:
        items = self.records_tree.selectedItems() if hasattr(self, "records_tree") else []
        if not items:
            return None
        rid = str(items[0].data(0, Qt.ItemDataRole.UserRole) or "")
        return self._records_by_id.get(rid)

    def _selected_record_id(self) -> Optional[str]:
        items = self.records_tree.selectedItems() if hasattr(self, "records_tree") else []
        if not items:
            return None
        rid = str(items[0].data(0, Qt.ItemDataRole.UserRole) or "")
        return rid or None

    def _on_record_selection(self) -> None:
        self._update_controls_state()

    def _delete_selected_record(self) -> None:
        if self._closed or self._deleting:
            return
        rec = self._selected_record()
        if rec is None or not self._connected_now():
            return
        title = str(rec.title or rec.archive_name or "мод")
        overwritten = _record_overwritten(rec)
        if overwritten:
            created = _record_created(rec)
            text = (
                f"Удалить файлы мода «{title}» из {rec.target_dir}?\n\n"
                f"Файлы мода будут удалены, а {len(overwritten)} перезаписанных файлов игры восстановлены "
                "из резервной копии.\n\n"
                f"Будет удалено созданных файлов: {len(created)}. Запись будет убрана из списка установленных."
            )
        else:
            text = (
                f"Удалить файлы мода «{title}» из {rec.target_dir}?\n\n"
                f"Будет удалено файлов: {len(rec.files or [])}. Запись будет убрана из списка установленных."
            )
        if not self.host.confirm("Удаление мода", text, "Удалить", danger=True):
            return
        self._deleting = True
        self._delete_seq += 1
        dseq = self._delete_seq
        self._update_controls_state()
        self.host.set_status(f"Удаление мода: {title}…", "info")
        try:
            self.host.run_remote(
                "mod-uninstall",
                lambda ssh, ops: uninstall_mod_record(ssh, rec),
                on_ok=lambda count, s=dseq, r=rec: self._on_record_deleted(s, r, count),
                on_err=lambda message, s=dseq, r=rec: self._on_record_delete_error(s, r, message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_record_delete_error(dseq, rec, str(exc) or exc.__class__.__name__)

    def _on_record_deleted(self, seq: int, rec: ModInstallRecord, count) -> None:
        if self._closed or seq != self._delete_seq:
            return
        self._deleting = False
        removed = None
        if self._store is not None:
            try:
                removed = self._store.remove(str(rec.id))
            except Exception:  # noqa: BLE001
                removed = None
        title = str((removed or rec).title or rec.archive_name or "мод")
        n = int(count or 0)
        restored = len(_record_overwritten(rec))
        if restored:
            self.host.set_status(f"Мод удалён: {title} (файлов удалено: {n}, восстановлено: {restored})", "ok")
            self.host.notify("DeckDeck", f"Мод удалён: {title} (файлов: {n}, восстановлено: {restored})")
        else:
            self.host.set_status(f"Мод удалён: {title} (файлов удалено: {n})", "ok")
            self.host.notify("DeckDeck", f"Мод удалён: {title} (файлов: {n})")
        self._refresh_records()

    def _on_record_delete_error(self, seq: int, rec: ModInstallRecord, message: str) -> None:
        if self._closed or seq != self._delete_seq:
            return
        self._deleting = False
        title = str(rec.title or rec.archive_name or "мод")
        full = str(message or "неизвестная ошибка")
        self.host.set_status(f"Моды: не удалось удалить «{title}» — {shorten_text(full, 80)}", "error")
        self.host.msg_error("Удаление мода", f"Не удалось удалить мод «{title}»:\n{full}")
        self._update_controls_state()

    # ================================================================== источник: Nexus Mods | Thunderstore
    def _on_search_clicked(self) -> None:
        if self._source == SOURCE_THUNDERSTORE:
            if self._ts_community is None:
                if self._connected_now() and self._game is not None:
                    self.host.set_status("Thunderstore: выберите сообщество для поиска", "warn")
                return
            self._apply_ts_filter()
            return
        self._do_search()

    def _on_source_changed(self, index: int) -> None:
        if self._source_guard or self._installing:
            if not self._source_guard:
                # во время установки переключатель заблокирован — вернуть сегмент
                self._source_guard = True
                self.source_seg.set_index(1 if self._source == SOURCE_THUNDERSTORE else 0, animate=False, emit=False)
                self._source_guard = False
            return
        source = SOURCE_THUNDERSTORE if int(index) == 1 else SOURCE_NEXUS
        if source == self._source:
            return
        self._source_manual = True
        self._switch_source(source, announce=True)

    def set_source(self, source: str, announce: bool = False) -> None:
        """Программно переключить источник каталога: 'nexus' | 'thunderstore'.

        Явный выбор источника для текущей игры (как ручной переключатель) — авто-логика
        его не перебивает до смены игры.
        """
        src = SOURCE_THUNDERSTORE if str(source or "").lower().startswith("thunder") else SOURCE_NEXUS
        idx = 1 if src == SOURCE_THUNDERSTORE else 0
        self._source_guard = True
        self.source_seg.set_index(idx, animate=False, emit=False)
        self._source_guard = False
        self._source_manual = True
        if src != self._source:
            self._switch_source(src, announce=announce)

    def _switch_source(self, source: str, announce: bool = True) -> None:
        if self._installing:
            return
        self._source = source
        ts = source == SOURCE_THUNDERSTORE
        self._searching = False
        self._search_seq += 1
        self._ts_catalog_seq += 1
        self._ts_catalog_loading = False
        self._ts_auto_seq += 1
        self._clear_result_rows()
        self._ts_clear_rows()
        self.results_count_label.setText("")
        self._details_placeholder_hint()
        self.bind_label.setText("Сообщество:" if ts else "Игра на Nexus:")
        self.nexus_bind_host.setVisible(not ts)
        self.ts_bind_host.setVisible(ts)
        self.search_edit.setPlaceholderText(
            "Поиск в каталоге Thunderstore…" if ts else "Поиск модов на Nexus Mods…"
        )
        self._fill_sort_options(source)
        game = self._game
        if ts:
            self._reset_ts_for_game()
            if game is not None and self._connected_now():
                self.show_results_placeholder(
                    "Каталог Thunderstore",
                    f"Игра: {game.name}. Подбор сообщества Thunderstore…",
                    icon="search",
                )
                self._ts_start_for_game(game)
            else:
                self.show_results_placeholder(
                    "Каталог Thunderstore",
                    "Подключитесь к Steam Deck и выберите игру — появится каталог сообщества Thunderstore.",
                    icon="search",
                )
            if announce and self._connected_now():
                self.host.set_status("Моды: источник — Thunderstore", "info")
        else:
            if game is not None and self._connected_now():
                self.show_results_placeholder(
                    "Каталог модов Nexus Mods",
                    f"Игра: {game.name}. Загрузка популярных модов…",
                    icon="search",
                )
                self._auto_search_pending = False
                self._do_search(auto=True)
                if not self._nexus_lookup_done and not self._nexus_games and not self._nexus_loading:
                    self._start_nexus_lookup(game)
            else:
                self.show_results_placeholder(
                    "Каталог модов Nexus Mods",
                    "Подключитесь к Steam Deck и выберите игру — здесь появится каталог модов Nexus Mods.",
                    icon="search",
                )
            if announce and self._connected_now():
                self.host.set_status("Моды: источник — Nexus Mods", "info")
        self._update_controls_state()

    def _auto_resolve_source(self) -> None:
        """Авто-выбор источника каталога под выбранную игру (пока пользователь не переключал вручную).

        Ждёт оба определения: игру на Nexus (уверенное совпадение) и сообщество Thunderstore.
        * Thunderstore → Nexus: у игры нет сообщества Thunderstore (на Nexus есть совпадение или «Все игры»);
        * Nexus → Thunderstore: уверенного совпадения на Nexus нет, а сообщество Thunderstore есть;
        * оба доступны — текущий источник не меняется (по умолчанию Nexus);
        * нигде нет — Nexus с «Все игры» и поиском по всем играм.
        """
        if self._closed or self._installing or self._game is None or not self._connected_now():
            return
        if not self._nexus_lookup_done:
            return
        if self._source_manual:
            if self._source == SOURCE_NEXUS and self._auto_search_pending:
                self._auto_search_pending = False
                self._do_search(auto=True)
            else:
                self._auto_search_pending = False
            return
        ts_unknown = self._ts_communities_loading or (not self._ts_match_done and not self._ts_communities_error)
        if self._source == SOURCE_NEXUS:
            if self._nexus_match is not None:
                # уверенное совпадение на Nexus есть — остаёмся (даже если есть и Thunderstore)
                if self._auto_search_pending:
                    self._auto_search_pending = False
                    self._do_search(auto=True)
                return
            if ts_unknown:
                return
            if self._ts_match is not None:
                self._auto_search_pending = False
                self._apply_auto_source(SOURCE_THUNDERSTORE)
                return
            if self._auto_search_pending:
                self._auto_search_pending = False
                self._do_search(auto=True)
            return
        # source == SOURCE_THUNDERSTORE
        self._auto_search_pending = False
        if self._ts_match is not None:
            return
        if ts_unknown or self._ts_communities_error:
            # список сообществ ещё грузится или не загрузился — не переключаем по незнанию
            return
        self._apply_auto_source(SOURCE_NEXUS)

    def _apply_auto_source(self, source: str) -> None:
        """Переключить источник автоматически (без ручной пометки и без рекурсии _on_source_changed)."""
        if self._source == source or self._installing:
            return
        idx = 1 if source == SOURCE_THUNDERSTORE else 0
        self._source_guard = True
        self.source_seg.set_index(idx, animate=False, emit=False)
        self._source_guard = False
        self._switch_source(source, announce=False)
        if source == SOURCE_NEXUS:
            self.host.set_status("Моды: источник — Nexus Mods (для игры нет сообщества Thunderstore)", "info")
        else:
            self.host.set_status("Моды: источник — Thunderstore (на Nexus Mods нет совпадения для игры)", "info")

    def _fill_sort_options(self, source: str) -> None:
        options = TS_SORT_OPTIONS if source == SOURCE_THUNDERSTORE else NEXUS_SORT_OPTIONS
        self._sort_guard = True
        self.sort_combo.blockSignals(True)
        self.sort_combo.clear()
        for caption, value in options:
            self.sort_combo.addItem(caption, value)
        self.sort_combo.setCurrentIndex(0)
        self.sort_combo.blockSignals(False)
        self._sort_guard = False

    # ---------- Thunderstore: сообщества
    def _fill_ts_communities_combo(self) -> None:
        self._combo_guard = True
        self.ts_community_combo.clear()
        self.ts_community_combo.addItem("— выберите сообщество —", None)
        self.ts_community_combo.setItemData(
            0, "Сообщество Thunderstore не выбрано", Qt.ItemDataRole.ToolTipRole
        )
        for comm in sorted(
            self._ts_communities,
            key=lambda c: (str(getattr(c, "name", "") or "").casefold(), str(getattr(c, "identifier", "") or "")),
        ):
            self.ts_community_combo.addItem(str(comm.name or comm.identifier), comm)
            self.ts_community_combo.setItemData(
                self.ts_community_combo.count() - 1,
                f"Thunderstore: {comm.name} · {comm.identifier}",
                Qt.ItemDataRole.ToolTipRole,
            )
        self._combo_guard = False

    def _select_ts_community_in_combo(self, community: Optional[TSCommunity]) -> None:
        self._combo_guard = True
        idx = 0
        if community is not None:
            for i in range(self.ts_community_combo.count()):
                if self.ts_community_combo.itemData(i) == community:
                    idx = i
                    break
        self.ts_community_combo.setCurrentIndex(idx)
        self._combo_guard = False

    def _ensure_ts_communities(self, quiet: bool = False) -> None:
        if self._closed or not self._connected_now() or self._ts_communities_loading:
            return
        if self._ts_communities:
            return
        self._ts_communities_error = False
        self._ts_communities_loading = True
        self._ts_communities_seq += 1
        seq = self._ts_communities_seq
        self._update_controls_state()
        if not quiet:
            self.host.set_status("Thunderstore: загрузка списка сообществ…", "info")

        def worker() -> None:
            try:
                comms = list(ts_list_communities() or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, m=message: self._on_ts_communities_error(s, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, c=comms: self._on_ts_communities_ok(s, c))
            except Exception:
                pass

        self.host.spawn(worker, "ts-communities")

    def _on_ts_communities_ok(self, seq: int, comms: list) -> None:
        if self._closed or seq != self._ts_communities_seq:
            return
        self._ts_communities_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        self._ts_communities = [c for c in (comms or []) if c is not None]
        self._ts_communities_error = False
        self._fill_ts_communities_combo()
        game = self._game
        self._ts_match = self._ts_match_for_game(game)
        self._ts_match_done = game is not None
        if self._source == SOURCE_THUNDERSTORE and game is not None:
            self._ts_pick_community_for_game(game)
        else:
            self._update_controls_state()
        self._auto_resolve_source()

    def _on_ts_communities_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._ts_communities_seq:
            return
        self._ts_communities_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        self._ts_communities_error = True
        self._ts_match_done = False
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 160)
        if self._source == SOURCE_THUNDERSTORE and self._game is not None:
            self.ts_hint.setText("Не удалось загрузить сообщества Thunderstore")
            self.ts_hint.setToolTip(short)
            self.show_results_placeholder(
                "Thunderstore недоступен",
                f"Не удалось загрузить список сообществ: {short}",
                icon="alert",
                error=True,
            )
            self.host.set_status(f"Thunderstore: ошибка — {shorten_text(short, 80)}", "error")
        self._update_controls_state()
        self._auto_resolve_source()

    def _ts_match_for_game(self, game: Optional[SteamGame]) -> Optional[TSCommunity]:
        """Сообщество Thunderstore для игры по загруженному списку сообществ (без загрузки каталога)."""
        if game is None or not self._ts_communities:
            return None
        try:
            return ts_find_community(str(game.name or ""), self._ts_communities)
        except Exception:  # noqa: BLE001
            return None

    def _ts_probe_for_game(self, game: SteamGame) -> None:
        """Узнать, есть ли сообщество Thunderstore для игры (в режиме Nexus — тихо, без каталога)."""
        self._ts_match = None
        self._ts_match_done = False
        if game is None:
            return
        if self._ts_communities:
            self._ts_match = self._ts_match_for_game(game)
            self._ts_match_done = True
            self._fill_ts_communities_combo()
            return
        self._ensure_ts_communities(quiet=True)

    def _ts_start_for_game(self, game: SteamGame) -> None:
        if self._closed or game is None or not self._connected_now():
            return
        if self._ts_communities:
            self._fill_ts_communities_combo()
            self._ts_pick_community_for_game(game)
        else:
            self.ts_hint.setText("Загрузка сообществ Thunderstore…")
            self.show_results_placeholder(
                "Каталог Thunderstore", "Загрузка списка сообществ Thunderstore…", icon="sync"
            )
            self._ensure_ts_communities()

    def _ts_pick_community_for_game(self, game: SteamGame) -> None:
        if self._closed or game is None:
            return
        self._ts_auto_seq += 1
        comm: Optional[TSCommunity] = None
        try:
            comm = ts_find_community(str(game.name or ""), self._ts_communities)
        except Exception:  # noqa: BLE001
            comm = None
        self._ts_match = comm
        self._ts_match_done = True
        if comm is not None:
            self._ts_community = comm
            self._select_ts_community_in_combo(comm)
            self.ts_hint.setText("Совпадение выбрано автоматически")
            self.ts_hint.setToolTip(f"Thunderstore: {comm.name} · {comm.identifier}")
            self._load_ts_catalog(comm)
        else:
            self._ts_community = None
            self._ts_catalog_seq += 1
            self._ts_catalog_loading = False
            self._ts_packages = []
            self._ts_visible = []
            self._ts_loaded_slug = ""
            self._ts_clear_rows()
            self.results_count_label.setText("")
            self._select_ts_community_in_combo(None)
            self.ts_hint.setText("Не найдено на Thunderstore — выберите сообщество")
            self.ts_hint.setToolTip("Автоподбор сообщества по названию игры не удался — выберите сообщество вручную")
            self.show_results_placeholder(
                "Сообщество Thunderstore не выбрано",
                "Не найдено на Thunderstore — выберите сообщество в списке выше, чтобы загрузить каталог пакетов.",
                icon="search",
            )
            self._update_controls_state()

    def _on_ts_community_activated(self, index: int) -> None:
        if self._combo_guard or self._game is None or self._installing:
            return
        data = self.ts_community_combo.itemData(index)
        if isinstance(data, TSCommunity):
            self._ts_community = data
            self._ts_match = data
            self._ts_match_done = True
            self.ts_hint.setText("Выбрано вручную")
            self.ts_hint.setToolTip(f"Thunderstore: {data.name} · {data.identifier}")
            self._load_ts_catalog(data)
            return
        self._ts_community = None
        self._ts_match = None
        self._ts_match_done = True
        self._ts_catalog_seq += 1
        self._ts_catalog_loading = False
        self._ts_packages = []
        self._ts_visible = []
        self._ts_loaded_slug = ""
        self._ts_clear_rows()
        self.results_count_label.setText("")
        self.ts_hint.setText("Выберите сообщество Thunderstore")
        self.show_results_placeholder(
            "Сообщество Thunderstore не выбрано",
            "Выберите сообщество в списке выше — загрузится каталог пакетов.",
            icon="search",
        )
        self._update_controls_state()

    # ---------- Thunderstore: каталог, фильтр, карточки
    def _ts_clear_rows(self) -> None:
        for row in self._ts_rows:
            self.results_box.removeWidget(row)
            row.setParent(None)
            row.deleteLater()
        self._ts_rows = []

    def _reset_ts_for_game(self) -> None:
        """Сброс каталога/сообщества при смене игры или источника (кэш сообществ остаётся)."""
        self._ts_catalog_seq += 1
        self._ts_auto_seq += 1
        self._ts_catalog_loading = False
        self._ts_catalog_progress = (0, 0)
        self._ts_loaded_slug = ""
        self._ts_packages = []
        self._ts_visible = []
        self._ts_community = None
        self._ts_pending_reselect = ""
        self._ts_clear_rows()
        self._combo_guard = True
        self.ts_community_combo.clear()
        self._combo_guard = False
        self.ts_hint.setText("")
        self.ts_hint.setToolTip("")

    def _ts_reset_all(self) -> None:
        """Полный сброс Thunderstore (отключение): сообщества перезагрузим при подключении."""
        self._reset_ts_for_game()
        self._ts_communities_seq += 1
        self._ts_communities_loading = False
        self._ts_communities_error = False
        self._ts_match = None
        self._ts_match_done = False

    def _load_ts_catalog(self, community: TSCommunity) -> None:
        if self._closed or community is None or not self._connected_now():
            return
        slug = str(getattr(community, "identifier", "") or "")
        if not slug:
            return
        # перезагрузка каталога того же сообщества сохраняет выбранный пакет
        keep_full = ""
        if self._selected_ts is not None and str(self._ts_loaded_slug or "") == slug:
            keep_full = str(self._selected_ts.full_name)
        self._ts_pending_reselect = keep_full
        self._ts_catalog_seq += 1
        seq = self._ts_catalog_seq
        self._ts_catalog_loading = True
        self._ts_catalog_progress = (0, 0)
        self._ts_loaded_slug = slug
        self._ts_packages = []
        self._ts_visible = []
        self._ts_clear_rows()
        self.results_count_label.setText("")
        self._reset_details()
        comm_name = str(getattr(community, "name", "") or slug)
        self.show_results_placeholder("Загрузка каталога Thunderstore…", f"{comm_name}: 0/0", icon="sync")
        self.host.set_status(f"Thunderstore: загрузка каталога «{comm_name}»…", "info")
        self._update_controls_state()

        def progress(done, total):
            try:
                self.host.ui_post(lambda d=done, t=total: self._on_ts_catalog_progress(seq, slug, d, t))
            except Exception:
                pass

        def worker() -> None:
            try:
                pkgs = list(ts_list_packages(slug, progress=progress) or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, g=slug, m=message: self._on_ts_catalog_error(s, g, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, g=slug, p=pkgs: self._on_ts_catalog_ok(s, g, p))
            except Exception:
                pass

        self.host.spawn(worker, "ts-catalog")

    def _on_ts_catalog_progress(self, seq: int, slug: str, done, total) -> None:
        if self._closed or seq != self._ts_catalog_seq or not self._ts_catalog_loading:
            return
        try:
            self._ts_catalog_progress = (int(done or 0), int(total or 0))
        except (TypeError, ValueError):
            self._ts_catalog_progress = (0, 0)
        d, t = self._ts_catalog_progress
        self.results_hint.setText(f"Загрузка каталога Thunderstore… {d}/{t}")
        self.host.set_status(f"Thunderstore: загрузка каталога… {d}/{t}", "info")

    def _on_ts_catalog_ok(self, seq: int, slug: str, pkgs: list) -> None:
        if self._closed or seq != self._ts_catalog_seq:
            return
        self._ts_catalog_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        comm = self._ts_community
        if comm is None or str(getattr(comm, "identifier", "") or "") != slug:
            return
        self._ts_packages = list(pkgs or [])
        self._apply_ts_filter(status_ok=True)
        if self._records:
            self._refresh_records()
        pending = str(self._ts_pending_reselect or "")
        self._ts_pending_reselect = ""
        if pending:
            for pkg in self._ts_packages:
                if str(pkg.full_name) == pending:
                    self._select_ts_package(pkg)
                    break
        self._update_controls_state()

    def _on_ts_catalog_error(self, seq: int, slug: str, message: str) -> None:
        if self._closed or seq != self._ts_catalog_seq:
            return
        self._ts_catalog_loading = False
        if not self._connected_now():
            self._update_controls_state()
            return
        comm = self._ts_community
        if comm is None or str(getattr(comm, "identifier", "") or "") != slug:
            return
        self._ts_pending_reselect = ""
        self._ts_packages = []
        self._ts_visible = []
        self._ts_clear_rows()
        self.results_count_label.setText("")
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 200)
        self.show_results_placeholder("Не удалось загрузить каталог Thunderstore", short, icon="alert", error=True)
        self.host.set_status(f"Thunderstore: ошибка каталога — {shorten_text(short, 80)}", "error")
        self._reset_details()
        self._update_controls_state()

    def _apply_ts_filter(self, status_ok: bool = False) -> None:
        if self._closed or self._source != SOURCE_THUNDERSTORE:
            return
        comm = self._ts_community
        if comm is None or not self._connected_now() or self._ts_catalog_loading:
            return
        query = (self.search_edit.text() or "").strip()
        sort = str(self.sort_combo.currentData() or "downloads")
        try:
            visible = list(ts_filter_packages(self._ts_packages, query, sort, limit=60) or [])
        except Exception as exc:  # noqa: BLE001
            self._ts_visible = []
            self._ts_clear_rows()
            self.results_count_label.setText("")
            self.show_results_placeholder(
                "Ошибка фильтра Thunderstore", shorten_text(str(exc), 180), icon="alert", error=True
            )
            self._update_controls_state()
            return
        self._ts_visible = visible
        self._ts_clear_rows()
        if not visible:
            if not self._ts_packages:
                title = "Каталог пуст"
                hint = f"В сообществе «{comm.name}» нет пакетов Thunderstore."
            elif query:
                title = "Ничего не найдено"
                hint = f"По запросу «{query}» ничего не найдено в каталоге Thunderstore. Измените запрос или сортировку."
            else:
                title = "Ничего не найдено"
                hint = "В каталоге Thunderstore нет подходящих пакетов."
            self.show_results_placeholder(title, hint, icon="search")
            self.results_count_label.setText("Найдено: 0")
            self.host.set_status(f"Thunderstore: найдено 0" + (f" по запросу «{query}»" if query else ""), "info")
            self._update_controls_state()
            return
        for pkg in visible:
            key = f"ts-{pkg.namespace}-{pkg.name}"
            pm = self._ensure_mod_icon(key, str(getattr(pkg, "icon_url", "") or ""))
            row = TSPackageRow(pkg, pm, self._select_ts_package, parent=self)
            self.results_box.insertWidget(max(0, self.results_box.count() - 1), row)
            self._ts_rows.append(row)
        if self._selected_ts is not None:
            for row in self._ts_rows:
                row.set_selected(str(row.pkg.full_name) == str(self._selected_ts.full_name))
        self.results_stack.setCurrentIndex(1)
        self.results_count_label.setText(f"Найдено: {len(visible)}")
        q = f" по запросу «{query}»" if query else ""
        self.host.set_status(f"Thunderstore: найдено {len(visible)}{q} · {comm.name}", "ok")
        self._update_controls_state()

    # ---------- Thunderstore: детали пакета
    @staticmethod
    def _ts_icon_key(pkg: TSPackage) -> str:
        return f"ts-{pkg.namespace}-{pkg.name}"

    def _set_ts_details_icon(self, pixmap: Optional[QPixmap]) -> None:
        name = self._selected_ts.name if self._selected_ts is not None else "?"
        self.t_icon.setPixmap(make_thumb_pixmap(pixmap, name, 64, 42, 9.0))

    def _set_ts_install_status(self, text: str, color: str = TEXT2, tooltip: str = "") -> None:
        text = str(text or "")
        if not hasattr(self, "ts_status"):
            return
        self.ts_status.setStyleSheet(f"color: {color}; background: transparent;")
        self.ts_status.setText(text)
        self.ts_status.setToolTip(tooltip or text)
        self.ts_status.setVisible(bool(text))

    def _ts_installed_record(self, pkg: TSPackage) -> Optional[ModInstallRecord]:
        full = str(getattr(pkg, "full_name", "") or "")
        for rec in self._records or []:
            if str(getattr(rec, "package_id", "") or "") == full:
                return rec
        return None

    def _select_ts_package(self, pkg: TSPackage) -> None:
        if self._closed or pkg is None:
            return
        self._selected_ts = pkg
        self._selected_mod = None
        for row in self._ts_rows:
            row.set_selected(str(row.pkg.full_name) == str(pkg.full_name))
        for row in self._result_rows:
            row.set_selected(False)
        self.details_stack.setCurrentIndex(2)
        self._set_ts_install_status("", TEXT2)
        latest = pkg.latest
        self.t_title.setText(str(pkg.name or pkg.full_name))
        meta_parts = [f"автор: {pkg.namespace}"]
        if latest is not None and latest.version_number:
            meta_parts.append(f"версия {latest.version_number}")
        upd = _ts_date_text(str(getattr(pkg, "date_updated", "") or ""))
        if upd:
            meta_parts.append(f"обновлён {upd}")
        self.t_meta.setText(" · ".join(meta_parts))
        stats = f"{format_count(pkg.downloads)} загрузок · ★ {pkg.rating_score}"
        cats = [str(c) for c in (pkg.categories or []) if str(c).strip()]
        if cats:
            stats += " · " + ", ".join(cats[:5])
        self.t_stats.setText(stats)
        key = self._ts_icon_key(pkg)
        pm = self._ensure_mod_icon(key, str(getattr(pkg, "icon_url", "") or ""))
        self._set_ts_details_icon(pm)
        desc = str(getattr(pkg, "description", "") or "")
        if not desc and latest is not None:
            desc = str(getattr(latest, "description", "") or "")
        self.t_desc.setPlainText(desc or tr("Описание не указано."))
        self._update_ts_deps(pkg)
        self._update_ts_selected_state(pkg)
        self._update_controls_state()

    def _update_ts_deps(self, pkg: TSPackage) -> None:
        latest = pkg.latest
        deps = [str(d) for d in (getattr(latest, "dependencies", None) or [])] if latest is not None else []
        if not deps:
            self.t_deps_label.setText("Зависимостей нет")
            self.t_deps_label.setStyleSheet(f"color: {TEXT2}; background: transparent;")
            self.t_deps_badge.set_icon("check", SUCCESS)
            self.t_deps_tile.setToolTip("Пакет не требует других пакетов")
            return
        shown = [ts_dep_display(d) for d in deps[:10]]
        line = " · ".join(shown)
        if len(deps) > 10:
            line += f" · … ещё {len(deps) - 10}"
        self.t_deps_label.setText(f"Зависимости: {len(deps)} (будут установлены автоматически)\n{line}")
        self.t_deps_label.setStyleSheet(f"color: {TEXT2}; background: transparent;")
        self.t_deps_badge.set_icon("puzzle", CYAN)
        self.t_deps_tile.setToolTip("\n".join(ts_dep_display(d) for d in deps))

    def _update_ts_selected_state(self, pkg: Optional[TSPackage]) -> None:
        if pkg is None or not hasattr(self, "t_state_tile"):
            return
        latest = pkg.latest
        latest_ver = str(getattr(latest, "version_number", "") or "") if latest is not None else ""
        rec = self._ts_installed_record(pkg)
        if rec is None:
            self.t_state_tile.setVisible(False)
            self.btn_ts_install.setText("Установить")
            self.btn_ts_install.setToolTip(
                "Установить пакет и зависимости в BepInEx/plugins — перед установкой откроется предпросмотр файлов и конфликтов"
            )
            return
        installed_ver = str(getattr(rec, "version", "") or "")
        has_update = ts_version_newer(latest_ver, installed_ver) if (latest_ver and installed_ver) else (
            bool(latest_ver) and latest_ver != installed_ver
        )
        self.btn_ts_install.setText("Переустановить")
        self.btn_ts_install.setToolTip("Переустановить пакет (предпросмотр покажет файлы и перезаписываемые конфликты)")
        self.t_state_tile.setVisible(True)
        if has_update:
            self.t_state_tile._bg = QColor(245, 158, 11, 22)
            self.t_state_tile._border = QColor(245, 158, 11, 86)
            self.t_state_badge.set_icon("refresh", WARNING)
            self.t_state_label.setStyleSheet("color: #FCD34D; background: transparent;")
            self.t_state_label.setText(f"Установлено: v{installed_ver or '—'} · есть обновление: v{latest_ver}")
        else:
            self.t_state_tile._bg = QColor(34, 197, 94, 22)
            self.t_state_tile._border = QColor(34, 197, 94, 70)
            self.t_state_badge.set_icon("check", SUCCESS)
            self.t_state_label.setStyleSheet("color: #86EFAC; background: transparent;")
            self.t_state_label.setText(f"Установлено: v{installed_ver or '—'} · это последняя версия")
        self.t_state_tile.update()

    def _ts_open_page(self) -> None:
        pkg = self._selected_ts
        if pkg is None:
            return
        url = str(getattr(pkg, "package_url", "") or "")
        if not url:
            self._set_ts_install_status("У пакета не указана ссылка на страницу Thunderstore", WARNING)
            return
        try:
            opened = bool(webbrowser.open(url))
        except Exception:  # noqa: BLE001
            opened = False
        if opened:
            self._set_ts_install_status(f"Открыта страница пакета в браузере: {url}", CYAN, tooltip=url)
            self.host.set_status(f"Thunderstore: открыта страница {pkg.full_name} в браузере", "info")
        else:
            self._set_ts_install_status(f"Не удалось открыть браузер — откройте вручную: {url}", WARNING, tooltip=url)
            self.host.set_status("Thunderstore: не удалось открыть браузер", "warn")

    # ---------- Thunderstore: установка (план → скачивание → предпросмотр → установка)
    def _ts_install_selected(self) -> None:
        if self._closed or self._installing:
            return
        pkg = self._selected_ts
        game = self._game
        if pkg is None or game is None or not self._connected_now():
            self.host.msg_warn("Установка мода", "Нет подключения к Steam Deck или не выбран пакет — установка недоступна.")
            return
        latest = pkg.latest
        ver_txt = str(getattr(latest, "version_number", "") or "") if latest is not None else ""
        self._installing = True
        self._install_seq += 1
        seq = self._install_seq
        self._install_ctx = {
            "kind": "thunderstore",
            "seq": seq,
            "appid": str(game.appid),
            "game_name": str(game.name or ""),
            "game_dir": str(game.full_path or ""),
            "title": str(pkg.name or pkg.full_name),
            "subtitle": f"{pkg.name} {ver_txt} · {pkg.full_name}".replace("  ", " ").strip(),
            "pkg": pkg,
            "ts_steps": None,
            "steps": [],
            "index": 0,
            "installed": [],
            "target_display": _join_target(str(game.full_path or ""), TS_PLUGINS_SUBDIR),
        }
        self._set_ts_install_status("Составление плана установки…", CYAN)
        self.host.set_status(f"Thunderstore: план установки «{pkg.name}»…", "info")
        self._update_controls_state()
        catalog = list(self._ts_packages or [])
        if not any(str(p.full_name) == str(pkg.full_name) for p in catalog):
            catalog.append(pkg)

        def worker() -> None:
            try:
                steps = list(ts_install_plan(pkg, catalog, target_subdir=TS_PLUGINS_SUBDIR) or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(lambda s=seq, m=message: self._on_ts_install_error(s, m))
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(lambda s=seq, st=steps, p=pkg: self._on_ts_plan_ready(s, st, p))
            except Exception:
                pass

        self.host.spawn(worker, "ts-plan")

    def _on_ts_plan_ready(self, seq: int, steps: list, pkg: TSPackage) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        if ctx.get("kind") != "thunderstore":
            return
        steps = list(steps or [])
        if not steps:
            self._on_ts_install_error(seq, "План установки пуст — пакет не содержит файлов")
            return
        ctx["ts_steps"] = steps
        ctx["steps"] = [
            {
                "archive_path": "",
                "title": str(getattr(st.package, "name", "") or getattr(st.package, "full_name", "") or "пакет"),
                "source": "thunderstore",
                "target_subdir": str(getattr(st, "target_subdir", "") or ""),
                "flatten_single_root": True,
                "exclude_root_files": (),
                "package_id": str(getattr(st.package, "full_name", "") or ""),
                "version": str(getattr(st.version, "version_number", "") or ""),
                "step": st,
                "preview": None,
            }
            for st in steps
        ]
        self._refresh_ctx_target_display(ctx)
        self._set_ts_install_status(f"Скачивание пакетов: 0/{len(steps)}…", CYAN)
        self._update_controls_state()
        dest_dir = temp_subdir("thunderstore")
        self._start_ts_downloads(seq, steps, dest_dir)

    def _refresh_ctx_target_display(self, ctx: dict) -> None:
        """Фактическая цель установки для шапки предпросмотра (по layout шагов)."""
        steps = ctx.get("steps") or []
        if not steps:
            return
        game_dir = str(ctx.get("game_dir") or "")
        if len(steps) == 1:
            ctx["target_display"] = _join_target(game_dir, str(steps[0].get("target_subdir") or ""))
        else:
            ctx["target_display"] = game_dir

    def _start_ts_downloads(self, seq: int, steps: list, dest_dir: str) -> None:
        ctx = self._install_ctx or {}
        if ctx.get("kind") == "bepinex":
            total_n = 1
        else:
            total_n = len(steps)

        def worker() -> None:
            for i, st in enumerate(steps):
                name = str(getattr(st.package, "name", "") or getattr(st.package, "full_name", "") or "пакет")
                try:
                    self.host.ui_post(lambda s=seq, idx=i, nm=name, n=total_n: self._on_ts_download_step(s, idx, nm, n))
                except Exception:
                    pass

                def progress(done, total, idx=i, nm=name):
                    try:
                        self.host.ui_post(lambda d=done, t=total, k=idx, m=nm: self._on_ts_download_progress(seq, k, m, d, t))
                    except Exception:
                        pass

                try:
                    path = ts_download_package(st.package, st.version, dest_dir, progress=progress)
                except Exception as exc:  # noqa: BLE001
                    message = str(exc) or exc.__class__.__name__
                    try:
                        self.host.ui_post(
                            lambda s=seq, m=message, nm=name: self._on_ts_install_error(s, f"Не удалось скачать «{nm}»: {m}")
                        )
                    except Exception:
                        pass
                    return
                # фактическая раскладка архива Thunderstore (метаданные/единственный корень/plugins+patchers и т.п.)
                try:
                    layout = ts_archive_layout(path, st.package)
                except Exception as exc:  # noqa: BLE001
                    message = str(exc) or exc.__class__.__name__
                    try:
                        self.host.ui_post(
                            lambda s=seq, m=message, nm=name: self._on_ts_install_error(
                                s, f"Не удалось определить папку установки для «{nm}»: {m}"
                            )
                        )
                    except Exception:
                        pass
                    return
                try:
                    self.host.ui_post(lambda s=seq, idx=i, p=path, l=layout: self._on_ts_download_done_one(s, idx, p, l))
                except Exception:
                    pass
            try:
                self.host.ui_post(lambda s=seq: self._on_ts_downloads_done(s))
            except Exception:
                pass

        self.host.spawn(worker, "ts-download")

    def _on_ts_download_step(self, seq: int, idx: int, name: str, total_n: int) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        self._set_ts_install_status(f"Скачивание: {name} ({idx + 1}/{total_n})…", CYAN)
        self.host.set_status(f"Thunderstore: скачивание «{name}» ({idx + 1}/{total_n})…", "info")

    def _on_ts_download_progress(self, seq: int, idx: int, name: str, done, total) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        try:
            done_i = int(done or 0)
            total_i = int(total or 0)
        except (TypeError, ValueError):
            done_i, total_i = 0, 0
        if total_i > 0:
            pct = max(0, min(100, int(done_i * 100 / total_i)))
            text = f"Скачивание: {name} — {pct}%"
        else:
            text = f"Скачивание: {name} — {format_size(done_i)}"
        self._set_ts_install_status(text, CYAN)
        self.host.set_status(f"Thunderstore: {text}", "info")

    def _on_ts_download_done_one(self, seq: int, idx: int, path: str, layout=None) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        steps = ctx.get("steps") or []
        if not (0 <= idx < len(steps)):
            return
        st = steps[idx]
        st["archive_path"] = str(path or "")
        if layout is not None:
            subdir = str(getattr(layout, "target_subdir", "") or "")
            flatten = bool(getattr(layout, "flatten_single_root", True))
            exclude = tuple(getattr(layout, "exclude_root_files", ()) or ())
            st["target_subdir"] = subdir
            st["flatten_single_root"] = flatten
            st["exclude_root_files"] = exclude
            # шаг плана для предпросмотра показывает фактическую цель из layout
            ts_steps = ctx.get("ts_steps") or []
            if 0 <= idx < len(ts_steps):
                orig = ts_steps[idx]
                is_dep = bool(getattr(orig, "is_dependency", False))
                try:
                    ts_steps[idx] = TSInstallStep(
                        package=orig.package,
                        version=orig.version,
                        target_subdir=subdir,
                        is_dependency=is_dep,
                    )
                except Exception:  # noqa: BLE001
                    ts_steps[idx] = SimpleNamespace(
                        package=getattr(orig, "package", st.get("step")),
                        version=getattr(orig, "version", None),
                        target_subdir=subdir,
                        is_dependency=is_dep,
                    )
            self._refresh_ctx_target_display(ctx)

    def _on_ts_downloads_done(self, seq: int) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        steps = self._install_ctx.get("steps") or []
        if not steps or any(not str(st.get("archive_path") or "") for st in steps):
            self._on_ts_install_error(seq, "Не все архивы пакетов скачаны")
            return
        self._set_ts_install_status("Проверка файлов перед установкой…", CYAN)
        self._start_next_step_preview(seq)

    # ---------- BepInEx (Thunderstore): кнопка при авто-цели BepInEx/plugins и отсутствии BepInEx
    def _bepinex_needed(self) -> bool:
        s = self._auto_suggestion
        if not self._auto_mode or s is None or self._game is None or not self._connected_now():
            return False
        if str(getattr(s, "subdir", "") or "") != TS_PLUGINS_SUBDIR:
            return False
        return not bool(getattr(s, "exists", True))

    def _update_bepinex_bar(self) -> None:
        needed = self._bepinex_needed()
        if needed:
            il2cpp = bool(getattr(self._auto_suggestion, "il2cpp", False))
            self.btn_bepinex.setText("Установить BepInEx (IL2CPP)" if il2cpp else "Установить BepInEx (Mono)")
            self.btn_bepinex.setEnabled(bool(not self._installing and self._connected_now()))
            self.btn_bepinex.setToolTip(
                "Скачать BepInExPack"
                + (" IL2CPP" if il2cpp else " (Mono)")
                + " с Thunderstore и установить в корень папки игры (с предпросмотром файлов и конфликтов)"
            )
        self.bepinex_bar.setVisible(needed)

    def _install_bepinex(self) -> None:
        if self._closed or self._installing:
            return
        game = self._game
        if game is None or not self._connected_now() or not self._bepinex_needed():
            return
        s = self._auto_suggestion
        il2cpp = bool(getattr(s, "il2cpp", False))
        pack_name = TS_BEPINEX_PACK_IL2CPP if il2cpp else TS_BEPINEX_PACK
        human = "IL2CPP" if il2cpp else "Mono"
        game_dir = str(game.full_path or "")
        self._installing = True
        self._install_seq += 1
        seq = self._install_seq
        self._install_ctx = {
            "kind": "bepinex",
            "seq": seq,
            "appid": str(game.appid),
            "game_name": str(game.name or ""),
            "game_dir": game_dir,
            "title": f"BepInExPack ({human})",
            "subtitle": f"BepInExPack ({human}) · {TS_BEPINEX_NAMESPACE}-{pack_name}",
            "pkg": None,
            "ts_steps": None,
            "steps": [],
            "index": 0,
            "installed": [],
            "target_display": game_dir,
        }
        self._set_install_status(f"Установка BepInEx ({human}): получение пакета с Thunderstore…", CYAN)
        self._set_ts_install_status(f"Установка BepInEx ({human}): получение пакета…", CYAN)
        self.host.set_status(f"BepInEx: получение пакета {pack_name} с Thunderstore…", "info")
        self._update_controls_state()
        dest_dir = temp_subdir("thunderstore")

        def worker() -> None:
            try:
                pkg = ts_get_package(TS_BEPINEX_NAMESPACE, pack_name)
                version = getattr(pkg, "latest", None)
                if version is None:
                    raise RuntimeError("у пакета нет доступных версий")
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(
                        lambda s_=seq, m=message: self._on_ts_install_error(s_, f"Не удалось получить пакет {pack_name}: {m}")
                    )
                except Exception:
                    pass
                return

            def progress(done, total):
                try:
                    self.host.ui_post(
                        lambda d=done, t=total, nm=str(getattr(pkg, "name", "") or "BepInExPack"): self._on_ts_download_progress(
                            seq, 0, nm, d, t
                        )
                    )
                except Exception:
                    pass

            try:
                path = ts_download_package(pkg, version, dest_dir, progress=progress)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(
                        lambda s_=seq, m=message: self._on_ts_install_error(s_, f"Не удалось скачать {pack_name}: {m}")
                    )
                except Exception:
                    pass
                return
            try:
                layout = ts_archive_layout(path, pkg)
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                try:
                    self.host.ui_post(
                        lambda s_=seq, m=message: self._on_ts_install_error(
                            s_, f"Не удалось определить папку установки BepInEx: {m}"
                        )
                    )
                except Exception:
                    pass
                return
            try:
                self.host.ui_post(
                    lambda s_=seq, p=pkg, v=version, a=path, l=layout: self._on_bepinex_downloaded(s_, p, v, a, l)
                )
            except Exception:
                pass

        self.host.spawn(worker, "ts-bepinex")

    def _on_bepinex_downloaded(self, seq: int, pkg, version, path: str, layout=None) -> None:
        if self._closed or seq != self._install_seq or self._install_ctx is None:
            return
        ctx = self._install_ctx
        if ctx.get("kind") != "bepinex":
            return
        subdir = str(getattr(layout, "target_subdir", "") or "")
        flatten = bool(getattr(layout, "flatten_single_root", True))
        exclude = tuple(getattr(layout, "exclude_root_files", ()) or ())
        try:
            step = TSInstallStep(package=pkg, version=version, target_subdir=subdir, is_dependency=False)
        except Exception as exc:  # noqa: BLE001
            self._on_ts_install_error(seq, f"Не удалось сформировать шаг установки BepInEx: {exc}")
            return
        ctx["ts_steps"] = [step]
        ctx["steps"] = [
            {
                "archive_path": str(path or ""),
                "title": str(getattr(pkg, "name", "") or TS_BEPINEX_PACK),
                "source": "thunderstore",
                "target_subdir": subdir,
                "flatten_single_root": flatten,
                "exclude_root_files": exclude,
                "package_id": str(getattr(pkg, "full_name", "") or f"{TS_BEPINEX_NAMESPACE}-{TS_BEPINEX_PACK}"),
                "version": str(getattr(version, "version_number", "") or ""),
                "step": step,
                "preview": None,
            }
        ]
        self._refresh_ctx_target_display(ctx)
        self._set_ts_install_status("Проверка файлов BepInEx перед установкой…", CYAN)
        self._start_next_step_preview(seq)
