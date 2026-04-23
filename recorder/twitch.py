from __future__ import annotations

from pathlib import Path

import requests

from .base import BaseRecorder, StreamInfo
from .utils import require_binary

TWITCH_GQL_ENDPOINT = "https://gql.twitch.tv/gql"
# Public client-id used by the Twitch web client. Twitch's GQL endpoint
# accepts this value for unauthenticated metadata reads.
TWITCH_WEB_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"


class TwitchRecorder(BaseRecorder):
    """Checker + recorder for twitch.tv using GQL for status and streamlink for capture."""

    platform = "twitch"

    def check_live(self) -> StreamInfo:
        query = [
            {
                "operationName": "UseLive",
                "variables": {"channelLogin": self.username.lower().lstrip("@")},
                "extensions": {
                    "persistedQuery": {
                        "version": 1,
                        "sha256Hash": (
                            "639d5f11bfb8bf3053b424d9ef650d04c4ebb7d94711d644afb08fe9a0fad5d9"
                        ),
                    }
                },
            }
        ]
        try:
            response = requests.post(
                TWITCH_GQL_ENDPOINT,
                json=query,
                headers={"Client-Id": TWITCH_WEB_CLIENT_ID},
                timeout=15,
            )
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            self.log.debug("Twitch live check failed: %s", exc)
            return StreamInfo(is_live=False)

        try:
            user = payload[0]["data"]["user"]
        except (KeyError, IndexError, TypeError):
            return StreamInfo(is_live=False)

        if not user or not user.get("stream"):
            return StreamInfo(is_live=False)

        # UseLive doesn't return a title; fetch it cheaply via Helix's public
        # fallback (the channel page). Keep it best-effort to avoid flapping.
        title = self._fetch_title()
        url = f"https://twitch.tv/{self.username.lstrip('@')}"
        return StreamInfo(is_live=True, title=title, url=url)

    def _fetch_title(self) -> str | None:
        query = [
            {
                "operationName": "ChannelShell",
                "variables": {"login": self.username.lower().lstrip("@")},
                "extensions": {
                    "persistedQuery": {
                        "version": 1,
                        "sha256Hash": (
                            "580ab410bcd0c1ad194224957ae2241e5d252b2c5173d8e0cce9d32d5bb14efe"
                        ),
                    }
                },
            }
        ]
        try:
            response = requests.post(
                TWITCH_GQL_ENDPOINT,
                json=query,
                headers={"Client-Id": TWITCH_WEB_CLIENT_ID},
                timeout=10,
            )
            response.raise_for_status()
            data = response.json()
            return (
                data[0]["data"]["userOrError"]["stream"]["broadcaster"]["broadcastSettings"]["title"]
            )
        except Exception:  # noqa: BLE001
            return None

    def _build_command(self, stream: StreamInfo, output_path: Path) -> list[str]:
        streamlink = require_binary("streamlink")
        url = stream.url or f"https://twitch.tv/{self.username.lstrip('@')}"
        return [
            streamlink,
            "--twitch-disable-ads",
            "--hls-live-restart",
            "--retry-streams", "5",
            "--retry-max", "3",
            "--retry-open", "3",
            "--stream-segment-attempts", "5",
            "--stream-segment-threads", "2",
            "-o", str(output_path),
            url,
            self.quality,
        ]
