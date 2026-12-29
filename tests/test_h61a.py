"""H61a proof tests for the six sequences on FakeService and StoreService."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from typing import Any

from studio import db
from studio.contract.check import load_schema
from studio.fake.service import Service as FakeService
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin, test_device_cookies
from tests.pg import Cluster
from tests.test_table import _make_academy

REPO_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_001 = REPO_ROOT / "db" / "migrations" / "001_intake.sql"

MON1 = "2027-02-01"
MON2 = "2027-02-08"
MON3 = "2027-02-15"


def _h61a_academy() -> dict[str, Any]:
    a = _make_academy()
    a["vehicles"] = [
        {"van": "va", "number": "01가0001", "seats": 10},
        {"van": "vb", "number": "01가0002", "seats": 10},
    ]
    a["runs"] = [
        {"period": "p1", "weekday": "mon", "run": "r_in", "van": "va", "way": "in", "leaves": "14:00", "ends": "14:20", "from": "2027-01-01", "to": None},
        {"period": "p1", "weekday": "mon", "run": "r1", "van": "va", "way": "home", "leaves": "15:00", "ends": "15:20", "from": "2027-01-01", "to": None},
        {"period": "p1", "weekday": "mon", "run": "r2", "van": "vb", "way": "home", "leaves": "16:00", "ends": "16:20", "from": "2027-01-01", "to": None},
    ]
    a["children"].append({"child": "k3", "label": "하늘", "tell": None, "birth_year": 2019, "preschool": False, "provisional": False})
    a["guardians"].append({"person": "g3", "label": "하늘 어머니", "phone": "010-0000-0004"})
    a["child_guardians"].append({"child": "k3", "person": "g3", "relation": "mother", "is_contact": True, "may_call": True})
    a["enrolments"].append({"enrolment": "e3", "child": "k3", "subject": "music", "joined": "2027-01-01", "left": None, "leave_reason": None, "terms": [{"from": "2027-01-01", "to": None, "times_per_week": 1, "weekdays": ["mon"]}]})
    a["usual_rides"].append({
        "period": "p1", "child": "k3", "weekday": "mon", "way": "home",
        "mode": "run", "run": "r2", "stop": "st1",
        "receive": {"kind": "call", "who": {"id": "g3", "label": "하늘 어머니", "relation": "mother"}, "source": "table"},
        "from": "2027-01-01", "to": None, "source": "table",
    })
    return a


def _ents(r: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in r["entries"]:
        rec: dict[str, Any] = {"kind": e["receive"]["kind"]}
        if rec["kind"] == "call":
            rec["who"] = e["receive"]["who"]["id"]
        item: dict[str, Any] = {
            "child": e["child"],
            "run": r["run"],
            "stop": e["stop"]["id"] if e["stop"] else None,
            "receive": rec,
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        out.append(item)
    return out


class _H61aMixin:
    svc: Any
    kind: str

    def _at(self, ts: str) -> None:
        raise NotImplementedError

    def _known_vans(self, issue_id: str) -> list[str]:
        raise NotImplementedError

    def _day_run(self, date_str: str, run_id: str) -> dict[str, Any]:
        st, d = self.svc.request("dev_ph", "GET", f"/api/day/{date_str}")
        self.assertEqual(st, 200, d)
        return next(r for r in d["runs"] if r["run"] == run_id)

    def _press(self, pid: str, action: str, inp: dict[str, Any], ts: str, *, was: Any = None, line: bool = True, gen: int = 1, day: int = 0) -> dict[str, Any]:
        self._at(ts)
        st, r = self.svc.request(
            "dev_ph",
            "POST",
            "/api/press",
            {
                "press": pid,
                "action": action,
                "input": inp,
                "saw": {"gen": gen, "day": day},
                "was": was,
                "proposal": None,
                "line": line,
                "pressed_at": ts,
                "clock_off": 0,
            },
        )
        self.assertEqual((st, r.get("result")), (200, "done"), (pid, st, r))
        return r

    def test_seq1_undo_today_receiver_then_from_date_alone(self) -> None:
        r2 = self._day_run(MON1, "r2")
        self._press("s1_p1", "list_given", {"date": MON1, "runs": [{"run": "r2", "leaves": r2["leaves"], "van": r2["van"]}], "entries": _ents(r2), "without_text": True}, f"{MON1}T12:00:00+09:00")
        self._press("s1_p2", "receiver_set", {"child": "k3", "way": "home", "date": MON3, "scope": "today", "receive": {"kind": "not_known"}}, f"{MON3}T12:00:00+09:00", was={"kind": "call", "who": "g3"})
        self._press("s1_p3", "undo", {"press": "s1_p2"}, f"{MON3}T12:01:00+09:00")
        self._press("s1_p4", "receiver_set", {"child": "k3", "way": "home", "date": MON3, "scope": "from_date", "weekdays": ["mon"], "receive": {"kind": "alone"}}, f"{MON3}T12:02:00+09:00", was={"kind": "call", "who": "g3"})
        self._at(f"{MON3}T12:03:00+09:00")
        r2n = self._day_run(MON3, "r2")
        k3 = next(e for e in r2n["entries"] if e["child"] == "k3")
        self.assertEqual(k3["receive"]["kind"], "alone", k3)
        self.assertIn("give", r2n["needs"])
        self.assertIn("usual_changed", r2n["needs"])

    def test_seq2_given_does_not_leak_other_van_known_child(self) -> None:
        self._press("s2_p1", "run_set", {"date": MON1, "kind": "usual", "period": "p1", "weekday": "mon", "run": "r2", "van": "va", "way": "home", "leaves": "16:00", "ends": "16:20"}, f"{MON1}T12:00:00+09:00", was={"van": "vb", "way": "home", "leaves": "16:00", "ends": "16:20", "cancelled": False})
        r1 = self._day_run(MON1, "r1")
        r2 = self._day_run(MON1, "r2")
        self._press("s2_p2", "list_handed", {"issue": "s2_i1", "date": MON1, "runs": [{"run": "r1", "leaves": r1["leaves"], "van": r1["van"]}, {"run": "r2", "leaves": r2["leaves"], "van": r2["van"]}], "entries": _ents(r1) + _ents(r2), "text": "x"}, f"{MON1}T12:01:00+09:00")
        self._press("s2_p3", "driver_knows", {"issue": "s2_i1", "run": "r1", "how": "he_answered"}, f"{MON1}T12:02:00+09:00")
        self._press("s2_p4", "child_absent", {"child": "k3", "date": MON1}, f"{MON1}T12:03:00+09:00", was="none")
        r2b = self._day_run(MON1, "r2")
        self._press("s2_p5", "list_given", {"date": MON1, "runs": [{"run": "r2", "leaves": r2b["leaves"], "van": r2b["van"]}], "entries": _ents(r2b), "without_text": True}, f"{MON1}T12:04:00+09:00")
        self._press("s2_p6", "run_set", {"date": MON2, "kind": "time_today", "run": "r2", "van": "vb", "way": "home", "leaves": "16:00", "ends": "16:20"}, f"{MON2}T12:00:00+09:00", was={"van": "va", "way": "home", "leaves": "16:00", "ends": "16:20", "cancelled": False})
        self._at(f"{MON2}T12:01:00+09:00")
        r2n = self._day_run(MON2, "r2")
        self.assertIsNotNone(r2n["has"])
        self.assertNotIn("k3", {e["child"] for e in r2n["has"]["entries"]})

    def test_seq3_copied_before_cancel_then_known_later(self) -> None:
        r2 = self._day_run(MON1, "r2")
        self._press("s3_p1", "list_handed", {"issue": "s3_i1", "date": MON1, "runs": [{"run": "r2", "leaves": r2["leaves"], "van": r2["van"]}], "entries": _ents(r2), "text": "x"}, f"{MON1}T12:00:00+09:00")
        self._press("s3_p2", "run_set", {"date": MON1, "kind": "cancelled", "run": "r2", "van": r2["van"], "way": "home", "leaves": r2["leaves"], "ends": "16:20"}, f"{MON1}T12:01:00+09:00", was={"van": r2["van"], "way": "home", "leaves": r2["leaves"], "ends": "16:20", "cancelled": False})
        self._press("s3_p3", "driver_knows", {"issue": "s3_i1", "run": "r2", "how": "he_answered"}, f"{MON2}T12:00:00+09:00")
        self._at(f"{MON2}T12:01:00+09:00")
        r2n = self._day_run(MON2, "r2")
        self.assertIsNotNone(r2n["has"])
        self.assertEqual(r2n["has"]["issue"], "s3_i1")
        self.assertEqual(r2n["needs"], [])

    def test_seq4_reconfirming_older_issues_keeps_creation_order(self) -> None:
        r1 = self._day_run(MON1, "r1")
        self._press("s4_p1", "list_handed", {"issue": "s4_i1", "date": MON1, "runs": [{"run": "r1", "leaves": r1["leaves"], "van": r1["van"]}], "entries": _ents(r1), "text": "x1"}, f"{MON1}T12:00:00+09:00")
        self._press("s4_p2", "driver_knows", {"issue": "s4_i1", "run": "r1", "how": "he_answered"}, f"{MON1}T12:01:00+09:00")
        self._press("s4_p3", "stop_set", {"child": "k1", "way": "home", "date": MON1, "scope": "from_date", "weekdays": ["mon"], "stop": "st2"}, f"{MON1}T12:02:00+09:00", was="st1")
        r1b = self._day_run(MON1, "r1")
        self._press("s4_p4", "list_handed", {"issue": "s4_i2", "date": MON1, "runs": [{"run": "r1", "leaves": r1b["leaves"], "van": r1b["van"]}], "entries": _ents(r1b), "text": "x2"}, f"{MON1}T12:03:00+09:00")
        self._press("s4_p5", "child_absent", {"child": "k1", "date": MON1}, f"{MON1}T12:04:00+09:00", was="none")
        r1c = self._day_run(MON1, "r1")
        self._press("s4_p6", "list_given", {"date": MON1, "runs": [{"run": "r1", "leaves": r1c["leaves"], "van": r1c["van"]}], "entries": _ents(r1c), "without_text": True}, f"{MON1}T12:05:00+09:00")
        self._press("s4_p7", "driver_knows", {"issue": "s4_i2", "run": "r1", "how": "he_answered"}, f"{MON1}T12:06:00+09:00")
        self._press("s4_p8", "driver_knows", {"issue": "s4_i1", "run": "r1", "how": "he_answered"}, f"{MON2}T12:00:00+09:00")
        self._press("s4_p9", "driver_knows", {"issue": "s4_p6", "run": "r1", "how": "he_answered"}, f"{MON2}T12:01:00+09:00")
        self._at(f"{MON2}T12:02:00+09:00")
        r1n = self._day_run(MON2, "r1")
        self.assertIsNotNone(r1n["has"])
        k1 = next(e for e in r1n["has"]["entries"] if e["child"] == "k1")
        self.assertEqual(k1["stop"]["id"], "st2", k1)
        self.assertEqual(r1n["needs"], [])

    def test_seq5_known_counts_for_issue_van_not_current_van(self) -> None:
        r1 = self._day_run(MON1, "r1")
        self._press("s5_p1", "list_handed", {"issue": "s5_i1", "date": MON1, "runs": [{"run": "r1", "leaves": r1["leaves"], "van": "va"}], "entries": _ents(r1), "text": "x1"}, f"{MON1}T12:00:00+09:00")
        self._press("s5_p2", "run_set", {"date": MON1, "kind": "time_today", "run": "r1", "van": "vb", "way": "home", "leaves": "15:00", "ends": "15:20"}, f"{MON1}T12:01:00+09:00", was={"van": "va", "way": "home", "leaves": "15:00", "ends": "15:20", "cancelled": False})
        self._press("s5_p3", "driver_knows", {"issue": "s5_i1", "run": "r1", "how": "he_answered"}, f"{MON1}T12:02:00+09:00")
        self._at(f"{MON1}T12:03:00+09:00")
        self.assertEqual(self._known_vans("s5_i1"), ["va"])
        r1n = self._day_run(MON1, "r1")
        self.assertIsNone(r1n["has"])
        self.assertIn("give", r1n["needs"])

    def test_seq6_giving_older_text_moves_nothing(self) -> None:
        r2 = self._day_run(MON1, "r2")
        self._press("s6_p1", "list_handed", {"issue": "s6_i1", "date": MON1, "runs": [{"run": "r2", "leaves": r2["leaves"], "van": r2["van"]}], "entries": _ents(r2), "text": "x"}, f"{MON1}T12:00:00+09:00")
        self._press("s6_p2", "run_set", {"date": MON1, "kind": "usual", "period": "p1", "weekday": "mon", "run": "r2", "van": "va", "way": "home", "leaves": "16:00", "ends": "16:20"}, f"{MON1}T12:01:00+09:00", was={"van": "vb", "way": "home", "leaves": "16:00", "ends": "16:20", "cancelled": False})
        r2b = self._day_run(MON1, "r2")
        self._press("s6_p3", "list_given", {"date": MON1, "runs": [{"run": "r2", "leaves": r2b["leaves"], "van": r2b["van"]}], "entries": _ents(r2b), "without_text": True}, f"{MON1}T12:02:00+09:00")
        self._press("s6_p4", "list_given", {"issues": ["s6_i1"]}, f"{MON1}T12:03:00+09:00")
        self._at(f"{MON1}T12:04:00+09:00")
        r2n = self._day_run(MON1, "r2")
        self.assertIsNotNone(r2n["has"])
        self.assertEqual(r2n["has"]["issue"], "s6_p3")
        self.assertEqual(r2n["needs"], [])


class TestH61aFake(_H61aMixin, unittest.TestCase):
    kind = "fake"

    def setUp(self) -> None:
        self.svc = FakeService(schema=load_schema())
        self.svc.reset(_h61a_academy(), f"{MON1}T12:00:00+09:00")

    def _at(self, ts: str) -> None:
        self.svc.at(ts)

    def _known_vans(self, issue_id: str) -> list[str]:
        iss = next(i for i in self.svc._issues if i["issue"] == issue_id)
        return [k["van"] for k in iss["known"]]


class TestH61aReal(_H61aMixin, unittest.TestCase):
    kind = "real"
    cluster: Cluster
    admin_dsn: str
    svc_dsn: str
    schema: dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls.cluster = Cluster()
        cls.admin_dsn = cls.cluster.start()
        with db.connect(cls.admin_dsn) as conn:
            conn.exec_script(MIGRATION_001.read_text(encoding="utf-8"))
        apply_migration(cls.admin_dsn)
        cls.svc_dsn = service_dsn_from_admin(cls.admin_dsn)
        cls.schema = load_schema()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.cluster.stop()

    def setUp(self) -> None:
        load_academy(self.admin_dsn, _h61a_academy(), clear=True)
        self.cluster.set_clock(f"{MON1}T12:00:00+09:00")
        self.svc = StoreService(self.svc_dsn, schema=self.schema, long_poll_timeout=1.0, device_cookies=test_device_cookies(self.admin_dsn))

    def tearDown(self) -> None:
        self.svc.close()

    def _at(self, ts: str) -> None:
        self.cluster.set_clock(ts)

    def _known_vans(self, issue_id: str) -> list[str]:
        with db.connect(self.admin_dsn) as conn:
            rows = conn.query(
                "SELECT vehicle_id FROM app.driver_known WHERE issue_id = $1 ORDER BY effective_at, seq",
                [issue_id],
            )
        return [r[0] for r in rows]


if __name__ == "__main__":
    unittest.main()
