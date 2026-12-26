import csv, ctypes, datetime, fcntl, hashlib, io, itertools, json, math, os, re, resource, shutil, signal, stat, struct, subprocess, sys, tempfile, time, uuid, xml.etree.ElementTree as ET, zipfile, zlib
from contextlib import suppress
from pathlib import Path
ARCHIVE_EXTS, MACRO_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}, {".xlsm", ".docm", ".pptm", ".xlsb"}
IMAGE_EXTS, MAX_XLSX_BYTES, READER_TMP_DIR = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}, 50 * 1024 * 1024, ".reader_tmp"
_KO_DATE_FMT_IDS = (27, 28, 29, 30, 31, 34, 35, 36, 50, 51, 52, 53, 54, 55, 56, 57, 58)
_KO_TIME_FMT_IDS = (32, 33)
_emit, _col = lambda fp, obj: (fp.write(json.dumps(obj, ensure_ascii=False) + "\n"), fp.flush()), lambda c: "" if c <= 0 else _col((c - 1) // 26) + chr(65 + (c - 1) % 26)
_formula_str = lambda v: None if v is None else (safe_text((s if s.startswith("=") else "=" + s)) if (s := v if isinstance(v, str) else v.text if (isinstance(getattr(v, "text", None), str) and v.text) else f"=TABLE({getattr(v, 'r1', None) or ''},{getattr(v, 'r2', None) or ''})" if type(v).__name__ == "DataTableFormula" else f"=[{type(v).__name__}]") else None)
_LOCK_FDS: dict[str, int] = {}

def mkdir_private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True); os.chmod(path, 0o700)
def write_private_text(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp: fp.write(text)
    except BaseException:
        with suppress(OSError): os.close(fd)
        raise
def release_reader_tmp(nd_path: str | None) -> None:
    if not nd_path: return
    Path(nd_path).unlink(missing_ok=True)
    if (fd := _LOCK_FDS.pop(nd_path, None)) is not None:
        with suppress(OSError): os.close(fd)
def safe_text(s: str | None) -> str | None:
    if s is None: return None
    try: s.encode("utf-8"); return s.replace("\x00", "")
    except UnicodeEncodeError:
        try: return os.fsencode(s).decode("cp949").replace("\x00", "")
        except UnicodeDecodeError: return os.fsencode(s).decode("utf-8", "replace").replace("\x00", "")
def fit_seg(seg: str, raw: bytes, limit: int = 235) -> str:
    if len(seg.encode("utf-8")) <= limit: return seg
    tag, p = "__" + hashlib.sha256(raw).hexdigest()[:8], Path(seg); suf = p.suffix if p.suffix and len(p.suffix.encode("utf-8")) <= 32 else ""
    stem, cap, out, used = (seg[:-len(suf)] if suf else seg), max(1, limit - len((tag + suf).encode("utf-8"))), [], 0
    for ch in stem:
        if used + (cl := len(ch.encode("utf-8"))) > cap: break
        out.append(ch); used += cl
    return "".join(out) + tag + suf
def _fit_title(s: str | None, fb: str, unread: list[str] | None = None) -> str:
    if len(t := safe_text(s) or fb) <= 120: return t
    sh = f"{t[:105]}…{hashlib.sha256(t.encode('utf-8')).hexdigest()[:6]}(잘림)"; (unread.append(f"title_truncated:{sh}") if unread is not None else None); return sh
def _safe_rel(rel_raw: str, used: set[str] | None = None) -> str:
    raw_b = os.fsencode(rel_raw); rel = "/".join(fit_seg(f"unnamed_{hashlib.sha256(os.fsencode(s)).hexdigest()[:8]}" if (c := safe_text(s).replace("/", "_")) in ("", ".", "..") else c, os.fsencode(s)) for s in rel_raw.split("/"))
    if len(rel.encode("utf-8")) > 1000: rel = f"_long_{hashlib.sha256(raw_b).hexdigest()[:12]}/{rel.rsplit('/', 1)[-1]}"
    if used is None or rel not in used: (used.add(rel) if used is not None else None); return rel
    tag, p = hashlib.sha256(raw_b).hexdigest()[:8], Path(rel)
    while (cand := p.with_name(f"{p.stem}__raw_{tag}{p.suffix}").as_posix() if p.suffix else f"{rel}__raw_{tag}") in used: tag = hashlib.sha256(f"{tag}:1".encode()).hexdigest()[:8]
    used.add(cand); return cand
def safe_mtime(ts: float) -> str | None:
    try: return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError): return None
def sha256_file(path: Path) -> str:
    with path.open("rb") as f: return hashlib.file_digest(f, "sha256").hexdigest()
class _StoredBlob(tuple):
    def __new__(cls, sha: str, size: int, dst: Path, replaced: bool = False, created: bool = False):
        self = super().__new__(cls, (sha, size, dst))
        self.replaced = replaced
        self.created = created
        return self
def _fsync_dir(path: Path) -> None:
    dfd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try: os.fsync(dfd)
    finally: os.close(dfd)
def _link_or_verify_blob(tmp: Path, dst: Path, sha: str, fdir: Path) -> tuple[bool, bool]:
    created_parent = not dst.parent.exists()
    mkdir_private(dst.parent)
    if created_parent: _fsync_dir(fdir)
    if dst.exists():
        if sha256_file(dst) != sha:
            os.replace(tmp, dst); os.chmod(dst, 0o600); _fsync_dir(dst.parent); return True, False
        os.chmod(dst, 0o600); return False, False
    try:
        os.link(tmp, dst); os.chmod(dst, 0o600); _fsync_dir(dst.parent); return False, True
    except FileExistsError:
        if sha256_file(dst) != sha:
            os.replace(tmp, dst); os.chmod(dst, 0o600); _fsync_dir(dst.parent); return True, False
        os.chmod(dst, 0o600); return False, False
    except OSError:
        os.replace(tmp, dst); os.chmod(dst, 0o600); _fsync_dir(dst.parent); return False, False
def stream_store_file(src: Path, fdir: Path) -> tuple[str, int, Path]:
    mkdir_private(fdir); tmp = fdir / f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"; h, size = hashlib.sha256(), 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.fchmod(fd, 0o600); fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with src.open("rb") as rf, os.fdopen(fd, "wb") as wf:
            while (ch := rf.read(65536)): h.update(ch); wf.write(ch); size += len(ch)
            wf.flush(); os.fsync(wf.fileno())
        sha = h.hexdigest(); dst = fdir / sha[:2] / sha
        replaced, created = _link_or_verify_blob(tmp, dst, sha, fdir)
        return _StoredBlob(sha, size, dst, replaced=replaced, created=created)
    finally: tmp.unlink(missing_ok=True)
def walk_safe_folder(root: Path):
    if not root.exists(): raise FileNotFoundError(f"folder not found: {root}")
    if not root.is_dir(): raise NotADirectoryError(f"not a directory: {root}")
    rr, items, notes, used, total = root.resolve(), [], [], set(), 0; os.listdir(rr)
    def on_err(exc: OSError):
        ep = Path(exc.filename) if exc.filename else rr
        try: rel_e = _safe_rel(ep.resolve().relative_to(rr).as_posix())
        except Exception: rel_e = safe_text(str(ep))
        if ep == rr or rel_e == ".": raise exc
        notes.append(("not_read", False, f"폴더 읽기 실패 건너뜀: {rel_e}", {"file": rel_e, "error": safe_text(exc.strerror or str(exc))}))
    for cur, dirs, files in os.walk(rr, followlinks=False, onerror=on_err):
        cp, keep = Path(cur), []
        for d in sorted(dirs): (notes.append(("safety_skip", False, f"심볼릭 링크 폴더 건너뜀: {(rd := _safe_rel((cp / d).relative_to(rr).as_posix()))}", {"file": rd, "reason": "symlink_dir"})) if os.path.islink(cp / d) else keep.append(d))
        dirs[:] = keep
        for fn in sorted(files):
            full, rel_raw = cp / fn, _safe_rel((cp / fn).relative_to(rr).as_posix())
            if os.path.islink(full): notes.append(("safety_skip", False, f"심볼릭 링크 건너뜀: {rel_raw}", {"file": rel_raw, "reason": "symlink"})); continue
            try: res = full.resolve(); rr_rel = res.relative_to(rr).as_posix(); st = os.lstat(full)
            except ValueError: notes.append(("safety_skip", False, f"폴더 밖 경로 거부: {rel_raw}", {"file": rel_raw, "reason": "outside_root"})); continue
            except OSError as exc: notes.append(("not_read", False, f"파일 정보 읽기 실패 건너뜀: {rel_raw}", {"file": rel_raw, "error": safe_text(exc.strerror or str(exc))})); continue
            if not stat.S_ISREG(st.st_mode): notes.append(("safety_skip", False, f"일반 파일 아님 건너뜀: {rel_raw}", {"file": rel_raw, "reason": "non_regular"})); continue
            total += st.st_size; sr = _safe_rel(rr_rel, used); items.append((sr, res, st))
            if sr != rr_rel:
                raw_b, orig = os.fsencode(rr_rel), safe_text(rr_rel)
                det = {"file": sr, "stored_path": sr, "original_path": orig}
                if orig.encode("utf-8") != raw_b: det["original_path_hex"] = raw_b.hex()
                notes.append(("renamed", False, f"파일 경로 변경({sr}): 원본 {orig}", det))
    return items, notes, total
_fmt_val = lambda v: None if v is None else ("TRUE" if v else "FALSE") if isinstance(v, bool) else v.strftime("%Y-%m-%d" if (v.hour == v.minute == v.second == 0) else "%Y-%m-%d %H:%M:%S") if isinstance(v, datetime.datetime) else v.isoformat() if isinstance(v, datetime.date) else safe_text(str(v))
def _check_xlsx_zip(path: Path) -> tuple[str | None, list[str]]:
    cnt, tot = [False, 0, 0, 0, 0], 0
    try:
        with zipfile.ZipFile(path, "r") as z:
            if len(infos := z.infolist()) > 500: return "zip entry count exceeded", []
            for info in infos:
                if ".." in Path(info.filename).parts or info.filename.startswith("/") or info.file_size > MAX_XLSX_BYTES: return "unsafe zip entry", []
                fn = info.filename.lower(); is_xml, tail = fn.endswith((".xml", ".rels")), b""
                cnt[0] = cnt[0] or ("vbaproject" in fn); cnt[1] += fn.startswith("xl/media/") and not fn.endswith("/"); cnt[2] += ("xl/comments" in fn or "xl/threadedcomments/" in fn) and fn.endswith(".xml"); cnt[3] += fn.startswith("xl/drawings/") and fn.endswith(".xml"); cnt[4] += (fn.startswith("xl/embeddings/") or fn.startswith("xl/activex/")) and not fn.endswith("/")
                with z.open(info, "r") as fp:
                    while (ch := fp.read(65536)):
                        if (tot := tot + len(ch)) > MAX_XLSX_BYTES: return "xlsx uncompressed size exceeded", []
                        if is_xml and (b"<!DOCTYPE" in (w := tail + ch) or b"<!ENTITY" in w): return "xml entity/doctype rejected", []
                        tail = ch[-64:]
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, EOFError): return "invalid zip", []
    return None, (["macro:vbaProject"] if cnt[0] else []) + [f"{lbl}({n})" for lbl, n in zip(("images:media", "comments", "drawings", "embedded"), cnt[1:]) if n]
def _decode_strict(raw: bytes) -> tuple[str | None, str, str | None]:
    for enc, codec in ((("utf-16", "utf-16"),) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else (("utf-8", "utf-8-sig"), ("cp949", "cp949"))):
        try: t = raw.decode(codec)
        except UnicodeDecodeError: continue
        return (None, "binary", "nul byte in text") if "\x00" in t else (t, enc, None)
    return None, "unknown", "damaged or unsupported text encoding"
def _inspect_exif(path: Path, ext: str) -> tuple[str | None, str]:
    with path.open("rb") as f: data = f.read(131072)
    if ext not in (".jpg", ".jpeg") or not data.startswith(b"\xff\xd8"): return None, "unchecked"
    taken, place, pos, done_scan = None, "absent", 2, False
    ifd_ok = lambda tf, e, off: 8 <= off <= len(tf) - 2 and off + 2 + struct.unpack(e + "H", tf[off:off + 2])[0] * 12 <= len(tf)
    ifd = lambda tf, e, off: [struct.unpack(e + "HHII", tf[off + 2 + i * 12:off + 14 + i * 12]) for i in range(struct.unpack(e + "H", tf[off:off + 2])[0] if 0 <= off <= len(tf) - 2 else 0) if off + 14 + i * 12 <= len(tf)]
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        if (mk := data[pos + 1]) in (0xD9, 0xDA): done_scan = True; break
        if (sl := struct.unpack(">H", data[pos + 2:pos + 4])[0]) < 2: break
        if mk == 0xE1 and (seg := data[pos + 4:pos + 2 + sl]).startswith(b"Exif\x00\x00") and len(tf := seg[6:]) >= 8 and tf[:2] in (b"II", b"MM"):
            e = "<" if tf[:2] == b"II" else ">"; off = struct.unpack(e + "I", tf[4:8])[0]
            if struct.unpack(e + "H", tf[2:4])[0] == 42 and ifd_ok(tf, e, off):
                es = ifd(tf, e, off); exo_es = [ent for ent in es if ent[0] == 0x8769]; sub_ok = (pos + 2 + sl <= len(data)); sub: list = []
                if any(t == 0x8825 for t, *_ in es): place = "present"
                for _, typ, num, val in exo_es:
                    if typ in (4, 13) and num == 1 and ifd_ok(tf, e, val): sub.extend(ifd(tf, e, val))
                    else: sub_ok = False
                if any(t == 0x8825 for t, *_ in sub): place = "present"
                for t, typ, num, val in es + sub:
                    if t == 0x9003 and typ == 2:
                        if val + num <= len(tf): taken = safe_text(tf[val:val + num].rstrip(b"\x00").decode("ascii", "ignore"))
                        elif num > 4: sub_ok = False
                done_scan = sub_ok
            break
        pos += 2 + sl
    return taken, (place if (done_scan or place == "present") else "unchecked")
def _stream_rows(fp, idx: int, name: str, row_iter, st: dict, hidden: bool = False):
    emitted = False; st["last_row"] = 0
    for rn, cs in row_iter:
        if rn < 1 or rn > 2147483647 or any(c["c"] < 1 or c["c"] > 2147483647 for c in cs): st["bad_coord"] = True; return
        if not cs: continue
        if st["cells"] + (rc := len(cs)) > st["mc"] or st["chars"] + (rch := sum(len(c.get("v") or "") + len(c.get("f") or "") for c in cs)) > st["mch"]:
            st["trunc"] = True; ((st.__setitem__("trunc_sheet", name) or _emit(fp, {"t": "sheet_trunc", "idx": idx, "last_row": st["last_row"]})) if emitted else st["unread"].append(f"sheet:{name}(limit)")); return
        st["cells"] += rc; st["chars"] += rch
        if not emitted: _emit(fp, {"t": "sheet", "idx": idx, "name": name, "hdr": 0, "cols": [], "hidden": hidden}); st["sheets"] += 1; emitted = True
        _emit(fp, {"t": "row", "idx": idx, "r": rn, "cells": cs}); st["last_row"] = rn
    if not emitted: _emit(fp, {"t": "sheet", "idx": idx, "name": name, "hdr": 0, "cols": [], "hidden": hidden}); st["sheets"] += 1
    _emit(fp, {"t": "sheet_done", "idx": idx})
def _defined_numfmt_ids(path: Path) -> set[int]:
    try:
        with zipfile.ZipFile(path, "r") as z: raw = z.read("xl/styles.xml")
        root = ET.fromstring(raw)
    except (KeyError, zipfile.BadZipFile, ET.ParseError, OSError): return set()
    out: set[int] = set()
    for el in root:
        if el.tag.rsplit("}", 1)[-1] == "numFmts":
            for nf in el:
                if nf.tag.rsplit("}", 1)[-1] == "numFmt" and (nid := nf.get("numFmtId")) is not None:
                    with suppress(ValueError): out.add(int(nid))
    return out
def _collect_lines(text: str, mt: int) -> tuple[str, int, bool]:
    out_lines, chs, trunc, last_line = [], 0, False, 0
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "": lines.pop()
    for lno, ln in enumerate(lines, 1):
        add_ch = len(ln) + (1 if out_lines else 0)
        if chs + add_ch > mt: trunc = True; break
        out_lines.append(ln); chs += add_ch; last_line = lno
    return "\n".join(out_lines), last_line, trunc
_THOUSANDS_L, _THOUSANDS_R = re.compile(r"(?<!\d)\d{1,3}$"), re.compile(r"\d{3}(?:\s*원)?(?:\s*\))?\s*")
def _csv_rows_quoted(text: str, sep: str = ","):
    i, n, row = 0, len(text), []
    while i < n:
        if text[i] == '"':
            i += 1; buf = []
            while i < n:
                ch = text[i]
                if ch == '"':
                    if i + 1 < n and text[i + 1] == '"': buf.append('"'); i += 2
                    else: i += 1; break
                else: buf.append(ch); i += 1
            row.append(("".join(buf), True))
        else:
            start = i
            while i < n and text[i] not in (sep, "\r", "\n"): i += 1
            row.append((text[start:i], False))
        if i < n and text[i] == sep:
            i += 1
            if i == n or text[i] in ("\r", "\n"): row.append(("", False))
        else:
            if i < n and text[i] == "\r": i += 1
            if i < n and text[i] == "\n": i += 1
            yield row; row = []
    if row: yield row
def _detect_csv_sep(text: str) -> str | None:
    if "\t" in text or ";" in text or "|" in text: return None
    widths = {len(row) for row in csv.reader(io.StringIO(text, newline=""), delimiter=",", strict=True) if any(c.strip() for c in row)}
    if len(widths) != 1 or next(iter(widths)) < 2: return None
    for row in _csv_rows_quoted(text, ","):
        if not any(v.strip() for v, _ in row): continue
        # A first record without an amount (a header, "학년,점수") proves the comma; "김가나 185,000" does not.
        amount = any(not q1 and not q2 and _THOUSANDS_L.search(v1) and _THOUSANDS_R.fullmatch(v2) for (v1, q1), (v2, q2) in zip(row, row[1:]))
        return None if amount else ","
    return None
def _child_parse(path: Path, ext: str, stem: str, fp, sep: str | None = None):
    st = {"cells": 0, "chars": 0, "mc": max(1, int(os.environ.get("STUDIO_MAX_CELLS", "500000"))), "mch": max(1000, int(os.environ.get("STUDIO_MAX_CHARS", "5000000"))), "trunc": False, "last_row": 0, "sheets": 0, "trunc_sheet": "", "unread": [], "bad_coord": False}
    mt = max(1, int(os.environ.get("STUDIO_MAX_TEXT_CHARS", "5000000")))
    done = lambda kind, rs, meta=None, **kw: _emit(fp, {"t": "done", "kind": kind, "read_status": rs, "meta": meta or {}, **kw})
    if ext == ".xlsx":
        err, zu = _check_xlsx_zip(path)
        if err: return done("spreadsheet", "kept, not read", {"reason": err})
        try: import openpyxl, openpyxl.reader.excel as _oxe, openpyxl.styles.numbers as _oxn, openpyxl.worksheet._reader as _oxr, openpyxl.worksheet.worksheet as _oxw  # type: ignore
        except ImportError: return done("spreadsheet", "kept, not read", {"reason": "openpyxl not installed"})
        orig_fe, orig_cmr, wb_f, wb_v, added_fmts = _oxr.from_excel, _oxw.Worksheet._clean_merge_range, None, None, []
        defined_fmts = _defined_numfmt_ids(path)
        for nid in _KO_DATE_FMT_IDS:
            if nid not in defined_fmts and nid not in _oxn.BUILTIN_FORMATS:
                _oxn.BUILTIN_FORMATS[nid] = _oxn.BUILTIN_FORMATS[14]; added_fmts.append(nid)
        for nid in _KO_TIME_FMT_IDS:
            if nid not in defined_fmts and nid not in _oxn.BUILTIN_FORMATS:
                _oxn.BUILTIN_FORMATS[nid] = _oxn.BUILTIN_FORMATS[21]; added_fmts.append(nid)
        def _safe_fe(v, ep=_oxr.WINDOWS_EPOCH, timedelta=False):
            try: return v if (v is None or (not timedelta and isinstance(v, (int, float)) and (v <= 0 or not math.isfinite(v)))) else orig_fe(v, ep, timedelta=timedelta)
            except (OverflowError, ValueError): return v
        def _save_merge(ws, mcr):
            r1, c1, r2, c2, h = mcr.min_row, mcr.min_col, mcr.max_row, mcr.max_col, ws.__dict__.setdefault("_studio_hidden", {})
            [h.setdefault((r, c), cl.value) for r, c, cl in (((r, c, ws._cells.get((r, c))) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)) if (r2 - r1 + 1) * (c2 - c1 + 1) <= len(ws._cells) else ((r, c, cl) for (r, c), cl in ws._cells.items() if r1 <= r <= r2 and c1 <= c <= c2)) if (r, c) != (r1, c1) and cl is not None and cl.value is not None]; return orig_cmr(ws, mcr)
        _oxr.from_excel, _oxw.Worksheet._clean_merge_range = _safe_fe, _save_merge
        try:
            with path.open("rb") as f1, path.open("rb") as f2:
                rd = _oxe.ExcelReader(f1, read_only=False, data_only=False); rd.read(); wb_f, wb_v, unread = rd.wb, openpyxl.load_workbook(f2, data_only=True, read_only=True), st["unread"]
                unread.extend([f"chartsheet:{_fit_title(c.title, 'chart', unread)}" for c in wb_f.chartsheets] + [f"sheet_missing:{_fit_title(sh.name, 'sheet', unread)}" for sh in rd.parser.sheets if not ((rl := rd.parser.rels.get(sh.id) if sh.id else None) and rl.target in rd.valid_files)] + zu + (["macro:vbaProject"] if (getattr(wb_f, "vba_archive", None) and "macro:vbaProject" not in zu) else []))
                has_comm, titles = any(u.startswith("comments(") for u in zu), [_fit_title(ws.title, f"Sheet{i}", unread) for i, ws in enumerate(wb_f.worksheets, 1)]; _emit(fp, {"t": "sheet_list", "names": titles, "unread": list(unread)})
                for idx, (ws, title) in enumerate(zip(wb_f.worksheets, titles), 1):
                    if st["trunc"]: unread.append(f"sheet:{title}(limit)"); continue
                    unread += [f"{lbl}:{title}({n})" for attr, lbl in (("_charts", "charts"), ("_pivots", "pivots")) if (n := len(getattr(ws, attr, ())))]
                    merges, m_map, big_m, m_row = [(m.min_row, m.min_col, m.max_row, m.max_col, str(m)) for m in ws.merged_cells.ranges], {}, [], {}
                    for r1, c1, r2, c2, rng in merges: ([m_map.setdefault((r, c), rng) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)] if (r2 - r1 + 1) * (c2 - c1 + 1) <= 10000 and len(m_map) < 200000 else big_m.append((r1, c1, r2, c2, rng)))
                    for (mr_r, mr_c), rng in m_map.items(): m_row.setdefault(mr_r, []).append((mr_c, rng))
                    hid, cached = ws.__dict__.get("_studio_hidden", {}), {}; cv = lambda c: hid.get((c.row, c.column), c.value)
                    f_coords = {(c.row, c.column) for c in ws._cells.values() if getattr(c, "data_type", None) == "f" or (isinstance((v := cv(c)), str) and v.startswith("=")) or hasattr(v, "text") or type(v).__name__.endswith("Formula")}
                    if f_coords and ws.title in wb_v.sheetnames: ws_v = wb_v[ws.title]; (ws_v.reset_dimensions() if hasattr(ws_v, "reset_dimensions") else None); cached = {(vc.row, vc.column): vc.value for vrow in ws_v.iter_rows() for vc in vrow if vc.value is not None and (vc.row, vc.column) in f_coords}
                    def _ws_rows():
                        nonlocal has_comm
                        for rn, grp in itertools.groupby(sorted(ws._cells.values(), key=lambda x: (x.row, x.column)), key=lambda x: x.row):
                            cs, seen_c = [], set()
                            for cl in grp:
                                if not has_comm and getattr(cl, "comment", None) is not None: unread.append(f"comments:{title}"); has_comm = True
                                mr = m_map.get((cl.row, cl.column)) or (next((rng for r1, c1, r2, c2, rng in big_m if r1 <= cl.row <= r2 and c1 <= cl.column <= c2), None) if big_m else None)
                                v, dt = cv(cl), getattr(cl, "data_type", None)
                                if v is None and mr is None and dt not in ("f", "e"): continue
                                isf = (cl.row, cl.column) in f_coords; fm = _formula_str(v) if isf else None; seen_c.add(cl.column)
                                cs.append({"r": cl.row, "c": cl.column, "ref": cl.coordinate, "v": (_fmt_val(cv_v) if (cv_v := cached.get((cl.row, cl.column))) is not None else fm) if isf else _fmt_val(v), "f": fm, "isf": isf, "ism": mr is not None, "mr": mr, "ish": False})
                            if rn in m_row:
                                for mc, rng in m_row[rn]:
                                    if mc not in seen_c: cs.append({"r": rn, "c": mc, "ref": f"{_col(mc)}{rn}", "v": None, "f": None, "isf": False, "ism": True, "mr": rng, "ish": False})
                                cs.sort(key=lambda x: x["c"])
                            if cs: yield rn, cs
                    _stream_rows(fp, idx, title, _ws_rows(), st, hidden=(getattr(ws, "sheet_state", "visible") != "visible"))
                    if st["bad_coord"]: return done("spreadsheet", "kept, not read", {"reason": "cell coordinate out of range"})
                rs = ((f"read up to row {st['last_row']}" + (f" ({st['trunc_sheet']})" if len(wb_f.worksheets) > 1 else "")) if st["last_row"] else ("partial (sheet limit)" if st["sheets"] else "kept, not read")) if st["trunc"] else (("partial (unread parts)" if unread else "read") if wb_f.worksheets else "kept, not read")
                meta = {"unread_parts": unread} if unread else {}
                if rs != "read": meta.setdefault("reason", "cell or text limit reached" if st["trunc"] else ("no worksheets" if not wb_f.worksheets else "unread workbook elements"))
                done("spreadsheet", rs, meta)
        finally:
            (wb_f.close() if wb_f else None); (wb_v.close() if wb_v else None); _oxr.from_excel, _oxw.Worksheet._clean_merge_range = orig_fe, orig_cmr
            for _k in added_fmts: _oxn.BUILTIN_FORMATS.pop(_k, None)
    elif ext == ".csv":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("spreadsheet", "kept, not read", {"reason": err})
        def _csv_lines(tag: str, base_reason: str, extra_unread: list[str] | None = None):
            body, _, trunc = _collect_lines(text, mt)
            un = list(extra_unread or []) + (["text_truncated"] if trunc else [])
            reason = f"{base_reason}; 글자가 길어 일부만 보관함" if trunc else base_reason
            meta = {"encoding": enc, "reason": reason, **({"unread_parts": un} if un else {})}
            rs = f"partial ({tag}, text cut)" if trunc else f"partial ({tag})"
            return done("csv", rs, meta, extracted_text=body)
        if sep is None:
            try: sep = _detect_csv_sep(text)
            except csv.Error as exc:
                if "field larger than field limit" in str(exc): raise
                return _csv_lines("bad quote", "따옴표가 맞지 않아 줄 그대로 둠", ["csv:unclosed_quote"] if "unexpected end of data" in str(exc) else None)
        if sep is None:
            return _csv_lines("separator unknown", "구분 기호를 사람이 정해야 함: intake --sep")
        has_nl = False
        try:
            for row in csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True):
                if any("\n" in v or "\r" in v for v in row):
                    if sep == "\t": return _csv_lines("bad quote", "따옴표가 맞지 않아 줄 그대로 둠")
                    has_nl = True
        except csv.Error as exc:
            if "field larger than field limit" in str(exc): raise
            return _csv_lines("bad quote", "따옴표가 맞지 않아 줄 그대로 둠", ["csv:unclosed_quote"] if "unexpected end of data" in str(exc) else None)
        mk_c = lambda ri, r: (ri, [{"r": ri, "c": ci, "ref": f"{_col(ci)}{ri}", "v": v, "f": v if v.startswith("=") else None, "isf": v.startswith("="), "ism": False, "mr": None, "ish": False} for ci, v in enumerate(r, 1) if v != ""])
        _csv_it = lambda: (mk_c(ri, row) for ri, row in enumerate(csv.reader(io.StringIO(text, newline=""), delimiter=sep, strict=True), 1))
        _stream_rows(fp, 1, _fit_title(stem, "csv", st["unread"]), _csv_it(), st)
        rs = (f"read up to row {st['last_row']}" if st["last_row"] else "kept, not read") if st["trunc"] else ("partial (multiline cell)" if has_nl else ("partial (unread parts)" if st["unread"] else "read"))
        meta = {"encoding": enc, **({"separator": sep} if sep != "," else {}), **({"unread_parts": st["unread"]} if st["unread"] else {})}
        if rs != "read":
            if st["trunc"]: meta["reason"] = "칸 안에 줄바꿈 있음; 셀 또는 글자 수 상한 도달" if has_nl else "cell or text limit reached"
            elif has_nl: meta["reason"] = "칸 안에 줄바꿈 있음"
            else: meta.setdefault("reason", "unread parts")
        done("spreadsheet", rs, meta)
    elif ext == ".txt":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("text", "kept, not read", {"reason": err})
        body, last_line, trunc = _collect_lines(text, mt)
        meta = {"encoding": enc, **({"reason": "extracted text truncated", "unread_parts": ["text_truncated"]} if trunc else {})}
        rs = (f"read up to row {last_line}" if last_line else "kept, not read") if trunc else "read"
        done("text", rs, meta, extracted_text=(body if rs != "kept, not read" else None))
    elif ext in IMAGE_EXTS:
        taken, place = _inspect_exif(path, ext)
        done("image", "not read", {"reason": "image not read"}, taken_at=taken, place_status=place)
    elif ext == ".pdf":
        txt, trunc, meta, empty_p, has_tool, warn_parts = None, False, {}, [], False, []
        try:
            if shutil.which("pdftotext"):
                has_tool = True
                r = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, encoding="utf-8", errors="replace", timeout=15)
                err_t = (safe_text(r.stderr) or "").replace("\r", " ").replace("\n", " ").strip()
                if r.returncode != 0: warn_parts.append(f"pdftotext 종료 코드 {r.returncode}")
                if err_t: warn_parts.append(f"pdftotext 경고: {err_t[:200] + ('…' if len(err_t) > 200 else '')}")
                if r.stdout:
                    pages = r.stdout.split("\x0c")[:-1] if r.stdout.endswith("\x0c") else r.stdout.split("\x0c")
                    empty_p = [i for i, pg in enumerate(pages, 1) if not pg.strip()]
                    if (raw_t := safe_text(r.stdout.strip())):
                        txt, trunc = ((raw_t[:mt], True) if len(raw_t) > mt else (raw_t, False))
                        if empty_p: meta["unread_parts"] = [f"pdf_pages_no_text:{len(empty_p)}(p{','.join(str(x) for x in empty_p[:10])}{'…' if len(empty_p) > 10 else ''})"]
        except (subprocess.TimeoutExpired, OSError):
            meta["reason"] = "pdf timeout"
        if trunc: meta.setdefault("unread_parts", []).append("text_truncated")
        if txt:
            rs_parts = ["글자만 읽음, 그림과 스캔은 읽지 않음"]
            if trunc: rs_parts.append("추출한 글자가 길어 일부만 보관함")
            if empty_p: rs_parts.append(f"텍스트 없는 페이지 {len(empty_p)}쪽")
            rs_parts.extend(warn_parts)
            meta["reason"] = "; ".join(rs_parts)
            rs = (f"partial (text cut, {len(empty_p)} unread pages)" if empty_p else "partial (text cut)") if trunc else (f"partial ({len(empty_p)} unread pages)" if empty_p else "partial (text only)")
        else:
            rs = "not read"
            if "reason" not in meta:
                meta["reason"] = "; ".join(["PDF에서 추출할 텍스트 없음", *warn_parts]) if warn_parts else ("no extractable text in pdf" if has_tool else "pdftotext not installed")
        done("pdf", rs, meta, extracted_text=txt)
def _kill_child(pid: int):
    for fn in (os.killpg, os.kill):
        with suppress(OSError): fn(pid, signal.SIGKILL)
    with suppress(OSError): os.waitpid(pid, 0)
def read_file_isolated(blob: Path, rel: str, fdir: Path | None = None, sep: str | None = None):
    ext = Path(rel).suffix.lower()
    if ext in ARCHIVE_EXTS or ext in MACRO_EXTS: return {"kind": "archive" if ext in ARCHIVE_EXTS else "other", "read_status": "kept, not read", "meta": {"reason": "archive not unpacked" if ext in ARCHIVE_EXTS else "macro not run"}}, None, None
    if ext not in (".xlsx", ".csv", ".txt", ".pdf") and ext not in IMAGE_EXTS: return {"kind": "other", "read_status": "kept, not read", "meta": {"reason": "legacy xls not supported" if ext == ".xls" else "unsupported file format"}}, None, None
    base_dir = fdir or (Path(ev) if (ev := os.environ.get("STUDIO_FILES", "").strip()) else blob.parent.parent)
    rdir = base_dir / READER_TMP_DIR; mkdir_private(rdir)
    tf = tempfile.NamedTemporaryFile(dir=rdir, prefix=f"nd_{os.getpid()}_", suffix=".jsonl", delete=False)
    nd_path = tf.name; lock_fd = os.dup(tf.fileno()); os.fchmod(lock_fd, 0o600); tf.close(); fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    mem, tmo, ppid = int(os.environ.get("STUDIO_CHILD_MEM_BYTES", str(600 * 1024 * 1024))), float(os.environ.get("STUDIO_CHILD_TIMEOUT", "120")), os.getpid(); sys.stdout.flush(); sys.stderr.flush()
    try: pid = os.fork()
    except BaseException: Path(nd_path).unlink(missing_ok=True); os.close(lock_fd); raise
    if pid == 0:
        code = 0
        try:
            with suppress(Exception): ctypes.CDLL("libc.so.6").prctl(1, signal.SIGKILL)
            if os.getppid() != ppid: os._exit(137)
            os.setpgrp(); signal.signal(signal.SIGTERM, signal.SIG_DFL)
            if hasattr(signal, "SIGHUP"): signal.signal(signal.SIGHUP, signal.SIG_DFL)
            os.environ["OMP_THREAD_LIMIT"] = "1"; (resource.setrlimit(resource.RLIMIT_AS, (mem, mem)) if hasattr(resource, "RLIMIT_AS") else None)
            with open(nd_path, "w", encoding="utf-8") as fp:
                os.fchmod(fp.fileno(), 0o600)
                try: _child_parse(blob, ext, Path(rel).stem, fp) if sep is None else _child_parse(blob, ext, Path(rel).stem, fp, sep=sep)
                except MemoryError: _emit(fp, {"t": "err", "reason": "memory limit"}); code = 137
                except Exception as exc: _emit(fp, {"t": "err", "reason": safe_text(f"{type(exc).__name__}: {exc}")}); code = 1
        except BaseException: code = 137
        os._exit(code)
    deadline = time.monotonic() + tmo
    try:
        while True:
            wp, status = os.waitpid(pid, os.WNOHANG)
            if wp == pid: _LOCK_FDS[nd_path] = lock_fd; return None, nd_path, (None if (c := os.waitstatus_to_exitcode(status)) == 0 else f"child exit {c}")
            if time.monotonic() >= deadline: _kill_child(pid); _LOCK_FDS[nd_path] = lock_fd; return None, nd_path, f"time limit ({tmo}s)"
            time.sleep(0.002)
    except BaseException: _kill_child(pid); Path(nd_path).unlink(missing_ok=True); os.close(lock_fd); raise
