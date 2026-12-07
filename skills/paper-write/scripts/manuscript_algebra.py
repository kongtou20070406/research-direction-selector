"""Algebraic CI/ratio claim verification and booktabs RESULTS.json table rendering.

Split out of `verify_manuscript_formal.py` to keep every module under the 600-line
target while preserving identical public APIs via re-exports.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from latex_text import binding_section_path, draft_format, read_section, section_dirs  # noqa: E402

_ALGEBRAIC_BINDING_KEYS = frozenset({
    "claim", "quote", "sentence", "claim_verdict", "verdict", "polarity",
    "ci_of", "diff", "diff_order", "ci_low", "ci_high", "ci", "ci95", "ci_95",
    "ci_low_key", "ci_high_key", "ci_key", "baseline_value", "our_value", "baseline_key", "our_key", "claim_kind",
})

_ALG_ABBREV_RE = re.compile(r"\b(?:et\s+al|e\.g|i\.e|vs|Figs?|Tabs?|Eqs?|Secs?|App|Refs?)\.", re.I)
_INTENSIFIER_EN = r"(?:(?:significantly|markedly|substantially|clearly|strictly|consistently|reliably|much|far|measurably|notably|decisively)\s+)"
_PASSIVE_COMP_EN_RE = re.compile(r"\b(?:is|are|was|were)\s+" + _INTENSIFIER_EN + r"{0,2}(?:outperformed|surpassed|beaten|exceeded|dominated)\s+by\b", re.I)
_COMP_PRED_EN_RE = re.compile(
    r"\b(?:statistically\s+significant(?:ly)?|" + _INTENSIFIER_EN + r"{0,2}(?:outperforms?|surpasses?|beats?|dominates?|exceeds?)|"
    r"significantly\s+(?:improves?|reduces?|lowers?|cuts?)|(?:is|are|remains?|proves?)\s+" + _INTENSIFIER_EN + r"{0,2}"
    r"(?:better|stronger|faster|more\s+accurate|more\s+reliable|lower[- ]error)\s+than)\b", re.I,
)
_COMP_PRED_ZH_RE = re.compile(r"(?:显著|明显|全面|稳定)?(?:优于|超越|领先|胜过)|(?:显著(?:提升|超过|降低|减少|改善))")
_SELF_OBJ_EN_RE = re.compile(r"^\s*(?:over\s+|against\s+|than\s+)?(?:our\b|ours\b|us\b|this\s+(?:model|method|approach|paper|work|estimator|system)\b)", re.I)
_RIVAL_SUBJ_EN_RE = re.compile(r"\b(?:baseline|rival|competitor|prior\s+(?:work|method|model)|existing\s+(?:method|model))s?\b", re.I)
_SELF_SUBJ_EN_RE = re.compile(r"\b(?:our|ours|we|this\s+(?:model|method|approach|paper|work|estimator|system))\b", re.I)
_SELF_OBJ_ZH_RE = re.compile(r"^\s*(?:本文|本方法|本模型|我们)")
_RIVAL_SUBJ_ZH_RE = re.compile(r"(?:基线|现有方法|已有方法|对手|对比方法)")
_SELF_SUBJ_ZH_RE = re.compile(r"(?:本文|本方法|本模型|我们)")
_NEG_PREFIX_EN_RE = re.compile(r"\b(?:not|never|neither|no|nor|without|cannot|can't|fails?\s+to|failed\s+to|did\s+not|does\s+not|do\s+not)\b\s*(?:[A-Za-z\-]+\s+){0,3}$", re.I)
_NEG_PREFIX_ZH_RE = re.compile(r"(?:不|未|没|并未|未能|并不|无法|没有)[^，。；！？\n]{0,6}$")
_NULL_CI_RE = re.compile(r"\b(?:(?:confidence\s+interval|ci)\s+(?:includes?|crosses?|spans?|contains?)\s+zero)\b|置信区间(?:包含零|跨零|含零)", re.I)
_TYPED_VERDICTS = frozenset({"superior", "null", "inferior"})

_SAVING_PCT_PATTERNS = (
    re.compile(r"\b(?:saves?|reduces?|cuts?|lowers?|decreases?|drops?)\b[^.!?;%\n]{0,40}?([+\-]?\d+(?:\.\d+)?)%", re.I),
    re.compile(r"([+\-]?\d+(?:\.\d+)?)%\s*(?:fewer|less|lower|saving|savings|reduction|drop)\b", re.I),
    re.compile(r"(?:节省|降低|减少|削减|压缩)[^。！？；%\n]{0,16}?([+\-]?\d+(?:\.\d+)?)%"),
)
_GAIN_PCT_PATTERNS = (
    re.compile(r"\b(?:improves?|increases?|boosts?|raises?|gains?)\b[^.!?;%\n]{0,40}?([+\-]?\d+(?:\.\d+)?)%", re.I),
    re.compile(r"([+\-]?\d+(?:\.\d+)?)%\s*(?:higher|more|gain|improvement|increase)\b", re.I),
    re.compile(r"(?:提升|提高|增加|增长)[^。！？；%\n]{0,16}?([+\-]?\d+(?:\.\d+)?)%"),
)
_SPEEDUP_X_PATTERNS = (
    re.compile(r"([+\-]?\d+(?:\.\d+)?)\s*(?:x|\\times|×)\s*(?:speedup|faster|reduction|compression|fewer|smaller)\b", re.I),
    re.compile(r"\bspeedup\s+of\s+([+\-]?\d+(?:\.\d+)?)\s*(?:x|\\times|×)\b", re.I),
    re.compile(r"(?:加速|快|压缩)[^。！？；\n]{0,8}?([+\-]?\d+(?:\.\d+)?)\s*倍"),
)
_THROUGHPUT_X_PATTERNS = (
    re.compile(r"([+\-]?\d+(?:\.\d+)?)\s*(?:x|\\times|×)\s*(?:higher|more)\s+throughput\b", re.I),
    re.compile(r"吞吐[^。！？；\n]{0,10}?提升[^。！？；\n]{0,6}?([+\-]?\d+(?:\.\d+)?)\s*倍"),
)


def normalize_bindings(raw: object) -> tuple[list[dict], list[tuple[str, dict]]]:
    """Normalize both row-list bindings and --results-to-tex table-dict bindings."""
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)], []
    if not isinstance(raw, dict):
        raise TypeError(f"Bindings JSON must be a list or dict, got {type(raw).__name__}")
    rows = [x for x in (raw.get("bindings") or []) if isinstance(x, dict)] if isinstance(raw.get("bindings"), list) else []
    tables: list[tuple[str, dict]] = []
    for key, val in raw.items():
        if key == "bindings" or not isinstance(val, dict):
            continue
        if isinstance(val.get("rows"), dict):
            tables.append((str(key), val))
        elif "file" in val and ("display" in val or bool(_ALGEBRAIC_BINDING_KEYS & set(val))):
            rows.append(val)
    return rows, tables


def _resolve_json_key(obj: object, dotted_key: str) -> object:
    cur = obj
    for part in dotted_key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
            cur = cur[int(part)]
        else:
            raise KeyError(f"Missing key path segment '{part}' in '{dotted_key}'")
    return cur


def _resolve_table_source(tbl: dict, bindings_path: Path, draft_dir: Path) -> Path | None:
    cands: list[Path] = []
    if src_path := str(tbl.get("source_path") or "").strip():
        p = Path(src_path)
        cands.extend([p] if p.is_absolute() else [bindings_path.parent / p, draft_dir / p, draft_dir.parent / p])
    if src_name := str(tbl.get("source") or "").strip():
        cands.extend([bindings_path.parent / src_name, draft_dir / src_name, draft_dir.parent / src_name])
    return next((c for c in cands if c.is_file()), None)


def _split_claim_sentences(text: str) -> list[str]:
    safe = _ALG_ABBREV_RE.sub(lambda m: m.group(0).replace(".", "\x01"), re.sub(r"(?<=\d)\.(?=\d)", "\x01", text))
    out, start = [], 0
    for m in re.finditer(r"(?<=[。！？])[”’」』）\)\]]*\s*|(?<=[.!?])[\"'”’\)\]]*(?:\s+|$)|\n\s*\n", safe):
        if seg := text[start:m.start()].strip():
            out.append(seg)
        start = m.end()
    if tail := text[start:].strip():
        out.append(tail)
    return out


def _classify_prose_polarity(sentence: str) -> tuple[str | None, str]:
    """Return `(polarity, matched_phrase)` where polarity is `'superior'`, `'inferior'`, `'null'`, or `None`."""
    specs = (
        (_PASSIVE_COMP_EN_RE, _NEG_PREFIX_EN_RE, _SELF_OBJ_EN_RE, _RIVAL_SUBJ_EN_RE, _SELF_SUBJ_EN_RE, 64, 48, True),
        (_COMP_PRED_EN_RE, _NEG_PREFIX_EN_RE, _SELF_OBJ_EN_RE, _RIVAL_SUBJ_EN_RE, _SELF_SUBJ_EN_RE, 64, 48, False),
        (_COMP_PRED_ZH_RE, _NEG_PREFIX_ZH_RE, _SELF_OBJ_ZH_RE, _RIVAL_SUBJ_ZH_RE, _SELF_SUBJ_ZH_RE, 32, 24, False),
    )
    for pred_re, neg_re, self_obj, rival_subj, self_subj, pre_w, suf_w, invert in specs:
        for m in pred_re.finditer(sentence):
            clause = re.split(r"[,;，；:：]", sentence[max(0, m.start() - pre_w):m.start()])[-1]
            if neg_re.search(clause):
                continue
            suffix = sentence[m.end():m.end() + suf_w]
            self_is_obj = bool(self_obj.search(suffix) or (rival_subj.search(clause) and not self_subj.search(clause)))
            return ("superior" if self_is_obj == invert else "inferior"), m.group(0)
    if m_null := _NULL_CI_RE.search(sentence):
        return "null", m_null.group(0)
    return None, ""


def _extract_ci_from_obj(obj: object) -> tuple[float, float] | None:
    if not isinstance(obj, dict):
        return None
    for lk, hk in (("ci_low", "ci_high"), ("ci95_low", "ci95_high"), ("low", "high")):
        if lk in obj and hk in obj and not isinstance(obj[lk], bool) and not isinstance(obj[hk], bool):
            try:
                return float(obj[lk]), float(obj[hk])
            except (TypeError, ValueError):
                pass
    for ck in ("ci", "ci95", "ci_95"):
        cval = obj.get(ck)
        if isinstance(cval, (list, tuple)) and len(cval) == 2:
            try:
                return float(cval[0]), float(cval[1])
            except (TypeError, ValueError):
                pass
        elif isinstance(cval, dict) and (sub := _extract_ci_from_obj(cval)) is not None:
            return sub
    return None


def _resolve_parent_dict(ledger_obj: object, dotted_key: str) -> dict | None:
    if not dotted_key:
        return ledger_obj if isinstance(ledger_obj, dict) else None
    for key in (dotted_key, dotted_key.rsplit(".", 1)[0] if "." in dotted_key else ""):
        if not key:
            continue
        try:
            if isinstance(val := _resolve_json_key(ledger_obj, key), dict):
                return val
        except KeyError:
            pass
    return ledger_obj if isinstance(ledger_obj, dict) else None


def _is_lower_better(item: dict, parent: dict | None) -> bool:
    for src in (item, parent or {}):
        if isinstance(src.get("lower_better"), bool):
            return src["lower_better"]
        d = str(src.get("direction") or "").strip().lower()
        if d in {"lower", "min", "minimize", "down", "decrease", "error", "loss", "latency"}:
            return True
        if d in {"higher", "max", "maximize", "up", "increase"}:
            return False
    return False


def _extract_ci_semantics(item: dict, parent: dict | None) -> tuple[str | None, str | None]:
    ci_of = diff_order = None
    for src in (item, parent or {}):
        if (raw_of := str(src.get("ci_of") or "").strip().lower()) in {"diff", "paired_diff", "difference"}:
            ci_of = "diff"
            break
        if raw_of in {"absolute", "metric", "point"}:
            ci_of = "absolute"
            break
    for src in (item, parent or {}):
        raw_d = str((src.get("diff") if isinstance(src.get("diff"), str) else src.get("diff_order")) or "").strip().lower()
        if raw_d in {"ours_minus_base", "ours-base", "ours_minus_baseline"}:
            return (ci_of or "diff"), "ours_minus_base"
        if raw_d in {"base_minus_ours", "base-ours", "baseline_minus_ours"}:
            return (ci_of or "diff"), "base_minus_ours"
    return ci_of, diff_order


def _declared_claim_verdict(item: dict) -> str | None:
    for k in ("claim_verdict", "verdict", "polarity", "claim"):
        if (v := str(item.get(k) or "").strip().lower()) in _TYPED_VERDICTS:
            return v
    return None


def _verify_ci_against_sentences(
    rel_file: str, sentences: list[str], ci_low: float, ci_high: float, *,
    lower_better: bool, ci_of: str | None = None, diff_order: str | None = None, declared_verdict: str | None = None,
) -> list[str]:
    if ci_low > ci_high:
        return [f"Algebraic CI error in {rel_file}: inverted 95% CI [{ci_low}, {ci_high}] (ci_low > ci_high)"]
    if ci_of == "absolute" and declared_verdict is None:
        return []
    crosses_zero = ci_low <= 0.0 <= ci_high
    flip = (diff_order == "ours_minus_base" and lower_better) or (diff_order == "base_minus_ours" and not lower_better)
    eff_low, eff_high = (-ci_high, -ci_low) if flip else (ci_low, ci_high)
    has_diff_sign = (ci_of == "diff") and (diff_order in {"ours_minus_base", "base_minus_ours"})
    errs: list[str] = []

    if declared_verdict is not None:
        if declared_verdict == "superior":
            if crosses_zero:
                errs.append(f"Algebraic CI contradiction in {rel_file}: declared 'superior' claim contradicts 95% CI [{ci_low}, {ci_high}] crossing zero")
            elif has_diff_sign and eff_high < 0.0:
                errs.append(f"Algebraic CI sign contradiction in {rel_file}: declared 'superior' claim contradicts paired diff 95% CI [{ci_low}, {ci_high}] (diff={diff_order}, direction={'lower' if lower_better else 'higher'} => ours is worse than baseline)")
        elif declared_verdict == "null" and not crosses_zero:
            errs.append(f"Algebraic CI contradiction in {rel_file}: declared 'null' claim contradicts 95% CI [{ci_low}, {ci_high}] excluding zero")
        elif declared_verdict == "inferior":
            if crosses_zero:
                errs.append(f"Algebraic CI contradiction in {rel_file}: declared 'inferior' claim contradicts 95% CI [{ci_low}, {ci_high}] crossing zero")
            elif has_diff_sign and eff_low > 0.0:
                errs.append(f"Algebraic CI sign contradiction in {rel_file}: declared 'inferior' claim contradicts paired diff 95% CI [{ci_low}, {ci_high}] (ours is better than baseline)")
        return errs

    for sent in sentences:
        polarity, hit = _classify_prose_polarity(sent)
        if crosses_zero and polarity == "superior":
            errs.append(f"Algebraic CI contradiction in {rel_file}: sentence claims directional superiority ({hit!r}) while bound 95% CI [{ci_low}, {ci_high}] crosses zero")
        elif not crosses_zero and _NULL_CI_RE.search(sent):
            errs.append(f"Algebraic CI contradiction in {rel_file}: sentence states CI includes zero while bound 95% CI [{ci_low}, {ci_high}] excludes zero")
        elif not crosses_zero and has_diff_sign:
            if polarity == "superior" and eff_high < 0.0:
                errs.append(f"Algebraic CI sign contradiction in {rel_file}: superiority claim ({hit!r}) contradicts {'lower' if lower_better else 'higher'}-is-better diff ({diff_order}) 95% CI [{ci_low}, {ci_high}] (ours is worse than baseline)")
            elif polarity == "inferior" and eff_low > 0.0:
                errs.append(f"Algebraic CI sign contradiction in {rel_file}: inferiority claim ({hit!r}) contradicts paired diff 95% CI [{ci_low}, {ci_high}] (ours is better than baseline)")
    return errs


def _verify_ratio_against_sentences(
    rel_file: str, sentences: list[str], baseline_val: float, our_val: float, item: dict, *, lower_better: bool,
) -> list[str]:
    errs: list[str] = []
    explicit_kind = str(item.get("claim_kind") or "").strip().lower()
    tol_override = float(item["tol"]) if "tol" in item else None

    def _check_val(raw_num: str, expected: float, suffix: str, label: str) -> None:
        clean = raw_num.lstrip("+").replace("−", "-")
        digits = len(clean.split(".")[1]) if "." in clean else 0
        tol = tol_override if tol_override is not None else max(0.55 * (10.0 ** (-digits)), 1e-6)
        if abs(float(clean) - expected) > tol:
            errs.append(f"Algebraic {label} mismatch in {rel_file}: claimed '{raw_num}{suffix}' != derived {expected:.{digits}f}{suffix} (baseline={baseline_val}, ours={our_val}, tol={tol:.4g})")

    sp_num, sp_den = (our_val, baseline_val) if explicit_kind == "throughput_speedup" else (baseline_val, our_val)
    specs = (
        (_SAVING_PCT_PATTERNS, baseline_val, lambda: (baseline_val - our_val) / abs(baseline_val) * 100.0, "%", "saving"),
        (_GAIN_PCT_PATTERNS, baseline_val, lambda: (our_val - baseline_val) / abs(baseline_val) * 100.0, "%", "gain"),
        (_THROUGHPUT_X_PATTERNS, baseline_val, lambda: our_val / baseline_val, "x", "speedup"),
        (_SPEEDUP_X_PATTERNS, sp_den, lambda: sp_num / sp_den, "x", "speedup"),
    )
    matched = False
    for sent in sentences:
        for patterns, denom, calc, suf, label in specs:
            for rx in patterns:
                for m in rx.finditer(sent):
                    if abs(denom) <= 1e-15:
                        errs.append(f"Algebraic {label} error in {rel_file}: zero denominator={denom}")
                    else:
                        matched = True
                        _check_val(m.group(1), calc(), suf, label)
    if not matched and explicit_kind and "display" in item and (m_num := re.match(r"^([+\-−]?\d+(?:\.\d+)?)(%|x)?$", str(item["display"]).strip(), re.I)):
        num_s, suf = m_num.group(1), (m_num.group(2) or "")
        if explicit_kind in {"saving", "reduction"} and abs(baseline_val) > 1e-15:
            _check_val(num_s, (baseline_val - our_val) / abs(baseline_val) * 100.0, suf or "%", "saving")
        elif explicit_kind in {"gain", "improvement"} and abs(baseline_val) > 1e-15:
            _check_val(num_s, (our_val - baseline_val) / abs(baseline_val) * 100.0, suf or "%", "gain")
        elif explicit_kind == "speedup" and abs(our_val) > 1e-15:
            _check_val(num_s, baseline_val / our_val, suf or "x", "speedup")
        elif explicit_kind == "throughput_speedup" and abs(baseline_val) > 1e-15:
            _check_val(num_s, our_val / baseline_val, suf or "x", "speedup")
    return errs


def check_algebraic_claims(draft_dir: Path, bindings_path: Path | None, fmt: str | None = None) -> tuple[list[str], dict]:
    """Verify algebraic consistency between prose claims and bound CIs / baseline-vs-ours ratios."""
    if bindings_path is None or not bindings_path.is_file():
        return [], {"algebraic_checks": 0}
    try:
        row_bindings, table_bindings = normalize_bindings(json.loads(bindings_path.read_text(encoding="utf-8-sig")))
    except (OSError, ValueError, TypeError):
        return [], {"algebraic_checks": 0}

    fmt, errors, checked = draft_format(draft_dir, fmt), [], 0
    ledger_cache: dict[Path, object] = {}
    doc_cache: dict[str, tuple[str, list[str]]] = {}

    def _load_ledger(lref_str: str) -> object | None:
        lref = Path(lref_str)
        for lf in ([lref] if lref.is_absolute() else [draft_dir / lref, bindings_path.parent / lref]):
            if lf.is_file():
                if lf not in ledger_cache:
                    ledger_cache[lf] = json.loads(lf.read_text(encoding="utf-8-sig"))
                return ledger_cache[lf]
        return None

    def _doc_sents(rel_file: str) -> tuple[str, list[str]] | None:
        if rel_file not in doc_cache:
            tf = draft_dir / binding_section_path(rel_file, fmt, draft_dir)
            if not tf.is_file():
                return None
            txt = read_section(tf).replace(r"\%", "%") if fmt == "tex" else read_section(tf)
            doc_cache[rel_file] = (txt, _split_claim_sentences(txt))
        return doc_cache[rel_file]

    paired_ci_groups: dict[tuple[str, str, str], dict[str, object]] = {}
    for item in row_bindings:
        if all(k in item for k in ("file", "key", "ledger")):
            k_str = str(item["key"])
            leaf = k_str.rsplit(".", 1)[-1]
            if leaf in {"ci_low", "ci_high", "ci95_low", "ci95_high"} and (lobj := _load_ledger(str(item["ledger"]))) is not None:
                prefix = k_str.rsplit(".", 1)[0] if "." in k_str else ""
                grp = paired_ci_groups.setdefault((str(item["file"]), str(item["ledger"]), prefix), {"displays": []})
                try:
                    grp["low" if "low" in leaf else "high"] = float(_resolve_json_key(lobj, k_str)) * float(item.get("scale", 1.0))
                    grp["parent"], grp["item"] = _resolve_parent_dict(lobj, k_str), item
                    if "display" in item:
                        grp["displays"].append(str(item["display"]))
                except (KeyError, TypeError, ValueError):
                    pass

    for idx, item in enumerate(row_bindings, start=1):
        if "file" not in item or (doc_pair := _doc_sents(rel_file := str(item["file"]))) is None:
            continue
        doc_text, all_sents = doc_pair
        declared_verdict = _declared_claim_verdict(item)
        raw_claim = item.get("claim")
        explicit_quote = item.get("quote") or item.get("sentence") or (
            raw_claim if isinstance(raw_claim, str) and raw_claim.strip().lower() not in _TYPED_VERDICTS else None
        )
        if isinstance(explicit_quote, str) and explicit_quote.strip():
            claim_q = explicit_quote.strip()
            if claim_q not in doc_text:
                errors.append(f"Binding #{idx}: bound claim {claim_q!r} not found in {rel_file}")
                continue
            target_sents = [s for s in all_sents if claim_q in s] or [claim_q]
        elif "display" in item:
            target_sents = [s for s in all_sents if str(item["display"]) in s]
        else:
            target_sents = all_sents

        lobj = _load_ledger(str(item["ledger"])) if "ledger" in item else None
        key_str = str(item.get("key") or "")
        parent_dict = _resolve_parent_dict(lobj, key_str) if lobj is not None else None
        ci_meta, leaf = parent_dict, (key_str.rsplit(".", 1)[-1] if key_str else "")
        ci_pair = _extract_ci_from_obj(item)
        if ci_pair is None and lobj is not None:
            if "ci_low_key" in item and "ci_high_key" in item:
                try:
                    ci_pair = (float(_resolve_json_key(lobj, str(item["ci_low_key"]))), float(_resolve_json_key(lobj, str(item["ci_high_key"]))))
                    ci_meta = _resolve_parent_dict(lobj, str(item["ci_low_key"]))
                except (KeyError, TypeError, ValueError) as exc:
                    errors.append(f"Binding #{idx}: failed resolving CI keys: {exc}")
            elif "ci_key" in item:
                try:
                    cobj = _resolve_json_key(lobj, str(item["ci_key"]))
                    if isinstance(cobj, (list, tuple)) and len(cobj) == 2:
                        ci_pair, ci_meta = (float(cobj[0]), float(cobj[1])), _resolve_parent_dict(lobj, str(item["ci_key"]))
                    else:
                        ci_pair = _extract_ci_from_obj(cobj)
                        ci_meta = cobj if isinstance(cobj, dict) else ci_meta
                except (KeyError, TypeError, ValueError) as exc:
                    errors.append(f"Binding #{idx}: failed resolving ci_key: {exc}")
            elif leaf not in {"ci_low", "ci_high", "ci95_low", "ci95_high"} and parent_dict is not None:
                ci_pair = _extract_ci_from_obj(parent_dict)

        lower_better = _is_lower_better(item, ci_meta)
        ci_of, diff_order = _extract_ci_semantics(item, ci_meta)
        if ci_pair is not None and (target_sents or declared_verdict is not None):
            checked += 1
            errors.extend(_verify_ci_against_sentences(
                rel_file, target_sents, ci_pair[0], ci_pair[1],
                lower_better=lower_better, ci_of=ci_of, diff_order=diff_order, declared_verdict=declared_verdict,
            ))

        b_val = o_val = None
        if "baseline_value" in item and "our_value" in item:
            b_val, o_val = float(item["baseline_value"]), float(item["our_value"])
        elif lobj is not None and "baseline_key" in item and "our_key" in item:
            try:
                b_val, o_val = float(_resolve_json_key(lobj, str(item["baseline_key"]))), float(_resolve_json_key(lobj, str(item["our_key"])))
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(f"Binding #{idx}: failed resolving baseline_key/our_key: {exc}")
        elif isinstance(parent_dict, dict) and "baseline_value" in parent_dict and "our_value" in parent_dict:
            b_val, o_val = float(parent_dict["baseline_value"]), float(parent_dict["our_value"])

        if b_val is not None and o_val is not None and (target_sents or "claim_kind" in item):
            checked += 1
            scopes = [explicit_quote.strip()] if isinstance(explicit_quote, str) and explicit_quote.strip() else target_sents
            errors.extend(_verify_ratio_against_sentences(rel_file, scopes, b_val, o_val, item, lower_better=lower_better))

    for (rel_file, _, _), grp in paired_ci_groups.items():
        if "low" in grp and "high" in grp and (doc_pair := _doc_sents(rel_file)) is not None:
            disps = list(grp.get("displays") or [])
            sents = [s for s in doc_pair[1] if any(d in s for d in disps)] if disps else doc_pair[1]
            if sents:
                gi = grp.get("item") if isinstance(grp.get("item"), dict) else {}
                gp = grp.get("parent") if isinstance(grp.get("parent"), dict) else None
                ci_of, diff_order = _extract_ci_semantics(gi, gp)
                checked += 1
                errors.extend(_verify_ci_against_sentences(
                    rel_file, sents, float(grp["low"]), float(grp["high"]),
                    lower_better=_is_lower_better(gi, gp), ci_of=ci_of, diff_order=diff_order, declared_verdict=_declared_claim_verdict(gi),
                ))

    for _, tbl in table_bindings:
        cand = _resolve_table_source(tbl, bindings_path, draft_dir)
        try:
            payload = json.loads(cand.read_text(encoding="utf-8-sig")) if cand else None
        except (OSError, ValueError):
            payload = None
        if (top_ci := _extract_ci_from_obj(payload)) is not None:
            pdict = payload if isinstance(payload, dict) else None
            lb, (ci_of, diff_order) = _is_lower_better(tbl, pdict), _extract_ci_semantics(tbl, pdict)
            for directory in section_dirs(draft_dir, fmt):
                for sec_f in sorted(directory.glob(f"*.{fmt}")):
                    rel = sec_f.relative_to(draft_dir).as_posix()
                    txt = read_section(sec_f).replace(r"\%", "%") if fmt == "tex" else read_section(sec_f)
                    checked += 1
                    errors.extend(_verify_ci_against_sentences(rel, _split_claim_sentences(txt), top_ci[0], top_ci[1],
                                                               lower_better=lb, ci_of=ci_of, diff_order=diff_order))
    return list(dict.fromkeys(errors)), {"algebraic_checks": checked}


def _stat_pair(val) -> tuple[float, float | None] | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val), None
    if isinstance(val, dict) and isinstance(val.get("mean"), (int, float)) and not isinstance(val["mean"], bool):
        std = val.get("std")
        return float(val["mean"]), (float(std) if isinstance(std, (int, float)) and not isinstance(std, bool) else None)
    if isinstance(val, list) and val and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
        xs = [float(x) for x in val]
        mean = sum(xs) / len(xs)
        return mean, ((sum((x - mean) ** 2 for x in xs) / len(xs)) ** 0.5 if len(xs) > 1 else None)
    return None


def extract_result_rows(payload: dict) -> list[tuple[str, dict[str, tuple[float, float | None]]]]:
    """Extract (row_label, {metric: (mean, std_or_none)}) from common RESULTS.json layouts."""
    rows: list[tuple[str, dict[str, tuple[float, float | None]]]] = []
    if isinstance(payload.get("rows"), list):
        for idx, item in enumerate(payload["rows"]):
            if isinstance(item, dict):
                label = str(item.get("name") or item.get("method") or item.get("arm") or f"row_{idx + 1}")
                if metrics := {k: p for k, v in item.items() if k not in ("name", "method", "arm") and (p := _stat_pair(v)) is not None}:
                    rows.append((label, metrics))
        return rows
    container = next((payload[k] for k in ("evaluations", "planners", "results", "summary") if isinstance(payload.get(k), dict) and payload[k]), payload)
    for key, val in container.items():
        if isinstance(val, dict) and not key.endswith("seeds"):
            if metrics := {k: p for k, v in val.items() if not str(k).endswith("seeds") and (p := _stat_pair(v)) is not None}:
                rows.append((str(key), metrics))
    return rows


def format_claim_envelope(
    rows: list[tuple[str, dict[str, tuple[float, float | None]]]], cols: list[str],
    lower_better: set[str] = frozenset(), *, digits: int = 4, source_name: str = "RESULTS.json",
) -> str:
    """Compute a 0-token Claim Envelope (`Claim == Evidence` ceiling) with concise headline anchors."""
    out = [
        f"# Claim Envelope (`{source_name}` — pitch up to this ceiling, never above or below)",
        "> Headline rule: use concise magnitude anchors (%, ×) in Abstract/Intro; keep 4-decimal precision and CIs in §5 tables.",
    ]
    for col in cols:
        scored = [(lbl, m[col][0], m[col][1]) for lbl, m in rows if col in m]
        if len(scored) < 2:
            continue
        scored.sort(key=lambda x: x[1], reverse=(col not in lower_better))
        win_lbl, win_v, win_sd = scored[0]
        run_lbl, run_v, _ = scored[1]
        arrow = "↓" if col in lower_better else "↑"
        delta = (run_v - win_v) if col in lower_better else (win_v - run_v)
        r_val = ((run_v / win_v) if col in lower_better else (win_v / run_v)) if (win_v > 0 and run_v > 0) else 0.0
        ratio = f", {r_val:.2f}x" if r_val >= 1.15 else ""
        anchors: list[str] = []
        if col not in lower_better:
            if 0.5 <= win_v <= 1.0:
                pct = win_v * 100.0
                anchors.append(f">{int(pct // 10) * 10}%" if pct >= 80.0 and (pct % 10.0) >= 0.5 else f"{round(pct)}%")
            elif 10.0 <= win_v <= 100.0:
                anchors.append(f"{round(win_v)}%")
        if abs(run_v) > 1e-12 and abs(rel := delta / abs(run_v) * 100.0) >= 1.0:
            sign = "-" if col in lower_better else "+"
            anchors.append(f"{sign}{round(rel)}% rel" if abs(rel) >= 5.0 else f"{sign}{rel:.1f}% rel")
        if r_val >= 1.5:
            near_int = round(r_val)
            anchors.append(f"{near_int}×" if abs(r_val - near_int) <= 0.08 else f"{r_val:.1f}×")
        anchor_s = f" | headline: {', '.join(f'`{a}`' for a in anchors)}" if anchors else ""
        sd_s = f" ± {win_sd:.{digits}f}" if win_sd is not None else ""
        out.append(f"- `{col}` ({arrow}): **{win_lbl}** `{win_v:.{digits}f}{sd_s}` vs `{run_lbl}` `{run_v:.{digits}f}` (margin `+{delta:.{digits}f}`{ratio}){anchor_s}")
    return "\n".join(out) + "\n"


def render_results_latex(
    results_path: Path, out_tex: Path, *, metrics: list[str] | None = None,
    lower_better: set[str] = frozenset(), digits: int = 4,
    bindings_out: Path | None = None, envelope_out: Path | None = None,
) -> dict:
    """Render a booktabs LaTeX table fragment from RESULTS.json and optionally record SHA bindings."""
    raw_bytes = results_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    rows = extract_result_rows(json.loads(raw_bytes.decode("utf-8-sig")))
    if not rows:
        return {"ok": False, "rows": 0, "sha256": sha}
    cols = list(metrics) if metrics else list(dict.fromkeys(k for _, m in rows for k in m))[:8]
    best = {c: (min if c in lower_better else max)(m[c][0] for _, m in rows if c in m) for c in cols if any(c in m for _, m in rows)}
    tex_esc = lambda s: str(s).replace("_", r"\_").replace("%", r"\%")
    lines = [
        f"% AUTO-GENERATED from {results_path.name} (sha256:{sha[:12]}) — do not hand-edit",
        r"\begin{tabular}{l" + "c" * len(cols) + "}", r"\toprule",
        "Method & " + " & ".join(tex_esc(c) for c in cols) + r" \\", r"\midrule",
    ]
    bound_rows: dict[str, dict[str, str]] = {}
    for label, m in rows:
        cells, bound_rows[label] = [], {}
        for col in cols:
            if col not in m:
                cells.append("--")
                continue
            mean, std = m[col]
            txt = f"{mean:.{digits}f}" + (f" \\pm {std:.{digits}f}" if std is not None else "")
            bound_rows[label][col] = txt
            is_best = col in best and abs(mean - best[col]) <= 10 ** (-(digits + 1))
            cells.append((rf"\textbf{{{txt}}}" if std is None else rf"$\mathbf{{{txt}}}$") if is_best else (txt if std is None else f"${txt}$"))
        lines.append(f"{tex_esc(label)} & " + " & ".join(cells) + r" \\")
    lines.extend([r"\bottomrule", r"\end{tabular}", ""])
    out_tex.parent.mkdir(parents=True, exist_ok=True)
    out_tex.write_text("\n".join(lines), encoding="utf-8")

    if bindings_out is not None:
        raw_ex = json.loads(bindings_out.read_text(encoding="utf-8-sig")) if bindings_out.is_file() else {}
        existing = {"bindings": raw_ex} if isinstance(raw_ex, list) else (raw_ex if isinstance(raw_ex, dict) else {})
        try:
            rel_src = os.path.relpath(results_path.resolve(), bindings_out.resolve().parent).replace("\\", "/")
        except ValueError:
            rel_src = results_path.resolve().as_posix()
        existing[out_tex.stem] = {"source": results_path.name, "source_path": rel_src, "sha256": sha, "rows": bound_rows}
        bindings_out.parent.mkdir(parents=True, exist_ok=True)
        bindings_out.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    envelope_md = format_claim_envelope(rows, cols, lower_better, digits=digits, source_name=results_path.name)
    if envelope_out is not None:
        envelope_out.parent.mkdir(parents=True, exist_ok=True)
        envelope_out.write_text(envelope_md, encoding="utf-8")
    return {"ok": True, "rows": len(rows), "cols": cols, "sha256": sha, "out": out_tex, "claim_envelope": envelope_md}
