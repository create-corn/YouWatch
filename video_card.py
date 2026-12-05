from __future__ import annotations

from typing import Any, Callable
from urllib.parse import urlparse

from PySide6.QtCore import QByteArray, QEvent, QObject, QRectF, Qt, QUrl, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
    QCheckBox,
)

def _fmt_duration(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or seconds <= 0:
        return ""
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def _scale_crop_16_9(pixmap: QPixmap, target_w: int, target_h: int) -> QPixmap:
    if pixmap.isNull() or target_w <= 0 or target_h <= 0:
        return QPixmap()
    scaled = pixmap.scaled(
        target_w,
        target_h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    x = max(0, (scaled.width() - target_w) // 2)
    y = max(0, (scaled.height() - target_h) // 2)
    return scaled.copy(x, y, target_w, target_h)


class ImageLoader(QObject):
    """Асинхронный загрузчик превью и аватарок с кэшем в памяти."""

    image_loaded = Signal(str, QPixmap)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._nam = QNetworkAccessManager(self)
        self._nam.finished.connect(self._on_finished)
        self._cache: dict[str, QPixmap] = {}
        self._inflight: set[str] = set()

    def get(self, url: str) -> QPixmap | None:
        clean = (url or "").strip()
        if not clean:
            return None
        cached = self._cache.get(clean)
        if cached and not cached.isNull():
            return cached
        if clean not in self._inflight:
            parsed = urlparse(clean)
            if parsed.scheme in ("http", "https"):
                self._inflight.add(clean)
                req = QNetworkRequest(QUrl(clean))
                req.setAttribute(
                    QNetworkRequest.Attribute.RedirectPolicyAttribute,
                    QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
                )
                req.setRawHeader(b"User-Agent", b"Mozilla/5.0")
                reply = self._nam.get(req)
                reply.setProperty("src_url", clean)
        return None

    def _on_finished(self, reply: QNetworkReply) -> None:
        src_url = str(reply.property("src_url") or "")
        if src_url in self._inflight:
            self._inflight.discard(src_url)
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                data: QByteArray = reply.readAll()
                pm = QPixmap()
                if pm.loadFromData(data) and not pm.isNull():
                    self._cache[src_url] = pm
                    self.image_loaded.emit(src_url, pm)
        finally:
            reply.deleteLater()


class _ThumbnailWidget(QWidget):
    """Превью 16:9 со скруглением углов и бейджем длительности внизу справа."""

    clicked = Signal()

    def __init__(self, duration_text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.duration_text = duration_text
        self._raw_pixmap: QPixmap | None = None
        self.setMinimumHeight(150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def setPixmap(self, pixmap: QPixmap | None) -> None:
        self._raw_pixmap = pixmap if (pixmap and not pixmap.isNull()) else None
        self.update()

    def resizeEvent(self, event) -> None:
        w = max(160, self.width())
        h = int(w * 9 / 16)
        if self.height() != h:
            self.setFixedHeight(h)
        super().resizeEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

        rect = QRectF(self.rect())
        radius = 12.0
        clip_path = QPainterPath()
        clip_path.addRoundedRect(rect, radius, radius)
        painter.setClipPath(clip_path)

        if self._raw_pixmap and not self._raw_pixmap.isNull():
            cropped = _scale_crop_16_9(self._raw_pixmap, max(1, int(rect.width())), max(1, int(rect.height())))
            painter.drawPixmap(0, 0, cropped)
        else:
            painter.fillRect(rect, QColor("#20242d"))
            painter.setPen(QColor("#8c95a6"))
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, "▶")

        if self.duration_text:
            badge_font = QFont(self.font())
            badge_font.setPointSize(9)
            badge_font.setBold(True)
            fm = QFontMetrics(badge_font)
            tw = fm.horizontalAdvance(self.duration_text)
            th = fm.height()

            pad_x = 7
            pad_y = 3
            bw = tw + pad_x * 2
            bh = th + pad_y * 2
            bx = rect.right() - bw - 8
            by = rect.bottom() - bh - 8

            badge_rect = QRectF(bx, by, bw, bh)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 210))
            painter.drawRoundedRect(badge_rect, 5.0, 5.0)

            painter.setFont(badge_font)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(badge_rect, Qt.AlignmentFlag.AlignCenter, self.duration_text)


class _AvatarWidget(QWidget):
    """Круглый аватар канала с запасным инициалом."""

    def __init__(self, channel_name: str = "?", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.channel_name = channel_name
        self._pixmap: QPixmap | None = None
        self._bg_color = "#3b4252"
        self.setFixedSize(36, 36)

    def sizeHint(self):
        return self.minimumSizeHint()

    def minimumSizeHint(self):
        from PySide6.QtCore import QSize
        return QSize(36, 36)

    def setPixmap(self, pm: QPixmap | None) -> None:
        self._pixmap = pm if (pm and not pm.isNull()) else None
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)

            size = float(min(self.width(), self.height()))
            rect = QRectF(0.5, 0.5, max(1.0, size - 1.0), max(1.0, size - 1.0))

            path = QPainterPath()
            path.addEllipse(rect)
            painter.setClipPath(path)

            pm = getattr(self, "_pixmap", None) or getattr(self, "pixmap", None)
            if isinstance(pm, QPixmap) and not pm.isNull():
                scaled = pm.scaled(
                    int(size),
                    int(size),
                    Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                    Qt.TransformationMode.SmoothTransformation,
                )
                x = int((self.width() - scaled.width()) / 2)
                y = int((self.height() - scaled.height()) / 2)
                painter.drawPixmap(x, y, scaled)
            else:
                bg = getattr(self, "_bg_color", "#3b4252")
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QBrush(QColor(bg)))
                painter.drawEllipse(rect)

                painter.setPen(QColor("#ffffff"))
                font = painter.font()
                font.setBold(True)
                font.setPixelSize(max(10, int(size * 0.44)))
                painter.setFont(font)
                letter = (self.channel_name or "?").strip()[:1].upper() or "?"
                painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter)
        finally:
            painter.end()


class YouTubeVideoCard(QFrame):
    """Карточка видео в стиле YouTube: превью 16:9, длительность, аватар, заголовок, канал и метаданные."""

    clicked = Signal(dict)
    channel_clicked = Signal(dict)
    add_to_playlist_requested = Signal(dict)
    watch_later_requested = Signal(dict)
    download_requested = Signal(dict)
    delete_requested = Signal(dict)
    selection_changed = Signal(dict, bool)

    def __init__(
        self,
        video: dict[str, Any],
        loader: ImageLoader,
        extra_meta: str = "",
        parent: QWidget | None = None,
        allow_delete: bool = False,
        selectable: bool = False,
    ) -> None:
        super().__init__(parent)
        self.video = dict(video)
        self.loader = loader
        self._extra_meta = extra_meta
        self._allow_delete = bool(allow_delete)
        self._selectable = bool(selectable)
        self._thumb_url = str(video.get("thumbnail") or "").strip()
        self._avatar_url = str(video.get("avatar_url") or "").strip()

        self.setObjectName("ytVideoCard")
        self.setMinimumWidth(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 10)
        outer.setSpacing(8)

        dur_str = _fmt_duration(video.get("duration"))
        self.thumb = _ThumbnailWidget(duration_text=dur_str, parent=self)
        self.thumb.clicked.connect(self._on_card_primary_click)
        outer.addWidget(self.thumb)

        info_row = QHBoxLayout()
        info_row.setContentsMargins(2, 0, 2, 0)
        info_row.setSpacing(10)
        info_row.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.select_cb = QCheckBox()
        self.select_cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.select_cb.setVisible(self._selectable)
        self.select_cb.toggled.connect(
            lambda checked: self.selection_changed.emit(dict(self.video), bool(checked))
        )
        info_row.insertWidget(0, self.select_cb, 0, Qt.AlignmentFlag.AlignTop)

        channel_name = str(video.get("channel") or "Неизвестный канал").strip()
        self.avatar = _AvatarWidget(channel_name=channel_name, parent=self)
        self.avatar.setFixedSize(36, 36)
        info_row.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignTop)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)

        title_text = str(video.get("title") or "Без названия").strip()
        self.title_lbl = QLabel(title_text)
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setMaximumHeight(42)
        title_font = QFont(self.title_lbl.font())
        title_font.setBold(True)
        title_font.setPointSize(10)
        self.title_lbl.setFont(title_font)
        text_col.addWidget(self.title_lbl)

        self.channel_lbl = QLabel(channel_name)
        self.channel_lbl.setObjectName("muted")
        self.channel_lbl.setCursor(Qt.CursorShape.PointingHandCursor)
        self.channel_lbl.installEventFilter(self)
        text_col.addWidget(self.channel_lbl)

        meta_parts = []
        if extra_meta:
            meta_parts.append(extra_meta)
        if video.get("meta_line"):
            meta_parts.append(str(video["meta_line"]))
        elif video.get("seed_topic"):
            meta_parts.append(f"тема: {video['seed_topic']}")
        meta_str = " • ".join(meta_parts)

        self.meta_lbl = QLabel(meta_str)
        self.meta_lbl.setObjectName("muted")
        meta_font = QFont(self.meta_lbl.font())
        meta_font.setPointSize(9)
        self.meta_lbl.setFont(meta_font)
        self.meta_lbl.setVisible(bool(meta_str))
        text_col.addWidget(self.meta_lbl)

        info_row.addLayout(text_col, 1)

        self.more_btn = QPushButton("⋮")
        self.more_btn.setFixedSize(28, 28)
        self.more_btn.setFlat(True)
        self.more_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_btn.clicked.connect(self._open_card_menu)
        info_row.addWidget(self.more_btn, 0, Qt.AlignmentFlag.AlignTop)

        outer.addLayout(info_row)

        self.loader.image_loaded.connect(self._on_image_loaded)
        self._apply_initial_images()

    def _apply_initial_images(self) -> None:
        if self._thumb_url:
            pm = self.loader.get(self._thumb_url)
            if pm:
                self.thumb.setPixmap(pm)
        if self._avatar_url:
            apm = self.loader.get(self._avatar_url)
            if apm:
                self.avatar.setPixmap(apm)

    def _on_image_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._thumb_url:
            self.thumb.setPixmap(pixmap)
        if url == self._avatar_url:
            self.avatar.setPixmap(pixmap)

    def _open_card_menu(self) -> None:
        menu = QMenu(self.window())
        play_act = menu.addAction("▶ Смотреть")
        play_act.triggered.connect(lambda: self.clicked.emit(self.video))

        watch_later_act = menu.addAction("🕒 Смотреть позже")
        watch_later_act.triggered.connect(lambda: self.watch_later_requested.emit(dict(self.video)))

        download_act = menu.addAction("⬇ Скачать")
        download_act.triggered.connect(lambda: self.download_requested.emit(dict(self.video)))

        add_pl_act = menu.addAction("➕ В плейлист…")
        add_pl_act.triggered.connect(lambda: self.add_to_playlist_requested.emit(dict(self.video)))

        if self.video.get("channel") and self.video["channel"] != "Неизвестный канал":
            ch_act = menu.addAction(f"Канал: {self.video['channel']}")
            ch_act.triggered.connect(lambda: self.channel_clicked.emit(dict(self.video)))
        if self._allow_delete:
            menu.addSeparator()
            del_act = menu.addAction("🗑 Удалить из истории")
            del_act.triggered.connect(lambda: self.delete_requested.emit(dict(self.video)))

        menu.popup(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))

    def _on_card_primary_click(self) -> None:
        if self._selectable:
            self.select_cb.toggle()
        else:
            self.clicked.emit(self.video)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.channel_lbl and event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton:
                self.channel_clicked.emit(self.video)
                return True
        return super().eventFilter(watched, event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self._on_card_primary_click()
        super().mouseReleaseEvent(event)

    def update_video_meta(self, extra_fields: dict[str, Any]) -> None:
        if not isinstance(extra_fields, dict):
            return
        self.video.update(extra_fields)
        ch_name = str(self.video.get("channel") or "").strip()
        if ch_name and ch_name != "Неизвестный канал":
            self.channel_lbl.setText(ch_name)
            self.avatar.channel_name = ch_name
            self.avatar.update()

        meta_parts = []
        if self._extra_meta:
            meta_parts.append(self._extra_meta)
        if self.video.get("meta_line"):
            meta_parts.append(str(self.video["meta_line"]))
        elif self.video.get("seed_topic"):
            meta_parts.append(f"тема: {self.video['seed_topic']}")
        meta_str = " • ".join(meta_parts)
        self.meta_lbl.setText(meta_str)
        self.meta_lbl.setVisible(bool(meta_str))
        new_avatar = str(self.video.get("avatar_url") or "").strip()
        if new_avatar != self._avatar_url:
            self._avatar_url = new_avatar
            if self._avatar_url:
                apm = self.loader.get(self._avatar_url)
                self.avatar.setPixmap(apm)
            else:
                self.avatar.setPixmap(None)
        self.avatar.update()


class VideoCardGrid(QScrollArea):
    """Адаптивная сетка карточек видео с прокруткой."""

    video_selected = Signal(dict)
    channel_selected = Signal(dict)
    add_to_playlist_requested = Signal(dict)
    watch_later_requested = Signal(dict)
    download_requested = Signal(dict)
    delete_requested = Signal(dict)
    selection_count_changed = Signal(int)

    def __init__(self, loader: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._container = QWidget()
        self._grid = QGridLayout(self._container)
        self._grid.setContentsMargins(4, 4, 4, 8)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(16)
        self.setWidget(self._container)

        self._cards: list[YouTubeVideoCard] = []
        self._empty_label: QLabel | None = None
        self._cols = 3
        self._allow_delete: bool = False
        self._selectable: bool = False
        self._selected_keys: set[str] = set()

    @staticmethod
    def _video_key(video: dict[str, Any]) -> str:
        vid = str(video.get("id") or video.get("video_id") or "").strip()
        url = str(video.get("url") or video.get("webpage_url") or "").strip()
        return vid or url

    def set_history_mode(self, allow_delete: bool) -> None:
        self._allow_delete = bool(allow_delete)
        if not self._allow_delete:
            self._selectable = False
            self._selected_keys.clear()

    def set_selection_mode(self, enabled: bool) -> None:
        self._selectable = bool(enabled)
        if not self._selectable:
            self._selected_keys.clear()
        for card in self._cards:
            key = self._video_key(card.video)
            is_checked = key in self._selected_keys
            card.select_cb.blockSignals(True)
            card.select_cb.setVisible(self._selectable)
            card.select_cb.setChecked(is_checked)
            card.select_cb.blockSignals(False)
        self.selection_count_changed.emit(len(self._selected_keys))

    def get_selected_videos(self) -> list[dict[str, Any]]:
        if not self._selected_keys:
            return []
        return [
            dict(card.video)
            for card in self._cards
            if self._video_key(card.video) in self._selected_keys
        ]

    def _on_card_selection_changed(self, video: dict[str, Any], checked: bool) -> None:
        key = self._video_key(video)
        if not key:
            return
        if checked:
            self._selected_keys.add(key)
        else:
            self._selected_keys.discard(key)
        self.selection_count_changed.emit(len(self._selected_keys))

    def clear(self) -> None:
        for card in self._cards:
            self._grid.removeWidget(card)
            card.deleteLater()
        self._cards.clear()
        if self._empty_label is not None:
            self._grid.removeWidget(self._empty_label)
            self._empty_label.deleteLater()
            self._empty_label = None

    def set_empty_message(self, text: str) -> None:
        self.clear()
        lbl = QLabel(text)
        lbl.setObjectName("muted")
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        self._grid.addWidget(lbl, 0, 0)
        self._empty_label = lbl

    def _create_card(
        self,
        video: dict[str, Any],
        extra_meta_fn: Callable[[dict[str, Any]], str] | None = None,
    ) -> YouTubeVideoCard:
        extra = extra_meta_fn(video) if extra_meta_fn else ""
        card = YouTubeVideoCard(
            video,
            loader=self.loader,
            extra_meta=extra,
            parent=self._container,
            allow_delete=self._allow_delete,
            selectable=self._selectable,
        )
        card.clicked.connect(self.video_selected.emit)
        card.channel_clicked.connect(self.channel_selected.emit)
        card.add_to_playlist_requested.connect(self.add_to_playlist_requested.emit)
        card.watch_later_requested.connect(self.watch_later_requested.emit)
        card.download_requested.connect(self.download_requested.emit)
        card.delete_requested.connect(self.delete_requested.emit)
        card.selection_changed.connect(self._on_card_selection_changed)
        return card

    def append_videos(
        self,
        videos: list[dict[str, Any]],
        extra_meta_fn: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        if not videos:
            return
        if self._empty_label is not None:
            self._grid.removeWidget(self._empty_label)
            self._empty_label.deleteLater()
            self._empty_label = None

        start_idx = len(self._cards)
        # Убираем нижний вертикальный спейсер перед добавлением новых строк
        last_item_idx = self._grid.count() - 1
        if last_item_idx >= 0:
            last_item = self._grid.itemAt(last_item_idx)
            if last_item is not None and last_item.spacerItem() is not None:
                self._grid.removeItem(last_item)

        for c in range(self._cols):
            self._grid.setColumnStretch(c, 1)

        for offset, v in enumerate(videos):
            card = self._create_card(v, extra_meta_fn=extra_meta_fn)
            self._cards.append(card)
            idx = start_idx + offset
            row = idx // self._cols
            col = idx % self._cols
            self._grid.addWidget(card, row, col)

        last_row = (len(self._cards) - 1) // self._cols + 1
        self._grid.addItem(
            QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding),
            last_row,
            0,
        )

    def set_videos(
        self,
        videos: list[dict[str, Any]],
        extra_meta_fn: Callable[[dict[str, Any]], str] | None = None,
    ) -> None:
        self.clear()
        if not videos:
            return
        for v in videos:
            extra = extra_meta_fn(v) if extra_meta_fn else ""
            card = YouTubeVideoCard(
                v,
                loader=self.loader,
                extra_meta=extra,
                parent=self._container,
                allow_delete=self._allow_delete,
                selectable=self._selectable,
            )
            card.clicked.connect(self.video_selected.emit)
            card.channel_clicked.connect(self.channel_selected.emit)
            card.add_to_playlist_requested.connect(self.add_to_playlist_requested.emit)
            card.watch_later_requested.connect(self.watch_later_requested.emit)
            card.download_requested.connect(self.download_requested.emit)
            card.delete_requested.connect(self.delete_requested.emit)
            card.selection_changed.connect(self._on_card_selection_changed)
            self._cards.append(card)
        self._relayout(force=True)

    def count(self) -> int:
        return len(self._cards)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._relayout(force=False)

    def _compute_cols(self) -> int:
        avail = max(300, self.viewport().width() - 16)
        if avail < 640:
            return 1
        if avail < 980:
            return 2
        return 3

    def _relayout(self, force: bool = False) -> None:
        if not self._cards:
            return
        new_cols = self._compute_cols()
        if not force and new_cols == self._cols and self._grid.count() > 0:
            return
        self._cols = new_cols

        for idx in reversed(range(self._grid.count())):
            item = self._grid.itemAt(idx)
            if item and item.widget():
                self._grid.removeWidget(item.widget())
            elif item:
                self._grid.removeItem(item)

        for c in range(self._cols):
            self._grid.setColumnStretch(c, 1)

        for i, card in enumerate(self._cards):
            row = i // self._cols
            col = i % self._cols
            self._grid.addWidget(card, row, col)

        last_row = (len(self._cards) - 1) // self._cols + 1
        self._grid.addItem(QSpacerItem(0, 0, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding), last_row, 0)

    def update_video_by_url(self, url: str, extra_fields: dict[str, Any]) -> None:
        target = (url or "").strip()
        if not target:
            return
        for card in self._cards:
            if str(card.video.get("url") or "").strip() == target:
                card.update_video_meta(extra_fields)