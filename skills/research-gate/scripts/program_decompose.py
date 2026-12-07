"""Semi-open 3-angle proposition decomposition helper for `program.py`.

Split out of `program.py` to bring `program.py` under the 1,000-line CHARTER cap
while preserving full backward compatibility via re-exports.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
from pathlib import Path
import re
import shlex
import sys
from typing import Callable

sys.dont_write_bytecode = True


def _safe_token(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(raw).strip())
    return cleaned.strip("._-") or "prop"


def _quote_arg(val: str) -> str:
    return shlex.quote(val) if any(ch in val for ch in (" ", "\t", '"', "'")) else val


def _build_angle_brief(
    *,
    angle_num: int,
    title: str,
    prop_id: str,
    statement: str,
    north_star_id: str,
    north_star_statement: str,
    depends_on_info: list[dict],
    prior_supported: list[dict],
    failed_evidence: list[dict],
    linked_routes: list[dict],
    instructions: list[str],
    deliverable_spec: list[str],
) -> str:
    lines = [
        f"# Semi-Open Formal Attack ({angle_num}/3): {title}",
        "",
        "- **Epistemological Mode**: `solve` (Internal Truth-Seeking — Convincing to Ourselves, 0 GPU)",
        f"- **Target Proposition (`{prop_id}`)**: {statement}",
        f"- **North Star (`{north_star_id}`)**: {north_star_statement or '(not stated)'}",
        "- ** Sandbox & Role**: `independent-reviewer` (`--sandbox read-only`, raw evidence only — no conclusion hints)",
        "",
        "## Context & Raw Evidence",
    ]
    if depends_on_info:
        lines.append("### Prerequisites (`depends_on`)")
        for dep in depends_on_info:
            lines.append(f"- `{dep['id']}` [{dep['status']}]: {dep['statement']}")
    else:
        lines.append("- Prerequisites: none")
    if prior_supported:
        lines.append("### Supported Prior Claims")
        for cl in prior_supported:
            lines.append(f"- `{cl['id']}` ({cl['strength']}): {cl['statement']} — evidence: `{', '.join(cl['evidence'])}`")
    if failed_evidence:
        lines.append("### Refuted / Partial / Unsettled Observations (Raw — Do Not Assume Prior Conclusion)")
        for cl in failed_evidence:
            ref = f", refuted_by: `{', '.join(cl['refuted_by'])}`" if cl.get("refuted_by") else ""
            lines.append(f"- `{cl['id']}` [{cl['status']}]: {cl['statement']} (evidence: `{', '.join(cl['evidence'])}`{ref})")
    if linked_routes:
        lines.append("### Prior / Active Attack Routes")
        for rt in linked_routes:
            extra = f" | retired_reason: {rt['retired_reason']}" if rt.get("retired_reason") else ""
            lines.append(f"- `{rt['id']}` [{rt['status']}]: {rt['question']} (falsifier: {rt['falsifier'] or 'none'}{extra})")
    lines.extend(["", "## Analytical Assignment (Zero GPU, Decidable Verification)"])
    for idx, item in enumerate(instructions, 1):
        lines.append(f"{idx}. {item}")
    lines.extend([
        "",
        "## Required Deliverable (Convincing to Ourselves — Zero Peer-Review Ceremony)",
        "Do NOT propose multi-seed benchmark sweeps, external baseline zoos, or manuscript framing.",
    ])
    for item in deliverable_spec:
        lines.append(f"- {item}")
    return "\n".join(lines) + "\n"


def decompose_proposition(
    prog: dict,
    prop_id: str,
    *,
    route_new_fn: Callable[..., dict],
    out_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    opened: str | None = None,
    child_statements: dict[str, str] | None = None,
) -> dict:
    """Inspect a stalled/non-tractable proposition and generate a 3-angle Semi-Open Formal Attack Pack."""
    propositions = {p["id"]: p for p in prog.get("propositions", [])}
    if prop_id not in propositions:
        avail = ", ".join(sorted(propositions)) or "none"
        raise ValueError(f"unknown proposition id {prop_id!r} (available: {avail})")

    prop = propositions[prop_id]
    status = prop.get("status", "open")
    tractable = bool(prop.get("tractable", False))
    statement = prop.get("statement", "")
    north_star = prog.get("north_star") or {}
    current_star = north_star.get("current", "")
    anchor = prop.get("anchored_to") or current_star
    star_statement = next(
        (v.get("statement", "") for v in north_star.get("versions", []) if v.get("id") == current_star),
        "",
    )

    existing_children = [p for p in prog.get("propositions", []) if p.get("parent") == prop_id]
    depends_on_info = [
        {
            "id": dep_id,
            "status": propositions.get(dep_id, {}).get("status", "unknown"),
            "statement": propositions.get(dep_id, {}).get("statement", ""),
        }
        for dep_id in prop.get("depends_on", [])
    ]
    unsatisfied_deps = [d["id"] for d in depends_on_info if d["status"] != "supported"]

    linked_claim_ids = set(prop.get("claims", []))
    prior_supported: list[dict] = []
    failed_evidence: list[dict] = []
    for cl in prog.get("claims", []):
        if cl["id"] not in linked_claim_ids and prop_id not in cl.get("propositions", []):
            continue
        c_status = cl.get("status", "proposed")
        if c_status == "supported":
            prior_supported.append({
                "id": cl["id"],
                "statement": cl.get("statement", ""),
                "strength": cl.get("strength", "observed"),
                "evidence": list(cl.get("evidence", [])),
            })
        else:
            failed_evidence.append({
                "id": cl["id"],
                "statement": cl.get("statement", ""),
                "status": c_status,
                "evidence": list(cl.get("evidence", [])),
                "refuted_by": list(cl.get("refuted_by", [])),
            })

    routes_by_id = {r["id"]: r for r in prog.get("routes", [])}
    linked_routes = [
        {
            "id": r["id"],
            "status": r.get("status", ""),
            "question": r.get("question", ""),
            "falsifier": (r.get("kill") or {}).get("falsifier", ""),
            "retired_reason": r.get("retired_reason", ""),
        }
        for r in routes_by_id.values()
        if prop_id in r.get("targets", [])
    ]

    notes: list[str] = []
    if tractable:
        notes.append(
            f"{prop_id} is marked tractable=true; demote parent tractable=false before attaching child rungs so check() passes."
        )
    if status in ("supported", "retired"):
        notes.append(f"{prop_id} already has status={status!r}; decomposition is advisory only.")
    if unsatisfied_deps:
        notes.append(f"Prerequisites not yet supported: {', '.join(unsatisfied_deps)}.")
    if existing_children:
        notes.append(f"Existing child rungs ({', '.join(c['id'] for c in existing_children)}); proposing fresh split route.")

    explicit_kids = dict(child_statements or {})
    if explicit_kids:
        for cid in explicit_kids:
            if cid in propositions:
                raise ValueError(f"child proposition id {cid!r} already exists in program")
        child_ids = list(explicit_kids.keys())
        while len(child_ids) < 2:
            idx = 1
            while f"{prop_id}.{idx}" in propositions or f"{prop_id}.{idx}" in child_ids:
                idx += 1
            child_ids.append(f"{prop_id}.{idx}")
    else:
        child_ids = []
        idx = 1
        while len(child_ids) < 2:
            cand = f"{prop_id}.{idx}"
            if cand not in propositions:
                child_ids.append(cand)
            idx += 1
    child1_id, child2_id = child_ids[0], child_ids[1]

    safe_id = _safe_token(prop_id)
    base_route_id = f"R-decomp-{safe_id}"
    route_id = base_route_id
    r_suffix = 2
    while route_id in routes_by_id:
        route_id = f"{base_route_id}-{r_suffix}"
        r_suffix += 1

    opened_date = opened or str(date.today())
    with_route_prog = route_new_fn(
        prog,
        route_id=route_id,
        question=f"Decompose {prop_id} into composable sub-propositions {', '.join(child_ids)}",
        targets=[prop_id],
        falsifier=f"{child1_id} fails its 5-minute CPU falsifier or ({' AND '.join(child_ids)}) fails to imply {prop_id}",
        opened=opened_date,
        budget_gpu_hours=0.0,
    )
    proposed_route = deepcopy(with_route_prog["routes"][-1])
    proposed_route["status"] = "active"
    proposed_children: list[dict] = []
    for pos, cid in enumerate(child_ids):
        authored = explicit_kids.get(cid, "").strip()
        is_authored = bool(authored) and not authored.startswith("[TEMPLATE]")
        default_stmt = (
            f"[TEMPLATE] Specify weakened core invariant for {prop_id} in minimal noiseless/1-step regime ({statement})"
            if pos == 0
            else f"[TEMPLATE] Specify composition bridge from {child_ids[pos - 1]} to full {prop_id}"
        )
        child_entry: dict = {
            "id": cid,
            "statement": authored if authored else default_stmt,
            "parent": prop_id,
            "route": route_id,
            "anchored_to": anchor,
            "depends_on": list(prop.get("depends_on", [])) if pos == 0 else [child_ids[pos - 1]],
            "status": "open",
            "claims": [],
            "tractable": is_authored,
        }
        if not is_authored:
            child_entry["draft"] = True
        proposed_children.append(child_entry)

    resolved_out = Path(out_dir) if out_dir is not None else Path(f"scratch/decompose_{safe_id}")
    repo_arg = Path(repo_root).as_posix() if repo_root is not None else "."

    angle_specs = [
        (
            1,
            "counterexample_premise_search",
            "Minimal Counterexample & Necessary Premise Search",
            [
                f"Enumerate every explicit and implicit premise behind `{prop_id}` ({statement}).",
                "Drop one premise at a time and test whether the target invariant breaks using Z3 (`z3.Solver` negation check via `skills/research-gate/scripts/formal_check.py --mode solve` / `prove_unsat`) or a `<=10`-line pure-Python/NumPy/SymPy script.",
                "Identify the exact minimal set of necessary premises without which an explicit counterexample exists.",
            ],
            [
                "Runnable `<=10`-line Python or Z3 script (`<5s` CPU, 0 GPU) printing either an explicit counterexample witness `(input, violated_bound)` or `z3.unsat`.",
                "Minimal necessary premise table (premise dropped -> explicit witness or `unsat` survival).",
            ],
        ),
        (
            2,
            "weakened_subproposition_split",
            "Weakened Intermediate Sub-Proposition Split",
            [
                f"Apply '大拆小、小合大': split `{prop_id}` into two decidable, composable sub-propositions `{child1_id}` and `{child2_id}` under route `{route_id}` (conjunctive AND within route).",
                f"Make `{child1_id}` the weakest non-trivial special case (e.g., linear/noiseless/1-step/oracle boundary) that isolates the load-bearing invariant.",
                f"Make `{child2_id}` (`depends_on: ['{child1_id}']`) the exact bridge step so `{child1_id} AND {child2_id} => {prop_id}`.",
            ],
            [
                f"Crisp mathematical/mechanistic statements for `{child1_id}` and `{child2_id}` ready to paste into `program.json`.",
                "For each child, one `<=5`-minute 0-GPU CPU falsification test (`Hypothesis` property check or minimal controlled with-vs-without toy probe) plus the composition proof sketch.",
            ],
        ),
        (
            3,
            "competing_bottleneck_diagnosis",
            "Competing Bottleneck Diagnosis (Proofline / Representation / Optimization)",
            [
                f"Formulate `>=2` mutually exclusive root-cause hypotheses for why `{prop_id}` is non-tractable or stalled.",
                "Separate hardware/system execution bottlenecks (`Proofline` 0-GPU Roofline `compute` vs. `memory` vs. `serial` latency/VRAM floor) from mathematical bottlenecks (representation rank/capacity vs. optimization/gradient conditioning vs. causal observability).",
                "Design one decisive 0-GPU CPU/Proofline probe where Hypothesis A and Hypothesis B predict opposite observable signs.",
            ],
            [
                "2x2 discrimination table (`Hypothesis` x `Observable Probe Outcome` -> `Next Action`).",
                "Exact `<30s` 0-GPU diagnostic probe command or snippet (`Proofline` profile or `reference/` gradient/jacobian probe).",
            ],
        ),
    ]

    angles: list[dict] = []
    for num, slug, title, instructions, deliv in angle_specs:
        task_id = f"decomp-{safe_id}-{num}-{slug.split('_', 1)[0]}"
        brief_path = resolved_out / f"{safe_id}_angle{num}_{slug}.md"
        report_path = resolved_out / f"{safe_id}_angle{num}_{slug}_report.md"
        brief_posix = brief_path.as_posix()
        report_posix = report_path.as_posix()
        brief_md = _build_angle_brief(
            angle_num=num,
            title=title,
            prop_id=prop_id,
            statement=statement,
            north_star_id=current_star,
            north_star_statement=star_statement,
            depends_on_info=depends_on_info,
            prior_supported=prior_supported,
            failed_evidence=failed_evidence,
            linked_routes=linked_routes,
            instructions=instructions,
            deliverable_spec=deliv,
        )
        dispatch_argv = [
            "--repo",
            repo_arg,
            "--task-id",
            task_id,
            "--allow",
            "program.json",
            "--model",
            "independent-reviewer",
            "--sandbox",
            "read-only",
            "--prompt-file",
            brief_posix,
            "--out-report",
            report_posix,
        ]
        dispatch_cmd = "python scripts/dispatch_gpt.py " + " ".join(_quote_arg(a) for a in dispatch_argv)
        angles.append({
            "index": num,
            "id": slug,
            "title": title,
            "task_id": task_id,
            "model": "independent-reviewer",
            "sandbox": "read-only",
            "brief_file": brief_posix,
            "report_file": report_posix,
            "dispatch_argv": dispatch_argv,
            "dispatch_cmd": dispatch_cmd,
            "brief_markdown": brief_md,
        })

    pack = {
        "ok": True,
        "epistemic_mode": "solve",
        "program": prog.get("program", ""),
        "proposition_id": prop_id,
        "statement": statement,
        "parent_semantics": "AND within a single route (all children on route R must hold to compose P); OR across distinct routes targeting P.",
        "readiness": {
            "decomposable": status in ("open", "partial"),
            "status": status,
            "tractable": tractable,
            "can_attach_children_directly": status in ("open", "partial") and not tractable,
            "requires_tractable_demotion": tractable,
            "already_settled": status in ("supported", "refuted", "retired"),
            "unsatisfied_dependencies": unsatisfied_deps,
            "existing_children": [c["id"] for c in existing_children],
            "notes": notes,
        },
        "prior_supported": prior_supported,
        "failed_evidence": failed_evidence,
        "suggested_split": {
            "parent_patch": {"id": prop_id, "tractable": False} if tractable else {},
            "proposed_route": proposed_route,
            "proposed_children": proposed_children,
        },
        "angles": angles,
    }

    if out_dir is not None:
        resolved_out.mkdir(parents=True, exist_ok=True)
        for angle in angles:
            Path(angle["brief_file"]).write_text(angle["brief_markdown"], encoding="utf-8", newline="\n")
        readme_lines = [
            f"# Semi-Open Formal Attack Pack: `{prop_id}` (`solve` mode)",
            "",
            f"- **Statement**: {statement}",
            f"- **Suggested Split Route**: `{route_id}` -> `{child1_id}`, `{child2_id}` (AND within route, OR across routes)",
            "",
            "## Parallel Read-Only `independent-reviewer` Commands (0 GPU)",
            "",
            "```bash",
            *(a["dispatch_cmd"] for a in angles),
            "```",
        ]
        (resolved_out / "README.md").write_text("\n".join(readme_lines) + "\n", encoding="utf-8", newline="\n")
        serializable = deepcopy(pack)
        for a in serializable["angles"]:
            a.pop("brief_markdown", None)
        (resolved_out / "attack_pack.json").write_text(
            json.dumps(serializable, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return pack


def apply_decomposition(prog: dict, pack: dict) -> dict:
    """Return a copy of ``prog`` with ``pack['suggested_split']`` applied (demoting parent tractable if needed)."""
    updated = deepcopy(prog)
    prop_id = pack["proposition_id"]
    split = pack["suggested_split"]
    for item in updated.get("propositions", []):
        if item["id"] == prop_id and item.get("tractable"):
            item["tractable"] = False
    updated.setdefault("routes", []).append(deepcopy(split["proposed_route"]))
    updated.setdefault("propositions", []).extend(deepcopy(split["proposed_children"]))
    return updated


def _format_decompose_summary(pack: dict) -> str:
    split = pack["suggested_split"]
    route = split["proposed_route"]
    kids = ", ".join(c["id"] for c in split["proposed_children"])
    lines = [
        f"DECOMPOSE {pack['proposition_id']} [mode={pack['epistemic_mode']}, status={pack['readiness']['status']}]",
        f"Statement: {pack['statement']}",
        f"Suggested route: {route['id']} -> children: {kids} (AND within route, OR across routes)",
    ]
    for note in pack["readiness"]["notes"]:
        lines.append(f"Note: {note}")
    lines.append("Parallel 3-angle read-only independent-reviewer attack:")
    for angle in pack["angles"]:
        lines.append(f"  [{angle['index']}] {angle['title']}: {angle['dispatch_cmd']}")
    return "\n".join(lines)
