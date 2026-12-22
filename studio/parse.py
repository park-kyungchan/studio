import csv, datetime, hashlib, io, os, re, shutil, stat, struct, subprocess, xml.etree.ElementTree as ET, zipfile, zlib
from pathlib import Path

ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
MACRO_EXTS = {".xlsm", ".docm", ".pptm", ".xlsb"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
MAX_XLSX_BYTES, MAX_ROW, MAX_COL, MAX_MERGES, MAX_BIG_MERGES = 50 * 1024 * 1024, 1_048_576, 16_384, 10_000, 200
_OCR_OK = None
_COL_RE = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)$")
_K_DATE_DASH = re.compile(r"^-{3,}\s*(\d{4}년\s*\d{1,2}월\s*\d{1,2}일(?:\s+[월화수목금토일]요일)?)\s*-{3,}$")
_K_DATE_PLAIN = re.compile(r"^(\d{4}년\s*\d{1,2}월\s*\d{1,2}일\s+[월화수목금토일]요일)$")
_K_PC = re.compile(r"^\[([^\]]+)\]\s*\[((?:오전|오후|AM|PM)\s*\d{1,2}:\d{2})\]\s*(.*)$")
_K_MOB = re.compile(r"^(\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.\s*(?:오전|오후|AM|PM)\s*\d{1,2}:\d{2}),\s*([^:]+?)\s*:\s*(.*)$")

def _max_cells() -> int: return max(1, int(os.environ.get("STUDIO_MAX_CELLS", "100000")))
def _max_msgs() -> int: return max(1, int(os.environ.get("STUDIO_MAX_MESSAGES", "50000")))
def _max_text() -> int: return max(1, int(os.environ.get("STUDIO_MAX_TEXT_CHARS", "100000")))
def _clean(s: str | None) -> str | None: return None if s is None else s.replace("\x00", "")

def has_korean_tesseract() -> bool:
    global _OCR_OK
    if _OCR_OK is None:
        try:
            r = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5) if shutil.which("tesseract") else None
            _OCR_OK = bool(r and r.returncode == 0 and any(x.strip() == "kor" for x in (r.stdout + r.stderr).splitlines()))
        except (subprocess.TimeoutExpired, OSError):
            _OCR_OK = False
    return _OCR_OK

def _col_idx(s: str) -> int:
    n = 0
    for ch in s: n = n * 26 + (ord(ch) - 64)
    return n

def _col_ref(r: int, c: int) -> str:
    s = ""
    while c: c, rem = divmod(c - 1, 26); s = chr(65 + rem) + s
    return f"{s}{r}"

def _parse_range(rng: str) -> tuple[int, int, int, int] | None:
    p = rng.split(":")
    if len(p) > 2: return None
    a, b = _COL_RE.match(p[0]), _COL_RE.match(p[-1])
    if not (a and b): return None
    r1, c1, r2, c2 = int(a.group(2)), _col_idx(a.group(1)), int(b.group(2)), _col_idx(b.group(1))
    r1, r2 = min(r1, r2), max(r1, r2); c1, c2 = min(c1, c2), max(c1, c2)
    if r1 < 1 or c1 < 1 or r2 > MAX_ROW or c2 > MAX_COL: return None
    return r1, c1, r2, c2

def _parse_merges(ranges: list[str]) -> tuple[dict[tuple[int, int], str], list[tuple[int, int, int, int, str]], str | None]:
    if len(ranges) > MAX_MERGES: return {}, [], "excessive merge ranges"
    small: dict[tuple[int, int], str] = {}
    big: list[tuple[int, int, int, int, str]] = []
    exp_tot, lim = 0, _max_cells()
    for rng in ranges:
        box = _parse_range(rng)
        if not box: continue
        r1, c1, r2, c2 = box
        area = (r2 - r1 + 1) * (c2 - c1 + 1)
        if area <= 500 and exp_tot + area <= lim:
            for r in range(r1, r2 + 1):
                for c in range(c1, c2 + 1): small[(r, c)] = rng
            exp_tot += area
        else:
            big.append((r1, c1, r2, c2, rng))
            if len(big) > MAX_BIG_MERGES: return {}, [], "excessive large merge ranges"
    return small, big, None

def _find_merge(small: dict[tuple[int, int], str], big: list[tuple[int, int, int, int, str]], r: int, c: int) -> str | None:
    if (m := small.get((r, c))) is not None: return m
    for r1, c1, r2, c2, rng in big:
        if r1 <= r <= r2 and c1 <= c <= c2: return rng
    return None

def _finish_sheet(idx: int, name: str, cells: list[dict], truncated: bool = False) -> dict:
    by_r: dict[int, list[dict]] = {}
    for c in cells: by_r.setdefault(c["r"], []).append(c)
    rows, hdr = sorted(by_r), 1 if by_r else 0
    for i, rn in enumerate(rows[:4]):
        rc = by_r[rn]; vals = [str(c["v"]).strip() for c in rc if c.get("v") not in (None, "")]
        has_m = any(c["ism"] for c in rc)
        is_data = any(re.search(r"01[016789][-\s]?\d{3,4}|^\d[\d,.]*\s*원?$", v) for v in vals)
        if i == 0 and (has_m or (len(vals) == 1 and len(rows) > 1)): hdr = 2 if len(rows) > 1 else 1
        elif 0 < i < hdr and is_data: hdr = i; break
        elif i == hdr and has_m and not is_data: hdr = i + 1
    hdr = min(hdr, len(rows)); hset = set(rows[:hdr])
    for c in cells: c["ish"] = c["r"] in hset
    return {"idx": idx, "name": name, "hdr": hdr, "cells": cells, "truncated": truncated}

_MERGE_TAG_RE = re.compile(rb'<mergeCell\b[^>]*\bref="([^"]+)"')

def _check_xlsx_safe(path: Path) -> tuple[str | None, bool]:
    has_huge_merge = False
    try:
        with zipfile.ZipFile(path, "r") as z:
            infos = z.infolist()
            if len(infos) > 500: return "zip entry count exceeded", False
            tot, merge_area = 0, 0
            for info in infos:
                if ".." in Path(info.filename).parts or info.filename.startswith("/"): return "zip path traversal", False
                if info.file_size > MAX_XLSX_BYTES: return "xlsx uncompressed size exceeded", False
                is_xml = info.filename.lower().endswith((".xml", ".rels"))
                tail = b""
                with z.open(info, "r") as fp:
                    while True:
                        chunk = fp.read(65536)
                        if not chunk: break
                        tot += len(chunk)
                        if tot > MAX_XLSX_BYTES: return "xlsx uncompressed size exceeded", False
                        if is_xml:
                            window = tail + chunk
                            if b"<!DOCTYPE" in window or b"<!ENTITY" in window:
                                return "xml entity/doctype rejected", False
                            for m in _MERGE_TAG_RE.finditer(window):
                                if m.start() < len(tail) and m.end() <= len(tail): continue
                                box = _parse_range(m.group(1).decode("ascii", "ignore"))
                                if box:
                                    merge_area += (box[2] - box[0] + 1) * (box[3] - box[1] + 1)
                                    if merge_area > 10_000: has_huge_merge = True
                            tail = chunk[-64:]
    except (zipfile.BadZipFile, zlib.error, RuntimeError, OSError, EOFError):
        return "invalid zip", False
    return None, has_huge_merge

def _decode_text(raw: bytes) -> tuple[str | None, str, str | None]:
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try: text = raw.decode("utf-16")
        except UnicodeDecodeError: return None, "utf-16", "damaged utf-16 encoding"
        return (None, "binary", "nul byte in text") if "\x00" in text else (text, "utf-16", None)
    for enc, codec in (("utf-8", "utf-8-sig"), ("cp949", "cp949")):
        try: text = raw.decode(codec)
        except UnicodeDecodeError: continue
        return (None, "binary", "nul byte in text") if "\x00" in text else (text, enc, None)
    return None, "unknown", "damaged or unsupported text encoding"

def parse_xlsx(path: Path) -> tuple[list[dict], str | None]:
    err, has_huge_merge = _check_xlsx_safe(path)
    if err: return [], err
    max_cells = _max_cells()
    try:
        import openpyxl  # type: ignore
    except ImportError:
        openpyxl = None
    if openpyxl is not None and not has_huge_merge:
        try:
            wb, out = openpyxl.load_workbook(path, data_only=False, read_only=False), []
            try:
                for idx, ws in enumerate(wb.worksheets, 1):
                    small, big, merr = _parse_merges([str(r) for r in ws.merged_cells.ranges])
                    if merr: return [], merr
                    cells, truncated = [], False
                    for cl in sorted(ws._cells.values(), key=lambda x: (x.row, x.column)):
                        if not (1 <= cl.row <= MAX_ROW and 1 <= cl.column <= MAX_COL): continue
                        mr = _find_merge(small, big, cl.row, cl.column)
                        if cl.value is None and mr is None: continue
                        if len(cells) >= max_cells: truncated = True; break
                        raw = _clean(None if cl.value is None else str(cl.value))
                        isf = isinstance(cl.value, str) and cl.value.startswith("=")
                        cells.append({"r": cl.row, "c": cl.column, "ref": cl.coordinate, "v": raw, "f": raw if isf else None, "isf": isf, "ism": mr is not None, "mr": mr, "ish": False})
                    out.append(_finish_sheet(idx, _clean(ws.title) or f"Sheet{idx}", cells, truncated))
            finally:
                wb.close()
            return out, None
        except Exception as exc:
            return [], _clean(f"xlsx parse error: {type(exc).__name__}")
    ns, rns, out = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}", "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}", []
    try:
        with zipfile.ZipFile(path, "r") as z:
            names = set(z.namelist())
            if "xl/workbook.xml" not in names: return [], "missing xl/workbook.xml"
            shd = ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{ns}si")] if "xl/sharedStrings.xml" in names else []
            rm = {r.attrib.get("Id", ""): r.attrib.get("Target", "").lstrip("/") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))} if "xl/_rels/workbook.xml.rels" in names else {}
            for idx, sh in enumerate(ET.fromstring(z.read("xl/workbook.xml")).findall(f".//{ns}sheet"), 1):
                tgt = rm.get(sh.attrib.get(f"{rns}id", ""), f"worksheets/sheet{idx}.xml"); tgt = tgt if tgt.startswith("xl/") else "xl/" + tgt
                if tgt not in names: continue
                sr = ET.fromstring(z.read(tgt))
                small, big, merr = _parse_merges([m.attrib["ref"] for m in sr.findall(f".//{ns}mergeCell") if "ref" in m.attrib])
                if merr: return [], merr
                cells, truncated = [], False
                for ce in sr.findall(f".//{ns}sheetData/{ns}row/{ns}c"):
                    if not (mc := _COL_RE.match(ce.attrib.get("r", ""))): continue
                    cn, rn = _col_idx(mc.group(1)), int(mc.group(2))
                    if not (1 <= rn <= MAX_ROW and 1 <= cn <= MAX_COL): continue
                    fe, ve, ise, ta = ce.find(f"{ns}f"), ce.find(f"{ns}v"), ce.find(f"{ns}is"), ce.attrib.get("t", "")
                    fm = _clean(("=" + (fe.text or "")) if fe is not None else None)
                    val = fm if fm is not None else _clean(shd[int(ve.text)] if ta == "s" and ve is not None and ve.text and ve.text.isdigit() and int(ve.text) < len(shd) else ("".join(t.text or "" for t in ise.iter(f"{ns}t")) if ta == "inlineStr" and ise is not None else (ve.text if ve is not None else None)))
                    mr = _find_merge(small, big, rn, cn)
                    if val is None and mr is None: continue
                    if len(cells) >= max_cells: truncated = True; break
                    cells.append({"r": rn, "c": cn, "ref": ce.attrib["r"], "v": val, "f": fm, "isf": fm is not None, "ism": mr is not None, "mr": mr, "ish": False})
                out.append(_finish_sheet(idx, _clean(sh.attrib.get("name", f"Sheet{idx}")) or f"Sheet{idx}", cells, truncated))
        return out, None
    except Exception as exc:
        return [], _clean(f"xlsx parse error: {type(exc).__name__}")

def parse_csv(path: Path) -> tuple[list[dict], str, str | None]:
    text, enc, derr = _decode_text(path.read_bytes())
    if derr or text is None: return [], enc, derr or "decode failed"
    max_cells, cells, truncated = _max_cells(), [], False
    try:
        for ri, row in enumerate(csv.reader(io.StringIO(text, newline="")), 1):
            for ci, v in enumerate(row, 1):
                if v == "": continue
                if len(cells) >= max_cells: truncated = True; break
                cells.append({"r": ri, "c": ci, "ref": _col_ref(ri, ci), "v": v, "f": v if v.startswith("=") else None, "isf": v.startswith("="), "ism": False, "mr": None, "ish": False})
            if truncated: break
    except csv.Error as exc:
        return [], enc, _clean(f"csv error: {exc}")
    return [_finish_sheet(1, path.stem, cells, truncated)], enc, None

def parse_kakao(path: Path) -> tuple[list[dict], bool, str, str | None]:
    text, enc, derr = _decode_text(path.read_bytes())
    if derr or text is None: return [], False, enc, derr or "decode failed"
    lines = text.splitlines()
    has_dashed = any(_K_DATE_DASH.match(ln.strip()) for ln in lines)
    msgs, cd, max_msgs, truncated = [], "", _max_msgs(), False
    for ln in lines:
        s = ln.strip()
        dm = _K_DATE_DASH.match(s) or (None if has_dashed else _K_DATE_PLAIN.match(s))
        if dm and "카카오톡" not in ln: cd = dm.group(1).strip()
        elif (m1 := _K_PC.match(ln)):
            if len(msgs) >= max_msgs: truncated = True; break
            msgs.append({"seq": len(msgs) + 1, "t": f"{cd} {m1.group(2)}".strip(), "s": m1.group(1).strip(), "b": m1.group(3)})
        elif (m2 := _K_MOB.match(ln)):
            if len(msgs) >= max_msgs: truncated = True; break
            msgs.append({"seq": len(msgs) + 1, "t": m2.group(1).strip(), "s": m2.group(2).strip(), "b": m2.group(3)})
        elif msgs and s:
            msgs[-1]["b"] += "\n" + ln
    return msgs, truncated, enc, None

def inspect_image_exif(data: bytes, ext: str = ".jpg") -> tuple[str | None, str]:
    if ext not in (".jpg", ".jpeg") or not data.startswith(b"\xff\xd8"):
        return None, "unchecked"
    taken, place, pos = None, "absent", 2
    while pos + 4 <= len(data) and data[pos] == 0xFF and data[pos + 1] not in (0xD9, 0xDA):
        mk, (sl,) = data[pos + 1], struct.unpack(">H", data[pos + 2:pos + 4])
        if sl < 2: break
        seg = data[pos + 4:pos + 2 + sl]
        if mk == 0xE1 and seg.startswith(b"Exif\x00\x00"):
            tf = seg[6:]
            if len(tf) >= 8 and tf[:2] in (b"II", b"MM"):
                e = "<" if tf[:2] == b"II" else ">"; (ifd0,) = struct.unpack(e + "I", tf[4:8])
                if ifd0 + 2 <= len(tf):
                    for i in range(struct.unpack(e + "H", tf[ifd0:ifd0 + 2])[0]):
                        eo = ifd0 + 2 + i * 12
                        if eo + 12 > len(tf): break
                        tag, typ, num, val = struct.unpack(e + "HHII", tf[eo:eo + 12])
                        if tag == 0x8825: place = "present"
                        elif tag in (0x0132, 0x9003) and typ == 2 and val + num <= len(tf):
                            taken = _clean(tf[val:val + num].rstrip(b"\x00").decode("ascii", "ignore"))
            break
        pos += 2 + sl
    return taken, place

def walk_safe_folder(root: Path) -> tuple[list[tuple[str, Path, os.stat_result]], list[dict]]:
    if not root.exists(): raise FileNotFoundError(f"folder not found: {root}")
    if not root.is_dir(): raise NotADirectoryError(f"not a directory: {root}")
    max_f = int(os.environ.get("STUDIO_MAX_FILES", "1000"))
    max_b = int(os.environ.get("STUDIO_MAX_FILE_BYTES", str(20 * 1024 * 1024)))
    max_tot = int(os.environ.get("STUDIO_MAX_TOTAL_BYTES", str(100 * 1024 * 1024)))
    rr, items, notes, tot = root.resolve(), [], [], 0
    os.listdir(rr)
    def on_err(exc: OSError):
        ep = Path(exc.filename) if exc.filename else rr
        try: rel_e = ep.resolve().relative_to(rr).as_posix()
        except Exception: rel_e = str(ep)
        if ep == rr or rel_e == ".": raise exc
        notes.append({"kind": "not_read", "is_guess": False, "summary": f"폴더 읽기 실패 건너뜀: {rel_e}", "detail": {"file": rel_e, "error": exc.strerror or str(exc)}})
    for cur, dirs, files in os.walk(rr, followlinks=False, onerror=on_err):
        cur_p = Path(cur)
        kept_dirs = []
        for d in sorted(dirs):
            full_d = cur_p / d
            if os.path.islink(full_d):
                rel_d = full_d.relative_to(rr).as_posix()
                notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"심볼릭 링크 폴더 건너뜀: {rel_d}", "detail": {"file": rel_d, "reason": "symlink_dir"}})
            else:
                kept_dirs.append(d)
        dirs[:] = kept_dirs
        for fn in sorted(files):
            full = cur_p / fn
            rel_raw = full.relative_to(rr).as_posix()
            if os.path.islink(full):
                notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"심볼릭 링크 건너뜀: {rel_raw}", "detail": {"file": rel_raw, "reason": "symlink"}}); continue
            try: res = full.resolve(); rel = res.relative_to(rr).as_posix()
            except ValueError:
                notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"폴더 밖 경로 거부: {rel_raw}", "detail": {"file": rel_raw, "reason": "outside_root"}}); continue
            try: st = os.lstat(full)
            except OSError as exc:
                notes.append({"kind": "not_read", "is_guess": False, "summary": f"파일 정보 읽기 실패 건너뜀: {rel}", "detail": {"file": rel, "error": exc.strerror or str(exc)}}); continue
            if not stat.S_ISREG(st.st_mode):
                notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"일반 파일 아님 건너뜀: {rel}", "detail": {"file": rel, "reason": "non_regular"}}); continue
            if st.st_size > max_b:
                notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"크기 제한({max_b}B) 초과로 보관·읽기 제외: {rel}", "detail": {"file": rel, "size": st.st_size, "limit": max_b}}); continue
            if len(items) >= max_f or tot + st.st_size > max_tot: raise ValueError("folder exceeds intake file count or total size limit")
            tot += st.st_size; items.append((rel, res, st))
    return items, notes

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for ch in iter(lambda: f.read(65536), b""): h.update(ch)
    return h.hexdigest()

def _sheet_result(base: dict, sheets: list[dict], extra_meta: dict | None = None) -> dict:
    meta = dict(extra_meta or {})
    trunc = [{"sheet": s["name"], "kept_cells": len(s["cells"]), "limit": _max_cells()} for s in sheets if s.get("truncated")]
    if trunc: meta["truncated"] = trunc
    return {**base, "kind": "spreadsheet", "read_status": "partially read" if trunc else "read", "sheets": sheets, "meta": meta}

def parse_any_file(rel: str, path: Path, st: os.stat_result) -> dict:
    ext, mtime = path.suffix.lower(), datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.timezone.utc).isoformat()
    base = {"rel_path": rel, "sha256": sha256_file(path), "size": st.st_size, "mtime": mtime, "taken_at": None, "place_status": "absent", "extracted_text": None, "meta": {}, "sheets": [], "messages": []}
    kind_guess = "archive" if ext in ARCHIVE_EXTS else "spreadsheet" if ext in (".xlsx", ".xls", ".csv") else "image" if ext in IMAGE_EXTS else "pdf" if ext == ".pdf" else "other"
    try:
        if ext in ARCHIVE_EXTS: return {**base, "kind": "archive", "read_status": "kept, not read", "meta": {"reason": "archive not unpacked"}}
        if ext in MACRO_EXTS: return {**base, "kind": "other", "read_status": "kept, not read", "meta": {"reason": "macro not run"}}
        if ext == ".xlsx":
            sheets, err = parse_xlsx(path)
            return {**base, "kind": "spreadsheet", "read_status": "kept, not read", "meta": {"safety_reject": err}} if err else _sheet_result(base, sheets)
        if ext == ".xls":
            try: import xlrd  # type: ignore
            except ImportError: return {**base, "kind": "spreadsheet", "read_status": "kept, not read", "meta": {"reason": "xls reader not installed"}}
            wb, max_cells, sheets = xlrd.open_workbook(str(path)), _max_cells(), []
            for i, s in enumerate(wb.sheets(), 1):
                cells, truncated = [], False
                for r in range(s.nrows):
                    for c in range(s.ncols):
                        v = _clean(str(s.cell_value(r, c))) or ""
                        if v == "": continue
                        if len(cells) >= max_cells: truncated = True; break
                        cells.append({"r": r + 1, "c": c + 1, "ref": _col_ref(r + 1, c + 1), "v": v, "f": None, "isf": False, "ism": False, "mr": None, "ish": False})
                    if truncated: break
                sheets.append(_finish_sheet(i, _clean(s.name) or f"Sheet{i}", cells, truncated))
            return _sheet_result(base, sheets)
        if ext == ".csv":
            sheets, enc, err = parse_csv(path)
            return {**base, "kind": "spreadsheet", "read_status": "kept, not read", "meta": {"reason": err}} if err else _sheet_result(base, sheets, {"encoding": enc})
        if ext == ".txt":
            msgs, truncated, enc, err = parse_kakao(path)
            if err: return {**base, "kind": "other", "read_status": "kept, not read", "meta": {"reason": err}}
            if msgs:
                meta: dict = {"encoding": enc}
                if truncated: meta["truncated"] = {"messages_kept": len(msgs), "limit": _max_msgs()}
                return {**base, "kind": "chat", "read_status": "partially read" if truncated else "read", "messages": msgs, "meta": meta}
            return {**base, "kind": "other", "read_status": "kept, not read"}
        if ext in IMAGE_EXTS:
            taken, place = inspect_image_exif(path.read_bytes(), ext)
            txt, meta, truncated = None, {}, False
            if has_korean_tesseract():
                try:
                    r = subprocess.run(["tesseract", str(path), "stdout", "-l", "kor+eng"], capture_output=True, text=True, timeout=15)
                    raw_t = _clean(r.stdout.strip()) if r.returncode == 0 else None
                    if raw_t:
                        lim = _max_text()
                        if len(raw_t) > lim: txt, truncated = raw_t[:lim], True; meta["truncated"] = {"text_chars_kept": lim, "limit": lim}
                        else: txt = raw_t
                except (subprocess.TimeoutExpired, OSError) as exc:
                    meta["reason"] = f"ocr failed: {type(exc).__name__}"
            status = "partially read" if truncated else ("read" if txt else "not read")
            return {**base, "kind": "image", "read_status": status, "taken_at": taken, "place_status": place, "extracted_text": txt, "meta": meta}
        if ext == ".pdf":
            txt, meta, truncated = None, {}, False
            if shutil.which("pdftotext"):
                try:
                    r = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True, timeout=10)
                    raw_t = _clean(r.stdout.strip()) if r.returncode == 0 else None
                    if raw_t:
                        lim = _max_text()
                        if len(raw_t) > lim: txt, truncated = raw_t[:lim], True; meta["truncated"] = {"text_chars_kept": lim, "limit": lim}
                        else: txt = raw_t
                except (subprocess.TimeoutExpired, OSError) as exc:
                    meta["reason"] = f"pdf extract failed: {type(exc).__name__}"
            status = "partially read" if truncated else ("read" if txt else "not read")
            return {**base, "kind": "pdf", "read_status": status, "extracted_text": txt, "meta": meta}
        return {**base, "kind": "other", "read_status": "kept, not read"}
    except Exception as exc:
        return {**base, "kind": kind_guess, "read_status": "kept, not read", "meta": {"parse_error": _clean(f"{type(exc).__name__}: {exc}")}}
