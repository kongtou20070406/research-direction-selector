"""Tier 1 deterministic formal manuscript verifier (0 LLM tokens).

Verifies bilingual EN/ZH section, equation, table, and numeric parity;
checks notation tables for symbol collisions; validates JSON-ledger rounding
bindings, algebraic CI/ratio claims, headline/body number coverage, and freeze
audit provenance; and renders booktabs tables + Claim Envelopes from RESULTS.json.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from latex_text import (
    binding_section_path, draft_format, latex_to_text, read_section, section_dirs, section_labels, strip_tex_comments,
)
from manuscript_algebra import (  # noqa: E402
    _ALGEBRAIC_BINDING_KEYS, _classify_prose_polarity, _declared_claim_verdict, _extract_ci_from_obj,
    _extract_ci_semantics, _is_lower_better, _resolve_json_key, _resolve_parent_dict, _resolve_table_source,
    _split_claim_sentences, _stat_pair, _verify_ci_against_sentences, _verify_ratio_against_sentences,
    check_algebraic_claims, extract_result_rows, format_claim_envelope, normalize_bindings, render_results_latex,
)

SEPARATOR_ROW_RE = re.compile(r"^\|[\s:\-|]+\|$")
NUM_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?")
LATEX_PARITY_NUM_RE = re.compile(r"\d+\.\d+|\d+%")
PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD)\b|\?\?\?")
PENDING_MARKER_RE = re.compile(r"\[(?:PENDING|MATERIAL GAP)[^\]]*\]")
TEXT_WRAPPER_RE = re.compile(r"\\(?:text|mathrm|operatorname|mathbf)\{[^}]*\}")
CONTRIB_PADDING_RE = re.compile(
    r"\b(?:unit\s+tests?|ci\s+pipeline|repo(?:sitory)?\s+cleanup|logging\s+script|internal\s+(?:audit|harness|script))\b|"
    r"单元测试|仓库整理|内部脚本|内部审计|日志脚本",
    flags=re.IGNORECASE,
)
BANNED_JARGON_RE: re.Pattern | None = None

STANDARD_METHOD_FIRST_SECTIONS = (
    "00_abstract.md", "01_introduction.md", "02_setup.md", "03_method.md", "04_theory.md",
    "05_experiments.md", "06_related_work.md", "07_discussion_limitations.md", "08_appendix.md",
)
PURE_THEORY_SECTIONS = (
    "00_abstract.md", "01_introduction.md", "02_setup.md", "03_theory.md", "04_method.md",
    "05_experiments.md", "06_related_work.md", "07_discussion_limitations.md", "08_appendix.md",
)


def _load_project_banned_jargon(base_dir: Path | None) -> list[re.Pattern]:
    if base_dir is None:
        return []
    patterns, seen = [], set()
    for root in (base_dir, base_dir / "latex", base_dir.parent, base_dir.parent.parent):
        for name in ("paper_gate.json", "paper_gate_zh.json"):
            cfg_path = root / name
            if cfg_path in seen or not cfg_path.is_file():
                continue
            seen.add(cfg_path)
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if isinstance(cfg, dict):
                for pat in cfg.get("banned_jargon") or []:
                    if isinstance(pat, str) and pat.strip():
                        try:
                            patterns.append(re.compile(pat, flags=re.IGNORECASE))
                        except re.error:
                            pass
    return patterns


def _norm_signed_num(raw: str) -> str:
    """Preserve negative sign (`-0.12` != `+0.12`) while normalizing `+0.12` and `0.12`."""
    s = str(raw).strip().replace("−", "-")
    return s[1:] if s.startswith("+") else s


def _strip_code_blocks(text: str) -> list[str]:
    lines, in_code = [], False
    for ln in text.splitlines():
        if ln.strip().startswith("```"):
            in_code = not in_code
        elif not in_code:
            lines.append(ln)
    return lines


def _extract_display_equations(text: str) -> list[str]:
    eqs, buf, in_eq = [], [], False
    for ln in _strip_code_blocks(text):
        s = ln.strip()
        if s.startswith("$$"):
            if s.endswith("$$") and len(s) > 4:
                eqs.append(s[2:-2].strip())
            elif in_eq:
                if s[:-2].strip():
                    buf.append(s[:-2].strip())
                eqs.append("\n".join(buf).strip())
                buf, in_eq = [], False
            else:
                if s[2:].strip():
                    buf.append(s[2:].strip())
                in_eq = True
        elif in_eq:
            buf.append(s)
    return eqs


def _normalize_equation(eq: str) -> str:
    return re.sub(r"\s+", "", re.sub(r"\\[,;!:\s]+", "", TEXT_WRAPPER_RE.sub("", eq)))


def _extract_tables(text: str, fmt: str = "md") -> list[list[list[str]]]:
    tables, cur = [], []
    for ln in _strip_code_blocks(text):
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            if not SEPARATOR_ROW_RE.match(s):
                parts = s[2:-2].split(" | ") if fmt == "tex" else s.strip("|").split("|")
                cur.append([c.strip() for c in parts])
        elif cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return tables


def _cell_numbers(cell: str) -> list[str]:
    return sorted(NUM_LITERAL_RE.findall(cell))


def check_bilingual_parity(en_dir: Path, zh_dir: Path, fmt: str = "md") -> tuple[list[str], dict]:
    if not en_dir.is_dir():
        return [f"Missing English sections directory: {en_dir}"], {"sections": 0, "display_eqs": 0, "tables": 0}
    if not zh_dir.is_dir():
        return [f"Missing Chinese sections directory: {zh_dir}"], {"sections": 0, "display_eqs": 0, "tables": 0}
    en_files = {p.name: p for p in sorted(en_dir.glob(f"*.{fmt}"))}
    zh_files = {p.name: p for p in sorted(zh_dir.glob(f"*.{fmt}"))}
    errors: list[str] = []
    if set(en_files) != set(zh_files):
        errors.append(f"Section file mismatch: only_en={sorted(set(en_files) - set(zh_files))}, only_zh={sorted(set(zh_files) - set(en_files))}")
    if fmt == "tex" and not en_files and not zh_files:
        errors.append("No LaTeX section files found in either language")

    total_eqs = total_tables = 0
    for fname in sorted(set(en_files) & set(zh_files)):
        en_raw = en_files[fname].read_text(encoding="utf-8-sig")
        zh_raw = zh_files[fname].read_text(encoding="utf-8-sig")
        if fmt == "tex":
            en_lbl, zh_lbl = section_labels(en_raw), section_labels(zh_raw)
            if en_lbl != zh_lbl:
                errors.append(f"[{fname}] LaTeX label mismatch: only_en={sorted(en_lbl - zh_lbl)}, only_zh={sorted(zh_lbl - en_lbl)}")
            en_t, zh_t = latex_to_text(en_raw, for_checks=True), latex_to_text(zh_raw, for_checks=True)
            en_n = Counter(LATEX_PARITY_NUM_RE.findall(en_t.replace(r"\%", "%")))
            zh_n = Counter(LATEX_PARITY_NUM_RE.findall(zh_t.replace(r"\%", "%")))
            if en_n != zh_n:
                errors.append(f"[{fname}] LaTeX numeric multiset mismatch: only_en={dict(en_n - zh_n)}, only_zh={dict(zh_n - en_n)}")
            total_eqs += len(_extract_display_equations(en_t))
            total_tables += len(_extract_tables(en_t, fmt))
            continue

        en_eqs, zh_eqs = _extract_display_equations(en_raw), _extract_display_equations(zh_raw)
        total_eqs += len(en_eqs)
        if len(en_eqs) != len(zh_eqs):
            errors.append(f"[{fname}] Display equation count mismatch: EN={len(en_eqs)} vs ZH={len(zh_eqs)}")
        else:
            for idx, (e_eq, z_eq) in enumerate(zip(en_eqs, zh_eqs), start=1):
                if _normalize_equation(e_eq) != _normalize_equation(z_eq):
                    errors.append(f"[{fname}] Equation #{idx} diverges between EN and ZH")

        en_tbls, zh_tbls = _extract_tables(en_raw), _extract_tables(zh_raw)
        total_tables += len(en_tbls)
        if len(en_tbls) != len(zh_tbls):
            errors.append(f"[{fname}] Table count mismatch: EN={len(en_tbls)} vs ZH={len(zh_tbls)}")
        else:
            for t_idx, (e_tbl, z_tbl) in enumerate(zip(en_tbls, zh_tbls), start=1):
                if len(e_tbl) != len(z_tbl):
                    errors.append(f"[{fname}] Table #{t_idx} row count mismatch: EN={len(e_tbl)} vs ZH={len(z_tbl)}")
                    continue
                for r_idx, (e_row, z_row) in enumerate(zip(e_tbl, z_tbl), start=1):
                    if len(e_row) != len(z_row):
                        errors.append(f"[{fname}] Table #{t_idx} row #{r_idx} column count mismatch: EN={len(e_row)} vs ZH={len(z_row)}")
                        continue
                    for c_idx, (e_cell, z_cell) in enumerate(zip(e_row, z_row), start=1):
                        if (en_c := _cell_numbers(e_cell)) != (zh_c := _cell_numbers(z_cell)):
                            errors.append(f"[{fname}] Table #{t_idx} row #{r_idx} col #{c_idx} numeric mismatch: EN={en_c} vs ZH={zh_c}")
    return errors, {"sections": len(set(en_files) & set(zh_files)), "display_eqs": total_eqs, "tables": total_tables}


def check_notation_table_hygiene(sec_dir: Path, fmt: str = "md") -> tuple[list[str], dict]:
    if not sec_dir.is_dir():
        return [f"Missing sections directory for notation check: {sec_dir}"], {"symbols": 0}
    errors, symbol_count = [], 0
    for f in sorted(sec_dir.glob(f"*.{fmt}")):
        for t_idx, tbl in enumerate(_extract_tables(read_section(f, for_checks=True), fmt), start=1):
            if len(tbl) < 2:
                continue
            sym_col = next((i for i, h in enumerate(tbl[0]) if any(t in h.lower() for t in ("symbol", "notation", "符号"))), None)
            if sym_col is None:
                continue
            seen: dict[str, int] = {}
            for r_idx, row in enumerate(tbl[1:], start=2):
                if sym_col >= len(row):
                    continue
                sym = re.sub(r"\s+", "", row[sym_col].strip("$` "))
                if not sym:
                    continue
                symbol_count += 1
                if sym in seen:
                    errors.append(f"[{f.name}] Table #{t_idx} duplicate symbol '{sym}' (rows {seen[sym]} and {r_idx})")
                else:
                    seen[sym] = r_idx
    return errors, {"symbols": symbol_count}


_VALID_TEX_PARENTS = (("latex", "sections_en"), ("latex", "sections_zh"), ("sections_en",), ("sections_zh",))


def _resolve_binding_target(idx: int, rel_file: str, fmt: str, draft_dir: Path) -> tuple[Path | None, str | None]:
    target_rel = binding_section_path(rel_file, fmt, draft_dir)
    if fmt == "tex" and (target_rel.parts[:-1] not in _VALID_TEX_PARENTS or target_rel.suffix != ".tex"):
        return None, f"Binding #{idx}: expected a LaTeX section target, got {rel_file}"
    target_file = draft_dir / target_rel
    if not target_file.is_file():
        return None, f"Binding #{idx}: missing target file {target_file}"
    return target_file, None


def check_ledger_bindings(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    if bindings_path is None:
        return [], {"bindings": 0}
    if not bindings_path.is_file():
        return [f"Missing ledger bindings file: {bindings_path}"], {"bindings": 0}
    try:
        row_bindings, table_bindings = normalize_bindings(json.loads(bindings_path.read_text(encoding="utf-8-sig")))
    except TypeError:
        return [f"Bindings JSON must be a list or dict of bindings: {bindings_path}"], {"bindings": 0}

    fmt = draft_format(draft_dir, fmt)
    errors, ledger_cache = [], {}
    for idx, item in enumerate(row_bindings, start=1):
        has_std = all(k in item for k in ("file", "display", "ledger", "key"))
        if not has_std:
            if "file" in item and (_ALGEBRAIC_BINDING_KEYS & set(item)) and "display" not in item and "key" not in item:
                _, err = _resolve_binding_target(idx, item["file"], fmt, draft_dir)
                if err:
                    errors.append(err)
                elif "ledger" in item:
                    lref = Path(item["ledger"])
                    lfile = lref if lref.is_absolute() else (draft_dir / lref)
                    if not lfile.is_file():
                        errors.append(f"Binding #{idx}: missing ledger JSON {lfile}")
                continue
            errors.append(f"Binding #{idx}: missing required keys (file, display, ledger, key)")
            continue
        rel_file, display, key = item["file"], str(item["display"]), str(item["key"])
        digits, scale = int(item.get("round", 3)), float(item.get("scale", 1.0))
        target_file, err = _resolve_binding_target(idx, rel_file, fmt, draft_dir)
        if err or target_file is None:
            errors.append(err or f"Binding #{idx}: missing target file")
            continue
        lref = Path(item["ledger"])
        ledger_file = lref if lref.is_absolute() else (draft_dir / lref)
        if not ledger_file.is_file():
            errors.append(f"Binding #{idx}: missing ledger JSON {ledger_file}")
            continue
        if ledger_file not in ledger_cache:
            ledger_cache[ledger_file] = json.loads(ledger_file.read_text(encoding="utf-8-sig"))
        try:
            raw_val = _resolve_json_key(ledger_cache[ledger_file], key)
            if isinstance(raw_val, dict) and "mean" in raw_val:
                raw_val = raw_val["mean"]
            num_val = float(raw_val) * scale
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"Binding #{idx}: failed resolving {key} in {ledger_file}: {exc}")
            continue
        exp_num = f"{num_val:.0f}" if digits == 0 else f"{round(num_val, digits):.{digits}f}"
        expected = f"{exp_num}%" if display.endswith("%") else exp_num
        allowed = {expected, f"+{expected}"} if num_val >= 0 and not expected.startswith("-") else {expected}
        if display.replace("−", "-") not in allowed:
            errors.append(f"Binding #{idx} ({rel_file}): display '{display}' != ledger '{expected}' (raw={raw_val}, scale={scale})")
            continue
        doc_text = read_section(target_file).replace(r"\%", "%") if fmt == "tex" else read_section(target_file)
        if display not in doc_text:
            errors.append(f"Binding #{idx}: formatted value '{display}' not found in {rel_file}")

    table_cells = 0
    for stem, tbl in table_bindings:
        rows = tbl.get("rows")
        if not isinstance(rows, dict) or not rows:
            errors.append(f"Table binding '{stem}': empty or invalid 'rows'")
            continue
        ok, reason = _verified_table_source(tbl, bindings_path, draft_dir)
        if not ok:
            errors.append(f"Table binding '{stem}': {reason}")
            continue
        table_cells += sum(len(r) for r in rows.values() if isinstance(r, dict))
    return errors, {"bindings": len(row_bindings) + table_cells}


def _verified_table_source(tbl: dict, bindings_path: Path, draft_dir: Path) -> tuple[bool, str]:
    expected_sha = str(tbl.get("sha256") or "").strip()
    src_label = str(tbl.get("source_path") or tbl.get("source") or "").strip()
    if not src_label:
        return False, "missing 'source'/'source_path' for table binding"
    if not expected_sha:
        return False, f"missing 'sha256' digest for table binding '{src_label}'"
    cand = _resolve_table_source(tbl, bindings_path, draft_dir)
    if cand is None:
        return False, f"missing source results JSON '{src_label}'"
    raw_bytes = cand.read_bytes()
    actual_sha = hashlib.sha256(raw_bytes).hexdigest()
    if actual_sha != expected_sha:
        return False, f"sha256 mismatch for '{src_label}' (recorded={expected_sha[:12]} != actual={actual_sha[:12]})"
    try:
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        return False, f"invalid JSON in source '{src_label}': {exc}"
    if isinstance(payload, dict) and (src_rows := dict(extract_result_rows(payload))):
        for r_label, r_cells in (tbl.get("rows") or {}).items():
            if not isinstance(r_cells, dict):
                continue
            if r_label not in src_rows:
                return False, f"row '{r_label}' not found in source '{src_label}'"
            for col, cell_val in r_cells.items():
                if col not in src_rows[r_label]:
                    return False, f"metric '{r_label}.{col}' not found in source '{src_label}'"
                mean, std = src_rows[r_label][col]
                cell_str = str(cell_val).strip()
                m_mean = re.match(r"^\s*([-+]?\d+(?:\.\d+)?)", cell_str)
                if not m_mean:
                    return False, f"non-numeric bound cell '{r_label}.{col}'={cell_str!r}"
                num_s = m_mean.group(1)
                digits = len(num_s.split(".")[1]) if "." in num_s else 0
                exp_mean = f"{mean:.0f}" if digits == 0 else f"{round(mean, digits):.{digits}f}"
                if num_s.lstrip("+") != exp_mean:
                    return False, f"cell '{r_label}.{col}'={num_s!r} != source '{exp_mean}' (raw={mean})"
                if std is not None and r"\pm" in cell_str and (m_std := re.search(r"\\pm\s*([-+]?\d+(?:\.\d+)?)", cell_str)):
                    std_s = m_std.group(1)
                    s_dig = len(std_s.split(".")[1]) if "." in std_s else 0
                    exp_std = f"{std:.0f}" if s_dig == 0 else f"{round(std, s_dig):.{s_dig}f}"
                    if std_s.lstrip("+") != exp_std:
                        return False, f"cell std '{r_label}.{col}'={std_s!r} != source '{exp_std}' (raw={std})"
    return True, ""


def _round_strs(val: float, digits: int, suffix: str = "") -> set[str]:
    scale = 10.0 ** digits
    half_up = (int(val * scale + 0.5) if val >= 0 else -int(-val * scale + 0.5)) / scale
    fmt = (lambda x: f"{x:.0f}{suffix}") if digits == 0 else (lambda x: f"{x:.{digits}f}{suffix}")
    return {_norm_signed_num(fmt(round(val, digits))), _norm_signed_num(fmt(half_up))}


# Result-like numbers: decimals or percentages, optionally signed (version strings like GPT-4.1 skipped).
_HEADLINE_NUM_RE = re.compile(r"(?<![\w.\-])[+\-−]?\d+(?:\.\d+)?%|(?<![\w.\-])[+\-−]?\d+\.\d+")
_LATEX_HEADLINE_NUM_RE = re.compile(_HEADLINE_NUM_RE.pattern, re.ASCII)
_LOWER_BOUND_PREFIX_RE = re.compile(r"(?:>|≥|\\geq?|\\gt|\b(?:over|above|exceeds?|exceeding|more\s+than|at\s+least)|超过|高于|逾|超|至少)\s*$", re.I)
_UPPER_BOUND_PREFIX_RE = re.compile(r"(?:<|≤|\\leq?|\\lt|\b(?:under|below|less\s+than|at\s+most|within)|低于|不到|少于|不超过|以内)\s*$", re.I)
_MULT_SUFFIX_RE = re.compile(r"^\s*(?:x\b|×|\\times\b|倍)", re.I)
_FOUR_DEC_RE = re.compile(r"(?<![\w.])\d+\.\d{4,}(?!\d)")


def _verified_table_headline_pool(table_bindings: list[tuple[str, dict]], bindings_path: Path, draft_dir: Path) -> dict[str, object]:
    """Collect exact, rounded, percentage, and ratio values backed by SHA-verified RESULTS.json tables."""
    exact, rounded, pct_toks, ratio_toks = set(), set(), set(), set()
    direct_vals, pct_vals, ratio_vals = [], [], []
    for _, tbl in table_bindings:
        if not _verified_table_source(tbl, bindings_path, draft_dir)[0]:
            continue
        for row in (tbl.get("rows") or {}).values():
            if isinstance(row, dict):
                for cell in row.values():
                    exact.update(_norm_signed_num(m.group(0)) for m in _HEADLINE_NUM_RE.finditer(str(cell)))
        cand = _resolve_table_source(tbl, bindings_path, draft_dir)
        try:
            payload = json.loads(cand.read_text(encoding="utf-8-sig")) if cand else None
        except (OSError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            continue
        col_vals: dict[str, list[float]] = {}
        for _, metrics in extract_result_rows(payload):
            for col, (mean, _) in metrics.items():
                col_vals.setdefault(col, []).append(mean)
                direct_vals.append(mean)
                for d in (1, 2, 3):
                    rounded.update(_round_strs(mean, d))
                if 0.0 <= abs(mean) <= 1.0:
                    pct_vals.append(abs(mean * 100.0))
                    for d in (0, 1, 2):
                        pct_toks.update(_round_strs(mean * 100.0, d, "%"))
                elif 1.0 < abs(mean) <= 100.0:
                    pct_vals.append(abs(mean))
                    for d in (0, 1):
                        pct_toks.update(_round_strs(mean, d, "%"))
        for vals in col_vals.values():
            for i, a in enumerate(vals):
                for b in vals[i + 1 :]:
                    diff = abs(a - b)
                    for d in (1, 2):
                        rounded.update(_round_strs(diff, d) | _round_strs(-diff, d))
                    if 0.0 <= abs(a) <= 1.0 and 0.0 <= abs(b) <= 1.0:
                        pct_vals.append(diff * 100.0)
                        for d in (0, 1, 2):
                            pct_toks.update(_round_strs(diff * 100.0, d, "%") | _round_strs(-diff * 100.0, d, "%"))
                    for base, other in ((b, a), (a, b)):
                        if abs(base) > 1e-12:
                            rel = (other - base) / abs(base) * 100.0
                            pct_vals.append(abs(rel))
                            for d in (0, 1):
                                pct_toks.update(_round_strs(rel, d, "%") | _round_strs(-rel, d, "%"))
                    if a > 0.0 and b > 0.0 and (ratio := max(a, b) / min(a, b)) >= 1.05:
                        ratio_vals.append(ratio)
                        for d in (0, 1, 2):
                            ratio_toks.update(_round_strs(ratio, d))
    return {"exact": exact, "rounded": rounded, "pct_tokens": pct_toks, "ratio_tokens": ratio_toks,
            "direct_vals": direct_vals, "pct_vals": pct_vals, "ratio_vals": ratio_vals}


def _verified_table_numbers(table_bindings: list[tuple[str, dict]], bindings_path: Path, draft_dir: Path) -> set[str]:
    return set(_verified_table_headline_pool(table_bindings, bindings_path, draft_dir)["exact"])


def _headline_token_covered_by_pool(token: str, prefix: str, suffix: str, pool: dict[str, object]) -> bool:
    if token in pool["exact"]:
        return True
    lo, hi = bool(_LOWER_BOUND_PREFIX_RE.search(prefix)), bool(_UPPER_BOUND_PREFIX_RE.search(prefix))
    if _MULT_SUFFIX_RE.match(suffix):
        if token in pool["ratio_tokens"]:
            return True
        val = abs(float(token.rstrip("%")))
        return (lo and any(r >= val - 1e-9 for r in pool["ratio_vals"])) or (hi and any(0 < r <= val + 1e-9 for r in pool["ratio_vals"]))
    if token.endswith("%"):
        if token in pool["pct_tokens"]:
            return True
        p = abs(float(token[:-1]))
        return (lo and any(p - 1e-9 <= v <= p + 20.0 for v in pool["pct_vals"])) or (hi and any(0 <= v <= p + 1e-9 and p - v <= 20.0 for v in pool["pct_vals"]))
    if token in pool["rounded"]:
        return True
    val = float(token)
    span = max(0.25, 0.25 * abs(val))
    return (lo and any(val - 1e-9 <= v <= val + span for v in pool["direct_vals"])) or (hi and any(val - span <= v <= val + 1e-9 for v in pool["direct_vals"]))


def check_headline_binding_coverage(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    """Every result-like number in Abstract/Intro must carry a ledger binding or match a verified table summary."""
    fmt = draft_format(draft_dir, fmt)
    bound: dict[str, set[str]] = {}
    pool: dict[str, object] = {k: set() if "vals" not in k else [] for k in
                               ("exact", "rounded", "pct_tokens", "ratio_tokens", "direct_vals", "pct_vals", "ratio_vals")}
    if bindings_path is not None and bindings_path.is_file():
        try:
            row_bindings, table_bindings = normalize_bindings(json.loads(bindings_path.read_text(encoding="utf-8-sig")))
        except TypeError:
            row_bindings, table_bindings = [], []
        for item in row_bindings:
            if "file" in item and "display" in item:
                rel = binding_section_path(item["file"], fmt, draft_dir).as_posix()
                bound.setdefault(rel, set()).add(_norm_signed_num(str(item["display"])))
        if table_bindings:
            pool = _verified_table_headline_pool(table_bindings, bindings_path, draft_dir)
    errors, checked = [], 0
    num_re = _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"0[01]*.{fmt}")):
            rel = f.relative_to(draft_dir).as_posix()
            text = read_section(f)
            text = text.replace(r"\%", "%") if fmt == "tex" else re.sub(r"`[^`]*`", " ", text)
            for m in num_re.finditer(text):
                checked += 1
                tok = _norm_signed_num(m.group(0))
                if tok not in bound.get(rel, set()) and not _headline_token_covered_by_pool(
                    tok, text[max(0, m.start() - 28):m.start()], text[m.end():m.end() + 12], pool
                ):
                    errors.append(f"Unbound headline number '{m.group(0)}' in {rel}: add a ledger binding")
    return errors, {"headline_numbers": checked}


def check_headline_decimal_density(draft_dir: Path, fmt: str | None = None, *, threshold: int = 4) -> list[str]:
    """Emit a non-blocking advisory when Abstract/Intro/Conclusion prose piles up 4-decimal numbers."""
    fmt = draft_format(draft_dir, fmt)
    advisories: list[str] = []
    for directory in section_dirs(draft_dir, fmt):
        if not directory.is_dir():
            continue
        for f in sorted(directory.glob(f"*.{fmt}")):
            stem = f.stem.lower()
            if not (stem.startswith(("00_", "01_")) or any(k in stem for k in ("abstract", "intro", "conclusion"))):
                continue
            raw = f.read_text(encoding="utf-8-sig")
            if fmt == "tex":
                clean = re.sub(r"\\begin\{(?:tabular[xy*]?|equation|align|gather|multline)\*?\}.*?\\end\{(?:tabular[xy*]?|equation|align|gather|multline)\*?\}",
                               " ", strip_tex_comments(raw), flags=re.S)
                text = latex_to_text(clean)
            else:
                text = "\n".join(ln for ln in _strip_code_blocks(raw) if not ln.lstrip().startswith("|"))
            if len(hits := _FOUR_DEC_RE.findall(text)) >= threshold:
                advisories.append(
                    f"[{f.relative_to(draft_dir).as_posix()}] {len(hits)} four-decimal numbers in prose ({', '.join(hits[:4])}...); "
                    "prefer concise magnitude anchors (%, ×) in Abstract/Intro/Conclusion and keep 4-decimal tables in §5"
                )
    return advisories


_BODY_SKIP_RE = re.compile(
    r"(?:\b(?:Sec(?:tion)?|Tab(?:le)?|Fig(?:ure)?|Eq(?:uation)?|Alg(?:orithm)?|App(?:endix)?)\.?\s*\d+(?:\.\d+)*)|"
    r"(?:\b\d+(?:\.\d+)?%\s*CI\b)|(?:\bp\s*[<>=]\s*0\.\d+)|(?:`[^`]*`)"
)


def _extract_table_numbers(draft_dir: Path, fmt: str) -> set[str]:
    nums, num_re = set(), _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"*.{fmt}")):
            raw = f.read_text(encoding="utf-8-sig")
            if fmt == "tex":
                for tm in re.finditer(r"\\begin\{tabular\}.*?\\end\{tabular\}", raw, re.S):
                    nums.update(_norm_signed_num(m.group(0)) for m in num_re.finditer(tm.group(0).replace(r"\%", "%")))
                for im in re.finditer(r"\\input\{([^}]+)\}", raw):
                    name = im.group(1) if im.group(1).endswith(".tex") else f"{im.group(1)}.tex"
                    cand = draft_dir / name if (draft_dir / name).is_file() else draft_dir / "latex" / name
                    if cand.is_file():
                        nums.update(_norm_signed_num(m.group(0)) for m in num_re.finditer(cand.read_text(encoding="utf-8-sig").replace(r"\%", "%")))
            else:
                for ln in raw.splitlines():
                    if ln.lstrip().startswith("|"):
                        nums.update(_norm_signed_num(m.group(0)) for m in num_re.finditer(ln))
    return nums


def check_body_binding_coverage(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    """Scan experimental body sections (05* / *experiment*) for decimals/percentages missing from verified bindings."""
    fmt = draft_format(draft_dir, fmt)
    known: set[str] = set()
    if bindings_path is not None and bindings_path.is_file():
        try:
            row_bindings, table_bindings = normalize_bindings(json.loads(bindings_path.read_text(encoding="utf-8-sig")))
        except TypeError:
            row_bindings, table_bindings = [], []
        known.update(_norm_signed_num(str(item["display"])) for item in row_bindings if "display" in item)
        known.update(_verified_table_numbers(table_bindings, bindings_path, draft_dir))
    else:
        known = _extract_table_numbers(draft_dir, fmt)

    errors, checked = [], 0
    num_re = _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"*.{fmt}")):
            if not (f.name.startswith("05") or "experiment" in f.stem.lower()):
                continue
            rel = f.relative_to(draft_dir).as_posix()
            raw = f.read_text(encoding="utf-8-sig")
            if fmt == "tex":
                raw = re.sub(r"\\begin\{(?:tabular|equation|align|gather|multline)\*?\}.*?\\end\{(?:tabular|equation|align|gather|multline)\*?\}", " ", raw, flags=re.S)
                raw = re.sub(r"\$\$.*?\$\$|(?<!\\)\$.*?(?<!\\)\$", " ", raw, flags=re.S)
                text = _BODY_SKIP_RE.sub(" ", "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("%")).replace(r"\%", "%"))
            else:
                prose = "\n".join(ln for ln in _strip_code_blocks(raw) if not ln.lstrip().startswith("|"))
                text = _BODY_SKIP_RE.sub(" ", re.sub(r"\$\$.*?\$\$|\$[^$\n]+\$", " ", prose, flags=re.S))
            for m in num_re.finditer(text):
                checked += 1
                if _norm_signed_num(m.group(0)) not in known:
                    errors.append(f"Unbound experiment body number '{m.group(0)}' in {rel}: bind in ledger or match a table cell")
    return errors, {"body_numbers": checked}


def check_placeholder_and_format(sec_dir: Path, fmt: str = "md", *, allow_placeholders: bool = False) -> tuple[list[str], dict]:
    if not sec_dir.is_dir():
        return [f"Missing sections directory: {sec_dir}"], {"pending_markers": 0, "placeholders": 0}
    errors, pending, placeholders = [], 0, 0
    for f in sorted(sec_dir.glob(f"*.{fmt}")):
        for ln_no, ln in enumerate(_strip_code_blocks(read_section(f, for_checks=True)), start=1):
            pending += len(PENDING_MARKER_RE.findall(ln))
            if m := PLACEHOLDER_RE.search(ln):
                placeholders += 1
                if not allow_placeholders:
                    errors.append(f"[{f.name}:{ln_no}] Stray placeholder '{m.group(0)}'")
    return errors, {"pending_markers": pending, "placeholders": placeholders}


def check_section_order_and_headings(sec_dir: Path, lang: str, pure_theory: bool = False, fmt: str = "md") -> tuple[list[str], dict]:
    if not sec_dir.is_dir():
        return [f"Missing sections directory ({lang}): {sec_dir}"], {"checked_order": 0}
    files = {p.with_suffix(".md").name: p for p in sorted(sec_dir.glob(f"*.{fmt}"))}
    has_icml_pair = any(k in files for k in ("03_method.md", "04_theory.md", "03_theory.md", "04_method.md"))
    if len(files) < 8 and not has_icml_pair:
        return [], {"checked_order": 0}

    expected = PURE_THEORY_SECTIONS if pure_theory else STANDARD_METHOD_FIRST_SECTIONS
    optional = set() if pure_theory else {"04_theory.md"}
    missing = [Path(name).with_suffix(f".{fmt}").name for name in expected if name not in files and name not in optional]
    if missing:
        return [f"[{lang}] Missing required ICML sections in {sec_dir.name}: {missing}"], {"checked_order": 1}

    errors: list[str] = []
    for name in expected[3:5]:
        if name not in files:
            continue
        path = files[name]
        heading = next((ln.strip() for ln in read_section(path, for_checks=True).splitlines() if ln.strip().startswith("## ")), "")
        subject, pattern = ("Theory", r"theor|理论" + (r"|\banalysis\b|分析" if fmt == "tex" else "")) if "theory" in name else ("Method", r"method|方法")
        if not re.search(pattern, heading, flags=re.IGNORECASE):
            errors.append(f"[{lang}] {path.name} first H2 must denote {subject} (got {heading!r})")
    return errors, {"checked_order": 1}


def check_contributions_and_banned_jargon(
    sec_dir: Path, fmt: str = "md", extra_patterns: list[re.Pattern] | None = None
) -> tuple[list[str], dict]:
    if not sec_dir.is_dir():
        return [f"Missing sections directory: {sec_dir}"], {"contrib_bullets": 0}
    errors, bullets = [], 0
    intro = sec_dir / f"01_introduction.{fmt}"
    if intro.is_file():
        for ln_no, ln in enumerate(read_section(intro, for_checks=True).splitlines(), start=1):
            if re.match(r"^\s*\d+\.\s+", ln):
                bullets += 1
                if m := CONTRIB_PADDING_RE.search(re.sub(r"[*`]", "", ln)):
                    errors.append(f"[{sec_dir.name}/{intro.name}:{ln_no}] Contribution bullet contains engineering/protocol padding: '{m.group(0)}'")
    jargon = ([BANNED_JARGON_RE] if BANNED_JARGON_RE is not None else []) + (
        extra_patterns if extra_patterns is not None else _load_project_banned_jargon(sec_dir.parent)
    )
    if jargon:
        for f in sorted(sec_dir.glob(f"*.{fmt}")):
            for ln_no, ln in enumerate(_strip_code_blocks(read_section(f, for_checks=True)), start=1):
                for rx in jargon:
                    if m := rx.search(ln):
                        errors.append(f"[{sec_dir.name}/{f.name}:{ln_no}] Banned coined jargon: '{m.group(0)}'")
    return errors, {"contrib_bullets": bullets}


def compute_manuscript_digest(draft_dir: Path, en_text: str = "", zh_text: str = "", fmt: str | None = None) -> str:
    h, fmt = hashlib.sha256(), draft_format(draft_dir, fmt)
    if fmt == "tex":
        for rel, digest in section_digests(draft_dir, fmt).items():
            h.update(f"{rel}\0{digest}\n".encode("utf-8"))
        return h.hexdigest()
    for sub in ("sections_en", "sections_zh"):
        if (sdir := draft_dir / sub).is_dir():
            for f in sorted(sdir.glob("*.md")):
                h.update(f"{sub}/{f.name}\n".encode("utf-8"))
                h.update(f.read_text(encoding="utf-8-sig").replace("\r\n", "\n").encode("utf-8"))
    for tag, txt in ((b"__RENDERED_EN__\n", en_text), (b"__RENDERED_ZH__\n", zh_text)):
        h.update(tag)
        h.update(txt.replace("\r\n", "\n").encode("utf-8"))
    return h.hexdigest()


FINDING_SEVERITIES = ("critical", "major", "minor")
FINDING_TYPES = ("confirmed_flaw", "unsupported_claim", "clarification")
FINDING_STATUSES = ("unresolved", "partially_resolved", "resolved", "not_applicable")
FINDING_ORIGINS = ("inherited", "revision_regression", "previously_undetected", "newly_revealed_by_evidence", "external_standard_change")
_OPEN = ("unresolved", "partially_resolved")


def _load_audit(path: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"Missing freeze audit JSON: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON in freeze audit {path}: {exc}"
    return (data, None) if isinstance(data, dict) else (None, "Freeze audit payload must be a JSON object")


def check_audit_findings(data: dict, prior: dict | None = None) -> list[str]:
    """Validate optional ``findings``; with ``prior``, enforce re-review provenance."""
    findings = data.get("findings", [])
    if prior is not None and "findings" not in data:
        return ["Re-review audit must carry a 'findings' list (empty if none)"]
    if not isinstance(findings, list):
        return ["Freeze audit 'findings' must be a list"]
    errors, seen = [], set()
    for idx, f in enumerate(findings, start=1):
        if not isinstance(f, dict):
            errors.append(f"Finding #{idx} must be an object")
            continue
        fid = f.get("id")
        tag = f"Finding {fid or '#' + str(idx)}"
        if not isinstance(fid, str) or not fid.strip():
            errors.append(f"{tag} missing non-empty 'id'")
        elif fid in seen:
            errors.append(f"{tag} id is duplicated")
        else:
            seen.add(fid)
        for key, allowed in (("severity", FINDING_SEVERITIES), ("type", FINDING_TYPES), ("status", FINDING_STATUSES)):
            if f.get(key) not in allowed:
                errors.append(f"{tag} '{key}' must be one of {list(allowed)}, got {f.get(key)!r}")
        for key in ("evidence", "countercheck"):
            if not isinstance(f.get(key), str) or not f[key].strip():
                errors.append(f"{tag} missing non-empty '{key}'")
        if f.get("severity") in ("critical", "major") and f.get("status") in _OPEN:
            if not isinstance(f.get("resolution"), str) or not f["resolution"].strip():
                errors.append(f"{tag} is blocking and needs a 'resolution' condition")
            if data.get("verdict") == "PASS":
                errors.append(f"{tag} is an open {f.get('severity')} finding but the verdict is PASS")
        if prior is not None and f.get("origin") not in FINDING_ORIGINS:
            errors.append(f"{tag} 'origin' must be one of {list(FINDING_ORIGINS)} on a re-review")
    if prior is None:
        return errors
    if data.get("prior_manuscript_sha256") != prior.get("manuscript_sha256"):
        errors.append("Re-review 'prior_manuscript_sha256' does not match the prior audit's manuscript_sha256")
    for fid in [f.get("id") for f in prior.get("findings", []) if isinstance(f, dict) and f.get("status") in _OPEN and f.get("id")]:
        if fid not in seen:
            errors.append(f"Prior open finding {fid} is missing from the re-review; record its status instead of dropping it")
    prior_ids = {f.get("id") for f in prior.get("findings", []) if isinstance(f, dict)}
    for f in findings:
        if isinstance(f, dict) and f.get("origin") == "inherited" and f.get("id") not in prior_ids:
            errors.append(f"Finding {f.get('id')} is marked inherited but is not in the prior audit")
    return errors


def verify_freeze_audit(
    audit_json_path: Path, expected_digest: str, prior_audit_path: Path | None = None,
    draft_dir: Path | None = None, fmt: str | None = None,
) -> list[str]:
    data, err = _load_audit(audit_json_path)
    if err or data is None:
        return [err or f"Missing freeze audit JSON: {audit_json_path}"]
    errors: list[str] = []
    auditor_val = str(data.get("auditor") or "").strip()
    if not auditor_val:
        errors.append("Freeze audit must specify a non-empty 'auditor'")
    else:
        rds_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if rds_dir not in sys.path:
            sys.path.insert(0, rds_dir)
        import rds_profile as _rp
        lead_id = _rp.role_model("lead")
        if lead_id and lead_id != "lead" and auditor_val == lead_id:
            errors.append(f"Freeze audit auditor must differ from lead writer model ({lead_id!r})")
    if data.get("manuscript_sha256") != expected_digest:
        errors.append(f"Freeze audit digest mismatch: audit={data.get('manuscript_sha256')!r} != staged={expected_digest!r}")
    if data.get("verdict") != "PASS":
        errors.append(f"Freeze audit top-level verdict must be 'PASS', got {data.get('verdict')!r}")
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return errors + ["Freeze audit 'items' must be a non-empty list"]
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append(f"Freeze audit item #{idx} must be an object")
            continue
        for key in ("rule", "scope", "exact_quote", "evidence_ref", "verdict"):
            if not isinstance(item.get(key), str) or not item[key].strip():
                errors.append(f"Freeze audit item #{idx} missing non-empty '{key}'")
        if item.get("verdict") != "PASS":
            errors.append(f"Freeze audit item #{idx} ({item.get('rule', '?')}) verdict is {item.get('verdict')!r}, expected 'PASS'")
    prior = None
    if prior_audit_path is not None:
        prior, perr = _load_audit(prior_audit_path)
        if perr:
            return errors + [f"Prior audit: {perr}"]
    errors.extend(check_audit_findings(data, prior))
    if draft_dir is not None:
        errors.extend(check_review_coverage(data, prior, draft_dir, fmt))
    return errors


def section_digests(draft_dir: Path, fmt: str | None = None) -> dict[str, str]:
    """Hash raw LaTeX bytes or the legacy line-ending-normalized Markdown text."""
    fmt = draft_format(draft_dir, fmt)
    out: dict[str, str] = {}
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"*.{fmt}")):
            content = f.read_bytes() if fmt == "tex" else read_section(f).replace("\r\n", "\n").encode("utf-8")
            out[f.relative_to(draft_dir).as_posix()] = hashlib.sha256(content).hexdigest()
    return out


def changed_sections(current: dict[str, str], prior: dict[str, str]) -> list[str]:
    return sorted(k for k, v in current.items() if prior.get(k) != v)


def check_review_coverage(data: dict, prior: dict | None, draft_dir: Path, fmt: str | None = None) -> list[str]:
    """Bind the audit to exact sections; on a re-review every changed section needs an item."""
    current, recorded = section_digests(draft_dir, fmt), data.get("section_sha256")
    if prior is not None and not isinstance(recorded, dict):
        return ["Re-review audit must record 'section_sha256' (copy it from build_review_brief.py)"]
    errors: list[str] = []
    if isinstance(recorded, dict) and (stale := sorted(k for k in current if recorded.get(k) != current[k])):
        errors.append(f"Audit 'section_sha256' does not match the staged sections: {stale[:4]}")
    if isinstance(prior_sections := (prior or {}).get("section_sha256"), dict):
        scopes = " ".join(str(i.get("scope", "")) for i in data.get("items", []) if isinstance(i, dict))
        for sec in changed_sections(current, prior_sections):
            if sec not in scopes and Path(sec).stem not in scopes:
                errors.append(f"Changed section {sec} has no audit item whose 'scope' names it")
    return errors


def verify_manuscript(
    draft_dir: Path, bindings_path: Path | None = None, pure_theory: bool = False,
    require_headline_bindings: bool = False, fmt: str | None = None,
    require_body_bindings: bool = False, allow_placeholders: bool = False,
) -> tuple[list[str], dict]:
    fmt = draft_format(draft_dir, fmt)
    en_dir, zh_dir = section_dirs(draft_dir, fmt)
    has_zh = zh_dir.is_dir()

    e_ord_en, _ = check_section_order_and_headings(en_dir, "EN", pure_theory=pure_theory, fmt=fmt)
    e_ord_zh, _ = check_section_order_and_headings(zh_dir, "ZH", pure_theory=pure_theory, fmt=fmt) if has_zh else ([], {})
    e_jar_en, _ = check_contributions_and_banned_jargon(en_dir, fmt)
    e_jar_zh, _ = check_contributions_and_banned_jargon(zh_dir, fmt) if has_zh else ([], {})
    e_parity, s_parity = check_bilingual_parity(en_dir, zh_dir, fmt) if has_zh else (
        [], {"sections": len(list(en_dir.glob(f"*.{fmt}"))) if en_dir.is_dir() else 0, "display_eqs": 0, "tables": 0}
    )
    e_sym_en, s_sym_en = check_notation_table_hygiene(en_dir, fmt)
    e_sym_zh, s_sym_zh = check_notation_table_hygiene(zh_dir, fmt) if has_zh else ([], {"symbols": 0})
    e_bind, s_bind = check_ledger_bindings(draft_dir, bindings_path, fmt)
    e_alg, s_alg = check_algebraic_claims(draft_dir, bindings_path, fmt)
    e_ph_en, s_ph_en = check_placeholder_and_format(en_dir, fmt, allow_placeholders=allow_placeholders)
    e_ph_zh, s_ph_zh = check_placeholder_and_format(zh_dir, fmt, allow_placeholders=allow_placeholders) if has_zh else ([], {"pending_markers": 0})
    e_cov, s_cov = check_headline_binding_coverage(draft_dir, bindings_path, fmt) if require_headline_bindings else ([], {"headline_numbers": 0})
    e_body, s_body = check_body_binding_coverage(draft_dir, bindings_path, fmt) if require_body_bindings else ([], {"body_numbers": 0})

    errors = e_ord_en + e_ord_zh + e_jar_en + e_jar_zh + e_parity + e_sym_en + e_sym_zh + e_bind + e_alg + e_ph_en + e_ph_zh + e_cov + e_body
    advisories = check_headline_decimal_density(draft_dir, fmt)
    stats = {
        "sections": s_parity["sections"], "display_eqs": s_parity["display_eqs"], "tables": s_parity["tables"],
        "symbols": s_sym_en["symbols"] + s_sym_zh["symbols"], "bindings": s_bind["bindings"],
        "algebraic_checks": s_alg["algebraic_checks"], "pending_markers": s_ph_en["pending_markers"] + s_ph_zh["pending_markers"],
        "headline_numbers": s_cov["headline_numbers"], "body_numbers": s_body["body_numbers"],
        "advisories": advisories, "errors": len(errors),
    }
    return errors, stats


def main() -> int:
    ap = argparse.ArgumentParser(description="Tier 1 deterministic formal manuscript verifier.")
    ap.add_argument("--draft-dir", type=Path, default=None)
    ap.add_argument("--ledger-bindings", type=Path, default=None)
    ap.add_argument("--pure-theory", action="store_true")
    ap.add_argument("--markdown", action="store_true", help="Read legacy Markdown sections")
    ap.add_argument("--require-headline-bindings", action="store_true", help="Fail on unbound headline numbers in 00/01")
    ap.add_argument("--require-body-bindings", action="store_true", help="Fail on unbound experiment body numbers in 05*")
    ap.add_argument("--allow-placeholders", action="store_true", help="Draft mode: count TODO/TBD/??? without blocking")
    ap.add_argument("--results-to-tex", type=Path, default=None, help="Render a RESULTS.json into a booktabs .tex table")
    ap.add_argument("--out-tex", type=Path, default=None)
    ap.add_argument("--bindings-out", type=Path, default=None)
    ap.add_argument("--envelope-out", type=Path, default=None, help="Optional Markdown file for the computed Claim Envelope")
    ap.add_argument("--metrics", default="", help="Comma-separated metric columns")
    ap.add_argument("--lower-better", default="", help="Comma-separated lower-is-better metric names")
    ap.add_argument("--digits", type=int, default=4)
    args = ap.parse_args()

    if args.results_to_tex is not None:
        out_tex = args.out_tex or args.results_to_tex.with_name(f"auto_table_{args.results_to_tex.stem.lower()}.tex")
        metrics = [m.strip() for m in args.metrics.split(",") if m.strip()] or None
        lower = {m.strip() for m in args.lower_better.split(",") if m.strip()}
        res = render_results_latex(args.results_to_tex, out_tex, metrics=metrics, lower_better=lower,
                                   digits=args.digits, bindings_out=args.bindings_out, envelope_out=args.envelope_out)
        print(f"RESULTS_TO_TEX {'OK' if res['ok'] else 'EMPTY'} rows={res['rows']} -> {out_tex}")
        if res.get("claim_envelope"):
            print(res["claim_envelope"].rstrip())
        return 0 if res["ok"] else 1
    if args.draft_dir is None:
        ap.error("--draft-dir is required unless --results-to-tex is provided")

    errors, stats = verify_manuscript(
        args.draft_dir, args.ledger_bindings, pure_theory=args.pure_theory,
        require_headline_bindings=args.require_headline_bindings, fmt="md" if args.markdown else None,
        require_body_bindings=args.require_body_bindings, allow_placeholders=args.allow_placeholders,
    )
    print(
        f"FORMAL CHECK {'PASS' if not errors else 'FAILED'}: "
        f"sections={stats['sections']}, display_eqs={stats['display_eqs']}, tables={stats['tables']}, "
        f"symbols={stats['symbols']}, bindings={stats['bindings']}, headline_numbers={stats['headline_numbers']}, "
        f"pending={stats['pending_markers']}, errors={stats['errors']}"
    )
    for err in errors:
        print(f"  - {err}")
    for adv in stats.get("advisories") or []:
        print(f"  - Advisory: {adv}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
