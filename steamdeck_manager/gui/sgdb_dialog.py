"""Тёмный диалог «Обложка (SteamGridDB)…» для Non-Steam игр на странице «Игры».

Позволяет сохранить бесплатный API-ключ SteamGridDB в SettingsStore, найти игру в SteamGridDB,
посмотреть миниатюры результатов и панель превью обложек (landscape/hero/portrait/logo/icon)
и загрузить набор обложек в Steam на Deck через SFTP.
"""

from __future__ import annotations

import datetime
import threading
import webbrowser
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core import (
    SGDBArt,
    SGDBGame,
    SteamGridDBError,
    sgdb_download_art,
    sgdb_fetch_art_pack,
    sgdb_get_grids,
    sgdb_get_icons,
    sgdb_search_games,
    sgdb_upload_art_pack,
)

from .common import shorten_text
from .covers import make_thumb_pixmap
from .msgbox import GlassDialog, make_close_button
from .theme import BLUE, CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING, font
from .widgets import IconBadge, Tile, make_button, make_label, wrap_scroll

# безрамочный стеклянный каркас: контент 780×660 (минимум 700×600) + поля под тень
SGDB_MARGIN = 12
SGDB_SHADOW_BLUR = 22.0
SGDB_SHADOW_OFFSET_Y = 5.0
SGDB_CONTENT_W = 780
SGDB_CONTENT_H = 660
SGDB_MIN_W = 700
SGDB_MIN_H = 600

SGDB_API_URL = "https://www.steamgriddb.com/profile/preferences/api"
SGDB_KEY_SETTING = "steamgriddb_api_key"
SGDB_RESTART_HINT = "Если Steam не обновил обложку сразу — перезапустите Steam/игровой режим."
SGDB_KEY_HINT = (
    "Ключ бесплатный: SteamGridDB → профиль → Preferences → API. "
    "Он хранится локально в настройках DeckDeck."
)
PREVIEW_HINT = (
    "Выберите игру в списке — здесь появится превью обложек, которые будут загружены на Deck"
)
PREVIEW_EMPTY_MSG = "SteamGridDB не вернул изображений для этой игры — попробуйте другую"

THUMB_W = 88
THUMB_H = 44
THUMB_RADIUS = 6.0
ROW_HEIGHT = 56
THUMB_ROLE = int(Qt.ItemDataRole.UserRole) + 1
GAME_ROLE = Qt.ItemDataRole.UserRole
PREVIEW_KINDS = ("landscape", "hero", "portrait", "logo", "icon")


def _year(ts) -> str:
    try:
        value = float(ts or 0)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    try:
        return str(datetime.datetime.fromtimestamp(value).year)
    except (OverflowError, OSError, ValueError):
        return ""


def _decode_qimage(data) -> Optional[QImage]:
    """Декодировать байты изображения в QImage (безопасно в фоновом потоке)."""
    if not data:
        return None
    try:
        img = QImage()
        if not img.loadFromData(bytes(data)) or img.isNull():
            return None
        return img
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Виджет картинки превью и делегат списка результатов
# ---------------------------------------------------------------------------


class _ArtView(QWidget):
    """Скруглённая картинка: cover-crop (обложка/фон) или contain (логотип/иконка)."""

    def __init__(
        self,
        width: int = 0,
        height: int = 44,
        radius: float = 8.0,
        mode: str = "cover",
        bg: Optional[QColor] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._pm: Optional[QPixmap] = None
        self._radius = float(radius)
        self._mode = mode
        self._bg = QColor(bg) if bg is not None else QColor(255, 255, 255, 10)
        if width > 0:
            self.setFixedSize(int(width), int(height))
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        else:
            self.setFixedHeight(int(height))
            self.setMinimumWidth(120)
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_image(self, pixmap: Optional[QPixmap]) -> None:
        self._pm = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.update()

    def has_image(self) -> bool:
        return self._pm is not None and not self._pm.isNull()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        w = max(1, self.width())
        h = max(1, self.height())
        rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        p.fillPath(path, self._bg)
        if self._pm is not None and not self._pm.isNull():
            p.save()
            p.setClipPath(path)
            if self._mode == "cover":
                scaled = self._pm.scaled(
                    w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
                )
                p.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
            else:
                inner_w = max(1, w - 8)
                inner_h = max(1, h - 8)
                scaled = self._pm.scaled(
                    inner_w, inner_h, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                )
                p.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
            p.restore()
        p.setPen(QPen(QColor(255, 255, 255, 28), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)
        p.end()


class _SGDBResultDelegate(QStyledItemDelegate):
    """Строка результата: миниатюра 88×44 скруглённая + название и год."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(220, ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(option.rect).adjusted(2.0, 2.0, -2.0, -2.0)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hover = bool(option.state & QStyle.StateFlag.State_MouseOver)
        path = QPainterPath()
        path.addRoundedRect(rect, 10.0, 10.0)
        if selected:
            painter.fillPath(path, QColor(59, 130, 246, 64))
            painter.setPen(QPen(QColor(59, 130, 246, 150), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        elif hover:
            painter.fillPath(path, QColor(255, 255, 255, 12))

        game = index.data(GAME_ROLE)
        pm = index.data(THUMB_ROLE)
        tx = rect.x() + 4.0
        ty = rect.y() + (rect.height() - THUMB_H) / 2.0
        if not isinstance(pm, QPixmap) or pm.isNull():
            fallback_name = getattr(game, "name", "") or str(index.data(Qt.ItemDataRole.DisplayRole) or "?")
            pm = make_thumb_pixmap(None, fallback_name, THUMB_W, THUMB_H, THUMB_RADIUS)
        painter.drawPixmap(int(round(tx)), int(round(ty)), pm)

        text_x = tx + THUMB_W + 10.0
        avail = max(20.0, rect.right() - 8.0 - text_x)
        name = str(getattr(game, "name", "") or index.data(Qt.ItemDataRole.DisplayRole) or "")
        year = _year(getattr(game, "release_date", 0)) if game is not None else ""
        name_font = font(13, 600)
        year_font = font(11, 500)
        fm = QFontMetrics(name_font)
        fm_y = QFontMetrics(year_font)
        year_txt = f"  ({year})" if year else ""
        year_w = fm_y.horizontalAdvance(year_txt) if year_txt else 0.0
        name_w = fm.horizontalAdvance(name)
        if name_w + year_w > avail:
            if year_txt and year_w + 28.0 <= avail:
                name = fm.elidedText(name, Qt.TextElideMode.ElideRight, int(avail - year_w))
                name_w = fm.horizontalAdvance(name)
            else:
                year_txt = ""
                name = fm.elidedText(name, Qt.TextElideMode.ElideRight, int(avail))
                name_w = fm.horizontalAdvance(name)
        baseline = rect.center().y() + fm.ascent() / 2.0 - 1.0
        painter.setFont(name_font)
        painter.setPen(QColor("#FFFFFF") if selected else QColor("#E8EEF9"))
        painter.drawText(QPointF(text_x, baseline), name)
        if year_txt:
            painter.setFont(year_font)
            painter.setPen(QColor("#CBD5E1") if selected else QColor("#94A3B8"))
            painter.drawText(QPointF(text_x + name_w, baseline), year_txt)
        painter.restore()


class SteamGridDBDialog(GlassDialog):
    """Диалог поиска игры в SteamGridDB, превью обложек и загрузки их на Deck."""

    def __init__(
        self,
        parent: Optional[QWidget],
        game_name: str,
        appid: str,
        api_key: str = "",
        host=None,
        settings=None,
        on_uploaded: Optional[Callable] = None,
        on_key_saved: Optional[Callable] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=SGDB_MARGIN,
            padding=(20, 12, 20, 12),
            blur=SGDB_SHADOW_BLUR,
            offset_y=SGDB_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._game_name = str(game_name or "").strip() or "Non-Steam игра"
        self._appid = str(appid or "").strip()
        self._host = host
        self._settings = settings
        self._on_uploaded = on_uploaded
        self._on_key_saved = on_key_saved
        self._closed = False
        self._searching = False
        self._uploading = False
        self._search_seq = 0
        self._upload_seq = 0
        self._preview_seq = 0
        self._cache_epoch = 0
        self._games: list[SGDBGame] = []
        self._selected_game: Optional[SGDBGame] = None
        self._search_key = ""
        self._preview_game_id: Optional[int] = None
        # кэши (ключ — game id; очищаются при новом поиске / изменении API-ключа)
        self._thumb_cache: dict[int, QPixmap] = {}
        self._pack_cache: dict[int, dict] = {}
        self._pack_pix_cache: dict[int, dict] = {}

        self.setWindowTitle("Обложка SteamGridDB")
        # контент 780×660 (минимум 700×600) + поля под тень
        self.set_content_minimum(SGDB_MIN_W, SGDB_MIN_H)
        self.set_content_size(SGDB_CONTENT_W, SGDB_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- заголовок (за него же можно перетаскивать окно)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("image", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Обложка для Steam Deck (SteamGridDB)", 16, 600, TEXT))
        self.subtitle = make_label(f"{self._game_name} · AppID {self._appid}", 11, 600, MUTED)
        self.subtitle.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.subtitle.setToolTip(f"{self._game_name} · AppID {self._appid}")
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- API-ключ
        key_tile = Tile(padding=(12, 8, 12, 8), radius=12, bg=QColor(255, 255, 255, 9), border=QColor(255, 255, 255, 18))
        key_tile.body.setSpacing(5)
        key_tile.body.addWidget(make_label("API-ключ SteamGridDB", 11, 600, MUTED))
        krow = QHBoxLayout()
        krow.setSpacing(8)
        self.key_edit = QLineEdit(self)
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("Вставьте API-ключ SteamGridDB")
        self.key_edit.setClearButtonEnabled(True)
        self.key_edit.setMinimumHeight(34)
        if api_key:
            self.key_edit.setText(str(api_key))
        self.key_edit.returnPressed.connect(self._save_key)
        krow.addWidget(self.key_edit, 1)
        self.btn_toggle_key = make_button("показать", "secondary", height=34, tooltip="Показать или скрыть API-ключ")
        self.btn_toggle_key.clicked.connect(self._toggle_key_visibility)
        krow.addWidget(self.btn_toggle_key)
        self.btn_save_key = make_button("Сохранить ключ", "primary", icon_name="save", height=34)
        self.btn_save_key.clicked.connect(self._save_key)
        krow.addWidget(self.btn_save_key)
        key_tile.body.addLayout(krow)
        k2row = QHBoxLayout()
        k2row.setSpacing(8)
        self.btn_get_key = make_button("Получить ключ", "secondary", icon_name="external", icon_color=CYAN, height=30)
        self.btn_get_key.setToolTip("Открыть страницу получения бесплатного API-ключа SteamGridDB в браузере")
        self.btn_get_key.clicked.connect(self._get_key)
        k2row.addWidget(self.btn_get_key, 0, Qt.AlignmentFlag.AlignTop)
        self.key_hint = make_label(SGDB_KEY_HINT, 10, 500, MUTED, wrap=True)
        self.key_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        k2row.addWidget(self.key_hint, 1)
        key_tile.body.addLayout(k2row)
        self.key_status = make_label("", 11, 600, MUTED, wrap=True)
        self.key_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.key_status.setVisible(False)
        key_tile.body.addWidget(self.key_status)
        root.addWidget(key_tile)

        # --- поиск игры
        srow = QHBoxLayout()
        srow.setSpacing(8)
        self.search_edit = QLineEdit(self)
        self.search_edit.setPlaceholderText("Название игры в SteamGridDB…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setMinimumHeight(36)
        self.search_edit.setText(self._game_name)
        self.search_edit.returnPressed.connect(self._do_search)
        srow.addWidget(self.search_edit, 1)
        self.btn_search = make_button("Найти", "primary", icon_name="search", height=36)
        self.btn_search.clicked.connect(self._do_search)
        srow.addWidget(self.btn_search)
        root.addLayout(srow)

        # --- две колонки: результаты поиска + панель превью обложек
        cols = QHBoxLayout()
        cols.setSpacing(10)
        self.results_list = QListWidget(self)
        self.results_list.setMinimumHeight(140)
        self.results_list.setMouseTracking(True)
        self.results_list.setUniformItemSizes(True)
        self.results_list.setSpacing(1)
        self.results_list.setStyleSheet(
            "QListWidget { background-color: rgba(255,255,255,8); border: 1px solid rgba(255,255,255,18);"
            " border-radius: 12px; padding: 4px; outline: 0; }"
            "QListWidget::item { border: none; padding: 0; margin: 0; }"
        )
        self.results_list.setItemDelegate(_SGDBResultDelegate(self.results_list))
        self.results_list.currentItemChanged.connect(self._on_selection_changed)
        self.results_list.itemDoubleClicked.connect(lambda _item: self._upload_selected())
        cols.addWidget(self.results_list, 1)
        self.preview_tile = self._build_preview_panel()
        # без AlignTop: панель тянется по высоте колонок (не «прыгает» при смене игры)
        cols.addWidget(self.preview_tile, 0)
        root.addLayout(cols, 1)

        # --- загрузка на Deck
        self.btn_upload = make_button("Загрузить обложки на Deck", "primary", icon_name="upload", height=38)
        self.btn_upload.clicked.connect(self._upload_selected)
        self.btn_upload.setEnabled(False)
        root.addWidget(self.btn_upload)
        self.upload_hint = make_label(SGDB_RESTART_HINT, 10, 500, MUTED, wrap=True)
        self.upload_hint.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        root.addWidget(self.upload_hint)
        self.status_label = make_label("", 11, 600, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.status_label.setMinimumHeight(26)
        root.addWidget(self.status_label)

        # изменение ключа делает кэши недействительными
        self.key_edit.textChanged.connect(self._on_key_edited)
        self._update_buttons()

    # ================================================================== построение панели превью
    def _make_preview_block(
        self,
        caption: str,
        height: int,
        width: int = 0,
        radius: float = 8.0,
        mode: str = "cover",
        bg: Optional[QColor] = None,
        stretch_top: bool = False,
    ):
        block = QWidget()
        block.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        lay = QVBoxLayout(block)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        if stretch_top:
            lay.addStretch(1)
        view = _ArtView(width=width, height=height, radius=radius, mode=mode, bg=bg)
        lay.addWidget(view)
        cap = make_label(caption, 10, 500, MUTED)
        lay.addWidget(cap)
        if width > 0:
            block.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        else:
            block.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        block.setVisible(False)
        return block, view

    def _build_preview_panel(self) -> QWidget:
        tile = Tile(padding=(10, 7, 10, 7), radius=14, bg=QColor(255, 255, 255, 8), border=QColor(255, 255, 255, 18))
        tile.setFixedWidth(292)
        tile.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        tile.body.setSpacing(5)

        t_head = QHBoxLayout()
        t_head.setSpacing(5)
        t_head.addWidget(IconBadge("image", VIOLET, 18, 11))
        t_head.addWidget(make_label("Превью обложек", 12, 600, TEXT))
        t_head.addStretch(1)
        tile.body.addLayout(t_head)

        self.preview_stack = QStackedWidget()
        self.preview_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)

        # 0 — игра не выбрана
        ph = QWidget()
        ph.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        phl = QVBoxLayout(ph)
        phl.setContentsMargins(6, 4, 6, 4)
        phl.setSpacing(8)
        phl.addStretch(1)
        phl.addWidget(IconBadge("image", MUTED, 42, 20), 0, Qt.AlignmentFlag.AlignHCenter)
        self.preview_ph_label = make_label(PREVIEW_HINT, 11, 500, MUTED, wrap=True)
        self.preview_ph_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.preview_ph_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        phl.addWidget(self.preview_ph_label)
        phl.addStretch(1)
        self.preview_stack.addWidget(ph)

        # 1 — загрузка превью
        ld = QWidget()
        ld.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        ldl = QVBoxLayout(ld)
        ldl.setContentsMargins(6, 4, 6, 4)
        ldl.setSpacing(8)
        ldl.addStretch(1)
        ldl.addWidget(IconBadge("refresh", CYAN, 42, 20), 0, Qt.AlignmentFlag.AlignHCenter)
        self.preview_loading_label = make_label("Загрузка превью…", 12, 600, TEXT2)
        self.preview_loading_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        ldl.addWidget(self.preview_loading_label)
        self.preview_loading_hint = make_label(
            "SteamGridDB · обложка, фон, портрет, логотип и иконка", 10, 500, MUTED, wrap=True
        )
        self.preview_loading_hint.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        ldl.addWidget(self.preview_loading_hint)
        ldl.addStretch(1)
        self.preview_stack.addWidget(ld)

        # 2 — сообщение (пустой пакет / ошибка)
        ms = QWidget()
        ms.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        msl = QVBoxLayout(ms)
        msl.setContentsMargins(6, 4, 6, 4)
        msl.setSpacing(8)
        msl.addStretch(1)
        self.preview_msg_badge = IconBadge("alert", DANGER, 42, 20)
        msl.addWidget(self.preview_msg_badge, 0, Qt.AlignmentFlag.AlignHCenter)
        self.preview_msg_label = make_label("", 11, 600, TEXT2, wrap=True)
        self.preview_msg_label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.preview_msg_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        msl.addWidget(self.preview_msg_label)
        msl.addStretch(1)
        self.preview_stack.addWidget(ms)

        # 3 — набор обложек
        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        il = QVBoxLayout(inner)
        il.setContentsMargins(0, 0, 4, 0)
        il.setSpacing(6)
        self.pv_land_block, self.pv_landscape = self._make_preview_block(
            "Обложка", height=90, radius=10.0, mode="cover"
        )
        il.addWidget(self.pv_land_block)
        self.pv_hero_block, self.pv_hero = self._make_preview_block("Фон (hero)", height=54, radius=9.0, mode="cover")
        il.addWidget(self.pv_hero_block)

        self.pv_row_host = QWidget()
        self.pv_row_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        rl = QHBoxLayout(self.pv_row_host)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(8)
        self.pv_portrait_block, self.pv_portrait = self._make_preview_block(
            "Портрет", height=58, width=42, radius=8.0, mode="cover"
        )
        rl.addWidget(self.pv_portrait_block, 0)
        self.pv_logo_block, self.pv_logo = self._make_preview_block(
            "Логотип", height=42, width=100, radius=8.0, mode="contain", bg=QColor(255, 255, 255, 10), stretch_top=True
        )
        rl.addWidget(self.pv_logo_block, 0)
        self.pv_icon_block, self.pv_icon = self._make_preview_block(
            "Иконка", height=40, width=40, radius=8.0, mode="contain", bg=QColor(255, 255, 255, 10), stretch_top=True
        )
        rl.addWidget(self.pv_icon_block, 0)
        rl.addStretch(1)
        self.pv_row_host.setVisible(False)
        il.addWidget(self.pv_row_host)
        il.addStretch(1)

        self.preview_scroll = wrap_scroll(inner)
        self.preview_stack.addWidget(self.preview_scroll)
        tile.body.addWidget(self.preview_stack, 1)
        return tile

    # ================================================================== утилиты
    def _post(self, fn: Callable) -> None:
        host = self._host
        if host is not None and hasattr(host, "ui_post"):
            try:
                host.ui_post(fn)
                return
            except Exception:  # noqa: BLE001
                pass
        fn()

    def _spawn(self, fn: Callable, name: str) -> None:
        host = self._host
        spawn = getattr(host, "spawn", None)
        if callable(spawn):
            spawn(fn, name)
            return
        threading.Thread(target=fn, name=f"deckdeck-{name}", daemon=True).start()

    def _api_key(self) -> str:
        return (self.key_edit.text() or "").strip()

    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = text or ""
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)

    def _set_key_status(self, text: str, color: str = MUTED) -> None:
        text = text or ""
        self.key_status.setStyleSheet(f"color: {color}; background: transparent;")
        self.key_status.setText(text)
        self.key_status.setVisible(bool(text))

    def _update_buttons(self) -> None:
        if self._searching:
            self.btn_search.setText("Поиск…")
            self.btn_search.setEnabled(False)
        else:
            self.btn_search.setText("Найти")
            self.btn_search.setEnabled(True)
        can_upload = (
            self._selected_game is not None
            and bool(self._api_key())
            and not self._uploading
            and not self._searching
        )
        self.btn_upload.setEnabled(can_upload)
        self.btn_upload.setText("Загрузка…" if self._uploading else "Загрузить обложки на Deck")

    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _invalidate_caches(self) -> None:
        """Сбросить кэши миниатюр/пакетов и отменить устаревшие фоновые результаты."""
        self._cache_epoch += 1
        self._thumb_cache.clear()
        self._pack_cache.clear()
        self._pack_pix_cache.clear()
        self._preview_seq += 1

    def _on_key_edited(self, _text: str) -> None:
        self._invalidate_caches()
        self._preview_game_id = None
        if self.preview_stack.currentIndex() == 1 and self._selected_game is not None:
            # превью ещё загружалось со старым ключом — перезапустить с новым
            self._show_preview_for_selection()
        self._update_buttons()

    # ================================================================== API-ключ
    def _toggle_key_visibility(self) -> None:
        hidden = self.key_edit.echoMode() == QLineEdit.EchoMode.Password
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password)
        self.btn_toggle_key.setText("скрыть" if hidden else "показать")
        self.key_edit.setFocus()

    def _get_key(self) -> None:
        try:
            opened = bool(webbrowser.open(SGDB_API_URL))
        except Exception:  # noqa: BLE001
            opened = False
        if opened:
            self._set_key_status("Открыта страница получения API-ключа в браузере.", CYAN)
        else:
            self._set_key_status(f"Не удалось открыть браузер — откройте вручную: {SGDB_API_URL}", WARNING)

    def _save_key(self) -> None:
        key = self._api_key()
        if not key:
            self._set_key_status("Введите API-ключ SteamGridDB.", WARNING)
            return
        saved = False
        if self._settings is not None:
            try:
                self._settings.set(SGDB_KEY_SETTING, key)
                saved = True
            except Exception as exc:  # noqa: BLE001
                self._set_key_status(f"Не удалось сохранить ключ: {exc}", DANGER)
                return
        else:
            saved = True
        self._set_key_status("Ключ сохранён — теперь можно искать игру и загрузить обложки.", SUCCESS)
        if saved and self._on_key_saved is not None:
            try:
                self._on_key_saved(key)
            except Exception:  # noqa: BLE001
                pass
        self._update_buttons()

    # ================================================================== поиск
    def _do_search(self) -> None:
        if self._closed or self._searching:
            return
        query = (self.search_edit.text() or "").strip()
        if not query:
            self._set_status("Введите название игры для поиска в SteamGridDB.", WARNING)
            self.search_edit.setFocus()
            return
        key = self._api_key()
        if not key:
            self._set_status("Укажите API-ключ SteamGridDB и нажмите «Сохранить ключ» — без ключа поиск недоступен.", WARNING)
            self.key_edit.setFocus()
            return
        self._invalidate_caches()
        self._searching = True
        self._search_seq += 1
        seq = self._search_seq
        self._search_key = key
        self._games = []
        self._selected_game = None
        self._preview_game_id = None
        self.results_list.clear()
        self.preview_stack.setCurrentIndex(0)
        self._set_status(f"Поиск в SteamGridDB: «{query}»…", TEXT2)
        self._update_buttons()

        def worker() -> None:
            try:
                games = list(sgdb_search_games(query, key) or [])
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                self._post(lambda s=seq, m=message: self._on_search_error(s, m))
                return
            self._post(lambda s=seq, g=games: self._on_search_ok(s, g))

        self._spawn(worker, "sgdb-dialog-search")

    def _on_search_ok(self, seq: int, games: list) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._games = list(games or [])
        self.results_list.clear()
        self._selected_game = None
        self._preview_game_id = None
        self.preview_stack.setCurrentIndex(0)
        for game in self._games:
            year = _year(getattr(game, "release_date", 0))
            label = f"{game.name}" + (f"  ({year})" if year else "")
            item = QListWidgetItem(label)
            item.setData(GAME_ROLE, game)
            gid = int(game.id)
            thumb = self._thumb_cache.get(gid)
            if thumb is None:
                thumb = make_thumb_pixmap(None, getattr(game, "name", "") or "?", THUMB_W, THUMB_H, THUMB_RADIUS)
            item.setData(THUMB_ROLE, thumb)
            item.setToolTip(f"{game.name} · SteamGridDB ID {game.id}")
            item.setSizeHint(QSize(220, ROW_HEIGHT))
            self.results_list.addItem(item)
        if self._games:
            self._set_status(
                f"Найдено: {len(self._games)}. Выберите игру в списке — справа появится превью обложек.",
                TEXT2,
            )
        else:
            self._set_status("Ничего не найдено — попробуйте другое название.", WARNING)
        self._update_buttons()
        # фоновые миниатюры (не более 3 одновременно, ошибки молчаливые)
        key = self._search_key or self._api_key()
        epoch = self._cache_epoch
        sem = threading.BoundedSemaphore(3)
        for game in self._games[:12]:
            gid = int(game.id)
            if gid in self._thumb_cache:
                continue
            self._spawn(lambda g=game, k=key, e=epoch, s=sem: self._thumb_job(seq, g, k, e, s), "sgdb-thumb")

    def _on_search_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._search_seq:
            return
        self._searching = False
        self._games = []
        self.results_list.clear()
        self._selected_game = None
        self._preview_game_id = None
        self.preview_stack.setCurrentIndex(0)
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 220)
        self._set_status(f"Ошибка SteamGridDB: {short}", DANGER)
        self._update_buttons()

    # ================================================================== миниатюры списка (фон)
    def _thumb_job(self, seq: int, game: SGDBGame, key: str, epoch: int, sem) -> None:
        with sem:
            if self._closed or seq != self._search_seq or epoch != self._cache_epoch:
                return
            gid = int(game.id)
            img: Optional[QImage] = None
            # 1) grids: первый landscape (width > height), иначе первый элемент
            try:
                grids = list(sgdb_get_grids(gid, key) or [])
            except Exception:  # noqa: BLE001
                grids = []
            art = None
            if grids:
                landscapes = [
                    a for a in grids if int(getattr(a, "width", 0) or 0) > int(getattr(a, "height", 0) or 0)
                ]
                art = landscapes[0] if landscapes else grids[0]
            if art is not None:
                url = str(getattr(art, "thumb", "") or getattr(art, "url", "") or "")
                if url:
                    try:
                        raw = sgdb_download_art(url)
                    except Exception:  # noqa: BLE001
                        raw = None
                    if raw:
                        img = _decode_qimage(raw)
            # 2) fallback: icons
            if img is None:
                try:
                    icons = list(sgdb_get_icons(gid, key) or [])
                except Exception:  # noqa: BLE001
                    icons = []
                if icons:
                    icon = icons[0]
                    url = str(getattr(icon, "thumb", "") or getattr(icon, "url", "") or "")
                    if url:
                        try:
                            raw = sgdb_download_art(url)
                        except Exception:  # noqa: BLE001
                            raw = None
                        if raw:
                            img = _decode_qimage(raw)
            if img is None:
                return  # ошибки молчаливые — остаётся буквенная плитка
            self._post(lambda s=seq, g=gid, im=img, e=epoch: self._on_thumb_loaded(s, g, im, e))

    def _on_thumb_loaded(self, seq: int, gid: int, img: QImage, epoch: int) -> None:
        if self._closed or seq != self._search_seq or epoch != self._cache_epoch:
            return
        try:
            source = QPixmap.fromImage(img)
        except Exception:  # noqa: BLE001
            return
        if source.isNull():
            return
        name = str(gid)
        for i in range(self.results_list.count()):
            item = self.results_list.item(i)
            g = item.data(GAME_ROLE)
            if isinstance(g, SGDBGame) and int(g.id) == int(gid):
                name = g.name
                break
        thumb = make_thumb_pixmap(source, name, THUMB_W, THUMB_H, THUMB_RADIUS)
        self._thumb_cache[int(gid)] = thumb
        changed = False
        for i in range(self.results_list.count()):
            item = self.results_list.item(i)
            g = item.data(GAME_ROLE)
            if isinstance(g, SGDBGame) and int(g.id) == int(gid):
                item.setData(THUMB_ROLE, thumb)
                changed = True
        if changed:
            self.results_list.viewport().update()

    # ================================================================== выбор игры и панель превью
    def _on_selection_changed(self, current, _previous) -> None:
        game = None
        if current is not None:
            data = current.data(GAME_ROLE)
            if isinstance(data, SGDBGame):
                game = data
        self._selected_game = game
        self._update_buttons()
        self._show_preview_for_selection()

    def _set_preview_message(self, text: str, color: str = TEXT2, icon: str = "alert", icon_color: str = DANGER) -> None:
        self.preview_msg_badge.set_icon(icon, icon_color)
        self.preview_msg_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.preview_msg_label.setText(text)
        self.preview_msg_label.setToolTip(text)
        self.preview_stack.setCurrentIndex(2)

    def _show_preview_for_selection(self) -> None:
        game = self._selected_game
        self._preview_seq += 1
        if game is None:
            self._preview_game_id = None
            self.preview_stack.setCurrentIndex(0)
            return
        gid = int(game.id)
        self._preview_game_id = gid
        if gid in self._pack_cache:
            self._render_pack(gid, self._pack_cache[gid])
            return
        self.preview_stack.setCurrentIndex(1)
        key = self._api_key()
        if not key:
            self._set_preview_message(
                "Укажите API-ключ SteamGridDB, чтобы увидеть превью обложек.", WARNING, icon="key", icon_color=WARNING
            )
            return
        seq = self._preview_seq
        epoch = self._cache_epoch

        def worker() -> None:
            try:
                pack = dict(sgdb_fetch_art_pack(gid, key) or {})
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                self._post(lambda s=seq, g=gid, m=message, e=epoch: self._on_preview_error(s, g, m, e))
                return
            self._post(lambda s=seq, g=gid, p=pack, e=epoch: self._on_preview_loaded(s, g, p, e))

        self._spawn(worker, "sgdb-preview")

    def _on_preview_loaded(self, seq: int, gid: int, pack: dict, epoch: int) -> None:
        if self._closed or seq != self._preview_seq or epoch != self._cache_epoch:
            return
        if self._selected_game is None or int(self._selected_game.id) != int(gid):
            return
        payload = dict(pack or {})
        self._pack_cache[int(gid)] = payload
        self._pack_pix_cache[int(gid)] = self._decode_pack(payload)
        self._render_pack(int(gid), payload)

    def _on_preview_error(self, seq: int, gid: int, message: str, epoch: int) -> None:
        if self._closed or seq != self._preview_seq or epoch != self._cache_epoch:
            return
        if self._selected_game is None or int(self._selected_game.id) != int(gid):
            return
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 140)
        self._set_preview_message(f"Не удалось загрузить превью: {short}", DANGER, icon="alert", icon_color=DANGER)

    @staticmethod
    def _decode_pack(pack: dict) -> dict:
        result: dict[str, QPixmap] = {}
        for kind in PREVIEW_KINDS:
            data = (pack or {}).get(kind)
            if not data:
                continue
            try:
                pm = QPixmap()
                if pm.loadFromData(bytes(data)) and not pm.isNull():
                    result[kind] = pm
            except Exception:  # noqa: BLE001
                continue
        return result

    def _render_pack(self, gid: int, pack: dict) -> None:
        pix = self._pack_pix_cache.get(int(gid))
        if pix is None:
            pix = self._decode_pack(pack)
            self._pack_pix_cache[int(gid)] = pix
        if not pix:
            self._set_preview_message(PREVIEW_EMPTY_MSG, TEXT2, icon="image", icon_color=WARNING)
            return
        blocks = (
            ("landscape", self.pv_land_block, self.pv_landscape),
            ("hero", self.pv_hero_block, self.pv_hero),
            ("portrait", self.pv_portrait_block, self.pv_portrait),
            ("logo", self.pv_logo_block, self.pv_logo),
            ("icon", self.pv_icon_block, self.pv_icon),
        )
        small_visible = False
        for kind, block, view in blocks:
            pm = pix.get(kind)
            if pm is not None and not pm.isNull():
                view.set_image(pm)
                block.setVisible(True)
                if kind in ("portrait", "logo", "icon"):
                    small_visible = True
            else:
                view.set_image(None)
                block.setVisible(False)
        self.pv_row_host.setVisible(small_visible)
        self.preview_stack.setCurrentIndex(3)
        try:
            self.preview_scroll.verticalScrollBar().setValue(0)
        except Exception:  # noqa: BLE001
            pass

    # ================================================================== загрузка на Deck
    def _upload_selected(self) -> None:
        if self._closed or self._uploading:
            return
        game = self._selected_game
        if game is None:
            self._set_status("Выберите игру в результатах поиска.", WARNING)
            return
        key = self._api_key()
        if not key:
            self._set_status("Укажите API-ключ SteamGridDB и сохраните его.", WARNING)
            return
        if not self._connected():
            self._set_status("Нет подключения к Steam Deck — загрузка обложек недоступна.", WARNING)
            return
        self._uploading = True
        self._upload_seq += 1
        seq = self._upload_seq
        gid = int(game.id)
        epoch = self._cache_epoch
        cached = self._pack_cache.get(gid)
        if cached is not None:
            # пакет уже показан в превью — повторно не скачиваем
            self._set_status(f"Запись обложек на Deck: {game.name}…", TEXT2)
            self._update_buttons()
            self._start_remote_upload(seq, game, dict(cached))
            return
        self._set_status(f"Загрузка обложек для «{game.name}» (SteamGridDB ID {game.id})…", TEXT2)
        self._update_buttons()

        def worker() -> None:
            try:
                pack = dict(sgdb_fetch_art_pack(gid, key) or {})
            except Exception as exc:  # noqa: BLE001
                message = str(exc) or exc.__class__.__name__
                self._post(lambda s=seq, m=message: self._on_upload_error(s, m))
                return
            self._post(lambda s=seq, g=game, p=pack, e=epoch: self._store_fetched_pack_and_upload(s, g, p, e))

        self._spawn(worker, "sgdb-dialog-fetch")

    def _store_fetched_pack_and_upload(self, seq: int, game: SGDBGame, pack: dict, epoch: int) -> None:
        if self._closed or seq != self._upload_seq:
            return
        gid = int(game.id)
        payload = dict(pack or {})
        if epoch == self._cache_epoch:
            self._pack_cache[gid] = payload
            self._pack_pix_cache[gid] = self._decode_pack(payload)
            if (
                self._selected_game is not None
                and int(self._selected_game.id) == gid
                and self.preview_stack.currentIndex() in (0, 1, 2)
            ):
                self._render_pack(gid, payload)
        self._start_remote_upload(seq, game, payload)

    def _start_remote_upload(self, seq: int, game: SGDBGame, pack: dict) -> None:
        if self._closed or seq != self._upload_seq:
            return
        if not pack:
            self._uploading = False
            self._set_status("SteamGridDB не вернул изображений для выбранной игры — попробуйте другую игру.", WARNING)
            self._update_buttons()
            return
        if not self._connected():
            self._uploading = False
            self._set_status("Нет подключения к Steam Deck — загрузка обложек недоступна.", WARNING)
            self._update_buttons()
            return
        self._set_status(f"Запись обложек на Deck: {game.name}…", TEXT2)
        try:
            self._host.run_remote(
                "sgdb-upload",
                lambda ssh, ops: sgdb_upload_art_pack(ssh, self._appid, pack),
                on_ok=lambda paths, s=seq, g=game, p=pack: self._on_upload_ok(s, g, p, paths),
                on_err=lambda message, s=seq: self._on_upload_error(s, message),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_upload_error(seq, str(exc) or exc.__class__.__name__)

    def _on_upload_ok(self, seq: int, game: SGDBGame, pack: dict, paths: list) -> None:
        if self._closed or seq != self._upload_seq:
            return
        self._uploading = False
        kinds: list[str] = []
        if "landscape" in pack or "portrait" in pack:
            kinds.append("grid")
        for extra in ("hero", "logo", "icon"):
            if extra in pack:
                kinds.append(extra)
        n = len(paths or [])
        text = f"Сохранено файлов: {n} ({', '.join(kinds)}). {SGDB_RESTART_HINT}"
        self._set_status(text, SUCCESS)
        if self._on_uploaded is not None:
            try:
                self._on_uploaded(pack, list(paths or []), game)
            except Exception:  # noqa: BLE001
                pass
        self._update_buttons()

    def _on_upload_error(self, seq: int, message: str) -> None:
        if self._closed or seq != self._upload_seq:
            return
        self._uploading = False
        short = shorten_text(str(message or "неизвестная ошибка").replace("\n", " "), 220)
        self._set_status(f"Не удалось загрузить обложки: {short}", DANGER)
        self._update_buttons()

    # ================================================================== закрытие
    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._search_seq += 1
        self._upload_seq += 1
        self._preview_seq += 1
        self._cache_epoch += 1

    def done(self, result: int) -> None:
        # Esc / крестик / закрытие из exec(): гасим фоновые результаты
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
