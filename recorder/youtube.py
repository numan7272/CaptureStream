from __future__ import annotations

import re
from pathlib import Path

import requests

from .base import BaseRecorder, StreamInfo
from .utils import require_binary

_LIVE_URL_CANDIDATES = (
    "https://www.youtube.com/{handle}/live",
    "https://www.youtube.com/user/{handle}/live",
    "https://www.youtube.com/c/{handle}/live",
    "https://www.youtube.com/channel/{handle}/live",
)

_TITLE_RE = re.compile(r'"title":"([^"]+)"')
_VIDEO_ID_RE = re.compile(r'"videoId":"([a-zA-Z0-9_-]{11})"')


class YouTubeRecorder(BaseRecorder):
    """Checker + recorder for YouTube Live channels.

    The ``username`` may be a handle (``@LofiGirl``), a channel slug, or a
    channel ID. We probe the ``/live`` endpoint variants until one resolves.
    """

    platform = "youtube"

    USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0 Safari/537.36"
    )

    def check_live(self) -> StreamInfo:
        handle = self.username.strip()
        # Normalize: handles include the '@'; keep it so YouTube routes correctly.
        if handle.startswith("UC") and len(handle) == 24:
            candidates = [f"https://www.youtube.com/channel/{handle}/live"]
        elif handle.startswith("@"):
            candidates = [f"https://www.youtube.com/{handle}/live"]
        else:
            candidates = [tpl.format(handle=handle) for tpl in _LIVE_URL_CANDIDATES]

        session = requests.Session()
        session.headers.update(
            {
                "User-Agent": self.USER_AGENT,
                "Accept-Language": "en-US,en;q=0.9",
            }
        )

        for url in candidates:
            try:
                response = session.get(url, timeout=15, allow_redirects=True)
            except requests.RequestException as exc:
                self.log.debug("YouTube request failed for %s: %s", url, exc)
                continue
            if response.status_code != 200:
                continue
            body = response.text
            # A live page contains both a videoId and a 'isLive' or 'isLiveNow' flag.
            if '"isLiveNow":true' in body or '"isLive":true' in body:
                video_match = _VIDEO_ID_RE.search(body)
                title_match = _TITLE_RE.search(body)
                if video_match:
                    video_id = video_match.group(1)
                    title = title_match.group(1) if title_match else None
                    return StreamInfo(
                        is_live=True,
                        title=title,
                        url=f"https://www.youtube.com/watch?v={video_id}",
                    )
        return StreamInfo(is_live=False)

    def _build_command(self, stream: StreamInfo, output_path: Path) -> list[str]:
        streamlink = require_binary("streamlink")
        return [
            streamlink,
            "--hls-live-restart",
            "--retry-streams", "5",
            "--retry-max", "3",
            "--retry-open", "3",
            "--stream-segment-attempts", "5",
            "--stream-segment-threads", "2",
            "--http-header", f"User-Agent={self.USER_AGENT}",
            "-o", str(output_path),
            stream.url,
            self.quality,
        ]
