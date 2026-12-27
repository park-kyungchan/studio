"""H58 proof tests for the nine reader suspicions (FakeService, StoreService, copies.py)."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from studio import copies, db
from studio.contract.check import load_schema
from studio.fake.service import Service as FakeService
from studio.service import StoreService
from tests.load_academy import apply_migration, load_academy, service_dsn_from_admin
from tests.pg import Cluster

REPO_ROOT = Path(__file__).resolve().parents[1]
ACADEMY_PATH = REPO_ROOT / "studio" / "contract" / "invented" / "academy.json"
MIGRATION_001 = REPO_ROOT / "db" / "migrations" / "001_intake.sql"

MON = "2027-02-08"
NEXT_MON = "2027-02-15"
RUN = "mon-r10"  # home, leaves 15:50, van v2, includes c01 (call p01, pl01) and c13 (alone, pl03)


def _load_academy() -> dict[str, Any]:
    return json.loads(ACADEMY_PATH.read_text(encoding="utf-8"))


def _press(
    pid: str,
    action: str,
    inp: dict[str, Any],
    *,
    was: Any = None,
    line: bool = True,
    pressed_at: str = f"{MON}T12:00:00+09:00",
    gen: int = 1,
    day: int = 0,
    clock_off: int = 0,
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


def _entries_from_run(run_obj: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for e in run_obj["entries"]:
        rec: dict[str, Any] = {"kind": e["receive"]["kind"]}
        if rec["kind"] == "call":
            rec["who"] = e["receive"]["who"]["id"]
        item: dict[str, Any] = {
            "child": e["child"],
            "run": run_obj["run"],
            "stop": e["stop"]["id"] if e["stop"] is not None else None,
            "receive": rec,
        }
        if e.get("at") is not None:
            item["at"] = e["at"]
        out.append(item)
    return out


class _H58Mixin:
    svc: Any
    kind: str

    def _at(self, ts: str) -> None:
        raise NotImplementedError

    def _day_ver(self, date_str: str = MON) -> tuple[int, int]:
        st, d = self.svc.request("phone", "GET", f"/api/day/{date_str}", None)
        assert st == 200, (st, d)
        return int(d["gen"]), int(d["version"])

    def _run_obj(self, run_id: str = RUN, date_str: str = MON) -> dict[str, Any]:
        st, d = self.svc.request("phone", "GET", f"/api/day/{date_str}", None)
        assert st == 200, (st, d)
        return next(r for r in d["runs"] if r["run"] == run_id)

    def _usual_ride_to_days(self, child_id: str) -> list[str | None]:
        raise NotImplementedError

    def _known_vans(self, issue_id: str) -> list[str]:
        raise NotImplementedError

    def _send(self, dev: str, body: dict[str, Any], role: str | None = None) -> tuple[int, dict[str, Any]]:
        return self.svc.request(dev, "POST", "/api/press", body, role=role)

    def test_1_enrolment_end_both_orders(self) -> None:
        self._at(f"{MON}T12:00:00+09:00")
        gen, dv = self._day_ver(MON)
        # Ensure child c13 has a second open enrolment (enr-c13-art).
        enr1 = next(e for e in _load_academy()["enrolments"] if e["child"] == "c13")["enrolment"]
        st, ans = self._send(
            "phone",
            _press(
                "h58_e_add",
                "enrolment_set",
                {
                    "enrolment": "enr-c13-art",
                    "child": "c13",
                    "subject": "art",
                    "from": "2027-01-04",
                    "times_per_week": 1,
                    "weekdays": ["mon"],
                    "preview": False,
                },
                was=None,
                pressed_at=f"{MON}T12:00:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        # Order A: end enr1 on 2027-12-31, then enr-c13-art on 2027-12-20.
        st, ans = self._send(
            "phone",
            _press(
                "h58_e1",
                "enrolment_end",
                {"enrolment": enr1, "left": "2027-12-31", "reason": "graduated"},
                was=None,
                pressed_at=f"{MON}T12:01:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        # While art is still open, usual rides must stay open.
        self.assertTrue(all(t is None for t in self._usual_ride_to_days("c13")))

        st, ans = self._send(
            "phone",
            _press(
                "h58_e2",
                "enrolment_end",
                {"enrolment": "enr-c13-art", "left": "2027-12-20", "reason": "other"},
                was=None,
                pressed_at=f"{MON}T12:02:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        tos = self._usual_ride_to_days("c13")
        self.assertTrue(tos, "expected usual_ride rows for c13")
        self.assertTrue(all(t == "2027-12-31" for t in tos), f"expected all to=2027-12-31, got {tos}")

    def test_1b_enrolment_end_reverse_order(self) -> None:
        self._at(f"{MON}T12:00:00+09:00")
        gen, dv = self._day_ver(MON)
        enr1 = next(e for e in _load_academy()["enrolments"] if e["child"] == "c13")["enrolment"]
        st, ans = self._send(
            "phone",
            _press(
                "h58_eb_add",
                "enrolment_set",
                {
                    "enrolment": "enr-c13-art",
                    "child": "c13",
                    "subject": "art",
                    "from": "2027-01-04",
                    "times_per_week": 1,
                    "weekdays": ["mon"],
                    "preview": False,
                },
                was=None,
                pressed_at=f"{MON}T12:00:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press(
                "h58_eb1",
                "enrolment_end",
                {"enrolment": "enr-c13-art", "left": "2027-12-20", "reason": "other"},
                was=None,
                pressed_at=f"{MON}T12:01:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self.assertTrue(all(t is None for t in self._usual_ride_to_days("c13")))
        st, ans = self._send(
            "phone",
            _press(
                "h58_eb2",
                "enrolment_end",
                {"enrolment": enr1, "left": "2027-12-31", "reason": "graduated"},
                was=None,
                pressed_at=f"{MON}T12:02:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        tos = self._usual_ride_to_days("c13")
        self.assertTrue(all(t == "2027-12-31" for t in tos), f"expected all to=2027-12-31, got {tos}")

    def test_2a_driver_knows_issue_after_van_swap(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        run0 = self._run_obj()
        orig_van = run0["van"]
        new_van = "v1" if orig_van == "v2" else "v2"
        entries = _entries_from_run(run0)
        runs = [{"run": RUN, "leaves": run0["leaves"], "van": orig_van}]
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_2a_h", "list_handed", {"issue": "iss_h58_2a", "date": MON, "runs": runs, "entries": entries, "text": "x"}, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self._at(f"{MON}T13:05:00+09:00")
        st, ans = self._send(
            "pc",
            _press(
                "h58_2a_swap",
                "run_set",
                {"date": MON, "kind": "time_today", "run": RUN, "van": new_van, "way": run0["way"], "leaves": run0["leaves"], "ends": run0["ends"]},
                was={"van": orig_van, "way": run0["way"], "leaves": run0["leaves"], "ends": run0["ends"], "cancelled": False},
                pressed_at=f"{MON}T13:05:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self._at(f"{MON}T13:06:00+09:00")
        st, ans = self._send(
            "phone",
            _press("h58_2a_dk", "driver_knows", {"issue": "iss_h58_2a", "run": RUN, "how": "he_answered"}, line=False, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self.assertEqual(self._known_vans("iss_h58_2a"), [orig_van])
        self.assertIn("give", self._run_obj()["needs"])

    def test_2b_driver_knows_direct_after_van_swap(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        run0 = self._run_obj()
        orig_van = run0["van"]
        new_van = "v1" if orig_van == "v2" else "v2"
        entries = _entries_from_run(run0)
        runs = [{"run": RUN, "leaves": run0["leaves"], "van": orig_van}]
        gen, dv = self._day_ver()
        self._at(f"{MON}T13:05:00+09:00")
        st, ans = self._send(
            "pc",
            _press(
                "h58_2b_swap",
                "run_set",
                {"date": MON, "kind": "time_today", "run": RUN, "van": new_van, "way": run0["way"], "leaves": run0["leaves"], "ends": run0["ends"]},
                was={"van": orig_van, "way": run0["way"], "leaves": run0["leaves"], "ends": run0["ends"], "cancelled": False},
                pressed_at=f"{MON}T13:05:00+09:00",
                gen=gen,
                day=dv,
            ),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_2b_dk", "driver_knows", {"date": MON, "runs": runs, "entries": entries, "how": "i_called"}, line=False, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self.assertEqual(self._known_vans("h58_2b_dk"), [orig_van])
        self.assertIn("give", self._run_obj()["needs"])

    def test_3_has_follows_handed_time_not_given_time(self) -> None:
        self._at(f"{MON}T14:00:00+09:00")
        run_a = self._run_obj()
        runs = [{"run": RUN, "leaves": run_a["leaves"], "van": run_a["van"]}]
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_3_ha", "list_handed", {"issue": "iss_A", "date": MON, "runs": runs, "entries": _entries_from_run(run_a), "text": "A"}, pressed_at=f"{MON}T14:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{MON}T14:02:00+09:00")
        st, ans = self._send(
            "pc",
            _press("h58_3_abs", "child_absent", {"child": "c13", "date": MON}, was="none", pressed_at=f"{MON}T14:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{MON}T14:03:00+09:00")
        run_b = self._run_obj()
        st, ans = self._send(
            "pc",
            _press("h58_3_hb", "list_handed", {"issue": "iss_B", "date": MON, "runs": runs, "entries": _entries_from_run(run_b), "text": "B"}, pressed_at=f"{MON}T14:03:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{MON}T14:04:00+09:00")
        st, ans = self._send(
            "pc",
            _press("h58_3_gb", "list_given", {"issues": ["iss_B"]}, pressed_at=f"{MON}T14:04:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{MON}T14:06:00+09:00")
        st, ans = self._send(
            "phone",
            _press("h58_3_ga", "list_given", {"issues": ["iss_A"]}, pressed_at=f"{MON}T14:06:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        # Rule 1 (H61a): tellings stand in order of creation (handed_at), so giving older iss_A moves nothing.
        after = self._run_obj()
        self.assertEqual(after["has"]["issue"], "iss_B", f"expected has=iss_B, got {after['has']['issue']}")
        self.assertNotIn("give", after["needs"], f"expected no give in needs, got {after['needs']}")

    def test_4a_usual_stop_change_hidden_by_absence(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_4a_st", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "from_date", "weekdays": ["mon"], "stop": "pl04"}, was="pl03", pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4a_abs", "child_absent", {"child": "c13", "date": MON}, was="none", pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        run_now = self._run_obj()
        runs = [{"run": RUN, "leaves": run_now["leaves"], "van": run_now["van"]}]
        st, ans = self._send(
            "phone",
            _press("h58_4a_h", "list_handed", {"issue": "iss_4a", "date": MON, "runs": runs, "entries": _entries_from_run(run_now), "text": "x"}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4a_g", "list_given", {"issues": ["iss_4a"]}, pressed_at=f"{MON}T13:03:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{NEXT_MON}T12:00:00+09:00")
        nxt = self._run_obj(RUN, NEXT_MON)
        self.assertIn("give", nxt["needs"], f"expected give on next Monday, got needs={nxt['needs']} has={nxt['has']}")

    def test_4b_usual_stop_change_hidden_by_today_stop(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_4b_st", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "from_date", "weekdays": ["mon"], "stop": "pl04"}, was="pl03", pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4b_td", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "today", "stop": "pl05"}, was="pl04", pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        run_now = self._run_obj()
        runs = [{"run": RUN, "leaves": run_now["leaves"], "van": run_now["van"]}]
        st, ans = self._send(
            "phone",
            _press("h58_4b_h", "list_handed", {"issue": "iss_4b", "date": MON, "runs": runs, "entries": _entries_from_run(run_now), "text": "x"}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4b_g", "list_given", {"issues": ["iss_4b"]}, pressed_at=f"{MON}T13:03:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{NEXT_MON}T12:00:00+09:00")
        nxt = self._run_obj(RUN, NEXT_MON)
        self.assertIn("give", nxt["needs"], f"expected give on next Monday, got needs={nxt['needs']} has={nxt['has']}")

    def test_4c_usual_receiver_change_hidden_by_today_receiver(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_4c_rc", "receiver_set", {"child": "c01", "way": "home", "date": MON, "scope": "from_date", "weekdays": ["mon"], "receive": {"kind": "alone"}}, was={"kind": "call", "who": "p01"}, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4c_td", "receiver_set", {"child": "c01", "way": "home", "date": MON, "scope": "today", "receive": {"kind": "call", "who": "p01"}}, was={"kind": "alone"}, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        run_now = self._run_obj()
        runs = [{"run": RUN, "leaves": run_now["leaves"], "van": run_now["van"]}]
        st, ans = self._send(
            "phone",
            _press("h58_4c_h", "list_handed", {"issue": "iss_4c", "date": MON, "runs": runs, "entries": _entries_from_run(run_now), "text": "x"}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_4c_g", "list_given", {"issues": ["iss_4c"]}, pressed_at=f"{MON}T13:03:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)

        self._at(f"{NEXT_MON}T12:00:00+09:00")
        nxt = self._run_obj(RUN, NEXT_MON)
        self.assertIn("give", nxt["needs"], f"expected give on next Monday, got needs={nxt['needs']} has={nxt['has']}")

    def test_5a_undo_driver_knows_creator_after_list_given(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        run0 = self._run_obj()
        runs = [{"run": RUN, "leaves": run0["leaves"], "van": run0["van"]}]
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_5a_dk", "driver_knows", {"date": MON, "runs": runs, "entries": _entries_from_run(run0), "how": "i_called"}, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "pc",
            _press("h58_5a_lg", "list_given", {"issues": ["h58_5a_dk"]}, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_5a_u", "undo", {"press": "h58_5a_dk"}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

    def test_5b_undo_driver_knows_creator_after_second_driver_knows(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        run0 = self._run_obj()
        runs = [{"run": RUN, "leaves": run0["leaves"], "van": run0["van"]}]
        gen, dv = self._day_ver()
        st, ans = self._send(
            "phone",
            _press("h58_5b_dk1", "driver_knows", {"date": MON, "runs": runs, "entries": _entries_from_run(run0), "how": "i_called"}, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "pc",
            _press("h58_5b_dk2", "driver_knows", {"issue": "h58_5b_dk1", "run": RUN, "how": "he_answered"}, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        st, ans = self._send(
            "phone",
            _press("h58_5b_u", "undo", {"press": "h58_5b_dk1"}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

    def test_6a_late_came_after_absent_refused(self) -> None:
        self._at(f"{MON}T15:00:00+09:00")
        gen, dv = self._day_ver()
        self._at(f"{MON}T15:20:00+09:00")
        st, ans = self._send(
            "pc",
            _press("h58_6a_abs", "child_absent", {"child": "c13", "date": MON}, was="none", pressed_at=f"{MON}T15:20:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((st, ans.get("result")), (200, "done"), ans)
        self._at(f"{MON}T15:30:00+09:00")
        st, ans = self._send(
            "phone",
            _press("h58_6a_came", "came", {"child": "c13", "date": MON}, was=None, line=False, pressed_at=f"{MON}T15:00:00+09:00", gen=gen, day=dv),
        )
        self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

    def test_6b_late_same_value_after_other_writer(self) -> None:
        with self.subTest("presence"):
            self._at(f"{MON}T13:00:00+09:00")
            gen, dv = self._day_ver()
            self._at(f"{MON}T13:05:00+09:00")
            _, ans = self._send("pc", _press("h58_6bp1", "child_absent", {"child": "c13", "date": MON}, was="none", pressed_at=f"{MON}T13:05:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            self._at(f"{MON}T13:10:00+09:00")
            _, ans = self._send("pc", _press("h58_6bp2", "child_back", {"child": "c13", "date": MON}, was="absent", pressed_at=f"{MON}T13:10:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            self._at(f"{MON}T13:20:00+09:00")
            _, ans = self._send("phone", _press("h58_6bp3", "child_absent", {"child": "c13", "date": MON}, was="none", line=False, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv))
            self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

        with self.subTest("stop"):
            gen, dv = self._day_ver()
            _, ans = self._send("pc", _press("h58_6bs1", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "today", "stop": "pl04"}, was="pl03", pressed_at=f"{MON}T13:21:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("pc", _press("h58_6bs2", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "today", "stop": "pl03"}, was="pl04", pressed_at=f"{MON}T13:22:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("phone", _press("h58_6bs3", "stop_set", {"child": "c13", "way": "home", "date": MON, "scope": "today", "stop": "pl05"}, was="pl03", line=False, pressed_at=f"{MON}T13:20:00+09:00", gen=gen, day=dv))
            self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

        with self.subTest("receiver"):
            gen, dv = self._day_ver()
            _, ans = self._send("pc", _press("h58_6br1", "receiver_set", {"child": "c01", "way": "home", "date": MON, "scope": "today", "receive": {"kind": "alone"}}, was={"kind": "call", "who": "p01"}, pressed_at=f"{MON}T13:23:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("pc", _press("h58_6br2", "receiver_set", {"child": "c01", "way": "home", "date": MON, "scope": "today", "receive": {"kind": "call", "who": "p01"}}, was={"kind": "alone"}, pressed_at=f"{MON}T13:24:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("phone", _press("h58_6br3", "receiver_set", {"child": "c01", "way": "home", "date": MON, "scope": "today", "receive": {"kind": "alone"}}, was={"kind": "call", "who": "p01"}, line=False, pressed_at=f"{MON}T13:20:00+09:00", gen=gen, day=dv))
            self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

        with self.subTest("ride"):
            gen, dv = self._day_ver()
            w_run = [{"child": "c13", "mode": "run", "run": RUN, "stop": "pl03", "receive": {"kind": "alone"}}]
            w_self = [{"child": "c13", "mode": "self", "run": None, "stop": "pl03", "receive": {"kind": "alone"}}]
            _, ans = self._send("pc", _press("h58_6bm1", "ride_set", {"children": ["c13"], "way": "home", "date": MON, "scope": "today", "mode": "self", "run": None}, was=w_run, pressed_at=f"{MON}T13:25:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("pc", _press("h58_6bm2", "ride_set", {"children": ["c13"], "way": "home", "date": MON, "scope": "today", "mode": "run", "run": RUN}, was=w_self, pressed_at=f"{MON}T13:26:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)
            _, ans = self._send("phone", _press("h58_6bm3", "ride_set", {"children": ["c13"], "way": "home", "date": MON, "scope": "today", "mode": "self", "run": None}, was=w_run, line=False, pressed_at=f"{MON}T13:20:00+09:00", gen=gen, day=dv))
            self.assertEqual((ans.get("result"), ans.get("code")), ("refused", "changed_since"), ans)

        with self.subTest("wanted_already_stands"):
            _, ans = self._send("phone", _press("h58_6b_ok", "child_back", {"child": "c13", "date": MON}, was="absent", line=False, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv))
            self.assertEqual(ans.get("result"), "done", ans)

    def test_6b_same_device_same_queue_and_seen_other_write(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        gen, dv = self._day_ver()
        # Same device offline queue: absent then back (same saw).
        _, ans1 = self._send("phone", _press("h58_6bq1", "child_absent", {"child": "c13", "date": MON}, was="none", line=False, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans1.get("result"), "done", ans1)
        _, ans2 = self._send("phone", _press("h58_6bq2", "child_back", {"child": "c13", "date": MON}, was="none", line=False, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans2.get("result"), "done", ans2)
        _, ans3 = self._send("phone", _press("h58_6bq3", "child_absent", {"child": "c13", "date": MON}, was="none", line=False, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans3.get("result"), "done", ans3)
        # Another device writes back, then phone refreshes saw to that version and goes offline.
        _, ans4 = self._send("pc", _press("h58_6bq4", "child_back", {"child": "c13", "date": MON}, was="absent", pressed_at=f"{MON}T13:05:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans4.get("result"), "done", ans4)
        gen2, dv2 = self._day_ver()
        _, ans5 = self._send("phone", _press("h58_6bq5", "child_absent", {"child": "c13", "date": MON}, was="none", line=False, pressed_at=f"{MON}T13:06:00+09:00", gen=gen2, day=dv2))
        self.assertEqual(ans5.get("result"), "done", ans5)

    def test_6c_go_on_and_device_ok_cannot_be_queued(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        gen, dv = self._day_ver()
        st1, _ = self._send("phone", _press("h58_6c_go", "go_on", {"level": "all", "reason": "ok"}, was=True, line=False, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv), role="keeper")
        self.assertEqual(st1, 400)
        st2, _ = self._send("phone", _press("h58_6c_do", "device_ok", {"device": "pc"}, was="waiting", line=False, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv), role="keeper")
        self.assertEqual(st2, 400)

    def test_7_van_swap_and_day_closed_after_told_observed(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        r0 = self._run_obj()
        v_old = r0["van"]
        v_new = "v1" if v_old == "v2" else "v2"
        gen, dv = self._day_ver()
        self._send("phone", _press("h58_7_h1", "list_handed", {"issue": "iss_7_1", "date": MON, "runs": [{"run": RUN, "leaves": r0["leaves"], "van": v_old}], "entries": _entries_from_run(r0), "text": "1"}, pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv))
        self._at(f"{MON}T13:01:00+09:00")
        self._send("phone", _press("h58_7_g1", "list_given", {"issues": ["iss_7_1"]}, pressed_at=f"{MON}T13:01:00+09:00", gen=gen, day=dv))
        self._at(f"{MON}T13:02:00+09:00")
        _, ans_sw = self._send("phone", _press("h58_7_sw", "run_set", {"date": MON, "kind": "time_today", "run": RUN, "van": v_new, "way": r0["way"], "leaves": r0["leaves"], "ends": r0["ends"]}, was={"van": v_old, "way": r0["way"], "leaves": r0["leaves"], "ends": r0["ends"], "cancelled": False}, pressed_at=f"{MON}T13:02:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans_sw.get("result"), "done", ans_sw)
        r1 = self._run_obj()
        self._at(f"{MON}T13:03:00+09:00")
        self._send("phone", _press("h58_7_h2", "list_handed", {"issue": "iss_7_2", "date": MON, "runs": [{"run": RUN, "leaves": r1["leaves"], "van": v_new}], "entries": _entries_from_run(r1), "text": "2"}, pressed_at=f"{MON}T13:03:00+09:00", gen=gen, day=dv))
        self._at(f"{MON}T13:04:00+09:00")
        self._send("phone", _press("h58_7_g2", "list_given", {"issues": ["iss_7_2"]}, pressed_at=f"{MON}T13:04:00+09:00", gen=gen, day=dv))
        r2 = self._run_obj()
        # Confirmed: nothing asks to call old van v_old once v_new is told.
        self.assertEqual(r2["needs"], [])

        # Closed day after a driver was told: his run stands cancelled and asks (H61-rule 14a).
        self._at(f"{MON}T13:05:00+09:00")
        _, ans_cl = self._send("phone", _press("h58_7_cl", "day_closed", {"date": MON, "state": "closed"}, was="undecided", pressed_at=f"{MON}T13:05:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans_cl.get("result"), "done", ans_cl)
        st, d_closed = self.svc.request("phone", "GET", f"/api/day/{MON}", None)
        self.assertEqual(st, 200)
        self.assertEqual([(r["run"], r["van"], r["cancelled"], r["needs"]) for r in d_closed["runs"]], [(RUN, v_new, True, ["give"])])
        self.assertEqual(d_closed["children"], [])

    def test_8_run_ver_unchanged_when_child_leaves(self) -> None:
        self._at(f"{MON}T13:00:00+09:00")
        v_before = self._run_obj()["version"]
        gen, dv = self._day_ver()
        _, ans = self._send("phone", _press("h58_8_mv", "ride_set", {"children": ["c13"], "way": "home", "date": MON, "scope": "today", "mode": "self", "run": None}, was=[{"child": "c13", "mode": "run", "run": RUN, "stop": "pl03", "receive": {"kind": "alone"}}], pressed_at=f"{MON}T13:00:00+09:00", gen=gen, day=dv))
        self.assertEqual(ans.get("result"), "done", ans)
        v_after = self._run_obj()["version"]
        self.assertEqual(v_before, v_after)

    def _h59a_tell(self, date_str: str, tag: str, minute: int = 10) -> None:
        ts_h = f"{date_str}T13:{minute:02d}:00+09:00"
        ts_g = f"{date_str}T13:{minute:02d}:30+09:00"
        self._at(ts_h)
        gen, dv = self._day_ver(date_str)
        r = self._run_obj(RUN, date_str)
        runs = [{"run": RUN, "leaves": r["leaves"], "van": r["van"]}]
        _, ans = self._send("phone", _press(f"{tag}_h", "list_handed", {"issue": f"iss_{tag}", "date": date_str, "runs": runs, "entries": _entries_from_run(r), "text": tag}, pressed_at=ts_h, gen=gen, day=dv))
        self.assertEqual(ans.get("result"), "done", ans)
        self._at(ts_g)
        _, ans = self._send("phone", _press(f"{tag}_g", "list_given", {"issues": [f"iss_{tag}"]}, pressed_at=ts_g, gen=gen, day=dv))
        self.assertEqual(ans.get("result"), "done", ans)

    def test_h59a_cases(self) -> None:
        mon1, mon2, mon3, mon4 = "2027-02-01", "2027-02-08", "2027-02-15", "2027-02-22"
        rm_c13 = {"children": ["c13"], "way": "home", "date": mon2, "scope": "from_date", "weekdays": ["mon"], "mode": "self", "run": None}
        w_c13_run = [{"child": "c13", "mode": "run", "run": RUN, "stop": "pl03", "receive": {"kind": "alone"}}]
        w_c13_self = [{"child": "c13", "mode": "self", "run": None, "stop": "pl03", "receive": {"kind": "alone"}}]

        # Case 1: removed from usual from mon2, rides mon2 today only -> mon3 asks with c13 out
        self._h59a_tell(mon1, "h59_1m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_1rm", "ride_set", rm_c13, was=w_c13_run, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_1td", "ride_set", {"children": ["c13"], "way": "home", "date": mon2, "scope": "today", "mode": "run", "run": RUN}, was=w_c13_self, pressed_at=f"{mon2}T12:01:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_1m2")
        self._at(f"{mon3}T12:00:00+09:00")
        r3 = self._run_obj(RUN, mon3)
        self.assertIn("give", r3["needs"])
        self.assertIn("c13", {e["child"] for e in r3["has"]["entries"]} - {e["child"] for e in r3["entries"]})

        # Case 2: removed from usual without exception, told -> mon3 quiet
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_2m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_2rm", "ride_set", rm_c13, was=w_c13_run, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_2m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 3: removed from usual and absent on mon2 -> mon3 asks
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_3m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_3rm", "ride_set", rm_c13, was=w_c13_run, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_3ab", "child_absent", {"child": "c13", "date": mon2}, was="none", pressed_at=f"{mon2}T12:01:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_3m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertIn("give", self._run_obj(RUN, mon3)["needs"])

        # Case 4: usual departure moves 15:50->16:20 from mon2, mon2 stays 15:50 -> mon3 asks, mon4 quiet
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_4m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_4mv", "run_set", {"date": mon2, "kind": "usual", "period": "term-2027-1", "weekday": "mon", "run": RUN, "van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40"}, was={"van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False}, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_4td", "run_set", {"date": mon2, "kind": "time_today", "run": RUN, "van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10"}, was={"van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40", "cancelled": False}, pressed_at=f"{mon2}T12:01:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_4m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertIn("give", self._run_obj(RUN, mon3)["needs"])
        self._h59a_tell(mon3, "h59_4m3")
        self._at(f"{mon4}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon4)["needs"], [])

        # Case 5: departure 16:10 on mon2 only, usual unchanged -> mon3 quiet
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_5m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_5td", "run_set", {"date": mon2, "kind": "time_today", "run": RUN, "van": "v2", "way": "home", "leaves": "16:10", "ends": "16:30"}, was={"van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False}, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_5m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 6: cancelled on mon2 only and told -> mon3 quiet; with usual time move -> mon3 asks
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_6m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_6cn", "run_set", {"date": mon2, "kind": "cancelled", "run": RUN, "van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10"}, was={"van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False}, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_6m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 6b: usual departure moves from mon2 and run cancelled on mon2 only -> mon3 asks
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_6bm1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_6bmv", "run_set", {"date": mon2, "kind": "usual", "period": "term-2027-1", "weekday": "mon", "run": RUN, "van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40"}, was={"van": "v2", "way": "home", "leaves": "15:50", "ends": "16:10", "cancelled": False}, pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_6bcn", "run_set", {"date": mon2, "kind": "cancelled", "run": RUN, "van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40"}, was={"van": "v2", "way": "home", "leaves": "16:20", "ends": "16:40", "cancelled": False}, pressed_at=f"{mon2}T12:01:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_6bm2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertIn("give", self._run_obj(RUN, mon3)["needs"])

        # Case 7: first list ever told holds stop for that day only -> asks once, then quiet
        self.tearDown(); self.setUp()
        self._at(f"{mon1}T12:00:00+09:00")
        g, d = self._day_ver(mon1)
        self.assertEqual(self._send("phone", _press("h59_7td", "stop_set", {"child": "c13", "way": "home", "date": mon1, "scope": "today", "stop": "pl05"}, was="pl03", pressed_at=f"{mon1}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon1, "h59_7m1")
        self._at(f"{mon2}T12:00:00+09:00")
        self.assertIn("give", self._run_obj(RUN, mon2)["needs"])
        self._h59a_tell(mon2, "h59_7m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 8: guest on mon2 only -> mon3 quiet
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_8m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_8g", "ride_set", {"children": ["c02"], "way": "home", "date": mon2, "scope": "today", "mode": "run", "run": RUN}, was=[{"child": "c02", "mode": "run", "run": "mon-r08", "stop": "pl02", "receive": {"kind": "call", "who": "p02g"}}], pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_8m2")
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 9: two lists told on mon2, second after exception undone -> mon3 quiet
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_9m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_9td", "stop_set", {"child": "c13", "way": "home", "date": mon2, "scope": "today", "stop": "pl05"}, was="pl03", pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_9m2a", 10)
        self._at(f"{mon2}T13:15:00+09:00")
        self.assertEqual(self._send("phone", _press("h59_9u", "undo", {"press": "h59_9td"}, pressed_at=f"{mon2}T13:15:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._h59a_tell(mon2, "h59_9m2b", 20)
        self._at(f"{mon3}T12:00:00+09:00")
        self.assertEqual(self._run_obj(RUN, mon3)["needs"], [])

        # Case 10: withdrawn list on mon2 counts for nothing on mon3 (even after offline list_given)
        self.tearDown(); self.setUp()
        self._h59a_tell(mon1, "h59_10m1")
        self._at(f"{mon2}T12:00:00+09:00")
        g, d = self._day_ver(mon2)
        self.assertEqual(self._send("phone", _press("h59_10mv", "stop_set", {"child": "c13", "way": "home", "date": mon2, "scope": "from_date", "weekdays": ["mon"], "stop": "pl04"}, was="pl03", pressed_at=f"{mon2}T12:00:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._at(f"{mon2}T13:10:00+09:00")
        g, d = self._day_ver(mon2)
        r2 = self._run_obj(RUN, mon2)
        self.assertEqual(self._send("phone", _press("h59_10h", "list_handed", {"issue": "iss_h59_10", "date": mon2, "runs": [{"run": RUN, "leaves": r2["leaves"], "van": r2["van"]}], "entries": _entries_from_run(r2), "text": "x"}, pressed_at=f"{mon2}T13:10:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_10w", "list_withdrawn", {"issues": ["iss_h59_10"]}, pressed_at=f"{mon2}T13:11:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self.assertEqual(self._send("phone", _press("h59_10g", "list_given", {"issues": ["iss_h59_10"]}, line=False, pressed_at=f"{mon2}T13:12:00+09:00", gen=g, day=d))[1].get("result"), "done")
        self._at(f"{mon3}T12:00:00+09:00")
        r3 = self._run_obj(RUN, mon3)
        self.assertIn("give", r3["needs"])
        self.assertEqual(r3["has"]["from_date"], mon1)

    def test_h59a_run_missing_skips_withdrawn(self) -> None:
        from studio.rules import run_missing_for_ride
        before = {
            "children": [],
            "runs": [{"run": RUN, "van": "v2", "has": None}],
            "issues": [{"issue": "w1", "handed_at": f"{MON}T12:00:00+09:00", "given_at": None, "withdrawn_at": f"{MON}T12:01:00+09:00", "known": [], "entries": [{"run": RUN, "child": "c13"}]}],
        }
        self.assertFalse(run_missing_for_ride(before, {"runs": []}, RUN))


class TestH58Fake(_H58Mixin, unittest.TestCase):
    kind = "fake"

    def setUp(self) -> None:
        self.svc = FakeService(schema=load_schema())
        self.svc.reset(_load_academy(), f"{MON}T12:00:00+09:00")

    def _at(self, ts: str) -> None:
        self.svc.at(ts)

    def _usual_ride_to_days(self, child_id: str) -> list[str | None]:
        return [r["to"] for r in self.svc._academy["usual_rides"] if r["child"] == child_id]

    def _known_vans(self, issue_id: str) -> list[str]:
        iss = next(i for i in self.svc._issues if i["issue"] == issue_id)
        return [k["van"] for k in iss["known"]]


class TestH58Real(_H58Mixin, unittest.TestCase):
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
        load_academy(self.admin_dsn, _load_academy(), clear=True)
        self.cluster.set_clock(f"{MON}T12:00:00+09:00")
        self.svc = StoreService(self.svc_dsn, schema=self.schema, long_poll_timeout=1.0)

    def tearDown(self) -> None:
        self.svc.close()

    def _at(self, ts: str) -> None:
        self.cluster.set_clock(ts)

    def _usual_ride_to_days(self, child_id: str) -> list[str | None]:
        with db.connect(self.admin_dsn) as conn:
            rows = conn.query(
                "SELECT to_day::text FROM app.usual_ride WHERE child_id = $1 AND superseded_at IS NULL ORDER BY seq",
                [child_id],
            )
        return [r[0] for r in rows]

    def _known_vans(self, issue_id: str) -> list[str]:
        with db.connect(self.admin_dsn) as conn:
            rows = conn.query(
                "SELECT vehicle_id FROM app.driver_known WHERE issue_id = $1 ORDER BY seq",
                [issue_id],
            )
        return [r[0] for r in rows]


class TestH58Copies(unittest.TestCase):
    def _make_store_and_settings(self, tmp: Path) -> tuple[dict[str, Any], copies.LocalCopyStore]:
        work_dir = tmp / "work"
        copy_dir = tmp / "copies"
        data_dir = tmp / "data"
        work_dir.mkdir()
        copy_dir.mkdir()
        data_dir.mkdir()
        settings = {
            "data_dir": str(data_dir),
            "container": "test-pg",
            "copy_place": str(copy_dir),
            "recipients": [str(tmp / "dummy.pub")],
            "work_dir": str(work_dir),
            "must_not_undo_path": str(copy_dir / "must-not-undo.jsonl"),
        }
        return settings, copies.LocalCopyStore(copy_dir)

    def test_9_missing_data_subdir_is_empty_without_skip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "files"
            skip: dict[str, int] = {}
            self.assertEqual(copies._walk_data_subdir(missing, validate_prefix="files", skip_bad=skip), [])
            self.assertEqual(skip, {})
            self.assertEqual(copies._walk_data_subdir(missing, validate_prefix="files", skip_bad=None), [])

    def test_9_tidy_keeps_newest_partial_when_day_has_no_whole(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            settings, store = self._make_store_and_settings(Path(td))
            now = datetime(2027, 2, 20, 3, 0, tzinfo=timezone.utc)
            items = []
            # 7 whole copies on recent days (protect threshold met)
            for i in range(7):
                dt = now - timedelta(hours=i + 1)
                name = f"{dt.strftime('%Y%m%dT%H%M%SZ')}-00000{i}-db.tar.zst.gpg"
                items.append({"name": name, "at": dt, "seq": i, "kind": "db", "whole": True})
            # Day 5 days ago: only two partial copies
            d_partial = now - timedelta(days=5)
            p_old = d_partial.replace(hour=1, minute=0)
            p_new = d_partial.replace(hour=5, minute=0)
            p_old_name = f"{p_old.strftime('%Y%m%dT%H%M%SZ')}-000010-db.tar.zst.gpg"
            p_new_name = f"{p_new.strftime('%Y%m%dT%H%M%SZ')}-000011-db.tar.zst.gpg"
            items.append({"name": p_new_name, "at": p_new, "seq": 11, "kind": "db", "whole": False})
            items.append({"name": p_old_name, "at": p_old, "seq": 10, "kind": "db", "whole": False})
            # Day 6 days ago: newer partial + older whole -> keep whole only
            d_both = now - timedelta(days=6)
            b_whole = d_both.replace(hour=1, minute=0)
            b_part = d_both.replace(hour=5, minute=0)
            b_whole_name = f"{b_whole.strftime('%Y%m%dT%H%M%SZ')}-000012-db.tar.zst.gpg"
            b_part_name = f"{b_part.strftime('%Y%m%dT%H%M%SZ')}-000013-db.tar.zst.gpg"
            items.append({"name": b_part_name, "at": b_part, "seq": 13, "kind": "db", "whole": False})
            items.append({"name": b_whole_name, "at": b_whole, "seq": 12, "kind": "db", "whole": True})
            items.sort(key=lambda x: (x["at"], x["seq"]), reverse=True)

            deleted: list[str] = []
            orig_del = store.delete_archive
            store.delete_archive = lambda n: deleted.append(n)  # type: ignore[method-assign]
            from unittest import mock

            with mock.patch.object(copies, "_inspect_archives", return_value=(items, [], {})), \
                 mock.patch.object(copies, "_read_state", return_value={}):
                res = copies._tidy_copies_unlocked(settings, now=now, store=store)
            store.delete_archive = orig_del  # type: ignore[method-assign]

            self.assertTrue(res["ok"])
            self.assertIn(p_old_name, deleted)
            self.assertNotIn(p_new_name, deleted, "newest partial copy on partial-only day must be kept")
            self.assertIn(b_part_name, deleted, "partial copy on day with whole copy must be dropped")
            self.assertNotIn(b_whole_name, deleted, "whole copy on day with both must be kept")


if __name__ == "__main__":
    unittest.main()
