from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

PLAYLIST_WATCH_LATER = "sys_watch_later"
PLAYLIST_LIKED = "sys_liked"
PLAYLIST_DOWNLOADS = "sys_downloads"

SYSTEM_PLAYLISTS: list[dict] = [
    {
        "id": PLAYLIST_WATCH_LATER,
        "title": "Смотреть позже",
        "system": True,
    },
    {
        "id": PLAYLIST_LIKED,
        "title": "Понравившиеся",
        "system": True,
    },
    {
        "id": PLAYLIST_DOWNLOADS,
        "title": "Загрузки",
        "system": True,
    },
]


def _default_store_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    folder = Path(base) / "YouWatch"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "playlists.json"


def _normalize_video_item(video: dict) -> dict | None:
    if not isinstance(video, dict):
        return None
    url = str(video.get("url") or video.get("webpage_url") or "").strip()
    vid_id = str(video.get("id") or video.get("video_id") or "").strip()
    if not url and vid_id:
        url = f"https://www.youtube.com/watch?v={vid_id}"
    if not url:
        return None
    return {
        "id": vid_id,
        "url": url,
        "title": str(video.get("title") or url).strip(),
        "channel": str(video.get("channel") or "").strip(),
        "channel_url": str(video.get("channel_url") or "").strip(),
        "channel_id": str(video.get("channel_id") or "").strip(),
        "duration": video.get("duration") if isinstance(video.get("duration"), (int, float)) else None,
        "thumbnail": str(video.get("thumbnail") or "").strip(),
        "avatar_url": str(video.get("avatar_url") or "").strip(),
        "local_path": str(video.get("local_path") or "").strip(),
        "download_label": str(video.get("download_label") or "").strip(),
    }


def _is_same_video(a: dict, b: dict) -> bool:
    a_id = str(a.get("id") or a.get("video_id") or "").strip()
    b_id = str(b.get("id") or b.get("video_id") or "").strip()
    if a_id and b_id and a_id == b_id:
        return True
    a_url = str(a.get("url") or a.get("webpage_url") or "").strip()
    b_url = str(b.get("url") or b.get("webpage_url") or "").strip()
    return bool(a_url and b_url and a_url == b_url)


class PlaylistsStore:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else _default_store_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict = {"playlists": []}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            self._data = {"playlists": []}
            self._ensure_system_playlists()
            self._save()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("playlists"), list):
                self._data = {"playlists": [p for p in raw["playlists"] if isinstance(p, dict)]}
            else:
                self._data = {"playlists": []}
        except Exception:
            self._data = {"playlists": []}

        self._ensure_system_playlists()

    def _save(self) -> None:
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self.path)

    def _ensure_system_playlists(self) -> None:
        now = time.time()
        by_id = {
            str(p.get("id") or "").strip(): p
            for p in self._data["playlists"]
            if isinstance(p, dict) and str(p.get("id") or "").strip()
        }
        ordered: list[dict] = []
        system_ids: set[str] = set()

        for tpl in SYSTEM_PLAYLISTS:
            pid = tpl["id"]
            system_ids.add(pid)
            current = by_id.get(pid)
            norm_items: list[dict] = []
            if current is not None:
                for item in (current.get("items") or []):
                    nv = _normalize_video_item(item)
                    if nv:
                        norm_items.append(nv)
                created_at = current.get("created_at") if isinstance(current.get("created_at"), (int, float)) else now
                updated_at = current.get("updated_at") if isinstance(current.get("updated_at"), (int, float)) else now
            else:
                created_at = now
                updated_at = now

            ordered.append(
                {
                    "id": pid,
                    "title": tpl["title"],
                    "system": True,
                    "created_at": created_at,
                    "updated_at": updated_at,
                    "items": norm_items,
                }
            )

        for p in self._data["playlists"]:
            pid = str(p.get("id") or "").strip()
            if pid and pid not in system_ids:
                p["system"] = False
                if not isinstance(p.get("items"), list):
                    p["items"] = []
                ordered.append(p)

        self._data["playlists"] = ordered

    def is_system_playlist(self, playlist_id: str) -> bool:
        pid = str(playlist_id or "").strip()
        if pid in {PLAYLIST_WATCH_LATER, PLAYLIST_LIKED, PLAYLIST_DOWNLOADS}:
            return True
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                return bool(p.get("system"))
        return False

    def get_all(self) -> list[dict]:
        return [
            dict(p, system=bool(p.get("system")), items=[dict(i) for i in (p.get("items") or [])])
            for p in self._data["playlists"]
        ]

    def get_by_id(self, playlist_id: str) -> dict | None:
        pid = str(playlist_id or "").strip()
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                return dict(p, system=bool(p.get("system")), items=[dict(i) for i in (p.get("items") or [])])
        return None

    def create_playlist(self, title: str, items: list[dict] | None = None) -> dict:
        clean_title = (title or "").strip() or "Новый плейлист"
        now = time.time()
        norm_items = []
        for v in (items or []):
            nv = _normalize_video_item(v)
            if nv:
                norm_items.append(nv)

        playlist = {
            "id": uuid.uuid4().hex[:12],
            "title": clean_title,
            "system": False,
            "created_at": now,
            "updated_at": now,
            "items": norm_items,
        }
        self._ensure_system_playlists()
        sys_count = len(SYSTEM_PLAYLISTS)
        self._data["playlists"].insert(sys_count, playlist)
        self._save()
        return dict(playlist, items=[dict(i) for i in norm_items])

    def rename_playlist(self, playlist_id: str, new_title: str) -> bool:
        pid = str(playlist_id or "").strip()
        clean_title = (new_title or "").strip()
        if not pid or not clean_title or self.is_system_playlist(pid):
            return False
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                p["title"] = clean_title
                p["updated_at"] = time.time()
                self._save()
                return True
        return False

    def delete_playlist(self, playlist_id: str) -> bool:
        pid = str(playlist_id or "").strip()
        if not pid or self.is_system_playlist(pid):
            return False
        before = len(self._data["playlists"])
        self._data["playlists"] = [
            p for p in self._data["playlists"] if str(p.get("id") or "") != pid or bool(p.get("system"))
        ]
        if len(self._data["playlists"]) != before:
            self._save()
            return True
        return False

    def has_video(self, playlist_id: str, video: dict | None) -> bool:
        if not video:
            return False
        pid = str(playlist_id or "").strip()
        target = _normalize_video_item(video)
        if not pid or not target:
            return False
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                for existing in (p.get("items") or []):
                    if isinstance(existing, dict) and _is_same_video(existing, target):
                        return True
        return False

    has_video_in_playlist = has_video

    def add_video(self, playlist_id: str, video: dict, allow_duplicates: bool | None = None) -> bool:
        pid = str(playlist_id or "").strip()
        item = _normalize_video_item(video)
        if not pid or not item:
            return False
        if allow_duplicates is None:
            allow_duplicates = (pid == PLAYLIST_DOWNLOADS)
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                items = p.setdefault("items", [])
                if not allow_duplicates:
                    for existing in items:
                        if isinstance(existing, dict) and _is_same_video(existing, item):
                            return False
                items.append(item)
                p["updated_at"] = time.time()
                self._save()
                return True
        return False

    def toggle_video(self, playlist_id: str, video: dict) -> bool:
        """Добавляет видео, если его нет, или удаляет, если уже есть. Возвращает True, если видео теперь в плейлисте."""
        pid = str(playlist_id or "").strip()
        item = _normalize_video_item(video)
        if not pid or not item:
            return False
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                items = p.setdefault("items", [])
                for idx, existing in enumerate(items):
                    if isinstance(existing, dict) and _is_same_video(existing, item):
                        items.pop(idx)
                        p["updated_at"] = time.time()
                        self._save()
                        return False
                items.append(item)
                p["updated_at"] = time.time()
                self._save()
                return True
        return False

    toggle_video_in_playlist = toggle_video

    def remove_video(self, playlist_id: str, index: int) -> bool:
        pid = str(playlist_id or "").strip()
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                items = p.get("items") or []
                if 0 <= index < len(items):
                    items.pop(index)
                    p["updated_at"] = time.time()
                    self._save()
                    return True
        return False

    def move_video(self, playlist_id: str, from_index: int, to_index: int) -> bool:
        pid = str(playlist_id or "").strip()
        for p in self._data["playlists"]:
            if str(p.get("id") or "") == pid:
                items = p.get("items") or []
                if 0 <= from_index < len(items) and 0 <= to_index < len(items) and from_index != to_index:
                    item = items.pop(from_index)
                    items.insert(to_index, item)
                    p["updated_at"] = time.time()
                    self._save()
                    return True
        return False

    def save_external_playlist(self, title: str, items: list[dict], channel_name: str = "") -> dict:
        base_title = (title or "").strip() or "Плейлист канала"
        if channel_name and channel_name.strip() and channel_name.strip().lower() not in base_title.lower():
            final_title = f"{base_title} ({channel_name.strip()})"
        else:
            final_title = base_title
        return self.create_playlist(final_title, items=items)