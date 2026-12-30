"""Окно «Статистика DeckDeck»: GitHub, анонимные счётчики сообщества и локальная активность.

Данные загружаются в фоне (GitHub API + ``/summary`` сервера статистики), окно
не блокируется. Галочка «Отправлять анонимную статистику» управляет настройкой
``anonymous_stats`` (по умолчанию включена).
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QVBoxLayout, QWidget

from .. import __version__
from .. import stats as stats_mod
from ..core.settings import SettingsStore
from ..i18n import current_language, tr
from .msgbox import GlassDialog, make_close_button
from .theme import BLUE, CYAN, MUTED, SUCCESS, TEXT, TEXT2, VIOLET, WARNING
from .widgets import Card, CheckBox, IconBadge, MetricTile, make_button, make_label, wrap_scroll

PAGE_NAMES = {
    "connect": "Подключение",
    "screen": "Экран",
    "files": "Файлы",
    "games": "Игры",
    "mods": "Моды",
    "monitor": "Мониторинг",
    "disk": "Диск",
    "processes": "Процессы",
    "network": "Сеть",
    "commands": "Команды",
    "device": "Устройство",
    "health": "Обслуживание",
}


def format_usage_time(seconds: Any) -> str:
    """Секунды → «12 с» / «5 мин» / «2 ч 15 мин» (с переводом единиц)."""
    try:
        total = max(0, int(round(float(seconds or 0))))
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return tr(f"{total} с")
    minutes = total // 60
    hours, mins = divmod(minutes, 60)
    if hours:
        return tr(f"{hours} ч {mins} мин")
    return tr(f"{minutes} мин")


class _StatsLoader(QObject):
    loaded = Signal(int, object)


class StatsDialog(GlassDialog):
    """Безрамочное окно статистики DeckDeck."""

    def __init__(
        self,
        parent=None,
        *,
        usage_store: Optional[stats_mod.UsageStore] = None,
        settings: Optional[Any] = None,
        auto_load: bool = True,
    ) -> None:
        super().__init__(parent, accent=CYAN)
        self.setWindowTitle(tr("Статистика DeckDeck"))
        self._usage_store = usage_store or stats_mod.UsageStore()
        self._settings = settings if settings is not None else SettingsStore()
        self._closed = False
        self._load_seq = 0
        self._github: Optional[dict] = None
        self._summary: Optional[dict] = None
        self._threads: list[threading.Thread] = []
        self._loader = _StatsLoader(self)
        self._loader.loaded.connect(self._on_loaded)

        root = self.body
        root.setSpacing(10)

        # --- шапка
        head = QHBoxLayout()
        head.setSpacing(12)
        head.addWidget(IconBadge("activity", CYAN, 36, 18), 0, Qt.AlignmentFlag.AlignTop)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hcol.addWidget(make_label("Статистика DeckDeck", 17, 700, TEXT))
        hcol.addWidget(
            make_label(
                "Скачивания, пользователи и ваша активность на этом компьютере",
                12,
                500,
                TEXT2,
                wrap=True,
            )
        )
        head.addLayout(hcol, 1)
        self.close_btn = make_close_button(self.card)
        self.close_btn.clicked.connect(self.reject)
        head.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)
        root.addLayout(head)

        content = QWidget()
        col = QVBoxLayout(content)
        col.setContentsMargins(0, 0, 6, 0)
        col.setSpacing(10)

        # --- общие счётчики
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for c in range(4):
            grid.setColumnStretch(c, 1)
        self.tile_users = MetricTile("globe", CYAN, "ПОЛЬЗОВАТЕЛИ")
        self.tile_dau = MetricTile("activity", SUCCESS, "АКТИВНЫ СЕГОДНЯ")
        self.tile_downloads = MetricTile("download", BLUE, "СКАЧИВАНИЯ")
        self.tile_stars = MetricTile("star", WARNING, "ЗВЁЗДЫ")
        for i, tile in enumerate((self.tile_users, self.tile_dau, self.tile_downloads, self.tile_stars)):
            tile.set_value("…")
            grid.addWidget(tile, 0, i)
        col.addLayout(grid)

        self.status_label = make_label("Загрузка статистики…", 11, 500, MUTED)
        col.addWidget(self.status_label)

        self.details_card = Card(padding=(14, 10, 14, 10), radius=12)
        self.details_label = make_label("—", 12, 500, TEXT2, wrap=True, selectable=True)
        self.details_card.body.addWidget(self.details_label)
        col.addWidget(self.details_card)

        # --- локальная активность
        local_card = Card(padding=(14, 10, 14, 10), radius=12)
        local_card.body.addWidget(make_label("НА ЭТОМ КОМПЬЮТЕРЕ", 10, 700, MUTED, spacing=1.1))
        lgrid = QGridLayout()
        lgrid.setHorizontalSpacing(8)
        lgrid.setVerticalSpacing(8)
        for c in range(3):
            lgrid.setColumnStretch(c, 1)
        self.tile_launches = MetricTile("play", CYAN, "ЗАПУСКОВ")
        self.tile_time = MetricTile("clock", VIOLET, "ВРЕМЯ В ПРОГРАММЕ")
        self.tile_connections = MetricTile("link", SUCCESS, "ПОДКЛЮЧЕНИЙ К DECK")
        for i, tile in enumerate((self.tile_launches, self.tile_time, self.tile_connections)):
            lgrid.addWidget(tile, 0, i)
        local_card.body.addLayout(lgrid)
        self.pages_label = make_label("", 11, 500, MUTED, wrap=True)
        local_card.body.addWidget(self.pages_label)
        col.addWidget(local_card)

        # --- приватность / переключатель сбора
        priv = Card(padding=(14, 10, 14, 10), radius=12)
        self.chk_stats = CheckBox("Отправлять анонимную статистику")
        self.chk_stats.setChecked(stats_mod.stats_enabled(self._settings))
        self.chk_stats.toggled.connect(self._on_toggle_stats)
        priv.body.addWidget(self.chk_stats)
        priv.body.addWidget(
            make_label(
                "Случайный ID установки, версия, ОС и язык — раз в день. Сбор нужен только для статистики "
                "скачиваний и установок; без имён, файлов и данных Steam. Включён по умолчанию, "
                "отключается этой галочкой.",
                11,
                500,
                MUTED,
                wrap=True,
            )
        )
        col.addWidget(priv)
        col.addStretch(1)

        scroll = wrap_scroll(content)
        scroll.setMinimumHeight(470)
        root.addWidget(scroll, 1)

        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_refresh = make_button("Обновить", "ghost", icon_name="refresh", height=38)
        self.btn_refresh.clicked.connect(lambda: self.start_load(force=True))
        self.btn_close = make_button("Закрыть", "primary", height=38)
        self.btn_close.clicked.connect(self.reject)
        btns.addWidget(self.btn_refresh)
        btns.addStretch(1)
        btns.addWidget(self.btn_close)
        root.addLayout(btns)

        self.card.setMinimumWidth(620)
        # Высота подобрана так, чтобы окно целиком помещалось на 768p-экранах
        # (рабочая область ~728 px с учётом панели задач), с запасом по скроллу.
        self.set_content_size(680, 668)
        self._render_local()
        if auto_load:
            self.start_load(force=False)

    # ------------------------------------------------------------------ локальное
    def _render_local(self) -> None:
        snap = self._usage_store.snapshot()
        self.tile_launches.set_value(str(snap.get("launches", 0)))
        self.tile_time.set_value(format_usage_time(snap.get("total_seconds", 0.0)))
        self.tile_connections.set_value(str(snap.get("connections", 0)))
        pages = snap.get("pages") or {}
        top = sorted(((str(k), int(v)) for k, v in pages.items() if v), key=lambda kv: (-kv[1], kv[0]))[:5]
        if top:
            parts = [f"{tr(PAGE_NAMES.get(k, k))} — {v}" for k, v in top]
            self.pages_label.setText(tr("Любимые разделы: {0}").format(" · ".join(parts)))
        else:
            self.pages_label.setText(tr("Любимые разделы: пока нет данных"))

    def _on_toggle_stats(self, checked: bool) -> None:
        try:
            stats_mod.set_stats_enabled(self._settings, bool(checked))
        except Exception:
            pass
        if checked:
            try:
                threading.Thread(
                    target=stats_mod.startup_ping,
                    args=(__version__, current_language(), self._settings),
                    daemon=True,
                    name="stats-ping-enable",
                ).start()
            except Exception:
                pass

    # ------------------------------------------------------------------ сеть
    def start_load(self, force: bool = False) -> None:
        self._load_seq += 1
        seq = self._load_seq
        self.btn_refresh.setEnabled(False)
        self.status_label.setText(tr("Загрузка статистики…"))
        ttl = 0.0 if force else 600.0

        def worker() -> None:
            gh: Optional[dict] = None
            sm: Optional[dict] = None
            try:
                gh = stats_mod.cached_github_stats(ttl=ttl)
            except Exception:
                gh = None
            try:
                sm = stats_mod.fetch_summary()
            except Exception:
                sm = None
            if not self._closed:
                try:
                    self._loader.loaded.emit(seq, (gh, sm))
                except Exception:
                    pass

        t = threading.Thread(target=worker, daemon=True, name="stats-dialog-load")
        self._threads.append(t)
        t.start()

    def _on_loaded(self, seq: int, payload: object) -> None:
        if self._closed or seq != self._load_seq:
            return
        self.btn_refresh.setEnabled(True)
        try:
            gh, sm = payload  # type: ignore[misc]
        except Exception:
            gh, sm = None, None
        self._github = gh if isinstance(gh, dict) else None
        self._summary = sm if isinstance(sm, dict) else None
        self._render()

    def _render(self) -> None:
        gh = self._github
        sm = self._summary
        if sm is not None:
            self.tile_users.set_value(str(sm.get("total_users", 0)))
            self.tile_dau.set_value(str(sm.get("dau", 0)))
        else:
            self.tile_users.set_value("—")
            self.tile_dau.set_value("—")
        if gh is not None:
            self.tile_downloads.set_value(str(gh.get("downloads_total", 0)))
            self.tile_stars.set_value(str(gh.get("stars", 0)))
        else:
            self.tile_downloads.set_value("—")
            self.tile_stars.set_value("—")

        lines: list[str] = []
        if gh is not None:
            latest = gh.get("latest") or {}
            if isinstance(latest, dict) and latest.get("tag"):
                lines.append(
                    tr("Последний релиз: {0} · скачиваний: {1}").format(
                        latest.get("tag") or "—", int(latest.get("downloads") or 0)
                    )
                )
            lines.append(
                tr("Форки: {0} · открытых issue: {1}").format(
                    int(gh.get("forks") or 0), int(gh.get("open_issues") or 0)
                )
            )
            rels = [r for r in (gh.get("releases") or []) if isinstance(r, dict) and r.get("downloads")][:6]
            if rels:
                lines.append(
                    tr("Скачивания по релизам: {0}").format(
                        " · ".join(f"{r.get('tag') or '—'} — {int(r.get('downloads') or 0)}" for r in rels)
                    )
                )
        else:
            lines.append(tr("GitHub API недоступен"))
        if sm is not None:
            lines.append(tr("Активных за 30 дней: {0}").format(int(sm.get("mau") or 0)))
            vers = [f"{v.get('version', '—')} — {v.get('users', 0)}" for v in (sm.get("versions") or [])[:6] if isinstance(v, dict)]
            lines.append(tr("Версии: {0}").format(" · ".join(vers) if vers else "—"))
            langs = [
                f"{x.get('language', '—')} — {x.get('users', 0)}"
                for x in (sm.get("languages") or [])[:6]
                if isinstance(x, dict)
            ]
            lines.append(tr("Языки: {0}").format(" · ".join(langs) if langs else "—"))
            cts = [
                f"{x.get('country', '—')} — {x.get('users', 0)}"
                for x in (sm.get("countries") or [])[:8]
                if isinstance(x, dict)
            ]
            lines.append(tr("Страны: {0}").format(" · ".join(cts) if cts else "—"))
        else:
            lines.append(tr("Сервер статистики недоступен"))
        self.details_label.setText("\n".join(lines))
        if gh is None and sm is None:
            self.status_label.setText(tr("Нет связи со статистикой — проверьте интернет"))
        else:
            self.status_label.setText(tr("Данные обновлены"))

    def closeEvent(self, event) -> None:
        self._closed = True
        super().closeEvent(event)
