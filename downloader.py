from __future__ import annotations

from pathlib import Path
import random
import re
import string
import os
import shutil

from PySide6.QtCore import QObject, QProcess, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from app_player import BASE_DIR, find_ytdlp


local_app_data = os.environ.get("LOCALAPPDATA")
DOWNLOADS_DIR = (
    Path(local_app_data) / "YouWatch"
    if local_app_data
    else Path.home() / "AppData" / "Local" / "YouWatch"
)

QUALITY_CHOICES: list[tuple[str, str, int | None]] = [
    ("Макс (Авто)", "auto", None),
    ("2160p (4K)", "2160", 2160),
    ("1440p (2K)", "1440", 1440),
    ("1080p (Full HD)", "1080", 1080),
    ("720p (HD)", "720", 720),
    ("480p", "480", 480),
    ("360p", "360", 360),
    ("Только аудио (MP3/M4A)", "audio", None),
]

SUBTITLE_CHOICES: list[tuple[str, str]] = [
    ("Не скачивать", ""),
    ("Русские [ru]", "ru"),
    ("Английские [en]", "en"),
    ("Японские [ja]", "ja"),
]


def find_ffmpeg() -> Path | None:
    for folder in (BASE_DIR, BASE_DIR / "player"):
        for name in ("ffmpeg.exe", "ffmpeg"):
            candidate = folder / name
            if candidate.is_file():
                return candidate.resolve()
    found = shutil.which("ffmpeg")
    return Path(found).resolve() if found else None


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", (name or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned[:140] or "video"


def _make_short_id(length: int = 4) -> str:
    chars = string.ascii_uppercase + string.digits
    return "ID" + "".join(random.choices(chars, k=length))


def build_unique_download_title(
    base_title: str,
    existing_items: list[dict],
    downloads_dir: Path = DOWNLOADS_DIR,
    use_id_tag: bool = True,
) -> tuple[str, str]:
    """
    Возвращает (display_title, file_stem) так, чтобы повторные скачивания
    не перезаписывали существующие файлы и отличались в списке загрузок.
    """
    clean_base = (base_title or "").strip() or "Без названия"
    existing_titles = {
        str(i.get("title") or "").strip().lower()
        for i in (existing_items or [])
        if isinstance(i, dict)
    }
    existing_stems = {
        Path(str(i.get("local_path") or "")).stem.lower()
        for i in (existing_items or [])
        if isinstance(i, dict) and str(i.get("local_path") or "").strip()
    }
    if downloads_dir.exists():
        for p in downloads_dir.iterdir():
            if p.is_file():
                existing_stems.add(p.stem.lower())

    safe_base = _sanitize_filename(clean_base)
    if clean_base.lower() not in existing_titles and safe_base.lower() not in existing_stems:
        return clean_base, safe_base

    if use_id_tag:
        for _ in range(25):
            tag = _make_short_id(4)
            candidate_title = f"{clean_base} [{tag}]"
            candidate_stem = _sanitize_filename(candidate_title)
            if candidate_title.lower() not in existing_titles and candidate_stem.lower() not in existing_stems:
                return candidate_title, candidate_stem

    counter = 1
    while True:
        candidate_title = f"{clean_base} ({counter})"
        candidate_stem = _sanitize_filename(candidate_title)
        if candidate_title.lower() not in existing_titles and candidate_stem.lower() not in existing_stems:
            return candidate_title, candidate_stem
        counter += 1


class DownloadOptionsDialog(QDialog):
    def __init__(
        self,
        video: dict,
        audio_tracks: list[dict] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Скачать видео")
        self.setMinimumWidth(420)

        default_title = str(video.get("title") or "").strip()

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.quality_combo = QComboBox(self)
        for label, key, _h in QUALITY_CHOICES:
            self.quality_combo.addItem(label, key)
        idx_1080 = self.quality_combo.findData("1080")
        if idx_1080 >= 0:
            self.quality_combo.setCurrentIndex(idx_1080)
        form.addRow("Качество:", self.quality_combo)

        self.track_combo = QComboBox(self)
        self.track_combo.addItem("По умолчанию (лучшая дорожка)", {"mode": "default", "lang": "", "label": "По умолчанию"})
        seen_langs: set[str] = set()
        for idx, tr in enumerate(audio_tracks or [], start=1):
            if not isinstance(tr, dict):
                continue
            lang = str(tr.get("lang") or "").strip()
            title = str(tr.get("title") or "").strip()
            codec = str(tr.get("codec") or "").strip()
            parts = [f"#{idx}"]
            if title:
                parts.append(title)
            if lang:
                parts.append(f"[{lang}]")
            if codec:
                parts.append(f"({codec})")
            lbl = " ".join(parts)
            self.track_combo.addItem(lbl, {"mode": "lang", "lang": lang, "label": lbl})
            if lang:
                seen_langs.add(lang.lower())

        for lang_code, lang_name in [("ru", "Русская [ru]"), ("en", "Английская [en]"), ("ja", "Японская [ja]")]:
            if lang_code not in seen_langs:
                self.track_combo.addItem(lang_name, {"mode": "lang", "lang": lang_code, "label": lang_name})

        form.addRow("Дорожка:", self.track_combo)

        self.sub_combo = QComboBox(self)
        for label, lang_code in SUBTITLE_CHOICES:
            self.sub_combo.addItem(label, lang_code)
        self.sub_combo.setCurrentIndex(0)
        form.addRow("Субтитры:", self.sub_combo)

        self.title_input = QLineEdit(self)
        self.title_input.setPlaceholderText(default_title or "Оставьте пустым для названия видео")
        self.title_input.setText("")
        form.addRow("Название:", self.title_input)

        self._fallback_title = default_title or "Видео"
        hint = QLabel("Если оставить название пустым, будет использовано название видео.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray; font-size: 11px;")

        layout.addLayout(form)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel,
            parent=self,
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Скачать")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Отмена")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_options(self) -> dict:
        q_key = str(self.quality_combo.currentData() or "auto")
        q_label = self.quality_combo.currentText()
        track_data = self.track_combo.currentData() or {"mode": "default", "lang": "", "label": "По умолчанию"}
        custom_title = self.title_input.text().strip()
        base_title = custom_title if custom_title else self._fallback_title
        sub_lang = str(self.sub_combo.currentData() or "").strip()
        return {
            "quality_key": q_key,
            "quality_label": q_label,
            "audio_mode": str(track_data.get("mode") or "default"),
            "audio_lang": str(track_data.get("lang") or "").strip(),
            "audio_label": str(track_data.get("label") or self.track_combo.currentText()).strip(),
            "sub_lang": sub_lang,
            "base_title": base_title,
        }


class VideoDownloadJob(QObject):
    status_changed = Signal(str)
    finished_download = Signal(bool, dict, str)  # success, downloaded_video_dict, message

    def __init__(
        self,
        video: dict,
        options: dict,
        existing_download_items: list[dict],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.video = dict(video)
        self.options = dict(options)
        self.existing_download_items = list(existing_download_items or [])
        self.process: QProcess | None = None
        self._out_template_prefix: Path | None = None
        self._final_title: str = ""
        self._done_emitted = False

    def start(self) -> None:
        url = str(self.video.get("url") or self.video.get("webpage_url") or "").strip()
        if not url:
            self.finished_download.emit(False, {}, "Нет ссылки на видео для скачивания.")
            return

        try:
            ytdlp_exe = find_ytdlp()
        except FileNotFoundError as exc:
            self.finished_download.emit(False, {}, str(exc))
            return

        DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        display_title, file_stem = build_unique_download_title(
            base_title=str(self.options.get("base_title") or self.video.get("title") or "Видео"),
            existing_items=self.existing_download_items,
            downloads_dir=DOWNLOADS_DIR,
            use_id_tag=True,
        )
        self._final_title = display_title
        out_prefix = DOWNLOADS_DIR / file_stem
        self._out_template_prefix = out_prefix

        q_key = str(self.options.get("quality_key") or "auto")
        audio_lang = str(self.options.get("audio_lang") or "").strip()
        audio_filter = f"[language={audio_lang}]" if audio_lang else ""

        if q_key == "audio":
            fmt = f"ba{audio_filter}/ba/b"
            args = [
                "--no-playlist",
                "--no-mtime",
                "-f",
                fmt,
                "-x",
                "--audio-format",
                "m4a",
                "-o",
                f"{out_prefix}.%(ext)s",
                url,
            ]
        else:
            if q_key == "auto":
                v_sel = "bv*"
                b_sel = "b"
            else:
                h = int(q_key)
                v_sel = f"bv*[height<={h}]"
                b_sel = f"b[height<={h}]"
            a_sel = f"ba{audio_filter}/ba"
            fmt = f"{v_sel}+{a_sel}/{b_sel}/{v_sel}+ba/b"
            args = [
                "--no-playlist",
                "--no-mtime",
                "--merge-output-format",
                "mp4",
                "-f",
                fmt,
                "-o",
                f"{out_prefix}.%(ext)s",
                url,
            ]

        sub_lang = str(self.options.get("sub_lang") or "").strip()
        if sub_lang:
            args.extend([
                "--write-subs",
                "--write-auto-subs",
                "--sub-langs",
                sub_lang,
                "--convert-subs",
                "srt",
            ])

        ffmpeg_exe = find_ffmpeg()
        if ffmpeg_exe is not None:
            args.extend(["--ffmpeg-location", str(ffmpeg_exe.parent)])
        elif q_key == "audio" or sub_lang or "+" in fmt:
            self.status_changed.emit(
                "Внимание: ffmpeg не найден — склейка потоков и конвертация аудио/субтитров могут не сработать."
            )

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self._on_output)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_error)

        self.status_changed.emit(f"Скачиваю: {display_title}…")
        self.process.start(str(ytdlp_exe), args)

    def _on_output(self) -> None:
        if not self.process:
            return
        raw = bytes(self.process.readAllStandardOutput()).decode("utf-8", errors="ignore")
        for line in raw.splitlines():
            line = line.strip()
            if "[download]" in line and "%" in line:
                m = re.search(r"(\d{1,3}(?:\.\d+)?)%", line)
                if m:
                    self.status_changed.emit(f"Скачиваю «{self._final_title}»: {m.group(1)}%")

    def _on_error(self, _err) -> None:
        if self._done_emitted:
            return
        self._done_emitted = True
        self.finished_download.emit(False, {}, f"Ошибка запуска yt-dlp при скачивании «{self._final_title}».")

    def _on_finished(self, exit_code: int, _exit_status) -> None:
        if self._done_emitted:
            return
        self._done_emitted = True

        if exit_code != 0 or not self._out_template_prefix:
            self.finished_download.emit(False, {}, f"Не удалось скачать «{self._final_title}» (код {exit_code}).")
            return

        prefix_str = self._out_template_prefix.name.lower()
        found_file: Path | None = None
        if DOWNLOADS_DIR.exists():
            candidates = [
                p for p in DOWNLOADS_DIR.iterdir()
                if p.is_file()
                and p.stem.lower().startswith(prefix_str)
                and not p.name.lower().endswith((".part", ".ytdl", ".temp", ".srt", ".vtt", ".ass"))
            ]
            if candidates:
                candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                found_file = candidates[0]

        if not found_file or not found_file.exists():
            self.finished_download.emit(False, {}, f"Файл для «{self._final_title}» не найден после загрузки.")
            return

        meta_parts = [
            str(self.options.get("quality_label") or ""),
            str(self.options.get("audio_label") or ""),
        ]
        if self.options.get("sub_lang"):
            meta_parts.append(f"Субтитры [{self.options['sub_lang']}]")
        label_str = " • ".join(x for x in meta_parts if x)

        downloaded_item = dict(self.video)
        downloaded_item["title"] = self._final_title
        downloaded_item["local_path"] = str(found_file.resolve())
        downloaded_item["download_label"] = label_str
        if not downloaded_item.get("meta_line") and label_str:
            downloaded_item["meta_line"] = label_str

        self.finished_download.emit(True, downloaded_item, f"Скачано: {self._final_title}")