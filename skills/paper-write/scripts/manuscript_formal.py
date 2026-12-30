"""Unified Tier 1 formal manuscript & theory verifier (0 LLM tokens).

Consolidates RESULTS.json -> booktabs LaTeX rendering, algebraic CI/ratio verification,
cross-file symbol collision detection, and Lean 4 sorry/axiom + Python AST code_ref
verification into one cohesive module.
"""

from __future__ import annotations

import argparse
import ast
import json
import math
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
RG_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
for _p in (str(HERE), str(RG_SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import latex_text  # noqa: E402
import paper_narrative_checks as _pnc  # noqa: E402

_NUM_RE = re.compile(r"[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?", re.I)
_RATIO_RE = re.compile(r"(?<![A-Za-z0-9_.x×])(\d+(?:\.\d+)?)\s*(?:(?:x|×)(?!(?:\s*\d)|[A-Za-z0-9_])|times\b|倍)", re.I)
_EQ_ENV_RE = re.compile(r"\\begin\{(equation|align|gather|multline)\*?\}(.*?)\\end\{\1\*?\}", re.S)
_TABLE_ENV_RE = re.compile(r"\\begin\{tabular\*?\}.*?\\end\{tabular\*?\}", re.S)
_SYM_DEF_RE = re.compile(r"\\(?:newcommand|renewcommand|DeclareMathOperator)\*?\{\s*(\\[A-Za-z]+)\s*\}")
_STD_LAYOUT_MACROS = frozenset({
    "\\arraystretch", "\\baselinestretch", "\\tabcolsep", "\\extrarowheight", "\\doublerulesep",
    "\\columnsep", "\\fboxsep", "\\fboxrule", "\\parskip", "\\parindent",
    "\\floatsep", "\\textfloatsep", "\\intextsep", "\\abovecaptionskip", "\\belowcaptionskip",
    "\\topfraction", "\\bottomfraction", "\\textfraction", "\\floatpagefraction",
})
_THEOREM_RE = re.compile(r"\\begin\{(theorem|lemma|proposition|corollary|definition)\}(.*?)\\end\{\1\}", re.S)
_PENDING_RE = re.compile(r"\b(?:TODO|TBD|FIXME)\b|\?\?\?|待补|待填")
_STRONG_WIN_RE = re.compile(
    r"\b(?:significantly\s+(?:outperforms?|improves?|beats?|reduces?)|strictly\s+better|consistently\s+beats?)\b|显著(?:优于|提升|降低)",
    re.I,
)
_NULL_RE = re.compile(
    r"\b(?:within\s+noise|no\s+significant|indistinguishable|ties?|null\s+effect|overlaps?\s+zero)\b|分不出|无显著|噪声",
    re.I,
)


def _load_lean_scanner():
    for mod, fn in (("symbolic_checks", "scan_lean_file"), ("formal_lib.lean_scan", "scan_lean_file")):
        try: return getattr(__import__(mod, fromlist=[fn]), fn)
        except ImportError: pass
    return None

def _tex_escape(s: str) -> str: return str(s).replace("_", r"\_").replace("%", r"\%").replace("&", r"\&")

def render_results_latex(
    results_path: Path, out_tex: Path, *, metrics: list[str] | None = None, lower_better: set[str] | None = None,
    digits: int = 4, bindings_out: Path | None = None, envelope_out: Path | None = None,
) -> dict:
    """Render RESULTS.json rows into a deterministic booktabs .tex table + Claim Envelope."""
    data = json.loads(results_path.read_text(encoding="utf-8-sig"))
    rows_raw = data.get("rows") if isinstance(data, dict) else (data if isinstance(data, list) else None)
    if rows_raw is None and isinstance(data, dict):
        rows_raw = [{"method": k, **(v if isinstance(v, dict) else {"value": v})} for k, v in data.items() if not k.startswith("_")]
    rows = [r for r in (rows_raw or []) if isinstance(r, dict)]
    if not rows: return {"ok": False, "rows": 0, "claim_envelope": ""}
    lower = lower_better or set()
    if not metrics:
        skip = {"method", "name", "model", "label", "seed", "seeds", "n", "notes"}
        metrics = [k for k in rows[0].keys() if k not in skip and not k.endswith(("_ci", "_ci95", "_std", "_lo", "_hi"))]

    def _val(row: dict, m: str) -> float | None:
        v = row.get(m); v = v.get("mean", v.get("value")) if isinstance(v, dict) else v
        try: return float(v)
        except (TypeError, ValueError): return None

    best = {m: (min(vals) if m in lower else max(vals)) for m in metrics if (vals := [x for x in (_val(r, m) for r in rows) if x is not None and math.isfinite(x)])}
    arrow_down, arrow_up = "$\\downarrow$", "$\\uparrow$"
    hdr = "Method & " + " & ".join(f"{_tex_escape(m)} ({arrow_down if m in lower else arrow_up})" for m in metrics) + r" \\"
    body, bindings, envelope_lines = [], [], ["# Claim Envelope (auto-computed from RESULTS.json)"]
    for r in rows:
        name = str(r.get("method") or r.get("name") or r.get("model") or "—")
        cells = [_tex_escape(name)]
        for m in metrics:
            if (v := _val(r, m)) is None: cells.append("—"); continue
            fmt, raw_m = f"{v:.{digits}f}", r.get(m)
            ci = r.get(f"{m}_ci95") or (raw_m.get("ci95") if isinstance(raw_m, dict) else None)
            fmt_cell = fmt
            if isinstance(ci, list) and len(ci) == 2:
                try:
                    lo, hi = float(ci[0]), float(ci[1]); fmt_cell = f"{fmt} [{lo:.{digits}f}, {hi:.{digits}f}]"
                    if lo <= 0.0 <= hi: envelope_lines.append(f"- NULL/CROSS-ZERO: {name} · {m}={fmt} CI95=[{lo:.{digits}f}, {hi:.{digits}f}] (do not claim significant gain)")
                except (TypeError, ValueError): pass
            if m in best and abs(v - best[m]) <= 1e-12: fmt_cell = f"\\textbf{{{fmt_cell}}}"
            cells.append(fmt_cell); bindings.append({"method": name, "metric": m, "value": v, "formatted": fmt, "ci95": ci})
        body.append(" & ".join(cells) + r" \\")
    tex = "\n".join([
        "% Auto-generated by manuscript_formal.py — do not hand-edit numbers",
        f"\\begin{{tabular}}{{l{'r' * len(metrics)}}}", "\\toprule", hdr, "\\midrule", *body, "\\bottomrule", "\\end{tabular}", "",
    ])
    out_tex.parent.mkdir(parents=True, exist_ok=True); out_tex.write_text(tex, encoding="utf-8", newline="\n")
    if bindings_out: bindings_out.parent.mkdir(parents=True, exist_ok=True); bindings_out.write_text(json.dumps(bindings, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    env_txt = "\n".join(envelope_lines) + "\n"
    if envelope_out: envelope_out.parent.mkdir(parents=True, exist_ok=True); envelope_out.write_text(env_txt, encoding="utf-8")
    return {"ok": True, "rows": len(rows), "metrics": metrics, "claim_envelope": env_txt}


def check_algebraic_claims(text: str, bindings: list[dict]) -> list[str]:
    """Catch prose overclaims that contradict cross-zero 95% CIs, numeric values, or ratios."""
    errors, clean_txt = [], latex_text.latex_to_text(latex_text.strip_tex_comments(text))
    sents = [s for s in re.split(r"(?<=[.!?。！？])\s+|\n+", clean_txt) if s.strip()]
    clause_re = r"(?:(?<!\bvs)\.(?!\d)|[;!?\n。！？；,]|\\\\|\b(?:and|while|whereas)\b|(?<![A-Za-z0-9_])(?=[A-Za-z][A-Za-z0-9_]{1,20}\s*(?:=|:|\bis\b\s*[-+]?\d)))"
    clauses = [c for c in re.split(clause_re, clean_txt, flags=re.I) if c.strip()]
    for b in bindings:
        if not isinstance(b, dict): continue
        ci, val, method, metric = b.get("ci95"), b.get("value"), str(b.get("method") or b.get("model") or "").strip(), str(b.get("metric") or "").strip()
        if ci is not None:
            if not isinstance(ci, list) or len(ci) != 2 or any(isinstance(x, bool) for x in ci):
                errors.append(f"Invalid bindings schema: {method or '?'}/{metric or '?'} ci95 must be a 2-element numeric list"); continue
            try: lo, hi = float(ci[0]), float(ci[1])
            except (TypeError, ValueError): errors.append(f"Invalid bindings schema: {method or '?'}/{metric or '?'} ci95 contains non-numeric bound"); continue
            if not (math.isfinite(lo) and math.isfinite(hi)): errors.append(f"Invalid bindings schema: {method or '?'}/{metric or '?'} ci95 contains non-finite bound"); continue
            if lo > hi: errors.append(f"Invalid bindings schema: {method or '?'}/{metric or '?'} ci95 has inverted bounds [{lo}, {hi}]"); continue
            if lo <= 0.0 <= hi and method:
                for s in sents:
                    if method.lower() in s.lower() and (not metric or metric.lower() in s.lower()) and _STRONG_WIN_RE.search(s) and not _NULL_RE.search(s):
                        errors.append(f"Algebraic CI contradiction: {method}/{metric} has cross-zero CI [{lo}, {hi}] but prose claims significance: {s[:110]}")
        if val is not None and not isinstance(val, bool) and str(val).strip() != "" and (method or metric):
            val_s = str(val).strip()
            matched_clauses = [
                c for c in clauses
                if (not method or re.search(rf"(?<![a-z0-9_]){re.escape(method.lower())}(?![a-z0-9_])", c.lower()))
                and (not metric or re.search(rf"(?<![a-z0-9_]){re.escape(metric.lower())}(?![a-z0-9_])", c.lower()))
            ]
            if matched_clauses:
                _ref_strip = lambda s: re.sub(r"\b(?:Table|Fig\.?|Figure|Section|Sec\.?|Eq\.?|Equation)\s+\d+|\b95%", "", s, flags=re.I)
                num_cl = [c for c in matched_clauses if latex_text.extract_numeric_tokens(_ref_strip(c))]
                if num_cl and not any(latex_text.match_numeric_token_in_text(val_s, c) for c in num_cl):
                    errors.append(f"Binding value mismatch: {method or '?'}/{metric or '?'} expects {val_s} but prose states: {num_cl[0][:110]}")
        if isinstance(raw_ratio := b.get("ratio"), (int, float)) and not isinstance(raw_ratio, bool) and method:
            if not math.isfinite(expected := float(raw_ratio)):
                errors.append(f"Invalid bindings schema: {method}/{metric or '?'} ratio is non-finite"); continue
            for s in sents:
                if method.lower() in s.lower():
                    for m in _RATIO_RE.finditer(s):
                        if expected > 0 and abs((claimed := float(m.group(1))) - expected) / expected > 0.15:
                            errors.append(f"Ratio mismatch for {method}: prose claims {claimed}x vs binding {expected:.2f}x")
    return errors


def _load_paper_cfg(paper_dir: Path) -> dict:
    return latex_text.read_paper_gate_cfg(paper_dir)


def _active_formal_tex_sources(paper_dir: Path, cfg: dict | None = None) -> list[tuple[Path, Path, str]]:
    """Load active single-language .tex sources using the shared selector (excluding backups/archives/inactive ZH)."""
    conf = _load_paper_cfg(paper_dir) if cfg is None else cfg
    return latex_text.select_active_tex_files(
        paper_dir,
        patterns=conf.get("sources") or ["**/*.tex"],
        main_tex=str(conf.get("main_tex") or conf.get("main") or ""),
    )


def _norm_sources(paper_dir: Path, sources=None, cfg: dict | None = None) -> list[tuple[Path, Path, str]]:
    if sources is None:
        return _active_formal_tex_sources(paper_dir, cfg)
    rr = paper_dir.resolve()
    out: list[tuple[Path, Path, str]] = []
    for it in sources:
        if isinstance(it, (tuple, list)):
            out.append((Path(it[0]), Path(it[1]), str(it[2])))
        elif isinstance(it, Path):
            rel = it.resolve().relative_to(rr) if it.resolve().is_relative_to(rr) else Path(it.name)
            out.append((rel, it, it.read_text(encoding="utf-8-sig", errors="replace")))
        else:
            out.append((Path(it.rel), Path(it.path), str(it.text)))
    return out


def _symbol_allowset(cfg: dict) -> set[str]:
    return {t for x in (cfg.get("symbol_collision_allow") or []) if (s := str(x).strip()) for t in (s, s.lstrip("\\"))}


_LEN_DEF_RE = re.compile(
    r"\b(?:length|context(?:\s+length)?|sequence\s+length|horizon|window(?:\s+size)?|depth|layers?|"
    r"steps?|count|dimension|channels?|size)\s+\$([A-Z])\s*(?:\$|\{|\\in|=|[,;.)])",
    re.I,
)
_LEN_SUB_QUAL_RE = re.compile(
    r"^(?:\\(?:text|mathrm|mathit)\{)?(?:train|test|eval|max|min|eff|in|out|ctx|seq|win|pad|buf|syn|ext|pre|loc)\}?",
    re.I,
)
_APPENDIX_SPLIT_RE = re.compile(r"\\appendix\b|\\begin\{appendices\}")
_TABLE_BLOCK_RE = re.compile(r"\\begin\{table\*?\}.*?\\end\{table\*?\}", re.S)


def check_index_and_symbol_roles(active_srcs: list[tuple[Path, Path, str]], cfg: dict | None = None) -> list[str]:
    """Advisory checks for 1-vs-0 index-origin drift and length/count symbol reuse as metric column headers."""
    allow, warnings, main_chunks, ta_chunks, tab_blocks = _symbol_allowset(cfg or {}), [], [], [], []
    body_map, app_rels, main_cuts = _pnc._collect_appendix_state([(r.as_posix(), raw) for r, _, raw in active_srcs])
    has_in, seq_app = any(re.search(r"\\(?:input|include)\s*\{", latex_text.strip_tex_comments(raw)) for _, _, raw in active_srcs), False
    for rel_p, _, raw in active_srcs:
        txt, rk = latex_text.strip_tex_comments(raw), _pnc._norm_rel_tex(rel_p.as_posix())
        tabs = _TABLE_BLOCK_RE.findall(txt); tab_blocks.extend(tabs)
        if rk in app_rels or (not has_in and seq_app): ta_chunks.append(txt); continue
        if m_app := _APPENDIX_SPLIT_RE.search(txt): main_part, app_part, seq_app = txt[: m_app.start()], txt[m_app.start() :], True
        elif rk in main_cuts: bm = body_map.get(rk, txt); main_part, app_part, seq_app = bm[: main_cuts[rk]], bm[main_cuts[rk] :], True
        else: main_part, app_part = txt, ""
        main_chunks.append(_TABLE_BLOCK_RE.sub(" ", main_part)); ta_chunks.extend([*tabs, app_part])
    main_prose, tabs_app = "\n".join(main_chunks), "\n".join(ta_chunks)
    for var in ("t", "k", "n", r"\ell"):
        if var in allow or var.lstrip("\\") in allow: continue
        ev = re.escape(var)
        if (re.search(rf"(?<![A-Za-z_]){ev}\s*\{{?=\}}?\s*1\s*(?:,\s*(?:\\dots|\\ldots|\.\.\.|2)|\\dots|\\ldots|\.\.)", main_prose)
                and not re.search(rf"(?<![A-Za-z_]){ev}\s*\{{?=\}}?\s*0(?![.\d])", main_prose)
                and re.search(rf"(?<![A-Za-z_]){ev}\s*\{{?=\}}?\s*0(?![.\d])", tabs_app)):
            warnings.append(f"INDEX-ORIGIN-DRIFT: index '{var}' uses 1-based ({var}=1..) in main prose but switches to {var}=0 in tables/appendix")
    len_syms = {m.group(1) for m in _LEN_DEF_RE.finditer(main_prose)} - allow
    if len_syms and tab_blocks:
        hits: dict[str, set[str]] = defaultdict(set)
        for tb in tab_blocks:
            hdr = m.group(1) if (m := re.search(r"\\toprule(.*?)\\midrule", tb, re.S)) else tb.split(r"\\", 1)[0]
            for cell in hdr.split("&"):
                for sym in len_syms:
                    for sm in re.finditer(rf"\${sym}_\{{\s*([^{{}}]+)\s*\}}\$", cell):
                        sub = sm.group(1).strip()
                        if not _LEN_SUB_QUAL_RE.match(sub) and (re.search(r"\\(?:up|down)arrow|[↑↓]", cell) or re.fullmatch(r"\d{2,}", sub)):
                            hits[sym].add(f"${sym}_{{{sub}}}$")
        for sym, cols in sorted(hits.items()):
            warnings.append(f"SYMBOL-ROLE-COLLISION: length/count symbol '{sym}' reused as metric column header {', '.join(sorted(cols)[:4])} (exempt via symbol_collision_allow)")
    return warnings


def _ast_has_symbol(tree: ast.AST, dotted: str) -> bool:
    parts = [p.strip() for p in dotted.split(".") if p.strip()]
    if not parts: return False
    if len(parts) == 1:
        return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == parts[0] for n in ast.walk(tree))
    scope_nodes: list[ast.AST] = list(getattr(tree, "body", ()))
    for idx, part in enumerate(parts):
        matches = [n for n in scope_nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == part]
        if not matches: return False
        if idx == len(parts) - 1: return True
        scope_nodes = [child for node in matches for child in getattr(node, "body", ())]
    return False


def check_theory_and_symbols(
    paper_dir: Path, *, lean_paths: list[Path] | None = None, code_refs: list[str] | None = None, no_sorry: bool = False, sources=None,
) -> list[str]:
    """Check cross-file macro collisions, unproved theorem stubs, Lean sorry/axioms, and AST code_ref bindings."""
    errors, cfg, defs = [], _load_paper_cfg(paper_dir), defaultdict(list)
    allow_syms = _symbol_allowset(cfg)
    for rel_p, _, raw in _norm_sources(paper_dir, sources, cfg):
        txt, rel = latex_text.strip_tex_comments(raw), rel_p.as_posix()
        for m in _SYM_DEF_RE.finditer(txt): defs[m.group(1)].append(rel)
        if no_sorry and re.search(r"\\text\{TODO\}|proof\s+omitted\s+tbd", txt, re.I): errors.append(f"Unfinished proof stub in {rel}")
    for sym, locs in sorted(defs.items()):
        if len(set(locs)) > 1 and sym not in _STD_LAYOUT_MACROS and sym not in allow_syms and sym.lstrip("\\") not in allow_syms:
            errors.append(f"Cross-file macro collision for {sym}: {', '.join(sorted(set(locs)))}")
    scanner = _load_lean_scanner()
    lean_entries = [lp for lp in (lean_paths or sorted(paper_dir.rglob("*.lean"))) if lp.is_file()]
    if lean_entries:
        sym_mod = None
        try:
            import symbolic_checks as _sc_mod
            sym_mod = _sc_mod
        except Exception:
            sym_mod = None
        if sym_mod is not None and hasattr(sym_mod, "audit_lean_cone"):
            roots = [paper_dir, paper_dir.parent, paper_dir.parent / "proofs", paper_dir.parent.parent / "proofs"]
            cone = sym_mod.audit_lean_cone(lean_entries, search_roots=roots, mode=("paper" if no_sorry else "solve"))
            for h in cone["hits"]:
                if no_sorry or h.get("kind") != "sorry":
                    errors.append(f"Lean {h.get('kind')} in {Path(h['file']).name}:{h.get('line')}: {h.get('token')}")
        else:
            for lp in lean_entries:
                if scanner is not None:
                    for h in scanner(lp):
                        if no_sorry or h.get("kind") != "sorry":
                            errors.append(f"Lean {h.get('kind')} in {lp.name}:{h.get('line')}: {h.get('token')}")
                elif no_sorry and re.search(r"\bsorry\b", lp.read_text(encoding="utf-8-sig", errors="replace")):
                    errors.append(f"Lean sorry in {lp.name}")
    for ref in (code_refs or []):
        if "::" not in ref: continue
        fpath, sym = ref.split("::", 1)
        p = Path(fpath) if Path(fpath).is_absolute() else (paper_dir / fpath)
        if not p.is_file(): errors.append(f"Missing code_ref file: {ref}"); continue
        try: tree = ast.parse(p.read_text(encoding="utf-8-sig"))
        except SyntaxError as exc: errors.append(f"SyntaxError in code_ref {ref}: {exc}"); continue
        if not _ast_has_symbol(tree, sym): errors.append(f"Missing symbol in code_ref: {ref}")
    return errors


_PROV_SKIP_DIRS = frozenset({"node_modules", "venv", ".venv", "env", "site-packages", "__pycache__", ".gate_cache", ".git"})


def _check_json_cis(node, file_label: str, trail: str, errors: list[str], warnings: list[str]) -> int:
    """Recursively verify ci95/ci intervals: lo <= hi and lo <= point <= hi (honoring `ci_of`)."""
    checked = 0
    if isinstance(node, dict):
        ci = node.get("ci95") if "ci95" in node else node.get("ci")
        if isinstance(ci, list) and len(ci) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in ci):
            lo, hi = float(ci[0]), float(ci[1])
            checked += 1
            if not (math.isfinite(lo) and math.isfinite(hi)):
                errors.append(f"PROV-CI-NONFINITE {file_label}::{trail}: non-finite CI [{lo}, {hi}]")
            else:
                if lo > hi + 1e-9:
                    errors.append(f"PROV-CI-INVERTED {file_label}::{trail}: inverted CI [{lo}, {hi}]")
                ci_of = node.get("ci_of")
                if isinstance(ci_of, str) and ci_of.strip():
                    target_key = ci_of.strip()
                    val = node.get(target_key)
                    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
                        errors.append(f"PROV-CI-OF-MISSING {file_label}::{trail}: ci_of={target_key!r} missing or non-numeric")
                    else:
                        pt = float(val)
                        if pt < lo - 1e-6 or pt > hi + 1e-6:
                            msg = f"PROV-POINT-OUTSIDE-CI {file_label}::{trail}.{target_key}={pt} outside CI [{lo}, {hi}]"
                            n_eff = node.get("n_models", node.get("n", 99))
                            (warnings if isinstance(n_eff, (int, float)) and not isinstance(n_eff, bool) and n_eff <= 10 else errors).append(msg)
                else:
                    for pk in ("point", "mean", "value", "tau_b", "point_tau_b", "acc", "rmse"):
                        val = node.get(pk)
                        if isinstance(val, (int, float)) and not isinstance(val, bool):
                            pt = float(val)
                            if not math.isfinite(pt):
                                errors.append(f"PROV-CI-NONFINITE {file_label}::{trail}.{pk}={pt}")
                            elif pt < lo - 1e-6 or pt > hi + 1e-6:
                                msg = f"PROV-POINT-OUTSIDE-CI {file_label}::{trail}.{pk}={pt} outside CI [{lo}, {hi}]"
                                n_eff = node.get("n_models", node.get("n", 99))
                                (warnings if isinstance(n_eff, (int, float)) and not isinstance(n_eff, bool) and n_eff <= 10 else errors).append(msg)
                            break
        for k, v in node.items():
            checked += _check_json_cis(v, file_label, f"{trail}.{k}" if trail else str(k), errors, warnings)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            checked += _check_json_cis(v, file_label, f"{trail}[{i}]", errors, warnings)
    return checked


def _resolve_json_path(obj: object, dotted: str) -> tuple[bool, object]:
    cur: object = obj
    for part in (p for p in re.split(r"\.|\[(\d+)\]", dotted) if p is not None and p != ""):
        if isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if 0 <= idx < len(cur):
                cur = cur[idx]
                continue
            return False, None
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
            continue
        return False, None
    return True, cur


_FMT_WRAP_RE = re.compile(r"\\(?:textbf|mathbf|mathrm|mathit|underline|emph|text)\s*\{([^{}]*)\}")
_FMT_PM_RE = re.compile(r"\s*(?:\\pm|±|\+/-)\s*[+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?\s*(?:%|pp)?\s*$")
_FMT_NUM_RE = re.compile(r"^([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(%|pp|×|x|\\times)?$")


def _parse_formatted_number(tok: str) -> tuple[float, float, bool] | None:
    """Parse a formatted manuscript numeric token -> (value, half_ulp, is_percent), or None if unparseable."""
    if not (s := _strip_fmt_tex(tok).strip()): return None
    s = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", _FMT_PM_RE.sub("", s).strip())
    if not (m := _FMT_NUM_RE.match(s)): return None
    num_s, unit = m.group(1), (m.group(2) or "")
    try: val = float(num_s)
    except ValueError: return None
    mant, _, exp_part = num_s.lower().partition("e")
    half_ulp = 0.5 * (10.0 ** ((int(exp_part) if exp_part else 0) - (len(mant.split(".", 1)[1]) if "." in mant else 0)))
    return val, half_ulp, (unit == "%")

def _strip_fmt_tex(s: str) -> str:
    out = re.sub(r"\\(?:thinspace\b|[,;!])", "", (s or "").replace("$", "").replace(r"\%", "%").replace("\u2212", "-").replace("\u2013", "-")).replace("~", " ")
    prev = None
    while prev != out: prev, out = out, _FMT_WRAP_RE.sub(r"\1", out)
    return out

def _match_formatted_provenance_token(tok: str, corpus: str) -> bool:
    if latex_text.match_numeric_token_in_text(tok, corpus): return True
    norm_tok, norm_corpus = _strip_fmt_tex(tok).strip(), _strip_fmt_tex(corpus)
    if latex_text.match_numeric_token_in_text(norm_tok, norm_corpus): return True
    if pm_m := re.search(r"\s*(?:\\pm|±|\+/-)\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(%|pp)?\s*$", norm_tok):
        primary, sd_tok, canon = norm_tok[: pm_m.start()].strip(), pm_m.group(1) + (pm_m.group(2) or ""), re.sub(r"\\pm|\+/-", "±", norm_corpus)
        if re.search(rf"{re.escape(primary)}\s*±\s*{re.escape(sd_tok)}", re.sub(r"\s+", " ", canon)): return True
        return latex_text.match_numeric_token_in_text(primary, canon) and latex_text.match_numeric_token_in_text(sd_tok, canon)
    if unit_m := _FMT_NUM_RE.match(re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", norm_tok)):
        num_s, unit = unit_m.group(1), (unit_m.group(2) or "")
        if unit in ("", "%"): return latex_text.match_numeric_token_in_text(num_s + unit, norm_corpus)
        return bool(re.search(rf"(?<![A-Za-z0-9_.]){re.escape(num_s)}\s*{re.escape(unit)}", re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", norm_corpus)))
    return False

def check_number_provenance(paper_dir: Path, *, sources=None) -> tuple[list[str], list[str], int]:
    """Verify `results/number_provenance.json` bindings against source result JSONs and manuscript .tex."""
    errors, warnings = [], []
    prov_path = next((p for p in (paper_dir / "results" / "number_provenance.json", paper_dir / "number_provenance.json") if p.is_file()), None)
    if prov_path is None: return errors, warnings, 0
    try: raw = json.loads(prov_path.read_text(encoding="utf-8-sig"))
    except Exception as exc: return [f"PROV-BAD-JSON {prov_path.name}: {exc}"], warnings, 0
    entries = raw if isinstance(raw, list) else (raw.get("entries") or raw.get("numbers") or [])
    if not isinstance(entries, list): return [f"PROV-BAD-JSON {prov_path.name}: expected list or {{entries: [...]}}"], warnings, 0
    cleaned_by_rel = {Path(rel).as_posix(): latex_text.strip_tex_comments(raw_txt) for rel, _, raw_txt in _norm_sources(paper_dir, sources)}
    tex_corpus, cache, bound_vals, checked = "\n".join(cleaned_by_rel.values()), {}, set(), 0
    for idx, ent in enumerate(entries):
        if not isinstance(ent, dict): continue
        checked += 1
        key = str(ent.get("key") or ent.get("id") or f"entry[{idx}]")
        src_rel, jpath = str(ent.get("source") or ent.get("file") or "").strip(), str(ent.get("json_path") or ent.get("field") or "").strip()
        scale, has_tol, tol, expected = float(ent.get("scale", 1.0)), ("tol" in ent and ent.get("tol") is not None), float(ent.get("tol", 1e-3)), None
        decl = ent.get("value", ent.get("tex_value"))
        decl_num = float(decl) if (isinstance(decl, (int, float)) and not isinstance(decl, bool)) else None
        if src_rel:
            sp = Path(src_rel) if Path(src_rel).is_absolute() else (paper_dir / src_rel)
            if not sp.is_file(): errors.append(f"PROV-SOURCE-MISSING {key}: source file {src_rel!r} not found"); continue
            if sp not in cache:
                try: cache[sp] = json.loads(sp.read_text(encoding="utf-8-sig"))
                except Exception as exc: errors.append(f"PROV-BAD-JSON {src_rel}: {exc}"); continue
            if jpath:
                ok, src_val = _resolve_json_path(cache[sp], jpath)
                if not ok or not isinstance(src_val, (int, float)) or isinstance(src_val, bool):
                    errors.append(f"PROV-SOURCE-MISSING {key}: json_path {jpath!r} missing/non-numeric in {src_rel}"); continue
                expected = float(src_val) * scale
                bound_vals.update((f"{expected:.4f}", f"{expected:.3f}", f"{expected:.2f}"))
                if decl_num is not None and abs(decl_num - expected) > tol:
                    errors.append(f"PROV-DRIFT {key}: declared {decl} differs from {src_rel}::{jpath} ({expected:.6g}, tol={tol})")
        tex_str = ent.get("formatted") or (str(ent["tex_value"]) if "tex_value" in ent and ent["tex_value"] is not None else "")
        if tex_str:
            tok, fmt_ok, ref_val = str(tex_str).strip(), True, (expected if expected is not None else decl_num)
            if ref_val is not None:
                if (parsed := _parse_formatted_number(tok)) is None:
                    fmt_ok = False; errors.append(f"PROV-FORMAT-MISMATCH {key}: formatted {tex_str!r} is not a parseable numeric value for source {ref_val:.6g}")
                else:
                    fmt_val, half_ulp, is_pct = parsed
                    eff_tol = max(half_ulp + 1e-9, tol) if has_tol else (half_ulp + 1e-9)
                    cands = [ref_val, *([ref_val * 100.0] if (is_pct and "scale" not in ent and abs(ref_val) <= 1.5) else [])]
                    if not any(abs(fmt_val - c) <= eff_tol for c in cands):
                        fmt_ok = False; errors.append(f"PROV-FORMAT-MISMATCH {key}: formatted {tex_str!r} (={fmt_val:g}) disagrees with source {ref_val:.6g} (tol={eff_tol:.6g})")
            if fmt_ok: bound_vals.add(tok)
            target_corpus = tex_corpus
            if tex_file := str(ent.get("tex_file") or "").strip().replace("\\", "/"):
                matched_text = cleaned_by_rel.get(tex_file) or next((txt for rel, txt in cleaned_by_rel.items() if rel.endswith("/" + tex_file) or rel == tex_file), None)
                if matched_text is None: errors.append(f"PROV-DRIFT {key}: target tex_file {tex_file!r} not found in manuscript sources"); continue
                target_corpus = matched_text
            if (ctx := str(ent.get("context") or "").strip()) and target_corpus:
                lines = target_corpus.splitlines(); hits = [i for i, ln in enumerate(lines) if ctx in ln]
                if not hits: errors.append(f"PROV-DRIFT {key}: context anchor {ctx!r} not found in manuscript sources"); continue
                target_corpus = "\n".join("\n".join(lines[max(0, i - 2) : min(len(lines), i + 3)]) for i in hits)
            if target_corpus and not _match_formatted_provenance_token(tok, target_corpus):
                errors.append(f"PROV-DRIFT {key}: bound manuscript value {tex_str!r} not found in .tex sources")
    if checked > 0 and tex_corpus:
        if unbound := sorted({m.group(0) for m in re.finditer(r"\b\d+\.\d{3,}\b", latex_text.strip_cites(tex_corpus)) if m.group(0) not in bound_vals}):
            warnings.append(f"PROV-UNBOUND-NUMBER: {len(unbound)} high-precision decimal(s) not bound in {prov_path.name}: {', '.join(unbound[:6])}")
    return errors, warnings, checked


def check_results_provenance(paper_dir: Path, *, sources=None) -> tuple[list[str], list[str], dict]:
    """Audit results/*.json (and RESULTS.json) for CI interval consistency, provenance drift, and stale result files."""
    errors, warnings, res_dir = [], [], paper_dir / "results"
    json_files: list[Path] = sorted(res_dir.rglob("*.json")) if res_dir.is_dir() else []
    if (root_res := paper_dir / "RESULTS.json").is_file() and root_res not in json_files: json_files.append(root_res)
    ci_checked = 0
    for jf in json_files:
        if jf.name == "number_provenance.json": continue
        rel = jf.relative_to(paper_dir).as_posix()
        try: ci_checked += _check_json_cis(json.loads(jf.read_text(encoding="utf-8-sig")), rel, "", errors, warnings)
        except Exception as exc: errors.append(f"PROV-BAD-JSON {rel}: {exc}")
    p_errs, p_warns, p_bound = check_number_provenance(paper_dir, sources=sources)
    errors.extend(p_errs); warnings.extend(p_warns)
    if res_only := [jf for jf in json_files if res_dir.is_dir() and res_dir in jf.parents and jf.name != "number_provenance.json"]:
        haystack = "\n".join(
            p.read_text(encoding="utf-8-sig", errors="ignore")
            for p in paper_dir.rglob("*")
            if p.is_file() and not any(part in _PROV_SKIP_DIRS or part.startswith(".") for part in p.relative_to(paper_dir).parts[:-1])
            and (p.suffix.lower() in {".tex", ".py"} or p.name == "number_provenance.json")
        )
        for jf in res_only:
            if not re.search(rf"(?<![\w.-]){re.escape(jf.stem)}(?![\w-])", haystack):
                warnings.append(f"PROV-UNREFERENCED-RESULT {jf.relative_to(paper_dir).as_posix()}: not referenced by any .tex, .py, or number_provenance.json (likely stale)")
    return errors, warnings, {"result_jsons": len(json_files), "ci_intervals_checked": ci_checked, "provenance_bound": p_bound}


def discover_bindings_path(draft_dir: Path, *, cfg: dict | None = None) -> tuple[Path | None, str | None]:
    """Resolve bindings JSON from explicit paper_gate.json config or standard manuscript filenames."""
    conf = _load_paper_cfg(draft_dir) if cfg is None else cfg
    if isinstance(raw_decl := conf.get("bindings_path") or conf.get("ledger_bindings"), str) and raw_decl.strip():
        cand = Path(raw_decl.strip()) if Path(raw_decl.strip()).is_absolute() else (draft_dir / raw_decl.strip())
        return (cand, None) if cand.is_file() else (None, f"configured bindings_path not found: {raw_decl}")
    _cands = ("results/bindings.json", "bindings.json", "results_bindings.json", "ledger_bindings.json")
    return next(((draft_dir / r, None) for r in _cands if (draft_dir / r).is_file()), (None, None))


def _load_validated_bindings(eff_bindings: Path) -> tuple[list[dict], list[str]]:
    errs: list[str] = []
    try: raw = json.loads(eff_bindings.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc: return [], [f"bindings JSON unreadable ({eff_bindings.name}): {exc}"]
    if isinstance(raw, list): items = raw
    elif isinstance(raw, dict) and isinstance(raw.get("bindings"), list): items = raw["bindings"]
    else: return [], [f"malformed bindings schema in {eff_bindings.name}: expected JSON list or object with `bindings` list"]
    out: list[dict] = []
    for idx, it in enumerate(items):
        if not isinstance(it, dict): errs.append(f"malformed bindings entry #{idx} in {eff_bindings.name}: expected object, got {type(it).__name__}"); continue
        has_id = bool(str(it.get("method") or it.get("model") or it.get("metric") or it.get("run_id") or "").strip())
        has_fact = any(it.get(k) is not None and str(it.get(k)).strip() != "" for k in ("value", "ci95", "ratio", "expected", "mean"))
        if not has_id or not has_fact: errs.append(f"malformed bindings entry #{idx} in {eff_bindings.name}: requires non-empty method/metric and value/ci95/ratio"); continue
        out.append(it)
    return out, errs


def check_experiment_table_coverage(draft_dir: Path, bindings: list[dict], full_text: str, *, strict: bool = False) -> tuple[list[str], list[str], int]:
    """Reverse coverage check: flag completed runs in experiment_coverage.json missing from bindings/tables."""
    errors, warnings, entries = [], [], []
    if (cov_path := next((p for p in (draft_dir / "results" / "experiment_coverage.json", draft_dir / "experiment_coverage.json") if p.is_file()), None)) is not None:
        try:
            raw = json.loads(cov_path.read_text(encoding="utf-8-sig"))
            items = raw if isinstance(raw, list) else (raw.get("runs") if isinstance(raw, dict) else None)
            if not isinstance(items, list): return [f"COVERAGE-BAD-SCHEMA: {cov_path.name} must be a list or {{runs: list}}"], warnings, 0
            entries.extend(it for it in items if isinstance(it, dict))
        except (OSError, ValueError) as exc: return [f"COVERAGE-BAD-JSON: {cov_path.name}: {exc}"], warnings, 0
    uncommented_tex = latex_text.strip_tex_comments(full_text)
    tex_units = [u for u in re.split(r"(?<!\bvs)\.(?!\d)|[\n!?。！？]|\\\\", uncommented_tex.lower()) if u.strip()]
    table_blocks = [m.group(0).lower() for m in re.finditer(r"\\begin\{table\*?\}.*?\\end\{table\*?\}", uncommented_tex, flags=re.S | re.I)]
    _tok_in = lambda tok, hay: bool(tok and re.search(rf"(?<![a-z0-9_]){re.escape(tok.lower())}(?![a-z0-9_])", hay))
    def _cooccurs(*toks: str) -> bool:
        req = [t for t in toks if t]
        return bool(req and (any(all(_tok_in(t, u) for t in req) for u in tex_units) or any(all(_tok_in(t, tb) for t in req) for tb in table_blocks)))
    checked = 0
    for ent in entries:
        if str(ent.get("status") or "completed").strip().lower() != "completed": continue
        checked += 1
        disp, rid = str(ent.get("table_disposition") or ent.get("disposition") or "").strip().lower(), str(ent.get("run_id") or "").strip()
        model, dataset, protocol = str(ent.get("model") or ent.get("method") or "").strip(), str(ent.get("dataset") or "").strip(), str(ent.get("protocol") or "").strip()
        if disp in ("excluded", "superseded"):
            if not str(ent.get("reason") or ent.get("superseded_by") or "").strip():
                (errors if strict else warnings).append(f"COVERAGE-MISSING-REASON: {rid or model} marked `{disp}` without reason/superseded_by")
            continue
        matched_binding = False
        for b in bindings:
            b_rid, b_mod = str(b.get("run_id") or "").strip().lower(), str(b.get("method") or b.get("model") or "").strip().lower()
            b_ds, b_pr = str(b.get("dataset") or "").strip().lower(), str(b.get("protocol") or "").strip().lower()
            if (dataset and b_ds and b_ds != dataset.lower()) or (protocol and b_pr and b_pr != protocol.lower()): continue
            if rid and b_rid:
                if b_rid == rid.lower(): matched_binding = True; break
                continue
            if model and b_mod == model.lower() and (not rid or not b_rid):
                missing_id_toks = [t for t, bv in ((dataset, b_ds), (protocol, b_pr)) if t and not bv]
                if missing_id_toks and not _cooccurs(model, *missing_id_toks): continue
                matched_binding = True; break
        covered = matched_binding or (bool(model and _cooccurs(model, dataset, protocol)) and not (rid and any(str(b.get("run_id") or "").strip() for b in bindings)))
        if disp == "included" and not covered:
            (errors if strict else warnings).append(f"COVERAGE-NOT-FOUND: {rid or model} marked `included` but absent from bindings and manuscript text")
        elif not covered:
            (errors if strict else warnings).append(
                f"UNCOVERED-COMPLETED-RUN: completed run {rid or model} ({dataset or '?'}/{protocol or '?'}) is neither in tables/bindings nor marked excluded/superseded"
            )
    return errors, warnings, checked


def verify_manuscript(
    draft_dir: Path, bindings_path: Path | None = None, *, allow_placeholders: bool = False,
    no_sorry: bool = False, lean_paths: list[Path] | None = None, code_refs: list[str] | None = None, sources=None,
) -> tuple[list[str], dict]:
    errors, warnings, cfg = [], [], _load_paper_cfg(draft_dir)
    active_srcs = _norm_sources(draft_dir, sources, cfg)
    errors.extend(check_theory_and_symbols(draft_dir, lean_paths=lean_paths, code_refs=code_refs, no_sorry=no_sorry, sources=active_srcs))
    prov_errs, prov_warns, prov_stats = check_results_provenance(draft_dir, sources=active_srcs)
    errors.extend(prov_errs); warnings.extend(prov_warns); warnings.extend(check_index_and_symbol_roles(active_srcs, cfg))
    raw_texts = [raw for _, _, raw in active_srcs]
    clean_texts = [latex_text.strip_tex_comments(t) for t in raw_texts]
    sec_rels = [rel for rel, _, _ in active_srcs if any(part.lower().startswith("sections") for part in rel.parts[:-1])]
    stats: dict = {
        "sections": len(sec_rels) if sec_rels else len(active_srcs), "source_files": len(active_srcs),
        "display_eqs": sum(len(_EQ_ENV_RE.findall(t)) for t in clean_texts), "tables": sum(len(_TABLE_ENV_RE.findall(t)) for t in clean_texts),
    }
    full_text = "\n\n".join(raw_texts)
    pending = len(_PENDING_RE.findall(latex_text.strip_tex_comments(full_text)))
    if pending and not allow_placeholders: errors.append(f"Found {pending} unresolved placeholder(s) (TODO/TBD/???/待补)")
    eff_bindings = bindings_path
    if eff_bindings is not None and not eff_bindings.is_file(): errors.append(f"explicit bindings file not found: {eff_bindings}"); eff_bindings = None
    elif eff_bindings is None:
        eff_bindings, bind_err = discover_bindings_path(draft_dir)
        if bind_err: errors.append(bind_err)
    bindings: list[dict] = []
    if eff_bindings and eff_bindings.is_file():
        bindings, b_schema_errs = _load_validated_bindings(eff_bindings)
        errors.extend(b_schema_errs); errors.extend(check_algebraic_claims(full_text, bindings))
    cov_errs, cov_warns, cov_checked = check_experiment_table_coverage(draft_dir, bindings, full_text, strict=no_sorry)
    errors.extend(cov_errs); warnings.extend(cov_warns)
    stats.update({"bindings": len(bindings), "coverage_checked": cov_checked, "pending_markers": pending, "errors": len(errors), "warnings": warnings, **prov_stats})
    return errors, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Unified formal manuscript & theory verifier (0 LLM tokens).")
    ap.add_argument("target", nargs="?", type=Path, default=None, help="Manuscript directory")
    for flg in ("--draft-dir", "--ledger-bindings", "--results-to-tex", "--out-tex", "--bindings-out", "--envelope-out"): ap.add_argument(flg, type=Path, default=None)
    ap.add_argument("--metrics", default=""); ap.add_argument("--lower-better", default=""); ap.add_argument("--digits", type=int, default=4)
    ap.add_argument("--allow-placeholders", action="store_true"); ap.add_argument("--no-sorry", action="store_true")
    ap.add_argument("--lean", action="append", type=Path, default=[]); ap.add_argument("--code-ref", action="append", default=[])
    args = ap.parse_args(argv)
    if args.results_to_tex is not None:
        out_tex = args.out_tex or args.results_to_tex.with_name(f"auto_table_{args.results_to_tex.stem.lower()}.tex")
        res = render_results_latex(
            args.results_to_tex, out_tex, metrics=[m.strip() for m in args.metrics.split(",") if m.strip()] or None,
            lower_better={m.strip() for m in args.lower_better.split(",") if m.strip()}, digits=args.digits,
            bindings_out=args.bindings_out, envelope_out=args.envelope_out,
        )
        print(f"RESULTS_TO_TEX {'OK' if res['ok'] else 'EMPTY'} rows={res['rows']} -> {out_tex}")
        if res.get("claim_envelope"): print(res["claim_envelope"].rstrip())
        return 0 if res["ok"] else 1
    if (ddir := args.draft_dir or args.target) is None: ap.error("provide target directory, --draft-dir, or --results-to-tex")
    errors, stats = verify_manuscript(
        ddir, args.ledger_bindings, allow_placeholders=args.allow_placeholders,
        no_sorry=args.no_sorry, lean_paths=args.lean or None, code_refs=args.code_ref or None,
    )
    print(
        f"MANUSCRIPT_FORMAL {'PASS' if not errors else 'FAILED'}: sections={stats['sections']} eqs={stats['display_eqs']} "
        f"tables={stats['tables']} bindings={stats['bindings']} ci_checked={stats.get('ci_intervals_checked', 0)} "
        f"pending={stats['pending_markers']} errors={stats['errors']} warnings={len(stats.get('warnings') or [])}"
    )
    for e in errors: print(f"  - {e}")
    for w in (stats.get("warnings") or []): print(f"  WARN: {w}")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
