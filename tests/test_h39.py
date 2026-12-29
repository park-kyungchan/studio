"""H39 regression tests: child_tell, child_new existing, long-poll wakeup, X-Contract, denied.html, first_load.

Writes failing tests first for all six items across StoreService (real PostgreSQL 17),
AppServer (Unix-socket HTTP door), FakeService, and studio.first_load.
Every child, person, phone (010-0000-NNNN), place, and time is invented.
"""

from __future__ import annotations

import copy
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
from studio.app_host import host_device_approve, host_list_begin, host_login_add
from studio.contract.check import load_schema
from studio.fake.service import Service as FakeService
from studio.first_load import check_data
from studio.rules import format_ts, parse_ts, to_kst_date
from studio.service import StoreService
from studio.web import create_app_server
from studio.rules import SHUT_ACTIONS
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
ORIGIN = "https://studio-h39.example.ts.net"


def _make_press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    pressed_at: str = "2027-02-08T12:00:00+09:00",
    line: bool = True,
    clock_off: int = 0,
    day: int = 0,
    gen: int = 1,
) -> dict[str, Any]:
    return {
        "press": pid,
        "action": action,
        "input": inp,
        "saw": {"gen": gen, "day": day},
        "was": was,
        "proposal": None,
        "line": line,
        "pressed_at": pressed_at,
        "clock_off": clock_off,
    }


def _unix_http(
    sock_path: Path,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    hdrs: list[tuple[str, str]] = [("Host", "studio-h39.example.ts.net"), ("Connection", "close")]
    if headers:
        hdrs.extend(headers)
    if body:
        hdrs.append(("Content-Length", str(len(body))))
    req = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n"
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall(req.encode("iso-8859-1") + body)
        chunks: list[bytes] = []
        while True:
            try:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
            except socket.timeout:
                break
        raw = b"".join(chunks)
    finally:
        s.close()
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    hmap: dict[str, str] = {}
    for ln in lines[1:]:
        if ":" in ln:
            k, v = ln.split(":", 1)
            hmap[k.lower()] = v.strip()
    return status, hmap, resp_body


def _cookie_token(set_cookie: str) -> str:
    return set_cookie.split(";", 1)[0].split("=", 1)[1]


class H39StoreAndFakeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.schema = load_schema()
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-h39-"))
        cls.mnu_path = cls.tmp_dir / "must_not_undo.jsonl"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def setUp(self) -> None:
        load_academy(self.admin_dsn, self.academy, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, True)
        if self.mnu_path.exists():
            self.mnu_path.unlink()
        self._set_db_clock("2027-02-08T12:00:00+09:00")
        self.svc = StoreService(
            self.svc_dsn,
            schema=self.schema,
            must_not_undo_path=self.mnu_path,
            long_poll_timeout=2.0,
            open_all_actions=True,
            device_cookies=test_device_cookies(self.admin_dsn),
        )
        self.fake = FakeService(copy.deepcopy(self.academy), "2027-02-08T12:00:00+09:00", long_poll_timeout=2.0, open_all_actions=True)

    def tearDown(self) -> None:
        self.svc.close()
        self.fake.close()

    def _set_db_clock(self, ts: str) -> None:
        with db.connect(self.admin_dsn) as conn:
            conn.execute("CREATE OR REPLACE FUNCTION app._db_now() RETURNS timestamptz LANGUAGE sql STABLE AS $$ SELECT %s::timestamptz $$" % f"'{ts}'")

    def _both_services(self) -> list[tuple[str, Any]]:
        return [("store", self.svc), ("fake", self.fake)]

    # ---- Item 1: child_tell ----

    def test_01_child_tell_sets_clears_same_name_and_ready_entries(self) -> None:
        # In academy.json, find two children on Monday 2027-02-08 who share a label.
        # Add a second child with the same label as c01 and enrol + put on the same run.
        for label, s in self._both_services():
            with self.subTest(svc=label):
                _, d0 = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                c01 = next(c for c in d0["children"] if c["child"] == "c01")
                dup_label = c01["label"]
                r_id = c01["home"]["run"]
                st, ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_dup_cn",
                        "child_new",
                        {"child": "c_dup_t", "label": dup_label, "tell": None, "birth_year": 2019, "preschool": False},
                    ),
                    role="head",
                )
                self.assertEqual((st, ans["result"]), (200, "done"), ans)
                st, ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_dup_en",
                        "enrolment_set",
                        {
                            "enrolment": "en_dup_t",
                            "child": "c_dup_t",
                            "subject": "music",
                            "times_per_week": 1,
                            "weekdays": ["mon"],
                            "from": "2027-02-08",
                            "preview": False,
                        },
                        was=None,
                        line=False,
                    ),
                    role="head",
                )
                self.assertEqual((st, ans["result"]), (200, "done"), ans)
                st, ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_dup_rd",
                        "ride_set",
                        {
                            "children": ["c_dup_t"],
                            "way": "home",
                            "mode": "run",
                            "run": r_id,
                            "scope": "today",
                            "date": "2027-02-08",
                        },
                        was=[{"child": "c_dup_t", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
                        line=False,
                    ),
                    role="head",
                )
                self.assertEqual((st, ans["result"]), (200, "done"), ans)

                _, d_before = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                same_att = [a for a in d_before["attention"] if a["code"] == "same_name" and a["child"] in ("c01", "c_dup_t")]
                self.assertTrue(same_att, f"expected same_name attention before child_tell: {d_before['attention']}")

                # Set tell on c_dup_t via child_tell
                st, t_ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_tell_1",
                        "child_tell",
                        {"child": "c_dup_t", "tell": "2반 파랑"},
                        was=None,
                    ),
                    role="head",
                )
                self.assertEqual((st, t_ans.get("result")), (200, "done"), t_ans)
                self.assertIs(t_ans.get("undo"), False)

                # Another device reads the word on GET /api/day and same_name is gone
                _, d_after = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                c_after = next(c for c in d_after["children"] if c["child"] == "c_dup_t")
                self.assertEqual(c_after["tell"], "2반 파랑")
                same_att_after = [a for a in d_after["attention"] if a["code"] == "same_name" and a["child"] in ("c01", "c_dup_t")]
                self.assertEqual(same_att_after, [], f"same_name should clear after child_tell: {same_att_after}")

                # Undo returns undo_not_possible
                st_u, u_ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press("h39_tell_undo", "undo", {"press": "h39_tell_1"}, was=None),
                    role="head",
                )
                self.assertEqual(st_u, 200)
                self.assertEqual(u_ans.get("result"), "refused")
                self.assertEqual(u_ans.get("code"), "undo_not_possible")

                # Clearing tell back to null brings same_name back
                st_c, c_ans = s.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press("h39_tell_clear", "child_tell", {"child": "c_dup_t", "tell": None}, was="2반 파랑"),
                    role="head",
                )
                self.assertEqual((st_c, c_ans.get("result")), (200, "done"), c_ans)
                _, d_clr = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                self.assertIsNone(next(c for c in d_clr["children"] if c["child"] == "c_dup_t")["tell"])
                same_att_clr = [a for a in d_clr["attention"] if a["code"] == "same_name" and a["child"] in ("c01", "c_dup_t")]
                self.assertTrue(same_att_clr)

    def test_02_child_tell_choose_replay_roles_and_privacy(self) -> None:
        secret_a = "보라별표식"
        secret_b = "초록달표식"
        secret_c = "노랑구름표식"

        # Keeper cannot call child_tell
        for label, s in self._both_services():
            with self.subTest(svc=label):
                st_k, k_ans = s.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press("h39_tk", "child_tell", {"child": "c01", "tell": secret_a}, was=None),
                    role="keeper",
                )
                self.assertEqual((st_k, k_ans.get("result"), k_ans.get("code")), (200, "refused", "role_denied"))

                # Device 1 sets tell = secret_a
                st1, a1 = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press("h39_t1", "child_tell", {"child": "c01", "tell": secret_a}, was=None),
                    role="head",
                )
                self.assertEqual((st1, a1.get("result")), (200, "done"), a1)

                # Same press twice -> already, same first answer
                st1r, a1r = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press("h39_t1", "child_tell", {"child": "c01", "tell": secret_a}, was=None, line=False),
                    role="head",
                )
                self.assertEqual((st1r, a1r.get("result")), (200, "already"), a1r)
                self.assertEqual(a1r.get("first"), a1)

                # Device 2 sends stale was=None with tell=secret_b -> choose
                p2 = _make_press("h39_t2", "child_tell", {"child": "c01", "tell": secret_b}, was=None, line=False)
                st2, a2 = s.request("pc", "POST", "/api/press", p2, role="head")
                self.assertEqual((st2, a2.get("result")), (200, "choose"), a2)
                self.assertEqual(a2["conflicts"][0]["aspect"], "tell")
                self.assertEqual(a2["conflicts"][0]["mine"], secret_b)
                self.assertEqual(a2["conflicts"][0]["current"], secret_a)

                # Replaying the choose press returns identical first
                p2r = copy.deepcopy(p2)
                p2r["line"] = True
                st2r, a2r = s.request("pc", "POST", "/api/press", p2r, role="head")
                self.assertEqual((st2r, a2r.get("result")), (200, "already"), a2r)
                self.assertEqual(a2r.get("first"), a2)

                # Open choice shows up on GET /api/day
                _, d_ch = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                ch_item = next((ch for ch in d_ch["choices"] if ch["press"] == "h39_t2"), None)
                self.assertIsNotNone(ch_item, d_ch["choices"])
                self.assertEqual(ch_item["mine"], secret_b)
                self.assertEqual(ch_item["current"], secret_a)

                # Check DB privacy for StoreService: secrets ONLY in app.child and app.press_private
                if label == "store":
                    with db.connect(self.admin_dsn) as conn:
                        p_tables = {"child", "guardian", "place", "press_private", "short_name", "issue_text", "person"}
                        tables = [r[0] for r in conn.query("SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY tablename")]
                        for tbl in tables:
                            if tbl in p_tables:
                                continue
                            cols = [r[0] for r in conn.query("SELECT column_name FROM information_schema.columns WHERE table_schema = 'app' AND table_name = $1 ORDER BY ordinal_position", [tbl])]
                            for row in conn.query(f"SELECT {', '.join(f'quote_literal({c}::text)' for c in cols)} FROM app.{tbl}"):
                                joined = " ".join(x or "" for x in row)
                                for sec in (secret_a, secret_b):
                                    self.assertNotIn(sec, joined, f"tell word leaked into non-P table app.{tbl}")

                # choice_set pick=mine applies secret_b
                st_m, a_m = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_cs_mine",
                        "choice_set",
                        {"press": "h39_t2", "child": "c01", "aspect": "tell", "pick": "mine"},
                        was=secret_a,
                    ),
                    role="head",
                )
                self.assertEqual((st_m, a_m.get("result")), (200, "done"), a_m)
                _, d_after = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                self.assertEqual(next(c for c in d_after["children"] if c["child"] == "c01")["tell"], secret_b)
                self.assertFalse(any(ch["press"] == "h39_t2" for ch in d_after["choices"]))

                # Also verify pick=current leaves current word intact
                st3, a3 = s.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press("h39_t3", "child_tell", {"child": "c01", "tell": secret_c}, was=secret_a, line=False),
                    role="head",
                )
                self.assertEqual((st3, a3.get("result")), (200, "choose"), a3)
                st_cur, a_cur = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_cs_cur",
                        "choice_set",
                        {"press": "h39_t3", "child": "c01", "aspect": "tell", "pick": "current"},
                        was=secret_b,
                    ),
                    role="head",
                )
                self.assertEqual((st_cur, a_cur.get("result")), (200, "done"), a_cur)
                _, d_cur = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                self.assertEqual(next(c for c in d_cur["children"] if c["child"] == "c01")["tell"], secret_b)

    def test_02b_child_tell_reask_privacy_and_repeats(self) -> None:
        import contextlib
        import io

        w_newer_1 = "은하수표식칠하나"
        w_mine = "달빛산책표식둘"
        w_newer_2 = "구름다리표식셋"
        w_stale_was = "바람숲표식넷"
        w_mine_cur = "별가루표식다섯"
        w_newer_3 = "새벽안개표식여섯"
        secrets = (w_newer_1, w_mine, w_newer_2, w_stale_was, w_mine_cur, w_newer_3)

        p_tables = {
            "person_profile",
            "child",
            "guardian",
            "place",
            "press_private",
            "short_name",
            "issue_text",
        }

        for label, s in self._both_services():
            with self.subTest(svc=label):
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
                    # 1. Newer word holds on c01.
                    p1 = _make_press("h42_t1", "child_tell", {"child": "c01", "tell": w_newer_1}, was=None)
                    st1, a1 = s.request("phone", "POST", "/api/press", p1, role="head")
                    self.assertEqual((st1, a1.get("result")), (200, "done"), a1)

                    # 2. child_tell against the newer word -> choose (mine=w_mine, current=w_newer_1).
                    p2 = _make_press("h42_t2", "child_tell", {"child": "c01", "tell": w_mine}, was=None, line=False)
                    st2, a2 = s.request("pc", "POST", "/api/press", p2, role="head")
                    self.assertEqual((st2, a2.get("result")), (200, "choose"), a2)
                    self.assertEqual(a2["conflicts"][0]["mine"], w_mine)
                    self.assertEqual(a2["conflicts"][0]["current"], w_newer_1)

                    # Repeat p2 with flipped line -> already with identical first.
                    p2r = copy.deepcopy(p2)
                    p2r["line"] = True
                    st2r, a2r = s.request("pc", "POST", "/api/press", p2r, role="head")
                    self.assertEqual((st2r, a2r.get("result")), (200, "already"), a2r)
                    self.assertEqual(a2r.get("first"), a2)

                    # 3. Another press changes c01.tell to w_newer_2.
                    p3 = _make_press("h42_t3", "child_tell", {"child": "c01", "tell": w_newer_2}, was=w_newer_1)
                    st3, a3 = s.request("phone", "POST", "/api/press", p3, role="head")
                    self.assertEqual((st3, a3.get("result")), (200, "done"), a3)

                    # GET /api/day shows live current w_newer_2 while keeping mine w_mine.
                    _, d_mid = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                    open_mid = [ch for ch in d_mid["choices"] if ch["aspect"] == "tell"]
                    self.assertEqual(len(open_mid), 1, open_mid)
                    self.assertEqual(open_mid[0]["press"], "h42_t2")
                    self.assertEqual(open_mid[0]["mine"], w_mine)
                    self.assertEqual(open_mid[0]["current"], w_newer_2)

                    # 4. choice_set with outdated unique word w_stale_was -> asked again with current w_newer_2!
                    p_reask = _make_press(
                        "h42_cs_reask",
                        "choice_set",
                        {"press": "h42_t2", "child": "c01", "aspect": "tell", "pick": "mine"},
                        was=w_stale_was,
                        line=False,
                    )
                    st_ra, a_ra = s.request("pc", "POST", "/api/press", p_reask, role="head")
                    self.assertEqual((st_ra, a_ra.get("result")), (200, "choose"), a_ra)
                    self.assertEqual(a_ra["conflicts"][0]["aspect"], "tell")
                    self.assertEqual(a_ra["conflicts"][0]["mine"], w_mine)
                    self.assertEqual(a_ra["conflicts"][0]["current"], w_newer_2)

                    # Repeat the re-asking choice_set with flipped line -> already, identical first.
                    p_reask_r = copy.deepcopy(p_reask)
                    p_reask_r["line"] = True
                    st_rar, a_rar = s.request("pc", "POST", "/api/press", p_reask_r, role="head")
                    self.assertEqual((st_rar, a_rar.get("result")), (200, "already"), a_rar)
                    self.assertEqual(a_rar.get("first"), a_ra)

                    # Repeat the re-asking choice_set with a different was -> conflict.
                    p_reask_diff = copy.deepcopy(p_reask)
                    p_reask_diff["was"] = w_newer_1
                    st_rad, a_rad = s.request("pc", "POST", "/api/press", p_reask_diff, role="head")
                    self.assertEqual((st_rad, a_rad.get("result"), a_rad.get("code")), (200, "refused", "press_conflict"), a_rad)

                    # Old choice is closed; only the re-asked choice is open on GET /api/day.
                    _, d_ra = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                    open_ra = [ch for ch in d_ra["choices"] if ch["aspect"] == "tell"]
                    self.assertEqual(len(open_ra), 1, open_ra)
                    self.assertEqual(open_ra[0]["press"], "h42_cs_reask")
                    self.assertEqual(open_ra[0]["mine"], w_mine)
                    self.assertEqual(open_ra[0]["current"], w_newer_2)

                    # 5. Answer the re-asked choice (pick=mine, was=w_newer_2) -> carries out first press (w_mine).
                    p_ans = _make_press(
                        "h42_cs_ans",
                        "choice_set",
                        {"press": "h42_cs_reask", "child": "c01", "aspect": "tell", "pick": "mine"},
                        was=w_newer_2,
                        line=False,
                    )
                    st_ans, a_ans = s.request("phone", "POST", "/api/press", p_ans, role="head")
                    self.assertEqual((st_ans, a_ans.get("result")), (200, "done"), a_ans)
                    self.assertEqual(a_ans.get("undo"), False)

                    # Repeat the answer with flipped line -> already, identical first.
                    p_ans_r = copy.deepcopy(p_ans)
                    p_ans_r["line"] = True
                    st_ansr, a_ansr = s.request("phone", "POST", "/api/press", p_ans_r, role="head")
                    self.assertEqual((st_ansr, a_ansr.get("result")), (200, "already"), a_ansr)
                    self.assertEqual(a_ansr.get("first"), a_ans)

                    # Repeat the answer with a different was -> conflict (proves _check_press_existing reads was_private).
                    p_ans_diff = copy.deepcopy(p_ans)
                    p_ans_diff["was"] = w_stale_was
                    st_ansd, a_ansd = s.request("phone", "POST", "/api/press", p_ans_diff, role="head")
                    self.assertEqual((st_ansd, a_ansd.get("result"), a_ansd.get("code")), (200, "refused", "press_conflict"), a_ansd)

                    _, d_done = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                    self.assertEqual(next(c for c in d_done["children"] if c["child"] == "c01")["tell"], w_mine)
                    self.assertEqual([ch for ch in d_done["choices"] if ch["aspect"] == "tell"], [])

                    # 6. Also verify re-ask answered with pick=current and aspect=null keeps was private.
                    p4 = _make_press("h42_t4", "child_tell", {"child": "c01", "tell": w_mine_cur}, was=w_newer_1, line=False)
                    st4, a4 = s.request("pc", "POST", "/api/press", p4, role="head")
                    self.assertEqual((st4, a4.get("result")), (200, "choose"), a4)

                    p5 = _make_press("h42_t5", "child_tell", {"child": "c01", "tell": w_newer_3}, was=w_mine)
                    st5, a5 = s.request("phone", "POST", "/api/press", p5, role="head")
                    self.assertEqual((st5, a5.get("result")), (200, "done"), a5)

                    p_ra2 = _make_press(
                        "h42_cs_ra2",
                        "choice_set",
                        {"press": "h42_t4", "child": "c01", "aspect": None, "pick": "current"},
                        was=w_stale_was,
                    )
                    st_ra2, a_ra2 = s.request("phone", "POST", "/api/press", p_ra2, role="head")
                    self.assertEqual((st_ra2, a_ra2.get("result")), (200, "choose"), a_ra2)
                    self.assertEqual(a_ra2["conflicts"][0]["mine"], w_mine_cur)
                    self.assertEqual(a_ra2["conflicts"][0]["current"], w_newer_3)

                    p_cur2 = _make_press(
                        "h42_cs_cur2",
                        "choice_set",
                        {"press": "h42_cs_ra2", "child": "c01", "aspect": "tell", "pick": "current"},
                        was=w_newer_3,
                    )
                    st_c2, a_c2 = s.request("phone", "POST", "/api/press", p_cur2, role="head")
                    self.assertEqual((st_c2, a_c2.get("result")), (200, "done"), a_c2)
                    _, d_c2 = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                    self.assertEqual(next(c for c in d_c2["children"] if c["child"] == "c01")["tell"], w_newer_3)

                # Captured service output must never contain any tell word.
                combined_out = out_buf.getvalue() + "\n" + err_buf.getvalue()
                for sec in secrets:
                    self.assertNotIn(sec, combined_out, f"tell word leaked to {label} stdout/stderr")

                if label == "store":
                    with db.connect(self.admin_dsn) as conn:
                        # Explicitly verify press.was_val, press.answer, open_choice have NO secret words.
                        tables = [
                            r[0]
                            for r in conn.query(
                                "SELECT tablename FROM pg_tables WHERE schemaname = 'app' ORDER BY tablename"
                            )
                        ]
                        for tbl in tables:
                            if tbl in p_tables:
                                continue
                            cols = [
                                r[0]
                                for r in conn.query(
                                    "SELECT column_name FROM information_schema.columns "
                                    "WHERE table_schema = 'app' AND table_name = $1 ORDER BY ordinal_position",
                                    [tbl],
                                )
                            ]
                            if not cols:
                                continue
                            expr = ", ".join(f"COALESCE({c}::text, '')" for c in cols)
                            for row in conn.query(f"SELECT {expr} FROM app.{tbl}"):
                                joined = " ".join(row)
                                for sec in secrets:
                                    self.assertNotIn(sec, joined, f"tell word leaked into non-P table app.{tbl}")
                        # Verify press_private actually kept the was_private words for repeats.
                        ra_was = conn.one(
                            "SELECT payload->'was_private' FROM app.press_private WHERE press_id = 'h42_cs_reask'"
                        )
                        self.assertEqual(ra_was[0], w_stale_was)
                        # Verify app.press_private has answer_private conflicts on re-asked choice_set.
                        ra_cur = conn.one(
                            "SELECT payload #> '{answer_private,conflicts,0,current}' FROM app.press_private WHERE press_id = 'h42_cs_reask'"
                        )
                        self.assertEqual(ra_cur[0], w_newer_2)

    def test_03_child_tell_does_not_mark_handed_list_stale(self) -> None:
        for label, s in self._both_services():
            with self.subTest(svc=label):
                _, d0 = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                c01 = next(c for c in d0["children"] if c["child"] == "c01")
                rid = c01["home"]["run"]
                r_obj = next(r for r in d0["runs"] if r["run"] == rid)
                entries = [
                    {
                        "child": e["child"],
                        "run": rid,
                        "stop": e["stop"]["id"] if e.get("stop") else None,
                        "receive": {"kind": "call", "who": e["receive"]["who"]["id"]}
                        if e["receive"]["kind"] == "call"
                        else {"kind": e["receive"]["kind"]},
                    }
                    for e in r_obj["entries"]
                ]
                st_h, h_ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_lh_1",
                        "list_handed",
                        {
                            "issue": "is_h39_1",
                            "date": "2027-02-08",
                            "runs": [{"run": rid, "van": r_obj["van"], "leaves": r_obj["leaves"]}],
                            "entries": entries,
                            "text": "Line 1\nLine 2\nLine 3",
                        },
                    ),
                    role="head",
                )
                self.assertEqual((st_h, h_ans.get("result")), (200, "done"), h_ans)

                _, d_mid = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                r_mid = next(r for r in d_mid["runs"] if r["run"] == rid)

                st_t, t_ans = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press("h39_lh_tell", "child_tell", {"child": "c01", "tell": "별반"}, was=c01["tell"]),
                    role="head",
                )
                self.assertEqual((st_t, t_ans.get("result")), (200, "done"), t_ans)

                _, d1 = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                r1 = next(r for r in d1["runs"] if r["run"] == rid)
                self.assertEqual(r1["told"]["state"], "handed_over", r1)
                self.assertNotIn("confirm_pasted", r1["needs"], r1)
                self.assertEqual(r1["needs"], r_mid["needs"], f"handed list needs changed on child_tell: {r_mid} vs {r1}")

    def test_04_child_tell_not_found_and_child_new_existing_refused(self) -> None:
        for label, s in self._both_services():
            with self.subTest(svc=label):
                # child_tell on nonexistent child -> refused not_found
                st_nf, nf = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press("h39_t_nf", "child_tell", {"child": "c_no_such", "tell": "가"}, was=None),
                    role="head",
                )
                self.assertEqual((st_nf, nf.get("result"), nf.get("code")), (200, "refused", "not_found"), nf)

                # Item 2: child_new for existing child ID
                _, d0 = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                c01_before = next(c for c in d0["children"] if c["child"] == "c01")

                # Different press with existing ID -> refused child_exists, nothing changes
                st_ex, ex = s.request(
                    "phone",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_cn_exists",
                        "child_new",
                        {"child": "c01", "label": "다른이름", "tell": "다른말", "birth_year": 2022, "preschool": True},
                    ),
                    role="head",
                )
                self.assertEqual((st_ex, ex.get("result"), ex.get("code")), (200, "refused", "child_exists"), ex)

                _, d1 = s.request("phone", "GET", "/api/day/2027-02-08", None, role="head")
                c01_after = next(c for c in d1["children"] if c["child"] == "c01")
                self.assertEqual(c01_after["label"], c01_before["label"])
                self.assertEqual(c01_after["tell"], c01_before["tell"])

                # Same press twice on child_new -> already with same first answer
                cn_body = _make_press(
                    "h39_cn_fresh",
                    "child_new",
                    {"child": "c_fresh_1", "label": "새아이", "tell": None, "birth_year": 2020, "preschool": False},
                )
                st_f1, f1 = s.request("phone", "POST", "/api/press", cn_body, role="head")
                self.assertEqual((st_f1, f1.get("result")), (200, "done"), f1)
                st_f2, f2 = s.request("phone", "POST", "/api/press", cn_body, role="head")
                self.assertEqual((st_f2, f2.get("result")), (200, "already"), f2)
                self.assertEqual(f2.get("first"), f1)

    # ---- Item 3: long poll wakeup for master-data actions + saw.day not stale ----

    def test_05_long_poll_wakes_on_all_six_and_saw_day_not_stale(self) -> None:
        actions: list[tuple[str, str, dict[str, Any], Any]] = [
            ("child_new", "h39_lp_cn", {"child": "c_lp_1", "label": "별별", "tell": None, "birth_year": 2020, "preschool": False}, None),
            ("child_tell", "h39_lp_ct", {"child": "c_lp_1", "tell": "1반"}, None),
            ("person_new", "h39_lp_pn", {"person": "p_lp_1", "label": "새보호자", "phone": "010-0000-0991", "child": "c_lp_1", "relation": "mother", "is_contact": True, "may_call": True}, None),
            ("person_set", "h39_lp_ps", {"person": "p_lp_1", "label": "수정보호자", "phone": "010-0000-0992", "child": "c_lp_1", "relation": "mother", "is_contact": True, "may_call": True}, {"label": "새보호자", "phone": "010-0000-0991", "relation": "mother", "is_contact": True, "may_call": True}),
            ("place_new", "h39_lp_pl", {"place": "pl_lp_1", "label": "새정류장"}, None),
            ("short_name_set", "h39_lp_sn", {"short_name": "sn_lp_1", "word": "별별이", "child": "c_lp_1"}, None),
        ]
        for label, s in self._both_services():
            with self.subTest(svc=label):
                _, day_start = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                old_ver = day_start["version"]
                for act, pid, inp, was in actions:
                    _, d_cur = s.request("pc", "GET", "/api/day/2027-02-08", None, role="head")
                    ver_before = d_cur["version"]
                    gen_before = d_cur["gen"]
                    box: dict[str, Any] = {}

                    def _wait(v=ver_before, g=gen_before, svc_ref=s) -> None:
                        t0 = time.monotonic()
                        box["res"] = (
                            *svc_ref.request("pc", "GET", f"/api/changes?date=2027-02-08&gen={g}&after={v}", None, role="head"),
                            time.monotonic() - t0,
                        )

                    th = threading.Thread(target=_wait, daemon=True)
                    th.start()
                    time.sleep(0.1)
                    st_p, p_ans = s.request("phone", "POST", "/api/press", _make_press(pid, act, inp, was=was, day=ver_before), role="head")
                    self.assertEqual((st_p, p_ans.get("result")), (200, "done"), f"{label} {act}: {p_ans}")
                    th.join(timeout=3.0)
                    self.assertIn("res", box, f"{label} {act}: long poll did not return")
                    st_c, ch_ans, elapsed = box["res"]
                    self.assertEqual(st_c, 200)
                    self.assertTrue(ch_ans["changed"], f"{label} {act}: long poll returned changed=False")
                    self.assertGreater(ch_ans["version"], ver_before, f"{label} {act}: version did not advance")
                    self.assertLess(elapsed, 1.5, f"{label} {act}: long poll waited {elapsed:.2f}s")

                # A press on a ride prepared with old_ver (before child_new etc.) must still be done!
                c02 = next(c for c in day_start["children"] if c["child"] == "c02")
                was_c02 = {
                    "child": "c02",
                    "mode": c02["home"]["mode"],
                    "run": c02["home"]["run"],
                    "stop": c02["stop"]["id"] if c02.get("stop") else None,
                    "receive": {"kind": "call", "who": c02["receive"]["who"]["id"]}
                    if c02["receive"]["kind"] == "call"
                    else {"kind": c02["receive"]["kind"]},
                }
                st_r, r_ans = s.request(
                    "pc",
                    "POST",
                    "/api/press",
                    _make_press(
                        "h39_old_saw_ride",
                        "ride_set",
                        {
                            "children": ["c02"],
                            "way": "home",
                            "mode": "self",
                            "run": None,
                            "scope": "today",
                            "date": "2027-02-08",
                        },
                        was=[was_c02],
                        day=old_ver,
                    ),
                    role="head",
                )
                self.assertEqual((st_r, r_ans.get("result")), (200, "done"), f"{label} old saw ride: {r_ans}")


class H39WebDoorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        cls.tmp_dir = Path(tempfile.mkdtemp(prefix="studio-h39-web-"))
        cls.static_with_denied = cls.tmp_dir / "static_denied"
        cls.static_with_denied.mkdir()
        (cls.static_with_denied / "index.html").write_text("<html><body>hello</body></html>\n", encoding="utf-8")
        (cls.static_with_denied / "other.txt").write_text("secret-not-for-strangers\n", encoding="utf-8")
        cls.denied_bytes = b"<p>access-refused-invented-line</p>\n"
        (cls.static_with_denied / "denied.html").write_bytes(cls.denied_bytes)

        cls.static_no_denied = cls.tmp_dir / "static_plain"
        cls.static_no_denied.mkdir()
        (cls.static_no_denied / "index.html").write_text("<html><body>hello</body></html>\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()
        shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _start_server(self, static_dir: Path, name: str) -> tuple[Any, threading.Thread, Path, Path]:
        load_academy(self.admin_dsn, self.academy, clear=True)
        mnu = self.tmp_dir / f"{name}.jsonl"
        if mnu.exists():
            mnu.unlink()
        sock = self.tmp_dir / f"{name}.sock"
        log = self.tmp_dir / f"{name}.log"
        host_list_begin(mnu)
        host_login_add(self.admin_dsn, "head@example.test", "u01", "head")
        srv = create_app_server(
            socket_path=sock,
            static_dir=static_dir,
            origin=ORIGIN,
            dsn=self.svc_dsn,
            log_path=log,
            must_not_undo_path=mnu,
            long_poll_timeout=2.0,
        )
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        return srv, t, sock, mnu

    def _register_and_approve(self, sock: Path, mnu: Path, login: str, kind: str) -> str:
        st, hdrs, raw = _unix_http(
            sock,
            "POST",
            "/api/devices/register",
            headers=[
                ("Tailscale-User-Login", login),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ],
            body=json.dumps({"kind": kind}).encode("utf-8"),
        )
        self.assertEqual(st, 200, raw)
        dev = json.loads(raw)["device"]
        host_device_approve(self.admin_dsn, dev, must_not_undo_path=mnu)
        return _cookie_token(hdrs["set-cookie"])

    # ---- Item 4: X-Contract on every /api/ path ----

    def test_01_x_contract_header_enforced_on_all_api_paths(self) -> None:
        srv, t, sock, mnu = self._start_server(self.static_no_denied, "xcontract")
        try:
            tok = self._register_and_approve(sock, mnu, "head@example.test", "phone")
            auth_h = [("Tailscale-User-Login", "head@example.test"), ("Cookie", f"studio_dev={tok}")]

            # GET /api/session with X-Contract: 1 -> 400 version_mismatch
            st, _, raw = _unix_http(sock, "GET", "/api/session", headers=[*auth_h, ("X-Contract", "1")])
            self.assertEqual(st, 400, raw)
            self.assertEqual(json.loads(raw), {"contract": 2, "code": "version_mismatch"})

            # Other /api/ paths with X-Contract: 1 -> 400 version_mismatch
            for method, path, body in [
                ("GET", "/api/day/2027-02-08", b""),
                ("GET", "/api/periods", b""),
                ("POST", "/api/press", b"{}"),
            ]:
                hdrs = [*auth_h, ("X-Contract", "1")]
                if method == "POST":
                    hdrs.extend([("Origin", ORIGIN), ("Content-Type", "application/json")])
                st_p, _, raw_p = _unix_http(sock, method, path, headers=hdrs, body=body)
                self.assertEqual(st_p, 400, f"{method} {path}: {st_p} {raw_p}")
                self.assertEqual(json.loads(raw_p)["code"], "version_mismatch")

            # GET /api/session without X-Contract -> 200
            st_no, _, raw_no = _unix_http(sock, "GET", "/api/session", headers=auth_h)
            self.assertEqual(st_no, 200, raw_no)

            # GET /api/session with X-Contract: 2 -> 200
            st_ok, _, raw_ok = _unix_http(sock, "GET", "/api/session", headers=[*auth_h, ("X-Contract", "2")])
            self.assertEqual(st_ok, 200, raw_ok)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3.0)

    # ---- Item 5: denied.html door for browser ----

    def test_02_denied_html_served_when_present_and_json_otherwise(self) -> None:
        srv, t, sock, _ = self._start_server(self.static_with_denied, "denied_yes")
        try:
            # Unknown login, GET /, Accept contains text/html -> 403 + denied.html bytes
            st, hdrs, body = _unix_http(
                sock,
                "GET",
                "/",
                headers=[("Tailscale-User-Login", "stranger@example.test"), ("Accept", "text/html,application/xhtml+xml")],
            )
            self.assertEqual(st, 403)
            self.assertEqual(body, self.denied_bytes)
            self.assertEqual(hdrs.get("content-type"), "text/html; charset=utf-8")
            self.assertEqual(hdrs.get("cache-control"), "no-store")

            # Missing Tailscale-User-Login, GET /index.html, Accept contains text/html -> 403 + denied.html
            st2, hdrs2, body2 = _unix_http(
                sock,
                "GET",
                "/index.html",
                headers=[("Accept", "text/html")],
            )
            self.assertEqual(st2, 403)
            self.assertEqual(body2, self.denied_bytes)
            self.assertEqual(hdrs2.get("content-type"), "text/html; charset=utf-8")
            self.assertEqual(hdrs2.get("cache-control"), "no-store")

            # Unknown login, /api/session with Accept: text/html -> 403 JSON
            st3, hdrs3, body3 = _unix_http(
                sock,
                "GET",
                "/api/session",
                headers=[("Tailscale-User-Login", "stranger@example.test"), ("Accept", "text/html")],
            )
            self.assertEqual(st3, 403)
            self.assertIn("application/json", hdrs3.get("content-type", ""))
            self.assertEqual(json.loads(body3), {"code": "denied"})

            # Unknown login, GET / with Accept: application/json -> 403 JSON
            st4, _, body4 = _unix_http(
                sock,
                "GET",
                "/",
                headers=[("Tailscale-User-Login", "stranger@example.test"), ("Accept", "application/json")],
            )
            self.assertEqual(st4, 403)
            self.assertEqual(json.loads(body4), {"code": "denied"})

            # No other file is given to an unknown login
            st5, _, body5 = _unix_http(
                sock,
                "GET",
                "/other.txt",
                headers=[("Tailscale-User-Login", "stranger@example.test"), ("Accept", "*/*")],
            )
            self.assertEqual(st5, 403)
            self.assertNotIn(b"secret-not-for-strangers", body5)
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=3.0)

        # Without denied.html -> JSON 403 even with Accept: text/html
        srv2, t2, sock2, _ = self._start_server(self.static_no_denied, "denied_no")
        try:
            st, hdrs, body = _unix_http(
                sock2,
                "GET",
                "/",
                headers=[("Tailscale-User-Login", "stranger@example.test"), ("Accept", "text/html")],
            )
            self.assertEqual(st, 403)
            self.assertIn("application/json", hdrs.get("content-type", ""))
            self.assertEqual(json.loads(body), {"code": "denied"})
        finally:
            srv2.shutdown()
            srv2.server_close()
            t2.join(timeout=3.0)


class H39FirstLoadTests(unittest.TestCase):
    # ---- Item 6: ride_without_receiver counts only way=home and mode=run ----

    def test_01_ride_without_receiver_only_home_run(self) -> None:
        academy = json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))
        # Filter to only c45's existing not_known rides? Easier: count from academy and test mutations.
        # In academy.json, c45 has 3 (in, run) and 3 (home, run) with receive=not_known.
        report = check_data(academy)
        self.assertEqual(report["counts"]["rides_without_receiver"], 3)
        d_issues = [d for d in report["doubtful"] if d["code"] == "ride_without_receiver"]
        self.assertEqual(len(d_issues), 3)

        # Changing a home/run not_known ride to home/self drops the count by 1.
        ac2 = copy.deepcopy(academy)
        for r in ac2["usual_rides"]:
            if r["way"] == "home" and r["mode"] == "run" and r["receive"]["kind"] == "not_known":
                r["mode"] = "self"
                r["run"] = None
                break
        report2 = check_data(ac2)
        self.assertEqual(report2["counts"]["rides_without_receiver"], 2)
        self.assertEqual(len([d for d in report2["doubtful"] if d["code"] == "ride_without_receiver"]), 2)


if __name__ == "__main__":
    unittest.main()
