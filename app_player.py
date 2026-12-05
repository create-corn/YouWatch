from __future__ import annotations

from pathlib import Path
import json
import os
import shutil
import tempfile

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, Qt, Signal
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QWidget


BASE_DIR = Path(__file__).resolve().parent


def find_mpv() -> Path:
    player_dir = BASE_DIR / "player"
    for name in ("mpv.exe", "mpv"):
        candidate = player_dir / name
        if candidate.is_file():
            return candidate.resolve()
    found = shutil.which("mpv")
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(f"Не найден mpv в '{player_dir}' и в PATH.")


def find_ytdlp() -> Path:
    for folder in (BASE_DIR, BASE_DIR / "player"):
        for name in ("yt-dlp.exe", "yt-dlp"):
            candidate = folder / name
            if candidate.is_file():
                return candidate.resolve()
    found = shutil.which("yt-dlp")
    if found:
        return Path(found).resolve()
    raise FileNotFoundError(f"Не найден yt-dlp рядом с '{BASE_DIR}' или в PATH.")


def build_ytdl_format(max_height: int | None) -> str:
    if max_height and max_height > 0:
        return f"bv*[height<={max_height}]+ba/b[height<={max_height}]/bv*+ba/b"
    return "bv*+ba/b"


class EmbeddedMpvPlayer(QObject):
    position_changed = Signal(float, float)
    segment_skipped = Signal(str)
    tracks_changed = Signal(list)
    error = Signal(str)
    stopped = Signal()

    def __init__(self, video_widget: QWidget, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.video_widget = video_widget
        self.video_widget.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)

        self.process = QProcess(self)
        self.process.finished.connect(self._on_finished)
        self.process.errorOccurred.connect(self._on_process_error)

        self.socket = QLocalSocket(self)
        self.socket.connected.connect(self._on_socket_connected)
        self.socket.readyRead.connect(self._on_socket_ready_read)

        self.buffer = b""
        self.socket_name = ""
        self.current_url: str | None = None
        self.max_height: int | None = 1080
        self.position = 0.0
        self.duration = 0.0
        self.cache_duration = 0.0
        self.speed = 1.0
        self.volume = 80
        self.audio_only: bool = False
        self.selected_subtitle: dict | None = None
        self.audio_tracks: list[dict] = []
        self.selected_audio_id: int | None = None
        self.segments: list[dict] = []
        self.skipped_indices: set[int] = set()
        self.auto_skip_sponsors: bool = True
        self._stopping = False
        self.muted: bool = False

        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(250)
        self.poll_timer.timeout.connect(self._on_poll_tick)

    def play(
        self,
        url: str,
        max_height: int | None = 1080,
        start_position: float = 0.0,
    ) -> None:
        self.stop(preserve_segments=True)
        try:
            mpv_path = find_mpv()
            ytdlp_path = find_ytdlp()
        except FileNotFoundError as exc:
            self.error.emit(str(exc))
            return

        self._stopping = False
        self.current_url = url.strip()
        self.max_height = max_height
        self.position = max(0.0, float(start_position or 0.0))
        self.duration = 0.0
        self.cache_duration = 0.0
        self.audio_tracks = []
        self.buffer = b""

        if os.name == "nt":
            self.socket_name = rf"\\.\pipe\youwatch-player-{os.getpid()}-{id(self)}"
        else:
            self.socket_name = os.path.join(
                tempfile.gettempdir(), f"youwatch-player-{os.getpid()}-{id(self)}.sock"
            )

        args = [
            "--no-terminal",
            "--force-window=yes",
            "--no-osc",
            "--keep-open=yes",
            f"--wid={int(self.video_widget.winId())}",
            f"--input-ipc-server={self.socket_name}",
            "--cache=yes",
            "--ytdl=yes",
            f"--ytdl-format={build_ytdl_format(self.max_height)}",
            "--ytdl-raw-options=extractor-args=youtube:player_client=tv_embedded",
            f"--speed={self.speed}",
            f"--volume={self.volume}",
            f"--vid={'no' if self.audio_only else 'auto'}",
        ]
        if self.position > 1.0:
            args.append(f"--start={self.position:.2f}")
        args.append(self.current_url)

        env = os.environ.copy()
        ytdlp_dir = str(ytdlp_path.parent)
        path_parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
        if ytdlp_dir not in path_parts:
            env["PATH"] = os.pathsep.join([ytdlp_dir, *path_parts])

        qenv = QProcessEnvironment.systemEnvironment()
        for k, v in env.items():
            qenv.insert(k, v)
        self.process.setProcessEnvironment(qenv)
        self.process.start(str(mpv_path), args)
        self.poll_timer.start()
        QTimer.singleShot(800, self._connect_socket)

    def set_audio_only(self, enabled: bool) -> None:
        self.audio_only = bool(enabled)
        self._send(["set_property", "vid", "no" if self.audio_only else "auto"])
        mpv_obj = getattr(self, "mpv", None) or getattr(self, "_mpv", None)
        if mpv_obj is None:
            return
        try:
            # Отключаем видеопоток в mpv ("no" — только звук; "auto" — вернуть видео)
            setattr(mpv_obj, "vid", "no" if self.audio_only else "auto")
        except Exception:
            try:
                mpv_obj.command("set_property", "vid", "no" if self.audio_only else "auto")
            except Exception:
                pass
        try:
            setattr(mpv_obj, "video", "no" if self.audio_only else "yes")
        except Exception:
            pass

    def set_muted(self, enabled: bool) -> None:
            self.muted = bool(enabled)
            self._send(["set_property", "mute", "yes" if self.muted else "no"])

    def set_quality(self, max_height: int | None) -> None:
        if not self.current_url:
            self.max_height = max_height
            return
        resume_pos = max(0.0, float(self.position or 0.0))
        self.play(self.current_url, max_height=max_height, start_position=resume_pos)

    def _connect_socket(self) -> None:
        if self.process.state() == QProcess.ProcessState.NotRunning:
            return
        if self.socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            return
        self.socket.abort()
        self.socket.connectToServer(self.socket_name)
        QTimer.singleShot(700, self._retry_socket)

    def _retry_socket(self) -> None:
        if (
            self.process.state() != QProcess.ProcessState.NotRunning
            and self.socket.state() != QLocalSocket.LocalSocketState.ConnectedState
        ):
            self.socket.abort()
            self.socket.connectToServer(self.socket_name)
            QTimer.singleShot(900, self._retry_socket)

    def _on_socket_connected(self) -> None:
        self._send(["observe_property", 1, "time-pos"])
        self._send(["observe_property", 2, "duration"])
        self._send(["observe_property", 3, "demuxer-cache-duration"])
        self._send(["observe_property", 4, "track-list"])
        self._send(["set_property", "volume", self.volume])
        self._send(["set_property", "speed", self.speed])
        self._send(["set_property", "vid", "no" if self.audio_only else "auto"])
        self._send(["set_property", "mute", "yes" if self.muted else "no"])
        if self.selected_audio_id is not None:
            self._send(["set_property", "aid", int(self.selected_audio_id)])
        if self.selected_subtitle and self.selected_subtitle.get("url"):
            self._send([
                "sub-add",
                self.selected_subtitle["url"],
                "select",
                self.selected_subtitle.get("title") or "YouWatch",
                self.selected_subtitle.get("language") or "",
            ])

    def _send(self, command: list) -> None:
        if self.socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            payload = json.dumps({"command": command}).encode("utf-8") + b"\n"
            self.socket.write(payload)
            self.socket.flush()

    def _on_socket_ready_read(self) -> None:
        self.buffer += bytes(self.socket.readAll())
        while b"\n" in self.buffer:
            line, self.buffer = self.buffer.split(b"\n", 1)
            try:
                msg = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                continue

            if msg.get("event") == "property-change":
                name = msg.get("name")
                val = msg.get("data")
                if name == "time-pos" and isinstance(val, (int, float)):
                    self.position = float(val)
                elif name == "duration" and isinstance(val, (int, float)):
                    self.duration = float(val)
                elif name == "demuxer-cache-duration" and isinstance(val, (int, float)):
                    self.cache_duration = float(val)
                elif name == "track-list" and isinstance(val, list):
                    tracks: list[dict] = []
                    for tr in val:
                        if isinstance(tr, dict) and tr.get("type") == "audio":
                            track_id = tr.get("id")
                            selected = bool(tr.get("selected", False))
                            if selected and track_id is not None:
                                self.selected_audio_id = int(track_id)
                            tracks.append({
                                "id": track_id,
                                "lang": str(tr.get("lang") or ""),
                                "title": str(tr.get("title") or ""),
                                "codec": str(tr.get("codec") or ""),
                                "selected": selected,
                            })
                    self.audio_tracks = tracks
                    self.tracks_changed.emit(self.audio_tracks)
                self.position_changed.emit(self.position, self.duration)

    def _on_poll_tick(self) -> None:
        self.position_changed.emit(self.position, self.duration)
        if not self.auto_skip_sponsors or not self.segments:
            return
        for idx, seg in enumerate(self.segments):
            if idx not in self.skipped_indices and seg["start"] <= self.position < seg["end"]:
                self.skipped_indices.add(idx)
                self.seek(seg["end"] + 0.15)
                self.segment_skipped.emit(seg.get("category") or "sponsor")
                break

    def toggle_pause(self) -> None:
        self._send(["cycle", "pause"])

    def seek(self, seconds: float) -> None:
        self._send(["seek", max(0.0, float(seconds)), "absolute+exact"])

    def set_volume(self, value: int) -> None:
        self.volume = max(0, min(100, int(value)))
        self._send(["set_property", "volume", self.volume])

    def set_speed(self, speed: float) -> None:
        self.speed = max(0.25, min(2.0, float(speed)))
        self._send(["set_property", "speed", self.speed])

    def set_audio_track(self, track_id: int | None) -> None:
        if track_id is None:
            return
        self.selected_audio_id = int(track_id)
        self._send(["set_property", "aid", self.selected_audio_id])

    def set_subtitle(self, track: dict | None) -> None:
        self.selected_subtitle = dict(track) if track else None
        if not self.selected_subtitle or not self.selected_subtitle.get("url"):
            self._send(["set_property", "sid", "no"])
            return
        self._send([
            "sub-add",
            self.selected_subtitle["url"],
            "select",
            self.selected_subtitle.get("title") or "YouWatch",
            self.selected_subtitle.get("language") or "",
        ])

    def set_segments(self, segments: list[dict]) -> None:
        self.segments = list(segments or [])
        self.skipped_indices.clear()

    def set_auto_skip_sponsors(self, enabled: bool) -> None:
        self.auto_skip_sponsors = bool(enabled)

    def stop(self, preserve_segments: bool = False) -> None:
        self._stopping = True
        self.poll_timer.stop()
        if self.socket.state() == QLocalSocket.LocalSocketState.ConnectedState:
            self._send(["quit"])
            self.socket.waitForBytesWritten(300)
        self.socket.abort()

        if self.process.state() != QProcess.ProcessState.NotRunning:
            self.process.terminate()
            if not self.process.waitForFinished(1200):
                self.process.kill()
                self.process.waitForFinished(800)

        self.position = 0.0
        self.duration = 0.0
        self.cache_duration = 0.0
        if not preserve_segments:
            self.segments = []
            self.skipped_indices.clear()
        self.position_changed.emit(0.0, 0.0)

    def _on_process_error(self, err) -> None:
        if not self._stopping and err == QProcess.ProcessError.FailedToStart:
            self.error.emit("Не удалось запустить процесс mpv.")

    def _on_finished(self, exit_code, _exit_status) -> None:
        self.poll_timer.stop()
        was_stopping = self._stopping
        self._stopping = False
        if not was_stopping and exit_code != 0:
            self.error.emit(f"mpv завершился с кодом {exit_code}.")
        self.stopped.emit()