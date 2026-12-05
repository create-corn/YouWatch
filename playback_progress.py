from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from workers import extract_youtube_id


def _default_db_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / "YouWatch"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "playback_progress.sqlite3"


class PlaybackProgressStore:
    """Хранит позицию воспроизведения (в секундах) для незавершённых просмотров."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else _default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS playback_positions (
                    item_key TEXT PRIMARY KEY,
                    video_id TEXT,
                    url TEXT NOT NULL,
                    position_sec REAL NOT NULL DEFAULT 0.0,
                    duration_sec REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL DEFAULT 0.0,
                    extra_json TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_playback_video_id ON playback_positions(video_id)"
            )
            conn.commit()

    @staticmethod
    def make_key(url: str, video_id: str | None = None) -> str:
        clean_url = str(url or "").strip()
        vid = str(video_id or "").strip() or extract_youtube_id(clean_url)
        if vid and len(vid) == 11:
            return f"yt:{vid}"
        return f"url:{clean_url}"

    @staticmethod
    def is_finished(position_sec: float, duration_sec: float) -> bool:
        pos = max(0.0, float(position_sec or 0.0))
        dur = max(0.0, float(duration_sec or 0.0))
        if pos < 5.0:
            return False
        if dur > 0.0:
            remaining = dur - pos
            if remaining <= 10.0 or (pos / dur) >= 0.95:
                return True
        return False

    def save_position(
        self,
        url: str,
        position_sec: float,
        duration_sec: float = 0.0,
        video_id: str | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        clean_url = str(url or "").strip()
        if not clean_url:
            return

        vid = str(video_id or "").strip() or extract_youtube_id(clean_url)
        key = self.make_key(clean_url, vid)
        pos = max(0.0, float(position_sec or 0.0))
        dur = max(0.0, float(duration_sec or 0.0))

        # Если просмотр окончен — сбрасываем позицию в 0
        if self.is_finished(pos, dur):
            pos = 0.0

        # Если позиция совсем в начале (< 5 сек), нет смысла хранить ненулевой прогресс
        if pos < 5.0:
            pos = 0.0

        extra_dump = json.dumps(extra, ensure_ascii=False) if extra else None
        now_ts = time.time()

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO playback_positions (
                    item_key, video_id, url, position_sec, duration_sec, updated_at, extra_json
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_key) DO UPDATE SET
                    video_id = COALESCE(NULLIF(excluded.video_id, ''), playback_positions.video_id),
                    url = excluded.url,
                    position_sec = excluded.position_sec,
                    duration_sec = CASE
                        WHEN excluded.duration_sec > 0 THEN excluded.duration_sec
                        ELSE playback_positions.duration_sec
                    END,
                    updated_at = excluded.updated_at,
                    extra_json = COALESCE(excluded.extra_json, playback_positions.extra_json)
                """,
                (key, vid or None, clean_url, pos, dur, now_ts, extra_dump),
            )
            conn.commit()

    def clear_position(self, url: str, video_id: str | None = None) -> None:
        clean_url = str(url or "").strip()
        if not clean_url:
            return
        vid = str(video_id or "").strip() or extract_youtube_id(clean_url)
        key = self.make_key(clean_url, vid)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM playback_positions WHERE item_key = ?", (key,))
            conn.commit()

    def get_position(self, url: str, video_id: str | None = None) -> float:
        clean_url = str(url or "").strip()
        if not clean_url:
            return 0.0
        vid = str(video_id or "").strip() or extract_youtube_id(clean_url)
        key = self.make_key(clean_url, vid)

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT position_sec, duration_sec FROM playback_positions WHERE item_key = ?",
                (key,),
            ).fetchone()
            if not row and vid and len(vid) == 11:
                row = conn.execute(
                    "SELECT position_sec, duration_sec FROM playback_positions WHERE video_id = ? ORDER BY updated_at DESC LIMIT 1",
                    (vid,),
                ).fetchone()

        if not row:
            return 0.0

        pos = float(row["position_sec"] or 0.0)
        dur = float(row["duration_sec"] or 0.0)
        if pos < 5.0 or self.is_finished(pos, dur):
            return 0.0
        return pos