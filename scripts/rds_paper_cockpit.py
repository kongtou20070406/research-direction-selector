"""Human-AI co-creation PaperBasis compiler, candidate staging & semantic firewall (`rds paper`, 0 LLM tokens).

Bridges `solve` artifacts (`GOAL.md`, `NOTEBOOK.md`, `program.json`, `RESULTS.json`, `TABLE_PLAN.json`, Lean cones)
to `paper` creation via:
1. `.rds/paper_basis.json` (sole curation IR separating `Proposition != PaperClaim`, rendering `blueprint.md` & `.rds/NEXT.md`)
2. `<=22`-line plain-Chinese Co-Creation Decision Card (`card@k`, `<=2 min` human steering, zero JSON/CLI forms)
3. Persistent open user questions (`.rds/user_questions.jsonl`, Question-First reflex across `/compact`)
4. Two-phase `HumanGrant` (`wave1 | body | promote | copyedit`) + zero-ACL `.rds/candidates/<id>/` staging
5. 2-tier semantic firewall (`MetricBinding` unit/sign/CI on plain LaTeX, scope bounds, Lean tiering, tri-state `PASS|FAIL|UNKNOWN`)
"""

from __future__ import annotations

import argparse, datetime as dt, hashlib, json, re, shutil, sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
for _p in (str(SCRIPTS_DIR), str(REPO_ROOT / "skills" / "paper-write" / "scripts")):
    if _p not in sys.path: sys.path.insert(0, _p)

import latex_text, rds_fs_util, rds_workspace  # noqa: E402, E401

VALID_GRANT_SCOPES = frozenset({"wave1", "body", "promote", "copyedit"})
VALID_PLACEMENTS = frozenset({"main", "appendix", "reserve", "excluded"})
_EXCLUDED_TEX_DIRS = latex_text.EXCLUDED_TEX_DIRS | frozenset({".rds", ".gate_cache", "reviews", "review_out", "build"})
_APPENDIX_SPLIT_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{[^{}]*\})*)\}")
_THM_BLOCK_RE = re.compile(r"\\begin\{(theorem|thm|proposition|prop|lemma|corollary|cor)\*?\}(.*?)\\end\{\1\*?\}", re.S | re.I)
_LEAN_CLAIM_RE = re.compile(r"\b(?:machine[- ]checked|formally\s+(?:verified|proved|proven)|verified\s+in\s+Lean\s*4?|Lean\s*4?\s+proof)\b", re.I)
_POS_WIN_RE = re.compile(r"\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))\b", re.I)
_NEGATED_WIN_RE = re.compile(
    r"\b(?:not\s+the\s+case\s+that|not|no|never|without|neither|fails?\s+to|did\s+not|does\s+not|do\s+not|cannot)\b"
    r"[^.!?]{0,45}\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))",
    re.I,
)


def _utc_now() -> str: return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def _sha16_bytes(data: bytes) -> str: return hashlib.sha256(data).hexdigest()[:16]
def _sha16_obj(obj: Any) -> str: return _sha16_bytes(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _first_nonempty_line(path: Path, limit: int = 140) -> str:
    if not path.is_file():
        return ""
    for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = ln.strip().lstrip("#>-* ").strip()
        if len(s) >= 6:
            return s[:limit]
    return ""


def _resolve_roots(target: Path | None = None) -> tuple[Path, Path]:
    ws = rds_workspace.discover_workspace(target)
    root = Path(ws["project_root"]).resolve()
    if target is not None:
        tp = target.expanduser().resolve()
        pdir = tp.parent if tp.is_file() else tp
    elif ws.get("paper_dir"):
        pdir = Path(ws["paper_dir"]).resolve()
    else:
        pdir = (root / "paper") if (root / "paper").is_dir() else root
    return root, pdir


def _questions_path(paper_dir: Path) -> Path: return paper_dir / ".rds" / "user_questions.jsonl"
def _basis_path(paper_dir: Path) -> Path: return paper_dir / ".rds" / "paper_basis.json"
def _grant_path(paper_dir: Path) -> Path: return paper_dir / ".rds" / "human_grant.json"


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        s = ln.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
            if isinstance(obj, dict):
                rows.append(obj)
        except ValueError:
            continue
    return rows


def _is_real_disk_path(p: Path) -> bool:
    return str(getattr(Path.read_text, "__module__", "")).startswith("pathlib") and p.exists()


def add_user_question(paper_dir: Path, question: str) -> dict[str, Any]:
    if _is_real_disk_path(paper_dir):
        import rds_session_pins as _rsp
        root, _ = _resolve_roots(paper_dir)
        rec = _rsp.add_question(root, question)
        if paper_dir.is_dir():
            qpath = _questions_path(paper_dir)
            qpath.parent.mkdir(parents=True, exist_ok=True)
            all_qs = _rsp.load_pins(root)["open_user_questions"]
            qpath.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_qs), encoding="utf-8")
        return rec
    q = " ".join((question or "").split()).strip()
    if not q:
        raise ValueError("question text must be non-empty")
    qpath = _questions_path(paper_dir)
    qpath.parent.mkdir(parents=True, exist_ok=True)
    rows = _read_jsonl(qpath)
    max_n = max((int(m.group(1)) for r in rows if (m := re.search(r"(\d+)$", str(r.get("id") or "")))), default=0)
    rec = {"id": f"Q{max_n + 1:02d}", "question": q, "status": "open", "created_at": _utc_now(), "answer": ""}
    with qpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def resolve_user_question(paper_dir: Path, qid: str, answer_summary: str) -> dict[str, Any]:
    if _is_real_disk_path(paper_dir):
        import rds_session_pins as _rsp
        root, _ = _resolve_roots(paper_dir)
        updated = _rsp.resolve_question(root, qid, answer_summary)
        if paper_dir.is_dir() and _questions_path(paper_dir).parent.is_dir():
            all_qs = _rsp.load_pins(root)["open_user_questions"]
            _questions_path(paper_dir).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in all_qs), encoding="utf-8")
        return updated
    qpath = _questions_path(paper_dir)
    rows = _read_jsonl(qpath)
    target_id = "" if (qid or "").strip() == "latest" else (qid or "").strip()
    updated = None
    for r in (rows if target_id else list(reversed(rows))):
        if (target_id and r.get("id") == target_id) or (not target_id and r.get("status") == "open"):
            r["status"], r["answer"], r["answered_at"] = "answered", " ".join((answer_summary or "").split()).strip() or "answered", _utc_now()
            updated = r
            break
    if updated is None:
        raise ValueError(f"no matching open question found for {qid!r}")
    qpath.parent.mkdir(parents=True, exist_ok=True)
    qpath.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return updated


def open_user_questions(paper_dir: Path, *, project_root: Path | None = None) -> list[dict[str, Any]]:
    if _is_real_disk_path(paper_dir):
        import rds_session_pins as _rsp
        eff_root = project_root.resolve() if project_root is not None else _resolve_roots(paper_dir)[0]
        return _rsp.open_questions(eff_root)
    rows = list(_read_jsonl(_questions_path(paper_dir)))
    if project_root is not None and project_root != paper_dir:
        seen = {str(r.get("id") or "") for r in rows}
        rows.extend(r for r in _read_jsonl(_questions_path(project_root)) if str(r.get("id") or "") not in seen)
    return [r for r in rows if r.get("status") == "open"]


def _collect_tex_files(paper_dir: Path) -> list[Path]:
    if not paper_dir.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(paper_dir.rglob("*.tex")):
        rel = p.relative_to(paper_dir)
        if _EXCLUDED_TEX_DIRS & set(rel.parts):
            continue
        if p.name.endswith("_zh.tex") or "sections_zh" in rel.parts:
            continue
        out.append(p)
    return out


def canonical_tex_digest(paper_dir: Path) -> str:
    h = hashlib.sha256()
    for p in _collect_tex_files(paper_dir):
        rel = p.relative_to(paper_dir).as_posix()
        h.update(rel.encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def build_manuscript_view(paper_dir: Path) -> dict[str, Any]:
    """Expand `\\input`/`\\include` from root `.tex` (cross-checked with `.fls` when present)."""
    texs = _collect_tex_files(paper_dir)
    if not texs:
        return {"expanded": "", "main_body": "", "appendix_body": "", "words_main": 0, "sections_main": [], "files": []}
    cfg = rds_fs_util.read_json_safe(paper_dir / "paper_gate.json") or {}
    cfg_main = str(cfg.get("main_tex") or cfg.get("main") or "").strip()
    root_tex: Path | None = (paper_dir / cfg_main) if (cfg_main and (paper_dir / cfg_main).is_file()) else None
    if root_tex is None:
        roots = [p for p in paper_dir.glob("*.tex") if not p.name.endswith("_zh.tex")]
        for cand in sorted(roots, key=lambda x: (0 if x.stem.lower() in {"main", "paper", "manuscript"} else 1, x.name)):
            txt = cand.read_text(encoding="utf-8-sig", errors="replace")
            if "\\begin{document}" in txt or "\\input{" in txt or "\\include{" in txt:
                root_tex = cand
                break
    seen: set[Path] = set()
    if root_tex is not None:
        expanded = latex_text.expand_tex_inputs(
            root_tex,
            root_dir=paper_dir,
            loaded=seen,
            strip_comments=True,
            mask_macros=True,
            strip_comment_envs=True,
            preserve_verbatim=True,
            exclude_dirs=_EXCLUDED_TEX_DIRS,
            preserve_newlines=True,
        )
    else:
        expanded = "\n\n".join(latex_text.strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")) for p in texs)
        seen = {p.resolve() for p in texs}
    parts = _APPENDIX_SPLIT_RE.split(expanded, maxsplit=1)
    main_body = parts[0]
    appendix_body = parts[1] if len(parts) > 1 else ""
    plain_main = latex_text.latex_to_text(main_body)
    words_main = len(re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", plain_main))
    secs_main = [m.group(1).strip() for m in _SEC_RE.finditer(main_body)]
    fls_inputs: list[str] = []
    if root_tex is not None and root_tex.with_suffix(".fls").is_file():
        for ln in root_tex.with_suffix(".fls").read_text(encoding="utf-8", errors="replace").splitlines():
            if ln.startswith("INPUT ") and ln.strip().lower().endswith(".tex"):
                fls_inputs.append(ln[6:].strip())
    import rds_paper_theory_ml as _rptm

    abs_info = _rptm.measure_abstract(expanded)
    return {
        "expanded": expanded, "main_body": main_body, "appendix_body": appendix_body,
        "words_main": words_main, "sections_main": secs_main, "abstract": abs_info,
        "files": [p.relative_to(paper_dir).as_posix() for p in sorted(seen) if p.is_relative_to(paper_dir)],
        "fls_tex_count": len(set(fls_inputs)),
    }


def _scan_results_summary(results_obj: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    null_cis: list[dict[str, Any]] = []
    bindings: list[dict[str, Any]] = []

    def _walk(node: Any, trail: str) -> None:
        if isinstance(node, dict):
            ci = node.get("ci95") if isinstance(node.get("ci95"), list) else node.get("ci")
            is_ref = bool(node.get("is_baseline") or node.get("reference") or str(node.get("role") or "") == "baseline")
            if isinstance(ci, list) and len(ci) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in ci):
                lo, hi = float(ci[0]), float(ci[1])
                if lo <= 0.0 <= hi and (lo, hi) != (0.0, 0.0) and not is_ref:
                    lbl = str(node.get("name") or node.get("method") or node.get("id") or trail or "metric")
                    null_cis.append({"label": lbl, "trail": trail, "ci95": [lo, hi]})
            if "unit" in node and any(k in node for k in ("value", "mean", "point", "delta")):
                val_k = next(
                    (
                        k for k in ("value", "mean", "point", "delta")
                        if isinstance(node.get(k), (int, float)) and not isinstance(node.get(k), bool)
                    ),
                    None,
                )
                if val_k is not None:
                    val = float(node[val_k])
                    unit = str(node.get("unit") or "").strip()
                    bindings.append({
                        "id": str(node.get("id") or node.get("name") or trail or f"M{len(bindings) + 1}"),
                        "value": val,
                        "unit": unit,
                        "sign": "negative" if val < 0 else ("positive" if val > 0 else "zero"),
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
    sym = rds_fs_util.load_gate_module(REPO_ROOT, "symbolic_checks", prefix="_rds_pc_")
    lean_files: list[Path] = []
    if project_root.is_dir():
        for p in sorted(project_root.glob("*.lean")):
            if p.resolve() not in lean_files:
                lean_files.append(p.resolve())
    for base in (paper_dir, project_root / "proofs", project_root / "lean", project_root / "src"):
        if base.is_dir():
            for p in sorted(base.rglob("*.lean")):
                if p.resolve() not in lean_files and not ({".lake", ".git", ".rds"} & set(p.parts)):
                    lean_files.append(p.resolve())
    if not lean_files:
        return {"count": 0, "tier": "NONE", "quarantined": False, "files": []}
    if hasattr(sym, "audit_lean_cone"):
        rep = sym.audit_lean_cone(lean_files, search_roots=[paper_dir, project_root, project_root / "proofs", project_root / "lean"])
        tier_s = str(rep.get("tier") or "T0_SKETCH")
        k_ok = bool(rep.get("kernel_verified")) if "kernel_verified" in rep else not tier_s.startswith(("T0", "T1"))
        return {
            "count": len(rep.get("visited_files") or lean_files),
            "tier": tier_s,
            "quarantined": not k_ok,
            "errors": list(rep.get("errors") or [])[:6],
            "files": [p.name for p in lean_files[:8]],
        }
    hits = [h for p in lean_files for h in sym.scan_lean_file(p)]
    tier = "T0_SKETCH" if hits else "T1_STATIC_CLEAN"
    return {"count": len(lean_files), "tier": tier, "quarantined": bool(hits), "files": [p.name for p in lean_files[:8]]}


def render_cocreation_card(basis: dict[str, Any], *, open_qs: list[dict[str, Any]] | None = None) -> str:
    """Render a `<=22`-line, `<=950`-char plain-Chinese Co-Creation Decision Card (`<=2 min` reading budget)."""
    import rds_paper_ir_pack as _ir_pack
    return _ir_pack.render_cocreation_card_impl(basis, open_qs=open_qs)


def _render_blueprint_md(basis: dict[str, Any]) -> str:
    import rds_paper_ir_pack as _ir_pack
    return _ir_pack.render_blueprint_md(basis)


def _render_next_md(basis: dict[str, Any], grant: dict[str, Any] | None, open_qs: list[dict[str, Any]]) -> str:
    import rds_paper_ir_pack as _ir_pack
    return _ir_pack.render_next_md(basis, grant, open_qs)


def compile_paper_basis(
    target: Path | None = None,
    *,
    thesis: str = "",
    foil: str = "",
    running_example: str = "",
    main_ids: list[str] | None = None,
    appendix_ids: list[str] | None = None,
    reserve_ids: list[str] | None = None,
    sharpness_locks: list[str] | None = None,
    metric_bindings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile `solve` outcomes into `.rds/paper_basis.json`, one-way `blueprint.md`/`.rds/NEXT.md`, and Chinese card."""
    root, pdir = _resolve_roots(target)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / ".rds").mkdir(parents=True, exist_ok=True)

    prev = rds_fs_util.read_json_safe(_basis_path(pdir)) or {}
    manual_bp_note = ""
    bp_path = pdir / "blueprint.md"
    if bp_path.is_file():
        bp_txt = bp_path.read_text(encoding="utf-8-sig", errors="replace")
        m_sha = re.search(r"rds:paper_basis_sha=([0-9a-f]{16})", bp_txt)
        if not m_sha or (prev.get("basis_sha16") and m_sha.group(1) != prev.get("basis_sha16")):
            manual_bp_note = _first_nonempty_line(bp_path, 160)

    goal_line = _first_nonempty_line(root / "GOAL.md", 160)
    nb_line = _first_nonempty_line(root / "NOTEBOOK.md", 160)
    prog = rds_fs_util.read_json_safe(root / "program.json") or {}
    res_obj = rds_fs_util.read_json_safe(root / "RESULTS.json") or rds_fs_util.read_json_safe(pdir / "RESULTS.json") or {}
    tplan = rds_fs_util.read_json_safe(root / "TABLE_PLAN.json") or {}

    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("id") or "").strip()]
    confirmed_ids = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"confirmed", "verified", "passed"}]
    falsified_ids = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"falsified", "refuted"}]
    other_ids = [str(p["id"]) for p in props if str(p["id"]) not in set(confirmed_ids) | set(falsified_ids)]

    falsified_set = set(falsified_ids)
    prev_pl = prev.get("placement") if isinstance(prev.get("placement"), dict) else {}
    raw_main = list(main_ids if main_ids is not None else (prev_pl.get("main") or confirmed_ids[:4]))
    eff_main = list(dict.fromkeys(pid for pid in raw_main if pid not in falsified_set))
    used = set(eff_main) | falsified_set
    default_app = [pid for pid in confirmed_ids if pid not in used][:4]
    raw_app = appendix_ids if appendix_ids is not None else (prev_pl.get("appendix") or default_app)
    eff_app = list(dict.fromkeys(pid for pid in raw_app if pid not in used))
    used |= set(eff_app)
    default_res = [pid for pid in (confirmed_ids + other_ids) if pid not in used]
    raw_res = reserve_ids if reserve_ids is not None else (prev_pl.get("reserve") or default_res)
    eff_res = list(dict.fromkeys(pid for pid in raw_res if pid not in used))
    for pid in (confirmed_ids + other_ids):
        if pid not in used and pid not in eff_res:
            eff_res.append(pid)

    prop_by_id = {str(p["id"]): p for p in props}
    falsified_foil = ""
    if falsified_ids and falsified_ids[0] in prop_by_id:
        fp = prop_by_id[falsified_ids[0]]
        falsified_foil = f"{fp['id']}: {str(fp.get('title') or fp.get('result') or '')[:110]}"

    claims: list[dict[str, Any]] = []
    upgrade_tasks: list[dict[str, Any]] = [
        u for u in (prev.get("upgrade_tasks") or [])
        if isinstance(u, dict) and not str(u.get("id") or "").startswith("ST-")
    ]
    for st_row in _read_jsonl(pdir / ".rds" / "solve_tasks.jsonl"):
        if st_row.get("status") == "open" and not any(u.get("id") == st_row.get("id") for u in upgrade_tasks):
            upgrade_tasks.append({"id": st_row["id"], "target_prop": st_row.get("target_prop", ""), "kind": st_row.get("kind", "elevate_theory"), "title": st_row.get("title", "")})
    for pid in [*eff_main, *eff_app]:
        p_obj = prop_by_id.get(pid, {})
        headline = str(p_obj.get("title") or p_obj.get("statement") or pid).strip()
        scope_note = str(p_obj.get("scope") or p_obj.get("domain") or "").strip()
        forbid_q = list(p_obj.get("forbidden_quantifiers") or [])
        if pid in eff_main:
            claims.append({"id": pid, "evidence_ids": [pid], "headline": headline, "key_trick": str(p_obj.get("key_trick") or "").strip(), "scope_note": scope_note, "forbidden_quantifiers": forbid_q})
        if re.search(r"\bmod\b|assumption\s+[a-z0-9]+'|patch|workaround", headline + " " + scope_note, re.I):
            if not any(u.get("target_prop") == pid for u in upgrade_tasks):
                upgrade_tasks.append({"id": f"UPG-{pid}", "target_prop": pid, "kind": "elevate_theory", "title": f"Unify patchy assumption on {pid} before freezing prose"})

    null_cis, auto_bindings = _scan_results_summary(res_obj)
    if metric_bindings is not None:
        eff_bindings = list(metric_bindings)
    else:
        prev_by_id = {str(m.get("id")): m for m in (prev.get("metric_bindings") or []) if isinstance(m, dict) and m.get("id")}
        auto_ids = {str(m.get("id")) for m in auto_bindings}
        eff_bindings = [
            {**prev_by_id.get(str(m["id"]), {}), **m, "forbidden_units": m.get("forbidden_units") or prev_by_id.get(str(m["id"]), {}).get("forbidden_units") or []}
            for m in auto_bindings
        ] + [m for mid, m in prev_by_id.items() if mid not in auto_ids and not res_obj]
    results_sha = _sha16_obj(res_obj) if res_obj else ""
    lean_audit = _audit_lean_assets(root, pdir)
    abs_gauge = build_manuscript_view(pdir).get("abstract") or {"present": False}
    ev_sha = _sha16_obj({
        "goal": goal_line, "notebook": nb_line, "null_cis": null_cis, "results_sha16": results_sha,
        "metric_bindings": [(m.get("id"), m.get("value"), m.get("unit")) for m in eff_bindings],
        "lean_tier": lean_audit.get("tier"), "lean_quarantined": lean_audit.get("quarantined"),
        "props": [(p.get("id"), p.get("status"), p.get("title"), p.get("scope")) for p in props],
        "table_plan_keys": sorted(tplan.keys()) if isinstance(tplan, dict) else [],
    })

    preserved = {k: prev[k] for k in ("schema", "venue_caliper", "provenance_rule", "provenance", "standard_terminology_map", "registered_macros", "external_quarantine", "single_home_scope") if k in prev}
    core_payload = {
        "schema": str(prev.get("schema") or "rds-paper-basis/v1"),
        **preserved,
        "project_name": root.name,
        "thesis": (thesis or str(prev.get("thesis") or "") or goal_line or nb_line).strip(),
        "abt_foil": (foil or str(prev.get("abt_foil") or "") or falsified_foil).strip(),
        "running_example": (running_example or str(prev.get("running_example") or "") or nb_line).strip(),
        "placement": {"main": eff_main, "appendix": eff_app, "reserve": eff_res, "excluded": falsified_ids},
        "claims": claims,
        "sharpness_locks": list(sharpness_locks if sharpness_locks is not None else (prev.get("sharpness_locks") or [])),
        "metric_bindings": eff_bindings, "null_ci_locks": null_cis, "lean_audit": lean_audit,
        "upgrade_tasks": upgrade_tasks, "results_sha16": results_sha, "evidence_sha16": ev_sha,
    }
    basis_sha = _sha16_obj(core_payload)
    prev_sha = str(prev.get("basis_sha16") or "")
    card_rev = int(prev.get("card_rev") or 0) + (1 if basis_sha != prev_sha else 0)
    cards = list(prev.get("cards") or [])
    if manual_bp_note and (not cards or cards[-1].get("manual_blueprint_note") != manual_bp_note):
        cards.append({"rev": card_rev, "ts": _utc_now(), "manual_blueprint_note": manual_bp_note})

    basis = {**core_payload, "abstract_gauge": abs_gauge, "basis_sha16": basis_sha, "card_rev": max(1, card_rev), "updated_at": _utc_now(), "cards": cards[-10:]}
    _basis_path(pdir).write_text(json.dumps(basis, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if prev_sha and prev_sha != basis_sha and _grant_path(pdir).is_file():
        old_g = rds_fs_util.read_json_safe(_grant_path(pdir)) or {}
        if old_g.get("scope") != "copyedit":
            old_g["stale_after_recurate"] = True
            _grant_path(pdir).write_text(json.dumps(old_g, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    open_qs = open_user_questions(pdir)
    bp_path.write_text(_render_blueprint_md(basis), encoding="utf-8")
    grant_now = rds_fs_util.read_json_safe(_grant_path(pdir))
    (pdir / ".rds" / "NEXT.md").write_text(_render_next_md(basis, grant_now, open_qs), encoding="utf-8")
    basis["decision_card_zh"] = render_cocreation_card(basis, open_qs=open_qs)
    return basis


def record_human_grant(
    target: Path | None,
    *,
    scope: str,
    decision: str,
    candidate_id: str = "",
) -> dict[str, Any]:
    sc = (scope or "").strip().lower()
    if sc not in VALID_GRANT_SCOPES:
        raise ValueError(f"invalid grant scope {scope!r}; expected one of {sorted(VALID_GRANT_SCOPES)}")
    dec = " ".join((decision or "").split()).strip()
    if not dec:
        raise ValueError("human decision summary must be non-empty")
    _, pdir = _resolve_roots(target)
    basis = rds_fs_util.read_json_safe(_basis_path(pdir))
    if not isinstance(basis, dict) and sc != "copyedit":
        basis = compile_paper_basis(pdir)
    cand_sha = ""
    if candidate_id:
        cdir = pdir / ".rds" / "candidates" / candidate_id
        if not cdir.is_dir():
            raise ValueError(f"candidate workspace not found: {cdir}")
        cand_sha = canonical_tex_digest(cdir)
    grant = {
        "scope": sc, "decision": dec, "granted_by": "human_turn", "granted_at": _utc_now(),
        "basis_sha16": str((basis or {}).get("basis_sha16") or ""), "evidence_sha16": str((basis or {}).get("evidence_sha16") or ""),
        "canonical_preimage_sha16": canonical_tex_digest(pdir), "candidate_id": candidate_id,
        "candidate_tex_sha16": cand_sha, "stale_after_recurate": False,
    }
    (pdir / ".rds").mkdir(parents=True, exist_ok=True)
    _grant_path(pdir).write_text(json.dumps(grant, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if isinstance(basis, dict):
        (pdir / ".rds" / "NEXT.md").write_text(_render_next_md(basis, grant, open_user_questions(pdir)), encoding="utf-8")
    return grant


def stage_candidate(target: Path | None, draft_id: str) -> dict[str, Any]:
    did = re.sub(r"[^A-Za-z0-9._-]", "_", (draft_id or "wave1").strip()) or "wave1"
    _, pdir = _resolve_roots(target)
    cdir = pdir / ".rds" / "candidates" / did
    cdir.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for p in _collect_tex_files(pdir):
        rel = p.relative_to(pdir)
        dst = cdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        copied.append(rel.as_posix())
    for extra in ("paper_gate.json", "references.bib", "main.bib", "paper.bib"):
        if (ep := pdir / extra).is_file():
            shutil.copy2(ep, cdir / extra)
    return {"ok": True, "candidate_id": did, "candidate_dir": str(cdir), "copied_tex": copied}


def promote_candidate(target: Path | None, draft_id: str) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    did = (draft_id or "").strip()
    cdir = pdir / ".rds" / "candidates" / did
    if not did or not cdir.is_dir():
        return {"ok": False, "error": f"candidate workspace not found: {cdir}"}
    open_qs = open_user_questions(pdir)
    if open_qs:
        return {"ok": False, "error": f"OPEN-USER-QUESTION: answer {open_qs[0]['id']} ({open_qs[0]['question']}) before promotion"}
    grant = rds_fs_util.read_json_safe(_grant_path(pdir))
    if not isinstance(grant, dict) or grant.get("granted_by") != "human_turn" or grant.get("stale_after_recurate"):
        return {"ok": False, "error": "MISSING-HUMAN-GRANT: record `rds paper grant --scope promote` after human review"}
    if grant.get("scope") not in ("promote", "body", "wave1"):
        return {"ok": False, "error": f"GRANT-SCOPE-MISMATCH: grant scope {grant.get('scope')!r} cannot promote candidate"}
    if grant.get("candidate_id") and (
        grant.get("candidate_id") != did or grant.get("candidate_tex_sha16") != canonical_tex_digest(cdir)
    ):
        return {"ok": False, "error": "CANDIDATE-SHA-DRIFT: candidate changed after promotion grant; re-confirm grant"}
    if grant.get("canonical_preimage_sha16") and grant["canonical_preimage_sha16"] != canonical_tex_digest(pdir):
        return {"ok": False, "error": "PREIMAGE-SHA-DRIFT: canonical .tex changed outside candidate workspace"}
    chk = verify_paper_basis_contract(cdir, project_root=root, basis_override=_basis_path(pdir), grant_override=grant)
    if not chk["ok"]:
        return {"ok": False, "error": "; ".join(chk["errors"][:4]), "verification": chk}
    promoted: list[str] = []
    for p in _collect_tex_files(cdir):
        rel = p.relative_to(cdir)
        dst = pdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, dst)
        promoted.append(rel.as_posix())
    return {"ok": True, "candidate_id": did, "promoted_tex": promoted, "post_sha16": canonical_tex_digest(pdir)}


def emit_solve_task(
    target: Path | None,
    *,
    title: str,
    kind: str = "elevate_theory",
    target_prop: str = "",
    details: str = "",
) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    tpath = pdir / ".rds" / "solve_tasks.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    rows = _read_jsonl(tpath)
    tid = f"ST-{len(rows) + 1:03d}"
    rec = {
        "id": tid,
        "project_root": str(root),
        "title": " ".join((title or "").split()).strip(),
        "kind": (kind or "elevate_theory").strip(),
        "target_prop": (target_prop or "").strip(),
        "details": " ".join((details or "").split()).strip(),
        "status": "open",
        "created_at": _utc_now(),
    }
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def decide_and_record(
    target: Path | None,
    summary: str,
    *,
    record: bool = True,
    **decision_kwargs: Any,
) -> dict[str, Any]:
    """Evaluate decision quality/autonomy via `rds_research_audit.evaluate_decision` and log to `.rds/decisions.jsonl`."""
    import rds_research_audit as _rra

    ev = _rra.evaluate_decision(summary, **decision_kwargs)
    _, pdir = _resolve_roots(target)
    if record and pdir.is_dir():
        dpath = pdir / ".rds" / "decisions.jsonl"
        dpath.parent.mkdir(parents=True, exist_ok=True)
        rows = _read_jsonl(dpath)
        ev = {"id": f"DEC-{len(rows) + 1:03d}", "created_at": _utc_now(), **ev}
        with dpath.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return ev


def record_critique_pass(target: Path | None, *, mode: str, manuscript_sha: str) -> dict[str, Any]:
    """Track cross-mode review/reader/closeread/outline passes on distinct manuscript SHAs to stop 6-round edge erosion."""
    _, pdir = _resolve_roots(target)
    if not pdir.is_dir():
        return {"distinct_revisions_reviewed": 0, "edge_erosion_warning": False, "advice": ""}
    cpath = pdir / ".rds" / "critique_passes.json"
    prev = rds_fs_util.read_json_safe(cpath) or {}
    grant = rds_fs_util.read_json_safe(_grant_path(pdir)) or {}
    grant_ts = str(grant.get("granted_at") or "") if grant.get("scope") != "copyedit" else str(prev.get("last_grant_at") or "")
    passes = list(prev.get("passes") or []) if prev.get("last_grant_at", "") == grant_ts else []
    basis_now = rds_fs_util.read_json_safe(_basis_path(pdir)) or {}
    b_sha = str(basis_now.get("basis_sha16") or "")
    sha = (manuscript_sha or "").strip()
    if sha:
        passes.append({"mode": mode, "sha": sha, "basis_sha16": b_sha, "ts": _utc_now()})
    distinct_shas = list(dict.fromkeys(p["sha"] for p in passes if isinstance(p, dict) and p.get("sha")))
    if (pdir / ".rds").is_dir():
        cpath.write_text(
            json.dumps({"last_grant_at": grant_ts, "distinct_shas": distinct_shas, "passes": passes[-20:]}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    import rds_paper_ir_pack as _ir_pack

    rb = _ir_pack.evaluate_review_error_budget(pdir, basis_now)
    warn = len(distinct_shas) >= 3 or rb["exceeded"] or rb["at_cap"]
    advice = rb["message"] if (rb["exceeded"] or rb["at_cap"]) else (
        f"EDGE-EROSION-PASS-CAP: {len(distinct_shas)} distinct manuscript revisions have undergone self-critique "
        "without a fresh human sign-off; stop stacking defensive caveats, run `rds review --compare` to check "
        "`contribution_dilution_in`, or elevate the underlying theorem/method instead of narrowing prose."
        if warn
        else ""
    )
    return {
        "distinct_revisions_reviewed": len(distinct_shas),
        "review_budget": rb,
        "edge_erosion_warning": warn,
        "advice": advice,
    }


def attach_critique_pass(target: Path | None, res: dict[str, Any]) -> None:
    try:
        ee = record_critique_pass(target, mode=str(res.get("mode") or "review"), manuscript_sha=str(res.get("manuscript_sha") or ""))
        if ee.get("edge_erosion_warning"):
            res["edge_erosion_warning"], res["edge_erosion_advice"] = True, ee["advice"]
    except Exception:
        pass


def integrate_verify_checks(
    paper_target: Path | None, root: Path, checks_run: list[str], check_statuses: dict[str, str], errors: list[str], warnings: list[str]
) -> dict[str, int]:
    cov = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    if paper_target and paper_target.is_dir() and (any(paper_target.rglob("*.tex")) or (paper_target / ".rds" / "paper_basis.json").is_file()):
        pb_chk = verify_paper_basis_contract(paper_target, project_root=root)
        for k_cov in ("PASS", "FAIL", "UNKNOWN"):
            cov[k_cov] += int((pb_chk.get("coverage") or {}).get(k_cov, 0))
        if pb_chk.get("active_basis") or pb_chk.get("errors"):
            checks_run.append("paper_basis")
            check_statuses["paper_basis"] = "FAIL" if pb_chk.get("errors") else ("UNKNOWN" if cov["UNKNOWN"] > 0 else "PASS")
            errors.extend(f"paper_basis: {e}" for e in (pb_chk.get("errors") or []))
            warnings.extend(f"paper_basis: {w}" for w in (pb_chk.get("warnings") or []))
    return cov


def finalize_coverage_summary(cov: dict[str, int], check_statuses: dict[str, str]) -> dict[str, int]:
    for st_val in check_statuses.values():
        if st_val in ("PASS", "FAIL"): cov[st_val] += 1
        elif st_val in ("INCOMPLETE", "SKIPPED", "UNKNOWN"): cov["UNKNOWN"] += 1
    return cov


def verify_paper_basis_contract(
    paper_dir: Path,
    *,
    project_root: Path | None = None,
    basis_override: Path | None = None,
    grant_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """2-tier deterministic `Solve <-> PaperBasis <-> Manuscript` check with `PASS | FAIL | UNKNOWN` accounting."""
    root = project_root.resolve() if project_root is not None else _resolve_roots(paper_dir)[0]
    pdir = paper_dir.expanduser().resolve()
    bpath = basis_override if basis_override is not None else _basis_path(pdir)
    mv = build_manuscript_view(pdir)
    errors: list[str] = []
    warnings: list[str] = []
    coverage = {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}

    open_qs = open_user_questions(bpath.parent.parent if bpath.name == "paper_basis.json" else pdir, project_root=root)
    if open_qs:
        errors.append(f"OPEN-USER-QUESTION: unanswered researcher question `{open_qs[0]['id']}` ({open_qs[0]['question'][:80]})")
        coverage["FAIL"] += 1

    if not bpath.is_file():
        if mv["words_main"] > 0:
            coverage["UNKNOWN"] += 1
        return {"ok": not errors, "active_basis": False, "errors": errors, "warnings": warnings, "coverage": coverage, "view": mv}

    basis = rds_fs_util.read_json_safe(bpath) or {}
    grant = grant_override if grant_override is not None else rds_fs_util.read_json_safe(_grant_path(bpath.parent.parent))
    has_valid_grant = (
        isinstance(grant, dict)
        and grant.get("granted_by") == "human_turn"
        and grant.get("scope") in VALID_GRANT_SCOPES
        and not grant.get("stale_after_recurate")
        and (grant.get("scope") == "copyedit" or grant.get("basis_sha16") == basis.get("basis_sha16"))
    )
    if mv["words_main"] > 0 and not has_valid_grant:
        errors.append(
            "MISSING-HUMAN-GRANT: `.rds/paper_basis.json` has no valid human grant (`pitch_receipt` is advisory only); "
            "present the Chinese Co-Creation Card and record `rds paper grant --scope wave1`"
        )
        coverage["FAIL"] += 1
    elif has_valid_grant:
        coverage["PASS"] += 1
        if grant.get("scope") == "wave1":
            if mv["words_main"] == 0:
                errors.append("WAVE1-EMPTY-DRAFT: Wave-1 pilot has 0 manuscript words")
                coverage["FAIL"] += 1
            elif len(mv["sections_main"]) > 2 or mv["words_main"] > 1_950:
                errors.append(
                    f"WAVE1-SCOPE-EXCEEDED: grant is `wave1` (`Abstract + §1–§2`), but draft has "
                    f"{len(mv['sections_main'])} sections / {mv['words_main']} main words"
                )
                coverage["FAIL"] += 1

    prog = rds_fs_util.read_json_safe(root / "program.json") or {}
    live_res = rds_fs_util.read_json_safe(root / "RESULTS.json") or rds_fs_util.read_json_safe(pdir / "RESULTS.json") or {}
    if live_res and basis.get("results_sha16") and _sha16_obj(live_res) != basis.get("results_sha16"):
        errors.append("STALE-EVIDENCE-BINDING: `RESULTS.json` changed since `rds paper curate`; re-curate and re-confirm human grant")
        coverage["FAIL"] += 1
    pl = basis.get("placement") if isinstance(basis.get("placement"), dict) else {}
    buckets = {b: [str(x) for x in (pl.get(b) or [])] for b in ("main", "appendix", "reserve", "excluded")}
    falsified_live = {
        str(p["id"]) for p in (prog.get("propositions") or [])
        if isinstance(p, dict) and str(p.get("status") or "").lower() in {"falsified", "refuted"}
    } | set(buckets["excluded"])
    bad_main_falsified = sorted((set(buckets["main"]) | set(buckets["appendix"])) & falsified_live)
    if bad_main_falsified:
        errors.append(f"FALSIFIED-CLAIM-IN-MAIN: falsified proposition(s) {', '.join(bad_main_falsified)} placed in main/appendix")
        coverage["FAIL"] += 1
    seen_b: set[str] = set()
    dup_b: list[str] = []
    for b_list in buckets.values():
        for x in b_list:
            if x in seen_b and x not in dup_b:
                dup_b.append(x)
            seen_b.add(x)
    if dup_b:
        errors.append(f"PLACEMENT-OVERLAP: proposition(s) {', '.join(dup_b)} appear in multiple PaperBasis placement buckets")
        coverage["FAIL"] += 1
    assigned = {str(x) for bucket in VALID_PLACEMENTS for x in (pl.get(bucket) or [])}
    unassigned = [
        str(p["id"])
        for p in (prog.get("propositions") or [])
        if isinstance(p, dict) and str(p.get("id") or "").strip() and str(p["id"]) not in assigned
    ]
    if unassigned:
        errors.append(f"UNASSIGNED-SOLVE-OUTCOME: program.json proposition(s) {', '.join(unassigned[:6])} missing from PaperBasis")
        coverage["FAIL"] += 1
    elif assigned:
        coverage["PASS"] += 1

    expanded = mv["expanded"]
    main_plain = latex_text.latex_to_text(mv["main_body"])
    full_plain = latex_text.latex_to_text(expanded)
    for rid in (pl.get("reserve") or []):
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(str(rid))}(?![A-Za-z0-9_-])", full_plain):
            errors.append(f"RESERVE-LEAK: Next-Paper Reserve outcome `{rid}` leaked into manuscript text")
            coverage["FAIL"] += 1
    for eid in (pl.get("excluded") or []):
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(str(eid))}(?![A-Za-z0-9_-])", main_plain):
            warnings.append(f"EXCLUDED-MENTIONED: falsified/excluded ID `{eid}` appears in main text (verify foil-only usage)")

    for cl in (basis.get("claims") or []):
        if not isinstance(cl, dict):
            continue
        for fq in (cl.get("forbidden_quantifiers") or []):
            fq_s = str(fq).strip()
            if fq_s and re.search(re.escape(fq_s), expanded, re.I):
                errors.append(f"CLAIM-SCOPE-ESCALATION: claim `{cl.get('id')}` asserts unproved quantifier/scope `{fq_s}`")
                coverage["FAIL"] += 1
        if not cl.get("evidence_ids"):
            coverage["UNKNOWN"] += 1
        else:
            coverage["PASS"] += 1

    for mb in (basis.get("metric_bindings") or []):
        if not isinstance(mb, dict) or not isinstance(mb.get("value"), (int, float)):
            continue
        val = float(mb["value"])
        val_tok = f"{abs(val):g}"
        for sent in re.split(r"(?<=[.!?。！？])\s+", full_plain):
            if val_tok not in sent:
                continue
            for bad_u in (mb.get("forbidden_units") or []):
                if bad_u and re.search(rf"\b{re.escape(str(bad_u))}\b", sent, re.I):
                    errors.append(
                        f"METRIC-UNIT-MISMATCH: value `{val}` (`{mb.get('unit')}`) mislabeled as `{bad_u}` in `{sent[:90]}`"
                    )
                    coverage["FAIL"] += 1
            if mb.get("sign") == "negative" and re.search(rf"(?:\+|\bimproves?\s+by\s+){re.escape(val_tok)}\b", sent, re.I):
                errors.append(f"METRIC-SIGN-FLIP: negative delta `{val}` flipped positive in `{sent[:90]}`")
                coverage["FAIL"] += 1

    for nc in (basis.get("null_ci_locks") or []):
        lbl = str(nc.get("label") or "").strip()
        if lbl and any(
            lbl.lower() in s.lower() and _POS_WIN_RE.search(s) and not _NEGATED_WIN_RE.search(s)
            for s in re.split(r"(?<=[.!?])\s+", full_plain)
        ):
            errors.append(f"NULL-CI-OVERCLAIM: `{lbl}` has cross-zero 95% CI {nc.get('ci95')} but prose claims significant win")
            coverage["FAIL"] += 1

    lean_info = basis.get("lean_audit") or {}
    if lean_info.get("quarantined") and _LEAN_CLAIM_RE.search(full_plain):
        errors.append(
            f"LEAN-OVERCLAIM-UNVERIFIED: prose claims Lean 4 formal verification while Lean audit tier is `{lean_info.get('tier')}`"
        )
        coverage["FAIL"] += 1

    abs_now = mv.get("abstract") or {}
    if abs_now.get("present"):
        if abs_now.get("band") == "overlong":
            errors.append(f"ABSTRACT-OVERLONG: {abs_now['gauge']}")
            coverage["FAIL"] += 1
        elif abs_now.get("band") == "warn":
            warnings.append(f"ABSTRACT-LONG: {abs_now['gauge']}")

    import rds_paper_ir_pack as _ir_pack
    import rds_toolkits as _rtk

    t_errs, t_warns = _ir_pack.check_basis_terminology_and_scope(basis, mv)
    for te in t_errs:
        errors.append(te)
        coverage["FAIL"] += 1
    warnings.extend(t_warns)

    rb = _ir_pack.evaluate_review_error_budget(pdir, basis)
    if rb.get("exceeded"):
        warnings.append(rb["message"])

    prof_info = _rtk.infer_project_profile(root)
    n_prose_thms = len(_THM_BLOCK_RE.findall(mv["main_body"]))
    n_curated_main = len(pl.get("main") or [])
    if n_curated_main and n_prose_thms > n_curated_main + 2 and not prof_info.get("exempt_helper_lemma_count"):
        warnings.append(
            f"SPINE-COUNT-DRIFT: main body has {n_prose_thms} formal theorem/lemma blocks vs {n_curated_main} curated main claims; "
            "move helper lemmas to Appendix"
        )
        coverage["UNKNOWN"] += n_prose_thms - n_curated_main

    return {"ok": not errors, "active_basis": True, "errors": errors, "warnings": warnings, "coverage": coverage, "view": mv}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds paper", description="Human-AI co-creation PaperBasis & candidate cockpit.")
    sub = ap.add_subparsers(dest="subcmd")

    p_cur = sub.add_parser("curate", help="Compile solve outcomes into .rds/paper_basis.json & <=22L Chinese card")
    p_cur.add_argument("target", nargs="?", type=Path, default=None)
    p_cur.add_argument("--thesis", default="")
    p_cur.add_argument("--foil", default="")
    p_cur.add_argument("--example", default="")
    p_cur.add_argument("--main", default="", help="Comma-separated main claim IDs")
    p_cur.add_argument("--appendix", default="", help="Comma-separated appendix IDs")
    p_cur.add_argument("--reserve", default="", help="Comma-separated next-paper reserve IDs")
    p_cur.add_argument("--json", action="store_true")

    p_gr = sub.add_parser("grant", help="Record explicit human creative choice (`wave1|body|promote|copyedit`)")
    p_gr.add_argument("target", nargs="?", type=Path, default=None)
    p_gr.add_argument("--scope", required=True, choices=sorted(VALID_GRANT_SCOPES))
    p_gr.add_argument("--decision", required=True)
    p_gr.add_argument("--candidate", default="")

    p_q = sub.add_parser("question", help="Log or resolve an open researcher scientific/proof question")
    p_q.add_argument("text", help="Question text (or answer summary with --resolve)")
    p_q.add_argument("--target", type=Path, default=None)
    p_q.add_argument("--resolve", default="", help="Question ID to mark answered (or 'latest')")

    p_st = sub.add_parser("stage", help="Create/refresh zero-ACL candidate workspace `.rds/candidates/<id>/`")
    p_st.add_argument("target", nargs="?", type=Path, default=None)
    p_st.add_argument("--id", default="wave1")

    p_pr = sub.add_parser("promote", help="Verify grant + firewall and promote candidate `.tex` to canonical paper dir")
    p_pr.add_argument("target", nargs="?", type=Path, default=None)
    p_pr.add_argument("--id", required=True)

    p_el = sub.add_parser("elevate", help="Emit a `Paper -> Solve` method/proof upgrade ticket (`SolveTask`)")
    p_el.add_argument("title")
    p_el.add_argument("--target", type=Path, default=None)
    p_el.add_argument("--kind", default="elevate_theory", choices=("elevate_theory", "simplify_method", "fix_gap", "five_min_probe"))
    p_el.add_argument("--prop", default="")
    p_el.add_argument("--details", default="")

    p_dc = sub.add_parser("decide", help="4-gate decision quality & autonomy triage (`AUTONOMOUS_EXECUTE` vs `PROBE_FIRST` vs `PARETO`)")
    p_dc.add_argument("summary")
    p_dc.add_argument("--target", type=Path, default=None)
    p_dc.add_argument("--chosen", default="elevate_proof")
    p_dc.add_argument("--alt", default="none")
    p_dc.add_argument("--elevation-available", action="store_true")
    p_dc.add_argument("--gpu-min", type=float, default=0.0)
    p_dc.add_argument("--probe-min", type=float, default=0.0)
    p_dc.add_argument("--subtasks", type=int, default=1)
    p_dc.add_argument("--parallel-workers", type=int, default=1)
    p_dc.add_argument("--rationale", default="")
    p_dc.add_argument("--deadline", action="store_true")
    p_dc.add_argument("--unprobed", action="store_true")
    p_dc.add_argument("--falsify-line", default="")
    p_dc.add_argument("--ab-poll", action="store_true")
    p_dc.add_argument("--changes-goal-or-sampling", action="store_true")
    p_dc.add_argument("--deletes-prose-or-component", action="store_true")
    p_dc.add_argument("--failures", type=int, default=0)
    p_dc.add_argument("--dry-run", action="store_true")

    p_pk = sub.add_parser("pack", help="Export self-contained Semantic IR Pack (`.rds/semantic_ir_pack.md`) or sanitized `.zip`")
    p_pk.add_argument("target", nargs="?", type=Path, default=None)
    p_pk.add_argument("--out", type=Path, default=None)
    p_pk.add_argument("--zip", dest="zip_out", type=Path, default=None, help="Export clean-room collaboration/execution .zip bundle")
    p_pk.add_argument("--audience", default="peer_review", choices=("peer_review", "external_agent_critique", "remote_gpu_runner", "newcomer_onboarding"))
    p_pk.add_argument("--allow", default="", help="Comma-separated relative paths allowlisted into .zip")
    p_pk.add_argument("--json", action="store_true")

    p_stat = sub.add_parser("status", help="Show post-`/compact` NEXT.md recovery & tri-state coverage")
    p_stat.add_argument("target", nargs="?", type=Path, default=None)
    p_stat.add_argument("--json", action="store_true")

    args = ap.parse_args(argv)
    if not args.subcmd:
        ap.print_help()
        return 0
    if args.subcmd == "curate":
        _csv = lambda s: [x.strip() for x in s.split(",") if x.strip()] if s else None
        basis = compile_paper_basis(
            args.target, thesis=args.thesis, foil=args.foil, running_example=args.example,
            main_ids=_csv(args.main), appendix_ids=_csv(args.appendix), reserve_ids=_csv(args.reserve),
        )
        print(json.dumps(basis, ensure_ascii=False, indent=2) if args.json else basis["decision_card_zh"], end="")
        return 0
    if args.subcmd == "pack":
        import rds_paper_ir_pack as _ir_pack

        if args.zip_out is not None:
            allow = [x.strip() for x in args.allow.split(",") if x.strip()] if args.allow else None
            zres = _ir_pack.export_cleanroom_handoff_zip(args.target, args.zip_out, audience=args.audience, allowlist=allow)
            print(json.dumps(zres, ensure_ascii=False, indent=2))
            return 0
        pk = _ir_pack.build_semantic_ir_pack(args.target, out_path=args.out)
        print(json.dumps(pk, ensure_ascii=False, indent=2) if args.json else pk["markdown"], end="")
        return 0
    if args.subcmd == "grant":
        g = record_human_grant(args.target, scope=args.scope, decision=args.decision, candidate_id=args.candidate)
        print(json.dumps(g, ensure_ascii=False))
        return 0
    if args.subcmd == "question":
        _, pdir = _resolve_roots(args.target)
        if args.resolve:
            qid = "" if args.resolve == "latest" else args.resolve
            rec = resolve_user_question(pdir, qid, args.text)
        else:
            rec = add_user_question(pdir, args.text)
        print(json.dumps(rec, ensure_ascii=False))
        return 0
    if args.subcmd == "stage":
        print(json.dumps(stage_candidate(args.target, args.id), ensure_ascii=False))
        return 0
    if args.subcmd == "promote":
        res = promote_candidate(args.target, args.id)
        print(json.dumps(res, ensure_ascii=False))
        return 0 if res.get("ok") else 1
    if args.subcmd == "elevate":
        print(json.dumps(emit_solve_task(args.target, title=args.title, kind=args.kind, target_prop=args.prop, details=args.details), ensure_ascii=False))
        return 0
    if args.subcmd == "decide":
        dec_res = decide_and_record(
            args.target, args.summary, record=not args.dry_run, chosen_kind=args.chosen, alternative_kind=args.alt,
            elevation_available=args.elevation_available, gpu_minutes=args.gpu_min, cpu_probe_minutes=args.probe_min,
            subtasks=args.subtasks, parallel_workers=args.parallel_workers, rationale=args.rationale, deadline_freeze=args.deadline,
            probed_yet=not args.unprobed, falsification_line=args.falsify_line, ab_poll=args.ab_poll,
            changes_goal_or_sampling=args.changes_goal_or_sampling,
            deletes_prose_or_verified_component=args.deletes_prose_or_component, consecutive_failures=args.failures,
        )
        print(json.dumps(dec_res, ensure_ascii=False))
        return 0 if dec_res.get("quality_ok") else 1
    root, pdir = _resolve_roots(args.target)
    chk = verify_paper_basis_contract(pdir, project_root=root)
    nxt = (pdir / ".rds" / "NEXT.md").read_text(encoding="utf-8", errors="replace") if (pdir / ".rds" / "NEXT.md").is_file() else ""
    if args.json:
        print(json.dumps({"next_md": nxt, **chk}, ensure_ascii=False))
    else:
        print(nxt or f"Paper dir: {pdir} (no .rds/paper_basis.json yet; run `rds paper curate`)")
        print(f"Coverage : PASS={chk['coverage']['PASS']} FAIL={chk['coverage']['FAIL']} UNKNOWN={chk['coverage']['UNKNOWN']}")
    return 0 if chk["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
