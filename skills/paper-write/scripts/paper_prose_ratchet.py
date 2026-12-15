"""Anti-regression prose readability profiler, 4 anti-whack-a-mole detectors, and monotonic ratchet (0 LLM tokens).

Eliminates three structural AI-regression loops:
1. Section-title blindspots (scans ALL main-body sections, including Analysis / Ablation / Mechanism / Discussion).
2. Whack-a-mole substitution (clearing parens while dumping caveats into em-dashes, Appendix pointers, or audit-speak).
3. Patch-stacking drift across revision rounds (monotonic `--ratchet` blocks regressions with exit 1).
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import latex_text  # noqa: E402
import paper_body_hygiene as pbh  # noqa: E402
import paper_numeric_profile as pnp  # noqa: E402

_SECTION_RE = re.compile(r"\\section\*?(?:\[[^\]]*\])?\{((?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*)\}")
_SUBSEC_THEORY_RE = re.compile(
    r"\\(?:sub)*section\*?(?:\[[^\]]*\])?\{[^}]*(?:theor|proof|preliminar|notation|stability|convergence|lemma|proposition|bounds?|理论|证明|稳定性)[^}]*\}"
    r".*?(?=\\(?:sub)*section\*?\{|\\appendix\b|\\end\{document\}|\Z)",
    re.I | re.S,
)
_THEORY_SEC_TITLE_RE = re.compile(
    r"(?:theor|proof|preliminar|notation|stability|convergence|mathematical|formal|理论|证明|预备|稳定性)",
    re.I,
)
_SETUP_SEC_TITLE_RE = re.compile(
    r"(?:setup|protocol|implementation|reproducib|statement|acknowledg|impact|ethics|disclosure|设置|实现|声明)",
    re.I,
)
_NON_PROSE_ENV_RE = re.compile(
    r"\\begin\{(?P<env>abstract|figure\*?|table\*?|tabular\*?|tabularx|tabulary|longtable|"
    r"equation\*?|align\*?|gather\*?|multline\*?|theorem\*?|lemma\*?|proposition\*?|"
    r"corollary\*?|proof\*?|definition\*?|algorithm\*?|algorithmic|verbatim|lstlisting|minted|thebibliography|tikzpicture)\}"
    r".*?\\end\{(?P=env)\}",
    re.S,
)
_INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)([^$\n]{1,180})(?<!\\)\$|(?<!\\)\\\(([^\n]{1,180}?)(?<!\\)\\\)")
_EMDASH_RE = re.compile(r"(?<!-)-{3}(?!-)|—")
_APPENDIX_REF_RE = re.compile(r"\b(?:Appendix|App\.)\s*(?:~|\s)*\\ref\{[^}]+\}", re.I)

_AUDIT_SPEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d+\s*/\s*\d[\d,]*\s+(?:clips?|scenes?|images?|seeds?|scene--seeds?|tasks?|trajectories|runs?|image\s+wins?)\b", re.I),
    re.compile(r"\b(?:cluster|paired)[-\s]+bootstrap\s+95\s*\\?%\s*CI\b", re.I),
    re.compile(r"\b\d+-df\s+(?:paired\s+)?\$?t\$?-CI\b", re.I),
    re.compile(r"\bworst\s+(?:scene|seed|clip|case|trajectory)(?:--seed)?\b", re.I),
    re.compile(r"\bminimum\s+margin\b", re.I),
    re.compile(r"\b(?:CI|CIs|intervals?)\s+span(?:s|ning)?\s+zero\b", re.I),
    re.compile(r"\bwithin\s+noise\b", re.I),
    re.compile(r"\boffering\s+no\s+evidence\s+that\b", re.I),
    re.compile(r"\bthese\s+parallel\s+findings\s+do\s+not\s+prove\b", re.I),
    re.compile(r"\b(?:under\s+matched|across)\s+recipes?\b", re.I),
    re.compile(r"\b(?:lacked\s+CG|was\s+untimed|were\s+untimed)\b", re.I),
)


def _strip_for_prose_metrics(tex: str) -> str:
    s = _NON_PROSE_ENV_RE.sub(" ", tex)
    s = re.sub(r"(?<!\\)\\\[[\s\S]*?(?<!\\)\\\]|(?<!\\)\$\$[\s\S]*?(?<!\\)\$\$", " ", s)
    s = re.sub(r"\\caption(?:\[[^\]]*\])?\{(?:[^{}]|\{[^{}]*\})*\}", " ", s)
    return s


def _norm_sec_key(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", latex_text.latex_to_text(title).lower()).strip("_")
    return slug[:40] or "body"


def _split_all_main_sections(main_body: str) -> list[tuple[str, str, str]]:
    r"""Return `(key, title, raw_tex)` for every `\section` in main body (or single `body` fallback)."""
    secs = list(_SECTION_RE.finditer(main_body))
    if not secs:
        return [("body", "Body", main_body)]
    out: list[tuple[str, str, str]] = []
    seen: dict[str, int] = {}
    for idx, m in enumerate(secs):
        title = latex_text.latex_to_text(m.group(1)).strip() or f"Section {idx + 1}"
        end = secs[idx + 1].start() if idx + 1 < len(secs) else len(main_body)
        base_key = _norm_sec_key(title)
        seen[base_key] = seen.get(base_key, 0) + 1
        key = base_key if seen[base_key] == 1 else f"{base_key}_{seen[base_key]}"
        out.append((key, title, main_body[m.end() : end]))
    return out


def _count_audit_speak(text: str) -> list[str]:
    hits: list[str] = []
    for pat in _AUDIT_SPEAK_PATTERNS:
        for m in pat.finditer(text):
            hits.append(m.group(0).strip())
    return hits


_ABSTRACT_ENV_RE = re.compile(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", re.S)


def compute_prose_profile(file_texts: list[tuple[str, str]]) -> dict[str, Any]:
    """Compute a deterministic 6-axis readability profile across all main-body sections plus Abstract metrics."""
    combined = "\n\n".join(latex_text.strip_tex_comments(t) for _, t in file_texts)
    app_m = pbh._APPENDIX_RE.search(combined)
    main_body = combined[: app_m.start()] if app_m else combined
    abs_m = _ABSTRACT_ENV_RE.search(main_body)
    abs_summary: dict[str, Any] | None = None
    if abs_m:
        ap = pnp.profile_abstract_text(abs_m.group(1))
        abs_summary = {
            "words": ap["words"],
            "sentences": ap["sentences"],
            "result_count": ap["result_count"],
            "result_per_1k": ap["result_per_1k"],
            "result_word_share": ap["result_word_share"],
            "audit_strong_count": ap["audit_strong_count"],
            "audit_clutter_count": ap["audit_clutter_count"],
        }

    body_paras = [p for rel, raw in file_texts for p in pbh.extract_body_paragraphs(raw, rel) if not p["in_appendix"]]
    paren_prof = pbh.profile_body_parentheticals(body_paras)

    sections_out: dict[str, dict[str, Any]] = {}
    tot_words = 0
    tot_result_nums = 0
    tot_inline_math = 0
    tot_emdash = 0
    tot_audit = 0
    tot_app_refs = 0

    for order_idx, (key, title, sec_tex) in enumerate(_split_all_main_sections(main_body)):
        prose_tex = _strip_for_prose_metrics(sec_tex)
        prose_plain = latex_text.latex_to_text(latex_text.strip_cites(prose_tex))
        words = len(re.findall(r"[A-Za-z]+", prose_plain)) + len(re.findall(r"[\u4e00-\u9fff]", prose_plain))
        if words == 0:
            continue

        num_prof = pnp.classify_numeric_spans(prose_tex)
        num_cnt = int(num_prof["result_count"])
        sents = [s.strip() for s in re.split(r"(?<=[.!?。！？])\s+", prose_tex) if len(s.strip()) >= 20]
        max_sent_nums = 0
        max_sent_sample = ""
        for sent in sents:
            sn = int(pnp.classify_numeric_spans(sent)["result_count"])
            if sn > max_sent_nums:
                max_sent_nums = sn
                max_sent_sample = latex_text.latex_to_text(sent).strip()[:100]

        # Exclude theory/stability subsections when computing non-theory inline-math density
        non_theory_tex = _SUBSEC_THEORY_RE.sub(" ", prose_tex) if not _THEORY_SEC_TITLE_RE.search(title) else ""
        nt_plain = latex_text.latex_to_text(latex_text.strip_cites(non_theory_tex)) if non_theory_tex else ""
        nt_words = len(re.findall(r"[A-Za-z]+", nt_plain)) + len(re.findall(r"[\u4e00-\u9fff]", nt_plain))
        nt_math_cnt = len(_INLINE_MATH_RE.findall(non_theory_tex)) if non_theory_tex else 0
        all_math_cnt = len(_INLINE_MATH_RE.findall(prose_tex))

        emdash_cnt = len(_EMDASH_RE.findall(prose_tex))
        app_ref_cnt = len(_APPENDIX_REF_RE.findall(prose_tex))
        audit_hits = _count_audit_speak(prose_tex)
        audit_cnt = len(audit_hits)

        tot_words += words
        tot_result_nums += num_cnt
        tot_inline_math += nt_math_cnt
        tot_emdash += emdash_cnt
        tot_audit += audit_cnt
        tot_app_refs += app_ref_cnt

        sections_out[key] = {
            "order_index": order_idx,
            "title": title,
            "words": words,
            "is_theory": bool(_THEORY_SEC_TITLE_RE.search(title)),
            "is_setup": bool(_SETUP_SEC_TITLE_RE.search(title)),
            "result_nums": num_cnt,
            "result_num_per_1k": round(num_cnt * 1000.0 / max(1, words), 2),
            "max_sent_result_nums": max_sent_nums,
            "max_sent_sample": max_sent_sample,
            "inline_math_all": all_math_cnt,
            "inline_math_non_theory": nt_math_cnt,
            "non_theory_words": nt_words,
            "inline_math_per_1k": round(nt_math_cnt * 1000.0 / max(1, nt_words), 2) if nt_words else 0.0,
            "emdash_count": emdash_cnt,
            "emdash_per_1k": round(emdash_cnt * 1000.0 / max(1, words), 2),
            "audit_speak_count": audit_cnt,
            "audit_speak_samples": audit_hits[:6],
            "appendix_ref_count": app_ref_cnt,
        }

    denom = max(1, tot_words)
    totals = {
        "result_num_per_1k": round(tot_result_nums * 1000.0 / denom, 2),
        "inline_math_per_1k": round(tot_inline_math * 1000.0 / denom, 2),
        "paren_per_1k": round(float(paren_prof["density_per_1k"]), 2),
        "emdash_per_1k": round(tot_emdash * 1000.0 / denom, 2),
        "audit_speak_count": tot_audit,
        "appendix_ref_count": tot_app_refs,
    }
    composite = round(
        totals["result_num_per_1k"] * 0.5
        + totals["inline_math_per_1k"] * 0.35
        + totals["paren_per_1k"] * 1.2
        + totals["emdash_per_1k"] * 2.5
        + totals["audit_speak_count"] * 2.0
        + totals["appendix_ref_count"] * 1.2,
        2,
    )
    return {
        "schema": "rds.prose_ratchet.v1",
        "main_word_units": tot_words,
        "totals": totals,
        "composite_clutter_index": composite,
        "abstract": abs_summary,
        "sections": sections_out,
    }


def check_anti_regression_prose(file_texts: list[tuple[str, str]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Run the 4 anti-whack-a-mole prose detectors across all main-body sections."""
    profile = compute_prose_profile(file_texts)
    diags: list[dict[str, Any]] = []
    total_audit = 0

    for key, sec in profile["sections"].items():
        title = sec["title"]
        words = sec["words"]
        total_audit += sec["audit_speak_count"]

        # 1. NARR-PROSE-NUM-WALL (high section number density OR single-sentence numeric dump)
        if not sec["is_setup"] and not sec["is_theory"]:
            if (words >= 150 and sec["result_nums"] >= 20 and sec["result_num_per_1k"] > 45.0) or sec["max_sent_result_nums"] >= 6:
                obs = (
                    f"section '{title}' packs {sec['result_nums']} result numbers/{words}w "
                    f"({sec['result_num_per_1k']}/1k, max {sec['max_sent_result_nums']}/sent): {sec['max_sent_sample'][:70]}"
                )
                diags.append(pnp.make_diagnostic("NARR-PROSE-NUM-WALL", "warning", obs, location=f"section:{key}"))

        # 2. NARR-AUDIT-SPEAK-IN-PROSE (rebuttal/forensic audit phrasing leaked into prose)
        if not sec["is_setup"] and sec["audit_speak_count"] >= 3:
            samps = ", ".join(sec["audit_speak_samples"][:4])
            obs = f"section '{title}' packs {sec['audit_speak_count']} audit/rebuttal phrases ({samps})"
            diags.append(pnp.make_diagnostic("NARR-AUDIT-SPEAK-IN-PROSE", "warning", obs, location=f"section:{key}"))

        # 3. NARR-WHACKAMOLE-DEFENSE (excessive Appendix escape pointers or em-dash caveat sprawl)
        if not sec["is_setup"] and words >= 150:
            reasons: list[str] = []
            if sec["appendix_ref_count"] >= 5:
                reasons.append(f"{sec['appendix_ref_count']} Appendix~\\ref pointers")
            if sec["emdash_count"] >= 5 and sec["emdash_per_1k"] >= 5.0:
                reasons.append(f"{sec['emdash_count']} em-dashes ({sec['emdash_per_1k']}/1k)")
            if reasons:
                obs = f"section '{title}' shifts defensive caveats into {', '.join(reasons)}"
                diags.append(pnp.make_diagnostic("NARR-WHACKAMOLE-DEFENSE", "warning", obs, location=f"section:{key}"))

        # 4. NARR-SECTION-MATH-DENSITY (per-section inline $ soup missed by per-sentence >=6 cap)
        if not sec["is_theory"] and not sec["is_setup"]:
            if sec["non_theory_words"] >= 200 and sec["inline_math_non_theory"] >= 35 and sec["inline_math_per_1k"] > 55.0:
                obs = (
                    f"section '{title}' packs {sec['inline_math_non_theory']} inline math spans/"
                    f"{sec['non_theory_words']}w ({sec['inline_math_per_1k']}/1k) outside theory blocks"
                )
                diags.append(pnp.make_diagnostic("NARR-SECTION-MATH-DENSITY", "warning", obs, location=f"section:{key}"))

    if total_audit >= 5 and not any(d["code"] == "NARR-AUDIT-SPEAK-IN-PROSE" for d in diags):
        diags.append(pnp.make_diagnostic(
            "NARR-AUDIT-SPEAK-IN-PROSE",
            "warning",
            f"main body accumulates {total_audit} audit/rebuttal phrases across sections",
            location="body",
        ))
    return diags, profile


def compare_ratchet(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Compare two prose profiles; return blocking errors on scope shrink, whack-a-mole transfer, or metric regression."""
    errors: list[str] = []
    bw = int(baseline.get("main_word_units") or 0)
    cw = int(current.get("main_word_units") or 0)
    if bw >= 300 and cw < int(0.70 * bw):
        errors.append(f"RATCHET-SCOPE-SHRINK: audited main body shrank from {bw}w to {cw}w (<70% of baseline; refuse partial-slice pass)")

    bt = baseline.get("totals") or {}
    ct = current.get("totals") or {}
    d_paren = float(ct.get("paren_per_1k", 0.0)) - float(bt.get("paren_per_1k", 0.0))
    d_emdash = float(ct.get("emdash_per_1k", 0.0)) - float(bt.get("emdash_per_1k", 0.0))
    d_app = int(ct.get("appendix_ref_count", 0)) - int(bt.get("appendix_ref_count", 0))
    d_audit = int(ct.get("audit_speak_count", 0)) - int(bt.get("audit_speak_count", 0))
    d_num = float(ct.get("result_num_per_1k", 0.0)) - float(bt.get("result_num_per_1k", 0.0))
    d_math = float(ct.get("inline_math_per_1k", 0.0)) - float(bt.get("inline_math_per_1k", 0.0))

    if d_paren <= -2.0 and (d_emdash >= 2.0 or d_app >= 3 or d_audit >= 2):
        errors.append(
            f"RATCHET-WHACKAMOLE-TRANSFER: parens dropped ({d_paren:+.1f}/1k) while caveats shifted to "
            f"em-dashes ({d_emdash:+.1f}/1k), Appendix refs ({d_app:+d}), or audit-speak ({d_audit:+d})"
        )

    if d_num >= 5.0 and float(ct.get("result_num_per_1k", 0.0)) > 35.0:
        errors.append(f"RATCHET-REGRESSION: result_num_per_1k regressed {bt.get('result_num_per_1k')} -> {ct.get('result_num_per_1k')} ({d_num:+.1f}/1k)")
    if d_math >= 8.0 and float(ct.get("inline_math_per_1k", 0.0)) > 45.0:
        errors.append(f"RATCHET-REGRESSION: inline_math_per_1k regressed {bt.get('inline_math_per_1k')} -> {ct.get('inline_math_per_1k')} ({d_math:+.1f}/1k)")
    if d_paren >= 3.0 and float(ct.get("paren_per_1k", 0.0)) > 10.0:
        errors.append(f"RATCHET-REGRESSION: paren_per_1k regressed {bt.get('paren_per_1k')} -> {ct.get('paren_per_1k')} ({d_paren:+.1f}/1k)")
    if d_emdash >= 2.5 and float(ct.get("emdash_per_1k", 0.0)) > 4.0:
        errors.append(f"RATCHET-REGRESSION: emdash_per_1k regressed {bt.get('emdash_per_1k')} -> {ct.get('emdash_per_1k')} ({d_emdash:+.1f}/1k)")
    if d_audit >= 2:
        errors.append(f"RATCHET-REGRESSION: audit_speak_count regressed {bt.get('audit_speak_count')} -> {ct.get('audit_speak_count')} ({d_audit:+d})")
    if d_app >= 3:
        errors.append(f"RATCHET-REGRESSION: appendix_ref_count regressed {bt.get('appendix_ref_count')} -> {ct.get('appendix_ref_count')} ({d_app:+d})")

    bsecs = baseline.get("sections") or {}
    csecs = current.get("sections") or {}
    unmatched_b_by_idx = {
        int(bsec.get("order_index", idx)): (bkey, bsec)
        for idx, (bkey, bsec) in enumerate(bsecs.items())
        if bkey not in csecs and isinstance(bsec, dict)
    }
    for cidx, (key, csec) in enumerate(csecs.items()):
        if not isinstance(csec, dict) or int(csec.get("words") or 0) < 150:
            continue
        if csec.get("is_setup") or csec.get("is_theory"):
            continue
        bsec = bsecs.get(key)
        match_label = key
        if bsec is None:
            pos = int(csec.get("order_index", cidx))
            if pos in unmatched_b_by_idx:
                old_key, bsec = unmatched_b_by_idx[pos]
                match_label = f"{old_key}->{key}"
        if bsec is not None:
            if (float(csec["result_num_per_1k"]) - float(bsec.get("result_num_per_1k", 0.0))) >= 12.0 and float(csec["result_num_per_1k"]) > 45.0:
                errors.append(f"RATCHET-SECTION-REGRESSION [{match_label}]: result_num_per_1k jumped {bsec.get('result_num_per_1k')} -> {csec['result_num_per_1k']}")
            if (int(csec["audit_speak_count"]) - int(bsec.get("audit_speak_count", 0))) >= 2:
                errors.append(f"RATCHET-SECTION-REGRESSION [{match_label}]: audit_speak_count jumped {bsec.get('audit_speak_count')} -> {csec['audit_speak_count']}")
            if (float(csec["inline_math_per_1k"]) - float(bsec.get("inline_math_per_1k", 0.0))) >= 15.0 and float(csec["inline_math_per_1k"]) > 55.0:
                errors.append(f"RATCHET-SECTION-REGRESSION [{match_label}]: inline_math_per_1k jumped {bsec.get('inline_math_per_1k')} -> {csec['inline_math_per_1k']}")
        else:
            # Guard newly added or renamed sections that cannot be paired positionally against introducing clutter
            if float(csec["result_num_per_1k"]) > 45.0:
                errors.append(f"RATCHET-SECTION-REGRESSION [{key} (unmatched)]: result_num_per_1k={csec['result_num_per_1k']} exceeds 45.0/1k")
            if int(csec["audit_speak_count"]) >= 3:
                errors.append(f"RATCHET-SECTION-REGRESSION [{key} (unmatched)]: audit_speak_count={csec['audit_speak_count']} >= 3")
            if float(csec["inline_math_per_1k"]) > 55.0:
                errors.append(f"RATCHET-SECTION-REGRESSION [{key} (unmatched)]: inline_math_per_1k={csec['inline_math_per_1k']} exceeds 55.0/1k")

    b_abs = baseline.get("abstract")
    c_abs = current.get("abstract")
    if isinstance(b_abs, dict) and int(b_abs.get("words", 0)) >= 30 and not isinstance(c_abs, dict):
        errors.append(
            f"RATCHET-ABSTRACT-REMOVED: baseline contained a {b_abs.get('words')}w Abstract that disappeared in current draft"
        )
    elif isinstance(b_abs, dict) and isinstance(c_abs, dict):
        d_abs_num = int(c_abs.get("result_count", 0)) - int(b_abs.get("result_count", 0))
        d_abs_clutter = int(c_abs.get("audit_clutter_count", 0)) - int(b_abs.get("audit_clutter_count", 0))
        d_abs_strong = int(c_abs.get("audit_strong_count", 0)) - int(b_abs.get("audit_strong_count", 0))
        d_abs_share = float(c_abs.get("result_word_share", 0.0)) - float(b_abs.get("result_word_share", 0.0))
        if d_abs_num >= 3 and int(c_abs.get("result_count", 0)) >= 5:
            errors.append(f"RATCHET-ABSTRACT-REGRESSION: abstract result_count jumped {b_abs.get('result_count')} -> {c_abs.get('result_count')} ({d_abs_num:+d})")
        if d_abs_clutter >= 2 or (int(b_abs.get("audit_strong_count", 0)) == 0 and d_abs_strong >= 1):
            errors.append(f"RATCHET-ABSTRACT-REGRESSION: abstract audit/ablation clutter jumped {b_abs.get('audit_clutter_count')} -> {c_abs.get('audit_clutter_count')} (strong={c_abs.get('audit_strong_count')})")
        if d_abs_share >= 0.15 and float(c_abs.get("result_word_share", 0.0)) >= 0.55:
            errors.append(f"RATCHET-ABSTRACT-REGRESSION: abstract result_word_share jumped {b_abs.get('result_word_share')} -> {c_abs.get('result_word_share')}")

    return {
        "ok": not errors,
        "errors": errors,
        "baseline_clutter_index": baseline.get("composite_clutter_index"),
        "current_clutter_index": current.get("composite_clutter_index"),
        "deltas": {
            "result_num_per_1k": round(d_num, 2),
            "inline_math_per_1k": round(d_math, 2),
            "paren_per_1k": round(d_paren, 2),
            "emdash_per_1k": round(d_emdash, 2),
            "audit_speak_count": d_audit,
            "appendix_ref_count": d_app,
        },
    }


_REQUIRED_TOTAL_KEYS = (
    "result_num_per_1k",
    "inline_math_per_1k",
    "paren_per_1k",
    "emdash_per_1k",
    "audit_speak_count",
    "appendix_ref_count",
)


def _is_finite_nonneg(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val)) and float(val) >= 0.0


def _validate_baseline_profile(obj: Any) -> str | None:
    if not isinstance(obj, dict):
        return "baseline JSON root must be an object"
    if obj.get("schema") != "rds.prose_ratchet.v1":
        return f"unsupported or missing schema {obj.get('schema')!r} (expected 'rds.prose_ratchet.v1')"
    if not _is_finite_nonneg(obj.get("main_word_units")):
        return "invalid main_word_units (expected finite non-negative number)"
    totals = obj.get("totals")
    if not isinstance(totals, dict):
        return "missing or non-object totals field"
    for k in _REQUIRED_TOTAL_KEYS:
        if not _is_finite_nonneg(totals.get(k)):
            return f"invalid totals.{k} (expected finite non-negative number)"
    abs_obj = obj.get("abstract")
    if abs_obj is not None:
        if not isinstance(abs_obj, dict):
            return "abstract field must be an object or null"
        for fk in ("words", "sentences", "result_count", "result_per_1k", "result_word_share", "audit_strong_count", "audit_clutter_count"):
            if fk in abs_obj and not _is_finite_nonneg(abs_obj[fk]):
                return f"invalid abstract.{fk}"
    secs = obj.get("sections")
    if secs is not None and not isinstance(secs, dict):
        return "sections field must be an object"
    if isinstance(secs, dict):
        for sk, sv in secs.items():
            if not isinstance(sv, dict):
                return f"sections.{sk} must be an object"
            for fk in ("result_num_per_1k", "inline_math_per_1k", "audit_speak_count"):
                if fk in sv and not _is_finite_nonneg(sv[fk]):
                    return f"invalid sections.{sk}.{fk}"
    return None


def _load_paper_gate_cfg(paper_dir: Path) -> dict[str, Any]:
    cfg_p = paper_dir / "paper_gate.json"
    if not cfg_p.is_file():
        return {}
    try:
        loaded = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}


def run_ratchet_cli(
    paper_dir: Path, *, baseline_path: Path | None = None, save_path: Path | None = None, cfg: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute full-manuscript prose profile for `paper_dir`, optionally saving or enforcing monotonic ratchet."""
    import paper_narrative_checks as nc

    eff_cfg = _load_paper_gate_cfg(paper_dir) if cfg is None else cfg
    res = nc.check_paper_dir(paper_dir, cfg=eff_cfg)
    profile = res["parse_coverage"]["prose_ratchet_profile"]
    out: dict[str, Any] = {"ok": True, "profile": profile, "errors": [], "saved": None, "ratchet": None}
    if baseline_path is not None:
        if not baseline_path.is_file():
            out["ok"] = False
            out["errors"] = [f"RATCHET-MISSING-BASELINE: baseline snapshot not found: {baseline_path}"]
            return out
        try:
            base = json.loads(baseline_path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            out["ok"] = False
            out["errors"] = [f"RATCHET-INVALID-BASELINE: failed to parse {baseline_path}: {exc}"]
            return out
        bad = _validate_baseline_profile(base)
        if bad:
            out["ok"] = False
            out["errors"] = [f"RATCHET-INVALID-BASELINE: {bad}"]
            return out
        cmp_res = compare_ratchet(base, profile)
        out["ratchet"] = cmp_res
        out["ok"] = cmp_res["ok"]
        out["errors"] = list(cmp_res["errors"])
    if save_path is not None:
        same_as_base = baseline_path is not None and save_path.resolve() == baseline_path.resolve()
        if out["ok"] or not same_as_base:
            save_path.parent.mkdir(parents=True, exist_ok=True)
            save_path.write_text(json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            out["saved"] = str(save_path)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="0-token anti-regression prose profiler & monotonic ratchet.")
    ap.add_argument("paper_dir", type=Path)
    ap.add_argument("--save", type=Path, default=None, help="Save baseline prose_ratchet.json snapshot")
    ap.add_argument("--ratchet", type=Path, default=None, help="Compare against baseline JSON and exit 1 on regression")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    cfg_p = args.paper_dir / "paper_gate.json"
    cfg = json.loads(cfg_p.read_text(encoding="utf-8-sig")) if cfg_p.is_file() else {}
    out = run_ratchet_cli(args.paper_dir, baseline_path=args.ratchet, save_path=args.save, cfg=cfg)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        p = out["profile"]
        t = p["totals"]
        print(
            f"PROSE_RATCHET [{'PASS' if out['ok'] else 'FAIL'}] words={p['main_word_units']} "
            f"clutter={p['composite_clutter_index']} num={t['result_num_per_1k']}/1k "
            f"math={t['inline_math_per_1k']}/1k paren={t['paren_per_1k']}/1k "
            f"emdash={t['emdash_per_1k']}/1k audit={t['audit_speak_count']} app_ref={t['appendix_ref_count']}"
        )
        for e in out["errors"]:
            print(f"  - [BLOCK] {e}")
    return 0 if out["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
