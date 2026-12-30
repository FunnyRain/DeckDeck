"""Диалог «Калькулятор автономности Steam Deck».

Оценивает время работы от батареи по модели Deck (LCD 40 Вт·ч / OLED 50 Вт·ч
или своей ёмкости), заряду, TDP и накладным расходам. Расчёт — чистая функция
:func:`steamdeck_manager.core.battery_estimate.estimate_battery_life`.
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from steamdeck_manager.core.battery_estimate import estimate_battery_life

from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, MUTED, SUCCESS, TEXT, TEXT2
from .widgets import Card, ComboBox, IconBadge, make_button, make_label

CONTENT_W = 590
CONTENT_H = 560

MODEL_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Steam Deck LCD — 40 Вт·ч", "lcd"),
    ("Steam Deck OLED — 50 Вт·ч", "oled"),
    ("Своя ёмкость…", "custom"),
)


def _labeled_row(caption: str, widget: QWidget, hint: str = "") -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(8)
    lbl = make_label(caption, 12, 500, TEXT2)
    lbl.setFixedWidth(190)
    row.addWidget(lbl)
    row.addWidget(widget)
    if hint:
        row.addWidget(make_label(hint, 11, 500, MUTED))
    row.addStretch(1)
    return row


class AutonomyDialog(GlassDialog):
    """Калькулятор автономности Steam Deck."""

    def __init__(self, parent: Optional[QWidget] = None, host=None) -> None:
        super().__init__(
            parent,
            accent=SUCCESS,
            margins=12,
            padding=(20, 14, 20, 14),
            blur=22.0,
            offset_y=5.0,
            auto_size=False,
        )
        self.host = host
        self.setWindowTitle("Калькулятор автономности")
        self.set_content_minimum(CONTENT_W - 20, CONTENT_H - 20)
        self.set_content_size(CONTENT_W, CONTENT_H)

        root = self.body
        root.setSpacing(8)

        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("battery", SUCCESS, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Калькулятор автономности", 16, 600, TEXT))
        hcol.addWidget(
            make_label("Сколько часов проживёт Steam Deck: ёмкость батареи, заряд, TDP и накладные расходы", 11, 600, MUTED)
        )
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- параметры
        form_card = Card(padding=(16, 12, 16, 12), radius=16)
        fl = QVBoxLayout()
        fl.setSpacing(8)

        self.combo_model = ComboBox()
        for label, key in MODEL_OPTIONS:
            self.combo_model.addItem(label, key)
        self.combo_model.currentIndexChanged.connect(self._on_model_changed)
        fl.addLayout(_labeled_row("Модель Steam Deck", self.combo_model))

        self.spin_capacity = QSpinBox()
        self.spin_capacity.setRange(10, 200)
        self.spin_capacity.setSingleStep(1)
        self.spin_capacity.setSuffix(" Вт·ч")
        self.spin_capacity.setFixedWidth(130)
        self.spin_capacity.setValue(40)
        self.spin_capacity.setEnabled(False)
        self.spin_capacity.valueChanged.connect(lambda _v: self._recalculate())
        self.capacity_row = _labeled_row("Ёмкость батареи", self.spin_capacity, "только для своей ёмкости")
        fl.addLayout(self.capacity_row)

        self.spin_charge = QSpinBox()
        self.spin_charge.setRange(0, 100)
        self.spin_charge.setSingleStep(5)
        self.spin_charge.setSuffix(" %")
        self.spin_charge.setValue(100)
        self.spin_charge.setFixedWidth(110)
        self.spin_charge.valueChanged.connect(lambda _v: self._recalculate())
        fl.addLayout(_labeled_row("Текущий заряд", self.spin_charge))

        self.spin_tdp = QSpinBox()
        self.spin_tdp.setRange(3, 15)
        self.spin_tdp.setSingleStep(1)
        self.spin_tdp.setSuffix(" Вт")
        self.spin_tdp.setValue(15)
        self.spin_tdp.setFixedWidth(110)
        self.spin_tdp.valueChanged.connect(lambda _v: self._recalculate())
        fl.addLayout(_labeled_row("Лимит TDP", self.spin_tdp, "3–15 Вт (как в Steam Deck)"))

        self.spin_overhead = QSpinBox()
        self.spin_overhead.setRange(3, 20)
        self.spin_overhead.setSingleStep(1)
        self.spin_overhead.setSuffix(" Вт")
        self.spin_overhead.setValue(8)
        self.spin_overhead.setFixedWidth(110)
        self.spin_overhead.valueChanged.connect(lambda _v: self._recalculate())
        fl.addLayout(_labeled_row("Накладные расходы", self.spin_overhead, "экран, Wi-Fi, SSD, вентиляторы"))

        form_card.body.addLayout(fl)
        root.addWidget(form_card)

        # --- результат
        result_card = Card(padding=(16, 12, 16, 12), radius=16, accent=CYAN)
        rl = QVBoxLayout()
        rl.setSpacing(4)
        self.result_label = make_label("—", 30, 700, CYAN)
        rl.addWidget(self.result_label)
        self.result_sub = make_label("", 12, 600, TEXT2)
        rl.addWidget(self.result_sub)
        self.assumptions = make_label("", 11, 500, MUTED, wrap=True)
        self.assumptions.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        rl.addWidget(self.assumptions)
        result_card.body.addLayout(rl)
        root.addWidget(result_card)
        root.addStretch(1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_reset = make_button("Сбросить", "ghost", icon_name="refresh", icon_color=TEXT2, icon_size=13, height=34)
        self.btn_reset.clicked.connect(self.reset_defaults)
        btns.addWidget(self.btn_reset)
        btns.addStretch(1)
        self.btn_close = make_button("Закрыть", "primary", height=34)
        self.btn_close.clicked.connect(self.close)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self._recalculate()

    # ------------------------------------------------------------------ логика
    def reset_defaults(self) -> None:
        self.combo_model.setCurrentIndex(0)
        self.spin_capacity.setValue(40)
        self.spin_charge.setValue(100)
        self.spin_tdp.setValue(15)
        self.spin_overhead.setValue(8)
        self._recalculate()

    def _on_model_changed(self, _index: int) -> None:
        custom = self.combo_model.currentData() == "custom"
        self.spin_capacity.setEnabled(custom)
        if not custom:
            self.spin_capacity.setValue(40 if self.combo_model.currentData() == "lcd" else 50)
        self._recalculate()

    def estimate(self):
        """Выполнить расчёт с текущими значениями формы."""
        model = str(self.combo_model.currentData() or "lcd")
        battery_wh = float(self.spin_capacity.value()) if model == "custom" else None
        return estimate_battery_life(
            battery_wh=battery_wh,
            percent=float(self.spin_charge.value()),
            tdp_watts=float(self.spin_tdp.value()),
            overhead_watts=float(self.spin_overhead.value()),
            model="lcd" if model == "custom" else model,
        )

    def _recalculate(self) -> None:
        try:
            est = self.estimate()
        except Exception as exc:  # noqa: BLE001
            self.result_label.setText("—")
            self.result_sub.setText("")
            self.assumptions.setText(str(exc))
            return
        self.result_label.setText(est.duration_text)
        self.result_sub.setText(
            f"{est.hours_text}  ·  {est.total_watts:.1f} Вт  ·  доступно {est.energy_wh:.1f} Вт·ч"
        )
        self.assumptions.setText(est.assumptions)
