"""Диалог «Настройки интерфейса» DeckDeck.

Позволяет выбрать масштаб интерфейса (80–150 %), размер шрифта (85–130 %),
компактный режим, анимации и тему «Высокая контрастность», тут же показывает
предпросмотр. Диалог сам не меняет стиль приложения: после ``exec()``
вызывающий код берёт ``dialog.prefs`` (или ``dialog.current_prefs()``) и
применяет их через :func:`steamdeck_manager.core.ui_prefs.apply_to_application`.

Если передан ``persist=True`` и хранилище ``settings``, принятые настройки
сразу сохраняются в SettingsStore (ключ ``ui_prefs``).
"""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from ..core.settings import SettingsStore
from ..core.ui_prefs import (
    FONT_SCALE_MAX,
    FONT_SCALE_MIN,
    SCALE_MAX,
    SCALE_MIN,
    THEME_TITLES,
    UiPrefs,
    load_ui_prefs,
    save_ui_prefs,
    scaled_font,
    validate_prefs,
)
from ..i18n import tr
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, MUTED, TEXT, TEXT2, font
from .widgets import CheckBox, IconBadge, Tile, make_button, make_label, wrap_scroll

PREFS_MARGIN = 12
PREFS_SHADOW_BLUR = 22.0
PREFS_SHADOW_OFFSET_Y = 5.0
PREFS_CONTENT_W = 640
PREFS_CONTENT_H = 640
PREFS_MIN_W = 560
PREFS_MIN_H = 540

_SLIDER_QSS = """
QSlider { min-height: 22px; }
QSlider::groove:horizontal {
    height: 6px;
    background: rgba(255,255,255,22);
    border-radius: 3px;
}
QSlider::sub-page:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #3B82F6, stop:1 #22D3EE);
    border-radius: 3px;
}
QSlider::handle:horizontal {
    width: 16px;
    height: 16px;
    margin: -6px 0;
    border-radius: 8px;
    background: #E8EEF9;
    border: 2px solid #22D3EE;
}
QSlider::handle:horizontal:hover { background: #FFFFFF; border-color: #67E8F9; }
QSlider::handle:horizontal:pressed { background: #BAE6FD; }
QSlider::handle:horizontal:focus { border: 2px solid #FDE047; }
QSlider::handle:horizontal:disabled { background: #64748B; border-color: #475569; }
"""


def _scale_text(percent: int) -> str:
    return f"{int(percent)} %"


def _font_scale_text(percent: int) -> str:
    return f"{int(percent)} %"


class PreferencesDialog(GlassDialog):
    """Модальный диалог настроек интерфейса с живым предпросмотром."""

    #: Испускается при нажатии «Сохранить» с нормализованным :class:`UiPrefs`.
    prefs_saved = Signal(object)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        prefs: Optional[Any] = None,
        *,
        settings: Optional[Any] = None,
        persist: bool = False,
    ) -> None:
        super().__init__(
            parent,
            accent=CYAN,
            margins=PREFS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=PREFS_SHADOW_BLUR,
            offset_y=PREFS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._settings = settings if settings is not None else SettingsStore()
        self._persist = bool(persist)
        self._accepted = False
        self._initial = self._load_initial(prefs)
        self.prefs: UiPrefs = UiPrefs(**self._initial.to_dict())
        self._preview_title_font = font(15, 600)
        self._preview_text_font = font(12, 500)
        self._preview_note_font = font(11, 500)

        self.setWindowTitle(tr("Настройки интерфейса"))
        self.set_content_minimum(PREFS_MIN_W, PREFS_MIN_H)
        self.set_content_size(PREFS_CONTENT_W, PREFS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка ---------------------------------------------------------
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("settings", CYAN, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Настройки интерфейса", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle_label = make_label(
            "Масштаб, шрифт, компактный режим и контрастность — с предпросмотром",
            11,
            500,
            MUTED,
        )
        self.subtitle_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        hcol.addWidget(self.subtitle_label)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- прокручиваемое содержимое ------------------------------------
        content = QWidget()
        content.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 4, 0)
        col.setSpacing(8)

        # ===== Масштаб и шрифт =====
        size_tile = Tile(padding=(14, 10, 14, 10), radius=12)
        size_tile.body.setSpacing(4)

        scale_head = QHBoxLayout()
        scale_head.setSpacing(8)
        scale_head.addWidget(make_label("Масштаб интерфейса", 13, 600, TEXT))
        scale_head.addStretch(1)
        self.scale_value_label = make_label(_scale_text(self._initial.scale), 12, 600, CYAN)
        scale_head.addWidget(self.scale_value_label)
        size_tile.body.addLayout(scale_head)

        self.scale_slider = QSlider(Qt.Orientation.Horizontal)
        self.scale_slider.setRange(SCALE_MIN, SCALE_MAX)
        self.scale_slider.setSingleStep(5)
        self.scale_slider.setPageStep(10)
        self.scale_slider.setTickInterval(10)
        self.scale_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.scale_slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.scale_slider.setStyleSheet(_SLIDER_QSS)
        self.scale_slider.setToolTip(
            tr("Масштаб элементов интерфейса: {0}–{1} %").format(SCALE_MIN, SCALE_MAX)
        )
        size_tile.body.addWidget(self.scale_slider)
        scale_hints = QHBoxLayout()
        scale_hints.setContentsMargins(0, 0, 0, 0)
        scale_hints.addWidget(make_label(f"{SCALE_MIN} %", 10, 500, MUTED))
        scale_hints.addStretch(1)
        scale_hints.addWidget(make_label(f"{SCALE_MAX} %", 10, 500, MUTED))
        size_tile.body.addLayout(scale_hints)

        font_head = QHBoxLayout()
        font_head.setSpacing(8)
        font_head.addWidget(make_label("Размер шрифта", 13, 600, TEXT))
        font_head.addStretch(1)
        self.font_value_label = make_label(
            _font_scale_text(int(round(self._initial.font_scale * 100))), 12, 600, CYAN
        )
        font_head.addWidget(self.font_value_label)
        size_tile.body.addLayout(font_head)

        self.font_slider = QSlider(Qt.Orientation.Horizontal)
        self.font_slider.setRange(int(round(FONT_SCALE_MIN * 100)), int(round(FONT_SCALE_MAX * 100)))
        self.font_slider.setSingleStep(1)
        self.font_slider.setPageStep(5)
        self.font_slider.setTickInterval(5)
        self.font_slider.setTickPosition(QSlider.TickPosition.TicksBelow)
        self.font_slider.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.font_slider.setStyleSheet(_SLIDER_QSS)
        self.font_slider.setToolTip(
            tr("Размер текста интерфейса: {0}–{1} %").format(
                int(round(FONT_SCALE_MIN * 100)), int(round(FONT_SCALE_MAX * 100))
            )
        )
        size_tile.body.addWidget(self.font_slider)
        font_hints = QHBoxLayout()
        font_hints.setContentsMargins(0, 0, 0, 0)
        font_hints.addWidget(make_label(f"{int(round(FONT_SCALE_MIN * 100))} %", 10, 500, MUTED))
        font_hints.addStretch(1)
        font_hints.addWidget(make_label(f"{int(round(FONT_SCALE_MAX * 100))} %", 10, 500, MUTED))
        size_tile.body.addLayout(font_hints)
        col.addWidget(size_tile)

        # ===== Оформление =====
        look_tile = Tile(padding=(14, 10, 14, 10), radius=12)
        look_tile.body.setSpacing(4)
        look_tile.body.addWidget(make_label("Оформление", 13, 600, TEXT))

        self.chk_compact = CheckBox("Компактный режим")
        self.chk_compact.setToolTip(
            tr("Уменьшенные отступы кнопок, полей и строк списков — больше информации на экране")
        )
        look_tile.body.addWidget(self.chk_compact)
        self.chk_animations = CheckBox("Показывать анимации")
        self.chk_animations.setToolTip(
            tr("Плавные переключения и анимации элементов интерфейса")
        )
        look_tile.body.addWidget(self.chk_animations)
        self.chk_contrast = CheckBox("Высокая контрастность")
        self.chk_contrast.setToolTip(
            tr("Яркие рамки, фокус и текст для слабого освещения или проблем со зрением")
        )
        look_tile.body.addWidget(self.chk_contrast)
        col.addWidget(look_tile)

        # ===== Предпросмотр =====
        self.preview_tile = Tile(padding=(16, 12, 16, 12), radius=12)
        self.preview_tile.body.setSpacing(6)
        self.preview_caption = make_label("ПРЕДПРОСМОТР", 10, 700, MUTED, spacing=1.0)
        self.preview_tile.body.addWidget(self.preview_caption)
        self.preview_title = make_label("Заголовок раздела", 15, 600, TEXT)
        self.preview_tile.body.addWidget(self.preview_title)
        self.preview_text = make_label(
            "Так будет выглядеть текст интерфейса DeckDeck: подписи, подсказки и кнопки.",
            12,
            500,
            TEXT2,
            wrap=True,
        )
        self.preview_text.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.preview_tile.body.addWidget(self.preview_text)
        preview_row = QHBoxLayout()
        preview_row.setSpacing(8)
        self.preview_button = make_button("Пример кнопки", "primary", height=32)
        self.preview_button.setAutoDefault(False)
        self.preview_button.setDefault(False)
        self.preview_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        preview_row.addWidget(self.preview_button)
        self.preview_note = make_label("Обычный текст подсказки", 11, 500, MUTED)
        preview_row.addWidget(self.preview_note, 1)
        self.preview_tile.body.addLayout(preview_row)
        col.addWidget(self.preview_tile)

        self.theme_hint = make_label("", 11, 500, MUTED, wrap=True)
        col.addWidget(self.theme_hint)
        col.addStretch(1)

        scroll = wrap_scroll(content)
        root.addWidget(scroll, 1)

        # --- кнопки --------------------------------------------------------
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_reset = make_button(
            "Сбросить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=38
        )
        self.btn_reset.setToolTip(tr("Вернуть стандартные значения настроек интерфейса"))
        self.btn_reset.clicked.connect(self._on_reset)
        btns.addWidget(self.btn_reset)
        btns.addStretch(1)
        self.btn_cancel = make_button("Отмена", "ghost", height=38)
        self.btn_cancel.setMinimumWidth(108)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.setDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_cancel)
        self.btn_save = make_button(
            "Сохранить", "primary", icon_name="save", icon_size=15, height=38
        )
        self.btn_save.setMinimumWidth(148)
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(True)
        self.btn_save.clicked.connect(self.accept)
        btns.addWidget(self.btn_save)
        root.addLayout(btns)

        # --- начальные значения и сигналы ---------------------------------
        self._apply_controls(self._initial)
        self.scale_slider.valueChanged.connect(self._on_controls_changed)
        self.font_slider.valueChanged.connect(self._on_controls_changed)
        self.chk_compact.toggled.connect(self._on_controls_changed)
        self.chk_animations.toggled.connect(self._on_controls_changed)
        self.chk_contrast.toggled.connect(self._on_controls_changed)

    # ------------------------------------------------------------------ данные
    def _load_initial(self, prefs: Optional[Any]) -> UiPrefs:
        if prefs is not None:
            return validate_prefs(prefs)
        try:
            return load_ui_prefs(self._settings)
        except Exception:  # noqa: BLE001
            return UiPrefs()

    def current_prefs(self) -> UiPrefs:
        """Настройки, соответствующие текущему положению элементов управления."""
        return validate_prefs(
            UiPrefs(
                scale=int(self.scale_slider.value()),
                font_scale=round(float(self.font_slider.value()) / 100.0, 2),
                compact_mode=bool(self.chk_compact.isChecked()),
                show_animations=bool(self.chk_animations.isChecked()),
                theme="high_contrast" if self.chk_contrast.isChecked() else "dark_neon",
            )
        )

    def _apply_controls(self, prefs: UiPrefs) -> None:
        """Выставить элементы управления по настройкам (без сигналов)."""
        widgets = (
            self.scale_slider,
            self.font_slider,
            self.chk_compact,
            self.chk_animations,
            self.chk_contrast,
        )
        for widget in widgets:
            widget.blockSignals(True)
        try:
            self.scale_slider.setValue(int(prefs.scale))
            self.font_slider.setValue(int(round(prefs.font_scale * 100)))
            self.chk_compact.setChecked(bool(prefs.compact_mode))
            self.chk_animations.setChecked(bool(prefs.show_animations))
            self.chk_contrast.setChecked(prefs.theme == "high_contrast")
        finally:
            for widget in widgets:
                widget.blockSignals(False)
        self._on_controls_changed()

    def set_prefs(self, prefs: Any) -> None:
        """Установить настройки в элементы управления (например, при сбросе)."""
        self._apply_controls(validate_prefs(prefs))

    # ------------------------------------------------------------------ события
    def _on_reset(self) -> None:
        self.set_prefs(UiPrefs())

    def _on_controls_changed(self, *_args) -> None:
        prefs = self.current_prefs()
        self.scale_value_label.setText(_scale_text(prefs.scale))
        self.font_value_label.setText(_font_scale_text(int(round(prefs.font_scale * 100))))
        self._apply_preview(prefs)

    def _apply_preview(self, prefs: UiPrefs) -> None:
        """Обновить карточку предпросмотра под текущие настройки."""
        # Шрифты предпросмотра масштабируются так же, как в приложении.
        self.preview_title.setFont(scaled_font(self._preview_title_font, prefs.font_scale))
        self.preview_text.setFont(scaled_font(self._preview_text_font, prefs.font_scale))
        self.preview_note.setFont(scaled_font(self._preview_note_font, prefs.font_scale))

        # Компактный режим: меньше внутренние отступы и высота кнопки.
        if prefs.compact_mode:
            margins = (10, 7, 10, 7)
            button_h = 26
        else:
            margins = (16, 12, 16, 12)
            button_h = 32
        self.preview_tile.body.setContentsMargins(*margins)
        self.preview_button.setFixedHeight(button_h)

        # Высокая контрастность: тёмный фон и яркая рамка предпросмотра.
        if prefs.theme == "high_contrast":
            self.preview_tile._bg = QColor("#04070D")
            self.preview_tile._border = QColor("#93C5FD")
            title_color = "#FFFFFF"
            text_color = "#F1F5F9"
            note_color = "#E2E8F0"
        else:
            self.preview_tile._bg = QColor(255, 255, 255, 9)
            self.preview_tile._border = QColor(255, 255, 255, 16)
            title_color = TEXT
            text_color = TEXT2
            note_color = MUTED
        self.preview_title.setStyleSheet(f"color: {title_color}; background: transparent;")
        self.preview_text.setStyleSheet(f"color: {text_color}; background: transparent;")
        self.preview_note.setStyleSheet(f"color: {note_color}; background: transparent;")
        self.preview_tile.update()

        theme_title = THEME_TITLES.get(prefs.theme, prefs.theme)
        self.theme_hint.setText(
            tr("Тема: {0} · масштаб {1} % · шрифт {2} %").format(
                tr(theme_title), prefs.scale, int(round(prefs.font_scale * 100))
            )
        )

    # ------------------------------------------------------------------ принятие
    def is_accepted(self) -> bool:
        """True, если диалог закрыт кнопкой «Сохранить» (``accepted`` — сигнал QDialog)."""
        return bool(self._accepted)

    def _commit_accept(self) -> None:
        """Зафиксировать текущие настройки как результат диалога (один раз)."""
        if self._accepted:
            return
        self.prefs = self.current_prefs()
        if self._persist and self._settings is not None:
            save_ui_prefs(self._settings, self.prefs)
        self._accepted = True
        self.prefs_saved.emit(UiPrefs(**self.prefs.to_dict()))

    def accept(self) -> None:
        self._commit_accept()
        super().accept()

    def reject(self) -> None:
        self._accepted = False
        self.prefs = UiPrefs(**self._initial.to_dict())
        super().reject()

    def done(self, result: int) -> None:
        if int(result) == int(QDialog.DialogCode.Accepted):
            self._commit_accept()
        else:
            self._accepted = False
            self.prefs = UiPrefs(**self._initial.to_dict())
        super().done(result)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.reject()
            event.accept()
            return
        super().keyPressEvent(event)


__all__ = ["PreferencesDialog", "PREFS_CONTENT_W", "PREFS_CONTENT_H", "PREFS_MIN_W", "PREFS_MIN_H"]
