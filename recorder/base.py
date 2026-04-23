from __future__ import annotations

import logging
import subprocess
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .utils import build_output_path


STATE_IDLE = "idle"          # polling, stream is offline
STATE_LIVE = "live"          # live detected, preparing to record
STATE_RECORDING = "recording"
STATE_ERROR = "error"
STATE_STOPPED = "stopped"


@dataclass
class StreamInfo:
    """Lightweight descriptor of a live stream discovered by a checker."""

    is_live: bool
    title: Optional[str] = None
    url: Optional[str] = None
    extra: Optional[dict] = None


class BaseRecorder(ABC):
    """Base class for per-platform checker + downloader implementations.

    Subclasses implement ``check_live`` and ``_build_command``. The base class
    handles the subprocess lifecycle, reconnect attempts, and file layout.
    """

    platform: str = "base"

    # Short backoff when a live stream drops so we reconnect quickly.
    RECONNECT_DELAY_SECONDS = 15
    # Cap on reconnect attempts within a single "live" session.
    MAX_RECONNECT_ATTEMPTS = 5

    def __init__(
        self,
        username: str,
        output_dir: Path,
        quality: str,
        filename_template: str,
        max_filename_length: int,
    ) -> None:
        self.username = username
        self.output_dir = output_dir
        self.quality = quality
        self.filename_template = filename_template
        self.max_filename_length = max_filename_length
        self.log = logging.getLogger(f"{self.platform}:{username}")
        self._stop_event = threading.Event()
        self._process: subprocess.Popen | None = None

        # Observable state for UIs. The watch thread owns writes; readers may
        # snapshot these fields without locking (single-slot assignments are
        # atomic under the GIL, and readers don't need strict consistency).
        self.state: str = STATE_IDLE
        self.current_title: Optional[str] = None
        self.current_file: Optional[Path] = None
        self.last_check_at: Optional[float] = None
        self.last_error: Optional[str] = None
        self.last_recording_path: Optional[Path] = None
        self.last_recording_at: Optional[float] = None
        self.recordings_count: int = 0

    @property
    def stop_event(self) -> threading.Event:
        """Expose the per-recorder stop event (used by the watch loop)."""
        return self._stop_event

    def _mark_check(self, error: Optional[str] = None) -> None:
        self.last_check_at = time.time()
        if error:
            self.state = STATE_ERROR
            self.last_error = error
        elif self.state == STATE_ERROR:
            # Recover from a previous error if this check succeeded.
            self.state = STATE_IDLE
            self.last_error = None

    # ---------- Public API ----------

    @abstractmethod
    def check_live(self) -> StreamInfo:
        """Return the current live status of the configured user."""

    def record(self, stream: StreamInfo) -> Optional[Path]:
        """Record a confirmed-live stream, reconnecting on transient drops.

        Returns the final output path on success, or ``None`` if nothing was
        captured.
        """
        output_path = build_output_path(
            self.output_dir,
            self.platform,
            self.username,
            self.filename_template,
            stream.title,
            self.max_filename_length,
        )
        self.log.info("Recording to %s", output_path)

        self.state = STATE_RECORDING
        self.current_title = stream.title
        self.current_file = output_path

        attempts = 0
        wrote_any_data = False
        while not self._stop_event.is_set():
            command = self._build_command(stream, output_path)
            self.log.debug("Executing: %s", " ".join(command))
            try:
                self._process = subprocess.Popen(
                    command,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
            except FileNotFoundError as exc:
                self.log.error("Missing binary for recording: %s", exc)
                return None

            _, stderr = self._process.communicate()
            return_code = self._process.returncode
            self._process = None

            if output_path.exists() and output_path.stat().st_size > 0:
                wrote_any_data = True

            if self._stop_event.is_set():
                self.log.info("Stop requested, ending recording.")
                break

            if return_code == 0:
                self.log.info("Stream ended cleanly.")
                break

            attempts += 1
            tail = (stderr or "").strip().splitlines()[-3:]
            self.log.warning(
                "Recorder exited with code %s (attempt %s/%s). %s",
                return_code,
                attempts,
                self.MAX_RECONNECT_ATTEMPTS,
                " | ".join(tail) if tail else "",
            )

            if attempts >= self.MAX_RECONNECT_ATTEMPTS:
                self.log.error("Giving up after %s reconnect attempts.", attempts)
                break

            # Re-verify the stream is still live before reconnecting, so we
            # don't spin on streams that have truly ended.
            self._stop_event.wait(self.RECONNECT_DELAY_SECONDS)
            if self._stop_event.is_set():
                break
            try:
                recheck = self.check_live()
            except Exception as exc:  # noqa: BLE001
                self.log.warning("Recheck failed: %s", exc)
                recheck = StreamInfo(is_live=False)
            if not recheck.is_live:
                self.log.info("Stream is no longer live, ending session.")
                break
            # Keep the same output path so reconnected segments append-ish;
            # most muxers will overwrite, which is acceptable for a single
            # continuous recording attempt.

        self.current_file = None
        self.current_title = None
        if wrote_any_data:
            self.last_recording_path = output_path
            self.last_recording_at = time.time()
            self.recordings_count += 1
            if not self._stop_event.is_set():
                self.state = STATE_IDLE
            return output_path
        if output_path.exists() and output_path.stat().st_size == 0:
            try:
                output_path.unlink()
            except OSError:
                pass
        if not self._stop_event.is_set():
            self.state = STATE_IDLE
        return None

    def stop(self) -> None:
        """Signal the recorder to stop and terminate any running subprocess."""
        self._stop_event.set()
        self.state = STATE_STOPPED
        proc = self._process
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    # ---------- Subclass hooks ----------

    @abstractmethod
    def _build_command(self, stream: StreamInfo, output_path: Path) -> list[str]:
        """Return the argv for the subprocess that writes the VOD to disk."""
