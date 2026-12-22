import html, json, re
from collections import defaultdict

_PHONE, _MONEY = re.compile(r"^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$"), re.compile(r"^[₩￦]?\s*-?\d{1,3}(?:,\d{3})*(?:\s*원)?$|^-?\d+\s*원$")
_NUM, _DATE = re.compile(r"^-?\d+(?:\.\d+)?$"), re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}")

def _kind(v: str, isf: bool) -> str:
    if isf: return "formula"
    s = v.strip()
    return "phone" if _PHONE.match(s) else "money" if _MONEY.match(s) else "date" if _DATE.match(s) else "number" if _NUM.match(s) else "text"

def _norm(v: str, k: str = "text") -> str:
    s = re.sub(r"\s+", " ", v.strip())
    if k == "phone" or _PHONE.match(s): return re.sub(r"[-\s]", "", s)
    return re.sub(r"[₩￦원,\s]", "", s) if (k in ("money", "number") or _MONEY.match(s)) else s.lower()

def analyze_import(parsed_files: list[dict], safety_notes: list[dict]) -> tuple[list[dict], list[dict]]:
    tables, findings, sha_paths, grids = [], list(safety_notes), defaultdict(list), []
    for pf in parsed_files:
        sha_paths[pf["sha256"]].append(pf["rel_path"])
        if pf["read_status"] != "read":
            findings.append({"kind": "not_read", "is_guess": False, "summary": f"읽지 않음 ({pf['read_status']}): {pf['rel_path']}",
                             "detail": {"file": pf["rel_path"], "kind": pf["kind"], "status": pf["read_status"], "meta": pf["meta"]}})
        for sh in pf["sheets"]:
            by_r, max_c = defaultdict(dict), 0
            for c in sh["cells"]: by_r[c["r"]][c["c"]] = c; max_c = max(max_c, c["c"])
            rows = sorted(by_r); h_rows, d_rows = rows[:sh["hdr"]], rows[sh["hdr"]:]
            if not d_rows:
                findings.append({"kind": "empty", "is_guess": False, "summary": f"빈 표: {pf['rel_path']} / {sh['name']}", "detail": {"file": pf["rel_path"], "sheet": sh["name"]}}); continue
            cols = [" / ".join(str(by_r[r][ci]["v"]).strip() for r in h_rows if ci in by_r[r] and by_r[r][ci].get("v") and not by_r[r][ci].get("ism")) or f"col_{ci}" for ci in range(1, max_c + 1)]
            cinfo, lkeys = [], []
            for ci, cn in enumerate(cols, 1):
                vals = [(r, by_r[r][ci]) for r in d_rows if ci in by_r[r] and by_r[r][ci].get("v") not in (None, "")]
                if not vals:
                    cinfo.append({"name": cn, "filled": 0.0, "kind": "empty"})
                    findings.append({"kind": "empty", "is_guess": False, "summary": f"빈 열: {pf['rel_path']} / {sh['name']} / {cn}", "detail": {"file": pf["rel_path"], "sheet": sh["name"], "column": cn}}); continue
                ks = {_kind(str(c["v"]), c["isf"]) for _, c in vals}; kg = next(iter(ks)) if len(ks) == 1 else "mixed"
                ns = [_norm(str(c["v"]), kg) for _, c in vals]; uniq, filled = len(set(ns)) / len(ns), round(len(vals) / len(d_rows), 2)
                cinfo.append({"name": cn, "filled": filled, "kind": kg, "unique": round(uniq, 2)})
                if filled >= 0.7 and uniq >= 0.6 and kg in ("text", "phone") and len(set(ns)) >= 2: lkeys.append(cn)
            tables.append({"rel_path": pf["rel_path"], "sheet_name": sh["name"], "row_count": len(d_rows), "header_row_count": sh["hdr"], "columns": cinfo, "likely_keys": lkeys})
            seen, recs = {}, []
            for r in d_rows:
                rec = {cols[ci - 1]: (str(by_r[r][ci]["v"]).strip() if ci in by_r[r] and by_r[r][ci].get("v") is not None else "") for ci in range(1, max_c + 1)}
                sig = tuple(rec.values())
                if any(sig):
                    if sig in seen: findings.append({"kind": "duplicate_row", "is_guess": False, "summary": f"중복 행: {pf['rel_path']} / {sh['name']} ({seen[sig]}행, {r}행)", "detail": {"file": pf["rel_path"], "sheet": sh["name"], "rows": [seen[sig], r]}})
                    else: seen[sig] = r
                    recs.append((r, rec))
            grids.append({"file": pf["rel_path"], "sheet": sh["name"], "cols": cols, "keys": lkeys, "rows": recs})
    for sha, ps in sha_paths.items():
        if len(ps) > 1: findings.append({"kind": "duplicate_file", "is_guess": False, "summary": f"내용이 같은 파일: {', '.join(ps)}", "detail": {"files": ps, "sha256": sha}})
    for i, t1 in enumerate(grids):
        if t1["keys"]:
            kc, sk = t1["keys"][0], {}
            for r1, rec1 in t1["rows"]:
                v = rec1.get(kc, "")
                if not v: continue
                nv = _norm(v)
                if nv in sk:
                    pr, prec = sk[nv]
                    for col in t1["cols"]:
                        a, b = prec.get(col, ""), rec1.get(col, "")
                        if col != kc and a and b and _norm(a) != _norm(b):
                            findings.append({"kind": "contradiction", "is_guess": True, "summary": f"값 충돌(추정, {kc}={v}, {col}): {t1['file']} {pr}행({a}) vs {t1['file']} {r1}행({b})",
                                             "detail": {"key": kc, "key_value": v, "column": col, "left": {"file": t1["file"], "sheet": t1["sheet"], "row": pr, "value": a}, "right": {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": b}}})
                else: sk[nv] = (r1, rec1)
        for t2 in grids[i + 1:]:
            scols = [c for c in t1["cols"] if c in t2["cols"]]
            jkeys = [k for k in t1["keys"] if k in t2["cols"]] or [k for k in t2["keys"] if k in t1["cols"]]
            if not jkeys: continue
            kc, idx1 = jkeys[0], defaultdict(list)
            for r1, rec1 in t1["rows"]:
                if rec1.get(kc): idx1[_norm(rec1[kc])].append((r1, rec1))
            for r2, rec2 in t2["rows"]:
                v2 = rec2.get(kc, "")
                for r1, rec1 in idx1.get(_norm(v2), []) if v2 else []:
                    findings.append({"kind": "similar_row", "is_guess": True, "summary": f"비슷한 행(추정, {kc}={v2}): {t1['file']} {r1}행 ↔ {t2['file']} {r2}행",
                                     "detail": {"key": kc, "value": v2, "left": {"file": t1["file"], "sheet": t1["sheet"], "row": r1}, "right": {"file": t2["file"], "sheet": t2["sheet"], "row": r2}}})
                    for col in scols:
                        a, b = rec1.get(col, ""), rec2.get(col, "")
                        if col != kc and a and b and _norm(a) != _norm(b):
                            findings.append({"kind": "contradiction", "is_guess": True, "summary": f"값 충돌(추정, {kc}={v2}, {col}): {t1['file']} {r1}행({a}) vs {t2['file']} {r2}행({b})",
                                             "detail": {"key": kc, "key_value": v2, "column": col, "left": {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": a}, "right": {"file": t2["file"], "sheet": t2["sheet"], "row": r2, "value": b}}})
    return tables, findings

def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    toks, cands = [t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)], []
    for rel, sh, rn, txt in conn.query("SELECT f.rel_path, s.sheet_name, c.row_num, string_agg(COALESCE(c.raw_value,''), ' | ' ORDER BY c.col_num) FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 GROUP BY f.rel_path, s.sheet_name, c.row_num ORDER BY f.rel_path, s.sheet_name, c.row_num", [import_id]):
        cands.append((sum(2 for t in toks if t in (txt or "").lower()) + sum(1 for t in toks if t in rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": txt}))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path, m.seq, m.sent_at_text, m.sender, m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path, m.seq", [import_id]):
        txt = f"[{tm}] {snd}: {body}"; cands.append((sum(2 for t in toks if t in txt.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": txt}))
    cands.sort(key=lambda x: (-x[0], x[1]["file"], x[1]["row"]))
    finds = [{"kind": r[0], "is_guess": r[1], "summary": r[2]} for r in conn.query("SELECT kind, is_guess, summary FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id LIMIT 15", [import_id])]
    res, budget = {"import_id": import_id, "question": question, "mode": "raw_unmodeled", "model_called": False, "evidence": [], "findings": [], "truncated": False}, max(256, max_chars)
    for sc, item in cands:
        if sc == 0 and len(cands) > 40: continue
        res["evidence"].append(item)
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["evidence"].pop(); res["truncated"] = True; break
    for fn in finds:
        res["findings"].append(fn)
        if len(json.dumps(res, ensure_ascii=False)) > budget: res["findings"].pop(); res["truncated"] = True; break
    res["truncated"] = res["truncated"] or len(res["evidence"]) < len(cands)
    return res

def render_look_html(look: dict) -> str:
    e, imp = lambda x: html.escape(str("" if x is None else x), quote=True), look["import"]
    frows = "".join(f"<tr><td>{e(f['rel_path'])}</td><td>{e(f['kind'])}</td><td>{e(f['size_bytes'])}B</td><td>{e(f['read_status'])}</td><td>{'있음' if f['place_status']=='present' else '-'}</td></tr>" for f in look["files"])
    tcards = "".join(f"<div class=\"c\"><b>{e(t['rel_path'])}</b> / {e(t['sheet_name'])} (행 {e(t['row_count'])}, 머리글 {e(t['header_row_count'])}행 추정)<br>예상 기준열(추정): {e(', '.join(t['likely_keys']) or '없음')}<ul>" + "".join(f"<li>{e(c['name'])}: 채움 {int(c['filled']*100)}%, 종류 추정({e(c['kind'])})</li>" for c in t["columns"]) + "</ul></div>" for t in look["tables"])
    fitems = "".join(f"<li><b>[{e(f['kind'])}]{' [추정]' if f['is_guess'] else ''}</b> {e(f['summary'])}</li>" for f in look["findings"])
    return (
        '<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        '<title>자료 미리보기</title><style>body{font-family:sans-serif;max-width:720px;margin:0 auto;padding:12px;line-height:1.5}'
        'table{width:100%;border-collapse:collapse;font-size:14px}th,td{border:1px solid #ddd;padding:6px;word-break:break-all}'
        '.c{border:1px solid #ccc;border-radius:8px;padding:10px;margin:8px 0}</style></head><body>'
        f'<h1>들어온 자료 확인</h1><p>상태: <b>{e(imp["state"])}</b> | 목적: {e(imp["purpose"])} | 올린 사람: {e(imp["actor"])}</p>'
        f'<h2>1. 발견 사항 (빈 곳 · 중복 · 충돌 · 못 읽은 파일)</h2><ul>{fitems or "<li>특이 사항 없음</li>"}</ul>'
        f'<h2>2. 표 구조 (추정 포함)</h2>{tcards or "<p>표 없음</p>"}'
        f'<h2>3. 들어온 파일 ({len(look["files"])}개)</h2><table><tr><th>파일</th><th>종류</th><th>크기</th><th>읽기</th><th>위치</th></tr>{frows}</table></body></html>'
    )
