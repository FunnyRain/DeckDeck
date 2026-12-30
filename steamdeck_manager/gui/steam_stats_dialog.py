"""Диалог «Статистика Steam»: наигранное время из ``localconfig.vdf`` на Deck.

Показывает сводку (всего часов, число игр с временем, профиль Steam) и топ
игр по ``Playtime`` с датой последнего запуска. Данные читаются с Deck по
SFTP через ``host.run_remote`` (:func:`core.steam_stats.fetch_steam_stats`);
названия игр подставляются из переданного списка установленных игр
(``games``, необязательно). Достижения Steam Web API требуют ключа и здесь
не загружаются.
"""

from __future__ import annotations

import time
from typing import Iterable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import tr
from steamdeck_manager.core.steam_stats import (
    SteamStats,
    fetch_steam_stats,
    format_hours,
    format_playtime,
)

from .common import format_mtime, shorten_text
from .msgbox import GlassDialog, make_close_button
from .theme import CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET
from .widgets import IconBadge, Tile, make_button, make_label, wrap_scroll

STATS_MARGIN = 12
STATS_SHADOW_BLUR = 22.0
STATS_SHADOW_OFFSET_Y = 5.0
STATS_CONTENT_W = 720
STATS_CONTENT_H = 620
STATS_MIN_W = 620
STATS_MIN_H = 520
CONN_POLL_MS = 400
TOP_GAMES_LIMIT = 20

EMPTY_STATS_TEXT = (
    "Статистика не найдена — запустите Steam и хотя бы одну игру на Deck, затем обновите."
)
NO_PLAYTIME_TEXT = (
    "Наигранное время пока не найдено: в localconfig.vdf нет игр с Playtime > 0."
)


def _short_error(message: object, limit: int = 160) -> str:
    text = str(message or "неизвестная ошибка").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_date(ts) -> str:
    return format_mtime(ts) or "—"


class SteamStatsDialog(GlassDialog):
    """Модальный диалог локальной игровой статистики Steam."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        games: Optional[Iterable[object]] = None,
    ) -> None:
        super().__init__(
            parent,
            accent=VIOLET,
            margins=STATS_MARGIN,
            padding=(20, 14, 20, 14),
            blur=STATS_SHADOW_BLUR,
            offset_y=STATS_SHADOW_OFFSET_Y,
            auto_size=False,
        )
        self._host = host
        self._closed = False
        self._seq = 0
        self._loading = False
        self._stats = SteamStats()
        self._game_rows: list[dict] = []
        self._was_connected = self._connected()
        self._names: dict[str, str] = {}
        self.set_games(games)

        self.setWindowTitle(tr("Статистика Steam"))
        self.set_content_minimum(STATS_MIN_W, STATS_MIN_H)
        self.set_content_size(STATS_CONTENT_W, STATS_CONTENT_H)

        root = self.body
        root.setSpacing(8)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(IconBadge("pie", VIOLET, 36, 19), 0, Qt.AlignmentFlag.AlignVCenter)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        self.title_label = make_label("Статистика Steam", 16, 600, TEXT)
        hcol.addWidget(self.title_label)
        self.subtitle = make_label(
            "Наигранное время из localconfig.vdf на Deck · достижения требуют Steam Web API и не загружаются",
            11,
            500,
            MUTED,
            wrap=True,
        )
        hcol.addWidget(self.subtitle)
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.close)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        # --- обновление и статус
        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_refresh = make_button(
            "Обновить",
            "secondary",
            icon_name="refresh",
            icon_color=CYAN,
            icon_size=13,
            height=30,
        )
        self.btn_refresh.setToolTip("Перечитать статистику из localconfig.vdf на Deck")
        self.btn_refresh.clicked.connect(lambda checked=False: self._load_stats())
        top.addWidget(self.btn_refresh)
        self.status_label = make_label("", 11, 500, TEXT2, wrap=True)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status_label, 1)
        root.addLayout(top)

        # --- сводные плитки
        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        self.total_value = self._add_stat_tile(tiles, "Всего наиграно", "—", CYAN)
        self.games_value = self._add_stat_tile(tiles, "Игр с временем", "—", SUCCESS)
        self.account_value = self._add_stat_tile(tiles, "Профиль Steam", "—", VIOLET)
        root.addLayout(tiles)

        # --- содержимое: заглушка + список топ-игр
        self.placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.placeholder.setContentsMargins(0, 4, 0, 4)
        self.placeholder.setVisible(False)
        root.addWidget(self.placeholder)

        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.games_box = QVBoxLayout(inner)
        self.games_box.setContentsMargins(0, 0, 4, 0)
        self.games_box.setSpacing(6)
        self.games_box.addStretch(1)
        self.scroll = wrap_scroll(inner)
        root.addWidget(self.scroll, 1)

        footer = make_label(
            "Playtime хранится в минутах; дата последнего запуска — из LastPlayed. "
            "Данные локальные и могут отличаться от Steam Cloud.",
            11,
            500,
            MUTED,
            wrap=True,
        )
        root.addWidget(footer)

        self._conn_timer = QTimer(self)
        self._conn_timer.setInterval(CONN_POLL_MS)
        self._conn_timer.timeout.connect(self._on_conn_tick)
        self._conn_timer.start()

        self._update_actions()
        self._load_stats()

    # ------------------------------------------------------------------ построение
    def _add_stat_tile(self, layout: QHBoxLayout, caption: str, value: str, accent: str):
        tile = Tile(
            padding=(12, 9, 12, 9),
            radius=12,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        cap = make_label(caption, 11, 600, MUTED)
        val = make_label(value, 17, 700, accent)
        val.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tile.body.addWidget(cap)
        tile.body.addWidget(val)
        layout.addWidget(tile, 1)
        return val

    def set_games(self, games: Optional[Iterable[object]]) -> None:
        """Запомнить названия установленных игр (``appid`` → ``name``) для подписей."""
        names: dict[str, str] = {}
        for game in games or []:
            appid = str(getattr(game, "appid", "") or "").strip()
            name = str(getattr(game, "name", "") or "").strip()
            if appid and name:
                names[appid] = name
        self._names = names
        if hasattr(self, "games_box") and not self._closed:
            self._render_stats()

    # ------------------------------------------------------------------ утилиты
    def _connected(self) -> bool:
        return bool(getattr(self._host, "connected", False))

    def _set_status(self, text: str, color: str = TEXT2) -> None:
        text = str(text or "")
        self.status_label.setStyleSheet(f"color: {color}; background: transparent;")
        self.status_label.setText(text)
        self.status_label.setToolTip(text)
        self.status_label.setVisible(bool(text))

    def _set_placeholder(self, text: str, color: str = MUTED, visible: Optional[bool] = None) -> None:
        self.placeholder.setStyleSheet(f"color: {color}; background: transparent;")
        self.placeholder.setText(str(text or ""))
        self.placeholder.setToolTip(str(text or ""))
        self.placeholder.setVisible(bool(text) if visible is None else bool(visible))

    def _clear_rows(self) -> None:
        self._game_rows = []
        while self.games_box.count():
            item = self.games_box.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _game_name(self, appid: str) -> str:
        name = self._names.get(str(appid))
        if name:
            return name
        return f"AppID {appid}"

    def _host_call(self, name: str, *args, **kwargs) -> None:
        fn = getattr(self._host, name, None)
        if not callable(fn):
            return
        try:
            fn(*args, **kwargs)
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------------ загрузка
    def _load_stats(self) -> None:
        if self._closed or self._loading:
            return
        if not self._connected():
            self._seq += 1
            self._loading = False
            self._stats = SteamStats()
            self._render_stats()
            self._set_placeholder(
                "Нет подключения к Deck — статистика Steam недоступна.", DANGER
            )
            self._set_status("")
            self._update_actions()
            return
        self._seq += 1
        seq = self._seq
        self._loading = True
        self._set_placeholder("Чтение статистики Steam на Deck…", MUTED)
        self._set_status("")
        self._update_actions()
        try:
            self._host.run_remote(
                "steam-stats",
                lambda ssh, ops: fetch_steam_stats(ssh),
                on_ok=lambda stats, s=seq: self._on_stats(s, stats),
                on_err=lambda msg, s=seq: self._on_stats_err(s, msg),
                auto_reconnect=True,
            )
        except Exception as exc:  # noqa: BLE001
            self._on_stats_err(seq, str(exc) or exc.__class__.__name__)

    def _on_stats(self, seq: int, stats) -> None:
        if self._closed or seq != self._seq:
            return
        self._loading = False
        self._stats = stats if isinstance(stats, SteamStats) else SteamStats()
        self._render_stats()
        self._set_status(f"Обновлено: {time.strftime('%H:%M:%S')}", TEXT2)
        self._update_actions()

    def _on_stats_err(self, seq: int, message: str) -> None:
        if self._closed or seq != self._seq:
            return
        self._loading = False
        self._stats = SteamStats()
        self._render_stats()
        short = _short_error(message)
        self._set_placeholder(
            f"Не удалось получить статистику Steam: {short}", DANGER
        )
        self._set_status("Не удалось прочитать статистику Steam", DANGER)
        self._update_actions()

    def _render_stats(self) -> None:
        stats = self._stats
        has_entries = bool(stats.entries)
        self.total_value.setText(
            format_hours(stats.total_minutes) if has_entries else "—"
        )
        self.games_value.setText(str(stats.games_count) if has_entries else "—")
        self.account_value.setText(stats.account_id or "—")
        self.total_value.setToolTip(
            f"{format_playtime(stats.total_minutes)} · {stats.total_minutes} мин"
            if has_entries
            else ""
        )

        self._clear_rows()
        if not self._loading:
            if not has_entries:
                self._set_placeholder(EMPTY_STATS_TEXT, MUTED)
                self.games_box.addStretch(1)
                return
            top = [e for e in stats.top_games(TOP_GAMES_LIMIT) if e.playtime_minutes > 0]
            if not top:
                self._set_placeholder(NO_PLAYTIME_TEXT, MUTED)
                self.games_box.addStretch(1)
                return
            self._set_placeholder("", MUTED, visible=False)
        else:
            self._set_placeholder("Чтение статистики Steam на Deck…", MUTED)

        top = [e for e in stats.top_games(TOP_GAMES_LIMIT) if e.playtime_minutes > 0]
        for index, entry in enumerate(top, start=1):
            self.games_box.addWidget(self._build_game_row(index, entry))
        self.games_box.addStretch(1)

    def _build_game_row(self, index: int, entry) -> Tile:
        row = Tile(
            padding=(10, 8, 10, 8),
            radius=12,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        h = QHBoxLayout()
        h.setSpacing(10)
        rank = make_label(f"{index}", 12, 700, CYAN)
        rank.setFixedWidth(22)
        rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(rank, 0, Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(1)
        name = self._game_name(entry.appid)
        name_label = make_label(shorten_text(name, 52), 13, 600, TEXT)
        name_label.setToolTip(f"{name} · AppID {entry.appid}")
        col.addWidget(name_label)
        meta = f"AppID {entry.appid} · последний запуск: {_format_date(entry.last_played)}"
        meta_label = make_label(meta, 11, 500, MUTED)
        col.addWidget(meta_label)
        h.addLayout(col, 1)

        hours_label = make_label(format_hours(entry.playtime_minutes), 13, 700, CYAN)
        hours_label.setToolTip(
            f"{format_playtime(entry.playtime_minutes)} ({entry.playtime_minutes} мин)"
        )
        h.addWidget(hours_label, 0, Qt.AlignmentFlag.AlignVCenter)

        row.body.addLayout(h)
        self._game_rows.append(
            {
                "entry": entry,
                "appid": entry.appid,
                "name": name,
                "hours_label": hours_label,
                "name_label": name_label,
            }
        )
        return row

    def _update_actions(self) -> None:
        connected = self._connected()
        self.btn_refresh.setEnabled(connected and not self._loading)
        self.btn_refresh.setText("Загрузка…" if self._loading else "Обновить")

    # ------------------------------------------------------------------ подключение / закрытие
    def _on_conn_tick(self) -> None:
        if self._closed:
            return
        connected = self._connected()
        if connected == self._was_connected:
            return
        self._was_connected = connected
        if not connected:
            self._seq += 1
            self._loading = False
            self._stats = SteamStats()
            self._render_stats()
            self._set_placeholder(
                "Соединение с Deck потеряно — переподключитесь и обновите статистику.",
                DANGER,
            )
            self._set_status("Соединение с Deck потеряно", DANGER)
        else:
            self._set_status("Соединение с Deck восстановлено", TEXT2)
            self._load_stats()
        self._update_actions()

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
