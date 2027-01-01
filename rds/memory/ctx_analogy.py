"""Cross-domain structural analogy retrieval and math-tool catalog ingestion over `ctx_graph`.

Pure Python stdlib derived lens (`rds.memory -> {rds.memory, rds.kernel}` DAG only):
- `resolve_graph_dirs(...)`: canonical cross-project & local graph root discovery (`#369`/`#370`).
- `extract_structural_signature(text, payload=None)`: per-field, clause-scoped EN/ZH obstruction families.
- `find_cross_domain_analogies(graph, query, ...)`: O(1)-cached (file-only, snapshot-validated) retrieval with
  BFS `exclude_project` set propagation, strict Duhem-Quine assumption diffs, and transitive untrusted redaction.
- `ingest_math_tool_catalog(graph, catalog_json_path)`: idempotent batched 0-LLM importer rejecting non-finite
  JSON / excessive nesting and preserving entry trust metadata with lossless UTF-8 blob round-trips.
"""

from __future__ import annotations

import collections, contextlib, hashlib, json, math, os, re, sys, time
from pathlib import Path
from typing import Any, Sequence

sys.dont_write_bytecode = True

from rds.memory import ctx_graph as _cg  # noqa: E402
from rds.memory import ctx_lenses as _cl  # noqa: E402

_CLAUSE_SPLIT_RE = re.compile(
    r"(?:[,;.\n，；。]|\b(?:but|however|yet|although|though|whereas|instead)\b|但是|然而|而是|不过|但|却)",
    re.IGNORECASE,
)
_EN_WORD_RE = re.compile(r"[a-z0-9_'-]+")
_NEG_WORDS_EN = frozenset({"not", "non", "no", "never", "without"})
_NEG_ZH_RE = re.compile(r"(?:并非|不是|没有|非|无|不)[^\n]{0,4}$")
_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{2,}|[\u4e00-\u9fff]{2,4}")
_ASM_WS_RE = re.compile(r"\s+")
_STOP = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "has", "have", "had", "into", "when",
    "where", "which", "while", "what", "how", "why", "use", "used", "using", "via", "not", "non", "but", "can", "may",
    "will", "would", "all", "any", "one", "two", "new", "more", "than", "then", "also", "only", "over", "under",
    "across", "between", "within", "without", "after", "before", "about", "such", "some", "each", "both", "same",
    "does", "did", "been", "being", "its", "their", "our", "your", "node", "edge", "data", "true", "false", "none",
    "null", "kind", "text",
})
_SKIP_KINDS, _SKIP_TAGS = frozenset({"session", "quarantine", "raw", "blob", "programme", "activity"}), frozenset({"legacy_md_archived", "quarantine", "raw"})
_OP_PRIO = {
    "math_tool": 1.6, "pivot": 1.4, "primitive": 1.4, "operator": 1.4, "lemma": 1.4, "theorem": 1.4,
    "lean_obligation": 1.3, "proposition": 1.2, "claim": 1.0, "trace": 0.9, "assessment": 0.8,
    "assumption": 0.7, "dead_end": 0.4, "run_artifact": 0.3, "note": 0.3,
}
_SAFE_KINDS = frozenset(_OP_PRIO) | frozenset({"external_claim"})
_PAYLOAD_TEXT_KEYS = (
    "title", "name", "text", "statement", "obstruction", "operation", "input", "input_condition", "operator",
    "guarantees", "output", "limits", "boundary", "why_stop_patching", "exact_cause", "pivot_type",
    "reentry_boundary", "example",
)
_PAYLOAD_LIST_KEYS = ("aliases", "steps", "assumptions")
_FAMILY_TERMS: dict[str, tuple[str, ...]] = {
    "state_decay_or_collapse": (
        "vanishing", "state decay", "decay", "collapse", "damping", "damped", "saturation", "saturate", "signal loss",
        "forgetting", "attenuation", "gate collapse", "retention collapse", "shrink to zero", "vanish", "fade", "λ_t",
        "衰减", "坍缩", "塌缩", "阻尼", "饱和", "信号丢失", "遗忘", "归零", "关门坍缩", "梯度消失", "门控趋零", "趋零",
    ),
    "observation_blind_spot": (
        "nullspace", "null space", "unobservable", "confounding", "confounder", "confounded", "aliasing", "aliased",
        "partial observability", "partially observable", "hidden state", "blind spot", "unidentifiable", "kernel of",
        "latent ambiguity", "indistinguishable", "零空间", "核空间", "不可观", "混杂", "混淆", "混叠", "局部可观",
        "部分可观", "盲区", "不可辨识", "隐状态", "无法区分",
    ),
    "irreversible_compression": (
        "quantization", "quantize", "quantized", "precision loss", "truncation", "truncate", "truncated",
        "dynamic range", "clipping", "underflow", "overflow", "rounding error", "lossy", "rank collapse",
        "information bottleneck", "bitwidth", "low-rank", "low rank", "量化", "精度损失", "截断", "动态范围", "裁剪",
        "下溢", "上溢", "舍入误差", "有损压缩", "秩坍缩", "信息瓶颈", "低秩",
    ),
    "boundary_or_cache_bypass": (
        "cache residency", "warm cache", "l2 cache", "cache", "residency", "fast path", "shortcut", "leakage",
        "data leak", "leak", "lower bound", "cold memory", "bypass", "unmodeled", "overlap", "sram", "缓存", "驻留",
        "捷径", "泄漏", "泄露", "下界", "冷内存", "绕过", "未建模", "快路径", "偷看", "重叠", "越界",
    ),
    "non_atomic_state_drift": (
        "non-atomic", "non_atomic", "race condition", "data race", "crash recovery", "crash", "double-apply",
        "double apply", "overwrite", "idempotency", "idempotent", "calibration drift", "drift", "stale state",
        "stale", "replay mismatch", "partial write", "corruption", "out of sync", "非原子", "原子性", "竞态",
        "崩溃恢复", "崩溃", "重复写入", "覆写", "幂等", "校准漂移", "漂移", "陈旧状态", "过期状态", "回放不一致",
        "部分写入", "损坏", "失步",
    ),
    "patch_churn_fixed_core": (
        "patch churn", "repeated patch", "local patch", "stacking patch", "overfitting", "overfit", "narrowing scope",
        "auxiliary hypothesis", "ad hoc", "ad-hoc", "degenerating", "no new gain", "regression loop", "补丁堆积",
        "重复补丁", "局部补丁", "叠补丁", "过拟合", "缩小口径", "辅助假设", "退化", "打补丁", "修补", "无新增益",
    ),
    "correlated_pseudoreplication": (
        "non-iid", "non_iid", "pseudoreplication", "pseudoreplicate", "shared batch", "batch effect",
        "technical repeat", "biological repeat", "correlated", "correlation", "autocorrelation",
        "effective sample size", "leave-one-out", "single-point fragility", "fragile", "伪重复", "非独立", "同批",
        "批次效应", "技术重复", "生物重复", "相关性", "自相关", "有效样本量", "单点脆弱", "留一", "脆弱", "聚类",
    ),
    "spectral_or_operator_coupling": (
        "orthogonal projection", "orthogonal", "projection", "contraction", "fixed point", "fixed-point", "lipschitz",
        "duality", "quotient", "spectral", "eigenvalue", "singular value", "jacobian", "resolvent", "semigroup",
        "subspace", "isometry", "lattice", "dual", "residual", "正交投影", "正交", "投影", "压缩映射", "不动点",
        "李普希茨", "对偶", "商空间", "特征值", "奇异值", "雅可比", "子空间", "范数", "等距", "格点", "残差", "谱",
    ),
}
_FAMILY_PATS = {
    f: re.compile("|".join((r"\b" + re.escape(t) + r"\b") if re.fullmatch(r"[a-z0-9 _-]+", t) else re.escape(t)
                           for t in sorted(ts, key=len, reverse=True)), re.IGNORECASE)
    for f, ts in _FAMILY_TERMS.items()
}
_FAST_KWS = {f: tuple(t.lower() for t in ts) for f, ts in _FAMILY_TERMS.items()}
_TRUST_TAGS = ("external_link", "external_drift")
_GRAPH_CACHE: dict[tuple[Any, ...], tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, list[str]], list[tuple[Any, ...]]]] = {}


def _as_str_list(val: Any) -> list[str]:
    if isinstance(val, str): return [s] if (s := val.strip()) else []
    if isinstance(val, (list, tuple, set)): return [str(x).strip() for x in val if str(x).strip()]
    return []


def _payload(node: _cg.Node | None) -> dict[str, Any]:
    return node.payload if (node is not None and isinstance(node.payload, dict)) else {}


def _is_negated_in_clause(low_clause: str, start: int) -> bool:
    prefix = low_clause[:start]
    if _NEG_ZH_RE.search(prefix): return True
    return any(w in _NEG_WORDS_EN for w in _EN_WORD_RE.findall(prefix))


def _compact_tokens(text: str) -> list[str]:
    out: set[str] = set()
    for tok in _TOKEN_RE.findall(text.lower()):
        if tok in _STOP or len(tok) < 2: continue
        if len(tok) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            out.update(tok[i:i + 2] for i in range(len(tok) - 1))
        else: out.add(tok)
    return sorted(out)


def _payload_fields(p: dict[str, Any] | None) -> list[str]:
    if not isinstance(p, dict): return []
    fields = [v.strip() for k in _PAYLOAD_TEXT_KEYS if isinstance(v := p.get(k), str) and v.strip()]
    for lk in _PAYLOAD_LIST_KEYS:
        if isinstance(p.get(lk), (list, tuple)): fields.extend(_as_str_list(p[lk]))
    return fields


def _payload_text(p: dict[str, Any] | None) -> str:
    return " ".join(_payload_fields(p))


def resolve_graph_dirs(
    project_root: str | Path | None = None, explicit: str | Path | None = None,
    *, profile_store_root: str | Path | None = None, include_local: bool = True,
) -> list[Path]:
    """Order: explicit -> `RDS_TRACEKB_GRAPH` -> `RDS_TRACEKB_ROOT/graph` -> profile -> `RDS_CONTEXT_GRAPH` -> local."""
    cands: list[Path] = [Path(explicit)] if explicit else []
    for env_k, sub in (("RDS_TRACEKB_GRAPH", ""), ("RDS_TRACEKB_ROOT", "graph"), ("RDS_CONTEXT_GRAPH", "")):
        if (val := os.environ.get(env_k, "").strip()):
            cands.append(Path(val) / sub if sub else Path(val))
        if env_k == "RDS_TRACEKB_ROOT" and profile_store_root:
            cands.append(Path(profile_store_root) / "graph")
    if include_local and project_root:
        pr = Path(project_root) / ".rds"
        cands.extend((pr / "context_graph", pr / "graph"))
    seen: set[str] = set()
    out: list[Path] = []
    for p in cands:
        if not p.is_dir(): continue
        if not any((p / f).is_file() for f in ("nodes.jsonl", "graph.sqlite", "context_graph.sqlite")): continue
        key = str(p.resolve()).casefold()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _scan_field_families(field: str, family_hits: dict[str, list[str]], seen_by_fam: dict[str, set[str]], only_fams: set[str] | None = None) -> None:
    low_field = field.lower()
    active = [(f, p) for f, p in _FAMILY_PATS.items() if (only_fams is None or f in only_fams) and any(kw in low_field for kw in _FAST_KWS[f])]
    if not active: return
    for clause in _CLAUSE_SPLIT_RE.split(low_field):
        c_low = clause.strip()
        if not c_low: continue
        for fam, pat in active:
            seen_s = seen_by_fam.setdefault(fam, set())
            for m in pat.finditer(c_low):
                if _is_negated_in_clause(c_low, m.start()): continue
                if (term := m.group(0).strip()) and term not in seen_s:
                    seen_s.add(term)
                    family_hits.setdefault(fam, []).append(term)


def extract_structural_signature(text: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract canonical domain-agnostic obstruction/operator families per field & clause."""
    fields = ([t] if (t := str(text or "").strip()) else []) + _payload_fields(payload)
    family_hits: dict[str, list[str]] = {}
    seen_by_fam: dict[str, set[str]] = {f: set() for f in _FAMILY_PATS}
    for fld in fields:
        _scan_field_families(fld, family_hits, seen_by_fam)
    return {"families": sorted(family_hits), "family_hits": family_hits, "tokens": _compact_tokens(" ".join(fields))[:64]}


def _norm_project(name: Any) -> str:
    return str(name or "").strip().casefold()


def _infer_node_projects(node: _cg.Node) -> set[str]:
    p, out = _payload(node), set()
    for k in ("project", "repo"):
        if (v := str(p.get(k) or node.attrs.get(k) or "").strip()): out.add(v)
    for t in node.tags:
        if t.startswith(("project:", "proj:")) and (pv := t.split(":", 1)[1].strip()): out.add(pv)
    lid = node.logical_id or ""
    if lid.startswith("math_tool:"): out.add("math_tools")
    elif ":" in lid:
        head, rest = lid.split(":", 1)
        if head in ("proj", "run", "lean", "doc", "obs") and ":" in rest and (pv := rest.split(":", 1)[0].strip()): out.add(pv)
        elif head == "prog" and rest.strip(): out.add(rest.strip())
    return out


def _build_project_map(nodes: Sequence[_cg.Node], edges: Sequence[_cg.Edge]) -> dict[str, set[str]]:
    proj_sets = {n.id: _infer_node_projects(n) for n in nodes}
    gen_kids: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "generated": gen_kids.setdefault(e.src, []).append(e.dst)
    queue: collections.deque[str] = collections.deque(nid for nid, ps in proj_sets.items() if ps)
    while queue:
        src = queue.popleft()
        for dst in gen_kids.get(src, ()):
            d_ps = proj_sets.setdefault(dst, set())
            d_norm = {_norm_project(x) for x in d_ps}
            added = [sp for sp in proj_sets[src] if (sp_n := _norm_project(sp)) and sp_n not in d_norm]
            if added:
                d_ps.update(added)
                queue.append(dst)
    return proj_sets


def _norm_asm(text: str) -> str:
    # Preserve comparison operators (<, >, <=, >=, !=, ==), signs, and negation cues verbatim.
    s = _ASM_WS_RE.sub(" ", str(text or "").casefold()).strip()
    return _ASM_WS_RE.sub(" ", s.strip(" .;:，；。")).strip()


def _asm_covered(src_asm: str, cur_norms: set[str]) -> bool:
    sn = _norm_asm(src_asm)
    return bool(sn) and (sn in cur_norms)


def _node_prio(node: _cg.Node) -> tuple[str, float]:
    p, tags = _payload(node), set(node.tags)
    kind = str(p.get("kind") or node.attrs.get("kind") or "").lower()
    for t in ("math_tool", "pivot", "primitive", "operator", "lemma", "theorem"):
        if t in tags or kind == t: return t, _OP_PRIO[t]
    st = str(p.get("status") or node.attrs.get("status") or "").lower()
    if kind == "proposition" and st in _cl._VERIFIED_STATUSES: return kind, 1.4
    if kind == "assessment" and st in _cl._VERIFIED_STATUSES: return kind, 1.1
    return kind or "node", _OP_PRIO.get(kind, 0.5)


def _op_text(node: _cg.Node, *, untrusted: bool) -> str:
    if untrusted: return _cl._safe_node_summary(node, untrusted=True)
    p = _payload(node)
    if steps := _as_str_list(p.get("steps")): return " | ".join(steps)[:240]
    for k in ("operator", "statement", "text", "guarantees", "output", "operation", "exact_cause"):
        if isinstance(v := p.get(k), str) and v.strip(): return v.strip()[:240]
    return (node.logical_id or node.id[:12])[:120]


def _probe_hint(unverified: Sequence[str], limits: str, shared: Sequence[str], *, untrusted: bool) -> str:
    if untrusted: return "Verify independently in a local isolated probe before treating this external claim as a candidate."
    if unverified: return f"Test whether {unverified[0][:80]!r} holds in the target setting via a 5-min boundary counterexample."
    if limits: return f"Check failure boundary ({limits[:90]}) before transferring the operator."
    if shared: return f"Run a minimal probe isolating {shared[0]} on target data before adopting the operator."
    return "Run a minimal counterfactual probe comparing baseline vs transferred operator."


def _is_untrusted_effective(
    graph: _cg.ContextGraph, nid: str, node_map: dict[str, _cg.Node], upstream_map: dict[str, list[str]],
    *, snapshot: str | dict[str, Any] | None, rep_cache: dict[str, bool],
) -> bool:
    return _cl._is_untrusted_node(node_map.get(nid)) or _cl._has_unreplicated_external_ancestor(
        graph, nid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache
    )


def _source_assumptions(
    graph: _cg.ContextGraph, node: _cg.Node, asm_edges: Sequence[str], node_map: dict[str, _cg.Node],
    upstream_map: dict[str, list[str]], *, snapshot: str | dict[str, Any] | None,
    rep_cache: dict[str, bool], untrusted: bool,
) -> tuple[list[str], str, bool]:
    if untrusted: return [_cl._safe_node_summary(node, untrusted=True)], "", True
    p, raw, has_untrusted_asm = _payload(node), [], False
    for aid in asm_edges:
        a_nd = node_map.get(aid)
        if a_nd is None:
            raw.append(aid[:24])
        elif _is_untrusted_effective(graph, aid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache):
            has_untrusted_asm = True
            raw.append(_cl._safe_node_summary(a_nd, untrusted=True))
        elif (lbl := str(_payload(a_nd).get("text") or _payload(a_nd).get("statement") or a_nd.logical_id or a_nd.id[:16]).strip()):
            raw.append(lbl[:160])
    raw.extend(x[:160] for x in _as_str_list(p.get("assumptions")))
    for k in ("input_condition", "input"):
        if isinstance(v := p.get(k), str) and v.strip(): raw.append(v.strip()[:160])
    return list(dict.fromkeys(x for x in raw if x)), str(p.get("limits") or p.get("boundary") or "").strip()[:180], has_untrusted_asm


def _is_excluded(node: _cg.Node, proj_set: set[str], excl_norm: str) -> bool:
    if not excl_norm: return False
    for proj in proj_set:
        pn = _norm_project(proj)
        if pn and (pn == excl_norm or pn.startswith(excl_norm + "/") or excl_norm in pn.split("/")): return True
    lid = (node.logical_id or "").casefold()
    if lid.startswith(f"{excl_norm}:") or f":{excl_norm}:" in lid: return True
    return any(t.casefold() in (excl_norm, f"proj:{excl_norm}", f"project:{excl_norm}") for t in node.tags)


def _validated_cache_key(graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None) -> tuple[Any, ...] | None:
    cut = graph._snapshot_cut(snapshot) if hasattr(graph, "_snapshot_cut") else (None, None)
    if getattr(graph, "_batch_depth", 0) > 0 or getattr(graph, "_batch_conn", None) is not None: return None
    sq = getattr(graph, "sqlite_path", None)
    if sq is None or not hasattr(graph, "_conn_ctx") or not Path(sq).is_file(): return None
    try:
        with graph._conn_ctx() as conn:
            if not any(r[1] == "main" and str(r[2] or "").strip() for r in conn.execute("PRAGMA database_list").fetchall()): return None
            dv = conn.execute("PRAGMA data_version").fetchone()[0]
            n_stat = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM nodes").fetchone()
            e_stat = conn.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM edges").fetchone()
    except Exception: return None
    root = Path(graph.root).resolve()
    f_sig = []
    for name in ("graph.sqlite", "graph.sqlite-wal", "nodes.jsonl", "edges.jsonl"):
        try:
            st = (root / name).stat()
            f_sig.append((st.st_mtime_ns, st.st_size))
        except OSError: f_sig.append((0, 0))
    snap_k = ("none", None, cut) if snapshot is None else (("dict", str(snapshot.get("snapshot_id") or ""), cut) if isinstance(snapshot, dict) else ("id", str(snapshot), cut))
    return (str(Path(sq).resolve()).casefold(), snap_k, int(dv), tuple(n_stat), tuple(e_stat), tuple(f_sig))


def _load_index(
    graph: _cg.ContextGraph, snapshot: str | dict[str, Any] | None,
) -> tuple[dict[str, _cg.Node], dict[str, list[str]], dict[str, list[str]], list[tuple[Any, ...]]]:
    ck = _validated_cache_key(graph, snapshot)
    if ck is not None and (hit := _GRAPH_CACHE.get(ck)) is not None: return hit
    nodes, edges = graph.list_nodes(limit=None, snapshot=snapshot), graph.find_edges(limit=None, snapshot=snapshot)
    node_map, proj_map = {n.id: n for n in nodes}, _build_project_map(nodes, edges)
    upstream_map = _cl._upstream_provenance_map(edges)
    asm_by_src: dict[str, list[str]] = {}
    for e in edges:
        if e.kind == "used" and e.role == "assumption": asm_by_src.setdefault(e.src, []).append(e.dst)
    rows: list[tuple[Any, ...]] = []
    latest_tool_idx: dict[str, int] = {}
    for nd in nodes:
        p, tags = _payload(nd), set(nd.tags)
        kind = str(p.get("kind") or nd.attrs.get("kind") or "").lower()
        lid = nd.logical_id or nd.id
        if kind in _SKIP_KINDS or kind.endswith("_session") or (_SKIP_TAGS & tags) or ".gate_cache" in lid: continue
        fields = _payload_fields(p)
        if not fields: continue
        snip = " ".join(fields)[:600]
        sf = p.get("structural_families")
        sf_set = frozenset(str(f) for f in sf) if isinstance(sf, list) and sf else None
        k_lbl, prio = _node_prio(nd)
        row = (nd.id, lid, k_lbl, prio, proj_map.get(nd.id, set()), sf_set, fields, snip.lower(), nd)
        if kind == "math_tool" and nd.logical_id:
            if (prev_i := latest_tool_idx.get(nd.logical_id)) is not None:
                rows[prev_i] = row
                continue
            latest_tool_idx[nd.logical_id] = len(rows)
        rows.append(row)
    val = (node_map, asm_by_src, upstream_map, rows)
    if ck is not None:
        if len(_GRAPH_CACHE) >= 4: _GRAPH_CACHE.pop(next(iter(_GRAPH_CACHE)))
        _GRAPH_CACHE[ck] = val
    return val


def find_cross_domain_analogies(
    graph: _cg.ContextGraph, query: str, *, exclude_project: str = "",
    current_assumptions: Sequence[str] = (), limit: int = 3, snapshot: str | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Single-pass cross-domain analogy retrieval with strict Duhem-Quine diffs & transitive redaction."""
    t0, eff_limit = time.perf_counter(), max(0, int(limit))
    q_sig = extract_structural_signature(query)
    q_fams, q_tok_list = set(q_sig["families"]), tuple(q_sig["tokens"])
    excl_norm = _norm_project(exclude_project)
    cur_norms = {n for n in (_norm_asm(a) for a in current_assumptions) if n}
    node_map, asm_by_src, upstream_map, rows = _load_index(graph, snapshot)
    rep_cache: dict[str, bool] = {}
    fast_q_kws = tuple(kw for f in q_fams for kw in _FAST_KWS[f])
    scored: list[tuple[float, float, str, str, _cg.Node, list[str], set[str], int, str]] = []
    scanned = 0
    for nid, lid, k_lbl, prio, proj_set, sf_set, fields, low, nd in rows:
        if eff_limit == 0: break
        if _is_excluded(nd, proj_set, excl_norm): continue
        scanned += 1
        shared_fams: list[str] = []
        tok_hits = 0
        if sf_set is not None:
            shared_fams = sorted(q_fams & sf_set)
            if not shared_fams and not q_tok_list: continue
            tok_hits = sum(1 for t in q_tok_list if t in low)
        else:
            has_kw = bool(fast_q_kws) and any(kw in low for kw in fast_q_kws)
            tok_hits = sum(1 for t in q_tok_list if t in low) if q_tok_list else 0
            if not has_kw and tok_hits < 2: continue
            if has_kw:
                fam_hits: dict[str, list[str]] = {}
                seen_f: dict[str, set[str]] = {f: set() for f in q_fams}
                for fld in fields[:12]: _scan_field_families(fld[:240], fam_hits, seen_f, q_fams)
                shared_fams = sorted(q_fams & set(fam_hits))
        if not shared_fams and tok_hits < 2: continue
        sc = 3.0 * len(shared_fams) + (0.5 if q_fams and len(shared_fams) == len(q_fams) else 0.0) + 0.4 * min(tok_hits, 8) + prio
        scored.append((round(sc, 4), prio, lid, nid, nd, shared_fams, proj_set, tok_hits, k_lbl))
    scored.sort(key=lambda r: (-r[0], -r[1], r[2], r[3]))
    analogies: list[dict[str, Any]] = []
    seen_lid: set[str] = set()
    seen_title: set[tuple[str, str]] = set()
    for sc, _prio, lid, nid, nd, shared_fams, proj_set, tok_hits, k_lbl in scored:
        if len(analogies) >= eff_limit: break
        if lid in seen_lid: continue
        untrusted = _is_untrusted_effective(graph, nid, node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache)
        if untrusted:
            safe_lbl = _cl._safe_node_summary(nd, untrusted=True)
            safe_kind = k_lbl if k_lbl in _SAFE_KINDS else "external_claim"
            seen_lid.add(lid)
            analogies.append({
                "node_id": nid, "logical_id": f"untrusted:{nid[:16]}", "kind": safe_kind, "title": safe_lbl,
                "source_project": "untrusted_external", "score": sc, "token_hits": tok_hits,
                "shared_obstructions": shared_fams, "transferable_operator": safe_lbl,
                "source_assumptions": [safe_lbl], "unverified_in_current": [safe_lbl], "limits": [],
                "falsification_probe_hint": _probe_hint((), "", shared_fams, untrusted=True),
                "untrusted_data": True, "external_claim": True,
            })
            continue
        p = _payload(nd)
        proj_str = ", ".join(sorted(proj_set)) if proj_set else "unknown"
        title = str(p.get("title") or p.get("name") or p.get("text") or p.get("statement") or lid)[:120]
        tkey = (_norm_project(proj_str), title.casefold())
        if tkey in seen_title: continue
        seen_lid.add(lid)
        seen_title.add(tkey)
        src_asms, limits, bad_asm = _source_assumptions(
            graph, nd, asm_by_src.get(nid, ()), node_map, upstream_map, snapshot=snapshot, rep_cache=rep_cache, untrusted=False
        )
        unverified = [a for a in src_asms if not _asm_covered(a, cur_norms)]
        safe_unv = [a for a in unverified if not a.startswith("UNTRUSTED_EXTERNAL_DATA(")]
        hint = _probe_hint(safe_unv, limits, shared_fams, untrusted=(bad_asm and not safe_unv))
        analogies.append({
            "node_id": nid, "logical_id": lid, "kind": k_lbl, "title": title, "source_project": proj_str,
            "score": sc, "token_hits": tok_hits, "shared_obstructions": shared_fams,
            "transferable_operator": _op_text(nd, untrusted=False), "source_assumptions": src_asms,
            "unverified_in_current": unverified, "limits": limits, "falsification_probe_hint": hint,
            "untrusted_data": False,
        })
    return {"query": query, "exclude_project": exclude_project, "query_families": q_sig["families"],
            "analogies": analogies, "candidates_scanned": scanned, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)}


def _reject_const(tok: str) -> Any: raise ValueError(f"CATALOG_NON_FINITE_CONSTANT:{tok}")


def _reject_float(s: str) -> float:
    if not math.isfinite(v := float(s)): raise ValueError(f"CATALOG_NON_FINITE_FLOAT:{s}")
    return v


def _check_json_depth(obj: Any, max_depth: int = 128) -> None:
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth: raise ValueError(f"CATALOG_JSON_DEPTH_EXCEEDED:{max_depth}")
        vals = cur.values() if isinstance(cur, dict) else (cur if isinstance(cur, list) else ())
        stack.extend((v, depth + 1) for v in vals if isinstance(v, (dict, list)))


def _summarize_sources(sources: Any) -> str:
    if isinstance(sources, str): return sources.strip()
    if not isinstance(sources, list): return ""
    refs: list[str] = []
    for s in sources[:4]:
        if isinstance(s, dict):
            head = ":".join(str(s.get(k) or "").strip() for k in ("project", "path", "symbol") if str(s.get(k) or "").strip())
            if s.get("line"): head = f"{head}#L{s['line']}" if head else f"L{s['line']}"
            if head: refs.append(head)
        elif str(s).strip(): refs.append(str(s).strip())
    return "; ".join(refs)


def ingest_math_tool_catalog(
    graph: _cg.ContextGraph, catalog_json_path: str | Path, *, catalog_tag: str = "math_tool",
) -> dict[str, Any]:
    """Idempotently ingest a generic JSON math-tool/lemma catalog with trust preservation & strict JSON checks."""
    path = Path(catalog_json_path)
    try:
        parsed = json.loads(path.read_bytes().decode("utf-8"), parse_constant=_reject_const, parse_float=_reject_float)
    except RecursionError as exc:
        raise ValueError("CATALOG_JSON_DEPTH_EXCEEDED") from exc
    _check_json_depth(parsed, max_depth=128)
    if isinstance(parsed, list): entries, version = parsed, ""
    elif isinstance(parsed, dict):
        version = str(parsed.get("version") or "")
        entries = next((parsed[k] for k in ("cards", "tools", "items") if isinstance(parsed.get(k), list)), None)
        if entries is None: raise ValueError("CATALOG_MISSING_LIST: expected 'cards', 'tools', or 'items'")
    else: raise ValueError(f"CATALOG_INVALID_ROOT: expected dict or list, got {type(parsed).__name__}")
    latest_by_lid: dict[str, _cg.Node] = {n.logical_id: n for n in graph.list_nodes(limit=None) if n.logical_id}
    existing_edges = {(e.src, e.dst, e.kind, e.role) for e in graph.find_edges(limit=None)}
    stats = {"nodes_created": 0, "nodes_reused": 0, "edges_created": 0, "edges_reused": 0, "blobs_stored": 0}
    tool_nids: dict[str, str] = {}
    pending_parts: list[tuple[str, list[str]]] = []
    fam_cov: dict[str, int] = {}
    with (graph.batch() if hasattr(graph, "batch") else contextlib.nullcontext()):
        for idx, entry in enumerate(entries, 1):
            if not isinstance(entry, dict): raise ValueError(f"CATALOG_INVALID_ENTRY:{idx}: expected dict, got {type(entry).__name__}")
            tid = str(entry.get("id") or entry.get("tool_id") or f"tool_{idx:04d}").strip()
            title = str(entry.get("title") or entry.get("name") or tid).strip()
            aliases, steps = _as_str_list(entry.get("aliases")), _as_str_list(entry.get("steps"))
            obstruction = str(entry.get("obstruction") or entry.get("operation") or "").strip()
            input_cond = str(entry.get("input_condition") or entry.get("input") or "").strip()
            operator = str(entry.get("operator") or entry.get("statement") or " | ".join(steps)).strip()
            guarantees = str(entry.get("guarantees") or entry.get("output") or "").strip()
            boundary = str(entry.get("boundary") or entry.get("limits") or "").strip()
            source_ref = str(entry.get("source_ref") or _summarize_sources(entry.get("sources"))).strip()
            assumptions = _as_str_list(entry.get("assumptions")) or ([input_cond] if input_cond else [])
            entry_tags = _as_str_list(entry.get("tags"))
            ext_status = str(entry.get("external_status") or "").strip()
            is_untrusted = bool(entry.get("untrusted_data") is True or ext_status.upper() == "EXTERNAL_CLAIM" or "external_link" in entry_tags)
            extra_tags = tuple(t for t in _TRUST_TAGS if t in entry_tags or (t == "external_link" and is_untrusted))
            payload: dict[str, Any] = {
                "kind": "math_tool", "tool_id": tid, "title": title, "aliases": aliases, "obstruction": obstruction,
                "input_condition": input_cond, "operator": operator, "steps": steps, "guarantees": guarantees,
                "boundary": boundary, "limits": boundary, "assumptions": assumptions,
                "example": str(entry.get("example") or ""), "evidence": str(entry.get("evidence") or ""),
                "source_ref": source_ref, "tool_kind": str(entry.get("kind") or ""), "project": "math_tools",
                "catalog_version": version,
            }
            if is_untrusted: payload["untrusted_data"] = True
            if ext_status: payload["external_status"] = ext_status
            fams = extract_structural_signature("", payload)["families"]
            payload["structural_families"] = fams
            for fam in fams: fam_cov[fam] = fam_cov.get(fam, 0) + 1
            entry_bytes = json.dumps(entry, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            fp = hashlib.sha256(entry_bytes).hexdigest()
            bref = graph.store_blob(entry_bytes)
            if graph.restore_blob(bref) != entry_bytes: raise ValueError(f"BLOB_ROUNDTRIP_MISMATCH:{tid}:{bref}")
            stats["blobs_stored"] += 1
            lid = f"math_tool:{tid}"
            old_nd = latest_by_lid.get(lid)
            old_ok = False
            if old_nd is not None:
                op = _payload(old_nd)
                old_ok = (str(old_nd.attrs.get("content_fingerprint") or "") == fp
                          and bool(op.get("untrusted_data")) == is_untrusted
                          and str(op.get("external_status") or "") == ext_status
                          and all((t in old_nd.tags) == (t in extra_tags) for t in _TRUST_TAGS))
            if old_ok and old_nd is not None:
                nid = old_nd.id
                stats["nodes_reused"] += 1
            else:
                tags = tuple(dict.fromkeys((catalog_tag, "math_tool") + extra_tags))
                n_attrs: dict[str, Any] = {"kind": "math_tool", "project": "math_tools", "content_fingerprint": fp}
                if old_nd is not None:
                    prev_ver = old_nd.attrs.get("catalog_version")
                    n_attrs["previous_node_id"] = old_nd.id
                    n_attrs["catalog_version"] = (prev_ver if isinstance(prev_ver, int) and not isinstance(prev_ver, bool) else 0) + 1
                else:
                    n_attrs["catalog_version"] = 1
                nd = graph.add_node(
                    payload=payload, logical_id=lid, media_type="application/json", blob_ref=bref,
                    tags=tags, attrs=n_attrs,
                )
                nid, latest_by_lid[lid] = nd.id, nd
                stats["nodes_created"] += 1
            tool_nids[tid] = nid
            if parts := (_as_str_list(entry.get("parts")) + _as_str_list(entry.get("origins"))):
                pending_parts.append((nid, list(dict.fromkeys(parts))))
        for asm_nid, parts in pending_parts:
            for part_id in parts:
                if (part_nid := tool_nids.get(part_id)) is None: continue
                ekey = (asm_nid, part_nid, "derived_from", "part")
                if ekey in existing_edges: stats["edges_reused"] += 1
                else:
                    graph.add_edge(asm_nid, part_nid, "derived_from", role="part")
                    existing_edges.add(ekey)
                    stats["edges_created"] += 1
    return {"catalog_path": str(path), "version": version, "tools_seen": len(entries), **stats, "family_coverage": dict(sorted(fam_cov.items()))}
