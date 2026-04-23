from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Type

from .base import BaseRecorder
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


class RecorderManager:
    """Spawn and supervise one polling thread per streamer.

    Each thread polls its platform for live status, and when live, hands off
    to the recorder's blocking ``record`` call. When recording ends, the
    thread returns to polling.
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
    ) -> None:
        self.streamers = [s for s in streamers if s.enabled]
        self.output_dir = output_dir
        self.check_interval_seconds = max(60, int(check_interval_seconds))
        self.jitter_seconds = max(0, int(jitter_seconds))
        self.stream_quality = stream_quality
        self.filename_template = filename_template
        self.max_filename_length = max_filename_length
        self.log = logging.getLogger("manager")
        self._stop_event = threading.Event()
        self._threads: list[threading.Thread] = []
        self._recorders: list[BaseRecorder] = []

    def _build_recorder(self, streamer: StreamerConfig) -> BaseRecorder | None:
        recorder_cls = _RECORDER_REGISTRY.get(streamer.platform.lower())
        if recorder_cls is None:
            self.log.error(
                "Unknown platform '%s' for '%s' — skipping.",
                streamer.platform,
                streamer.username,
            )
            return None
        return recorder_cls(
            username=streamer.username,
            output_dir=self.output_dir,
            quality=self.stream_quality,
            filename_template=self.filename_template,
            max_filename_length=self.max_filename_length,
        )

    def start(self) -> None:
        if not self.streamers:
            self.log.warning("No enabled streamers in config; nothing to do.")
            return

        self.output_dir.mkdir(parents=True, exist_ok=True)
        for streamer in self.streamers:
            recorder = self._build_recorder(streamer)
            if recorder is None:
                continue
            self._recorders.append(recorder)
            thread = threading.Thread(
                target=self._watch_loop,
                args=(recorder,),
                name=f"watch-{streamer.platform}-{streamer.username}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
            # Stagger thread starts so their first checks don't collide.
            time.sleep(1.0)

        self.log.info(
            "Watching %s streamer(s); poll interval %ss (±%ss).",
            len(self._recorders),
            self.check_interval_seconds,
            self.jitter_seconds,
        )

    def run_until_interrupt(self) -> None:
        try:
            while not self._stop_event.is_set() and any(t.is_alive() for t in self._threads):
                self._stop_event.wait(1.0)
        except KeyboardInterrupt:
            self.log.info("Interrupt received, shutting down…")
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        for recorder in self._recorders:
            recorder.stop()
        for thread in self._threads:
            thread.join(timeout=15)

    # ---------- Internals ----------

    def _watch_loop(self, recorder: BaseRecorder) -> None:
        log = recorder.log
        log.info("Waiting for streams…")
        while not self._stop_event.is_set():
            try:
                status = recorder.check_live()
            except Exception as exc:  # noqa: BLE001
                log.warning("Live check raised %s: %s", type(exc).__name__, exc)
                status = None

            if status and status.is_live:
                log.info(
                    "Live detected%s — starting recording.",
                    f" ({status.title})" if status.title else "",
                )
                try:
                    path = recorder.record(status)
                except Exception as exc:  # noqa: BLE001
                    log.exception("Recording crashed: %s", exc)
                    path = None
                if path:
                    log.info("Recording saved: %s", path)
                else:
                    log.info("Recording finished without producing a file.")
                # Short cooldown after a recording to let the platform settle.
                self._stop_event.wait(self.check_interval_seconds)
                continue

            self._sleep_with_jitter()

    def _sleep_with_jitter(self) -> None:
        jitter = random.uniform(-self.jitter_seconds, self.jitter_seconds)
        delay = max(30.0, self.check_interval_seconds + jitter)
        self._stop_event.wait(delay)
