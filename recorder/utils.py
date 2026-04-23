import logging
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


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


def require_binary(name: str) -> str:
    """Resolve a binary's path or raise a helpful error."""
    path = shutil.which(name)
    if not path:
        raise FileNotFoundError(
            f"Required binary '{name}' not found in PATH. "
            "Please install it (see README) before running."
        )
    return path
