"""Human-AI co-creation PaperBasis compiler, candidate staging, semantic firewall & 2-round review budget (`rds.doc.paper_basis`).

Zero LLM tokens. Bridges `solve` outcomes (`GOAL.md`, `NOTEBOOK.md`, `program.json`, `RESULTS.json`,
`TABLE_PLAN.json`, Lean cones, `.rds/state.json` <=4 slots) to `paper` creation with:
  - `MAX_SELF_REVIEW_ROUNDS = 2` shared cross-mode budget keyed by `(paper_root, full_evidence_sha256)`
  - Two-phase `HumanGrant` (`wave1 | body | promote | copyedit`) + `.rds/candidates/<id>/` staging
  - 2-tier semantic firewall (`PASS | FAIL | UNKNOWN`) + `ArtifactReceipt` + `DomainStatus`
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.doc.audit_narrative as audit_narrative
import rds.doc.audit_prose as audit_prose
import rds.doc.cleanroom as cleanroom
import rds.doc.review_triage as review_triage
import rds.doc.tex_parse as tex_parse
import rds.kernel.fs as kfs
import rds.kernel.state as kstate
import rds.kernel.workspace as kws
import rds.solve.audit as solve_audit
import rds.solve.symbolic as solve_symbolic

_AD_HOC_CLASS_MACRO_RE = re.compile(r"\\mathcal\{[A-Z]\}_\{(?:0|>0|<0|\\infty|[+-]?\d+)\}|\\mathcal\{U\}_\{[^}]+\}|\\mathcal\{U\}_[0-9A-Za-z]")
_PROTOCOL_DISCLAIMER_RE = re.compile(r"(?:\bseed\s+\d+\b|无验证集|\b(?:no|without)\s+(?:held[- ]out\s+)?validation(?:\s+set)?\b|\bexploratory\s+only\b|\bfor\s+all\s+uniformly\s+Lipschitz,\s+input-independent\b)", re.I)


def check_basis_terminology_and_scope(basis: dict[str, Any], mv: dict[str, Any]) -> tuple[list[str], list[str]]:
    errors, expanded = [], str(mv.get("expanded") or "")
    if not expanded:
        return errors, []
    tmap = basis.get("standard_terminology_map") if isinstance(basis.get("standard_terminology_map"), dict) else {}
    for bad_coinage, std_term in tmap.items():
        if bad_coinage and bad_coinage in expanded:
            errors.append(f"NON-STANDARD-COINAGE: coined term `{bad_coinage}` used in manuscript; replace with `{std_term}`")
    allowed = set(basis.get("registered_macros") or [])
    for m in _AD_HOC_CLASS_MACRO_RE.finditer(expanded):
        if m.group(0) not in allowed:
            errors.append(f"UNREGISTERED-CLASS-CODE: ad-hoc macro `{m.group(0)}` not in standard terminology registry")
    for q_claim in (str(x).strip() for x in (basis.get("external_quarantine") or []) if str(x).strip()):
        if re.search(rf"(?:proved\s+by|as\s+established\s+in|by\s+Theorem)[^.\n]{{0,60}}{re.escape(q_claim)}", expanded, re.I):
            errors.append(f"QUARANTINED-EXTERNAL-PREMISE: unverified external claim `{q_claim}` cited as proved premise")
    if basis.get("single_home_scope", True):
        abs_m = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", expanded, re.S | re.I)
        concl_m = re.search(r"\\section\*?\{(?:Conclusion|Concluding Remarks|Discussion)[^}]*\}(.*?)(?:\\section|\\appendix|\\end\{document\}|$)", expanded, re.S | re.I)
        for zone_name, seg in (("Abstract", abs_m.group(1) if abs_m else ""), ("Conclusion", concl_m.group(1) if concl_m else "")):
            if seg and _PROTOCOL_DISCLAIMER_RE.search(seg):
                errors.append(f"SINGLE-HOME-SCOPE-BREACH: protocol/regularity caveat leaked into {zone_name}; state once in Standing Setup or Limitations")
    return errors, []


def render_cocreation_card(basis: dict[str, Any], *, open_qs: list[dict[str, Any]] | None = None) -> str:
    _c = lambda v, n=120: (s[: n - 1] + "…") if len(s := " ".join(str(v or "").split())) > n else s
    pl = basis.get("placement") or {}
    mains, apps, resv, excl = pl.get("main") or [], pl.get("appendix") or [], pl.get("reserve") or [], pl.get("excluded") or []
    abs_g = basis.get("abstract_gauge") if isinstance(basis.get("abstract_gauge"), dict) else {}
    lines = [
        f"### 论文共创决策卡（card@{basis.get('card_rev', 1)}）",
        f"- **核心主命题（Thesis）**：{_c(basis.get('thesis')) or '待选定'}",
        f"- **开篇靶子（ABT Foil）**：{_c(basis.get('abt_foil')) or '待选定'}",
        f"- **贯穿玩具例**：{_c(basis.get('running_example')) or '待锁定'}",
        f"- **主干（{len(mains)}）**：{', '.join(mains[:5]) or '未选定'} · 附录 `{len(apps)}` · 留存 `{len(resv)}` · 剔除 `{len(excl)}`",
        f"- **摘要标尺**：{_c(abs_g.get('gauge'), 110) if abs_g.get('present') else '目标 130–190 词 · <=1920 字符'}",
    ]
    if open_qs:
        lines.append(f"- **优先回答**：`{open_qs[0]['id']}` {_c(open_qs[0]['question'], 90)}")
    out = "\n".join(lines[:22])
    return (out[:948] + "…\n") if len(out) > 950 else (out + "\n")


def render_blueprint_md(basis: dict[str, Any]) -> str:
    pl = basis.get("placement") or {}
    lines = [
        f"# Paper Blueprint — {basis.get('project_name', 'Manuscript')}",
        f"<!-- rds:paper_basis_sha={basis.get('basis_sha16', '')} evidence_sha={basis.get('evidence_sha16', '')} -->",
        f"- **Thesis**: {basis.get('thesis') or 'TBD'} | **Foil**: {basis.get('abt_foil') or 'TBD'} | **Example**: {basis.get('running_example') or 'TBD'}",
        *[f"- **`{c['id']}`**: {c['headline']}" + (f" *(Scope: {c['scope_note']})*" if c.get("scope_note") else "") for c in (basis.get("claims") or [])],
        f"- **Main**: {', '.join(pl.get('main') or []) or 'none'} | **Appendix**: {', '.join(pl.get('appendix') or []) or 'none'} | **Reserve**: {', '.join(pl.get('reserve') or []) or 'none'} | **Excluded**: {', '.join(pl.get('excluded') or []) or 'none'}",
    ]
    return "\n".join(lines) + "\n"


def render_next_md(basis: dict[str, Any], grant: dict[str, Any] | None, open_qs: list[dict[str, Any]]) -> str:
    g_match = bool(grant and grant.get("basis_sha16") == basis.get("basis_sha16"))
    pl = basis.get("placement") or {}
    lines = [
        f"# RDS Paper Cockpit State (basis={basis.get('basis_sha16', '')})",
        f"- Grant: `{str((grant or {}).get('scope') or 'none') if g_match else 'none (awaiting human sign-off)'}` | Open Qs: `{len(open_qs)}`",
        f"- Thesis: {str(basis.get('thesis') or '')[:120]} | Main: {', '.join((pl.get('main') or [])[:5]) or 'none'} | Reserve: {', '.join((pl.get('reserve') or [])[:6]) or 'none'}",
    ]
    if open_qs:
        lines.append(f"- BLOCKING STEP 0: Answer `{open_qs[0]['id']}`: {open_qs[0]['question'][:100]}")
    return "\n".join(lines[:16]) + "\n"


def render_semantic_ir_markdown(pack: dict[str, Any]) -> str:
    b, pl = pack["basis"], pack["basis"].get("placement") or {}
    lean, rb = pack["basis"].get("lean_audit") or {}, pack["review_budget"]
    claim_lines = [
        f"- **`{c.get('id')}`**: {c.get('headline')}"
        + (f" | Trick: {c['key_trick']}" if c.get("key_trick") else "")
        + (f" | Scope: {c['scope_note']}" if c.get("scope_note") else "")
        + (f" | Forbidden quantifiers: {c['forbidden_quantifiers']}" if c.get("forbidden_quantifiers") else "")
        for c in (b.get("claims") or [])[:8] if isinstance(c, dict)
    ]
    lines = [
        f"# Research Summary & Semantic IR — {b.get('project_name', 'Project')}",
        f"<!-- rds:basis={b.get('basis_sha16', '')} evidence={b.get('evidence_sha16', '')} generated={pack['generated_at']} -->",
        f"> **Core Takeaway**: {b.get('thesis') or 'Core research objective and verified outcomes.'} (Review budget: `{rb['rounds_used']}/{rb['max_rounds']}`).",
        "", "## 1. Problem, Foil & Example",
        f"- **Thesis**: {b.get('thesis') or '(unset)'} | **Foil**: {b.get('abt_foil') or '(unset)'} | **Example**: {b.get('running_example') or '(unset)'}",
        "", "## 2. Main Claims & Outcome Cut",
        *claim_lines,
        f"- **Main (`{len(pl.get('main') or [])}`)**: {', '.join(pl.get('main') or []) or 'none'} "
        f"| **Appendix (`{len(pl.get('appendix') or [])}`)**: {', '.join(pl.get('appendix') or []) or 'none'} "
        f"| **Reserve**: {', '.join(pl.get('reserve') or []) or 'none'} | **Excluded**: {', '.join(pl.get('excluded') or []) or 'none'}",
        "", "## 3. Verified Locks",
        f"- **Lean 4 Assets**: `{lean.get('tier')}` ({lean.get('count', 0)} file(s))"
        + (" [STATIC-CLEAN / COMPILER-UNVERIFIED]" if lean.get("quarantined") else ""),
        *[f"- **Metric `{m.get('id')}`**: `{m.get('value')}` `{m.get('unit') or ''}` (sign={m.get('sign')})" for m in (b.get("metric_bindings") or [])[:10] if isinstance(m, dict)],
        *[f"- **Null 95% CI Lock**: `{nc.get('label')}` CI={nc.get('ci95')}" for nc in (b.get("null_ci_locks") or [])[:6] if isinstance(nc, dict)],
    ]
    open_qs = pack.get("open_questions") or []
    upgs = [u for u in (b.get("upgrade_tasks") or []) if isinstance(u, dict)]
    if open_qs or upgs or rb.get("message"):
        lines.extend(["", "## 4. Open Questions & Review Budget"])
        lines.extend(f"- **Open Question `{q.get('id')}`**: {q.get('question')}" for q in open_qs[:5])
        lines.extend(f"- **0-GPU Elevation `{u.get('id')}`**: {u.get('title')}" for u in upgs[:5])
        if rb.get("message"):
            lines.append(f"- **Review Error Budget**: {rb['message']}")
    return "\n".join(lines[:120]) + "\n"

MAX_SELF_REVIEW_ROUNDS: int = 2
VALID_GRANT_SCOPES = frozenset({"wave1", "body", "promote", "copyedit"})
VALID_PLACEMENTS = frozenset({"main", "appendix", "reserve", "excluded"})
_EXCLUDED_TEX_DIRS = tex_parse.EXCLUDED_TEX_DIRS | frozenset({".rds", ".gate_cache", "reviews", "review_out", "build"})
_APPENDIX_SPLIT_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_SEC_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_THM_BLOCK_RE = re.compile(r"\\begin\{(theorem|thm|proposition|prop|lemma|corollary|cor)\*?\}(.*?)\\end\{\1\*?\}", re.S | re.I)
_LEAN_CLAIM_RE = re.compile(r"\b(?:machine[- ]checked|formally\s+(?:verified|proved|proven)|verified\s+in\s+Lean\s*4?|Lean\s*4?\s+proof)\b", re.I)
_POS_WIN_RE = re.compile(r"\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))\b", re.I)
_NEGATED_WIN_RE = re.compile(
    r"\b(?:not\s+the\s+case\s+that|not|no|never|without|neither|fails?\s+to|did\s+not|does\s+not|do\s+not|cannot)\b"
    r"[^.!?]{0,45}\b(?:significantly\s+(?:improves?|outperforms?|reduces?|beats?)|statistically\s+significant\s+(?:gain|improvement|win))",
    re.I,
)


def _sha64_obj(obj: Any) -> str:
    return kfs.sha256_json(obj)


def _sha16_obj(obj: Any) -> str:
    return _sha64_obj(obj)[:16]


def _first_nonempty_line(path: Path, limit: int = 140) -> str:
    if not path.is_file():
        return ""
    for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if len(s := ln.strip().lstrip("#>-* ").strip()) >= 6:
            return s[:limit]
    return ""


def _resolve_roots(target: Path | None = None) -> tuple[Path, Path]:
    ws = kws.discover_workspace(target)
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


# ── Open Researcher Questions ────────────────────────────────────────────────

def add_user_question(paper_dir: Path, question: str) -> dict[str, Any]:
    q = " ".join((question or "").split()).strip()
    if not q:
        raise ValueError("question text must be non-empty")
    qpath = _questions_path(paper_dir)
    rows = kfs.read_jsonl(qpath)
    max_n = max((int(m.group(1)) for r in rows if (m := re.search(r"(\d+)$", str(r.get("id") or "")))), default=0)
    rec = {"id": f"Q{max_n + 1:02d}", "question": q, "status": "open", "created_at": kfs.utc_now(), "answer": ""}
    kfs.append_jsonl(qpath, rec)
    return rec


def resolve_user_question(paper_dir: Path, qid: str, answer_summary: str) -> dict[str, Any]:
    qpath = _questions_path(paper_dir)
    rows = kfs.read_jsonl(qpath)
    target_id = "" if (qid or "").strip() == "latest" else (qid or "").strip()
    updated = None
    for r in (rows if target_id else list(reversed(rows))):
        if (target_id and r.get("id") == target_id) or (not target_id and r.get("status") == "open"):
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


# ── Manuscript View & Digest ─────────────────────────────────────────────────

def _collect_tex_files(paper_dir: Path) -> list[Path]:
    if not paper_dir.is_dir():
        return []
    return [
        p for p in sorted(paper_dir.rglob("*.tex"))
        if not (_EXCLUDED_TEX_DIRS & set((rel := p.relative_to(paper_dir)).parts))
        and not p.name.endswith("_zh.tex") and "sections_zh" not in rel.parts
    ]


def canonical_tex_digest(paper_dir: Path) -> str:
    h = hashlib.sha256()
    for p in _collect_tex_files(paper_dir):
        h.update(p.relative_to(paper_dir).as_posix().encode("utf-8") + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()[:16]


def build_manuscript_view(paper_dir: Path) -> dict[str, Any]:
    """Expand `\\input`/`\\include` from root `.tex` (cross-checked with `.fls` when present)."""
    texs = _collect_tex_files(paper_dir)
    if not texs:
        return {"expanded": "", "main_body": "", "appendix_body": "", "words_main": 0, "sections_main": [], "files": [], "abstract": {"present": False}}
    cfg = kfs.read_json_safe(paper_dir / "paper_gate.json") or {}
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
        expanded = tex_parse.expand_tex_inputs(
            root_tex, root_dir=paper_dir, loaded=seen, strip_comments=True, mask_macros=True,
            strip_comment_envs=True, preserve_verbatim=True, exclude_dirs=_EXCLUDED_TEX_DIRS, preserve_newlines=True,
        )
    else:
        expanded = "\n\n".join(tex_parse.strip_tex_comments(p.read_text(encoding="utf-8-sig", errors="replace")) for p in texs)
        seen = {p.resolve() for p in texs}
    parts = _APPENDIX_SPLIT_RE.split(expanded, maxsplit=1)
    main_body, appendix_body = parts[0], (parts[1] if len(parts) > 1 else "")
    words_main = len(re.findall(r"[A-Za-z0-9]+|[\u4e00-\u9fff]", tex_parse.latex_to_text(main_body)))
    secs_main = [m.group(1).strip() for m in _SEC_RE.finditer(main_body)]
    fls_inputs = [
        ln[6:].strip() for ln in (root_tex.with_suffix(".fls").read_text(encoding="utf-8", errors="replace").splitlines() if (root_tex is not None and root_tex.with_suffix(".fls").is_file()) else [])
        if ln.startswith("INPUT ") and ln.strip().lower().endswith(".tex")
    ]
    return {
        "expanded": expanded, "main_body": main_body, "appendix_body": appendix_body,
        "words_main": words_main, "sections_main": secs_main, "abstract": audit_narrative.measure_abstract(expanded),
        "files": [p.relative_to(paper_dir).as_posix() for p in sorted(seen) if p.is_relative_to(paper_dir)],
        "fls_tex_count": len(set(fls_inputs)),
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
            if "unit" in node and (val_k := next((k for k in ("value", "mean", "point", "delta") if isinstance(node.get(k), (int, float)) and not isinstance(node.get(k), bool)), None)):
                val = float(node[val_k])
                bindings.append({"id": str(node.get("id") or node.get("name") or trail or f"M{len(bindings) + 1}"), "value": val, "unit": str(node.get("unit") or "").strip(),
                                 "sign": "negative" if val < 0 else ("positive" if val > 0 else "zero"), "forbidden_units": list(node.get("forbidden_units") or [])})
            for k, v in node.items():
                _walk(v, f"{trail}.{k}" if trail else str(k))
        elif isinstance(node, list):
            for idx, v in enumerate(node):
                _walk(v, f"{trail}[{idx}]")
    _walk(results_obj, "")
    return null_cis, bindings


def _audit_lean_assets(project_root: Path, paper_dir: Path) -> dict[str, Any]:
    lean_files: list[Path] = []
    if project_root.is_dir():
        lean_files.extend(p.resolve() for p in sorted(project_root.glob("*.lean")) if p.resolve() not in lean_files)
    for base in (paper_dir, project_root / "proofs", project_root / "lean", project_root / "src"):
        if base.is_dir():
            for p in sorted(base.rglob("*.lean")):
                if p.resolve() not in lean_files and not ({".lake", ".git", ".rds"} & set(p.parts)):
                    lean_files.append(p.resolve())
    if not lean_files:
        return {"count": 0, "tier": "NONE", "quarantined": False, "files": []}
    rep = solve_symbolic.audit_lean_cone(lean_files, search_roots=[paper_dir, project_root, project_root / "proofs", project_root / "lean"])
    tier_s = str(rep.get("tier") or "T0_SKETCH")
    k_ok = bool(rep.get("kernel_verified")) if "kernel_verified" in rep else not tier_s.startswith(("T0", "T1"))
    return {"count": len(rep.get("visited_files") or lean_files), "tier": tier_s, "quarantined": not k_ok,
            "errors": list(rep.get("errors") or [])[:6], "files": [p.name for p in lean_files[:8]]}


# ── PaperBasis Compile, Init, Grant, Staging & Promotion ─────────────────────

def init_paper_basis(paper_dir: Path, *, venue: str = "icml", force: bool = False) -> dict[str, Any]:
    """Scaffold `.rds/paper_basis.json` with 2-paper Venue Caliper + seeded provenance."""
    pdir = Path(paper_dir).expanduser().resolve()
    pdir = pdir.parent if pdir.is_file() else pdir
    dest = _basis_path(pdir)
    if dest.exists() and not force:
        return {"ok": True, "created": False, "path": str(dest), "note": "existing paper_basis.json preserved"}
    prov_seed, seen_names = [], set()
    for cand in (pdir / "results" / "number_provenance.json", pdir / "number_provenance.json", pdir.parent / "RESULTS.json", pdir / "RESULTS.json"):
        if not isinstance(obj := kfs.read_json_safe(cand), (list, dict)):
            continue
        if isinstance(obj, list):
            rows = obj
        elif isinstance(obj.get("entries"), list):
            rows = obj["entries"]
        elif isinstance(obj.get("bindings"), dict):
            rows = [{"name": k, **(v if isinstance(v, dict) else {"value": v})} for k, v in obj["bindings"].items()]
        else:
            rows = [{"name": k, **(v if isinstance(v, dict) else {"value": v})} for k, v in obj.items() if not str(k).startswith("_") and k not in ("schema", "version", "notes")]
        for r in rows[:20]:
            if isinstance(r, dict) and (nm := str(r.get("metric") or r.get("name") or r.get("id") or "").strip()) and nm not in seen_names:
                seen_names.add(nm)
                prov_seed.append({"name": nm, "value": str(r.get("value") if r.get("value") is not None else "").strip(),
                                  "role": "measured_result", "rationale_kind": "measured", "source": str(r.get("source") or cand.name), "status": "verified"})
    if not prov_seed:
        prov_seed.append({"name": "example_design_constant", "value": "", "role": "architecture_or_budget", "rationale_kind": "template", "source": "", "status": "template"})
    anchor = {"title": "", "year": "", "source": "", "intro_share": "", "first_contrib_page": "", "method_exp_ratio": "", "fig_page_share": "", "setup_style": ""}
    kfs.atomic_write_json(dest, {
        "schema": "rds-paper-basis/v1",
        "venue_caliper": {"venue": venue.upper(), "reference_only_not_hard_quota": True, "anchors": [dict(anchor), dict(anchor)]},
        "provenance_rule": "Config proves WHAT value was used, not WHY; label unablated constants as fixed_implementation_setting.",
        "provenance": prov_seed,
    })
    return {"ok": True, "created": True, "path": str(dest), "seeded_provenance": len(prov_seed)}


def compile_paper_basis(
    target: Path | None = None, *, thesis: str = "", foil: str = "", running_example: str = "",
    main_ids: list[str] | None = None, appendix_ids: list[str] | None = None, reserve_ids: list[str] | None = None,
    sharpness_locks: list[str] | None = None, metric_bindings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compile `solve` outcomes & `.rds/state.json` slots into `.rds/paper_basis.json`, `blueprint.md`, `.rds/NEXT.md`, and Chinese card."""
    root, pdir = _resolve_roots(target)
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / ".rds").mkdir(parents=True, exist_ok=True)

    prev = kfs.read_json_safe(_basis_path(pdir)) or {}
    manual_bp_note = ""
    bp_path = pdir / "blueprint.md"
    if bp_path.is_file():
        bp_txt = bp_path.read_text(encoding="utf-8-sig", errors="replace")
        m_sha = re.search(r"rds:paper_basis_sha=([0-9a-f]{16})", bp_txt)
        if not m_sha or (prev.get("basis_sha16") and m_sha.group(1) != prev.get("basis_sha16")):
            manual_bp_note = _first_nonempty_line(bp_path, 160)

    goal_line, nb_line = _first_nonempty_line(root / "GOAL.md", 160), _first_nonempty_line(root / "NOTEBOOK.md", 160)
    prog = kfs.read_json_safe(root / "program.json") or {}
    res_obj = kfs.read_json_safe(root / "RESULTS.json") or kfs.read_json_safe(pdir / "RESULTS.json") or {}
    tplan = kfs.read_json_safe(root / "TABLE_PLAN.json") or {}
    st = kstate.load_state(root)

    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("id") or "").strip()]
    confirmed_ids = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"confirmed", "verified", "passed"}]
    falsified_ids = [str(p["id"]) for p in props if str(p.get("status") or "").lower() in {"falsified", "refuted"}]
    other_ids = [str(p["id"]) for p in props if str(p["id"]) not in set(confirmed_ids) | set(falsified_ids)]

    falsified_set = set(falsified_ids)
    prev_pl = prev.get("placement") if isinstance(prev.get("placement"), dict) else {}
    eff_main = list(dict.fromkeys(pid for pid in (main_ids if main_ids is not None else (prev_pl.get("main") or confirmed_ids[:4])) if pid not in falsified_set))
    used = set(eff_main) | falsified_set
    eff_app = list(dict.fromkeys(pid for pid in (appendix_ids if appendix_ids is not None else (prev_pl.get("appendix") or [p for p in confirmed_ids if p not in used][:4])) if pid not in used))
    used |= set(eff_app)
    eff_res = list(dict.fromkeys(pid for pid in (reserve_ids if reserve_ids is not None else (prev_pl.get("reserve") or [p for p in (confirmed_ids + other_ids) if p not in used])) if pid not in used))
    eff_res.extend(pid for pid in (confirmed_ids + other_ids) if pid not in used and pid not in eff_res)

    prop_by_id = {str(p["id"]): p for p in props}
    falsified_foil = f"{falsified_ids[0]}: {str(prop_by_id[falsified_ids[0]].get('title') or prop_by_id[falsified_ids[0]].get('result') or '')[:110]}" if (falsified_ids and falsified_ids[0] in prop_by_id) else ""
    claims: list[dict[str, Any]] = []
    upgrade_tasks: list[dict[str, Any]] = [u for u in (prev.get("upgrade_tasks") or []) if isinstance(u, dict) and not str(u.get("id") or "").startswith("ST-")]
    for st_row in kfs.read_jsonl(pdir / ".rds" / "solve_tasks.jsonl"):
        if st_row.get("status") == "open" and not any(u.get("id") == st_row.get("id") for u in upgrade_tasks):
            upgrade_tasks.append({"id": st_row["id"], "target_prop": st_row.get("target_prop", ""), "kind": st_row.get("kind", "elevate_theory"), "title": st_row.get("title", "")})
    for pid in [*eff_main, *eff_app]:
        p_obj = prop_by_id.get(pid, {})
        headline, scope_note = str(p_obj.get("title") or p_obj.get("statement") or pid).strip(), str(p_obj.get("scope") or p_obj.get("domain") or "").strip()
        if pid in eff_main:
            claims.append({"id": pid, "evidence_ids": [pid], "headline": headline, "key_trick": str(p_obj.get("key_trick") or "").strip(), "scope_note": scope_note, "forbidden_quantifiers": list(p_obj.get("forbidden_quantifiers") or [])})
        if re.search(r"\bmod\b|assumption\s+[a-z0-9]+'|patch|workaround", headline + " " + scope_note, re.I) and not any(u.get("target_prop") == pid for u in upgrade_tasks):
            upgrade_tasks.append({"id": f"UPG-{pid}", "target_prop": pid, "kind": "elevate_theory", "title": f"Unify patchy assumption on {pid} before freezing prose"})

    null_cis, auto_bindings = _scan_results_summary(res_obj)
    if metric_bindings is not None:
        eff_bindings = list(metric_bindings)
    else:
        prev_by_id = {str(m.get("id")): m for m in (prev.get("metric_bindings") or []) if isinstance(m, dict) and m.get("id")}
        auto_ids = {str(m.get("id")) for m in auto_bindings}
        eff_bindings = [{**prev_by_id.get(str(m["id"]), {}), **m, "forbidden_units": m.get("forbidden_units") or prev_by_id.get(str(m["id"]), {}).get("forbidden_units") or []} for m in auto_bindings] + [m for mid, m in prev_by_id.items() if mid not in auto_ids and not res_obj]
    results_sha = _sha16_obj(res_obj) if res_obj else ""
    lean_audit = _audit_lean_assets(root, pdir)
    abs_gauge = build_manuscript_view(pdir).get("abstract") or {"present": False}
    ev_payload = {
        "goal": goal_line, "notebook": nb_line, "null_cis": null_cis, "results_sha16": results_sha,
        "metric_bindings": [(m.get("id"), m.get("value"), m.get("unit")) for m in eff_bindings],
        "lean_tier": lean_audit.get("tier"), "lean_quarantined": lean_audit.get("quarantined"),
        "props": [(p.get("id"), p.get("status"), p.get("title"), p.get("scope")) for p in props],
        "table_plan_keys": sorted(tplan.keys()) if isinstance(tplan, dict) else [],
    }
    ev_sha256, ev_sha16 = _sha64_obj(ev_payload), _sha16_obj(ev_payload)

    # Sync public_identity_map from `.rds/state.json` <=4 promoted slots
    pub_id_map: dict[str, str] = {}
    slots = st.get("slots") if isinstance(st.get("slots"), dict) else {}
    for ent in (slots.get("champion"), slots.get("baseline"), *(slots.get("challengers") or [])):
        if isinstance(ent, dict) and ent.get("machine_id") and ent.get("human_name"):
            pub_id_map[str(ent["machine_id"])] = str(ent["human_name"])

    preserved = {k: prev[k] for k in ("schema", "venue_caliper", "provenance_rule", "provenance", "standard_terminology_map", "registered_macros", "external_quarantine", "single_home_scope") if k in prev}
    core_payload = {
        "schema": str(prev.get("schema") or "rds-paper-basis/v1"), **preserved, "project_name": root.name,
        "thesis": (thesis or str(prev.get("thesis") or "") or goal_line or nb_line).strip(),
        "abt_foil": (foil or str(prev.get("abt_foil") or "") or falsified_foil).strip(),
        "running_example": (running_example or str(prev.get("running_example") or "") or nb_line).strip(),
        "placement": {"main": eff_main, "appendix": eff_app, "reserve": eff_res, "excluded": falsified_ids},
        "claims": claims, "public_identity_map": pub_id_map,
        "sharpness_locks": list(sharpness_locks if sharpness_locks is not None else (prev.get("sharpness_locks") or [])),
        "metric_bindings": eff_bindings, "null_ci_locks": null_cis, "lean_audit": lean_audit,
        "upgrade_tasks": upgrade_tasks, "results_sha16": results_sha, "evidence_sha16": ev_sha16, "evidence_sha256": ev_sha256,
    }
    basis_sha = _sha16_obj(core_payload)
    prev_sha = str(prev.get("basis_sha16") or "")
    card_rev = int(prev.get("card_rev") or 0) + (1 if basis_sha != prev_sha else 0)
    cards = list(prev.get("cards") or [])
    if manual_bp_note and (not cards or cards[-1].get("manual_blueprint_note") != manual_bp_note):
        cards.append({"rev": card_rev, "ts": kfs.utc_now(), "manual_blueprint_note": manual_bp_note})

    basis = {**core_payload, "abstract_gauge": abs_gauge, "basis_sha16": basis_sha, "card_rev": max(1, card_rev), "updated_at": kfs.utc_now(), "cards": cards[-10:]}
    kfs.atomic_write_json(_basis_path(pdir), basis)
    if prev_sha and prev_sha != basis_sha and _grant_path(pdir).is_file():
        old_g = kfs.read_json_safe(_grant_path(pdir)) or {}
        if old_g.get("scope") != "copyedit":
            old_g["stale_after_recurate"] = True
            kfs.atomic_write_json(_grant_path(pdir), old_g)

    open_qs = open_user_questions(pdir)
    kfs.atomic_write_text(bp_path, render_blueprint_md(basis))
    kfs.atomic_write_text(pdir / ".rds" / "NEXT.md", render_next_md(basis, kfs.read_json_safe(_grant_path(pdir)), open_qs))
    basis["decision_card_zh"] = render_cocreation_card(basis, open_qs=open_qs)
    return basis


_DRAFT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _validate_draft_id(draft_id: str) -> str:
    """Strictly validate a candidate draft ID (blocks absolute paths, traversal, separators, and links)."""
    did = (draft_id or "").strip()
    if not did or did in (".", "..") or "/" in did or "\\" in did or ":" in did or Path(did).is_absolute() or not _DRAFT_ID_RE.fullmatch(did):
        raise ValueError(f"INVALID-DRAFT-ID: unsafe candidate id {draft_id!r}; must match [A-Za-z0-9][A-Za-z0-9._-]{{0,63}}")
    return did


def _resolve_candidate_dir(pdir: Path, draft_id: str, *, must_exist: bool = False) -> tuple[str, Path]:
    did = _validate_draft_id(draft_id)
    cand_root = (pdir / ".rds" / "candidates").resolve()
    cdir = pdir / ".rds" / "candidates" / did
    if os.path.lexists(str(cdir)):
        kfs.assert_no_symlink_or_reparse(cdir)
    cdir_res = cdir.resolve()
    if not cdir_res.is_relative_to(cand_root) or cdir_res == cand_root:
        raise ValueError(f"CANDIDATE-PATH-ESCAPE: {draft_id!r} escapes {cand_root}")
    if must_exist and not cdir_res.is_dir():
        raise ValueError(f"candidate workspace not found: {cdir_res}")
    return did, cdir_res


def record_human_grant(target: Path | None, *, scope: str, decision: str, candidate_id: str = "") -> dict[str, Any]:
    sc = (scope or "").strip().lower()
    if sc not in VALID_GRANT_SCOPES:
        raise ValueError(f"invalid grant scope {scope!r}; expected one of {sorted(VALID_GRANT_SCOPES)}")
    if not (dec := " ".join((decision or "").split()).strip()):
        raise ValueError("human decision summary must be non-empty")
    _, pdir = _resolve_roots(target)
    basis = kfs.read_json_safe(_basis_path(pdir))
    if not isinstance(basis, dict) and sc != "copyedit":
        basis = compile_paper_basis(pdir)
    cand_sha = ""
    norm_cid = ""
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
        dst = cdir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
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
    if open_qs := open_user_questions(pdir):
        return {"ok": False, "error": f"OPEN-USER-QUESTION: answer {open_qs[0]['id']} before promotion"}
    basis = kfs.read_json_safe(_basis_path(pdir))
    if not isinstance(basis, dict) or not str(basis.get("basis_sha16") or "").strip():
        return {"ok": False, "error": "MISSING-PAPER-BASIS: run `rds paper curate` before candidate promotion"}
    grant = kfs.read_json_safe(_grant_path(pdir))
    if not isinstance(grant, dict) or grant.get("granted_by") != "human_turn" or grant.get("stale_after_recurate"):
        return {"ok": False, "error": "MISSING-HUMAN-GRANT: record `rds paper grant --scope promote --candidate <id>` after human review"}
    if grant.get("scope") not in ("promote", "body", "wave1"):
        return {"ok": False, "error": f"GRANT-SCOPE-MISMATCH: grant scope {grant.get('scope')!r} cannot promote candidate"}
    if str(grant.get("basis_sha16") or "") != str(basis.get("basis_sha16") or ""):
        return {"ok": False, "error": "BASIS-SHA-DRIFT: promotion grant does not match current PaperBasis digest"}
    if str(grant.get("candidate_id") or "") != did or not str(grant.get("candidate_tex_sha16") or "").strip():
        return {"ok": False, "error": f"CANDIDATE-GRANT-UNBOUND: promotion grant must bind `--candidate {did}` and its digest"}
    if grant.get("candidate_tex_sha16") != canonical_tex_digest(cdir):
        return {"ok": False, "error": "CANDIDATE-SHA-DRIFT: candidate changed after promotion grant"}
    if not str(grant.get("canonical_preimage_sha16") or "").strip() or grant["canonical_preimage_sha16"] != canonical_tex_digest(pdir):
        return {"ok": False, "error": "PREIMAGE-SHA-DRIFT: canonical .tex changed outside candidate workspace"}
    chk = verify_paper_basis_contract(cdir, project_root=root, basis_override=_basis_path(pdir), grant_override=grant)
    if not chk["ok"]:
        return {"ok": False, "error": "; ".join(chk["errors"][:4]), "verification": chk}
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
    rows = kfs.read_jsonl(tpath)
    rec = {"id": f"ST-{len(rows) + 1:03d}", "project_root": str(root), "title": " ".join((title or "").split()).strip(),
           "kind": (kind or "elevate_theory").strip(), "target_prop": (target_prop or "").strip(),
           "details": " ".join((details or "").split()).strip(), "status": "open", "created_at": kfs.utc_now()}
    kfs.append_jsonl(tpath, rec)
    return rec


def decide_and_record(target: Path | None, summary: str, *, record: bool = True, **decision_kwargs: Any) -> dict[str, Any]:
    """Evaluate decision quality/autonomy via `rds.solve.audit.evaluate_decision` and log to `.rds/decisions.jsonl`."""
    kw = dict(decision_kwargs)
    if "deletes_prose_or_component" in kw:
        val = kw.pop("deletes_prose_or_component")
        kw.setdefault("deletes_prose_or_verified_component", val)
    ev = solve_audit.evaluate_decision(summary, **kw)
    _, pdir = _resolve_roots(target)
    if record and pdir.is_dir():
        dpath = pdir / ".rds" / "decisions.jsonl"
        ev = {"id": f"DEC-{len(kfs.read_jsonl(dpath)) + 1:03d}", "created_at": kfs.utc_now(), **ev}
        kfs.append_jsonl(dpath, ev)
    return ev


# ── Cross-Mode <=2 Review Error Budget & Preflight ───────────────────────────

def resolve_canonical_evidence_sha256(paper_dir: Path, basis: dict[str, Any] | None = None) -> str:
    """Resolve the single canonical 64-hex scientific evidence digest shared across all review modes."""
    root, pdir = _resolve_roots(paper_dir)
    eff_basis = basis if isinstance(basis, dict) else (kfs.read_json_safe(_basis_path(pdir)) or {})
    if raw := str(eff_basis.get("evidence_sha256") or "").strip():
        if re.fullmatch(r"[0-9a-f]{64}", raw, re.I):
            return raw.lower()
    ev_files = {}
    for cand in (root / "RESULTS.json", pdir / "RESULTS.json", root / "program.json", pdir / "program.json"):
        if cand.is_file():
            ev_files[cand.name] = kfs.sha256_file(cand)
    if ev_files:
        return hashlib.sha256(json.dumps(ev_files, sort_keys=True).encode("utf-8")).hexdigest()
    seed = str(eff_basis.get("evidence_sha16") or eff_basis.get("basis_sha16") or pdir.resolve()).encode("utf-8")
    return hashlib.sha256(seed).hexdigest()


def evaluate_review_error_budget(
    paper_dir: Path, basis: dict[str, Any] | None = None, *, max_rounds_per_basis: int = MAX_SELF_REVIEW_ROUNDS,
) -> dict[str, Any]:
    """Enforce shared <=2-round cross-mode prose self-review budget per scientific evidence digest."""
    pdir = Path(paper_dir).expanduser().resolve()
    eff_basis = basis if isinstance(basis, dict) else (kfs.read_json_safe(_basis_path(pdir)) or {})
    b_sha = str(eff_basis.get("basis_sha16") or "").strip()
    ev_sha16 = str(eff_basis.get("evidence_sha16") or "").strip()
    ev_sha256 = resolve_canonical_evidence_sha256(pdir, eff_basis)
    cdata = kfs.read_json_safe(pdir / ".rds" / "critique_passes.json") or {}
    passes = [p for p in (cdata.get("passes") or []) if isinstance(p, dict) and p.get("sha")]
    scoped = [p for p in passes if not p.get("basis_sha16") or p.get("basis_sha16") == b_sha] if b_sha else (
        [p for p in passes if not p.get("evidence_sha16") or p.get("evidence_sha16") == ev_sha16] if ev_sha16 else passes
    )
    cap = max(1, int(max_rounds_per_basis))
    shared = review_triage.check_shared_review_budget(pdir, ev_sha256, max_rounds=cap, record=False)
    shared_used = int(shared["used"]) if shared.get("used") is not None else int(shared.get("rounds_used") or 0)
    rounds_used = max(len(scoped), shared_used)
    distinct_shas = list(dict.fromkeys(str(p["sha"]) for p in scoped))
    exceeded, at_limit = rounds_used > cap, rounds_used == cap
    msg = (
        f"REVIEW-ERROR-BUDGET-EXCEEDED: {rounds_used}/{cap} self-review passes run on unchanged PaperBasis `{b_sha or ev_sha16 or 'unhashed'}`."
        if exceeded else (
            f"REVIEW-ERROR-BUDGET-AT-CAP: {rounds_used}/{cap} prose review rounds used on PaperBasis `{b_sha or ev_sha16 or 'unhashed'}`."
            if at_limit else ""
        )
    )
    return {
        "basis_sha16": b_sha, "evidence_sha16": ev_sha16, "evidence_sha256": shared.get("evidence_sha256", ev_sha256),
        "rounds_used": rounds_used, "max_rounds": cap, "at_cap": at_limit, "exceeded": exceeded,
        "distinct_manuscript_shas": distinct_shas, "message": msg,
    }


def record_critique_pass(target: Path | None, *, mode: str, manuscript_sha: str) -> dict[str, Any]:
    _, pdir = _resolve_roots(target)
    if not pdir.is_dir():
        return {"distinct_revisions_reviewed": 0, "edge_erosion_warning": False, "advice": ""}
    cpath = pdir / ".rds" / "critique_passes.json"
    prev = kfs.read_json_safe(cpath) or {}
    grant = kfs.read_json_safe(_grant_path(pdir)) or {}
    grant_ts = str(grant.get("granted_at") or "") if grant.get("scope") != "copyedit" else str(prev.get("last_grant_at") or "")
    passes = list(prev.get("passes") or []) if prev.get("last_grant_at", "") == grant_ts else []
    basis_now = kfs.read_json_safe(_basis_path(pdir)) or {}
    b_sha, ev_sha256 = str(basis_now.get("basis_sha16") or ""), str(basis_now.get("evidence_sha256") or basis_now.get("evidence_sha16") or basis_now.get("basis_sha16") or "")
    if sha := (manuscript_sha or "").strip():
        passes.append({"mode": mode, "sha": sha, "basis_sha16": b_sha, "ts": kfs.utc_now()})
        if ev_sha256:
            review_triage.check_shared_review_budget(pdir, ev_sha256, mode=mode, max_rounds=MAX_SELF_REVIEW_ROUNDS, record=True)
    distinct_shas = list(dict.fromkeys(p["sha"] for p in passes if isinstance(p, dict) and p.get("sha")))
    if (pdir / ".rds").is_dir():
        kfs.atomic_write_json(cpath, {"last_grant_at": grant_ts, "distinct_shas": distinct_shas, "passes": passes[-20:]})
    rb = evaluate_review_error_budget(pdir, basis_now)
    warn = len(distinct_shas) >= 3 or rb["exceeded"] or rb["at_cap"]
    ee_msg = f"EDGE-EROSION-PASS-CAP: {len(distinct_shas)} revisions reviewed without fresh human sign-off." if len(distinct_shas) >= 3 else ""
    advice = " | ".join(p for p in (ee_msg, rb["message"] if (rb["exceeded"] or rb["at_cap"]) else "") if p)
    return {"distinct_revisions_reviewed": len(distinct_shas), "review_budget": rb, "edge_erosion_warning": warn, "advice": advice}


def attach_critique_pass(target: Path | None, res: dict[str, Any]) -> None:
    try:
        ee = record_critique_pass(target, mode=str(res.get("mode") or "review"), manuscript_sha=str(res.get("manuscript_sha") or ""))
        if ee.get("edge_erosion_warning"):
            res["edge_erosion_warning"], res["edge_erosion_advice"] = True, ee["advice"]
    except Exception:
        pass


def run_review_doc_preflight(pdir: Path, eff_target: Path | None) -> None:
    try:
        if eff_target is not None and eff_target.is_file() and eff_target.suffix.lower() in (".md", ".markdown", ".tex"):
            aud = audit_prose.audit_human_document(eff_target)
        elif pdir.is_dir() and any(pdir.rglob("*.tex")):
            if not (exp := str(build_manuscript_view(pdir).get("expanded") or "")).strip():
                return
            aud = audit_prose.audit_human_document(exp, name=f"{pdir.name}.tex", genre="paper_section")
        else:
            return
        if (rds_d := pdir / ".rds").is_dir() and not kfs.is_reparse_or_link(rds_d):
            kfs.atomic_write_json(rds_d / "latest_doc_preflight.json", aud)
        if not aud["ok"]:
            codes = [*(f["code"] for f in aud["sequential_dag"]["faults"]), *(f["code"] for f in aud["ai_smell"]["findings"])]
            if codes:
                sys.stderr.write(f"NOTE [0-token sequential/AI-smell preflight]: {', '.join(codes[:4])}; fix upstream before burning review rounds.\n")
    except Exception:
        return


def check_cli_review_budget(
    pdir: Path, eff_mode: str, norm: list[str], *, want_blank: bool, force_extra_round: bool, eff_target: Path | None = None,
) -> str:
    if eff_mode in ("review", "freeze", "reader", "closeread") and not want_blank and not any(f in norm for f in ("--compare", "--dry-run", "--prepare-only")):
        run_review_doc_preflight(pdir, eff_target)
    if (
        eff_mode not in ("review", "reader", "closeread", "outline", "causal", "advisor")
        or want_blank or force_extra_round
        or any(f in norm for f in ("--compare", "--dry-run", "--prepare-only"))
        or (eff_mode == "causal" and any(w in norm for w in ("wave1", "wave2", "--waves=wave1", "--waves=wave2")))
        or not _basis_path(pdir).is_file()
    ):
        return ""
    rb = evaluate_review_error_budget(pdir)
    if rb["rounds_used"] < rb["max_rounds"]:
        return ""
    return (
        f"REVIEW_ERROR_BUDGET_EXHAUSTED: {rb['rounds_used']}/{rb['max_rounds']} prose review rounds used on unchanged "
        f"PaperBasis `{rb['basis_sha16']}`; freeze/submit, run `rds review --compare`, or `rds paper elevate` (`--force-extra-round` to override)."
    )


# ── PaperBasis Verification, Semantic IR Pack, Receipts & DomainStatus ───────

def verify_paper_basis_contract(
    paper_dir: Path, *, project_root: Path | None = None, basis_override: Path | None = None, grant_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """2-tier deterministic `Solve <-> PaperBasis <-> Manuscript` check with `PASS | FAIL | UNKNOWN` accounting."""
    root = project_root.resolve() if project_root is not None else _resolve_roots(paper_dir)[0]
    pdir = paper_dir.expanduser().resolve()
    bpath = basis_override if basis_override is not None else _basis_path(pdir)
    mv, errors, warnings, cov = build_manuscript_view(pdir), [], [], {"PASS": 0, "FAIL": 0, "UNKNOWN": 0}
    if open_qs := open_user_questions(bpath.parent.parent if bpath.name == "paper_basis.json" else pdir, project_root=root):
        errors.append(f"OPEN-USER-QUESTION: unanswered researcher question `{open_qs[0]['id']}` ({open_qs[0]['question'][:80]})"); cov["FAIL"] += 1
    if not bpath.is_file():
        if mv["words_main"] > 0:
            cov["UNKNOWN"] += 1
        return {"ok": not errors, "active_basis": False, "errors": errors, "warnings": warnings, "coverage": cov, "view": mv}

    basis = kfs.read_json_safe(bpath) or {}
    grant = grant_override if grant_override is not None else kfs.read_json_safe(_grant_path(bpath.parent.parent))
    has_valid_grant = (
        isinstance(grant, dict) and grant.get("granted_by") == "human_turn" and grant.get("scope") in VALID_GRANT_SCOPES
        and not grant.get("stale_after_recurate") and (grant.get("scope") == "copyedit" or grant.get("basis_sha16") == basis.get("basis_sha16"))
    )
    if mv["words_main"] > 0 and not has_valid_grant:
        errors.append("MISSING-HUMAN-GRANT: `.rds/paper_basis.json` has no valid human grant; record `rds paper grant --scope wave1`"); cov["FAIL"] += 1
    elif has_valid_grant:
        cov["PASS"] += 1
        if grant.get("scope") == "wave1":
            if mv["words_main"] == 0:
                errors.append("WAVE1-EMPTY-DRAFT: Wave-1 pilot has 0 manuscript words"); cov["FAIL"] += 1
            elif len(mv["sections_main"]) > 2 or mv["words_main"] > 1_950:
                errors.append(f"WAVE1-SCOPE-EXCEEDED: grant is `wave1`, but draft has {len(mv['sections_main'])} sections / {mv['words_main']} main words"); cov["FAIL"] += 1

    prog = kfs.read_json_safe(root / "program.json") or {}
    live_res = kfs.read_json_safe(root / "RESULTS.json") or kfs.read_json_safe(pdir / "RESULTS.json") or {}
    if live_res and basis.get("results_sha16") and _sha16_obj(live_res) != basis.get("results_sha16"):
        errors.append("STALE-EVIDENCE-BINDING: `RESULTS.json` changed since `rds paper curate`"); cov["FAIL"] += 1
    pl = basis.get("placement") if isinstance(basis.get("placement"), dict) else {}
    buckets = {b: [str(x) for x in (pl.get(b) or [])] for b in ("main", "appendix", "reserve", "excluded")}
    falsified_live = {str(p["id"]) for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("status") or "").lower() in {"falsified", "refuted"}} | set(buckets["excluded"])
    if bad_f := sorted((set(buckets["main"]) | set(buckets["appendix"])) & falsified_live):
        errors.append(f"FALSIFIED-CLAIM-IN-MAIN: falsified proposition(s) {', '.join(bad_f)} placed in main/appendix"); cov["FAIL"] += 1
    seen_b, dup_b = set(), []
    for b_list in buckets.values():
        for x in b_list:
            if x in seen_b and x not in dup_b: dup_b.append(x)
            seen_b.add(x)
    if dup_b:
        errors.append(f"PLACEMENT-OVERLAP: proposition(s) {', '.join(dup_b)} appear in multiple PaperBasis buckets"); cov["FAIL"] += 1
    assigned = {str(x) for bucket in VALID_PLACEMENTS for x in (pl.get(bucket) or [])}
    if unassigned := [str(p["id"]) for p in (prog.get("propositions") or []) if isinstance(p, dict) and str(p.get("id") or "").strip() and str(p["id"]) not in assigned]:
        errors.append(f"UNASSIGNED-SOLVE-OUTCOME: program.json proposition(s) {', '.join(unassigned[:6])} missing from PaperBasis"); cov["FAIL"] += 1
    elif assigned:
        cov["PASS"] += 1

    expanded, main_plain, full_plain = mv["expanded"], tex_parse.latex_to_text(mv["main_body"]), tex_parse.latex_to_text(mv["expanded"])
    for rid in pl.get("reserve") or []:
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(str(rid))}(?![A-Za-z0-9_-])", full_plain):
            errors.append(f"RESERVE-LEAK: Next-Paper Reserve outcome `{rid}` leaked into manuscript text"); cov["FAIL"] += 1
    for eid in pl.get("excluded") or []:
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(str(eid))}(?![A-Za-z0-9_-])", main_plain):
            warnings.append(f"EXCLUDED-MENTIONED: falsified/excluded ID `{eid}` appears in main text")
    for cl in basis.get("claims") or []:
        if not isinstance(cl, dict): continue
        for fq in cl.get("forbidden_quantifiers") or []:
            if (fq_s := str(fq).strip()) and re.search(re.escape(fq_s), expanded, re.I):
                errors.append(f"CLAIM-SCOPE-ESCALATION: claim `{cl.get('id')}` asserts unproved scope `{fq_s}`"); cov["FAIL"] += 1
        cov["PASS" if cl.get("evidence_ids") else "UNKNOWN"] += 1
    for mb in basis.get("metric_bindings") or []:
        if not isinstance(mb, dict) or not isinstance(mb.get("value"), (int, float)): continue
        val, val_tok = float(mb["value"]), f"{abs(float(mb['value'])):g}"
        for sent in re.split(r"(?<=[.!?。！？])\s+", full_plain):
            if val_tok not in sent: continue
            for bad_u in mb.get("forbidden_units") or []:
                if bad_u and re.search(rf"\b{re.escape(str(bad_u))}\b", sent, re.I):
                    errors.append(f"METRIC-UNIT-MISMATCH: value `{val}` (`{mb.get('unit')}`) mislabeled as `{bad_u}`"); cov["FAIL"] += 1
            if mb.get("sign") == "negative" and re.search(rf"(?:\+|\bimproves?\s+by\s+){re.escape(val_tok)}\b", sent, re.I):
                errors.append(f"METRIC-SIGN-FLIP: negative delta `{val}` flipped positive"); cov["FAIL"] += 1
    for nc in basis.get("null_ci_locks") or []:
        if (lbl := str(nc.get("label") or "").strip()) and any(lbl.lower() in s.lower() and _POS_WIN_RE.search(s) and not _NEGATED_WIN_RE.search(s) for s in re.split(r"(?<=[.!?])\s+", full_plain)):
            errors.append(f"NULL-CI-OVERCLAIM: `{lbl}` has cross-zero 95% CI {nc.get('ci95')} but prose claims significant win"); cov["FAIL"] += 1
    lean_info = basis.get("lean_audit") or {}
    if lean_info.get("quarantined") and _LEAN_CLAIM_RE.search(full_plain):
        errors.append(f"LEAN-OVERCLAIM-UNVERIFIED: prose claims Lean 4 verification while tier is `{lean_info.get('tier')}`"); cov["FAIL"] += 1
    abs_now = mv.get("abstract") or {}
    if abs_now.get("present"):
        if abs_now.get("band") == "overlong": errors.append(f"ABSTRACT-OVERLONG: {abs_now['gauge']}"); cov["FAIL"] += 1
        elif abs_now.get("band") == "warn": warnings.append(f"ABSTRACT-LONG: {abs_now['gauge']}")
    t_errs, t_warns = check_basis_terminology_and_scope(basis, mv)
    errors.extend(t_errs); cov["FAIL"] += len(t_errs); warnings.extend(t_warns)
    if (rb := evaluate_review_error_budget(pdir, basis)).get("exceeded"):
        warnings.append(rb["message"])
    prof_info = kws.infer_project_profile(root)
    n_prose_thms, n_curated = len(_THM_BLOCK_RE.findall(mv["main_body"])), len(pl.get("main") or [])
    if n_curated and n_prose_thms > n_curated + 2 and not prof_info.get("exempt_helper_lemma_count"):
        warnings.append(f"SPINE-COUNT-DRIFT: main body has {n_prose_thms} theorem/lemma blocks vs {n_curated} curated main claims")
        cov["UNKNOWN"] += n_prose_thms - n_curated
    return {"ok": not errors, "active_basis": True, "errors": errors, "warnings": warnings, "coverage": cov, "view": mv}


def integrate_verify_checks(paper_target: Path | None, root: Path, checks_run: list[str], check_statuses: dict[str, str], errors: list[str], warnings: list[str]) -> dict[str, int]:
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
    for st_val in check_statuses.values():
        if st_val in ("PASS", "FAIL"): cov[st_val] += 1
        elif st_val in ("INCOMPLETE", "SKIPPED", "UNKNOWN"): cov["UNKNOWN"] += 1
    return cov


def build_semantic_ir_pack(target: Path | None = None, *, out_path: Path | None = None) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    basis, open_qs = compile_paper_basis(pdir), open_user_questions(pdir)
    rb = evaluate_review_error_budget(pdir, basis)
    counts = {
        "claims_total": len(basis.get("claims") or []), "metric_bindings_total": len(basis.get("metric_bindings") or []),
        "null_ci_locks_total": len(basis.get("null_ci_locks") or []), "open_questions_total": len(open_qs), "upgrade_tasks_total": len(basis.get("upgrade_tasks") or []),
        "preview_truncated": len(basis.get("claims") or []) > 8 or len(basis.get("metric_bindings") or []) > 10 or len(basis.get("null_ci_locks") or []) > 6 or len(open_qs) > 5 or len(basis.get("upgrade_tasks") or []) > 5,
    }
    pack: dict[str, Any] = {
        "schema": "rds.semantic_ir_pack.v1", "ok": True, "generated_at": kfs.utc_now(),
        "project_root": str(root), "paper_dir": str(pdir), "basis_sha16": basis.get("basis_sha16", ""),
        "evidence_sha16": basis.get("evidence_sha16", ""), "evidence_sha256": basis.get("evidence_sha256", ""),
        "manifest_counts": counts, "basis": basis, "open_questions": open_qs, "review_budget": rb,
    }
    md = render_semantic_ir_markdown(pack)
    dest = Path(out_path).expanduser().resolve() if out_path is not None else (pdir / ".rds" / "semantic_ir_pack.md")
    kfs.atomic_write_text(dest, md)
    pack["pack_path"], pack["markdown"] = str(dest), md
    return pack


def export_cleanroom_handoff_zip(
    target: Path | None, out_zip: Path, *, audience: str = "peer_review", allowlist: list[str] | None = None, max_file_bytes: int = 10 * 1024 * 1024,
) -> dict[str, Any]:
    root, pdir = _resolve_roots(target)
    st = kstate.load_state(root)
    has_paper = (pdir != root and pdir.is_dir()) or _basis_path(root).is_file() or any(root.glob("*.tex"))
    if has_paper:
        pack = build_semantic_ir_pack(pdir)
    else:
        synth_basis = {"project_name": root.name, "thesis": str((st.get("active_main_track") or {}).get("objective") or _first_nonempty_line(root / "GOAL.md", 160)),
                       "abt_foil": "", "running_example": "", "placement": {"main": [], "appendix": [], "reserve": [], "excluded": []},
                       "claims": [], "metric_bindings": [], "null_ci_locks": [], "lean_audit": _audit_lean_assets(root, root), "upgrade_tasks": [], "basis_sha16": "", "evidence_sha16": ""}
        pack = {"project_root": str(root), "generated_at": kfs.utc_now(), "basis_sha16": "", "evidence_sha16": "",
                "manifest_counts": {"claims_total": 0, "metric_bindings_total": 0, "null_ci_locks_total": 0, "open_questions_total": 0, "upgrade_tasks_total": 0, "preview_truncated": False},
                "basis": synth_basis, "open_questions": open_user_questions(root), "review_budget": {"rounds_used": 0, "max_rounds": MAX_SELF_REVIEW_ROUNDS, "message": ""}}
        pack["markdown"] = render_semantic_ir_markdown(pack)
    return cleanroom.write_cleanroom_zip_from_pack(
        root, pack, out_zip, domain_profile=str(st.get("mode") or "research"),
        tombstones=list(st.get("tombstones") or []), state=st, audience=audience, allowlist=allowlist, max_file_bytes=max_file_bytes,
    )


def issue_artifact_receipt(artifact_path: Path, *, genre: str = "auto", state: dict[str, Any] | None = None) -> kstate.ArtifactReceipt:
    """Audit a persisted human artifact and emit a canonical `ArtifactReceipt`."""
    p = Path(artifact_path).expanduser().resolve()
    sha = kfs.sha256_file(p) if p.is_file() else ""
    aud = audit_prose.audit_human_document(p, genre=genre, state=state) if p.is_file() else {"ok": False, "genre": genre, "blocking": ["ARTIFACT_NOT_FOUND"]}
    ok_val = bool(aud.get("ok")) and bool(sha)
    return {
        "schema": "rds.artifact_receipt.v1", "artifact_path": str(p),
        "artifact_sha256": sha, "genre": str(aud.get("genre") or genre),
        "ok": ok_val, "passed": ok_val, "errors": list(aud.get("blocking") or []), "warnings": [],
        "issued_by": "document_compiler", "issued_at": kfs.utc_now(),
    }


def main(argv: list[str] | None = None) -> int:
    return int(__import__("rds.doc.cli", fromlist=["main_paper"]).main_paper(argv) or 0)


def build_doc_domain_status(project_root: Path) -> kstate.DomainStatus:
    """Build canonical `DomainStatus` for `rds.kernel.state.DEFAULT_REGISTRAR`."""
    root, pdir = _resolve_roots(project_root)
    if not _basis_path(pdir).is_file() and not any(pdir.glob("*.tex")):
        for sub in ("paper", "latex", "manuscript"):
            cand = pdir / sub
            if cand.is_dir() and (_basis_path(cand).is_file() or any(cand.glob("*.tex"))):
                pdir = cand
                break
    has_basis = _basis_path(pdir).is_file()
    if not has_basis and not any(pdir.glob("*.tex")):
        return {"domain": "doc", "state": "NOT_STARTED", "summary": "no active paper basis or manuscript", "counters": {"tex_files": 0}, "evidence_refs": [], "observed_at": kfs.utc_now()}
    chk = verify_paper_basis_contract(pdir, project_root=root)
    rb = evaluate_review_error_budget(pdir)
    return {
        "domain": "doc", "state": "SUCCEEDED" if chk["ok"] else "FAILED",
        "summary": f"basis={'active' if chk['active_basis'] else 'none'} errors={len(chk['errors'])} review_rounds={rb['rounds_used']}/{rb['max_rounds']}",
        "counters": {"errors": len(chk["errors"]), "warnings": len(chk["warnings"]), "review_rounds": int(rb["rounds_used"]), "words_main": int(chk["view"].get("words_main") or 0)},
        "evidence_refs": [str(_basis_path(pdir))] if has_basis else [], "observed_at": kfs.utc_now(),
    }
