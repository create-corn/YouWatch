from __future__ import annotations

import random
import sys
import time
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, QRectF, QThread, Qt, QTimer, Signal, QUrl, QProcess
from PySide6.QtGui import QActionGroup, QBrush, QColor, QCursor, QKeySequence, QPainter, QShortcut, QPixmap, QIcon
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QApplication, QFrame, QGraphicsOpacityEffect,
    QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPushButton, QSizePolicy,
    QSlider, QStackedWidget, QTabWidget,
    QToolTip, QVBoxLayout, QWidget,
    QInputDialog, QScrollArea, QDialog
)

from app_player import EmbeddedMpvPlayer
from channel_view import ChannelViewWidget, SubscriptionsGridWidget
from history_store import HistoryStore
from styles import DARK, LIGHT
from subscriptions_store import SubscriptionsStore
from video_card import ImageLoader, VideoCardGrid
from playback_progress import PlaybackProgressStore
from playlist_view import PlaylistViewWidget
from downloader import DownloadOptionsDialog, VideoDownloadJob
from playlists_store import (
    PLAYLIST_DOWNLOADS,
    PLAYLIST_LIKED,
    PLAYLIST_WATCH_LATER,
    PlaylistsStore,
)
from workers import (
    ChannelInfoWorker,
    ChannelProfileWorker,
    ChaptersAndSponsorWorker,
    QualityWorker,
    RecommendationsWorker,
    SearchWorker,
    SubtitlesWorker,
    PlaylistItemsWorker,
    clean_error_text,
    extract_youtube_id,
)

SPEED_OPTIONS = [0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0]
IDLE_TIMEOUT_MS = 2500
SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".lrc"}
CHANNEL_PAGE_SIZE = 24
PLAYLIST_PAGE_SIZE = 50


def get_resource_path(relative_path: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        base_dir = Path(sys._MEIPASS)
    else:
        base_dir = Path(__file__).resolve().parent
    return base_dir / relative_path


def _delete_downloaded_media_and_subs(video_path: Path) -> None:
    if not video_path.name:
        return
    try:
        if video_path.is_file():
            video_path.unlink(missing_ok=True)
    except OSError:
        pass

    parent_dir = video_path.parent
    if not parent_dir.is_dir():
        return

    target_stem = video_path.stem.lower()
    for candidate in parent_dir.iterdir():
        if not candidate.is_file():
            continue
        if candidate.suffix.lower() in SUBTITLE_EXTS and candidate.stem.lower().startswith(target_stem):
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                pass


def fmt_time(seconds: float) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "00:00"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


def normalize_direct_url(text: str) -> str | None:
    raw = (text or "").strip()
    lower = raw.lower()
    if not lower.startswith(("http://", "https://", "www.", "youtube.com/", "youtu.be/")):
        return None
    if not lower.startswith(("http://", "https://")):
        return "https://" + raw
    return raw


def _with_fallback_thumb(entries: list[dict]) -> list[dict]:
    result: list[dict] = []
    for e in entries:
        item = dict(e)
        if not str(item.get("thumbnail") or "").strip():
            vid = str(item.get("id") or "").strip() or extract_youtube_id(str(item.get("url") or ""))
            if vid and len(vid) == 11:
                item["thumbnail"] = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        result.append(item)
    return result


class TimelineSlider(QSlider):
    def __init__(self, orientation=Qt.Orientation.Horizontal, parent=None):
        super().__init__(orientation, parent)
        self.buffer_value = 0
        self.sponsor_segments: list[tuple[float, float, str]] = []
        self.duration_sec: float = 1.0

    def setBufferValue(self, value: int) -> None:
        self.buffer_value = max(0, value)
        self.update()

    def setSponsorSegments(self, segments: list[dict], duration_sec: float) -> None:
        self.sponsor_segments = [
            (float(s["start"]), float(s["end"]), str(s.get("color") or "#00d400"))
            for s in (segments or [])
            if isinstance(s, dict) and "start" in s and "end" in s
        ]
        self.duration_sec = max(1.0, float(duration_sec or 1.0))
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        groove_height = 6
        y_offset = (self.height() - groove_height) / 2
        groove_rect = QRectF(10, y_offset, max(1.0, self.width() - 20), groove_height)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#2a2e39")))
        painter.drawRoundedRect(groove_rect, 3, 3)

        max_val = self.maximum() if self.maximum() > 0 else 1
        if self.buffer_value > 0:
            buf_w = groove_rect.width() * min(self.buffer_value, max_val) / max_val
            painter.setBrush(QBrush(QColor("#4a5265")))
            painter.drawRoundedRect(
                QRectF(groove_rect.x(), groove_rect.y(), buf_w, groove_rect.height()),
                3,
                3,
            )

        prog_w = groove_rect.width() * self.value() / max_val
        painter.setBrush(QBrush(QColor("#ff0033")))
        painter.drawRoundedRect(
            QRectF(groove_rect.x(), groove_rect.y(), prog_w, groove_rect.height()),
            3,
            3,
        )

        if self.sponsor_segments and self.duration_sec > 0:
            for start, end, color_hex in self.sponsor_segments:
                x1 = groove_rect.x() + (start / self.duration_sec) * groove_rect.width()
                x2 = groove_rect.x() + (end / self.duration_sec) * groove_rect.width()
                seg_rect = QRectF(x1, groove_rect.y(), max(3.0, x2 - x1), groove_rect.height())
                painter.setBrush(QBrush(QColor(color_hex)))
                painter.drawRect(seg_rect)


class PipWindow(QWidget):
    closed_requested = Signal()
    expand_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(
            None,
            Qt.WindowType.Window | Qt.WindowType.WindowStaysOnTopHint,
        )
        self.setWindowTitle("YouWatch — PiP")
        self.resize(420, 236)
        self.setMinimumSize(240, 135)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.video_layout = QVBoxLayout()
        self.video_layout.setContentsMargins(0, 0, 0, 0)
        self.video_layout.setSpacing(0)
        layout.addLayout(self.video_layout, 1)

    def closeEvent(self, event) -> None:
        self.closed_requested.emit()
        super().closeEvent(event)


class YouWatchWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("YouWatch (NEW)")
        self.resize(1120, 720)
        self.setMinimumSize(780, 500)
        self._pre_fullscreen_geometry = None

        self.theme = "dark"
        self.incognito = False
        self.is_paused = False
        self.is_muted: bool = False
        self._is_playing_local = False
        self.selected_max_height: int | None = 1080
        self.selected_speed: float = 1.0
        self.selected_subtitle: dict | None = None
        self.selected_audio_id: int | None = None
        self.auto_skip_sponsors: bool = True
        self.chapters: list[dict] = []
        self.sponsor_segments: list[dict] = []
        self._recommendations_loaded_once = False
        self._space_held: bool = False
        self._space_boost_active: bool = False
        self._speed_before_hold: float = 1.0
        self._space_was_paused_before_hold: bool = False
        self._space_hold_timer = QTimer(self)
        self._space_hold_timer.setSingleShot(True)
        self._space_hold_timer.setInterval(250)
        self._space_hold_timer.timeout.connect(self._activate_space_2x_boost)

        self._mouse_in_video = False
        self._cursor_hidden = False
        self._controls_visible = True

        self.history_store = HistoryStore()
        self.subs_store = SubscriptionsStore()
        self.progress_store = PlaybackProgressStore()
        self.player: EmbeddedMpvPlayer | None = None
        self.search_worker: SearchWorker | None = None
        self.recs_worker: RecommendationsWorker | None = None
        self.quality_worker: QualityWorker | None = None
        self.subtitles_worker: SubtitlesWorker | None = None
        self.meta_worker: ChaptersAndSponsorWorker | None = None
        self.channel_info_worker: ChannelInfoWorker | None = None
        self.player_channel_worker: ChannelInfoWorker | None = None
        self.channel_profile_worker: ChannelProfileWorker | None = None
        self._used_rec_seed_keys: set[str] = set()
        self._pip_window: PipWindow | None = None
        self._is_pip_active: bool = False
        self._pending_direct_url: str | None = None
        self._pending_channel_url: str | None = None
        self._current_video_meta: dict = {}
        self._active_channel_info: dict = {}
        self._last_page_before_channel: QWidget | None = None
        self._current_play_url: str = ""
        self._last_playback_pos: float = 0.0
        self._last_playback_dur: float = 0.0
        self._pending_resume_pos: float = 0.0
        self._resume_attempts: int = 0
        self._play_generation: int = 0
        self._manual_seek_target: float | None = None
        self._manual_seek_guard_until: float = 0.0
        self._resume_done_gen: int = 0
        self._active_downloads: list[VideoDownloadJob] = []
        self._resolved_channel_urls: set[str] = set()
        self._active_search_query: str = ""
        self._search_next_start_index: int = 1
        self._search_append_mode: bool = False
        self._search_page_size: int = 12
        self._retired_threads: list[QThread] = []
        self._channel_info_cache: dict[str, dict] = {}
        self._channel_inflight_urls: set[str] = set()
        self._channel_done_urls: set[str] = set()
        self._grid_channel_queues: dict[int, list[str]] = {}
        self._active_channel_grid: VideoCardGrid | None = None

        self.audio_only_mode: bool = False
        self._audio_cover_source_pixmap: QPixmap | None = None

        self._progress_save_timer = QTimer(self)
        self._progress_save_timer.setInterval(4000)
        self._progress_save_timer.timeout.connect(self._save_current_playback_position)

        self.playlists_store = PlaylistsStore()
        self.playlist_items_worker: PlaylistItemsWorker | None = None
        self._active_playlist_id: str = ""
        self._active_playlist_editable: bool = False
        self._last_page_before_playlist: QWidget | None = None
        self._channel_pages_cache: dict[str, dict[int, tuple[list[dict], bool]]] = {
            k: {} for k in ("videos", "shorts", "playlists")
        }
        self._ext_playlist_url: str = ""
        self._ext_playlist_pages: dict[int, tuple[list[dict], bool]] = {}

        self._starting_from_queue = False
        self._play_queue: list[dict] = []
        self._queue_index: int = -1
        self._queue_shuffle: bool = False
        self._auto_advance_enabled: bool = True
        self._last_finished_track_key: str = ""
        self.repeat_mode: str = "off"  # "off" | "video" | "playlist"
        self._is_playing_playlist: bool = False
        self._repeat_handled_track_key: str = ""

        self.image_loader = ImageLoader(self)
        self._build_ui()
        self._build_settings_menu()
        self._setup_controls_behavior()
        self._refresh_history_lists()
        self._refresh_subscriptions_page()
        self._refresh_home_recommendations(force=True)

        if QApplication.instance() is not None:
            QApplication.instance().installEventFilter(self)

        for digit in range(10):
            key = getattr(Qt.Key, f"Key_{digit}")
            sc = QShortcut(QKeySequence(key), self, activated=lambda d=digit: self._seek_to_percent(d * 10))
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)

        for seq, cb in (
            (QKeySequence("F"), self._toggle_fullscreen),
            (QKeySequence("Escape"), self._exit_fullscreen),
            (QKeySequence("M"), self._toggle_mute),
            (QKeySequence(Qt.Key.Key_Left), lambda: self._seek_by(-5.0)),
            (QKeySequence(Qt.Key.Key_Right), lambda: self._seek_by(5.0)),
            (QKeySequence(Qt.Key.Key_Up), lambda: self._change_volume_by(5)),
            (QKeySequence(Qt.Key.Key_Down), lambda: self._change_volume_by(-5)),
        ):
            sc = QShortcut(seq, self, activated=cb)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._apply_theme()
        self._sync_repeat_button_state()

    def _retire_thread(self, thread: QThread | None) -> None:
        if thread is None:
            return
        try:
            thread.disconnect()
        except Exception:
            pass
        if thread not in self._retired_threads:
            self._retired_threads.append(thread)

        def _cleanup(t=thread) -> None:
            if t in self._retired_threads:
                self._retired_threads.remove(t)
            t.deleteLater()

        if thread.isRunning():
            thread.finished.connect(_cleanup)
            if hasattr(thread, "cancel"):
                thread.cancel()
        else:
            _cleanup()

    def _build_ui(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)
        self.main_layout = QVBoxLayout(root)
        self.main_layout.setContentsMargins(16, 14, 16, 14)
        self.main_layout.setSpacing(10)

        self.top_bar_widget = QWidget()
        top_bar = QHBoxLayout(self.top_bar_widget)
        top_bar.setContentsMargins(0, 0, 0, 0)
        top_bar.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Введите поисковый запрос или вставьте ссылку на видео…")
        self.search_input.returnPressed.connect(self._on_search_submitted)

        self.search_button = QPushButton("🔍 Найти")
        self.search_button.setObjectName("primary")
        self.search_button.clicked.connect(self._on_search_submitted)

        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.hide()
        self.cancel_button.clicked.connect(self._cancel_search)

        self.incognito_btn = QPushButton("🕶 Инкогнито: Выкл")
        self.incognito_btn.setCheckable(True)
        self.incognito_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.incognito_btn.clicked.connect(self._toggle_incognito)

        self.theme_button = QPushButton("☼ / ☾")
        self.theme_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.theme_button.clicked.connect(self._toggle_theme)

        top_bar.addWidget(self.search_input, 1)
        top_bar.addWidget(self.search_button)
        top_bar.addWidget(self.cancel_button)
        top_bar.addWidget(self.incognito_btn)
        top_bar.addWidget(self.theme_button)
        self.main_layout.addWidget(self.top_bar_widget)

        self.nav_bar_widget = QWidget()
        nav_layout = QHBoxLayout(self.nav_bar_widget)
        nav_layout.setContentsMargins(0, 0, 0, 0)
        nav_layout.setSpacing(8)

        self.home_nav_btn = QPushButton("🏠 Главное")
        self.home_nav_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.home_nav_btn.clicked.connect(self._open_home_page)

        self.results_nav_btn = QPushButton("📋 Результаты")
        self.results_nav_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.results_nav_btn.hide()
        self.results_nav_btn.clicked.connect(self._open_results_page)

        self.subs_nav_btn = QPushButton("⭐ Подписки")
        self.subs_nav_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.subs_nav_btn.clicked.connect(self._open_subscriptions_page)

        self.history_nav_btn = QPushButton("🕒 История")
        self.history_nav_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.history_nav_btn.clicked.connect(self._open_history_page)

        self.playlists_nav_btn = QPushButton("📂 Плейлисты")
        self.playlists_nav_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.playlists_nav_btn.clicked.connect(self._open_playlists_page)

        nav_layout.addWidget(self.home_nav_btn)
        nav_layout.addWidget(self.results_nav_btn)
        nav_layout.addWidget(self.subs_nav_btn)
        nav_layout.addWidget(self.history_nav_btn)
        nav_layout.addWidget(self.playlists_nav_btn)
        nav_layout.addStretch(1)
        self.main_layout.addWidget(self.nav_bar_widget)

        self.pages = QStackedWidget()
        self.main_layout.addWidget(self.pages, 1)

        self.mini_player_bar = self._build_mini_player_bar()
        self.mini_player_bar.hide()
        self.main_layout.addWidget(self.mini_player_bar)

        self.home_page = self._build_home_page()
        self.results_page = self._build_results_page()
        self.subs_page = self._build_subscriptions_page()
        self.history_page = self._build_history_page()
        self.channel_page = self._build_channel_page()
        self.player_page = self._build_player_page()
        self.playlists_page = self._build_playlists_page()
        self.playlist_detail_view = PlaylistViewWidget(loader=self.image_loader, parent=self)
        self.playlist_detail_view.back_requested.connect(self._leave_playlist_detail)
        self.playlist_detail_view.play_playlist_requested.connect(self.play_playlist)
        self.playlist_detail_view.channel_selected.connect(self._on_channel_clicked)
        self.playlist_detail_view.rename_requested.connect(self._rename_playlist)
        self.playlist_detail_view.delete_requested.connect(self._delete_playlist)
        self.playlist_detail_view.move_video_requested.connect(self._move_playlist_video)
        self.playlist_detail_view.remove_video_requested.connect(self._remove_playlist_video)
        self.playlist_detail_view.save_to_local_requested.connect(self._save_external_playlist)
        self.playlist_detail_view.page_requested.connect(self._on_playlist_page_requested)

        self.pages.addWidget(self.home_page)
        self.pages.addWidget(self.results_page)
        self.pages.addWidget(self.subs_page)
        self.pages.addWidget(self.history_page)
        self.pages.addWidget(self.channel_page)
        self.pages.addWidget(self.player_page)
        self.pages.addWidget(self.playlists_page)
        self.pages.addWidget(self.playlist_detail_view)
        self.pages.setCurrentWidget(self.home_page)

    def _build_home_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        self.home_status_label = QLabel("Главное")
        self.home_status_label.setObjectName("muted")

        self.refresh_recs_btn = QPushButton("↻ Обновить рекомендации")
        self.refresh_recs_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.refresh_recs_btn.clicked.connect(lambda: self._refresh_home_recommendations(force=True))

        header.addWidget(self.home_status_label, 1)
        header.addWidget(self.refresh_recs_btn)
        layout.addLayout(header)

        self.home_recs_grid = VideoCardGrid(loader=self.image_loader, parent=page)
        self.home_recs_grid.video_selected.connect(
            lambda v: self.play_video(v["url"], source="app", meta=v)
        )
        self.home_recs_grid.channel_selected.connect(self._on_channel_clicked)
        self.home_recs_grid.add_to_playlist_requested.connect(self._add_video_to_playlist_dialog_or_menu)
        self.home_recs_grid.watch_later_requested.connect(self._on_video_watch_later_requested)
        self.home_recs_grid.download_requested.connect(self._on_video_download_requested)
        layout.addWidget(self.home_recs_grid, 1)

        bottom_bar = QHBoxLayout()
        bottom_bar.addStretch(1)
        self.load_more_recs_btn = QPushButton("⬇ Загрузить ещё")
        self.load_more_recs_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.load_more_recs_btn.hide()
        self.load_more_recs_btn.clicked.connect(
            lambda: self._refresh_home_recommendations(force=True, append=True)
        )
        bottom_bar.addWidget(self.load_more_recs_btn)
        bottom_bar.addStretch(1)
        layout.addLayout(bottom_bar)

        self.status_label = QLabel("")
        self.status_label.setObjectName("muted")
        layout.addWidget(self.status_label)
        return page

    def _build_results_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        self.results_status = QLabel("")
        self.results_status.setObjectName("muted")
        layout.addWidget(self.results_status)

        self.results_grid = VideoCardGrid(loader=self.image_loader, parent=page)
        self.results_grid.video_selected.connect(
            lambda v: self.play_video(v["url"], source="app", meta=v)
        )
        self.results_grid.channel_selected.connect(self._on_channel_clicked)
        self.results_grid.add_to_playlist_requested.connect(self._add_video_to_playlist_dialog_or_menu)
        self.results_grid.watch_later_requested.connect(self._on_video_watch_later_requested)
        self.results_grid.download_requested.connect(self._on_video_download_requested)
        layout.addWidget(self.results_grid, 1)

        bottom_bar = QHBoxLayout()
        bottom_bar.addStretch(1)
        self.load_more_results_btn = QPushButton("⬇ Загрузить ещё")
        self.load_more_results_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.load_more_results_btn.hide()
        self.load_more_results_btn.clicked.connect(self._load_more_search_results)
        bottom_bar.addWidget(self.load_more_results_btn)
        bottom_bar.addStretch(1)
        layout.addLayout(bottom_bar)

        return page

    def _build_subscriptions_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        self.subs_status_label = QLabel("Мои подписки")
        self.subs_status_label.setObjectName("muted")
        header.addWidget(self.subs_status_label, 1)
        layout.addLayout(header)

        self.subs_channels_grid = SubscriptionsGridWidget(loader=self.image_loader, parent=page)
        self.subs_channels_grid.channel_selected.connect(self._on_channel_clicked)
        self.subs_channels_grid.unsubscribe_requested.connect(self._toggle_channel_subscription)
        layout.addWidget(self.subs_channels_grid, 1)
        return page

    def _build_history_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)

        self._history_selection_mode = False

        header = QHBoxLayout()
        title_lbl = QLabel("История просмотров")

        self.history_select_btn = QPushButton("☑ Выбрать")
        self.history_select_btn.setCheckable(True)
        self.history_select_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.history_select_btn.clicked.connect(self._toggle_history_selection_mode)

        self.history_delete_selected_btn = QPushButton("🗑 Удалить выбранные (0)")
        self.history_delete_selected_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.history_delete_selected_btn.setEnabled(False)
        self.history_delete_selected_btn.hide()
        self.history_delete_selected_btn.clicked.connect(self._delete_selected_history_items)

        clear_btn = QPushButton("🗑 Очистить историю")
        clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        clear_btn.clicked.connect(self._clear_history)

        header.addWidget(title_lbl)
        header.addStretch(1)
        header.addWidget(self.history_select_btn)
        header.addWidget(self.history_delete_selected_btn)
        header.addWidget(clear_btn)
        layout.addLayout(header)

        self.history_tabs = QTabWidget()
        self.history_tabs.currentChanged.connect(self._on_history_tab_changed)

        self.app_history_grid = VideoCardGrid(loader=self.image_loader, parent=page)
        self.app_history_grid.set_history_mode(True)
        self.app_history_grid.video_selected.connect(
            lambda v: self.play_video(v["url"], source="app", meta=v)
        )
        self.app_history_grid.channel_selected.connect(self._on_channel_clicked)
        self.app_history_grid.add_to_playlist_requested.connect(self._add_video_to_playlist_dialog_or_menu)
        self.app_history_grid.watch_later_requested.connect(self._on_video_watch_later_requested)
        self.app_history_grid.download_requested.connect(self._on_video_download_requested)
        self.app_history_grid.delete_requested.connect(
            lambda v: self._delete_history_videos("app", [v])
        )
        self.app_history_grid.selection_count_changed.connect(self._on_history_selection_changed)
        self.history_tabs.addTab(self.app_history_grid, "В приложении")

        self.link_history_grid = VideoCardGrid(loader=self.image_loader, parent=page)
        self.link_history_grid.set_history_mode(True)
        self.link_history_grid.video_selected.connect(
            lambda v: self.play_video(v["url"], source="link", meta=v)
        )
        self.link_history_grid.channel_selected.connect(self._on_channel_clicked)
        self.link_history_grid.add_to_playlist_requested.connect(self._add_video_to_playlist_dialog_or_menu)
        self.link_history_grid.watch_later_requested.connect(self._on_video_watch_later_requested)
        self.link_history_grid.download_requested.connect(self._on_video_download_requested)
        self.link_history_grid.delete_requested.connect(
            lambda v: self._delete_history_videos("link", [v])
        )
        self.link_history_grid.selection_count_changed.connect(self._on_history_selection_changed)
        self.history_tabs.addTab(self.link_history_grid, "С ссылок")

        layout.addWidget(self.history_tabs, 1)
        return page

    def _build_channel_page(self) -> ChannelViewWidget:
        view = ChannelViewWidget(loader=self.image_loader, parent=self)
        view.video_selected.connect(lambda v: self.play_video(v["url"], source="app", meta=v))
        view.channel_selected.connect(self._on_channel_clicked)
        view.tab_requested.connect(self._on_channel_tab_requested)
        view.subscribe_toggled.connect(self._toggle_channel_subscription)
        view.back_requested.connect(self._leave_channel_page)
        view.playlist_selected.connect(self._open_channel_playlist)
        view.add_to_playlist_requested.connect(self._add_video_to_playlist_dialog_or_menu)
        view.watch_later_requested.connect(self._on_video_watch_later_requested)
        view.download_requested.connect(self._on_video_download_requested)
        view.page_requested.connect(self._on_channel_page_requested)
        return view

    def _build_player_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        self.video_container = QWidget()
        self.video_container.setMouseTracking(True)
        self.video_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._player_video_grid = QGridLayout(self.video_container)
        self._player_video_grid.setContentsMargins(0, 0, 0, 0)

        self.video_frame = QFrame()
        self.video_frame.setObjectName("videoArea")
        self.video_frame.setMouseTracking(True)
        self._player_video_grid.addWidget(self.video_frame, 0, 0)

        self.controls_panel = QWidget(self.video_container)
        self.controls_panel.setObjectName("videoControlsOverlay")
        self.controls_panel.setMouseTracking(True)
        self.controls_panel.setStyleSheet("""
            QWidget#videoControlsOverlay {
                background-color: rgba(15, 17, 22, 225);
                border-radius: 9px;
            }
            QWidget#videoControlsOverlay QPushButton {
                background-color: rgba(55, 59, 69, 230);
                border: none;
                border-radius: 7px;
                color: white;
                padding: 7px 10px;
            }
            QWidget#videoControlsOverlay QPushButton:hover {
                background-color: rgba(85, 90, 105, 240);
            }
            QWidget#videoControlsOverlay QLabel {
                color: white;
            }
        """)

        self.audio_cover_overlay = QFrame(self.video_container)
        self.audio_cover_overlay.setObjectName("audioOnlyOverlay")
        self.audio_cover_overlay.setMouseTracking(True)
        self.audio_cover_overlay.setStyleSheet("""
            QFrame#audioOnlyOverlay {
                background-color: #10131a;
            }
        """)
        cover_layout = QVBoxLayout(self.audio_cover_overlay)
        cover_layout.setContentsMargins(24, 24, 24, 64)
        cover_layout.setSpacing(12)
        cover_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.audio_cover_badge = QLabel("🎵 АУДИО-РЕЖИМ (ВИДЕО ОТКЛЮЧЕНО)")
        self.audio_cover_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_cover_badge.setStyleSheet(
            "color: #a8b3cf; font-size: 12px; font-weight: bold; letter-spacing: 1px;"
        )

        self.audio_cover_label = QLabel()
        self.audio_cover_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_cover_label.setMinimumSize(240, 135)

        self.audio_cover_title = QLabel("")
        self.audio_cover_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.audio_cover_title.setWordWrap(True)
        self.audio_cover_title.setStyleSheet("color: white; font-size: 15px; font-weight: bold;")

        cover_layout.addWidget(self.audio_cover_badge)
        cover_layout.addWidget(self.audio_cover_label)
        cover_layout.addWidget(self.audio_cover_title)

        self._player_video_grid.addWidget(self.audio_cover_overlay, 0, 0)
        self.audio_cover_overlay.hide()
        self.controls_panel.raise_()

        panel_layout = QHBoxLayout(self.controls_panel)
        panel_layout.setContentsMargins(10, 7, 10, 7)
        panel_layout.setSpacing(8)

        self.prev_track_btn = QPushButton("⏮")
        self.prev_track_btn.setFixedWidth(36)
        self.prev_track_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.prev_track_btn.setToolTip("Предыдущее видео в плейлисте")
        self.prev_track_btn.clicked.connect(self._play_prev_in_queue)

        self.next_track_btn = QPushButton("⏭")
        self.next_track_btn.setFixedWidth(36)
        self.next_track_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.next_track_btn.setToolTip("Следующее видео в плейлисте")
        self.next_track_btn.clicked.connect(self._play_next_in_queue)

        self.repeat_btn = QPushButton("🔁 Выкл")
        self.repeat_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.repeat_btn.clicked.connect(self._cycle_repeat_mode)

        self.pause_btn = QPushButton("Ⅱ")
        self.pause_btn.setFixedWidth(40)
        self.pause_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pause_btn.clicked.connect(self._toggle_pause)

        stop_btn = QPushButton("■")
        stop_btn.setFixedWidth(40)
        stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        stop_btn.clicked.connect(lambda: self._stop_video(switch_page=True))

        self.seek_slider = TimelineSlider(Qt.Orientation.Horizontal, self)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setMouseTracking(True)
        self.seek_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.seek_slider.sliderReleased.connect(self._seek_from_slider)
        self.seek_slider.sliderMoved.connect(self._show_seek_tooltip)

        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setMinimumWidth(108)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.time_label.setStyleSheet("background-color: rgba(15, 17, 22, 225); border-radius: 5px; padding: 3px 6px;")

        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(80)
        self.vol_slider.setMaximumWidth(95)
        self.vol_slider.setMouseTracking(True)
        self.vol_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol_slider.setStyleSheet("background-color: rgba(15, 17, 22, 225); border-radius: 5px; padding: 2px 4px;")
        self.vol_slider.valueChanged.connect(self._change_volume)

        self.vol_label = QLabel("80%")
        self.vol_label.setMinimumWidth(42)
        self.vol_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.vol_label.setStyleSheet("background-color: rgba(15, 17, 22, 225); border-radius: 5px; padding: 3px 6px;")

        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setFixedWidth(40)
        self.settings_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.settings_btn.setToolTip("Настройки видео")
        self.settings_btn.clicked.connect(self._open_settings_menu)

        self.fullscreen_btn = QPushButton("⛶")
        self.fullscreen_btn.setFixedWidth(40)
        self.fullscreen_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.fullscreen_btn.setToolTip("Полноэкранный режим (F)")
        self.fullscreen_btn.clicked.connect(self._toggle_fullscreen)

        self.pip_btn = QPushButton("PiP")
        self.pip_btn.setFixedWidth(44)
        self.pip_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.pip_btn.setToolTip("Поверх окон (Picture-in-Picture)")
        self.pip_btn.clicked.connect(self._toggle_pip)

        self.audio_mode_btn = QPushButton("🎵 Аудио")
        self.audio_mode_btn.setCheckable(True)
        self.audio_mode_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.audio_mode_btn.setToolTip("Аудио-режим: отключить рендер видео, оставить только звук")
        self.audio_mode_btn.clicked.connect(self._toggle_audio_only_mode)

        panel_layout.addWidget(self.prev_track_btn)
        panel_layout.addWidget(self.next_track_btn)
        panel_layout.addWidget(self.repeat_btn)
        panel_layout.addWidget(self.pause_btn)
        panel_layout.addWidget(stop_btn)
        panel_layout.addWidget(self.seek_slider, 1)
        panel_layout.addWidget(self.time_label)
        panel_layout.addWidget(self.vol_slider)
        panel_layout.addWidget(self.vol_label)
        panel_layout.addWidget(self.settings_btn)
        panel_layout.addWidget(self.fullscreen_btn)
        panel_layout.addWidget(self.audio_mode_btn)
        panel_layout.addWidget(self.pip_btn)

        self._player_video_grid.addWidget(self.controls_panel, 0, 0, alignment=Qt.AlignmentFlag.AlignBottom)
        layout.addWidget(self.video_container, 1)

        self.player_meta_bar = QFrame()
        self.player_meta_bar.setObjectName("playerMetaBar")
        meta_outer = QVBoxLayout(self.player_meta_bar)
        meta_outer.setContentsMargins(4, 4, 4, 4)
        meta_outer.setSpacing(8)

        self.player_title_label = QLabel("Название видео")
        self.player_title_label.setWordWrap(True)
        self.player_title_label.setStyleSheet("font-size: 16px; font-weight: bold;")
        meta_outer.addWidget(self.player_title_label)

        channel_row = QHBoxLayout()
        channel_row.setContentsMargins(0, 0, 0, 0)
        channel_row.setSpacing(10)

        self.player_avatar_label = QLabel()
        self.player_avatar_label.setFixedSize(40, 40)
        self.player_avatar_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.player_avatar_label.setStyleSheet("border-radius: 20px; background-color: rgba(120, 120, 140, 60);")
        channel_row.addWidget(self.player_avatar_label)

        ch_text_col = QVBoxLayout()
        ch_text_col.setContentsMargins(0, 0, 0, 0)
        ch_text_col.setSpacing(2)

        self.player_channel_btn = QPushButton("Канал")
        self.player_channel_btn.setFlat(True)
        self.player_channel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.player_channel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.player_channel_btn.setStyleSheet("text-align: left; font-weight: bold; padding: 0;")
        self.player_channel_btn.clicked.connect(self._open_current_video_channel)

        self.player_subs_label = QLabel("")
        self.player_subs_label.setObjectName("muted")
        self.player_subs_label.setStyleSheet("font-size: 12px;")
        self.player_subs_label.hide()

        ch_text_col.addWidget(self.player_channel_btn)
        ch_text_col.addWidget(self.player_subs_label)
        channel_row.addLayout(ch_text_col)

        self.player_sub_btn = QPushButton("Подписаться")
        self.player_sub_btn.setObjectName("primary")
        self.player_sub_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.player_sub_btn.clicked.connect(self._toggle_current_video_subscription)
        channel_row.addWidget(self.player_sub_btn)

        channel_row.addStretch(1)
        self.player_like_btn = QPushButton("👍 Лайк")
        self.player_like_btn.setCheckable(True)
        self.player_like_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.player_like_btn.setStyleSheet("""
            QPushButton {
                padding: 6px 12px;
                border-radius: 7px;
            }
            QPushButton:checked {
                background-color: #d93848;
                color: #ffffff;
                border: 1px solid #ff5c6c;
                font-weight: bold;
            }
        """)
        self.player_like_btn.clicked.connect(self._toggle_current_video_like)
        channel_row.addWidget(self.player_like_btn)

        self.player_watch_later_btn = QPushButton("🕒 Смотреть позже")
        self.player_watch_later_btn.setCheckable(True)
        self.player_watch_later_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.player_watch_later_btn.clicked.connect(self._toggle_current_video_watch_later)
        channel_row.addWidget(self.player_watch_later_btn)

        self.player_download_btn = QPushButton("⬇ Скачать")
        self.player_download_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.player_download_btn.clicked.connect(
            lambda: self._start_download_flow(getattr(self, "_current_video_meta", None))
        )
        channel_row.addWidget(self.player_download_btn)

        self.add_to_playlist_btn = QPushButton("+ В плейлист")
        self.add_to_playlist_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_to_playlist_btn.clicked.connect(self._open_add_to_playlist_menu)
        channel_row.addWidget(self.add_to_playlist_btn)
        meta_outer.addLayout(channel_row)
        layout.addWidget(self.player_meta_bar)

        return page

    def _build_mini_player_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("miniPlayerBar")
        bar.setFrameShape(QFrame.Shape.StyledPanel)

        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(12)

        self.mini_video_slot = QWidget()
        self.mini_video_slot.setFixedSize(192, 108)
        self.mini_video_layout = QVBoxLayout(self.mini_video_slot)
        self.mini_video_layout.setContentsMargins(0, 0, 0, 0)
        self.mini_video_layout.setSpacing(0)

        self.mini_audio_badge = QLabel("🎵 Аудио-режим", self.mini_video_slot)
        self.mini_audio_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.mini_audio_badge.setStyleSheet(
            "background-color: #10131a; color: #e6ecf8; font-weight: bold; font-size: 13px;"
        )
        self.mini_audio_badge.setGeometry(0, 0, 192, 108)
        self.mini_audio_badge.hide()

        layout.addWidget(self.mini_video_slot)

        info_col = QVBoxLayout()
        info_col.setContentsMargins(0, 0, 0, 0)
        info_col.setSpacing(4)

        title = str(self._current_video_meta.get("title") or "Воспроизведение").strip()
        channel = str(self._current_video_meta.get("channel") or "").strip()

        self.mini_title_btn = QPushButton(title)
        self.mini_title_btn.setFlat(True)
        self.mini_title_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mini_title_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mini_title_btn.setStyleSheet("text-align: left; font-weight: bold; padding: 0;")
        self.mini_title_btn.clicked.connect(self._expand_from_mini_player)

        self.mini_channel_label = QLabel(channel)
        self.mini_channel_label.setObjectName("muted")
        self.mini_channel_label.setVisible(bool(channel))

        info_col.addWidget(self.mini_title_btn)
        info_col.addWidget(self.mini_channel_label)
        info_col.addStretch(1)
        layout.addLayout(info_col, 1)

        self.mini_pause_btn = QPushButton("▶" if self.is_paused else "Ⅱ")
        self.mini_pause_btn.setFixedSize(36, 36)
        self.mini_pause_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mini_pause_btn.clicked.connect(self._toggle_pause)

        self.mini_expand_btn = QPushButton("⤢")
        self.mini_expand_btn.setFixedSize(36, 36)
        self.mini_expand_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mini_expand_btn.setToolTip("Развернуть плеер")
        self.mini_expand_btn.clicked.connect(self._expand_from_mini_player)

        self.mini_close_btn = QPushButton("✕")
        self.mini_close_btn.setFixedSize(36, 36)
        self.mini_close_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.mini_close_btn.setToolTip("Остановить и закрыть мини-плеер")
        self.mini_close_btn.clicked.connect(lambda: self._stop_video(switch_page=False))

        layout.addWidget(self.mini_pause_btn)
        layout.addWidget(self.mini_expand_btn)
        layout.addWidget(self.mini_close_btn)
        return bar

    def _build_playlists_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)

        header = QHBoxLayout()
        self.playlists_status_label = QLabel("Мои плейлисты")
        self.playlists_status_label.setObjectName("muted")

        create_btn = QPushButton("+ Создать плейлист")
        create_btn.setObjectName("primary")
        create_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        create_btn.clicked.connect(self._prompt_create_playlist)

        header.addWidget(self.playlists_status_label, 1)
        header.addWidget(create_btn)
        layout.addLayout(header)

        self.playlists_scroll = QScrollArea()
        self.playlists_scroll.setWidgetResizable(True)
        self.playlists_scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.playlists_list_widget = QWidget()
        self.playlists_list_layout = QVBoxLayout(self.playlists_list_widget)
        self.playlists_list_layout.setContentsMargins(0, 0, 4, 0)
        self.playlists_list_layout.setSpacing(8)
        self.playlists_list_layout.addStretch(1)

        self.playlists_scroll.setWidget(self.playlists_list_widget)
        layout.addWidget(self.playlists_scroll, 1)
        return page

    def _current_history_bucket_and_grid(self) -> tuple[str, VideoCardGrid]:
        if self.history_tabs.currentIndex() == 0:
            return "app", self.app_history_grid
        return "link", self.link_history_grid

    def _toggle_history_selection_mode(self, checked: bool) -> None:
        self._history_selection_mode = bool(checked)
        self.history_select_btn.setText("Отмена" if self._history_selection_mode else "☑ Выбрать")
        self.history_delete_selected_btn.setVisible(self._history_selection_mode)
        if not self._history_selection_mode:
            self.history_delete_selected_btn.setEnabled(False)
            self.history_delete_selected_btn.setText("🗑 Удалить выбранные (0)")

        for grid in (self.app_history_grid, self.link_history_grid):
            grid.set_selection_mode(self._history_selection_mode)

    def _on_history_tab_changed(self, _index: int) -> None:
        if not hasattr(self, "history_delete_selected_btn"):
            return
        if self._history_selection_mode:
            _, grid = self._current_history_bucket_and_grid()
            self._on_history_selection_changed(len(grid.get_selected_videos()))

    def _on_history_selection_changed(self, count: int) -> None:
        if not hasattr(self, "history_delete_selected_btn"):
            return
        self.history_delete_selected_btn.setText(f"🗑 Удалить выбранные ({count})")
        self.history_delete_selected_btn.setEnabled(count > 0)

    def _delete_selected_history_items(self) -> None:
        bucket, grid = self._current_history_bucket_and_grid()
        selected = grid.get_selected_videos()
        if not selected:
            return
        self._delete_history_videos(bucket, selected)

    @staticmethod
    def _history_entry_full_key(item: dict) -> tuple[str, str, str]:
        u = str(item.get("url") or "").strip()
        i = str(item.get("id") or item.get("video_id") or "").strip()
        ident = i or u
        t = str(item.get("title") or "").strip()
        w = str(item.get("watched_at") or "").strip()
        return (ident, t, w)

    @staticmethod
    def _history_entry_short_key(item: dict) -> tuple[str, str]:
        u = str(item.get("url") or "").strip()
        i = str(item.get("id") or item.get("video_id") or "").strip()
        ident = i or u
        t = str(item.get("title") or "").strip()
        return (ident, t)

    def _delete_history_videos(self, bucket: str, videos: list[dict]) -> None:
        if not videos:
            return

        target_full_keys = {
            self._history_entry_full_key(v)
            for v in videos
            if isinstance(v, dict) and str(v.get("watched_at") or "").strip()
        }
        target_short_keys = {
            self._history_entry_short_key(v)
            for v in videos
            if isinstance(v, dict)
        }

        items = self.history_store.get_items(bucket)
        kept: list[dict] = []
        removed_any = False

        for item in items:
            if not isinstance(item, dict):
                continue
            f_key = self._history_entry_full_key(item)
            s_key = self._history_entry_short_key(item)
            matched = False
            if f_key[2] and f_key in target_full_keys:
                matched = True
            elif not f_key[2] and s_key in target_short_keys:
                matched = True

            if matched:
                removed_any = True
                continue
            kept.append(item)

        if removed_any:
            if hasattr(self.history_store, "set_items"):
                self.history_store.set_items(bucket, kept)
            elif isinstance(getattr(self.history_store, "data", None), dict):
                self.history_store.data[bucket] = kept
                if hasattr(self.history_store, "save"):
                    self.history_store.save()
            elif isinstance(getattr(self.history_store, "_data", None), dict):
                self.history_store._data[bucket] = kept
                if hasattr(self.history_store, "_save"):
                    self.history_store._save()

            self._recommendations_loaded_once = False
            self._refresh_history_lists()
            if self._history_selection_mode:
                self._toggle_history_selection_mode(False)
            self._used_rec_seed_keys.clear()
            self.statusBar().showMessage(
                "Удалено из истории" if len(videos) == 1 else f"Удалено записей: {len(videos)}",
                2500,
            )

    def _set_like_button_checked(self, checked: bool) -> None:
        btn = getattr(self, "player_like_btn", None)
        if btn is None:
            return
        btn.blockSignals(True)
        btn.setChecked(bool(checked))
        btn.setText("👍 В понравившихся" if checked else "👍 Лайк")
        btn.blockSignals(False)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        btn.update()

    def _sync_player_playlist_buttons(self, video: dict | None = None) -> None:
        target = video if video is not None else getattr(self, "_current_video_meta", None)
        has_video = bool(isinstance(target, dict) and (target.get("url") or target.get("id")))

        for btn in (
            getattr(self, "player_like_btn", None),
            getattr(self, "player_watch_later_btn", None),
            getattr(self, "player_download_btn", None),
        ):
            if btn is not None:
                btn.setEnabled(has_video)

        is_liked = has_video and self.playlists_store.has_video(PLAYLIST_LIKED, target)
        self._set_like_button_checked(is_liked)

        if hasattr(self, "player_watch_later_btn"):
            self.player_watch_later_btn.setChecked(
                has_video and self.playlists_store.has_video(PLAYLIST_WATCH_LATER, target)
            )

    @staticmethod
    def _seed_unique_key(entry: dict) -> str:
        url = str(entry.get("url") or "").strip()
        vid = str(entry.get("id") or "").strip() or extract_youtube_id(url)
        return vid or url

    def _collect_history_pool(self) -> list[dict]:
        combined_history = self.history_store.get_items("app") + self.history_store.get_items("link")
        pool: list[dict] = []
        seen_keys: set[str] = set()
        for entry in combined_history:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "").strip()
            if not url:
                continue
            key = self._seed_unique_key(entry)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            pool.append(entry)
        return pool

    def _collect_current_rec_pool(self) -> list[dict]:
        cards = getattr(self.home_recs_grid, "_cards", None)
        if isinstance(cards, list) and cards:
            return [
                dict(card.video)
                for card in cards
                if isinstance(getattr(card, "video", None), dict)
                and str(card.video.get("url") or "").strip()
            ]
        return []

    def _pick_seeds_for_recommendations(self, limit: int = 5, append: bool = False) -> list[dict]:
        history_pool = self._collect_history_pool()
        if not history_pool:
            return []

        if not append:
            sample_size = min(limit, len(history_pool))
            chosen = random.sample(history_pool, k=sample_size)
            self._used_rec_seed_keys = {
                self._seed_unique_key(x) for x in chosen if self._seed_unique_key(x)
            }
            return chosen

        unused_history = [
            x for x in history_pool
            if self._seed_unique_key(x) not in self._used_rec_seed_keys
        ]
        if not unused_history:
            return []

        take_hist = min(limit, len(unused_history))
        chosen = random.sample(unused_history, k=take_hist)
        for item in chosen:
            k = self._seed_unique_key(item)
            if k:
                self._used_rec_seed_keys.add(k)
        return chosen

    def _toggle_current_video_like(self) -> None:
        video = getattr(self, "_current_video_meta", None)
        if not video:
            return
        added = self.playlists_store.toggle_video(PLAYLIST_LIKED, video)
        self._set_like_button_checked(added)
        self._refresh_playlists_page()

    def _toggle_current_video_watch_later(self) -> None:
        video = getattr(self, "_current_video_meta", None)
        if not video:
            return
        added = self.playlists_store.toggle_video(PLAYLIST_WATCH_LATER, video)
        if hasattr(self, "player_watch_later_btn"):
            self.player_watch_later_btn.setChecked(added)
        self._refresh_playlists_page()

    def _add_current_video_to_downloads(self) -> None:
        video = getattr(self, "_current_video_meta", None)
        if not video:
            return
        self.playlists_store.add_video(PLAYLIST_DOWNLOADS, video)
        self._refresh_playlists_page()
        if hasattr(self, "statusBar"):
            self.statusBar().showMessage("Добавлено в «Загрузки»", 3000)

    def _start_download_flow(self, video: dict | None) -> None:
        if not isinstance(video, dict) or not (video.get("url") or video.get("webpage_url")):
            return

        tracks = []
        cur_url = str(self._current_video_meta.get("url") or "").strip()
        vid_url = str(video.get("url") or video.get("webpage_url") or "").strip()
        if self.player is not None and cur_url and cur_url == vid_url:
            tracks = list(getattr(self.player, "audio_tracks", []) or [])

        dlg = DownloadOptionsDialog(video=video, audio_tracks=tracks, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            self._sync_player_playlist_buttons()
            return

        opts = dlg.get_options()
        dl_playlist = self.playlists_store.get_by_id(PLAYLIST_DOWNLOADS) or {}
        existing_items = list(dl_playlist.get("items") or [])

        if not hasattr(self, "_active_downloads"):
            self._active_downloads: list[VideoDownloadJob] = []

        job = VideoDownloadJob(
            video=video,
            options=opts,
            existing_download_items=existing_items,
            parent=self,
        )
        self._active_downloads.append(job)
        job.status_changed.connect(lambda msg: self.statusBar().showMessage(msg, 4000))
        job.finished_download.connect(
            lambda ok, item, msg, j=job: self._on_download_job_finished(j, ok, item, msg)
        )
        job.start()

    def _on_download_job_finished(
        self,
        job: VideoDownloadJob,
        success: bool,
        downloaded_item: dict,
        message: str,
    ) -> None:
        if hasattr(self, "_active_downloads") and job in self._active_downloads:
            self._active_downloads.remove(job)
        job.deleteLater()

        if success and downloaded_item:
            self.playlists_store.add_video(PLAYLIST_DOWNLOADS, downloaded_item, allow_duplicates=True)
            self._refresh_playlists_page()
            if self._active_playlist_id == PLAYLIST_DOWNLOADS:
                pl = self.playlists_store.get_by_id(PLAYLIST_DOWNLOADS)
                if pl:
                    self.playlist_detail_view.set_playlist(
                        title=pl["title"],
                        items=pl["items"],
                        editable=True,
                        playlist_id=pl["id"],
                        is_system=True,
                    )
            self._sync_player_playlist_buttons()

        self.statusBar().showMessage(message, 4500)

    def _on_video_watch_later_requested(self, video: dict) -> None:
        if not isinstance(video, dict):
            return
        self.playlists_store.toggle_video(PLAYLIST_WATCH_LATER, video)
        self._sync_player_playlist_buttons()
        self._refresh_playlists_page()

    def _on_video_download_requested(self, video: dict) -> None:
        if not isinstance(video, dict):
            return
        self._start_download_flow(video)

    def _open_playlists_page(self) -> None:
        self._enter_mini_player_if_active()
        self._refresh_playlists_page()
        self.pages.setCurrentWidget(self.playlists_page)

    def _refresh_playlists_page(self) -> None:
        while self.playlists_list_layout.count() > 1:
            item = self.playlists_list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        playlists = self.playlists_store.get_all()
        if not playlists:
            self.playlists_status_label.setText("У вас пока нет плейлистов.")
            empty_lbl = QLabel("Нажмите «+ Создать плейлист», чтобы собрать свою подборку.")
            empty_lbl.setObjectName("muted")
            self.playlists_list_layout.insertWidget(0, empty_lbl)
            return

        self.playlists_status_label.setText(f"Плейлистов: {len(playlists)}")
        for pl in playlists:
            pid = str(pl.get("id") or "")
            title = str(pl.get("title") or "Плейлист")
            count = len(pl.get("items") or [])
            is_system = bool(pl.get("system"))

            card = QFrame()
            card.setFrameShape(QFrame.Shape.StyledPanel)
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 10, 12, 10)
            row.setSpacing(10)

            open_btn = QPushButton(f"📂 {title}  ({count})")
            open_btn.setFlat(True)
            open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            open_btn.setStyleSheet("text-align: left; font-weight: bold; font-size: 14px;")
            open_btn.clicked.connect(lambda checked=False, p_id=pid: self._open_local_playlist(p_id))

            play_btn = QPushButton("▶")
            play_btn.setFixedSize(34, 34)
            play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            play_btn.setEnabled(count > 0)
            play_btn.clicked.connect(lambda checked=False, p_id=pid: self._play_local_playlist_by_id(p_id, False))

            ren_btn = QPushButton("✏")
            ren_btn.setFixedSize(34, 34)
            ren_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            ren_btn.clicked.connect(lambda checked=False, p_id=pid, t=title: self._prompt_rename_playlist(p_id, t))

            del_btn = QPushButton("🗑")
            del_btn.setFixedSize(34, 34)
            del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            del_btn.clicked.connect(lambda checked=False, p_id=pid, t=title: self._prompt_delete_playlist(p_id, t))

            ren_btn.setVisible(not is_system)
            del_btn.setVisible(not is_system)

            row.addWidget(open_btn, 1)
            row.addWidget(play_btn)
            row.addWidget(ren_btn)
            row.addWidget(del_btn)
            self.playlists_list_layout.insertWidget(self.playlists_list_layout.count() - 1, card)

    def _prompt_create_playlist(self) -> dict | None:
        name, ok = QInputDialog.getText(self, "Новый плейлист", "Название плейлиста:")
        if not ok or not name.strip():
            return None
        created = self.playlists_store.create_playlist(name.strip())
        self._refresh_playlists_page()
        self.statusBar().showMessage(f"Создан плейлист «{created['title']}»", 2500)
        return created

    def _prompt_rename_playlist(self, playlist_id: str, old_title: str) -> None:
        name, ok = QInputDialog.getText(self, "Переименовать плейлист", "Новое название:", text=old_title)
        if ok and name.strip():
            self._rename_playlist(playlist_id, name.strip())

    def _rename_playlist(self, playlist_id: str, new_title: str) -> None:
        if self.playlists_store.rename_playlist(playlist_id, new_title):
            self._refresh_playlists_page()
            if self._active_playlist_id == playlist_id and self._active_playlist_editable:
                pl = self.playlists_store.get_by_id(playlist_id)
                if pl:
                    self.playlist_detail_view.set_playlist(
                        title=pl["title"],
                        items=pl["items"],
                        editable=True,
                        playlist_id=pl["id"],
                    )
            self.statusBar().showMessage("Плейлист переименован", 2500)

    def _prompt_delete_playlist(self, playlist_id: str, title: str) -> None:
        ans = QMessageBox.question(
            self,
            "Удалить плейлист",
            f"Удалить плейлист «{title}»?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._delete_playlist(playlist_id)

    def _delete_playlist(self, playlist_id: str) -> None:
        if self.playlists_store.delete_playlist(playlist_id):
            self._refresh_playlists_page()
            if self._active_playlist_id == playlist_id:
                self._leave_playlist_detail()
            self.statusBar().showMessage("Плейлист удалён", 2500)

    def _open_local_playlist(self, playlist_id: str) -> None:
        pl = self.playlists_store.get_by_id(playlist_id)
        if not pl:
            return
        if self.pages.currentWidget() not in (self.playlist_detail_view, self.player_page):
            self._last_page_before_playlist = self.pages.currentWidget()
        self._active_playlist_id = pl["id"]
        self._active_playlist_editable = True
        self.playlist_detail_view.set_playlist(
            title=pl["title"],
            items=pl["items"],
            editable=True,
            playlist_id=pl["id"],
        )
        self.pages.setCurrentWidget(self.playlist_detail_view)

    def _play_local_playlist_by_id(self, playlist_id: str, shuffle: bool = False) -> None:
        pl = self.playlists_store.get_by_id(playlist_id)
        if pl and pl.get("items"):
            self.play_playlist(pl["items"], start_index=0, shuffle=shuffle)

    def _move_playlist_video(self, playlist_id: str, from_idx: int, to_idx: int) -> None:
        if self.playlists_store.move_video(playlist_id, from_idx, to_idx):
            pl = self.playlists_store.get_by_id(playlist_id)
            if pl and self._active_playlist_id == playlist_id:
                self.playlist_detail_view.set_playlist(
                    title=pl["title"],
                    items=pl["items"],
                    editable=True,
                    playlist_id=pl["id"],
                )
            self._refresh_playlists_page()

    def _remove_playlist_video(self, playlist_id: str, index: int) -> None:
        if playlist_id == PLAYLIST_DOWNLOADS:
            pl_before = self.playlists_store.get_by_id(playlist_id)
            items_before = (pl_before or {}).get("items") or []
            if 0 <= index < len(items_before):
                local_path_str = str(items_before[index].get("local_path") or "").strip()
                if local_path_str:
                    _delete_downloaded_media_and_subs(Path(local_path_str))

        if self.playlists_store.remove_video(playlist_id, index):
            pl = self.playlists_store.get_by_id(playlist_id)
            if pl and self._active_playlist_id == playlist_id:
                self.playlist_detail_view.set_playlist(
                    title=pl["title"],
                    items=pl["items"],
                    editable=True,
                    playlist_id=pl["id"],
                    is_system=self.playlists_store.is_system_playlist(pl["id"]),
                )
            self._refresh_playlists_page()

    def _save_external_playlist(self, title: str, items: list[dict], channel_name: str) -> None:
        created = self.playlists_store.save_external_playlist(title, items, channel_name=channel_name)
        self._refresh_playlists_page()
        self.statusBar().showMessage(f"Сохранено в «{created['title']}» ({len(created['items'])} видео)", 3000)

    def _leave_playlist_detail(self) -> None:
        if self.playlist_items_worker and self.playlist_items_worker.isRunning():
            self.playlist_items_worker.blockSignals(True)
            self.playlist_items_worker.cancel()
        target = self._last_page_before_playlist
        if target is None or target in (self.playlist_detail_view, self.player_page):
            target = self.playlists_page
        self.pages.setCurrentWidget(target)

    def _open_channel_playlist(self, playlist_meta: dict) -> None:
        pl_url = str(playlist_meta.get("url") or "").strip()
        if not pl_url:
            return
        title = str(playlist_meta.get("title") or "Плейлист канала").strip()
        ch_name = str(playlist_meta.get("channel") or self._active_channel_info.get("channel") or "").strip()

        if self.pages.currentWidget() not in (self.playlist_detail_view, self.player_page):
            self._last_page_before_playlist = self.pages.currentWidget()
        self._enter_mini_player_if_active()

        self._active_playlist_id = ""
        self._active_playlist_editable = False
        self._ext_playlist_url = pl_url
        self._ext_playlist_pages = {}
        self.playlist_detail_view.set_playlist(
            title=title,
            items=[],
            editable=False,
            channel_name=ch_name,
            loading=True,
        )
        self.playlist_detail_view.set_pagination_state(1, 1, False, loading=True)
        self.pages.setCurrentWidget(self.playlist_detail_view)
        self._start_playlist_page_load(pl_url, fallback_title=title, channel_name=ch_name, page_num=1)

    def _on_playlist_page_requested(self, page_num: int) -> None:
        if not self._ext_playlist_url:
            return
        page_num = max(1, int(page_num))
        if page_num in self._ext_playlist_pages:
            items, has_more = self._ext_playlist_pages[page_num]
            max_loaded = max(self._ext_playlist_pages.keys())
            self.playlist_detail_view.set_playlist(
                title=self.playlist_detail_view._title,
                items=items,
                editable=False,
                channel_name=self.playlist_detail_view._channel_name,
                loading=False,
            )
            self.playlist_detail_view.set_pagination_state(page_num, max_loaded, has_more, loading=False)
            return

        max_loaded = max(self._ext_playlist_pages.keys(), default=page_num)
        self.playlist_detail_view.set_pagination_state(
            page_num,
            max_loaded,
            self.playlist_detail_view._has_more_pages,
            loading=True,
        )
        self._start_playlist_page_load(
            self._ext_playlist_url,
            fallback_title=self.playlist_detail_view._title,
            channel_name=self.playlist_detail_view._channel_name,
            page_num=page_num,
        )

    def _start_playlist_page_load(
        self,
        pl_url: str,
        fallback_title: str,
        channel_name: str,
        page_num: int,
    ) -> None:
        if self.playlist_items_worker and self.playlist_items_worker.isRunning():
            self.playlist_items_worker.blockSignals(True)
            self.playlist_items_worker.cancel()

        start_index = (max(1, int(page_num)) - 1) * PLAYLIST_PAGE_SIZE + 1
        self.playlist_items_worker = PlaylistItemsWorker(
            playlist_url=pl_url,
            fallback_title=fallback_title,
            fallback_channel=channel_name,
            limit=PLAYLIST_PAGE_SIZE,
            start_index=start_index,
            page_num=page_num,
            parent=self,
        )
        self.playlist_items_worker.playlist_page_ready.connect(
            lambda resolved_title, items, p_num, has_more, ch=channel_name: self._on_playlist_page_ready(
                resolved_title, items, p_num, has_more, ch
            )
        )
        self.playlist_items_worker.failed.connect(
            lambda err: self.playlist_detail_view.status_lbl.setText(f"Ошибка загрузки: {clean_error_text(err)}")
        )
        self.playlist_items_worker.start()

    def _on_playlist_page_ready(
        self,
        resolved_title: str,
        items: list[dict],
        page_num: int,
        has_more: bool,
        channel_name: str,
    ) -> None:
        self._ext_playlist_pages[page_num] = (list(items or []), bool(has_more))
        max_loaded = max(self._ext_playlist_pages.keys())
        self.playlist_detail_view.set_playlist(
            title=resolved_title or self.playlist_detail_view._title,
            items=items or [],
            editable=False,
            channel_name=channel_name,
            loading=False,
        )
        self.playlist_detail_view.set_pagination_state(page_num, max_loaded, bool(has_more), loading=False)

    def _open_add_to_playlist_menu(self) -> None:
        if not self._current_video_meta or not self._current_video_meta.get("url"):
            return
        menu = QMenu(self)
        playlists = self.playlists_store.get_all()
        for pl in playlists:
            pid = str(pl.get("id") or "")
            ptitle = str(pl.get("title") or "Плейлист")
            act = menu.addAction(f"📂 {ptitle} ({len(pl.get('items') or [])})")
            act.triggered.connect(lambda checked=False, p_id=pid, t=ptitle: self._add_current_video_to_playlist(p_id, t))

        if playlists:
            menu.addSeparator()
        new_act = menu.addAction("+ Новый плейлист…")
        new_act.triggered.connect(self._create_playlist_and_add_current_video)

        pos = self.add_to_playlist_btn.mapToGlobal(self.add_to_playlist_btn.rect().bottomLeft())
        menu.popup(pos)

    def _add_current_video_to_playlist(self, playlist_id: str, playlist_title: str) -> None:
        added = self.playlists_store.add_video(playlist_id, self._current_video_meta)
        self._refresh_playlists_page()
        if self._active_playlist_id == playlist_id and self._active_playlist_editable:
            pl = self.playlists_store.get_by_id(playlist_id)
            if pl:
                self.playlist_detail_view.set_playlist(
                    title=pl["title"],
                    items=pl["items"],
                    editable=True,
                    playlist_id=pl["id"],
                )
        self.statusBar().showMessage(
            f"Добавлено в «{playlist_title}»" if added else f"Видео уже есть в «{playlist_title}»",
            2500,
        )

    def _create_playlist_and_add_current_video(self) -> None:
        created = self._prompt_create_playlist()
        if created:
            self._add_current_video_to_playlist(created["id"], created["title"])

    def play_playlist(self, items: list[dict], start_index: int = 0, shuffle: bool = False) -> None:
        clean_items = [dict(x) for x in (items or []) if isinstance(x, dict) and str(x.get("url") or "").strip()]
        if not clean_items:
            return
        idx = max(0, min(start_index, len(clean_items) - 1))
        queue = list(clean_items)
        self._queue_shuffle = bool(shuffle)
        if self._queue_shuffle and len(queue) > 1:
            chosen = queue.pop(idx)
            random.shuffle(queue)
            queue.insert(0, chosen)
            idx = 0

        self._play_queue = queue
        self._queue_index = idx
        self._last_finished_track_key = ""
        self._play_queue_item(self._queue_index)

    def _play_queue_item(self, index: int) -> None:
        if not (0 <= index < len(self._play_queue)):
            return
        self._queue_index = index
        self._is_playing_playlist = True
        item = dict(self._play_queue[index])
        self._last_finished_track_key = ""
        self._repeat_handled_track_key = ""

        local_path = str(item.get("local_path") or "").strip()
        target = local_path if (local_path and Path(local_path).is_file()) else str(item.get("url") or "").strip()
        self._starting_from_queue = True
        try:
            self.play_video(target, source="app", meta=item)
        finally:
            self._starting_from_queue = False

    def _play_prev_in_queue(self) -> None:
        if self._queue_index > 0:
            self._play_queue_item(self._queue_index - 1)

    def _play_next_in_queue(self) -> None:
        if self._queue_index + 1 < len(self._play_queue):
            self._play_queue_item(self._queue_index + 1)

    def _add_video_to_playlist_dialog_or_menu(self, video: dict) -> None:
        if not isinstance(video, dict) or not video.get("url"):
            return
        menu = QMenu(self)
        playlists = self.playlists_store.get_all()
        for pl in playlists:
            pid = str(pl.get("id") or "")
            ptitle = str(pl.get("title") or "Плейлист")
            act = menu.addAction(f"📂 {ptitle} ({len(pl.get('items') or [])})")
            act.triggered.connect(
                lambda checked=False, p_id=pid, t=ptitle, v=dict(video): self._add_video_to_playlist(p_id, t, v)
            )
        if playlists:
            menu.addSeparator()
        new_act = menu.addAction("+ Новый плейлист…")
        new_act.triggered.connect(
            lambda checked=False, v=dict(video): self._create_playlist_and_add_video(v)
        )
        menu.popup(QCursor.pos())

    def _add_video_to_playlist(self, playlist_id: str, playlist_title: str, video: dict) -> None:
        added = self.playlists_store.add_video(playlist_id, video)
        self._refresh_playlists_page()
        if self._active_playlist_id == playlist_id and self._active_playlist_editable:
            pl = self.playlists_store.get_by_id(playlist_id)
            if pl:
                self.playlist_detail_view.set_playlist(
                    title=pl["title"],
                    items=pl["items"],
                    editable=True,
                    playlist_id=pl["id"],
                )
        self.statusBar().showMessage(
            f"Добавлено в «{playlist_title}»" if added else f"Видео уже есть в «{playlist_title}»",
            2500,
        )

    def _create_playlist_and_add_video(self, video: dict) -> None:
        created = self._prompt_create_playlist()
        if created:
            self._add_video_to_playlist(created["id"], created["title"], video)

    def _has_active_playlist(self) -> bool:
        return bool(self._is_playing_playlist and len(self._play_queue) > 0 and self._queue_index >= 0)

    def _sync_repeat_button_state(self) -> None:
        in_playlist = self._has_active_playlist()
        if self.repeat_mode == "playlist" and not in_playlist:
            self.repeat_mode = "off"

        if not hasattr(self, "repeat_btn"):
            return

        labels = {
            "off": "🔁 Выкл",
            "video": "🔂 Видео",
            "playlist": "🔁 Плейлист",
        }
        self.repeat_btn.setText(labels.get(self.repeat_mode, "🔁 Выкл"))

        if in_playlist:
            self.repeat_btn.setToolTip(
                "Повтор: Выкл → Видео → Плейлист"
            )
        else:
            self.repeat_btn.setToolTip(
                "Повтор: Выкл → Видео (режим «Плейлист» доступен только при воспроизведении из плейлиста)"
            )

    def _cycle_repeat_mode(self) -> None:
        if self._has_active_playlist():
            order = ("off", "video", "playlist")
        else:
            order = ("off", "video")
            if self.repeat_mode == "playlist":
                self.repeat_mode = "off"

        try:
            idx = order.index(self.repeat_mode)
            self.repeat_mode = order[(idx + 1) % len(order)]
        except ValueError:
            self.repeat_mode = "off"

        self._sync_repeat_button_state()
        mode_names = {"off": "Выкл", "video": "Видео", "playlist": "Плейлист"}
        self.statusBar().showMessage(f"Повтор: {mode_names[self.repeat_mode]}", 2000)

    def _sync_mini_player_meta(self) -> None:
        title = str(self._current_video_meta.get("title") or "Воспроизведение").strip()
        channel = str(self._current_video_meta.get("channel") or "").strip()
        self.mini_title_btn.setText(title)
        self.mini_channel_label.setText(channel)
        self.mini_channel_label.setVisible(bool(channel))
        self.mini_pause_btn.setText("▶" if self.is_paused else "Ⅱ")

    def _attach_video_frame_to(self, target_layout, is_mini: bool) -> None:
        parent_widget = self.video_frame.parentWidget()
        parent_layout = parent_widget.layout() if parent_widget else None
        if parent_layout is not None:
            parent_layout.removeWidget(self.video_frame)

        self.video_frame.setParent(target_layout.parentWidget())
        if is_mini:
            self._controls_anim.stop()
            self._controls_visible = False
            self.controls_panel.hide()
            target_layout.addWidget(self.video_frame)
        else:
            target_layout.addWidget(self.video_frame, 0, 0)
            self._controls_anim.stop()
            self._controls_visible = True
            self._controls_opacity.setOpacity(1.0)
            self.controls_panel.show()

        self.video_frame.show()
        if not is_mini:
            if getattr(self, "audio_only_mode", False) and hasattr(self, "audio_cover_overlay"):
                self.audio_cover_overlay.show()
                self.audio_cover_overlay.raise_()
            self.controls_panel.raise_()

        if self.player is not None:
            for method_name in ("reattach_widget", "update_wid", "refresh_wid", "set_video_target"):
                fn = getattr(self.player, method_name, None)
                if callable(fn):
                    try:
                        fn(self.video_frame)
                    except Exception:
                        pass
                    break
            QTimer.singleShot(30, self._refresh_mpv_window_geometry)
            QTimer.singleShot(60, self._sync_audio_only_ui)

    def _refresh_mpv_window_geometry(self) -> None:
        if self.player is None:
            return
        mpv_obj = getattr(self.player, "mpv", None) or getattr(self.player, "_mpv", None)
        if mpv_obj is not None:
            try:
                mpv_obj.wid = int(self.video_frame.winId())
            except Exception:
                pass
            try:
                mpv_obj.command("set_property", "force-window", "yes")
            except Exception:
                pass
        if hasattr(self.player, "set_audio_only"):
            try:
                self.player.set_audio_only(bool(getattr(self, "audio_only_mode", False)))
            except Exception:
                pass

    def _enter_mini_player_if_active(self) -> None:
        if self._is_pip_active:
            return
        if self.player is None or self.pages.currentWidget() is not self.player_page:
            return
        self._exit_fullscreen()
        self._idle_timer.stop()
        self._set_video_cursor_hidden(False)
        self._sync_mini_player_meta()
        self._attach_video_frame_to(self.mini_video_layout, is_mini=True)

        in_audio = bool(getattr(self, "audio_only_mode", False))
        if hasattr(self, "mini_audio_badge"):
            self.mini_audio_badge.setVisible(in_audio)
            if in_audio:
                self.mini_audio_badge.raise_()
        if hasattr(self.player, "set_audio_only"):
            try:
                self.player.set_audio_only(in_audio)
            except Exception:
                pass

        self._sync_mode_buttons_state()
        self.mini_player_bar.show()

    def _expand_from_mini_player(self) -> None:
        self.mini_player_bar.hide()
        if hasattr(self, "mini_audio_badge"):
            self.mini_audio_badge.hide()

        if self.player is None:
            self._sync_mode_buttons_state()
            return

        self.player_meta_bar.show()
        self._attach_video_frame_to(self._player_video_grid, is_mini=False)
        self.pages.setCurrentWidget(self.player_page)
        self.pause_btn.setText("▶" if self.is_paused else "Ⅱ")
        self.mini_pause_btn.setText("▶" if self.is_paused else "Ⅱ")

        in_audio = bool(getattr(self, "audio_only_mode", False))
        if hasattr(self.player, "set_audio_only"):
            try:
                self.player.set_audio_only(in_audio)
            except Exception:
                pass
        self._sync_audio_only_ui()
        self._sync_mode_buttons_state()
        self.controls_panel.raise_()
        self._on_user_activity_in_video()

    def _toggle_pip(self) -> None:
        if self._is_pip_active:
            self._exit_pip(expand_player=True)
        else:
            self._enter_pip()

    def _enter_pip(self) -> None:
        if getattr(self, "audio_only_mode", False):
            self._sync_mode_buttons_state()
            self.statusBar().showMessage("PiP недоступен в аудио-режиме", 2500)
            return
        if self.player is None:
            return
        self._exit_fullscreen()
        self._idle_timer.stop()
        self._set_video_cursor_hidden(False)
        self.mini_player_bar.hide()
        if hasattr(self, "mini_audio_badge"):
            self.mini_audio_badge.hide()

        if self._pip_window is None:
            self._pip_window = PipWindow(self)
            self._pip_window.closed_requested.connect(lambda: self._exit_pip(expand_player=False))

        title = str(self._current_video_meta.get("title") or "YouWatch — PiP").strip()
        self._pip_window.setWindowTitle(f"PiP — {title}")
        self._is_pip_active = True
        self._attach_video_frame_to(self._pip_window.video_layout, is_mini=True)
        self._sync_mode_buttons_state()
        self._pip_window.show()
        self._pip_window.raise_()

    def _exit_pip(self, expand_player: bool = False) -> None:
        was_pip = bool(self._is_pip_active)
        self._is_pip_active = False
        self.audio_only_mode = False

        pip = self._pip_window
        if pip is not None and pip.isVisible():
            pip.hide()

        if not was_pip:
            self._sync_audio_only_ui()
            self._sync_mode_buttons_state()
            return

        if self.player is None:
            self._attach_video_frame_to(self._player_video_grid, is_mini=False)
            self._sync_audio_only_ui()
            self._sync_mode_buttons_state()
            return

        if hasattr(self.player, "set_audio_only"):
            try:
                self.player.set_audio_only(False)
            except Exception:
                pass

        if expand_player or self.pages.currentWidget() is self.player_page:
            self._attach_video_frame_to(self._player_video_grid, is_mini=False)
            self.pages.setCurrentWidget(self.player_page)
            self._sync_audio_only_ui()
            self._sync_mode_buttons_state()
            self._on_user_activity_in_video()
        else:
            self._sync_mini_player_meta()
            self._attach_video_frame_to(self.mini_video_layout, is_mini=True)
            if hasattr(self, "mini_audio_badge"):
                self.mini_audio_badge.hide()
            self._sync_audio_only_ui()
            self._sync_mode_buttons_state()
            self.mini_player_bar.show()

    def _save_current_playback_position(self, force_zero_if_finished: bool = True) -> None:
        if self.incognito:
            return
        url = str(self._current_play_url or self._current_video_meta.get("url") or "").strip()
        if not url:
            return

        pos = max(0.0, float(self._last_playback_pos or 0.0))
        dur = max(0.0, float(self._last_playback_dur or 0.0))
        if self.player is not None:
            try:
                p_dur = float(getattr(self.player, "duration", 0.0) or 0.0)
                if p_dur > 0:
                    dur = p_dur
            except Exception:
                pass

        vid = str(self._current_video_meta.get("id") or "").strip() or extract_youtube_id(url)
        if pos < 5.0 or (force_zero_if_finished and self.progress_store.is_finished(pos, dur)):
            self.progress_store.clear_position(url, vid)
            return

        self.progress_store.save_position(
            url=url,
            position_sec=pos,
            duration_sec=dur,
            video_id=vid,
            extra={"title": self._current_video_meta.get("title")},
        )

    def _try_apply_pending_resume(self, gen: int | None = None) -> None:
        active_gen = self._play_generation if gen is None else gen
        if active_gen != self._play_generation:
            return
        if self._resume_done_gen == active_gen:
            self._pending_resume_pos = 0.0
            return
        if self._manual_seek_target is not None:
            self._pending_resume_pos = 0.0
            self._resume_done_gen = active_gen
            return

        target_pos = float(self._pending_resume_pos or 0.0)
        if target_pos < 5.0 or self.player is None:
            self._pending_resume_pos = 0.0
            self._resume_done_gen = active_gen
            return

        dur = float(getattr(self.player, "duration", 0.0) or 0.0)
        if dur <= 0.0:
            if self._resume_attempts < 15:
                self._resume_attempts += 1
                QTimer.singleShot(300, lambda g=active_gen: self._try_apply_pending_resume(g))
            else:
                self._pending_resume_pos = 0.0
                self._resume_done_gen = active_gen
            return

        self._pending_resume_pos = 0.0
        self._resume_done_gen = active_gen
        if self.progress_store.is_finished(target_pos, dur):
            return

        safe_target = max(0.0, min(target_pos, max(0.0, dur - 3.0)))
        try:
            self._manual_seek_target = safe_target
            self._manual_seek_guard_until = time.monotonic() + 2.0
            self._last_playback_pos = safe_target
            self._last_playback_dur = dur
            self.player.seek(safe_target)
            if not self.seek_slider.isSliderDown():
                self.seek_slider.setValue(int((safe_target / dur) * 1000))
            self.time_label.setText(f"{fmt_time(safe_target)} / {fmt_time(dur)}")
            self.statusBar().showMessage(f"Продолжено с {fmt_time(safe_target)}", 2500)
        except Exception:
            pass

    def _make_circular_avatar(self, pixmap: QPixmap, size: int = 40) -> QPixmap:
        scaled = pixmap.scaled(
            size,
            size,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = max(0, (scaled.width() - size) // 2)
        y = max(0, (scaled.height() - size) // 2)
        cropped = scaled.copy(x, y, size, size)

        out = QPixmap(size, size)
        out.fill(Qt.GlobalColor.transparent)

        painter = QPainter(out)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        from PySide6.QtGui import QPainterPath
        path = QPainterPath()
        path.addEllipse(0, 0, size, size)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, cropped)
        painter.end()
        return out

    def _set_player_avatar_pixmap(self, pixmap: QPixmap | None) -> None:
        if pixmap is None or pixmap.isNull():
            ch_name = str(self._current_video_meta.get("channel") or "?").strip()
            self.player_avatar_label.setPixmap(QPixmap())
            self.player_avatar_label.setText((ch_name[:1] or "?").upper())
            return
        self.player_avatar_label.setText("")
        self.player_avatar_label.setPixmap(self._make_circular_avatar(pixmap, 40))

    def _request_player_avatar(self, avatar_url: str) -> None:
        url = (avatar_url or "").strip()
        if not url:
            self._set_player_avatar_pixmap(None)
            return

        if not hasattr(self, "_avatar_nam") or self._avatar_nam is None:
            self._avatar_nam = QNetworkAccessManager(self)

        qurl = QUrl(url)
        if not qurl.isValid():
            self._set_player_avatar_pixmap(None)
            return

        req = QNetworkRequest(qurl)
        req.setRawHeader(b"User-Agent", b"Mozilla/5.0")
        req.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self._avatar_nam.get(req)
        reply.finished.connect(lambda r=reply, u=url: self._on_avatar_reply_finished(r, u))

    def _on_avatar_reply_finished(self, reply: QNetworkReply, url: str) -> None:
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                data = reply.readAll()
                pm = QPixmap()
                if pm.loadFromData(bytes(data)) and not pm.isNull():
                    if str(self._current_video_meta.get("avatar_url") or "").strip() == url:
                        self._set_player_avatar_pixmap(pm)
        finally:
            reply.deleteLater()

    def _on_player_avatar_loaded(self, url: str, pixmap) -> None:
        current_av = str(self._current_video_meta.get("avatar_url") or "").strip()
        if current_av and url == current_av:
            self._set_player_avatar_pixmap(pixmap)

    def _enrich_player_channel_meta(self, video_url: str, force: bool = False) -> None:
        ch_name = str(self._current_video_meta.get("channel") or "").strip()
        ch_id = str(self._current_video_meta.get("channel_id") or "").strip()
        ch_url = str(self._current_video_meta.get("channel_url") or "").strip()
        av_url = str(self._current_video_meta.get("avatar_url") or "").strip()
        subs_txt = str(self._current_video_meta.get("subscribers_text") or "").strip()

        saved = self.subs_store.find(ch_id, ch_url, ch_name) or {}
        changed = False
        if not ch_name and saved.get("channel"):
            self._current_video_meta["channel"] = saved["channel"]
            changed = True
        if not ch_id and saved.get("channel_id"):
            self._current_video_meta["channel_id"] = saved["channel_id"]
            changed = True
        if not ch_url and saved.get("channel_url"):
            self._current_video_meta["channel_url"] = saved["channel_url"]
            changed = True
        if not av_url and saved.get("avatar_url"):
            self._current_video_meta["avatar_url"] = saved["avatar_url"]
            changed = True
        if not subs_txt and saved.get("subscribers_text"):
            self._current_video_meta["subscribers_text"] = saved["subscribers_text"]
            changed = True

        if changed:
            self._sync_player_subscribe_button()

        av_url = str(self._current_video_meta.get("avatar_url") or "").strip()
        subs_txt = str(self._current_video_meta.get("subscribers_text") or "").strip()
        if (force or not av_url or not subs_txt) and video_url.startswith(("http://", "https://")):
            if self.channel_info_worker and self.channel_info_worker.isRunning():
                self.channel_info_worker.blockSignals(True)
                self.channel_info_worker.cancel()
            self.channel_info_worker = ChannelInfoWorker([video_url], parent=self)
            self.channel_info_worker.channel_resolved.connect(self._on_player_channel_meta_resolved)
            self.channel_info_worker.start()

    def _sync_player_subscribe_button(self) -> None:
        title = str(self._current_video_meta.get("title") or "").strip()
        if not title:
            title = str(self._current_video_meta.get("url") or "Воспроизведение").strip()
        self.player_title_label.setText(title)

        ch_name = str(self._current_video_meta.get("channel") or "").strip()
        ch_id = str(self._current_video_meta.get("channel_id") or "").strip()
        ch_url = str(self._current_video_meta.get("channel_url") or "").strip()
        av_url = str(self._current_video_meta.get("avatar_url") or "").strip()
        subs_text = str(self._current_video_meta.get("subscribers_text") or "").strip()

        has_channel = bool(ch_url or ch_id or (ch_name and ch_name not in ("Неизвестный канал", "—")))
        display_ch = ch_name if ch_name and ch_name != "—" else "Канал не указан"
        self.player_channel_btn.setText(display_ch)
        self.player_channel_btn.setEnabled(has_channel)
        self.player_sub_btn.setEnabled(has_channel)

        if subs_text:
            self.player_subs_label.setText(subs_text)
            self.player_subs_label.show()
        else:
            self.player_subs_label.setText("")
            self.player_subs_label.hide()

        self._request_player_avatar(av_url)

        is_sub = self.subs_store.is_subscribed(ch_id, ch_url, ch_name)
        if is_sub:
            self.player_sub_btn.setText("✓ Вы подписаны")
            self.player_sub_btn.setObjectName("")
        else:
            self.player_sub_btn.setText("Подписаться")
            self.player_sub_btn.setObjectName("primary")
        self.player_sub_btn.style().unpolish(self.player_sub_btn)
        self.player_sub_btn.style().polish(self.player_sub_btn)

    def _open_current_video_channel(self) -> None:
        if self._current_video_meta:
            self._on_channel_clicked(self._current_video_meta)

    def _toggle_current_video_subscription(self) -> None:
        if not self._current_video_meta:
            return
        now_sub, _ = self.subs_store.toggle(self._current_video_meta)
        self._sync_player_subscribe_button()
        self._refresh_subscriptions_page()
        self.statusBar().showMessage(
            "Подписка оформлена" if now_sub else "Вы отписались от канала",
            2500,
        )

    def _pick_unique_history_seeds(self, limit: int = 5) -> list[dict]:
        combined_history = self.history_store.get_items("app") + self.history_store.get_items("link")
        unique_seeds: list[dict] = []
        seen_urls: set[str] = set()
        seen_ids: set[str] = set()

        for entry in combined_history:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "").strip()
            vid = str(entry.get("id") or "").strip() or extract_youtube_id(url)
            if not url or url in seen_urls or (vid and vid in seen_ids):
                continue
            seen_urls.add(url)
            if vid:
                seen_ids.add(vid)
            unique_seeds.append(entry)

        if not unique_seeds:
            return []
        sample_size = min(limit, len(unique_seeds))
        return random.sample(unique_seeds, k=sample_size)

    def _refresh_home_recommendations(self, force: bool = False, append: bool = False) -> None:
        if self._recommendations_loaded_once and not force and not append:
            return

        old_worker = self.recs_worker
        self.recs_worker = None
        if old_worker is not None and old_worker.isRunning():
            try:
                old_worker.progress_changed.disconnect()
                old_worker.recommendations_ready.disconnect()
                old_worker.finished.disconnect()
            except Exception:
                pass
            old_worker.cancel()

        seeds = self._pick_seeds_for_recommendations(limit=5, append=append)
        if not append:
            self.home_recs_grid.clear()
            self.load_more_recs_btn.hide()
            self._grid_channel_queues.pop(id(self.home_recs_grid), None)

        if not seeds:
            if not append:
                self._recommendations_loaded_once = True
                self.refresh_recs_btn.setEnabled(True)
                self.load_more_recs_btn.hide()
                self.home_status_label.setText(
                    "В истории пока нет видео — введите запрос выше, чтобы начать поиск."
                )
                self.home_recs_grid.set_empty_message(
                    "Начните поиск в строке выше: после просмотра видео здесь появятся рекомендации."
                )
            else:
                self.load_more_recs_btn.setEnabled(True)
                self.statusBar().showMessage("Нет доступных видео для дозагрузки рекомендаций", 2500)
            return

        excluded_urls: set[str] = set()
        excluded_ids: set[str] = set()
        for bucket in ("app", "link"):
            for entry in self.history_store.get_items(bucket):
                u = str(entry.get("url") or "").strip()
                i = str(entry.get("id") or "").strip() or extract_youtube_id(u)
                if u:
                    excluded_urls.add(u)
                if i:
                    excluded_ids.add(i)

        if append:
            for item in self._collect_current_rec_pool():
                u = str(item.get("url") or "").strip()
                i = str(item.get("id") or "").strip() or extract_youtube_id(u)
                if u:
                    excluded_urls.add(u)
                if i:
                    excluded_ids.add(i)

        self.refresh_recs_btn.setEnabled(False)
        self.load_more_recs_btn.setEnabled(False)
        if append:
            self.home_status_label.setText(
                f"Догружаю рекомендации по {len(seeds)} видео…"
            )
            self._channel_inflight_urls.clear()
        else:
            self.home_status_label.setText(
                f"Подбираю рекомендации по {len(seeds)} видео из истории (по одному за раз)…"
            )
            self._channel_done_urls.clear()

        self.recs_worker = RecommendationsWorker(
            seed_videos=seeds,
            excluded_urls=excluded_urls,
            excluded_ids=excluded_ids,
            per_seed_limit=5,
            parent=self,
        )
        self.recs_worker.progress_changed.connect(self.home_status_label.setText)
        self.recs_worker.recommendations_ready.connect(
            lambda items, queries, is_append=append: self._on_recommendations_ready(
                items, queries, append=is_append
            )
        )
        self.recs_worker.finished.connect(self._on_recs_worker_finished)
        self.recs_worker.start()

    def _on_recs_worker_finished(self) -> None:
        self.refresh_recs_btn.setEnabled(True)
        self.load_more_recs_btn.setEnabled(True)

    def _on_recommendations_ready(
        self,
        items: list[dict],
        used_queries: list[str],
        append: bool = False,
    ) -> None:
        self._recommendations_loaded_once = True
        self.refresh_recs_btn.setEnabled(True)
        self.load_more_recs_btn.setEnabled(True)

        topics_preview = ", ".join(f"«{q}»" for q in used_queries) if used_queries else "—"
        if not append:
            self.home_recs_grid.clear()
            if not items:
                self.load_more_recs_btn.hide()
                self.home_status_label.setText(
                    f"По темам ({topics_preview}) новых видео не найдено. Нажмите «Обновить рекомендации» или начните поиск."
                )
                self.home_recs_grid.set_empty_message(
                    "Новых рекомендаций пока нет — попробуйте обновить или найти видео в поиске."
                )
                return

            self.home_status_label.setText(
                f"Рекомендации ({len(items)}) по темам: {topics_preview}"
            )
            self.home_recs_grid.set_videos(items)
            self.load_more_recs_btn.show()
            self._resolve_missing_channels(items, self.home_recs_grid)
            return

        # Режим дозагрузки (append=True)
        existing_items = self._collect_current_rec_pool()
        existing_urls = {str(x.get("url") or "").strip() for x in existing_items}
        existing_ids = {
            str(x.get("id") or "").strip() or extract_youtube_id(str(x.get("url") or ""))
            for x in existing_items
        }
        existing_ids.discard("")

        new_unique: list[dict] = []
        for it in (items or []):
            u = str(it.get("url") or "").strip()
            vid = str(it.get("id") or "").strip() or extract_youtube_id(u)
            if not u or u in existing_urls or (vid and vid in existing_ids):
                continue
            existing_urls.add(u)
            if vid:
                existing_ids.add(vid)
            new_unique.append(it)

        total_count = self.home_recs_grid.count() + len(new_unique)
        if new_unique:
            self.home_recs_grid.append_videos(new_unique)
            self.load_more_recs_btn.show()
            self._resolve_missing_channels(new_unique, self.home_recs_grid)
            self.home_status_label.setText(
                f"Рекомендации ({total_count}, +{len(new_unique)}) по темам: {topics_preview}"
            )
        else:
            if self.home_recs_grid.count() > 0:
                self.load_more_recs_btn.show()
            self.home_status_label.setText(
                f"Рекомендации ({self.home_recs_grid.count()}) — по темам ({topics_preview}) новых видео не добавилось."
            )

    def _on_channel_clicked(self, video: dict) -> None:
        ch_url = str(video.get("channel_url") or "").strip()
        ch_id = str(video.get("channel_id") or "").strip()
        ch_name = str(video.get("channel") or "").strip()
        target_url = ch_url or (f"https://www.youtube.com/channel/{ch_id}" if ch_id else "")

        if not target_url:
            if ch_name and ch_name not in ("Неизвестный канал", "—"):
                self.search_input.setText(ch_name)
                self._on_search_submitted()
            return

        if self.pages.currentWidget() is not self.channel_page:
            self._last_page_before_channel = self.pages.currentWidget()
        self._enter_mini_player_if_active()

        saved_ch = self.subs_store.find(ch_id, target_url, ch_name) or {}
        info = {
            "channel": ch_name if ch_name and ch_name not in ("Неизвестный канал", "—") else (saved_ch.get("channel") or "Канал"),
            "channel_id": ch_id or str(saved_ch.get("channel_id") or ""),
            "channel_url": target_url,
            "avatar_url": str(video.get("avatar_url") or saved_ch.get("avatar_url") or "").strip(),
            "subscribers_text": str(video.get("subscribers_text") or saved_ch.get("subscribers_text") or "").strip(),
        }
        self._active_channel_info = dict(info)
        self._channel_pages_cache = {k: {} for k in ("videos", "shorts", "playlists")}
        self.channel_page.reset_pagination()

        is_sub = self.subs_store.is_subscribed(info["channel_id"], info["channel_url"], info["channel"])
        self.channel_page.set_channel(info, subscribed=is_sub)
        self.channel_page.status_label.setText("Загрузка данных канала…")
        self.pages.setCurrentWidget(self.channel_page)

        self._start_channel_tab_load(
            info,
            tab_key="videos",
            page_num=1,
            fetch_profile=True,
        )

    def _leave_channel_page(self) -> None:
        if self.channel_profile_worker and self.channel_profile_worker.isRunning():
            self.channel_profile_worker.blockSignals(True)
            self.channel_profile_worker.cancel()
        target = self._last_page_before_channel
        if target is None or target is self.player_page or target is self.channel_page:
            target = self.home_page
        self.pages.setCurrentWidget(target)

    def _on_channel_tab_requested(self, tab_key: str) -> None:
        if not self._active_channel_info:
            return
        self.channel_page._sync_pager_ui()
        cached_pages = self._channel_pages_cache.get(tab_key) or {}
        if 1 in cached_pages:
            items, has_more = cached_pages[1]
            self.channel_page.set_tab_page(tab_key, items, page_num=1, has_more=has_more)
            return
        self.channel_page.set_tab_loading(tab_key, page_num=1, message="Загрузка…")
        self._start_channel_tab_load(
            self._active_channel_info,
            tab_key=tab_key,
            page_num=1,
            fetch_profile=False,
        )

    def _on_channel_page_requested(self, tab_key: str, page_num: int) -> None:
        if not self._active_channel_info:
            return
        page_num = max(1, int(page_num))
        cached_pages = self._channel_pages_cache.get(tab_key) or {}
        if page_num in cached_pages:
            items, has_more = cached_pages[page_num]
            self.channel_page.set_tab_page(tab_key, items, page_num=page_num, has_more=has_more)
            if items:
                self._resolve_missing_channels(items, self.channel_page.grid_for_tab(tab_key))
            return

        self.channel_page.set_tab_loading(tab_key, page_num=page_num)
        self._start_channel_tab_load(
            self._active_channel_info,
            tab_key=tab_key,
            page_num=page_num,
            fetch_profile=False,
        )

    def _start_channel_tab_load(
        self,
        info: dict,
        tab_key: str,
        page_num: int = 1,
        fetch_profile: bool = False,
    ) -> None:
        if self.channel_profile_worker and self.channel_profile_worker.isRunning():
            self.channel_profile_worker.blockSignals(True)
            self.channel_profile_worker.cancel()

        start_index = (max(1, int(page_num)) - 1) * CHANNEL_PAGE_SIZE + 1
        self.channel_profile_worker = ChannelProfileWorker(
            channel_url=str(info.get("channel_url") or ""),
            channel_name=str(info.get("channel") or ""),
            channel_id=str(info.get("channel_id") or ""),
            tab_key=tab_key,
            limit=CHANNEL_PAGE_SIZE,
            start_index=start_index,
            page_num=page_num,
            fetch_profile=fetch_profile,
            parent=self,
        )
        self.channel_profile_worker.profile_ready.connect(self._on_channel_profile_ready)
        self.channel_profile_worker.tab_page_ready.connect(self._on_channel_tab_page_ready)
        self.channel_profile_worker.failed.connect(self._on_channel_tab_failed)
        self.channel_profile_worker.start()

    def _on_channel_profile_ready(self, extra: dict) -> None:
        self._active_channel_info.update({k: v for k, v in extra.items() if v})
        self.channel_page.update_profile_info(extra)
        if self.subs_store.is_subscribed(
            str(self._active_channel_info.get("channel_id") or ""),
            str(self._active_channel_info.get("channel_url") or ""),
            str(self._active_channel_info.get("channel") or ""),
        ):
            self.subs_store.add_or_update(self._active_channel_info)
            self._refresh_subscriptions_page()

    def _on_channel_tab_ready(self, tab_key: str, items: list[dict]) -> None:
        grid = self.channel_page.grid_for_tab(tab_key)
        self.channel_page.status_label.setText("")
        if not items:
            grid.set_empty_message("В этом разделе пока нет элементов.")
            return
        grid.set_videos(items)
        self._resolve_missing_channels(items, grid)

    def _on_channel_tab_page_ready(
        self,
        tab_key: str,
        items: list[dict],
        page_num: int,
        has_more: bool,
    ) -> None:
        self._channel_pages_cache.setdefault(tab_key, {})[page_num] = (list(items or []), bool(has_more))
        self.channel_page.status_label.setText("")
        self.channel_page.set_tab_page(tab_key, items or [], page_num=page_num, has_more=bool(has_more))
        if items:
            self._resolve_missing_channels(items, self.channel_page.grid_for_tab(tab_key))

    def _on_channel_tab_failed(self, tab_key: str, err: str) -> None:
        grid = self.channel_page.grid_for_tab(tab_key)
        cleaned = clean_error_text(err)
        self.channel_page.status_label.setText(f"Ошибка загрузки: {cleaned}")
        grid.set_empty_message(f"Не удалось загрузить раздел: {cleaned}")

    def _toggle_channel_subscription(self, info: dict) -> None:
        merged = dict(self._active_channel_info or {})
        merged.update({k: v for k, v in (info or {}).items() if v})
        now_sub, _ = self.subs_store.toggle(merged)
        self.channel_page.set_subscribed(now_sub)
        self._sync_player_subscribe_button()
        self._refresh_subscriptions_page()
        self.statusBar().showMessage(
            "Подписка оформлена" if now_sub else "Вы отписались от канала",
            2500,
        )

    @staticmethod
    def _needs_channel_info(video: dict) -> bool:
        if not isinstance(video, dict):
            return False
        ch = str(video.get("channel") or "").strip()
        av = str(video.get("avatar_url") or "").strip()
        return ch in ("", "Неизвестный канал", "—") or not av

    def _collect_pending_channel_urls(self, items: list[dict], target_grid: VideoCardGrid) -> list[str]:
        if not hasattr(self, "_channel_inflight_urls"):
            self._channel_inflight_urls: set[str] = set()
        if not hasattr(self, "_channel_done_urls"):
            self._channel_done_urls: set[str] = set()

        candidates: list[dict] = []
        cards = getattr(target_grid, "_cards", None)
        if isinstance(cards, list):
            for card in cards:
                v = getattr(card, "video", None)
                if isinstance(v, dict):
                    candidates.append(v)

        for v in (items or []):
            if isinstance(v, dict):
                candidates.append(v)

        urls_to_fetch: list[str] = []
        seen_batch: set[str] = set()

        for v in candidates:
            u = str(v.get("url") or "").strip()
            if not u or not u.startswith(("http://", "https://")) or u in seen_batch:
                continue
            seen_batch.add(u)

            if not self._needs_channel_info(v):
                self._channel_done_urls.add(u)
                continue

            if u in self._channel_inflight_urls or u in self._channel_done_urls:
                continue

            urls_to_fetch.append(u)
            if len(urls_to_fetch) >= 12:
                break

        return urls_to_fetch

    def _on_channel_info_resolved_for_grid(
        self,
        url: str,
        extra: dict,
        target_grid: VideoCardGrid,
    ) -> None:
        clean_u = str(url or "").strip()
        self._channel_inflight_urls.discard(clean_u)
        if isinstance(extra, dict) and extra:
            merged = dict(self._channel_info_cache.get(clean_u) or {})
            merged.update({k: v for k, v in extra.items() if v})
            if merged:
                self._channel_info_cache[clean_u] = merged
            has_ch = bool(str(merged.get("channel") or "").strip())
            has_av = bool(str(merged.get("avatar_url") or "").strip())
            if has_ch and has_av:
                self._channel_done_urls.add(clean_u)
        target_grid.update_video_by_url(url, extra)

    def _enqueue_grid_channel_urls(self, items: list[dict], target_grid: VideoCardGrid) -> None:
        grid_key = id(target_grid)
        queue = self._grid_channel_queues.setdefault(grid_key, [])
        queued_set = set(queue)

        candidates: list[dict] = []
        cards = getattr(target_grid, "_cards", None)
        if isinstance(cards, list):
            for card in cards:
                v = getattr(card, "video", None)
                if isinstance(v, dict):
                    candidates.append(v)

        for v in (items or []):
            if isinstance(v, dict):
                candidates.append(v)

        for v in candidates:
            u = str(v.get("url") or "").strip()
            if not u or not u.startswith(("http://", "https://")):
                continue

            cached = self._channel_info_cache.get(u)
            if cached:
                target_grid.update_video_by_url(u, cached)
                if not self._needs_channel_info({**v, **cached}):
                    self._channel_done_urls.add(u)
                    continue

            if not self._needs_channel_info(v):
                self._channel_done_urls.add(u)
                continue

            if u in self._channel_done_urls or u in self._channel_inflight_urls or u in queued_set:
                continue

            queue.append(u)
            queued_set.add(u)

    def _start_next_channel_batch(self, target_grid: VideoCardGrid) -> None:
        if self.channel_info_worker is not None and self.channel_info_worker.isRunning():
            return

        grid_key = id(target_grid)
        queue = self._grid_channel_queues.get(grid_key)
        if not queue:
            return

        batch: list[str] = []
        while queue and len(batch) < 12:
            u = queue.pop(0)
            if u in self._channel_done_urls or u in self._channel_inflight_urls:
                continue
            batch.append(u)

        if not batch:
            return

        self._channel_inflight_urls.update(batch)
        self._active_channel_grid = target_grid

        worker = ChannelInfoWorker(batch, parent=self)
        worker._batch_urls = list(batch)
        self.channel_info_worker = worker
        worker.channel_resolved.connect(
            lambda url, extra, g=target_grid, w=worker: (
                self._on_channel_info_resolved_for_grid(url, extra, g)
                if self.channel_info_worker is w
                else None
            )
        )
        worker.finished.connect(
            lambda fetched=list(batch), g=target_grid, w=worker: (
                self._on_channel_batch_finished(fetched, g, w)
            )
        )
        worker.start()

    def _resolve_missing_channels(self, items: list[dict], target_grid: VideoCardGrid) -> None:
        # 1. Добавляем все недогруженные карточки (и старые, и дозагруженные) в очередь сетки
        self._enqueue_grid_channel_urls(items, target_grid)

        # 2. Если воркер уже работает по ЭТОЙ же сетке — не прерываем его, он сам заберёт хвост очереди
        if (
            self.channel_info_worker is not None
            and self.channel_info_worker.isRunning()
            and self._active_channel_grid is target_grid
        ):
            return

        # 3. Если воркер работал по другой сетке (например, ушли с Главной в Поиск) — уводим его в фон
        if self.channel_info_worker is not None:
            old_worker = self.channel_info_worker
            self.channel_info_worker = None
            old_batch = getattr(old_worker, "_batch_urls", ())
            if old_batch:
                self._channel_inflight_urls.difference_update(old_batch)
            self._retire_thread(old_worker)

        self._start_next_channel_batch(target_grid)

    def _on_channel_batch_finished(
        self,
        fetched_urls: list[str],
        target_grid: VideoCardGrid,
        worker: ChannelInfoWorker | None = None,
    ) -> None:
        active_worker = worker if worker is not None else self.sender()
        for u in fetched_urls:
            self._channel_inflight_urls.discard(u)
            # Помечаем как обработанный даже если видео недоступно (members-only), чтобы не зациклиться
            self._channel_done_urls.add(u)

        if active_worker is not None and active_worker is not self.channel_info_worker:
            return

        self.channel_info_worker = None
        self._active_channel_grid = None

        # На случай если за время работы воркера в сетке остались непрогруженные карточки
        self._enqueue_grid_channel_urls([], target_grid)
        self._start_next_channel_batch(target_grid)

    def _toggle_incognito(self, checked: bool) -> None:
        self.incognito = bool(checked)
        if self.incognito:
            self.incognito_btn.setText("🕶 Инкогнито: Вкл")
            self.statusBar().showMessage("Режим Инкогнито включён: просмотры не сохраняются в историю", 3500)
        else:
            self.incognito_btn.setText("🕶 Инкогнито: Выкл")
            self.statusBar().showMessage("Режим Инкогнито выключен", 2500)

    def _with_saved_avatars(self, entries: list[dict]) -> list[dict]:
        result: list[dict] = []
        for e in entries:
            item = dict(e)
            if not str(item.get("avatar_url") or "").strip():
                saved = self.subs_store.find(
                    str(item.get("channel_id") or ""),
                    str(item.get("channel_url") or ""),
                    str(item.get("channel") or ""),
                )
                if saved and saved.get("avatar_url"):
                    item["avatar_url"] = str(saved["avatar_url"]).strip()
            result.append(item)
        return result

    def _refresh_history_lists(self) -> None:
        app_items = self._with_saved_avatars(_with_fallback_thumb(self.history_store.get_items("app")))
        link_items = self._with_saved_avatars(_with_fallback_thumb(self.history_store.get_items("link")))

        if app_items:
            self.app_history_grid.set_videos(
                app_items,
                extra_meta_fn=lambda e: f"просмотрено {e['watched_at']}" if e.get("watched_at") else "",
            )
            self._resolve_missing_channels(app_items, self.app_history_grid)
        else:
            self.app_history_grid.set_empty_message("История «В приложении» пуста.")

        if link_items:
            self.link_history_grid.set_videos(
                link_items,
                extra_meta_fn=lambda e: f"просмотрено {e['watched_at']}" if e.get("watched_at") else "",
            )
            self._resolve_missing_channels(link_items, self.link_history_grid)
        else:
            self.link_history_grid.set_empty_message("История «С ссылок» пуста.")

    def _refresh_subscriptions_page(self) -> None:
        channels = self.subs_store.get_all()
        if not channels:
            self.subs_status_label.setText("Вы пока ни на кого не подписаны.")
            self.subs_channels_grid.set_empty_message(
                "Нажмите «Подписаться» на странице канала или при просмотре видео, чтобы каналы появились здесь."
            )
            return

        self.subs_status_label.setText(
            f"Подписок: {len(channels)} — нажмите на карточку, чтобы открыть канал"
        )
        self.subs_channels_grid.set_channels(channels)

    def _clear_history(self) -> None:
        current_tab = self.history_tabs.currentIndex()
        if current_tab == 0:
            self.history_store.clear("app")
            self.statusBar().showMessage("История «В приложении» очищена", 2500)
        else:
            self.history_store.clear("link")
            self.statusBar().showMessage("История «С ссылок» очищена", 2500)
        self._recommendations_loaded_once = False
        self._refresh_history_lists()
        self._used_rec_seed_keys.clear()

    def _open_home_page(self) -> None:
        self._enter_mini_player_if_active()
        self._refresh_home_recommendations(force=False)
        self.pages.setCurrentWidget(self.home_page)

    def _open_results_page(self) -> None:
        self._enter_mini_player_if_active()
        self.pages.setCurrentWidget(self.results_page)

    def _open_subscriptions_page(self) -> None:
        self._enter_mini_player_if_active()
        self._refresh_subscriptions_page()
        self.pages.setCurrentWidget(self.subs_page)

    def _open_history_page(self) -> None:
        self._enter_mini_player_if_active()
        self._refresh_history_lists()
        self.pages.setCurrentWidget(self.history_page)

    def _setup_controls_behavior(self) -> None:
        self._controls_opacity = QGraphicsOpacityEffect(self.controls_panel)
        self._controls_opacity.setOpacity(1.0)
        self.controls_panel.setGraphicsEffect(self._controls_opacity)

        self._controls_anim = QPropertyAnimation(self._controls_opacity, b"opacity", self)
        self._controls_anim.setDuration(110)
        self._controls_anim.setEasingCurve(QEasingCurve.Type.OutQuad)
        self._controls_anim.finished.connect(self._on_controls_anim_finished)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(IDLE_TIMEOUT_MS)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        for target in (
            self.video_container,
            self.video_frame,
            self.controls_panel,
            self.seek_slider,
            self.vol_slider,
            self.pause_btn,
            self.settings_btn,
            self.fullscreen_btn,
            self.audio_cover_overlay,
        ):
            target.installEventFilter(self)

    def _set_video_cursor_hidden(self, hidden: bool) -> None:
        if hidden == self._cursor_hidden:
            return
        self._cursor_hidden = hidden
        cursor = QCursor(Qt.CursorShape.BlankCursor) if hidden else QCursor(Qt.CursorShape.ArrowCursor)
        self.video_container.setCursor(cursor)
        self.video_frame.setCursor(cursor)

    def _animate_controls(self, show: bool) -> None:
        if show == self._controls_visible and self._controls_anim.state() != QPropertyAnimation.State.Running:
            if show:
                self.controls_panel.show()
                self._controls_opacity.setOpacity(1.0)
            return

        self._controls_visible = show
        self._controls_anim.stop()
        self._controls_anim.setEasingCurve(
            QEasingCurve.Type.OutQuad if show else QEasingCurve.Type.InQuad
        )
        if show:
            self.controls_panel.show()
            self._controls_anim.setStartValue(self._controls_opacity.opacity())
            self._controls_anim.setEndValue(1.0)
        else:
            self._controls_anim.setStartValue(self._controls_opacity.opacity())
            self._controls_anim.setEndValue(0.0)
        self._controls_anim.start()

    def _on_controls_anim_finished(self) -> None:
        if not self._controls_visible and self._controls_opacity.opacity() <= 0.01:
            self.controls_panel.hide()

    def _on_user_activity_in_video(self) -> None:
        if self.pages.currentWidget() is not self.player_page:
            return
        self._mouse_in_video = True
        self._set_video_cursor_hidden(False)
        self._animate_controls(True)
        if self.is_paused:
            self._idle_timer.stop()
        else:
            self._idle_timer.start(IDLE_TIMEOUT_MS)

    def _on_mouse_left_video(self) -> None:
        global_pos = QCursor.pos()
        local_pos = self.video_container.mapFromGlobal(global_pos)
        if self.video_container.rect().contains(local_pos):
            return

        self._mouse_in_video = False
        self._idle_timer.stop()
        self._set_video_cursor_hidden(False)
        if self.settings_menu.isVisible() or self.seek_slider.isSliderDown():
            return
        if not self.is_paused:
            self._animate_controls(False)

    def _on_idle_timeout(self) -> None:
        if self.pages.currentWidget() is not self.player_page:
            return
        if self.is_paused or self.settings_menu.isVisible() or self.seek_slider.isSliderDown():
            return
        self._animate_controls(False)
        if self._mouse_in_video:
            self._set_video_cursor_hidden(True)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        ev_type = event.type()
        if ev_type == QEvent.Type.MouseButtonPress:
            if self.search_input.hasFocus():
                clicked_widget = watched if isinstance(watched, QWidget) else None
                if clicked_widget is not self.search_input and not self.search_input.isAncestorOf(clicked_widget):
                    self.search_input.clearFocus()

        if ev_type in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
            key = getattr(event, "key", lambda: None)()
            if key == Qt.Key.Key_Space:
                if hasattr(event, "isAutoRepeat") and event.isAutoRepeat():
                    # Поглощаем автоповтор пробела, чтобы не дёргать таймер и паузу
                    return True
                if ev_type == QEvent.Type.KeyPress:
                    if self._on_space_press():
                        return True
                elif ev_type == QEvent.Type.KeyRelease:
                    if self._on_space_release():
                        return True

        if ev_type in (QEvent.Type.Enter, QEvent.Type.MouseMove):
            self._on_user_activity_in_video()
        elif ev_type == QEvent.Type.Leave and watched is self.video_container:
            self._on_mouse_left_video()
        return super().eventFilter(watched, event)

    def _rescale_audio_cover_pixmap(self) -> None:
        if self._audio_cover_source_pixmap is None or self._audio_cover_source_pixmap.isNull():
            self.audio_cover_label.clear()
            return
        max_w = max(240, min(640, self.video_container.width() - 80))
        max_h = max(135, min(360, self.video_container.height() - 150))
        scaled = self._audio_cover_source_pixmap.scaled(
            max_w,
            max_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.audio_cover_label.setPixmap(scaled)

    def _load_audio_cover(self) -> None:
        title = str(self._current_video_meta.get("title") or "").strip()
        self.audio_cover_title.setText(title)

        thumb_url = str(self._current_video_meta.get("thumbnail") or "").strip()
        if not thumb_url:
            vid = str(self._current_video_meta.get("id") or "").strip() or extract_youtube_id(
                str(self._current_video_meta.get("url") or "")
            )
            if vid and len(vid) == 11:
                thumb_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

        if not thumb_url:
            self._audio_cover_source_pixmap = None
            self.audio_cover_label.clear()
            return

        if not hasattr(self, "_avatar_nam") or self._avatar_nam is None:
            self._avatar_nam = QNetworkAccessManager(self)

        qurl = QUrl(thumb_url)
        if not qurl.isValid():
            return

        req = QNetworkRequest(qurl)
        req.setRawHeader(b"User-Agent", b"Mozilla/5.0")
        req.setAttribute(
            QNetworkRequest.Attribute.RedirectPolicyAttribute,
            QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy,
        )
        reply = self._avatar_nam.get(req)
        reply.finished.connect(lambda r=reply, u=thumb_url: self._on_audio_cover_reply_finished(r, u))

    def _on_audio_cover_reply_finished(self, reply: QNetworkReply, url: str) -> None:
        try:
            if reply.error() == QNetworkReply.NetworkError.NoError:
                pm = QPixmap()
                if pm.loadFromData(bytes(reply.readAll())) and not pm.isNull():
                    cur_vid = str(self._current_video_meta.get("id") or "").strip() or extract_youtube_id(
                        str(self._current_video_meta.get("url") or "")
                    )
                    if cur_vid and cur_vid in url:
                        self._audio_cover_source_pixmap = pm
                        self._rescale_audio_cover_pixmap()
        finally:
            reply.deleteLater()

    def _sync_audio_only_ui(self) -> None:
        enabled = bool(getattr(self, "audio_only_mode", False))
        self.audio_mode_btn.blockSignals(True)
        self.audio_mode_btn.setChecked(enabled)
        self.audio_mode_btn.setText("🎵 Аудио: Вкл" if enabled else "🎵 Аудио")
        self.audio_mode_btn.blockSignals(False)

        if enabled:
            self._load_audio_cover()
            self.audio_cover_overlay.show()
            self.audio_cover_overlay.raise_()
            self.controls_panel.raise_()
        else:
            self.audio_cover_overlay.hide()
            self.controls_panel.raise_()

    def _toggle_audio_only_mode(self, checked: bool) -> None:
        if checked and (bool(getattr(self, "_is_pip_active", False)) or self.isFullScreen()):
            self._sync_mode_buttons_state()
            self.statusBar().showMessage(
                "Аудио-режим недоступен в полноэкранном режиме и PiP",
                2500,
            )
            return

        self.audio_only_mode = bool(checked)
        if self.audio_only_mode:
            if self._is_pip_active:
                self._exit_pip(expand_player=True)
            if self.isFullScreen():
                self._set_fullscreen(False)

        if self.player is not None:
            self._refresh_mpv_window_geometry()
            if hasattr(self.player, "set_audio_only"):
                try:
                    self.player.set_audio_only(self.audio_only_mode)
                except Exception:
                    pass

        if hasattr(self, "mini_audio_badge") and self.mini_player_bar.isVisible():
            self.mini_audio_badge.setVisible(self.audio_only_mode)
            if self.audio_only_mode:
                self.mini_audio_badge.raise_()

        self._sync_audio_only_ui()
        self._sync_mode_buttons_state()
        self.statusBar().showMessage(
            "Аудио-режим включён: видео не рендерится" if self.audio_only_mode else "Аудио-режим выключен",
            2500,
        )

    def _toggle_mute(self) -> None:
        if self.search_input.hasFocus():
            return
        self.is_muted = not bool(getattr(self, "is_muted", False))
        if self.player is not None and hasattr(self.player, "set_muted"):
            try:
                self.player.set_muted(self.is_muted)
            except Exception:
                pass
        if self.is_muted:
            self.vol_label.setText("🔇 0%")
            self.statusBar().showMessage("Звук выключен (Mute)", 1500)
        else:
            cur_vol = self.vol_slider.value()
            if cur_vol <= 0:
                cur_vol = 80
                self.vol_slider.setValue(cur_vol)
            self.vol_label.setText(f"{cur_vol}%")
            if self.player:
                self.player.set_volume(cur_vol)
            self.statusBar().showMessage(f"Звук включён: {cur_vol}%", 1500)
        if not self.is_paused and self.pages.currentWidget() is self.player_page:
            self._on_user_activity_in_video()

    def _build_settings_menu(self) -> None:
        self.settings_menu = QMenu(self)
        self.settings_menu.aboutToHide.connect(self._on_user_activity_in_video)
        self.quality_menu = self.settings_menu.addMenu("Качество")
        self.speed_menu = self.settings_menu.addMenu("Скорость")
        self.audio_menu = self.settings_menu.addMenu("Аудиодорожка")
        self.subtitles_menu = self.settings_menu.addMenu("Субтитры")
        self.chapters_menu = self.settings_menu.addMenu("Главы")
        self.sponsor_menu = self.settings_menu.addMenu("SponsorBlock")

        self.quality_group = QActionGroup(self)
        self.quality_group.setExclusive(True)

        self.speed_group = QActionGroup(self)
        self.speed_group.setExclusive(True)
        for spd in SPEED_OPTIONS:
            act = self.speed_menu.addAction(f"{spd:g}x")
            act.setCheckable(True)
            act.setData(spd)
            if abs(spd - self.selected_speed) < 1e-6:
                act.setChecked(True)
            act.triggered.connect(lambda checked=False, s=spd: self._on_speed_selected(s))
            self.speed_group.addAction(act)

        self.audio_group = QActionGroup(self)
        self.audio_group.setExclusive(True)

        self.subtitles_group = QActionGroup(self)
        self.subtitles_group.setExclusive(True)

        self.sponsor_auto_action = self.sponsor_menu.addAction("Автопропуск сегментов")
        self.sponsor_auto_action.setCheckable(True)
        self.sponsor_auto_action.setChecked(self.auto_skip_sponsors)
        self.sponsor_auto_action.triggered.connect(self._on_sponsor_toggle)

        self.sponsor_status_action = self.sponsor_menu.addAction("Сегментов: 0")
        self.sponsor_status_action.setEnabled(False)

        self._rebuild_quality_menu([])
        self._rebuild_audio_menu([])
        self._rebuild_subtitles_menu([])
        self._rebuild_chapters_menu([])

    def _rebuild_quality_menu(self, heights: list[int]) -> None:
        self.quality_menu.clear()
        for act in self.quality_group.actions():
            self.quality_group.removeAction(act)

        options: list[tuple[str, int | None]] = [("Макс (Авто)", None)]
        candidates = heights if heights else [144, 240, 360, 480, 720, 1080, 1440, 2160]
        for h in candidates:
            label = "2160p (4K)" if h == 2160 else f"{h}p"
            options.append((label, h))

        matched = False
        for label, h_val in options:
            act = self.quality_menu.addAction(label)
            act.setCheckable(True)
            act.setData(h_val)
            if h_val == self.selected_max_height:
                act.setChecked(True)
                matched = True
            act.triggered.connect(lambda checked=False, hv=h_val: self._on_quality_selected(hv))
            self.quality_group.addAction(act)

        if not matched and self.quality_group.actions():
            first_act = self.quality_group.actions()[0]
            first_act.setChecked(True)
            self.selected_max_height = first_act.data()

    def _rebuild_audio_menu(self, tracks: list[dict]) -> None:
        self.audio_menu.clear()
        for act in self.audio_group.actions():
            self.audio_group.removeAction(act)

        if not tracks:
            empty_act = self.audio_menu.addAction("По умолчанию")
            empty_act.setEnabled(False)
            return

        for idx, tr in enumerate(tracks, start=1):
            track_id = tr.get("id")
            if track_id is None:
                continue
            parts = [f"#{idx}"]
            if tr.get("title"):
                parts.append(tr["title"])
            if tr.get("lang"):
                parts.append(f"[{tr['lang']}]")
            if tr.get("codec"):
                parts.append(f"({tr['codec']})")
            label = " ".join(parts)

            act = self.audio_menu.addAction(label)
            act.setCheckable(True)
            is_selected = bool(tr.get("selected")) or (
                self.selected_audio_id is not None and int(track_id) == self.selected_audio_id
            )
            act.setChecked(is_selected)
            act.triggered.connect(lambda checked=False, tid=int(track_id), lbl=label: self._on_audio_selected(tid, lbl))
            self.audio_group.addAction(act)

    def _rebuild_subtitles_menu(self, tracks: list[dict]) -> None:
        self.subtitles_menu.clear()
        for act in self.subtitles_group.actions():
            self.subtitles_group.removeAction(act)

        off_act = self.subtitles_menu.addAction("Выкл.")
        off_act.setCheckable(True)
        off_act.setChecked(self.selected_subtitle is None)
        off_act.triggered.connect(lambda checked=False: self._on_subtitle_selected(None))
        self.subtitles_group.addAction(off_act)

        if not tracks:
            empty_act = self.subtitles_menu.addAction("Нет доступных субтитров")
            empty_act.setEnabled(False)
            return

        self.subtitles_menu.addSeparator()
        selected_id = self.selected_subtitle.get("id") if isinstance(self.selected_subtitle, dict) else None

        for track in tracks:
            act = self.subtitles_menu.addAction(track.get("title") or track.get("language") or "Субтитры")
            act.setCheckable(True)
            act.setChecked(bool(selected_id and track.get("id") == selected_id))
            act.triggered.connect(lambda checked=False, tr=dict(track): self._on_subtitle_selected(tr))
            self.subtitles_group.addAction(act)

    def _rebuild_chapters_menu(self, chapters: list[dict]) -> None:
        self.chapters_menu.clear()
        if not chapters:
            empty_act = self.chapters_menu.addAction("Нет глав")
            empty_act.setEnabled(False)
            return

        for ch in chapters:
            start_sec = float(ch.get("start_time") or 0.0)
            title = str(ch.get("title") or "Глава")
            act = self.chapters_menu.addAction(f"[{fmt_time(start_sec)}] {title}")
            act.triggered.connect(lambda checked=False, t=start_sec: self._jump_to_chapter(t))

    def _open_settings_menu(self) -> None:
        self._idle_timer.stop()
        self._set_video_cursor_hidden(False)
        self._animate_controls(True)
        menu_size = self.settings_menu.sizeHint()
        top_left = self.settings_btn.mapToGlobal(self.settings_btn.rect().topLeft())
        pos = top_left
        pos.setY(top_left.y() - menu_size.height() - 4)
        self.settings_menu.popup(pos)

    def _set_fullscreen(self, enabled: bool) -> None:
        if enabled and getattr(self, "_is_pip_active", False):
            self._sync_mode_buttons_state()
            self.statusBar().showMessage("Полноэкранный режим недоступен в окне PiP", 2500)
            return

        if enabled and getattr(self, "audio_only_mode", False):
            self._sync_mode_buttons_state()
            self.statusBar().showMessage("Полноэкранный режим недоступен в аудио-режиме", 2500)
            return

        if enabled:
            if self.pages.currentWidget() is not self.player_page:
                return
            if not self.isFullScreen():
                self._pre_fullscreen_geometry = self.geometry()
            self.top_bar_widget.hide()
            self.nav_bar_widget.hide()
            self.player_meta_bar.hide()
            self.statusBar().hide()
            self.main_layout.setContentsMargins(0, 0, 0, 0)
            self.main_layout.setSpacing(0)
            self.showFullScreen()
            self._sync_mode_buttons_state()
        else:
            was_cursor_hidden = self._cursor_hidden
            self.top_bar_widget.show()
            self.nav_bar_widget.show()
            self.player_meta_bar.show()
            self.statusBar().show()
            self.main_layout.setContentsMargins(16, 14, 16, 14)
            self.main_layout.setSpacing(10)
            if self.isFullScreen():
                self.showNormal()
                if self._pre_fullscreen_geometry is not None and self._pre_fullscreen_geometry.isValid():
                    self.setGeometry(self._pre_fullscreen_geometry)
            self._pre_fullscreen_geometry = None
            self._sync_mode_buttons_state()
            if was_cursor_hidden and self._mouse_in_video and not self.is_paused:
                QTimer.singleShot(0, lambda: self._set_video_cursor_hidden(True))

    def _toggle_fullscreen(self) -> None:
        self._set_fullscreen(not self.isFullScreen())

    def _exit_fullscreen(self) -> None:
        if self.isFullScreen():
            self._set_fullscreen(False)

    def _change_volume_by(self, delta_pct: int) -> None:
        if self.search_input.hasFocus():
            return
        
        new_vol = max(0, min(100, self.vol_slider.value() + delta_pct))
        self.vol_slider.setValue(new_vol)
        self.statusBar().showMessage(f"Громкость: {new_vol}%", 1500)
        if not self.is_paused and self.pages.currentWidget() is self.player_page:
            self._on_user_activity_in_video()

    def _start_media_probes(self, url: str) -> None:
        for worker in (self.quality_worker, self.subtitles_worker, self.meta_worker):
            if worker and worker.isRunning():
                worker.blockSignals(True)

        is_local = Path(url).is_file()

        if not is_local:
            self.quality_worker = QualityWorker(url, parent=self)
            self.quality_worker.qualities_ready.connect(self._on_qualities_ready)
            self.quality_worker.start()

        self.selected_subtitle = None
        self._rebuild_subtitles_menu([])
        self.subtitles_worker = SubtitlesWorker(url, parent=self)
        self.subtitles_worker.subtitles_ready.connect(self._on_subtitles_ready)
        self.subtitles_worker.start()

        self.chapters = []
        self.sponsor_segments = []
        self._rebuild_chapters_menu([])
        if is_local:
            self.sponsor_status_action.setText("Сегментов: 0")
            self.seek_slider.setSponsorSegments([], self.player.duration if self.player else 1.0)
        else:
            self.sponsor_status_action.setText("Сегментов: загрузка…")
            self.seek_slider.setSponsorSegments([], self.player.duration if self.player else 1.0)
            self.meta_worker = ChaptersAndSponsorWorker(url, parent=self)
            self.meta_worker.chapters_ready.connect(self._on_chapters_ready)
            self.meta_worker.sponsor_ready.connect(self._on_sponsor_ready)
            self.meta_worker.start()

    def _on_qualities_ready(self, heights: list[int]) -> None:
        if getattr(self, "_is_playing_local", False):
            return
        if heights:
            self._rebuild_quality_menu(heights)

    def _on_audio_tracks_changed(self, tracks: list[dict]) -> None:
        self._rebuild_audio_menu(tracks)

    def _on_subtitles_ready(self, tracks: list[dict]) -> None:
        self._rebuild_subtitles_menu(tracks)

    def _on_chapters_ready(self, chapters: list[dict]) -> None:
        self.chapters = chapters or []
        self._rebuild_chapters_menu(self.chapters)

    def _on_sponsor_ready(self, segments: list[dict]) -> None:
        self.sponsor_segments = segments or []
        self.sponsor_status_action.setText(f"Сегментов: {len(self.sponsor_segments)}")
        if self.player:
            self.player.set_segments(self.sponsor_segments)
            dur = self.player.duration if self.player.duration > 0 else 1.0
            self.seek_slider.setSponsorSegments(self.sponsor_segments, dur)

    def _jump_to_chapter(self, seconds: float) -> None:
        if self.player:
            self.player.seek(seconds)
            self.statusBar().showMessage(f"Переход к главе: {fmt_time(seconds)}", 2500)

    def _on_sponsor_toggle(self, checked: bool) -> None:
        self.auto_skip_sponsors = bool(checked)
        if self.player:
            self.player.set_auto_skip_sponsors(self.auto_skip_sponsors)
        state_txt = "включён" if self.auto_skip_sponsors else "выключен"
        self.statusBar().showMessage(f"Автопропуск SponsorBlock {state_txt}", 2500)

    def _on_segment_skipped(self, category: str) -> None:
        self.statusBar().showMessage(f"SponsorBlock: пропущен сегмент ({category})", 3000)

    def _on_quality_selected(self, max_height: int | None) -> None:
        if getattr(self, "_is_playing_local", False):
            return
        self.selected_max_height = max_height
        if self.player:
            self.player.set_quality(max_height)
            self.player.set_segments(self.sponsor_segments)
            self.is_paused = False
            self.pause_btn.setText("Ⅱ")
            desc = "Авто (макс.)" if not max_height else f"до {max_height}p"
            self.statusBar().showMessage(f"Качество: {desc}", 3000)

    def _on_speed_selected(self, speed: float) -> None:
        self.selected_speed = float(speed)
        if self.player:
            self.player.set_speed(self.selected_speed)
        self.statusBar().showMessage(f"Скорость: {self.selected_speed:g}x", 2500)

    def _on_audio_selected(self, track_id: int, label: str) -> None:
        self.selected_audio_id = int(track_id)
        if self.player:
            self.player.set_audio_track(self.selected_audio_id)
        self.statusBar().showMessage(f"Аудиодорожка: {label}", 3000)

    def _on_subtitle_selected(self, track: dict | None) -> None:
        self.selected_subtitle = dict(track) if track else None
        if self.player:
            self.player.set_subtitle(self.selected_subtitle)
        if self.selected_subtitle:
            self.statusBar().showMessage(
                f"Субтитры: {self.selected_subtitle.get('title') or self.selected_subtitle.get('language')}",
                3000,
            )
        else:
            self.statusBar().showMessage("Субтитры выключены", 2500)

    def _start_search(self, query: str, append: bool = False) -> None:
        clean_query = (query or "").strip()
        if not clean_query:
            return

        self.search_input.clearFocus()

        old_worker = self.search_worker
        self.search_worker = None
        if old_worker is not None:
            try:
                old_worker.results_ready.disconnect()
                old_worker.failed.disconnect()
                old_worker.finished.disconnect()
            except Exception:
                pass
            if old_worker.isRunning():
                old_worker.cancel()

        self._enter_mini_player_if_active()
        self._pending_channel_url = None
        direct_url = normalize_direct_url(clean_query) if not append else None
        self._pending_direct_url = direct_url

        self._search_append_mode = bool(append)
        if not append:
            self._active_search_query = clean_query
            self._search_next_start_index = 1
            self._channel_inflight_urls.clear()
            self._channel_done_urls.clear()
            self._grid_channel_queues.pop(id(self.results_grid), None)
            if self.channel_info_worker is not None and self._active_channel_grid is self.results_grid:
                old_w = self.channel_info_worker
                self.channel_info_worker = None
                self._active_channel_grid = None
                self._retire_thread(old_w)
            self.load_more_results_btn.hide()

        self.search_button.setEnabled(False)
        self.load_more_results_btn.setEnabled(False)
        self.cancel_button.show()

        if self._pending_direct_url:
            self.status_label.setText("Проверяю ссылку…")
            self.pages.setCurrentWidget(self.home_page)
        elif append:
            self.results_status.setText(f"Догружаю результаты по запросу: «{clean_query}»…")
            self.pages.setCurrentWidget(self.results_page)
        else:
            self.results_status.setText(f"Ищу по запросу: «{clean_query}»…")
            self.results_grid.clear()
            self.results_nav_btn.show()
            self.pages.setCurrentWidget(self.results_page)

        start_idx = self._search_next_start_index if append else 1
        worker = SearchWorker(
            query=clean_query,
            limit=self._search_page_size,
            start_index=start_idx,
            parent=self,
        )
        self.search_worker = worker
        worker.results_ready.connect(
            lambda items, is_app=bool(append), w=worker: (
                self._on_search_results(items, append=is_app)
                if self.search_worker is w
                else None
            )
        )
        worker.failed.connect(
            lambda err, is_app=bool(append), w=worker: (
                self._on_search_failed(err, append=is_app)
                if self.search_worker is w
                else None
            )
        )
        worker.finished.connect(
            lambda *args, w=worker: self._on_search_finished() if self.search_worker is w else None
        )
        worker.start()

    def _on_search_submitted(self) -> None:
        query = self.search_input.text().strip()
        if not query:
            QMessageBox.warning(self, "YouWatch", "Введите поисковый запрос или ссылку.")
            self.search_input.setFocus()
            return

        self._start_search(query=query, append=False)

    def _load_more_search_results(self) -> None:
        # Берём актуальный текст из строки поиска; если пусто — откатываемся на сохранённый запрос
        query = self.search_input.text().strip() or self._active_search_query
        if not query:
            return
        if normalize_direct_url(query):
            return
        if query != self._active_search_query:
            self._start_search(query=query, append=False)
            return
        self._start_search(query=query, append=True)

    def _collect_current_results_pool(self) -> list[dict]:
        cards = getattr(self.results_grid, "_cards", None)
        if isinstance(cards, list) and cards:
            return [
                dict(card.video)
                for card in cards
                if isinstance(getattr(card, "video", None), dict)
                and str(card.video.get("url") or "").strip()
            ]
        return []

    def _on_search_finished(self) -> None:
        self.search_button.setEnabled(True)
        self.load_more_results_btn.setEnabled(True)
        self.search_input.clearFocus()
        self.cancel_button.hide()
        self.search_worker = None
        self._pending_channel_url = None

    def _cancel_search(self) -> None:
        if self.search_worker and self.search_worker.isRunning():
            was_append = self._search_append_mode
            self._pending_direct_url = None
            self._pending_channel_url = None
            self._search_append_mode = False
            self.search_worker.cancel()
            if was_append and self.results_grid.count() > 0:
                self.load_more_results_btn.show()
                self.results_status.setText(
                    f"Найдено видео: {self.results_grid.count()} (дозагрузка отменена)"
                )
            else:
                self.status_label.setText("Поиск отменён.")

    def _on_search_failed(self, error_msg: str, append: bool = False) -> None:
        cleaned = clean_error_text(error_msg)
        self.search_input.clearFocus()
        self._search_append_mode = False

        if append:
            if self.results_grid.count() > 0:
                self.load_more_results_btn.show()
            self.results_status.setText(
                f"Найдено видео: {self.results_grid.count()} • Ошибка дозагрузки: {cleaned}"
            )
            return

        if self._pending_channel_url:
            self._pending_channel_url = None
            self.load_more_results_btn.hide()
            self.results_status.setText(f"Не удалось загрузить видео канала: {cleaned}")
            self.results_grid.set_empty_message(f"Не удалось загрузить канал: {cleaned}")
            return

        if self._pending_direct_url:
            fallback_url = self._pending_direct_url
            self._pending_direct_url = None
            self.statusBar().showMessage(
                f"Предпроверка вернула ошибку ({cleaned}), пробую прямой запуск…",
                5000,
            )
            self.play_video(fallback_url, source="link", meta={"url": fallback_url})
            return

        self.load_more_results_btn.hide()
        self.pages.setCurrentWidget(self.home_page)
        self.status_label.setText(f"Ошибка поиска: {cleaned}")

    def _on_search_results(self, items: list[dict], append: bool = False) -> None:
        self.search_input.clearFocus()
        is_channel_feed = bool(self._pending_channel_url)
        self._pending_channel_url = None
        self._search_append_mode = False

        if self._pending_direct_url and not is_channel_feed and not append:
            direct_url = self._pending_direct_url
            self._pending_direct_url = None
            first_item = items[0] if items else {}
            target_url = first_item.get("url") or direct_url
            meta = dict(first_item) if isinstance(first_item, dict) else {"url": target_url}
            meta["url"] = target_url
            self.play_video(target_url, source="link", meta=meta)
            return

        self._pending_direct_url = None

        if not append:
            self.results_grid.clear()
            if not items:
                self.load_more_results_btn.hide()
                msg = "Видео канала не найдены." if is_channel_feed else "Ничего не найдено."
                self.results_status.setText(msg)
                self.results_grid.set_empty_message(msg)
                self.results_nav_btn.hide()
                return

            self._search_next_start_index = len(items) + 1
            prefix = "Видео канала" if is_channel_feed else "Найдено видео"
            self.results_status.setText(f"{prefix}: {len(items)} (нажмите на видео для запуска)")
            self.results_nav_btn.show()
            self.results_grid.set_videos(items)
            if not is_channel_feed and not normalize_direct_url(self._active_search_query):
                self.load_more_results_btn.show()
            else:
                self.load_more_results_btn.hide()
            self.pages.setCurrentWidget(self.results_page)
            self._resolve_missing_channels(items, self.results_grid)
            return

        # Режим дозагрузки (append=True)
        existing_items = self._collect_current_results_pool()
        existing_urls = {str(x.get("url") or "").strip() for x in existing_items}
        existing_ids = {
            str(x.get("id") or "").strip() or extract_youtube_id(str(x.get("url") or ""))
            for x in existing_items
        }
        existing_ids.discard("")

        new_unique: list[dict] = []
        for it in (items or []):
            u = str(it.get("url") or "").strip()
            vid = str(it.get("id") or "").strip() or extract_youtube_id(u)
            if not u or u in existing_urls or (vid and vid in existing_ids):
                continue
            existing_urls.add(u)
            if vid:
                existing_ids.add(vid)
            new_unique.append(it)

        self._search_next_start_index += max(len(items or []), self._search_page_size)
        total_count = self.results_grid.count() + len(new_unique)

        if new_unique:
            self.results_grid.append_videos(new_unique)
            self.load_more_results_btn.show()
            self._resolve_missing_channels(new_unique, self.results_grid)
            self.results_status.setText(
                f"Найдено видео: {total_count} (+{len(new_unique)}) по запросу «{self._active_search_query}»"
            )
        else:
            if self.results_grid.count() > 0:
                self.load_more_results_btn.show()
            self.results_status.setText(
                f"Найдено видео: {self.results_grid.count()} — новых результатов по запросу «{self._active_search_query}» больше нет."
            )

    def _resolve_player_channel(self, url: str, force: bool = True) -> None:
        clean_url = str(url or "").strip()
        if not clean_url or not clean_url.startswith(("http://", "https://")):
            return

        ch_name = str(self._current_video_meta.get("channel") or "").strip()
        ch_id = str(self._current_video_meta.get("channel_id") or "").strip()
        ch_url = str(self._current_video_meta.get("channel_url") or "").strip()
        saved = self.subs_store.find(ch_id, ch_url, ch_name) or {}

        local_changed = False
        for key in ("channel", "channel_id", "channel_url", "avatar_url", "subscribers_text"):
            if not str(self._current_video_meta.get(key) or "").strip() and saved.get(key):
                self._current_video_meta[key] = str(saved[key]).strip()
                local_changed = True
        if local_changed:
            self._sync_player_subscribe_button()

        av_url = str(self._current_video_meta.get("avatar_url") or "").strip()
        subs_txt = str(self._current_video_meta.get("subscribers_text") or "").strip()
        has_valid_name = bool(ch_name and ch_name not in ("Неизвестный канал", "—", "Канал не указан"))

        if not force and has_valid_name and av_url and subs_txt:
            self._sync_player_subscribe_button()
            return

        if self.player_channel_worker and self.player_channel_worker.isRunning():
            self.player_channel_worker.blockSignals(True)
            self.player_channel_worker.cancel()

        worker = ChannelInfoWorker([clean_url], parent=self)
        self.player_channel_worker = worker
        worker.channel_resolved.connect(
            lambda resolved_url, extra, w=worker, target_url=clean_url: (
                self._on_player_channel_meta_resolved(resolved_url, extra)
                if self.player_channel_worker is w
                and str(self._current_video_meta.get("url") or "").strip() == target_url
                else None
            )
        )
        worker.start()

    def _on_player_channel_meta_resolved(self, url: str, extra: dict) -> None:
        current_url = str(self._current_video_meta.get("url") or "").strip()
        if current_url != str(url or "").strip() or not isinstance(extra, dict):
            return

        updated = False
        for key in ("channel", "channel_id", "channel_url", "avatar_url", "subscribers_text", "title"):
            val = str(extra.get(key) or "").strip()
            if not val:
                continue
            cur = str(self._current_video_meta.get(key) or "").strip()
            if (
                not cur
                or key in ("avatar_url", "subscribers_text", "channel_id", "channel_url")
                or (key == "channel" and cur in ("Неизвестный канал", "Канал не указан", "—"))
                or (key == "title" and cur == current_url)
            ):
                if cur != val:
                    self._current_video_meta[key] = val
                    updated = True

        if updated:
            if self.subs_store.is_subscribed(
                str(self._current_video_meta.get("channel_id") or ""),
                str(self._current_video_meta.get("channel_url") or ""),
                str(self._current_video_meta.get("channel") or ""),
            ):
                self.subs_store.add_or_update(self._current_video_meta)
                self._refresh_subscriptions_page()

            self._sync_player_subscribe_button()
            self._sync_mini_player_meta()

    def play_video(
        self,
        url: str,
        max_height: int | None = None,
        source: str = "app",
        meta: dict | None = None,
    ) -> None:
        clean_url = (url or "").strip()
        if not clean_url:
            QMessageBox.warning(self, "YouWatch", "Введите ссылку на видео.")
            return

        info = dict(meta or {})
        info["url"] = clean_url
        if self._current_play_url and self._current_play_url != clean_url:
            self._save_current_playback_position()

        self._current_play_url = clean_url
        self._resume_done_gen = 0
        self._last_playback_pos = 0.0
        self._last_playback_dur = float(info.get("duration") or 0.0)
        self._resume_attempts = 0
        self._play_generation += 1
        self._manual_seek_target = None
        self._manual_seek_guard_until = 0.0

        is_local_file = Path(clean_url).is_file()
        self._set_local_playback_mode(is_local_file)

        if not self.incognito:
            vid_for_pos = str(info.get("id") or "").strip() or extract_youtube_id(clean_url)
            self._pending_resume_pos = self.progress_store.get_position(clean_url, vid_for_pos)
        else:
            self._pending_resume_pos = 0.0

        self._current_video_meta = info
        self._sync_player_subscribe_button()
        self._sync_player_playlist_buttons(self._current_video_meta)
        if not is_local_file:
            self._resolve_player_channel(clean_url, force=(source == "link"))

        if not self.incognito and not is_local_file:
            vid = str(info.get("id") or "").strip() or extract_youtube_id(clean_url)
            thumb = str(info.get("thumbnail") or "").strip()
            if not thumb and vid and len(vid) == 11:
                thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"

            self.history_store.add_watch(
                source=source,
                url=clean_url,
                title=info.get("title"),
                channel=info.get("channel"),
                duration=info.get("duration") if isinstance(info.get("duration"), int) else None,
                thumbnail=thumb,
                avatar_url=info.get("avatar_url"),
                video_id=vid,
                meta_line=info.get("meta_line"),
                channel_url=info.get("channel_url"),
                channel_id=info.get("channel_id"),
            )
            self._refresh_history_lists()
            self._recommendations_loaded_once = False

        self._exit_pip(expand_player=False)
        self.mini_player_bar.hide()
        self._attach_video_frame_to(self._player_video_grid, is_mini=False)
        self._sync_mini_player_meta()

        if self.player is not None:
            self.player.stop()
            self.player.deleteLater()
            self.player = None

        self.selected_audio_id = None
        self._rebuild_audio_menu([])
        target_height = self.selected_max_height if max_height is None else max_height
        self.pages.setCurrentWidget(self.player_page)
        self.search_input.clearFocus()
        self.is_paused = False
        self.pause_btn.setText("Ⅱ")

        self._animate_controls(True)
        self._set_video_cursor_hidden(False)
        self._idle_timer.start(IDLE_TIMEOUT_MS)

        self.player = EmbeddedMpvPlayer(self.video_frame, self)
        self.player.muted = bool(getattr(self, "is_muted", False))
        if self.audio_only_mode and hasattr(self.player, "set_audio_only"):
            try:
                self.player.set_audio_only(True)
            except Exception:
                pass
        self._sync_audio_only_ui()
        self.player.set_volume(self.vol_slider.value())
        self.player.set_speed(self.selected_speed)
        self.player.set_auto_skip_sponsors(self.auto_skip_sponsors)
        self.player.position_changed.connect(self._on_position_changed)
        self.player.segment_skipped.connect(self._on_segment_skipped)
        self.player.tracks_changed.connect(self._on_audio_tracks_changed)
        self.player.error.connect(lambda msg: QMessageBox.warning(self, "Ошибка плеера", clean_error_text(msg)))
        self.player.play(clean_url, max_height=target_height)
        self._progress_save_timer.start()
        if self._pending_resume_pos >= 5.0:
            gen = self._play_generation
            QTimer.singleShot(600, lambda g=gen: self._try_apply_pending_resume(g))
        if not getattr(self, "_starting_from_queue", False):
            self._is_playing_playlist = False
            self._play_queue = []
            self._queue_index = -1
        self._repeat_handled_track_key = ""
        self._sync_repeat_button_state()
        self._start_media_probes(clean_url)

    def _set_local_playback_mode(self, is_local: bool) -> None:
        self._is_playing_local = bool(is_local)
        if hasattr(self, "quality_menu") and self.quality_menu is not None:
            self.quality_menu.setEnabled(not self._is_playing_local)
            act = self.quality_menu.menuAction()
            if act is not None:
                act.setEnabled(not self._is_playing_local)
                act.setText("Качество (локальный файл)" if self._is_playing_local else "Качество")

    def _sync_mode_buttons_state(self) -> None:
        in_audio = bool(getattr(self, "audio_only_mode", False))
        in_pip = bool(getattr(self, "_is_pip_active", False))
        in_fs = bool(self.isFullScreen())

        if hasattr(self, "audio_mode_btn"):
            can_use_audio = not (in_pip or in_fs)
            if not can_use_audio and in_audio:
                self.audio_only_mode = False
                in_audio = False
                self._sync_audio_only_ui()
                if self.player is not None and hasattr(self.player, "set_audio_only"):
                    try:
                        self.player.set_audio_only(False)
                    except Exception:
                        pass

            self.audio_mode_btn.blockSignals(True)
            self.audio_mode_btn.setEnabled(can_use_audio)
            self.audio_mode_btn.setChecked(in_audio)
            self.audio_mode_btn.setText("🎵 Аудио: Вкл" if in_audio else "🎵 Аудио")
            self.audio_mode_btn.blockSignals(False)

        can_use_video_modes = not (in_audio or in_pip)
        if hasattr(self, "fullscreen_btn"):
            self.fullscreen_btn.setEnabled(can_use_video_modes)
        if hasattr(self, "pip_btn"):
            self.pip_btn.setEnabled(not in_audio)

    def _toggle_pause(self) -> None:
        if not self.player:
            return
        self.player.toggle_pause()
        self.is_paused = not self.is_paused
        icon = "▶" if self.is_paused else "Ⅱ"
        self.pause_btn.setText(icon)
        self.mini_pause_btn.setText(icon)
        if self.is_paused:
            self._idle_timer.stop()
            self._set_video_cursor_hidden(False)
            self._animate_controls(True)
        else:
            self._idle_timer.start(IDLE_TIMEOUT_MS)

    def _is_typing_in_input(self) -> bool:
        fw = QApplication.focusWidget()
        return isinstance(fw, (QLineEdit,))

    def _seek_to_percent(self, percent: int) -> None:
        if self._is_typing_in_input():
            return
        if self.pages.currentWidget() is not self.player_page:
            return
        dur = self._effective_duration()
        if not self.player or dur <= 0:
            return
        pct = max(0, min(90, int(percent)))
        target = dur * (pct / 100.0)
        self._pending_resume_pos = 0.0
        self._resume_done_gen = self._play_generation
        self._manual_seek_target = target
        self._manual_seek_guard_until = time.monotonic() + 2.0
        self._last_playback_pos = target
        self._last_playback_dur = dur
        if not self.seek_slider.isSliderDown():
            self.seek_slider.setValue(int((target / dur) * 1000))
        self.time_label.setText(f"{fmt_time(target)} / {fmt_time(dur)}")
        self.player.seek(target)
        self.statusBar().showMessage(f"Перемотка на {pct}% ({fmt_time(target)})", 1500)
        if not self.is_paused:
            self._on_user_activity_in_video()

    def _activate_space_2x_boost(self) -> None:
        if not self._space_held or self.player is None:
            return
        self._space_boost_active = True
        self._speed_before_hold = float(self.selected_speed)
        self._space_was_paused_before_hold = bool(self.is_paused)
        if self.is_paused:
            self.player.toggle_pause()
            self.is_paused = False
            self.pause_btn.setText("Ⅱ")
            self.mini_pause_btn.setText("Ⅱ")
        self.player.set_speed(2.0)
        self.statusBar().showMessage("Скорость 2x (удерживайте пробел)", 1200)

    def _on_space_press(self) -> bool:
        if self._is_typing_in_input() or self.player is None:
            return False
        if self.pages.currentWidget() is not self.player_page and not self.mini_player_bar.isVisible():
            return False
        if self._space_held:
            return True
        self._space_held = True
        self._space_boost_active = False
        self._space_hold_timer.start()
        return True

    def _on_space_release(self) -> bool:
        if not self._space_held:
            return False
        self._space_held = False
        self._space_hold_timer.stop()

        if self._space_boost_active:
            self._space_boost_active = False
            if self.player is not None:
                self.player.set_speed(self._speed_before_hold)
                if self._space_was_paused_before_hold and not self.is_paused:
                    self.player.toggle_pause()
                    self.is_paused = True
                    self.pause_btn.setText("▶")
                    self.mini_pause_btn.setText("▶")
            self.statusBar().showMessage(f"Скорость: {self._speed_before_hold:g}x", 1500)
            return True

        self._toggle_pause()
        return True

    def _stop_video(self, switch_page: bool = True) -> None:
        self._idle_timer.stop()
        self._progress_save_timer.stop()
        self._save_current_playback_position()
        self._current_play_url = ""
        self._pending_resume_pos = 0.0
        self._set_video_cursor_hidden(False)
        self._animate_controls(True)
        self._exit_fullscreen()
        was_mini = self.mini_player_bar.isVisible()
        self.mini_player_bar.hide()
        self._exit_pip(expand_player=False)
        self._current_video_meta = {}
        self._sync_player_playlist_buttons(None)
        self._set_local_playback_mode(False)
        self._is_playing_playlist = False
        self._play_queue = []
        self._queue_index = -1
        self._repeat_handled_track_key = ""
        self._sync_repeat_button_state()
        if was_mini or self.player is not None:
            self._attach_video_frame_to(self._player_video_grid, is_mini=False)
        if self.player:
            self.player.stop()
            self.player.deleteLater()
            self.player = None
        if switch_page:
            target = self.results_page if self.results_grid.count() > 0 else self.home_page
            self.pages.setCurrentWidget(target)

    def _change_volume(self, value: int) -> None:
        if value > 0 and getattr(self, "is_muted", False):
            self.is_muted = False
            if self.player is not None and hasattr(self.player, "set_muted"):
                try:
                    self.player.set_muted(False)
                except Exception:
                    pass
        self.vol_label.setText(f"{value}%")
        if self.player:
            self.player.set_volume(value)

    def _effective_duration(self) -> float:
        if self.player is not None:
            try:
                p_dur = float(getattr(self.player, "duration", 0.0) or 0.0)
                if p_dur > 0:
                    return p_dur
            except Exception:
                pass
        return max(0.0, float(self._last_playback_dur or 0.0))

    def _mark_manual_seek(self, target_sec: float) -> None:
        self._pending_resume_pos = 0.0
        self._resume_done_gen = self._play_generation
        self._manual_seek_target = max(0.0, float(target_sec))
        self._manual_seek_guard_until = time.monotonic() + 2.0
        self._last_playback_pos = self._manual_seek_target
        dur = self._effective_duration()
        if dur > 0:
            self._last_playback_dur = dur
            if not self.seek_slider.isSliderDown():
                self.seek_slider.setValue(int((self._manual_seek_target / dur) * 1000))
            self.time_label.setText(f"{fmt_time(self._manual_seek_target)} / {fmt_time(dur)}")
        self._save_current_playback_position()

    def _seek_from_slider(self) -> None:
        QToolTip.hideText()
        dur = self._effective_duration()
        if self.player and dur > 0:
            target = (self.seek_slider.value() / 1000.0) * dur
            self._mark_manual_seek(target)
            self.player.seek(target)
        if not self.is_paused:
            self._idle_timer.start(IDLE_TIMEOUT_MS)

    def _seek_by(self, delta_sec: float) -> None:
        if self.search_input.hasFocus():
            return
        dur = self._effective_duration()
        if not self.player or dur <= 0:
            return
        base_pos = (
            float(self._manual_seek_target)
            if self._manual_seek_target is not None and time.monotonic() < self._manual_seek_guard_until
            else float(self._last_playback_pos or 0.0)
        )
        target = max(0.0, min(dur, base_pos + delta_sec))
        self._mark_manual_seek(target)
        self.player.seek(target)
        self.statusBar().showMessage(f"Перемотка: {fmt_time(target)}", 1500)
        if not self.is_paused and self.pages.currentWidget() is self.player_page:
            self._on_user_activity_in_video()

    def _show_seek_tooltip(self, value: int) -> None:
        if self.player and self.player.duration > 0:
            target = (value / 1000.0) * self.player.duration
            QToolTip.showText(
                QCursor.pos(),
                f"{fmt_time(target)} / {fmt_time(self.player.duration)}",
                self.seek_slider,
            )

    def _on_position_changed(self, pos: float, dur: float) -> None:
        raw_pos = max(0.0, float(pos or 0.0))
        real_dur = float(dur or 0.0)
        if real_dur <= 0.0 and self.player is not None:
            try:
                real_dur = float(getattr(self.player, "duration", 0.0) or 0.0)
            except Exception:
                real_dur = 0.0

        if real_dur > 5.0 and raw_pos >= real_dur - 1.2:
            track_key = f"{self._play_generation}:{self._current_play_url}"
            if track_key != self._repeat_handled_track_key:
                self._repeat_handled_track_key = track_key
                if self.repeat_mode == "video":
                    self._repeat_handled_track_key = ""
                    self._mark_manual_seek(0.0)
                    if self.player:
                        self.player.seek(0.0)
                        if self.is_paused:
                            self._toggle_pause()
                elif self.repeat_mode == "playlist" and self._has_active_playlist():
                    next_idx = (self._queue_index + 1) % len(self._play_queue)
                    QTimer.singleShot(200, lambda idx=next_idx: self._play_queue_item(idx))
                elif (
                    self._auto_advance_enabled
                    and self._has_active_playlist()
                    and self._queue_index + 1 < len(self._play_queue)
                ):
                    QTimer.singleShot(250, lambda idx=self._queue_index + 1: self._play_queue_item(idx))

        if self._manual_seek_target is not None:
            now = time.monotonic()
            if now < self._manual_seek_guard_until:
                if abs(raw_pos - self._manual_seek_target) > 2.0:
                    return
            self._manual_seek_target = None

        self._last_playback_pos = raw_pos
        if real_dur > 0:
            self._last_playback_dur = real_dur

        if real_dur > 0:
            if self.sponsor_segments:
                self.seek_slider.setSponsorSegments(self.sponsor_segments, real_dur)
            if not self.seek_slider.isSliderDown():
                self.seek_slider.setValue(int((raw_pos / real_dur) * 1000))
                if self.player:
                    buf_val = int(((raw_pos + self.player.cache_duration) / real_dur) * 1000)
                    self.seek_slider.setBufferValue(buf_val)
        self.time_label.setText(f"{fmt_time(raw_pos)} / {fmt_time(real_dur)}")

        if not self.incognito and self._current_play_url and self.progress_store.is_finished(raw_pos, real_dur):
            vid = str(self._current_video_meta.get("id") or "").strip() or extract_youtube_id(self._current_play_url)
            self.progress_store.clear_position(self._current_play_url, vid)

    def _toggle_theme(self) -> None:
        self.theme = "light" if self.theme == "dark" else "dark"
        self._apply_theme()

    def _apply_theme(self) -> None:
        QApplication.instance().setStyleSheet(DARK if self.theme == "dark" else LIGHT)

    def closeEvent(self, event) -> None:
        self._idle_timer.stop()
        self._progress_save_timer.stop()
        self._save_current_playback_position()
        self._set_video_cursor_hidden(False)
        self._exit_pip(expand_player=False)
        if self._pip_window is not None:
            self._pip_window.close()
        for worker in (
            self.search_worker,
            self.recs_worker,
            self.quality_worker,
            self.subtitles_worker,
            self.meta_worker,
            self.channel_info_worker,
            self.player_channel_worker,
            self.channel_profile_worker,
        ):
            if worker and worker.isRunning():
                if hasattr(worker, "cancel"):
                    worker.cancel()
                else:
                    worker.blockSignals(True)
                worker.wait(1200)
        if self.playlist_items_worker and self.playlist_items_worker.isRunning():
            self.playlist_items_worker.cancel()
            self.playlist_items_worker.wait(1200)
        if self.player:
            self.player.stop()
            self.player.deleteLater()
            self.player = None
        for job in list(getattr(self, "_active_downloads", []) or []):
            job.blockSignals(True)
            proc = getattr(job, "process", None)
            if proc is not None and proc.state() != QProcess.ProcessState.NotRunning:
                proc.blockSignals(True)
                proc.terminate()
                if not proc.waitForFinished(1000):
                    proc.kill()
                    proc.waitForFinished(500)
        for t in list(self._retired_threads):
            if t.isRunning():
                if hasattr(t, "cancel"):
                    t.cancel()
                t.wait(1200)
        super().closeEvent(event)


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("YouWatch")
    win = YouWatchWindow()

    icon_path = get_resource_path("data/icon.ico")  # или data/logo.png
    if icon_path.exists():
        app_icon = QIcon(str(icon_path))
        app.setWindowIcon(app_icon)
        win.setWindowIcon(app_icon)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())