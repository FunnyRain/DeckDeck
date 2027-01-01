"""Статистика Steam: панель и диалог (наигранное время из ``localconfig.vdf`` на Deck).

Показывает сводку (всего часов, число игр с временем, профиль Steam с ником,
логином и SteamID64), топ игр по ``Playtime`` с названиями, датой последнего
запуска и облачной синхронизацией. Данные читаются с Deck по SFTP через
``host.run_remote`` (:func:`core.steam_stats.fetch_steam_stats`); названия игр
берутся из переданного списка установленных игр, кэша и Steam Store API
(:mod:`core.steam_app_names`).

``SteamStatsPanel`` — встраиваемая панель (используется во вкладке «Статистика»
страницы «Игры»), ``SteamStatsDialog`` — модальное окно для хаба «Инструменты».
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QProgressBar, QSizePolicy, QVBoxLayout, QWidget

from ..i18n import tr
from steamdeck_manager.core.steam_app_names import resolve_app_names
from steamdeck_manager.core.steam_stats import (
    SteamStats,
    fetch_steam_stats,
    format_hours,
    format_playtime,
)

from .common import format_mtime, shorten_text
from .msgbox import GlassDialog, make_close_button
from .theme import BLUE, CYAN, DANGER, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, font
from .widgets import IconBadge, StatusChip, Tile, make_button, make_label, wrap_scroll

STATS_MARGIN = 12
STATS_SHADOW_BLUR = 22.0
STATS_SHADOW_OFFSET_Y = 5.0
STATS_CONTENT_W = 760
STATS_CONTENT_H = 640
STATS_MIN_W = 640
STATS_MIN_H = 520
CONN_POLL_MS = 400
TOP_GAMES_LIMIT = 50

EMPTY_STATS_TEXT = (
    "Статистика не найдена — запустите Steam и хотя бы одну игру на Deck, затем обновите."
)
NO_PLAYTIME_TEXT = (
    "Наигранное время пока не найдено: в localconfig.vdf нет игр с Playtime > 0."
)
NAMES_SOURCE_NOTE = (
    "Playtime хранится в минутах; дата последнего запуска — из LastPlayed, "
    "облако — из CloudLastSyncTime. Названия игр подгружаются из Steam Store и кэшируются. "
    "Данные локальные и могут отличаться от Steam Cloud."
)


def _short_error(message: object, limit: int = 160) -> str:
    text = str(message or "неизвестная ошибка").replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _format_date(ts) -> str:
    return format_mtime(ts) or "—"


class SteamStatsPanel(QWidget):
    """Встраиваемая панель статистики Steam (без оконной рамки)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        games: Optional[Iterable[object]] = None,
        names_resolver: Optional[Callable[[list[str]], dict]] = None,
        names_cache_path: Optional[str] = None,
        on_open_accounts: Optional[Callable[[], None]] = None,
    ) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self._host = host
        self._closed = False
        self._seq = 0
        self._loading = False
        self._stats = SteamStats()
        self._game_rows: list[dict] = []
        self._was_connected = self._connected()
        self._names: dict[str, str] = {}
        self._names_resolver = names_resolver
        self._names_cache_path = names_cache_path
        self._names_request_key: Optional[tuple] = None
        self._names_done_key: Optional[tuple] = None
        self._names_loading = False
        self._on_open_accounts = on_open_accounts
        self._copy_steamid_value = ""
        self.set_games(games)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # --- обновление и статус (шапка вкладки)
        top = QHBoxLayout()
        top.setSpacing(8)
        self.btn_refresh = make_button(
            "Обновить", "secondary", icon_name="refresh", icon_color=CYAN, icon_size=13, height=32,
            tooltip="Перечитать статистику из localconfig.vdf на Deck",
        )
        self.btn_refresh.clicked.connect(lambda checked=False: self._load_stats())
        top.addWidget(self.btn_refresh)
        self.status_label = make_label("", 11, 500, TEXT2)
        self.status_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        top.addWidget(self.status_label, 1)
        self.btn_info = make_button(
            "", "ghost", icon_name="info", icon_color=MUTED, icon_size=15, size=28,
            tooltip=NAMES_SOURCE_NOTE,
        )
        self.btn_info.setAccessibleName("Откуда данные")
        top.addWidget(self.btn_info, 0, Qt.AlignmentFlag.AlignVCenter)
        self.btn_accounts = make_button(
            "Профили Steam…", "secondary", icon_name="user", icon_color=VIOLET, icon_size=14, height=32,
            tooltip="Профили Steam на Deck: активный аккаунт, автологин и безопасное переключение",
        )
        self.btn_accounts.clicked.connect(self._open_accounts)
        top.addWidget(self.btn_accounts, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(top)

        # --- профиль Steam + две метрики
        profile_row = QHBoxLayout()
        profile_row.setSpacing(8)
        self.profile_card = Tile(
            padding=(12, 9, 12, 9), radius=12,
            bg=QColor(255, 255, 255, 9), border=QColor(255, 255, 255, 16),
        )
        self.profile_card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.profile_card.setToolTip(NAMES_SOURCE_NOTE)
        pr = QHBoxLayout()
        pr.setSpacing(10)
        self.avatar_label = QLabel("ST")
        self.avatar_label.setFixedSize(44, 44)
        self.avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.avatar_label.setFont(font(15, 700))
        self.avatar_label.setStyleSheet(
            f"background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 {BLUE}, stop:1 {VIOLET});"
            f" color: #FFFFFF; border-radius: 22px; border: 1px solid rgba(255,255,255,40);"
        )
        pr.addWidget(self.avatar_label, 0, Qt.AlignmentFlag.AlignVCenter)
        pcol = QVBoxLayout()
        pcol.setSpacing(1)
        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        self.account_value = make_label("—", 15, 700, TEXT)
        self.account_value.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        name_row.addWidget(self.account_value, 1)
        self.active_chip = StatusChip("активный", dot=True, color=SUCCESS, font_size=11, pad_h=8, pad_v=3)
        self.active_chip.setVisible(False)
        name_row.addWidget(self.active_chip, 0, Qt.AlignmentFlag.AlignVCenter)
        pcol.addLayout(name_row)
        self.account_login = make_label("", 11, 500, TEXT2)
        self.account_login.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        pcol.addWidget(self.account_login)
        steam_row = QHBoxLayout()
        steam_row.setSpacing(6)
        self.account_steamid = make_label("SteamID64: —", 11, 600, TEXT2, mono=True)
        self.account_steamid.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        steam_row.addWidget(self.account_steamid, 1)
        self.btn_copy_steamid = make_button(
            "Копировать", "ghost", icon_name="copy", icon_color=MUTED, icon_size=12, height=24,
            tooltip="Скопировать SteamID64 в буфер обмена",
        )
        self.btn_copy_steamid.setStyleSheet("padding-left: 5px; padding-right: 5px;")
        self.btn_copy_steamid.clicked.connect(self._copy_steamid)
        steam_row.addWidget(self.btn_copy_steamid, 0, Qt.AlignmentFlag.AlignVCenter)
        pcol.addLayout(steam_row)
        pr.addLayout(pcol, 1)
        self.profile_card.body.addLayout(pr)
        profile_row.addWidget(self.profile_card, 2)

        tiles = QHBoxLayout()
        tiles.setSpacing(8)
        self.total_value = self._add_stat_tile(tiles, "Всего наиграно", "—", CYAN)
        self.games_value = self._add_stat_tile(tiles, "Игр с временем", "—", SUCCESS)
        # Оборачиваем две метрики, чтобы стояли справа от карточки профиля
        tiles_host = QWidget()
        tiles_host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        tiles_host.setLayout(tiles)
        tiles_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        profile_row.addWidget(tiles_host, 3)
        layout.addLayout(profile_row)

        # --- содержимое: заглушка + список игр
        self.placeholder = make_label("", 12, 500, MUTED, wrap=True)
        self.placeholder.setContentsMargins(0, 4, 0, 4)
        self.placeholder.setVisible(False)
        layout.addWidget(self.placeholder)

        inner = QWidget()
        inner.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.games_box = QVBoxLayout(inner)
        self.games_box.setContentsMargins(0, 0, 4, 0)
        self.games_box.setSpacing(6)
        self.games_box.addStretch(1)
        self.scroll = wrap_scroll(inner)
        layout.addWidget(self.scroll, 1)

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
        if names == self._names:
            return
        self._names = names
        if hasattr(self, "games_box") and not self._closed:
            self._render_stats()
            self._resolve_missing_names()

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

    # ------------------------------------------------------------------ названия игр
    def _wanted_appids(self) -> list[str]:
        if not self._stats or not self._stats.entries:
            return []
        return [
            str(e.appid)
            for e in self._stats.top_games(TOP_GAMES_LIMIT)
            if int(e.playtime_minutes or 0) > 0
        ]

    def _merge_names(self, resolved: Optional[dict]) -> bool:
        if not isinstance(resolved, dict) or not resolved:
            return False
        changed = False
        for key, value in resolved.items():
            aid = str(key or "").strip()
            name = str(value or "").strip()
            if aid and name and self._names.get(aid) != name:
                self._names[aid] = name
                changed = True
        return changed

    def _resolve_missing_names(self) -> None:
        """Подставить названия из кэша/справочника, затем догрузить из сети в фоне."""
        wanted = self._wanted_appids()
        if not wanted or self._closed:
            return
        # 1) быстрое разрешение без сети: встроенный справочник, кэш, установленные игры
        try:
            quick = resolve_app_names(
                wanted,
                names=self._names,
                cache_path=self._names_cache_path,
                allow_network=False,
            )
        except Exception:  # noqa: BLE001
            quick = {}
        if self._merge_names(quick):
            self._render_stats()
        missing = [aid for aid in wanted if not self._names.get(aid)]
        wanted_key = tuple(wanted)
        if not missing:
            self._names_done_key = wanted_key
            return
        if self._names_loading or self._names_done_key == wanted_key:
            return
        if self._names_request_key == wanted_key:
            return
        spawn = getattr(self._host, "spawn", None)
        ui_post = getattr(self._host, "ui_post", None)
        resolver = self._names_resolver
        if resolver is None and not (callable(spawn) and callable(ui_post)):
            # Без фонового механизма (например, в тестах) сеть не трогаем.
            return
        self._names_request_key = wanted_key
        self._names_loading = True
        seq = self._seq
        cache_path = self._names_cache_path
        base_names = dict(self._names)
        missing_ids = list(missing)

        def work() -> None:
            try:
                if callable(resolver):
                    result = resolver(list(missing_ids)) or {}
                else:
                    result = resolve_app_names(
                        list(wanted_key),
                        names=base_names,
                        cache_path=cache_path,
                        allow_network=True,
                    )
            except Exception:  # noqa: BLE001
                result = {}

            def apply() -> None:
                self._names_loading = False
                if self._closed or seq != self._seq:
                    return
                self._names_done_key = wanted_key
                self._names_request_key = None
                if self._merge_names(result):
                    self._render_stats()

            try:
                if callable(ui_post):
                    ui_post(apply)
                else:
                    apply()
            except Exception:  # noqa: BLE001
                self._names_loading = False

        if callable(spawn):
            try:
                spawn(work, "steam-app-names")
                return
            except Exception:  # noqa: BLE001
                pass
        self._names_loading = False

    # ------------------------------------------------------------------ загрузка
    def refresh(self) -> None:
        """Публичное обновление статистики (используется вкладкой «Статистика»)."""
        self._load_stats()

    def _load_stats(self) -> None:
        if self._closed or self._loading:
            return
        self._names_request_key = None
        self._names_done_key = None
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
        self._names_request_key = None
        self._names_done_key = None
        self._render_stats()
        self._set_status(f"Обновлено: {time.strftime('%H:%M:%S')}", TEXT2)
        self._update_actions()
        self._resolve_missing_names()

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

    @staticmethod
    def _initials(name: str) -> str:
        parts = [p for p in str(name or "").split() if p]
        if not parts:
            return "ST"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][:1] + parts[1][:1]).upper()

    def _render_account(self, has_entries: bool) -> None:
        stats = self._stats
        display = stats.profile_name() if has_entries or stats.profile_name() else "—"
        self.account_value.setText(display or "—")
        self.avatar_label.setText(self._initials(display if display != "—" else ""))
        login = f"@{stats.account_name}" if stats.account_name else "Логин не указан"
        acct = f"AccountID {stats.account_id}" if stats.account_id else ""
        self.account_login.setText("  ·  ".join(p for p in (login, acct) if p))
        sid = str(stats.steamid64 or "").strip()
        self._copy_steamid_value = sid
        self.account_steamid.setText(f"SteamID64: {sid or '—'}")
        self.account_steamid.setToolTip(f"SteamID64: {sid}" if sid else "")
        self.btn_copy_steamid.setEnabled(bool(sid))
        has_profile = bool(stats.persona_name or stats.account_name or stats.steamid64 or stats.account_id)
        self.active_chip.setVisible(has_profile)
        details = []
        if stats.persona_name:
            details.append(f"Персона: {stats.persona_name}")
        if stats.account_name:
            details.append(f"Логин: {stats.account_name}")
        if stats.steamid64:
            details.append(f"SteamID64: {stats.steamid64}")
        if stats.account_id:
            details.append(f"AccountID: {stats.account_id}")
        self.profile_card.setToolTip("  ·  ".join(details) + ("\n\n" + NAMES_SOURCE_NOTE if details else NAMES_SOURCE_NOTE))

    def _copy_steamid(self) -> None:
        if not self._copy_steamid_value:
            return
        try:
            cb = QApplication.clipboard()
            if cb is not None:
                cb.setText(self._copy_steamid_value)
            self.btn_copy_steamid.setText("Скопировано")
            QTimer.singleShot(1600, lambda: self.btn_copy_steamid.setText("Копировать") if not self._closed else None)
            set_status = getattr(self._host, "set_status", None)
            if callable(set_status):
                set_status("SteamID64 скопирован в буфер обмена", "ok")
        except Exception:
            pass

    def _open_accounts(self) -> None:
        if callable(self._on_open_accounts):
            try:
                self._on_open_accounts()
                return
            except Exception:
                pass
        try:
            from .steam_accounts_dialog import SteamAccountsDialog

            SteamAccountsDialog(self, self._host).exec()
            self.refresh()
        except Exception:
            pass

    def _render_stats(self) -> None:
        stats = self._stats
        has_entries = bool(stats.entries)
        self.total_value.setText(
            format_hours(stats.total_minutes) if has_entries else "—"
        )
        self.games_value.setText(str(stats.games_count) if has_entries else "—")
        self._render_account(has_entries)
        self.total_value.setToolTip(
            f"{format_playtime(stats.total_minutes)} · {stats.total_minutes} мин"
            if has_entries
            else ""
        )
        self.games_value.setToolTip(
            f"Игр с наигранным временем или датой запуска: {stats.games_count}"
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
        max_minutes = max((int(e.playtime_minutes or 0) for e in top), default=0) or 1
        for index, entry in enumerate(top, start=1):
            self.games_box.addWidget(self._build_game_row(index, entry, max_minutes))
        self.games_box.addStretch(1)

    def _build_game_row(self, index: int, entry, max_minutes: int = 0) -> Tile:
        row = Tile(
            padding=(10, 7, 10, 7),
            radius=12,
            bg=QColor(255, 255, 255, 9),
            border=QColor(255, 255, 255, 16),
        )
        outer = QVBoxLayout()
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(5)
        h = QHBoxLayout()
        h.setSpacing(10)
        rank = make_label(f"{index}", 12, 700, CYAN)
        rank.setFixedWidth(22)
        rank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        h.addWidget(rank, 0, Qt.AlignmentFlag.AlignVCenter)

        col = QVBoxLayout()
        col.setSpacing(1)
        name = self._game_name(entry.appid)
        name_label = make_label(shorten_text(name, 64), 13, 600, TEXT)
        name_label.setToolTip(f"{name} · AppID {entry.appid}")
        name_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        col.addWidget(name_label)
        meta = f"AppID {entry.appid} · Запуск: {_format_date(entry.last_played)}"
        cloud_sync = int(getattr(entry, "cloud_last_sync", 0) or 0)
        if cloud_sync > 0:
            meta += f" · Облако: {_format_date(cloud_sync)}"
        meta_label = make_label(meta, 11, 500, MUTED)
        meta_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        meta_label.setToolTip(meta)
        col.addWidget(meta_label)
        h.addLayout(col, 1)

        hours_label = make_label(format_hours(entry.playtime_minutes), 13, 700, CYAN)
        hours_label.setToolTip(
            f"{format_playtime(entry.playtime_minutes)} ({entry.playtime_minutes} мин)"
        )
        h.addWidget(hours_label, 0, Qt.AlignmentFlag.AlignVCenter)
        outer.addLayout(h)

        bar = QProgressBar()
        bar.setObjectName("ThinBar")
        bar.setTextVisible(False)
        bar.setFixedHeight(3)
        bar.setRange(0, 1000)
        try:
            ratio = float(entry.playtime_minutes or 0) / float(max_minutes or 1)
        except Exception:
            ratio = 0.0
        bar.setValue(max(0, min(1000, int(round(ratio * 1000)))))
        bar.setToolTip(f"Доля от самой наигранной игры: {ratio * 100:.0f}%")
        outer.addWidget(bar)
        row.body.addLayout(outer)
        self._game_rows.append(
            {
                "entry": entry,
                "appid": entry.appid,
                "name": name,
                "hours_label": hours_label,
                "name_label": name_label,
                "meta_label": meta_label,
                "bar": bar,
            }
        )
        return row

    def _update_actions(self) -> None:
        connected = self._connected()
        self.btn_refresh.setEnabled(connected and not self._loading)
        self.btn_refresh.setText("Загрузка…" if self._loading else "Обновить")
        self.btn_accounts.setEnabled(connected)
        if hasattr(self, "btn_copy_steamid"):
            self.btn_copy_steamid.setEnabled(bool(self._copy_steamid_value))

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

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._closed and not self._conn_timer.isActive():
            self._conn_timer.start()

    def hideEvent(self, event) -> None:
        if self._conn_timer.isActive():
            self._conn_timer.stop()
        super().hideEvent(event)

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._seq += 1
        try:
            self._conn_timer.stop()
        except Exception:  # noqa: BLE001
            pass


class SteamStatsDialog(GlassDialog):
    """Модальный диалог локальной игровой статистики Steam (обёртка над панелью)."""

    def __init__(
        self,
        parent: Optional[QWidget],
        host,
        games: Optional[Iterable[object]] = None,
        names_resolver: Optional[Callable[[list[str]], dict]] = None,
        names_cache_path: Optional[str] = None,
        on_open_accounts: Optional[Callable[[], None]] = None,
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
            "Наигранное время из localconfig.vdf на Deck · профиль Steam и названия игр подгружаются автоматически",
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

        self.panel = SteamStatsPanel(
            self.card,
            host,
            games=games,
            names_resolver=names_resolver,
            names_cache_path=names_cache_path,
            on_open_accounts=on_open_accounts,
        )
        root.addWidget(self.panel, 1)

    def __getattr__(self, name: str):
        panel = self.__dict__.get("panel")
        if panel is not None and hasattr(panel, name):
            return getattr(panel, name)
        raise AttributeError(name)

    def _shutdown(self) -> None:
        panel = self.__dict__.get("panel")
        if panel is not None:
            panel._shutdown()

    def done(self, result: int) -> None:
        self._shutdown()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._shutdown()
        super().closeEvent(event)
