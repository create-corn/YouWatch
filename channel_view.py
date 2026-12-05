from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
    QFrame,
    QGridLayout,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
)

from video_card import ImageLoader, VideoCardGrid, _AvatarWidget


class ChannelViewWidget(QWidget):
    """Страница канала: аватар, название, подписчики, кнопка подписки и вкладки Видео/Shorts/Плейлисты."""

    video_selected = Signal(dict)
    channel_selected = Signal(dict)
    playlist_selected = Signal(dict)
    add_to_playlist_requested = Signal(dict)
    watch_later_requested = Signal(dict)
    download_requested = Signal(dict)
    tab_requested = Signal(str)
    subscribe_toggled = Signal(dict)
    back_requested = Signal()
    page_requested = Signal(str, int)  # tab_key, page_num

    def __init__(self, loader: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self._avatar_url = ""
        self._channel_info: dict[str, Any] = {}
        self._is_subscribed = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        top_row = QHBoxLayout()
        self.back_btn = QPushButton("← Назад")
        self.back_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.back_btn.clicked.connect(self.back_requested.emit)
        top_row.addWidget(self.back_btn)
        top_row.addStretch(1)
        layout.addLayout(top_row)

        header = QHBoxLayout()
        header.setSpacing(14)

        self.avatar_widget = _AvatarWidget(channel_name="Y", parent=self)
        self.avatar_widget.setFixedSize(64, 64)
        header.addWidget(self.avatar_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        info_col = QVBoxLayout()
        info_col.setSpacing(3)

        self.name_label = QLabel("Канал")
        name_font = QFont(self.name_label.font())
        name_font.setPointSize(14)
        name_font.setBold(True)
        self.name_label.setFont(name_font)

        self.subs_label = QLabel("")
        self.subs_label.setObjectName("muted")

        info_col.addWidget(self.name_label)
        info_col.addWidget(self.subs_label)
        header.addLayout(info_col, 1)

        self.subscribe_btn = QPushButton("Подписаться")
        self.subscribe_btn.setObjectName("primary")
        self.subscribe_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.subscribe_btn.setMinimumWidth(135)
        self.subscribe_btn.clicked.connect(lambda: self.subscribe_toggled.emit(dict(self._channel_info)))
        header.addWidget(self.subscribe_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addLayout(header)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)

        self.tabs = QTabWidget()
        self._tab_keys = ["videos", "shorts", "playlists"]
        self._page_state: dict[str, dict[str, Any]] = {
            k: {"current": 1, "max_loaded": 1, "has_more": False, "loading": False}
            for k in self._tab_keys
        }

        self.videos_grid = VideoCardGrid(loader=self.loader, parent=self)
        self.videos_grid.video_selected.connect(self.video_selected.emit)
        self.videos_grid.channel_selected.connect(self.channel_selected.emit)
        self.videos_grid.add_to_playlist_requested.connect(self.add_to_playlist_requested.emit)
        self.videos_grid.watch_later_requested.connect(self.watch_later_requested.emit)
        self.videos_grid.download_requested.connect(self.download_requested.emit)
        self.tabs.addTab(self.videos_grid, "Видео")

        self.shorts_grid = VideoCardGrid(loader=self.loader, parent=self)
        self.shorts_grid.video_selected.connect(self.video_selected.emit)
        self.shorts_grid.channel_selected.connect(self.channel_selected.emit)
        self.shorts_grid.add_to_playlist_requested.connect(self.add_to_playlist_requested.emit)
        self.tabs.addTab(self.shorts_grid, "Shorts")

        self.playlists_grid = VideoCardGrid(loader=self.loader, parent=self)
        self.playlists_grid.video_selected.connect(self.playlist_selected.emit)
        self.playlists_grid.channel_selected.connect(self.channel_selected.emit)
        self.tabs.addTab(self.playlists_grid, "Плейлисты")

        self.tabs.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self.tabs, 1)

        pager_row = QHBoxLayout()
        pager_row.setContentsMargins(0, 2, 0, 0)
        pager_row.setSpacing(8)

        self.prev_page_btn = QPushButton("← Пред. стр.")
        self.prev_page_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_page_btn.setEnabled(False)
        self.prev_page_btn.clicked.connect(lambda: self._emit_page_delta(-1))

        self.page_info_label = QLabel("Стр. 1")
        self.page_info_label.setObjectName("muted")
        self.page_info_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.next_page_btn = QPushButton("След. стр. →")
        self.next_page_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_page_btn.setEnabled(False)
        self.next_page_btn.clicked.connect(lambda: self._emit_page_delta(+1))

        pager_row.addStretch(1)
        pager_row.addWidget(self.prev_page_btn)
        pager_row.addWidget(self.page_info_label)
        pager_row.addWidget(self.next_page_btn)
        pager_row.addStretch(1)
        layout.addLayout(pager_row)

        self.loader.image_loaded.connect(self._on_image_loaded)

    def reset_pagination(self) -> None:
        for k in self._tab_keys:
            self._page_state[k] = {"current": 1, "max_loaded": 1, "has_more": False, "loading": False}
        self._sync_pager_ui()

    def set_tab_loading(self, tab_key: str, page_num: int, message: str = "Загрузка страницы…") -> None:
        st = self._page_state.get(tab_key)
        if not st:
            return
        st["loading"] = True
        st["current"] = page_num
        if tab_key == self.current_tab_key():
            self.grid_for_tab(tab_key).set_empty_message(message)
        self._sync_pager_ui()

    def set_tab_page(self, tab_key: str, items: list[dict[str, Any]], page_num: int, has_more: bool) -> None:
        st = self._page_state.get(tab_key)
        if not st:
            return
        st["loading"] = False
        st["current"] = max(1, int(page_num))
        st["max_loaded"] = max(int(st["max_loaded"]), st["current"])
        st["has_more"] = bool(has_more)

        grid = self.grid_for_tab(tab_key)
        if items:
            grid.set_videos(items)
        else:
            grid.set_empty_message(
                "На этой странице больше нет элементов." if st["current"] > 1 else "В этом разделе пока нет элементов."
            )
        if tab_key == self.current_tab_key():
            self._sync_pager_ui()

    def get_tab_state(self, tab_key: str) -> dict[str, Any]:
        return dict(self._page_state.get(tab_key) or {"current": 1, "max_loaded": 1, "has_more": False, "loading": False})

    def _emit_page_delta(self, delta: int) -> None:
        tab_key = self.current_tab_key()
        st = self._page_state.get(tab_key)
        if not st or st.get("loading"):
            return
        target_page = int(st["current"]) + delta
        if target_page < 1:
            return
        if delta > 0 and target_page > int(st["max_loaded"]) and not st.get("has_more"):
            return
        self.page_requested.emit(tab_key, target_page)

    def _sync_pager_ui(self) -> None:
        tab_key = self.current_tab_key()
        st = self._page_state.get(tab_key) or {"current": 1, "max_loaded": 1, "has_more": False, "loading": False}
        cur = int(st["current"])
        max_loaded = int(st["max_loaded"])
        has_more = bool(st["has_more"])
        loading = bool(st["loading"])

        self.page_info_label.setText(f"Стр. {cur}" + (" (загрузка…)" if loading else ""))
        self.prev_page_btn.setEnabled((not loading) and cur > 1)
        can_go_next = (not loading) and (cur < max_loaded or has_more)
        self.next_page_btn.setEnabled(can_go_next)

    def current_tab_key(self) -> str:
        idx = self.tabs.currentIndex()
        if 0 <= idx < len(self._tab_keys):
            return self._tab_keys[idx]
        return "videos"

    def grid_for_tab(self, tab_key: str) -> VideoCardGrid:
        return {
            "videos": self.videos_grid,
            "shorts": self.shorts_grid,
            "playlists": self.playlists_grid,
        }.get(tab_key, self.videos_grid)

    def set_channel(self, info: dict[str, Any], subscribed: bool) -> None:
        self._channel_info = dict(info or {})
        ch_name = str(self._channel_info.get("channel") or "Канал").strip()
        subs_text = str(self._channel_info.get("subscribers_text") or "").strip()
        self._avatar_url = str(self._channel_info.get("avatar_url") or "").strip()

        self.name_label.setText(ch_name)
        self.subs_label.setText(subs_text)
        self.subs_label.setVisible(bool(subs_text))

        self.avatar_widget.channel_name = ch_name
        self.avatar_widget.setPixmap(None)
        if self._avatar_url:
            pm = self.loader.get(self._avatar_url)
            if pm:
                self.avatar_widget.setPixmap(pm)
        self.avatar_widget.update()

        self.set_subscribed(subscribed)

        self.tabs.blockSignals(True)
        self.tabs.setCurrentIndex(0)
        self.tabs.blockSignals(False)

        self.videos_grid.set_empty_message("Загрузка видео…")
        self.shorts_grid.set_empty_message("Откройте вкладку «Shorts» для загрузки.")
        self.playlists_grid.set_empty_message("Откройте вкладку «Плейлисты» для загрузки.")

    def update_profile_info(self, extra: dict[str, Any]) -> None:
        if not isinstance(extra, dict):
            return
        self._channel_info.update({k: v for k, v in extra.items() if v})
        ch_name = str(self._channel_info.get("channel") or "").strip()
        if ch_name and ch_name not in ("Канал", "Неизвестный канал", "—"):
            self.name_label.setText(ch_name)
            self.avatar_widget.channel_name = ch_name
        subs_text = str(self._channel_info.get("subscribers_text") or "").strip()
        if subs_text:
            self.subs_label.setText(subs_text)
            self.subs_label.setVisible(True)
        new_avatar = str(self._channel_info.get("avatar_url") or "").strip()
        if new_avatar and new_avatar != self._avatar_url:
            self._avatar_url = new_avatar
            pm = self.loader.get(self._avatar_url)
            if pm:
                self.avatar_widget.setPixmap(pm)
        self.avatar_widget.update()

    def set_subscribed(self, subscribed: bool) -> None:
        self._is_subscribed = bool(subscribed)
        if self._is_subscribed:
            self.subscribe_btn.setText("✓ Вы подписаны")
            self.subscribe_btn.setObjectName("")
        else:
            self.subscribe_btn.setText("Подписаться")
            self.subscribe_btn.setObjectName("primary")
        self.subscribe_btn.style().unpolish(self.subscribe_btn)
        self.subscribe_btn.style().polish(self.subscribe_btn)

    def _on_tab_changed(self, index: int) -> None:
        if 0 <= index < len(self._tab_keys):
            self.tab_requested.emit(self._tab_keys[index])

    def _on_image_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._avatar_url:
            self.avatar_widget.setPixmap(pixmap)


class _SubscriptionChannelCard(QFrame):
    """Карточка подписанного канала: аватарка, имя канала, кол-во подписчиков."""

    clicked = Signal(dict)
    unsubscribe_clicked = Signal(dict)

    def __init__(self, channel_info: dict[str, Any], loader: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.channel_info = dict(channel_info or {})
        self.loader = loader
        self._avatar_url = str(self.channel_info.get("avatar_url") or "").strip()

        self.setObjectName("ytVideoCard")
        self.setMinimumWidth(260)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(12)

        ch_name = str(self.channel_info.get("channel") or "Канал").strip()
        self.avatar = _AvatarWidget(channel_name=ch_name, parent=self)
        self.avatar.setFixedSize(48, 48)
        layout.addWidget(self.avatar, 0, Qt.AlignmentFlag.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(3)

        self.name_lbl = QLabel(ch_name)
        name_font = QFont(self.name_lbl.font())
        name_font.setBold(True)
        name_font.setPointSize(11)
        self.name_lbl.setFont(name_font)
        text_col.addWidget(self.name_lbl)

        subs_text = str(self.channel_info.get("subscribers_text") or "").strip() or "Подписчики не указаны"
        self.subs_lbl = QLabel(subs_text)
        self.subs_lbl.setObjectName("muted")
        text_col.addWidget(self.subs_lbl)

        layout.addLayout(text_col, 1)

        self.unsub_btn = QPushButton("✓")
        self.unsub_btn.setFixedSize(32, 32)
        self.unsub_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.unsub_btn.setToolTip("Отписаться от канала")
        self.unsub_btn.clicked.connect(lambda: self.unsubscribe_clicked.emit(dict(self.channel_info)))
        layout.addWidget(self.unsub_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self.loader.image_loaded.connect(self._on_image_loaded)
        if self._avatar_url:
            pm = self.loader.get(self._avatar_url)
            if pm:
                self.avatar.setPixmap(pm)

    def _on_image_loaded(self, url: str, pixmap: QPixmap) -> None:
        if url == self._avatar_url:
            self.avatar.setPixmap(pixmap)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.pos()):
            self.clicked.emit(dict(self.channel_info))
        super().mouseReleaseEvent(event)


class SubscriptionsGridWidget(QScrollArea):
    """Адаптивная сетка карточек подписанных каналов."""

    channel_selected = Signal(dict)
    unsubscribe_requested = Signal(dict)

    def __init__(self, loader: ImageLoader, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.loader = loader
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

        self._container = QWidget()
        self._grid = QGridLayout(self._container)
        self._grid.setContentsMargins(4, 4, 4, 8)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(12)
        self.setWidget(self._container)

        self._cards: list[_SubscriptionChannelCard] = []
        self._empty_label: QLabel | None = None
        self._cols = 3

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

    def set_channels(self, channels: list[dict[str, Any]]) -> None:
        self.clear()
        if not channels:
            return
        for ch in channels:
            card = _SubscriptionChannelCard(ch, loader=self.loader, parent=self._container)
            card.clicked.connect(self.channel_selected.emit)
            card.unsubscribe_clicked.connect(self.unsubscribe_requested.emit)
            self._cards.append(card)
        self._relayout(force=True)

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