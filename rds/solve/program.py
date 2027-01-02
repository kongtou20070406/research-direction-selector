"""Research program 4-state DAG, proposition rollup, promotion validity, calibration & run_spec sealing.

Consolidates `skills/research-gate/scripts/program.py` + `program_calibration.py` onto `rds.kernel.fs`.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402

FOUR_STATE_OUTCOMES = ("confirmed", "falsified", "unproven", "out_of_domain")
VALID_EVAL_STAGES = ("", "mechanism_isolation", "system_integration")
WORK_STATUSES = ("open", "active", "blocked", "retired")
VALID_RUN_INTENTS = ("ceiling_lift", "diagnostic", "defensive_fix")
LEGACY_STATUS_MAP = getattr(_fs, "LEGACY_STATUS_MAP", {"partial": "unproven", "pending": "open", "pass": "confirmed", "fail": "falsified"})
_VALID_STATUSES = set(FOUR_STATE_OUTCOMES) | set(WORK_STATUSES) | set(LEGACY_STATUS_MAP)
_EVIDENCE_FILE_EXTS = (".json", ".jsonl", ".md", ".csv", ".tsv", ".tex", ".pdf", ".py", ".log", ".yaml", ".yml", ".txt")


def normalize_eval_stage(stage: str | None) -> str:
    eff = str(stage or "").strip().lower()
    if eff not in VALID_EVAL_STAGES:
        raise ValueError(f"invalid stage {stage!r}; expected one of {VALID_EVAL_STAGES}")
    return eff


def has_degraded_marker(obj: dict) -> bool:
    return _fs.is_truthy_flag(obj.get("degraded_fallback")) or bool(str(obj.get("degraded_from") or "").strip())


def is_isolation_only_parent(parent_prop: dict, child_props: list[dict]) -> bool:
    if str((parent_prop or {}).get("stage") or "").strip().lower() == "mechanism_isolation" or not child_props:
        return False
    return {str((c or {}).get("stage") or "").strip().lower() for c in child_props} == {"mechanism_isolation"}


def extract_north_star_text(data: dict) -> str:
    raw = data.get("north_star")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, dict):
        cur = str(raw.get("current") or "").strip()
        versions = raw.get("versions") if isinstance(raw.get("versions"), list) else []
        if cur:
            for v in versions:
                if isinstance(v, dict) and str(v.get("id") or "").strip() == cur and (stmt := str(v.get("statement") or v.get("summary") or "").strip()):
                    return f"{cur}: {stmt}"
        if versions and isinstance(versions[-1], dict) and (stmt := str(versions[-1].get("statement") or versions[-1].get("summary") or "").strip()):
            vid = str(versions[-1].get("id") or "").strip()
            return f"{vid}: {stmt}" if vid else stmt
        if cur:
            return cur
    return str(data.get("goal") or "").strip()


def load(path: Path) -> dict:
    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return obj if isinstance(obj, dict) else {}


def rollup_propositions(prog: dict) -> dict[str, Any]:
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict) and p.get("id")]
    by_id = {str(p["id"]): p for p in props}
    children: dict[str, list[str]] = {pid: [] for pid in by_id}
    for pid, pr in by_id.items():
        if (par := str(pr.get("parent") or "").strip()) and par in children:
            children[par].append(pid)
    counts = {k: 0 for k in (*FOUR_STATE_OUTCOMES, *WORK_STATUSES)}
    ready_leaves, unproven_nodes, falsified_nodes, out_of_domain_nodes, legacy_statuses = [], [], [], [], []
    for pid, pr in by_id.items():
        raw_st = str(pr.get("status") or "open").strip().lower()
        norm_st = _fs.normalize_status(raw_st)
        if raw_st in LEGACY_STATUS_MAP:
            legacy_statuses.append({"id": pid, "from": raw_st, "to": norm_st})
        if norm_st in counts:
            counts[norm_st] += 1
        if norm_st == "falsified":
            falsified_nodes.append(pid)
        elif norm_st == "out_of_domain":
            out_of_domain_nodes.append(pid)
        elif norm_st == "unproven":
            unproven_nodes.append({"id": pid, "reason": str(pr.get("unproven_reason") or ("legacy_partial" if raw_st == "partial" else "untested")), "next_probe": str(pr.get("next_probe") or "run minimal diagnostic probe")})
    parent_rollups: dict[str, str] = {}
    isolation_blocked: list[str] = []

    def _eff(pid: str, seen: set[str]) -> str:
        if pid in parent_rollups:
            return parent_rollups[pid]
        ch = children.get(pid) or []
        if not ch or pid in seen:
            return _fs.normalize_status((by_id.get(pid) or {}).get("status"))
        ch_states = {_eff(c, seen | {pid}) for c in ch if c in by_id}
        if not ch_states:
            return _fs.normalize_status((by_id.get(pid) or {}).get("status"))
        if ch_states == {"confirmed"}:
            if is_isolation_only_parent(by_id.get(pid) or {}, [by_id[c] for c in ch if c in by_id]):
                res_st = "unproven"
                if pid not in isolation_blocked:
                    isolation_blocked.append(pid)
            else:
                res_st = "confirmed"
        elif "falsified" in ch_states and not (ch_states & {"open", "active", "unproven"}):
            res_st = "falsified"
        elif "unproven" in ch_states or ("confirmed" in ch_states and (ch_states & {"open", "active"})):
            res_st = "unproven"
        elif ch_states & {"open", "active"}:
            res_st = "open"
        elif ch_states == {"out_of_domain"}:
            res_st = "out_of_domain"
        else:
            res_st = _fs.normalize_status(by_id[pid].get("status"))
        parent_rollups[pid] = res_st
        return res_st

    for pid in sorted(children):
        if children[pid]:
            _eff(pid, set())
    u_by_id = {u["id"]: u for u in unproven_nodes}
    for pid in isolation_blocked:
        ent = {"id": pid, "reason": "mechanism_isolation_pending_integration", "next_probe": str((by_id.get(pid) or {}).get("next_probe") or "run matched system_integration eval")}
        (u_by_id[pid].update(ent) if pid in u_by_id else unproven_nodes.append(ent))
    for pid, pr in by_id.items():
        if _fs.normalize_status(pr.get("status")) in ("open", "active") and not children[pid] and all(_eff(str(d), set()) == "confirmed" for d in (pr.get("depends_on") or [])):
            ready_leaves.append(pid)
    return {"north_star": extract_north_star_text(prog), "total_propositions": len(by_id), "counts": counts, "ready_leaves": ready_leaves, "unproven_nodes": unproven_nodes, "falsified_nodes": falsified_nodes, "out_of_domain_nodes": out_of_domain_nodes, "parent_rollups": parent_rollups, "legacy_statuses": legacy_statuses}


def review(prog: dict, *, today: str = "") -> dict[str, Any]:
    del today
    return rollup_propositions(prog)


def propose_claim(prog: dict, cid: str, statement: str, proposition: str, evidence: list[str], source: str, root: Path | None = None) -> tuple[str, str, dict]:
    del root
    new = json.loads(json.dumps(prog))
    claims = new.setdefault("claims", [])
    if any(isinstance(c, dict) and str(c.get("id") or "") == cid for c in claims):
        return "exists", f"{cid} already recorded", new
    target, inferred = (proposition or "").strip(), False
    if not target:
        focus = new.get("focus")
        if isinstance(focus, dict) and isinstance(focus.get("active"), list) and len(focus["active"]) == 1:
            target, inferred = str(focus["active"][0]), True
        elif isinstance(focus, str) and focus.strip():
            target, inferred = focus.strip(), True
    if not target:
        return "needs_proposition", "no proposition or single focus specified", new
    entry: dict[str, Any] = {"id": cid, "statement": statement, "proposition": target, "evidence": list(evidence), "source": source, "status": "proposed"}
    if inferred:
        entry["proposition_inferred_from"] = "focus"
    claims.append(entry)
    return "added", f"{cid} -> {target}", new


def _looks_like_file_ref(ev: str) -> bool:
    s = (ev or "").strip()
    return bool(s and not s.startswith(("http://", "https://", "arxiv:", "doi:")) and (s.lower().endswith(_EVIDENCE_FILE_EXTS) or s.startswith(("./", "../", ".\\", "..\\"))))


def check_program(path: Path, *, root: Path | None = None) -> dict[str, Any]:
    if not path.is_file():
        return {"ok": False, "errors": [f"program file not found: {path}"]}
    eff_root = (root or path.parent).expanduser().resolve()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {path}: {exc}"]}
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["program.json root must be a JSON object"]}
    errors, warnings = [], []
    if not extract_north_star_text(data):
        errors.append("missing non-empty `north_star` (or `goal`)")
    props = data.get("propositions") or []
    if not isinstance(props, list):
        return {"ok": False, "errors": ["`propositions` must be a list"]}
    ids, deps, parents = set(), {}, {}
    for idx, pr in enumerate(props):
        if not isinstance(pr, dict) or not (pid := str(pr.get("id") or "").strip()):
            errors.append(f"propositions[{idx}] invalid or missing `id`"); continue
        if pid in ids:
            errors.append(f"duplicate proposition id: {pid}")
        ids.add(pid)
        raw_st = str(pr.get("status") or "open").strip().lower()
        if raw_st not in _VALID_STATUSES:
            errors.append(f"{pid}: invalid status {raw_st!r}")
        else:
            norm_st = _fs.normalize_status(raw_st)
            if raw_st in LEGACY_STATUS_MAP:
                warnings.append(f"{pid}: legacy status {raw_st!r} -> {norm_st!r}")
            raw_ev = pr.get("evidence")
            ev_items = [str(it.get("path") or "").strip() if isinstance(it, dict) else str(it or "").strip() for it in (raw_ev if isinstance(raw_ev, list) else ([raw_ev] if raw_ev else [])) if str(it.get("path") if isinstance(it, dict) else (it or "")).strip()]
            if norm_st in ("confirmed", "falsified") and not (ev_items or pr.get("result") or pr.get("claims")):
                errors.append(f"{pid}: status={raw_st} requires evidence/result/claims")
            if norm_st in ("confirmed", "falsified") and has_degraded_marker(pr):
                errors.append(f"{pid}: degraded run cannot be confirmed/falsified")
            for ev_s in ev_items:
                if _looks_like_file_ref(ev_s):
                    ep = Path(ev_s)
                    if not (ep.exists() if ep.is_absolute() else ((eff_root / ep).exists() or (path.parent / ep).exists())):
                        errors.append(f"{pid}: missing evidence file {ev_s!r}")
        deps[pid] = [str(d) for d in (pr.get("depends_on") or [])]
        if par := str(pr.get("parent") or "").strip():
            parents[pid] = par
    for pid, par in parents.items():
        if par not in ids:
            errors.append(f"{pid}: unknown parent {par!r}")
        seen_p, cur = {pid}, par
        while cur and cur in ids:
            if cur in seen_p:
                errors.append(f"parent cycle involving {pid}"); break
            seen_p.add(cur)
            if cur in deps.get(pid, []):
                errors.append(f"mixed parent/depends_on deadlock: {pid} -> {cur}")
            cur = parents.get(cur)
    for pid, dlist in deps.items():
        for d in dlist:
            if d not in ids:
                errors.append(f"{pid}: unknown depends_on {d!r}")
    unified: dict[str, list[str]] = {pid: list(deps.get(pid, [])) for pid in ids}
    for ch, par in parents.items():
        if par in unified and ch not in unified[par]:
            unified[par].append(ch)
    visiting, visited = set(), set()

    def _dfs(node: str) -> None:
        if node in visiting:
            errors.append(f"cycle deadlock involving {node}"); return
        if node in visited:
            return
        visiting.add(node)
        for nxt in unified.get(node, []):
            if nxt in unified:
                _dfs(nxt)
        visiting.remove(node); visited.add(node)

    for pid in sorted(unified):
        _dfs(pid)
    return {"ok": not errors, "propositions": len(ids), "errors": errors, "warnings": warnings}


def check_promotion_validity(candidate_metrics: dict[str, float], baseline_metrics: dict[str, float], *, internal_keys: list[str], external_keys: list[str], max_external_drop: float = 0.01, lower_is_better: set[str] | None = None) -> dict[str, Any]:
    low_set = lower_is_better or set()
    errors, gains = [], 0
    for k in internal_keys:
        if k in candidate_metrics and k in baseline_metrics:
            d = (baseline_metrics[k] - candidate_metrics[k]) if k in low_set else (candidate_metrics[k] - baseline_metrics[k])
            if d > 0:
                gains += 1
            elif d < -max_external_drop:
                errors.append(f"INTERNAL-MECHANISM-REGRESSION: `{k}` degraded")
    if internal_keys and gains == 0 and not errors:
        errors.append("NO-INTERNAL-GAIN")
    for k in external_keys:
        if k in candidate_metrics and k in baseline_metrics:
            d = (baseline_metrics[k] - candidate_metrics[k]) if k in low_set else (candidate_metrics[k] - baseline_metrics[k])
            if d < -max_external_drop:
                errors.append(f"AUX-LOSS-EXTERNAL-HIJACK: `{k}` regressed by {d:.4f}")
    return {"ok": not errors, "internal_gains": gains, "errors": errors}


def resolve_spec_metadata(run_spec: Path | str | dict | None, *, verify_fn: Callable[[Path], dict], degraded_fallback: bool, degraded_from: str, stage: str) -> tuple[bool, dict]:
    spec_payload: dict[str, Any] = {}
    if run_spec is not None:
        if isinstance(run_spec, (Path, str)):
            ver = verify_fn(Path(run_spec))
            if not ver.get("ok"):
                return False, {"errors": list(ver.get("errors") or ["run_spec verification failed"])}
            spec_payload = ver.get("payload") if isinstance(ver.get("payload"), dict) else {}
        elif isinstance(run_spec, dict):
            if "ok" not in run_spec:
                return False, {"errors": ["unsealed_run_spec_dict_forbidden"]}
            if run_spec.get("ok") is not True or not isinstance(run_spec.get("payload"), dict):
                return False, {"errors": list(run_spec.get("errors") or ["invalid run_spec envelope"])}
            spec_payload = run_spec["payload"]
        else:
            raise ValueError("run_spec must be Path, dict, or None")
    rt_stage, sp_stage = normalize_eval_stage(stage), normalize_eval_stage(spec_payload.get("stage"))
    if rt_stage and sp_stage and rt_stage != sp_stage:
        raise ValueError(f"contradicting stage: {rt_stage!r} != {sp_stage!r}")
    sp_df, rt_df = str(spec_payload.get("degraded_from") or "").strip(), str(degraded_from or "").strip()
    eff_df = f"{sp_df}; {rt_df}" if (sp_df and rt_df and sp_df != rt_df) else (sp_df or rt_df)
    return True, {
        "degraded_fallback": bool(degraded_fallback or _fs.is_truthy_flag(spec_payload.get("degraded_fallback")) or eff_df),
        "degraded_from": eff_df, "stage": rt_stage or sp_stage,
        "repo_root": str(spec_payload.get("repo_root") or "").strip(),
        "proposition": str(spec_payload.get("proposition") or "").strip(),
        "run_id": str(spec_payload.get("run_id") or "").strip(),
    }


def _emit_program_graph_event(
    repo_root: Path | str | None,
    *,
    event: str,
    proposition: str,
    run_id: str = "",
    text: str = "",
    status: str = "open",
    outcome: str = "",
    spec_path: Path | None = None,
) -> dict[str, Any]:
    """Fail-open 0-LLM hook: append 1 thin semantic edge ONLY when `<repo_root>/.rds/context_graph/nodes.jsonl` exists."""
    if not repo_root or not str(proposition or "").strip():
        return {"ok": True, "skipped": True}
    try:
        root = Path(repo_root).expanduser().resolve()
        gdir = next((cand for cand in (root / ".rds" / "context_graph", root / ".rds" / "graph") if (cand / "nodes.jsonl").is_file()), None)
        if gdir is None:
            return {"ok": True, "skipped": True}
        from rds.memory import ctx_graph as _cg
        from rds.memory import ctx_ingest as _ci

        graph = _cg.ContextGraph(gdir, auto_init=False)
        prop_slug = _ci._slug(proposition)  # noqa: SLF001
        prop_hash = _ci._sha16(proposition)  # noqa: SLF001
        prop_lid = f"prop:{prop_slug}:{prop_hash}"
        proj_name = root.name or "project"
        with graph.batch():
            prev_p = graph.get_nodes_by_logical_id(prop_lid)
            prop_node = prev_p[-1] if prev_p else graph.add_node(
                logical_id=prop_lid,
                payload={"kind": "proposition", "proposition": proposition, "statement": f"Proposition {proposition}", "project": proj_name, "status": "open"},
                tags=("proposition", f"project:{proj_name}"),
            )
            if event == "seal_run":
                ev_items: list[tuple[str, str, Any]] = []
                if spec_path is not None and spec_path.is_file():
                    raw_s = spec_path.read_bytes()
                    ev_items.append(("file", spec_path.name, (raw_s, hashlib.sha256(raw_s).hexdigest())))
                _ci.record_structured_item(
                    graph, kind="claim", text=text or f"Sealed run {run_id} for {proposition}",
                    status="open", project=proj_name, evidence_items=ev_items,
                    depends_on_items=[(prop_node.id, prop_node.logical_id)],
                )
            elif event == "calibrate" and outcome in ("SUPPORT", "REJECT"):
                run_hash = _ci._sha16(f"{run_id}:{status}")  # noqa: SLF001
                alid = f"assess:program:{prop_slug}:{prop_hash}:{run_hash}"
                prev_a = graph.get_nodes_by_logical_id(alid)
                a_node = prev_a[-1] if prev_a else graph.add_node(
                    logical_id=alid,
                    payload={
                        "kind": "assessment", "outcome": outcome, "basis": "DETERMINISTIC",
                        "assumptions_reviewed": True, "project": proj_name, "run_id": run_id,
                        "statement": text or f"Program verdict {status} for {proposition}",
                    },
                    tags=("assessment", f"project:{proj_name}"),
                )
                _ci._add_edge_once(graph, a_node.id, prop_node.id, "used", role="target")  # noqa: SLF001
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}:{exc}"}


def calibrate_result(
    *, met_pass_line: bool | None, hit_falsify_line: bool = False, in_target_domain: bool = True,
    ci_crosses_zero: bool = False, underpowered: bool = False, causal_probe_ran: bool = True,
    baseline_compared: bool = True, run_spec: Path | dict | None = None,
    degraded_fallback: bool = False, degraded_from: str = "", unmatched_stabilizers: bool = False, stage: str = "",
) -> dict[str, Any]:
    missing_diag = [*([("causal_attribution_probe")] if not causal_probe_ran else []), *([("matched_baseline_comparison")] if not baseline_compared else [])]
    ok_spec, meta = resolve_spec_metadata(run_spec, verify_fn=verify_run_spec, degraded_fallback=degraded_fallback, degraded_from=degraded_from, stage=stage)
    if not ok_spec:
        return {"ok": False, "status": "unproven", "positive_signal": False, "unproven_reason": "invalid_run_spec", "missing_diagnostics": missing_diag, "claim_ceiling": "unverified_run_spec_no_verdict", "control_action": "repair_or_reseal_run_spec", "degraded_fallback": bool(degraded_fallback or degraded_from), "degraded_from": str(degraded_from or "").strip(), "unmatched_stabilizers": bool(unmatched_stabilizers), "stage": str(stage or "").strip().lower(), "errors": meta["errors"]}
    tags = {"degraded_fallback": meta["degraded_fallback"], "degraded_from": meta["degraded_from"], "unmatched_stabilizers": bool(unmatched_stabilizers), "stage": meta["stage"]}
    def _out(st: str, pos: bool, reason: str | None, ceil: str, act: str, diag: list[str] | None = None) -> dict[str, Any]:
        return {"ok": True, "status": st, "positive_signal": pos, "unproven_reason": reason, "missing_diagnostics": missing_diag if diag is None else diag, "claim_ceiling": ceil, "control_action": act, **tags}
    if not in_target_domain:
        return _out("out_of_domain", False, None, "boundary_finding_only", "switch_benchmark_or_boundary")
    if meta["degraded_fallback"]:
        return _out("unproven", False, "degraded_fallback", "degraded_legacy_run_no_target_verdict", "log_under_legacy_and_unblock_faithful_run")
    if hit_falsify_line and met_pass_line is True:
        return _out("unproven", False, "conflicting_thresholds", "inconclusive_conflicting_thresholds", "audit_thresholds")
    if ci_crosses_zero or underpowered:
        return _out("unproven", False, "underpowered", "inconclusive_no_verdict", "run_minimal_diagnostic_probe")
    if unmatched_stabilizers:
        return _out("unproven", met_pass_line is True, "unmatched_stabilizers", "confounded_stabilizers_no_causal_verdict", "align_unrelated_stabilizers_before_judging")
    if hit_falsify_line:
        res_f = _out(
            "falsified", False, None,
            "isolated_mechanism_falsified" if meta["stage"] == "mechanism_isolation" else "falsified_record_dead_end",
            "diagnose_mechanism_or_split_leaf" if meta["stage"] == "mechanism_isolation" else "prune_and_split_alternative",
        )
        ev_f = _emit_program_graph_event(
            meta.get("repo_root"), event="calibrate", proposition=meta.get("proposition", ""),
            run_id=meta.get("run_id", ""), status="falsified", outcome="REJECT",
            text=f"Program falsified {meta.get('proposition', '')} ({res_f['claim_ceiling']})",
        )
        if not ev_f.get("ok"):
            res_f["graph_event_error"] = ev_f.get("error", "unknown")
        return res_f
    if met_pass_line is None:
        return _out("unproven", False, "untested", "inconclusive_no_verdict", "run_minimal_diagnostic_probe")
    if met_pass_line is True:
        if missing_diag:
            return _out("unproven", True, "untested", "preliminary_signal_pending_attribution", "run_minimal_diagnostic_probe")
        res_c = _out(
            "confirmed", True, None,
            "mechanism_bottleneck_broken_pending_integration" if meta["stage"] == "mechanism_isolation" else "full_causal_claim",
            "proceed_to_system_integration" if meta["stage"] == "mechanism_isolation" else "lock_asset_and_rollup", diag=[],
        )
        ev_c = _emit_program_graph_event(
            meta.get("repo_root"), event="calibrate", proposition=meta.get("proposition", ""),
            run_id=meta.get("run_id", ""), status="confirmed", outcome="SUPPORT",
            text=f"Program confirmed {meta.get('proposition', '')} ({res_c['claim_ceiling']})",
        )
        if not ev_c.get("ok"):
            res_c["graph_event_error"] = ev_c.get("error", "unknown")
        return res_c
    return _out("unproven", False, "neither_pass_nor_falsify_line_crossed", "no_directional_claim", "run_minimal_diagnostic_probe")


def _git_head_info(repo_root: Path) -> tuple[str, bool]:
    if not (repo_root / ".git").exists():
        return "", False
    head = subprocess.run(["git", "-C", str(repo_root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
    dirty = subprocess.run(["git", "-C", str(repo_root), "status", "--porcelain"], capture_output=True, text=True, check=False)
    return (head.stdout or "").strip(), bool((dirty.stdout or "").strip())


def _compute_eval_hashes(eval_files: list[Path] | None, root: Path) -> tuple[dict[str, str], str | None]:
    if not eval_files:
        return {}, None
    hashes: dict[str, str] = {}
    for ef in eval_files:
        p = (ef if ef.is_absolute() else (root / ef)).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"eval_file not found: {p}")
        rel = p.relative_to(root).as_posix() if root in p.parents else p.as_posix()
        hashes.setdefault(rel, hashlib.sha256(p.read_bytes()).hexdigest())
    return hashes, hashlib.sha256("+".join(f"{r}:{h}" for r, h in sorted(hashes.items())).encode("utf-8")).hexdigest()


def seal_run_spec(
    out_dir: Path, *, run_id: str, proposition: str, pass_line: str, falsify_line: str,
    command: str = "", repo_root: Path | None = None, proofline_ratio: float | None = None,
    est_total_min: float | None = None, eval_files: list[Path] | None = None, goal_link: str = "",
    intent: str = "ceiling_lift", expected_lift: str = "", degraded_from: str = "", stage: str = "", force: bool = False,
) -> dict[str, Any]:
    if not pass_line.strip() or not falsify_line.strip():
        raise ValueError("seal_run_spec requires non-empty pass_line and falsify_line")
    eff_intent = (intent or "ceiling_lift").strip().lower()
    if eff_intent not in VALID_RUN_INTENTS:
        raise ValueError(f"invalid intent {intent!r}")
    if proofline_ratio is not None and (not math.isfinite(float(proofline_ratio)) or float(proofline_ratio) <= 0.0):
        raise ValueError("proofline_ratio must be finite positive")
    if est_total_min is not None and (not math.isfinite(float(est_total_min)) or float(est_total_min) < 0.0):
        raise ValueError("est_total_min must be finite non-negative")
    eff_stage, root = normalize_eval_stage(stage), (repo_root or Path.cwd()).resolve()
    commit, dirty = _git_head_info(root)
    eval_map, eval_hash = _compute_eval_hashes(eval_files, root)
    payload: dict[str, Any] = {
        "schema": "rds-run-spec/v1", "run_id": run_id, "proposition": proposition,
        "sealed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": commit, "git_dirty": dirty, "repo_root": str(root),
        "eval_hash": eval_hash, "eval_files": eval_map, "pass_line": pass_line.strip(),
        "falsify_line": falsify_line.strip(), "command": command.strip(),
        "proofline_ratio": float(proofline_ratio) if proofline_ratio is not None else None,
        "goal_link": goal_link.strip(), "intent": eff_intent, "expected_lift": expected_lift.strip(),
    }
    if degraded_from.strip():
        payload["degraded_from"] = degraded_from.strip()
    if eff_stage:
        payload["stage"] = eff_stage
    if est_total_min is not None:
        payload["est_total_min"] = float(est_total_min)
    blob = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    spec_path, sha_path = out_dir / "run_spec.sealed.json", out_dir / "run_spec.sealed.json.sha256"
    out_dir.mkdir(parents=True, exist_ok=True)
    if force:
        spec_path.write_text(blob, encoding="utf-8", newline="\n")
    else:
        if sha_path.exists():
            raise FileExistsError(f"run_spec already sealed at {spec_path}")
        fd = os.open(str(spec_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(blob)
    sha_path.write_text(digest + "\n", encoding="utf-8", newline="\n")
    ev_s = _emit_program_graph_event(
        root, event="seal_run", proposition=proposition, run_id=run_id,
        text=f"[{proposition}] {run_id}: pass={pass_line.strip()} | falsify={falsify_line.strip()}",
        spec_path=spec_path,
    )
    out_s: dict[str, Any] = {"ok": True, "spec": str(spec_path), "sha256": digest, "payload": payload}
    if not ev_s.get("ok"):
        out_s["graph_event_error"] = ev_s.get("error", "unknown")
    return out_s


def _locate_eval_file(rel: str, *, spec_dir: Path, root: Path | None) -> Path | None:
    rp = Path(rel)
    if rp.is_absolute():
        return rp if rp.is_file() else None
    if root is not None:
        cand = root.expanduser().resolve() / rp
        return cand if cand.is_file() else None
    for b in (spec_dir, *list(spec_dir.parents)[:4], Path.cwd()):
        if (cand := b / rp).is_file():
            return cand
    return None


def verify_run_spec(out_dir_or_spec: Path, *, root: Path | None = None) -> dict[str, Any]:
    spec_path = out_dir_or_spec / "run_spec.sealed.json" if out_dir_or_spec.is_dir() else out_dir_or_spec
    sha_path = spec_path.with_name(spec_path.name + ".sha256")
    if not spec_path.is_file():
        return {"ok": False, "errors": [f"missing run_spec: {spec_path}"]}
    if not sha_path.is_file():
        return {"ok": False, "errors": [f"missing seal sha256: {sha_path}"]}
    blob = spec_path.read_text(encoding="utf-8")
    actual, expected = hashlib.sha256(blob.encode("utf-8")).hexdigest(), sha_path.read_text(encoding="utf-8").strip()
    errors = [] if actual == expected else [f"run_spec sha256 mismatch: {actual[:12]} != {expected[:12]}"]
    try:
        payload = json.loads(blob)
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON: {exc}"]}
    if not str(payload.get("pass_line") or "").strip() or not str(payload.get("falsify_line") or "").strip():
        errors.append("missing pass_line or falsify_line")
    eval_files = payload.get("eval_files") if isinstance(payload.get("eval_files"), dict) else {}
    eff_root = root if root is not None else (Path(payload["repo_root"]) if payload.get("repo_root") else None)
    if eval_files:
        parts = []
        for rel, exp_h in sorted(eval_files.items()):
            found_p = _locate_eval_file(str(rel), spec_dir=spec_path.parent.resolve(), root=eff_root)
            if found_p is None:
                errors.append(f"sealed eval_file missing: {rel}"); continue
            full_h = hashlib.sha256(found_p.read_bytes()).hexdigest()
            exp_s = str(exp_h)
            cur_h = full_h[: len(exp_s)] if len(exp_s) in (16, 64) else full_h
            parts.append(f"{rel}:{cur_h}")
            if cur_h != exp_s:
                errors.append(f"sealed eval_file tampered: {rel}")
        if len(parts) == len(eval_files):
            exp_c = str(payload.get("eval_hash") or "").strip()
            if not exp_c:
                errors.append("missing eval_hash for sealed eval_files")
            else:
                cur_c = hashlib.sha256("+".join(sorted(parts)).encode("utf-8")).hexdigest()
                if (cur_c[: len(exp_c)] if len(exp_c) in (16, 64) else cur_c) != exp_c:
                    errors.append("sealed eval_hash mismatch")
    return {"ok": not errors, "sha256": actual, "payload": payload, "errors": errors}


def align_program(program_path: Path, *, goal_path: Path | None = None, runs_dir: Path | None = None, drift_window: int = 2) -> dict[str, Any]:
    prog = load(program_path)
    roll = rollup_propositions(prog)
    gpath = goal_path or (program_path.parent / "GOAL.md")
    north_star = " — ".join(ln.lstrip("#").strip() for ln in gpath.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip())[:240] if gpath.is_file() else extract_north_star_text(prog)[:240]
    rdir = runs_dir or (program_path.parent / "runs")
    recent_specs, tampered = [], []
    if rdir.is_dir():
        found = []
        for sp in rdir.rglob("run_spec.sealed.json"):
            ver = verify_run_spec(sp, root=program_path.parent)
            if not ver.get("ok"):
                tampered.append(sp.parent.name); continue
            found.append((sp.stat().st_mtime, ver["payload"]))
        found.sort(key=lambda x: (str(x[1].get("sealed_at") or ""), x[0]), reverse=True)
        recent_specs = [x[1] for x in found[: max(4, drift_window)]]
    tail = recent_specs[: max(1, drift_window)]
    def_streak = sum(1 for s in tail if str(s.get("intent") or "").lower() == "defensive_fix" or not str(s.get("goal_link") or "").strip())
    unproven_n = sum(int((roll.get("counts") or {}).get(k, 0)) for k in ("unproven", "open", "active"))
    proxy_drift = bool(len(tail) >= drift_window and def_streak >= drift_window and unproven_n > 0)
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict)]
    root_confirmed = [str(p.get("id") or "") for p in props if _fs.normalize_status(p.get("status")) == "confirmed" and not str(p.get("parent") or "").strip()]
    frag_alert = {"flagged": len(root_confirmed) >= 3, "root_confirmed_count": len(root_confirmed), "ids": root_confirmed[:6], "independent_confirmed_ids": root_confirmed[:6]}
    unexplained_b = [
        str(p.get("id") or "") for p in props
        if _fs.normalize_status(p.get("status")) == "out_of_domain"
        and not any(str(p.get(k) or "").strip() for k in ("mechanism_reason", "boundary_reason", "reason"))
    ]
    children_by_parent: dict[str, list[dict[str, Any]]] = {}
    for p in props:
        par = str(p.get("parent") or "").strip()
        if par:
            children_by_parent.setdefault(par, []).append(p)
    goal_rev_proposals: list[dict[str, Any]] = []
    for par_id, kids in sorted(children_by_parent.items()):
        fals_kids = [str(k.get("id") or "") for k in kids if _fs.normalize_status(k.get("status")) == "falsified"]
        has_confirmed = any(_fs.normalize_status(k.get("status")) == "confirmed" for k in kids)
        if len(fals_kids) >= 2 and not has_confirmed:
            goal_rev_proposals.append({
                "scope": par_id,
                "falsified_children": fals_kids,
                "reason": f"{par_id} has {len(fals_kids)} falsified children ({', '.join(fals_kids[:4])})",
            })
    advisories = []
    if tampered:
        advisories.append(f"TAMPERED_RUN_SPEC: {', '.join(tampered[:3])}")
    if proxy_drift:
        advisories.append(f"PROXY_DRIFT: last {drift_window} runs lacked ceiling_lift goal_link")
    for gp in goal_rev_proposals:
        advisories.append(f"REVISE_GOAL_PROPOSAL: {gp['scope']} ({len(gp['falsified_children'])} falsified children)")
    if frag_alert["flagged"]:
        advisories.append(f"FRAGMENTATION_ALERT: {len(root_confirmed)} disconnected confirmed roots ({', '.join(root_confirmed[:4])})")
    if unexplained_b:
        advisories.append(f"UNEXPLAINED_BOUNDARY: missing mechanism_reason on {', '.join(unexplained_b[:4])}")
    return {
        "ok": True,
        "north_star": north_star,
        "proxy_drift": proxy_drift,
        "recent_runs_checked": len(recent_specs),
        "fragmentation_alert": frag_alert,
        "unexplained_boundaries": unexplained_b,
        "goal_revision_proposals": goal_rev_proposals,
        "next_ceiling_lifts": [{"id": lid} for lid in (roll.get("ready_leaves") or [])[:3]],
        "advisories": advisories,
    }


def main(argv: list[str] | None = None) -> int:
    import importlib

    ops = importlib.import_module("rds.solve.program_ops")
    return int(ops.run_cli(sys.modules[__name__], argv) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
