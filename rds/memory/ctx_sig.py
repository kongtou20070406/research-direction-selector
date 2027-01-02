"""Pure-stdlib structural obstruction signature extraction shared by `ctx_index` and `ctx_analogy`.

Leaf module (`rds.memory.ctx_sig -> stdlib` only; strictly preserves `SCC=1`).
"""

from __future__ import annotations

import re
import sys
from typing import Any

sys.dont_write_bytecode = True

CLAUSE_SPLIT_RE = re.compile(
    r"(?:[,;.\n，；。]|\b(?:but|however|yet|although|though|whereas|instead)\b|但是|然而|而是|不过|但|却)",
    re.IGNORECASE,
)
EN_WORD_RE = re.compile(r"[a-z0-9_'-]+")
NEG_WORDS_EN = frozenset({"not", "non", "no", "never", "without"})
NEG_ZH_RE = re.compile(r"(?:并非|不是|没有|非|无|不)[^\n]{0,4}$")
TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{2,}|[\u4e00-\u9fff]{2,4}")
STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "are", "was", "were", "has", "have", "had", "into", "when",
    "where", "which", "while", "what", "how", "why", "use", "used", "using", "via", "not", "non", "but", "can", "may",
    "will", "would", "all", "any", "one", "two", "new", "more", "than", "then", "also", "only", "over", "under",
    "across", "between", "within", "without", "after", "before", "about", "such", "some", "each", "both", "same",
    "does", "did", "been", "being", "its", "their", "our", "your", "node", "edge", "data", "true", "false", "none",
    "null", "kind", "text",
})
SKIP_KINDS = frozenset({"session", "quarantine", "raw", "blob", "programme", "activity"})
SKIP_TAGS = frozenset({"legacy_md_archived", "quarantine", "raw"})
PAYLOAD_TEXT_KEYS = (
    "title", "name", "text", "statement", "obstruction", "operation", "input", "input_condition", "operator",
    "guarantees", "output", "limits", "boundary", "why_stop_patching", "exact_cause", "pivot_type",
    "reentry_boundary", "example",
)
PAYLOAD_LIST_KEYS = ("aliases", "steps", "assumptions")
FAMILY_TERMS: dict[str, tuple[str, ...]] = {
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
FAMILY_PATS = {
    f: re.compile("|".join((r"\b" + re.escape(t) + r"\b") if re.fullmatch(r"[a-z0-9 _-]+", t) else re.escape(t)
                           for t in sorted(ts, key=len, reverse=True)), re.IGNORECASE)
    for f, ts in FAMILY_TERMS.items()
}
FAST_KWS = {f: tuple(t.lower() for t in ts) for f, ts in FAMILY_TERMS.items()}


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


def compact_tokens(text: str) -> list[str]:
    out: set[str] = set()
    for tok in TOKEN_RE.findall(text.lower()):
        if tok in STOP_WORDS or len(tok) < 2:
            continue
        if len(tok) >= 4 and re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            out.update(tok[i : i + 2] for i in range(len(tok) - 1))
        else:
            out.add(tok)
    return sorted(out)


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


def scan_field_families(
    field: str, family_hits: dict[str, list[str]], seen_by_fam: dict[str, set[str]], only_fams: set[str] | None = None
) -> None:
    low_field = field.lower()
    active = [
        (f, p) for f, p in FAMILY_PATS.items()
        if (only_fams is None or f in only_fams) and any(kw in low_field for kw in FAST_KWS[f])
    ]
    if not active:
        return
    for clause in CLAUSE_SPLIT_RE.split(low_field):
        c_low = clause.strip()
        if not c_low:
            continue
        for fam, pat in active:
            seen_s = seen_by_fam.setdefault(fam, set())
            for m in pat.finditer(c_low):
                if is_negated_in_clause(c_low, m.start()):
                    continue
                if (term := m.group(0).strip()) and term not in seen_s:
                    seen_s.add(term)
                    family_hits.setdefault(fam, []).append(term)


def extract_structural_signature(text: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    """Extract canonical domain-agnostic obstruction/operator families per field & clause."""
    fields = ([t] if (t := str(text or "").strip()) else []) + payload_fields(payload)
    family_hits: dict[str, list[str]] = {}
    seen_by_fam: dict[str, set[str]] = {f: set() for f in FAMILY_PATS}
    for fld in fields:
        scan_field_families(fld, family_hits, seen_by_fam)
    return {"families": sorted(family_hits), "family_hits": family_hits, "tokens": compact_tokens(" ".join(fields))[:64]}
