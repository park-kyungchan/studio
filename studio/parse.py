import csv, datetime, hashlib, io, os, re, shutil, stat, struct, subprocess, xml.etree.ElementTree as ET, zipfile
from pathlib import Path

ARCHIVE_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
MACRO_EXTS, IMAGE_EXTS = {".xlsm", ".docm", ".pptm", ".xlsb"}, {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic"}
MAX_XLSX_BYTES, MAX_CELLS, _OCR_OK = 50 * 1024 * 1024, 100_000, None
_COL_RE = re.compile(r"^([A-Z]+)([0-9]+)$")
_K_DATE = re.compile(r"(?:-+\s*)?(\d{4}년\s*\d{1,2}월\s*\d{1,2}일[^\r\n-]*)")
_K_PC = re.compile(r"^\[([^\]]+)\]\s*\[((?:오전|오후|AM|PM)\s*\d{1,2}:\d{2})\]\s*(.*)$")
_K_MOB = re.compile(r"^(\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.\s*(?:오전|오후|AM|PM)\s*\d{1,2}:\d{2}),\s*([^:]+?)\s*:\s*(.*)$")

def has_korean_tesseract() -> bool:
    global _OCR_OK
    if _OCR_OK is None:
        r = subprocess.run(["tesseract", "--list-langs"], capture_output=True, text=True, timeout=5) if shutil.which("tesseract") else None
        _OCR_OK = bool(r and r.returncode == 0 and any(x.strip() == "kor" for x in (r.stdout + r.stderr).splitlines()))
    return _OCR_OK

def _col_idx(s: str) -> int:
    n = 0
    for ch in s: n = n * 26 + (ord(ch) - 64)
    return n

def _col_ref(r: int, c: int) -> str:
    s = ""
    while c: c, rem = divmod(c - 1, 26); s = chr(65 + rem) + s
    return f"{s}{r}"

def _expand_merges(ranges: list[str]) -> dict[tuple[int, int], str]:
    m = {}
    for rng in ranges:
        p = rng.split(":"); a, b = _COL_RE.match(p[0]), _COL_RE.match(p[-1])
        if a and b:
            for r in range(int(a.group(2)), int(b.group(2)) + 1):
                for c in range(_col_idx(a.group(1)), _col_idx(b.group(1)) + 1): m[(r, c)] = rng
    return m

def _finish_sheet(idx: int, name: str, cells: list[dict], merges: dict[tuple[int, int], str]) -> dict:
    by_r: dict[int, list[dict]] = {}
    for c in cells: by_r.setdefault(c["r"], []).append(c)
    rows, hdr = sorted(by_r), 1 if by_r else 0
    for i, rn in enumerate(rows[:4]):
        rc = by_r[rn]; vals = [str(c["v"]).strip() for c in rc if c.get("v") not in (None, "")]
        has_m = any((rn, c["c"]) in merges for c in rc)
        is_data = any(re.search(r"01[016789][-\s]?\d{3,4}|^\d[\d,.]*\s*원?$", v) for v in vals)
        if i == 0 and (has_m or (len(vals) == 1 and len(rows) > 1)): hdr = 2 if len(rows) > 1 else 1
        elif 0 < i < hdr and is_data: hdr = i; break
        elif i == hdr and has_m and not is_data: hdr = i + 1
    hdr = min(hdr, len(rows)); hset = set(rows[:hdr])
    for c in cells: c["ish"] = c["r"] in hset
    return {"idx": idx, "name": name, "hdr": hdr, "cells": cells}

def _check_xlsx_safe(path: Path) -> str | None:
    try:
        with zipfile.ZipFile(path, "r") as z:
            infos = z.infolist()
            if len(infos) > 500: return "zip entry count exceeded"
            tot = 0
            for info in infos:
                if ".." in Path(info.filename).parts or info.filename.startswith("/"): return "zip path traversal"
                tot += info.file_size
                if tot > MAX_XLSX_BYTES: return "xlsx uncompressed size exceeded"
                if info.filename.lower().endswith((".xml", ".rels")) and any(k in z.read(info)[:4096] for k in (b"<!DOCTYPE", b"<!ENTITY")):
                    return "xml entity/doctype rejected"
    except zipfile.BadZipFile: return "invalid zip"
    return None

def parse_xlsx(path: Path) -> tuple[list[dict], str | None]:
    if (err := _check_xlsx_safe(path)): return [], err
    try:
        import openpyxl  # type: ignore
        wb, out = openpyxl.load_workbook(path, data_only=False, read_only=False), []
        for idx, ws in enumerate(wb.worksheets, 1):
            mm, cells = _expand_merges([str(r) for r in ws.merged_cells.ranges]), []
            for row in ws.iter_rows(values_only=False):
                for cl in row:
                    if cl.value is None and (cl.row, cl.column) not in mm: continue
                    raw = None if cl.value is None else str(cl.value); isf = isinstance(cl.value, str) and cl.value.startswith("="); mr = mm.get((cl.row, cl.column))
                    cells.append({"r": cl.row, "c": cl.column, "ref": cl.coordinate, "v": raw, "f": raw if isf else None, "isf": isf, "ism": mr is not None, "mr": mr, "ish": False})
                    if len(cells) >= MAX_CELLS: break
            out.append(_finish_sheet(idx, ws.title, cells, mm))
        wb.close(); return out, None
    except ImportError: pass
    ns, rns, out = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}", "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}", []
    with zipfile.ZipFile(path, "r") as z:
        shd = ["".join(t.text or "" for t in si.iter(f"{ns}t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall(f"{ns}si")] if "xl/sharedStrings.xml" in z.namelist() else []
        rm = {r.attrib.get("Id", ""): r.attrib.get("Target", "").lstrip("/") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))} if "xl/_rels/workbook.xml.rels" in z.namelist() else {}
        for idx, sh in enumerate(ET.fromstring(z.read("xl/workbook.xml")).findall(f".//{ns}sheet"), 1):
            tgt = rm.get(sh.attrib.get(f"{rns}id", ""), f"worksheets/sheet{idx}.xml"); tgt = tgt if tgt.startswith("xl/") else "xl/" + tgt
            if tgt not in z.namelist(): continue
            sr = ET.fromstring(z.read(tgt)); mm = _expand_merges([m.attrib["ref"] for m in sr.findall(f".//{ns}mergeCell") if "ref" in m.attrib]); cells = []
            for ce in sr.findall(f".//{ns}sheetData/{ns}row/{ns}c"):
                if not (mc := _COL_RE.match(ce.attrib.get("r", ""))): continue
                cn, rn, fe, ve, ise, ta = _col_idx(mc.group(1)), int(mc.group(2)), ce.find(f"{ns}f"), ce.find(f"{ns}v"), ce.find(f"{ns}is"), ce.attrib.get("t", "")
                fm = ("=" + (fe.text or "")) if fe is not None else None
                val = fm if fm is not None else (shd[int(ve.text)] if ta == "s" and ve is not None and ve.text and ve.text.isdigit() and int(ve.text) < len(shd) else ("".join(t.text or "" for t in ise.iter(f"{ns}t")) if ta == "inlineStr" and ise is not None else (ve.text if ve is not None else None)))
                mr = mm.get((rn, cn))
                cells.append({"r": rn, "c": cn, "ref": ce.attrib["r"], "v": val, "f": fm, "isf": fm is not None, "ism": mr is not None, "mr": mr, "ish": False})
                if len(cells) >= MAX_CELLS: break
            out.append(_finish_sheet(idx, sh.attrib.get("name", f"Sheet{idx}"), cells, mm))
    return out, None

def parse_csv(path: Path) -> tuple[list[dict], str]:
    raw, enc = path.read_bytes(), "utf-8"
    try: text = raw.decode("utf-8-sig")
    except UnicodeDecodeError: enc, text = "cp949", raw.decode("cp949", errors="replace")
    cells = [{"r": ri, "c": ci, "ref": _col_ref(ri, ci), "v": v, "f": v if v.startswith("=") else None, "isf": v.startswith("="), "ism": False, "mr": None, "ish": False}
             for ri, row in enumerate(csv.reader(io.StringIO(text)), 1) for ci, v in enumerate(row, 1) if v != ""][:MAX_CELLS]
    return [_finish_sheet(1, path.stem, cells, {})], enc

def parse_kakao(path: Path) -> list[dict]:
    raw = path.read_bytes()
    try: text = raw.decode("utf-8-sig")
    except UnicodeDecodeError: text = raw.decode("cp949", errors="replace")
    msgs, cd = [], ""
    for ln in text.splitlines():
        if (dm := _K_DATE.match(ln.strip())) and "카카오톡" not in ln: cd = dm.group(1).strip()
        elif (m1 := _K_PC.match(ln)): msgs.append({"seq": len(msgs) + 1, "t": f"{cd} {m1.group(2)}".strip(), "s": m1.group(1).strip(), "b": m1.group(3)})
        elif (m2 := _K_MOB.match(ln)): msgs.append({"seq": len(msgs) + 1, "t": m2.group(1).strip(), "s": m2.group(2).strip(), "b": m2.group(3)})
        elif msgs and ln.strip() and not ln.startswith("저장한 날짜"): msgs[-1]["b"] += "\n" + ln
    return msgs[:50000]

def inspect_image_exif(data: bytes) -> tuple[str | None, str]:
    taken, place, pos = None, "absent", 2
    if not data.startswith(b"\xff\xd8"): return taken, place
    while pos + 4 <= len(data) and data[pos] == 0xFF and data[pos + 1] not in (0xD9, 0xDA):
        mk, (sl,) = data[pos + 1], struct.unpack(">H", data[pos + 2:pos + 4]); seg = data[pos + 4:pos + 2 + sl]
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
                        elif tag in (0x0132, 0x9003) and typ == 2 and val + num <= len(tf): taken = tf[val:val + num].rstrip(b"\x00").decode("ascii", "ignore")
            break
        pos += 2 + sl
    return taken, place

def walk_safe_folder(root: Path) -> tuple[list[tuple[str, Path, os.stat_result]], list[dict]]:
    max_f, max_b, max_tot = int(os.environ.get("STUDIO_MAX_FILES", "1000")), int(os.environ.get("STUDIO_MAX_FILE_BYTES", str(20 * 1024 * 1024))), int(os.environ.get("STUDIO_MAX_TOTAL_BYTES", str(100 * 1024 * 1024)))
    rr, items, notes, tot = root.resolve(), [], [], 0
    for cur, dirs, files in os.walk(rr, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(cur, d)))
        for fn in sorted(files):
            full = Path(cur) / fn
            if os.path.islink(full): notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"심볼릭 링크 건너뜀: {fn}", "detail": {"file": fn}}); continue
            try: res = full.resolve(); rel = res.relative_to(rr).as_posix()
            except ValueError: notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"폴더 밖 경로 거부: {fn}", "detail": {"file": fn}}); continue
            st = os.lstat(full)
            if not stat.S_ISREG(st.st_mode): continue
            if st.st_size > max_b: notes.append({"kind": "safety_skip", "is_guess": False, "summary": f"크기 제한 초과 건너뜀: {rel}", "detail": {"file": rel, "size": st.st_size}}); continue
            if len(items) >= max_f or tot + st.st_size > max_tot: raise ValueError("folder exceeds intake file count or total size limit")
            tot += st.st_size; items.append((rel, res, st))
    return items, notes

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for ch in iter(lambda: f.read(65536), b""): h.update(ch)
    return h.hexdigest()

def parse_any_file(rel: str, path: Path, st: os.stat_result) -> dict:
    ext, mtime = path.suffix.lower(), datetime.datetime.fromtimestamp(st.st_mtime, tz=datetime.timezone.utc).isoformat()
    base = {"rel_path": rel, "sha256": sha256_file(path), "size": st.st_size, "mtime": mtime, "taken_at": None, "place_status": "absent", "extracted_text": None, "meta": {}, "sheets": [], "messages": []}
    if ext in ARCHIVE_EXTS: return {**base, "kind": "archive", "read_status": "kept, not read", "meta": {"reason": "archive not unpacked"}}
    if ext in MACRO_EXTS: return {**base, "kind": "other", "read_status": "kept, not read", "meta": {"reason": "macro not run"}}
    if ext == ".xlsx":
        sheets, err = parse_xlsx(path)
        return {**base, "kind": "spreadsheet", "read_status": "kept, not read", "meta": {"safety_reject": err}} if err else {**base, "kind": "spreadsheet", "read_status": "read", "sheets": sheets}
    if ext == ".xls":
        try:
            import xlrd  # type: ignore
            wb = xlrd.open_workbook(str(path))
            return {**base, "kind": "spreadsheet", "read_status": "read", "sheets": [_finish_sheet(i, s.name, [{"r": r+1, "c": c+1, "ref": _col_ref(r+1, c+1), "v": str(s.cell_value(r, c)), "f": None, "isf": False, "ism": False, "mr": None, "ish": False} for r in range(s.nrows) for c in range(s.ncols) if str(s.cell_value(r, c)) != ""][:MAX_CELLS], {}) for i, s in enumerate(wb.sheets(), 1)]}
        except ImportError: return {**base, "kind": "spreadsheet", "read_status": "kept, not read", "meta": {"reason": "xls reader not installed"}}
    if ext == ".csv": sheets, enc = parse_csv(path); return {**base, "kind": "spreadsheet", "read_status": "read", "sheets": sheets, "meta": {"encoding": enc}}
    if ext == ".txt": msgs = parse_kakao(path); return {**base, "kind": "chat", "read_status": "read", "messages": msgs} if msgs else {**base, "kind": "other", "read_status": "kept, not read"}
    if ext in IMAGE_EXTS:
        taken, place = inspect_image_exif(path.read_bytes())
        r = subprocess.run(["tesseract", str(path), "stdout", "-l", "kor+eng"], capture_output=True, text=True, timeout=15) if has_korean_tesseract() else None
        txt = r.stdout.strip() or None if r and r.returncode == 0 else None
        return {**base, "kind": "image", "read_status": "read" if txt else "not read", "taken_at": taken, "place_status": place, "extracted_text": txt}
    if ext == ".pdf":
        r = subprocess.run(["pdftotext", "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True, timeout=10) if shutil.which("pdftotext") else None
        txt = r.stdout.strip()[:100_000] if r and r.returncode == 0 and r.stdout.strip() else None
        return {**base, "kind": "pdf", "read_status": "read" if txt else "not read", "extracted_text": txt}
    return {**base, "kind": "other", "read_status": "kept, not read"}
