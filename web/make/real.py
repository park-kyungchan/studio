"""The database behind web/make/real.mjs: a throwaway PostgreSQL (tests/pg.py) with the invented academy of the contract on TODAY'S weekday.

Its clock runs, so the runs of the invented Monday are laid between now and midnight in Seoul, in their own order: the first leaves in 40 minutes.
With two arguments, <academy.json> <weekday>, it is that academy instead (practice/first.js), and that weekday changes places with today's.
Prints one line of JSON with the two addresses of the database, then waits until its standard input ends and takes everything away.
"""
import json, os, sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from studio.app_host import host_login_add  # noqa: E402
from tests.load_academy import DEFAULT_ACADEMY_PATH, apply_migration, load_academy  # noqa: E402
from tests.pg import Cluster  # noqa: E402

TERM, MODEL = "term-2027-1", "mon"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TOO_LATE = 3  # the exit code by which make/real.mjs knows that the vans of an afternoon no longer fit before midnight in Seoul


def minute(hhmm): return int(hhmm[:2]) * 60 + int(hhmm[3:])


def clock_for(runs, now):
    """The afternoon of these runs laid between now and midnight: a function from a minute of theirs to a minute of today."""
    first, last = min(minute(r["leaves"]) for r in runs), max(minute(r["ends"]) for r in runs)
    start = now.hour * 60 + now.minute + 40
    scale = min(1.0, (23 * 60 + 55 - start) / (last - first))
    if scale < 0.4:
        raise SystemExit(TOO_LATE)
    return lambda hhmm: (lambda m: f"{m // 60:02d}:{m % 60:02d}")(round(start + (minute(hhmm) - first) * scale))


def given_today(a, model, now):
    today, begun = DAYS[now.weekday()], (now.date() - timedelta(days=60)).isoformat()
    swap = lambda d: today if d == model else model if d == today else d
    at = clock_for([r for r in a["runs"] if r["weekday"] == model], now)
    a["periods"] = [{**p, "spans": [{"from": begun, "to": None}]} for p in a["periods"]]
    a["closed_days"], a["devices"] = [], []
    a["runs"] = [{**r, "from": begun, "weekday": swap(r["weekday"]), **({"leaves": at(r["leaves"]), "ends": at(r["ends"])} if r["weekday"] == model else {})} for r in a["runs"]]
    a["usual_rides"] = [{**r, "from": begun, "weekday": swap(r["weekday"])} for r in a["usual_rides"]]
    a["weekday_states"] = [{**w, "weekday": swap(w["weekday"])} for w in a["weekday_states"]]
    for e in a["enrolments"]:
        e["joined"] = begun
        e["terms"] = [{**t, "from": begun, "weekdays": t["weekdays"] and [swap(d) for d in t["weekdays"]]} for t in e["terms"]]
    return a, now.date().isoformat()


def academy_today(now):
    a = json.loads(DEFAULT_ACADEMY_PATH.read_text(encoding="utf-8"))
    today, weekday = now.date().isoformat(), DAYS[now.weekday()]
    begun = (now.date() - timedelta(days=60)).isoformat()
    runs = [r for r in a["runs"] if r["period"] == TERM and r["weekday"] == MODEL]
    at = clock_for(runs, now)
    a["periods"] = [{"period": TERM, "title": "invented", "spans": [{"from": begun, "to": None}], "active": True, "copied_from": None}]
    a["closed_days"] = []
    a["runs"] = [{**r, "weekday": weekday, "leaves": at(r["leaves"]), "ends": at(r["ends"]), "from": begun} for r in runs]
    a["usual_rides"] = [{**r, "weekday": weekday, "from": begun, "to": None, "at": None} for r in a["usual_rides"] if r["period"] == TERM and r["weekday"] == MODEL]
    a["weekday_states"] = [{"weekday": weekday, "in": "usual", "home": "usual"}]
    a["devices"] = []  # they come through the door, like hers
    for e in a["enrolments"]:
        e["joined"] = begun
        e["terms"] = [{**t, "from": begun, "to": None, "weekdays": [weekday] if t["weekdays"] and MODEL in t["weekdays"] else t["weekdays"]} for t in e["terms"][-1:]]
    return a, today


if __name__ == "__main__":
    seoul = datetime.fromisoformat(os.environ["STUDIO_REAL_AT"]) if "STUDIO_REAL_AT" in os.environ else datetime.now(ZoneInfo("Asia/Seoul"))  # a check sets the hour
    academy, today = given_today(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")), sys.argv[2], seoul) if len(sys.argv) > 2 else academy_today(seoul)  # before anything is started
    cluster = Cluster()
    try:
        admin = cluster.start()
        apply_migration(admin)
        service = load_academy(admin, academy)
        host_login_add(admin, "sister@example.test", "u01", "head")
        host_login_add(admin, "keeper@example.test", "u02", "keeper")
        print(json.dumps({"admin": admin, "service": service, "today": today}), flush=True)
        sys.stdin.read()
    finally:
        cluster.stop()
