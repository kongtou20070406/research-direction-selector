"""Unified research program DAG, four-state calibration, atomic run_spec sealing, and live GOAL/proposition splitting."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import program_calibration as _cal  # noqa: E402

FOUR_STATE_OUTCOMES = ("confirmed", "falsified", "unproven", "out_of_domain")
VALID_EVAL_STAGES = _cal.VALID_EVAL_STAGES
WORK_STATUSES = ("open", "active", "blocked", "retired")
LEGACY_STATUS_MAP = {
    "proved": "confirmed",
    "done": "confirmed",
    "pass": "confirmed",
    "supported": "confirmed",
    "partial": "unproven",
    "fail": "falsified",
    "refuted": "falsified",
    "parked": "retired",
}
_VALID_STATUSES = set(FOUR_STATE_OUTCOMES) | set(WORK_STATUSES) | set(LEGACY_STATUS_MAP)
_PRIOR_ART_RE = re.compile(r"prior\s*art|arXiv:\d{4}\.\d{4,5}|https?://|先行工作|文献|相关工作", re.I)


def normalize_status(raw: str | None) -> str:
    """Normalize legacy or canonical proposition statuses into the 4-state + workflow taxonomy."""
    st = str(raw or "open").strip().lower()
    return LEGACY_STATUS_MAP.get(st, st)


def extract_north_star_text(data: dict) -> str:
    """Extract readable north-star text whether stored as plain string or versioned dict."""
    raw = data.get("north_star")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if isinstance(raw, dict):
        cur = str(raw.get("current") or "").strip()
        versions = raw.get("versions") if isinstance(raw.get("versions"), list) else []
        if cur:
            for v in versions:
                if isinstance(v, dict) and str(v.get("id") or "").strip() == cur:
                    stmt = str(v.get("statement") or v.get("summary") or "").strip()
                    if stmt:
                        return f"{cur}: {stmt}"
        if versions and isinstance(versions[-1], dict):
            stmt = str(versions[-1].get("statement") or versions[-1].get("summary") or "").strip()
            vid = str(versions[-1].get("id") or "").strip()
            if stmt:
                return f"{vid}: {stmt}" if vid else stmt
        if cur:
            return cur
    goal = data.get("goal")
    return str(goal).strip() if isinstance(goal, str) and goal.strip() else ""


def load(path: Path) -> dict:
    """Load program.json cleanly (compatibility API for project tools)."""
    obj = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return obj if isinstance(obj, dict) else {}


def rollup_propositions(prog: dict) -> dict:
    """Compute canonical four-state counts, ready leaves, unproven probes, and parent rollups."""
    props = [p for p in (prog.get("propositions") or []) if isinstance(p, dict) and p.get("id")]
    by_id = {str(p["id"]): p for p in props}
    children: dict[str, list[str]] = {pid: [] for pid in by_id}
    for pid, pr in by_id.items():
        par = str(pr.get("parent") or "").strip()
        if par and par in children:
            children[par].append(pid)

    counts = {k: 0 for k in (*FOUR_STATE_OUTCOMES, *WORK_STATUSES)}
    ready_leaves: list[str] = []
    unproven_nodes: list[dict] = []
    falsified_nodes: list[str] = []
    out_of_domain_nodes: list[str] = []
    legacy_statuses: list[dict] = []

    for pid, pr in by_id.items():
        raw_st = str(pr.get("status") or "open").strip().lower()
        norm_st = normalize_status(raw_st)
        if raw_st in LEGACY_STATUS_MAP:
            legacy_statuses.append({"id": pid, "from": raw_st, "to": norm_st})
        if norm_st in counts:
            counts[norm_st] += 1
        if norm_st == "falsified":
            falsified_nodes.append(pid)
        elif norm_st == "out_of_domain":
            out_of_domain_nodes.append(pid)
        elif norm_st == "unproven":
            unproven_nodes.append({
                "id": pid,
                "reason": str(pr.get("unproven_reason") or ("legacy_partial" if raw_st == "partial" else "untested")),
                "next_probe": str(pr.get("next_probe") or "run minimal diagnostic probe or increase n"),
            })

    parent_rollups: dict[str, str] = {}
    isolation_blocked_parents: list[str] = []

    def _eff_state(pid: str, seen: set[str]) -> str:
        if pid in parent_rollups:
            return parent_rollups[pid]
        ch = children.get(pid) or []
        if not ch or pid in seen:
            return normalize_status((by_id.get(pid) or {}).get("status"))
        nxt_seen = seen | {pid}
        ch_states = {_eff_state(c, nxt_seen) for c in ch if c in by_id}
        if not ch_states:
            return normalize_status((by_id.get(pid) or {}).get("status"))
        if ch_states == {"confirmed"}:
            if _cal.is_isolation_only_parent(by_id.get(pid) or {}, [by_id[c] for c in ch if c in by_id]):
                res_st = "unproven"
                if pid not in isolation_blocked_parents:
                    isolation_blocked_parents.append(pid)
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
            res_st = normalize_status(by_id[pid].get("status"))
        parent_rollups[pid] = res_st
        return res_st

    for pid in sorted(children):
        if children[pid]:
            _eff_state(pid, set())

    unproven_by_id = {u["id"]: u for u in unproven_nodes}
    for pid in isolation_blocked_parents:
        entry = {
            "id": pid,
            "reason": "mechanism_isolation_pending_integration",
            "next_probe": str((by_id.get(pid) or {}).get("next_probe") or "run matched blind system_integration evaluation"),
        }
        if pid in unproven_by_id:
            unproven_by_id[pid].update(entry)
        else:
            unproven_nodes.append(entry)
            unproven_by_id[pid] = entry

    for pid, pr in by_id.items():
        norm_st = normalize_status(pr.get("status"))
        if norm_st in ("open", "active") and not children[pid]:
            deps = [str(d) for d in (pr.get("depends_on") or [])]
            if all(_eff_state(d, set()) == "confirmed" for d in deps):
                ready_leaves.append(pid)

    return {
        "north_star": extract_north_star_text(prog),
        "total_propositions": len(by_id),
        "counts": counts,
        "ready_leaves": ready_leaves,
        "unproven_nodes": unproven_nodes,
        "falsified_nodes": falsified_nodes,
        "out_of_domain_nodes": out_of_domain_nodes,
        "parent_rollups": parent_rollups,
        "legacy_statuses": legacy_statuses,
    }


def review(prog: dict, *, today: str = "") -> dict:
    """Summarize open ready leaves and four-state rollups in program.json (compatibility API)."""
    del today
    return rollup_propositions(prog)


def propose_claim(
    prog: dict, cid: str, statement: str, proposition: str, evidence: list[str], source: str, root: Path | None = None,
) -> tuple[str, str, dict]:
    """Append a proposed claim to program.json dict without mutating caller's dict."""
    del root
    new = json.loads(json.dumps(prog))
    claims = new.setdefault("claims", [])
    if any(isinstance(c, dict) and str(c.get("id") or "") == cid for c in claims):
        return "exists", f"{cid} already recorded", new
    target = (proposition or "").strip()
    inferred = False
    if not target:
        focus = new.get("focus")
        if isinstance(focus, dict) and isinstance(focus.get("active"), list) and len(focus["active"]) == 1:
            target, inferred = str(focus["active"][0]), True
        elif isinstance(focus, list) and len(focus) == 1 and isinstance(focus[0], str):
            target, inferred = focus[0], True
        elif isinstance(focus, str) and focus.strip():
            target, inferred = focus.strip(), True
    if not target:
        return "needs_proposition", "no proposition or single focus specified", new
    entry: dict = {
        "id": cid, "statement": statement, "proposition": target,
        "evidence": list(evidence), "source": source, "status": "proposed",
    }
    if inferred:
        entry["proposition_inferred_from"] = "focus"
    claims.append(entry)
    return "added", f"{cid} -> {target}", new


_EVIDENCE_FILE_EXTS = (".json", ".jsonl", ".md", ".csv", ".tsv", ".tex", ".pdf", ".py", ".log", ".yaml", ".yml", ".txt")


def _looks_like_file_ref(ev: str) -> bool:
    s = (ev or "").strip()
    if not s or s.startswith(("http://", "https://", "arxiv:", "doi:")):
        return False
    low = s.lower()
    return low.endswith(_EVIDENCE_FILE_EXTS) or s.startswith(("./", "../", ".\\", "..\\"))


def check_program(path: Path, *, root: Path | None = None) -> dict:
    """Validate program.json north star, four-state statuses, parent tree & depends_on DAG, and file evidence refs."""
    if not path.is_file():
        return {"ok": False, "errors": [f"program file not found: {path}"]}
    eff_root = (root or path.parent).expanduser().resolve()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {path}: {exc}"]}
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["program.json root must be a JSON object"]}

    errors: list[str] = []
    warnings: list[str] = []
    if not extract_north_star_text(data):
        errors.append("missing non-empty `north_star` (or `goal`)")
    props = data.get("propositions") or []
    if not isinstance(props, list):
        return {"ok": False, "errors": ["`propositions` must be a list"]}

    ids: set[str] = set()
    deps: dict[str, list[str]] = {}
    parents: dict[str, str] = {}
    for idx, pr in enumerate(props):
        if not isinstance(pr, dict):
            errors.append(f"propositions[{idx}] must be an object")
            continue
        pid = str(pr.get("id") or "").strip()
        if not pid:
            errors.append(f"propositions[{idx}] missing `id`")
            continue
        if pid in ids:
            errors.append(f"duplicate proposition id: {pid}")
        ids.add(pid)
        raw_st = str(pr.get("status") or "open").strip().lower()
        if raw_st not in _VALID_STATUSES:
            errors.append(f"{pid}: invalid status {raw_st!r}")
        else:
            norm_st = normalize_status(raw_st)
            if raw_st in LEGACY_STATUS_MAP:
                warnings.append(f"{pid}: legacy status {raw_st!r} (normalize to {norm_st!r} in program.json)")
            raw_ev_field = pr.get("evidence")
            ev_items: list[str] = []
            if isinstance(raw_ev_field, list):
                for item in raw_ev_field:
                    s_it = str(item.get("path") or "").strip() if isinstance(item, dict) else ("" if item is None else str(item).strip())
                    if not s_it:
                        errors.append(f"{pid}: empty evidence item in `evidence` list")
                    else:
                        ev_items.append(s_it)
            elif isinstance(raw_ev_field, dict):
                s_it = str(raw_ev_field.get("path") or "").strip()
                if not s_it:
                    errors.append(f"{pid}: evidence object missing non-empty `path`")
                else:
                    ev_items.append(s_it)
            elif isinstance(raw_ev_field, str) and raw_ev_field.strip():
                ev_items.append(raw_ev_field.strip())
            if norm_st in ("confirmed", "falsified") and not (ev_items or pr.get("result") or pr.get("claims")):
                errors.append(f"{pid}: status={raw_st} requires non-empty `evidence`, `result`, or `claims`")
            if norm_st in ("confirmed", "falsified") and _cal.has_degraded_marker(pr):
                errors.append(f"{pid}: status={raw_st} cannot be confirmed/falsified under degraded_fallback/degraded_from")
            for ev_s in ev_items:
                if _looks_like_file_ref(ev_s):
                    ep = Path(ev_s)
                    found_ev = ep.exists() if ep.is_absolute() else ((eff_root / ep).exists() or (path.parent / ep).exists())
                    if not found_ev:
                        errors.append(f"{pid}: missing evidence file {ev_s!r} under {eff_root}")
        deps[pid] = [str(d) for d in (pr.get("depends_on") or [])]
        par = str(pr.get("parent") or "").strip()
        if par:
            parents[pid] = par

    for pid, par in parents.items():
        if par not in ids:
            errors.append(f"{pid}: unknown parent proposition {par!r}")
    for pid in sorted(parents):
        ancestors: set[str] = set()
        seen_p: set[str] = {pid}
        cur = parents.get(pid)
        while cur:
            if cur in seen_p:
                errors.append(f"parent cycle involving {pid} -> {cur}")
                break
            ancestors.add(cur)
            seen_p.add(cur)
            cur = parents.get(cur)
        for d in deps.get(pid, []):
            if d in ancestors:
                errors.append(f"mixed parent/depends_on deadlock: child {pid} depends_on ancestor {d}")

    for pid, dlist in deps.items():
        for d in dlist:
            if d not in ids:
                errors.append(f"{pid}: unknown depends_on target {d!r}")
    unified: dict[str, list[str]] = {pid: list(deps.get(pid, [])) for pid in ids}
    for child_id, par_id in parents.items():
        if par_id in unified and child_id not in unified[par_id]:
            unified[par_id].append(child_id)
    visiting: set[str] = set()
    visited: set[str] = set()

    def _dfs(node: str) -> None:
        if node in visiting:
            errors.append(f"dependency/hierarchy cycle deadlock involving {node}")
            return
        if node in visited:
            return
        visiting.add(node)
        for nxt in unified.get(node, []):
            if nxt in unified:
                _dfs(nxt)
        visiting.remove(node)
        visited.add(node)

    for pid in sorted(unified):
        _dfs(pid)

    return {"ok": not errors, "propositions": len(ids), "errors": errors, "warnings": warnings}


def calibrate_result(
    *,
    met_pass_line: bool | None,
    hit_falsify_line: bool = False,
    in_target_domain: bool = True,
    ci_crosses_zero: bool = False,
    underpowered: bool = False,
    causal_probe_ran: bool = True,
    baseline_compared: bool = True,
    run_spec: Path | dict | None = None,
    degraded_fallback: bool = False,
    degraded_from: str = "",
    unmatched_stabilizers: bool = False,
    stage: str = "",
) -> dict:
    """Non-blocking diagnostic calibrator mapping raw observations and sealed spec metadata to four-state outcomes."""
    return _cal.calibrate_result_impl(
        met_pass_line=met_pass_line, hit_falsify_line=hit_falsify_line, in_target_domain=in_target_domain,
        ci_crosses_zero=ci_crosses_zero, underpowered=underpowered, causal_probe_ran=causal_probe_ran,
        baseline_compared=baseline_compared, run_spec=run_spec, verify_fn=verify_run_spec,
        degraded_fallback=degraded_fallback, degraded_from=degraded_from,
        unmatched_stabilizers=unmatched_stabilizers, stage=stage,
    )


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
        p = ef if ef.is_absolute() else (root / ef)
        p = p.resolve()
        if not p.is_file():
            raise FileNotFoundError(f"eval_file not found: {p}")
        rel = p.relative_to(root).as_posix() if root in p.parents else p.as_posix()
        if rel not in hashes:
            hashes[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    parts = [f"{rel}:{h}" for rel, h in sorted(hashes.items())]
    combined = hashlib.sha256("+".join(parts).encode("utf-8")).hexdigest()
    return hashes, combined


VALID_RUN_INTENTS = ("ceiling_lift", "diagnostic", "defensive_fix")


def seal_run_spec(
    out_dir: Path,
    *,
    run_id: str,
    proposition: str,
    pass_line: str,
    falsify_line: str,
    command: str = "",
    repo_root: Path | None = None,
    proofline_ratio: float | None = None,
    eval_files: list[Path] | None = None,
    goal_link: str = "",
    intent: str = "ceiling_lift",
    expected_lift: str = "",
    degraded_from: str = "",
    stage: str = "",
    force: bool = False,
) -> dict:
    """Write an immutable pre-run contract (`run_spec.sealed.json` + SHA-256), refusing silent overwrite unless `force=True`."""
    if not pass_line.strip() or not falsify_line.strip():
        raise ValueError("seal_run_spec requires non-empty pass_line and falsify_line")
    eff_intent = (intent or "ceiling_lift").strip().lower()
    if eff_intent not in VALID_RUN_INTENTS:
        raise ValueError(f"invalid intent {intent!r}; expected one of {VALID_RUN_INTENTS}")
    eff_stage = _cal.normalize_eval_stage(stage)
    eff_degraded_from = str(degraded_from or "").strip()
    spec_path = out_dir / "run_spec.sealed.json"
    sha_path = out_dir / "run_spec.sealed.json.sha256"
    root = (repo_root or Path.cwd()).resolve()
    commit, dirty = _git_head_info(root)
    eval_map, eval_hash = _compute_eval_hashes(eval_files, root)
    payload = {
        "schema": "rds-run-spec/v1",
        "run_id": run_id,
        "proposition": proposition,
        "sealed_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_commit": commit,
        "git_dirty": dirty,
        "repo_root": str(root),
        "eval_hash": eval_hash,
        "eval_files": eval_map,
        "pass_line": pass_line.strip(),
        "falsify_line": falsify_line.strip(),
        "command": command.strip(),
        "proofline_ratio": proofline_ratio,
        "goal_link": goal_link.strip(),
        "intent": eff_intent,
        "expected_lift": expected_lift.strip(),
    }
    if eff_degraded_from:
        payload["degraded_from"] = eff_degraded_from
    if eff_stage:
        payload["stage"] = eff_stage
    blob = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    digest = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    out_dir.mkdir(parents=True, exist_ok=True)
    import os
    if force:
        spec_path.write_text(blob, encoding="utf-8")
        sha_path.write_text(digest + "\n", encoding="utf-8")
    else:
        if sha_path.exists():
            raise FileExistsError(f"run_spec already sealed at {spec_path}; use a new run directory or pass force=True")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        try:
            fd = os.open(str(spec_path), flags, 0o644)
        except FileExistsError as exc:
            raise FileExistsError(f"run_spec already sealed at {spec_path}; use a new run directory or pass force=True") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(blob)
        sha_path.write_text(digest + "\n", encoding="utf-8")
    return {"ok": True, "spec": str(spec_path), "sha256": digest, "payload": payload}


def _locate_eval_file(rel: str, *, spec_dir: Path, root: Path | None) -> Path | None:
    rp = Path(rel)
    if rp.is_absolute():
        return rp if rp.is_file() else None
    if root is not None:
        # Strict identity space: when repo root is declared, NEVER substitute a same-name copy in run dir or cwd.
        cand = root.expanduser().resolve() / rp
        return cand if cand.is_file() else None
    bases: list[Path] = [spec_dir, *list(spec_dir.parents)[:4], Path.cwd()]
    seen: set[Path] = set()
    for b in bases:
        if b in seen:
            continue
        seen.add(b)
        cand = b / rp
        if cand.is_file():
            return cand
    return None


def verify_run_spec(out_dir_or_spec: Path, *, root: Path | None = None) -> dict:
    """Verify a sealed pre-run contract AND re-hash any sealed eval_files on disk."""
    spec_path = out_dir_or_spec / "run_spec.sealed.json" if out_dir_or_spec.is_dir() else out_dir_or_spec
    sha_path = spec_path.with_name(spec_path.name + ".sha256")
    errors: list[str] = []
    if not spec_path.is_file():
        return {"ok": False, "errors": [f"missing run_spec: {spec_path}"]}
    if not sha_path.is_file():
        return {"ok": False, "errors": [f"missing seal sha256: {sha_path}"]}
    blob = spec_path.read_text(encoding="utf-8")
    actual = hashlib.sha256(blob.encode("utf-8")).hexdigest()
    expected = sha_path.read_text(encoding="utf-8").strip()
    if actual != expected:
        errors.append(f"run_spec sha256 mismatch: {actual[:12]} != {expected[:12]}")
    try:
        payload = json.loads(blob)
    except ValueError as exc:
        return {"ok": False, "errors": [f"invalid JSON in {spec_path}: {exc}"]}
    if not str(payload.get("pass_line") or "").strip() or not str(payload.get("falsify_line") or "").strip():
        errors.append("sealed run_spec missing pass_line or falsify_line")
    eval_files = payload.get("eval_files") if isinstance(payload.get("eval_files"), dict) else {}
    eff_root = root if root is not None else (Path(payload["repo_root"]) if payload.get("repo_root") else None)
    if eval_files:
        parts: list[str] = []
        for rel, exp_h in sorted(eval_files.items()):
            found_p = _locate_eval_file(str(rel), spec_dir=spec_path.parent.resolve(), root=eff_root)
            if found_p is None:
                errors.append(f"sealed eval_file missing on disk: {rel}")
                continue
            full_h = hashlib.sha256(found_p.read_bytes()).hexdigest()
            exp_s = str(exp_h)
            cur_h = full_h[: len(exp_s)] if len(exp_s) in (16, 64) else full_h
            parts.append(f"{rel}:{cur_h}")
            if cur_h != exp_s:
                errors.append(f"sealed eval_file tampered after sealing: {rel} ({cur_h[:16]} != {exp_s[:16]})")
        if len(parts) == len(eval_files) and payload.get("eval_hash"):
            exp_comb = str(payload["eval_hash"])
            cur_comb_full = hashlib.sha256("+".join(sorted(parts)).encode("utf-8")).hexdigest()
            cur_comb = cur_comb_full[: len(exp_comb)] if len(exp_comb) in (16, 64) else cur_comb_full
            if cur_comb != exp_comb:
                errors.append(f"sealed eval_hash mismatch: {cur_comb[:16]} != {exp_comb[:16]}")
    return {"ok": not errors, "sha256": actual, "payload": payload, "errors": errors}


def align_program(
    program_path: Path,
    *,
    goal_path: Path | None = None,
    runs_dir: Path | None = None,
    drift_window: int = 2,
) -> dict:
    """Audit experiment trajectory against GOAL.md: detect silent proxy drift & surface formal Goal Revision Proposals."""
    prog = load(program_path)
    roll = rollup_propositions(prog)
    gpath = goal_path if goal_path is not None else (program_path.parent / "GOAL.md")
    if gpath.is_file():
        lines = [ln.lstrip("#").strip() for ln in gpath.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip()]
        north_star = " — ".join(lines[:2])
    else:
        north_star = extract_north_star_text(prog)
    rdir = runs_dir if runs_dir is not None else (program_path.parent / "runs")
    recent_specs: list[dict] = []
    tampered_specs: list[str] = []
    if rdir.is_dir():
        found: list[tuple[float, dict]] = []
        for sp in rdir.rglob("run_spec.sealed.json"):
            ver = verify_run_spec(sp, root=program_path.parent)
            if not ver.get("ok"):
                tampered_specs.append(f"{sp.parent.name}: {'; '.join(ver.get('errors') or [])[:120]}")
                continue
            obj = ver.get("payload")
            if isinstance(obj, dict):
                found.append((sp.stat().st_mtime, obj))
        found.sort(key=lambda x: (str(x[1].get("sealed_at") or ""), x[0]), reverse=True)
        recent_specs = [x[1] for x in found[: max(4, drift_window)]]

    tail = recent_specs[: max(1, drift_window)]
    defensive_streak = sum(
        1 for s in tail if str(s.get("intent") or "").lower() == "defensive_fix" or not str(s.get("goal_link") or "").strip()
    )
    unproven_n = sum(int((roll.get("counts") or {}).get(k, 0)) for k in ("unproven", "open", "active"))
    proxy_drift = bool(len(tail) >= drift_window and defensive_streak >= drift_window and unproven_n > 0)
    by_parent: dict[str, list[dict]] = {}
    for p in (prog.get("propositions") or []):
        st = normalize_status(p.get("status"))
        if st in ("falsified", "out_of_domain"):
            key = str(p.get("parent") or "root")
            by_parent.setdefault(key, []).append(p)
    revision_proposals: list[dict] = []
    for parent_id, failed in sorted(by_parent.items()):
        if len(failed) >= 2:
            ev = [e for p in failed for e in (p.get("evidence") or []) if str(e).strip()]
            revision_proposals.append({
                "scope": parent_id,
                "falsified_ids": [str(p.get("id") or "") for p in failed],
                "evidence": list(dict.fromkeys(ev))[:6],
                "recommendation": "propose_explicit_goal_revision_to_human",
                "guardrail": "Never silently shrink GOAL.md or substitute an easier proxy; present falsifying evidence and A/B revised-goal options for human sign-off.",
            })

    by_id = {str(p.get("id") or ""): p for p in (prog.get("propositions") or [])}
    confirmed_props = [p for p in (prog.get("propositions") or []) if normalize_status(p.get("status")) == "confirmed"]
    adj: dict[str, set[str]] = {}
    for p in (prog.get("propositions") or []):
        pid = str(p.get("id") or "").strip()
        if not pid:
            continue
        adj.setdefault(pid, set())
        par = str(p.get("parent") or "").strip()
        if par:
            adj[pid].add(par)
            adj.setdefault(par, set()).add(pid)
        for d in (p.get("depends_on") or []):
            ds = str(d).strip()
            if ds:
                adj[pid].add(ds)
                adj.setdefault(ds, set()).add(pid)
    seen_comp: set[str] = set()
    independent_confirmed: list[str] = []
    confirmed_ids = {str(p.get("id") or "").strip() for p in confirmed_props if str(p.get("id") or "").strip()}
    for pid in sorted(confirmed_ids):
        if pid in seen_comp:
            continue
        stack = [pid]
        comp: set[str] = set()
        while stack:
            cur = stack.pop()
            if cur in comp:
                continue
            comp.add(cur)
            stack.extend(adj.get(cur, ()))
        seen_comp |= comp
        comp_confirmed = sorted(n for n in comp if n in confirmed_ids)
        roots = [n for n in comp_confirmed if not str((by_id.get(n) or {}).get("parent") or "").strip()]
        rep = roots[0] if roots else comp_confirmed[0]
        independent_confirmed.append(rep)
    fragmentation_alert = {
        "flagged": len(independent_confirmed) >= 3,
        "independent_confirmed_ids": independent_confirmed,
        "recommendation": (
            "pause_incremental_patches_and_synthesize_unifying_discovery"
            if len(independent_confirmed) >= 3
            else ""
        ),
    }
    _MECH_KEYS = ("mechanism_reason", "root_cause", "alternative_regime", "failure_mechanism", "boundary_note")
    unexplained_boundaries: list[str] = []
    for p in (prog.get("propositions") or []):
        st = normalize_status(p.get("status"))
        if st in ("out_of_domain", "falsified"):
            if not any(str(p.get(k) or "").strip() for k in _MECH_KEYS):
                unexplained_boundaries.append(str(p.get("id") or ""))

    next_lifts = [
        {"id": lid, "statement": str((by_id.get(lid) or {}).get("statement") or (by_id.get(lid) or {}).get("title") or "")[:160]}
        for lid in (roll.get("ready_leaves") or [])[:3]
    ]
    advisories: list[str] = []
    if tampered_specs:
        advisories.append(f"TAMPERED_RUN_SPEC: {len(tampered_specs)} sealed run(s) failed integrity verification ({tampered_specs[0]})")
    if proxy_drift:
        advisories.append(
            f"PROXY_DRIFT: last {drift_window} sealed runs lacked a ceiling_lift goal_link while {unproven_n} north-star leaves remain unproven; re-anchor on GOAL.md."
        )
    if revision_proposals:
        advisories.append(
            f"REVISE_GOAL_PROPOSAL: {len(revision_proposals)} branch(es) accumulated >=2 falsified/out_of_domain leaves; draft an explicit Goal Revision Proposal for the researcher."
        )
    if fragmentation_alert["flagged"]:
        advisories.append(
            f"FRAGMENTATION_ALERT: {len(independent_confirmed)} independent confirmed branches ({', '.join(independent_confirmed[:5])}) are not unified under a common mechanism; pause incremental patches and check if refactoring reveals one stronger unifying discovery."
        )
    if unexplained_boundaries:
        advisories.append(
            f"UNEXPLAINED_BOUNDARY: {', '.join(unexplained_boundaries[:5])} marked out_of_domain/falsified without a recorded structural root cause or alternative-regime method; probe the underlying mechanism instead of shelving as a passive limitation."
        )
    return {
        "ok": True,
        "north_star": north_star[:240],
        "proxy_drift": proxy_drift,
        "recent_runs_checked": len(recent_specs),
        "goal_revision_proposals": revision_proposals,
        "fragmentation_alert": fragmentation_alert,
        "unexplained_boundaries": unexplained_boundaries,
        "next_ceiling_lifts": next_lifts,
        "advisories": advisories,
    }


def _load_rds_script(name: str):
    scripts_dir = str(Path(__file__).resolve().parents[3] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return __import__(name)


def _run_harness_split(target: Path, *, prop_id: str, out_dir: Path, model: str, runner) -> dict:
    import concurrent.futures
    rh = _load_rds_script("rds_harness")
    cwd = target.parent if target.is_file() else target
    snippet = target.read_text(encoding="utf-8-sig", errors="replace")[:14_000] if target.is_file() else ""
    try:
        blk = _load_rds_script("rds_taste").build_taste_block(query=prop_id or target.name, project_root=cwd, compact=True)
        taste = f"Active Scientific Taste Constitution (apply rigorously):\n{blk}\n\n" if blk else ""
    except Exception:
        taste = ""
    if runner is not None:
        eff_h, eff_m = "pi", model
    else:
        sel = rh.select_harness("auto", role="research", write_enabled=False, model=model)
        eff_h, eff_m = sel.get("harness") or "pi", model or sel.get("model") or ""
    focus = f"Proposition ID: {prop_id}\n" if prop_id else "Cold-start GOAL decomposition into tractable leaves.\n"
    base_ctx = f"Target: {target}\n{focus}\nContent:\n{snippet}\n"
    specs = [
        ("mechanism-splitter", f"{taste}Decompose the target into minimal load-bearing sub-propositions (<=1 equation / <=5-min test each). Keep GOAL pure of workflow gates.\n{base_ctx}"),
        ("boundary-auditor", f"{taste}Classify sub-problems by error regime (intrinsic_randomness vs underdetermined_or_nonsmooth vs depth_limited) and identify confounding metrics/shortcuts.\n{base_ctx}"),
        ("rival-decomposer", f"{taste}Propose competing hypotheses and simplest matched baselines so each leaf has a crisp falsifier and four-state calibration criterion.\n{base_ctx}"),
    ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        futs = [(r, ex.submit(rh.spawn, eff_h, p, cwd=cwd, model=eff_m, role=r, timeout=300, runner=runner)) for r, p in specs]
        workers = []
        for r, fut in futs:
            try: workers.append(fut.result())
            except Exception as exc: workers.append({"role": r, "ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}"})
    if any(w.get("ok") for w in workers):
        synth_prompt = (
            f"{taste}Synthesize these 3 decomposition views into JSON with keys "
            '{"parent": "<id or null>", "leaves": [{"id": "...", "statement": "...", "depends_on": [], "status": "open", "error_regime": "depth_limited|identifiability|randomness", "minimal_falsifier": "..."}]}. '
            "Keep leaves minimal, orthogonal, and free of process gates.\n\n"
            + "\n\n".join(f"### {w['role']} (ok={w['ok']})\n{(w.get('text') or '')[:4000]}" for w in workers)
        )
        try: synth = rh.spawn(eff_h, synth_prompt, cwd=cwd, model=eff_m, role="synthesizer", tools="read", timeout=300, runner=runner)
        except Exception as exc: synth = {"role": "synthesizer", "ok": False, "text": "", "error": f"{type(exc).__name__}: {exc}"}
    else:
        synth = {"role": "synthesizer", "ok": False, "text": "", "error": "all specialist split workers failed"}
    proposal = synth.get("json") if isinstance(synth.get("json"), dict) else {"parent": prop_id or None, "leaves": [], "raw_summary": synth.get("text", "")}
    prop_file, md_file = out_dir / "split_proposal.json", out_dir / "split_summary.md"
    prop_file.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_file.write_text(synth.get("text") or "", encoding="utf-8")
    res = {"flow": "split", "harness": eff_h, "ok": any(w.get("ok") for w in workers) and bool(synth.get("ok")), "workers": workers, "synthesis": synth, "proposal": proposal, "files": [str(prop_file), str(md_file)]}
    (out_dir / "split_result.json").write_text(json.dumps(res, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


def split_goal_or_proposition(
    target: Path, *, prop_id: str = "", out_dir: Path, execute_pi: bool = False, model: str = "", runner=None,
) -> dict:
    """Split a GOAL.md (cold start) or stalled proposition in program.json into minimal falsifiable leaves.

    When `execute_pi=True` (or a custom `runner` is supplied), invokes `rds_harness.spawn` across
    3 read-only specialist angles (mechanism, boundary/confounder, rival hypothesis) and writes a
    machine-mergeable `split_proposal.json`.
    """
    target = Path(target)
    if not target.is_file():
        raise FileNotFoundError(f"split target not found: {target}")
    is_program = target.suffix.lower() == ".json"
    if is_program:
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        if prop_id:
            prop = next((p for p in (data.get("propositions") or []) if isinstance(p, dict) and str(p.get("id")) == prop_id), None)
            if prop is None:
                raise ValueError(f"proposition {prop_id!r} not found in {target}")
            target_label = prop_id
            target_stmt = str(prop.get("statement") or prop.get("title") or prop.get("claim") or "")
            target_status = normalize_status(prop.get("status"))
        else:
            target_label, target_stmt, target_status = "NORTH_STAR", extract_north_star_text(data), "open"
    else:
        raw_goal = target.read_text(encoding="utf-8-sig", errors="replace")
        target_label = prop_id or "GOAL"
        target_stmt = next((ln.strip().lstrip("#>-* ") for ln in raw_goal.splitlines() if len(ln.strip().lstrip("#>-* ")) >= 8), target.name)
        target_status = "open"

    out_dir.mkdir(parents=True, exist_ok=True)
    if execute_pi or runner is not None:
        res = _run_harness_split(target, prop_id=prop_id, out_dir=out_dir, model=model, runner=runner)
        return {"ok": bool(res.get("ok")), "mode": "harness", "harness": res.get("harness"), "id": target_label, "out_dir": str(out_dir), "proposal": res.get("proposal"), "files": res.get("files", [])}

    angles = [
        ("01_mechanism.md", "Angle 1: Minimal Load-Bearing Mechanism", "Strip to 1 scalar / 1 equation; isolate the smallest sub-proposition testable in <=5 min."),
        ("02_boundary.md", "Angle 2: Error Regime & Confounder Audit", "Separate intrinsic randomness, underdetermined/non-smooth wall, and compute-depth regime; audit leakage/metrics."),
        ("03_alternative.md", "Angle 3: Rival Hypothesis & Simplest Baseline", "Formulate the strongest competing explanation and matched baseline."),
    ]
    files = []
    for fn, title, prompt in angles:
        p = out_dir / fn
        p.write_text(
            f"# {title} ({target_label})\n\n"
            f"- Target: {target_stmt}\n"
            f"- Status: {target_status}\n"
            f"- Prompt: {prompt}\n",
            encoding="utf-8",
        )
        files.append(str(p))

    prefix = f"{prop_id}." if prop_id else "P"
    proposal = {
        "schema": "rds-split-proposal/v1",
        "source": str(target),
        "parent": prop_id or None,
        "target_statement": target_stmt,
        "leaves": [
            {"id": f"{prefix}1", "parent": prop_id or None, "status": "open", "angle": "mechanism", "statement": f"Isolate load-bearing mechanism for {target_label}", "minimal_falsifier": "<=5-min CPU counterexample or single-variable ablation", "error_regime": "depth_limited"},
            {"id": f"{prefix}2", "parent": prop_id or None, "status": "open", "angle": "boundary", "statement": f"Verify identifiability & metric cleanliness for {target_label}", "minimal_falsifier": "leakage/randomness/identifiability boundary probe", "error_regime": "identifiability_check"},
            {"id": f"{prefix}3", "parent": prop_id or None, "status": "open", "angle": "rival", "statement": f"Crucial contrast against strongest simple baseline for {target_label}", "minimal_falsifier": "matched-budget single-pass or zero-knob control", "error_regime": "depth_limited"},
        ],
    }
    prop_file = out_dir / "split_proposal.json"
    prop_file.write_text(json.dumps(proposal, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    files.append(str(prop_file))
    return {"ok": True, "mode": "packet", "id": target_label, "out_dir": str(out_dir), "files": files, "proposal": proposal}


def decompose_proposition(path: Path, prop_id: str, out_dir: Path, *, execute_pi: bool = False, model: str = "", runner=None) -> dict:
    """Backward-compatible wrapper delegating proposition decomposition to `split_goal_or_proposition`."""
    return split_goal_or_proposition(path, prop_id=prop_id, out_dir=out_dir, execute_pi=execute_pi, model=model, runner=runner)


def freeze_handoff(plan_path: Path, out_path: Path) -> dict:
    """Freeze a JSON plan/handoff with deterministic SHA-256 checksums of referenced files."""
    raw = json.loads(plan_path.read_text(encoding="utf-8-sig"))
    base = plan_path.parent
    checksums: dict[str, str] = {}
    for rel in (raw.get("files") or raw.get("artifacts") or []):
        p = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if p.is_file():
            checksums[str(rel)] = hashlib.sha256(p.read_bytes()).hexdigest()
    frozen = {**raw, "_frozen_sha256": checksums}
    blob = json.dumps(frozen, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    frozen["_bundle_sha256"] = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(frozen, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "out": str(out_path), "files_hashed": len(checksums), "bundle_sha256": frozen["_bundle_sha256"]}


def verify_handoff(frozen_path: Path) -> dict:
    data = json.loads(frozen_path.read_text(encoding="utf-8-sig"))
    base = frozen_path.parent
    errors: list[str] = []
    for rel, expected in (data.get("_frozen_sha256") or {}).items():
        p = Path(rel) if Path(rel).is_absolute() else (base / rel)
        if not p.is_file():
            errors.append(f"missing frozen file: {rel}")
            continue
        actual = hashlib.sha256(p.read_bytes()).hexdigest()
        if actual != expected:
            errors.append(f"sha256 drift in {rel}")
    return {"ok": not errors, "errors": errors}


def check_prior_art(card_path: Path) -> dict:
    """Verify an experiment note or spec records prior-art / literature evidence before burning GPU."""
    if not card_path.is_file():
        return {"ok": False, "errors": [f"file not found: {card_path}"]}
    txt = card_path.read_text(encoding="utf-8-sig", errors="replace")
    hits = _PRIOR_ART_RE.findall(txt)
    ok = len(hits) >= 1 and len(txt.strip()) >= 80
    return {"ok": ok, "hits": len(hits), "errors": [] if ok else [f"No prior-art / citation evidence found in {card_path.name}"]}


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw:
        if _THIS_DIR not in sys.path:
            sys.path.insert(0, _THIS_DIR)
        if raw[0] == "run":
            import run_fsm
            return run_fsm.main(raw[1:])
        if raw[0] in ("evolve", "handoff-check"):
            import belief_evolution
            return belief_evolution.main(raw)
    ap = argparse.ArgumentParser(
        description="Unified program validator, four-state calibrator, run_spec sealer, and GOAL/proposition splitter.",
        epilog=(
            "Additional subcommands:\n"
            "  run            3-state crash-safe experiment runtime FSM (seal|exec|start|finish|status|reap)\n"
            "  evolve         Non-destructive belief evolution edges (replaces|supplements|confirms|challenges)\n"
            "  handoff-check  4-column anti-fossilization handoff verifier"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check"); p_chk.add_argument("program", type=Path); p_chk.add_argument("--root", type=Path, default=None)
    p_rol = sub.add_parser("rollup"); p_rol.add_argument("program", type=Path)

    p_spl = sub.add_parser("split")
    p_spl.add_argument("target", type=Path, help="GOAL.md (cold start) or program.json")
    p_spl.add_argument("--id", default="", help="Optional proposition id inside program.json")
    p_spl.add_argument("--out-dir", type=Path, required=True)
    p_spl.add_argument("--execute-pi", action="store_true", help="Run 3-angle parallel harness split")
    p_spl.add_argument("--model", default="")

    p_dec = sub.add_parser("decompose"); p_dec.add_argument("program", type=Path); p_dec.add_argument("--id", required=True)
    p_dec.add_argument("--out-dir", type=Path, required=True); p_dec.add_argument("--execute-pi", action="store_true"); p_dec.add_argument("--model", default="")

    p_seal = sub.add_parser("seal-run")
    for flg, kw in (
        ("--out-dir", {"type": Path, "required": True}), ("--run-id", {"required": True}), ("--proposition", {"required": True}),
        ("--pass-line", {"required": True}), ("--falsify-line", {"required": True}), ("--command", {"default": ""}),
        ("--repo-root", {"type": Path, "default": None}), ("--proofline-ratio", {"type": float, "default": None}),
        ("--eval-file", {"action": "append", "type": Path, "default": [], "help": "Evaluation script(s) hashed into sealed eval_hash"}),
        ("--goal-link", {"default": "", "help": "GOAL.md criterion/clause this run directly advances"}),
        ("--intent", {"choices": VALID_RUN_INTENTS, "default": "ceiling_lift", "help": "Run intent: ceiling_lift, diagnostic, or defensive_fix"}),
        ("--expected-lift", {"default": "", "help": "What advances GOAL.md if this run passes 100%"}),
        ("--degraded-from", {"default": "", "help": "Intended target/paradigm when run falls back to a legacy boundary"}),
        ("--stage", {"choices": VALID_EVAL_STAGES, "default": "", "help": "Evaluation stage: mechanism_isolation or system_integration"}),
    ):
        p_seal.add_argument(flg, **kw)

    p_align = sub.add_parser("align", help="Check north-star alignment, detect proxy drift, and surface formal Goal Revision Proposals.")
    p_align.add_argument("program", type=Path); p_align.add_argument("--goal", type=Path, default=None)
    p_align.add_argument("--runs-dir", type=Path, default=None); p_align.add_argument("--drift-window", type=int, default=2)
    p_vrun = sub.add_parser("verify-run"); p_vrun.add_argument("target", type=Path)

    p_cal = sub.add_parser("calibrate")
    p_cal.add_argument("--met-pass-line", choices=("true", "false", "unknown"), default="unknown")
    for flg in ("--hit-falsify-line", "--out-of-domain", "--ci-crosses-zero", "--underpowered", "--no-causal-probe", "--no-baseline", "--degraded-fallback", "--unmatched-stabilizers"):
        p_cal.add_argument(flg, action="store_true")
    p_cal.add_argument("--run-spec", type=Path, default=None, help="Optional sealed run_spec.sealed.json (or run dir)")
    p_cal.add_argument("--degraded-from", default="", help="Intended target/paradigm when execution degraded")
    p_cal.add_argument("--stage", choices=VALID_EVAL_STAGES, default="", help="Evaluation stage: mechanism_isolation or system_integration")

    p_frz = sub.add_parser("freeze"); p_frz.add_argument("plan", type=Path); p_frz.add_argument("--out", type=Path, required=True)
    p_ver = sub.add_parser("verify"); p_ver.add_argument("frozen", type=Path)
    p_pa = sub.add_parser("prior-art"); p_pa.add_argument("card", type=Path)

    args = ap.parse_args(raw)
    if args.cmd == "check": res = check_program(args.program, root=args.root)
    elif args.cmd == "rollup": res = {"ok": True, **rollup_propositions(load(args.program))}
    elif args.cmd == "split": res = split_goal_or_proposition(args.target, prop_id=args.id, out_dir=args.out_dir, execute_pi=args.execute_pi, model=args.model)
    elif args.cmd == "decompose": res = decompose_proposition(args.program, args.id, args.out_dir, execute_pi=args.execute_pi, model=args.model)
    elif args.cmd == "seal-run":
        res = seal_run_spec(
            args.out_dir, run_id=args.run_id, proposition=args.proposition, pass_line=args.pass_line,
            falsify_line=args.falsify_line, command=args.command, repo_root=args.repo_root,
            proofline_ratio=args.proofline_ratio, eval_files=args.eval_file or None,
            goal_link=args.goal_link, intent=args.intent, expected_lift=args.expected_lift,
            degraded_from=args.degraded_from, stage=args.stage,
        )
    elif args.cmd == "align": res = align_program(args.program, goal_path=args.goal, runs_dir=args.runs_dir, drift_window=args.drift_window)
    elif args.cmd == "verify-run": res = verify_run_spec(args.target)
    elif args.cmd == "calibrate":
        mp = None if args.met_pass_line == "unknown" else (args.met_pass_line == "true")
        try:
            res = calibrate_result(
                met_pass_line=mp, hit_falsify_line=args.hit_falsify_line, in_target_domain=not args.out_of_domain,
                ci_crosses_zero=args.ci_crosses_zero, underpowered=args.underpowered,
                causal_probe_ran=not args.no_causal_probe, baseline_compared=not args.no_baseline,
                run_spec=args.run_spec, degraded_fallback=args.degraded_fallback,
                degraded_from=args.degraded_from, unmatched_stabilizers=args.unmatched_stabilizers, stage=args.stage,
            )
        except ValueError as exc:
            res = {"ok": False, "errors": [str(exc)]}
    elif args.cmd == "freeze": res = freeze_handoff(args.plan, args.out)
    elif args.cmd == "verify": res = verify_handoff(args.frozen)
    else: res = check_prior_art(args.card)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
