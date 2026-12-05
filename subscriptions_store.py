from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
import os


def _default_subscriptions_path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    target = Path(base) / "YouWatch" / "subscriptions.json"
    legacy = Path(__file__).resolve().parent / "data/subscriptions.json"
    if not target.exists() and legacy.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(legacy.read_text(encoding="utf-8"), encoding="utf-8")
    return target


class SubscriptionsStore:
    """Хранилище подписок на каналы в JSON."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or _default_subscriptions_path()
        self.data: dict[str, list[dict[str, Any]]] = {"channels": []}
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            self.data = {"channels": []}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("channels"), list):
                self.data = {"channels": [x for x in raw["channels"] if isinstance(x, dict)]}
            else:
                self.data = {"channels": []}
        except Exception:
            self.data = {"channels": []}

    def save(self) -> None:
        try:
            self.path.write_text(
                json.dumps(self.data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    @staticmethod
    def _norm_key(channel_id: str = "", channel_url: str = "", channel_name: str = "") -> str:
        cid = (channel_id or "").strip().lower()
        if cid:
            return f"id:{cid}"
        curl = (channel_url or "").strip().rstrip("/").lower()
        for suffix in ("/videos", "/shorts", "/playlists", "/streams", "/featured", "/about"):
            if curl.endswith(suffix):
                curl = curl[: -len(suffix)]
        if curl:
            return f"url:{curl}"
        name = (channel_name or "").strip().lower()
        if name and name not in ("неизвестный канал", "—", "канал"):
            return f"name:{name}"
        return ""

    def get_all(self) -> list[dict[str, Any]]:
        return list(self.data.get("channels", []))

    def find(
        self,
        channel_id: str = "",
        channel_url: str = "",
        channel_name: str = "",
    ) -> dict[str, Any] | None:
        target = self._norm_key(channel_id, channel_url, channel_name)
        if not target:
            return None
        for ch in self.data.get("channels", []):
            key = self._norm_key(
                str(ch.get("channel_id") or ""),
                str(ch.get("channel_url") or ""),
                str(ch.get("channel") or ""),
            )
            if key and key == target:
                return dict(ch)
        return None

    def is_subscribed(
        self,
        channel_id: str = "",
        channel_url: str = "",
        channel_name: str = "",
    ) -> bool:
        return self.find(channel_id, channel_url, channel_name) is not None

    def add_or_update(self, info: dict[str, Any]) -> dict[str, Any]:
        ch_name = str(info.get("channel") or "").strip() or "Канал"
        ch_id = str(info.get("channel_id") or "").strip()
        ch_url = str(info.get("channel_url") or "").strip()
        avatar = str(info.get("avatar_url") or "").strip()
        subs = str(info.get("subscribers_text") or "").strip()

        target_key = self._norm_key(ch_id, ch_url, ch_name)
        existing: dict[str, Any] | None = None
        remaining: list[dict[str, Any]] = []
        for ch in self.data.get("channels", []):
            k = self._norm_key(
                str(ch.get("channel_id") or ""),
                str(ch.get("channel_url") or ""),
                str(ch.get("channel") or ""),
            )
            if target_key and k == target_key:
                existing = ch
            else:
                remaining.append(ch)

        entry = {
            "channel": ch_name if ch_name not in ("—", "Неизвестный канал") else (existing.get("channel") if existing else "Канал"),
            "channel_id": ch_id or (existing.get("channel_id") if existing else ""),
            "channel_url": ch_url or (existing.get("channel_url") if existing else ""),
            "avatar_url": avatar or (existing.get("avatar_url") if existing else ""),
            "subscribers_text": subs or (existing.get("subscribers_text") if existing else ""),
            "subscribed_at": existing.get("subscribed_at") if existing else datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        remaining.insert(0, entry)
        self.data["channels"] = remaining
        self.save()
        return entry

    def remove(
        self,
        channel_id: str = "",
        channel_url: str = "",
        channel_name: str = "",
    ) -> None:
        target = self._norm_key(channel_id, channel_url, channel_name)
        if not target:
            return
        self.data["channels"] = [
            ch
            for ch in self.data.get("channels", [])
            if self._norm_key(
                str(ch.get("channel_id") or ""),
                str(ch.get("channel_url") or ""),
                str(ch.get("channel") or ""),
            )
            != target
        ]
        self.save()

    def toggle(self, info: dict[str, Any]) -> tuple[bool, dict[str, Any]]:
        ch_id = str(info.get("channel_id") or "").strip()
        ch_url = str(info.get("channel_url") or "").strip()
        ch_name = str(info.get("channel") or "").strip()
        if self.is_subscribed(ch_id, ch_url, ch_name):
            self.remove(ch_id, ch_url, ch_name)
            return False, info
        saved = self.add_or_update(info)
        return True, saved