"""CaptureStream — polling-based live-stream recorder for Twitch, YouTube, TikTok."""

from __future__ import annotations

import argparse
import json
import signal
import sys
from pathlib import Path

from recorder.manager import RecorderManager, StreamerConfig
from recorder.utils import setup_logging

try:
    import yaml  # type: ignore
except ImportError:  # pragma: no cover - optional
    yaml = None


DEFAULT_GENERAL = {
    "output_dir": "Recordings",
    "check_interval_seconds": 240,
    "jitter_seconds": 30,
    "stream_quality": "best",
    "log_level": "INFO",
    "filename_template": "{date}_{time}_{streamer}_{title}.mp4",
    "max_filename_length": 180,
}


def load_config(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"Config file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() in (".yaml", ".yml"):
        if yaml is None:
            raise RuntimeError(
                "PyYAML is required to read YAML configs. "
                "Install it with 'pip install PyYAML' or use config.json."
            )
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("Config root must be an object.")
    return data


def build_streamers(raw: list[dict]) -> list[StreamerConfig]:
    streamers: list[StreamerConfig] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"Streamer entry #{idx} is not an object.")
        platform = str(item.get("platform", "")).strip().lower()
        username = str(item.get("username", "")).strip()
        if not platform or not username:
            raise ValueError(
                f"Streamer entry #{idx} must specify 'platform' and 'username'."
            )
        streamers.append(
            StreamerConfig(
                platform=platform,
                username=username,
                enabled=bool(item.get("enabled", True)),
            )
        )
    return streamers


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="capturestream",
        description="Poll Twitch/YouTube/TikTok creators and record their live streams.",
    )
    parser.add_argument(
        "-c", "--config",
        type=Path,
        default=Path("config.json"),
        help="Path to config.json or config.yaml (default: config.json)",
    )
    parser.add_argument(
        "--no-web",
        action="store_true",
        help="Run headless (no web UI) — CLI-only mode.",
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Host to bind the web UI to (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=7878,
        help="Port for the web UI (default: 7878)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        config = load_config(args.config)
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Failed to load config: {exc}", file=sys.stderr)
        return 2

    general = {**DEFAULT_GENERAL, **(config.get("general") or {})}
    setup_logging(general["log_level"])

    try:
        streamers = build_streamers(config.get("streamers") or [])
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] Invalid streamer config: {exc}", file=sys.stderr)
        return 2

    output_dir = Path(general["output_dir"]).expanduser().resolve()
    manager = RecorderManager(
        streamers=streamers,
        output_dir=output_dir,
        check_interval_seconds=general["check_interval_seconds"],
        jitter_seconds=general["jitter_seconds"],
        stream_quality=general["stream_quality"],
        filename_template=general["filename_template"],
        max_filename_length=general["max_filename_length"],
        config_path=args.config.resolve(),
        raw_config=config,
    )

    web_server = None
    if not args.no_web:
        try:
            from web.server import WebServer, create_app
        except ImportError as exc:
            print(
                f"[ERROR] Web UI dependencies missing: {exc}. "
                "Install with 'pip install -r requirements.txt' or use --no-web.",
                file=sys.stderr,
            )
            return 2
        app = create_app(manager, output_dir)
        web_server = WebServer(app, host=args.host, port=args.port)

    def _handle_signal(signum, _frame):  # noqa: ANN001
        manager.log.info("Received signal %s, stopping…", signum)
        manager.stop()

    try:
        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
    except ValueError:
        # signal.signal() only works on the main thread; skip when embedded.
        pass

    manager.start()
    if web_server is not None:
        web_server.start()

    try:
        manager.run_until_interrupt()
    finally:
        if web_server is not None:
            web_server.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
