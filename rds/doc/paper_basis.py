"""PaperBasis compiler, candidate staging, semantic firewall & 2-round review budget (`rds.doc.paper_basis`)."""
from __future__ import annotations
import hashlib, json, os, re, shutil, sys, zipfile
from pathlib import Path
from typing import Any
sys.dont_write_bytecode = True
import rds.doc.hygiene as doc_hygiene, rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs, rds.kernel.state as kstate, rds.kernel.workspace as kws
import rds.solve.audit as solve_audit, rds.solve.symbolic as solve_symbolic
MAX_SELF_REVIEW_ROUNDS: int = 2
VALID_GRANT_SCOPES = frozenset({"wave1", "body", "promote", "copyedit"})
VALID_PLACEMENTS = frozenset({"main", "appendix", "reserve", "excluded"})
_EXCLUDED_TEX_DIRS = tex_parse.EXCLUDED_TEX_DIRS | frozenset({".rds", ".gate_cache", "reviews", "review_out", "build"})
_APPENDIX_SPLIT_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_LEAN_CLAIM_RE = re.compile(r"\b(?:machine[- ]checked|formally\s+(?:verified|proved|proven)|verified\s+in\s+Lean\s*4?|Lean\s*4?\s+proof)\b", re.I)
_POS_WIN_RE = re.compile(r"\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))\b", re.I)
_NEGATED_WIN_RE = re.compile(
    r"\b(?:not\s+the\s+case\s+that|not|no|never|without|neither|fails?\s+to|did\s+not|does\s+not|do\s+not|cannot)\b"
    r"[^.!?]{0,45}\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))", re.I,
)
_AD_HOC_CLASS_MACRO_RE = re.compile(r"\\mathcal\{[A-Z]\}_\{(?:0|>0|<0|\\infty|[+-]?\d+)\}|\\mathcal\{U\}_\{[^}]+\}|\\mathcal\{U\}_[0-9A-Za-z]")
_PROTOCOL_DISCLAIMER_RE = re.compile(r"(?:\bseed\s+\d+\b|无验证集|\b(?:no|without)\s+(?:held[- ]out\s+)?validation(?:\s+set)?\b|\bexploratory\s+only\b)", re.I)
_DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_clip = lambda v, n: ((s[0 : n - 1] + "…") if len(s := " ".join(str(v or "").split())) > n else s)
_sha64_obj = lambda obj: kfs.sha256_json(obj)
_sha16_obj = lambda obj: kfs.sha256_json(obj)[0:16]
_questions_path = lambda pdir: pdir / ".rds" / "user_questions.jsonl"
_basis_path = lambda pdir: pdir / ".rds" / "paper_basis.json"
_grant_path = lambda pdir: pdir / ".rds" / "human_grant.json"
def _first_nonempty_line(path: Path, limit: int = 140) -> str:
    if not path.is_file():
        return ""
    return next((s[0:limit] for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if len(s := ln.strip().lstrip("#>-* ").strip()) >= 6), "")
def _resolve_roots(target: Path | None = None) -> tuple[Path, Path]:
    ws = kws.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    if target is not None:
        tp = target.expanduser().resolve()
        return root, (tp.parent if tp.is_file() else tp)
    return root, (Path(ws["paper_dir"]).resolve() if ws.get("paper_dir") else ((root / "paper") if (root / "paper").is_dir() else root))
def check_basis_terminology_and_scope(basis: dict[str, Any], mv: dict[str, Any]) -> tuple[list[str], list[str]]:
    if not (expanded := str(mv.get("expanded") or "")):
        return [], []
    tmap = basis.get("standard_terminology_map") if isinstance(basis.get("standard_terminology_map"), dict) else {}
    allowed = set(basis.get("registered_macros") or [])
    errors = [f"NON-STANDARD-COINAGE: `{b}` -> `{s}`" for b, s in tmap.items() if b and b in expanded]
    errors.extend(f"UNREGISTERED-CLASS-CODE: `{m.group(0)}`" for m in _AD_HOC_CLASS_MACRO_RE.finditer(expanded) if m.group(0) not in allowed)
    errors.extend(
        f"QUARANTINED-EXTERNAL-PREMISE: `{q}`" for q in (str(x).strip() for x in (basis.get("external_quarantine") or []) if str(x).strip())
        if re.search(rf"(?:proved\s+by|as\s+established\s+in|by\s+Theorem)[^.\n]{{0,60}}{re.escape(q)}", expanded, re.I)
    )
    if basis.get("single_home_scope", True):
        zones = (("Abstract", r"\\begin\{abstract\}(.*?)\\end\{abstract\}"), ("Conclusion", r"\\section\*?\{(?:Conclusion|Discussion)[^}]*\}(.*?)(?:\\section|\\appendix|$)"))
        for zn, pat in zones:
            if (m := re.search(pat, expanded, re.S | re.I)) and _PROTOCOL_DISCLAIMER_RE.search(m.group(1)):
                errors.append(f"SINGLE-HOME-SCOPE-BREACH: caveat leaked into {zn}")
    return errors, []
def render_cocreation_card(basis: dict[str, Any], *, open_qs: list[dict[str, Any]] | None = None) -> str:
    pl, n5 = basis.get("placement") or {}, 5
    return "\n".join([
        f"### 论文共创决策卡（card@{basis.get('card_rev', 1)}）",
        f"- **核心主命题（Thesis）**：{_clip(basis.get('thesis'), 120) or '待选定'} | **靶子**：{_clip(basis.get('abt_foil'), 100) or '待选定'}",
        f"- **主干（{len(pl.get('main') or [])}）**：{', '.join((pl.get('main') or [])[0:n5]) or '未选定'} · 附录 `{len(pl.get('appendix') or [])}` · 留存 `{len(pl.get('reserve') or [])}`",
        *([f"- **优先回答**：`{open_qs[0]['id']}` {_clip(open_qs[0]['question'], 90)}"] if open_qs else []),
    ]) + "\n"
render_blueprint_md = lambda basis: "\n".join([
    f"# Paper Blueprint — {basis.get('project_name', 'Manuscript')}",
    f"<!-- rds:paper_basis_sha={basis.get('basis_sha16', '')} evidence_sha={basis.get('evidence_sha16', '')} -->",
    f"- **Thesis**: {basis.get('thesis') or 'TBD'} | **Foil**: {basis.get('abt_foil') or 'TBD'}",
    *[f"- **`{c['id']}`**: {c['headline']}" for c in (basis.get("claims") or [])],
    f"- **Main**: {', '.join((basis.get('placement') or {}).get('main') or []) or 'none'} | "
    f"**Appendix**: {', '.join((basis.get('placement') or {}).get('appendix') or []) or 'none'}",
]) + "\n"
render_next_md = lambda basis, grant, open_qs: "\n".join([
    f"# RDS Paper Cockpit State (basis={basis.get('basis_sha16', '')})",
    f"- Grant: `{str((grant or {}).get('scope') or 'none') if (grant and grant.get('basis_sha16') == basis.get('basis_sha16')) else 'none'}` | Open Qs: `{len(open_qs)}`",
    f"- Thesis: {_clip(basis.get('thesis'), 120)} | Main: {', '.join(((basis.get('placement') or {}).get('main') or [])[0:5]) or 'none'}",
    *([f"- BLOCKING STEP 0: Answer `{open_qs[0]['id']}`: {_clip(open_qs[0]['question'], 100)}"] if open_qs else []),
]) + "\n"
render_semantic_ir_markdown = lambda pack: "\n".join([
    f"# Research Summary & Semantic IR — {pack['basis'].get('project_name', 'Project')}",
    f"<!-- rds:basis={pack['basis'].get('basis_sha16', '')} evidence={pack['basis'].get('evidence_sha16', '')} -->",
    f"> **Thesis**: {pack['basis'].get('thesis') or '(unset)'} (Review budget: `{pack['review_budget']['rounds_used']}/{pack['review_budget']['max_rounds']}`).",
    *[f"- **`{c.get('id')}`**: {c.get('headline')}" for c in (pack["basis"].get("claims") or [])[0:8] if isinstance(c, dict)],
    f"- **Main**: {', '.join((pack['basis'].get('placement') or {}).get('main') or []) or 'none'} | **Lean**: `{(pack['basis'].get('lean_audit') or {}).get('tier')}`",
]) + "\n"
def add_user_question(paper_dir: Path, question: str) -> dict[str, Any]:
    if not (q := " ".join((question or "").split()).strip()):
        raise ValueError("question text must be non-empty")
    qpath = _questions_path(paper_dir)
    max_n = max((int(m.group(1)) for r in kfs.read_jsonl(qpath) if (m := re.search(r"(\d+)$", str(r.get("id") or "")))), default=0)
    rec = {"id": f"Q{max_n + 1:02d}", "question": q, "status": "open", "created_at": kfs.utc_now(), "answer": ""}
    kfs.append_jsonl(qpath, rec)
    return rec
def resolve_user_question(paper_dir: Path, qid: str, answer_summary: str) -> dict[str, Any]:
    qpath = _questions_path(paper_dir)
    rows, tid, updated = kfs.read_jsonl(qpath), ("" if (qid or "").strip() == "latest" else (qid or "").strip()), None
    for r in (rows if tid else list(reversed(rows))):
        if (tid and r.get("id") == tid) or (not tid and r.get("status") == "open"):
            r["status"], r["answer"], r["answered_at"] = "answered", " ".join((answer_summary or "").split()).strip() or "answered", kfs.utc_now()
            updated = r
            break
    if updated is None:
        raise ValueError(f"no matching open question found for {qid!r}")
    kfs.atomic_write_text(qpath, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    return updated
def open_user_questions(paper_dir: Path, *, project_root: Path | None = None) -> list[dict[str, Any]]:
    rows = list(kfs.read_jsonl(_questions_path(paper_dir)))
    if project_root is not None and project_root != paper_dir:
        seen = {str(r.get("id") or "") for r in rows}
        rows.extend(r for r in kfs.read_jsonl(_questions_path(project_root)) if str(r.get("id") or "") not in seen)
    return [r for r in rows if r.get("status") == "open"]
def _collect_tex_files(paper_dir: Path) -> list[Path]:
    return [
        p for p in (sorted(paper_dir.rglob("*.tex")) if paper_dir.is_dir() else [])
        if not (_EXCLUDED_TEX_DIRS & set((rel := p.relative_to(paper_dir)).parts)) and not p.name.endswith("_zh.tex") and "sections_zh" not in rel.parts
    ]
def canonical_tex_digest(paper_dir: Path) -> str:
    h, n16 = hashlib.sha256(), 16
    for p in _collect_tex_files(paper_dir):
        h.update(p.relative_to(paper_dir).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[0:n16]
def build_manuscript_view(paper_dir: Path) -> dict[str, Any]:
    if not (texs := _collect_tex_files(paper_dir)):
        return {"expanded": "", "main_body": "", "appendix_body": "", "words_main": 0, "sections_main": [], "files": [], "abstract": {"present": False}}
    root_tex, seen = tex_parse.resolve_main_tex(paper_dir, require_doc_root=True), set()
    if root_tex is not None:
        expanded = tex_parse.expand_tex_inputs(
            root_tex, root_dir=paper_dir, loaded=seen, strip_comments=True, mask_macros=True,
            strip_comment_envs=True, preserve_verbatim=True, exclude_dirs=_EXCLUDED_TEX_DIRS,
        )
    else:
        expanded, seen = "\n\n".join(tex_parse.strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")) for p in texs), {p.resolve() for p in texs}
    parts = _APPENDIX_SPLIT_RE.split(expanded, maxsplit=1)
    main_body, appendix_body = parts[0], (parts[1] if len(parts) > 1 else "")
    return {
        "expanded": expanded, "main_body": main_body, "appendix_body": appendix_body,
        "words_main": len(re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", tex_parse.latex_to_text(main_body))),
        "sections_main": [m.group(1).strip() for m in _SEC_RE.finditer(main_body)], "abstract": doc_hygiene.measure_abstract(expanded),
        "files": [p.relative_to(paper_dir).as_posix() for p in sorted(seen) if p.is_relative_to(paper_dir)],
    }
def _scan_results_summary(results_obj: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    null_cis, bindings = [], []
    def _walk(node: Any, trail: str) -> None:
        if isinstance(node, dict):
            ci = node.get("ci95") if isinstance(node.get("ci95"), list) else node.get("ci")
            is_ref = bool(node.get("is_baseline") or node.get("reference") or str(node.get("role") or "") == "baseline")
            if isinstance(ci, list) and len(ci) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in ci):
                lo, hi = float(ci[0]), float(ci[1])
                if lo <= 0.0 <= hi and (lo, hi) != (0.0, 0.0) and not is_ref:
                    null_cis.append({"label": str(node.get("name") or node.get("method") or node.get("id") or trail or "metric"), "trail": trail, "ci95": [lo, hi]})
            vk = next((k for k in ("value", "mean", "point", "delta") if isinstance(node.get(k), (int, float)) and not isinstance(node.get(k), bool)), None)
            if "unit" in node and vk:
                val = float(node[vk])
                bindings.append({
                    "id": str(node.get("id") or node.get("name") or trail or f"M{len(bindings) + 1}"), "value": val,
                    "unit": str(node.get("unit") or "").strip(), "sign": "negative" if val < 0 else ("positive" if val > 0 else "zero"),
                    "forbidden_units": list(node.get("forbidden_units") or []),
                })
            for k, v in node.items():
                _walk(v, f"{trail}.{k}" if trail else str(k))
        elif isinstance(node, list):
            for idx, v in enumerate(node):
                _walk(v, f"{trail}[{idx}]")
    _walk(results_obj, "")
    return null_cis, bindings
def _audit_lean_assets(project_root: Path, paper_dir: Path) -> dict[str, Any]:
    lean_files, seen, n6, n8 = [], set(), 6, 8
    cands = (sorted(project_root.glob("*.lean")) if project_root.is_dir() else []) + [
        p for base in (paper_dir, project_root / "proofs", project_root / "lean", project_root / "src") if base.is_dir()
        for p in sorted(base.rglob("*.lean")) if not ({".lake", ".git", ".rds"} & set(p.parts))
    ]
    for p in cands:
        if (rp := p.resolve()) not in seen:
            seen.add(rp)
            lean_files.append(rp)
    if not lean_files:
        return {"count": 0, "tier": "NONE", "quarantined": False, "files": []}
    rep = solve_symbolic.audit_lean_cone(lean_files, search_roots=[paper_dir, project_root, project_root / "proofs", project_root / "lean"])
    tier_s = str(rep.get("tier") or "T0_SKETCH")
    k_ok = bool(rep.get("kernel_verified")) if "kernel_verified" in rep else not tier_s.startswith(("T0", "T1"))
    return {
        "count": len(rep.get("visited_files") or lean_files), "tier": tier_s, "quarantined": not k_ok,
        "errors": list(rep.get("errors") or [])[0:n6], "files": [p.name for p in lean_files[0:n8]],
    }
def init_paper_basis(paper_dir: Path, *, venue: str = "icml", force: bool = False) -> dict[str, Any]:
    dest = _basis_path(p.parent if (p := Path(paper_dir).expanduser().resolve()).is_file() else p)
    if dest.exists() and not force:
        return {"ok": True, "created": False, "path": str(dest)}
    kfs.atomic_write_json(dest, {"schema": "rds-paper-basis/v1", "venue": venue.upper(), "provenance": []})
    return {"ok": True, "created": True, "path": str(dest)}
def compile_paper_basis(
    target: Path | None = None, *, thesis: str = "", foil: str = "", running_example: str = "",
    main_ids: list[str] | None = None, appendix_ids: list[str] | None = None, reserve_ids: list[str] | None = None,
    sharpness_locks: list[str] | None = None, metric_bindings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    (pdir / ".rds").mkdir(parents=True, exist_ok=True)
    prev = kfs.read_json_safe(_basis_path(pdir)) or {}
    goal_line, nb_line = _first_nonempty_line(root / "GOAL.md", 160), _first_nonempty_line(root / "NOTEBOOK.md", 160)
    prog, res_obj = (kfs.read_json_safe(root / "program.json") or {}), (kfs.read_json_safe(root / "RESULTS.json") or kfs.read_json_safe(pdir / "RESULTS.json") or {})
    tplan, st = kfs.read_json_safe(root / "TABLE_PLAN.json") or {}, kstate.load_state(root)
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("id") or "").strip()]
    confirmed = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"confirmed", "verified", "passed"}]
    falsified = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"falsified", "refuted"}]
    others = [str(p["id"]) for p in props if str(p["id"]) not in set(confirmed) | set(falsified)]
    f_set, prev_pl, n4 = set(falsified), (prev.get("placement") if isinstance(prev.get("placement"), dict) else {}), 4
    eff_main = list(dict.fromkeys(pid for pid in (main_ids if main_ids is not None else (prev_pl.get("main") or confirmed[0:n4])) if pid not in f_set))
    used = set(eff_main) | f_set
    app_src = appendix_ids if appendix_ids is not None else (prev_pl.get("appendix") or [p for p in confirmed if p not in used][0:n4])
    eff_app = list(dict.fromkeys(pid for pid in app_src if pid not in used))
    used |= set(eff_app)
    res_src = reserve_ids if reserve_ids is not None else (prev_pl.get("reserve") or [p for p in (confirmed + others) if p not in used])
    eff_res = list(dict.fromkeys([*(pid for pid in res_src if pid not in used), *(pid for pid in (confirmed + others) if pid not in used)]))
    by_id = {str(p["id"]): p for p in props}
    claims = [
        {
            "id": pid, "evidence_ids": [pid], "headline": str(by_id.get(pid, {}).get("title") or by_id.get(pid, {}).get("statement") or pid).strip(),
            "scope_note": str(by_id.get(pid, {}).get("scope") or by_id.get(pid, {}).get("domain") or "").strip(),
            "forbidden_quantifiers": list(by_id.get(pid, {}).get("forbidden_quantifiers") or []),
        }
        for pid in eff_main
    ]
    null_cis, auto_bindings = _scan_results_summary(res_obj)
    eff_bindings = list(metric_bindings) if metric_bindings is not None else auto_bindings
    results_sha, lean_audit = (_sha16_obj(res_obj) if res_obj else ""), _audit_lean_assets(root, pdir)
    ev_payload = {
        "goal": goal_line, "notebook": nb_line, "null_cis": null_cis, "results_sha16": results_sha,
        "metric_bindings": [(m.get("id"), m.get("value"), m.get("unit")) for m in eff_bindings],
        "lean_tier": lean_audit.get("tier"), "props": [(p.get("id"), p.get("status"), p.get("title")) for p in props],
        "table_plan_keys": sorted(tplan.keys()) if isinstance(tplan, dict) else [],
    }
    slots = st.get("slots") if isinstance(st.get("slots"), dict) else {}
    slot_ents = (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or []))
    pub_id_map = {str(e["machine_id"]): str(e["human_name"]) for e in slot_ents if isinstance(e, dict) and e.get("machine_id") and e.get("human_name")}
    preserved = {k: prev[k] for k in ("schema", "standard_terminology_map", "registered_macros", "external_quarantine", "single_home_scope") if k in prev}
    core_payload = {
        "schema": str(prev.get("schema") or "rds-paper-basis/v1"), **preserved, "project_name": root.name,
        "thesis": (thesis or str(prev.get("thesis") or "") or goal_line or nb_line).strip(),
        "abt_foil": (foil or str(prev.get("abt_foil") or "")).strip(),
        "running_example": (running_example or str(prev.get("running_example") or "") or nb_line).strip(),
        "placement": {"main": eff_main, "appendix": eff_app, "reserve": eff_res, "excluded": falsified},
        "claims": claims, "public_identity_map": pub_id_map, "metric_bindings": eff_bindings, "null_ci_locks": null_cis,
        "sharpness_locks": list(sharpness_locks if sharpness_locks is not None else (prev.get("sharpness_locks") or [])),
        "lean_audit": lean_audit, "upgrade_tasks": list(prev.get("upgrade_tasks") or []), "results_sha16": results_sha,
        "evidence_sha16": _sha16_obj(ev_payload), "evidence_sha256": _sha64_obj(ev_payload),
    }
    basis_sha, prev_sha = _sha16_obj(core_payload), str(prev.get("basis_sha16") or "")
    card_rev = max(1, int(prev.get("card_rev") or 0) + (1 if basis_sha != prev_sha else 0))
    basis = {
        **core_payload, "abstract_gauge": build_manuscript_view(pdir).get("abstract") or {"present": False},
        "basis_sha16": basis_sha, "card_rev": card_rev, "updated_at": kfs.utc_now(),
    }
    kfs.atomic_write_json(_basis_path(pdir), basis)
    if prev_sha and prev_sha != basis_sha and _grant_path(pdir).is_file():
        old_g = kfs.read_json_safe(_grant_path(pdir)) or {}
        if old_g.get("scope") != "copyedit":
            old_g["stale_after_recurate"] = True
            kfs.atomic_write_json(_grant_path(pdir), old_g)
    open_qs = open_user_questions(pdir)
    kfs.atomic_write_text(pdir / "blueprint.md", render_blueprint_md(basis))
    kfs.atomic_write_text(pdir / ".rds" / "NEXT.md", render_next_md(basis, kfs.read_json_safe(_grant_path(pdir)), open_qs))
    basis["decision_card_zh"] = render_cocreation_card(basis, open_qs=open_qs)
    return basis
def _resolve_candidate_dir(pdir: Path, draft_id: str, *, must_exist: bool = False) -> tuple[str, Path]:
    did = (draft_id or "").strip()
    if not did or did in (".", "..") or "/" in did or "\\" in did or ":" in did or Path(did).is_absolute() or not _DRAFT_ID_RE.fullmatch(did):
        raise ValueError(f"INVALID-DRAFT-ID: {draft_id!r}")
    cand_root, cdir = (pdir / ".rds" / "candidates").resolve(), pdir / ".rds" / "candidates" / did
    if os.path.lexists(str(cdir)):
        kfs.assert_no_symlink_or_reparse(cdir)
    cdir_res = cdir.resolve()
    if not cdir_res.is_relative_to(cand_root) or cdir_res == cand_root or (must_exist and not cdir_res.is_dir()):
        raise ValueError(f"INVALID-CANDIDATE-DIR: {draft_id!r}")
    return did, cdir_res
def record_human_grant(target: Path | None, *, scope: str, decision: str, candidate_id: str = "") -> dict[str, Any]:
    sc, dec = (scope or "").strip().lower(), " ".join((decision or "").split()).strip()
    if sc not in VALID_GRANT_SCOPES or not dec:
        raise ValueError(f"invalid grant scope {scope!r} or empty decision")
    _, pdir = _resolve_roots(target)
    basis = kfs.read_json_safe(_basis_path(pdir))
    if not isinstance(basis, dict) and sc != "copyedit":
        basis = compile_paper_basis(pdir)
    norm_cid, cand_sha = ("", "")
    if candidate_id:
        norm_cid, cdir = _resolve_candidate_dir(pdir, candidate_id, must_exist=True)
        cand_sha = canonical_tex_digest(cdir)
    grant = {
        "scope": sc, "decision": dec, "granted_by": "human_turn", "granted_at": kfs.utc_now(),
        "basis_sha16": str((basis or {}).get("basis_sha16") or ""), "evidence_sha16": str((basis or {}).get("evidence_sha16") or ""),
        "evidence_sha256": str((basis or {}).get("evidence_sha256") or ""), "canonical_preimage_sha16": canonical_tex_digest(pdir),
        "candidate_id": norm_cid, "candidate_tex_sha16": cand_sha, "stale_after_recurate": False,
    }
    kfs.atomic_write_json(_grant_path(pdir), grant)
    if isinstance(basis, dict):
        kfs.atomic_write_text(pdir / ".rds" / "NEXT.md", render_next_md(basis, grant, open_user_questions(pdir)))
    return grant
def stage_candidate(target: Path | None, draft_id: str) -> dict[str, Any]:
    _, pdir = _resolve_roots(target)
    did, cdir = _resolve_candidate_dir(pdir, draft_id or "wave1", must_exist=False)
    cdir.mkdir(parents=True, exist_ok=True)
    copied = []
    for p in _collect_tex_files(pdir):
        rel = p.relative_to(pdir)
        (dst := cdir / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        copied.append(rel.as_posix())
    for extra in ("paper_gate.json", "references.bib", "main.bib", "paper.bib"):
        if (ep := pdir / extra).is_file() and not kfs.is_reparse_or_link(ep):
            shutil.copy2(ep, cdir / extra)
    return {"ok": True, "candidate_id": did, "candidate_dir": str(cdir), "copied_tex": copied}
def promote_candidate(target: Path | None, draft_id: str) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    try:
        did, cdir = _resolve_candidate_dir(pdir, draft_id, must_exist=True)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    open_qs, basis, grant = open_user_questions(pdir), kfs.read_json_safe(_basis_path(pdir)), kfs.read_json_safe(_grant_path(pdir))
    checks = (
        (bool(open_qs), f"OPEN-USER-QUESTION: answer {open_qs[0]['id']}" if open_qs else ""),
        (not isinstance(basis, dict) or not str(basis.get("basis_sha16") or "").strip(), "MISSING-PAPER-BASIS"),
        (not isinstance(grant, dict) or grant.get("granted_by") != "human_turn" or grant.get("stale_after_recurate"), "MISSING-HUMAN-GRANT"),
        (isinstance(grant, dict) and grant.get("scope") not in ("promote", "body", "wave1"), "GRANT-SCOPE-MISMATCH"),
        (isinstance(grant, dict) and isinstance(basis, dict) and str(grant.get("basis_sha16") or "") != str(basis.get("basis_sha16") or ""), "BASIS-SHA-DRIFT"),
        (isinstance(grant, dict) and (str(grant.get("candidate_id") or "") != did or grant.get("candidate_tex_sha16") != canonical_tex_digest(cdir)), "CANDIDATE-SHA-DRIFT"),
        (isinstance(grant, dict) and grant.get("canonical_preimage_sha16") != canonical_tex_digest(pdir), "PREIMAGE-SHA-DRIFT"),
    )
    if err := next((msg for failed, msg in checks if failed), ""):
        return {"ok": False, "error": err}
    chk, n4 = verify_paper_basis_contract(cdir, project_root=root, basis_override=_basis_path(pdir), grant_override=grant), 4
    if not chk["ok"]:
        return {"ok": False, "error": "; ".join(chk["errors"][0:n4]), "verification": chk}
    promoted = []
    for p in _collect_tex_files(cdir):
        kfs.assert_no_symlink_or_reparse(p)
        rel = p.relative_to(cdir)
        dst = (pdir / rel).resolve()
        if not dst.is_relative_to(pdir.resolve()):
            return {"ok": False, "error": f"PROMOTE-PATH-ESCAPE: {rel.as_posix()}"}
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        promoted.append(rel.as_posix())
    return {"ok": True, "candidate_id": did, "promoted_tex": promoted, "post_sha16": canonical_tex_digest(pdir)}
def emit_solve_task(target: Path | None, *, title: str, kind: str = "elevate_theory", target_prop: str = "", details: str = "") -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    tpath = pdir / ".rds" / "solve_tasks.jsonl"
    rec = {
        "id": f"ST-{len(kfs.read_jsonl(tpath)) + 1:03d}", "project_root": str(root), "title": _clip(title, 200),
        "kind": (kind or "elevate_theory").strip(), "target_prop": (target_prop or "").strip(), "details": _clip(details, 300), "status": "open", "created_at": kfs.utc_now(),
    }
    kfs.append_jsonl(tpath, rec)
    return rec
def decide_and_record(target: Path | None, summary: str, *, record: bool = True, **decision_kwargs: Any) -> dict[str, Any]:
    kw = dict(decision_kwargs)
    if "deletes_prose_or_component" in kw:
        kw.setdefault("deletes_prose_or_verified_component", kw.pop("deletes_prose_or_component"))
    ev, (_, pdir) = solve_audit.evaluate_decision(summary, **kw), _resolve_roots(target)
    if record and pdir.is_dir():
        dpath = pdir / ".rds" / "decisions.jsonl"
        kfs.append_jsonl(dpath, ev := {"id": f"DEC-{len(kfs.read_jsonl(dpath)) + 1:03d}", "created_at": kfs.utc_now(), **ev})
    return ev
def resolve_canonical_evidence_sha256(paper_dir: Path, basis: dict[str, Any] | None = None) -> str:
    root, pdir = _resolve_roots(paper_dir)
    eff_basis = basis if isinstance(basis, dict) else (kfs.read_json_safe(_basis_path(pdir)) or {})
    if (raw := str(eff_basis.get("evidence_sha256") or "").strip()) and re.fullmatch(r"[0-9a-f]{64}", raw, re.I):
        return raw.lower()
    ev_files = {c.name: kfs.sha256_file(c) for c in (root / "RESULTS.json", pdir / "RESULTS.json", root / "program.json", pdir / "program.json") if c.is_file()}
    if ev_files:
        return hashlib.sha256(json.dumps(ev_files, sort_keys=True).encode("utf-8")).hexdigest()
    return hashlib.sha256(str(eff_basis.get("evidence_sha16") or eff_basis.get("basis_sha16") or pdir.resolve()).encode("utf-8")).hexdigest()
def check_shared_review_budget(paper_dir: Path, evidence_sha256: str, *, mode: str = "review", max_rounds: int = MAX_SELF_REVIEW_ROUNDS, record: bool = False) -> dict[str, Any]:
    pdir = Path(paper_dir).expanduser().resolve()
    bpath = pdir / ".rds" / "review_budget.json"
    store = kfs.read_json_safe(bpath) if bpath.is_file() else {}
    entries = dict(store.get("by_evidence") or {}) if isinstance(store, dict) else {}
    cur = list(entries.get(evidence_sha256) or [])
    if record and pdir.is_dir():
        (pdir / ".rds").mkdir(parents=True, exist_ok=True)
        cur.append({"mode": mode, "ts": kfs.utc_now()})
        entries[evidence_sha256] = cur
        kfs.atomic_write_json(bpath, {"schema": "rds.review_budget.v1", "by_evidence": entries})
    lim = max(1, int(max_rounds))
    return {"evidence_sha256": evidence_sha256, "used": len(cur), "rounds_used": len(cur), "max_rounds": lim, "exceeded": len(cur) > lim}
def evaluate_review_error_budget(paper_dir: Path, basis: dict[str, Any] | None = None, *, max_rounds_per_basis: int = MAX_SELF_REVIEW_ROUNDS) -> dict[str, Any]:
    pdir = Path(paper_dir).expanduser().resolve()
    eff_basis = basis if isinstance(basis, dict) else (kfs.read_json_safe(_basis_path(pdir)) or {})
    b_sha, ev_sha16 = str(eff_basis.get("basis_sha16") or "").strip(), str(eff_basis.get("evidence_sha16") or "").strip()
    ev_sha256 = resolve_canonical_evidence_sha256(pdir, eff_basis)
    passes = [p for p in ((kfs.read_json_safe(pdir / ".rds" / "critique_passes.json") or {}).get("passes") or []) if isinstance(p, dict) and p.get("sha")]
    scoped, lim = [p for p in passes if not b_sha or not p.get("basis_sha16") or p.get("basis_sha16") == b_sha], max(1, int(max_rounds_per_basis))
    rounds_used = max(len(scoped), int(check_shared_review_budget(pdir, ev_sha256, max_rounds=lim, record=False)["rounds_used"]))
    msg = f"REVIEW-ERROR-BUDGET: {rounds_used}/{lim} rounds used on `{b_sha or ev_sha16 or 'unhashed'}`." if rounds_used >= lim else ""
    return {
        "basis_sha16": b_sha, "evidence_sha16": ev_sha16, "evidence_sha256": ev_sha256, "rounds_used": rounds_used,
        "max_rounds": lim, "at_cap": rounds_used == lim, "exceeded": rounds_used > lim,
        "distinct_manuscript_shas": list(dict.fromkeys(str(p["sha"]) for p in scoped)), "message": msg,
    }
def record_critique_pass(target: Path | None, *, mode: str, manuscript_sha: str) -> dict[str, Any]:
    _, pdir = _resolve_roots(target)
    if not pdir.is_dir():
        return {"distinct_revisions_reviewed": 0, "edge_erosion_warning": False, "advice": ""}
    cpath, n20 = pdir / ".rds" / "critique_passes.json", 20
    prev, grant = (kfs.read_json_safe(cpath) or {}), (kfs.read_json_safe(_grant_path(pdir)) or {})
    grant_ts = str(grant.get("granted_at") or "") if grant.get("scope") != "copyedit" else str(prev.get("last_grant_at") or "")
    passes = list(prev.get("passes") or []) if prev.get("last_grant_at", "") == grant_ts else []
    basis_now = kfs.read_json_safe(_basis_path(pdir)) or {}
    if sha := (manuscript_sha or "").strip():
        passes.append({"mode": mode, "sha": sha, "basis_sha16": str(basis_now.get("basis_sha16") or ""), "ts": kfs.utc_now()})
        check_shared_review_budget(pdir, resolve_canonical_evidence_sha256(pdir, basis_now), mode=mode, max_rounds=MAX_SELF_REVIEW_ROUNDS, record=True)
    distinct_shas = list(dict.fromkeys(p["sha"] for p in passes if isinstance(p, dict) and p.get("sha")))
    (pdir / ".rds").mkdir(parents=True, exist_ok=True)
    kfs.atomic_write_json(cpath, {"last_grant_at": grant_ts, "distinct_shas": distinct_shas, "passes": passes[-n20:]})
    rb = evaluate_review_error_budget(pdir, basis_now)
    return {
        "distinct_revisions_reviewed": len(distinct_shas), "review_budget": rb,
        "edge_erosion_warning": len(distinct_shas) >= 3 or rb["exceeded"] or rb["at_cap"], "advice": rb["message"],
    }
def attach_critique_pass(target: Path | None, res: dict[str, Any]) -> None:
    ee = record_critique_pass(target, mode=str(res.get("mode") or "review"), manuscript_sha=str(res.get("manuscript_sha") or ""))
    if ee.get("edge_erosion_warning"):
        res["edge_erosion_warning"], res["edge_erosion_advice"] = True, ee["advice"]
def check_cli_review_budget(pdir: Path, eff_mode: str, norm: list[str], *, want_blank: bool, force_extra_round: bool, eff_target: Path | None = None) -> str:
    if want_blank or force_extra_round or any(f in norm for f in ("--dry-run", "--blank-bundle")):
        return ""
    rb = evaluate_review_error_budget(pdir)
    return f"REVIEW_ERROR_BUDGET_EXHAUSTED: {rb['message']}" if rb["rounds_used"] >= rb["max_rounds"] else ""
def verify_paper_basis_contract(
    paper_dir: Path, *, project_root: Path | None = None, basis_override: Path | None = None, grant_override: dict[str, Any] | None = None
) -> dict[str, Any]:
    root = Path(project_root).resolve() if project_root is not None else _resolve_roots(paper_dir)[0]
    pdir = Path(paper_dir).expanduser().resolve()
    basis, mv, cov = kfs.read_json_safe(basis_override or _basis_path(pdir)), build_manuscript_view(pdir), {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    if not isinstance(basis, dict):
        return {"ok": True, "active_basis": False, "errors": [], "warnings": [], "coverage": cov, "view": mv}
    errors, warnings = [], []
    prog = kfs.read_json_safe(root / "program.json") or {}
    live_res = kfs.read_json_safe(root / "RESULTS.json") or kfs.read_json_safe(pdir / "RESULTS.json") or {}
    if live_res and basis.get("results_sha16") and _sha16_obj(live_res) != basis.get("results_sha16"):
        errors.append("STALE-EVIDENCE-BINDING: `RESULTS.json` changed since `rds paper curate`")
    pl = basis.get("placement") if isinstance(basis.get("placement"), dict) else {}
    buckets = {b: [str(x) for x in (pl.get(b) or [])] for b in ("main", "appendix", "reserve", "excluded")}
    f_stat = {"falsified", "refuted"}
    falsified_live = {str(p["id"]) for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("status") or "").lower() in f_stat} | set(buckets["excluded"])
    if bad_f := sorted((set(buckets["main"]) | set(buckets["appendix"])) & falsified_live):
        errors.append(f"FALSIFIED-CLAIM-IN-MAIN: {', '.join(bad_f)}")
    expanded, full_plain = mv["expanded"], tex_parse.latex_to_text(mv["expanded"])
    errors.extend(f"RESERVE-LEAK: `{rid}`" for rid in (pl.get("reserve") or []) if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(str(rid))}(?![A-Za-z0-9_-])", full_plain))
    for cl in basis.get("claims") or []:
        if isinstance(cl, dict):
            for fq in cl.get("forbidden_quantifiers") or []:
                if (fq_s := str(fq).strip()) and re.search(re.escape(fq_s), expanded, re.I):
                    errors.append(f"CLAIM-SCOPE-ESCALATION: `{cl.get('id')}` asserts `{fq_s}`")
            cov["PASS" if cl.get("evidence_ids") else "UNKNOWN"] += 1
    sents = re.split(r"(?<=[.!?])\s+", full_plain)
    for nc in basis.get("null_ci_locks") or []:
        if (lbl := str(nc.get("label") or "").strip()) and any(lbl.lower() in s.lower() and _POS_WIN_RE.search(s) and not _NEGATED_WIN_RE.search(s) for s in sents):
            errors.append(f"NULL-CI-OVERCLAIM: `{lbl}` CI={nc.get('ci95')}")
    if (basis.get("lean_audit") or {}).get("quarantined") and _LEAN_CLAIM_RE.search(full_plain):
        errors.append("LEAN-OVERCLAIM-UNVERIFIED")
    if (abs_now := mv.get("abstract") or {}).get("present") and abs_now.get("band") == "overlong":
        errors.append(f"ABSTRACT-OVERLONG: {abs_now['gauge']}")
    t_errs, t_warns = check_basis_terminology_and_scope(basis, mv)
    errors.extend(t_errs)
    warnings.extend(t_warns)
    cov["FAIL"] += len(errors)
    return {"ok": not errors, "active_basis": True, "errors": errors, "warnings": warnings, "coverage": cov, "view": mv}
def integrate_verify_checks(
    paper_target: Path | None, root: Path, checks_run: list[str], check_statuses: dict[str, str], errors: list[str], warnings: list[str]
) -> dict[str, int]:
    cov = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    if paper_target and paper_target.is_dir() and (any(paper_target.rglob("*.tex")) or _basis_path(paper_target).is_file()):
        pb = verify_paper_basis_contract(paper_target, project_root=root)
        for k in ("PASS", "FAIL", "UNKNOWN"):
            cov[k] += int((pb.get("coverage") or {}).get(k, 0))
        if pb.get("active_basis") or pb.get("errors"):
            checks_run.append("paper_basis")
            check_statuses["paper_basis"] = "FAIL" if pb.get("errors") else ("UNKNOWN" if cov["UNKNOWN"] > 0 else "PASS")
            errors.extend(f"paper_basis: {e}" for e in (pb.get("errors") or []))
            warnings.extend(f"paper_basis: {w}" for w in (pb.get("warnings") or []))
    return cov
def finalize_coverage_summary(cov: dict[str, int], check_statuses: dict[str, str]) -> dict[str, int]:
    for sv in check_statuses.values():
        if sv in ("PASS", "FAIL", "INCOMPLETE", "SKIPPED", "UNKNOWN"):
            cov[sv if sv in ("PASS", "FAIL") else "UNKNOWN"] += 1
    return cov
def build_semantic_ir_pack(target: Path | None = None, *, out_path: Path | None = None) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    basis, open_qs = compile_paper_basis(pdir), open_user_questions(pdir)
    pack: dict[str, Any] = {
        "schema": "rds.semantic_ir_pack.v1", "ok": True, "generated_at": kfs.utc_now(), "project_root": str(root), "paper_dir": str(pdir),
        "basis_sha16": basis.get("basis_sha16", ""), "evidence_sha16": basis.get("evidence_sha16", ""),
        "evidence_sha256": basis.get("evidence_sha256", ""), "basis": basis, "open_questions": open_qs, "review_budget": evaluate_review_error_budget(pdir, basis),
    }
    md, dest = render_semantic_ir_markdown(pack), (Path(out_path).expanduser().resolve() if out_path is not None else (pdir / ".rds" / "semantic_ir_pack.md"))
    kfs.atomic_write_text(dest, md)
    pack["pack_path"], pack["markdown"] = str(dest), md
    return pack
def export_cleanroom_handoff_zip(target: Path | None, out_zip: Path, *, audience: str = "peer_review", allowlist: list[str] | None = None) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    st = kstate.load_state(root)
    if (pdir != root and pdir.is_dir()) or _basis_path(root).is_file() or any(root.glob("*.tex")):
        md = build_semantic_ir_pack(pdir)["markdown"]
    else:
        synth = {
            "project_name": root.name, "thesis": str((st.get("active_main_track") or {}).get("objective") or _first_nonempty_line(root / "GOAL.md", 160)),
            "abt_foil": "", "running_example": "", "placement": {"main": [], "appendix": [], "reserve": [], "excluded": []},
            "claims": [], "metric_bindings": [], "null_ci_locks": [], "lean_audit": _audit_lean_assets(root, root), "upgrade_tasks": [], "basis_sha16": "", "evidence_sha16": "",
        }
        md = render_semantic_ir_markdown({"basis": synth, "review_budget": {"rounds_used": 0, "max_rounds": MAX_SELF_REVIEW_ROUNDS, "message": ""}})
    dest, members = Path(out_zip).expanduser().resolve(), ["SUMMARY.md"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("SUMMARY.md", doc_hygiene.scrub_sensitive_bytes(md, project_root=root))
        for rel in (allowlist or []):
            raw_p = root / rel
            if kfs.is_reparse_or_link(raw_p) or any(kfs.is_reparse_or_link(c) for c in raw_p.parents if c != root and str(c).startswith(str(root))):
                continue
            p = raw_p.resolve()
            if p.is_file() and p.is_relative_to(root) and p != dest and not kfs.is_reparse_or_link(p):
                arc = p.relative_to(root).as_posix()
                if arc not in members:
                    zf.writestr(arc, doc_hygiene.scrub_sensitive_bytes(p.read_bytes(), project_root=root))
                    members.append(arc)
    return {"ok": True, "zip_path": str(dest), "audience": audience, "files": members}
def issue_artifact_receipt(artifact_path: Path, *, genre: str = "auto", state: dict[str, Any] | None = None) -> kstate.ArtifactReceipt:
    p = Path(artifact_path).expanduser().resolve()
    sha = kfs.sha256_file(p) if p.is_file() else ""
    aud = doc_hygiene.audit_human_document(p, genre=genre, state=state) if p.is_file() else {"ok": False, "genre": genre, "blocking": ["ARTIFACT_NOT_FOUND"]}
    ok_val = bool(aud.get("ok")) and bool(sha)
    return {
        "schema": "rds.artifact_receipt.v1", "artifact_path": str(p), "artifact_sha256": sha, "genre": str(aud.get("genre") or genre),
        "ok": ok_val, "passed": ok_val, "errors": list(aud.get("blocking") or []), "warnings": [], "issued_by": "document_compiler", "issued_at": kfs.utc_now(),
    }
main = lambda argv=None: int(__import__("rds.doc.cli", fromlist=["main_paper"]).main_paper(argv) or 0)
def build_doc_domain_status(project_root: Path) -> kstate.DomainStatus:
    root, pdir = _resolve_roots(project_root)
    if not _basis_path(pdir).is_file() and not any(pdir.glob("*.tex")):
        pdir = next((c for sub in ("paper", "latex", "manuscript") if (c := pdir / sub).is_dir() and (_basis_path(c).is_file() or any(c.glob("*.tex")))), pdir)
    if not (has_basis := _basis_path(pdir).is_file()) and not any(pdir.glob("*.tex")):
        return {
            "domain": "doc", "state": "NOT_STARTED", "summary": "no active paper basis or manuscript",
            "counters": {"tex_files": 0}, "evidence_refs": [], "observed_at": kfs.utc_now(),
        }
    chk, rb = verify_paper_basis_contract(pdir, project_root=root), evaluate_review_error_budget(pdir)
    cnts = {"errors": len(chk["errors"]), "warnings": len(chk["warnings"]), "review_rounds": int(rb["rounds_used"]), "words_main": int(chk["view"].get("words_main") or 0)}
    return {
        "domain": "doc", "state": "SUCCEEDED" if chk["ok"] else "FAILED",
        "summary": f"basis={'active' if chk['active_basis'] else 'none'} errors={len(chk['errors'])} review_rounds={rb['rounds_used']}/{rb['max_rounds']}",
        "counters": cnts, "evidence_refs": [str(_basis_path(pdir))] if has_basis else [], "observed_at": kfs.utc_now(),
    }
