"""Lens 1 — Adaptive Statistics, Evidence Eligibility & Fragility (Fail-Closed at Certification).

Stateless derived lens over `rds.memory.ctx_graph` (pure Python stdlib, zero external deps):
- `scope_overlap(s1, s2)` -> 3-valued overlap (`"yes" | "no" | "unknown"`, never conflating unknown with no).
- `check_evidence_eligibility(graph, assessment_node_id)`: rejects `confirmatory` certification whenever
  any evidence input (or upstream lineage root) carries an overlapping `used[role=selection]` edge
  (`DATA_SELECTION_CONTAMINATION`), separates `exploratory` vs `confirmatory`, and flags `CORRELATED_ONLY`.
- `betting_e_process`: bounded-betting non-negative supermartingale `E_t = prod(1 + lam_i * (X_i - mu0))`,
  anytime-valid confidence sequence inversion, and persistent alpha spending `alpha / (j * (j + 1))`.
- `effective_sample_size`: hierarchical `n_eff = B * m / (1 + (m - 1) * rho)`.
- `combine_stat_sys_interval`: conservative `[point - stat - sys, point + stat + sys]` (no quadrature).
- `leave_one_out_fragility`: single-unit deletion stability decoupled from statistical rejection.
"""

from __future__ import annotations

import math
import sys
from typing import Any, Callable, Literal, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_sig as _sig  # noqa: E402

Overlap = _sig.Overlap
scope_overlap = _sig.scope_overlap
_VERIFIED_STATUSES = frozenset({"verified", "proven", "confirmed"})
_EVIDENCE_ROLES = frozenset({"evidence", "confirmation", "data", "input"})
_Z95 = 1.959963984540054


def _is_strict_num(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def alpha_spending(alpha: float, test_index: int) -> float:
    """Persistent conservative FWER spending `alpha_j = alpha / (j * (j + 1))` (`sum == alpha`)."""
    if not _is_strict_num(alpha) or not (0.0 < float(alpha) < 1.0):
        raise ValueError(f"INVALID_ALPHA:{alpha!r}")
    if not _is_strict_int(test_index) or test_index < 1:
        raise ValueError(f"INVALID_TEST_INDEX:{test_index!r}")
    return float(alpha) / float(test_index * (test_index + 1))


_NEG_OUTCOMES = frozenset({
    "fail", "failed", "refute", "refuted", "reject", "rejected",
    "contradict", "contradicted", "error", "false", "invalid", "negative",
})
_REPLICATION_KINDS = frozenset({"assessment", "local_replication", "replication", "run", "run_artifact", "observation"})


def _is_external_claim(node: _cg.Node) -> bool:
    if "external_link" in node.tags:
        return True
    if not isinstance(node.payload, dict):
        return False
    return (
        node.payload.get("untrusted_data") is True
        or str(node.payload.get("external_status") or "").strip().upper() == "EXTERNAL_CLAIM"
    )


def _has_local_replication(graph: _cg.ContextGraph, ext_id: str, *, snapshot: str | dict[str, Any] | None = None) -> bool:
    for kind in ("derived_from", "used"):
        for edge in graph.find_edges(dst=ext_id, kind=kind, role="local_replication", snapshot=snapshot):
            rep = graph.get_node(edge.src, snapshot=snapshot)
            if rep is None or _is_external_claim(rep):
                continue
            rp = rep.payload if isinstance(rep.payload, dict) else {}
            if rp.get("untrusted_data") is True:
                continue
            raw_out = rp.get("outcome") if rp.get("outcome") is not None else rep.attrs.get("outcome")
            raw_st = rp.get("status") if rp.get("status") is not None else rep.attrs.get("status")
            outcome = str("" if raw_out is None else raw_out).strip().lower()
            status = str("" if raw_st is None else raw_st).strip().lower()
            if outcome in _NEG_OUTCOMES or status in _NEG_OUTCOMES:
                continue
            r_kind = str(rp.get("kind") or rep.attrs.get("kind") or "").strip().lower()
            if r_kind not in _REPLICATION_KINDS:
                continue
            target_ref = str(rp.get("replicates_node_id") or rp.get("target_id") or rp.get("external_node_id") or "").strip()
            if target_ref and target_ref != ext_id:
                continue
            if status in _VERIFIED_STATUSES:
                return True
    return False


def _node_root_key(graph: _cg.ContextGraph, nid: str, *, snapshot: str | dict[str, Any] | None = None) -> str:
    node = graph.get_node(nid, snapshot=snapshot)
    if node is None:
        return nid
    if isinstance(node.payload, dict) and str(node.payload.get("uri") or "").strip():
        return str(node.payload["uri"]).strip().casefold()
    return node.logical_id or node.id


def _external_root_keys(graph: _cg.ContextGraph, node_id: str, *, snapshot: str | dict[str, Any] | None = None) -> list[str]:
    """Return true parentless `derived_from` roots (or min root key per terminal SCC on cycles)."""
    adj: dict[str, list[str]] = {}
    radj: dict[str, list[str]] = {}
    stack = [node_id]
    while stack:
        cur = stack.pop()
        if cur in adj:
            continue
        parents = list(dict.fromkeys(e.dst for e in graph.find_edges(src=cur, kind="derived_from", snapshot=snapshot)))
        adj[cur] = parents
        radj.setdefault(cur, [])
        for p in parents:
            radj.setdefault(p, []).append(cur)
            if p not in adj:
                stack.append(p)
    # Iterative Kosaraju SCC condensation (recursion-safe on deep chains).
    seen: set[str] = set()
    order: list[str] = []
    for start in adj:
        if start in seen:
            continue
        work: list[tuple[str, bool]] = [(start, False)]
        while work:
            u, done = work.pop()
            if done:
                order.append(u)
                continue
            if u in seen:
                continue
            seen.add(u)
            work.append((u, True))
            work.extend((v, False) for v in adj[u] if v not in seen)
    comp_seen: set[str] = set()
    roots: set[str] = set()
    for start in reversed(order):
        if start in comp_seen:
            continue
        comp: list[str] = []
        dfs = [start]
        while dfs:
            u = dfs.pop()
            if u in comp_seen:
                continue
            comp_seen.add(u)
            comp.append(u)
            dfs.extend(v for v in radj.get(u, ()) if v not in comp_seen)
        comp_set = set(comp)
        if all(p in comp_set for u in comp for p in adj.get(u, ())):
            roots.add(min(_node_root_key(graph, u, snapshot=snapshot) for u in comp))
    return sorted(roots)


def check_evidence_eligibility(
    graph: _cg.ContextGraph,
    assessment_node_id: str,
    *,
    snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Fail-closed check verifying selection cleanliness, external zero-trust, mode, causal basis, and assumption review."""
    node = graph.get_node(assessment_node_id, snapshot=snapshot)
    if node is None:
        return {
            "eligible": False, "confirmatory_eligible": False, "selection_clean": False,
            "external_unreplicated": False, "unreplicated_external_ids": [], "independent_source_roots": [],
            "mode": "unknown", "causal_status": "UNKNOWN", "contaminated_inputs": [],
            "evidence_ids": [], "target_ids": [], "assumption_ids": [],
            "unverified_assumptions": [], "reasons": [f"ASSESSMENT_NOT_FOUND:{assessment_node_id}"],
        }
    payload = node.payload if isinstance(node.payload, dict) else {}
    mode = str(payload.get("mode") or "exploratory").strip().lower()
    asm_scope = payload.get("scope") or {}
    used_edges = graph.find_edges(src=node.id, kind="used", snapshot=snapshot)
    evidence_ids = sorted({e.dst for e in used_edges if e.role in _EVIDENCE_ROLES})
    target_ids = sorted({e.dst for e in used_edges if e.role == "target"})
    assumption_ids = sorted({e.dst for e in used_edges if e.role == "assumption"})
    reasons: list[str] = []
    contaminated: list[dict[str, Any]] = []
    unrep_ext: list[str] = []
    source_roots: set[str] = set()

    if mode != "confirmatory":
        reasons.append(f"EXPLORATORY_MODE:{mode}")
    if not evidence_ids:
        reasons.append("NO_EVIDENCE_EDGES")

    missing_evidence: list[str] = []
    for ev_id in evidence_ids:
        if graph.get_node(ev_id, snapshot=snapshot) is None:
            missing_evidence.append(ev_id)
            reasons.append(f"EVIDENCE_NODE_MISSING:{ev_id}")
            continue
        source_roots.update(_external_root_keys(graph, ev_id, snapshot=snapshot))
        lineage = graph.lineage_ancestors(ev_id, snapshot=snapshot, include_siblings=True)
        for data_id in lineage:
            dnode = graph.get_node(data_id, snapshot=snapshot)
            if dnode is not None and _is_external_claim(dnode) and not _has_local_replication(graph, data_id, snapshot=snapshot):
                if data_id not in unrep_ext:
                    unrep_ext.append(data_id)
                    reasons.append(f"UNREPLICATED_EXTERNAL_CLAIM:{data_id}")
            sel_edges = graph.find_edges(dst=data_id, kind="used", role="selection", snapshot=snapshot)
            for se in sel_edges:
                ov = scope_overlap(se.scope or asm_scope, asm_scope)
                if ov != "no":
                    contaminated.append({
                        "evidence_id": ev_id,
                        "data_id": data_id,
                        "selection_activity": se.src,
                        "edge_id": se.id,
                        "scope_overlap": ov,
                    })
                    reasons.append(f"DATA_SELECTION_CONTAMINATION:{data_id}:via={se.src}")

    external_unreplicated = bool(unrep_ext)
    selection_clean = not contaminated
    asm_reviewed = payload.get("assumptions_reviewed")
    if not assumption_ids and asm_reviewed is not True:
        reasons.append("ASSUMPTIONS_UNREVIEWED")

    unverified_assumptions: list[str] = []
    for aid in assumption_ids:
        anode = graph.get_node(aid, snapshot=snapshot)
        if anode is None:
            unverified_assumptions.append(aid)
            continue
        ap = anode.payload if isinstance(anode.payload, dict) else {}
        st = str(ap.get("status") or anode.attrs.get("status") or "").strip().lower()
        if st not in _VERIFIED_STATUSES:
            unverified_assumptions.append(aid)
    if unverified_assumptions:
        reasons.append(f"UNVERIFIED_ASSUMPTIONS:{len(unverified_assumptions)}")

    causal_claim = bool(payload.get("causal_claim"))
    has_id_assumptions = bool(payload.get("identification_assumptions") or payload.get("intervention_design"))
    if causal_claim and not has_id_assumptions:
        causal_status = "CORRELATED_ONLY"
        reasons.append("CAUSAL_UNIDENTIFIED:CORRELATED_ONLY")
    elif has_id_assumptions:
        causal_status = "IDENTIFIED_UNDER_ASSUMPTIONS"
    else:
        causal_status = "CORRELATED_ONLY"

    conf_ok = (mode == "confirmatory") and bool(evidence_ids) and not missing_evidence and selection_clean and not external_unreplicated
    if causal_claim and causal_status != "IDENTIFIED_UNDER_ASSUMPTIONS":
        conf_ok = False
    eligible = conf_ok and not unverified_assumptions and (bool(assumption_ids) or asm_reviewed is True)
    return {
        "eligible": eligible,
        "confirmatory_eligible": conf_ok,
        "selection_clean": selection_clean,
        "external_unreplicated": external_unreplicated,
        "unreplicated_external_ids": unrep_ext,
        "independent_source_roots": sorted(source_roots),
        "mode": mode,
        "causal_status": causal_status,
        "missing_evidence": missing_evidence,
        "contaminated_inputs": contaminated,
        "evidence_ids": evidence_ids,
        "target_ids": target_ids,
        "assumption_ids": assumption_ids,
        "unverified_assumptions": unverified_assumptions,
        "reasons": reasons,
    }


def _bet_log_e(obs: Sequence[float], mu: float, lams: Sequence[float], *, clamp_support: bool = False) -> float:
    log_e = 0.0
    max_lam = (1.0 / mu) if clamp_support else math.inf
    for x, lam in zip(obs, lams):
        eff_lam = min(lam, max_lam) if clamp_support else lam
        if eff_lam == 0.0:
            continue
        u = eff_lam * (x - mu)
        if u < -1.0 - 1e-12:
            raise ValueError(f"BET_MULTIPLIER_NEGATIVE:mu={mu},lam={eff_lam},x={x}")
        if u <= -1.0:
            return -math.inf
        log_e += math.log1p(u)
    return log_e


def _cs_bounds(obs: Sequence[float], lams: Sequence[float], threshold: float) -> tuple[float, float]:
    """Invert worst-case-valid bounded-betting test on `[0, 1]` via exact clamped `lam_i <= 1 / mu`."""
    if not obs:
        return (0.0, 1.0)
    log_thr = math.log(threshold)
    lo_mu, hi_mu = 1e-6, 1.0 - 1e-6
    if _bet_log_e(obs, lo_mu, lams, clamp_support=True) < log_thr:
        return (0.0, 1.0)
    if _bet_log_e(obs, hi_mu, lams, clamp_support=True) >= log_thr:
        return (1.0, 1.0)
    a, b = lo_mu, hi_mu
    for _ in range(52):
        mid = 0.5 * (a + b)
        if _bet_log_e(obs, mid, lams, clamp_support=True) >= log_thr:
            a = mid
        else:
            b = mid
    return (round(b, 6), 1.0)


def betting_e_process(
    observations: Sequence[float],
    mu0: float,
    lam_seq: float | Sequence[float],
    *,
    alpha: float = 0.025,
    test_index: int | None = None,
    compute_cs: bool = True,
) -> dict[str, Any]:
    """Bounded-betting e-process `E_t = prod(1 + lam_i * (X_i - mu0))` with Ville anytime-valid control."""
    if not observations:
        raise ValueError("EMPTY_OBSERVATIONS")
    if not _is_strict_num(mu0) or not (0.0 < float(mu0) < 1.0):
        raise ValueError(f"MU0_OUT_OF_DOMAIN:{mu0!r} (expected 0 < mu0 < 1)")
    fmu0 = float(mu0)
    obs: list[float] = []
    for i, x in enumerate(observations):
        if not _is_strict_num(x) or not (0.0 <= float(x) <= 1.0):
            raise ValueError(f"OBS_OUT_OF_DOMAIN:idx={i},val={x!r} (expected 0 <= x <= 1)")
        obs.append(float(x))
    if isinstance(lam_seq, (int, float)) and not isinstance(lam_seq, bool):
        lams = [float(lam_seq)] * len(obs)
    elif isinstance(lam_seq, Sequence) and not isinstance(lam_seq, (str, bytes)):
        if len(lam_seq) != len(obs):
            raise ValueError(f"LAM_LEN_MISMATCH:{len(lam_seq)}!={len(obs)}")
        lams = []
        for i, lv in enumerate(lam_seq):
            if not _is_strict_num(lv):
                raise ValueError(f"INVALID_LAMBDA:idx={i},val={lv!r}")
            lams.append(float(lv))
    else:
        raise ValueError(f"INVALID_LAM_SEQ:{lam_seq!r}")

    max_lam = 1.0 / fmu0
    for i, lam in enumerate(lams):
        if not (0.0 <= lam <= max_lam):
            raise ValueError(f"INVALID_PREDICTABLE_BET:idx={i},lam={lam},max={max_lam}")

    eff_alpha = alpha_spending(alpha, test_index) if test_index is not None else float(alpha)
    if not (0.0 < eff_alpha < 1.0):
        raise ValueError(f"INVALID_ALPHA:{eff_alpha!r}")
    threshold = 1.0 / eff_alpha
    log_e = 0.0
    e_vals: list[float] = []
    for x, lam in zip(obs, lams):
        if log_e == -math.inf:
            e_vals.append(0.0)
            continue
        u = lam * (x - fmu0)
        if u <= -1.0:
            log_e = -math.inf
            e_vals.append(0.0)
        else:
            log_e += math.log1p(u)
            e_vals.append(math.exp(min(log_e, 700.0)))
    final_e = e_vals[-1]
    max_e = max(e_vals)
    p_any = min(1.0, 1.0 / max_e) if max_e > 0.0 else 1.0
    cs = _cs_bounds(obs, lams, threshold) if compute_cs else None
    return {
        "n": len(obs),
        "mu0": fmu0,
        "alpha": float(alpha),
        "effective_alpha": eff_alpha,
        "test_index": test_index,
        "threshold": threshold,
        "e_values": e_vals,
        "final_e": final_e,
        "max_e": max_e,
        "anytime_p": p_any,
        "rejected": final_e >= threshold,
        "ever_rejected": max_e >= threshold,
        "lower_cs": cs[0] if cs is not None else None,
        "upper_cs": cs[1] if cs is not None else None,
        "basis": "STATISTICAL",
        "method": "bounded_betting_e_process",
    }


def effective_sample_size(blocks: int, per_block: int, rho: float | None) -> dict[str, Any]:
    """Hierarchical balanced model `n_eff = B * m / (1 + (m - 1) * rho)` (`None` stays `UNKNOWN_CORRELATION`)."""
    if not _is_strict_int(blocks) or blocks < 1:
        raise ValueError(f"INVALID_BLOCKS:{blocks!r}")
    if not _is_strict_int(per_block) or per_block < 1:
        raise ValueError(f"INVALID_PER_BLOCK:{per_block!r}")
    total = blocks * per_block
    if rho is None:
        return {"n_eff": None, "status": "UNKNOWN_CORRELATION", "independent_units": blocks, "per_block": per_block, "total_measurements": total, "rho": None}
    if not _is_strict_num(rho) or not (0.0 <= float(rho) <= 1.0):
        raise ValueError(f"INVALID_RHO:{rho!r} (expected 0 <= rho <= 1)")
    frho = float(rho)
    n_eff = total / (1.0 + (per_block - 1) * frho)
    return {"n_eff": n_eff, "status": "DERIVED_RANDOM_INTERCEPT", "independent_units": blocks, "per_block": per_block, "total_measurements": total, "rho": frho}


def combine_stat_sys_interval(point: float, stat_halfwidth: float, sys_bound: float) -> dict[str, Any]:
    """Linear worst-case combination `[L - B, U + B]` preserving shared systematic bias without quadrature."""
    if not (_is_strict_num(point) and _is_strict_num(stat_halfwidth) and _is_strict_num(sys_bound)):
        raise ValueError("NON_FINITE_INTERVAL_INPUT")
    pt, st, sy = float(point), float(stat_halfwidth), float(sys_bound)
    if st < 0.0 or sy < 0.0:
        raise ValueError("NEGATIVE_UNCERTAINTY_BOUND")
    return {
        "point": pt,
        "stat_interval": [pt - st, pt + st],
        "sys_bound": sy,
        "combined_interval": [pt - st - sy, pt + st + sy],
        "method": "linear_worst_case_no_quadrature",
    }


def leave_one_out_fragility(
    observations: Sequence[Any],
    eval_fn: Callable[[Sequence[Any]], float],
    threshold: float,
) -> dict[str, Any]:
    """Single-unit deletion fragility diagnostic decoupled from statistical rejection."""
    obs = list(observations)
    if not _is_strict_num(threshold):
        raise ValueError(f"INVALID_THRESHOLD:{threshold!r}")
    thr = float(threshold)
    n = len(obs)
    if n == 0:
        return {
            "n": 0, "full_score": None, "threshold": thr, "full_pass": False, "loo_scores": [],
            "min_loo_score": None, "max_loo_score": None, "leverage": [], "flip_indices": [],
            "fragile": True, "premise_eligible": False,
        }
    full_score = float(eval_fn(obs))
    full_pass = full_score >= thr
    if n == 1:
        return {
            "n": 1, "full_score": full_score, "threshold": thr, "full_pass": full_pass, "loo_scores": [],
            "min_loo_score": None, "max_loo_score": None, "leverage": [full_score], "flip_indices": [0],
            "fragile": True, "premise_eligible": False,
        }
    loo_scores: list[float] = []
    leverage: list[float] = []
    flips: list[int] = []
    for i in range(n):
        sub = obs[:i] + obs[i + 1 :]
        sc = float(eval_fn(sub))
        loo_scores.append(sc)
        leverage.append(full_score - sc)
        if (sc >= thr) != full_pass:
            flips.append(i)
    fragile = bool(flips)
    return {
        "n": n,
        "full_score": full_score,
        "threshold": thr,
        "full_pass": full_pass,
        "loo_scores": loo_scores,
        "min_loo_score": min(loo_scores),
        "max_loo_score": max(loo_scores),
        "leverage": leverage,
        "flip_indices": flips,
        "fragile": fragile,
        "premise_eligible": bool(full_pass and not fragile),
    }


def evaluate_statistical_lens(
    graph: _cg.ContextGraph,
    assessment_node_id: str,
    *,
    snapshot: str | dict[str, Any] | None = None,
    alpha: float | None = None,
    test_index: int | None = None,
) -> dict[str, Any]:
    """Stateless Lens 1 evaluator returning eligibility, e-process, LOO fragility, n_eff, and premise_eligible."""
    elig = check_evidence_eligibility(graph, assessment_node_id, snapshot=snapshot)
    node = graph.get_node(assessment_node_id, snapshot=snapshot)
    payload = node.payload if (node is not None and isinstance(node.payload, dict)) else {}
    reasons = list(elig["reasons"])

    stat_res: dict[str, Any] | None = None
    loo_res: dict[str, Any] | None = None
    obs = payload.get("observations")
    mu0 = payload.get("mu0")
    lam = payload.get("lam", payload.get("lambda", 1.0))
    eff_alpha = alpha if alpha is not None else payload.get("alpha", 0.025)
    persisted_idx = payload.get("test_index")
    eff_idx = test_index if test_index is not None else persisted_idx
    alpha_budget_ok = True
    family = str(payload.get("test_family") or "").strip()
    if elig["mode"] == "confirmatory" and family:
        if "test_index" not in payload or persisted_idx is None:
            alpha_budget_ok = False
            eff_idx = None
            reasons.append(f"ALPHA_BUDGET_UNPERSISTED_INDEX:{family}")
            reasons.append(f"ALPHA_BUDGET_UNTRACKED:{family}")
        elif not _is_strict_int(persisted_idx) or persisted_idx < 1:
            alpha_budget_ok = False
            eff_idx = None
            reasons.append(f"ALPHA_BUDGET_UNTRACKED:{family}")
        elif test_index is not None and (type(test_index) is not int or test_index < 1 or test_index != persisted_idx):
            alpha_budget_ok = False
            eff_idx = persisted_idx
            reasons.append(f"TEST_INDEX_OVERRIDE_MISMATCH:{family}:persisted={persisted_idx}:runtime={test_index!r}")
        else:
            eff_idx = persisted_idx
            for other in graph.list_nodes(snapshot=snapshot):
                if other.id == assessment_node_id or not isinstance(other.payload, dict):
                    continue
                op = other.payload
                if str(op.get("mode") or "").strip().lower() == "confirmatory" and str(op.get("test_family") or "").strip() == family:
                    o_idx = op.get("test_index")
                    if _is_strict_int(o_idx) and o_idx == persisted_idx:
                        alpha_budget_ok = False
                        reasons.append(f"DUPLICATE_TEST_INDEX:{family}:{persisted_idx}:other={other.id}")
                        break

    n_eff_res: dict[str, Any] | None = None
    uh = payload.get("unit_hierarchy")
    corr_ok = True
    skip_iid = False
    obs_len = len(obs) if isinstance(obs, list) else 0
    if isinstance(uh, dict) and uh:
        raw_blocks, raw_per, raw_rho = uh.get("blocks"), uh.get("per_block"), uh.get("rho")
        has_blocks = type(raw_blocks) is int and raw_blocks >= 1
        has_per = type(raw_per) is int and raw_per >= 1
        if has_blocks and has_per:
            n_eff_res = effective_sample_size(raw_blocks, raw_per, raw_rho)
        if raw_rho is not None and (not _is_strict_num(raw_rho) or not (0.0 <= float(raw_rho) <= 1.0)):
            raise ValueError(f"INVALID_RHO:{raw_rho!r} (expected 0 <= rho <= 1)")
        rho_val = float(raw_rho) if raw_rho is not None else None
        if rho_val is not None and rho_val > 0.0:
            if not has_blocks or obs_len > raw_blocks or ((not has_per or raw_per > 1) and raw_blocks < 2):
                corr_ok = False
                skip_iid = True
                reasons.append("CORRELATED_REPEATS_REQUIRE_BLOCK_AGGREGATION")
        elif rho_val is None:
            if not has_blocks or (has_per and raw_per > 1) or obs_len > raw_blocks:
                corr_ok = False
                skip_iid = True
                reasons.append("UNKNOWN_CORRELATION_MODEL")

    if not skip_iid and isinstance(obs, list) and obs and mu0 is not None:
        lam_list = ([float(lam)] * len(obs)) if (isinstance(lam, (int, float)) and not isinstance(lam, bool)) else list(lam)
        stat_res = betting_e_process(obs, mu0, lam_list, alpha=eff_alpha, test_index=eff_idx)
        thr = float(stat_res["threshold"])

        def _eval_idx(idx_sub: Sequence[int]) -> float:
            o_sub = [obs[j] for j in idx_sub]
            l_sub = [lam_list[j] for j in idx_sub]
            return float(betting_e_process(o_sub, mu0, l_sub, alpha=eff_alpha, test_index=eff_idx, compute_cs=False)["final_e"])

        loo_res = leave_one_out_fragility(list(range(len(obs))), _eval_idx, thr)
        if not stat_res["rejected"]:
            reasons.append(f"E_PROCESS_NOT_REJECTED:{stat_res['final_e']:.4f}<{thr:.4f}")
        if loo_res["fragile"]:
            min_s = loo_res["min_loo_score"]
            min_lbl = "None" if min_s is None else f"{min_s:.4f}"
            reasons.append(f"SINGLE_UNIT_FRAGILITY:min_loo={min_lbl}<{thr:.4f}")

    interval_res: dict[str, Any] | None = None
    if all(k in payload for k in ("point", "stat_halfwidth", "sys_bound")):
        interval_res = combine_stat_sys_interval(payload["point"], payload["stat_halfwidth"], payload["sys_bound"])

    stat_ok = bool(stat_res is not None and stat_res["rejected"])
    loo_ok = bool(loo_res is not None and loo_res["full_pass"] and not loo_res["fragile"])
    premise_ok = bool(elig["eligible"] and alpha_budget_ok and corr_ok and stat_ok and loo_ok)
    return {
        "assessment_id": assessment_node_id,
        "premise_eligible": premise_ok,
        "selection_clean": elig["selection_clean"],
        "external_unreplicated": elig["external_unreplicated"],
        "unreplicated_external_ids": elig["unreplicated_external_ids"],
        "independent_source_roots": elig["independent_source_roots"],
        "confirmatory_eligible": elig["confirmatory_eligible"],
        "mode": elig["mode"],
        "causal_status": elig["causal_status"],
        "e_value": stat_res["final_e"] if stat_res is not None else None,
        "threshold": stat_res["threshold"] if stat_res is not None else None,
        "lower_cs": stat_res["lower_cs"] if stat_res is not None else None,
        "upper_cs": stat_res["upper_cs"] if stat_res is not None else None,
        "statistical_rejection": stat_ok if stat_res is not None else None,
        "loo_min_e": loo_res["min_loo_score"] if loo_res is not None else None,
        "fragile": loo_res["fragile"] if loo_res is not None else None,
        "n_eff": n_eff_res,
        "combined_interval": interval_res,
        "unverified_assumptions": elig["unverified_assumptions"],
        "contaminated_inputs": elig["contaminated_inputs"],
        "reasons": reasons,
    }


def _extract_stat_unit(rec: dict[str, Any], idx: int) -> dict[str, Any]:
    if not isinstance(rec, dict):
        raise ValueError(f"STAT_RECORD_NOT_DICT:idx={idx}")
    raw_est = rec.get("est") if rec.get("est") is not None else rec.get("mean")
    ci = rec.get("ci")
    lo, hi = rec.get("lo"), rec.get("hi")
    if isinstance(ci, (list, tuple)) and len(ci) == 2:
        lo, hi = ci[0], ci[1]
    if lo is not None or hi is not None:
        if not (_is_strict_num(lo) and _is_strict_num(hi)) or float(lo) > float(hi):
            raise ValueError(f"INVALID_INTERVAL:idx={idx}")
        flo, fhi = float(lo), float(hi)
        if raw_est is None:
            raw_est = 0.5 * (flo + fhi)
    else:
        flo = fhi = None
    if not _is_strict_num(raw_est):
        raise ValueError(f"INVALID_ESTIMATE:idx={idx}")
    est = float(raw_est)
    raw_n = rec.get("n")
    raw_neff = rec.get("n_eff")
    if raw_n is not None and (not _is_strict_num(raw_n) or float(raw_n) <= 0.0):
        raise ValueError(f"INVALID_N:idx={idx}")
    if raw_neff is not None and (not _is_strict_num(raw_neff) or float(raw_neff) <= 0.0):
        raise ValueError(f"INVALID_N_EFF:idx={idx}")
    n_val = float(raw_n) if raw_n is not None else (float(raw_neff) if raw_neff is not None else 1.0)
    neff_val = float(raw_neff) if raw_neff is not None else n_val
    raw_se, raw_sd, raw_var = rec.get("se"), rec.get("sd"), rec.get("var")
    if raw_se is not None:
        if not _is_strict_num(raw_se) or float(raw_se) <= 0.0:
            raise ValueError(f"INVALID_SE:idx={idx}")
        se = float(raw_se)
    elif raw_var is not None:
        if not _is_strict_num(raw_var) or float(raw_var) <= 0.0:
            raise ValueError(f"INVALID_VAR:idx={idx}")
        se = math.sqrt(float(raw_var))
    elif raw_sd is not None:
        if not _is_strict_num(raw_sd) or float(raw_sd) <= 0.0:
            raise ValueError(f"INVALID_SD:idx={idx}")
        se = float(raw_sd) / math.sqrt(neff_val)
    elif flo is not None and fhi is not None:
        se = (fhi - flo) / (2.0 * _Z95)
    else:
        raise ValueError(f"MISSING_SE:idx={idx}")
    if not _is_strict_num(se) or se <= 0.0:
        raise ValueError(f"INVALID_NON_POSITIVE_SE:idx={idx}")
    raw_sys = rec.get("sys_bound", 0.0)
    if not _is_strict_num(raw_sys) or float(raw_sys) < 0.0:
        raise ValueError(f"INVALID_SYS_BOUND:idx={idx}")
    raw_le = rec.get("log_e") if rec.get("log_e") is not None else rec.get("log_bf")
    if raw_le is not None and not _is_strict_num(raw_le):
        raise ValueError(f"INVALID_LOG_E:idx={idx}")
    return {
        "est": est, "se": se, "n": n_val, "n_eff": neff_val, "sys_bound": float(raw_sys),
        "log_e": float(raw_le) if raw_le is not None else None,
        "lo": flo if flo is not None else (est - _Z95 * se),
        "hi": fhi if fhi is not None else (est + _Z95 * se),
    }


def _round_stat(val: float) -> float:
    return round(val, 8) if (val == 0.0 or abs(val) >= 1e-6) else val


def merge_sufficient_stats(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Pool unbounded continuous evidence via min-SE-scaled IVW, Cochran I^2, and linear sys_bound."""
    if not records:
        raise ValueError("EMPTY_SUFFICIENT_STATS")
    units = [_extract_stat_unit(r, i) for i, r in enumerate(records)]
    min_se = min(u["se"] for u in units)
    rel_w = [(min_se / u["se"]) ** 2 for u in units]
    rw_sum = sum(rel_w)
    if not math.isfinite(rw_sum) or rw_sum <= 0.0:
        raise ValueError("NON_FINITE_STAT_OVERFLOW")
    pooled_est = sum(w * u["est"] for w, u in zip(rel_w, units)) / rw_sum
    pooled_se = min_se / math.sqrt(rw_sum)
    q_stat = 0.0
    for u in units:
        z = (u["est"] - pooled_est) / u["se"]
        if not math.isfinite(z) or not math.isfinite(z * z):
            raise ValueError("NON_FINITE_STAT_OVERFLOW")
        q_stat += z * z
    max_sys = max(u["sys_bound"] for u in units)
    stat_hw = _Z95 * pooled_se
    bounds = (pooled_est, pooled_se, q_stat, stat_hw, pooled_est - stat_hw - max_sys, pooled_est + stat_hw + max_sys)
    if not all(math.isfinite(x) for x in bounds):
        raise ValueError("NON_FINITE_STAT_OVERFLOW")
    df = len(units) - 1
    i2 = max(0.0, (q_stat - df) / q_stat) if (df > 0 and q_stat > 0.0) else 0.0
    disjoint = max(u["lo"] for u in units) > min(u["hi"] for u in units) if len(units) > 1 else False
    log_es = [u["log_e"] for u in units if u["log_e"] is not None]
    total_log_e = sum(log_es) if log_es else None
    if total_log_e is not None and not math.isfinite(total_log_e):
        raise ValueError("NON_FINITE_STAT_OVERFLOW")
    return {
        "k": len(units),
        "pooled_est": _round_stat(pooled_est),
        "pooled_se": _round_stat(pooled_se),
        "stat_interval": [_round_stat(pooled_est - stat_hw), _round_stat(pooled_est + stat_hw)],
        "sys_bound": max_sys,
        "combined_interval": [_round_stat(pooled_est - stat_hw - max_sys), _round_stat(pooled_est + stat_hw + max_sys)],
        "total_n": round(sum(u["n"] for u in units), 6),
        "total_n_eff": round(sum(u["n_eff"] for u in units), 6),
        "total_log_e": _round_stat(total_log_e) if total_log_e is not None else None,
        "cochran_q": _round_stat(q_stat),
        "i2": round(i2, 6),
        "heterogeneous": bool(i2 >= 0.50 or disjoint),
        "basis": "STATISTICAL_CONTINUOUS",
    }


def check_phase_boundary(
    support_records: Sequence[dict[str, Any]], refute_records: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    """Classify opposing evidence into `SCOPED_BOUNDARY`, `CONFLICTED`, or `AMBIGUOUS_SCOPE` via 3-valued overlap."""
    if not support_records or not refute_records:
        return {
            "verdict": "NO_OPPOSITION", "partition_keys": [],
            "support_count": len(support_records), "refute_count": len(refute_records),
            "overlap_counts": {"yes": 0, "no": 0, "unknown": 0},
        }
    counts = {"yes": 0, "no": 0, "unknown": 0}
    part_keys: set[str] = set()
    for sr in support_records:
        s_sc = sr.get("scope") if isinstance(sr, dict) else sr
        for rr in refute_records:
            r_sc = rr.get("scope") if isinstance(rr, dict) else rr
            ov = scope_overlap(s_sc, r_sc)
            counts[ov] += 1
            if ov == "no" and isinstance(s_sc, dict) and isinstance(r_sc, dict):
                for k in set(s_sc) & set(r_sc):
                    if scope_overlap({k: s_sc[k]}, {k: r_sc[k]}) == "no":
                        part_keys.add(str(k))
    if counts["yes"] > 0:
        verdict = "CONFLICTED"
    elif counts["unknown"] > 0:
        verdict = "AMBIGUOUS_SCOPE"
    else:
        verdict = "SCOPED_BOUNDARY"
    return {
        "verdict": verdict, "partition_keys": sorted(part_keys),
        "support_count": len(support_records), "refute_count": len(refute_records),
        "overlap_counts": counts,
    }
