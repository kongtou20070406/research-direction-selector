"""Tier 1 deterministic formal manuscript verifier (0 LLM tokens).

Verifies bilingual EN/ZH section, equation, table, and numeric parity;
checks notation tables for symbol collisions; validates JSON-ledger rounding
bindings; and flags stray unfinished placeholders (`TODO`, `TBD`, `???`).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from latex_text import binding_section_path, draft_format, latex_to_text, read_section, section_dirs, section_labels

SEPARATOR_ROW_RE = re.compile(r"^\|[\s:\-|]+\|$")
NUM_LITERAL_RE = re.compile(r"(?<![A-Za-z0-9_])[-+]?\d+(?:\.\d+)?%?")
LATEX_PARITY_NUM_RE = re.compile(r"\d+\.\d+|\d+%")
PLACEHOLDER_RE = re.compile(r"\b(?:TODO|TBD)\b|\?\?\?")
PENDING_MARKER_RE = re.compile(r"\[(?:PENDING|MATERIAL GAP)[^\]]*\]")
TEXT_WRAPPER_RE = re.compile(r"\\(?:text|mathrm|operatorname|mathbf)\{[^}]*\}")
CONTRIB_PADDING_RE = re.compile(
    r"\b(?:benchmark\s+protocol|protocol|triton|cuda\s+graph|unit\s+test|speedup)\b|"
    r"评测协议|对照协议|单元测试|硬件加速|核函数加速",
    flags=re.IGNORECASE,
)
BANNED_JARGON_RE: re.Pattern | None = None


def _load_project_banned_jargon(base_dir: Path | None) -> list[re.Pattern]:
    if base_dir is None:
        return []
    patterns: list[re.Pattern] = []
    seen: set[Path] = set()
    for root in (base_dir, base_dir / "latex", base_dir.parent, base_dir.parent.parent):
        for cfg_name in ("paper_gate.json", "paper_gate_zh.json"):
            cfg_path = root / cfg_name
            if cfg_path in seen or not cfg_path.is_file():
                continue
            seen.add(cfg_path)
            try:
                cfg = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError):
                continue
            if not isinstance(cfg, dict):
                continue
            for pat in cfg.get("banned_jargon") or []:
                if isinstance(pat, str) and pat.strip():
                    try:
                        patterns.append(re.compile(pat, flags=re.IGNORECASE))
                    except re.error:
                        continue
    return patterns


_ALGEBRAIC_BINDING_KEYS = frozenset({
    "claim", "quote", "sentence", "claim_verdict", "verdict", "polarity",
    "ci_of", "diff", "diff_order",
    "ci_low", "ci_high", "ci", "ci95", "ci_95", "ci_low_key", "ci_high_key", "ci_key",
    "baseline_value", "our_value", "baseline_key", "our_key", "claim_kind",
})


def _norm_signed_num(raw: str) -> str:
    """Preserve negative sign (`-0.12` != `+0.12`) while normalizing `+0.12` and `0.12`."""
    s = str(raw).strip().replace("−", "-")
    return s[1:] if s.startswith("+") else s


def normalize_bindings(raw: object) -> tuple[list[dict], list[tuple[str, dict]]]:
    """Normalize both row-list bindings and --results-to-tex table-dict bindings."""
    row_bindings: list[dict] = []
    table_bindings: list[tuple[str, dict]] = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                row_bindings.append(item)
        return row_bindings, table_bindings
    if isinstance(raw, dict):
        if isinstance(raw.get("bindings"), list):
            for item in raw["bindings"]:
                if isinstance(item, dict):
                    row_bindings.append(item)
        for key, val in raw.items():
            if key == "bindings" or not isinstance(val, dict):
                continue
            if isinstance(val.get("rows"), dict):
                table_bindings.append((str(key), val))
            elif "file" in val and ("display" in val or bool(_ALGEBRAIC_BINDING_KEYS & set(val))):
                row_bindings.append(val)
        return row_bindings, table_bindings
    raise TypeError(f"Bindings JSON must be a list or dict, got {type(raw).__name__}")

STANDARD_METHOD_FIRST_SECTIONS = (
    "00_abstract.md",
    "01_introduction.md",
    "02_setup.md",
    "03_method.md",
    "04_theory.md",
    "05_experiments.md",
    "06_related_work.md",
    "07_discussion_limitations.md",
    "08_appendix.md",
)
PURE_THEORY_SECTIONS = (
    "00_abstract.md",
    "01_introduction.md",
    "02_setup.md",
    "03_theory.md",
    "04_method.md",
    "05_experiments.md",
    "06_related_work.md",
    "07_discussion_limitations.md",
    "08_appendix.md",
)


def _strip_code_blocks(text: str) -> list[str]:
    lines: list[str] = []
    in_code = False
    for ln in text.splitlines():
        if ln.strip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            lines.append(ln)
    return lines


def _extract_display_equations(text: str) -> list[str]:
    lines = _strip_code_blocks(text)
    eqs: list[str] = []
    in_eq = False
    buf: list[str] = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("$$"):
            if s.endswith("$$") and len(s) > 4:
                eqs.append(s[2:-2].strip())
                continue
            if in_eq:
                tail = s[:-2].strip()
                if tail:
                    buf.append(tail)
                eqs.append("\n".join(buf).strip())
                buf = []
                in_eq = False
            else:
                head = s[2:].strip()
                if head:
                    buf.append(head)
                in_eq = True
        elif in_eq:
            buf.append(s)
    return eqs


def _normalize_equation(eq: str) -> str:
    # Normalize spacing and prose wrappers so EN/ZH equation structures match deterministically
    cleaned = TEXT_WRAPPER_RE.sub("", eq)
    cleaned = re.sub(r"\\[,;!:\s]+", "", cleaned)
    return re.sub(r"\s+", "", cleaned)


def _extract_tables(text: str, fmt: str = "md") -> list[list[list[str]]]:
    """Return tables as list of data rows (each row is a list of cell strings), skipping separator rows."""
    lines = _strip_code_blocks(text)
    tables: list[list[list[str]]] = []
    cur: list[list[str]] = []
    for ln in lines:
        s = ln.strip()
        if s.startswith("|") and s.endswith("|") and s.count("|") >= 2:
            if SEPARATOR_ROW_RE.match(s):
                continue
            parts = s[2:-2].split(" | ") if fmt == "tex" else s.strip("|").split("|")
            cells = [c.strip() for c in parts]
            cur.append(cells)
        else:
            if cur:
                tables.append(cur)
                cur = []
    if cur:
        tables.append(cur)
    return tables


def _cell_numbers(cell: str) -> list[str]:
    return sorted(NUM_LITERAL_RE.findall(cell))


def check_bilingual_parity(en_dir: Path, zh_dir: Path, fmt: str = "md") -> tuple[list[str], dict]:
    errors: list[str] = []
    if not en_dir.is_dir():
        return [f"Missing English sections directory: {en_dir}"], {"sections": 0, "display_eqs": 0, "tables": 0}
    if not zh_dir.is_dir():
        return [f"Missing Chinese sections directory: {zh_dir}"], {"sections": 0, "display_eqs": 0, "tables": 0}

    en_files = {p.name: p for p in sorted(en_dir.glob(f"*.{fmt}"))}
    zh_files = {p.name: p for p in sorted(zh_dir.glob(f"*.{fmt}"))}
    if set(en_files) != set(zh_files):
        only_en = sorted(set(en_files) - set(zh_files))
        only_zh = sorted(set(zh_files) - set(en_files))
        errors.append(f"Section file mismatch: only_en={only_en}, only_zh={only_zh}")
    if fmt == "tex" and not en_files and not zh_files:
        errors.append("No LaTeX section files found in either language")

    total_eqs = 0
    total_tables = 0
    for fname in sorted(set(en_files) & set(zh_files)):
        en_text = en_files[fname].read_text(encoding="utf-8-sig")
        zh_text = zh_files[fname].read_text(encoding="utf-8-sig")

        if fmt == "tex":
            en_labels, zh_labels = section_labels(en_text), section_labels(zh_text)
            if en_labels != zh_labels:
                errors.append(f"[{fname}] LaTeX label mismatch: only_en={sorted(en_labels - zh_labels)}, "
                              f"only_zh={sorted(zh_labels - en_labels)}")
            en_text = latex_to_text(en_text, for_checks=True)
            zh_text = latex_to_text(zh_text, for_checks=True)
            en_numbers = Counter(LATEX_PARITY_NUM_RE.findall(en_text.replace(r"\%", "%")))
            zh_numbers = Counter(LATEX_PARITY_NUM_RE.findall(zh_text.replace(r"\%", "%")))
            if en_numbers != zh_numbers:
                errors.append(f"[{fname}] LaTeX numeric multiset mismatch: "
                              f"only_en={dict(en_numbers - zh_numbers)}, only_zh={dict(zh_numbers - en_numbers)}")
            total_eqs += len(_extract_display_equations(en_text))
            total_tables += len(_extract_tables(en_text, fmt))
            continue

        en_eqs = _extract_display_equations(en_text)
        zh_eqs = _extract_display_equations(zh_text)
        total_eqs += len(en_eqs)
        if len(en_eqs) != len(zh_eqs):
            errors.append(f"[{fname}] Display equation count mismatch: EN={len(en_eqs)} vs ZH={len(zh_eqs)}")
        else:
            for idx, (e_eq, z_eq) in enumerate(zip(en_eqs, zh_eqs), start=1):
                if _normalize_equation(e_eq) != _normalize_equation(z_eq):
                    errors.append(f"[{fname}] Equation #{idx} diverges between EN and ZH")

        en_tables = _extract_tables(en_text)
        zh_tables = _extract_tables(zh_text)
        total_tables += len(en_tables)
        if len(en_tables) != len(zh_tables):
            errors.append(f"[{fname}] Table count mismatch: EN={len(en_tables)} vs ZH={len(zh_tables)}")
        else:
            for t_idx, (e_tbl, z_tbl) in enumerate(zip(en_tables, zh_tables), start=1):
                if len(e_tbl) != len(z_tbl):
                    errors.append(
                        f"[{fname}] Table #{t_idx} row count mismatch: EN={len(e_tbl)} vs ZH={len(zh_tbl)}"
                    )
                    continue
                for r_idx, (e_row, z_row) in enumerate(zip(e_tbl, z_tbl), start=1):
                    if len(e_row) != len(z_row):
                        errors.append(
                            f"[{fname}] Table #{t_idx} row #{r_idx} column count mismatch: EN={len(e_row)} vs ZH={len(z_row)}"
                        )
                        continue
                    for c_idx, (e_cell, z_cell) in enumerate(zip(e_row, z_row), start=1):
                        e_nums = _cell_numbers(e_cell)
                        z_nums = _cell_numbers(z_cell)
                        if e_nums != z_nums:
                            errors.append(
                                f"[{fname}] Table #{t_idx} row #{r_idx} col #{c_idx} numeric mismatch: EN={e_nums} vs ZH={z_nums}"
                            )

    return errors, {"sections": len(set(en_files) & set(zh_files)), "display_eqs": total_eqs, "tables": total_tables}


def check_notation_table_hygiene(sec_dir: Path, fmt: str = "md") -> tuple[list[str], dict]:
    errors: list[str] = []
    symbol_count = 0
    if not sec_dir.is_dir():
        return [f"Missing sections directory for notation check: {sec_dir}"], {"symbols": 0}

    for f in sorted(sec_dir.glob(f"*.{fmt}")):
        for t_idx, tbl in enumerate(_extract_tables(read_section(f, for_checks=True), fmt), start=1):
            if len(tbl) < 2:
                continue
            header = [h.lower() for h in tbl[0]]
            sym_col = None
            for c_idx, h in enumerate(header):
                if any(tok in h for tok in ("symbol", "notation", "符号")):
                    sym_col = c_idx
                    break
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
                    errors.append(
                        f"[{f.name}] Table #{t_idx} duplicate symbol '{sym}' (rows {seen[sym]} and {r_idx})"
                    )
                else:
                    seen[sym] = r_idx
    return errors, {"symbols": symbol_count}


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


def check_ledger_bindings(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    if bindings_path is None:
        return [], {"bindings": 0}
    if not bindings_path.is_file():
        return [f"Missing ledger bindings file: {bindings_path}"], {"bindings": 0}

    raw_bindings = json.loads(bindings_path.read_text(encoding="utf-8-sig"))
    try:
        row_bindings, table_bindings = normalize_bindings(raw_bindings)
    except TypeError:
        return [f"Bindings JSON must be a list or dict of bindings: {bindings_path}"], {"bindings": 0}

    fmt = draft_format(draft_dir, fmt)
    errors: list[str] = []
    ledger_cache: dict[Path, object] = {}
    valid_tex_parents = (("latex", "sections_en"), ("latex", "sections_zh"), ("sections_en",), ("sections_zh",))
    for idx, item in enumerate(row_bindings, start=1):
        has_std = all(k in item for k in ("file", "display", "ledger", "key"))
        has_alg_only = ("file" in item) and bool(_ALGEBRAIC_BINDING_KEYS & set(item))
        if not has_std:
            if has_alg_only and "display" not in item and "key" not in item:
                # Validated by check_algebraic_claims; still verify target/ledger file existence here.
                rel_file = item["file"]
                target_rel = binding_section_path(rel_file, fmt, draft_dir)
                if fmt == "tex" and (target_rel.parts[:-1] not in valid_tex_parents or target_rel.suffix != ".tex"):
                    errors.append(f"Binding #{idx}: expected a LaTeX section target, got {rel_file}")
                    continue
                if not (draft_dir / target_rel).is_file():
                    errors.append(f"Binding #{idx}: missing target file {draft_dir / target_rel}")
                    continue
                if "ledger" in item:
                    lref = Path(item["ledger"])
                    lfile = lref if lref.is_absolute() else (draft_dir / lref)
                    if not lfile.is_file():
                        errors.append(f"Binding #{idx}: missing ledger JSON {lfile}")
                continue
            errors.append(f"Binding #{idx}: missing required keys (file, display, ledger, key)")
            continue
        rel_file = item["file"]
        display = str(item["display"])
        ledger_ref = Path(item["ledger"])
        ledger_file = ledger_ref if ledger_ref.is_absolute() else (draft_dir / ledger_ref)
        key = str(item["key"])
        digits = int(item.get("round", 3))
        scale = float(item.get("scale", 1.0))

        target_rel = binding_section_path(rel_file, fmt, draft_dir)
        if fmt == "tex" and (target_rel.parts[:-1] not in valid_tex_parents or target_rel.suffix != ".tex"):
            errors.append(f"Binding #{idx}: expected a LaTeX section target, got {rel_file}")
            continue
        target_file = draft_dir / target_rel
        if not target_file.is_file():
            errors.append(f"Binding #{idx}: missing target file {target_file}")
            continue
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

        expected_num = f"{num_val:.0f}" if digits == 0 else f"{round(num_val, digits):.{digits}f}"
        expected = f"{expected_num}%" if display.endswith("%") else expected_num
        norm_disp = display.replace("−", "-")
        allowed_displays = {expected, f"+{expected}"} if num_val >= 0 and not expected.startswith("-") else {expected}
        if norm_disp not in allowed_displays:
            errors.append(
                f"Binding #{idx} ({rel_file}): display '{display}' != ledger '{expected}' (raw={raw_val}, scale={scale})"
            )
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
        for row in rows.values():
            if isinstance(row, dict):
                table_cells += len(row)

    return errors, {"bindings": len(row_bindings) + table_cells}


def _resolve_table_source(tbl: dict, bindings_path: Path, draft_dir: Path) -> Path | None:
    src_path = str(tbl.get("source_path") or "").strip()
    src_name = str(tbl.get("source") or "").strip()
    cands: list[Path] = []
    if src_path:
        p = Path(src_path)
        if p.is_absolute():
            cands.append(p)
        else:
            cands.extend([bindings_path.parent / p, draft_dir / p, draft_dir.parent / p])
    if src_name:
        cands.extend([bindings_path.parent / src_name, draft_dir / src_name, draft_dir.parent / src_name])
    for cand in cands:
        if cand.is_file():
            return cand
    return None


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
    if expected_sha:
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != expected_sha:
            return False, f"sha256 mismatch for '{src_label}' (recorded={expected_sha[:12]} != actual={actual_sha[:12]})"
    # Re-derive cell values from the source JSON when it parses into standard result rows.
    try:
        payload = json.loads(raw_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError) as exc:
        return False, f"invalid JSON in source '{src_label}': {exc}"
    if isinstance(payload, dict):
        src_rows = dict(extract_result_rows(payload))
        if src_rows:
            for r_label, r_cells in (tbl.get("rows") or {}).items():
                if not isinstance(r_cells, dict):
                    continue
                if r_label not in src_rows:
                    return False, f"row '{r_label}' not found in source '{src_label}'"
                src_metrics = src_rows[r_label]
                for col, cell_val in r_cells.items():
                    if col not in src_metrics:
                        return False, f"metric '{r_label}.{col}' not found in source '{src_label}'"
                    mean, std = src_metrics[col]
                    cell_str = str(cell_val).strip()
                    m_mean = re.match(r"^\s*([-+]?\d+(?:\.\d+)?)", cell_str)
                    if not m_mean:
                        return False, f"non-numeric bound cell '{r_label}.{col}'={cell_str!r}"
                    num_s = m_mean.group(1)
                    digits = len(num_s.split(".")[1]) if "." in num_s else 0
                    exp_mean = f"{mean:.0f}" if digits == 0 else f"{round(mean, digits):.{digits}f}"
                    if num_s.lstrip("+") != exp_mean:
                        return False, f"cell '{r_label}.{col}'={num_s!r} != source '{exp_mean}' (raw={mean})"
                    if std is not None and r"\pm" in cell_str:
                        m_std = re.search(r"\\pm\s*([-+]?\d+(?:\.\d+)?)", cell_str)
                        if m_std:
                            std_s = m_std.group(1)
                            s_digits = len(std_s.split(".")[1]) if "." in std_s else 0
                            exp_std = f"{std:.0f}" if s_digits == 0 else f"{round(std, s_digits):.{s_digits}f}"
                            if std_s.lstrip("+") != exp_std:
                                return False, f"cell std '{r_label}.{col}'={std_s!r} != source '{exp_std}' (raw={std})"
    return True, ""


def _verified_table_numbers(table_bindings: list[tuple[str, dict]], bindings_path: Path, draft_dir: Path) -> set[str]:
    nums: set[str] = set()
    for _, tbl in table_bindings:
        ok, _ = _verified_table_source(tbl, bindings_path, draft_dir)
        if not ok:
            continue
        for row in (tbl.get("rows") or {}).values():
            if isinstance(row, dict):
                for cell in row.values():
                    for m in _HEADLINE_NUM_RE.finditer(str(cell)):
                        nums.add(_norm_signed_num(m.group(0)))
    return nums


# Result-like numbers: decimals or percentages, optionally signed. Version strings such as GPT-4.1 or
# v2.3 are skipped because the character before the number is a word character, '.' or '-'.
_HEADLINE_NUM_RE = re.compile(r"(?<![\w.\-])[+\-−]?\d+(?:\.\d+)?%|(?<![\w.\-])[+\-−]?\d+\.\d+")
_LATEX_HEADLINE_NUM_RE = re.compile(_HEADLINE_NUM_RE.pattern, re.ASCII)


def check_headline_binding_coverage(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    """Every result-like number in the abstract and introduction must carry a ledger binding.

    `check_ledger_bindings` only verifies numbers that already have a binding; this closes the gap
    where an unbound number in the headline sections passes silently.
    """
    fmt = draft_format(draft_dir, fmt)
    bound: dict[str, set[str]] = {}
    global_bound: set[str] = set()
    if bindings_path is not None and bindings_path.is_file():
        loaded = json.loads(bindings_path.read_text(encoding="utf-8-sig"))
        try:
            row_bindings, table_bindings = normalize_bindings(loaded)
        except TypeError:
            row_bindings, table_bindings = [], []
        for item in row_bindings:
            if "file" in item and "display" in item:
                rel = binding_section_path(item["file"], fmt, draft_dir).as_posix()
                bound.setdefault(rel, set()).add(_norm_signed_num(str(item["display"])))
        global_bound.update(_verified_table_numbers(table_bindings, bindings_path, draft_dir))
    errors: list[str] = []
    checked = 0
    number_re = _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"0[01]*.{fmt}")):
            rel = f.relative_to(draft_dir).as_posix()
            text = read_section(f)
            text = text.replace(r"\%", "%") if fmt == "tex" else re.sub(r"`[^`]*`", " ", text)
            for m in number_re.finditer(text):
                checked += 1
                token = _norm_signed_num(m.group(0))
                if token not in bound.get(rel, set()) and token not in global_bound:
                    errors.append(f"Unbound headline number '{m.group(0)}' in {rel}: add a ledger binding")
    return errors, {"headline_numbers": checked}


_BODY_SKIP_RE = re.compile(
    r"(?:\b(?:Sec(?:tion)?|Tab(?:le)?|Fig(?:ure)?|Eq(?:uation)?|Alg(?:orithm)?|App(?:endix)?)\.?\s*\d+(?:\.\d+)*)|"
    r"(?:\b\d+(?:\.\d+)?%\s*CI\b)|(?:\bp\s*[<>=]\s*0\.\d+)|(?:`[^`]*`)"
)


def _extract_table_numbers(draft_dir: Path, fmt: str) -> set[str]:
    nums: set[str] = set()
    num_re = _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"*.{fmt}")):
            raw = f.read_text(encoding="utf-8-sig")
            if fmt == "tex":
                for tm in re.finditer(r"\\begin\{tabular\}.*?\\end\{tabular\}", raw, re.S):
                    for m in num_re.finditer(tm.group(0).replace(r"\%", "%")):
                        nums.add(_norm_signed_num(m.group(0)))
                for im in re.finditer(r"\\input\{([^}]+)\}", raw):
                    cand = draft_dir / (im.group(1) if im.group(1).endswith(".tex") else f"{im.group(1)}.tex")
                    if not cand.is_file():
                        cand = draft_dir / "latex" / (im.group(1) if im.group(1).endswith(".tex") else f"{im.group(1)}.tex")
                    if cand.is_file():
                        for m in num_re.finditer(cand.read_text(encoding="utf-8-sig").replace(r"\%", "%")):
                            nums.add(_norm_signed_num(m.group(0)))
            else:
                for ln in raw.splitlines():
                    if ln.lstrip().startswith("|"):
                        for m in num_re.finditer(ln):
                            nums.add(_norm_signed_num(m.group(0)))
    return nums


def check_body_binding_coverage(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    """Scan experimental body sections (05* / *experiment*) for decimals/percentages missing from verified bindings."""
    fmt = draft_format(draft_dir, fmt)
    known: set[str] = set()
    if bindings_path is not None and bindings_path.is_file():
        loaded = json.loads(bindings_path.read_text(encoding="utf-8-sig"))
        try:
            row_bindings, table_bindings = normalize_bindings(loaded)
        except TypeError:
            row_bindings, table_bindings = [], []
        for item in row_bindings:
            if "display" in item:
                known.add(_norm_signed_num(str(item["display"])))
        known.update(_verified_table_numbers(table_bindings, bindings_path, draft_dir))
    else:
        known = _extract_table_numbers(draft_dir, fmt)

    errors: list[str] = []
    checked = 0
    number_re = _LATEX_HEADLINE_NUM_RE if fmt == "tex" else _HEADLINE_NUM_RE
    for directory in section_dirs(draft_dir, fmt):
        for f in sorted(directory.glob(f"*.{fmt}")):
            if not (f.name.startswith("05") or "experiment" in f.stem.lower()):
                continue
            rel = f.relative_to(draft_dir).as_posix()
            raw = f.read_text(encoding="utf-8-sig")
            if fmt == "tex":
                raw = re.sub(r"\\begin\{(?:tabular|equation|align|gather|multline)\*?\}.*?\\end\{(?:tabular|equation|align|gather|multline)\*?\}", " ", raw, flags=re.S)
                raw = re.sub(r"\$\$.*?\$\$|(?<!\\)\$.*?(?<!\\)\$", " ", raw, flags=re.S)
                text = read_section(f).replace(r"\%", "%")
                # Remove numbers that only lived inside tables/equations
                prose_lines = [ln for ln in raw.splitlines() if not ln.lstrip().startswith("%")]
                text = _BODY_SKIP_RE.sub(" ", "\n".join(prose_lines).replace(r"\%", "%"))
            else:
                prose_lines = [ln for ln in _strip_code_blocks(raw) if not ln.lstrip().startswith("|")]
                text = re.sub(r"\$\$.*?\$\$|\$[^$\n]+\$", " ", "\n".join(prose_lines), flags=re.S)
                text = _BODY_SKIP_RE.sub(" ", text)
            for m in number_re.finditer(text):
                checked += 1
                token = _norm_signed_num(m.group(0))
                if token not in known:
                    errors.append(f"Unbound experiment body number '{m.group(0)}' in {rel}: bind in ledger or match a table cell")
    return errors, {"body_numbers": checked}


def check_placeholder_and_format(
    sec_dir: Path, fmt: str = "md", *, allow_placeholders: bool = False
) -> tuple[list[str], dict]:
    errors: list[str] = []
    pending_count = 0
    placeholder_count = 0
    if not sec_dir.is_dir():
        return [f"Missing sections directory: {sec_dir}"], {"pending_markers": 0, "placeholders": 0}

    for f in sorted(sec_dir.glob(f"*.{fmt}")):
        lines = _strip_code_blocks(read_section(f, for_checks=True))
        for ln_no, ln in enumerate(lines, start=1):
            pending_count += len(PENDING_MARKER_RE.findall(ln))
            m = PLACEHOLDER_RE.search(ln)
            if m:
                placeholder_count += 1
                if not allow_placeholders:
                    errors.append(f"[{f.name}:{ln_no}] Stray placeholder '{m.group(0)}'")
    return errors, {"pending_markers": pending_count, "placeholders": placeholder_count}


def check_section_order_and_headings(
    sec_dir: Path, lang: str, pure_theory: bool = False, fmt: str = "md"
) -> tuple[list[str], dict]:
    errors: list[str] = []
    if not sec_dir.is_dir():
        return [f"Missing sections directory ({lang}): {sec_dir}"], {"checked_order": 0}

    files = {p.with_suffix(".md").name: p for p in sorted(sec_dir.glob(f"*.{fmt}"))}
    has_icml_pair = any(
        k in files for k in ("03_method.md", "04_theory.md", "03_theory.md", "04_method.md")
    )
    if len(files) < 9 and not has_icml_pair:
        return [], {"checked_order": 0}

    expected = PURE_THEORY_SECTIONS if pure_theory else STANDARD_METHOD_FIRST_SECTIONS
    missing = [Path(name).with_suffix(f".{fmt}").name for name in expected if name not in files]
    if missing:
        errors.append(f"[{lang}] Missing required ICML sections in {sec_dir.name}: {missing}")
        return errors, {"checked_order": 1}

    def _first_h2(path: Path) -> str:
        for ln in read_section(path, for_checks=True).splitlines():
            s = ln.strip()
            if s.startswith("## "):
                return s
        return ""

    for name in expected[3:5]:
        path = files[name]
        heading = _first_h2(path)
        subject, pattern = ("Theory", r"theor|理论") if "theory" in name else ("Method", r"method|方法")
        if subject == "Theory" and fmt == "tex":
            pattern += r"|\banalysis\b|分析"
        if not re.search(pattern, heading, flags=re.IGNORECASE):
            errors.append(f"[{lang}] {path.name} first H2 must denote {subject} (got {heading!r})")
    return errors, {"checked_order": 1}


def check_contributions_and_banned_jargon(
    sec_dir: Path, fmt: str = "md", extra_patterns: list[re.Pattern] | None = None
) -> tuple[list[str], dict]:
    errors: list[str] = []
    if not sec_dir.is_dir():
        return [f"Missing sections directory: {sec_dir}"], {"contrib_bullets": 0}

    contrib_bullets = 0
    intro = sec_dir / f"01_introduction.{fmt}"
    if intro.is_file():
        for ln_no, ln in enumerate(read_section(intro, for_checks=True).splitlines(), start=1):
            if re.match(r"^\s*\d+\.\s+", ln):
                contrib_bullets += 1
                flat = re.sub(r"[*`]", "", ln)
                m = CONTRIB_PADDING_RE.search(flat)
                if m:
                    errors.append(
                        f"[{sec_dir.name}/{intro.name}:{ln_no}] Contribution bullet contains engineering/protocol padding: '{m.group(0)}'"
                    )

    jargon_patterns: list[re.Pattern] = []
    if BANNED_JARGON_RE is not None:
        jargon_patterns.append(BANNED_JARGON_RE)
    jargon_patterns.extend(
        extra_patterns if extra_patterns is not None else _load_project_banned_jargon(sec_dir.parent)
    )
    if jargon_patterns:
        for f in sorted(sec_dir.glob(f"*.{fmt}")):
            lines = _strip_code_blocks(read_section(f, for_checks=True))
            for ln_no, ln in enumerate(lines, start=1):
                for rx in jargon_patterns:
                    m = rx.search(ln)
                    if m:
                        errors.append(f"[{sec_dir.name}/{f.name}:{ln_no}] Banned coined jargon: '{m.group(0)}'")
    return errors, {"contrib_bullets": contrib_bullets}


def compute_manuscript_digest(
    draft_dir: Path, en_text: str = "", zh_text: str = "", fmt: str | None = None
) -> str:
    h = hashlib.sha256()
    fmt = draft_format(draft_dir, fmt)
    if fmt == "tex":
        for rel, digest in section_digests(draft_dir, fmt).items():
            h.update(f"{rel}\0{digest}\n".encode("utf-8"))
        return h.hexdigest()
    for sub in ("sections_en", "sections_zh"):
        sdir = draft_dir / sub
        if sdir.is_dir():
            for f in sorted(sdir.glob("*.md")):
                h.update(f"{sub}/{f.name}\n".encode("utf-8"))
                h.update(f.read_text(encoding="utf-8-sig").replace("\r\n", "\n").encode("utf-8"))
    h.update(b"__RENDERED_EN__\n")
    h.update(en_text.replace("\r\n", "\n").encode("utf-8"))
    h.update(b"__RENDERED_ZH__\n")
    h.update(zh_text.replace("\r\n", "\n").encode("utf-8"))
    return h.hexdigest()


# Review findings follow the re-review provenance contract adapted from CCFA-Skills
# (ccf-paper-reviewer/references/version-comparison.md, MIT): a re-review must say whether each
# finding is inherited, introduced by the revision, or merely noticed late.
FINDING_SEVERITIES = ("critical", "major", "minor")
FINDING_TYPES = ("confirmed_flaw", "unsupported_claim", "clarification")
FINDING_STATUSES = ("unresolved", "partially_resolved", "resolved", "not_applicable")
FINDING_ORIGINS = (
    "inherited",
    "revision_regression",
    "previously_undetected",
    "newly_revealed_by_evidence",
    "external_standard_change",
)
_OPEN = ("unresolved", "partially_resolved")


def _load_audit(path: Path) -> tuple[dict | None, str | None]:
    if not path.is_file():
        return None, f"Missing freeze audit JSON: {path}"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON in freeze audit {path}: {exc}"
    if not isinstance(data, dict):
        return None, "Freeze audit payload must be a JSON object"
    return data, None


def check_audit_findings(data: dict, prior: dict | None = None) -> list[str]:
    """Validate optional ``findings``; with ``prior``, enforce re-review provenance."""
    findings = data.get("findings", [])
    if prior is not None and "findings" not in data:
        return ["Re-review audit must carry a 'findings' list (empty if none)"]
    if not isinstance(findings, list):
        return ["Freeze audit 'findings' must be a list"]
    errors: list[str] = []
    seen: set[str] = set()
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
        blocking = f.get("severity") in ("critical", "major") and f.get("status") in _OPEN
        if blocking:
            if not isinstance(f.get("resolution"), str) or not f["resolution"].strip():
                errors.append(f"{tag} is blocking and needs a 'resolution' condition")
            if data.get("verdict") == "PASS":
                errors.append(f"{tag} is an open {f.get('severity')} finding but the verdict is PASS")
        if prior is not None and f.get("origin") not in FINDING_ORIGINS:
            errors.append(f"{tag} 'origin' must be one of {list(FINDING_ORIGINS)} on a re-review")
    if prior is None:
        return errors

    if data.get("prior_manuscript_sha256") != prior.get("manuscript_sha256"):
        errors.append(
            "Re-review 'prior_manuscript_sha256' does not match the prior audit's manuscript_sha256"
        )
    prior_open = [
        f.get("id") for f in prior.get("findings", [])
        if isinstance(f, dict) and f.get("status") in _OPEN and f.get("id")
    ]
    for fid in prior_open:
        if fid not in seen:
            errors.append(f"Prior open finding {fid} is missing from the re-review; record its status instead of dropping it")
    prior_ids = {f.get("id") for f in prior.get("findings", []) if isinstance(f, dict)}
    for f in findings:
        if isinstance(f, dict) and f.get("origin") == "inherited" and f.get("id") not in prior_ids:
            errors.append(f"Finding {f.get('id')} is marked inherited but is not in the prior audit")
    return errors


def verify_freeze_audit(
    audit_json_path: Path,
    expected_digest: str,
    prior_audit_path: Path | None = None,
    draft_dir: Path | None = None,
    fmt: str | None = None,
) -> list[str]:
    if not audit_json_path.is_file():
        return [f"Missing freeze audit JSON: {audit_json_path}"]
    try:
        data = json.loads(audit_json_path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        return [f"Invalid JSON in freeze audit {audit_json_path}: {exc}"]
    if not isinstance(data, dict):
        return ["Freeze audit payload must be a JSON object"]

    errors: list[str] = []
    auditor_val = str(data.get("auditor") or "").strip()
    if not auditor_val:
        errors.append("Freeze audit must specify a non-empty 'auditor'")
    else:
        _rds_dir = str(Path(__file__).resolve().parents[3] / "scripts")
        if _rds_dir not in sys.path:
            sys.path.insert(0, _rds_dir)
        import rds_profile as _rp
        lead_id = _rp.role_model("lead")
        if lead_id and lead_id != "lead" and auditor_val == lead_id:
            errors.append(f"Freeze audit auditor must differ from lead writer model ({lead_id!r})")
    if data.get("manuscript_sha256") != expected_digest:
        errors.append(
            f"Freeze audit digest mismatch: audit={data.get('manuscript_sha256')!r} != staged={expected_digest!r}"
        )
    if data.get("verdict") != "PASS":
        errors.append(f"Freeze audit top-level verdict must be 'PASS', got {data.get('verdict')!r}")

    items = data.get("items")
    if not isinstance(items, list) or not items:
        errors.append("Freeze audit 'items' must be a non-empty list")
        return errors

    required_fields = ("rule", "scope", "exact_quote", "evidence_ref", "verdict")
    for idx, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            errors.append(f"Freeze audit item #{idx} must be an object")
            continue
        for key in required_fields:
            val = item.get(key)
            if not isinstance(val, str) or not val.strip():
                errors.append(f"Freeze audit item #{idx} missing non-empty '{key}'")
        if item.get("verdict") != "PASS":
            errors.append(
                f"Freeze audit item #{idx} ({item.get('rule', '?')}) verdict is {item.get('verdict')!r}, expected 'PASS'"
            )
    prior = None
    if prior_audit_path is not None:
        prior, err = _load_audit(prior_audit_path)
        if err:
            return errors + [f"Prior audit: {err}"]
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
    """Bind the audit to exact sections; on a re-review every changed section needs an item.

    Unchanged sections keep their earlier review, so a re-review only has to read what changed
    (see build_review_brief.py). This is what lets later freezes skip the full manuscript.
    """
    current = section_digests(draft_dir, fmt)
    recorded = data.get("section_sha256")
    if prior is not None and not isinstance(recorded, dict):
        return ["Re-review audit must record 'section_sha256' (copy it from build_review_brief.py)"]
    errors: list[str] = []
    if isinstance(recorded, dict):
        stale = sorted(k for k in current if recorded.get(k) != current[k])
        if stale:
            errors.append(f"Audit 'section_sha256' does not match the staged sections: {stale[:4]}")
    prior_sections = (prior or {}).get("section_sha256")
    if isinstance(prior_sections, dict):
        scopes = " ".join(str(i.get("scope", "")) for i in data.get("items", []) if isinstance(i, dict))
        for sec in changed_sections(current, prior_sections):
            if sec not in scopes and Path(sec).stem not in scopes:
                errors.append(f"Changed section {sec} has no audit item whose 'scope' names it")
    return errors


_ALG_ABBREV_RE = re.compile(r"\b(?:et\s+al|e\.g|i\.e|vs|Figs?|Tabs?|Eqs?|Secs?|App|Refs?)\.", re.I)
_INTENSIFIER_EN = (
    r"(?:(?:significantly|markedly|substantially|clearly|strictly|consistently|"
    r"reliably|much|far|measurably|notably|decisively)\s+)"
)
_PASSIVE_COMP_EN_RE = re.compile(
    r"\b(?:is|are|was|were)\s+" + _INTENSIFIER_EN + r"{0,2}"
    r"(?:outperformed|surpassed|beaten|exceeded|dominated)\s+by\b",
    re.I,
)
_COMP_PRED_EN_RE = re.compile(
    r"\b(?:"
    r"statistically\s+significant(?:ly)?|"
    + _INTENSIFIER_EN + r"{0,2}(?:outperforms?|surpasses?|beats?|dominates?|exceeds?)|"
    r"significantly\s+(?:improves?|reduces?|lowers?|cuts?)|"
    r"(?:is|are|remains?|proves?)\s+" + _INTENSIFIER_EN + r"{0,2}"
    r"(?:better|stronger|faster|more\s+accurate|more\s+reliable|lower[- ]error)\s+than"
    r")\b",
    re.I,
)
_COMP_PRED_ZH_RE = re.compile(
    r"(?:显著|明显|全面|稳定)?(?:优于|超越|领先|胜过)|"
    r"(?:显著(?:提升|超过|降低|减少|改善))"
)
_SELF_OBJ_EN_RE = re.compile(
    r"^\s*(?:over\s+|against\s+|than\s+)?(?:our\b|ours\b|us\b|this\s+(?:model|method|approach|paper|work|estimator|system)\b)",
    re.I,
)
_RIVAL_SUBJ_EN_RE = re.compile(
    r"\b(?:baseline|rival|competitor|prior\s+(?:work|method|model)|existing\s+(?:method|model))s?\b",
    re.I,
)
_SELF_SUBJ_EN_RE = re.compile(
    r"\b(?:our|ours|we|this\s+(?:model|method|approach|paper|work|estimator|system))\b",
    re.I,
)
_SELF_OBJ_ZH_RE = re.compile(r"^\s*(?:本文|本方法|本模型|我们)")
_RIVAL_SUBJ_ZH_RE = re.compile(r"(?:基线|现有方法|已有方法|对手|对比方法)")
_SELF_SUBJ_ZH_RE = re.compile(r"(?:本文|本方法|本模型|我们)")
_NEG_PREFIX_EN_RE = re.compile(
    r"\b(?:not|never|neither|no|nor|without|cannot|can't|fails?\s+to|failed\s+to|did\s+not|does\s+not|do\s+not)\b\s*"
    r"(?:[A-Za-z\-]+\s+){0,3}$",
    re.I,
)
_NEG_PREFIX_ZH_RE = re.compile(r"(?:不|未|没|并未|未能|并不|无法|没有)[^，。；！？\n]{0,6}$")
_NULL_CI_RE = re.compile(
    r"\b(?:(?:confidence\s+interval|ci)\s+(?:includes?|crosses?|spans?|contains?)\s+zero)\b|"
    r"置信区间(?:包含零|跨零|含零)",
    re.I,
)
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


def _split_claim_sentences(text: str) -> list[str]:
    safe = re.sub(r"(?<=\d)\.(?=\d)", "\x01", text)
    safe = _ALG_ABBREV_RE.sub(lambda m: m.group(0).replace(".", "\x01"), safe)
    out: list[str] = []
    start = 0
    for m in re.finditer(r"(?<=[。！？])[”’」』）\)\]]*\s*|(?<=[.!?])[\"'”’\)\]]*(?:\s+|$)|\n\s*\n", safe):
        seg = text[start : m.start()].strip()
        if seg:
            out.append(seg)
        start = m.end()
    tail = text[start:].strip()
    if tail:
        out.append(tail)
    return out


def _classify_prose_polarity(sentence: str) -> tuple[str | None, str]:
    """Return `(polarity, matched_phrase)` where polarity is `'superior'`, `'inferior'`, `'null'`, or `None`."""
    # Check passive constructions (`X is outperformed by Y`) first: agent `Y` is the winner (inverted polarity).
    for m in _PASSIVE_COMP_EN_RE.finditer(sentence):
        prefix = sentence[max(0, m.start() - 64) : m.start()]
        clause = re.split(r"[,;，；:：]", prefix)[-1]
        if _NEG_PREFIX_EN_RE.search(clause):
            continue
        suffix = sentence[m.end() : m.end() + 48]
        if _SELF_OBJ_EN_RE.search(suffix) or (
            _RIVAL_SUBJ_EN_RE.search(clause) and not _SELF_SUBJ_EN_RE.search(clause)
        ):
            return "superior", m.group(0)
        return "inferior", m.group(0)

    for m in _COMP_PRED_EN_RE.finditer(sentence):
        prefix = sentence[max(0, m.start() - 64) : m.start()]
        clause = re.split(r"[,;，；:：]", prefix)[-1]
        if _NEG_PREFIX_EN_RE.search(clause):
            continue
        suffix = sentence[m.end() : m.end() + 48]
        if _SELF_OBJ_EN_RE.search(suffix) or (
            _RIVAL_SUBJ_EN_RE.search(clause) and not _SELF_SUBJ_EN_RE.search(clause)
        ):
            return "inferior", m.group(0)
        return "superior", m.group(0)

    for m in _COMP_PRED_ZH_RE.finditer(sentence):
        prefix = sentence[max(0, m.start() - 32) : m.start()]
        clause = re.split(r"[,;，；:：]", prefix)[-1]
        if _NEG_PREFIX_ZH_RE.search(clause):
            continue
        suffix = sentence[m.end() : m.end() + 24]
        if _SELF_OBJ_ZH_RE.search(suffix) or (
            _RIVAL_SUBJ_ZH_RE.search(clause) and not _SELF_SUBJ_ZH_RE.search(clause)
        ):
            return "inferior", m.group(0)
        return "superior", m.group(0)

    m_null = _NULL_CI_RE.search(sentence)
    if m_null:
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
        elif isinstance(cval, dict):
            sub = _extract_ci_from_obj(cval)
            if sub is not None:
                return sub
    return None


def _resolve_parent_dict(ledger_obj: object, dotted_key: str) -> dict | None:
    if not dotted_key:
        return ledger_obj if isinstance(ledger_obj, dict) else None
    try:
        target = _resolve_json_key(ledger_obj, dotted_key)
        if isinstance(target, dict):
            return target
    except KeyError:
        pass
    if "." in dotted_key:
        parent_key = dotted_key.rsplit(".", 1)[0]
        try:
            parent = _resolve_json_key(ledger_obj, parent_key)
            if isinstance(parent, dict):
                return parent
        except KeyError:
            return None
    return ledger_obj if isinstance(ledger_obj, dict) else None


def _is_lower_better(item: dict, parent: dict | None) -> bool:
    for src in (item, parent or {}):
        if src.get("lower_better") is True:
            return True
        if src.get("lower_better") is False:
            return False
        direction = str(src.get("direction") or "").strip().lower()
        if direction in {"lower", "min", "minimize", "down", "decrease", "error", "loss", "latency"}:
            return True
        if direction in {"higher", "max", "maximize", "up", "increase"}:
            return False
    return False


def _extract_ci_semantics(item: dict, parent: dict | None) -> tuple[str | None, str | None]:
    """Return `(ci_of, diff_order)` where `ci_of` in `{'diff','absolute',None}` and `diff_order` in `{'ours_minus_base','base_minus_ours',None}`."""
    ci_of: str | None = None
    diff_order: str | None = None
    for src in (item, parent or {}):
        raw_of = str(src.get("ci_of") or "").strip().lower()
        if raw_of in {"diff", "paired_diff", "difference"}:
            ci_of = "diff"
            break
        if raw_of in {"absolute", "metric", "point"}:
            ci_of = "absolute"
            break
    for src in (item, parent or {}):
        d_cand = src.get("diff") if isinstance(src.get("diff"), str) else src.get("diff_order")
        raw_d = str(d_cand or "").strip().lower()
        if raw_d in {"ours_minus_base", "ours-base", "ours_minus_baseline"}:
            diff_order = "ours_minus_base"
            ci_of = ci_of or "diff"
            break
        if raw_d in {"base_minus_ours", "base-ours", "baseline_minus_ours"}:
            diff_order = "base_minus_ours"
            ci_of = ci_of or "diff"
            break
    return ci_of, diff_order


def _declared_claim_verdict(item: dict) -> str | None:
    for k in ("claim_verdict", "verdict", "polarity"):
        v = str(item.get(k) or "").strip().lower()
        if v in _TYPED_VERDICTS:
            return v
    raw_claim = str(item.get("claim") or "").strip().lower()
    if raw_claim in _TYPED_VERDICTS:
        return raw_claim
    return None


def _verify_ci_against_sentences(
    rel_file: str,
    sentences: list[str],
    ci_low: float,
    ci_high: float,
    *,
    lower_better: bool,
    ci_of: str | None = None,
    diff_order: str | None = None,
    declared_verdict: str | None = None,
) -> list[str]:
    errs: list[str] = []
    if ci_low > ci_high:
        return [f"Algebraic CI error in {rel_file}: inverted 95% CI [{ci_low}, {ci_high}] (ci_low > ci_high)"]
    if ci_of == "absolute" and declared_verdict is None:
        return []

    crosses_zero = ci_low <= 0.0 <= ci_high
    flip = (diff_order == "ours_minus_base" and lower_better) or (
        diff_order == "base_minus_ours" and not lower_better
    )
    eff_low, eff_high = (-ci_high, -ci_low) if flip else (ci_low, ci_high)
    has_diff_sign = (ci_of == "diff") and (diff_order in {"ours_minus_base", "base_minus_ours"})

    if declared_verdict is not None:
        if declared_verdict == "superior":
            if crosses_zero:
                errs.append(
                    f"Algebraic CI contradiction in {rel_file}: declared 'superior' claim contradicts "
                    f"95% CI [{ci_low}, {ci_high}] crossing zero"
                )
            elif has_diff_sign and eff_high < 0.0:
                errs.append(
                    f"Algebraic CI sign contradiction in {rel_file}: declared 'superior' claim contradicts "
                    f"paired diff 95% CI [{ci_low}, {ci_high}] (diff={diff_order}, "
                    f"direction={'lower' if lower_better else 'higher'} => ours is worse than baseline)"
                )
        elif declared_verdict == "null":
            if not crosses_zero:
                errs.append(
                    f"Algebraic CI contradiction in {rel_file}: declared 'null' claim contradicts "
                    f"95% CI [{ci_low}, {ci_high}] excluding zero"
                )
        elif declared_verdict == "inferior":
            if crosses_zero:
                errs.append(
                    f"Algebraic CI contradiction in {rel_file}: declared 'inferior' claim contradicts "
                    f"95% CI [{ci_low}, {ci_high}] crossing zero"
                )
            elif has_diff_sign and eff_low > 0.0:
                errs.append(
                    f"Algebraic CI sign contradiction in {rel_file}: declared 'inferior' claim contradicts "
                    f"paired diff 95% CI [{ci_low}, {ci_high}] (ours is better than baseline)"
                )
        return errs

    for sent in sentences:
        polarity, hit = _classify_prose_polarity(sent)
        claims_zero_ci = bool(_NULL_CI_RE.search(sent))
        if crosses_zero and polarity == "superior":
            errs.append(
                f"Algebraic CI contradiction in {rel_file}: sentence claims directional superiority ({hit!r}) "
                f"while bound 95% CI [{ci_low}, {ci_high}] crosses zero"
            )
        elif not crosses_zero and claims_zero_ci:
            errs.append(
                f"Algebraic CI contradiction in {rel_file}: sentence states CI includes zero while bound 95% CI "
                f"[{ci_low}, {ci_high}] excludes zero"
            )
        elif not crosses_zero and has_diff_sign:
            if polarity == "superior" and eff_high < 0.0:
                errs.append(
                    f"Algebraic CI sign contradiction in {rel_file}: superiority claim ({hit!r}) contradicts "
                    f"{'lower' if lower_better else 'higher'}-is-better diff ({diff_order}) 95% CI "
                    f"[{ci_low}, {ci_high}] (ours is worse than baseline)"
                )
            elif polarity == "inferior" and eff_low > 0.0:
                errs.append(
                    f"Algebraic CI sign contradiction in {rel_file}: inferiority claim ({hit!r}) contradicts "
                    f"paired diff 95% CI [{ci_low}, {ci_high}] (ours is better than baseline)"
                )
    return errs


def _verify_ratio_against_sentences(
    rel_file: str,
    sentences: list[str],
    baseline_val: float,
    our_val: float,
    item: dict,
    *,
    lower_better: bool,
) -> list[str]:
    errs: list[str] = []
    explicit_kind = str(item.get("claim_kind") or "").strip().lower()
    tol_override = float(item["tol"]) if "tol" in item else None

    def _check_val(raw_num: str, expected: float, suffix: str, label: str) -> None:
        clean_num = raw_num.lstrip("+").replace("−", "-")
        claimed = float(clean_num)
        digits = len(clean_num.split(".")[1]) if "." in clean_num else 0
        tol = tol_override if tol_override is not None else max(0.55 * (10.0 ** (-digits)), 1e-6)
        if abs(claimed - expected) > tol:
            errs.append(
                f"Algebraic {label} mismatch in {rel_file}: claimed '{raw_num}{suffix}' != derived "
                f"{expected:.{digits}f}{suffix} (baseline={baseline_val}, ours={our_val}, tol={tol:.4g})"
            )

    matched_any = False
    for sent in sentences:
        for rx in _SAVING_PCT_PATTERNS:
            for m in rx.finditer(sent):
                if abs(baseline_val) <= 1e-15:
                    errs.append(f"Algebraic saving error in {rel_file}: zero baseline_value={baseline_val}")
                    continue
                matched_any = True
                exp_pct = (baseline_val - our_val) / abs(baseline_val) * 100.0
                _check_val(m.group(1), exp_pct, "%", "saving")
        for rx in _GAIN_PCT_PATTERNS:
            for m in rx.finditer(sent):
                if abs(baseline_val) <= 1e-15:
                    errs.append(f"Algebraic gain error in {rel_file}: zero baseline_value={baseline_val}")
                    continue
                matched_any = True
                exp_pct = (our_val - baseline_val) / abs(baseline_val) * 100.0
                _check_val(m.group(1), exp_pct, "%", "gain")
        for rx in _THROUGHPUT_X_PATTERNS:
            for m in rx.finditer(sent):
                if abs(baseline_val) <= 1e-15:
                    errs.append(f"Algebraic throughput ratio error in {rel_file}: zero baseline_value={baseline_val}")
                    continue
                matched_any = True
                _check_val(m.group(1), our_val / baseline_val, "x", "speedup")
        for rx in _SPEEDUP_X_PATTERNS:
            for m in rx.finditer(sent):
                denom = baseline_val if explicit_kind == "throughput_speedup" else our_val
                numer = our_val if explicit_kind == "throughput_speedup" else baseline_val
                if abs(denom) <= 1e-15:
                    errs.append(f"Algebraic speedup ratio error in {rel_file}: zero denominator={denom}")
                    continue
                matched_any = True
                _check_val(m.group(1), numer / denom, "x", "speedup")

    if not matched_any and explicit_kind and "display" in item:
        disp = str(item["display"]).strip()
        m_num = re.match(r"^([+\-−]?\d+(?:\.\d+)?)(%|x)?$", disp, re.I)
        if m_num:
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


def check_algebraic_claims(
    draft_dir: Path, bindings_path: Path | None, fmt: str | None = None
) -> tuple[list[str], dict]:
    """Verify algebraic consistency between prose claims and bound CIs / baseline-vs-ours ratios."""
    if bindings_path is None or not bindings_path.is_file():
        return [], {"algebraic_checks": 0}
    try:
        raw_bindings = json.loads(bindings_path.read_text(encoding="utf-8-sig"))
        row_bindings, table_bindings = normalize_bindings(raw_bindings)
    except (OSError, ValueError, TypeError):
        return [], {"algebraic_checks": 0}

    fmt = draft_format(draft_dir, fmt)
    errors: list[str] = []
    ledger_cache: dict[Path, object] = {}
    checked = 0

    def _load_ledger(lref_str: str) -> object | None:
        lref = Path(lref_str)
        cands = [lref] if lref.is_absolute() else [draft_dir / lref, bindings_path.parent / lref]
        for lf in cands:
            if lf.is_file():
                if lf not in ledger_cache:
                    ledger_cache[lf] = json.loads(lf.read_text(encoding="utf-8-sig"))
                return ledger_cache[lf]
        return None

    # Pair separate ci_low / ci_high row bindings targeting the same file and ledger metric prefix.
    paired_ci_groups: dict[tuple[str, str, str], dict[str, object]] = {}
    for item in row_bindings:
        if "file" not in item or "key" not in item or "ledger" not in item:
            continue
        k_str = str(item["key"])
        leaf = k_str.rsplit(".", 1)[-1]
        prefix = k_str.rsplit(".", 1)[0] if "." in k_str else ""
        if leaf in {"ci_low", "ci_high", "ci95_low", "ci95_high"}:
            grp = paired_ci_groups.setdefault((str(item["file"]), str(item["ledger"]), prefix), {"displays": []})
            lobj = _load_ledger(str(item["ledger"]))
            if lobj is not None:
                try:
                    val = float(_resolve_json_key(lobj, k_str)) * float(item.get("scale", 1.0))
                    grp["low" if "low" in leaf else "high"] = val
                    grp["parent"] = _resolve_parent_dict(lobj, k_str)
                    grp["item"] = item
                    if "display" in item:
                        grp["displays"].append(str(item["display"]))
                except (KeyError, TypeError, ValueError):
                    pass

    for idx, item in enumerate(row_bindings, start=1):
        if "file" not in item:
            continue
        rel_file = str(item["file"])
        target_rel = binding_section_path(rel_file, fmt, draft_dir)
        target_file = draft_dir / target_rel
        if not target_file.is_file():
            continue
        doc_text = read_section(target_file).replace(r"\%", "%") if fmt == "tex" else read_section(target_file)
        all_sents = _split_claim_sentences(doc_text)

        declared_verdict = _declared_claim_verdict(item)
        raw_claim_field = item.get("claim")
        explicit_quote = item.get("quote") or item.get("sentence") or (
            raw_claim_field
            if isinstance(raw_claim_field, str) and raw_claim_field.strip().lower() not in _TYPED_VERDICTS
            else None
        )
        if isinstance(explicit_quote, str) and explicit_quote.strip():
            claim_q = explicit_quote.strip()
            if claim_q not in doc_text:
                errors.append(f"Binding #{idx}: bound claim {claim_q!r} not found in {rel_file}")
                continue
            target_sents = [s for s in all_sents if claim_q in s] or [claim_q]
        elif "display" in item:
            disp_s = str(item["display"])
            target_sents = [s for s in all_sents if disp_s in s]
        else:
            target_sents = all_sents

        lobj = _load_ledger(str(item["ledger"])) if "ledger" in item else None
        key_str = str(item.get("key") or "")
        parent_dict = _resolve_parent_dict(lobj, key_str) if lobj is not None else None
        ci_meta_dict = parent_dict

        # 1. Extract CI if bound directly, via key, or on parent object (skip raw ci_low/ci_high leaf rows handled in pairs).
        leaf = key_str.rsplit(".", 1)[-1] if key_str else ""
        ci_pair = _extract_ci_from_obj(item)
        if ci_pair is None and lobj is not None:
            if "ci_low_key" in item and "ci_high_key" in item:
                try:
                    ci_pair = (
                        float(_resolve_json_key(lobj, str(item["ci_low_key"]))),
                        float(_resolve_json_key(lobj, str(item["ci_high_key"]))),
                    )
                    ci_meta_dict = _resolve_parent_dict(lobj, str(item["ci_low_key"]))
                except (KeyError, TypeError, ValueError) as exc:
                    errors.append(f"Binding #{idx}: failed resolving CI keys: {exc}")
            elif "ci_key" in item:
                try:
                    cobj = _resolve_json_key(lobj, str(item["ci_key"]))
                    if isinstance(cobj, (list, tuple)) and len(cobj) == 2:
                        ci_pair = (float(cobj[0]), float(cobj[1]))
                        ci_meta_dict = _resolve_parent_dict(lobj, str(item["ci_key"]))
                    else:
                        ci_pair = _extract_ci_from_obj(cobj)
                        if isinstance(cobj, dict):
                            ci_meta_dict = cobj
                except (KeyError, TypeError, ValueError) as exc:
                    errors.append(f"Binding #{idx}: failed resolving ci_key: {exc}")
            elif leaf not in {"ci_low", "ci_high", "ci95_low", "ci95_high"} and parent_dict is not None:
                ci_pair = _extract_ci_from_obj(parent_dict)

        lower_better = _is_lower_better(item, ci_meta_dict)
        ci_of, diff_order = _extract_ci_semantics(item, ci_meta_dict)

        if ci_pair is not None and (target_sents or declared_verdict is not None):
            checked += 1
            errors.extend(
                _verify_ci_against_sentences(
                    rel_file,
                    target_sents,
                    ci_pair[0],
                    ci_pair[1],
                    lower_better=lower_better,
                    ci_of=ci_of,
                    diff_order=diff_order,
                    declared_verdict=declared_verdict,
                )
            )

        # 2. Extract baseline_value & our_value if bound directly, via keys, or on parent dict.
        b_val: float | None = None
        o_val: float | None = None
        if "baseline_value" in item and "our_value" in item:
            b_val, o_val = float(item["baseline_value"]), float(item["our_value"])
        elif lobj is not None and "baseline_key" in item and "our_key" in item:
            try:
                b_val = float(_resolve_json_key(lobj, str(item["baseline_key"])))
                o_val = float(_resolve_json_key(lobj, str(item["our_key"])))
            except (KeyError, TypeError, ValueError) as exc:
                errors.append(f"Binding #{idx}: failed resolving baseline_key/our_key: {exc}")
        elif isinstance(parent_dict, dict) and "baseline_value" in parent_dict and "our_value" in parent_dict:
            b_val, o_val = float(parent_dict["baseline_value"]), float(parent_dict["our_value"])

        if b_val is not None and o_val is not None and (target_sents or "claim_kind" in item):
            checked += 1
            ratio_scopes = (
                [explicit_quote.strip()]
                if isinstance(explicit_quote, str) and explicit_quote.strip()
                else target_sents
            )
            errors.extend(
                _verify_ratio_against_sentences(
                    rel_file, ratio_scopes, b_val, o_val, item, lower_better=lower_better
                )
            )

    for (rel_file, _, _), grp in paired_ci_groups.items():
        if "low" in grp and "high" in grp:
            target_rel = binding_section_path(rel_file, fmt, draft_dir)
            target_file = draft_dir / target_rel
            if not target_file.is_file():
                continue
            doc_text = read_section(target_file).replace(r"\%", "%") if fmt == "tex" else read_section(target_file)
            all_sents = _split_claim_sentences(doc_text)
            disps = list(grp.get("displays") or [])
            sents = [s for s in all_sents if any(d in s for d in disps)] if disps else all_sents
            grp_item = grp.get("item") if isinstance(grp.get("item"), dict) else {}
            grp_parent = grp.get("parent") if isinstance(grp.get("parent"), dict) else None
            ci_of, diff_order = _extract_ci_semantics(grp_item, grp_parent)
            if sents:
                checked += 1
                errors.extend(
                    _verify_ci_against_sentences(
                        rel_file,
                        sents,
                        float(grp["low"]),
                        float(grp["high"]),
                        lower_better=_is_lower_better(grp_item, grp_parent),
                        ci_of=ci_of,
                        diff_order=diff_order,
                        declared_verdict=_declared_claim_verdict(grp_item),
                    )
                )

    # Also check table_bindings whose source RESULTS.json carries top-level CI metadata.
    for _, tbl in table_bindings:
        cand = _resolve_table_source(tbl, bindings_path, draft_dir)
        if cand is None:
            continue
        try:
            payload = json.loads(cand.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        top_ci = _extract_ci_from_obj(payload)
        if top_ci is not None:
            pdict = payload if isinstance(payload, dict) else None
            lower_b = _is_lower_better(tbl, pdict)
            ci_of, diff_order = _extract_ci_semantics(tbl, pdict)
            for directory in section_dirs(draft_dir, fmt):
                for sec_f in sorted(directory.glob(f"*.{fmt}")):
                    rel = sec_f.relative_to(draft_dir).as_posix()
                    txt = read_section(sec_f).replace(r"\%", "%") if fmt == "tex" else read_section(sec_f)
                    checked += 1
                    errors.extend(
                        _verify_ci_against_sentences(
                            rel,
                            _split_claim_sentences(txt),
                            top_ci[0],
                            top_ci[1],
                            lower_better=lower_b,
                            ci_of=ci_of,
                            diff_order=diff_order,
                        )
                    )

    # Deduplicate while preserving deterministic order.
    dedup_errors = list(dict.fromkeys(errors))
    return dedup_errors, {"algebraic_checks": checked}


def verify_manuscript(
    draft_dir: Path,
    bindings_path: Path | None = None,
    pure_theory: bool = False,
    require_headline_bindings: bool = False,
    fmt: str | None = None,
    require_body_bindings: bool = False,
    allow_placeholders: bool = False,
) -> tuple[list[str], dict]:
    fmt = draft_format(draft_dir, fmt)
    en_dir, zh_dir = section_dirs(draft_dir, fmt)
    has_zh = zh_dir.is_dir()

    e_ord_en, _ = check_section_order_and_headings(en_dir, "EN", pure_theory=pure_theory, fmt=fmt)
    e_ord_zh, _ = check_section_order_and_headings(zh_dir, "ZH", pure_theory=pure_theory, fmt=fmt) if has_zh else ([], {})
    e_jar_en, _ = check_contributions_and_banned_jargon(en_dir, fmt)
    e_jar_zh, _ = check_contributions_and_banned_jargon(zh_dir, fmt) if has_zh else ([], {})
    if has_zh:
        e_parity, s_parity = check_bilingual_parity(en_dir, zh_dir, fmt)
    else:
        en_files = sorted(en_dir.glob(f"*.{fmt}")) if en_dir.is_dir() else []
        e_parity, s_parity = [], {"sections": len(en_files), "display_eqs": 0, "tables": 0}
    e_sym_en, s_sym_en = check_notation_table_hygiene(en_dir, fmt)
    e_sym_zh, s_sym_zh = check_notation_table_hygiene(zh_dir, fmt) if has_zh else ([], {"symbols": 0})
    e_bind, s_bind = check_ledger_bindings(draft_dir, bindings_path, fmt)
    e_alg, s_alg = check_algebraic_claims(draft_dir, bindings_path, fmt)
    e_ph_en, s_ph_en = check_placeholder_and_format(en_dir, fmt, allow_placeholders=allow_placeholders)
    e_ph_zh, s_ph_zh = check_placeholder_and_format(zh_dir, fmt, allow_placeholders=allow_placeholders) if has_zh else ([], {"pending_markers": 0})
    e_cov, s_cov = (
        check_headline_binding_coverage(draft_dir, bindings_path, fmt)
        if require_headline_bindings
        else ([], {"headline_numbers": 0})
    )
    e_body, s_body = (
        check_body_binding_coverage(draft_dir, bindings_path, fmt)
        if require_body_bindings
        else ([], {"body_numbers": 0})
    )

    errors = (
        e_ord_en
        + e_ord_zh
        + e_jar_en
        + e_jar_zh
        + e_parity
        + e_sym_en
        + e_sym_zh
        + e_bind
        + e_alg
        + e_ph_en
        + e_ph_zh
        + e_cov
        + e_body
    )
    stats = {
        "sections": s_parity["sections"],
        "display_eqs": s_parity["display_eqs"],
        "tables": s_parity["tables"],
        "symbols": s_sym_en["symbols"] + s_sym_zh["symbols"],
        "bindings": s_bind["bindings"],
        "algebraic_checks": s_alg["algebraic_checks"],
        "pending_markers": s_ph_en["pending_markers"] + s_ph_zh["pending_markers"],
        "headline_numbers": s_cov["headline_numbers"],
        "body_numbers": s_body["body_numbers"],
        "errors": len(errors),
    }
    return errors, stats


def _stat_pair(val) -> tuple[float, float | None] | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val), None
    if isinstance(val, dict):
        mean = val.get("mean")
        if isinstance(mean, (int, float)) and not isinstance(mean, bool):
            std = val.get("std")
            return float(mean), (float(std) if isinstance(std, (int, float)) and not isinstance(std, bool) else None)
    if isinstance(val, list) and val and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
        xs = [float(x) for x in val]
        mean = sum(xs) / len(xs)
        std = (sum((x - mean) ** 2 for x in xs) / len(xs)) ** 0.5 if len(xs) > 1 else None
        return mean, std
    return None


def extract_result_rows(payload: dict) -> list[tuple[str, dict[str, tuple[float, float | None]]]]:
    """Extract (row_label, {metric: (mean, std_or_none)}) from common RESULTS.json layouts."""
    rows: list[tuple[str, dict[str, tuple[float, float | None]]]] = []
    if isinstance(payload.get("rows"), list):
        for idx, item in enumerate(payload["rows"]):
            if not isinstance(item, dict):
                continue
            label = str(item.get("name") or item.get("method") or item.get("arm") or f"row_{idx + 1}")
            metrics = {k: pair for k, v in item.items()
                       if k not in ("name", "method", "arm") and (pair := _stat_pair(v)) is not None}
            if metrics:
                rows.append((label, metrics))
        return rows

    container = None
    for key in ("evaluations", "planners", "results", "summary"):
        if isinstance(payload.get(key), dict) and payload[key]:
            container = payload[key]
            break
    if container is None:
        container = payload

    for key, val in container.items():
        if not isinstance(val, dict) or key.endswith("seeds"):
            continue
        metrics = {k: pair for k, v in val.items()
                   if not str(k).endswith("seeds") and (pair := _stat_pair(v)) is not None}
        if metrics:
            rows.append((str(key), metrics))
    return rows


def format_claim_envelope(
    rows: list[tuple[str, dict[str, tuple[float, float | None]]]],
    cols: list[str],
    lower_better: set[str] = frozenset(),
    *,
    digits: int = 4,
    source_name: str = "RESULTS.json",
) -> str:
    """Compute a 0-token Claim Envelope (`Claim == Evidence` ceiling) across table columns."""
    out = [f"# Claim Envelope (`{source_name}` — pitch up to this ceiling, never above or below)"]
    for col in cols:
        scored = [(lbl, m[col][0], m[col][1]) for lbl, m in rows if col in m]
        if len(scored) < 2:
            continue
        scored.sort(key=lambda x: x[1], reverse=(col not in lower_better))
        win_lbl, win_v, win_sd = scored[0]
        run_lbl, run_v, _ = scored[1]
        arrow = "↓" if col in lower_better else "↑"
        delta = (run_v - win_v) if col in lower_better else (win_v - run_v)
        ratio = ""
        if win_v > 0 and run_v > 0:
            r_val = (run_v / win_v) if col in lower_better else (win_v / run_v)
            if r_val >= 1.15:
                ratio = f", {r_val:.2f}x"
        sd_s = f" ± {win_sd:.{digits}f}" if win_sd is not None else ""
        out.append(
            f"- `{col}` ({arrow}): **{win_lbl}** `{win_v:.{digits}f}{sd_s}` vs `{run_lbl}` `{run_v:.{digits}f}` "
            f"(margin `+{delta:.{digits}f}`{ratio})"
        )
    return "\n".join(out) + "\n"


def render_results_latex(
    results_path: Path,
    out_tex: Path,
    *,
    metrics: list[str] | None = None,
    lower_better: set[str] = frozenset(),
    digits: int = 4,
    bindings_out: Path | None = None,
    envelope_out: Path | None = None,
) -> dict:
    """Render a booktabs LaTeX table fragment from RESULTS.json and optionally record SHA bindings."""
    import hashlib

    raw_bytes = results_path.read_bytes()
    sha = hashlib.sha256(raw_bytes).hexdigest()
    payload = json.loads(raw_bytes.decode("utf-8-sig"))
    rows = extract_result_rows(payload)
    if not rows:
        return {"ok": False, "rows": 0, "sha256": sha}

    cols = list(metrics) if metrics else []
    if not cols:
        seen: list[str] = []
        for _, m in rows:
            for k in m:
                if k not in seen:
                    seen.append(k)
        cols = seen[:8]

    best: dict[str, float] = {}
    for col in cols:
        vals = [m[col][0] for _, m in rows if col in m]
        if vals:
            best[col] = min(vals) if col in lower_better else max(vals)

    tex_esc = lambda s: str(s).replace("_", r"\_").replace("%", r"\%")
    lines = [
        f"% AUTO-GENERATED from {results_path.name} (sha256:{sha[:12]}) — do not hand-edit",
        r"\begin{tabular}{l" + "c" * len(cols) + "}",
        r"\toprule",
        "Method & " + " & ".join(tex_esc(c) for c in cols) + r" \\",
        r"\midrule",
    ]
    bound_rows: dict[str, dict[str, str]] = {}
    for label, m in rows:
        cells = []
        bound_rows[label] = {}
        for col in cols:
            if col not in m:
                cells.append("--")
                continue
            mean, std = m[col]
            txt = f"{mean:.{digits}f}"
            if std is not None:
                txt = f"{txt} \\pm {std:.{digits}f}"
            bound_rows[label][col] = txt
            if col in best and abs(mean - best[col]) <= 10 ** (-(digits + 1)):
                cell = rf"\textbf{{{txt}}}" if std is None else rf"$\mathbf{{{txt}}}$"
            else:
                cell = txt if std is None else f"${txt}$"
            cells.append(cell)
        lines.append(f"{tex_esc(label)} & " + " & ".join(cells) + r" \\")
    lines.extend([r"\bottomrule", r"\end{tabular}", ""])
    out_tex.parent.mkdir(parents=True, exist_ok=True)
    out_tex.write_text("\n".join(lines), encoding="utf-8")

    if bindings_out is not None:
        existing_raw = json.loads(bindings_out.read_text(encoding="utf-8-sig")) if bindings_out.is_file() else {}
        if isinstance(existing_raw, list):
            existing: dict = {"bindings": existing_raw}
        elif isinstance(existing_raw, dict):
            existing = existing_raw
        else:
            existing = {}
        import os
        try:
            rel_source = os.path.relpath(results_path.resolve(), bindings_out.resolve().parent).replace("\\", "/")
        except ValueError:
            rel_source = results_path.resolve().as_posix()
        existing[out_tex.stem] = {
            "source": results_path.name,
            "source_path": rel_source,
            "sha256": sha,
            "rows": bound_rows,
        }
        bindings_out.parent.mkdir(parents=True, exist_ok=True)
        bindings_out.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    envelope_md = format_claim_envelope(
        rows, cols, lower_better, digits=digits, source_name=results_path.name
    )
    if envelope_out is not None:
        envelope_out.parent.mkdir(parents=True, exist_ok=True)
        envelope_out.write_text(envelope_md, encoding="utf-8")

    return {
        "ok": True,
        "rows": len(rows),
        "cols": cols,
        "sha256": sha,
        "out": out_tex,
        "claim_envelope": envelope_md,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Tier 1 deterministic formal manuscript verifier.")
    ap.add_argument("--draft-dir", type=Path, default=None)
    ap.add_argument("--ledger-bindings", type=Path, default=None)
    ap.add_argument("--pure-theory", action="store_true")
    ap.add_argument("--markdown", action="store_true", help="Read legacy Markdown sections")
    ap.add_argument(
        "--require-headline-bindings",
        action="store_true",
        help="Fail on any decimal or percentage in sections 00/01 (EN and ZH) without a ledger binding.",
    )
    ap.add_argument(
        "--require-body-bindings",
        action="store_true",
        help="Fail on any decimal or percentage in experiment body sections (05*) missing from tables and bindings.",
    )
    ap.add_argument(
        "--allow-placeholders",
        action="store_true",
        help="Draft mode: count TODO/TBD/??? placeholders without blocking (disabled in freeze/--no-sorry).",
    )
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
        res = render_results_latex(
            args.results_to_tex, out_tex, metrics=metrics, lower_better=lower,
            digits=args.digits, bindings_out=args.bindings_out, envelope_out=args.envelope_out,
        )
        print(f"RESULTS_TO_TEX {'OK' if res['ok'] else 'EMPTY'} rows={res['rows']} -> {out_tex}")
        if res.get("claim_envelope"):
            print(res["claim_envelope"].rstrip())
        return 0 if res["ok"] else 1
    if args.draft_dir is None:
        ap.error("--draft-dir is required unless --results-to-tex is provided")

    errors, stats = verify_manuscript(
        args.draft_dir,
        args.ledger_bindings,
        pure_theory=args.pure_theory,
        require_headline_bindings=args.require_headline_bindings,
        fmt="md" if args.markdown else None,
        require_body_bindings=args.require_body_bindings,
        allow_placeholders=args.allow_placeholders,
    )
    status = "PASS" if not errors else "FAILED"
    print(
        f"FORMAL CHECK {status}: "
        f"sections={stats['sections']}, display_eqs={stats['display_eqs']}, tables={stats['tables']}, "
        f"symbols={stats['symbols']}, bindings={stats['bindings']}, headline_numbers={stats['headline_numbers']}, "
        f"pending={stats['pending_markers']}, "
        f"errors={stats['errors']}"
    )
    for err in errors:
        print(f"  - {err}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
