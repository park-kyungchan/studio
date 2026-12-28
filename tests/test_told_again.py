"""What the driver was known to know ends when he is told something else (design 4.4, "Settled")."""

import json
import unittest
from pathlib import Path

from studio.contract.check import load_schema
from studio.fake.service import Service

ACADEMY = Path(__file__).resolve().parents[1] / "studio/contract/invented/academy.json"
DAY = "2027-02-08"
RUN = "mon-r10"  # leaves 15:50


class ToldAgain(unittest.TestCase):
    def setUp(self) -> None:
        self.service = Service(schema=load_schema())
        self.service.reset(json.loads(ACADEMY.read_text()), f"{DAY}T12:00:00+09:00")
        self.now = f"{DAY}T12:00:00+09:00"
        self.count = 0

    def at(self, clock: str) -> None:
        self.now = f"{DAY}T{clock}:00+09:00"
        self.service.at(self.now)

    def press(self, action: str, body: dict, was: object = None) -> str:
        self.count += 1
        press = f"told{self.count}"
        _, answer = self.service.request("phone", "POST", "/api/press", {
            "press": press, "action": action, "input": body, "saw": {"gen": 1, "day": 0}, "was": was,
            "proposal": None, "line": True, "pressed_at": self.now, "clock_off": 0,
        })
        self.assertEqual(answer.get("result"), "done", answer)
        return press

    def run_view(self) -> dict:
        _, day = self.service.request("phone", "GET", f"/api/day/{DAY}", None)
        return next(run for run in day["runs"] if run["run"] == RUN)

    def tell(self) -> str:
        run, issue = self.run_view(), f"issue{self.count}"
        entries = []
        for entry in run["entries"]:
            receive = {"kind": entry["receive"]["kind"]}
            if receive["kind"] == "call":
                receive["who"] = entry["receive"]["who"]["id"]
            stop = entry["stop"] and entry["stop"]["id"]
            entries.append({"child": entry["child"], "run": RUN, "stop": stop, "receive": receive})
        runs = [{"run": RUN, "leaves": run["leaves"], "van": run["van"]}]
        self.press("list_handed", {"issue": issue, "date": DAY, "runs": runs, "entries": entries, "text": "x"})
        self.press("list_given", {"issues": [issue]})
        return issue

    def test_known_text_is_open_again_after_another_text(self) -> None:
        first = self.tell()
        self.press("driver_knows", {"issue": first, "run": RUN, "how": "he_answered"})
        self.at("15:35")
        absent = self.press("child_absent", {"child": "c13", "date": DAY}, "none")
        self.tell()
        self.at("15:40")
        self.press("undo", {"press": absent})
        again = self.tell()
        self.assertIn("ask_driver", self.run_view()["needs"])
        self.assertNotIn("give", self.run_view()["needs"])
        self.press("driver_knows", {"issue": again, "run": RUN, "how": "he_answered"})
        self.assertNotIn("ask_driver", self.run_view()["needs"])


if __name__ == "__main__":
    unittest.main()
