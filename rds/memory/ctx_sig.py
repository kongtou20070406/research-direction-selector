"""Domain-agnostic structural motif signatures and canonical 3-valued `scope_overlap`.

Leaf module (`rds.memory.ctx_sig -> stdlib` only; strictly preserves `SCC=1`).
Zero hardcoded ML/domain keyword dictionaries (Bitter-Lesson compliant).
"""

from __future__ import annotations

import math
import re
import sys
from typing import Any, Literal, Sequence

sys.dont_write_bytecode = True

Overlap = Literal["yes", "no", "unknown"]

CLAUSE_SPLIT_RE = re.compile(
    r"(?:[,;.\n，；。]|\b(?:but|however|yet|although|though|whereas|instead)\b|但是|然而|而是|不过|但|却)",
    re.IGNORECASE,
)
EN_WORD_RE = re.compile(r"[a-z0-9_'-]+")
NEG_WORDS_EN = frozenset({"not", "non", "no", "never", "without"})
NEG_ZH_CUE_RE = re.compile(r"(?:并非|不是|没有|未曾|未|非|无|不)")
NEG_ZH_RE = re.compile(r"(?:并非|不是|没有|未曾|未|非|无|不)[^\n]{0,4}$")
TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
BOUND_RE = re.compile(r"(?:<=|>=|!=|==|<|>|\[[-+]?\d+(?:\.\d+)?\s*,\s*[-+]?\d+(?:\.\d+)?\])")
STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "has", "have", "had", "into",
    "when", "where", "which", "while", "what", "how", "why", "use", "used", "using", "via", "not", "non",
    "but", "can", "may", "will", "would", "all", "any", "one", "two", "new", "more", "than", "then", "also",
    "only", "over", "under", "across", "between", "within", "without", "after", "before", "about", "such",
    "some", "each", "both", "same", "does", "did", "been", "being", "its", "their", "our", "your", "node",
    "edge", "data", "true", "false", "none", "null", "kind", "text",
})
SKIP_KINDS = frozenset({"session", "quarantine", "raw", "blob", "programme", "activity"})
SKIP_TAGS = frozenset({"legacy_md_archived", "quarantine", "raw"})
PAYLOAD_TEXT_KEYS = (
    "title", "name", "text", "statement", "obstruction", "operation", "input", "input_condition", "operator",
    "guarantees", "output", "limits", "boundary", "why_stop_patching", "exact_cause", "pivot_type",
    "reentry_boundary", "example",
)
PAYLOAD_LIST_KEYS = ("aliases", "steps", "assumptions")
MOTIF_KINDS = frozenset({
    "motif:shared_assumption_hub",
    "motif:scoped_phase_split",
    "motif:revision_chain",
    "motif:reopen_conditioned",
    "motif:falsification_witness",
    "motif:bound_or_invariant",
    "motif:operator_transform",
})
_UNKNOWN_TOKENS = frozenset({"", "?", "unknown", "none", "n/a", "unreviewed"})
_WILD_TOKENS = frozenset({"*", "global", "any"})


def _is_strict_num(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, (int, float)) and math.isfinite(float(val))


def _is_interval(val: Any) -> bool:
    return (
        isinstance(val, (list, tuple)) and len(val) == 2
        and _is_strict_num(val[0]) and _is_strict_num(val[1]) and float(val[0]) <= float(val[1])
    )


def _is_unknown_val(val: Any) -> bool:
    return val is None or (isinstance(val, str) and val.strip().casefold() in _UNKNOWN_TOKENS)


def _is_wild_val(val: Any) -> bool:
    return isinstance(val, str) and val.strip().casefold() in _WILD_TOKENS


def _is_invalid_scope_val(val: Any) -> bool:
    if isinstance(val, bool) or (isinstance(val, (int, float)) and not math.isfinite(float(val))):
        return True
    if isinstance(val, (list, tuple, set)):
        if not val or any(isinstance(x, bool) or (isinstance(x, (int, float)) and not math.isfinite(float(x))) for x in val):
            return True
        if isinstance(val, (list, tuple)) and len(val) == 2 and _is_strict_num(val[0]) and _is_strict_num(val[1]):
            return float(val[0]) > float(val[1])
    return False


def _val_overlap(v1: Any, v2: Any) -> Overlap:
    if _is_unknown_val(v1) or _is_unknown_val(v2) or _is_invalid_scope_val(v1) or _is_invalid_scope_val(v2):
        return "unknown"
    if _is_wild_val(v1) or _is_wild_val(v2):
        return "yes"
    if isinstance(v1, dict) and isinstance(v2, dict):
        return scope_overlap(v1, v2)
    if isinstance(v1, dict) or isinstance(v2, dict):
        return "unknown"
    if _is_interval(v1) and _is_interval(v2):
        return "no" if (float(v1[1]) < float(v2[0]) or float(v2[1]) < float(v1[0])) else "yes"
    if _is_interval(v1) and _is_strict_num(v2):
        return "yes" if float(v1[0]) <= float(v2) <= float(v1[1]) else "no"
    if _is_strict_num(v1) and _is_interval(v2):
        return "yes" if float(v2[0]) <= float(v1) <= float(v2[1]) else "no"
    if _is_interval(v1) or _is_interval(v2):
        return "unknown"
    if _is_strict_num(v1) and _is_strict_num(v2):
        return "yes" if float(v1) == float(v2) else "no"
    if isinstance(v1, str) and isinstance(v2, str):
        return "yes" if v1.strip().casefold() == v2.strip().casefold() else "no"
    if isinstance(v1, (list, tuple, set)) and isinstance(v2, (list, tuple, set)):
        if all(isinstance(x, str) for x in v1) and all(isinstance(x, str) for x in v2):
            return "yes" if ({x.strip().casefold() for x in v1} & {x.strip().casefold() for x in v2}) else "no"
        if all(_is_strict_num(x) for x in v1) and all(_is_strict_num(x) for x in v2):
            return "yes" if ({float(x) for x in v1} & {float(x) for x in v2}) else "no"
        return "unknown"
    if isinstance(v1, (list, tuple, set)) or isinstance(v2, (list, tuple, set)):
        seq, sc = (v1, v2) if isinstance(v1, (list, tuple, set)) else (v2, v1)
        if isinstance(sc, str) and all(isinstance(x, str) for x in seq):
            return "yes" if sc.strip().casefold() in {x.strip().casefold() for x in seq} else "no"
        if _is_strict_num(sc) and all(_is_strict_num(x) for x in seq):
            return "yes" if float(sc) in {float(x) for x in seq} else "no"
        return "unknown"
    return "unknown"


def scope_overlap(s1: Any, s2: Any) -> Overlap:
    """3-valued scope overlap (`yes | no | unknown`). Invalid/incomparable/missing never collapses to `no`."""
    if _is_unknown_val(s1) or _is_unknown_val(s2) or s1 == {} or s2 == {}:
        return "unknown"
    if _is_wild_val(s1) or _is_wild_val(s2):
        return "yes"
    if isinstance(s1, dict) and isinstance(s2, dict):
        shared = set(s1.keys()) & set(s2.keys())
        if not shared:
            return "unknown"
        has_unknown = False
        for k in shared:
            ov = _val_overlap(s1[k], s2[k])
            if ov == "no":
                return "no"
            if ov == "unknown":
                has_unknown = True
        return "unknown" if has_unknown else "yes"
    if isinstance(s1, dict) or isinstance(s2, dict):
        return "unknown"
    return _val_overlap(s1, s2)


def as_str_list(val: Any) -> list[str]:
    if isinstance(val, str):
        return [s] if (s := val.strip()) else []
    if isinstance(val, (list, tuple, set)):
        return [str(x).strip() for x in val if str(x).strip()]
    return []


def is_negated_in_clause(low_clause: str, start: int) -> bool:
    prefix = low_clause[:start]
    if NEG_ZH_RE.search(prefix):
        return True
    return any(w in NEG_WORDS_EN for w in EN_WORD_RE.findall(prefix))


def _emit_cjk(seg: str, target: set[str]) -> None:
    if len(seg) == 2:
        target.add(seg)
    elif len(seg) == 3:
        target.update((seg, seg[:2], seg[1:]))
    elif len(seg) >= 4:
        target.update(seg[i : i + 2] for i in range(len(seg) - 1))


def _clause_tokens(text: str) -> tuple[list[str], list[str]]:
    pos: set[str] = set()
    neg: set[str] = set()
    for clause in CLAUSE_SPLIT_RE.split(text.lower()):
        c_low = clause.strip()
        if not c_low:
            continue
        for m in TOKEN_RE.finditer(c_low):
            tok = m.group(0)
            if tok in STOP_WORDS or len(tok) < 2:
                continue
            pre_neg = is_negated_in_clause(c_low, m.start())
            if tok[0] >= "\u4e00":
                if pre_neg:
                    _emit_cjk(tok, neg)
                elif nm := NEG_ZH_CUE_RE.search(tok):
                    _emit_cjk(tok[: nm.start()], pos)
                    _emit_cjk(NEG_ZH_CUE_RE.sub("", tok[nm.end() :]), neg)
                else:
                    _emit_cjk(tok, pos)
            else:
                (neg if pre_neg else pos).add(tok)
    return sorted(pos - neg), sorted(neg)


def compact_tokens(text: str) -> list[str]:
    pos, _ = _clause_tokens(text)
    return pos


def payload_fields(p: dict[str, Any] | None) -> list[str]:
    if not isinstance(p, dict):
        return []
    fields = [v.strip() for k in PAYLOAD_TEXT_KEYS if isinstance(v := p.get(k), str) and v.strip()]
    for lk in PAYLOAD_LIST_KEYS:
        if isinstance(p.get(lk), (list, tuple)):
            fields.extend(as_str_list(p[lk]))
    return fields


def payload_text(p: dict[str, Any] | None) -> str:
    return " ".join(payload_fields(p))


def _norm_edge_pair(item: Any) -> tuple[str, str]:
    if isinstance(item, dict):
        return (str(item.get("kind") or "derived_from").strip().lower(), str(item.get("role") or "").strip().lower())
    if isinstance(item, (tuple, list)) and len(item) >= 2:
        return (str(item[0] or "").strip().lower(), str(item[1] or "").strip().lower())
    return (str(getattr(item, "kind", "") or "derived_from").strip().lower(), str(getattr(item, "role", "") or "").strip().lower())


def _detect_motifs(
    fields: Sequence[str],
    payload: dict[str, Any] | None,
    graph_edges: Sequence[Any] | None = None,
) -> dict[str, list[str]]:
    hits: dict[str, list[str]] = {}
    p = payload if isinstance(payload, dict) else {}
    joined = " ".join(fields)
    kind = str(p.get("kind") or "").strip().lower()
    status = str(p.get("status") or "").strip().lower()
    outcome = str(p.get("outcome") or p.get("verdict") or "").strip().lower()
    edges = [_norm_edge_pair(e) for e in (graph_edges or ())]
    asm_cnt = len(as_str_list(p.get("assumptions"))) + sum(1 for ek, rl in edges if rl in ("assumption", "depends_on"))
    if asm_cnt >= 2:
        hits["motif:shared_assumption_hub"] = [f"assumptions={asm_cnt}"]
    sup_e = sum(1 for ek, rl in edges if rl == "supports")
    ref_e = sum(1 for ek, rl in edges if rl == "refutes")
    if status == "scoped_boundary" or (sup_e > 0 and ref_e > 0) or (p.get("scope") and p.get("limits")):
        hits["motif:scoped_phase_split"] = ["scoped_regime"]
    rev_e = sum(1 for ek, rl in edges if rl in ("revision", "derived_from") and ek == "derived_from")
    if rev_e >= 2 or p.get("previous_node_id") or p.get("revision_of"):
        hits["motif:revision_chain"] = [f"revisions={max(1, rev_e)}"]
    if p.get("reopen_if") or p.get("reentry_boundary") or any(rl == "reopen_if" for _, rl in edges):
        hits["motif:reopen_conditioned"] = ["reopen_if"]
    if kind in ("dead", "dead_end") or status in ("refuted", "contradicted") or outcome in ("reject", "refuted") or ref_e > 0:
        hits["motif:falsification_witness"] = [kind or status or "refutes"]
    if BOUND_RE.search(joined) or any(k in p for k in ("bounds", "ci", "lo", "hi", "metrics", "evidence_stats")):
        hits["motif:bound_or_invariant"] = ["quantitative_bound"]
    if (
        kind in ("math_tool", "operator", "primitive", "pivot", "lemma", "theorem")
        or any(str(p.get(k) or "").strip() for k in ("operator", "operation", "guarantees"))
        or bool(as_str_list(p.get("steps")))
        or ("->" in joined or "=>" in joined)
    ):
        hits["motif:operator_transform"] = [kind or "transform"]
    return hits


def scan_field_families(
    field: str, family_hits: dict[str, list[str]], seen_by_fam: dict[str, set[str]], only_fams: set[str] | None = None
) -> None:
    """Backward-compatible wrapper mapping a text field into domain-agnostic motifs."""
    motifs = _detect_motifs([field], None)
    for fam, vals in motifs.items():
        if only_fams is not None and fam not in only_fams:
            continue
        seen_s = seen_by_fam.setdefault(fam, set())
        for v in vals:
            if v not in seen_s:
                seen_s.add(v)
                family_hits.setdefault(fam, []).append(v)


def extract_structural_signature(
    text: str | dict[str, Any], payload: dict[str, Any] | None = None, *, graph_edges: Sequence[Any] | None = None
) -> dict[str, Any]:
    """Extract domain-agnostic structural graph-motif tags and negation-guarded lexical tokens."""
    if isinstance(text, dict) and payload is None:
        payload, text = text, ""
    fields = ([t] if (t := str(text or "").strip()) else []) + payload_fields(payload)
    motif_hits = _detect_motifs(fields, payload, graph_edges=graph_edges)
    pos_toks, neg_toks = _clause_tokens(" ".join(fields))
    return {
        "families": sorted(motif_hits),
        "family_hits": motif_hits,
        "tokens": pos_toks[:64],
        "negated_tokens": neg_toks[:32],
    }
