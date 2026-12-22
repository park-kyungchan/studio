import hashlib, html, json, re
from collections import Counter, defaultdict
from studio.parse import _parse_range

_PHONE, _MONEY = re.compile(r"^01[016789][-\s]?\d{3,4}[-\s]?\d{4}$"), re.compile(r"^[₩￦]?\s*-?\d{1,3}(?:,\d{3})*(?:\s*원)?$|^-?\d+\s*원$")
_NUM, _DATE = re.compile(r"^-?\d+(?:\.\d+)?$"), re.compile(r"^\d{4}[-./]\d{1,2}[-./]\d{1,2}")
_FIND_ORDER = {"contradiction": 0, "not_read": 1, "safety_skip": 2, "duplicate_row": 3, "duplicate_file": 4, "empty": 5, "similar_row": 6}
MAX_CONTRADICTIONS, MAX_SIMILAR_ROWS, MAX_DUP_ROWS, MAX_EMPTY, MAX_DUP_FILES, MAX_NOT_READ, MAX_PAIR_CHECKS, CLIP_LEN = 200, 200, 200, 200, 200, 200, 50_000, 200

def _clip(s: str, n: int = CLIP_LEN) -> str: return s if len(s) <= n else s[:n] + "…"

def _kind(v: str, isf: bool) -> str:
    if isf: return "formula"
    if len(v) > 64: return "text"
    s = v.strip()
    return "phone" if _PHONE.match(s) else "money" if _MONEY.match(s) else "date" if _DATE.match(s) else "number" if _NUM.match(s) else "text"

def _norm(v: str, k: str = "text") -> str:
    s = re.sub(r"\s+", " ", v.strip())
    if k == "phone" or (len(s) <= 20 and _PHONE.match(s)): return re.sub(r"[-\s]", "", s)
    return re.sub(r"[₩￦원,\s]", "", s) if (k in ("money", "number") or (len(s) <= 32 and _MONEY.match(s))) else s.lower()

def _norm_key(v: str, k: str, cache: dict[tuple[str, str], str]) -> str:
    if len(v) <= 256: return _norm(v, k)
    ck = (k, v)
    if (hit := cache.get(ck)) is not None: return hit
    if len(cache) > 4096: cache.clear()
    h = "__h:" + hashlib.sha256(_norm(v, k).encode("utf-8", "replace")).hexdigest()
    cache[ck] = h
    return h

def _row_sig_and_disp(v: str, cache: dict[str, tuple[str, str]]) -> tuple[str, str]:
    if len(v) <= 256:
        s = v.strip(); return s, _clip(s)
    if (hit := cache.get(v)) is not None: return hit
    if len(cache) > 4096: cache.clear()
    s = v.strip()
    pair = ("__r:" + hashlib.sha256(s.encode("utf-8", "replace")).hexdigest(), _clip(s))
    cache[v] = pair
    return pair

def _build_col_names(by_r: dict[int, dict[int, dict]], h_rows: list[int], used_cols: list[int]) -> list[str]:
    merged_hdr: dict[tuple[int, int], str] = {}
    row_spans_all: dict[int, bool] = {}
    for r in h_rows:
        non_empty_vals, full_span, has_merge = set(), False, False
        for ci, cell in by_r[r].items():
            v = _clip(str(cell.get("v", "")).strip(), 120) if cell.get("v") not in (None, "") else ""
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
            if ci in by_r[r] and by_r[r][ci].get("v") not in (None, ""): v = _clip(str(by_r[r][ci]["v"]).strip(), 120)
            elif (r, ci) in merged_hdr: v = merged_hdr[(r, ci)]
            if v and (not parts or parts[-1] != v): parts.append(v)
        raw_names.append(" / ".join(parts) or f"col_{ci}")
    counts = Counter(raw_names)
    return [f"{nm} ({ci}열)" if counts[nm] > 1 else nm for nm, ci in zip(raw_names, used_cols)]

def analyze_import(parsed_files: list[dict], safety_notes: list[dict]) -> tuple[list[dict], list[dict]]:
    tables, findings, sha_paths, grids = [], list(safety_notes), defaultdict(list), []
    ncache: dict[tuple[str, str], str] = {}
    rcache: dict[str, tuple[str, str]] = {}
    dup_emitted, dup_omitted = 0, 0
    empty_emitted, empty_omitted = 0, 0
    not_read_emitted, not_read_omitted = 0, 0
    dup_file_emitted, dup_file_omitted = 0, 0
    def _add_not_read(f: dict):
        nonlocal not_read_emitted, not_read_omitted
        if not_read_emitted < MAX_NOT_READ: findings.append(f); not_read_emitted += 1
        else: not_read_omitted += 1
    def _add_empty(f: dict):
        nonlocal empty_emitted, empty_omitted
        if empty_emitted < MAX_EMPTY: findings.append(f); empty_emitted += 1
        else: empty_omitted += 1
    for pf in parsed_files:
        sha_paths[pf["sha256"]].append(pf["rel_path"])
        if pf["read_status"] != "read":
            if pf["read_status"] == "partially read":
                meta = pf.get("meta", {})
                label = "일부만 읽음(누락/생략 시트·상한 초과, 나머지 미읽음)" if (meta.get("missing_sheets") or meta.get("omitted_sheets")) else "일부만 읽음(상한 초과, 나머지 미읽음)"
            else:
                label = f"읽지 않음 ({pf['read_status']})"
            _add_not_read({"kind": "not_read", "is_guess": False, "summary": f"{label}: {pf['rel_path']}",
                           "detail": {"file": pf["rel_path"], "kind": pf["kind"], "status": pf["read_status"], "meta": pf["meta"]}})
        for sh in pf["sheets"]:
            try:
                by_r: dict[int, dict[int, dict]] = defaultdict(dict)
                used_set: set[int] = set()
                for c in sh["cells"]: by_r[c["r"]][c["c"]] = c; used_set.add(c["c"])
                used_cols, rows = sorted(used_set), sorted(by_r)
                h_rows, d_rows = rows[:sh["hdr"]], rows[sh["hdr"]:]
                if not d_rows or not used_cols:
                    if not sh.get("truncated"):
                        _add_empty({"kind": "empty", "is_guess": bool(sh["hdr"] > 1 and rows),
                                    "summary": f"빈 표: {pf['rel_path']} / {sh['name']}",
                                    "detail": {"file": pf["rel_path"], "sheet": sh["name"]}})
                    continue
                cols = _build_col_names(by_r, h_rows, used_cols)
                cinfo, lkeys, lkey_idxs = [], [], []
                for pos, (ci, cn) in enumerate(zip(used_cols, cols)):
                    vals = [(r, by_r[r][ci]) for r in d_rows if ci in by_r[r] and by_r[r][ci].get("v") not in (None, "")]
                    if not vals:
                        cinfo.append({"name": cn, "filled": 0.0, "kind": "empty"})
                        _add_empty({"kind": "empty", "is_guess": False, "summary": f"빈 열: {pf['rel_path']} / {sh['name']} / {cn}", "detail": {"file": pf["rel_path"], "sheet": sh["name"], "column": cn}})
                        continue
                    ks = {_kind(str(c["v"]), c["isf"]) for _, c in vals}; kg = next(iter(ks)) if len(ks) == 1 else "mixed"
                    ns = [_norm_key(str(c["v"]), kg, ncache) for _, c in vals]
                    uniq_n = len(set(ns)); uniq, filled = uniq_n / len(ns), round(len(vals) / len(d_rows), 2)
                    cinfo.append({"name": cn, "filled": filled, "kind": kg, "unique": round(uniq, 2)})
                    max_vlen = max(len(str(c["v"])) for _, c in vals)
                    if filled >= 0.7 and uniq >= 0.6 and kg in ("text", "phone") and uniq_n >= 2 and max_vlen <= 200:
                        lkeys.append(cn); lkey_idxs.append(pos)
                tables.append({"rel_path": pf["rel_path"], "sheet_name": sh["name"], "row_count": len(d_rows), "header_row_count": sh["hdr"],
                               "columns": cinfo, "likely_keys": lkeys, "truncated": bool(sh.get("truncated", False))})
                dup_groups: dict[tuple, list] = {}
                recs = []
                for r in d_rows:
                    raw_row = []
                    sig_row = []
                    has_any = False
                    for ci in used_cols:
                        cell = by_r[r].get(ci)
                        if cell is not None and cell.get("v") is not None:
                            sv = str(cell["v"])
                            kv, disp = _row_sig_and_disp(sv, rcache)
                            if kv: has_any = True
                            nk = _norm_key(sv, "text", ncache) if kv else ""
                            raw_row.append((nk, disp))
                            sig_row.append((kv, _row_sig_and_disp(str(cell["f"]), rcache)[0] if cell.get("isf") and cell.get("f") else ""))
                        else:
                            raw_row.append(("", ""))
                            sig_row.append(("", ""))
                    if has_any:
                        sig_t = tuple(sig_row)
                        if sig_t in dup_groups:
                            grp = dup_groups[sig_t]; grp[1] += 1
                            if len(grp[2]) < 5: grp[2].append(r)
                        else:
                            dup_groups[sig_t] = [r, 1, [r]]
                        recs.append((r, raw_row))
                for first_r, cnt, rlist in dup_groups.values():
                    if cnt > 1:
                        if dup_emitted < MAX_DUP_ROWS:
                            more = f" 외 {cnt - len(rlist)}행" if cnt > len(rlist) else ""
                            rtxt = ", ".join(f"{x}행" for x in rlist)
                            findings.append({"kind": "duplicate_row", "is_guess": False, "summary": f"중복 행: {pf['rel_path']} / {sh['name']} ({rtxt}{more})",
                                             "detail": {"file": pf["rel_path"], "sheet": sh["name"], "rows": rlist, "count": cnt}})
                            dup_emitted += 1
                        else: dup_omitted += 1
                grids.append({"file": pf["rel_path"], "sheet": sh["name"], "cols": cols, "col_pos": {cn: i for i, cn in enumerate(cols)}, "keys": lkeys, "key_idxs": lkey_idxs, "rows": recs})
            except Exception as exc:
                _add_not_read({"kind": "not_read", "is_guess": False, "summary": f"분석 실패 건너뜀: {pf['rel_path']} / {sh.get('name', '')}",
                               "detail": {"file": pf["rel_path"], "sheet": sh.get("name", ""), "error": f"{type(exc).__name__}: {exc}"}})
    for sha, ps in sha_paths.items():
        if len(ps) > 1:
            if dup_file_emitted < MAX_DUP_FILES:
                findings.append({"kind": "duplicate_file", "is_guess": False, "summary": f"내용이 같은 파일: {', '.join(ps)}", "detail": {"files": ps, "sha256": sha}})
                dup_file_emitted += 1
            else: dup_file_omitted += 1

    contra_emitted, contra_omitted = 0, 0
    sim_emitted, sim_omitted = 0, 0
    pairs_checked, pairs_omitted = 0, 0
    def _add_contra(kc: str, kval: str, col: str, l_info: dict, r_info: dict, extra: int = 0):
        nonlocal contra_emitted, contra_omitted
        if contra_emitted < MAX_CONTRADICTIONS:
            suffix = f" 외 {extra}건" if extra > 0 else ""
            findings.append({"kind": "contradiction", "is_guess": True,
                             "summary": f"값 충돌(추정, {kc}={kval}, {col}): {l_info['file']} {l_info['row']}행({l_info['value']}) vs {r_info['file']} {r_info['row']}행({r_info['value']}){suffix}",
                             "detail": {"key": kc, "key_value": kval, "column": col, "left": l_info, "right": r_info, **({"extra_pairs": extra} if extra > 0 else {})}})
            contra_emitted += 1
        else:
            contra_omitted += 1

    idx_cache: dict[tuple[int, int], dict[str, dict]] = {}
    def _get_index(ti: int, kidx: int) -> dict[str, dict]:
        ck = (ti, kidx)
        if (hit := idx_cache.get(ck)) is not None: return hit
        tbl = grids[ti]
        ncols = len(tbl["cols"])
        idx: dict[str, dict] = {}
        for rn, row in tbl["rows"]:
            nk, dk = row[kidx]
            if not nk: continue
            entry = idx.get(nk)
            if entry is None:
                entry = {"count": 0, "first_row": rn, "disp": dk, "cols": [([], 0, {}, 0) for _ in range(ncols)]}
                idx[nk] = entry
            entry["count"] += 1
            ecols = entry["cols"]
            for ci in range(ncols):
                if ci == kidx: continue
                nv, dv = row[ci]
                if not nv: continue
                samples, n_cnt, vcounts, other = ecols[ci]
                if len(samples) < 2 and all(x[0] != nv for x in samples):
                    samples.append((nv, rn, dv))
                n_cnt += 1
                if nv in vcounts: vcounts[nv] += 1
                elif len(vcounts) < 64: vcounts[nv] = 1
                else: other += 1
                ecols[ci] = (samples, n_cnt, vcounts, other)
        idx_cache[ck] = idx
        return idx

    for i, t1 in enumerate(grids):
        if t1["key_idxs"]:
            ki, kc = t1["key_idxs"][0], t1["keys"][0]
            idx_self = _get_index(i, ki)
            for entry in idx_self.values():
                if entry["count"] < 2: continue
                for ci in range(len(t1["cols"])):
                    if ci == ki: continue
                    samples, n_cnt, vcounts, other = entry["cols"][ci]
                    if len(samples) >= 2:
                        (_, r1, v1), (_, r2, v2) = samples[0], samples[1]
                        same = sum(c * (c - 1) // 2 for c in vcounts.values())
                        tot_p = n_cnt * (n_cnt - 1) // 2
                        conflicts = (tot_p - same) if other == 0 else max(1, tot_p - same - other * (other - 1) // 2)
                        _add_contra(kc, entry["disp"], t1["cols"][ci],
                                    {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": v1},
                                    {"file": t1["file"], "sheet": t1["sheet"], "row": r2, "value": v2},
                                    extra=max(0, conflicts - 1))
        for j in range(i + 1, len(grids)):
            t2 = grids[j]
            if pairs_checked >= MAX_PAIR_CHECKS:
                pairs_omitted += 1
                continue
            try:
                scols = [c for c in t1["cols"] if c in t2["col_pos"]]
                jkeys = [k for k in t1["keys"] if k in t2["col_pos"]] or [k for k in t2["keys"] if k in t1["col_pos"]]
                if not jkeys: continue
                pairs_checked += 1
                kc, k1, k2 = jkeys[0], t1["col_pos"][jkeys[0]], t2["col_pos"][jkeys[0]]
                idx1, idx2 = _get_index(i, k1), _get_index(j, k2)
                if contra_emitted >= MAX_CONTRADICTIONS and sim_emitted >= MAX_SIMILAR_ROWS:
                    if not idx1.keys().isdisjoint(idx2.keys()): sim_omitted += 1
                    continue
                cmp_cols = [(col, t1["col_pos"][col], t2["col_pos"][col]) for col in scols if col != kc]
                sim_count, sim_samples = 0, []
                for nk, e2 in idx2.items():
                    e1 = idx1.get(nk)
                    if e1 is None: continue
                    pairs = e1["count"] * e2["count"]
                    sim_count += pairs
                    if len(sim_samples) < 10:
                        sim_samples.append({"value": e2["disp"], "left_row": e1["first_row"], "right_row": e2["first_row"]})
                    for col, c1, c2 in cmp_cols:
                        s1, n1, vc1, o1 = e1["cols"][c1]
                        s2, n2, vc2, o2 = e2["cols"][c2]
                        if not s1 or not s2: continue
                        diff = next(((a, b) for a in s1 for b in s2 if a[0] != b[0]), None)
                        if diff is not None:
                            (_, r1, v1), (_, r2, v2) = diff
                            same = sum(cnt1 * vc2.get(v, 0) for v, cnt1 in vc1.items())
                            tot_p = n1 * n2
                            conflicts = (tot_p - same) if (o1 == 0 and o2 == 0) else max(1, tot_p - same - o1 * o2)
                            _add_contra(kc, e2["disp"], col,
                                        {"file": t1["file"], "sheet": t1["sheet"], "row": r1, "value": v1},
                                        {"file": t2["file"], "sheet": t2["sheet"], "row": r2, "value": v2},
                                        extra=max(0, conflicts - 1))
                if sim_count:
                    if sim_emitted < MAX_SIMILAR_ROWS:
                        sample = ", ".join(f"{p['value']} {p['left_row']}행↔{p['right_row']}행" for p in sim_samples[:3])
                        more = f" 외 {sim_count - min(3, len(sim_samples))}건" if sim_count > min(3, len(sim_samples)) else ""
                        findings.append({"kind": "similar_row", "is_guess": True,
                                         "summary": f"비슷한 행(추정, {kc} 기준 {sim_count}건): {t1['file']} ↔ {t2['file']} ({sample}{more})",
                                         "detail": {"key": kc, "count": sim_count, "left": {"file": t1["file"], "sheet": t1["sheet"]}, "right": {"file": t2["file"], "sheet": t2["sheet"]}, "samples": sim_samples}})
                        sim_emitted += 1
                    else:
                        sim_omitted += 1
            except Exception as exc:
                _add_not_read({"kind": "not_read", "is_guess": False, "summary": f"교차 분석 실패 건너뜀: {t1['file']} ↔ {t2['file']}",
                               "detail": {"left": t1["file"], "right": t2["file"], "error": f"{type(exc).__name__}: {exc}"}})

    if contra_omitted:
        findings.append({"kind": "contradiction", "is_guess": True, "summary": f"값 충돌 추가 {contra_omitted}건 생략(상한 {MAX_CONTRADICTIONS}건 초과)", "detail": {"omitted": contra_omitted, "limit": MAX_CONTRADICTIONS}})
    if sim_omitted:
        findings.append({"kind": "similar_row", "is_guess": True, "summary": f"비슷한 행 추가 {sim_omitted}건 생략(상한 {MAX_SIMILAR_ROWS}건 초과)", "detail": {"omitted": sim_omitted, "limit": MAX_SIMILAR_ROWS}})
    if pairs_omitted:
        findings.append({"kind": "similar_row", "is_guess": True, "summary": f"표 간 교차 비교 추가 {pairs_omitted}쌍 생략(상한 {MAX_PAIR_CHECKS}쌍 초과)", "detail": {"omitted_pairs": pairs_omitted, "limit": MAX_PAIR_CHECKS}})
    if dup_omitted:
        findings.append({"kind": "duplicate_row", "is_guess": False, "summary": f"중복 행 추가 {dup_omitted}건 생략(상한 {MAX_DUP_ROWS}건 초과)", "detail": {"omitted": dup_omitted, "limit": MAX_DUP_ROWS}})
    if empty_omitted:
        findings.append({"kind": "empty", "is_guess": False, "summary": f"빈 표·빈 열 추가 {empty_omitted}건 생략(상한 {MAX_EMPTY}건 초과)", "detail": {"omitted": empty_omitted, "limit": MAX_EMPTY}})
    if dup_file_omitted:
        findings.append({"kind": "duplicate_file", "is_guess": False, "summary": f"중복 파일 추가 {dup_file_omitted}건 생략(상한 {MAX_DUP_FILES}건 초과)", "detail": {"omitted": dup_file_omitted, "limit": MAX_DUP_FILES}})
    if not_read_omitted:
        findings.append({"kind": "not_read", "is_guess": False, "summary": f"읽지 않음·일부 읽음 항목 추가 {not_read_omitted}건 생략(상한 {MAX_NOT_READ}건 초과)", "detail": {"omitted": not_read_omitted, "limit": MAX_NOT_READ}})
    findings.sort(key=lambda f: _FIND_ORDER.get(f["kind"], 99))
    return tables, findings

def ask_import(conn, import_id: str, question: str, max_chars: int = 16000) -> dict:
    toks, cands = [t.lower() for t in re.findall(r"[0-9A-Za-z가-힣]{2,}", question)], []
    cell_sql = (
        "SELECT f.rel_path, s.sheet_name, c.row_num, string_agg("
        "CASE WHEN c.is_formula AND c.formula IS NOT NULL AND COALESCE(c.raw_value,'') <> '' AND c.raw_value <> c.formula "
        "THEN c.raw_value || ' (' || c.formula || ')' ELSE COALESCE(c.raw_value, c.formula, '') END, "
        "' | ' ORDER BY c.col_num) "
        "FROM raw.cell c JOIN raw.sheet s ON s.id=c.sheet_id JOIN raw.file f ON f.id=s.file_id "
        "WHERE c.import_id=$1 GROUP BY f.rel_path, s.sheet_name, c.row_num ORDER BY f.rel_path, s.sheet_name, c.row_num"
    )
    for rel, sh, rn, txt in conn.query(cell_sql, [import_id]):
        t = (txt or "")[:2000]
        cands.append((sum(2 for tk in toks if tk in t.lower()) + sum(1 for tk in toks if tk in rel.lower()), {"file": rel, "sheet": sh, "row": rn, "text": t}))
    for rel, seq, tm, snd, body in conn.query("SELECT f.rel_path, m.seq, m.sent_at_text, m.sender, m.body FROM raw.chat_message m JOIN raw.file f ON f.id=m.file_id WHERE m.import_id=$1 ORDER BY f.rel_path, m.seq", [import_id]):
        txt = f"[{tm}] {snd}: {body}"[:2000]; cands.append((sum(2 for t in toks if t in txt.lower()), {"file": rel, "sheet": "chat", "row": seq, "text": txt}))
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
