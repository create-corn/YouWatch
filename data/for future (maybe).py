"""Заготовки на будущее (не подключены к приложению)."""

import re
import urllib.request
from PySide6.QtCore import QEvent, QRect, Qt, QTimer


def is_subtitle_usable_draft(url: str, timeout: float = 3.0) -> bool:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    try:
        req = urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status and status >= 400:
                return False
            raw = resp.read(512_000)
    except Exception:
        return True

    if not raw:
        return False
    text = raw.decode("utf-8", errors="ignore").strip()
    if not text or "-->" not in text:
        return False

    for ln in text.splitlines():
        s = ln.strip()
        if not s or s.upper().startswith(("WEBVTT", "KIND:", "LANGUAGE:", "STYLE:", "NOTE")):
            continue
        if "-->" in s or s.isdigit():
            continue
        plain = re.sub(r"<[^>]+>", "", s).strip()
        if plain:
            return True
    return False


class WindowGeometryDraftMixin:
    """Черновик отслеживания нормальной геометрии окна при максимизации и фуллскрине."""

    def init_geometry_draft(self) -> None:
        self._normal_rect: QRect | None = None
        self._pre_fullscreen_geometry: QRect | None = None

    def _remember_normal_geometry(self) -> None:
        if not self.isMaximized() and not self.isFullScreen() and not self.isMinimized():
            g = self.geometry()
            if g.isValid() and g.width() >= self.minimumWidth() and g.height() >= self.minimumHeight():
                self._normal_rect = QRect(g)

    def moveEvent(self, event) -> None:
        self._remember_normal_geometry()
        super().moveEvent(event)

    def resizeEvent(self, event) -> None:
        self._remember_normal_geometry()
        super().resizeEvent(event)

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.WindowStateChange:
            state = self.windowState()
            is_max = bool(state & Qt.WindowState.WindowMaximized)
            is_fs = bool(state & Qt.WindowState.WindowFullScreen)
            if not is_max and not is_fs and not self.isMinimized():
                self._normal_rect = self.geometry()
        super().changeEvent(event)

    def restore_after_fullscreen_draft(self) -> None:
        was_maximized = bool(self.windowState() & Qt.WindowState.WindowMaximized)
        self.showNormal()
        if was_maximized:
            self.showMaximized()
        elif self._normal_rect is not None and self._normal_rect.isValid():
            target = QRect(self._normal_rect)
            QTimer.singleShot(0, lambda r=target: self.setGeometry(r))