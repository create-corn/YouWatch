from __future__ import annotations

from PySide6.QtCore import QEvent, QMimeData, QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QCursor, QDrag, QPainter, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from video_card import ImageLoader

MIME_PLAYLIST_ITEM_INDEX = "application/x-youwatch-playlist-item-index"


def _fmt_duration(sec) -> str:
    if not isinstance(sec, (int, float)) or sec <= 0:
        return ""
    total = int(sec)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


class PlaylistItemRow(QFrame):
    play_requested = Signal(int)
    move_up_requested = Signal(int)
    move_down_requested = Signal(int)
    remove_requested = Signal(int)
    channel_requested = Signal(dict)

    def __init__(
        self,
        index: int,
        total_count: int,
        video: dict,
        editable: bool,
        loader: ImageLoader,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.index = index
        self.total_count = total_count
        self.video = dict(video)
        self.editable = bool(editable)
        self._drag_start_pos: QPoint | None = None
        self._drop_indicator: str | None = None  # "top" | "bottom" | None

        self.setObjectName("playlistItemRow")
        self.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)

        self.drag_handle = QLabel("⋮⋮" if self.editable else str(index + 1))
        self.drag_handle.setFixedWidth(26)
        self.drag_handle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.drag_handle.setObjectName("muted")
        self.drag_handle.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        if self.editable:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            self.setToolTip("Перетащите, чтобы изменить порядок")
        layout.addWidget(self.drag_handle)

        self.thumb_lbl = QLabel()
        self.thumb_lbl.setFixedSize(128, 72)
        self.thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumb_lbl.setStyleSheet("background-color: rgba(120, 120, 140, 45); border-radius: 6px;")
        self.thumb_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self.thumb_lbl)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(3)

        title = str(video.get("title") or video.get("url") or "Без названия").strip()
        self.play_btn = QPushButton(title)
        self.play_btn.setFlat(True)
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_btn.setStyleSheet("text-align: left; font-weight: bold; padding: 0;")
        self.play_btn.clicked.connect(lambda: self.play_requested.emit(self.index))
        info_col.addWidget(self.play_btn)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(8)

        ch_name = str(video.get("channel") or "").strip()
        if ch_name:
            ch_btn = QPushButton(ch_name)
            ch_btn.setFlat(True)
            ch_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            ch_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            ch_btn.setObjectName("muted")
            ch_btn.setStyleSheet("text-align: left; padding: 0; font-size: 12px;")
            ch_btn.clicked.connect(lambda: self.channel_requested.emit(dict(self.video)))
            meta_row.addWidget(ch_btn)

        dur_txt = _fmt_duration(video.get("duration"))
        if dur_txt:
            dur_lbl = QLabel(dur_txt)
            dur_lbl.setObjectName("muted")
            dur_lbl.setStyleSheet("font-size: 12px;")
            dur_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            meta_row.addWidget(dur_lbl)

        local_path = str(video.get("local_path") or "").strip()
        if local_path:
            dl_badge = QLabel("💾 Локально" + (f" • {video['download_label']}" if video.get("download_label") else ""))
            dl_badge.setObjectName("muted")
            dl_badge.setStyleSheet("font-size: 12px;")
            dl_badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            meta_row.addWidget(dl_badge)

        meta_row.addStretch(1)
        info_col.addLayout(meta_row)
        layout.addLayout(info_col, 1)

        if self.editable:
            up_btn = QPushButton("↑")
            up_btn.setFixedSize(32, 32)
            up_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            up_btn.setToolTip("Переместить выше")
            up_btn.setEnabled(index > 0)
            up_btn.clicked.connect(lambda: self.move_up_requested.emit(self.index))

            down_btn = QPushButton("↓")
            down_btn.setFixedSize(32, 32)
            down_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            down_btn.setToolTip("Переместить ниже")
            down_btn.setEnabled(index < total_count - 1)
            down_btn.clicked.connect(lambda: self.move_down_requested.emit(self.index))

            del_btn = QPushButton("✕")
            del_btn.setFixedSize(32, 32)
            del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            del_btn.setToolTip("Удалить из плейлиста")
            del_btn.clicked.connect(lambda: self.remove_requested.emit(self.index))

            layout.addWidget(up_btn)
            layout.addWidget(down_btn)
            layout.addWidget(del_btn)

        thumb_url = str(video.get("thumbnail") or "").strip()
        if thumb_url and loader is not None:
            loader.image_loaded.connect(self._on_thumb_loaded)
            pm = loader.get(thumb_url)
            if pm:
                self._on_thumb_loaded(thumb_url, pm)

    def set_drop_indicator(self, zone: str | None) -> None:
        if self._drop_indicator != zone:
            self._drop_indicator = zone
            self.update()

    def _on_thumb_loaded(self, url: str, pixmap) -> None:
        if str(self.video.get("thumbnail") or "").strip() != url:
            return
        if pixmap is not None and not pixmap.isNull():
            scaled = pixmap.scaled(
                128,
                72,
                Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.thumb_lbl.setPixmap(scaled)

    def _can_start_drag_at(self, pos: QPoint) -> bool:
        if not self.editable:
            return False
        child = self.childAt(pos)
        while child is not None and child is not self:
            if isinstance(child, QPushButton):
                return False
            child = child.parentWidget()
        return True

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._can_start_drag_at(event.position().toPoint()):
            self._drag_start_pos = event.position().toPoint()
        else:
            self._drag_start_pos = None
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if (
            self.editable
            and self._drag_start_pos is not None
            and (event.buttons() & Qt.MouseButton.LeftButton)
        ):
            distance = (event.position().toPoint() - self._drag_start_pos).manhattanLength()
            if distance >= 4:
                self._drag_start_pos = None
                self._start_drag()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self._drag_start_pos = None
        super().mouseReleaseEvent(event)

    def _find_playlist_view(self) -> PlaylistViewWidget | None:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, PlaylistViewWidget):
                return parent
            parent = parent.parentWidget()
        return None

    def _start_drag(self) -> None:
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(MIME_PLAYLIST_ITEM_INDEX, str(self.index).encode("utf-8"))
        drag.setMimeData(mime)

        pixmap = QPixmap(self.size())
        pixmap.fill(Qt.GlobalColor.transparent)
        self.render(pixmap)

        semi = QPixmap(pixmap.size())
        semi.fill(Qt.GlobalColor.transparent)
        painter = QPainter(semi)
        painter.setOpacity(0.84)
        painter.drawPixmap(0, 0, pixmap)
        painter.end()

        drag.setPixmap(semi)
        drag.setHotSpot(QPoint(min(24, semi.width() // 2), min(24, semi.height() // 2)))
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            view = self._find_playlist_view()
            if view is not None:
                view.end_drag_visuals()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        if not self._drop_indicator:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#ff3b5c")))
        if self._drop_indicator == "top":
            painter.drawRoundedRect(QRectF(6, 0, max(1.0, self.width() - 12), 3), 1.5, 1.5)
        else:
            painter.drawRoundedRect(QRectF(6, max(0.0, self.height() - 3), max(1.0, self.width() - 12), 3), 1.5, 1.5)


class PlaylistViewWidget(QWidget):
    back_requested = Signal()
    play_playlist_requested = Signal(list, int, bool)  # items, start_index, shuffle
    channel_selected = Signal(dict)
    rename_requested = Signal(str, str)  # playlist_id, new_title
    delete_requested = Signal(str)  # playlist_id
    move_video_requested = Signal(str, int, int)  # playlist_id, from_idx, to_idx
    remove_video_requested = Signal(str, int)  # playlist_id, index
    save_to_local_requested = Signal(str, list, str)  # title, items, channel_name
    page_requested = Signal(int)  # page_num

    def __init__(self, loader: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self._playlist_id: str = ""
        self._title: str = ""
        self._channel_name: str = ""
        self._editable: bool = False
        self._is_system: bool = False
        self._items: list[dict] = []
        self._rows: list[PlaylistItemRow] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 4, 0, 0)
        root.setSpacing(10)

        top_bar = QHBoxLayout()
        self.back_btn = QPushButton("← Назад")
        self.back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back_btn.clicked.connect(self.back_requested.emit)
        top_bar.addWidget(self.back_btn)

        self.title_lbl = QLabel("Плейлист")
        self.title_lbl.setStyleSheet("font-size: 17px; font-weight: bold;")
        top_bar.addWidget(self.title_lbl, 1)

        self.rename_btn = QPushButton("✏ Переименовать")
        self.rename_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.rename_btn.clicked.connect(self._on_rename_clicked)
        top_bar.addWidget(self.rename_btn)

        self.delete_btn = QPushButton("🗑 Удалить")
        self.delete_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.delete_btn.clicked.connect(self._on_delete_clicked)
        top_bar.addWidget(self.delete_btn)

        self.save_local_btn = QPushButton("+ Сохранить к себе")
        self.save_local_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.save_local_btn.clicked.connect(
            lambda: self.save_to_local_requested.emit(self._title, list(self._items), self._channel_name)
        )
        top_bar.addWidget(self.save_local_btn)

        root.addLayout(top_bar)

        action_bar = QHBoxLayout()
        self.play_all_btn = QPushButton("▶ Воспроизвести всё")
        self.play_all_btn.setObjectName("primary")
        self.play_all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_all_btn.clicked.connect(
            lambda: self.play_playlist_requested.emit(list(self._items), 0, False)
        )

        self.shuffle_btn = QPushButton("🔀 Вперемешку")
        self.shuffle_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.shuffle_btn.clicked.connect(
            lambda: self.play_playlist_requested.emit(list(self._items), 0, True)
        )

        self.meta_lbl = QLabel("")
        self.meta_lbl.setObjectName("muted")

        action_bar.addWidget(self.play_all_btn)
        action_bar.addWidget(self.shuffle_btn)
        action_bar.addWidget(self.meta_lbl, 1)
        root.addLayout(action_bar)

        self.status_lbl = QLabel("")
        self.status_lbl.setObjectName("muted")
        root.addWidget(self.status_lbl)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.list_container = QWidget()
        self.list_layout = QVBoxLayout(self.list_container)
        self.list_layout.setContentsMargins(0, 0, 4, 0)
        self.list_layout.setSpacing(8)
        self.list_layout.addStretch(1)

        self._page_num: int = 1
        self._max_loaded_page: int = 1
        self._has_more_pages: bool = False
        self._page_loading: bool = False

        self.scroll.setWidget(self.list_container)
        self._scroll_margin_px = 48
        self._scroll_dir = 0  # -1 вверх, +1 вниз, 0 стоп
        self._scroll_step = 0
        self.scroll.setAcceptDrops(True)
        self.scroll.viewport().setAcceptDrops(True)
        self.scroll.viewport().installEventFilter(self)

        self._autoscroll_timer = QTimer(self)
        self._autoscroll_timer.setInterval(25)
        self._autoscroll_timer.timeout.connect(self._on_autoscroll_tick)
        root.addWidget(self.scroll, 1)

        self.pager_widget = QWidget(self)
        pager_layout = QHBoxLayout(self.pager_widget)
        pager_layout.setContentsMargins(0, 2, 0, 0)
        pager_layout.setSpacing(8)

        self.prev_page_btn = QPushButton("← Пред. стр.")
        self.prev_page_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_page_btn.clicked.connect(lambda: self._emit_page(-1))

        self.page_lbl = QLabel("Стр. 1")
        self.page_lbl.setObjectName("muted")

        self.next_page_btn = QPushButton("След. стр. →")
        self.next_page_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_page_btn.clicked.connect(lambda: self._emit_page(+1))

        pager_layout.addStretch(1)
        pager_layout.addWidget(self.prev_page_btn)
        pager_layout.addWidget(self.page_lbl)
        pager_layout.addWidget(self.next_page_btn)
        pager_layout.addStretch(1)
        self.pager_widget.hide()
        root.addWidget(self.pager_widget)

    def clear_drop_indicators(self) -> None:
        for row in self._rows:
            row.set_drop_indicator(None)

    def stop_autoscroll(self) -> None:
        self._scroll_dir = 0
        self._scroll_step = 0
        if hasattr(self, "_autoscroll_timer") and self._autoscroll_timer.isActive():
            self._autoscroll_timer.stop()

    def end_drag_visuals(self) -> None:
        self.stop_autoscroll()
        self.clear_drop_indicators()

    def _resolve_drop_target(self, viewport_pos: QPoint) -> tuple[int, str, int] | None:
        """
        По координате в viewport определяет:
        (индекс_строки_подсветки, зона_подсветки 'top'|'bottom', desired_insert_idx).
        Работает даже если курсор попал в промежуток между строками или ниже последней строки.
        """
        if not self._rows:
            return None

        container_pos = self.list_container.mapFrom(self.scroll.viewport(), viewport_pos)
        y = container_pos.y()

        for i, row in enumerate(self._rows):
            top = row.y()
            bottom = top + row.height()
            if y < top:
                return (i, "top", i)
            if top <= y <= bottom:
                mid = top + row.height() / 2.0
                if y < mid:
                    return (i, "top", i)
                return (i, "bottom", i + 1)

        last_idx = len(self._rows) - 1
        return (last_idx, "bottom", len(self._rows))

    def _update_drop_indicator_at(self, viewport_pos: QPoint) -> None:
        target = self._resolve_drop_target(viewport_pos)
        if target is None:
            self.clear_drop_indicators()
            return
        target_row_idx, zone, _ = target
        for i, row in enumerate(self._rows):
            row.set_drop_indicator(zone if i == target_row_idx else None)

    def _update_autoscroll_by_viewport_y(self, y: float) -> None:
        vp = self.scroll.viewport()
        h = vp.height()
        if h <= 0:
            self.stop_autoscroll()
            return

        margin = self._scroll_margin_px
        if y < margin:
            ratio = max(0.0, min(1.0, (margin - y) / margin))
            self._scroll_dir = -1
            self._scroll_step = max(5, int(5 + ratio * 16))
            if not self._autoscroll_timer.isActive():
                self._autoscroll_timer.start()
        elif y > h - margin:
            ratio = max(0.0, min(1.0, (y - (h - margin)) / margin))
            self._scroll_dir = 1
            self._scroll_step = max(5, int(5 + ratio * 16))
            if not self._autoscroll_timer.isActive():
                self._autoscroll_timer.start()
        else:
            self.stop_autoscroll()

    def _on_autoscroll_tick(self) -> None:
        if self._scroll_dir == 0 or self._scroll_step <= 0:
            self.stop_autoscroll()
            return
        bar = self.scroll.verticalScrollBar()
        new_val = bar.value() + self._scroll_dir * self._scroll_step
        clamped = max(bar.minimum(), min(bar.maximum(), new_val))
        if clamped != bar.value():
            bar.setValue(clamped)

        vp = self.scroll.viewport()
        local_pos = vp.mapFromGlobal(QCursor.pos())
        if vp.rect().contains(local_pos):
            self._update_drop_indicator_at(local_pos)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.scroll.viewport():
            ev_type = event.type()
            if ev_type in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                if self._editable and event.mimeData().hasFormat(MIME_PLAYLIST_ITEM_INDEX):
                    event.setDropAction(Qt.DropAction.MoveAction)
                    event.accept()
                    pos = event.position().toPoint()
                    self._update_autoscroll_by_viewport_y(event.position().y())
                    self._update_drop_indicator_at(pos)
                    return True
            elif ev_type == QEvent.Type.DragLeave:
                self.end_drag_visuals()
                return True
            elif ev_type == QEvent.Type.Drop:
                pos = event.position().toPoint()
                target = self._resolve_drop_target(pos)
                self.end_drag_visuals()

                if not self._editable or not event.mimeData().hasFormat(MIME_PLAYLIST_ITEM_INDEX):
                    event.ignore()
                    return True

                raw = bytes(event.mimeData().data(MIME_PLAYLIST_ITEM_INDEX)).decode("utf-8", errors="ignore")
                try:
                    from_idx = int(raw)
                except ValueError:
                    event.ignore()
                    return True

                event.setDropAction(Qt.DropAction.MoveAction)
                event.accept()

                if target is not None and self._rows:
                    _, _, desired_insert_idx = target
                    to_idx = desired_insert_idx - 1 if from_idx < desired_insert_idx else desired_insert_idx
                    to_idx = max(0, min(len(self._rows) - 1, to_idx))
                    if from_idx != to_idx:
                        self.move_video_requested.emit(self._playlist_id, from_idx, to_idx)
                return True
        return super().eventFilter(watched, event)

    def set_pagination_state(
        self,
        page_num: int,
        max_loaded_page: int,
        has_more: bool,
        loading: bool = False,
    ) -> None:
        self._page_num = max(1, int(page_num))
        self._max_loaded_page = max(self._page_num, int(max_loaded_page))
        self._has_more_pages = bool(has_more)
        self._page_loading = bool(loading)

        show_pager = (not self._editable) and (self._max_loaded_page > 1 or self._has_more_pages or self._page_loading)
        self.pager_widget.setVisible(show_pager)
        self.page_lbl.setText(f"Стр. {self._page_num}" + (" (загрузка…)" if self._page_loading else ""))
        self.prev_page_btn.setEnabled((not self._page_loading) and self._page_num > 1)
        self.next_page_btn.setEnabled(
            (not self._page_loading) and (self._page_num < self._max_loaded_page or self._has_more_pages)
        )

    def _emit_page(self, delta: int) -> None:
        if self._page_loading:
            return
        target = self._page_num + delta
        if target < 1:
            return
        if delta > 0 and target > self._max_loaded_page and not self._has_more_pages:
            return
        self.page_requested.emit(target)

    def set_playlist(
        self,
        title: str,
        items: list[dict],
        editable: bool = False,
        playlist_id: str = "",
        channel_name: str = "",
        loading: bool = False,
        is_system: bool = False,
    ) -> None:
        self._playlist_id = str(playlist_id or "")
        self._title = str(title or "Плейлист").strip()
        self._channel_name = str(channel_name or "").strip()
        self._editable = bool(editable)
        self._is_system = bool(is_system)
        self._items = [dict(x) for x in (items or []) if isinstance(x, dict)]

        can_manage_playlist = self._editable and bool(self._playlist_id) and not self._is_system
        self.title_lbl.setText(self._title)
        self.rename_btn.setVisible(can_manage_playlist)
        self.delete_btn.setVisible(can_manage_playlist)
        self.save_local_btn.setVisible(not self._editable and len(self._items) > 0)

        has_items = len(self._items) > 0
        self.play_all_btn.setEnabled(has_items)
        self.shuffle_btn.setEnabled(has_items)

        parts = [f"Видео: {len(self._items)}"]
        if self._channel_name:
            parts.append(f"Канал: {self._channel_name}")
        elif self._is_system:
            parts.append("Системный плейлист")
        elif self._editable:
            parts.append("Локальный плейлист")
        self.meta_lbl.setText(" • ".join(parts))

        if loading:
            self.status_lbl.setText("Загрузка видео плейлиста…")
        elif not has_items:
            self.status_lbl.setText("В этом плейлисте пока нет видео.")
        else:
            self.status_lbl.setText("")

        self._rebuild_rows()

    def _rebuild_rows(self) -> None:
        self.end_drag_visuals()
        self._rows.clear()
        while self.list_layout.count() > 1:
            item = self.list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        total = len(self._items)
        for idx, video in enumerate(self._items):
            row = PlaylistItemRow(
                index=idx,
                total_count=total,
                video=video,
                editable=self._editable,
                loader=self.loader,
                parent=self.list_container,
            )
            row.play_requested.connect(
                lambda i: self.play_playlist_requested.emit(list(self._items), i, False)
            )
            row.move_up_requested.connect(
                lambda i: self.move_video_requested.emit(self._playlist_id, i, i - 1)
            )
            row.move_down_requested.connect(
                lambda i: self.move_video_requested.emit(self._playlist_id, i, i + 1)
            )
            row.remove_requested.connect(
                lambda i: self.remove_video_requested.emit(self._playlist_id, i)
            )
            row.channel_requested.connect(self.channel_selected.emit)
            self._rows.append(row)
            self.list_layout.insertWidget(self.list_layout.count() - 1, row)

    def _on_rename_clicked(self) -> None:
        if not self._editable or not self._playlist_id or self._is_system:
            return
        new_name, ok = QInputDialog.getText(
            self,
            "Переименовать плейлист",
            "Новое название:",
            text=self._title,
        )
        if ok and new_name.strip():
            self.rename_requested.emit(self._playlist_id, new_name.strip())

    def _on_delete_clicked(self) -> None:
        if not self._editable or not self._playlist_id or self._is_system:
            return
        reply = QMessageBox.question(
            self,
            "Удалить плейлист",
            f"Удалить плейлист «{self._title}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self.delete_requested.emit(self._playlist_id)