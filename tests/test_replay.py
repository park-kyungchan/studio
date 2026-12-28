"""Tests for studio.fake.replay using invented runs and every edge-case trap."""

from __future__ import annotations

import hashlib
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from studio.fake import replay as replay_mod
from studio.fake.replay import main as replay_main
from studio.fake.replay import replay


def _hashes(value: str) -> list[str]:
    raw = value.encode("utf-8")
    return [
        hashlib.sha256(raw).hexdigest(),
        hashlib.sha256(raw).hexdigest()[:12],
        hashlib.sha1(raw).hexdigest(),
        hashlib.md5(raw).hexdigest(),
    ]


def _assert_no_leak(
    testcase: unittest.TestCase,
    payload: str,
    secrets: list[str],
) -> None:
    for secret in secrets:
        testcase.assertNotIn(secret, payload)
        for digest in _hashes(secret):
            testcase.assertNotIn(digest, payload)


class ReplayTests(unittest.TestCase):
    def test_baseline_last_vs_often_and_quiet_write(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")
        m3 = (2027, 1, 18, "월")
        m4 = (2027, 1, 25, "월")
        m5 = (2027, 2, 1, "월")

        # 가온: M1(900), M2(900), M3(960) -> in last: none; in often: 960 (latest of 3)
        # 누리: M1(900), M2(900), M3(900), M4(900) -> in both: 900
        # 다솔: M4(900) only -> in last: 900; in often: absent (only 1 of 4)
        runs = {
            (m1, 900, "1"): [(840, "TXT_M1_A", {"가온", "누리"})],
            (m2, 900, "1"): [(840, "TXT_M2_A", {"가온", "누리"})],
            (m3, 900, "1"): [(840, "TXT_M3_A", {"누리"})],
            (m3, 960, "2"): [(900, "TXT_M3_B", {"가온"})],
            (m4, 900, "1"): [(840, "TXT_M4_A", {"누리", "다솔"})],
            # On M5, 900 matches M4 exactly (quiet although wrote!).
            (m5, 900, "1"): [(840, "TXT_M5_A", {"누리", "다솔"})],
            # On M5, 960 has 가온 (in `often`, not in `last`!).
            (m5, 960, "2"): [(900, "TXT_M5_B", {"가온"})],
        }

        res_last = replay(runs, [m5], "last")
        res_often = replay(runs, [m5], "often")

        d_last = res_last["days"][0]
        d_often = res_often["days"][0]

        # In `last`, 900 matched M4 exactly -> quiet_although_wrote >= 1, no ride_set needed for 900.
        self.assertEqual(d_last["asking"]["quiet_although_wrote"], 1)
        self.assertEqual(d_last["lists"]["exact"], 2)
        self.assertEqual(d_last["lists"]["mismatch"], 0)
        # In `last`, 960 wasn't in M4 -> extra_run via run_set + ride_set for 가온.
        self.assertEqual(d_last["presses"]["by_kind"].get("run_set"), 1)
        self.assertEqual(d_last["presses"]["by_kind"].get("ride_set"), 1)
        self.assertEqual(d_last["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d_last["next_same_weekday"]["runs_changed"], 0)

        # In `often`, 960 IS in baseline (union of last 4 Mondays) and 가온 IS on 960,
        # while 다솔 is NOT in `often` (only 1 of 4 Mondays) -> 다솔 must be added via ride_set.
        self.assertEqual(d_often["presses"]["by_kind"].get("run_set", 0), 0)
        self.assertEqual(d_often["presses"]["by_kind"].get("ride_set"), 1)
        self.assertEqual(d_often["lists"]["exact"], 2)
        self.assertEqual(d_often["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d_often["next_same_weekday"]["runs_changed"], 0)

        secrets = ["가온", "누리", "다솔", "TXT_M1_A", "TXT_M5_B"]
        _assert_no_leak(self, json.dumps(res_last, ensure_ascii=False), secrets)
        _assert_no_leak(self, json.dumps(res_often, ensure_ascii=False), secrets)

    def test_absent_then_back_and_move_disambiguation(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "BASE_1", {"아름", "바다", "하늘"})],
            (m1, 960, "2"): [(900, "BASE_2", {"나래"})],
            # On M2:
            # - 아름 dropped at 840 and returns at 860 -> child_absent then child_back.
            # - 바다 dropped from 900 at 840, but appears in final list of 960 -> ride_set (NOT absent!).
            (m2, 900, "1"): [
                (840, "V1_1", {"하늘"}),
                (860, "V2_1", {"하늘", "아름"}),
            ],
            (m2, 960, "2"): [
                (900, "V1_2", {"나래", "바다"}),
            ],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]
        by_kind = d["presses"]["by_kind"]

        self.assertEqual(by_kind.get("child_absent"), 1)  # 아름 only, NOT 바다
        self.assertEqual(by_kind.get("child_back"), 1)  # 아름 returns
        self.assertEqual(by_kind.get("ride_set"), 1)  # 바다 moved to 960 at 840
        self.assertEqual(d["lists"]["exact"], 3)
        self.assertEqual(d["lists"]["mismatch"], 0)
        self.assertEqual(d["non_done"]["total"], 0)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d["next_same_weekday"]["runs_changed"], 0)

        # Verify press sum invariants and names_typed.
        acks = by_kind.get("list_given", 0) + by_kind.get("driver_knows", 0)
        self.assertEqual(d["presses"]["total_with_acks"] - d["presses"]["total_without_acks"], acks)
        self.assertEqual(d["presses"]["names_typed"], 1 + 2 + 2)

    def test_batched_ride_set_and_child_new(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"기쁨"})],
            # On M2, two brand-new children appear together on 900 -> 2x child_new, 1x batched ride_set.
            (m2, 900, "1"): [(840, "T1", {"기쁨", "새롬", "초롱"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]
        by_kind = d["presses"]["by_kind"]

        self.assertEqual(by_kind.get("child_new"), 2)
        self.assertEqual(by_kind.get("ride_set"), 1)
        self.assertEqual(d["lists"]["exact"], 1)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d["next_same_weekday"]["new_children_on_runs"], 0)

    def test_moved_run_and_extra_run(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"다정", "민들레"})],
            # On M2: 900 moved to 915 (same van, same children), plus brand-new extra run at 1020.
            (m2, 915, "1"): [(840, "T1", {"다정", "민들레"})],
            (m2, 1020, "2"): [(960, "T2", {"솔잎"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["presses"]["by_kind"].get("run_set"), 2)
        self.assertEqual(d["lists"]["exact"], 2)
        self.assertEqual(d["lists"]["mismatch"], 0)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d["next_same_weekday"]["runs_changed"], 0)

    def test_child_in_two_runs_mismatch_and_stale(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"구름", "달빛"})],
            (m1, 960, "2"): [(900, "B2", {"별빛"})],
            # On M2, 구름 stands in BOTH final runs 900 and 960.
            (m2, 900, "1"): [(840, "T1", {"구름", "달빛"})],
            (m2, 960, "2"): [(900, "T2", {"별빛", "구름"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["unexpressible"].get("child_in_two_runs"), 1)
        self.assertEqual(d["lists"]["exact"], 1)
        self.assertEqual(d["lists"]["mismatch"], 1)
        self.assertEqual(d["lists"]["mismatch_by_cause"].get("child_in_two_runs"), 1)
        self.assertEqual(d["lists"]["missing_children"], 1)
        self.assertGreaterEqual(d["non_done"]["by_result_code"].get("stale:entries_changed", 0), 1)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)

        _assert_no_leak(self, json.dumps(res, ensure_ascii=False), ["구름", "달빛", "별빛", "T1", "T2"])

    def test_list_after_departure_and_run_over(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"노을"})],
            (m1, 960, "2"): [(900, "B2", {"산들"})],
            # 900 edited at 905 (gone window: accepted, still counted as list_after_departure).
            (m2, 900, "1"): [(905, "T1", {"노을"})],
            # 960 edited at 985 (over window: 960+20=980 -> ride_set refused run_over).
            (m2, 960, "2"): [(985, "T2", {"산들", "여울"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["unexpressible"].get("list_after_departure"), 2)
        self.assertGreaterEqual(d["non_done"]["by_result_code"].get("refused:run_over", 0), 1)
        self.assertGreaterEqual(d["non_done"]["by_result_code"].get("stale:entries_changed", 0), 1)
        self.assertEqual(d["lists"]["mismatch_by_cause"].get("press_refused:run_over"), 1)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)

    def test_unknown_van_resolution_collision_and_third_van(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"해솔"})],
            (m1, 930, "2"): [(870, "B2", {"푸름"})],
            # 900 None resolves to v1 from M1.
            (m2, 900, None): [(840, "T1", {"해솔"})],
            # 930 has BOTH known "2" and None -> collision, None gets v3.
            (m2, 930, "2"): [(870, "T2A", {"푸름"})],
            (m2, 930, None): [(870, "T2B", {"한결"})],
            # 1020 None has no earlier same weekday at 1020 -> third van v3.
            (m2, 1020, None): [(960, "T3", {"소망"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["van_resolution"].get("unknown_van_resolved_from_earlier"), 1)
        self.assertEqual(d["unexpressible"].get("unknown_van_collision"), 1)
        self.assertEqual(d["unexpressible"].get("unknown_van_third"), 1)
        self.assertEqual(d["lists"]["exact"], 4)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)

    def test_late_change_sends_driver_knows(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"은하", "미르"})],
            # Change at 890 (10 minutes before 900 departure -> inside 20 min window).
            (m2, 900, "1"): [(890, "T1", {"은하"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["presses"]["by_kind"].get("driver_knows"), 1)
        self.assertEqual(d["asking"]["after_presses"], 1)
        self.assertEqual(d["asking"]["after_handover"], 0)
        self.assertEqual(d["asking"]["still_asked_until_departure"], 0)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)

    def test_extra_run_quiet_and_stale_handover_still_asks_until_departure(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 900, "1"): [(840, "B1", {"예솔", "재민"})],
            (m1, 960, "2"): [(900, "B2", {"하람"})],
            # Extra run written at 900 (well before 1020 - 20 = 1000) and given -> stays quiet.
            (m2, 1020, "2"): [(900, "T_EXTRA", {"도담"})],
            # 900 written unchanged at 840 (quiet).
            (m2, 900, "1"): [(840, "T_900", {"예솔", "재민"})],
            # 960 adds new child 세아 AND double-run child 재민: ride_set updates 960 to
            # {하람, 세아}, list_handed with {하람, 세아, 재민} returns stale, so 960 keeps
            # asking `give` until departure.
            (m2, 960, "2"): [(900, "T_960", {"하람", "세아", "재민"})],
        }

        res = replay(runs, [m2], "last")
        d = res["days"][0]

        self.assertEqual(d["asking"]["after_handover"], 1)
        self.assertEqual(d["asking"]["still_asked_until_departure"], 1)
        self.assertIn("give", d["asking"]["still_asked_by_code"])
        self.assertGreaterEqual(d["non_done"]["by_result_code"].get("stale:entries_changed", 0), 1)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)

    def test_exception_isolated_to_day_and_never_leaks_message(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")
        m3 = (2027, 1, 18, "월")

        runs = {
            (m1, 900, "1"): [(840, "SECRET_TEXT_ONE", {"SECRET_CHILD_ALPHA"})],
            (m2, 900, "1"): [(840, "SECRET_TEXT_TWO", {"SECRET_CHILD_ALPHA"})],
            (m3, 900, "1"): [(840, "SECRET_TEXT_THREE", {"SECRET_CHILD_BETA"})],
        }

        orig_get_day = replay_mod._DayRunner.get_day
        calls = {"m2_boom": False}

        def flaky_get_day(self_runner, target_date=None):
            if self_runner.date_str == "2027-01-11" and not calls["m2_boom"]:
                calls["m2_boom"] = True
                raise RuntimeError("SECRET_CHILD_ALPHA SECRET_TEXT_TWO BOOM")
            return orig_get_day(self_runner, target_date)

        with mock.patch.object(replay_mod._DayRunner, "get_day", flaky_get_day):
            res = replay(runs, [m2, m3], "last")

        self.assertEqual(res["day_count"], 2)
        d_m2, d_m3 = res["days"]
        self.assertEqual(d_m2["exceptions"], {"RuntimeError@day_setup": 1})
        self.assertEqual(d_m3["exceptions"], {})
        self.assertEqual(d_m3["lists"]["exact"], 1)

        dumped = json.dumps(res, ensure_ascii=False)
        _assert_no_leak(
            self,
            dumped,
            ["SECRET_CHILD_ALPHA", "SECRET_CHILD_BETA", "SECRET_TEXT_TWO", "BOOM"],
        )

    def test_invalid_inputs_and_edge_cases(self) -> None:
        m1 = (2027, 1, 4, "월")
        with self.assertRaises(ValueError) as ctx:
            replay({}, [m1], "SECRET_BAD_BASELINE")
        _assert_no_leak(self, str(ctx.exception), ["SECRET_BAD_BASELINE"])
        with self.assertRaises(ValueError) as ctx2:
            replay({}, [m1], "last", handing="SECRET_BAD_HANDING")
        _assert_no_leak(self, str(ctx2.exception), ["SECRET_BAD_HANDING"])

        runs = {
            (m1, -5, "1"): [(840, "BAD_MIN", {"비밀아이"})],
            (m1, 900, "1"): [],
            (m1, 960, "2"): [(1500, "BAD_WRITE", {"비밀아이2"})],
        }
        res = replay(runs, [m1], "last")
        d = res["days"][0]
        self.assertGreaterEqual(d["unexpressible"].get("minute_out_of_range", 0), 2)
        self.assertGreaterEqual(d["unexpressible"].get("no_versions", 0), 1)
        _assert_no_leak(
            self,
            json.dumps(res, ensure_ascii=False),
            ["비밀아이", "비밀아이2", "BAD_MIN", "BAD_WRITE"],
        )

    def test_waves_batches_handover_and_groups_driver_knows_by_van(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        # Three runs all modified within 10 minutes of 890 (890, 894, 899):
        # - 900 (v1) and 905 (v1) share van v1 and are inside 20 min of departure.
        # - 910 (v2) is on van v2 and is inside 20 min of departure.
        # One wave -> 1 list_handed, 1 list_given, 2 driver_knows (once per van).
        runs = {
            (m1, 900, "1"): [(840, "B1", {"가온"})],
            (m1, 905, "1"): [(840, "B2", {"누리"})],
            (m1, 910, "2"): [(840, "B3", {"다솔"})],
            (m2, 900, "1"): [(890, "W1", {"가온", "새봄"})],
            (m2, 905, "1"): [(894, "W2", {"누리", "초롱"})],
            (m2, 910, "2"): [(899, "W3", {"다솔", "하늘"})],
        }

        res_each = replay(runs, [m2], "last", handing="each")
        res_waves = replay(runs, [m2], "last", handing="waves")

        # Existing top-level keys preserved.
        self.assertEqual(set(res_each.keys()), {"baseline", "day_count", "days", "total"})
        self.assertEqual(set(res_waves.keys()), {"baseline", "day_count", "days", "total"})

        d_each = res_each["days"][0]
        d_waves = res_waves["days"][0]

        self.assertEqual(d_each["presses"]["by_kind"].get("list_handed"), 3)
        self.assertEqual(d_each["presses"]["by_kind"].get("list_given"), 3)
        self.assertEqual(d_each["presses"]["by_kind"].get("driver_knows"), 3)

        self.assertEqual(d_waves["presses"]["by_kind"].get("list_handed"), 1)
        self.assertEqual(d_waves["presses"]["by_kind"].get("list_given"), 1)
        self.assertEqual(d_waves["presses"]["by_kind"].get("driver_knows"), 2)
        self.assertEqual(d_waves["presses"]["names_typed"], d_each["presses"]["names_typed"])
        self.assertEqual(d_waves["asking"]["left_while_asking"], 0)
        self.assertEqual(d_waves["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d_waves["exceptions"], {})

        _assert_no_leak(
            self,
            json.dumps(res_waves, ensure_ascii=False),
            ["가온", "누리", "다솔", "새봄", "초롱", "하늘", "W1", "W2", "W3"],
        )

    def test_waves_counts_separate_waves_and_left_while_asking(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 845, "1"): [(800, "B1", {"아름"})],
            (m1, 900, "2"): [(840, "B2", {"바다"})],
            (m1, 960, "2"): [(900, "B3", {"하늘"})],
            # Wave 1: 840 (845 departs at 845!) and 848 (900). At 848, 845 has already left
            # while still asking -> left_while_asking == 1.
            (m2, 845, "1"): [(840, "T1", {"아름", "별빛"})],
            (m2, 900, "2"): [(848, "T2", {"바다", "달빛"})],
            # Wave 2 (> 10 min after 840): 860 (960).
            (m2, 960, "2"): [(860, "T3", {"하늘", "구름"})],
        }

        res_waves = replay(runs, [m2], "last", handing="waves")
        d = res_waves["days"][0]

        self.assertEqual(d["presses"]["by_kind"].get("list_handed"), 2)
        self.assertEqual(d["presses"]["by_kind"].get("list_given"), 2)
        self.assertEqual(d["asking"]["left_while_asking"], 1)
        self.assertEqual(d["next_same_weekday"]["rides_changed"], 0)
        self.assertEqual(d["exceptions"], {})

    def test_each_mode_counts_left_while_asking(self) -> None:
        m1 = (2027, 1, 4, "월")
        m2 = (2027, 1, 11, "월")

        runs = {
            (m1, 845, "1"): [(800, "B1", {"바다"})],
            (m1, 850, "2"): [(805, "B2", {"아름"})],
            # Run 850 is handed over at 810, then earlier run 845 moves 아름 off run 850
            # at 842 (since 845 < 850, 845 is primary_final_run for 아름). Default `each`
            # mode only hands over 845, so 850 is still asking at 849:59 -> left_while_asking == 1.
            (m2, 850, "2"): [(810, "T1", {"아름"})],
            (m2, 845, "1"): [(842, "T2", {"아름", "바다"})],
        }

        res_each = replay(runs, [m2], "last", handing="each")
        d = res_each["days"][0]
        self.assertEqual(d["asking"]["left_while_asking"], 1)
        self.assertEqual(res_each["total"]["asking"]["left_while_asking"], 1)
        self.assertEqual(d["exceptions"], {})

    def test_demo_cli_prints_counts_only_without_names(self) -> None:
        buf_out = io.StringIO()
        buf_err = io.StringIO()
        with redirect_stdout(buf_out), redirect_stderr(buf_err):
            code = replay_main(["--demo"])
        self.assertEqual(code, 0)
        self.assertEqual(buf_err.getvalue(), "")
        stdout = buf_out.getvalue()
        parsed = json.loads(stdout)
        self.assertIn("last", parsed)
        self.assertIn("often", parsed)
        for mode in ("last", "often"):
            self.assertIn("each", parsed[mode])
            self.assertIn("waves", parsed[mode])
            for handing in ("each", "waves"):
                block = parsed[mode][handing]
                self.assertEqual(block["total"]["next_same_weekday"]["rides_changed"], 0)
                self.assertEqual(block["total"]["exceptions"], {})

        # Ensure none of the demo's invented child names or texts appear in stdout.
        demo_runs, _ = replay_mod._demo_runs()
        secrets: list[str] = []
        for versions in demo_runs.values():
            for _, text, names in versions:
                secrets.extend(names)
                if text and text != "list":
                    secrets.append(text)
        _assert_no_leak(self, stdout, sorted(set(secrets)))


if __name__ == "__main__":
    unittest.main()
