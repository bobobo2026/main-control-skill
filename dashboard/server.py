#!/usr/bin/env python3
"""Zero-dependency local HTTP server for the cross-project weekly goals dashboard.

Listens on 127.0.0.1 (default port 8795), serves a single-page dashboard UI,
reads live project weekly-state files directly from disk (0 LLM tokens), and
provides `POST /api/proactive` to atomically toggle per-project proactive mode.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import signal
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

try:
    from dashboard.collector import (
        CollectorConfig,
        InvalidProactivePayloadError,
        ProactiveConfigError,
        UnmanagedProjectError,
        collect_dashboard_snapshot,
        set_proactive_control,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from dashboard.collector import (
        CollectorConfig,
        InvalidProactivePayloadError,
        ProactiveConfigError,
        UnmanagedProjectError,
        collect_dashboard_snapshot,
        set_proactive_control,
    )


STATIC_DIR = (Path(__file__).resolve().parent / "static").resolve()
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8795
MAX_JSON_BODY_BYTES = 65536

_LOCAL_ORIGIN_RE = re.compile(
    r"^https?://(127\.0\.0\.1|localhost|\[::1\])(:\d+)?$", re.IGNORECASE
)

_EXTRA_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class GoalsDashboardHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer carrying CollectorConfig and startup timestamp."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        config: CollectorConfig,
        *,
        quiet: bool = False,
    ) -> None:
        self.collector_config = config
        self.started_at = time.monotonic()
        self.quiet = quiet
        super().__init__(server_address, GoalsDashboardHandler)


class GoalsDashboardHandler(BaseHTTPRequestHandler):
    """HTTP request handler for dashboard UI & JSON APIs."""

    server: GoalsDashboardHTTPServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        sys.stderr.write(
            "[goals-dashboard] %s - - [%s] %s\n"
            % (self.address_string(), self.log_date_time_string(), format % args)
        )

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, encoded, "application/json; charset=utf-8")

    def _serve_static_file(self, rel_path: str) -> None:
        clean = unquote(rel_path).lstrip("/")
        if not clean or "\x00" in clean or "\\" in clean:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        candidate = (STATIC_DIR / clean).resolve()
        try:
            candidate.relative_to(STATIC_DIR)
        except ValueError:
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Forbidden path"})
            return
        if not candidate.exists() or not candidate.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return
        ext = candidate.suffix.lower()
        ctype = _EXTRA_MIME_TYPES.get(ext) or (
            mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        )
        try:
            data = candidate.read_bytes()
        except OSError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Failed to read static asset: {exc}"},
            )
            return
        self._send_bytes(HTTPStatus.OK, data, ctype, cache_control="no-store")

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._serve_static_file("index.html")
            return

        if path.startswith("/static/"):
            self._serve_static_file(path[len("/static/") :])
            return

        if path == "/api/health":
            host, port = self.server.server_address[:2]
            cfg = self.server.collector_config
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "service": "weekly-goals-dashboard",
                    "host": host,
                    "port": port,
                    "uptime_seconds": round(
                        time.monotonic() - self.server.started_at, 2
                    ),
                    "proactive_config_path": (
                        str(cfg.proactive_config_path)
                        if cfg.proactive_config_path
                        else ""
                    ),
                    "deliverables_path": (
                        str(cfg.deliverables_path)
                        if cfg.deliverables_path
                        else ""
                    ),
                },
            )
            return

        if path == "/api/dashboard":
            try:
                snapshot = collect_dashboard_snapshot(self.server.collector_config)
            except Exception as exc:
                self._send_json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": f"Failed to collect dashboard snapshot: {exc}"},
                )
                return
            self._send_json(HTTPStatus.OK, snapshot)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/proactive":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        origin = self.headers.get("Origin")
        if origin and not _LOCAL_ORIGIN_RE.match(origin.strip()):
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {
                    "error": "Forbidden cross-origin write request",
                    "code": "forbidden_origin",
                },
            )
            return

        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Missing Content-Length header", "code": "invalid_payload"},
            )
            return
        try:
            content_length = int(raw_len)
        except ValueError:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "Invalid Content-Length header", "code": "invalid_payload"},
            )
            return
        if content_length < 0 or content_length > MAX_JSON_BODY_BYTES:
            self._send_json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "Request body too large", "code": "payload_too_large"},
            )
            return

        raw_body = self.rfile.read(content_length)
        try:
            body = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": f"Invalid JSON body: {exc}", "code": "invalid_json"},
            )
            return

        if not isinstance(body, dict):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "JSON body must be an object", "code": "invalid_payload"},
            )
            return

        project_root = body.get("project_root")
        proactive_enabled = body.get("proactive_enabled")

        try:
            updated = set_proactive_control(
                self.server.collector_config,
                project_root,
                proactive_enabled,
            )
        except InvalidProactivePayloadError as exc:
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": str(exc), "code": "invalid_payload"},
            )
            return
        except UnmanagedProjectError as exc:
            self._send_json(
                HTTPStatus.FORBIDDEN,
                {"error": str(exc), "code": "unmanaged_project"},
            )
            return
        except ProactiveConfigError as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": str(exc), "code": "config_error"},
            )
            return
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": f"Unexpected error updating proactive control: {exc}"},
            )
            return

        snapshot = collect_dashboard_snapshot(self.server.collector_config)
        matched_project = next(
            (p for p in snapshot["projects"] if p["root"] == updated["project_root"]),
            None,
        )
        self._send_json(
            HTTPStatus.OK,
            {
                "ok": True,
                "updated": updated,
                "project": matched_project,
                "overview": snapshot["overview"],
            },
        )


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    config: CollectorConfig | None = None,
    *,
    quiet: bool = False,
) -> GoalsDashboardHTTPServer:
    """Create a configured GoalsDashboardHTTPServer bound to host:port."""
    cfg = config if config is not None else CollectorConfig.from_env()
    return GoalsDashboardHTTPServer((host, port), cfg, quiet=quiet)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the real-time cross-project weekly goals & progress dashboard."
    )
    parser.add_argument(
        "--host",
        default=os.environ.get("GOALS_DASHBOARD_HOST", DEFAULT_HOST),
        help=f"Bind address (default: {DEFAULT_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("GOALS_DASHBOARD_PORT", str(DEFAULT_PORT))),
        help=f"Listen port (default: {DEFAULT_PORT}).",
    )
    parser.add_argument("--t3-registry", default=None, help="Override T3 registry path.")
    parser.add_argument("--dsh-registry", default=None, help="Override DSH registry path.")
    parser.add_argument("--t3-db", default=None, help="Override T3 statev2.sqlite path.")
    parser.add_argument(
        "--proactive-config",
        default=None,
        help="Override shared proactive-controls JSON path.",
    )
    parser.add_argument(
        "--deliverables-path",
        default=None,
        help="Override shared recent-deliverables JSON path.",
    )
    parser.add_argument(
        "--no-extra-scan",
        action="store_true",
        help="Disable shallow ~/Projects fallback scan.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress per-request HTTP access logs.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = CollectorConfig.from_env(
        t3_registry_path=args.t3_registry,
        dsh_registry_path=args.dsh_registry,
        t3_db_path=args.t3_db,
        proactive_config_path=args.proactive_config,
        deliverables_path=args.deliverables_path,
        extra_scan_dirs=[] if args.no_extra_scan else None,
    )
    server = create_server(args.host, args.port, config, quiet=args.quiet)
    bound_host, bound_port = server.server_address[:2]

    def _handle_signal(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    print(
        f"[goals-dashboard] listening on http://{bound_host}:{bound_port}/ "
        f"(proactive_config={config.proactive_config_path})",
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        print("[goals-dashboard] stopped.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
