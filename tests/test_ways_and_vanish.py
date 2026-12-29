"""PostgreSQL / StoreService / HTTP / host_press tests for shut actions, no_way_in, ways, and vanish.

Covers:
1. All 12 actions the page does not send answer refused/not_open by default on StoreService
   AND over HTTP Unix-socket AppServer POST /api/press; open actions still succeed.
2. host_press (and studio app press CLI entrypoint) runs enrolment_set/end, period_open/close/again,
   person_set through api.begin + api.commit with HOST_SESSION, and refuses other actions with not_open.
3. Host doors (host_device_approve, host_stop, host_go_on, host_word_delete) work while the
   HTTP /api/press versions remain shut.
4. Hard attention `no_way_in` on StoreService (raised and cleared).
5. All 5 scenarios from counsel-cut/ways.py on StoreService.
6. Randomized vanish sequences on StoreService (PostgreSQL) with `was` comparison ON and
   TWO devices (dev_ph, dev_pc): 80 open + 80 all (configurable via VANISH_PG_SEQUENCES).
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import os
import random
import shutil
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from studio import db
from studio.app_host import (
    cmd_app,
    host_device_approve,
    host_go_on,
    host_list_begin,
    host_login_add,
    host_press,
    host_stop,
    host_word_delete,
)
from studio.rules import HOST_PRESS_ACTIONS, SHUT_ACTIONS
from studio.service import StoreService
from studio.web import create_app_server
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster
from tests.test_ways_and_vanish_fake import (
    _build_was_from_day,
    _check_vanish_invariants,
    _env_body,
    _get_day,
    _make_base_academy,
    _pick_random_action,
    _press,
    _shut_sample_payloads,
)

ORIGIN = "https://studio-app.example.ts.net"


def _unix_http(
    sock_path: Path,
    method: str,
    path: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    body: bytes = b"",
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    hdrs: list[tuple[str, str]] = [("Host", "studio-app.example.ts.net"), ("Connection", "close")]
    if headers:
        hdrs.extend(headers)
    if body:
        hdrs.append(("Content-Length", str(len(body))))
    req = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdrs) + "\r\n").encode("iso-8859-1") + body
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(sock_path))
        s.sendall(req)
        chunks: list[bytes] = []
        while True:
            try:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
            except socket.timeout:
                break
    finally:
        s.close()
    raw = b"".join(chunks)
    head, _, resp_body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1").split("\r\n")
    status = int(lines[0].split(" ", 2)[1])
    hmap: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            hmap[k.lower()] = v.strip()
    return status, hmap, resp_body


def _pg_raw_state(admin_dsn: str) -> tuple[dict[str, Any], dict[str, str]]:
    with db.connect(admin_dsn) as conn:
        periods = conn.one("SELECT app._periods_json()")[0]
        rides_rows = conn.query(
            "SELECT period_id, child_id, weekday, way, mode, from_day::text, to_day::text "
            "FROM app.usual_ride WHERE superseded_at IS NULL"
        )
        alias_rows = conn.query("SELECT merged_child_id, keep_child_id FROM app.child_alias")
    rides = [
        {"period": r[0], "child": r[1], "weekday": r[2], "way": r[3], "mode": r[4], "from": r[5], "to": r[6]}
        for r in rides_rows
    ]
    aliases = {r[0]: r[1] for r in alias_rows}
    return {"periods": periods, "usual_rides": rides}, aliases


def _gen_seq():
    n = 0
    while True:
        n += 1
        yield n


_MNU_SEQ = _gen_seq()


class WaysAndVanishTests(unittest.TestCase):
    cluster: Cluster | None = None
    admin_dsn: str = ""
    tmp_dir: str = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        apply_migration(cls.admin_dsn)
        cls.tmp_dir = tempfile.mkdtemp(prefix="studio_ways_vanish_")

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.cluster is not None:
            cls.cluster.stop()
        if cls.tmp_dir:
            shutil.rmtree(cls.tmp_dir, ignore_errors=True)

    def _make_store(
        self,
        *,
        academy: dict[str, Any] | None = None,
        now: str = "2027-01-25T10:00:00+09:00",
        open_all_actions: bool = False,
        register_cleanup: bool = True,
    ) -> StoreService:
        ac = copy.deepcopy(academy if academy is not None else _make_base_academy())
        mnu = Path(self.tmp_dir) / f"mnu_{next(_MNU_SEQ)}.jsonl"
        host_list_begin(mnu)
        self.cluster.set_clock(now)
        load_academy(self.admin_dsn, ac, clear=True)
        self.cluster.set_actions_open(SHUT_ACTIONS, False)
        svc = StoreService(
            service_dsn_from_admin(self.admin_dsn),
            must_not_undo_path=mnu,
            device_cookies=test_device_cookies(self.admin_dsn),
            open_all_actions=open_all_actions,
        )
        if register_cleanup:
            self.addCleanup(svc.close)
        return svc

    def test_1_shut_actions_refused_by_default_on_store_and_http(self) -> None:
        svc = self._make_store(open_all_actions=False, register_cleanup=False)
        try:
            payloads = _shut_sample_payloads()
            self.assertEqual({p[0] for p in payloads}, set(SHUT_ACTIONS))
            for action, inp, was, _role in payloads:
                ans = _press(svc, f"ps_{action}", action, inp, was=was)
                self.assertEqual(ans["result"], "refused", f"store {action}: {ans}")
                self.assertEqual(ans["code"], "not_open", f"store {action}: {ans}")
            # Normal page press still works.
            ok_ans = _press(svc, "p_ok_abs", "child_absent", {"child": "k1", "date": "2027-01-25"}, was="none")
            self.assertEqual(ok_ans["result"], "done", ok_ans)
        finally:
            svc.close()

        # Verify HTTP Unix-socket AppServer refuses shut actions with not_open and accepts open actions.
        mnu = Path(self.tmp_dir) / f"mnu_http_{next(_MNU_SEQ)}.jsonl"
        host_list_begin(mnu)
        self.cluster.set_clock("2027-01-25T10:00:00+09:00")
        load_academy(self.admin_dsn, _make_base_academy(), clear=True)
        host_login_add(self.admin_dsn, "head@example.test", "acc_h", "head")
        sock_dir = Path(tempfile.mkdtemp(prefix="wv-", dir="/tmp"))
        static_dir = Path(self.tmp_dir) / f"pub_{next(_MNU_SEQ)}"
        static_dir.mkdir(mode=0o700)
        (static_dir / "index.html").write_text("<!doctype html><html><body>ok</body></html>", encoding="utf-8")
        server = create_app_server(
            socket_path=sock_dir / "a.sock",
            static_dir=static_dir,
            origin=ORIGIN,
            dsn=service_dsn_from_admin(self.admin_dsn),
            log_path=Path(self.tmp_dir) / f"http_{next(_MNU_SEQ)}.log",
            must_not_undo_path=mnu,
            long_poll_timeout=5.0,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            st, hdrs, raw = _unix_http(
                sock_dir / "a.sock",
                "POST",
                "/api/devices/register",
                headers=[
                    ("Tailscale-User-Login", "head@example.test"),
                    ("Origin", ORIGIN),
                    ("Content-Type", "application/json"),
                ],
                body=b'{"kind":"phone"}',
            )
            self.assertEqual(st, 200, raw)
            tok = hdrs["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            dev_num = str(json.loads(raw)["device_num"])
            self.assertEqual(host_device_approve(self.admin_dsn, dev_num, must_not_undo_path=mnu)[0], 200)

            p_hdrs = [
                ("Tailscale-User-Login", "head@example.test"),
                ("Cookie", f"studio_dev={tok}"),
                ("Origin", ORIGIN),
                ("Content-Type", "application/json"),
            ]
            for pid, act, inp, was in (
                ("http_es", "enrolment_set", {"enrolment": "e_h", "child": "k1", "subject": "music", "times_per_week": 1, "weekdays": ["mon"], "from": "2027-02-01", "preview": False}, None),
                ("http_do", "device_ok", {"device": "dev_ph"}, "waiting"),
            ):
                body = json.dumps(_env_body(pid, act, inp, was=was)).encode("utf-8")
                pst, _, praw = _unix_http(sock_dir / "a.sock", "POST", "/api/press", headers=p_hdrs, body=body)
                self.assertEqual(pst, 200, praw)
                pans = json.loads(praw)
                self.assertEqual((pans.get("result"), pans.get("code")), ("refused", "not_open"), (act, pans))

            ok_body = json.dumps(_env_body("http_abs", "child_absent", {"child": "k1", "date": "2027-01-25"}, was="none")).encode("utf-8")
            ost, _, oraw = _unix_http(sock_dir / "a.sock", "POST", "/api/press", headers=p_hdrs, body=ok_body)
            self.assertEqual(ost, 200, oraw)
            self.assertEqual(json.loads(oraw).get("result"), "done", oraw)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            shutil.rmtree(sock_dir, ignore_errors=True)

    def test_2_host_press_runs_allowed_and_refuses_others_and_host_doors_work(self) -> None:
        mnu = Path(self.tmp_dir) / f"mnu_hp_{next(_MNU_SEQ)}.jsonl"
        host_list_begin(mnu)
        self.cluster.set_clock("2027-01-25T10:00:00+09:00")
        load_academy(self.admin_dsn, _make_base_academy(), clear=True)

        st, ans = host_press(
            self.admin_dsn,
            "enrolment_set",
            {"enrolment": "e_host", "child": "k1", "subject": "art", "times_per_week": 1, "weekdays": ["mon"], "from": "2027-02-01", "preview": False},
            press_id="hp_es",
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))
        st, ans = host_press(
            self.admin_dsn, "enrolment_end", {"enrolment": "e_host", "left": "2027-03-01", "reason": "other"}, press_id="hp_ee"
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))
        st, ans = host_press(
            self.admin_dsn, "period_close", {"period": "term", "to": "2027-05-31"}, press_id="hp_pc"
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))
        st, ans = host_press(
            self.admin_dsn, "period_open", {"period": "vac", "title": "Vac", "from": "2027-06-01", "to": "2027-06-30", "copy_runs_from": "term"}, press_id="hp_po"
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))
        st, ans = host_press(
            self.admin_dsn, "period_again", {"period": "term", "from": "2027-07-01", "to": None}, press_id="hp_pa"
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))
        st, ans = host_press(
            self.admin_dsn,
            "person_set",
            {"child": "k1", "person": "g1", "label": "Guardian 1B", "phone": "010-0000-0002", "relation": "mother", "is_contact": True, "may_call": True},
            press_id="hp_ps",
            was={"label": "Guardian 1", "phone": "010-0000-0001", "relation": "mother", "is_contact": True, "may_call": True},
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), (st, ans))

        # CLI entrypoint `studio app press` once.
        buf = io.StringIO()
        cli_inp = json.dumps({
            "enrolment": "e_cli",
            "child": "k3",
            "subject": "art",
            "times_per_week": 1,
            "weekdays": ["wed"],
            "from": "2027-02-03",
            "preview": False,
        })
        with mock.patch.dict(os.environ, {"DATABASE_URL": self.admin_dsn}), contextlib.redirect_stdout(buf):
            rc = cmd_app(["--must-not-undo", str(mnu), "press", "enrolment_set", "--press", "hp_cli_es", "--input", cli_inp])
        self.assertEqual(rc, 0, buf.getvalue())
        self.assertEqual(json.loads(buf.getvalue()).get("result"), "done", buf.getvalue())

        with db.connect(self.admin_dsn) as conn:
            row = conn.one("SELECT person_id, device_id FROM app.press WHERE id = 'hp_es'")
            self.assertEqual(row, (None, None))
            cli_row = conn.one("SELECT person_id, device_id FROM app.press WHERE id = 'hp_cli_es'")
            self.assertEqual(cli_row, (None, None))

        # Disallowed actions are refused by host_press.
        for bad_act in sorted(SHUT_ACTIONS - HOST_PRESS_ACTIONS):
            st_b, body_b = host_press(self.admin_dsn, bad_act, {})
            self.assertEqual(st_b, 403, (bad_act, st_b, body_b))
            self.assertEqual(body_b.get("code"), "not_open")

        # Existing host doors still work.
        self.assertEqual(host_stop(self.admin_dsn, must_not_undo_path=mnu)[0], 200)
        self.assertEqual(host_go_on(self.admin_dsn, must_not_undo_path=mnu)[0], 200)
        st_wd, body_wd = host_word_delete(self.admin_dsn, "k1", must_not_undo_path=mnu)
        self.assertEqual(st_wd, 403, body_wd)
        self.assertEqual(body_wd.get("code"), "not_open")
        self.assertEqual(host_device_approve(self.admin_dsn, "dev_ph", must_not_undo_path=mnu)[0], 200)

    def test_3_no_way_in_raised_and_cleared_on_store(self) -> None:
        svc = self._make_store(open_all_actions=False)
        ans = _press(
            svc, "p_cancel_in", "run_set",
            {"run": "i_wed", "kind": "cancelled", "date": "2027-01-27", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10"},
            was={"van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "cancelled": False},
        )
        self.assertEqual(ans["result"], "done", ans)
        d = _get_day(svc, "2027-01-27")
        nwi = [a for a in d["attention"] if a["code"] == "no_way_in" and a["kind"] == "hard"]
        self.assertEqual({a["child"] for a in nwi}, {"k1", "k3", "k4"}, d["attention"])
        self.assertTrue(all(a["run"] == "i_wed" for a in nwi))
        self.assertFalse(any(a["code"] == "ride_not_shown" for a in d["attention"]), d["attention"])

        a_self = _press(
            svc, "p_self", "ride_set",
            {"children": ["k1"], "way": "in", "mode": "self", "run": None, "scope": "today", "date": "2027-01-27"},
            was=[{"child": "k1", "mode": "none", "run": None, "stop": "st1", "receive": {"kind": "alone"}}],
        )
        self.assertEqual(a_self["result"], "done", a_self)
        a_abs = _press(svc, "p_abs", "child_absent", {"child": "k3", "date": "2027-01-27"}, was="none")
        self.assertEqual(a_abs["result"], "done", a_abs)
        a_came = _press(svc, "p_came", "came", {"child": "k4", "date": "2027-01-27"}, was=None)
        self.assertEqual(a_came["result"], "done", a_came)

        d2 = _get_day(svc, "2027-01-27")
        self.assertFalse(any(a["code"] in ("no_way_in", "ride_not_shown") for a in d2["attention"]), d2["attention"])

    def test_4_ways_all_five_on_store(self) -> None:
        def _check_visible(svc: StoreService, d: str, c: str) -> None:
            x = _get_day(svc, d)
            on = [r["run"] for r in x["runs"] for e in r["entries"] if e["child"] == c]
            att = [a for a in x["attention"] if a.get("child") == c and a.get("kind") == "hard"]
            self.assertTrue(on or att, f"store {d} {c} unseen: runs={on} att={att}")

        # Way 1: trial lesson
        s = self._make_store(open_all_actions=True, register_cleanup=False)
        try:
            _press(s, "p1", "child_new", {"child": "kn", "label": "Trial", "tell": None, "birth_year": None, "preschool": False})
            _press(s, "p2", "ride_set", {"children": ["kn"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
            _press(s, "p3", "enrolment_set", {"enrolment": "en", "child": "kn", "subject": "music", "times_per_week": 1, "weekdays": ["wed"], "from": "2027-02-01", "preview": False})
            _check_visible(s, "2027-01-27", "kn")
            _check_visible(s, "2027-02-03", "kn")
        finally:
            s.close()

        # Way 2: start moved earlier
        s = self._make_store(open_all_actions=True, register_cleanup=False)
        try:
            _press(s, "p1", "enrolment_set", {"enrolment": "e2", "child": "k2", "subject": "music", "times_per_week": 2, "weekdays": ["mon", "wed"], "from": "2027-01-25", "preview": False})
            _press(s, "p2", "ride_set", {"children": ["k2"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-25", "weekdays": ["wed"]}, was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
            _check_visible(s, "2027-01-27", "k2")
            _check_visible(s, "2027-02-03", "k2")
        finally:
            s.close()

        # Way 3: returning child
        s = self._make_store(open_all_actions=True, register_cleanup=False)
        try:
            _press(s, "p1", "enrolment_end", {"enrolment": "e1", "left": "2027-01-25", "reason": "other"})
            _press(s, "p2", "ride_set", {"children": ["k1"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "k1", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
            _check_visible(s, "2027-01-27", "k1")
        finally:
            s.close()

        # Way 4: page-only same_child
        s = self._make_store(open_all_actions=False, register_cleanup=False)
        try:
            _press(s, "p1", "child_new", {"child": "kn", "label": "Kid Two", "tell": None, "birth_year": None, "preschool": False})
            _press(s, "p2", "ride_set", {"children": ["kn"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-27", "weekdays": ["wed"]}, was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}])
            _press(s, "p3", "same_child", {"keep": "k2", "merge": "kn", "decided": True})
            _check_visible(s, "2027-01-27", "k2")
        finally:
            s.close()

        # Way 5: way-in cancelled (page-only)
        s = self._make_store(open_all_actions=False, register_cleanup=False)
        try:
            _press(s, "p1", "run_set", {"run": "i_wed", "kind": "cancelled", "date": "2027-01-27", "van": "va", "way": "in", "leaves": "13:50", "ends": "14:10"}, was={"van": "va", "way": "in", "leaves": "13:50", "ends": "14:10", "cancelled": False})
            x = _get_day(s, "2027-01-27")
            self.assertTrue(any(a["code"] == "no_way_in" and a["child"] == "k1" for a in x["attention"]), x["attention"])
        finally:
            s.close()

    def _run_vanish_pg_batch(
        self,
        *,
        count: int,
        seed0: int,
        open_all_actions: bool,
    ) -> list[str]:
        allow = None if open_all_actions else {
            "child_absent", "child_back", "ride_set", "run_set", "day_closed",
            "child_new", "same_child", "came", "undo",
        }
        violations: list[str] = []
        for q in range(count):
            rng = random.Random(seed0 * 100000 + q)
            svc = self._make_store(open_all_actions=open_all_actions, register_cleanup=False)
            try:
                state: dict[str, Any] = {"new": False, "done": []}
                last_days: dict[str, dict[str, Any]] = {}
                for t in range(rng.randint(2, 8)):
                    picked = _pick_random_action(rng, state, allow)
                    if not picked:
                        continue
                    act, inp = picked
                    dev = "dev_ph" if rng.random() < 0.6 else "dev_pc"
                    line_ok = rng.random() < 0.85
                    if act in ("day_closed", "same_child", "period_open", "period_close", "period_again"):
                        line_ok = True
                    if act == "ride_set" and inp.get("mode") == "run" and inp.get("run") is None:
                        continue
                    d_key = inp.get("date") or inp.get("from") or inp.get("left") or "2027-01-25"
                    if d_key not in last_days or rng.random() < 0.7:
                        last_days[d_key] = _get_day(svc, d_key, device=dev)
                    d_seen = last_days[d_key]
                    was = _build_was_from_day(d_seen, act, inp)
                    saw = {"gen": d_seen["gen"], "day": d_seen["version"]}
                    st, ans = svc.request(
                        dev,
                        "POST",
                        "/api/press",
                        _env_body(
                            f"p{t}", act, inp,
                            pressed_at=f"2027-01-25T10:{t:02d}:00+09:00",
                            line=line_ok,
                            was=was,
                            saw=saw,
                        ),
                        contract="2",
                    )
                    if st != 200:
                        if st == 400 and ans.get("code") == "invalid_input":
                            continue
                        violations.append(f"store q={q} t={t} {act} HTTP {st}: {ans}")
                        break
                    if ans.get("result") == "done":
                        state["done"].append(f"p{t}")
                acad_st, aliases = _pg_raw_state(self.admin_dsn)
                _checked, vs = _check_vanish_invariants(svc, acad_st, aliases, label=f"store(all={open_all_actions},q={q})")
                if vs:
                    violations.extend(vs[:3])
                    if len(violations) >= 10:
                        break
            finally:
                svc.close()
        return violations

    def test_5_vanish_pg_open_and_all_with_was_on(self) -> None:
        n_pg = int(os.environ.get("VANISH_PG_SEQUENCES", "80"))
        v_open = self._run_vanish_pg_batch(count=n_pg, seed0=20271229, open_all_actions=False)
        self.assertEqual(v_open, [], f"store open vanish violations: {v_open[:5]}")
        v_all = self._run_vanish_pg_batch(count=n_pg, seed0=20271230, open_all_actions=True)
        self.assertEqual(v_all, [], f"store all vanish violations: {v_all[:5]}")

    def test_6_same_child_remerge_refused_and_preserves_list_on_store(self) -> None:
        svc = self._make_store(open_all_actions=False)
        self.assertEqual(
            _press(svc, "p_cn", "child_new", {"child": "kn", "label": "Kid New", "tell": None, "birth_year": None, "preschool": False})["result"],
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p_rs", "ride_set",
                {"children": ["kn"], "way": "home", "mode": "run", "run": "r_mon2", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-01-25", "weekdays": ["mon"]},
                was=[{"child": "kn", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            )["result"],
            "done",
        )
        self.assertEqual(
            _press(svc, "p_sc1", "same_child", {"keep": "k2", "merge": "kn", "decided": True})["result"],
            "done",
        )
        d1 = _get_day(svc, "2027-01-25")
        r_mon2_1 = {e["child"] for r in d1["runs"] if r["run"] == "r_mon2" for e in r["entries"]}
        self.assertIn("k2", r_mon2_1, r_mon2_1)

        stale = _press(
            svc, "p_sc_stale", "same_child",
            {"keep": "k3", "merge": "kn", "decided": True},
            device="dev_pc",
        )
        self.assertEqual((stale.get("result"), stale.get("code")), ("refused", "changed_since"), stale)

        d2 = _get_day(svc, "2027-01-25")
        r_mon2_2 = {e["child"] for r in d2["runs"] if r["run"] == "r_mon2" for e in r["entries"]}
        self.assertIn("k2", r_mon2_2, r_mon2_2)
        self.assertNotIn("k3", r_mon2_2, r_mon2_2)

        rep = _press(svc, "p_sc_rep", "same_child", {"keep": "k2", "merge": "kn", "decided": True})
        self.assertEqual(rep.get("result"), "done", rep)

        cyc = _press(svc, "p_sc_cyc", "same_child", {"keep": "kn", "merge": "k2", "decided": True})
        self.assertEqual((cyc.get("result"), cyc.get("code")), ("refused", "invalid_input"), cyc)

    def test_7_same_child_future_ride_from_date_no_overlap_on_store(self) -> None:
        svc = self._make_store(open_all_actions=False)
        a_fut = _press(
            svc, "p_fut", "ride_set",
            {"children": ["k2"], "way": "home", "mode": "run", "run": "r_mon2", "stop": "st2", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-02-15", "weekdays": ["mon"]},
            was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
        )
        self.assertEqual(a_fut.get("result"), "done", a_fut)
        a_sc = _press(svc, "p_sc", "same_child", {"keep": "k2", "merge": "k4", "decided": True})
        self.assertEqual(a_sc.get("result"), "done", a_sc)
        a_mid = _press(
            svc, "p_mid", "ride_set",
            {"children": ["k2"], "way": "home", "mode": "self", "run": None, "scope": "from_date", "date": "2027-02-08", "weekdays": ["mon"]},
            was=[{"child": "k2", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}}],
        )
        self.assertEqual(a_mid.get("result"), "done", a_mid)

        with db.connect(self.admin_dsn) as conn:
            active_rows = conn.query(
                """
                SELECT child_id, from_day::text, to_day::text
                  FROM app.usual_ride
                 WHERE period_id = 'term'
                   AND weekday = 'mon'
                   AND way = 'home'
                   AND child_id IN ('k2', 'k4')
                   AND superseded_at IS NULL
                 ORDER BY child_id, from_day
                """
            )
        self.assertEqual(
            active_rows,
            [
                ("k2", "2027-02-08", "2027-02-14"),
                ("k2", "2027-02-15", None),
                ("k4", "2027-01-01", "2027-02-07"),
            ],
            active_rows,
        )
        # Prove what PG17's EXCLUDE constraint answers if an uncapped (2027-02-08..NULL) row
        # were inserted alongside (2027-02-15..NULL), as 0b4fc221 emitted.
        with db.connect(self.admin_dsn) as conn:
            with self.assertRaises(db.PGError) as e_ov:
                conn.execute(
                    """
                    INSERT INTO app.usual_ride(
                      period_id, child_id, weekday, way, mode, run_id, stop_id,
                      receive_kind, receive_person_id, receive_source, source, from_day, to_day
                    ) VALUES (
                      'term', 'k2', 'mon', 'home', 'self', NULL, NULL,
                      'alone', NULL, 'manual', 'manual', '2027-02-08', NULL
                    )
                    """
                )
            self.assertEqual(e_ov.exception.code, "23P01")

        d_feb01 = _get_day(svc, "2027-02-01")
        self.assertIn("k2", {e["child"] for r in d_feb01["runs"] if r["run"] == "r_mon" for e in r["entries"]})
        d_feb08 = _get_day(svc, "2027-02-08")
        self.assertNotIn("k2", {e["child"] for r in d_feb08["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})
        k2_feb08 = next(c for c in d_feb08["children"] if c["child"] == "k2")
        self.assertEqual(k2_feb08["home"]["mode"], "self", k2_feb08)
        d_feb15 = _get_day(svc, "2027-02-15")
        self.assertIn("k2", {e["child"] for r in d_feb15["runs"] if r["run"] == "r_mon2" for e in r["entries"]})

        # Standalone (no same_child): future wed ride followed by earlier wed ride.
        svc2 = self._make_store(open_all_actions=False)
        self.assertEqual(
            _press(
                svc2, "p_wed_fut", "ride_set",
                {"children": ["k2"], "way": "home", "mode": "run", "run": "r_wed", "stop": "st1", "receive": {"kind": "alone"}, "scope": "from_date", "date": "2027-02-17", "weekdays": ["wed"]},
                was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc2, "p_wed_mid", "ride_set",
                {"children": ["k2"], "way": "home", "mode": "self", "run": None, "scope": "from_date", "date": "2027-02-10", "weekdays": ["wed"]},
                was=[{"child": "k2", "mode": "none", "run": None, "stop": None, "receive": {"kind": "not_known"}}],
            ).get("result"),
            "done",
        )
        d_feb10 = _get_day(svc2, "2027-02-10")
        k2_feb10 = next(c for c in d_feb10["children"] if c["child"] == "k2")
        self.assertEqual(k2_feb10["home"]["mode"], "self", k2_feb10)
        d_feb17 = _get_day(svc2, "2027-02-17")
        self.assertIn("k2", {e["child"] for r in d_feb17["runs"] if r["run"] == "r_wed" for e in r["entries"]})

    def test_8_child_tell_offline_same_device_queue_both_done_on_store(self) -> None:
        svc = self._make_store(open_all_actions=False)
        d0 = _get_day(svc, "2027-01-25")
        saw = {"gen": d0["gen"], "day": d0["version"]}
        a1 = _press(
            svc, "p_ct1", "child_tell",
            {"child": "k1", "tell": "Q1"},
            device="dev_ph", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:50:00+09:00",
        )
        self.assertEqual(a1.get("result"), "done", a1)
        a2 = _press(
            svc, "p_ct2", "child_tell",
            {"child": "k1", "tell": "Q2"},
            device="dev_ph", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:51:00+09:00",
        )
        self.assertEqual(a2.get("result"), "done", a2)
        d1 = _get_day(svc, "2027-01-25")
        k1_d1 = next(c for c in d1["children"] if c["child"] == "k1")
        self.assertEqual(k1_d1["tell"], "Q2", k1_d1)
        self.assertEqual(d1["choices"], [], d1["choices"])

        a3 = _press(
            svc, "p_ct3", "child_tell",
            {"child": "k1", "tell": "Q3"},
            device="dev_pc", line=False, was=None, saw=saw,
            pressed_at="2027-01-25T09:52:00+09:00",
        )
        self.assertEqual(a3.get("result"), "choose", a3)
        self.assertEqual(
            a3["conflicts"][0],
            {"child": "k1", "way": None, "aspect": "tell", "mine": "Q3", "current": "Q2"},
            a3,
        )

    def test_9_partial_undo_does_not_reundo_child_over_later_from_date_on_store(self) -> None:
        p1_was = [
            {"child": "k1", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "call", "who": "g1"}},
            {"child": "k3", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}},
        ]
        k3_was = [{"child": "k3", "mode": "run", "run": "r_mon", "stop": "st1", "receive": {"kind": "alone"}}]

        # Case 1 (6-press online second undo from seed=4148407927 seq=228):
        svc = self._make_store(open_all_actions=False)
        self.assertEqual(
            _press(
                svc, "p1", "ride_set",
                {"children": ["k1", "k3"], "date": "2027-01-25", "way": "home", "mode": "run", "run": "r_mon2", "scope": "today", "receive": {"kind": "alone"}},
                device="dev_pc", line=True, was=p1_was, pressed_at="2027-01-25T14:00:00+09:00",
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p2", "receiver_set",
                {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"},
                device="dev_pc", line=True, was={"kind": "alone"}, pressed_at="2027-01-25T14:01:00+09:00",
            ).get("result"),
            "done",
        )
        a3 = _press(
            svc, "p3", "undo", {"press": "p1"},
            device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:02:00+09:00",
        )
        self.assertEqual(a3.get("result"), "choose", a3)
        self.assertEqual(
            _press(
                svc, "p4", "undo", {"press": "p2"},
                device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:03:00+09:00",
            ).get("result"),
            "done",
        )
        self.assertEqual(
            _press(
                svc, "p5", "ride_set",
                {"children": ["k3"], "date": "2027-01-25", "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon"]},
                device="dev_pc", line=True, was=k3_was, pressed_at="2027-01-25T14:04:00+09:00",
            ).get("result"),
            "done",
        )
        d5 = _get_day(svc, "2027-01-25")
        self.assertEqual(next(c for c in d5["children"] if c["child"] == "k3")["home"]["mode"], "self", d5)
        self.assertNotIn("k3", {e["child"] for r in d5["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})

        a6 = _press(
            svc, "p6", "undo", {"press": "p1"},
            device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:05:00+09:00",
        )
        self.assertEqual(a6.get("result"), "done", a6)
        d6 = _get_day(svc, "2027-01-25")
        self.assertEqual(next(c for c in d6["children"] if c["child"] == "k3")["home"]["mode"], "self", d6)
        self.assertNotIn("k3", {e["child"] for r in d6["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})
        self.assertIn("k1", {e["child"] for r in d6["runs"] if r["run"] == "r_mon" for e in r["entries"]})

        a7 = _press(
            svc, "p7", "undo", {"press": "p1"},
            device="dev_pc", line=True, was=None, pressed_at="2027-01-25T14:06:00+09:00",
        )
        self.assertEqual((a7.get("result"), a7.get("code")), ("refused", "changed_since"), a7)

        # Case 2 (5-press offline second undo without p4):
        svc2 = self._make_store(open_all_actions=False)
        for pid, dev, line, act, inp, was, ts in (
            ("p1", "dev_pc", True, "ride_set", {"children": ["k1", "k3"], "date": "2027-01-25", "way": "home", "mode": "run", "run": "r_mon2", "scope": "today", "receive": {"kind": "alone"}}, p1_was, "2027-01-25T14:00:00+09:00"),
            ("p2", "dev_pc", True, "receiver_set", {"child": "k1", "date": "2027-01-25", "way": "home", "receive": {"kind": "not_known"}, "scope": "today"}, {"kind": "alone"}, "2027-01-25T14:01:00+09:00"),
            ("p3", "dev_ph", False, "undo", {"press": "p1"}, None, "2027-01-25T14:02:00+09:00"),
            ("p5", "dev_pc", True, "ride_set", {"children": ["k3"], "date": "2027-01-25", "way": "home", "mode": "self", "run": None, "scope": "from_date", "weekdays": ["mon"]}, k3_was, "2027-01-25T14:04:00+09:00"),
        ):
            _press(svc2, pid, act, inp, device=dev, line=line, was=was, pressed_at=ts)
        a6_off = _press(
            svc2, "p6_off", "undo", {"press": "p1"},
            device="dev_ph", line=False, was=None, pressed_at="2027-01-25T14:05:00+09:00",
        )
        self.assertEqual(a6_off.get("result"), "choose", a6_off)
        self.assertEqual({c["child"] for c in a6_off["conflicts"]}, {"k1"}, a6_off)
        d6_off = _get_day(svc2, "2027-01-25")
        self.assertEqual(next(c for c in d6_off["children"] if c["child"] == "k3")["home"]["mode"], "self", d6_off)
        self.assertNotIn("k3", {e["child"] for r in d6_off["runs"] if r["run"] in ("r_mon", "r_mon2") for e in r["entries"]})


if __name__ == "__main__":
    unittest.main()
