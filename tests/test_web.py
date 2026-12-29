"""Tests for the Unix-socket web door (studio/web.py) and host CLI (studio/app_host.py).

Covers every deciding web/auth/security/concurrency/persistence row in H32.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.app_host import host_device_approve, host_devices, host_list_begin, host_login_add, host_restore_begins
from studio.web import create_app_server, refuse_tcp_address
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
ORIGIN = "https://studio-app.example.ts.net"


def _raw_unix_request(sock_path: Path, raw_bytes: bytes, *, timeout: float = 5.0) -> bytes:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        try:
            s.sendall(raw_bytes)
        except (BrokenPipeError, ConnectionResetError):
            pass
        chunks: list[bytes] = []
        while True:
            try:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
            except socket.timeout:
                break
        return b"".join(chunks)
    finally:
        s.close()


def _parse_http_response(raw: bytes) -> tuple[int, dict[str, str], list[tuple[str, str]], bytes]:
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    headers_list: list[tuple[str, str]] = []
    headers_map: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers_list.append((k, v.strip()))
            headers_map[k.lower()] = v.strip()
    return status, headers_map, headers_list, body


def _unix_http(
    sock_path: Path,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], list[tuple[str, str]], bytes]:
    hdrs: list[tuple[str, str]] = [("Host", "studio-app.example.ts.net"), ("Connection", "close")]
    if headers:
        hdrs.extend(headers)
    if body:
        hdrs.append(("Content-Length", str(len(body))))
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    raw = _raw_unix_request(sock_path, req.encode("iso-8859-1") + body, timeout=timeout)
    return _parse_http_response(raw)


def _extract_cookie_token(set_cookie: str) -> str:
    return set_cookie.split(";", 1)[0].split("=", 1)[1]


class WebDoorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-web-"))
        cls.outside_secret = cls.tmp_dir / "outside_secret.txt"
        cls.outside_secret.write_text("SECRET_OUTSIDE_CONTENT", encoding="utf-8")

        cls.static_dir = cls.tmp_dir / "public"
        cls.static_dir.mkdir(mode=0o700)
        cls.inline_script = "window.__ok=1;"
        cls.inline_style = "body{color:black}"
        cls.index_html = (
            f"<!doctype html><html><head><style>{cls.inline_style}</style></head>"
            f"<body><script>{cls.inline_script}</script><p>page</p></body></html>"
        )
        (cls.static_dir / "index.html").write_text(cls.index_html, encoding="utf-8")
        (cls.static_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")
        os.symlink(cls.outside_secret, cls.static_dir / "escape.txt")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def setUp(self) -> None:
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_clock("2027-02-08T12:00:00+09:00")
        self.sock_dir = Path(tempfile.mkdtemp(prefix="sw-", dir="/tmp"))
        self.sock_path = self.sock_dir / "a.sock"
        self.log_path = self.tmp_dir / f"log-{self._testMethodName}.log"
        self.mnu_path = self.tmp_dir / f"mnu-{self._testMethodName}.jsonl"
        if self.mnu_path.exists():
            self.mnu_path.unlink()
        host_list_begin(self.mnu_path)
        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        host_login_add(self.admin_dsn, "keeper@example.test", "u02", "keeper")
        self.server = create_app_server(
            socket_path=self.sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            log_path=self.log_path,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=10.0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        shutil.rmtree(self.sock_dir, ignore_errors=True)

    def _register_and_approve(self, login: str, kind: str = "phone") -> tuple[str, int]:
        body = json.dumps({"kind": kind}).encode("utf-8")
        st, hdrs, _, raw = _unix_http(
            self.sock_path,
            "POST",
            "/api/devices/register",
            headers=[
                ("Tailscale-User-Login", login),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ],
            body=body,
        )
        self.assertEqual(st, 200, raw)
        set_cookie = hdrs["set-cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("Secure", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)
        self.assertIn("Path=/", set_cookie)
        token = _extract_cookie_token(set_cookie)
        data = json.loads(raw)
        dev_num = int(data["device_num"])
        ast, _ = host_device_approve(self.admin_dsn, str(dev_num), must_not_undo_path=self.mnu_path)
        self.assertEqual(ast, 200)
        return token, dev_num

    def test_01_tcp_address_refused(self) -> None:
        for bad in ("127.0.0.1:8080", "0.0.0.0:9000", "localhost:8000", "[::1]:8080"):
            with self.subTest(addr=bad):
                with self.assertRaises(ValueError):
                    refuse_tcp_address(bad)

    def test_02_identity_checks_indistinguishable_403(self) -> None:
        tok_head, _ = self._register_and_approve("head@example.test", "phone")
        tok_cut, dev_cut_num = self._register_and_approve("head@example.test", "pc")
        with db.connect(self.admin_dsn) as conn:
            conn.execute("UPDATE app.device SET state = 'cut_off' WHERE dev_num = $1", [dev_cut_num])

        cases = [
            ("no_header", []),
            ("unknown_login", [("Tailscale-User-Login", "nobody@example.test")]),
            ("two_headers", [("Tailscale-User-Login", "head@example.test"), ("Tailscale-User-Login", "head@example.test")]),
            ("wrong_case_header", [("tailscale-user-login", "head@example.test")]),
            ("cookie_other_login", [("Tailscale-User-Login", "keeper@example.test"), ("Cookie", f"studio_dev={tok_head}")]),
        ]
        bodies: set[bytes] = set()
        for name, hdrs in cases:
            with self.subTest(case=name):
                st, _, _, body = _unix_http(self.sock_path, "GET", "/api/session", headers=hdrs)
                self.assertEqual(st, 403)
                bodies.add(body)
                # Also no page served without valid identity!
                if name in ("no_header", "unknown_login", "two_headers", "wrong_case_header"):
                    st_p, _, _, body_p = _unix_http(self.sock_path, "GET", "/", headers=hdrs)
                    self.assertEqual(st_p, 403)
                    bodies.add(body_p)
        self.assertEqual(len(bodies), 1, f"403 bodies differed: {bodies}")

        # H34 Decision 9: known cookie with its own login learns state="cut_off".
        st_c, _, _, body_c = _unix_http(
            self.sock_path,
            "GET",
            "/api/session",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok_cut}")],
        )
        self.assertEqual(st_c, 403)
        self.assertEqual(json.loads(body_c), {"code": "denied", "state": "cut_off"})

    def test_03_sixth_waiting_device_refused(self) -> None:
        for i in range(5):
            st, _, _, raw = _unix_http(
                self.sock_path,
                "POST",
                "/api/devices/register",
                headers=[
                    ("Tailscale-User-Login", "head@example.test"),
                    ("Origin", ORIGIN),
                    ("Content-Type", "application/json"),
                ],
                body=json.dumps({"kind": "phone"}).encode(),
            )
            self.assertEqual(st, 200, f"dev {i}: {raw}")
        st6, _, _, _ = _unix_http(
            self.sock_path,
            "POST",
            "/api/devices/register",
            headers=[
                ("Tailscale-User-Login", "head@example.test"),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps({"kind": "phone"}).encode(),
        )
        self.assertGreaterEqual(st6, 400)

    def test_04_waiting_device_cannot_read_or_press(self) -> None:
        st, hdrs, _, _ = _unix_http(
            self.sock_path,
            "POST",
            "/api/devices/register",
            headers=[
                ("Tailscale-User-Login", "head@example.test"),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ],
            body=b'{"kind":"phone"}',
        )
        self.assertEqual(st, 200)
        tok = _extract_cookie_token(hdrs["set-cookie"])

        st_d, _, _, _ = _unix_http(
            self.sock_path,
            "GET",
            "/api/day/2027-02-08",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")],
        )
        self.assertEqual(st_d, 403)

        press = {
            "press": "wait_p1",
            "action": "child_absent",
            "input": {"child": "c01", "date": "2027-02-08"},
            "saw": {"gen": 1, "day": 0},
            "was": "none",
            "proposal": None,
            "line": True,
            "pressed_at": "2027-02-08T12:00:00+09:00",
            "clock_off": 0,
        }
        st_p, _, _, _ = _unix_http(
            self.sock_path,
            "POST",
            "/api/press",
            headers=[
                ("Tailscale-User-Login", "head@example.test"),
                ("Cookie", f"studio_dev={tok}"),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps(press).encode(),
        )
        self.assertEqual(st_p, 403)
        with db.connect(self.admin_dsn) as conn:
            self.assertEqual(conn.one("SELECT count(*) FROM app.press WHERE id = 'wait_p1'")[0], 0)

    def test_05_session_limits_and_clock_set_back(self) -> None:
        tok_pc, num_pc = self._register_and_approve("head@example.test", "pc")
        tok_ph, num_ph = self._register_and_approve("head@example.test", "phone")

        # Clock set back must NOT lengthen session_expires_at
        with db.connect(self.admin_dsn) as conn:
            exp_before = conn.one("SELECT session_expires_at FROM app.device WHERE dev_num = $1", [num_pc])[0]
        self.cluster.set_clock("2027-02-01T12:00:00+09:00")
        st, _, _, _ = _unix_http(
            self.sock_path,
            "GET",
            "/api/session",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok_pc}")],
        )
        self.assertEqual(st, 200)
        with db.connect(self.admin_dsn) as conn:
            exp_after = conn.one("SELECT session_expires_at FROM app.device WHERE dev_num = $1", [num_pc])[0]
        self.assertEqual(exp_before, exp_after)

        # PC older than 12h refused; phone still valid at 13h
        self.cluster.set_clock("2027-02-09T01:00:00+09:00")
        st_pc, _, _, _ = _unix_http(
            self.sock_path,
            "GET",
            "/api/session",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok_pc}")],
        )
        st_ph, _, _, _ = _unix_http(
            self.sock_path,
            "GET",
            "/api/session",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok_ph}")],
        )
        self.assertEqual(st_pc, 403)
        self.assertEqual(st_ph, 200)

        # Phone older than 30d refused
        self.cluster.set_clock("2027-03-15T12:00:00+09:00")
        st_ph2, _, _, _ = _unix_http(
            self.sock_path,
            "GET",
            "/api/session",
            headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok_ph}")],
        )
        self.assertEqual(st_ph2, 403)

    def test_06_write_origin_and_content_type_enforced(self) -> None:
        tok, _ = self._register_and_approve("head@example.test", "phone")
        body = json.dumps(
            {
                "press": "org_p1",
                "action": "child_absent",
                "input": {"child": "c01", "date": "2027-02-08"},
                "saw": {"gen": 1, "day": 0},
                "was": "none",
                "proposal": None,
                "line": True,
                "pressed_at": "2027-02-08T12:00:00+09:00",
                "clock_off": 0,
            }
        ).encode()

        for label, extra in (
            ("other_origin", [("Origin", "https://evil.example"), ("Content-Type", "application/json")]),
            ("no_origin", [("Content-Type", "application/json")]),
            ("form_content_type", [("Origin", ORIGIN), ("Content-Type", "application/x-www-form-urlencoded")]),
        ):
            with self.subTest(case=label):
                st, _, _, _ = _unix_http(
                    self.sock_path,
                    "POST",
                    "/api/press",
                    headers=[("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}"), *extra],
                    body=body,
                )
                self.assertEqual(st, 403)

    def test_07_path_traversal_and_symlink_escape_404(self) -> None:
        hdrs = [("Tailscale-User-Login", "head@example.test")]
        for bad_path in (
            "/../outside_secret.txt",
            "/%2e%2e/outside_secret.txt",
            "/app.js%00.html",
            "/escape.txt",
        ):
            with self.subTest(path=bad_path):
                st, _, _, body = _unix_http(self.sock_path, "GET", bad_path, headers=hdrs)
                self.assertEqual(st, 404)
                self.assertNotIn(b"SECRET_OUTSIDE_CONTENT", body)

        # Valid static page works and carries strict CSP with hashes (no unsafe-inline)
        st, resp_hdrs, hdr_list, body = _unix_http(self.sock_path, "GET", "/", headers=hdrs)
        self.assertEqual(st, 200)
        self.assertIn(b"page", body)
        csp = resp_hdrs["content-security-policy"]
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("'sha256-", csp)
        self.assertEqual(resp_hdrs["x-content-type-options"], "nosniff")
        self.assertEqual(resp_hdrs["referrer-policy"], "no-referrer")
        self.assertFalse(any(k.lower() == "server" for k, _ in hdr_list))

    def test_08_body_300kb_slow_header_and_40_idle_conns(self) -> None:
        tok, _ = self._register_and_approve("head@example.test", "phone")
        hdrs = [
            ("Tailscale-User-Login", "head@example.test"),
            ("Cookie", f"studio_dev={tok}"),
            ("Origin", ORIGIN),
            ("Content-Type", "application/json"),
        ]
        # 300 KB body refused
        big_body = b'{"x":"' + b"a" * (300 * 1024) + b'"}'
        st_big, _, _, _ = _unix_http(self.sock_path, "POST", "/api/press", headers=hdrs, body=big_body)
        self.assertIn(st_big, (400, 413))

        # Open 40 silent connections + 1 hanging header
        idle_socks: list[socket.socket] = []
        try:
            for _ in range(40):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(2.0)
                try:
                    s.connect(str(self.sock_path))
                    idle_socks.append(s)
                except OSError:
                    s.close()
            hang = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            hang.settimeout(2.0)
            try:
                hang.connect(str(self.sock_path))
                hang.sendall(b"GET /api/session HTTP/1.1\r\nX-Hang: ")
                idle_socks.append(hang)
            except OSError:
                hang.close()

            # A real press beside them still completes inside 300 ms
            press = json.dumps(
                {
                    "press": "load_beside_idle",
                    "action": "child_absent",
                    "input": {"child": "c01", "date": "2027-02-08"},
                    "saw": {"gen": 1, "day": 0},
                    "was": "none",
                    "proposal": None,
                    "line": True,
                    "pressed_at": "2027-02-08T12:00:00+09:00",
                    "clock_off": 0,
                }
            ).encode()
            t0 = time.perf_counter()
            st_p, resp_hdrs, _, raw_p = _unix_http(self.sock_path, "POST", "/api/press", headers=hdrs, body=press, timeout=2.0)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(st_p, 200, raw_p)
            self.assertEqual(resp_hdrs.get("cache-control"), "no-store")
            self.assertLessEqual(elapsed_ms, 300.0, f"press took {elapsed_ms:.1f} ms")
        finally:
            for s in idle_socks:
                s.close()

    def test_09_twelve_held_changes_and_a_press(self) -> None:
        tok, _ = self._register_and_approve("head@example.test", "phone")
        hdrs = [("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")]
        results: list[tuple[int, dict[str, Any]]] = []
        lock = threading.Lock()

        def _hold() -> None:
            st, _, _, raw = _unix_http(self.sock_path, "GET", "/api/changes?date=2027-02-08&gen=1&after=0", headers=hdrs, timeout=12.0)
            with lock:
                results.append((st, json.loads(raw)))

        threads = [threading.Thread(target=_hold, daemon=True) for _ in range(12)]
        for t in threads:
            t.start()
        time.sleep(0.15)

        press = json.dumps(
            {
                "press": "wake_12",
                "action": "child_absent",
                "input": {"child": "c01", "date": "2027-02-08"},
                "saw": {"gen": 1, "day": 0},
                "was": "none",
                "proposal": None,
                "line": True,
                "pressed_at": "2027-02-08T12:00:00+09:00",
                "clock_off": 0,
            }
        ).encode()
        t0 = time.perf_counter()
        st_p, _, _, raw_p = _unix_http(
            self.sock_path,
            "POST",
            "/api/press",
            headers=[*hdrs, ("Origin", ORIGIN), ("Content-Type", "application/json")],
            body=press,
            timeout=5.0,
        )
        press_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(st_p, 200, raw_p)
        self.assertLessEqual(press_ms, 300.0, f"press took {press_ms:.1f} ms")

        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(len(results), 12)
        for st, data in results:
            self.assertEqual(st, 200)
            self.assertTrue(data["changed"])

    def test_10_restart_keeps_devices_signed_in_and_log_clean(self) -> None:
        tok, dev_num = self._register_and_approve("head@example.test", "phone")
        hdrs = [("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")]
        st1, _, _, _ = _unix_http(self.sock_path, "GET", "/api/day/2027-02-08", headers=hdrs)
        self.assertEqual(st1, 200)

        # Restart server on same socket
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.server = create_app_server(
            socket_path=self.sock_path,
            static_dir=self.static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            log_path=self.log_path,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=1.0,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

        st2, _, _, raw2 = _unix_http(self.sock_path, "GET", "/api/session", headers=hdrs)
        self.assertEqual(st2, 200, raw2)

        # Verify access_record recorded the reads
        with db.connect(self.admin_dsn) as conn:
            ar_cnt = conn.one("SELECT count(*) FROM app.access_record WHERE device_num = $1", [dev_num])[0]
        self.assertGreaterEqual(ar_cnt, 2)

        # Verify log has no names, phones, places, queries, headers, or cookies
        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertNotIn("head@example.test", log_text)
        self.assertNotIn(tok, log_text)
        self.assertNotIn("2027-02-08", log_text)
        for c in self.academy["children"]:
            self.assertNotIn(c["label"], log_text)
        for g in self.academy["guardians"]:
            if g.get("label"):
                self.assertNotIn(g["label"], log_text)
            if g.get("phone"):
                self.assertNotIn(g["phone"], log_text)
        for pl in self.academy["places"]:
            self.assertNotIn(pl["label"], log_text)

    def test_11_h44_health_fingerprint_and_denied_html(self) -> None:
        static_d = self.tmp_dir / "pub_h44"
        static_d.mkdir(mode=0o700, exist_ok=True)
        (static_d / "index.html").write_text("<html><body>hello</body></html>\n", encoding="utf-8")
        denied_bytes = b"<!doctype html><html><body>no entry</body></html>\n"
        (static_d / "denied.html").write_bytes(denied_bytes)

        # Compute expected fingerprint independently using same manifest rules as app-install.
        files: dict[str, dict[str, Any]] = {}
        for fp in sorted(static_d.iterdir()):
            data = fp.read_bytes()
            files[fp.name] = {"sha256": hashlib.sha256(data).hexdigest(), "size": len(data)}
        expected_fp = hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()

        sock_d = Path(tempfile.mkdtemp(prefix="sh-", dir="/tmp"))
        sock_p = sock_d / "h.sock"
        srv = create_app_server(
            socket_path=sock_p,
            static_dir=static_d,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            log_path=self.tmp_dir / "log-h44.log",
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=2.0,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            # Without login, GET / with Accept: text/html returns 403 and exact denied.html bytes.
            st, _, _, body = _unix_http(sock_p, "GET", "/", headers=[("Accept", "text/html")])
            self.assertEqual(st, 403)
            self.assertEqual(body, denied_bytes)

            # /api/health reveals ONLY {"page": "<sha256>"}, identical without/unknown/known login.
            bodies: set[bytes] = set()
            for hdrs in (
                [],
                [("Tailscale-User-Login", "nobody@example.test")],
                [("Tailscale-User-Login", "head@example.test")],
            ):
                hst, _, _, hbody = _unix_http(sock_p, "GET", "/api/health", headers=hdrs)
                self.assertEqual(hst, 200)
                parsed = json.loads(hbody)
                self.assertEqual(parsed, {"page": expected_fp})
                bodies.add(hbody)
            self.assertEqual(len(bodies), 1)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=5)
            shutil.rmtree(sock_d, ignore_errors=True)

    def test_12_h49_changes_lost_conn_returns_503_and_drops_conn(self) -> None:
        from unittest import mock
        from studio import db
        from studio.service import OutcomeUnknown, StoreService

        svc = StoreService(self.svc_dsn, long_poll_timeout=0.1, device_cookies=test_device_cookies(self.admin_dsn))
        try:
            real_conn = svc._get_conn()

            def flaky_one(sql: str, params: Any = None) -> Any:
                if "'changes'" in sql:
                    return ({"gen": 1, "version": 1},)
                raise db.PGError("08006", "connection lost")

            with mock.patch.object(real_conn, "one", side_effect=flaky_one):
                with self.assertRaises(OutcomeUnknown):
                    svc.request(
                        "dev_head",
                        "GET",
                        "/api/changes?gen=0&date=2027-01-11&after=0",
                        None,
                        role="head",
                        contract="2",
                    )
            self.assertIsNone(svc._conn)
        finally:
            svc.close()

    def test_h56_refuses_non_socket_at_socket_path(self) -> None:
        from studio.web import AppServer

        d = Path(tempfile.mkdtemp(prefix="swh56-", dir="/tmp"))
        try:
            reg = d / "not_a_sock"
            reg.write_text("keep-me", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                AppServer(
                    socket_path=reg,
                    static_dir=self.static_dir,
                    origin=ORIGIN,
                    dsn=self.svc_dsn,
                    must_not_undo_path=self.mnu_path,
                )
            self.assertTrue(reg.exists())
            self.assertEqual(reg.read_text(encoding="utf-8"), "keep-me")

            sym = d / "dangling_sock"
            sym.symlink_to(d / "missing_target")
            with self.assertRaises(RuntimeError):
                AppServer(
                    socket_path=sym,
                    static_dir=self.static_dir,
                    origin=ORIGIN,
                    dsn=self.svc_dsn,
                    must_not_undo_path=self.mnu_path,
                )
            self.assertTrue(sym.is_symlink())
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_r5_address_on_detects_nested_funnel_and_empty_status(self) -> None:
        from unittest import mock
        import subprocess
        from studio.app_host import host_address_on

        d = Path(tempfile.mkdtemp(prefix="swfun-", dir="/tmp"))
        try:
            ts_sock = d / "tailscaled.sock"
            ts_sock.write_text("", encoding="utf-8")

            def _make_run(status_stdout: str):
                def _fake_run(cmd: list[str], **_kw: Any) -> Any:
                    if "status" in cmd and "serve" not in cmd:
                        return subprocess.CompletedProcess(cmd, 0, '{"BackendState":"Running"}', "")
                    if "serve" in cmd and "status" in cmd:
                        return subprocess.CompletedProcess(cmd, 0, status_stdout, "")
                    return subprocess.CompletedProcess(cmd, 0, "", "")
                return _fake_run

            # Nested Foreground AllowFunnel must be rejected (403 funnel_detected).
            nested = '{"Foreground":{"sess1":{"AllowFunnel":{"host:443":true}}}}'
            with mock.patch("studio.app_host.subprocess.run", side_effect=_make_run(nested)):
                st, body = host_address_on(tailscale_socket=ts_sock, app_socket=d / "app.sock")
            self.assertEqual(st, 403, body)
            self.assertTrue(body.get("funnel"))

            # Empty serve status output must be rejected (500 tailscale_status_invalid_json).
            with mock.patch("studio.app_host.subprocess.run", side_effect=_make_run("   \n")):
                st2, body2 = host_address_on(tailscale_socket=ts_sock, app_socket=d / "app.sock")
            self.assertEqual(st2, 500, body2)
            self.assertEqual(body2.get("code"), "tailscale_status_invalid_json")

            # Clean serve status with funnel off passes.
            clean = '{"AllowFunnel":{"host:443":false},"Foreground":{"sess1":{"AllowFunnel":{"host:443":false}}}}'
            with mock.patch("studio.app_host.subprocess.run", side_effect=_make_run(clean)):
                st3, body3 = host_address_on(tailscale_socket=ts_sock, app_socket=d / "app.sock")
            self.assertEqual(st3, 200, body3)
            self.assertFalse(body3.get("funnel"))
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_impossible_dates_and_host_press_control_chars(self) -> None:
        from studio.app_host import host_press

        tok, _ = self._register_and_approve("head@example.test", "phone")
        hdrs = [("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")]

        for path in ("/api/day/2027-02-31", "/api/changes?date=2027-02-31&gen=1&after=0"):
            with self.subTest(path=path):
                st, _, _, raw = _unix_http(self.sock_path, "GET", path, headers=hdrs)
                self.assertEqual(st, 400, raw)
                self.assertEqual(json.loads(raw).get("code"), "invalid_input")

        bad_press = json.dumps(
            {
                "press": "bad_date_p1",
                "action": "child_absent",
                "input": {"child": "c01", "date": "2027-02-31"},
                "saw": {"gen": 1, "day": 0},
                "was": "none",
                "proposal": None,
                "line": True,
                "pressed_at": "2027-02-08T12:00:00+09:00",
                "clock_off": 0,
            }
        ).encode("utf-8")
        st_p, _, _, raw_p = _unix_http(
            self.sock_path,
            "POST",
            "/api/press",
            headers=[*hdrs, ("Origin", ORIGIN), ("Content-Type", "application/json")],
            body=bad_press,
        )
        self.assertEqual(st_p, 400, raw_p)
        self.assertEqual(json.loads(raw_p).get("code"), "invalid_input")

        log_text = self.log_path.read_text(encoding="utf-8")
        self.assertNotIn("ERROR", log_text)
        self.assertNotIn("2027-02-31", log_text)

        st_hp_date, body_hp_date = host_press(
            self.admin_dsn,
            "enrolment_set",
            {
                "enrolment": "e_bad_dt",
                "child": "c01",
                "subject": "music",
                "times_per_week": 1,
                "weekdays": ["mon"],
                "from": "2027-02-31",
                "preview": False,
            },
            press_id="hp_bad_dt",
        )
        self.assertEqual((st_hp_date, body_hp_date.get("code")), (400, "invalid_input"))

        st_hp_ctl, body_hp_ctl = host_press(
            self.admin_dsn,
            "period_open",
            {
                "period": "p_bad_ctl",
                "title": "bad\x00title",
                "from": "2027-06-01",
                "to": "2027-06-30",
                "copy_runs_from": "term-2027-1",
            },
            press_id="hp_bad_ctl",
        )
        self.assertEqual((st_hp_ctl, body_hp_ctl.get("code")), (400, "invalid_input"))


if __name__ == "__main__":
    unittest.main()
