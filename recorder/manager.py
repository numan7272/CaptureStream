from __future__ import annotations

import json
import logging
import os
import random
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Type

from .base import (
    BaseRecorder,
    STATE_IDLE,
    STATE_LIVE,
    STATE_RECORDING,
    STATE_STOPPED,
)
from .tiktok import TikTokRecorder
from .twitch import TwitchRecorder
from .youtube import YouTubeRecorder

_RECORDER_REGISTRY: dict[str, Type[BaseRecorder]] = {
    "twitch": TwitchRecorder,
    "youtube": YouTubeRecorder,
    "tiktok": TikTokRecorder,
}


@dataclass
class StreamerConfig:
    platform: str
    username: str
    enabled: bool = True

    def as_dict(self) -> dict:
        return {
            "platform": self.platform,
            "username": self.username,
            "enabled": self.enabled,
        }


class DuplicateStreamerError(ValueError):
    """Raised when a streamer with the same platform+username is already watched."""


class RecorderManager:
    """Spawn and supervise one polling thread per streamer.

    Streamers can be added or removed at runtime (e.g. from the web UI); the
    watch threads are per-recorder so removals don't affect other watchers.
    """

    def __init__(
        self,
        streamers: list[StreamerConfig],
        output_dir: Path,
        check_interval_seconds: int,
        jitter_seconds: int,
        stream_quality: str,
        filename_template: str,
        max_filename_length: int,
        config_path: Optional[Path] = None,
        raw_config: Optional[dict] = None,
    ) -> None:
        self.output_dir = output_dir
        self.check_interval_seconds = max(60, int(check_interval_seconds))
        self.jitter_seconds = max(0, int(jitter_seconds))
        self.stream_quality = stream_quality
        self.filename_template = filename_template
        self.max_filename_length = max_filename_length
        self.log = logging.getLogger("manager")

        self._config_path = config_path
        self._raw_config = raw_config or {}

        self._lock = threading.RLock()
        self._stop_event = threading.Event()   # whole-process shutdown
        self._recorders: dict[str, BaseRecorder] = {}
        self._threads: dict[str, threading.Thread] = {}

        self._initial_streamers = [s for s in streamers if s.enabled]

    # ---------- Lifecycle ----------

    def start(self) -> None:
        if not self._initial_streamers:
            self.log.info("No streamers in config yet; add some via the web UI.")
        self.output_dir.mkdir(parents=True, exist_ok=True)

        for streamer in self._initial_streamers:
            try:
                self._spawn_locked(streamer, stagger=True)
            except Exception as exc:  # noqa: BLE001
                self.log.error(
                    "Failed to start watcher for %s/%s: %s",
                    streamer.platform, streamer.username, exc,
                )

        self.log.info(
            "Watching %s streamer(s); poll interval %ss (±%ss).",
            len(self._recorders),
            self.check_interval_seconds,
            self.jitter_seconds,
        )

    def run_until_interrupt(self) -> None:
        try:
            while not self._stop_event.is_set():
                self._stop_event.wait(1.0)
        except KeyboardInterrupt:
            self.log.info("Interrupt received, shutting down…")
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        with self._lock:
            recorders = list(self._recorders.values())
            threads = list(self._threads.values())
        for recorder in recorders:
            recorder.stop()
        for thread in threads:
            thread.join(timeout=15)

    # ---------- Runtime mutation (thread-safe) ----------

    @staticmethod
    def make_id(platform: str, username: str) -> str:
        return f"{platform.lower()}:{username.lstrip('@').lower()}"

    def add_streamer(self, platform: str, username: str, persist: bool = True) -> dict:
        """Start watching a new streamer. Returns the status snapshot entry."""
        platform = platform.lower()
        if platform not in _RECORDER_REGISTRY:
            raise ValueError(f"Unsupported platform '{platform}'.")
        streamer = StreamerConfig(platform=platform, username=username, enabled=True)
        sid = self.make_id(platform, username)
        with self._lock:
            if sid in self._recorders:
                raise DuplicateStreamerError(
                    f"{platform}/{username} is already being watched."
                )
            recorder = self._spawn_locked(streamer, stagger=False)
            if persist:
                self._persist_locked()
            return self._snapshot_one_locked(sid, recorder)

    def remove_streamer(self, sid: str, persist: bool = True) -> bool:
        """Stop and remove a streamer. Returns True if something was removed."""
        with self._lock:
            recorder = self._recorders.pop(sid, None)
            thread = self._threads.pop(sid, None)
            if persist:
                self._persist_locked()
        if recorder is None:
            return False
        recorder.stop()
        if thread and thread.is_alive():
            thread.join(timeout=15)
        self.log.info("Removed streamer %s.", sid)
        return True

    def list_streamers(self) -> list[dict]:
        with self._lock:
            return [
                self._snapshot_one_locked(sid, rec)
                for sid, rec in self._recorders.items()
            ]

    def get_streamer(self, sid: str) -> Optional[dict]:
        with self._lock:
            rec = self._recorders.get(sid)
            return self._snapshot_one_locked(sid, rec) if rec else None

    # ---------- Internals ----------

    def _spawn_locked(self, streamer: StreamerConfig, stagger: bool) -> BaseRecorder:
        recorder_cls = _RECORDER_REGISTRY[streamer.platform]
        recorder = recorder_cls(
            username=streamer.username,
            output_dir=self.output_dir,
            quality=self.stream_quality,
            filename_template=self.filename_template,
            max_filename_length=self.max_filename_length,
        )
        sid = self.make_id(streamer.platform, streamer.username)
        self._recorders[sid] = recorder
        thread = threading.Thread(
            target=self._watch_loop,
            args=(recorder,),
            name=f"watch-{sid}",
            daemon=True,
        )
        self._threads[sid] = thread
        thread.start()
        if stagger:
            time.sleep(1.0)
        return recorder

    def _watch_loop(self, recorder: BaseRecorder) -> None:
        log = recorder.log
        log.info("Watching — waiting for streams…")
        while not recorder.stop_event.is_set() and not self._stop_event.is_set():
            try:
                status = recorder.check_live()
                recorder._mark_check()
            except Exception as exc:  # noqa: BLE001
                log.warning("Live check raised %s: %s", type(exc).__name__, exc)
                recorder._mark_check(error=f"{type(exc).__name__}: {exc}")
                status = None

            if status and status.is_live:
                recorder.state = STATE_LIVE
                recorder.current_title = status.title
                log.info(
                    "Live detected%s — starting recording.",
                    f" ({status.title})" if status.title else "",
                )
                try:
                    path = recorder.record(status)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Recording crashed: %s", exc)
                    recorder.state = STATE_IDLE
                    recorder.last_error = f"record: {exc}"
                    path = None
                if path:
                    log.info("Recording saved: %s", path)
                # Cooldown after recording so the platform has time to settle.
                recorder.stop_event.wait(min(self.check_interval_seconds, 60))
                continue

            self._sleep_with_jitter(recorder)

        recorder.state = STATE_STOPPED
        log.info("Watcher stopped.")

    def _sleep_with_jitter(self, recorder: BaseRecorder) -> None:
        jitter = random.uniform(-self.jitter_seconds, self.jitter_seconds)
        delay = max(30.0, self.check_interval_seconds + jitter)
        recorder.stop_event.wait(delay)

    # ---------- Snapshots ----------

    def _snapshot_one_locked(self, sid: str, rec: BaseRecorder) -> dict:
        return {
            "id": sid,
            "platform": rec.platform,
            "username": rec.username,
            "state": rec.state,
            "title": rec.current_title,
            "current_file": str(rec.current_file) if rec.current_file else None,
            "last_check_at": rec.last_check_at,
            "last_error": rec.last_error,
            "last_recording_path": (
                str(rec.last_recording_path) if rec.last_recording_path else None
            ),
            "last_recording_at": rec.last_recording_at,
            "recordings_count": rec.recordings_count,
        }

    # ---------- Persistence ----------

    def _persist_locked(self) -> None:
        """Write the current streamer list back to the config file atomically."""
        if self._config_path is None:
            return
        config = dict(self._raw_config)
        config["streamers"] = [
            StreamerConfig(rec.platform, rec.username, True).as_dict()
            for rec in self._recorders.values()
        ]
        self._raw_config = config
        try:
            target = self._config_path
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w",
                dir=str(target.parent),
                prefix=target.name + ".",
                suffix=".tmp",
                delete=False,
                encoding="utf-8",
            ) as f:
                json.dump(config, f, indent=4)
                f.write("\n")
                tmp_path = f.name
            os.replace(tmp_path, target)
        except OSError as exc:
            self.log.error("Failed to persist config: %s", exc)
