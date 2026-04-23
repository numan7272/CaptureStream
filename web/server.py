"""Flask-based web interface for CaptureStream.

Runs alongside the RecorderManager on the same process, providing:

  * GET  /                    — single-page UI
  * GET  /api/streamers       — list watched streamers + status
  * POST /api/streamers       — add a new streamer (URL or username+platform)
  * DEL  /api/streamers/<id>  — stop watching
  * GET  /api/recordings      — list recorded files from the output dir
  * GET  /recordings/<path>   — download a file (sandboxed to output_dir)
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Optional

from flask import Flask, abort, jsonify, request, send_from_directory
from werkzeug.serving import make_server

from recorder.manager import DuplicateStreamerError, RecorderManager
from recorder.utils import InputParseError, parse_stream_input

MEDIA_SUFFIXES = {".mp4", ".mkv", ".ts", ".flv", ".webm"}


def create_app(manager: RecorderManager, output_dir: Path) -> Flask:
    app = Flask(
        __name__,
        static_folder=str(Path(__file__).parent / "static"),
        static_url_path="/static",
    )
    app.config["JSON_SORT_KEYS"] = False
    log = logging.getLogger("web")

    output_dir = output_dir.expanduser().resolve()

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/health")
    def health():
        return jsonify({"ok": True})

    @app.get("/api/streamers")
    def list_streamers():
        return jsonify({"streamers": manager.list_streamers()})

    @app.post("/api/streamers")
    def add_streamer():
        body = request.get_json(silent=True) or {}
        text = (body.get("input") or body.get("url") or body.get("username") or "").strip()
        platform_hint = (body.get("platform") or "").strip().lower() or None
        if not text:
            return jsonify({"error": "Please enter a URL or username."}), 400
        try:
            platform, username = parse_stream_input(text, platform_hint)
        except InputParseError as exc:
            return jsonify({"error": str(exc)}), 400
        try:
            entry = manager.add_streamer(platform, username)
        except DuplicateStreamerError as exc:
            return jsonify({"error": str(exc)}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        log.info("Added streamer via web: %s/%s", platform, username)
        return jsonify(entry), 201

    @app.delete("/api/streamers/<path:sid>")
    def remove_streamer(sid: str):
        removed = manager.remove_streamer(sid)
        if not removed:
            return jsonify({"error": "Streamer not found."}), 404
        return jsonify({"ok": True})

    @app.get("/api/recordings")
    def list_recordings():
        items = []
        if output_dir.exists():
            for path in sorted(output_dir.rglob("*")):
                if not path.is_file():
                    continue
                if path.suffix.lower() not in MEDIA_SUFFIXES:
                    continue
                try:
                    rel = path.relative_to(output_dir)
                    stat = path.stat()
                except (OSError, ValueError):
                    continue
                parts = rel.parts
                items.append({
                    "path": str(rel).replace("\\", "/"),
                    "name": path.name,
                    "platform": parts[0] if len(parts) >= 2 else None,
                    "streamer": parts[1] if len(parts) >= 3 else None,
                    "size_bytes": stat.st_size,
                    "modified_at": stat.st_mtime,
                    "download_url": f"/recordings/{str(rel).replace(chr(92), '/')}",
                })
        items.sort(key=lambda x: x["modified_at"], reverse=True)
        return jsonify({"recordings": items})

    @app.get("/recordings/<path:subpath>")
    def download_recording(subpath: str):
        # send_from_directory already rejects paths that escape the root,
        # but we additionally resolve and re-verify containment.
        requested = (output_dir / subpath).resolve()
        try:
            requested.relative_to(output_dir)
        except ValueError:
            abort(404)
        if not requested.is_file():
            abort(404)
        if requested.suffix.lower() not in MEDIA_SUFFIXES:
            abort(404)
        return send_from_directory(
            str(output_dir),
            subpath,
            as_attachment=False,
            conditional=True,
        )

    return app


class WebServer:
    """Run a Flask app inside a werkzeug server on a background thread."""

    def __init__(
        self,
        app: Flask,
        host: str = "127.0.0.1",
        port: int = 7878,
    ) -> None:
        self.host = host
        self.port = port
        self._server = make_server(host, port, app, threaded=True)
        self._thread: Optional[threading.Thread] = None
        self.log = logging.getLogger("web")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="webserver",
            daemon=True,
        )
        self._thread.start()
        self.log.info("Web UI available at http://%s:%s/", self.host, self.port)

    def stop(self, timeout: float = 5.0) -> None:
        if self._thread is None:
            return
        try:
            self._server.shutdown()
        except Exception:  # noqa: BLE001
            pass
        self._thread.join(timeout=timeout)
        self._thread = None
