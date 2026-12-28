"""HTTP server entry point for the invented Studio v1 service.

Usage:
    python3 -m studio.fake --port N [--now ISO_TIMESTAMP] [--host 127.0.0.1]

Listens on 127.0.0.1 only, writes no files, and logs no request or response bodies.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from studio.rules import KST
from studio.fake.service import CONTRACT_VERSION, Service

DEFAULT_ACADEMY_PATH = (
    Path(__file__).resolve().parent.parent / "contract" / "invented" / "academy.json"
)
MAX_BODY_BYTES = 10 * 1024 * 1024


def _make_handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class FakeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never log request/response bodies or personal values.
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> tuple[bool, Any]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return True, None
            try:
                length = int(raw_len)
            except ValueError:
                return False, None
            if length < 0 or length > MAX_BODY_BYTES:
                return False, None
            if length == 0:
                return True, None
            raw = self.rfile.read(length)
            try:
                return True, json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                return False, None

        def _handle_test_post(self, body: Any) -> None:
            if not isinstance(body, dict):
                self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                return
            if self.path == "/test/reset":
                academy = body.get("academy")
                now = body.get("now")
                if not isinstance(academy, dict) or not isinstance(now, str):
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                    return
                try:
                    res = service.reset(academy, now, pin_clock=True)
                except ValueError:
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "version_mismatch"})
                    return
                self._send_json(200, res)
                return
            if self.path == "/test/at":
                t = body.get("time")
                if not isinstance(t, str):
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                    return
                try:
                    res = service.at(t)
                except ValueError:
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                    return
                self._send_json(200, res)
                return
            if self.path == "/test/restore":
                t = body.get("time")
                if not isinstance(t, str):
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                    return
                try:
                    res = service.restore(t)
                except ValueError:
                    self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                    return
                self._send_json(200, res)
                return
            if self.path == "/test/host":
                status, res = service.host(body)
                self._send_json(status, res)
                return
            self._send_json(404, {"contract": CONTRACT_VERSION, "code": "not_found"})

        def _handle_api(self, method: str, body: Any) -> None:
            device = self.headers.get("X-Device")
            role = self.headers.get("X-Role")
            contract_vals = self.headers.get_all("X-Contract")
            if contract_vals is None:
                contract: str | None = None
            elif len(contract_vals) != 1:
                contract = ""
            else:
                contract = contract_vals[0].strip()
            status, payload = service.request(
                device,
                method,
                self.path,
                body,
                role=role,
                contract=contract,
            )
            self._send_json(status, payload)

        def do_GET(self) -> None:  # noqa: N802
            if not self.path.startswith("/api/"):
                self._send_json(404, {"contract": CONTRACT_VERSION, "code": "not_found"})
                return
            self._handle_api("GET", None)

        def do_POST(self) -> None:  # noqa: N802
            ok, body = self._read_json()
            if not ok:
                self._send_json(400, {"contract": CONTRACT_VERSION, "code": "invalid_input"})
                return
            if self.path.startswith("/test/"):
                self._handle_test_post(body)
                return
            if self.path.startswith("/api/"):
                self._handle_api("POST", body)
                return
            self._send_json(404, {"contract": CONTRACT_VERSION, "code": "not_found"})

    return FakeHandler


def create_server(
    port: int,
    *,
    host: str = "127.0.0.1",
    now: str | None = None,
    academy: dict[str, Any] | None = None,
    long_poll_timeout: float = 25.0,
    open_all_actions: bool = False,
) -> tuple[ThreadingHTTPServer, Service]:
    """Create a ThreadingHTTPServer bound strictly to 127.0.0.1."""
    if host != "127.0.0.1":
        raise ValueError("refusing host other than 127.0.0.1")
    loaded_academy = (
        academy
        if academy is not None
        else json.loads(DEFAULT_ACADEMY_PATH.read_text(encoding="utf-8"))
    )
    if (
        not isinstance(loaded_academy, dict)
        or type(loaded_academy.get("contract")) is not int
        or loaded_academy.get("contract") != CONTRACT_VERSION
    ):
        raise ValueError("academy contract version mismatch")
    start_now = now or datetime.now(tz=KST).replace(microsecond=0).isoformat()
    service = Service(
        loaded_academy,
        start_now,
        long_poll_timeout=long_poll_timeout,
        open_all_actions=open_all_actions,
    )
    service.start_live_clock(start_now)
    server = ThreadingHTTPServer(("127.0.0.1", port), _make_handler(service))
    server.daemon_threads = True
    return server, service


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the invented Studio v1 HTTP service.")
    parser.add_argument("--port", type=int, required=True, help="TCP port to listen on (127.0.0.1 only)")
    parser.add_argument("--host", default="127.0.0.1", help="Listen address (only 127.0.0.1 allowed)")
    parser.add_argument("--now", default=None, help="Initial ISO-8601 timestamp for live clock")
    args = parser.parse_args(argv)

    try:
        server, service = create_server(args.port, host=args.host, now=args.now)
    except ValueError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 1

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.close()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
