"""Post-edit consistency gate for LaTeX-native papers: check, auto-fix safe classes, compile, re-check.

    python paper_gate.py PAPER_DIR --fix --compile
    python paper_gate.py PAPER_DIR --milestone --fix [--no-sorry] [--no-compile] [--render-pages]

Per-paper settings live in PAPER_DIR/paper_gate.json. Exit code 0 means no errors remain; 1 means
errors remain. Acknowledged gaps use ``% gate-sorry: <check> — <reason>`` on the flagged line or the
line above it (converted back to errors under ``--no-sorry``).
"""

import sys

sys.dont_write_bytecode = True

import argparse
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from latex_text import mask_tex_comments
from process_leak import find_latex_process_leaks

from paper_gate_checks import (  # noqa: E402
    ACR_RE, AppliedEdit, DEFAULT_WHITELIST, ENV_MASK, MASK_RES, Report, Src, STOP_WORDS, TERM_MASK_RES,
    _ARCHIVE_PATH_RE, _ARCHIVE_SECRET_RE, _DISPLAY_EQ_START_RE, _EQ_CITE_RE, _FLOAT_SPEC_H_RE,
    _INVISIBLE_CHAR_RE, _REPEATED_PROTOCOL_SPECS, _REVIEWER_INJECTION_RE,
    _caption_spans, _paren_eq_disclaimers, aliases, check_audit_scars, check_bibliography, check_figures,
    check_floats, check_layout, check_new_words, check_scope, check_section_order, check_submission_archive,
    check_submission_hygiene, fix_tex_mechanics, line_of, masked, stem,
)


def _find_main_text_end(text: str, cfg: dict) -> int:
    if explicit := cfg.get("main_text_end_marker"):
        return text.find(str(explicit))
    for marker in ("\\label{en:main-text-end}", "\\label{zh:main-text-end}", "\\label{main-text-end}"):
        if (pos := text.find(marker)) >= 0:
            return pos
    app_m = re.search(r"\\appendix\b", text)
    return app_m.start() if app_m else -1


def load_sources(paper: Path, cfg: dict) -> list[Src]:
    raw = (paper / cfg["main_tex"]).read_text(encoding="utf-8")
    text = mask_tex_comments(raw)
    marker = _find_main_text_end(text, cfg)
    a0, a1 = text.find("\\begin{abstract}"), text.find("\\end{abstract}")
    srcs: list[Src] = []
    for m in re.finditer(r"\\input\{([^}]+)\}", text):
        p = paper / m.group(1)
        if p.suffix != ".tex":
            p = p.with_suffix(".tex")
        if not p.exists():
            continue
        scope = "abstract" if a0 <= m.start() <= a1 else ("body" if marker < 0 or m.start() < marker else "back")
        t = p.read_text(encoding="utf-8")
        srcs.append(Src(p, scope, t, t))
    return srcs


def case_like(src: str, repl: str) -> str:
    if src.isupper():
        return repl
    words = src.split()
    if len(words) > 1 and all(w[:1].isupper() for w in words if w[:1].isalpha()):
        return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in repl.split())
    return (repl[:1].upper() + repl[1:]) if src[:1].isupper() else repl


def term_key(text: str) -> str:
    return " ".join(text.split()).casefold()


def term_registry(cfg: dict) -> tuple[dict[str, str], dict[str, dict]]:
    alias_map: dict[str, str] = {}
    for rule in cfg.get("terms", []):
        if not isinstance(rule, (list, tuple)) or len(rule) != 2 or not all(isinstance(x, str) and x.strip() for x in rule):
            raise ValueError("each terms entry must contain a nonempty alias and canonical name")
        alias, canonical = rule
        key = term_key(alias)
        if key in alias_map and alias_map[key] != canonical:
            raise ValueError(f"two canonical names registered for '{alias}'")
        alias_map[key] = canonical
    for key, value in alias_map.items():
        seen = {key}
        while (dest := term_key(value)) in alias_map and alias_map[dest] != value:
            if dest in seen:
                raise ValueError(f"cycle in approved terms at '{key}'")
            seen.add(dest)
            value = alias_map[dest]
        alias_map[key] = value
    contexts: dict[str, dict] = {}
    for phrase, record in cfg.get("term_context", {}).items():
        key = term_key(phrase)
        if not key or key in alias_map or key in contexts:
            raise ValueError(f"ambiguous approved/contextual term '{phrase}'")
        if not isinstance(record, dict) or not all(isinstance(record.get(k), str) and record[k].strip() for k in ("canonical", "note")):
            raise ValueError(f"term_context '{phrase}' needs a canonical name and a decision note")
        contexts[key] = record
    return alias_map, contexts


def fix_terms(srcs, cfg, rep, apply):
    alias_map, contexts = term_registry(cfg)
    protected = {term_key(p) for p in cfg.get("protect_phrases", [])}
    names = set(alias_map) | set(contexts) | protected | {term_key(c) for c in (*alias_map.values(), *cfg.get("acronyms", {}).values())}
    if not names:
        return
    gap = r"(?:[ \t]+|[ \t]*\r?\n[ \t]*)"
    choices = [gap.join(re.escape(w) for w in name.split()) for name in sorted(names, key=lambda n: (-len(n), n)) if name]
    pattern = re.compile(r"(?<![\w-])(?:" + "|".join(choices) + r")(?![\w-])", re.I)
    observations: dict[str, list[str]] = {}
    display = {term_key(name): name for name in cfg.get("term_context", {})}
    for s in srcs:
        view = masked(s.text, TERM_MASK_RES, fill="\0")
        code = [m.span(1) for m in re.finditer(r"\\texttt\{([^{}]*)\}", s.text)]
        edits = []
        for m in pattern.finditer(view):
            if any(a <= m.start() and m.end() <= b for a, b in code):
                continue
            old = s.text[m.start():m.end()]
            key = term_key(old)
            where = f"{s.path.name}:{line_of(s.text, m.start())}"
            if key in contexts:
                start = max(s.text.rfind("\n", 0, m.start()) + 1, m.start() - 45)
                end = s.text.find("\n", m.end(), m.end() + 65)
                sample = " ".join(s.text[start:(m.end() + 65 if end < 0 else end)].split())
                observations.setdefault(key, []).append(f'{where} "{sample}"')
            if key not in alias_map:
                continue
            canon = alias_map[key]
            if key in protected and term_key(canon) != key:
                continue
            new = canon if key == term_key(canon) else case_like(" ".join(old.split()), canon)
            if old == new:
                continue
            edits.append((m.start(), m.end(), new))
            rep.fixes.append(f"terms  {where}  '{old}' -> '{new}'")
            if not apply:
                rep.errors.append(f"terms  {where}: expected '{new}', run --fix")
        if apply:
            for start, end, new in reversed(edits):
                rep.replace(s, start, end, new, "terms")
    for key, sites in observations.items():
        item = contexts[key]
        rep.infos.append(f"term-context  '{display[key]}' / '{item['canonical']}': {item['note']} (n={len(sites)}) " + " | ".join(sites[:2]))


def fix_acronyms(srcs, cfg, rep, apply):
    acrs = cfg.get("acronyms", {})
    white = DEFAULT_WHITELIST | set(cfg.get("acronym_whitelist", [])) | set(acrs)
    seen: dict[str, str] = {}
    for s in srcs:
        if s.scope == "back":
            continue
        for m in ACR_RE.finditer(masked(s.text)):
            t = m.group(0)
            if sum(c.isupper() for c in t) >= 2 and t not in white and t.rstrip("s") not in white:
                seen.setdefault(t, f"{s.path.name}:{line_of(s.text, m.start())}")
    for t, where in seen.items():
        rep.warnings.append(f"acronym  {where}: '{t}' is neither registered in paper_gate.json nor whitelisted")
    for scope in ("abstract", "body"):
        group = [s for s in srcs if s.scope == scope]
        for acr, long_form in acrs.items():
            first = next(((s, m) for s in group if (m := re.search(r"\b" + re.escape(acr) + r"s?\b", masked(s.text)))), None)
            if not first:
                continue
            s, m = first
            pre = s.text[:m.end() + 12]
            earlier = "".join(x.text for x in group[:group.index(s)]) + s.text[:m.start()]
            defined = (
                re.search(re.escape(long_form) + r"s?\s*\(\s*(?:\\texttt\{)?" + re.escape(acr) + r"s?\}?\s*[,)]", pre, re.I)
                or re.search(r"\b" + re.escape(acr) + r"s?\s*\(\s*" + re.escape(long_form), s.text[m.start():m.end() + len(long_form) + 8], re.I)
                or re.search(re.escape(long_form) + r"s?\s*\(\s*(?:\\texttt\{)?" + re.escape(acr), earlier, re.I)
            )
            if defined:
                continue
            tok = s.text[m.start():m.end()]
            new = f"{long_form}{'s' if tok.endswith('s') and not long_form.endswith('s') else ''} ({tok})"
            where = f"{s.path.name}:{line_of(s.text, m.start())}"
            rep.fixes.append(f"acronym  {where}  first {scope} use '{tok}' -> '{new}'")
            if apply:
                rep.replace(s, m.start(), m.end(), new, "acronym")
            else:
                rep.errors.append(f"acronym  {where}: first {scope} use of {acr} is undefined, run --fix")


def read_aux(paper: Path, cfg: dict) -> dict:
    aux = paper / (Path(cfg["main_tex"]).stem + ".aux")
    if not aux.exists():
        return {}
    return {
        m.group(1): (m.group(2), m.group(3))
        for m in re.finditer(r"\\newlabel\{([^}]+)\}\{\{([^}]*)\}\{([^}]*)\}", aux.read_text(encoding="utf-8", errors="ignore"))
    }


def fix_xref(srcs, labels, rep, apply):
    plural = {"Appendices": "Appendix", "Sections": "Section", "Tables": "Table", "Figures": "Figure"}
    rx = re.compile(r"\b(Appendices|Sections|Tables|Figures)(~|\s+)\\ref\{([^}]+)\}\s*(?:--|–|-|to)\s*\\ref\{([^}]+)\}")
    for s in srcs:
        for m in reversed(list(rx.finditer(s.text))):
            a, b = labels.get(m.group(3)), labels.get(m.group(4))
            if not a or not b:
                continue
            same = a[0].split(".")[0] == b[0].split(".")[0] if m.group(1) == "Appendices" else a[0] == b[0]
            if same:
                new = f"{plural[m.group(1)]}~\\ref{{{m.group(3)}}}"
                where = f"{s.path.name}:{line_of(s.text, m.start())}"
                rep.fixes.append(f"xref  {where}  '{m.group(0)}' -> '{new}' (both resolve to {a[0]}/{b[0]}; check verb agreement)")
                if apply:
                    rep.replace(s, m.start(), m.end(), new, "xref")
                else:
                    rep.errors.append(f"xref  {where}: self-range {m.group(0)}")


def check_refs(srcs, labels, paper, cfg, rep):
    for s in srcs:
        for m in re.finditer(r"\\(?:ref|eqref|cref|Cref|autoref)\{([^}]+)\}", s.text):
            for key in m.group(1).split(","):
                if labels and key.strip() not in labels:
                    rep.errors.append(f"ref  {s.path.name}:{line_of(s.text, m.start())}: label '{key}' not defined")
    log = paper / (Path(cfg["main_tex"]).stem + ".log")
    if log.exists():
        lt = log.read_text(encoding="utf-8", errors="ignore")
        for pat, kind in ((r"Citation `([^']+)' .*undefined", "citation"), (r"Reference `([^']+)' .*undefined", "reference"),
                          (r"Label `([^']+)' multiply defined", "label multiply defined")):
            for key in sorted(set(re.findall(pat, lt))):
                rep.errors.append(f"latex  {kind}: {key}")
        if re.search(r"^! ", lt, re.M):
            rep.errors.append("latex  compile error in log")


def norm_eq(e: str) -> str:
    e = re.sub(r"\\label\{[^}]*\}|\\nonumber|\\notag", "", e)
    return re.sub(r"\\[!,;:]|\\(?:big|Big|bigg|Bigg)[lr]?|\\left|\\right|\s+", "", e).rstrip(",.")


def check_equations(srcs, cfg, rep):
    allow = set(cfg.get("allow_duplicate_equations", []))
    eqs = [
        (s, m.start(), norm_eq(m.group(2)), (lab.group(1) if (lab := re.search(r"\\label\{([^}]+)\}", m.group(2))) else None))
        for s in srcs if s.scope == "body"
        for m in re.finditer(r"\\begin\{(equation|align)\*?\}(.*?)\\end\{\1\*?\}", s.text, re.S)
    ]
    for i, a in enumerate(eqs):
        for b in eqs[i + 1:]:
            if len(a[2]) < 20 or a[3] in allow or b[3] in allow:
                continue
            if (r := SequenceMatcher(None, a[2], b[2]).ratio()) >= 0.92:
                rep.errors.append(
                    f"equation  {b[0].path.name}:{line_of(b[0].text, b[1])} duplicates {a[0].path.name}:{line_of(a[0].text, a[1])}"
                    f" (similarity {r:.2f}); cite Eq.~\\eqref{{{a[3]}}} instead"
                )


_MULT_COL_RE = re.compile(r"(?:speedup|ratio|mult|×|\\times|\(x\))", re.I)
_MULT_CELL_RE = re.compile(r"(-?\d+(?:\.\d+)?)\s*(?:×|\\times|x\b)(?!\s*\d)", re.I)
_NUM_METRIC_WORD = r"(?:dB|R\s*\^\s*\{?2\}?|R2|MSE|MAE|RMSE|PSNR|SSIM|Acc(?:uracy)?|F1|AUC|AUROC|PPL|Perplexity|IoU|mAP|BLEU|ROUGE|NLL|ECE)"
_NUM_METRIC_CUE_RE = re.compile(r"(?:\b" + _NUM_METRIC_WORD + r"\b|\\?%|(?<=\d)\s*(?:×|\\times|x\b)(?!\s*\d))", re.I)
_NUM_SKIP_CONTEXT_RE = re.compile(r"\b(?:vs\.?|versus|compared\s+to|over|against)\b", re.I)
_NUM_HYPERPARAM_RE = re.compile(
    r"\b(?:lr|wd|batch|bs|dim|dims|layers?|heads?|epochs?|steps?|seeds?|params?|rank|"
    r"gamma|alpha|beta|lambda|tau|eps|dropout|temp|horizon|context|top-[kp]|[kdhtnl])\s*=\s*[-+]?\d+(?:\.\d+)?(?:e[-+]?\d+)?",
    re.I,
)
_CLAIM_NUM_RE = re.compile(r"(?<!\+)((?<![\w.])(?<!-)-?\d+(?:\.\d+)?)\s*(?:(\\?%)|(×|\\times|x\b)(?!\s*\d))?", re.I)


def _table_rows_detailed(srcs, scope_filter):
    rows = []
    for s in srcs:
        if scope_filter and s.scope not in scope_filter:
            continue
        for m in re.finditer(r"\\begin\{(tabular[xy*]?)\}.*?\\end\{\1\}", s.text, re.S):
            body = re.sub(r"\\(toprule|midrule|bottomrule|hline|cmidrule(\([^)]*\))?\{[^}]*\})", "", m.group(0))
            body = re.sub(r"^\\begin\{tabular[xy*]?\}(?:\{[^}]*\}){1,2}|\\end\{tabular[xy*]?\}\s*$", "", body)
            mult_cols: set[int] = set()
            for row in body.split("\\\\"):
                cells = [c.strip() for c in re.split(r"(?<!\\)&", row)]
                if len(cells) < 2:
                    continue
                label = re.sub(r"\\begin\{tabular[xy*]?\}\{[^}]*\}", "", re.sub(r"\\\w+\{([^}]*)\}", r"\1", cells[0])).strip(" {}")
                vals, mult_vals = [], []
                for idx, c in enumerate(cells[1:]):
                    c2 = re.sub(r"\\(?:textbf|mathbf|mathrm|mathit|emph)\{([^}]*)\}", r"\1", re.sub(r"\\msd\{([^}]*)\}\{([^}]*)\}", r"\1 \2", c))
                    c2 = c2.replace("−", "-").replace("$", " ")
                    c_nums = [float(x) for x in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", c2)]
                    vals.extend(c_nums)
                    mult_vals.extend(c_nums if idx in mult_cols else [float(mm.group(1)) for mm in _MULT_CELL_RE.finditer(c2)])
                if not vals:
                    mult_cols.update(idx for idx, c in enumerate(cells[1:]) if _MULT_COL_RE.search(c))
                elif label:
                    rows.append((label, vals, mult_vals, s.scope))
    return rows


def table_rows(srcs, scope_filter):
    return [(lab, vals, sc) for lab, vals, _, sc in _table_rows_detailed(srcs, scope_filter)]


def _extract_metric_claims(snippet: str) -> list[tuple[str, bool, bool]]:
    if _NUM_SKIP_CONTEXT_RE.search(snippet) or not _NUM_METRIC_CUE_RE.search(snippet):
        return []
    cleaned = _NUM_HYPERPARAM_RE.sub(" ", snippet)
    cleaned = re.sub(r"\bR\s*(?:\^\s*\{?2\}?|_\s*\{?2\}?)", "R2", cleaned, flags=re.I)
    cleaned = re.sub(r"\b\d+(?:\.\d+)?\s*\\?%\s*CI\b|\b\d+\s*[x×]\s*\d+\b|(?:\\pm|±)\s*\d+(?:\.\d+)?", " ", cleaned, flags=re.I)
    cleaned = re.sub(r"\+\s*\d+(?:\.\d+)?\s*(?:\\?%|dB|×|\\times|x\b)?", " ", cleaned.replace("−", "-").replace("$", " "), flags=re.I)
    has_named = bool(re.search(r"\b" + _NUM_METRIC_WORD + r"\b", cleaned, re.I))
    for m in _CLAIM_NUM_RE.finditer(cleaned):
        num_s, is_pct, is_mult = m.group(1), bool(m.group(2)), bool(m.group(3))
        if "." not in num_s and not (is_pct or is_mult or has_named):
            continue
        if "." not in num_s and not (is_pct or is_mult) and re.match(
            r"\s*(?:seeds?|runs?|steps?|layers?|epochs?|tasks?|envs?|benchmarks?|blocks?)\b", cleaned[m.end():m.end() + 18], re.I
        ):
            continue
        return [(num_s, is_pct, is_mult)]
    return []


def _value_matches_table(table_val: float, claimed: float, digits: int, is_pct: bool) -> bool:
    return (
        abs(table_val - claimed) < 1e-9
        or abs(round(table_val, digits) - claimed) < 1e-9
        or (is_pct and 0.0 <= abs(table_val) <= 1.0 and abs(round(table_val * 100.0, digits) - claimed) < 1e-9)
    )


def check_numbers(srcs, rep):
    rows = _table_rows_detailed(srcs, None)
    names = sorted({a for lab, _, _, _ in rows for a in aliases(lab)}, key=len, reverse=True)
    if not names:
        return
    verb_pat = r"(?:achieves?|reaches?|obtains?|attains?|scores?|yields?|records?|reports?|gets?|delivers?)"
    for s in srcs:
        if s.scope == "back":
            continue
        plain = s.text.replace("\\,", " ").replace("~", " ")
        mk, seen_sites = masked(plain), set()
        for name in names:
            esc = re.escape(name)
            cands = [(m.start(), m.group(1)) for m in re.finditer(r"(?<![\w-])" + esc + r"\s*\(([^()]{1,80})\)", plain) if mk[m.start()] != " "]
            cands += [(m.start(), m.group(1)) for m in re.finditer(r"(?<![\w-])" + esc + r"\s+" + verb_pat + r"\s+((?:(?!\.(?:\s|$))[^;,\n()]){1,55})", plain, re.I) if mk[m.start()] != " "]
            same = [(vals, mvals, sc) for lab, vals, mvals, sc in rows if name in aliases(lab)]
            for start, snippet in cands:
                for num_s, is_pct, is_mult in _extract_metric_claims(snippet):
                    if (start, num_s) in seen_sites:
                        continue
                    seen_sites.add((start, num_s))
                    v, digits = float(num_s), (len(num_s.split(".")[1]) if "." in num_s else 0)
                    tol = max(0.05, 0.15 * abs(v)) if abs(v) <= 2.0 else max(0.5, 0.05 * abs(v))
                    if is_mult:
                        pool_main = [x for _, mv, sc in same if sc == "body" for x in mv]
                        pool_all = [x for _, mv, _ in same for x in mv]
                        if not pool_all:
                            continue
                    else:
                        pool_main = [x for vs, _, sc in same if sc == "body" for x in vs]
                        pool_all = [x for vs, _, _ in same for x in vs]
                    exact_main = any(_value_matches_table(x, v, digits, is_pct) for x in pool_main)
                    exact_any = exact_main or any(_value_matches_table(x, v, digits, is_pct) for x in pool_all)
                    near = sorted({
                        round(x * 100.0, 4) if (is_pct and 0.0 <= abs(x) <= 1.0 and abs(x * 100.0 - v) <= tol) else x
                        for x in pool_main
                        if not _value_matches_table(x, v, digits, is_pct)
                        and (abs(x - v) <= tol or (is_pct and 0.0 <= abs(x) <= 1.0 and abs(x * 100.0 - v) <= tol))
                    })
                    where = f"{s.path.name}:{line_of(s.text, start)}"
                    if near and not exact_main:
                        rep.errors.append(f"number  {where}: {name} = {num_s} but main-text tables list {near} for {name}")
                    elif not exact_any:
                        rep.warnings.append(f"number  {where}: {name} = {num_s} not found in any table row named {name}")


SORRY_RE = re.compile(r"%\s*gate-sorry:\s*([a-z][a-z_,\s-]*?)\s*(?:—|--|:)\s*(\S.*)$")
THEORY_SORRY_RE = SORRY_RE
LOCATED_RE = re.compile(r"^([a-z_-]+)\s+([^\s:]+):(\d+)\b")
RELATIVE_LOCATED_RE = re.compile(r"^([a-z_-]+)\s+([^:]+):(\d+)\b")


def apply_sorries(srcs, rep, allow=True, *, relative_paths=False, checks=None):
    """Turn located errors marked by ``% gate-sorry: <check> — <reason>`` into counted sorries."""
    marks, path_aliases = {}, {}
    location_pattern = RELATIVE_LOCATED_RE if relative_paths else LOCATED_RE
    for s in srcs:
        name = s.path.as_posix() if relative_paths else s.path.name
        if relative_paths:
            path_aliases.setdefault(s.path.name, []).append(name)
        for i, line in enumerate(s.text.splitlines(), start=1):
            if "gate-sorry" not in line:
                continue
            m = SORRY_RE.search(line)
            if not m or len(m.group(2).strip()) < 4:
                rep.errors.append(f"sorry  {name}:{i}: write '% gate-sorry: <check> — <reason>'")
                continue
            marked = {c.strip() for c in m.group(1).split(",") if c.strip()}
            if checks is not None:
                marked.intersection_update(checks)
                if not marked:
                    continue
            target = i if line.split("%", 1)[0].strip() else i + 1
            key = (name, target)
            reason = m.group(2).strip()
            if relative_paths and key in marks:
                old_checks, old_reason, _ = marks[key]
                marked |= old_checks
                reason = f"{old_reason} / {reason}"
            marks[key] = (marked, reason, i)

    used, kept = set(), []
    for err in rep.errors:
        m = location_pattern.match(err)
        key = (m.group(2), int(m.group(3))) if m else None
        mark = marks.get(key) if key else None
        if relative_paths and m and not mark and "/" not in key[0]:
            matches = [(n, key[1]) for n in path_aliases.get(key[0], []) if (n, key[1]) in marks and m.group(1) in marks[(n, key[1])][0]]
            if len(matches) == 1:
                key, mark = matches[0], marks[matches[0]]
        if mark and m.group(1) in mark[0]:
            used.add(key)
            if allow:
                rep.sorries.append(f"{err}  [sorry: {mark[1]}]")
                continue
            err = f"{err}  [sorry not allowed with --no-sorry: {mark[1]}]"
        kept.append(err)
    rep.errors = kept
    for key, (marked_checks, _, line) in marks.items():
        if key not in used:
            rep.errors.append(f"sorry  {key[0]}:{line}: marker for {', '.join(sorted(marked_checks))} matches no error; remove it")


def finish_checks(paper, cfg, srcs, rep, *, allow_sorry):
    import theory_gate

    paper_res = paper.resolve()
    overrides = {}
    for src in srcs:
        try:
            rel = src.path.resolve().relative_to(paper_res)
        except ValueError:
            rel = src.path
        overrides[rel] = src.text
    main_rel = Path(cfg["main_tex"]) if cfg.get("main_tex") else None
    if main_rel and main_rel not in overrides and (paper_res / main_rel).is_file():
        overrides[main_rel] = (paper_res / main_rel).read_text(encoding="utf-8-sig")

    if not cfg.get("theory_gate"):
        rep.errors.extend(theory_gate.single_tex_source_errors(paper, cfg))
        prose_only = {p: t for p, t in overrides.items() if not theory_gate.is_figure_source(p, t)}
        theory_gate.check_symbol_collisions(
            prose_only, cfg,
            lambda chk, path, line, msg: rep.errors.append(f"{chk}  {path.as_posix()}:{line}: {msg}"),
        )
        apply_sorries([Src(path, "", raw) for path, raw in overrides.items()], rep, allow=allow_sorry, relative_paths=True)
        return

    settings = cfg["theory_gate"]
    theory_cfg = {**cfg, **settings} if isinstance(settings, dict) else cfg
    sources = theory_gate.load_sources(paper, theory_cfg, overrides=overrides)
    theory = theory_gate.check_paper(paper, theory_cfg, sources=sources, defer_sorries=True)
    rep.errors.extend(theory["errors"])
    rep.warnings.extend(theory.get("warnings", []))
    apply_sorries([Src(path, "", raw) for path, raw in (overrides | sources).items()], rep, allow=allow_sorry, relative_paths=True)


def check_placeholders(srcs, cfg, rep, *, allow_sorry: bool = True):
    allowed = set(cfg.get("allowed_placeholders", ["TBD"])) if allow_sorry else set()
    count = 0
    for s in srcs:
        for m in re.finditer(r"(?<![A-Za-z0-9_])(?:TBD|TODO|XXX)(?![A-Za-z0-9_])|\?\?\?|\\pending\{", s.text):
            tok = "TBD" if m.group(0).startswith("\\pending") else m.group(0)
            if tok in allowed:
                count += 1
            else:
                rep.errors.append(f"placeholder  {s.path.name}:{line_of(s.text, m.start())}: {tok}")
    if count:
        rep.infos.append(f"placeholder  {count} allowed placeholder(s) ({', '.join(sorted(allowed))})")


def check_process(srcs, cfg, rep):
    try:
        allowed = [re.compile(pattern) for pattern in cfg.get("process_leak_allow", [])]
    except re.error as exc:
        raise ValueError(f"invalid process_leak_allow regular expression: {exc}") from exc
    for src in srcs:
        for hit in find_latex_process_leaks(src.text):
            if not any(pattern.search(hit["sentence"]) for pattern in allowed):
                rep.errors.append(f"process  {src.path.name}:{hit['line']}: [{hit['kind']}] {hit['sentence']}")


def compile_paper(paper: Path, cfg: dict, rep: Report) -> bool:
    cmd = list(cfg.get("compile", ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", cfg["main_tex"]]))
    if cmd and cmd[0] == "latexmk" and shutil.which("latexmk") is None and os.name == "nt":
        if win_mks := sorted(Path("C:/texlive").glob("*/bin/windows/latexmk.exe"), reverse=True):
            cmd[0] = str(win_mks[0])
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    for _ in range(int(cfg.get("compile_passes", 2))):
        r = subprocess.run(cmd, cwd=paper, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600, **win_kw)
        if r.returncode != 0:
            rep.errors.append(f"compile  {' '.join(cmd)} exited {r.returncode}")
            return False
    return True


def check_chktex(paper: Path, cfg: dict, rep: Report):
    """Delegate low-level LaTeX syntax/bracket/spacing checks to TeX Live's chktex when installed."""
    exe, main_tex = shutil.which("chktex"), cfg.get("main_tex")
    if not exe or not main_tex or not (paper / main_tex).is_file():
        return
    cmd = [exe, "-q", "-n1", "-n2", "-n3", "-n8", "-n12", "-n13", "-n18", "-n24", "-n36", "-n44", "-f", "%f:%l:W%n:%m\n", str(main_tex)]
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(cmd, cwd=paper, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, **win_kw)
    except (OSError, subprocess.TimeoutExpired):
        return
    hits = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
    rep.warnings.extend(f"chktex  {hit}" for hit in hits[:15])
    if len(hits) > 15:
        rep.infos.append(f"chktex  {len(hits) - 15} additional warnings omitted")


def run_checks(paper, cfg, srcs, rep, apply_fix, *, allow_sorry: bool = True):
    labels = read_aux(paper, cfg)
    fix_tex_mechanics(srcs, rep, apply_fix)
    fix_terms(srcs, cfg, rep, apply_fix)
    fix_acronyms(srcs, cfg, rep, apply_fix)
    fix_xref(srcs, labels, rep, apply_fix)
    check_refs(srcs, labels, paper, cfg, rep)
    check_equations(srcs, cfg, rep)
    check_numbers(srcs, rep)
    check_placeholders(srcs, cfg, rep, allow_sorry=allow_sorry)
    check_process(srcs, cfg, rep)
    check_submission_hygiene(srcs, cfg, rep)
    check_audit_scars(srcs, cfg, rep, strict_high_salience=not allow_sorry)
    from paper_narrative_checks import check_narrative_craft
    check_narrative_craft(srcs, cfg, paper, rep, strict_freeze=not allow_sorry)
    check_section_order(srcs, cfg, rep)
    check_new_words(srcs, cfg, rep)
    check_scope(srcs, cfg, paper, rep)
    check_figures(srcs, cfg, paper, rep)
    return labels


WRITER_ACTION = ("请撰稿模型读回改后的句子，核对技术含义、指代和单复数。"
                 "后续写作沿用已确认的规范名。遇到含义不同的用法，请核对该处原文和术语表。")
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])|\n[ \t]*\n")


def atomic_write(path: Path, data: bytes):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        tmp = Path(handle.name)
    try:
        tmp.write_bytes(data)
        if path.exists():
            shutil.copymode(path, tmp)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def save_autofixes(paper: Path, changed: list[Src], edits: list[AppliedEdit]):
    sources = {s.path: s for s in changed}
    records = []
    for edit in sorted(edits, key=lambda e: (e.path.as_posix(), e.start)):
        if edit.path not in sources:
            continue
        text = sources[edit.path].text
        left = max((sep.end() for sep in SENTENCE_BREAK.finditer(text, 0, edit.start)), default=0)
        sep = SENTENCE_BREAK.search(text, edit.end)
        right = sep.start() if sep else len(text)
        records.append({
            "kind": edit.kind, "file": edit.path.relative_to(paper).as_posix(),
            "line": line_of(text, edit.start), "column": edit.start - text.rfind("\n", 0, edit.start),
            "before": edit.before, "after": edit.after, "context_after": " ".join(text[left:right].split()),
        })
    history = paper / ".gate_backup"
    history.mkdir(exist_ok=True)
    backup = Path(tempfile.mkdtemp(prefix=dt.datetime.now().strftime("%Y%m%d-%H%M%S-"), dir=history))
    receipt = backup / "writer_review.json"
    written: dict[Path, bytes] = {}
    try:
        for s in changed:
            dest = backup / s.path.resolve().relative_to(paper.resolve())
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s.path, dest)
            if dest.read_text(encoding="utf-8") != s.orig:
                raise RuntimeError(f"{s.path} changed during the check")
        for s in changed:
            original = (backup / s.path.resolve().relative_to(paper.resolve())).read_bytes()
            if s.path.read_bytes() != original:
                raise RuntimeError(f"{s.path} changed during the check")
            data = s.text.encode("utf-8")
            if b"\r\n" in original:
                data = data.replace(b"\n", b"\r\n")
            atomic_write(s.path, data)
            written[s.path] = data
        payload = {"event": "PAPER_GATE_AUTOFIX_APPLIED", "action": WRITER_ACTION, "edits": records}
        atomic_write(receipt, json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8"))
    except Exception:
        for path, data in written.items():
            if path.read_bytes() == data:
                atomic_write(path, (backup / path.resolve().relative_to(paper.resolve())).read_bytes())
        raise
    return receipt.relative_to(paper).as_posix(), records


def _deliver_pdf(paper: Path, cfg: dict, rep: Report) -> None:
    """Copy compiled PDF to deliver_as targets only after all checks succeed."""
    deliver = cfg.get("deliver_as")
    for target in ([deliver] if isinstance(deliver, str) else list(deliver or [])):
        if rep.errors:
            rep.infos.append(f"deliver  NOT copied to {target} because errors remain")
            continue
        dest, src_pdf = paper / target, paper / cfg.get("pdf", Path(cfg["main_tex"]).stem + ".pdf")
        if not src_pdf.is_file():
            rep.errors.append(f"deliver  compiled PDF missing: {src_pdf.name}")
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_pdf, dest)
        except OSError as exc:
            (rep.warnings if (dest.anchor and not Path(dest.anchor).exists()) else rep.errors).append(
                f"deliver  {'could not' if (dest.anchor and not Path(dest.anchor).exists()) else 'failed to'} copy PDF to {target}: {exc}"
            )
            continue
        rep.infos.append(f"deliver  copied PDF to {target}" + (f" with {len(rep.sorries)} sorry" if rep.sorries else ""))


def run_milestone_gate(target: Path, a: argparse.Namespace) -> int:
    """Single-command milestone pipeline: auto-fix + bilingual compile + clarity + formal checks."""
    resolved = target.resolve()
    if (resolved / "paper_gate.json").is_file():
        latex_dir, draft_root = resolved, (resolved.parent if resolved.name == "latex" else resolved)
    elif (resolved / "latex" / "paper_gate.json").is_file():
        latex_dir, draft_root = resolved / "latex", resolved
    else:
        print(f"MILESTONE ERROR: no paper_gate.json found in {resolved} or {resolved / 'latex'}", file=sys.stderr)
        return 2

    scripts_dir = Path(__file__).resolve().parent
    py_cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B"]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    cfgs = sorted(latex_dir.glob("paper_gate*.json"), key=lambda p: (p.name != "paper_gate.json", p.name))
    step_results: list[tuple[str, int, str]] = []
    auto_bib = (not a.no_compile) and (not a.no_verify_bib) and any(latex_dir.rglob("*.bib"))

    for cfg_p in cfgs:
        cmd = [*py_cmd, str(scripts_dir / "paper_gate.py"), str(latex_dir), "--config", str(cfg_p), "--no-deliver"]
        if a.fix:
            cmd.append("--fix")
        cmd.append("--compile" if not a.no_compile else ("--layout-check" if a.layout_check else ""))
        cmd = [c for c in cmd if c]
        for flag, enabled in (("--no-sorry", a.no_sorry), ("--render-pages", a.render_pages),
                              ("--no-chktex", a.no_chktex), ("--verify-bib", a.verify_bib or auto_bib)):
            if enabled:
                cmd.append(flag)
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, **win_kw)
        step_results.append((f"paper_gate({cfg_p.name})", proc.returncode, (proc.stdout + proc.stderr).strip()))

    primary_cfg = json.loads(cfgs[0].read_text(encoding="utf-8"))
    roots = (latex_dir, draft_root, draft_root / "latex")
    bilingual = any((r / "sections_en").is_dir() and (r / "sections_zh").is_dir() for r in roots)
    has_sections = bilingual or any((r / "sections_en").is_dir() for r in roots)

    clarity_py = scripts_dir / "check_sentence_clarity.py"
    if clarity_py.is_file():
        c_flags = ["--submission-mode"] if a.no_sorry else []
        if bilingual:
            c_cmd = [*py_cmd, str(clarity_py), "--draft-dir", str(draft_root), *c_flags]
        else:
            sec_files = [str(s.path) for s in load_sources(latex_dir, primary_cfg) if s.scope != "back"]
            c_cmd = [*py_cmd, str(clarity_py), *sec_files, *c_flags] if sec_files else []
        if c_cmd:
            proc = subprocess.run(c_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, **win_kw)
            step_results.append(("sentence_clarity", proc.returncode, (proc.stdout + proc.stderr).strip()))

    formal_py = scripts_dir / "verify_manuscript_formal.py"
    if has_sections and formal_py.is_file():
        f_cmd = [*py_cmd, str(formal_py), "--draft-dir", str(draft_root)]
        cfg_b = primary_cfg.get("ledger_bindings")
        if isinstance(cfg_b, str) and cfg_b.strip():
            cand = Path(cfg_b)
            b_path = cand if cand.is_absolute() else next((r / cand for r in (latex_dir, draft_root) if (r / cand).is_file()), latex_dir / cand)
        else:
            b_path = next((r / "ledger_bindings.json" for r in (latex_dir, draft_root, latex_dir.parent) if (r / "ledger_bindings.json").is_file()), None)
        if b_path is not None:
            f_cmd += ["--ledger-bindings", str(b_path)]
        f_cmd += ["--require-headline-bindings", "--require-body-bindings"] if a.no_sorry else ["--allow-placeholders"]
        proc = subprocess.run(f_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, **win_kw)
        step_results.append(("formal_verifier", proc.returncode, (proc.stdout + proc.stderr).strip()))

    failed = [name for name, rc, _ in step_results if rc != 0]
    if not failed and not a.no_compile and not getattr(a, "no_deliver", False):
        for cfg_p in cfgs:
            cfg_obj = json.loads(cfg_p.read_text(encoding="utf-8"))
            if cfg_obj.get("deliver_as"):
                d_rep = Report()
                _deliver_pdf(latex_dir, cfg_obj, d_rep)
                if d_rep.errors:
                    step_results.append((f"deliver({cfg_p.name})", 1, "\n".join(d_rep.errors)))
                    failed.append(f"deliver({cfg_p.name})")
                elif d_rep.infos or d_rep.warnings:
                    step_results.append((f"deliver({cfg_p.name})", 0, "\n".join(d_rep.infos + d_rep.warnings)))
    print(f"# {'MILESTONE PASS' if not failed else 'MILESTONE FAILED (' + ', '.join(failed) + ')'}  target={draft_root.name}")
    pitch_found = any(
        p.is_file()
        for r in (latex_dir / ".gate_cache" / "rds_runs", draft_root / ".gate_cache" / "rds_runs", latex_dir / "reviews", draft_root / "reviews")
        if r.is_dir()
        for p in r.rglob("pitch_summary.json")
    )
    print(f"[{'OK' if pitch_found else 'WARN'}] gate1_pitch: {'recorded (pitch_summary.json)' if pitch_found else 'missing — run `rds pitch` before full drafting/review'}")
    for name, rc, output in step_results:
        lines_out = output.splitlines()
        first_line = lines_out[0] if lines_out else "(no output)"
        if rc != 0:
            print(f"[FAIL(exit={rc})] {name}: {first_line}")
            for ln in lines_out[1:40]:
                print(f"  {ln}")
            continue
        if name == "sentence_clarity":
            hdrs = [ln for ln in lines_out if ln.startswith("[")]
            advs = [ln for ln in lines_out if "Advisory [" in ln]
            tag = "WARN" if advs else "OK"
            print(f"[{tag}] {name}: {hdrs[0] if hdrs else first_line}")
            for h in hdrs[1:]:
                print(f"  {h}")
            for adv in advs[:6]:
                print(f"  {adv.strip()}")
            if len(advs) > 6:
                print(f"  ... (+{len(advs) - 6} more clarity advisories)")
        elif name.startswith("paper_gate("):
            summary_ln = next((ln for ln in lines_out[1:4] if ln.startswith("errors ")), "")
            warn_lines: list[str] = []
            in_warn = False
            for ln in lines_out:
                if ln.startswith("## "):
                    in_warn = ln.strip() == "## WARN"
                elif in_warn and ln.startswith("- "):
                    warn_lines.append(ln)
            tag = "WARN" if warn_lines else "OK"
            detail = f"{first_line} | {summary_ln}" if summary_ln else first_line
            print(f"[{tag}] {name}: {detail}")
            for wl in warn_lines[:8]:
                print(f"  {wl}")
            if len(warn_lines) > 8:
                print(f"  ... (+{len(warn_lines) - 8} more warnings in paper_gate_report)")
        else:
            print(f"[OK] {name}: {first_line}")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paper_dir", type=Path, nargs="?", default=None)
    ap.add_argument("--config", type=Path, default=None)
    ap.add_argument("--fix", action="store_true", help="apply safe auto-fixes (mechanics, terms, acronyms, xref)")
    ap.add_argument("--compile", action="store_true", help="compile after fixing, then run float/ref/layout checks")
    ap.add_argument("--milestone", action="store_true", help="run full milestone check (paper_gate EN/ZH + clarity + formal)")
    ap.add_argument("--no-compile", action="store_true", help="skip LaTeX compilation inside --milestone")
    ap.add_argument("--no-sorry", action="store_true", help="treat every '%% gate-sorry' marker as an error")
    ap.add_argument("--layout-check", action="store_true", help="run PDF/log layout checks even without --compile")
    ap.add_argument("--render-pages", action="store_true", help="render page PNG previews to .gate_cache/layout_preview/")
    ap.add_argument("--verify-bib", action="store_true", help="verify cited BibTeX entries against arXiv/Crossref/OpenAlex")
    ap.add_argument("--no-verify-bib", action="store_true", help="skip automatic BibTeX verification during --milestone")
    ap.add_argument("--no-chktex", action="store_true", help="skip optional TeX Live chktex syntax warnings during --compile")
    ap.add_argument("--no-deliver", action="store_true", help="skip copying compiled PDF to deliver_as targets")
    ap.add_argument("--check-bundle", type=Path, default=None, help="scan a submission .zip/.tar.gz archive in memory")
    ap.add_argument("--polish-diff", default=None, metavar="GIT_REF", help="verify a pure prose/story polish pass did not drift tables, math, citations, or numbers relative to GIT_REF")
    ap.add_argument("--semantic", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.polish_diff is not None:
        if a.paper_dir is None:
            ap.error("paper_dir is required with --polish-diff")
        import polish_diff

        res = polish_diff.compare_git_ref(a.paper_dir, a.polish_diff)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if not res["passed"]:
            return 1
        if not (a.fix or a.compile or a.milestone or a.layout_check or a.verify_bib or a.check_bundle):
            return 0
    if a.check_bundle is not None:
        res = check_submission_archive(a.check_bundle)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        if not res["ok"]:
            return 1
        if a.paper_dir is None:
            return 0
    if a.paper_dir is None:
        ap.error("paper_dir is required unless --check-bundle is used standalone")
    if a.milestone:
        return run_milestone_gate(a.paper_dir, a)
    paper = a.paper_dir.resolve()
    cfg = json.loads((a.config or paper / "paper_gate.json").read_text(encoding="utf-8"))
    srcs = load_sources(paper, cfg)

    rep = Report()
    try:
        run_checks(paper, cfg, srcs, rep, a.fix, allow_sorry=not a.no_sorry)
    except ValueError as exc:
        ap.error(str(exc))
    changed = [s for s in srcs if s.text != s.orig]
    writer_notice: list[str] = []
    if a.fix and changed:
        receipt, records = save_autofixes(paper, changed, rep.edits)
        print(f"PAPER_GATE_AUTOFIX_APPLIED  edits={len(records)}  review={receipt}  请撰稿模型读回改动处。", flush=True)
        writer_notice = ["\n## 撰稿模型请复核本次自动替换", WRITER_ACTION, f"共 {len(records)} 处。逐项记录和改后原句见 {receipt}。"]
        for entry in records[:6]:
            writer_notice.append(f"- {entry['file']}:{entry['line']}  {entry['before']!r} → {entry['after']!r}")
            writer_notice.append(f"  改后原句为「{entry['context_after']}」")
        if len(records) > 6:
            writer_notice.append(f"其余 {len(records) - 6} 处见本次逐项记录。")
        rep.infos.append(f"backup  originals of {len(changed)} file(s) in {Path(receipt).parent.as_posix()}")

    compiled_ok = False
    if a.compile:
        if compile_paper(paper, cfg, rep):
            compiled_ok, post = True, Report()
            srcs = load_sources(paper, cfg)
            labels = run_checks(paper, cfg, srcs, post, False, allow_sorry=not a.no_sorry)
            check_floats(paper, cfg, srcs, labels, post)
            check_layout(paper, cfg, labels, post, render_pages=a.render_pages)
            if not a.no_chktex:
                check_chktex(paper, cfg, post)
            rep.errors = [e for e in rep.errors if e.startswith("compile")] + post.errors
            rep.warnings = post.warnings
            rep.infos = [i for i in rep.infos if not i.startswith(("placeholder", "term-context"))] + post.infos
        finish_checks(paper, cfg, srcs, rep, allow_sorry=not a.no_sorry)
    else:
        labels = read_aux(paper, cfg)
        check_floats(paper, cfg, srcs, labels, rep)
        if a.layout_check or a.render_pages:
            check_layout(paper, cfg, labels, rep, render_pages=a.render_pages)
        finish_checks(paper, cfg, srcs, rep, allow_sorry=not a.no_sorry)

    if a.verify_bib:
        check_bibliography(paper, cfg, srcs, rep)
    if compiled_ok and not rep.errors and not a.no_deliver:
        _deliver_pdf(paper, cfg, rep)
    if a.semantic:
        rep.infos.append("semantic  retired: use an independent read-only reviewer for semantic manuscript checks")

    lines = [
        f"# paper_gate  {paper.name}  {dt.datetime.now():%Y-%m-%d %H:%M}",
        f"errors {len(rep.errors)} | sorry {len(rep.sorries)} | warnings {len(rep.warnings)} | auto-fixes {len(rep.fixes) if a.fix else 0}",
        *writer_notice,
    ]
    for title, items in (("FIXED" if a.fix else "FIXABLE", rep.fixes), ("ERROR", rep.errors), ("SORRY", rep.sorries), ("WARN", rep.warnings), ("INFO", rep.infos)):
        if items:
            lines.append(f"\n## {title}")
            lines.extend(f"- {x}" for x in items)
    out = "\n".join(lines) + "\n"
    suffix = a.config.stem[len("paper_gate"):] if a.config and a.config.stem.startswith("paper_gate") else ""
    (paper / f"paper_gate_report{suffix}.md").write_text(out, encoding="utf-8")
    print(out)
    return 1 if rep.errors else 0


if __name__ == "__main__":
    sys.exit(main())
