from __future__ import annotations

import re
import threading
import urllib.parse
import urllib.request
from typing import Any

from PySide6.QtCore import QObject, QThread, Signal
from yt_dlp import YoutubeDL


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_YT_ID_RE = re.compile(
    r"(?:v=|/v/|/embed/|/shorts/|youtu\.be/)([A-Za-z0-9_-]{11})"
)


def clean_error_text(text: str) -> str:
    cleaned = _ANSI_RE.sub("", str(text or "")).strip()
    return cleaned or "Неизвестная ошибка"


def extract_youtube_id(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    m = _YT_ID_RE.search(raw)
    if m:
        return m.group(1)
    try:
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        v_list = qs.get("v")
        if v_list and len(v_list[0]) == 11:
            return v_list[0]
    except Exception:
        pass
    return ""


def _format_views_ru(views: Any) -> str:
    if not isinstance(views, (int, float)) or views < 0:
        return ""
    v = int(views)
    if v >= 1_000_000_000:
        return f"{v / 1_000_000_000:.1f}".replace(".", ",") + " млрд просмотров"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}".replace(".", ",") + " млн просмотров"
    if v >= 1_000:
        return f"{v // 1_000} тыс. просмотров"
    return f"{v} просмотров"


def _format_subs_ru(count: Any) -> str:
    if not isinstance(count, (int, float)) or count < 0:
        return ""
    v = int(count)
    if v >= 1_000_000_000:
        return f"{v / 1_000_000_000:.1f}".replace(".", ",") + " млрд подписчиков"
    if v >= 1_000_000:
        return f"{v / 1_000_000:.1f}".replace(".", ",") + " млн подписчиков"
    if v >= 1_000:
        return f"{v // 1_000} тыс. подписчиков"
    return f"{v} подписчиков"


def _is_channel_avatar_url(url: str, width: Any = None, height: Any = None) -> bool:
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    lower = u.lower()
    # Отсекаем превью видео (i.ytimg.com) и явные баннеры
    if "i.ytimg.com" in lower or "vi_webp" in lower:
        return False
    if isinstance(width, (int, float)) and isinstance(height, (int, float)) and width > 0 and height > 0:
        ratio = width / height
        # Аватар канала квадратный (около 1:1), а превью/баннеры обычно вытянутые
        if ratio < 0.75 or ratio > 1.35:
            return False
    return True


def _extract_avatar_from_info(info: dict[str, Any], allow_entry_thumbs: bool = False) -> str:
    if not isinstance(info, dict):
        return ""

    for key in ("channel_thumbnail", "uploader_thumbnail", "avatar_url"):
        val = info.get(key)
        if isinstance(val, str) and _is_channel_avatar_url(val):
            return val.strip()

    thumbs = info.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        candidates: list[tuple[int, str]] = []
        for t in thumbs:
            if not isinstance(t, dict):
                continue
            url = str(t.get("url") or "").strip()
            w = t.get("width")
            h = t.get("height")
            id_str = str(t.get("id") or "").lower()
            if "avatar" in id_str or "profile" in id_str or "yt3.ggpht.com" in url.lower() or "yt3.googleusercontent.com" in url.lower():
                if _is_channel_avatar_url(url, w, h):
                    score = int(w or h or 100)
                    candidates.append((score, url))
        if candidates:
            # Берём чёткий квадратный аватар (например около 176-800px, но не самый мелкий 48px, если есть покрупнее)
            candidates.sort(key=lambda pair: pair[0])
            for score, url in reversed(candidates):
                if score <= 1024:
                    return url
            return candidates[-1][1]

    if allow_entry_thumbs:
        val = info.get("thumbnail")
        if isinstance(val, str) and _is_channel_avatar_url(val):
            return val.strip()

    return ""


def _pick_thumbnail(entry: dict[str, Any]) -> str:
    thumb = entry.get("thumbnail")
    if isinstance(thumb, str) and thumb.strip().startswith(("http://", "https://")):
        return thumb.strip()
    thumbs = entry.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t in reversed(thumbs):
            if isinstance(t, dict) and str(t.get("url") or "").startswith(("http://", "https://")):
                return str(t["url"]).strip()
    return ""


def _normalize_url(entry: dict[str, Any]) -> str:
    for key in ("webpage_url", "url", "original_url"):
        val = entry.get(key)
        if isinstance(val, str) and val.strip():
            s = val.strip()
            if s.startswith(("http://", "https://")):
                return s
            if len(s) == 11 and re.fullmatch(r"[A-Za-z0-9_-]{11}", s):
                return f"https://www.youtube.com/watch?v={s}"
            if s.startswith("/"):
                return "https://www.youtube.com" + s
    vid = str(entry.get("id") or "").strip()
    if len(vid) == 11 and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
        return f"https://www.youtube.com/watch?v={vid}"
    return ""


def _normalize_entry(entry: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        return None

    url = _normalize_url(entry)
    if not url:
        return None

    video_id = str(entry.get("id") or "").strip() or extract_youtube_id(url)
    title = str(entry.get("title") or "Без названия").strip()

    channel = (
        entry.get("channel")
        or entry.get("uploader")
        or entry.get("author")
        or entry.get("channel_name")
        or entry.get("playlist_uploader")
        or ""
    )
    channel_id = str(
        entry.get("channel_id")
        or entry.get("uploader_id")
        or ""
    ).strip()
    channel_url = str(
        entry.get("channel_url")
        or entry.get("uploader_url")
        or ""
    ).strip()

    if not channel_url and channel_id:
        channel_url = f"https://www.youtube.com/channel/{channel_id}"

    if not str(channel).strip():
        channel = "Неизвестный канал"

    duration_raw = entry.get("duration")
    duration = int(duration_raw) if isinstance(duration_raw, (int, float)) else None

    views_text = _format_views_ru(entry.get("view_count"))
    upload_text = str(entry.get("upload_date") or "").strip()
    if len(upload_text) == 8 and upload_text.isdigit():
        upload_text = f"{upload_text[6:8]}.{upload_text[4:6]}.{upload_text[0:4]}"

    meta_parts = [p for p in (views_text, upload_text) if p]
    thumb = _pick_thumbnail(entry)
    if not thumb and video_id and len(video_id) == 11:
        thumb = f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"

    return {
        "id": video_id,
        "title": title,
        "url": url,
        "channel": str(channel).strip(),
        "channel_id": channel_id,
        "channel_url": channel_url,
        "duration": duration,
        "thumbnail": thumb,
        "avatar_url": str(entry.get("channel_thumbnail") or entry.get("uploader_thumbnail") or "").strip(),
        "meta_line": " • ".join(meta_parts),
    }


class _QuietYdlLogger:
    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


class SearchWorker(QThread):
    results_ready = Signal(list)
    failed = Signal(str)

    def __init__(
        self,
        query: str,
        limit: int = 12,
        start_index: int = 1,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.query = (query or "").strip()
        self.limit = max(1, int(limit))
        self.start_index = max(1, int(start_index))
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        if self.cancel_event.is_set():
            return

        is_url = self.query.startswith(("http://", "https://"))
        end_index = self.start_index + self.limit - 1

        if is_url:
            target = self.query
        else:
            # Для ytsearch запрашиваем до end_index включительно и отрезаем уже пройденные позиции
            target = f"ytsearch{end_index}:{self.query}"

        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": True,
        }
        if is_url:
            opts["playlist_items"] = f"{self.start_index}:{end_index}"

        try:
            with YoutubeDL(opts) as ydl:
                if self.cancel_event.is_set():
                    return
                info = ydl.extract_info(target, download=False) or {}
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(str(exc))
            return

        if self.cancel_event.is_set():
            return

        entries = info.get("entries") if isinstance(info, dict) else None
        items: list[dict[str, Any]] = []
        if isinstance(entries, list):
            slice_entries = entries if is_url else entries[self.start_index - 1 :]
            for raw in slice_entries:
                if self.cancel_event.is_set():
                    return
                norm = _normalize_entry(raw)
                if norm:
                    items.append(norm)
        elif isinstance(info, dict) and self.start_index == 1:
            norm = _normalize_entry(info)
            if norm:
                items.append(norm)

        self.results_ready.emit(items)


class RecommendationsWorker(QThread):
    progress_changed = Signal(str)
    recommendations_ready = Signal(list, list)

    def __init__(
        self,
        seed_videos: list[dict[str, Any]],
        excluded_urls: set[str],
        excluded_ids: set[str],
        per_seed_limit: int = 5,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.seed_videos = list(seed_videos or [])
        self.excluded_urls = set(excluded_urls or set())
        self.excluded_ids = set(excluded_ids or set())
        self.per_seed_limit = max(2, int(per_seed_limit))
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    @staticmethod
    def _build_topic_query(seed: dict[str, Any]) -> str:
        title = str(seed.get("title") or "").strip()
        words = re.findall(r"[A-Za-zА-Яа-яЁё0-9]{3,}", title)
        stop = {"видео", "смотреть", "онлайн", "official", "video", "shorts", "часть", "серия"}
        filtered = [w for w in words if w.lower() not in stop]
        if filtered:
            return " ".join(filtered[:4])
        ch = str(seed.get("channel") or "").strip()
        return ch if ch and ch not in ("Неизвестный канал", "—") else title[:40]

    def run(self) -> None:
        collected: list[dict[str, Any]] = []
        seen_urls = set(self.excluded_urls)
        seen_ids = set(self.excluded_ids)
        used_queries: list[str] = []

        total = len(self.seed_videos)
        for idx, seed in enumerate(self.seed_videos, start=1):
            if self.cancel_event.is_set():
                return
            query = self._build_topic_query(seed)
            if not query:
                continue
            used_queries.append(query)
            self.progress_changed.emit(f"Подбираю по теме ({idx}/{total}): «{query}»…")

            try:
                with YoutubeDL({
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "extract_flat": True,
                }) as ydl:
                    if self.cancel_event.is_set():
                        return
                    data = ydl.extract_info(f"ytsearch{self.per_seed_limit}:{query}", download=False) or {}
            except Exception:
                continue

            entries = data.get("entries") if isinstance(data, dict) else None
            if not isinstance(entries, list):
                continue

            for raw in entries:
                if self.cancel_event.is_set():
                    return
                norm = _normalize_entry(raw)
                if not norm:
                    continue
                u = norm["url"]
                vid = norm.get("id") or extract_youtube_id(u)
                if u in seen_urls or (vid and vid in seen_ids):
                    continue
                seen_urls.add(u)
                if vid:
                    seen_ids.add(vid)
                norm["seed_topic"] = query
                collected.append(norm)

        if not self.cancel_event.is_set():
            self.recommendations_ready.emit(collected, used_queries)


class ChannelInfoWorker(QThread):
    """Догружает название канала, URL канала, аватарку, подписчиков и метаданные."""

    channel_resolved = Signal(str, dict)

    def __init__(self, urls: list[str], parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.urls = [str(u).strip() for u in (urls or []) if str(u).strip()]
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    @staticmethod
    def _extract_subs(data: Any) -> str:
        if not isinstance(data, dict):
            return ""
        for key in ("channel_follower_count", "subscriber_count", "subscribers"):
            val = data.get(key)
            if isinstance(val, (int, float)) and val >= 0:
                return _format_subs_ru(val)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""

    @staticmethod
    def _clean_channel_url(channel_url: str, channel_id: str, uploader_id: str) -> str:
        u = (channel_url or "").strip()
        if not u and uploader_id.startswith("@"):
            u = f"https://www.youtube.com/{uploader_id}"
        if not u and channel_id:
            u = f"https://www.youtube.com/channel/{channel_id}"
        u = u.rstrip("/")
        for suffix in ("/videos", "/shorts", "/playlists", "/streams", "/featured", "/about"):
            if u.endswith(suffix):
                u = u[: -len(suffix)]
        return u

    def run(self) -> None:
        channel_cache: dict[str, tuple[str, str]] = {}

        for url in self.urls:
            if self.cancel_event.is_set():
                return
            try:
                with YoutubeDL({
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "noplaylist": True,
                    "logger": _QuietYdlLogger(),
                }) as ydl:
                    if self.cancel_event.is_set():
                        return
                    info = ydl.extract_info(url, download=False) or {}
            except Exception:
                continue

            if not isinstance(info, dict) or self.cancel_event.is_set():
                continue

            channel = str(
                info.get("channel")
                or info.get("uploader")
                or info.get("author")
                or info.get("channel_name")
                or ""
            ).strip()
            channel_id = str(info.get("channel_id") or info.get("uploader_id") or "").strip()
            channel_url = str(info.get("channel_url") or info.get("uploader_url") or "").strip()
            if not channel_url and channel_id:
                channel_url = f"https://www.youtube.com/channel/{channel_id}"

            subs_text = _format_subs_ru(
                info.get("channel_follower_count") or info.get("subscriber_count")
            )
            avatar_url = _extract_avatar_from_info(info, allow_entry_thumbs=False)

            if (not avatar_url or not subs_text) and channel_url:
                base_ch = channel_url.rstrip("/")
                for suffix in ("/videos", "/shorts", "/playlists", "/streams", "/featured", "/about"):
                    if base_ch.endswith(suffix):
                        base_ch = base_ch[: -len(suffix)]
                if base_ch in channel_cache:
                    cached_av, cached_subs = channel_cache[base_ch]
                    avatar_url = avatar_url or cached_av
                    subs_text = subs_text or cached_subs
                else:
                    try:
                        with YoutubeDL({
                            "quiet": True,
                            "no_warnings": True,
                            "skip_download": True,
                            "playlist_items": "1:1",
                            "logger": _QuietYdlLogger(),
                        }) as ch_ydl:
                            if self.cancel_event.is_set():
                                return
                            ch_info = ch_ydl.extract_info(base_ch, download=False) or {}
                        fetched_av = _extract_avatar_from_info(ch_info, allow_entry_thumbs=True)
                        fetched_subs = (
                            _format_subs_ru(
                                ch_info.get("channel_follower_count") or ch_info.get("subscriber_count")
                            )
                            if isinstance(ch_info, dict)
                            else ""
                        )
                        channel_cache[base_ch] = (fetched_av, fetched_subs)
                        avatar_url = avatar_url or fetched_av
                        subs_text = subs_text or fetched_subs
                    except Exception:
                        channel_cache[base_ch] = ("", "")

            views_text = _format_views_ru(info.get("view_count"))
            upload_text = str(info.get("upload_date") or "").strip()
            if len(upload_text) == 8 and upload_text.isdigit():
                upload_text = f"{upload_text[6:8]}.{upload_text[4:6]}.{upload_text[0:4]}"
            meta_parts = [p for p in (views_text, upload_text) if p]

            payload: dict[str, Any] = {}
            if channel:
                payload["channel"] = channel
            if channel_id:
                payload["channel_id"] = channel_id
            if channel_url:
                payload["channel_url"] = channel_url
            if avatar_url:
                payload["avatar_url"] = avatar_url
            if meta_parts:
                payload["meta_line"] = " • ".join(meta_parts)
            if subs_text:
                payload["subscribers_text"] = subs_text

            if payload:
                self.channel_resolved.emit(url, payload)


class ChannelProfileWorker(QThread):
    """Загружает шапку канала и страницу элементов вкладки videos / shorts / playlists."""

    profile_ready = Signal(dict)
    # tab_key, items, page_num, has_more
    tab_page_ready = Signal(str, list, int, bool)
    failed = Signal(str, str)

    def __init__(
        self,
        channel_url: str,
        channel_name: str = "",
        channel_id: str = "",
        tab_key: str = "videos",
        limit: int = 24,
        start_index: int = 1,
        page_num: int = 1,
        fetch_profile: bool = True,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.channel_url = (channel_url or "").strip()
        self.channel_name = (channel_name or "").strip()
        self.channel_id = (channel_id or "").strip()
        self.tab_key = tab_key if tab_key in ("videos", "shorts", "playlists") else "videos"
        self.limit = max(1, int(limit))
        self.start_index = max(1, int(start_index))
        self.page_num = max(1, int(page_num))
        self.fetch_profile = fetch_profile
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def _base_channel_url(self) -> str:
        u = self.channel_url
        if not u and self.channel_id:
            u = f"https://www.youtube.com/channel/{self.channel_id}"
        u = u.rstrip("/")
        for suffix in ("/videos", "/shorts", "/playlists", "/streams", "/featured", "/about"):
            if u.endswith(suffix):
                u = u[: -len(suffix)]
        return u

    def run(self) -> None:
        base_url = self._base_channel_url()
        if not base_url:
            self.failed.emit(self.tab_key, "Не указан URL канала")
            return

        if self.fetch_profile and not self.cancel_event.is_set():
            try:
                with YoutubeDL({
                    "quiet": True,
                    "no_warnings": True,
                    "skip_download": True,
                    "extract_flat": True,
                    "playlist_items": "1:1",
                }) as ydl:
                    raw_about = ydl.extract_info(base_url, download=False) or {}
                if isinstance(raw_about, dict) and not self.cancel_event.is_set():
                    resolved_name = str(
                        raw_about.get("channel")
                        or raw_about.get("uploader")
                        or raw_about.get("title")
                        or self.channel_name
                        or "Канал"
                    ).strip()
                    resolved_id = str(raw_about.get("channel_id") or raw_about.get("id") or self.channel_id).strip()
                    avatar = _extract_avatar_from_info(raw_about, allow_entry_thumbs=True)
                    subs = _format_subs_ru(raw_about.get("channel_follower_count"))
                    self.profile_ready.emit({
                        "channel": resolved_name,
                        "channel_id": resolved_id,
                        "channel_url": base_url,
                        "avatar_url": avatar,
                        "subscribers_text": subs,
                    })
            except Exception:
                pass

        if self.cancel_event.is_set():
            return

        end_index = self.start_index + self.limit - 1
        tab_url = f"{base_url}/{self.tab_key}"
        try:
            with YoutubeDL({
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
                "playlist_items": f"{self.start_index}:{end_index}",
            }) as ydl:
                if self.cancel_event.is_set():
                    return
                data = ydl.extract_info(tab_url, download=False) or {}
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(self.tab_key, str(exc))
            return

        if self.cancel_event.is_set():
            return

        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            self.tab_page_ready.emit(self.tab_key, [], self.page_num, False)
            return

        raw_count = len(entries)
        fallback_channel = str(
            (data.get("channel") if isinstance(data, dict) else None)
            or (data.get("uploader") if isinstance(data, dict) else None)
            or self.channel_name
            or "Канал"
        ).strip()
        fallback_avatar = _extract_avatar_from_info(data, allow_entry_thumbs=True)

        normalized: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        for raw in entries:
            if self.cancel_event.is_set():
                return
            if not isinstance(raw, dict):
                continue
            item = _normalize_entry(raw)
            if not item:
                continue
            if not item.get("channel") or item["channel"] == "Неизвестный канал":
                item["channel"] = fallback_channel
            if not item.get("channel_url"):
                item["channel_url"] = base_url
            if not item.get("channel_id") and self.channel_id:
                item["channel_id"] = self.channel_id
            if not item.get("avatar_url") and fallback_avatar:
                item["avatar_url"] = fallback_avatar
            if item["url"] in seen_urls:
                continue
            seen_urls.add(item["url"])
            normalized.append(item)

        has_more = raw_count >= self.limit and len(normalized) > 0
        self.tab_page_ready.emit(self.tab_key, normalized, self.page_num, has_more)


class QualityWorker(QThread):
    qualities_ready = Signal(list)

    def __init__(self, url: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = url

    def run(self) -> None:
        try:
            with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                info = ydl.extract_info(self.url, download=False) or {}
        except Exception:
            self.qualities_ready.emit([])
            return

        heights: set[int] = set()
        for fmt in (info.get("formats") or []):
            if isinstance(fmt, dict) and fmt.get("vcodec") != "none":
                h = fmt.get("height")
                if isinstance(h, int) and h > 0:
                    heights.add(h)
        self.qualities_ready.emit(sorted(heights))


class SubtitlesWorker(QThread):
    subtitles_ready = Signal(list)

    def __init__(self, url: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = url

    def run(self) -> None:
        try:
            with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                info = ydl.extract_info(self.url, download=False) or {}
        except Exception:
            self.subtitles_ready.emit([])
            return

        tracks: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for bucket_key, is_auto in (("subtitles", False), ("automatic_captions", True)):
            bucket = info.get(bucket_key)
            if not isinstance(bucket, dict):
                continue
            for lang, fmts in bucket.items():
                if not isinstance(fmts, list) or not fmts:
                    continue
                valid_fmts = [
                    f for f in fmts
                    if isinstance(f, dict) and str(f.get("url") or "").strip().startswith(("http://", "https://"))
                ]
                if not valid_fmts:
                    continue
                chosen = next(
                    (f for f in valid_fmts if str(f.get("ext") or "").lower() in ("vtt", "srt")),
                    valid_fmts[0],
                )
                track_id = f"{bucket_key}:{lang}"
                if track_id in seen_ids:
                    continue
                seen_ids.add(track_id)
                name = str(chosen.get("name") or lang).strip()
                if is_auto:
                    name = f"{name} (авто)"
                tracks.append({
                    "id": track_id,
                    "language": str(lang),
                    "title": name,
                    "url": str(chosen["url"]).strip(),
                })
        self.subtitles_ready.emit(tracks)


class ChaptersAndSponsorWorker(QThread):
    chapters_ready = Signal(list)
    sponsor_ready = Signal(list)

    def __init__(self, url: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.url = url

    def run(self) -> None:
        info: dict[str, Any] = {}
        try:
            with YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True}) as ydl:
                info = ydl.extract_info(self.url, download=False) or {}
        except Exception:
            self.chapters_ready.emit([])
            self.sponsor_ready.emit([])
            return

        raw_chapters = info.get("chapters")
        chapters: list[dict[str, Any]] = []
        if isinstance(raw_chapters, list):
            for ch in raw_chapters:
                if isinstance(ch, dict) and "start_time" in ch:
                    chapters.append({
                        "start_time": float(ch.get("start_time") or 0.0),
                        "end_time": float(ch.get("end_time") or 0.0),
                        "title": str(ch.get("title") or "Глава"),
                    })
        self.chapters_ready.emit(chapters)

        sponsor_segs: list[dict[str, Any]] = []
        vid = str(info.get("id") or "").strip() or extract_youtube_id(self.url)
        if vid and len(vid) == 11:
            try:
                import json
                categories = json.dumps(["sponsor", "selfpromo", "interaction", "intro", "outro", "preview", "filler"])
                api_url = (
                    "https://sponsor.ajay.app/api/skipSegments?"
                    + urllib.parse.urlencode({"videoID": vid, "categories": categories})
                )
                req = urllib.request.Request(api_url, headers={"User-Agent": "YouWatch/1.0"})
                with urllib.request.urlopen(req, timeout=6) as resp:
                    if resp.status == 200:
                        payload = json.loads(resp.read().decode("utf-8", errors="replace"))
                        if isinstance(payload, list):
                            for entry in payload:
                                if not isinstance(entry, dict):
                                    continue
                                seg = entry.get("segment")
                                if isinstance(seg, list) and len(seg) >= 2:
                                    cat = str(entry.get("category") or "sponsor")
                                    color = "#00d400" if cat == "sponsor" else "#00a8ff"
                                    sponsor_segs.append({
                                        "start": float(seg[0]),
                                        "end": float(seg[1]),
                                        "category": cat,
                                        "color": color,
                                    })
            except Exception:
                pass

        if not sponsor_segs:
            raw_sponsor = info.get("sponsorblock_chapters")
            if isinstance(raw_sponsor, list):
                for seg in raw_sponsor:
                    if isinstance(seg, dict) and "start_time" in seg and "end_time" in seg:
                        cat = str(seg.get("category") or "sponsor")
                        color = "#00d400" if cat == "sponsor" else "#00a8ff"
                        sponsor_segs.append({
                            "start": float(seg["start_time"]),
                            "end": float(seg["end_time"]),
                            "category": cat,
                            "color": color,
                        })

        self.sponsor_ready.emit(sponsor_segs)

class PlaylistItemsWorker(QThread):
    """Загружает страницу видео и метаданные плейлиста (например, плейлиста канала)."""

    # title, items, page_num, has_more
    playlist_page_ready = Signal(str, list, int, bool)
    failed = Signal(str)

    def __init__(
        self,
        playlist_url: str,
        fallback_title: str = "Плейлист",
        fallback_channel: str = "",
        limit: int = 50,
        start_index: int = 1,
        page_num: int = 1,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.playlist_url = (playlist_url or "").strip()
        self.fallback_title = (fallback_title or "Плейлист").strip()
        self.fallback_channel = (fallback_channel or "").strip()
        self.limit = max(1, int(limit))
        self.start_index = max(1, int(start_index))
        self.page_num = max(1, int(page_num))
        self.cancel_event = threading.Event()

    def cancel(self) -> None:
        self.cancel_event.set()

    def run(self) -> None:
        if not self.playlist_url:
            self.failed.emit("Не указан URL плейлиста")
            return
        if self.cancel_event.is_set():
            return

        end_index = self.start_index + self.limit - 1
        try:
            with YoutubeDL({
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "extract_flat": True,
                "playlist_items": f"{self.start_index}:{end_index}",
            }) as ydl:
                if self.cancel_event.is_set():
                    return
                data = ydl.extract_info(self.playlist_url, download=False) or {}
        except Exception as exc:
            if not self.cancel_event.is_set():
                self.failed.emit(str(exc))
            return

        if self.cancel_event.is_set():
            return

        title = str(
            (data.get("title") if isinstance(data, dict) else None)
            or self.fallback_title
            or "Плейлист"
        ).strip()
        channel = str(
            (data.get("channel") if isinstance(data, dict) else None)
            or (data.get("uploader") if isinstance(data, dict) else None)
            or self.fallback_channel
            or ""
        ).strip()

        entries = data.get("entries") if isinstance(data, dict) else None
        raw_count = len(entries) if isinstance(entries, list) else 0
        items: list[dict[str, Any]] = []
        seen_urls: set[str] = set()

        if isinstance(entries, list):
            for raw in entries:
                if self.cancel_event.is_set():
                    return
                norm = _normalize_entry(raw)
                if not norm:
                    continue
                if channel and (not norm.get("channel") or norm["channel"] == "Неизвестный канал"):
                    norm["channel"] = channel
                if norm["url"] in seen_urls:
                    continue
                seen_urls.add(norm["url"])
                items.append(norm)
        elif isinstance(data, dict):
            norm = _normalize_entry(data)
            if norm:
                items.append(norm)
                raw_count = 1

        has_more = raw_count >= self.limit and len(items) > 0
        self.playlist_page_ready.emit(title, items, self.page_num, has_more)