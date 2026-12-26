import ctypes
import hashlib
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from contextlib import suppress
from pathlib import Path

from studio.cli import init_schema
from studio.db import connect
from studio.parse import READER_TMP_DIR

_REPO_ROOT = Path(__file__).resolve().parent.parent
_HEX = set("0123456789abcdef")
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_NONBLOCK = 0x00000800
_IN_CLOEXEC = 0x00080000
_BULK_FILES = 250
_CORE_RAW_TABLES = (
    "import",
    "not_kept",
    "file",
    "sheet",
    "sheet_col",
    "cell",
    "look_file",
    "look_table",
    "look_finding",
    "look_stat",
)
_RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
    'Target="xl/workbook.xml"/>'
    "</Relationships>"
)


class _WatcherUnavailable(RuntimeError):
    pass


class _InotifyWatcher:
    """Minimal Linux inotify wrapper to hold child processes deterministically."""

    def __init__(self) -> None:
        try:
            libc = ctypes.CDLL("libc.so.6", use_errno=True)
        except OSError as exc:
            raise _WatcherUnavailable(f"libc unavailable: {exc}") from exc
        if not (hasattr(libc, "inotify_init1") and hasattr(libc, "inotify_add_watch")):
            raise _WatcherUnavailable("inotify syscalls unavailable")
        libc.inotify_init1.argtypes = [ctypes.c_int]
        libc.inotify_init1.restype = ctypes.c_int
        libc.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
        libc.inotify_add_watch.restype = ctypes.c_int
        self._libc = libc
        fd = libc.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC)
        if fd < 0:
            raise _WatcherUnavailable(f"inotify_init1 failed: {os.strerror(ctypes.get_errno())}")
        self.fd = fd
        self._watched: set[Path] = set()

    def add(self, path: Path, mask: int, *, allow_missing: bool = False) -> bool:
        if path in self._watched:
            return True
        wd = self._libc.inotify_add_watch(self.fd, os.fsencode(path), mask)
        if wd < 0:
            err = ctypes.get_errno()
            if allow_missing and err == 2:  # ENOENT
                return False
            raise _WatcherUnavailable(f"inotify_add_watch({path}) failed: {os.strerror(err)}")
        self._watched.add(path)
        return True

    def wait(self, timeout: float) -> bool:
        r, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        return bool(r)

    def drain(self) -> None:
        while True:
            try:
                if not os.read(self.fd, 65536):
                    break
            except BlockingIOError:
                break
            except OSError:
                break

    def close(self) -> None:
        if self.fd >= 0:
            with suppress(OSError):
                os.close(self.fd)
            self.fd = -1

    def __enter__(self) -> "_InotifyWatcher":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _col(n: int) -> str:
    return "" if n <= 0 else _col((n - 1) // 26) + chr(65 + (n - 1) % 26)


def _make_xlsx(path: Path, sheet_name: str, rows: list[list[str | None]]) -> None:
    row_xml = [
        f'<row r="{ri}">'
        + "".join(
            f'<c r="{_col(ci)}{ri}" t="inlineStr"><is><t>'
            f'{str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")}'
            "</t></is></c>"
            for ci, v in enumerate(row, 1)
            if v is not None
        )
        + "</row>"
        for ri, row in enumerate(rows, 1)
    ]
    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            "</Types>",
        )
        z.writestr("_rels/.rels", _RELS)
        z.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            f'<sheets><sheet name="{sheet_name}" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        z.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
            'Target="worksheets/sheet1.xml"/></Relationships>',
        )
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _list_blobs_on_disk(fdir: Path) -> set[str]:
    if not fdir.is_dir():
        return set()
    return {
        p.name
        for sub in fdir.iterdir()
        if sub.is_dir() and len(sub.name) == 2 and set(sub.name) <= _HEX
        for p in sub.iterdir()
        if p.is_file() and len(p.name) == 64 and set(p.name) <= _HEX
    }


def _list_temps_on_disk(fdir: Path) -> set[str]:
    if not fdir.is_dir():
        return set()
    out = {p.name for p in fdir.iterdir() if p.is_file() and p.name.startswith(".tmp.")}
    rdir = fdir / READER_TMP_DIR
    if rdir.is_dir():
        out.update(f"{READER_TMP_DIR}/{p.name}" for p in rdir.iterdir() if p.is_file())
    return out


def _stop_process(proc: subprocess.Popen) -> bool:
    try:
        os.kill(proc.pid, signal.SIGSTOP)
    except ProcessLookupError:
        return False
    _, st = os.waitpid(proc.pid, os.WUNTRACED)
    if os.WIFSTOPPED(st):
        return True
    proc.returncode = os.waitstatus_to_exitcode(st)
    return False


class StudioDeleteLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.db_url = os.environ["DATABASE_URL"]
        with connect(cls.db_url) as c:
            init_schema(c)

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="studio_h8_"))
        self.files_dir = self.tmp / "blobs"
        self.files_dir.mkdir(mode=0o700)
        self._env = {
            **os.environ,
            "DATABASE_URL": self.db_url,
            "STUDIO_FILES": str(self.files_dir),
        }
        self._created_imports: list[str] = []
        self._live_procs: list[subprocess.Popen] = []
        self._known_backend_pids: set[int] = set()
        self._temp_files: list = []

    def tearDown(self) -> None:
        for proc in self._live_procs:
            if proc.returncode is None:
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGCONT)
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGKILL)
                with suppress(Exception):
                    proc.wait(timeout=5)
        for fp in self._temp_files:
            with suppress(Exception):
                fp.close()
        with suppress(Exception):
            with connect(self.db_url) as c:
                if self._known_backend_pids:
                    self._wait_backends_gone(c, self._known_backend_pids, timeout=5.0)
                prefix = str(self.tmp.resolve())
                if self._created_imports:
                    c.execute(
                        "DELETE FROM raw.import WHERE id IN ("
                        "SELECT (x)::uuid FROM jsonb_array_elements_text($1::jsonb) AS x)",
                        [self._created_imports],
                    )
                c.execute(
                    "DELETE FROM raw.import WHERE left(source, length($1)) = $1",
                    [prefix],
                )
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _spawn(self, *args: str) -> tuple[subprocess.Popen, object, object]:
        out_f = tempfile.TemporaryFile("w+b")
        err_f = tempfile.TemporaryFile("w+b")
        self._temp_files.extend([out_f, err_f])
        proc = subprocess.Popen(
            [sys.executable, "-m", "studio", *args],
            cwd=str(_REPO_ROOT),
            env=self._env,
            stdout=out_f,
            stderr=err_f,
        )
        self._live_procs.append(proc)
        return proc, out_f, err_f

    def _read_stream(self, fp) -> str:
        fp.seek(0)
        return fp.read().decode("utf-8", errors="replace")

    def _wait_proc(self, proc: subprocess.Popen, out_f, err_f, timeout: float = 15.0) -> tuple[int, str, str]:
        if proc.returncode is None:
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGCONT)
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGKILL)
                proc.wait(timeout=5)
                raise
        return proc.returncode, self._read_stream(out_f), self._read_stream(err_f)

    def _run(self, *args: str, timeout: float = 15.0) -> tuple[int, str, str]:
        proc, out_f, err_f = self._spawn(*args)
        return self._wait_proc(proc, out_f, err_f, timeout=timeout)

    def _run_orphans(self) -> dict:
        rc, out, err = self._run("orphans", "--json")
        self.assertEqual(rc, 0, f"orphans failed (rc={rc}): {err}")
        data = json.loads(out)
        self.assertEqual(
            data["count"],
            len(data["sha256s"]) + len(data.get("temp_files", [])),
            f"inconsistent orphans report: {data}",
        )
        return data

    def _active_backend_pids(self, conn) -> set[int]:
        rows = conn.query(
            "SELECT pid FROM pg_stat_activity "
            "WHERE datname = current_database() "
            "AND usename = current_user "
            "AND backend_type = 'client backend' "
            "AND pid <> pg_backend_pid()"
        )
        return {int(r[0]) for r in rows}

    def _wait_backends_gone(self, conn, pids: set[int], timeout: float = 5.0) -> None:
        if not pids:
            return
        deadline = time.monotonic() + timeout
        pid_list = sorted(pids)
        while time.monotonic() < deadline:
            cnt = conn.one(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE pid IN (SELECT (x)::int FROM jsonb_array_elements_text($1::jsonb) AS x)",
                [pid_list],
            )[0]
            if cnt == 0:
                return
            time.sleep(0.02)

    def _make_pair(self, *, bulk_in_first: int = 0) -> tuple[Path, Path, str, str, dict[str, set[str]]]:
        d1 = self.tmp / "folder_one"
        d2 = self.tmp / "folder_two"
        d1.mkdir()
        d2.mkdir()

        shared_csv = d1 / "shared_roster.csv"
        shared_csv.write_text(
            "이름,연락처,금액,메모\n"
            "가상하늘,010-0000-1001,123000원,피아노반\n"
            "가상바다,010-0000-1002,234000원,미술반\n",
            encoding="utf-8",
        )
        shutil.copy2(shared_csv, d2 / "shared_roster.csv")

        shared_txt = d1 / "shared_notice.txt"
        shared_txt.write_text(
            "가상 차량 안내: 2026년 12월 1일 가상하늘 오후 3시 탑승\n"
            "가상 회비 안내: 123000원 확인\n",
            encoding="utf-8",
        )
        shutil.copy2(shared_txt, d2 / "shared_notice.txt")

        (d1 / "only1_attendance.csv").write_text(
            "이름,연락처,금액,빈열\n"
            "가상구름,010-0000-1003,345000원,\n"
            "가상구름,010-0000-1003,345000원,\n"
            "가상바람,010-0000-1004,456000원,\n",
            encoding="utf-8",
        )
        _make_xlsx(
            d1 / "only1_sheet.xlsx",
            "수업",
            [
                ["이름", "반", "금액"],
                ["가상별", "바이올린", "180000원"],
                ["가상달", "미술", "210000원"],
            ],
        )
        outside = self.tmp / "outside_dummy.txt"
        outside.write_text("invented skip target\n", encoding="utf-8")
        os.symlink(outside, d1 / "only1_skip")

        for i in range(bulk_in_first):
            (d1 / f"only1_blob_{i:04d}.bin").write_bytes(
                f"h8-only1-{i:04d}-010-0000-{i:04d}\n".encode("utf-8")
            )

        (d2 / "only2_roster.csv").write_text(
            "이름,연락처,금액\n"
            "가상소나무,010-0000-2001,111000원\n"
            "가상대나무,010-0000-2002,222000원\n",
            encoding="utf-8",
        )

        imp1 = self._intake_and_confirm(d1, "h8-folder-one")
        imp2 = self._intake_and_confirm(d2, "h8-folder-two")

        with connect(self.db_url) as c:
            imp1_shas = {r[0] for r in c.query("SELECT sha256 FROM raw.file WHERE import_id = $1::uuid", [imp1])}
            imp2_shas = {r[0] for r in c.query("SELECT sha256 FROM raw.file WHERE import_id = $1::uuid", [imp2])}

        sets = {
            "imp1": imp1_shas,
            "imp2": imp2_shas,
            "shared": imp1_shas & imp2_shas,
            "only1": imp1_shas - imp2_shas,
            "only2": imp2_shas - imp1_shas,
        }
        self.assertGreaterEqual(len(sets["shared"]), 2)
        self.assertGreaterEqual(len(sets["only1"]), 2)
        self.assertGreaterEqual(len(sets["only2"]), 1)
        return d1, d2, imp1, imp2, sets

    def _intake_and_confirm(self, folder: Path, purpose: str) -> str:
        rc, out, err = self._run("intake", str(folder), "--purpose", purpose, "--who", "tester", "--json", timeout=20.0)
        self.assertEqual(rc, 0, f"intake failed for {folder.name} (rc={rc}): {err}")
        imp_id = json.loads(out)["import_id"]
        self._created_imports.append(imp_id)
        rc, _, err = self._run("confirm", imp_id)
        self.assertEqual(rc, 0, f"confirm failed for {imp_id} (rc={rc}): {err}")
        return imp_id

    def _assert_blobs_intact(self, shas: set[str], label: str) -> None:
        for sha in sorted(shas):
            p = self.files_dir / sha[:2] / sha
            self.assertTrue(p.is_file(), f"{label} blob missing on disk: {sha}")
            self.assertEqual(_sha(p), sha, f"{label} blob corrupted on disk: {sha}")

    def _hold_destroy_after_commit(
        self,
        imp_id: str,
        only1_shas: set[str],
        shared_shas: set[str],
    ) -> tuple[subprocess.Popen, object, object, object, set[int]]:
        try:
            watcher = _InotifyWatcher()
        except _WatcherUnavailable as exc:
            self.skipTest(f"cannot hold destroy unlink phase without inotify: {exc}")

        obs_conn = connect(self.db_url)
        try:
            with watcher:
                before_pids = self._active_backend_pids(obs_conn)
                for sd in sorted({self.files_dir / s[:2] for s in (only1_shas | shared_shas)}):
                    if sd.is_dir():
                        watcher.add(sd, _IN_DELETE, allow_missing=True)

                proc, out_f, err_f = self._spawn("destroy", imp_id)
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if not watcher.wait(min(0.25, deadline - time.monotonic())):
                        if proc.poll() is not None:
                            obs_conn.close()
                            self.skipTest("destroy exited before any watched file deletion event")
                        continue
                    stopped = _stop_process(proc)
                    if not stopped:
                        obs_conn.close()
                        self.skipTest("destroy exited before SIGSTOP could hold the unlink phase")
                    row_cnt = obs_conn.one(
                        "SELECT count(*) FROM raw.import WHERE id = $1::uuid",
                        [imp_id],
                    )[0]
                    remaining = {s for s in only1_shas if (self.files_dir / s[:2] / s).exists()}
                    if row_cnt == 0 and remaining:
                        destroy_pids = self._active_backend_pids(obs_conn) - before_pids
                        self._known_backend_pids.update(destroy_pids)
                        return proc, out_f, err_f, obs_conn, destroy_pids
                    if row_cnt == 0 and not remaining:
                        with suppress(OSError):
                            os.kill(proc.pid, signal.SIGCONT)
                        self._wait_proc(proc, out_f, err_f, timeout=15.0)
                        obs_conn.close()
                        self.skipTest("all exclusive files were already gone when commit became visible")
                    watcher.drain()
                    with suppress(OSError):
                        os.kill(proc.pid, signal.SIGCONT)

                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGCONT)
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGKILL)
                with suppress(Exception):
                    proc.wait(timeout=5)
                obs_conn.close()
                self.skipTest("destroy did not reach committed-rows-with-remaining-files phase in time")
        except BaseException:
            with suppress(Exception):
                obs_conn.close()
            raise

    def test_01_destroy_removes_all_raw_rows_and_exclusive_blobs_keeps_shared_and_zero_orphans(self) -> None:
        _, _, imp1, imp2, sets = self._make_pair()

        # Populate headers so sheet_col and look_table definitely contain rows for imp1.
        for fn, sh in (("only1_attendance.csv", "only1_attendance"), ("shared_roster.csv", "shared_roster")):
            rc, _, err = self._run("header", imp1, fn, sh, "1", "--who", "tester", "--json")
            self.assertEqual(rc, 0, f"header failed for {fn}: {err}")

        with connect(self.db_url) as c:
            imp1_file_ids = [r[0] for r in c.query("SELECT id FROM raw.file WHERE import_id = $1::uuid", [imp1])]
            imp1_sheet_ids = [r[0] for r in c.query("SELECT id FROM raw.sheet WHERE import_id = $1::uuid", [imp1])]
            imp2_file_count = c.one("SELECT count(*) FROM raw.file WHERE import_id = $1::uuid", [imp2])[0]
            for tbl in _CORE_RAW_TABLES:
                col = "id" if tbl == "import" else "import_id"
                cnt = c.one(f"SELECT count(*) FROM raw.{_ident(tbl)} WHERE {col} = $1::uuid", [imp1])[0]
                self.assertGreater(cnt, 0, f"expected rows for imp1 in raw.{tbl} before destroy")

        rc, _, err = self._run("destroy", imp1)
        self.assertEqual(rc, 0, f"destroy failed (rc={rc}): {err}")

        with connect(self.db_url) as c:
            col_rows = c.query(
                "SELECT table_name, column_name, data_type "
                "FROM information_schema.columns "
                "WHERE table_schema = 'raw' "
                "AND table_name IN ("
                "  SELECT table_name FROM information_schema.tables "
                "  WHERE table_schema = 'raw' AND table_type = 'BASE TABLE'"
                ") "
                "ORDER BY table_name, ordinal_position"
            )
            tables: dict[str, list[tuple[str, str]]] = {}
            for tname, cname, dtype in col_rows:
                tables.setdefault(tname, []).append((cname, dtype))
            self.assertIn("import", tables)
            for tname, cols in tables.items():
                col_names = {cn for cn, _ in cols}
                qt = f"raw.{_ident(tname)}"
                if tname == "import":
                    cnt = c.one(f"SELECT count(*) FROM {qt} WHERE id = $1::uuid", [imp1])[0]
                    self.assertEqual(cnt, 0, f"{qt} still contains row for destroyed import {imp1}")
                elif "import_id" in col_names:
                    cnt = c.one(f"SELECT count(*) FROM {qt} WHERE import_id = $1::uuid", [imp1])[0]
                    self.assertEqual(cnt, 0, f"{qt} still contains {cnt} row(s) for destroyed import {imp1}")
                elif "file_id" in col_names and imp1_file_ids:
                    cnt = c.one(
                        f"SELECT count(*) FROM {qt} WHERE file_id IN ("
                        "SELECT (x)::bigint FROM jsonb_array_elements_text($1::jsonb) AS x)",
                        [imp1_file_ids],
                    )[0]
                    self.assertEqual(cnt, 0, f"{qt} still contains {cnt} row(s) for destroyed file_id")
                elif "sheet_id" in col_names and imp1_sheet_ids:
                    cnt = c.one(
                        f"SELECT count(*) FROM {qt} WHERE sheet_id IN ("
                        "SELECT (x)::bigint FROM jsonb_array_elements_text($1::jsonb) AS x)",
                        [imp1_sheet_ids],
                    )[0]
                    self.assertEqual(cnt, 0, f"{qt} still contains {cnt} row(s) for destroyed sheet_id")
                else:
                    for cn, dtype in cols:
                        if dtype in ("uuid", "text", "character varying"):
                            cnt = c.one(f"SELECT count(*) FROM {qt} WHERE {_ident(cn)}::text = $1", [imp1])[0]
                            self.assertEqual(cnt, 0, f"{qt}.{cn} still references destroyed import {imp1}")

            self.assertEqual(
                c.one(
                    "SELECT count(*) FROM raw.file WHERE sha256 IN ("
                    "SELECT x FROM jsonb_array_elements_text($1::jsonb) AS x)",
                    [sorted(sets["only1"])],
                )[0],
                0,
            )
            self.assertEqual(c.one("SELECT count(*) FROM raw.import WHERE id = $1::uuid", [imp2])[0], 1)
            self.assertEqual(
                c.one("SELECT count(*) FROM raw.file WHERE import_id = $1::uuid", [imp2])[0],
                imp2_file_count,
            )

        for sha in sorted(sets["only1"]):
            self.assertFalse((self.files_dir / sha[:2] / sha).exists(), f"exclusive blob stayed on disk: {sha}")
        self._assert_blobs_intact(sets["shared"], "shared")
        self._assert_blobs_intact(sets["only2"], "imp2-only")
        self.assertEqual(_list_blobs_on_disk(self.files_dir), sets["imp2"])

        orph = self._run_orphans()
        self.assertEqual(orph["count"], 0, f"expected zero orphans after clean destroy: {orph}")
        self.assertEqual(orph["sha256s"], [])
        self.assertEqual(orph.get("temp_files", []), [])

    def test_02_destroy_db_terminated_after_commit_before_all_files_deleted(self) -> None:
        _, _, imp1, imp2, sets = self._make_pair(bulk_in_first=_BULK_FILES)
        proc, out_f, err_f, obs_conn, destroy_pids = self._hold_destroy_after_commit(
            imp1, sets["only1"], sets["shared"]
        )
        try:
            if not destroy_pids:
                with suppress(OSError):
                    os.kill(proc.pid, signal.SIGCONT)
                self._wait_proc(proc, out_f, err_f, timeout=15.0)
                self.skipTest("destroy held no database connection during file deletion; cannot terminate backend")

            terminated = []
            for pid in sorted(destroy_pids):
                row = obs_conn.one("SELECT pg_terminate_backend($1::int)", [pid])
                terminated.append(bool(row and row[0]))
            self.assertTrue(any(terminated), f"pg_terminate_backend returned false for {sorted(destroy_pids)}")
            self._wait_backends_gone(obs_conn, destroy_pids, timeout=5.0)
            os.kill(proc.pid, signal.SIGCONT)
            rc, _, err = self._wait_proc(proc, out_f, err_f, timeout=15.0)

            self.assertNotEqual(rc, 0, "destroy exited 0 after its database connection was terminated")
            self.assertTrue(err.strip(), "destroy stderr was empty after its database connection was terminated")
            self.assertEqual(obs_conn.one("SELECT count(*) FROM raw.import WHERE id = $1::uuid", [imp1])[0], 0)
            self.assertEqual(obs_conn.one("SELECT count(*) FROM raw.import WHERE id = $1::uuid", [imp2])[0], 1)
        finally:
            obs_conn.close()

        self._assert_blobs_intact(sets["shared"], "shared")
        self._assert_blobs_intact(sets["only2"], "imp2-only")

        leftover_blobs = _list_blobs_on_disk(self.files_dir) - sets["imp2"]
        leftover_tmps = _list_temps_on_disk(self.files_dir)
        orph = self._run_orphans()
        self.assertEqual(set(orph["sha256s"]), leftover_blobs)
        self.assertEqual(set(orph.get("temp_files", [])), leftover_tmps)

    def test_03_destroy_sigterm_after_commit_before_all_files_deleted(self) -> None:
        _, _, imp1, imp2, sets = self._make_pair(bulk_in_first=_BULK_FILES)
        proc, out_f, err_f, obs_conn, destroy_pids = self._hold_destroy_after_commit(
            imp1, sets["only1"], sets["shared"]
        )
        try:
            os.kill(proc.pid, signal.SIGTERM)
            os.kill(proc.pid, signal.SIGCONT)
            rc, _, err = self._wait_proc(proc, out_f, err_f, timeout=15.0)
            self._wait_backends_gone(obs_conn, destroy_pids, timeout=5.0)

            self.assertNotEqual(rc, 0, "destroy exited 0 after SIGTERM")
            self.assertTrue(err.strip(), "destroy stderr was empty after SIGTERM")
            self.assertEqual(obs_conn.one("SELECT count(*) FROM raw.import WHERE id = $1::uuid", [imp1])[0], 0)
            self.assertEqual(obs_conn.one("SELECT count(*) FROM raw.import WHERE id = $1::uuid", [imp2])[0], 1)
        finally:
            obs_conn.close()

        self._assert_blobs_intact(sets["shared"], "shared")
        self._assert_blobs_intact(sets["only2"], "imp2-only")

        leftover_blobs = _list_blobs_on_disk(self.files_dir) - sets["imp2"]
        leftover_tmps = _list_temps_on_disk(self.files_dir)
        orph = self._run_orphans()
        self.assertEqual(set(orph["sha256s"]), leftover_blobs)
        self.assertEqual(set(orph.get("temp_files", [])), leftover_tmps)

    def test_04_intake_sigkill_leaves_no_import_and_orphans_lists_leftovers(self) -> None:
        try:
            watcher = _InotifyWatcher()
        except _WatcherUnavailable as exc:
            self.skipTest(f"cannot watch intake storage without inotify: {exc}")

        _, _, imp1, imp2, sets = self._make_pair()
        d3 = self.tmp / "folder_three_killed"
        d3.mkdir()
        only3_shas: list[str] = []
        for i in range(_BULK_FILES):
            p = d3 / f"a_only3_{i:04d}.bin"
            p.write_bytes(f"h8-only3-{i:04d}-010-0000-{i:04d}\n".encode("utf-8"))
            only3_shas.append(_sha(p))
        shutil.copy2(self.tmp / "folder_one" / "shared_roster.csv", d3 / "z_shared_roster.csv")
        self.assertTrue(set(only3_shas).isdisjoint(sets["imp1"] | sets["imp2"]))

        blobs_before = _list_blobs_on_disk(self.files_dir)
        tmps_before = _list_temps_on_disk(self.files_dir)

        obs_conn = connect(self.db_url)
        try:
            before_pids = self._active_backend_pids(obs_conn)
            with watcher:
                watcher.add(self.files_dir, _IN_CREATE | _IN_MOVED_TO)
                for sub in self.files_dir.iterdir():
                    if sub.is_dir() and len(sub.name) == 2 and set(sub.name) <= _HEX:
                        watcher.add(sub, _IN_CREATE | _IN_MOVED_TO, allow_missing=True)

                proc, out_f, err_f = self._spawn(
                    "intake", str(d3), "--purpose", "h8-killed", "--who", "tester", "--json"
                )
                killed = False
                deadline = time.monotonic() + 15.0
                while time.monotonic() < deadline:
                    if any((self.files_dir / s[:2] / s).is_file() for s in only3_shas):
                        if proc.poll() is not None:
                            self.skipTest("intake finished before SIGKILL could fire")
                        with suppress(ProcessLookupError):
                            os.kill(proc.pid, signal.SIGKILL)
                            killed = True
                        break
                    if watcher.wait(min(0.1, deadline - time.monotonic())):
                        watcher.drain()
                        for sub in self.files_dir.iterdir():
                            if sub.is_dir() and len(sub.name) == 2 and set(sub.name) <= _HEX:
                                watcher.add(sub, _IN_CREATE | _IN_MOVED_TO, allow_missing=True)
                    elif proc.poll() is not None:
                        break

                if not killed:
                    self._wait_proc(proc, out_f, err_f, timeout=15.0)
                    self.skipTest("intake did not write an observable blob before exiting")

                rc, _, _ = self._wait_proc(proc, out_f, err_f, timeout=5.0)
                self.assertEqual(rc, -signal.SIGKILL, f"expected SIGKILL exit status, got {rc}")

                intake_pids = self._active_backend_pids(obs_conn) - before_pids
                self._known_backend_pids.update(intake_pids)
                self._wait_backends_gone(obs_conn, intake_pids, timeout=10.0)

            d3_src = str(d3.resolve())
            self.assertEqual(
                obs_conn.one("SELECT count(*) FROM raw.import WHERE source = $1", [d3_src])[0],
                0,
                "SIGKILLed intake left a row in raw.import",
            )
            self.assertEqual(
                obs_conn.one("SELECT count(*) FROM raw.v_committed_imports WHERE source = $1", [d3_src])[0],
                0,
                "SIGKILLed intake left a committed import",
            )
            self.assertEqual(
                obs_conn.one("SELECT count(*) FROM raw.v_look_imports WHERE source = $1", [d3_src])[0],
                0,
                "SIGKILLed intake left a row in raw.v_look_imports",
            )
        finally:
            obs_conn.close()

        rc, list_out, list_err = self._run("list", "--json")
        self.assertEqual(rc, 0, f"list failed (rc={rc}): {list_err}")
        listed_ids = {item["id"] for item in json.loads(list_out)}
        self.assertIn(imp1, listed_ids)
        self.assertIn(imp2, listed_ids)
        self.assertFalse(any(item["source"] == d3_src for item in json.loads(list_out)))

        self._assert_blobs_intact(sets["imp1"], "imp1")
        self._assert_blobs_intact(sets["imp2"], "imp2")

        leftover_blobs = _list_blobs_on_disk(self.files_dir) - blobs_before
        leftover_tmps = _list_temps_on_disk(self.files_dir) - tmps_before
        self.assertGreater(len(leftover_blobs), 0, "expected at least one blob left behind by SIGKILLed intake")

        orph = self._run_orphans()
        self.assertEqual(set(orph["sha256s"]), leftover_blobs)
        self.assertEqual(set(orph.get("temp_files", [])), leftover_tmps)


if __name__ == "__main__":
    unittest.main()
