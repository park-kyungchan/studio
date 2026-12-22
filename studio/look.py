import html, json, re
from collections import Counter, defaultdict
from studio.parse import _parse_range

_PHONE, _MONEY = re.compile(r"^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$"), re.compile(r"^[₩￦]?\s*-?\d{1,3}(?:,\d{3})*(?:\s*원)?$|^-?\d+\s*원$")
_NUM, _DATE = re.compile(r"^-?\d+(?:\.\d+)?$"), re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}")
_FIND_ORDER = {"contradiction": 0, "not_read": 1, "safety_skip": 2, "duplicate_row": 3, "duplicate_file": 4, "empty": 5, "similar_row": 6}

def _kind(v: str, isf: bool) -> str:
    if isf: return "formula"
    s = v.strip()
    return "phone" if _PHONE.match(s) else "money" if _MONEY.match(s) else "date" if _DATE.match(s) else "number" if _NUM.match(s) else "text"

def _norm(v: str, k: str = "text") -> str:
    s = re.sub(r"\s+", " ", v.strip())
    if k == "phone" or _PHONE.match(s): return re.sub(r"[-\s]", "", s)
    return re.sub(r"[₩￦원,\s]", "", s) if (k in ("money", "number") or _MONEY.match(s)) else s.lower()

def _build_col_names(by_r: dict[int, dict[int, dict]], h_rows: list[int], used_cols: list[int]) -> list[str]:
    merged_hdr: dict[tuple[int, int], str] = {}
    row_spans_all: dict[int, bool] = {}
    for r in h_rows:
        non_empty_vals, full_span, has_merge = set(), False, False
        for ci, cell in by_r[r].items():
            v = str(cell.get("v", "")).strip() if cell.get("v") not in (None, "") else ""
            if v: non_empty_vals.add(v)
            if v and cell.get("mr") and (box := _parse_range(cell["mr"])):
                has_merge = True
                r1, c1, r2, c2 = box
                if c1 <= used_cols[0] and c2 >= used_cols[-1] and len(used_cols) > 1: full_span = True
                for hr in h_rows:
                    if r1 <= hr <= r2:
                        for hc in used_cols:
                            if c1 <= hc <= c2: merged_hdr.setdefault((hr, hc), v)
        row_spans_all[r] = len(h_rows) > 1 and len(non_empty_vals) == 1 and (full_span or (r == h_rows[0] and not has_merge))
    active_h = [r for r in h_rows if not row_spans_all.get(r)] or h_rows
    raw_names = []
    for ci in used_cols:
        parts: list[str] = []
        for r in active_h:
            v = ""
            if ci in by_r[r] and by_r[r][ci].get("v") not in (None, ""): v = str(by_r[r][ci]["v"]).strip()
            elif (r, ci) in merged_hdr: v = merged_hdr[(r, ci)]
            if v and (not parts or parts[-1] != v): parts.append(v)
        raw_names.append(" / ".join(parts) or f"col_{ci}")
    counts = Counter(raw_names)
    return [f"{nm} ({ci}열)" if counts[nm] > 1 else nm for nm, ci in zip(raw_names, used_cols)]

def analyze_import(parsed_files: list[dict], safety_notes: list[dict]) -> tuple[list[dict], list[dict]]:
    tables, findings, sha_paths, grids = [], list(safety_notes), defaultdict(list), []
    for pf in parsed_files:
        sha_paths[pf["sha256"]].append(pf["rel_path"])
        if pf["read_status"] != "read":
            label = "일부만 읽음(상한 초과, 나머지 미읽음)" if pf["read_status"] == "partially read" else f"읽지 않음 ({pf['read_status']})"
            findings.append({"kind": "not_read", "is_guess": False, "summary": f"{label}: {pf['rel_path']}",
                             "detail": {"file": pf["rel_path"], "kind": pf["kind"], "status": pf["read_status"], "meta": pf["meta"]}})
        for sh in pf["sheets"]:
            by_r: dict[int, dict[int, dict]] = defaultdict(dict)
            used_set: set[int] = set()
            for c in sh["cells"]: by_r[c["r"]][c["c"]] = c; used_set.add(c["c"])
            used_cols, rows = sorted(used_set), sorted(by_r)
            h_rows, d_rows = rows[:sh["hdr"]], rows[sh["hdr"]:]
            if not d_rows or not used_cols:
                findings.append({"kind": "empty", "is_guess": False, "summary": f"빈 표: {pf['rel_path']} / {sh['name']}", "detail": {"file": pf["rel_path"], "sheet": sh["name"]}}); continue
            cols = _build_col_names(by_r, h_rows, used_cols)
            cinfo, lkeys, lkey_idxs = [], [], []
            for pos, (ci, cn) in enumerate(zip(used_cols, cols)):
                vals = [(r, by_r[r][ci]) for r in d_rows if ci in by_r[r] and by_r[r][ci].get("v") not in (None, "")]
                if not vals:
                    cinfo.append({"name": cn, "filled": 0.0, "kind": "empty"})
                    findings.append({"kind": "empty", "is_guess": False, "summary": f"빈 열: {pf['rel_path']} / {sh['name']} / {cn}", "detail": {"file": pf["rel_path"], "sheet": sh["name"], "column": cn}}); continue
                ks = {_kind(str(c["v"]), c["isf"]) for _, c in vals}; kg = next(iter(ks)) if len(ks) == 1 else "mixed"
                ns = [_norm(str(c["v"]), kg) for _, c in vals]; uniq, filled = len(set(ns)) / len(ns), round(len(vals) / len(d_rows), 2)
                cinfo.append({"name": cn, "filled": filled, "kind": kg, "unique": round(uniq, 2)})
                if filled >= 0.7 and uniq >= 0.6 and kg in ("text", "phone") and len(set(ns)) >= 2:
                    lkeys.append(cn); lkey_idxs.append(pos)
            tables.append({"rel_path": pf["rel_path"], "sheet_name": sh["name"], "row_count": len(d_rows), "header_row_count": sh["hdr"],
                           "columns": cinfo, "likely_keys": lkeys, "truncated": bool(sh.get("truncated", False))})
            seen, recs = {}, []
            for r in d_rows:
                vals = tuple(str(by_r[r][ci]["v"]).strip() if ci in by_r[r] and by_r[r][ci].get("v") is not None else "" for ci in used_cols)
                if any(vals):
                    if vals in seen:
                        findings.append({"kind": "duplicate_row", "is_guess": False, "summary": f"중복 행: {pf['rel_path']} / {sh['name']} ({seen[vals]}행, {r}행)", "detail": {"file": pf["rel_path"], "sheet": sh["name"], "rows": [seen[vals], r]}})
                    else: seen[vals] = r
                    recs.append((r, vals))
            grids.append({"file": pf["rel_path"], "sheet": sh["name"], "cols": cols, "col_pos": {cn: i for i, cn in enumerate(cols)}, "keys": lkeys, "key_idxs": lkey_idxs, "rows": recs})
    for sha, ps in sha_paths.items():
        if len(ps) > 1: findings.append({"kind": "duplicate_file", "is_guess": False, "summary": f"내용이 같은 파일: {', '.join(ps)}", "detail": {"files": ps, "sha256": sha}})
    for i, t1 in enumerate(grids):
        if t1["key_idxs"]:
            ki, kc, sk = t1["key_idxs"][0], t1["keys"][0], {}
            for r1, vals1 in t1["rows"]:
                v = vals1[ki]
                if not v: continue
                nv = _norm(v)
                if nv in sk:
                    pr, pvals = sk[nv]
                    for idx, col in enumerate(t1["cols"]):
                        if idx == ki: continue
                        a, b = pvals[idx], vals1[idx]
                        if a and b and _norm(a) != _norm(b):
                            findings.append({"kind": "contradiction", "is_guess": True, "summary": f"값 충돌(추정, {kc}={v}, {col}): {t1['file']} {pr}행({a}) vs {t1['file']} {r1}행({b})",
                                             "detail": {"key": kc, "key_value": v, "column": col, "left": {"file": t1["file"], "sheet": t1["sheet"], "row": pr, "value": a}, "right": {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": b}}})
                else: sk[nv] = (r1, vals1)
        for t2 in grids[i + 1:]:
            scols = [c for c in t1["cols"] if c in t2["col_pos"]]
            jkeys = [k for k in t1["keys"] if k in t2["col_pos"]] or [k for k in t2["keys"] if k in t1["col_pos"]]
            if not jkeys: continue
            kc, k1, k2 = jkeys[0], t1["col_pos"][jkeys[0]], t2["col_pos"][jkeys[0]]
            idx1 = defaultdict(list)
            for r1, vals1 in t1["rows"]:
                if vals1[k1]: idx1[_norm(vals1[k1])].append((r1, vals1))
            sim_pairs = []
            for r2, vals2 in t2["rows"]:
                v2 = vals2[k2]
                for r1, vals1 in idx1.get(_norm(v2), []) if v2 else []:
                    sim_pairs.append({"value": v2, "left_row": r1, "right_row": r2})
                    for col in scols:
                        if col == kc: continue
                        a, b = vals1[t1["col_pos"][col]], vals2[t2["col_pos"][col]]
                        if a and b and _norm(a) != _norm(b):
                            findings.append({"kind": "contradiction", "is_guess": True, "summary": f"값 충돌(추정, {kc}={v2}, {col}): {t1['file']} {r1}행({a}) vs {t2['file']} {r2}행({b})",
                                             "detail": {"key": kc, "key_value": v2, "column": col, "left": {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": a}, "right": {"file": t2["file"], "sheet": t2["sheet"], "row": r2, "value": b}}})
            if sim_pairs:
                sample = ", ".join(f"{p['value']} {p['left_row']}행↔{p['right_row']}행" for p in sim_pairs[:3])
                more = f" 외 {len(sim_pairs) - 3}건" if len(sim_pairs) > 3 else ""
                findings.append({"kind": "similar_row", "is_guess": True,
                                 "summary": f"비슷한 행(추정, {kc} 기준 {len(sim_pairs)}건): {t1['file']} ↔ {t2['file']} ({sample}{more})",
                                 "detail": {"key": kc, "count": len(sim_pairs), "left": {"file": t1["file"], "sheet": t1["sheet"]}, "right": {"file": t2["file"], "sheet": t2["sheet"]}, "samples": sim_pairs[:10]}})
    findings.sort(key=lambda f: _FIND_ORDER.get(f["kind"], 99))
    return tables, findings

def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    toks, cands = [t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)], []
    for rel, sh, rn, txt in conn.query("SELECT f.rel_path, s.sheet_name, c.row_num, string_agg(COALESCE(c.raw_value,''), ' | ' ORDER BY c.col_num) FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id WHERE c.import_id=$1 GROUP BY f.rel_path, s.sheet_name, c.row_num ORDER BY f.rel_path, s.sheet_name, c.row_num", [import_id]):
        cands.append((sum(2 for t in toks if t in (txt or "").lower()) + sum(1 for t in toks if t in rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": txt}))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path, m.seq, m.sent_at_text, m.sender, m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path, m.seq", [import_id]):
        txt = f"[{tm}] {snd}: {body}"; cands.append((sum(2 for t in toks if t in txt.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": txt}))
    for rel, kind, ext_txt in conn.query("SELECT rel_path, kind, extracted_text FROM raw.file WHERE import_id=$1 AND extracted_text IS NOT NULL ORDER BY rel_path", [import_id]):
        for lno, ln in enumerate(ext_txt.splitlines(), 1):
            s = ln.strip()
            if s: cands.append((sum(2 for t in toks if t in s.lower()) + sum(1 for t in toks if t in rel.lower()), {"file": rel, "sheet": kind, "row": lno, "text": s[:1000]}))
    cands.sort(key=lambda x: (-x[0], x[1]["file"], x[1]["row"]))
    raw_finds = conn.query("SELECT kind, is_guess, summary FROM raw.v_look_findings WHERE import_id=$1 ORDER BY id LIMIT 16", [import_id])
    more_finds = len(raw_finds) > 15
    finds = [{"kind": r[0], "is_guess": r[1], "summary": r[2]} for r in raw_finds[:15]]
    res, budget = {"import_id": import_id, "question": question, "mode": "raw_unmodeled", "model_called": False, "evidence": [], "findings": [], "truncated": more_finds}, max(256, max_chars)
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
    pl = lambda s: "있음" if s == "present" else ("미확인" if s == "unchecked" else "-")
    frows = "".join(f"<tr><td>{e(f['rel_path'])}</td><td>{e(f['kind'])}</td><td>{e(f['size_bytes'])}B</td><td>{e(f['read_status'])}</td><td>{pl(f['place_status'])}</td></tr>" for f in look["files"])
    rc_txt = lambda t: f"{e(t['row_count'])} 이상(일부만 읽음)" if t.get("truncated") else e(t["row_count"])
    tcards = "".join(f"<div class=\"c\"><b>{e(t['rel_path'])}</b> / {e(t['sheet_name'])} (행 {rc_txt(t)}, 머리글 {e(t['header_row_count'])}행 추정)<br>예상 기준열(추정): {e(', '.join(t['likely_keys']) or '없음')}<ul>" + "".join(f"<li>{e(c['name'])}: 채움 {int(c['filled']*100)}%, 종류 추정({e(c['kind'])})</li>" for c in t["columns"]) + "</ul></div>" for t in look["tables"])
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
