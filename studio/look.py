import fcntl, html, json, os, re
from pathlib import Path
from studio.parse import READER_TMP_DIR
_ORDER = {"contradiction": 0, "analysis_incomplete": 1, "not_read": 2, "safety_skip": 3, "duplicate_row": 4, "duplicate_file": 5, "empty": 6, "similar_row": 7}
_HEX = set("0123456789abcdef")
_KIND_KO = {"contradiction": "값 충돌", "analysis_incomplete": "비교 미완료", "not_read": "읽지 않음", "safety_skip": "안전 건너뜀", "duplicate_row": "중복 행", "duplicate_file": "중복 파일", "empty": "빈 곳", "similar_row": "비슷한 행"}
_FILE_KIND_KO, _STATE_KO = {"spreadsheet": "표", "chat": "대화", "image": "사진", "pdf": "PDF", "archive": "압축", "other": "기타"}, {"open": "열림", "committed": "확정됨", "aborted": "취소됨"}
_VAL_KIND_KO = {"text": "문자", "number": "숫자", "phone": "전화번호", "money": "금액", "date": "날짜", "formula": "수식", "mixed": "혼합", "empty": "비어 있음"}
_REASON_KO = {
    "archive not unpacked": "압축 파일은 풀지 않고 보관만 함", "macro not run": "매크로 파일은 실행하지 않고 보관만 함",
    "zip entry count exceeded": "압축 항목 수 상한 초과", "unsafe zip entry": "안전하지 않은 압축 경로 포함",
    "xlsx uncompressed size exceeded": "압축 해제 크기 상한 초과", "xml entity/doctype rejected": "안전하지 않은 XML 선언 거부",
    "invalid zip": "손상되었거나 올바르지 않은 압축(xlsx) 파일", "openpyxl not installed": "엑셀 읽기 도구(openpyxl) 미설치",
    "cell coordinate out of range": "셀 좌표 범위 초과", "nul byte in text": "텍스트에 NUL 바이트 포함(이진 파일)",
    "damaged or unsupported text encoding": "손상되었거나 지원하지 않는 문자 인코딩", "ocr timeout": "사진 글자 인식(OCR) 시간 초과",
    "pdf timeout": "PDF 텍스트 추출 시간 초과", "memory limit": "메모리 상한 초과", "reader interrupted": "읽기 도중 중단됨",
    "legacy xls not supported": "구형 엑셀(.xls) 형식 미지원", "unsupported file format": "지원하지 않는 파일 형식",
    "no worksheets": "워크시트가 없음", "cell or text limit reached": "셀 또는 글자 수 상한 도달",
    "unclosed csv quote": "CSV 따옴표가 닫히지 않음", "unread workbook elements": "읽지 못한 문서 요소 포함",
    "unread parts": "일부 요소를 읽지 못함", "not a recognized chat format": "인식 가능한 대화 형식이 아님",
    "message or text limit reached": "대화 수 또는 글자 수 상한 도달", "unmatched chat lines": "대화 형식이 아닌 줄 포함",
    "no ocr text": "사진에서 인식된 글자 없음", "tesseract not installed": "사진 글자 인식 도구(tesseract) 미설치",
    "no extractable text in pdf": "PDF에서 추출할 텍스트 없음", "pdftotext not installed": "PDF 텍스트 추출 도구(pdftotext) 미설치",
    "extracted text truncated": "추출한 글자가 길어 일부만 보관함", "some pdf pages have no text": "텍스트가 없는 PDF 페이지 포함",
}
_UNREAD_RE = (
    (re.compile(r"^macro:vbaProject$"), lambda _: "매크로"), (re.compile(r"^csv:unclosed_quote$"), lambda _: "CSV 따옴표 닫히지 않음"),
    (re.compile(r"^text_truncated$"), lambda _: "글자 수 상한으로 잘림"), (re.compile(r"^chartsheet:(.+)$"), lambda m: f"차트 시트({m.group(1)})"),
    (re.compile(r"^sheet_missing:(.+)$"), lambda m: f"누락된 시트({m.group(1)})"), (re.compile(r"^title_truncated:(.+)$"), lambda m: f"긴 시트 이름 축약({m.group(1)})"),
    (re.compile(r"^images:media\((\d+)\)$"), lambda m: f"그림 {m.group(1)}개"), (re.compile(r"^comments\((\d+)\)$"), lambda m: f"메모 {m.group(1)}개"),
    (re.compile(r"^comments:(.+)$"), lambda m: f"메모({m.group(1)})"), (re.compile(r"^drawings\((\d+)\)$"), lambda m: f"도형/그림 {m.group(1)}개"),
    (re.compile(r"^embedded\((\d+)\)$"), lambda m: f"포함 개체 {m.group(1)}개"), (re.compile(r"^unmatched_lines:(\d+)"), lambda m: f"대화 형식 아닌 줄 {m.group(1)}줄"),
    (re.compile(r"^pdf_pages_no_text:(\d+)"), lambda m: f"글자 없는 PDF 쪽 {m.group(1)}쪽"),
    (re.compile(r"^(charts|pivots):(.+)\((\d+)\)$"), lambda m: f"{'차트' if m.group(1) == 'charts' else '피벗 표'}({m.group(2)}, {m.group(3)}개)"),
    (re.compile(r"^sheet:(.+)\((limit|interrupted)\)$"), lambda m: f"시트({m.group(1)}, {'읽기 상한으로 건너뜀' if m.group(2) == 'limit' else '읽기 중단됨'})"),
)
_JOSA = ("에서는", "에게는", "한테는", "까지는", "부터는", "으로는", "에서도", "에게도", "한테도", "까지도", "부터도", "으로도", "에게서", "한테서", "께서는", "으로서", "으로써", "이라도", "에게", "한테", "에서", "까지", "부터", "으로", "께서", "이랑", "하고", "보다", "처럼", "만큼", "마다", "밖에", "조차", "마저", "이나", "라도", "은", "는", "이", "가", "을", "를", "의", "에", "도", "만", "로", "와", "과", "랑", "께", "야", "아")
_JOSA_PAT = "|".join(_JOSA + ("님",))
_ASK_CELLS_SQL = (
    "WITH rows AS (SELECT s.id AS sheet_id,f.rel_path,s.sheet_name,c.row_num,(s.header_decided_at IS NOT NULL) AS hdr_dec,"
    "(s.header_decided_at IS NOT NULL AND jsonb_array_length(COALESCE(s.header_rows,'[]'::jsonb))>0) AS has_hdr,bool_and(c.is_header) AS is_hdr "
    "FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 GROUP BY s.id,f.rel_path,s.sheet_name,c.row_num,s.header_decided_at,s.header_rows) "
    "SELECT r.rel_path,r.sheet_name,r.row_num,r.hdr_dec,(SELECT string_agg(CASE WHEN r.has_hdr AND NOT r.is_hdr AND sc.is_named AND sc.col_name<>raw._col_letter(sc.col_num) "
    "THEN raw._col_letter(sc.col_num)||' '||sc.col_name ELSE raw._col_letter(sc.col_num) END||': '||raw._cell_text(c.raw_value,c.formula,c.is_formula,c.is_merged,c.merge_range,c.id IS NOT NULL),' | ' ORDER BY sc.col_num) "
    "FROM raw.sheet_col sc LEFT JOIN raw.cell c ON c.sheet_id=r.sheet_id AND c.row_num=r.row_num AND c.col_num=sc.col_num WHERE sc.sheet_id=r.sheet_id) FROM rows r ORDER BY r.rel_path,r.sheet_name,r.row_num"
)

kind_ko = lambda k: _KIND_KO.get(k, k)
def reason_ko(reason: str | None) -> str:
    if not reason or not (r := str(reason).strip()): return ""
    if r in _REASON_KO: return _REASON_KO[r]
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
def _query_terms(question: str) -> list[tuple[str, list[tuple[str, re.Pattern | None]]]]:
    out = []
    for tk in (t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)):
        stems: list[tuple[str, re.Pattern | None]] = []
        if re.search(r"[가-힣]$", tk):
            seen: set[str] = set()
            for j in _JOSA:
                if tk.endswith(j) and len(st := tk[:-len(j)]) >= 2 and st not in seen:
                    seen.add(st); stems.append((st, None if len(st) >= 3 else re.compile(rf"(?<![가-힣]){re.escape(st)}(?:$|[^가-힣]|(?:{_JOSA_PAT})(?:$|[^가-힣]))")))
        out.append((tk, stems))
    return out
def _score_match(terms: list, text_l: str, rel_l: str = "") -> int:
    sc = 0
    for tk, stems in terms:
        sc += 3 if tk in text_l else (2 if any((st in text_l if pat is None else bool(pat.search(text_l))) for st, pat in stems) else 0)
        if rel_l and (tk in rel_l or any(pat is None and st in rel_l for st, pat in stems)): sc += 1
    return sc
def find_orphans(conn, fdir: Path | None) -> dict:
    shas = sorted(p.name for s in fdir.iterdir() if s.is_dir() and len(s.name) == 2 and set(s.name) <= _HEX for p in s.iterdir() if p.is_file() and len(p.name) == 64 and set(p.name) <= _HEX) if (fdir and fdir.is_dir()) else []
    tmps = sorted(p.name for p in fdir.iterdir() if p.is_file() and p.name.startswith(".tmp.") and not is_locked_file(p)) if (fdir and fdir.is_dir()) else []
    if fdir and (rdir := fdir / READER_TMP_DIR).is_dir(): tmps.extend(sorted(f"{READER_TMP_DIR}/{p.name}" for p in rdir.iterdir() if p.is_file() and not is_locked_file(p)))
    orph = (conn.one("SELECT raw.orphan_blobs($1::jsonb)", [shas])[0] or []) if shas else []
    return {"count": len(orph) + len(tmps), "sha256s": orph, "temp_files": tmps}
def load_look(conn, imp_id: str, fdir: Path | None = None) -> dict:
    imp = conn.one("SELECT id::text,source,imported_at::text,actor,purpose,state,file_count FROM raw.v_look_imports WHERE id=$1", [imp_id])
    if not imp: raise SystemExit(f"가져오기 기록을 찾을 수 없습니다: {imp_id}")
    files = [dict(zip(["rel_path", "sha256", "size_bytes", "kind", "read_status", "file_mtime", "taken_at", "place_status", "read_reason"], r)) for r in conn.query("SELECT rel_path,sha256,size_bytes,kind,read_status,file_mtime::text,taken_at,place_status,read_reason FROM raw.v_look_files WHERE import_id=$1 ORDER BY rel_path", [imp_id])]
    tables = [dict(zip(["rel_path", "sheet_name", "row_count", "header_row_count", "columns", "likely_keys", "truncated", "is_hidden", "header_rows", "header_decided_by", "header_decided_at", "preview_rows"], r)) for r in conn.query("SELECT rel_path,sheet_name,row_count,header_row_count,columns,likely_keys,truncated,is_hidden,header_rows,header_decided_by,header_decided_at::text,preview_rows FROM raw.v_look_tables WHERE import_id=$1 ORDER BY rel_path,sheet_name", [imp_id])]
    finds = sorted((dict(zip(["kind", "is_guess", "summary", "detail"], r)) for r in conn.query("SELECT kind,is_guess,summary,detail FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id", [imp_id])), key=lambda f: _ORDER.get(f["kind"], 99))
    return {"import": dict(zip(["id", "source", "imported_at", "actor", "purpose", "state", "file_count"], imp)), "files": files, "tables": tables, "findings": finds, "orphans": find_orphans(conn, fdir)}
def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    terms, cands, top6, clip = _query_terms(question), [], {}, lambda s, lim: ((s[:lim] + "…(잘림)", True) if len(s) > lim else (s, False))
    for rel, sh, rn, hdr_dec, txt in conn.query(_ASK_CELLS_SQL, [import_id]):
        full = txt or ""; t, cut = clip(full, 2000)
        if not hdr_dec and len(arr := top6.setdefault((rel, sh), [])) < 6: arr.append({"row": rn, "text": clip(full, 400)[0]})
        cands.append((_score_match(terms, full.lower(), rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut, not hdr_dec))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path,m.seq,m.sent_at_text,m.sender,m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path,m.seq", [import_id]):
        full = f"[{tm}] {snd}: {body}"; t, cut = clip(full, 2000); cands.append((_score_match(terms, full.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": t}, cut, False))
    for rel, kind, ext in conn.query("SELECT rel_path,kind,extracted_text FROM raw.file WHERE import_id=$1 AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        for lno, ln in enumerate(ext.splitlines(), 1):
            if not (s := ln.strip()) or (kind == "chat" and not (m := re.match(r"^L(\d+):\s*(.*)$", s))): continue
            sh, rn, tx = ("unmatched", int(m.group(1)), m.group(2) or s) if kind == "chat" else (kind, lno, s); t, cut = clip(tx, 1000); cands.append((_score_match(terms, tx.lower(), rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}, cut, False))
    cands.sort(key=lambda x: (-x[0], x[1]["file"], x[1]["row"]))
    rf = conn.query("SELECT kind,is_guess,summary FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id LIMIT 16", [import_id])
    res, budget, seen_top = {"import_id": import_id, "question": question, "mode": "raw_unmodeled", "model_called": False, "evidence": [], "findings": [], "truncated": len(rf) > 15}, max(256, max_chars), set()
    for sc, item, cut, undec in cands:
        if sc == 0 and len(cands) > 40: continue
        ev, key = dict(item), (item["file"], item["sheet"])
        if undec:
            ev["header_status"] = "제목줄 미정"
            if key not in seen_top: ev["sheet_top_rows"] = top6.get(key, [])
        res["evidence"].append(ev)
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["evidence"].pop(); res["truncated"] = True; break
        if undec: seen_top.add(key)
        res["truncated"] = res["truncated"] or cut
    for kind, ig, sm in rf[:15]:
        res["findings"].append({"kind": kind, "is_guess": ig, "summary": sm})
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["findings"].pop(); res["truncated"] = True; break
    res["truncated"] = res["truncated"] or len(res["evidence"]) < len(cands); return res
_hdr_rows_ko = lambda hr: "제목줄 없음" if not hr else f"제목줄 {hr[0]}행" if len(hr) == 1 else f"제목줄 {hr[0]}-{hr[-1]}행" if hr == list(range(hr[0], hr[-1] + 1)) else f"제목줄 {','.join(str(x) for x in hr)}행"
def render_look_html(look: dict) -> str:
    e, imp, orph = lambda x, lim=400: html.escape((s[:lim] + "…") if len(s := str("" if x is None else x)) > lim else s, quote=True), look["import"], look.get("orphans", {"count": 0, "sha256s": [], "temp_files": []})
    pl = lambda s: "있음" if s == "present" else ("미확인" if s == "unchecked" else "-")
    f_rsn = {f["detail"]["file"]: f["detail"]["meta"]["reason"] for f in look.get("findings", []) if f.get("kind") == "not_read" and isinstance(f.get("detail"), dict) and f["detail"].get("file") and isinstance(f["detail"].get("meta"), dict) and f["detail"]["meta"].get("reason")}
    frows = "".join(f"<tr><td>{e(f['rel_path'])}</td><td>{e(_FILE_KIND_KO.get(f['kind'], f['kind']))}</td><td>{e(f['size_bytes'])}B</td><td>{e(_status_ko(f['read_status'], f.get('read_reason') or f_rsn.get(f['rel_path'])))}</td><td>{pl(f['place_status'])}</td></tr>" for f in look["files"][:500]) + (f'<tr><td colspan="5">외 {len(look["files"])-500}개 파일</td></tr>' if len(look["files"]) > 500 else "")
    col_li = lambda c: f"<li>{e((c['col'] + ' ' + c['name']) if c.get('col') and c['name'] != c['col'] else c['name'])}: 채움 {round(c['filled']*100)}%{f'(빈칸 {b})' if (b := c.get('blanks', 0)) > 0 else ''}, {e(_VAL_KIND_KO.get(c['kind'], c['kind']))}</li>"
    keys_s = lambda ks: (", ".join(ks[:10]) + (f" 외 {len(ks)-10}개" if len(ks) > 10 else "")) if ks else "없음"
    def render_table(t: dict) -> str:
        head, tr_s = f'<b>{e(t["rel_path"])}</b> / {e(t["sheet_name"])}{" [숨김]" if t.get("is_hidden") else ""}', (" 이상(일부만 읽음)" if t.get("truncated") else "")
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
            f'<h1>들어온 자료 확인</h1><p>상태: <b>{e(_STATE_KO.get(imp["state"], imp["state"]))}</b> | 목적: {e(imp["purpose"])} | 올린 사람: {e(imp["actor"])}</p><h2>1. 발견 사항 (빈 곳 · 중복 · 충돌 · 못 읽은 파일)</h2><ul>{fitems or "<li>특이 사항 없음</li>"}</ul><h2>2. 표 미리보기</h2>{tcards or "<p>표 없음</p>"}<h2>3. 들어온 파일 ({len(look["files"])}개)</h2><table><tr><th>파일</th><th>종류</th><th>크기</th><th>읽기</th><th>위치</th></tr>{frows}</table><h2>4. 참조 없는 원본 파일 ({e(orph["count"])}개)</h2><ul>{olist or "<li>없음</li>"}</ul></body></html>')
