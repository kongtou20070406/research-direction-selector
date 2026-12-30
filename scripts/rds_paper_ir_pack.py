"""Front-End Semantic IR Handoff Pack (`rds paper pack`) & 2-Round Review Error Budget (0 LLM tokens).

Eliminates ad-hoc `.zip` / manual knowledge-pack assembly across peer/agent handoffs by compiling
`.rds/paper_basis.json`, `RESULTS.json` locks, Lean cone tiering, and open scientific questions into a
single self-contained Semantic IR bundle, while tracking per-`PaperBasis` review-round error budgets so
unbounded self-review never sands sharp results into defensive legal disclaimers.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

import rds_fs_util  # noqa: E402


def evaluate_review_error_budget(
    paper_dir: Path,
    basis: dict[str, Any] | None = None,
    *,
    max_rounds_per_basis: int = 2,
) -> dict[str, Any]:
    """Enforce a 2-round prose self-review error budget per unchanged `PaperBasis` hash (0 prose regexes)."""
    pdir = Path(paper_dir).expanduser().resolve()
    eff_basis = basis if isinstance(basis, dict) else (rds_fs_util.read_json_safe(pdir / ".rds" / "paper_basis.json") or {})
    b_sha = str(eff_basis.get("basis_sha16") or "").strip()
    cpath = pdir / ".rds" / "critique_passes.json"
    cdata = rds_fs_util.read_json_safe(cpath) or {}
    passes = [p for p in (cdata.get("passes") or []) if isinstance(p, dict) and p.get("sha")]
    if b_sha:
        scoped = [p for p in passes if not p.get("basis_sha16") or p.get("basis_sha16") == b_sha]
    else:
        scoped = passes
    distinct_shas = list(dict.fromkeys(str(p["sha"]) for p in scoped))
    cap = max(1, int(max_rounds_per_basis))
    exceeded = len(distinct_shas) > cap
    at_limit = len(distinct_shas) == cap
    msg = ""
    if exceeded:
        msg = (
            f"EDGE-EROSION-PASS-CAP / REVIEW-ERROR-BUDGET-EXCEEDED: {len(distinct_shas)} distinct revisions self-reviewed on unchanged "
            f"PaperBasis `{b_sha or 'unhashed'}` (budget={cap}); stop sanding sharpness into prose disclaimers — "
            "either freeze/submit or run `rds paper elevate` to add new theorem/experiment evidence."
        )
    elif at_limit:
        msg = (
            f"REVIEW-ERROR-BUDGET-AT-CAP: {len(distinct_shas)}/{cap} prose review rounds used on PaperBasis "
            f"`{b_sha or 'unhashed'}`; next critique round requires new `PaperBasis` evidence or human grant."
        )
    return {
        "basis_sha16": b_sha,
        "rounds_used": len(distinct_shas),
        "max_rounds": cap,
        "at_cap": at_limit,
        "exceeded": exceeded,
        "distinct_manuscript_shas": distinct_shas,
        "message": msg,
    }


def render_semantic_ir_markdown(pack: dict[str, Any]) -> str:
    """Render a compact, self-contained `<=120`-line Semantic IR Handoff Pack for humans or external agents."""
    b = pack["basis"]
    pl = b.get("placement") or {}
    lean = b.get("lean_audit") or {}
    rb = pack["review_budget"]
    lines = [
        f"# Semantic IR Pack — {b.get('project_name', 'Project')} (`basis={b.get('basis_sha16', '')}`)",
        f"> Generated: {pack['generated_at']} | Evidence SHA: `{b.get('evidence_sha16', '')}` | "
        f"Review Budget: `{rb['rounds_used']}/{rb['max_rounds']}` rounds on current basis",
        "",
        "## 1. Core Framing (`Front-End Semantic IR`)",
        f"- **Central Thesis**: {b.get('thesis') or '(unset)'}",
        f"- **Opening ABT Foil**: {b.get('abt_foil') or '(unset)'}",
        f"- **Single Running Example**: {b.get('running_example') or '(unset)'}",
        f"- **Abstract Gauge**: {(b.get('abstract_gauge') or {}).get('gauge') or '130-190w target (<=200w warn, <=250w / <=1920c cap)'}",
        "",
        "## 2. Main Claims, Proof/Mechanism Tricks & Single-Home Scope",
    ]
    claims = [c for c in (b.get("claims") or []) if isinstance(c, dict)]
    if claims:
        for c in claims[:8]:
            trick = f" | Trick: {c['key_trick']}" if c.get("key_trick") else ""
            scope = f" | Scope home (`Setup/Remark`): {c['scope_note']}" if c.get("scope_note") else ""
            fq = f" | Forbidden quantifiers: {c['forbidden_quantifiers']}" if c.get("forbidden_quantifiers") else ""
            lines.append(f"- **`{c.get('id')}`**: {c.get('headline')}{trick}{scope}{fq}")
    else:
        lines.append("- *(No main claims curated yet — run `rds paper curate`)*")

    lines.extend([
        "",
        "## 3. Outcome Cut (`Main | Appendix | Next-Paper Reserve | Excluded`)",
        f"- **Main (`{len(pl.get('main') or [])}`)**: {', '.join(pl.get('main') or []) or 'none'}",
        f"- **Appendix (`{len(pl.get('appendix') or [])}`)**: {', '.join(pl.get('appendix') or []) or 'none'}",
        f"- **Next-Paper Reserve (`{len(pl.get('reserve') or [])}`, excluded from prose)**: {', '.join(pl.get('reserve') or []) or 'none'}",
        f"- **Falsified / Excluded (`{len(pl.get('excluded') or [])}`)**: {', '.join(pl.get('excluded') or []) or 'none'}",
        "",
        "## 4. Verified Quantitative & Formal Locks",
    ])
    if lean.get("count"):
        q_tag = " [UNVERIFIED PROOF / TOOL-ONLY REFERENCE]" if lean.get("quarantined") else " [VERIFIED CONE]"
        lines.append(f"- **Lean 4 Assets**: `{lean.get('tier')}` across `{lean.get('count')}` file(s){q_tag}")
    else:
        lines.append("- **Lean 4 Assets**: none")
    mbs = [m for m in (b.get("metric_bindings") or []) if isinstance(m, dict)]
    for m in mbs[:10]:
        lines.append(f"- **Metric `{m.get('id')}`**: `{m.get('value')}` `{m.get('unit') or ''}` (sign={m.get('sign')})")
    for nc in (b.get("null_ci_locks") or [])[:6]:
        if isinstance(nc, dict):
            lines.append(f"- **Null 95% CI Lock (`DO NOT claim directional win`)**: `{nc.get('label')}` CI={nc.get('ci95')}")

    open_qs = pack.get("open_questions") or []
    upgs = [u for u in (b.get("upgrade_tasks") or []) if isinstance(u, dict)]
    if open_qs or upgs or rb.get("message"):
        lines.extend(["", "## 5. Open Questions, 0-GPU Elevation Queue & Review Budget"])
        for q in open_qs[:5]:
            lines.append(f"- **Open Question `{q.get('id')}`**: {q.get('question')}")
        for u in upgs[:5]:
            lines.append(f"- **0-GPU Elevation `{u.get('id')}`**: {u.get('title')}")
        if rb.get("message"):
            lines.append(f"- **Review Error Budget**: {rb['message']}")
    return "\n".join(lines[:120]) + "\n"


def build_semantic_ir_pack(
    target: Path | None = None,
    *,
    out_path: Path | None = None,
) -> dict[str, Any]:
    """Compile and optionally persist the self-contained Semantic IR Handoff Pack (`rds paper pack`)."""
    import rds_paper_cockpit as rpc

    root, pdir = rpc._resolve_roots(target)
    bpath = rpc._basis_path(pdir)
    basis = rds_fs_util.read_json_safe(bpath)
    if not isinstance(basis, dict):
        basis = rpc.compile_paper_basis(pdir)
    open_qs = rpc.open_user_questions(pdir)
    rb = evaluate_review_error_budget(pdir, basis)
    pack: dict[str, Any] = {
        "schema": "rds.semantic_ir_pack.v1",
        "ok": True,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "project_root": str(root),
        "paper_dir": str(pdir),
        "basis_sha16": basis.get("basis_sha16", ""),
        "basis": basis,
        "open_questions": open_qs,
        "review_budget": rb,
    }
    md = render_semantic_ir_markdown(pack)
    dest = Path(out_path).expanduser().resolve() if out_path is not None else (pdir / ".rds" / "semantic_ir_pack.md")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(md, encoding="utf-8")
    pack["pack_path"] = str(dest)
    pack["markdown"] = md
    return pack
