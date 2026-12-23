import fcntl, html, os, re, unicodedata
from pathlib import Path
from studio.db import PGError
from studio.parse import READER_TMP_DIR
_ORDER = {"contradiction": 0, "analysis_incomplete": 1, "blob_replaced": 2, "not_read": 3, "renamed": 4, "safety_skip": 5, "duplicate_row": 6, "duplicate_file": 7, "empty": 8, "similar_row": 9}
_HEX = set("0123456789abcdef")
_KIND_KO = {"contradiction": "값 충돌", "blob_replaced": "원본 교체", "analysis_incomplete": "비교 미완료", "not_read": "읽지 않음", "renamed": "이름 바뀜", "safety_skip": "안전 건너뜀", "duplicate_row": "중복 행", "duplicate_file": "중복 파일", "empty": "빈 곳", "similar_row": "비슷한 행"}
_FILE_KIND_KO, _STATE_KO = {"spreadsheet": "표", "csv": "CSV", "text": "텍스트", "image": "사진", "pdf": "PDF", "archive": "압축", "other": "기타"}, {"open": "열림", "committed": "확정됨", "aborted": "취소됨"}
_VAL_KIND_KO = {"text": "문자", "number": "숫자", "phone": "전화번호", "money": "금액", "date": "날짜", "formula": "수식", "mixed": "혼합", "empty": "비어 있음"}
_REASON_KO = {
    "archive not unpacked": "압축 파일은 풀지 않고 보관만 함", "macro not run": "매크로 파일은 실행하지 않고 보관만 함",
    "zip entry count exceeded": "압축 항목 수 상한 초과", "unsafe zip entry": "안전하지 않은 압축 경로 포함",
    "xlsx uncompressed size exceeded": "압축 해제 크기 상한 초과", "xml entity/doctype rejected": "안전하지 않은 XML 선언 거부",
    "invalid zip": "손상되었거나 올바르지 않은 압축(xlsx) 파일", "openpyxl not installed": "엑셀 읽기 도구(openpyxl) 미설치",
    "cell coordinate out of range": "셀 좌표 범위 초과", "nul byte in text": "텍스트에 NUL 바이트 포함(이진 파일)",
    "damaged or unsupported text encoding": "손상되었거나 지원하지 않는 문자 인코딩", "image not read": "사진 글자는 읽지 않고 보관만 함",
    "pdf timeout": "PDF 텍스트 추출 시간 초과", "memory limit": "메모리 상한 초과", "reader interrupted": "읽기 도중 중단됨",
    "legacy xls not supported": "구형 엑셀(.xls) 형식 미지원", "unsupported file format": "지원하지 않는 파일 형식",
    "no worksheets": "워크시트가 없음", "cell or text limit reached": "셀 또는 글자 수 상한 도달",
    "unclosed csv quote": "CSV 따옴표가 닫히지 않음", "unread workbook elements": "읽지 못한 문서 요소 포함",
    "unread parts": "일부 요소를 읽지 못함",
    "no extractable text in pdf": "PDF에서 추출할 텍스트 없음", "pdftotext not installed": "PDF 텍스트 추출 도구(pdftotext) 미설치",
    "extracted text truncated": "추출한 글자가 길어 일부만 보관함", "some pdf pages have no text": "텍스트가 없는 PDF 페이지 포함",
}
_UNREAD_RE = (
    (re.compile(r"^macro:vbaProject$"), lambda _: "매크로"), (re.compile(r"^csv:unclosed_quote$"), lambda _: "CSV 따옴표 닫히지 않음"),
    (re.compile(r"^text_truncated$"), lambda _: "글자 수 상한으로 잘림"), (re.compile(r"^chartsheet:(.+)$"), lambda m: f"차트 시트({m.group(1)})"),
    (re.compile(r"^sheet_missing:(.+)$"), lambda m: f"누락된 시트({m.group(1)})"), (re.compile(r"^title_truncated:(.+)$"), lambda m: f"긴 시트 이름 축약({m.group(1)})"),
    (re.compile(r"^images:media\((\d+)\)$"), lambda m: f"그림 {m.group(1)}개"), (re.compile(r"^comments\((\d+)\)$"), lambda m: f"메모 {m.group(1)}개"),
    (re.compile(r"^comments:(.+)$"), lambda m: f"메모({m.group(1)})"), (re.compile(r"^drawings\((\d+)\)$"), lambda m: f"도형/그림 {m.group(1)}개"),
    (re.compile(r"^embedded\((\d+)\)$"), lambda m: f"포함 개체 {m.group(1)}개"),
    (re.compile(r"^pdf_pages_no_text:(\d+)"), lambda m: f"글자 없는 PDF 쪽 {m.group(1)}쪽"),
    (re.compile(r"^(charts|pivots):(.+)\((\d+)\)$"), lambda m: f"{'차트' if m.group(1) == 'charts' else '피벗 표'}({m.group(2)}, {m.group(3)}개)"),
    (re.compile(r"^sheet:(.+)\((limit|interrupted)\)$"), lambda m: f"시트({m.group(1)}, {'읽기 상한으로 건너뜀' if m.group(2) == 'limit' else '읽기 중단됨'})"),
)
_RENDER_ROWS_SQL = (
    "WITH targets AS (SELECT DISTINCT sheet_id,row_num FROM jsonb_to_recordset($2::jsonb) AS t(sheet_id bigint,row_num int)), "
    "rows AS (SELECT s.id AS sheet_id,f.rel_path,s.sheet_name,c.row_num,(s.header_decided_at IS NOT NULL) AS hdr_dec,s.header_rows,"
    "(s.header_decided_at IS NOT NULL AND jsonb_array_length(COALESCE(s.header_rows,'[]'::jsonb))>0) AS has_hdr,bool_and(c.is_header) AS is_hdr "
    "FROM targets t JOIN raw.cell c ON c.import_id=$1::uuid AND c.sheet_id=t.sheet_id AND c.row_num=t.row_num JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id "
    "GROUP BY s.id,f.rel_path,s.sheet_name,c.row_num,s.header_decided_at,s.header_rows), "
    "m_keys AS (SELECT DISTINCT c.sheet_id,c.merge_range FROM targets t JOIN raw.cell c ON c.import_id=$1::uuid AND c.sheet_id=t.sheet_id AND c.row_num=t.row_num WHERE c.is_merged AND c.merge_range IS NOT NULL), "
    "mv AS (SELECT DISTINCT ON (c.sheet_id,c.merge_range) c.sheet_id,c.merge_range,c.raw_value AS v FROM m_keys mk JOIN raw.cell c ON c.import_id=$1::uuid AND c.sheet_id=mk.sheet_id AND c.merge_range=mk.merge_range AND c.is_merged AND c.raw_value~'\\S' ORDER BY c.sheet_id,c.merge_range,c.row_num,c.col_num) "
    "SELECT r.sheet_id,r.rel_path,r.sheet_name,r.row_num,r.hdr_dec,r.header_rows,(SELECT string_agg(CASE WHEN r.has_hdr AND NOT r.is_hdr AND sc.is_named AND sc.col_name<>raw._col_letter(sc.col_num) "
    "THEN raw._col_letter(sc.col_num)||' '||sc.col_name ELSE raw._col_letter(sc.col_num) END||': '||raw._cell_text(c.raw_value,c.formula,c.is_formula,c.is_merged,c.merge_range,c.id IS NOT NULL,mv.v),' | ' ORDER BY sc.col_num) "
    "FROM raw.sheet_col sc LEFT JOIN raw.cell c ON c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND c.col_num=sc.col_num LEFT JOIN mv ON mv.sheet_id=r.sheet_id AND c.is_merged AND mv.merge_range=c.merge_range WHERE sc.sheet_id=r.sheet_id) FROM rows r ORDER BY r.rel_path,r.sheet_name,r.row_num"
)
def _sheet_rows_sql(from_row: int | None = None, to_row: int | None = None, limit: int | None = None) -> str:
    conds, idx = ["c.import_id=$1::uuid", "s.id=$2::bigint"], 3
    if from_row is not None: conds.append(f"c.row_num>=${idx}::int"); idx += 1
    if to_row is not None: conds.append(f"c.row_num<=${idx}::int"); idx += 1
    lim = f" LIMIT {int(limit)}" if limit is not None else ""
    return (
        "WITH rows AS (SELECT s.id AS sheet_id,f.rel_path,s.sheet_name,c.row_num,(s.header_decided_at IS NOT NULL) AS hdr_dec,s.header_rows,"
        "(s.header_decided_at IS NOT NULL AND jsonb_array_length(COALESCE(s.header_rows,'[]'::jsonb))>0) AS has_hdr,bool_and(c.is_header) AS is_hdr "
        f"FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE {' AND '.join(conds)} "
        f"GROUP BY s.id,f.rel_path,s.sheet_name,c.row_num,s.header_decided_at,s.header_rows ORDER BY c.row_num{lim}), "
        "mv AS (SELECT DISTINCT ON (c.sheet_id,c.merge_range) c.sheet_id,c.merge_range,c.raw_value AS v FROM raw.cell c "
        "WHERE c.import_id=$1::uuid AND c.sheet_id=$2::bigint AND c.is_merged AND c.merge_range IS NOT NULL AND c.raw_value~'\\S' "
        "AND c.merge_range IN (SELECT DISTINCT c2.merge_range FROM rows r2 JOIN raw.cell c2 ON c2.sheet_id=r2.sheet_id AND c2.row_num=r2.row_num WHERE c2.is_merged AND c2.merge_range IS NOT NULL) "
        "ORDER BY c.sheet_id,c.merge_range,c.row_num,c.col_num) "
        "SELECT r.rel_path,r.sheet_name,r.row_num,r.hdr_dec,r.header_rows,(SELECT string_agg(CASE WHEN r.has_hdr AND NOT r.is_hdr AND sc.is_named AND sc.col_name<>raw._col_letter(sc.col_num) "
        "THEN raw._col_letter(sc.col_num)||' '||sc.col_name ELSE raw._col_letter(sc.col_num) END||': '||raw._cell_text(c.raw_value,c.formula,c.is_formula,c.is_merged,c.merge_range,c.id IS NOT NULL,mv.v),' | ' ORDER BY sc.col_num) "
        "FROM raw.sheet_col sc LEFT JOIN raw.cell c ON c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND c.col_num=sc.col_num LEFT JOIN mv ON mv.sheet_id=r.sheet_id AND c.is_merged AND mv.merge_range=c.merge_range WHERE sc.sheet_id=r.sheet_id) FROM rows r ORDER BY r.rel_path,r.sheet_name,r.row_num"
    )
_norm_find = lambda s: "".join(unicodedata.normalize("NFC", s).lower().split())
_hdr_rows_ko = lambda hr: "제목줄 없음" if not hr else f"제목줄 {hr[0]}행" if len(hr) == 1 else f"제목줄 {hr[0]}-{hr[-1]}행" if hr == list(range(hr[0], hr[-1] + 1)) else f"제목줄 {','.join(str(x) for x in hr)}행"
_header_label = lambda hdr_dec, hr: _hdr_rows_ko(hr or []) if hdr_dec else "제목줄 미정"

kind_ko = lambda k: _KIND_KO.get(k, k)
def reason_ko(reason: str | None) -> str:
    if not reason or not (r := str(reason).strip()): return ""
    if r in _REASON_KO: return _REASON_KO[r]
    if any("가" <= ch <= "힣" for ch in r): return r
    if r.startswith("time limit"): return f"읽기 시간 상한 초과 ({t})" if (t := r[10:].strip(" ()")) else "읽기 시간 상한 초과"
    if r.startswith("child exit"): return f"읽기 프로세스 비정상 종료 (코드 {r.split()[-1]})"
    for ks, msg in ((("field larger than field limit",), "CSV 셀 크기 상한 초과"), (("BadZipFile", "InvalidFileException", "XMLSyntaxError", "ParseError", "KeyError"), "손상되었거나 읽을 수 없는 파일 형식"), (("MemoryError",), "메모리 상한 초과"), (("PermissionError",), "파일 접근 권한 없음"), (("UnicodeDecodeError",), "손상되었거나 지원하지 않는 문자 인코딩")):
        if any(k in r for k in ks): return msg
    return "읽기 중 오류 발생"
def _status_ko(rs: str, reason: str | None = None) -> str:
    if rs == "read": return "읽음"
    base = "보관(읽지 않음)" if rs == "kept, not read" else "읽지 않음" if rs == "not read" else f"일부만 읽음({rs[15:]}행까지)" if rs.startswith("read up to row ") else "일부만 읽음" if rs.startswith("partial") else rs
    return f"{base}: {rko}" if (rko := reason_ko(reason)) else base
def finding_summary_ko(f: dict) -> str:
    det = f.get("detail") if isinstance(f.get("detail"), dict) else {}
    if f.get("kind") == "not_read" and det.get("file"):
        if "status" in det: return f"읽지 않음/일부 읽음({det['file']}): {_status_ko(det['status'], (det.get('meta') or {}).get('reason') if isinstance(det.get('meta'), dict) else None)}"
        if isinstance(det.get("unread_parts"), list):
            tr = lambda p: next((fn(m) for pat, fn in _UNREAD_RE if (m := pat.match(p))), p)
            return f"미읽음 요소({det['file']}): {', '.join(tr(str(x)) for x in det['unread_parts'][:10])}" + (f" 외 {len(det['unread_parts']) - 10}개" if len(det["unread_parts"]) > 10 else "")
    return str(f.get("summary", ""))
def is_locked_file(p: Path) -> bool:
    try: fd = os.open(p, os.O_RDONLY)
    except OSError: return True
    try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(fd, fcntl.LOCK_UN); return False
    except BlockingIOError: return True
    finally: os.close(fd)
def find_orphans(conn, fdir: Path | None) -> dict:
    shas = sorted(p.name for s in fdir.iterdir() if s.is_dir() and len(s.name) == 2 and set(s.name) <= _HEX for p in s.iterdir() if p.is_file() and len(p.name) == 64 and set(p.name) <= _HEX) if (fdir and fdir.is_dir()) else []
    tmps = sorted(p.name for p in fdir.iterdir() if p.is_file() and p.name.startswith(".tmp.") and not is_locked_file(p)) if (fdir and fdir.is_dir()) else []
    if fdir and (rdir := fdir / READER_TMP_DIR).is_dir(): tmps.extend(sorted(f"{READER_TMP_DIR}/{p.name}" for p in rdir.iterdir() if p.is_file() and not is_locked_file(p)))
    orph = (conn.one("SELECT raw.orphan_blobs($1::jsonb)", [shas])[0] or []) if shas else []
    return {"count": len(orph) + len(tmps), "sha256s": orph, "temp_files": tmps}
_sep_ko = lambda s: "구분: 탭" if s == "\t" else "구분: 쌍반점" if s == ";" else "구분: 세로줄" if s == "|" else ""
def list_imports(conn) -> list[dict]:
    return [dict(zip(["id", "imported_at", "state", "source", "file_count"], r)) for r in conn.query("SELECT id::text,imported_at::text,state,source,file_count FROM raw.v_look_imports ORDER BY imported_at DESC, id DESC")]
def load_look(conn, imp_id: str, fdir: Path | None = None) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise PGError("P0002", "import_not_found")
    files = [dict(zip(["num", "rel_path", "sha256", "size_bytes", "kind", "read_status", "file_mtime", "taken_at", "place_status", "read_reason", "separator"], (i, *r))) for i, r in enumerate(conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status,read_reason,separator FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id]), 1)]
    tables = [dict(zip(["rel_path", "sheet_name", "row_count", "header_row_count", "columns", "likely_keys", "truncated", "is_hidden", "header_rows", "header_decided_by", "header_decided_at", "preview_rows"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden,header_rows,header_decided_by,header_decided_at::text,preview_rows FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = sorted((dict(zip(["kind", "is_guess", "summary", "detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])), key=lambda f: _ORDER.get(f["kind"], 99))
    return {"import": dict(zip(["id", "source", "imported_at", "actor", "purpose", "state", "file_count"], imp)), "files": files, "tables": tables, "findings": finds, "orphans": find_orphans(conn, fdir)}
def find_text(conn, import_id: str, text: str, limit: int = 500) -> dict:
    if limit < 0: raise ValueError("표시 상한은 0 이상이어야 합니다")
    if not (needle := _norm_find(text)): raise ValueError("검색할 글자를 입력해 주세요")
    imp_row = conn.one("SELECT not_kept_count FROM raw.import WHERE id=$1::uuid", [import_id])
    if not imp_row: raise PGError("P0002", "import_not_found")
    not_kept = int(imp_row[0] or 0)
    file_nums = {rel: i for i, (rel,) in enumerate(conn.query("SELECT rel_path FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path", [import_id]), 1)}
    file_orig = {rel: orig for rel, orig in conn.query("SELECT rel_path,meta->>'original_path' FROM raw.file WHERE import_id=$1::uuid AND meta ? 'original_path' ORDER BY rel_path", [import_id]) if orig}
    sheet_meta = {sid: (rel, sh) for sid, rel, sh in conn.query("SELECT s.id,f.rel_path,s.sheet_name FROM raw.sheet s JOIN raw.file f ON f.id=s.file_id WHERE s.import_id=$1::uuid", [import_id])}
    mv_match = {
        (sid, mr)
        for sid, mr, v in conn.query(
            "SELECT DISTINCT ON (c.sheet_id,c.merge_range) c.sheet_id,c.merge_range,c.raw_value FROM raw.cell c "
            "WHERE c.import_id=$1::uuid AND c.is_merged AND c.merge_range IS NOT NULL AND c.raw_value~'\\S' "
            "ORDER BY c.sheet_id,c.merge_range,c.row_num,c.col_num",
            [import_id],
        )
        if v and needle in _norm_find(v)
    }
    matched_rows: set[tuple[int, int]] = set()
    for sid, rn, rv, fm, ism, mr in conn.query(
        "SELECT c.sheet_id,c.row_num,c.raw_value,c.formula,c.is_merged,c.merge_range FROM raw.cell c "
        "WHERE c.import_id=$1::uuid AND (c.raw_value IS NOT NULL OR c.formula IS NOT NULL OR (c.is_merged AND c.merge_range IS NOT NULL))",
        [import_id],
    ):
        if (sid, rn) in matched_rows: continue
        if (rv and needle in _norm_find(rv)) or (fm and needle in _norm_find(fm)) or (ism and mr and (sid, mr) in mv_match):
            matched_rows.add((sid, rn))
    candidates = [(sheet_meta[sid][0], sheet_meta[sid][1], rn, True, sid) for sid, rn in matched_rows if sid in sheet_meta]
    for rel, kind, ext in conn.query("SELECT rel_path,kind,extracted_text FROM raw.file WHERE import_id=$1::uuid AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        candidates.extend((rel, kind, lno, False, ln) for lno, ln in enumerate(ext.splitlines(), 1) if needle in _norm_find(ln))
    candidates.sort(key=lambda x: (x[0], x[1], x[2]))
    shown_cands = candidates[:limit]
    targets = [{"sheet_id": sid, "row_num": rn} for _, _, rn, is_sh, sid in shown_cands if is_sh]
    rendered = {(sid, rn): (rel, sh, rn, hdr_dec, hrows, txt) for sid, rel, sh, rn, hdr_dec, hrows, txt in conn.query(_RENDER_ROWS_SQL, [import_id, targets])} if targets else {}
    shown = []
    for rel, sh, rn, is_sh, payload in shown_cands:
        orig_kw = {"original_path": file_orig[rel]} if rel in file_orig else {}
        if is_sh:
            r_rel, r_sh, r_rn, hdr_dec, hrows, txt = rendered[(payload, rn)]
            shown.append({**{"file_num": file_nums.get(r_rel), "file": r_rel, "sheet": r_sh, "row": r_rn, "header": _header_label(hdr_dec, hrows), "text": txt or ""}, **orig_kw})
        else:
            shown.append({**{"file_num": file_nums.get(rel), "file": rel, "sheet": sh, "row": rn, "header": None, "text": payload}, **orig_kw})
    statuses = conn.query("SELECT rel_path,read_status,meta->>'reason' FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path", [import_id])
    not_fully_read = [{"file_num": file_nums.get(rel), "file": rel, "status": _status_ko(rs, rsn)} for rel, rs, rsn in statuses if rs != "read"]
    # A kept file whose name holds the word, read or not: "matched" counts contents only.
    named = [{**{"file_num": file_nums.get(rel), "file": rel, "read_status": _status_ko(rs, rsn)}, **({"original_path": file_orig[rel]} if rel in file_orig else {})}
             for rel, rs, rsn in statuses if needle in _norm_find(rel) or needle in _norm_find(file_orig.get(rel, ""))]
    return {"import_id": import_id, "text": text, "matched": len(candidates), "shown": len(shown), "not_kept": not_kept, "not_fully_read": not_fully_read, "hits": shown, "files_matched": len(named), "files": named[:100]}
def _resolve_file(conn, import_id: str, file_arg: str):
    if (exact := conn.query("SELECT id,rel_path,kind,read_status,meta->>'reason',meta->>'separator',extracted_text,meta->>'original_path' FROM raw.file WHERE import_id=$1::uuid AND rel_path=$2", [import_id, file_arg])): return exact[0]
    if re.fullmatch(r"#[1-9]\d{0,8}", file_arg):
        if (by_num := conn.one("SELECT id,rel_path,kind,read_status,meta->>'reason',meta->>'separator',extracted_text,meta->>'original_path' FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path OFFSET $2 LIMIT 1", [import_id, int(file_arg[1:]) - 1])): return by_num
        raise PGError("P0002", "file_not_found")
    matches = conn.query("SELECT id,rel_path,kind,read_status,meta->>'reason',meta->>'separator',extracted_text,meta->>'original_path' FROM raw.file WHERE import_id=$1::uuid AND normalize(rel_path,NFC)=normalize($2,NFC) ORDER BY rel_path", [import_id, file_arg])
    if not matches: raise PGError("P0002", "file_not_found")
    if len(matches) > 1:
        pos = {rel: i for i, (rel,) in enumerate(conn.query("SELECT rel_path FROM raw.file WHERE import_id=$1::uuid ORDER BY rel_path", [import_id]), 1)}
        nums = ",".join(f"#{pos[m[1]]}" for m in matches if m[1] in pos)
        raise PGError("P0002", f"ambiguous_file:{len(matches)}:{nums}")
    return matches[0]
def _resolve_sheet(conn, import_id: str, fid: int, sheet_arg: str):
    if (exact := conn.query("SELECT id,sheet_name,(header_decided_at IS NOT NULL),header_rows FROM raw.sheet WHERE import_id=$1::uuid AND file_id=$2::bigint AND sheet_name=$3 ORDER BY sheet_index", [import_id, fid, sheet_arg])): return exact[0]
    matches = conn.query("SELECT id,sheet_name,(header_decided_at IS NOT NULL),header_rows FROM raw.sheet WHERE import_id=$1::uuid AND file_id=$2::bigint AND normalize(sheet_name,NFC)=normalize($3,NFC) ORDER BY sheet_index", [import_id, fid, sheet_arg])
    if not matches: raise PGError("P0002", "sheet_not_found")
    if len(matches) > 1: raise PGError("P0002", f"ambiguous_sheet:{len(matches)}")
    return matches[0]
def _load_rows_inner(conn, import_id: str, file_arg: str, sheet_arg: str | None = None, from_row: int | None = None, to_row: int | None = None) -> tuple[dict, bool]:
    if from_row is not None and from_row < 1: raise ValueError("시작 줄은 1 이상이어야 합니다")
    if to_row is not None and to_row < 1: raise ValueError("끝 줄은 1 이상이어야 합니다")
    if from_row is not None and to_row is not None and to_row < from_row: raise ValueError("끝 줄이 시작 줄보다 작습니다")
    if not conn.one("SELECT 1 FROM raw.import WHERE id=$1::uuid", [import_id]): raise PGError("P0002", "import_not_found")
    f_row = _resolve_file(conn, import_id, file_arg)
    fid, rel, kind, rstat, rreason, sep, ext_text = f_row[:7]
    orig_path = f_row[7] if len(f_row) > 7 else None
    def _query_sheet(sid: int):
        total = int(conn.one("SELECT count(DISTINCT row_num) FROM raw.cell WHERE import_id=$1::uuid AND sheet_id=$2::bigint", [import_id, sid])[0])
        params = [import_id, sid]
        if from_row is not None: params.append(from_row)
        if to_row is not None: params.append(to_row)
        fetched = conn.query(_sheet_rows_sql(from_row, to_row, 201 if to_row is None else None), params)
        cut = to_row is None and len(fetched) > 200
        rows = [{"file": r, "sheet": sh, "row": rn, "header": _header_label(hd, hr), "text": tx or ""} for r, sh, rn, hd, hr, tx in (fetched[:200] if cut else fetched)]
        return total, rows, cut
    if sheet_arg is not None:
        sid, sname, hdr_dec, hrows = _resolve_sheet(conn, import_id, fid, sheet_arg); hdr = _header_label(hdr_dec, hrows)
        total, shown, cut = _query_sheet(sid)
    else:
        sheets = conn.query("SELECT id,sheet_name,(header_decided_at IS NOT NULL),header_rows FROM raw.sheet WHERE import_id=$1::uuid AND file_id=$2::bigint ORDER BY sheet_index", [import_id, fid])
        if len(sheets) == 1:
            sid, sname, hdr_dec, hrows = sheets[0]; hdr = _header_label(hdr_dec, hrows)
            total, shown, cut = _query_sheet(sid)
        elif len(sheets) > 1: raise ValueError(f"시트 이름을 지정해 주세요: {', '.join(s[1] for s in sheets)}")
        else:
            sname, hdr = kind, None
            all_rows = [{"file": rel, "sheet": kind, "row": lno, "header": None, "text": ln} for lno, ln in enumerate(ext_text.splitlines(), 1)] if ext_text is not None else []
            sel = [r for r in all_rows if (from_row is None or r["row"] >= from_row) and (to_row is None or r["row"] <= to_row)]
            shown = sel[:200] if to_row is None else sel
            total, cut = len(all_rows), len(shown) < len(sel)
    rep = {"import_id": import_id, "file": rel, "sheet": sname, "header": hdr, "read_status": _status_ko(rstat, rreason), "total": total, "shown": len(shown), "rows": shown}
    if orig_path: rep["original_path"] = orig_path
    if (sep_l := _sep_ko(sep)): rep["separator"] = sep_l
    return rep, cut
def load_rows(conn, import_id: str, file_arg: str, sheet_arg: str | None = None, from_row: int | None = None, to_row: int | None = None) -> dict:
    return _load_rows_inner(conn, import_id, file_arg, sheet_arg, from_row, to_row)[0]
def render_look_html(look: dict) -> str:
    e, imp, orph = lambda x, lim=400: html.escape((s[:lim] + "…") if len(s := str("" if x is None else x)) > lim else s, quote=True), look["import"], look.get("orphans", {"count": 0, "sha256s": [], "temp_files": []})
    pl = lambda s: "있음" if s == "present" else ("미확인" if s == "unchecked" else "-")
    f_rsn = {f["detail"]["file"]: f["detail"]["meta"]["reason"] for f in look.get("findings", []) if f.get("kind") == "not_read" and isinstance(f.get("detail"), dict) and f["detail"].get("file") and isinstance(f["detail"].get("meta"), dict) and f["detail"]["meta"].get("reason")}
    f_num, f_sep, nfc_cnt = {}, {}, {}
    for idx, f in enumerate(look["files"], 1):
        f_num[f["rel_path"]] = f.get("num", idx)
        if (sl := _sep_ko(f.get("separator"))): f_sep[f["rel_path"]] = sl
        nk = unicodedata.normalize("NFC", f["rel_path"]); nfc_cnt[nk] = nfc_cnt.get(nk, 0) + 1
    dup_mark = lambda rp: " (이름이 같은 파일이 또 있음)" if nfc_cnt.get(unicodedata.normalize("NFC", rp), 0) > 1 else ""
    sep_mark = lambda rp: f" ({f_sep[rp]})" if rp in f_sep else ""
    frows = "".join(f"<tr><td>#{e(f.get('num', idx))}</td><td>{e(f['rel_path'])}{dup_mark(f['rel_path'])}</td><td>{e(_FILE_KIND_KO.get(f['kind'], f['kind']))}{sep_mark(f['rel_path'])}</td><td>{e(f['size_bytes'])}B</td><td>{e(_status_ko(f['read_status'], f.get('read_reason') or f_rsn.get(f['rel_path'])))}</td><td>{pl(f['place_status'])}</td></tr>" for idx, f in enumerate(look["files"][:500], 1)) + (f'<tr><td colspan="6">외 {len(look["files"])-500}개 파일</td></tr>' if len(look["files"]) > 500 else "")
    col_li = lambda c: f"<li>{e((c['col'] + ' ' + c['name']) if c.get('col') and c['name'] != c['col'] else c['name'])}: 채움 {round(c['filled']*100)}%{f'(빈칸 {b})' if (b := c.get('blanks', 0)) > 0 else ''}, {e(_VAL_KIND_KO.get(c['kind'], c['kind']))}</li>"
    keys_s = lambda ks: (", ".join(ks[:10]) + (f" 외 {len(ks)-10}개" if len(ks) > 10 else "")) if ks else "없음"
    def render_table(t: dict) -> str:
        np = f"#{e(f_num[t['rel_path']])} " if t["rel_path"] in f_num else ""
        head, tr_s = f'{np}<b>{e(t["rel_path"])}</b>{dup_mark(t["rel_path"])} / {e(t["sheet_name"])}{sep_mark(t["rel_path"])}{" [숨김]" if t.get("is_hidden") else ""}', (" 이상(일부만 읽음)" if t.get("truncated") else "")
        if not t.get("header_decided_at"):
            prows = t.get("preview_rows") or []
            pcols = [c["col"] for c in prows[0]["cells"]] if prows and prows[0].get("cells") else [c.get("col", c["name"]) for c in t.get("columns", [])[:30]]
            ptbl = ("<table><tr><th>줄</th>" + "".join(f"<th>{e(cl)}</th>" for cl in pcols) + "</tr>" + "".join(f"<tr><td>{e(r['row'])}</td>" + "".join(f"<td>{e(c['text'])}</td>" for c in r.get("cells", [])) + "</tr>" for r in prows[:6]) + "</table>") if pcols else ""
            more = f"<p>외 {len(t.get('columns', [])) - 30}개 열</p>" if len(t.get("columns", [])) > 30 else ""
            return f'<div class="c">{head} (제목줄 미정 · 내용이 있는 줄 수: {e(t["row_count"])}{tr_s}){ptbl}{more}</div>'
        dec_s = f'{_hdr_rows_ko(t.get("header_rows"))} · 사람 결정({e(t.get("header_decided_by"))}, {e(str(t.get("header_decided_at"))[:19])}) · 내용 줄 수: {e(t["row_count"])}{tr_s}'
        ks_h = f"<br>기준열 후보: {e(keys_s(t['likely_keys']))}" if t.get("header_rows") else ""
        return f'<div class="c">{head} ({dec_s}){ks_h}<ul>' + "".join(col_li(c) for c in t["columns"][:30]) + (f"<li>외 {len(t['columns'])-30}개 열</li>" if len(t["columns"]) > 30 else "") + "</ul></div>"
    tcards = "".join(render_table(t) for t in look["tables"][:200]) + (f"<p>표 외 {len(look['tables'])-200}개</p>" if len(look["tables"]) > 200 else "")
    fitems, oall = "".join(f"<li><b>[{e(kind_ko(f['kind']))}]{' [추정]' if f['is_guess'] else ''}</b> {e(finding_summary_ko(f))}</li>" for f in look["findings"]), list(orph.get("sha256s", [])) + list(orph.get("temp_files", []))
    olist = "".join(f"<li><code>{e(s)}</code></li>" for s in oall[:50]) + (f"<li>외 {len(oall)-50}개</li>" if len(oall) > 50 else "")
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>자료 미리보기</title><style>body{font-family:sans-serif;max-width:720px;margin:0 auto;padding:12px;line-height:1.5}table{width:100%;border-collapse:collapse;font-size:14px;margin-top:6px}th,td{border:1px solid #ddd;padding:6px;word-break:break-all}.c{border:1px solid #ccc;border-radius:8px;padding:10px;margin:8px 0}</style></head><body>'
            f'<h1>들어온 자료 확인</h1><p>상태: <b>{e(_STATE_KO.get(imp["state"], imp["state"]))}</b> | 목적: {e(imp["purpose"])} | 올린 사람: {e(imp["actor"])}</p><h2>1. 발견 사항 (빈 곳 · 중복 · 충돌 · 못 읽은 파일)</h2><ul>{fitems or "<li>특이 사항 없음</li>"}</ul><h2>2. 표 미리보기</h2>{tcards or "<p>표 없음</p>"}<h2>3. 들어온 파일 ({len(look["files"])}개)</h2><table><tr><th>번호</th><th>파일</th><th>종류</th><th>크기</th><th>읽기</th><th>위치</th></tr>{frows}</table><h2>4. 참조 없는 원본 파일 ({e(orph["count"])}개)</h2><ul>{olist or "<li>없음</li>"}</ul></body></html>')
