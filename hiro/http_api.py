"""Small HTTP facade for Hiro's supported CLI workflows.

The API intentionally does not expose DRM license, content-key, or raw HLS
asset endpoints. Those operations are not part of this public HTTP facade.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from . import __version__

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 12340
MAX_BODY_BYTES = 1024 * 1024
SUPPORTED_QUALITIES = {"alac", "hi-res", "atmos", "ac3", "aac", "auto"}


def _envelope(code: int, msg: str, data: Any = None) -> dict[str, Any]:
    return {"code": code, "msg": msg, "data": data}


class HiroRequestHandler(BaseHTTPRequestHandler):
    server_version = f"HiroHTTP/{__version__}"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Keep the standard access log, but never log request bodies or secrets.
        super().log_message(fmt, *args)

    def _send(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self) -> dict[str, Any] | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            return None
        try:
            value = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        return value if isinstance(value, dict) else None

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in {"/m3u8", "/key", "/lyrics", "/webplayback"}:
            self._send(501, _envelope(501, "NOT_IMPLEMENTED",
                {"endpoint": path, "reason": "This protected-resource endpoint is not exposed by Hiro's HTTP API."}))
            return
        if path == "/status":
            self._send(200, _envelope(0, "SUCCESS", {
                "service": "hiro",
                "version": __version__,
                "port": self.server.server_port,
                "regions": [],
                "endpoints": {
                    "status": True,
                    "run": True,
                    "radio": True,
                    "m3u8": False,
                    "key": False,
                    "lyrics": False,
                    "webplayback": False,
                    "license": False,
                },
            }))
            return
        self._send(404, _envelope(404, "NOT_FOUND", None))

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path == "/license":
            self._send(501, _envelope(501, "NOT_IMPLEMENTED",
                {"endpoint": path, "reason": "License challenge/response handling is not exposed by Hiro's HTTP API."}))
            return
        if path in {"/m3u8", "/key", "/lyrics", "/webplayback"}:
            self._send(405, _envelope(405, "METHOD_NOT_ALLOWED", {"expected": "GET"}))
            return
        if path not in {"/run", "/radio"}:
            self._send(404, _envelope(404, "NOT_FOUND", None))
            return

        body = self._read_json()
        if body is None:
            self._send(400, _envelope(400, "INVALID_JSON",
                {"hint": "Send a JSON object no larger than 1 MiB."}))
            return

        url = body.get("url")
        if not isinstance(url, str) or not url.strip():
            self._send(400, _envelope(400, "INVALID_ARGUMENT",
                {"field": "url", "hint": "A media URL or radio station URL is required."}))
            return
        parsed = urlparse(url.strip())
        if parsed.scheme != "https" or not parsed.netloc:
            self._send(400, _envelope(400, "INVALID_ARGUMENT",
                {"field": "url", "hint": "Only HTTPS media URLs are accepted."}))
            return

        quality = body.get("quality", "alac" if path == "/run" else "auto")
        if not isinstance(quality, str) or quality not in SUPPORTED_QUALITIES:
            self._send(400, _envelope(400, "INVALID_ARGUMENT",
                {"field": "quality", "allowed": sorted(SUPPORTED_QUALITIES)}))
            return

        command = [sys.executable, "-m", "hiro", path[1:], url.strip(),
                   "--quality", quality, "--json"]
        output = body.get("out")
        if output is not None:
            if not isinstance(output, str) or not output.strip():
                self._send(400, _envelope(400, "INVALID_ARGUMENT", {"field": "out"}))
                return
            command.extend(["--out", output])
        if body.get("overwrite") is True:
            command.append("--overwrite")

        try:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                timeout=6 * 60 * 60,
            )
        except subprocess.TimeoutExpired:
            self._send(504, _envelope(504, "TIMEOUT", None))
            return
        except OSError:
            self._send(500, _envelope(500, "EXECUTION_ERROR", None))
            return

        try:
            result = json.loads(completed.stdout)
        except (json.JSONDecodeError, TypeError):
            result = {"exit_code": completed.returncode,
                      "output": completed.stdout[-4000:]}
        if completed.returncode != 0:
            self._send(502, _envelope(502, "HIRO_COMMAND_FAILED", result))
            return
        self._send(200, _envelope(0, "SUCCESS", result))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Hiro HTTP API.")
    parser.add_argument("--host", default=DEFAULT_HOST,
                        help=f"listen address (default: {DEFAULT_HOST})")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help=f"listen port (default: {DEFAULT_PORT})")
    args = parser.parse_args(argv)
    if not 1 <= args.port <= 65535:
        parser.error("--port must be between 1 and 65535")
    if args.host not in {"127.0.0.1", "::1", "localhost"}:
        print("Warning: the HTTP API has no authentication; exposing it beyond loopback is unsafe.",
              file=sys.stderr)
    server = ThreadingHTTPServer((args.host, args.port), HiroRequestHandler)
    print(f"Hiro HTTP API listening on http://{args.host}:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
