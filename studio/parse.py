import csv, datetime, hashlib, io, json, os, re, resource, shutil, signal, stat, struct, subprocess, sys, tempfile, time, uuid, zipfile, zlib
from collections import Counter
from pathlib import Path

ARCHIVE_EXTS, MACRO_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}, {".xlsm", ".docm", ".pptm", ".xlsb"}
IMAGE_EXTS, MAX_XLSX_BYTES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}, 50 * 1024 * 1024
_K_DASH = re.compile(r"^-{3,}\s*(\d{4}년\s*\d{1,2}월\s*\d{1,2}일(?:\s+[월화수목금토일]요일)?)\s*-{3,}$")
_K_PLAIN = re.compile(r"^(\d{4}년\s*\d{1,2}월\s*\d{1,2}일\s+[월화수목금토일]요일)$")
_K_PC = re.compile(r"^\[([^\]]+)\]\s*\[((?:오전|오후|AM|PM)\s*\d{1,2}:\d{2})\]\s*(.*)$")
_K_MOB = re.compile(r"^(\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.\s*(?:오전|오후|AM|PM)\s*\d{1,2}:\d{2}),\s*([^:]+?)\s*:\s*(.*)$")
_emit = lambda fp, obj: (fp.write(json.dumps(obj, ensure_ascii=False) + "\n"), fp.flush())
_col = lambda c: "" if c <= 0 else _col((c - 1) // 26) + chr(65 + (c - 1) % 26)

def safe_text(s: str | None) -> str | None:
    if s is None: return None
    try: s.encode("utf-8"); return s.replace("\x00", "")
    except UnicodeEncodeError:
        raw = os.fsencode(s)
        try: return raw.decode("cp949").replace("\x00", "")
        except UnicodeDecodeError: return raw.decode("utf-8", "replace").replace("\x00", "")
def fit_seg(seg: str, raw: bytes, limit: int = 235) -> str:
    if len(seg.encode("utf-8")) <= limit: return seg
    tag, p = "__" + hashlib.sha256(raw).hexdigest()[:8], Path(seg)
    suf = p.suffix if p.suffix and len(p.suffix.encode("utf-8")) <= 32 else ""
    stem, cap, out, used = (seg[:-len(suf)] if suf else seg), max(1, limit - len((tag + suf).encode("utf-8"))), [], 0
    for ch in stem:
        if used + (cl := len(ch.encode("utf-8"))) > cap: break
        out.append(ch); used += cl
    return "".join(out) + tag + suf
def _safe_rel(rel_raw: str, used: set[str] | None = None) -> str:
    rel = "/".join(fit_seg(f"unnamed_{hashlib.sha256(os.fsencode(s)).hexdigest()[:8]}" if (c := safe_text(s).replace("/", "_")) in ("", ".", "..") else c, os.fsencode(s)) for s in rel_raw.split("/"))
    if used is None or rel not in used: (used.add(rel) if used is not None else None); return rel
    tag, p = hashlib.sha256(os.fsencode(rel_raw)).hexdigest()[:8], Path(rel)
    while (cand := p.with_name(f"{p.stem}__raw_{tag}{p.suffix}").as_posix() if p.suffix else f"{rel}__raw_{tag}") in used: tag = hashlib.sha256(f"{tag}:1".encode()).hexdigest()[:8]
    used.add(cand); return cand
def safe_mtime(ts: float) -> str | None:
    try: return datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError): return None
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while (ch := f.read(65536)): h.update(ch)
    return h.hexdigest()
def stream_store_file(src: Path, fdir: Path) -> tuple[str, int, Path]:
    fdir.mkdir(parents=True, exist_ok=True); tmp = fdir / f".tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"; h, size = hashlib.sha256(), 0
    try:
        with src.open("rb") as rf, tmp.open("wb") as wf:
            while (ch := rf.read(65536)): h.update(ch); wf.write(ch); size += len(ch)
        sha = h.hexdigest(); dst = fdir / sha[:2] / sha
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            try: os.link(tmp, dst)
            except FileExistsError: pass
            except OSError: (os.replace(tmp, dst) if not dst.exists() else None)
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
        for d in sorted(dirs):
            if os.path.islink(fd := cp / d): rd = _safe_rel(fd.relative_to(rr).as_posix()); notes.append(("safety_skip", False, f"심볼릭 링크 폴더 건너뜀: {rd}", {"file": rd, "reason": "symlink_dir"}))
            else: keep.append(d)
        dirs[:] = keep
        for fn in sorted(files):
            full = cp / fn; rel_raw = _safe_rel(full.relative_to(rr).as_posix())
            if os.path.islink(full): notes.append(("safety_skip", False, f"심볼릭 링크 건너뜀: {rel_raw}", {"file": rel_raw, "reason": "symlink"})); continue
            try: res = full.resolve(); rr_rel = res.relative_to(rr).as_posix(); st = os.lstat(full)
            except ValueError: notes.append(("safety_skip", False, f"폴더 밖 경로 거부: {rel_raw}", {"file": rel_raw, "reason": "outside_root"})); continue
            except OSError as exc: notes.append(("not_read", False, f"파일 정보 읽기 실패 건너뜀: {rel_raw}", {"file": rel_raw, "error": safe_text(exc.strerror or str(exc))})); continue
            if not stat.S_ISREG(st.st_mode): notes.append(("safety_skip", False, f"일반 파일 아님 건너뜀: {rel_raw}", {"file": rel_raw, "reason": "non_regular"})); continue
            total += st.st_size; items.append((_safe_rel(rr_rel, used), res, st))
    return items, notes, total
def _fmt_val(v) -> str | None:
    if v is None: return None
    if isinstance(v, bool): return "TRUE" if v else "FALSE"
    return v.strftime("%Y-%m-%d" if (v.hour == v.minute == v.second == 0) else "%Y-%m-%d %H:%M:%S") if isinstance(v, datetime.datetime) else v.isoformat() if isinstance(v, datetime.date) else safe_text(str(v))
def _header_and_cols(rows: list, merges: list) -> tuple[int, list[dict]]:
    if not rows: return 0, []
    by_r, rnums, cols, hdr = {rn: {c["c"]: c for c in cs} for rn, cs in rows}, [rn for rn, _ in rows], sorted({c["c"] for _, cs in rows for c in cs}), 1
    multi = any(sum(1 for c in by_r[r].values() if c.get("v") not in (None, "")) > 1 for r in rnums[1:4])
    for i, rn in enumerate(rnums[:4]):
        rc = list(by_r[rn].values()); vals = [str(c["v"]).strip() for c in rc if c.get("v") not in (None, "")]
        hm, is_d = any(c["ism"] for c in rc), any(re.search(r"01[016789][-\s]?\d{3,4}|^\d[\d,.]*\s*원?$", v) for v in vals)
        if i == 0 and (hm or (len(vals) == 1 and multi and len(rnums) > 1)): hdr = 2 if len(rnums) > 1 else 1
        elif 0 < i < hdr and is_d: hdr = i; break
        elif i == hdr and hm and not is_d: hdr = i + 1
    hdr = min(hdr, len(rnums)); h_rows, mhdr, span = rnums[:hdr], {}, {}
    for r in h_rows:
        nev, fspan, hm = set(), False, False
        for cell in by_r[r].values():
            if (v := str(cell.get("v", "")).strip()[:120] if cell.get("v") not in (None, "") else ""):
                nev.add(v)
                for r1, c1, r2, c2, rng in merges:
                    if rng == cell.get("mr"):
                        hm, fspan = True, fspan or (len(cols) > 1 and c1 <= cols[0] and c2 >= cols[-1])
                        for hr in h_rows:
                            for hc in cols:
                                if r1 <= hr <= r2 and c1 <= hc <= c2: mhdr.setdefault((hr, hc), v)
        span[r] = len(h_rows) > 1 and len(nev) == 1 and (fspan or (r == h_rows[0] and not hm))
    act = [r for r in h_rows if not span.get(r)] or h_rows
    names = [" / ".join(dict.fromkeys(v for r in act if (v := (str(by_r[r][ci]["v"]).strip()[:120] if (ci in by_r[r] and by_r[r][ci].get("v") not in (None, "")) else mhdr.get((r, ci), ""))))) or f"col_{ci}" for ci in cols]
    cnt = Counter(names); return hdr, [{"c": ci, "name": f"{nm} ({ci}열)" if cnt[nm] > 1 else nm} for nm, ci in zip(names, cols)]
def _check_xlsx_zip(path: Path) -> tuple[str | None, bool]:
    has_vba, tot = False, 0
    try:
        with zipfile.ZipFile(path, "r") as z:
            if len(infos := z.infolist()) > 500: return "zip entry count exceeded", False
            for info in infos:
                if ".." in Path(info.filename).parts or info.filename.startswith("/") or info.file_size > MAX_XLSX_BYTES: return "unsafe zip entry", False
                has_vba = has_vba or ("vbaproject" in info.filename.lower()); is_xml, tail = info.filename.lower().endswith((".xml", ".rels")), b""
                with z.open(info, "r") as fp:
                    while (ch := fp.read(65536)):
                        if (tot := tot + len(ch)) > MAX_XLSX_BYTES: return "xlsx uncompressed size exceeded", False
                        if is_xml and (b"<!DOCTYPE" in (w := tail + ch) or b"<!ENTITY" in w): return "xml entity/doctype rejected", False
                        tail = ch[-64:]
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, EOFError): return "invalid zip", False
    return None, has_vba
def _decode_strict(raw: bytes) -> tuple[str | None, str, str | None]:
    for enc, codec in ((("utf-16", "utf-16"),) if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else (("utf-8", "utf-8-sig"), ("cp949", "cp949"))):
        try: t = raw.decode(codec)
        except UnicodeDecodeError: continue
        return (None, "binary", "nul byte in text") if "\x00" in t else (t, enc, None)
    return None, "unknown", "damaged or unsupported text encoding"
def _inspect_exif(path: Path, ext: str) -> tuple[str | None, str]:
    with path.open("rb") as f: data = f.read(131072)
    if ext not in (".jpg", ".jpeg") or not data.startswith(b"\xff\xd8"): return None, "unchecked"
    taken, place, pos = None, "absent", 2
    while pos + 4 <= len(data) and data[pos] == 0xFF and data[pos + 1] not in (0xD9, 0xDA):
        mk, (sl,) = data[pos + 1], struct.unpack(">H", data[pos + 2:pos + 4])
        if sl < 2: break
        if mk == 0xE1 and (seg := data[pos + 4:pos + 2 + sl]).startswith(b"Exif\x00\x00") and len(tf := seg[6:]) >= 8 and tf[:2] in (b"II", b"MM"):
            e = "<" if tf[:2] == b"II" else ">"; (ifd0,) = struct.unpack(e + "I", tf[4:8])
            for i in range(struct.unpack(e + "H", tf[ifd0:ifd0 + 2])[0] if ifd0 + 2 <= len(tf) else 0):
                if (eo := ifd0 + 2 + i * 12) + 12 > len(tf): break
                tag, typ, num, val = struct.unpack(e + "HHII", tf[eo:eo + 12])
                if tag == 0x8825: place = "present"
                elif tag in (0x0132, 0x9003) and typ == 2 and val + num <= len(tf): taken = safe_text(tf[val:val + num].rstrip(b"\x00").decode("ascii", "ignore"))
            break
        pos += 2 + sl
    return taken, place
def _stream_rows(fp, idx: int, name: str, row_iter, merges: list, st: dict):
    buf, emitted = [], False
    def flush_hdr():
        nonlocal emitted; hdr, cols = _header_and_cols(buf, merges); hset = {rn for rn, _ in buf[:hdr]}
        _emit(fp, {"t": "sheet", "idx": idx, "name": name, "hdr": hdr, "cols": cols})
        for rn, cs in buf:
            for c in cs: c["ish"] = rn in hset
            _emit(fp, {"t": "row", "idx": idx, "r": rn, "cells": cs}); st["last_row"] = rn
        buf.clear(); emitted = True
    for rn, cs in row_iter:
        kept = []
        for c in cs:
            if st["cells"] >= st["mc"] or st["chars"] + (clen := len(c.get("v") or "") + len(c.get("f") or "")) > st["mch"]: st["trunc"] = True; break
            st["cells"] += 1; st["chars"] += clen; kept.append(c)
        if kept: (buf.append((rn, kept)), flush_hdr() if len(buf) >= 4 else None) if not emitted else (_emit(fp, {"t": "row", "idx": idx, "r": rn, "cells": kept}), st.__setitem__("last_row", rn))
        if st["trunc"]: (flush_hdr() if not emitted else None); _emit(fp, {"t": "sheet_trunc", "idx": idx, "last_row": st["last_row"]}); return
    if not emitted: flush_hdr()
def _child_parse(path: Path, ext: str, stem: str, fp):
    st = {"cells": 0, "chars": 0, "mc": max(1, int(os.environ.get("STUDIO_MAX_CELLS", "100000"))), "mch": max(1000, int(os.environ.get("STUDIO_MAX_CHARS", "5000000"))), "trunc": False, "last_row": 0}
    mm, mt = max(1, int(os.environ.get("STUDIO_MAX_MESSAGES", "50000"))), max(1, int(os.environ.get("STUDIO_MAX_TEXT_CHARS", "100000")))
    done = lambda kind, rs, meta=None, **kw: _emit(fp, {"t": "done", "kind": kind, "read_status": rs, "meta": meta or {}, **kw})
    if ext == ".xlsx":
        err, has_vba = _check_xlsx_zip(path)
        if err: return done("spreadsheet", "kept, not read", {"reason": err})
        try: import openpyxl  # type: ignore
        except ImportError: return done("spreadsheet", "kept, not read", {"reason": "openpyxl not installed"})
        with path.open("rb") as f1, path.open("rb") as f2:
            wb_f, wb_v = openpyxl.load_workbook(f1, data_only=False, read_only=False), openpyxl.load_workbook(f2, data_only=True, read_only=True)
            try:
                unread = [f"chartsheet:{safe_text(c.title) or 'chart'}" for c in wb_f.chartsheets] + (["macro:vbaProject"] if (has_vba or getattr(wb_f, "vba_archive", None)) else [])
                for idx, ws in enumerate(wb_f.worksheets, 1):
                    title = safe_text(ws.title) or f"Sheet{idx}"
                    if st["trunc"]: unread.append(f"sheet:{title}(limit)"); continue
                    unread += [f"{lbl}:{title}({n})" for attr, lbl in (("_charts", "charts"), ("_images", "images"), ("_pivots", "pivots")) if (n := len(getattr(ws, attr, ())))]
                    merges = [(m.min_row, m.min_col, m.max_row, m.max_col, str(m)) for m in ws.merged_cells.ranges]
                    f_coords = {(c.row, c.column) for c in ws._cells.values() if (isinstance(c.value, str) and c.value.startswith("=")) or hasattr(c.value, "text") or type(c.value).__name__.endswith("Formula")}
                    cached = {(vc.row, vc.column): vc.value for vrow in (wb_v[ws.title].iter_rows() if (f_coords and ws.title in wb_v.sheetnames) else ()) for vc in vrow if vc.value is not None and (vc.row, vc.column) in f_coords}
                    by_r: dict[int, list[dict]] = {}
                    for cl in sorted(ws._cells.values(), key=lambda x: (x.row, x.column)):
                        mr = next((rng for r1, c1, r2, c2, rng in merges if r1 <= cl.row <= r2 and c1 <= cl.column <= c2), None)
                        if cl.value is None and mr is None: continue
                        if (cl.row, cl.column) in f_coords:
                            ft = cl.value.text if (hasattr(cl.value, "text") and isinstance(cl.value.text, str)) else str(cl.value)
                            fm, cv_v = safe_text(ft if ft.startswith("=") else "=" + ft), cached.get((cl.row, cl.column)); val, isf = (_fmt_val(cv_v) if cv_v is not None else fm), True
                        else: fm, val, isf = None, _fmt_val(cl.value), False
                        by_r.setdefault(cl.row, []).append({"r": cl.row, "c": cl.column, "ref": cl.coordinate, "v": val, "f": fm, "isf": isf, "ism": mr is not None, "mr": mr, "ish": False})
                    _stream_rows(fp, idx, title, sorted(by_r.items()), merges, st)
                done("spreadsheet", (f"read up to row {st['last_row']}" if st["last_row"] else "kept, not read") if st["trunc"] else ("read" if wb_f.worksheets else "kept, not read"), {"unread_parts": unread} if unread else {})
            finally: wb_f.close(); wb_v.close()
    elif ext == ".xls":
        try: import xlrd  # type: ignore
        except ImportError: return done("spreadsheet", "kept, not read", {"reason": "xlrd not installed"})
        for idx, sh in enumerate(xlrd.open_workbook(str(path)).sheets(), 1):
            if not st["trunc"]: _stream_rows(fp, idx, safe_text(sh.name) or f"Sheet{idx}", ((r + 1, [{"r": r + 1, "c": c + 1, "ref": f"{_col(c + 1)}{r + 1}", "v": v, "f": None, "isf": False, "ism": False, "mr": None, "ish": False} for c in range(sh.ncols) if (v := safe_text(str(sh.cell_value(r, c))))]) for r in range(sh.nrows)), [], st)
        done("spreadsheet", f"read up to row {st['last_row']}" if st["trunc"] else "read")
    elif ext == ".csv":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("spreadsheet", "kept, not read", {"reason": err})
        _stream_rows(fp, 1, safe_text(stem) or "csv", ((ri, [{"r": ri, "c": ci, "ref": f"{_col(ci)}{ri}", "v": v, "f": v if v.startswith("=") else None, "isf": v.startswith("="), "ism": False, "mr": None, "ish": False} for ci, v in enumerate(row, 1) if v != ""]) for ri, row in enumerate(csv.reader(io.StringIO(text, newline="")), 1)), [], st)
        done("spreadsheet", (f"read up to row {st['last_row']}" if st["last_row"] else "kept, not read") if st["trunc"] else "read", {"encoding": enc})
    elif ext == ".txt":
        text, enc, err = _decode_strict(path.read_bytes())
        if err or text is None: return done("other", "kept, not read", {"reason": err})
        lines = text.splitlines(); has_dash = any(_K_DASH.match(ln.strip()) for ln in lines); cd, cur, seq, chs, trunc = "", None, 0, 0, False
        for ln in lines:
            s = ln.strip(); dm = _K_DASH.match(s) or (None if has_dash else _K_PLAIN.match(s))
            if dm and "카카오톡" not in ln: cd = dm.group(1).strip()
            elif (m := _K_PC.match(ln)) or (m2 := _K_MOB.match(ln)):
                if cur: _emit(fp, {"t": "msg", **cur}); cur = None
                tm, snd, body = (f"{cd} {m.group(2)}".strip(), m.group(1).strip(), m.group(3)) if m else (m2.group(1).strip(), m2.group(2).strip(), m2.group(3))
                if seq >= mm or chs + (cl := len(tm) + len(snd) + len(body)) > st["mch"]: trunc = True; break
                seq += 1; chs += cl; cur = {"seq": seq, "tm": tm, "s": snd, "b": body}
            elif cur and s:
                if chs + len(ln) + 1 > st["mch"]: trunc = True; break
                chs += len(ln) + 1; cur["b"] += "\n" + ln
        if cur: _emit(fp, {"t": "msg", **cur})
        done("chat" if seq else "other", (f"read up to row {seq}" if seq else "kept, not read") if trunc else ("read" if seq else "kept, not read"), {"encoding": enc})
    elif ext in IMAGE_EXTS:
        taken, place = _inspect_exif(path, ext); txt, trunc = None, False
        if shutil.which("tesseract") and (lr := subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5)).returncode == 0 and any(x.strip() == "kor" for x in (lr.stdout + lr.stderr).splitlines()):
            if (r := subprocess.run(["tesseract", str(path), "stdout", "-l", "kor+eng"], capture_output=True, encoding="utf-8", errors="replace", timeout=20)).returncode == 0 and (raw_t := safe_text(r.stdout.strip())): txt, trunc = (raw_t[:mt], True) if len(raw_t) > mt else (raw_t, False)
        done("image", "read up to row 1" if trunc else ("read" if txt else "not read"), taken_at=taken, place_status=place, extracted_text=txt)
    elif ext == ".pdf":
        txt, trunc = None, False
        if shutil.which("pdftotext") and (r := subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, encoding="utf-8", errors="replace", timeout=15)).returncode == 0 and (raw_t := safe_text(r.stdout.strip())): txt, trunc = (raw_t[:mt], True) if len(raw_t) > mt else (raw_t, False)
        done("pdf", "read up to row 1" if trunc else ("read" if txt else "not read"), extracted_text=txt)
def read_file_isolated(blob: Path, rel: str):
    ext = Path(rel).suffix.lower()
    if ext in ARCHIVE_EXTS: return {"kind": "archive", "read_status": "kept, not read", "meta": {"reason": "archive not unpacked"}}, None, None
    if ext in MACRO_EXTS: return {"kind": "other", "read_status": "kept, not read", "meta": {"reason": "macro not run"}}, None, None
    if ext not in (".xlsx", ".xls", ".csv", ".txt", ".pdf") and ext not in IMAGE_EXTS: return {"kind": "other", "read_status": "kept, not read", "meta": {}}, None, None
    tf = tempfile.NamedTemporaryFile(prefix="studio_nd_", suffix=".jsonl", delete=False); tf.close()
    mem, tmo = int(os.environ.get("STUDIO_CHILD_MEM_BYTES", str(600 * 1024 * 1024))), float(os.environ.get("STUDIO_CHILD_TIMEOUT", "60"))
    sys.stdout.flush(); sys.stderr.flush()
    if (pid := os.fork()) == 0:
        code = 0
        try:
            os.setpgrp(); signal.signal(signal.SIGTERM, signal.SIG_DFL); os.environ["OMP_THREAD_LIMIT"] = "1"
            if hasattr(resource, "RLIMIT_AS"): resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
            with open(tf.name, "w", encoding="utf-8") as fp:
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
            if time.monotonic() >= deadline:
                try: os.killpg(pid, signal.SIGKILL)
                except ProcessLookupError: pass
                os.waitpid(pid, 0); return None, tf.name, f"time limit ({tmo}s)"
            time.sleep(0.002)
    except BaseException:
        try: os.killpg(pid, signal.SIGKILL); os.waitpid(pid, 0)
        except OSError: pass
        raise
