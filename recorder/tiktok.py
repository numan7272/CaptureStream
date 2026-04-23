from __future__ import annotations

import json
import re
from pathlib import Path

import requests

from .base import BaseRecorder, StreamInfo
from .utils import require_binary

_ROOM_ID_RE = re.compile(r'"roomId":"(\d+)"')


class TikTokRecorder(BaseRecorder):
    """Checker + recorder for TikTok Live.

    TikTok does not expose a public, documented live-status API, so we:
      1. Fetch the user's live page HTML and extract the ``roomId``.
      2. Query TikTok's webcast info endpoint for that room to confirm live
         status and obtain an HLS/FLV pull URL.
      3. Hand that URL to ``yt-dlp`` (which handles both containers and is
         more forgiving with TikTok's live edge servers than streamlink).
    """

    platform = "tiktok"

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )

    ROOM_INFO_URL = (
        "https://webcast.tiktok.com/webcast/room/info/"
        "?aid=1988&room_id={room_id}"
    )

    def _username(self) -> str:
        return self.username.lstrip("@")

    def check_live(self) -> StreamInfo:
        username = self._username()
        live_url = f"https://www.tiktok.com/@{username}/live"

        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": self.USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
                "Referer": "https://www.tiktok.com/",
            }
        )

        try:
            response = session.get(live_url, timeout=15, allow_redirects=True)
        except requests.RequestException as exc:
            self.log.debug("TikTok page request failed: %s", exc)
            return StreamInfo(is_live=False)

        if response.status_code != 200:
            self.log.debug("TikTok page returned status %s", response.status_code)
            return StreamInfo(is_live=False)

        match = _ROOM_ID_RE.search(response.text)
        if not match:
            return StreamInfo(is_live=False)
        room_id = match.group(1)

        try:
            info_response = session.get(
                self.ROOM_INFO_URL.format(room_id=room_id), timeout=15
            )
            info_response.raise_for_status()
            info = info_response.json()
        except (requests.RequestException, ValueError) as exc:
            self.log.debug("TikTok room info failed: %s", exc)
            return StreamInfo(is_live=False)

        data = (info or {}).get("data") or {}
        # status == 2 means live and streaming; 4 == ended.
        if data.get("status") != 2:
            return StreamInfo(is_live=False)

        title = data.get("title")
        pull_url = self._extract_pull_url(data)
        if not pull_url:
            # Fall back to the public live page; yt-dlp can still resolve it.
            pull_url = live_url

        return StreamInfo(
            is_live=True,
            title=title,
            url=pull_url,
            extra={"room_id": room_id, "page_url": live_url},
        )

    def _extract_pull_url(self, data: dict) -> str | None:
        stream_url = data.get("stream_url") or {}
        # Prefer HLS for better recoverability; fall back to FLV if absent.
        hls = stream_url.get("hls_pull_url")
        if hls:
            return hls
        flv_map = stream_url.get("flv_pull_url") or {}
        if isinstance(flv_map, dict) and flv_map:
            # Grab the highest-quality key available.
            for key in ("FULL_HD1", "HD1", "SD1", "SD2"):
                if flv_map.get(key):
                    return flv_map[key]
            return next(iter(flv_map.values()))
        # Newer payloads embed stream data as a JSON string.
        raw = stream_url.get("live_core_sdk_data") or stream_url.get("stream_data")
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                options = (
                    parsed.get("data", {}).get("stream_data", {}).get("main", {})
                )
                for key in ("hls", "flv"):
                    if options.get(key):
                        return options[key]
            except ValueError:
                return None
        return None

    def _build_command(self, stream: StreamInfo, output_path: Path) -> list[str]:
        ytdlp = require_binary("yt-dlp")
        # yt-dlp handles TikTok live reconnections and muxes to MP4.
        return [
            ytdlp,
            "--no-part",
            "--no-mtime",
            "--hls-use-mpegts",
            "--retries", "10",
            "--fragment-retries", "10",
            "--live-from-start",
            "--user-agent", self.USER_AGENT,
            "--add-header", "Referer:https://www.tiktok.com/",
            "-o", str(output_path),
            stream.url,
        ]
