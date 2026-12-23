import csv, datetime, hashlib, io, itertools, json, math, os, re, resource, shutil, signal, stat, struct, subprocess, sys, tempfile, time, uuid, zipfile, zlib
from collections import Counter
from pathlib import Path
ARCHIVE_EXTS, MACRO_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}, {".xlsm", ".docm", ".pptm", ".xlsb"}
IMAGE_EXTS, MAX_XLSX_BYTES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}, 50 * 1024 * 1024
_K_DASH, _K_PLAIN = re.compile(r"^-{3,}\s*(\d{4}년\s*\d{1,2}월\s*\d{1,2}일(?:\s+[월화수목금토일]요일)?)\s*-{3,}$"), re.compile(r"^(\d{4}년\s*\d{1,2}월\s*\d{1,2}일\s+[월화수목금토일]요일)$")
_K_PC = re.compile(r"^\[([^\]]+)\]\s*\[((?:오전|오후|AM|PM)\s*\d{1,2}:\d{2})\]\s*(.*)$")
_K_MOB = re.compile(r"^((?:\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.|\d{4}년\s*\d{1,2}월\s*\d{1,2}일)\s*(?:(?:오전|오후|AM|PM)\s*)?\d{1,2}:\d{2}),\s*([^:]+?)\s*:\s*(.*)$")
_K_SYS = re.compile(r"^(.+님이\s+(?:들어왔|나갔|채팅방을\s+나갔|.+초대했|.+내보냈)습니다\.?|채팅방\s*관리자가\s+.+|.+\s+(?:joined|left)\.?)$")
_RE_PHONE, _RE_MONEY = re.compile(r"^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$"), re.compile(r"^([₩￦]?\s*-?\d{1,3}(,\d{3})+(\s*원)?|[₩￦]\s*-?\d+(\s*원)?|-?\d+\s*원)$")
_RE_DATE, _RE_NUM, _RE_EMAIL = re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}(?:\s|$)"), re.compile(r"^-?\d+(\.\d+)?$"), re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_RE_SEQ_INT = re.compile(r"^(\d{1,4})일?$")
_MARKS = {"○", "O", "o", "×", "X", "x", "△", "●", "◎", "결", "출", "지", "조", "병", "✓", "✔", "✗"}
_WEEKDAYS = {"월", "화", "수", "목", "금", "토", "일", "월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일", "mon", "tue", "wed", "thu", "fri", "sat", "sun"}
_emit, _col = lambda fp, obj: (fp.write(json.dumps(obj, ensure_ascii=False) + "\n"), fp.flush()), lambda c: "" if c <= 0 else _col((c - 1) // 26) + chr(65 + (c - 1) % 26)
_formula_str = lambda v: None if v is None else (safe_text((s if s.startswith("=") else "=" + s)) if (s := v if isinstance(v, str) else v.text if (isinstance(getattr(v, "text", None), str) and v.text) else f"=TABLE({getattr(v, 'r1', None) or ''},{getattr(v, 'r2', None) or ''})" if type(v).__name__ == "DataTableFormula" else f"=[{type(v).__name__}]") else None)

def mkdir_private(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True); os.chmod(path, 0o700)
def write_private_text(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fp: fp.write(text)
    except BaseException:
        try: os.close(fd)
        except OSError: pass
        raise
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
def stream_store_file(src: Path, fdir: Path) -> tuple[str, int, Path]:
    mkdir_private(fdir); tmp = fdir / f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"; h, size = hashlib.sha256(), 0
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.fchmod(fd, 0o600)
        with src.open("rb") as rf, os.fdopen(fd, "wb") as wf:
            while (ch := rf.read(65536)): h.update(ch); wf.write(ch); size += len(ch)
        sha = h.hexdigest(); dst = fdir / sha[:2] / sha
        mkdir_private(dst.parent)
        if not dst.exists():
            try: os.link(tmp, dst)
            except FileExistsError: pass
            except OSError: (os.replace(tmp, dst) if not dst.exists() else None)
        if dst.exists(): os.chmod(dst, 0o600)
        return sha, size, dst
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
            total += st.st_size; sr = _safe_rel(rr_rel, used); items.append((sr, res, st)); (notes.append(("not_read", False, f"긴 경로 축약({sr}): 원본 시작 {safe_text(rr_rel)[:200]}", {"file": sr, "original_path_prefix": safe_text(rr_rel)[:300]})) if (sr.startswith("_long_") and not rr_rel.startswith("_long_")) else None)
    return items, notes, total
_fmt_val = lambda v: None if v is None else ("TRUE" if v else "FALSE") if isinstance(v, bool) else v.strftime("%Y-%m-%d" if (v.hour == v.minute == v.second == 0) else "%Y-%m-%d %H:%M:%S") if isinstance(v, datetime.datetime) else v.isoformat() if isinstance(v, datetime.date) else safe_text(str(v))
def _header_and_cols(rows: list, merges: list) -> tuple[int, list[dict]]:
    if not rows: return 0, []
    by_r, rnums, cols = {rn: {c["c"]: c for c in cs} for rn, cs in rows}, [rn for rn, _ in rows], sorted({c["c"] for _, cs in rows for c in cs})
    rvals = lambda i: [str(c["v"]).strip() for c in by_r[rnums[i]].values() if c.get("v") not in (None, "") and str(c["v"]).strip()]
    has_m = lambda i: any(c.get("ism") for c in by_r[rnums[i]].values())
    def is_seq_hdr(i: int) -> bool:
        rc = sorted(by_r[rnums[i]].values(), key=lambda x: x["c"])
        pairs = [(c["c"], int(m.group(1))) for c in rc if c.get("v") not in (None, "") and (m := _RE_SEQ_INT.match(str(c["v"]).strip()))]
        best, run = 0, 0
        for idx, (ci, iv) in enumerate(pairs):
            run = (run + 1) if (idx > 0 and ci == pairs[idx - 1][0] + 1 and iv == pairs[idx - 1][1] + 1) else 1
            if run > best: best = run
        if best < 3: return False
        vs = rvals(i)
        if all(_RE_NUM.match(v) for v in vs) and i + 1 < len(rnums):
            nvs = rvals(i + 1)
            if len(nvs) >= min(3, len(vs)) and all(_RE_NUM.match(v) for v in nvs): return False
        return True
    def is_wd_row(i: int) -> bool:
        vs = rvals(i); return len(vs) >= 3 and sum(1 for v in vs if v.lower() in _WEEKDAYS) / len(vs) >= 0.8
    def is_title(i: int) -> bool:
        vs = rvals(i)
        if len(vs) != 1 or i + 1 >= len(rnums): return False
        if not any(len(rvals(j)) > 1 for j in range(i + 1, min(len(rnums), i + 5))): return False
        v = vs[0]; return not (_RE_PHONE.match(v) or _RE_MONEY.match(v) or _RE_NUM.match(v) or v in _MARKS)
    def is_data(i: int) -> bool:
        if is_seq_hdr(i) or is_wd_row(i): return False
        rc, vs = list(by_r[rnums[i]].values()), rvals(i)
        if any(c.get("isf") for c in rc): return True
        if any(_RE_PHONE.match(v) or _RE_MONEY.match(v) or _RE_DATE.match(v) or _RE_NUM.match(v) or _RE_EMAIL.match(v) for v in vs): return True
        return len(vs) >= 2 and any(v in _MARKS for v in vs)
    def row0_repeats() -> bool:
        if has_m(0) or len(rnums) < 2 or is_seq_hdr(0) or is_wd_row(0): return False
        for ci, c in by_r[rnums[0]].items():
            v = str(c["v"]).strip() if c.get("v") not in (None, "") else ""
            if v and any(str(by_r[rnums[j]][ci].get("v", "")).strip() == v for j in range(1, min(len(rnums), 6)) if ci in by_r[rnums[j]] and by_r[rnums[j]][ci].get("v") not in (None, "")): return True
        return False
    if is_title(0):
        hdr = 1
        if len(rnums) > 1 and not is_data(1):
            hdr = 2
            if len(rnums) > 2 and (is_wd_row(2) or ((has_m(1) or has_m(2)) and not is_data(2))): hdr = 3
    elif is_data(0) or row0_repeats(): hdr = 0
    else:
        hdr = 1
        if len(rnums) > 1 and (is_wd_row(1) or ((has_m(0) or has_m(1)) and not is_data(1))):
            hdr = 2
            if len(rnums) > 2 and (is_wd_row(2) or (has_m(2) and not is_data(2))): hdr = 3
    hdr = min(hdr, len(rnums))
    if hdr == 0: return 0, [{"c": ci, "name": f"col_{ci}"} for ci in cols]
    h_rows, mhdr, span = rnums[:hdr], {}, {}
    for r in h_rows:
        nev, hspan, hm = set(), False, False
        for cell in by_r[r].values():
            if (v := str(cell.get("v", "")).strip()[:120] if cell.get("v") not in (None, "") else ""):
                nev.add(v)
                for r1, c1, r2, c2, rng in merges:
                    if rng == cell.get("mr"): hm, hspan = True, hspan or (c2 > c1); [mhdr.setdefault((hr, hc), v) for hr in h_rows for hc in cols if r1 <= hr <= r2 and c1 <= hc <= c2]
        span[r] = len(h_rows) > 1 and len(nev) == 1 and (hspan or (r == h_rows[0] and not hm))
    act = [r for r in h_rows if not span.get(r)] or h_rows; names = [" / ".join(dict.fromkeys(v for r in act if (v := (str(by_r[r][ci]["v"]).strip()[:120] if (ci in by_r[r] and by_r[r][ci].get("v") not in (None, "")) else mhdr.get((r, ci), ""))))) or f"col_{ci}" for ci in cols]; cnt = Counter(names)
    return hdr, [{"c": ci, "name": f"{nm} ({ci}열)" if cnt[nm] > 1 else nm} for nm, ci in zip(names, cols)]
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
    ifd = lambda tf, e, off: [struct.unpack(e + "HHII", tf[off + 2 + i * 12:off + 14 + i * 12]) for i in range(struct.unpack(e + "H", tf[off:off + 2])[0] if 0 <= off <= len(tf) - 2 else 0) if off + 14 + i * 12 <= len(tf)]
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        if (mk := data[pos + 1]) in (0xD9, 0xDA): done_scan = True; break
        if (sl := struct.unpack(">H", data[pos + 2:pos + 4])[0]) < 2: break
        if mk == 0xE1 and (seg := data[pos + 4:pos + 2 + sl]).startswith(b"Exif\x00\x00") and len(tf := seg[6:]) >= 8 and tf[:2] in (b"II", b"MM"):
            e = "<" if tf[:2] == b"II" else ">"; off = struct.unpack(e + "I", tf[4:8])[0]
            if 8 <= off <= len(tf) - 2 and off + 2 + struct.unpack(e + "H", tf[off:off + 2])[0] * 12 <= len(tf):
                done_scan = True; es = ifd(tf, e, off); exo = next((v for t, _, _, v in es if t == 0x8769), None)
                if any(t == 0x8825 for t, *_ in es): place = "present"
                for t, typ, num, val in es + (ifd(tf, e, exo) if exo is not None else []):
                    if t == 0x9003 and typ == 2 and val + num <= len(tf): taken = safe_text(tf[val:val + num].rstrip(b"\x00").decode("ascii", "ignore"))
            break
        pos += 2 + sl
    return taken, (place if (done_scan or place == "present") else "unchecked")
def _stream_rows(fp, idx: int, name: str, row_iter, merges: list, st: dict, hidden: bool = False):
    buf, emitted = [], False; st["last_row"] = 0
    def flush_hdr():
        nonlocal emitted; hdr, cols = _header_and_cols(buf, merges); hset = {rn for rn, _ in buf[:hdr]}; _emit(fp, {"t": "sheet", "idx": idx, "name": name, "hdr": hdr, "cols": cols, "hidden": hidden}); st["sheets"] += 1
        for rn, cs in buf: [c.__setitem__("ish", rn in hset) for c in cs]; _emit(fp, {"t": "row", "idx": idx, "r": rn, "cells": cs}); st["last_row"] = rn
        buf.clear(); emitted = True
    for rn, cs in row_iter:
        if rn < 1 or rn > 2147483647 or any(c["c"] < 1 or c["c"] > 2147483647 for c in cs): st["bad_coord"] = True; return
        if not cs: continue
        if st["cells"] + (rc := len(cs)) > st["mc"] or st["chars"] + (rch := sum(len(c.get("v") or "") + len(c.get("f") or "") for c in cs)) > st["mch"]:
            st["trunc"] = True; (flush_hdr() if (not emitted and buf) else None); ((st.__setitem__("trunc_sheet", name) or _emit(fp, {"t": "sheet_trunc", "idx": idx, "last_row": st["last_row"]})) if emitted else st["unread"].append(f"sheet:{name}(limit)")); return
        st["cells"] += rc; st["chars"] += rch
        if not emitted: buf.append((rn, cs)); (flush_hdr() if len(buf) >= 6 else None)
        else: _emit(fp, {"t": "row", "idx": idx, "r": rn, "cells": cs}); st["last_row"] = rn
    (flush_hdr() if not emitted else None); _emit(fp, {"t": "sheet_done", "idx": idx})
def _child_parse(path: Path, ext: str, stem: str, fp):
    st = {"cells": 0, "chars": 0, "mc": max(1, int(os.environ.get("STUDIO_MAX_CELLS", "100000"))), "mch": max(1000, int(os.environ.get("STUDIO_MAX_CHARS", "5000000"))), "trunc": False, "last_row": 0, "sheets": 0, "trunc_sheet": "", "unread": [], "bad_coord": False}
    mm, mt = max(1, int(os.environ.get("STUDIO_MAX_MESSAGES", "50000"))), max(1, int(os.environ.get("STUDIO_MAX_TEXT_CHARS", "100000")))
    done = lambda kind, rs, meta=None, **kw: _emit(fp, {"t": "done", "kind": kind, "read_status": rs, "meta": meta or {}, **kw})
    if ext == ".xlsx":
        err, zu = _check_xlsx_zip(path)
        if err: return done("spreadsheet", "kept, not read", {"reason": err})
        try: import openpyxl, openpyxl.reader.excel as _oxe, openpyxl.worksheet._reader as _oxr, openpyxl.worksheet.worksheet as _oxw  # type: ignore
        except ImportError: return done("spreadsheet", "kept, not read", {"reason": "openpyxl not installed"})
        orig_fe, orig_cmr, wb_f, wb_v = _oxr.from_excel, _oxw.Worksheet._clean_merge_range, None, None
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
                    merges, m_map, big_m = [(m.min_row, m.min_col, m.max_row, m.max_col, str(m)) for m in ws.merged_cells.ranges], {}, []
                    for r1, c1, r2, c2, rng in merges: ([m_map.setdefault((r, c), rng) for r in range(r1, r2 + 1) for c in range(c1, c2 + 1)] if (r2 - r1 + 1) * (c2 - c1 + 1) <= 10000 and len(m_map) < 200000 else big_m.append((r1, c1, r2, c2, rng)))
                    hid, cached = ws.__dict__.get("_studio_hidden", {}), {}; cv = lambda c: hid.get((c.row, c.column), c.value)
                    f_coords = {(c.row, c.column) for c in ws._cells.values() if getattr(c, "data_type", None) == "f" or (isinstance((v := cv(c)), str) and v.startswith("=")) or hasattr(v, "text") or type(v).__name__.endswith("Formula")}
                    if f_coords and ws.title in wb_v.sheetnames: ws_v = wb_v[ws.title]; (ws_v.reset_dimensions() if hasattr(ws_v, "reset_dimensions") else None); cached = {(vc.row, vc.column): vc.value for vrow in ws_v.iter_rows() for vc in vrow if vc.value is not None and (vc.row, vc.column) in f_coords}
                    def _ws_rows():
                        nonlocal has_comm
                        for rn, grp in itertools.groupby(sorted(ws._cells.values(), key=lambda x: (x.row, x.column)), key=lambda x: x.row):
                            cs = []
                            for cl in grp:
                                if not has_comm and getattr(cl, "comment", None) is not None: unread.append(f"comments:{title}"); has_comm = True
                                mr = m_map.get((cl.row, cl.column)) or (next((rng for r1, c1, r2, c2, rng in big_m if r1 <= cl.row <= r2 and c1 <= cl.column <= c2), None) if big_m else None)
                                v, dt = cv(cl), getattr(cl, "data_type", None)
                                if v is None and mr is None and dt not in ("f", "e"): continue
                                isf = (cl.row, cl.column) in f_coords; fm = _formula_str(v) if isf else None; cs.append({"r": cl.row, "c": cl.column, "ref": cl.coordinate, "v": (_fmt_val(cv_v) if (cv_v := cached.get((cl.row, cl.column))) is not None else fm) if isf else _fmt_val(v), "f": fm, "isf": isf, "ism": mr is not None, "mr": mr, "ish": False})
                            if cs: yield rn, cs
                    _stream_rows(fp, idx, title, _ws_rows(), merges, st, hidden=(getattr(ws, "sheet_state", "visible") != "visible"))
                    if st["bad_coord"]: return done("spreadsheet", "kept, not read", {"reason": "cell coordinate out of range"})
                rs = ((f"read up to row {st['last_row']}" + (f" ({st['trunc_sheet']})" if len(wb_f.worksheets) > 1 else "")) if st["last_row"] else ("partial (sheet limit)" if st["sheets"] else "kept, not read")) if st["trunc"] else (("partial (unread parts)" if unread else "read") if wb_f.worksheets else "kept, not read")
                meta = {"unread_parts": unread} if unread else {}
                if rs != "read": meta.setdefault("reason", "cell or text limit reached" if st["trunc"] else ("no worksheets" if not wb_f.worksheets else "unread workbook elements"))
                done("spreadsheet", rs, meta)
        finally: (wb_f.close() if wb_f else None); (wb_v.close() if wb_v else None); _oxr.from_excel, _oxw.Worksheet._clean_merge_range = orig_fe, orig_cmr
    elif ext == ".csv":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("spreadsheet", "kept, not read", {"reason": err})
        mk = f"__STUDIO_EOF_{uuid.uuid4().hex}__\n"; mk_c = lambda ri, r: (ri, [{"r": ri, "c": ci, "ref": f"{_col(ci)}{ri}", "v": v, "f": v if v.startswith("=") else None, "isf": v.startswith("="), "ism": False, "mr": None, "ish": False} for ci, v in enumerate(r, 1) if v != ""])
        def _csv_it():
            prev, ri = None, 0
            for row in csv.reader(itertools.chain(io.StringIO(text, newline=""), (mk,))):
                if prev is not None: ri += 1; yield mk_c(ri, prev)
                prev = row
            if prev is not None and prev != [mk[:-1]]: st["unread"].append("csv:unclosed_quote"); (prev.__setitem__(-1, prev[-1][:-len(mk)]) if (prev and prev[-1].endswith(mk)) else None); yield mk_c(ri + 1, prev)
        _stream_rows(fp, 1, _fit_title(stem, "csv", st["unread"]), _csv_it(), [], st)
        rs = (f"read up to row {st['last_row']}" if st["last_row"] else "kept, not read") if st["trunc"] else ("partial (unclosed quote)" if "csv:unclosed_quote" in st["unread"] else ("partial (unread parts)" if st["unread"] else "read"))
        meta = {"encoding": enc, **({"unread_parts": st["unread"]} if st["unread"] else {})}
        if rs != "read": meta.setdefault("reason", "cell or text limit reached" if st["trunc"] else ("unclosed csv quote" if "csv:unclosed_quote" in st["unread"] else "unread parts"))
        done("spreadsheet", rs, meta)
    elif ext == ".txt":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("other", "kept, not read", {"reason": err})
        lines = text.splitlines(); has_dash = any(_K_DASH.match(ln.strip()) for ln in lines); cd, cur, seq, chs, trunc, unm = "", None, 0, 0, False, []
        flush = lambda: (_emit(fp, {"t": "msg", **cur}) if cur else None)
        for lno, ln in enumerate(lines, 1):
            if not (s := ln.strip()): continue
            dm = _K_DASH.match(s) or (None if has_dash else _K_PLAIN.match(s))
            if dm and "카카오톡" not in ln: flush(); cur = None; cd = dm.group(1).strip()
            elif (m := _K_PC.match(ln)) or (m2 := _K_MOB.match(ln)):
                flush(); cur = None; tm, snd, body = (f"{cd} {m.group(2)}".strip(), m.group(1).strip(), m.group(3)) if m else (m2.group(1).strip(), m2.group(2).strip(), m2.group(3))
                if seq >= mm or chs + (cl := len(tm) + len(snd) + len(body)) > st["mch"]: trunc = True; break
                seq += 1; chs += cl; cur = {"seq": seq, "tm": tm, "s": snd, "b": body}
            elif _K_SYS.match(s): flush(); cur = None; unm.append((lno, ln))
            elif cur:
                if chs + len(ln) + 1 > st["mch"]: trunc = True; break
                chs += len(ln) + 1; cur["b"] += "\n" + ln
            else: unm.append((lno, ln))
        flush()
        if not seq: return done("other", "kept, not read", {"encoding": enc, "reason": "not a recognized chat format"})
        if unm: utxt = "\n".join(f"L{n}: {t}" for n, t in unm); utr = len(utxt) > mt; cut_u = (utxt[:mt].rsplit("\n", 1)[0] if "\n" in utxt[:mt] else "") if (utr and not re.match(r"^L\d+:", utxt[:mt].rsplit("\n", 1)[-1])) else utxt[:mt]; return done("chat", f"read up to row {seq}" if trunc else f"partial ({len(unm)} unmatched lines{', text cut' if utr else ''})", {"encoding": enc, "reason": "message or text limit reached" if trunc else "unmatched chat lines", "unmatched_lines": len(unm), "unread_parts": [f"unmatched_lines:{len(unm)}(L{','.join(str(n) for n, _ in unm[:10])}{'...' if len(unm) > 10 else ''}{',truncated' if utr else ''})"], **({"unmatched_truncated": True} if utr else {})}, extracted_text=cut_u)
        done("chat", f"read up to row {seq}" if trunc else "read", {"encoding": enc, **({"reason": "message or text limit reached"} if trunc else {})})
    elif ext in IMAGE_EXTS or ext == ".pdf":
        taken, place = _inspect_exif(path, ext) if ext in IMAGE_EXTS else (None, "absent"); txt, trunc, meta, empty_p, has_tool = None, False, {}, [], False
        try:
            if ext in IMAGE_EXTS and shutil.which("tesseract") and (lr := subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5)).returncode == 0 and any(x.strip() == "kor" for x in (lr.stdout + lr.stderr).splitlines()):
                has_tool = True
                if (r := subprocess.run(["tesseract", str(path), "stdout", "-l", "kor+eng"], capture_output=True, encoding="utf-8", errors="replace", timeout=20)).returncode == 0 and (raw_t := safe_text(r.stdout.strip())): txt, trunc = (raw_t[:mt], True) if len(raw_t) > mt else (raw_t, False)
            elif ext == ".pdf" and shutil.which("pdftotext"):
                has_tool = True
                if (r := subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, encoding="utf-8", errors="replace", timeout=15)).returncode == 0:
                    pages = r.stdout.split("\x0c")[:-1] if r.stdout.endswith("\x0c") else (r.stdout.split("\x0c") if r.stdout else []); empty_p = [i for i, pg in enumerate(pages, 1) if not pg.strip()]
                    if (raw_t := safe_text(r.stdout.strip())): txt, trunc = ((raw_t[:mt], True) if len(raw_t) > mt else (raw_t, False)); (meta.__setitem__("unread_parts", [f"pdf_pages_no_text:{len(empty_p)}(p{','.join(str(x) for x in empty_p[:10])}{'...' if len(empty_p) > 10 else ''})"]) if empty_p else None)
        except (subprocess.TimeoutExpired, OSError): meta["reason"] = "ocr timeout" if ext in IMAGE_EXTS else "pdf timeout"
        (meta.setdefault("unread_parts", []).append("text_truncated") if trunc else None)
        rs = (f"partial (text cut, {len(empty_p)} unread pages)" if empty_p else "partial (text cut)") if trunc else (f"partial ({len(empty_p)} unread pages)" if (txt and empty_p) else ("read" if txt else "not read"))
        if rs != "read": meta.setdefault("reason", "extracted text truncated" if trunc else ("some pdf pages have no text" if (txt and empty_p) else (("no ocr text" if has_tool else "tesseract not installed") if ext in IMAGE_EXTS else ("no extractable text in pdf" if has_tool else "pdftotext not installed"))))
        done("image" if ext in IMAGE_EXTS else "pdf", rs, meta, extracted_text=txt, **({"taken_at": taken, "place_status": place} if ext in IMAGE_EXTS else {}))
def _kill_child(pid: int):
    for fn in (os.killpg, os.kill):
        try: fn(pid, signal.SIGKILL)
        except OSError: pass
    try: os.waitpid(pid, 0)
    except OSError: pass
def read_file_isolated(blob: Path, rel: str):
    ext = Path(rel).suffix.lower()
    if ext in ARCHIVE_EXTS or ext in MACRO_EXTS: return {"kind": "archive" if ext in ARCHIVE_EXTS else "other", "read_status": "kept, not read", "meta": {"reason": "archive not unpacked" if ext in ARCHIVE_EXTS else "macro not run"}}, None, None
    if ext not in (".xlsx", ".csv", ".txt", ".pdf") and ext not in IMAGE_EXTS: return {"kind": "other", "read_status": "kept, not read", "meta": {"reason": "legacy xls not supported" if ext == ".xls" else "unsupported file format"}}, None, None
    tf = tempfile.NamedTemporaryFile(prefix="studio_nd_", suffix=".jsonl", delete=False); os.fchmod(tf.fileno(), 0o600); tf.close()
    mem, tmo = int(os.environ.get("STUDIO_CHILD_MEM_BYTES", str(600 * 1024 * 1024))), float(os.environ.get("STUDIO_CHILD_TIMEOUT", "60")); sys.stdout.flush(); sys.stderr.flush()
    try: pid = os.fork()
    except BaseException: Path(tf.name).unlink(missing_ok=True); raise
    if pid == 0:
        code = 0
        try:
            os.setpgrp(); signal.signal(signal.SIGTERM, signal.SIG_DFL); os.environ["OMP_THREAD_LIMIT"] = "1"; (resource.setrlimit(resource.RLIMIT_AS, (mem, mem)) if hasattr(resource, "RLIMIT_AS") else None)
            with open(tf.name, "w", encoding="utf-8") as fp:
                os.fchmod(fp.fileno(), 0o600)
                try: _child_parse(blob, ext, Path(rel).stem, fp)
                except MemoryError: _emit(fp, {"t": "err", "reason": "memory limit"}); code = 137
                except Exception as exc: _emit(fp, {"t": "err", "reason": safe_text(f"{type(exc).__name__}: {exc}")}); code = 1
        except BaseException: code = 137
        os._exit(code)
    deadline = time.monotonic() + tmo
    try:
        while True:
            wp, status = os.waitpid(pid, os.WNOHANG)
            if wp == pid: return None, tf.name, (None if (c := os.waitstatus_to_exitcode(status)) == 0 else f"child exit {c}")
            if time.monotonic() >= deadline: _kill_child(pid); return None, tf.name, f"time limit ({tmo}s)"
            time.sleep(0.002)
    except BaseException: _kill_child(pid); Path(tf.name).unlink(missing_ok=True); raise
