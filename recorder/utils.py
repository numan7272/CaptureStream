import logging
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')

_TWITCH_USERNAME = re.compile(r"^[a-zA-Z0-9_]{3,25}$")
_TIKTOK_USERNAME = re.compile(r"^@?[a-zA-Z0-9_.]{2,30}$")
_YOUTUBE_HANDLE = re.compile(r"^@[a-zA-Z0-9_.\-]{3,30}$")
_YOUTUBE_CHANNEL_ID = re.compile(r"^UC[a-zA-Z0-9_\-]{22}$")

_VALID_PLATFORMS = {"twitch", "youtube", "tiktok"}


class InputParseError(ValueError):
    """Raised when a user-supplied streamer input cannot be parsed."""


def setup_logging(level: str = "INFO") -> None:
    """Configure a single root logger with a concise console format."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(name)s :: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    root = logging.getLogger()
    root.setLevel(numeric_level)
    # Avoid duplicate handlers if setup_logging is called twice.
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    # Streamlink / urllib3 noise below our level.
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("streamlink").setLevel(max(numeric_level, logging.INFO))


def sanitize_filename(value: str, max_length: int = 180) -> str:
    """Strip characters that are invalid in filenames on Windows/macOS/Linux."""
    if value is None:
        return ""
    cleaned = _INVALID_CHARS.sub("_", value).strip(" .")
    cleaned = re.sub(r"\s+", " ", cleaned)
    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" .")
    return cleaned or "stream"


def build_output_path(
    base_dir: Path,
    platform: str,
    streamer: str,
    template: str,
    title: str | None,
    max_length: int,
) -> Path:
    """Build the full output path and create the parent directory."""
    now = datetime.now()
    streamer_dir = base_dir / platform / sanitize_filename(streamer, 80)
    streamer_dir.mkdir(parents=True, exist_ok=True)
    filename = template.format(
        date=now.strftime("%Y-%m-%d"),
        time=now.strftime("%H-%M-%S"),
        streamer=sanitize_filename(streamer, 60),
        title=sanitize_filename(title or "live", 80),
        platform=platform,
    )
    filename = sanitize_filename(filename, max_length)
    if not filename.lower().endswith((".mp4", ".mkv", ".ts")):
        filename += ".mp4"
    return streamer_dir / filename


def parse_stream_input(
    text: str, platform_hint: Optional[str] = None
) -> tuple[str, str]:
    """Parse a user-supplied input into a ``(platform, username)`` tuple.

    Accepts:
      * Full channel URLs for Twitch / YouTube / TikTok.
      * Bare usernames — combined with ``platform_hint`` (defaults to twitch).

    Raises ``InputParseError`` with a helpful message on unsupported input.
    """
    if text is None:
        raise InputParseError("Input is required.")
    value = text.strip()
    if not value:
        raise InputParseError("Input is empty.")

    if platform_hint is not None:
        platform_hint = platform_hint.strip().lower() or None
        if platform_hint and platform_hint not in _VALID_PLATFORMS:
            raise InputParseError(
                f"Unknown platform '{platform_hint}'. "
                f"Use one of: {', '.join(sorted(_VALID_PLATFORMS))}."
            )

    # URL path — detect platform from host, then normalise the username.
    if "://" in value or value.startswith("www.") or _looks_like_host(value):
        if "://" not in value:
            value = "https://" + value
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower().lstrip(".")
        # Collapse things like "m.twitch.tv" or "www.youtube.com".
        if host.startswith("www."):
            host = host[4:]
        if host.startswith("m."):
            host = host[2:]
        path = parsed.path.strip("/")

        if host.endswith("twitch.tv"):
            return "twitch", _twitch_username_from_path(path)
        if host.endswith("youtube.com") or host.endswith("youtu.be"):
            return "youtube", _youtube_from_path(host, path)
        if host.endswith("tiktok.com"):
            return "tiktok", _tiktok_from_path(path)
        raise InputParseError(
            f"Unsupported host '{host}'. "
            "Paste a twitch.tv, youtube.com or tiktok.com channel URL, "
            "or enter just the username and pick a platform."
        )

    # Bare username — require a platform hint (default: twitch).
    platform = platform_hint or "twitch"
    return platform, _validate_username(platform, value)


def _looks_like_host(value: str) -> bool:
    # Treat "twitch.tv/foo" as a URL too.
    head = value.split("/", 1)[0].lower()
    return head.endswith(("twitch.tv", "youtube.com", "tiktok.com", "youtu.be"))


def _twitch_username_from_path(path: str) -> str:
    # e.g. "shroud", "shroud/about", "videos/12345"
    if not path:
        raise InputParseError("Twitch URL is missing a channel name.")
    head = path.split("/", 1)[0]
    if head in {"videos", "directory", "p", "search"}:
        raise InputParseError(
            "That Twitch URL points to a page, not a channel. "
            "Use a URL like https://twitch.tv/<channel>."
        )
    return _validate_username("twitch", head)


def _youtube_from_path(host: str, path: str) -> str:
    if not path:
        raise InputParseError("YouTube URL is missing a channel.")
    # youtu.be links are video shorteners — not channels.
    if host.endswith("youtu.be"):
        raise InputParseError(
            "youtu.be links point to individual videos. "
            "Paste the channel URL (e.g. https://youtube.com/@handle)."
        )
    parts = path.split("/")
    head = parts[0]
    if head.startswith("@"):
        return _validate_username("youtube", head)
    if head == "channel" and len(parts) >= 2:
        return _validate_username("youtube", parts[1])
    if head in {"c", "user"} and len(parts) >= 2:
        # Legacy slugs — we keep them as-is; the checker probes multiple URL forms.
        return _validate_username("youtube", parts[1], lenient=True)
    if head in {"watch", "live", "shorts", "playlist", "results"}:
        raise InputParseError(
            "That URL points to a video or playlist, not a channel. "
            "Open the creator's channel page and copy that URL."
        )
    # Fallback: treat the first segment as a custom slug.
    return _validate_username("youtube", head, lenient=True)


def _tiktok_from_path(path: str) -> str:
    if not path:
        raise InputParseError("TikTok URL is missing a channel.")
    head = path.split("/", 1)[0]
    if not head.startswith("@"):
        raise InputParseError(
            "TikTok channel URLs look like https://tiktok.com/@username."
        )
    return _validate_username("tiktok", head)


def _validate_username(platform: str, username: str, lenient: bool = False) -> str:
    """Normalise and sanity-check a username for the given platform."""
    username = username.strip()
    if platform == "twitch":
        username = username.lstrip("@").lower()
        if not _TWITCH_USERNAME.match(username):
            raise InputParseError(
                f"'{username}' is not a valid Twitch username "
                "(3–25 chars, letters/digits/underscore)."
            )
        return username
    if platform == "youtube":
        if _YOUTUBE_CHANNEL_ID.match(username):
            return username  # UCxxxxxxxxxxxxxxxxxxxxxx
        # Auto-prefix handles with '@' if the user forgot.
        if not username.startswith("@") and not lenient:
            candidate = "@" + username
            if _YOUTUBE_HANDLE.match(candidate):
                return candidate
        if _YOUTUBE_HANDLE.match(username):
            return username
        if lenient and username:
            return username
        raise InputParseError(
            f"'{username}' is not a recognised YouTube handle or channel ID."
        )
    if platform == "tiktok":
        if not username.startswith("@"):
            username = "@" + username
        if not _TIKTOK_USERNAME.match(username):
            raise InputParseError(
                f"'{username}' is not a valid TikTok handle "
                "(2–30 chars, letters/digits/dot/underscore)."
            )
        return username.lstrip("@")
    raise InputParseError(f"Unknown platform '{platform}'.")


def require_binary(name: str) -> str:
    """Resolve a binary's path or raise a helpful error."""
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(
            f"Required binary '{name}' not found in PATH. "
            "Please install it (see README) before running."
        )
    return path
