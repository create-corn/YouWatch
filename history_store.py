from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any
import os


def _default_history_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    target = Path(base) / "YouWatch" / "history.json"
    legacy = Path(__file__).resolve().parent / "data/history.json"
    if not target.exists() and legacy.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
    return target

HISTORY_FILE = _default_history_path()
MAX_ITEMS_PER_BUCKET = 200


class HistoryStore:
    """Простое JSON-хранилище истории просмотров с разделением на 'app' и 'link'."""

    def __init__(self, path: Path = HISTORY_FILE) -> None:
        self.path = path
        self.data: dict[str, list[dict[str, Any]]] = {"app": [], "link": []}
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            self.data = {"app": [], "link": []}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                app_list = raw.get("app") if isinstance(raw.get("app"), list) else []
                link_list = raw.get("link") if isinstance(raw.get("link"), list) else []
                self.data = {
                    "app": [x for x in app_list if isinstance(x, dict)],
                    "link": [x for x in link_list if isinstance(x, dict)],
                }
        except Exception:
            self.data = {"app": [], "link": []}

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def add_watch(
        self,
        source: str,
        url: str,
        title: str | None = None,
        channel: str | None = None,
        duration: int | None = None,
        thumbnail: str | None = None,
        avatar_url: str | None = None,
        video_id: str | None = None,
        meta_line: str | None = None,
        channel_url: str | None = None,
        channel_id: str | None = None,
    ) -> None:
        bucket = "link" if source == "link" else "app"
        clean_url = (url or "").strip()
        if not clean_url:
            return

        now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
        items = self.data.setdefault(bucket, [])

        existing = next((x for x in items if x.get("url") == clean_url), None)
        final_title = (title or "").strip() or (existing.get("title") if existing else "") or clean_url
        final_channel = (channel or "").strip() or (existing.get("channel") if existing else "") or "—"
        final_duration = duration if isinstance(duration, int) else (existing.get("duration") if existing else None)
        final_thumb = (thumbnail or "").strip() or (existing.get("thumbnail") if existing else "") or ""
        final_avatar = (avatar_url or "").strip() or (existing.get("avatar_url") if existing else "") or ""
        final_id = (video_id or "").strip() or (existing.get("id") if existing else "") or ""
        final_meta = (meta_line or "").strip() or (existing.get("meta_line") if existing else "") or ""
        final_ch_url = (channel_url or "").strip() or (existing.get("channel_url") if existing else "") or ""
        final_ch_id = (channel_id or "").strip() or (existing.get("channel_id") if existing else "") or ""

        filtered = [x for x in items if x.get("url") != clean_url]
        entry = {
            "id": final_id,
            "url": clean_url,
            "title": final_title,
            "channel": final_channel,
            "channel_url": final_ch_url,
            "channel_id": final_ch_id,
            "duration": final_duration,
            "thumbnail": final_thumb,
            "avatar_url": final_avatar,
            "meta_line": final_meta,
            "watched_at": now_str,
        }
        filtered.insert(0, entry)
        self.data[bucket] = filtered[:MAX_ITEMS_PER_BUCKET]
        self.save()

    def get_items(self, source: str) -> list[dict[str, Any]]:
        bucket = "link" if source == "link" else "app"
        return list(self.data.get(bucket, []))

    def clear(self, source: str | None = None) -> None:
        if source in ("app", "link"):
            self.data[source] = []
        else:
            self.data = {"app": [], "link": []}
        self.save()