"""Загрузка и кэширование обложек игр DeckDeck.

- Steam CDN: ``header.jpg`` (460×215), при ошибке — ``capsule_231x87.jpg``; загрузка с ПК через
  ``urllib`` в пуле фоновых daemon-потоков (UI не блокируется).
- Дисковый кэш: ``%LOCALAPPDATA%\\SteamDeckManager\\cache\\covers\\<appid>.(png|jpg|webp)``
  (запасной вариант — ``%APPDATA%``).
- Non-Steam игры (``appid >= 2**31``): локальный арт с Deck через SFTP
  (``~/.local/share/Steam/userdata/<id>/config/grid/<appid>.png`` / ``_icon.png`` / ``<appid>p.png``).
- Ошибки и офлайн тихо игнорируются — остаётся буквенная плитка.
"""

from __future__ import annotations

import os
import queue
import threading
import urllib.request
from typing import Optional

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from .theme import CHART_COLORS, mix, qcolor

STEAM_HEADER_URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/{appid}/header.jpg"
STEAM_CAPSULE_URL = "https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/capsule_231x87.jpg"

NON_STEAM_MIN_APPID = 2 ** 31
COVER_WORKERS = 4
DOWNLOAD_TIMEOUT = 8.0
MAX_COVER_BYTES = 4 * 1024 * 1024


# ---------------------------------------------------------------------------
# Пути и сеть
# ---------------------------------------------------------------------------


def covers_cache_dir() -> str:
    """Каталог дискового кэша обложек (создаётся при необходимости)."""
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        path = os.path.join(base, "SteamDeckManager", "cache", "covers")
    else:
        path = os.path.join(os.path.expanduser("~"), ".cache", "SteamDeckManager", "covers")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        pass
    return path


def _image_ext(data: bytes) -> Optional[str]:
    """Расширение по сигнатуре изображения (или None, если это не картинка)."""
    if not data or len(data) < 16:
        return None
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def download_url(url: str, timeout: float = DOWNLOAD_TIMEOUT) -> Optional[bytes]:
    """Скачать изображение по URL (с ПК). При любой ошибке вернуть ``None``.

    Функция намеренно не бросает исключений: обложка — необязательное украшение.
    """
    if not url:
        return None
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "DeckDeck/3.1 (Steam Deck Manager; cover cache)",
                "Accept": "image/jpeg,image/png,image/webp,image/*;q=0.8",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (только https-URL Steam)
            status = getattr(resp, "status", 200)
            if status is not None and int(status) != 200:
                return None
            data = resp.read(MAX_COVER_BYTES + 1)
    except Exception:  # noqa: BLE001
        return None
    if not data or len(data) > MAX_COVER_BYTES:
        return None
    return data


def is_non_steam_appid(appid) -> bool:
    """True для Non-Steam ярлыков (appid >= 2^31)."""
    text = str(appid or "").strip()
    return text.isdigit() and int(text) >= NON_STEAM_MIN_APPID


def read_local_cover(ssh, appid: str) -> Optional[bytes]:
    """Попытаться прочитать локальный арт Non-Steam игры с Deck через SFTP.

    Ищет ``~/.local/share/Steam/userdata/<id>/config/grid/<appid>.png`` (landscape),
    ``<appid>_icon.png`` или ``<appid>p.png`` (portrait). Возвращает байты изображения или None.
    """
    key = str(appid or "").strip()
    if not key:
        return None
    try:
        home = str(ssh.home_dir() or "").rstrip("/")
    except Exception:  # noqa: BLE001
        home = ""
    if not home:
        home = "/home/deck"
    base = f"{home}/.local/share/Steam/userdata"
    try:
        entries = list(ssh.list_dir(base) or [])
    except Exception:  # noqa: BLE001
        entries = []
    ids = []
    for entry in entries:
        name = str(getattr(entry, "name", "") or "")
        if getattr(entry, "is_dir", False) and name.isdigit():
            ids.append(name)
    for uid in ids:
        grid = f"{base}/{uid}/config/grid"
        for filename in (f"{key}.png", f"{key}_icon.png", f"{key}p.png"):
            try:
                data = ssh.read_remote_bytes(f"{grid}/{filename}", max_bytes=MAX_COVER_BYTES)
            except Exception:  # noqa: BLE001
                continue
            if data and _image_ext(bytes(data)) is not None:
                return bytes(data)
    return None


# ---------------------------------------------------------------------------
# Отрисовка: буквенные плитки, скруглённые миниатюры, баннер
# ---------------------------------------------------------------------------


def _letter_colors(name: str) -> tuple[str, QColor]:
    text = (name or "?").strip() or "?"
    color = CHART_COLORS[sum(ord(ch) for ch in text) % len(CHART_COLORS)]
    return color, mix(color, "#0A0E16", 0.45)


def _paint_placeholder(p: QPainter, rect: QRectF, radius: float, name: str, letter_px: int) -> None:
    """Буквенная плитка: градиент по цвету из палитры + крупная буква."""
    c1, c2 = _letter_colors(name)
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, qcolor(c1, 238))
    grad.setColorAt(1.0, c2)
    p.fillPath(path, grad)
    hi = QLinearGradient(rect.topLeft(), rect.bottomLeft())
    hi.setColorAt(0.0, QColor(255, 255, 255, 36))
    hi.setColorAt(0.55, QColor(255, 255, 255, 0))
    p.fillPath(path, hi)
    f = QFont()
    f.setPixelSize(max(8, int(letter_px)))
    f.setWeight(QFont.Weight.Bold)
    p.setFont(f)
    p.setPen(QColor("#FFFFFF"))
    letter = ((name or "?").strip() or "?")[0].upper()
    p.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter)


def make_thumb_pixmap(
    pixmap: Optional[QPixmap],
    name: str,
    w: int = 76,
    h: int = 36,
    radius: float = 7.0,
    dpr: float = 2.0,
) -> QPixmap:
    """Скруглённая миниатюра w×h (DPR 2): обложка (cover-crop) или буквенная плитка."""
    W = max(1, int(round(w * dpr)))
    H = max(1, int(round(h * dpr)))
    pm = QPixmap(W, H)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    rect = QRectF(0.0, 0.0, float(W), float(H))
    path = QPainterPath()
    path.addRoundedRect(rect, radius * dpr, radius * dpr)
    if pixmap is not None and not pixmap.isNull():
        p.setClipPath(path)
        scaled = pixmap.scaled(
            W, H, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
        )
        p.drawPixmap((W - scaled.width()) // 2, (H - scaled.height()) // 2, scaled)
    else:
        _paint_placeholder(p, rect, radius * dpr, name, max(8, int(h * 0.5 * dpr)))
    p.end()
    pm.setDevicePixelRatio(float(dpr))
    return pm


class CoverBanner(QWidget):
    """Крупная обложка в панели деталей: скруглённая, пропорции header 460×215, заглушка-плитка.

    Высота подстраивается под ширину (aspect = 215/460) в пределах min_height..max_height,
    поэтому обложка почти не обрезается и на 1240×780, и на 1040×660.
    """

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        height: int = 104,
        radius: float = 12.0,
        aspect: float = 215.0 / 460.0,
        min_height: int = 96,
        max_height: int = 142,
    ) -> None:
        super().__init__(parent)
        self._pm: Optional[QPixmap] = None
        self._name = ""
        self._radius = float(radius)
        self._aspect = float(aspect)
        self._min_h = int(min_height)
        self._max_h = int(max_height)
        self.setFixedHeight(int(height))
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._aspect > 0 and self.width() > 0:
            h = max(self._min_h, min(self._max_h, int(round(self.width() * self._aspect))))
            if h != self.height():
                self.setFixedHeight(h)

    def set_name(self, name: str) -> None:
        if (name or "") != self._name:
            self._name = name or ""
            if self._pm is None:
                self.update()

    def set_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        self._pm = pixmap if (pixmap is not None and not pixmap.isNull()) else None
        self.update()

    def clear(self) -> None:
        self._pm = None
        self._name = ""
        self.update()

    def has_cover(self) -> bool:
        return self._pm is not None and not self._pm.isNull()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        if rect.width() <= 1 or rect.height() <= 1:
            p.end()
            return
        path = QPainterPath()
        path.addRoundedRect(rect, self._radius, self._radius)
        if self._pm is not None and not self._pm.isNull():
            p.fillPath(path, QColor("#0B1220"))
            p.save()
            p.setClipPath(path)
            w = max(1, int(self.width()))
            h = max(1, int(self.height()))
            scaled = self._pm.scaled(
                w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation
            )
            p.drawPixmap((w - scaled.width()) // 2, (h - scaled.height()) // 2, scaled)
            p.restore()
            p.setPen(QPen(QColor(255, 255, 255, 36), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        else:
            letter_px = int(min(rect.height() * 0.52, rect.width() * 0.26))
            _paint_placeholder(p, rect, self._radius, self._name or "?", max(18, letter_px))
            p.setPen(QPen(QColor(255, 255, 255, 34), 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
        p.end()


# ---------------------------------------------------------------------------
# Загрузчик с дисковым кэшем
# ---------------------------------------------------------------------------


class CoverLoader(QObject):
    """Фоновый загрузчик обложек: очередь URL + пул daemon-потоков + дисковый кэш."""

    ready = Signal(str, str)  # appid, локальный путь к файлу
    failed = Signal(str)  # appid (все источники недоступны)

    def __init__(self, cache_dir: Optional[str] = None, workers: int = COVER_WORKERS, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.cache_dir = cache_dir or covers_cache_dir()
        self._workers = max(1, int(workers))
        self._queue: "queue.Queue[Optional[tuple]]" = queue.Queue()
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._failed: set[str] = set()
        self._done: dict[str, str] = {}
        self._closed = False
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------------ кэш
    def _disk_path(self, appid: str, ext: str) -> str:
        return os.path.join(self.cache_dir, f"{appid}{ext}")

    def cached(self, appid: str) -> Optional[str]:
        """Путь к закэшированной обложке (память или диск) либо None."""
        key = str(appid or "").strip()
        if not key:
            return None
        with self._lock:
            path = self._done.get(key)
        if path and os.path.isfile(path) and os.path.getsize(path) > 0:
            return path
        for ext in (".jpg", ".png", ".webp"):
            path = self._disk_path(key, ext)
            try:
                if os.path.isfile(path) and os.path.getsize(path) > 0:
                    with self._lock:
                        self._done[key] = path
                    return path
            except OSError:
                continue
        return None

    def is_failed(self, appid: str) -> bool:
        with self._lock:
            return str(appid or "").strip() in self._failed

    def is_pending(self, appid: str) -> bool:
        with self._lock:
            return str(appid or "").strip() in self._pending

    # ------------------------------------------------------------------ запросы
    def request_url(self, appid: str, urls, fallback_url: Optional[str] = None) -> Optional[str]:
        """Запросить обложку по списку URL.

        Если файл уже в кэше — сразу вернуть путь. Если загрузка уже идёт/не удалась —
        вернуть None без повторной постановки в очередь.
        """
        key = str(appid or "").strip()
        if not key:
            return None
        found = self.cached(key)
        if found:
            return found
        seq: list[str] = []
        if isinstance(urls, str):
            candidates = [urls]
        else:
            candidates = list(urls or [])
        if fallback_url:
            candidates.append(fallback_url)
        for url in candidates:
            if url and url not in seq:
                seq.append(url)
        if not seq:
            return None
        with self._lock:
            if self._closed:
                return None
            if key in self._done:
                return self._done.get(key)
            if key in self._pending or key in self._failed:
                return None
            self._pending.add(key)
        self._ensure_workers()
        self._queue.put((key, seq))
        return None

    def request_steam(self, appid: str) -> Optional[str]:
        """Обложка Steam-игры: header.jpg → capsule_231x87.jpg."""
        key = str(appid or "").strip()
        if not key.isdigit():
            return None
        return self.request_url(
            key,
            [STEAM_HEADER_URL.format(appid=key), STEAM_CAPSULE_URL.format(appid=key)],
        )

    def accept_local(self, appid: str, data: Optional[bytes]) -> Optional[str]:
        """Сохранить локальный арт (SFTP с Deck) в кэш и вернуть путь."""
        key = str(appid or "").strip()
        if not key or not data:
            return None
        payload = bytes(data)
        ext = _image_ext(payload)
        if ext is None:
            return None
        path = self._disk_path(key, ext)
        tmp = path + f".{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(tmp, "wb") as fh:
                fh.write(payload)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        with self._lock:
            self._done[key] = path
            self._pending.discard(key)
            self._failed.discard(key)
        return path

    def mark_failed(self, appid: str) -> None:
        key = str(appid or "").strip()
        if not key:
            return
        with self._lock:
            self._failed.add(key)
            self._pending.discard(key)

    # ------------------------------------------------------------------ пул потоков
    def _ensure_workers(self) -> None:
        if self._threads:
            return
        for i in range(self._workers):
            thread = threading.Thread(target=self._worker, name=f"deckdeck-cover-{i + 1}", daemon=True)
            thread.start()
            self._threads.append(thread)

    def _worker(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            key, urls = job
            path: Optional[str] = None
            try:
                path = self._download_job(key, urls)
            except Exception:  # noqa: BLE001
                path = None
            with self._lock:
                self._pending.discard(key)
                if path:
                    self._done[key] = path
                    self._failed.discard(key)
                else:
                    self._failed.add(key)
            try:
                if path:
                    self.ready.emit(key, path)
                else:
                    self.failed.emit(key)
            except RuntimeError:
                pass

    def _download_job(self, key: str, urls: list[str]) -> Optional[str]:
        data: Optional[bytes] = None
        ext = ".jpg"
        for url in urls:
            if self._closed:
                return None
            blob = download_url(url)
            if not blob:
                continue
            fmt = _image_ext(blob)
            if fmt is None:
                continue
            data = blob
            ext = fmt
            break
        if data is None or self._closed:
            return None
        path = self._disk_path(key, ext)
        tmp = path + f".{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return None
        return path

    def shutdown(self) -> None:
        """Остановить приём задач (daemon-потоки завершатся сами при выходе)."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._pending.clear()
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            pass
        for _ in self._threads:
            self._queue.put(None)


# ---------------------------------------------------------------------------
# Синглтон
# ---------------------------------------------------------------------------

_LOADER: Optional[CoverLoader] = None


def cover_loader() -> CoverLoader:
    global _LOADER
    if _LOADER is None:
        _LOADER = CoverLoader()
    return _LOADER


def shutdown_covers() -> None:
    global _LOADER
    loader = _LOADER
    _LOADER = None
    if loader is not None:
        try:
            loader.shutdown()
        except Exception:  # noqa: BLE001
            pass
