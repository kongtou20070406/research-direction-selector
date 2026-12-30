"""Polish-stage diff guard: block accidental fact drift during pure story/prose edits.

Ensures a prose or narrative polish pass does NOT silently alter:
  - table data rows (TABLE_ROW_CHANGED, ERROR)
  - display math equations (MATH_CHANGED, ERROR unless --allow-math-changes)
  - citation keys (CITE_CHANGED, ERROR unless --allow-cite-changes)
  - unexplained new statistical numbers in prose (PROSE_NEW_UNEXPLAINED_NUM, ERROR;
    rounding and ratio-to-percent conversions such as `0.6214 -> 62%` or `0.074 -> 0.07`
    are explicitly allowed so authors can de-stuff 4-decimal walls cleanly)

Also emits advisory warnings when a polish pass inflates defensive hedges (EN/ZH)
or bloats the Limitations section (`HEDGE_INCREASE`, `LIMITATIONS_BLOAT`).

Usage:
    python skills/paper-write/scripts/polish_diff.py path/to/paper --since HEAD~1
    python skills/paper-write/scripts/polish_diff.py --old draft_v1/ --new draft_v2/
"""

from __future__ import annotations

import argparse, datetime as dt, hashlib, json, re, subprocess, sys
from collections import Counter
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_THIS_DIR = Path(__file__).resolve().parent
_REPO_SCRIPTS = _THIS_DIR.parents[2] / "scripts"
for _sp in (str(_THIS_DIR), str(_REPO_SCRIPTS)):
    if _sp not in sys.path:
        sys.path.insert(0, _sp)
import latex_text  # noqa: E402
from latex_text import strip_tex_comments as _strip_comments  # noqa: E402
import rds_paper_behavior  # noqa: E402
import rds_paper_front_read  # noqa: E402

_FILE_BOUNDARY = "\n% --- RDS_FILE_BOUNDARY ---\n"

_MATH_ENV_RE = re.compile(
    r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}(.*?)\\end\{\1\}",
    re.S,
)
_BRACKET_MATH_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.S)
_TABLE_ENV_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|tabulary|longtable)\}(.*?)\\end\{\1\}", re.S)
_RULE_ONLY_RE = re.compile(r"^(?:\\[a-z]*rule(?:\[[^\]]*\])?(?:\([^)]*\))?(?:\{[^}]*\})?|\\hline|\\cline\{[^}]*\}|\s)*$")
_LAYOUT_CMD_RE = re.compile(
    r"\\(?:vspace|hspace|vskip|hskip|linespread|arraystretch|scalebox)\*?(?:\[[^\]]*\])?\{[^{}]*\}"
    r"|\\(?:setlength|addtolength|resizebox|fontsize)\{[^{}]*\}\{[^{}]*\}"
    r"|\\renewcommand\*?\{\\arraystretch\}\{[^{}]*\}"
    r"|\\includegraphics(?:\[[^\]]*\])*\{[^{}]*\}"
    r"|\\(?:tabcolsep|columnsep|textfloatsep|abovecaptionskip|belowcaptionskip)\s*=?\s*[-+]?\d*(?:\.\d+)?\s*(?:pt|em|ex|cm|mm|in)\b",
    re.I,
)
_TEX_DIM_RE = re.compile(
    r"(?<![A-Za-z0-9_.])[-+]?\d+(?:\.\d+)?\s*(?:pt|bp|pc|dd|cc|sp|em|ex|cm|mm|in|\\linewidth|\\textwidth|\\columnwidth|\\baselineskip)\b",
    re.I,
)
_NON_STAT_DESIGNATORS_RE = re.compile(
    r"\b(?:Top-[15]|[1234]PL|v[0-9]+(?:\.[0-9]+)?|fp(?:8|16|32|64)|bf16|int[48]|float(?:16|32|64)|"
    r"2D|3D|16-?D|GPT-?[0-9a-zA-Z.]+|Llama-?[0-9.]+|Qwen[0-9.]*|ResNet-?\d+|CIFAR-?\d+|"
    r"A100|H100|L4|T4|RTX\s*\d+|Stage\s*[0-9]+|Phase\s*[0-9]+|Table\s*\d+|Fig(?:ure)?\.?\s*\d+|"
    r"Eq\.?\s*\(?\d+\)?|Sec(?:tion)?\.?\s*\d+(?:\.\d+)*|§\s*\d+(?:\.\d+)*)\b",
    re.I,
)
_STAT_NUM_RE = re.compile(
    r"(?<![A-Za-z0-9_\\\-])[+\-\u2212]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*\\%|%)?"
    r"|(?<![A-Za-z0-9_\\\-])[+\-\u2212]?\.\d+(?:\s*\\%|%)?"
)
_NUM_RANGE_SEP_RE = re.compile(r"(?<=\d)\s*(?:--+|[\u2013\u2014])\s*(?=\d)")
_HEDGE_EN_RE = re.compile(
    r"\b(?:caveat|to\s+some\s+extent|to\s+a\s+limited\s+extent|"
    r"within\s+the\s+scope\s+of\s+(?:this|our)|in\s+our\s+(?:tested|experimental)\s+setting|"
    r"we\s+(?:acknowledge|caution|do\s+not\s+claim)\b|it\s+should\s+be\s+noted\s+that|"
    r"may\s+not\s+(?:generali[sz]e|hold|transfer)|this\s+does\s+not\s+(?:imply|establish)|"
    r"for\s+all\s+uniformly\s+Lipschitz|or\s+more\s+generally|under\s+the\s+regularity\s+condition)\b",
    re.I,
)
_HEDGE_ZH_RE = re.compile(
    r"尽管如此|虽然如此|仅在本文(?:设置|实验)下|并不声称|我们不声称|需要指出的是|可能无法泛化|在一定程度上|仅作为初步探索"
)
_LIMITATIONS_SEC_RE = re.compile(
    r"\\(?:sub)?section\*?\{[^}]*(?:Limitations?|局限性?)[^}]*\}(.*?)(?=\\(?:section|appendix|bibliography|end\{document\})\b|\Z)",
    re.S | re.I,
)
STAGES = ("science", "story", "language", "visual")
_MAX_PAIR_POOL = 200


def classify_changed_files(paths: list[str] | None) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"results": [], "code": [], "figures": [], "tex": [], "bib": [], "other": []}
    for p in paths or []:
        low = p.replace("\\", "/").lower()
        parts = [x for x in low.split("/") if x]
        name = parts[-1] if parts else low
        if "results" in parts or low.endswith((".json", ".csv", ".tsv", ".npz", ".pkl", ".pt")):
            (out["tex"] if name in ("number_provenance.json", "polish_snapshot.json", "prose_snapshot.json") else out["results"]).append(p)
        elif low.endswith((".tex", ".sty", ".cls", ".md")): out["tex"].append(p)
        elif low.endswith(".bib"): out["bib"].append(p)
        elif "figures" in parts or low.endswith((".pdf", ".png", ".svg", ".html", ".jpg")): out["figures"].append(p)
        elif low.endswith((".py", ".sh", ".ipynb", ".yaml", ".yml", ".toml")): out["code"].append(p)
        else: out["other"].append(p)
    return out


def _extract_tex_body(chunk: str) -> str:
    text = _strip_comments(chunk)
    if "\\begin{document}" in text:
        text = text.split("\\begin{document}", 1)[1].split("\\end{document}", 1)[0]
    return text


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _parse_num_token(tok: str) -> tuple[float, int, bool] | None:
    s = tok.strip().replace("\\", "").replace(" ", "").replace(",", "").replace("\u2212", "-")
    is_pct = s.endswith("%")
    if is_pct: s = s[:-1]
    if not s: return None
    try: val = float(s)
    except ValueError: return None
    return val, (len(s.split(".", 1)[1]) if "." in s else 0), is_pct


def number_explained_by_old(tok: str, old_tokens: set[str]) -> bool:
    """Return True if `tok` matches an old number verbatim or via legitimate rounding / ratio<->percent conversion."""
    _norm_n = lambda x: x.strip().replace("\\", "").replace(" ", "").replace(",", "").replace("\u2212", "-")
    norm_new = _norm_n(tok)
    if norm_new in {_norm_n(t) for t in old_tokens}: return True
    if (parsed := _parse_num_token(tok)) is None: return True
    v_new, dec_new, is_pct_new = parsed
    if dec_new == 0 and not is_pct_new and not norm_new.startswith(("+", "-")) and 0 <= v_new < 10: return True
    tol, old_vals = 0.55 * (10.0 ** (-dec_new)) + 1e-9, []
    for ot in old_tokens:
        if (op := _parse_num_token(ot)) is None: continue
        v_old, _, is_pct_old = op
        old_vals.append(v_old)
        scales = (
            [1.0, 100.0] if (is_pct_new and not is_pct_old)
            else ([1.0, 0.01] if (is_pct_old and not is_pct_new) else ([1.0, 100.0, 0.01] if (not is_pct_new and not is_pct_old) else [1.0]))
        )
        if any(abs(v_old * sc - v_new) <= tol for sc in scales): return True
    uniq = sorted(set(old_vals))[:_MAX_PAIR_POOL]
    for i, a in enumerate(uniq):
        for b in uniq[i + 1 :]:
            cands = [b - a]
            if abs(a) > 1e-12: cands.extend([b / a, (b - a) / abs(a) * 100.0])
            if abs(b) > 1e-12: cands.append((b - a) / abs(b) * 100.0)
            if any(abs(c - v_new) <= tol or abs(c * 100.0 - v_new) <= tol for c in cands): return True
    return False


def _count_text_units(text: str) -> int:
    clean = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", text)
    return len(re.findall(r"[A-Za-z]{2,}", clean)) + len(re.findall(r"[\u4e00-\u9fff]", clean))


def _split_top_level_rows(body: str) -> list[str]:
    rows, depth, start, i, n = [], 0, 0, 0, len(body)
    while i < n:
        ch = body[i]
        if ch == "\\" and i + 1 < n:
            if body[i + 1] == "\\" and depth == 0: rows.append(body[start:i]); i += 2; start = i; continue
            i += 2; continue
        depth += 1 if ch == "{" else (-1 if ch == "}" and depth > 0 else 0); i += 1
    rows.append(body[start:]); return rows


def extract_facts(raw_text: str) -> dict[str, Any]:
    chunks = raw_text.split(_FILE_BOUNDARY) if _FILE_BOUNDARY in raw_text else [raw_text]
    text = "\n\n".join(_extract_tex_body(c) for c in chunks)
    math_blocks: Counter[str] = Counter(_norm_ws(m.group(2)) for m in _MATH_ENV_RE.finditer(text))
    math_blocks.update(_norm_ws(m.group(1)) for m in _BRACKET_MATH_RE.finditer(text))
    table_rows: Counter[str] = Counter()
    for m in _TABLE_ENV_RE.finditer(text):
        env_name, raw_body = m.group(1), m.group(2)
        n_tab_args = 2 if env_name in ("tabular*", "tabularx", "tabulary") else 1
        start = latex_text._skip_options(raw_body, latex_text._skip_args(raw_body, latex_text._skip_options(raw_body, 0), n_tab_args))
        for row in _split_top_level_rows(raw_body[start:]):
            if (nr := _norm_ws(row)) and not _RULE_ONLY_RE.fullmatch(nr): table_rows[nr] += 1
    cites = set(latex_text.cite_keys(text))
    no_env = _TABLE_ENV_RE.sub(" ", _BRACKET_MATH_RE.sub(" ", _MATH_ENV_RE.sub(" ", text)))
    prose = re.sub(r"\\(?:[cC]ref|ref|eqref|autoref|label|url|href|input|include)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", _LAYOUT_CMD_RE.sub(" ", latex_text.strip_cites(no_env, " ")))
    prose_scan = _NUM_RANGE_SEP_RE.sub(" ", re.sub(r"[A-Za-z\\][_^]\{?[0-9]+\}?", " ", _NON_STAT_DESIGNATORS_RE.sub(" ", _TEX_DIM_RE.sub(" ", prose))))
    prose_nums = [m.group(0) for m in _STAT_NUM_RE.finditer(prose_scan)]
    table_nums = [m.group(0) for row in table_rows for m in _STAT_NUM_RE.finditer(_NUM_RANGE_SEP_RE.sub(" ", row))]
    p1_math, p1_parens = rds_paper_front_read.page1_density(text, strip_cites_fn=latex_text.strip_cites)
    import rds_paper_theory_ml as _rptm_f
    abs_g = _rptm_f.measure_abstract(raw_text)
    return {
        "table_rows": table_rows, "math_blocks": math_blocks, "cites": cites, "prose_nums": prose_nums,
        "all_nums": set(prose_nums) | set(table_nums), "hedges": len(_HEDGE_EN_RE.findall(prose)) + len(_HEDGE_ZH_RE.findall(prose)),
        "limitations_units": sum(_count_text_units(m.group(1)) for m in _LIMITATIONS_SEC_RE.finditer(text)),
        "page1_math": p1_math, "page1_parens": p1_parens,
        "abstract_words": int(abs_g.get("words") or 0), "abstract_chars": int(abs_g.get("arxiv_chars") or 0),
        "abstract_max_sent": int(abs_g.get("max_sent_words") or 0),
    }


def compare_texts(
    old_text: str, new_text: str, *, stage: str = "language", scope_allowance: int = 0,
    changed_files: list[str] | None = None, allow_cite_changes: bool = False, allow_math_changes: bool = False,
    require_delete_approval: bool = False, max_hedge_delta: int = 2, max_limitations_delta: int = 80,
) -> dict[str, Any]:
    """Compare old vs. new manuscript text under stage-separated edit discipline (science|story|language|visual)."""
    eff_stage = (stage or "language").strip().lower()
    if eff_stage not in STAGES: raise ValueError(f"unknown stage {stage!r}; expected one of {STAGES}")
    old_f, new_f, file_cls = extract_facts(old_text), extract_facts(new_text), classify_changed_files(changed_files)
    evidence_files, errors, warnings = file_cls["results"] + file_cls["code"], [], []
    added_rows, removed_rows = list((new_f["table_rows"] - old_f["table_rows"]).elements()), list((old_f["table_rows"] - new_f["table_rows"]).elements())
    table_changed = bool(added_rows or removed_rows)
    added_m, removed_m = list((new_f["math_blocks"] - old_f["math_blocks"]).elements()), list((old_f["math_blocks"] - new_f["math_blocks"]).elements())
    added_c, removed_c = sorted(new_f["cites"] - old_f["cites"]), sorted(old_f["cites"] - new_f["cites"])
    unexplained = sorted({tok for tok in new_f["prose_nums"] if not number_explained_by_old(tok, old_f["all_nums"])})
    hedge_delta, lim_delta = int(new_f["hedges"]) - int(old_f["hedges"]), int(new_f["limitations_units"]) - int(old_f["limitations_units"])
    if eff_stage == "science":
        if hedge_delta > scope_allowance and not (bool(evidence_files) or bool(added_m) or table_changed):
            errors.append(
                f"SCOPE-SCI-DISCLAIMER: science edit added +{hedge_delta} hedge/caveat clause(s) without changing "
                f"code, results, tables, or equations (allowed={scope_allowance}); fix evidence instead of adding disclaimers"
            )
        elif hedge_delta > max(1, scope_allowance):
            warnings.append(f"SCOPE-SCI-HEDGE: science edit added +{hedge_delta} hedge clauses alongside evidence changes; state scope once plainly")
    elif eff_stage == "story":
        if evidence_files: errors.append(f"SCOPE-STORY-EVIDENCE: story edit touched code/results ({', '.join(evidence_files[:4])})")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: story edit introduced number(s) not traceable to prior prose/tables: {', '.join(unexplained[:10])}")
        if not allow_math_changes and added_m: errors.append(f"MATH_CHANGED: story edit added +{len(added_m)} new display equation(s) (e.g. {added_m[0][:80]!r})")
        if table_changed and unexplained: errors.append("TABLE_ROW_CHANGED: story edit modified table contents with unexplained new values")
        if hedge_delta > 0: errors.append(f"SCOPE-STORY-HEDGE: story edit increased hedges by +{hedge_delta}; cut defensive clauses instead of adding them")
        if not allow_cite_changes and (added_c or removed_c): warnings.append(f"CITE_CHANGED: story edit altered citations (added={added_c[:6]}, removed={removed_c[:6]})")
    elif eff_stage == "visual":
        if evidence_files: errors.append(f"SCOPE-VIS-EVIDENCE: visual edit touched code/results ({', '.join(evidence_files[:4])})")
        if table_changed: errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during visual pass")
        if not allow_math_changes and (added_m or removed_m): errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during visual pass")
        if unexplained: errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: visual pass introduced unexplained numbers: {', '.join(unexplained[:10])}")
        if hedge_delta > 0: errors.append(f"SCOPE-VIS-HEDGE: visual pass added +{hedge_delta} hedge clause(s)")
    else:
        if evidence_files or file_cls["figures"]:
            errors.append(f"SCOPE-LANG-FILES: language pass touched non-prose files ({', '.join((evidence_files + file_cls['figures'])[:4])})")
        if table_changed:
            errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during polish (e.g. {(added_rows or removed_rows)[0][:90]!r})")
        if not allow_math_changes and (added_m or removed_m):
            errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during polish (e.g. {(added_m or removed_m)[0][:80]!r})")
        if not allow_cite_changes and (added_c or removed_c):
            errors.append(f"CITE_CHANGED: citation keys drifted during polish (added={added_c[:6]}, removed={removed_c[:6]})")
        if unexplained:
            errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: polish introduced number(s) not traceable to prior prose/tables: {', '.join(unexplained[:10])}")
        if hedge_delta > max_hedge_delta:
            warnings.append(
                f"HEDGE_INCREASE: defensive hedge phrases increased by +{hedge_delta} "
                f"({old_f['hedges']} -> {new_f['hedges']}); avoid papering over evidence gaps with caveats"
            )

    if lim_delta > max_limitations_delta:
        warnings.append(f"LIMITATIONS_BLOAT: Limitations grew by +{lim_delta} words/chars ({old_f['limitations_units']} -> {new_f['limitations_units']})")
    old_aw, new_aw = int(old_f.get("abstract_words") or 0), int(new_f.get("abstract_words") or 0)
    old_ac, new_ac = int(old_f.get("abstract_chars") or 0), int(new_f.get("abstract_chars") or 0)
    old_ams, new_ams = int(old_f.get("abstract_max_sent") or 0), int(new_f.get("abstract_max_sent") or 0)
    if (
        (new_aw > 200 and new_aw > old_aw)
        or (new_ac > 1_920 and new_ac > old_ac)
        or (new_ams >= 50 and new_ams > old_ams)
        or (old_aw >= 180 and new_aw - old_aw >= 15)
    ):
        warnings.append(
            f"ABSTRACT_BLOAT: Abstract grew/bloated ({old_aw}w/{old_ac}c -> {new_aw}w/{new_ac}c, max_sent={new_ams}w; "
            "target 130-190w, <=200w, <=1920 arXiv chars); relocate parenthetical/secondary extensions to §1/Body"
        )
    p1_dm, p1_dp = int(new_f["page1_math"]) - int(old_f["page1_math"]), int(new_f["page1_parens"]) - int(old_f["page1_parens"])
    if eff_stage in ("story", "language", "visual") and (p1_dm >= 2 or p1_dp >= 2 or (p1_dm > 0 and p1_dp > 0 and p1_dm + p1_dp >= 3)):
        warnings.append(
            f"PAGE1-CREEP: revision added +{p1_dm} inline math & +{p1_dp} explanatory paren(s) to Abstract/Intro; "
            "route complexity/norm/rebuttal details to §Method/§Ablation/Appendix instead of crowding Page 1"
        )
    import rds_paper_theory_ml as _rptm
    old_ee = {c for c, _ in _rptm.scan_edge_erosion(old_text)}
    for ec, em in _rptm.scan_edge_erosion(new_text):
        if ec not in old_ee:
            warnings.append(f"{ec}: {em}")
    deleted_sents: list[dict[str, Any]] = []
    if eff_stage in ("story", "language", "visual"):
        beh = rds_paper_behavior.analyze_edit_pair(old_text, new_text)
        errors.extend(e for e in (beh.get("errors") or []) if "BEHAV-LOSSY-SQUEEZE" in str(e))
        warnings.extend(w for w in (beh.get("warnings") or []) if "BEHAV-REBUTTAL-BLEED" in str(w))
        deleted_sents = list(beh.get("deleted_sentences") or [])
        for w in beh.get("warnings") or []:
            if "BEHAV-SENTENCE-DELETED" in str(w): (errors if require_delete_approval else warnings).append(w)

    return {
        "passed": not errors, "stage": eff_stage, "errors": errors, "warnings": warnings,
        "metrics": {
            "table_rows_old": sum(old_f["table_rows"].values()), "table_rows_new": sum(new_f["table_rows"].values()),
            "math_blocks_old": sum(old_f["math_blocks"].values()), "math_blocks_new": sum(new_f["math_blocks"].values()),
            "cites_old": len(old_f["cites"]), "cites_new": len(new_f["cites"]), "unexplained_new_nums": unexplained,
            "hedge_delta": hedge_delta, "limitations_delta": lim_delta, "page1_math_delta": p1_dm, "page1_parens_delta": p1_dp,
            "abstract_words_old": old_aw, "abstract_words_new": new_aw,
            "deleted_sentences": deleted_sents, "changed_files": {k: v for k, v in file_cls.items() if v},
        },
    }


def _collect_file_map(path: Path) -> dict[str, str]:
    if path.is_file(): return {path.name: path.read_text(encoding="utf-8-sig", errors="replace")}
    files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".tex", ".md"} and ".gate_" not in p.as_posix())
    return {p.relative_to(path).as_posix(): p.read_text(encoding="utf-8-sig", errors="replace") for p in files}


def _collect_dir_text(path: Path) -> str: return _FILE_BOUNDARY.join(_collect_file_map(path).values())


def _run_git_text(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)


def _git_root(path: Path) -> Path:
    cwd = path if path.is_dir() else path.parent
    proc = _run_git_text(["rev-parse", "--show-toplevel"], cwd)
    if proc.returncode != 0 or not proc.stdout.strip(): raise RuntimeError(f"not inside a git repository: {cwd}")
    return Path(proc.stdout.strip()).resolve()


def _read_git_tree_text(root: Path, ref: str, rel: str) -> str:
    proc = _run_git_text(["ls-tree", "-r", "--name-only", ref] + ([] if rel in ("", ".") else ["--", rel]), root)
    if proc.returncode != 0: raise RuntimeError(f"git ls-tree {ref} failed: {proc.stderr.strip()}")
    chunks: list[str] = []
    for f in sorted(ln for ln in proc.stdout.splitlines() if ln.lower().endswith((".tex", ".md"))):
        p = subprocess.run(["git", "-c", "core.quotepath=false", "show", f"{ref}:{f}"], cwd=root, capture_output=True, check=False)
        if p.returncode == 0: chunks.append(p.stdout.decode("utf-8-sig", errors="replace"))
    return _FILE_BOUNDARY.join(chunks)


def compare_git_ref(
    target: Path, since_ref: str, *, head_ref: str | None = None, stage: str = "language", scope_allowance: int = 0,
    allow_cite_changes: bool = False, allow_math_changes: bool = False, require_delete_approval: bool = False,
) -> dict[str, Any]:
    """Compare manuscript .tex/.md files under `target` against `since_ref` (vs. working tree or `head_ref`)."""
    tgt = target.expanduser().resolve()
    root = _git_root(tgt)
    rel = tgt.relative_to(root).as_posix()
    old_text = _read_git_tree_text(root, since_ref, rel)
    p_diff = _run_git_text(["diff", "--name-only", f"{since_ref}..{head_ref}" if head_ref else since_ref], root)
    changed = [ln.strip() for ln in (p_diff.stdout or "").splitlines() if ln.strip()] if p_diff.returncode == 0 else []
    new_text = _read_git_tree_text(root, head_ref, rel) if head_ref else _collect_dir_text(tgt)
    res = compare_texts(
        old_text, new_text, stage=stage, scope_allowance=scope_allowance, changed_files=changed,
        allow_cite_changes=allow_cite_changes, allow_math_changes=allow_math_changes, require_delete_approval=require_delete_approval,
    )
    res["since"], res["head"] = since_ref, head_ref or "WORKTREE"
    return res


def save_polish_snapshot(target: Path, out_path: Path) -> Path:
    tgt = target.expanduser().resolve()
    fmap = _collect_file_map(tgt)
    raw = _FILE_BOUNDARY.join(fmap.values())
    facts, out = extract_facts(raw), out_path.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "target": str(tgt), "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "raw_text": raw,
        "files": {k: hashlib.sha256(v.encode("utf-8")).hexdigest()[:16] for k, v in fmap.items()},
        "summary": {
            "table_rows": sum(facts["table_rows"].values()), "math_blocks": sum(facts["math_blocks"].values()),
            "cites": len(facts["cites"]), "hedges": facts["hedges"], "limitations_units": facts["limitations_units"],
        },
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def check_polish_snapshot(
    target: Path, snap_path: Path, *, stage: str = "language", scope_allowance: int = 0,
    allow_cite_changes: bool = False, allow_math_changes: bool = False, require_delete_approval: bool = False,
) -> dict[str, Any]:
    sp = snap_path.expanduser().resolve()
    if not sp.is_file(): raise FileNotFoundError(f"polish snapshot not found: {sp}")
    snap, new_fmap = json.loads(sp.read_text(encoding="utf-8-sig")), _collect_file_map(target.expanduser().resolve())
    of = snap.get("files")
    nh = {k: hashlib.sha256(v.encode("utf-8")).hexdigest()[:16] for k, v in new_fmap.items()} if isinstance(of, dict) else {}
    changed_files = sorted(k for k in (set(of) | set(nh)) if of.get(k) != nh.get(k)) if isinstance(of, dict) else None
    res = compare_texts(
        str(snap.get("raw_text") or ""), _FILE_BOUNDARY.join(new_fmap.values()), stage=stage, scope_allowance=scope_allowance,
        changed_files=changed_files, allow_cite_changes=allow_cite_changes, allow_math_changes=allow_math_changes,
        require_delete_approval=require_delete_approval,
    )
    res["snapshot"], res["snapshot_created_at"] = str(sp), snap.get("created_at")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", type=Path, nargs="?", default=None); ap.add_argument("--since", default=None)
    ap.add_argument("--head", default=None); ap.add_argument("--stage", choices=STAGES, default="language")
    ap.add_argument("--scope-allowance", type=int, default=0)
    for flg in ("--snapshot", "--check-snapshot", "--old", "--new"): ap.add_argument(flg, type=Path, default=None)
    for flg in ("--allow-cite-changes", "--allow-math-changes", "--no-silent-delete", "--json"): ap.add_argument(flg, action="store_true")
    args = ap.parse_args(argv)
    kw = {
        "stage": args.stage, "scope_allowance": args.scope_allowance, "allow_cite_changes": args.allow_cite_changes,
        "allow_math_changes": args.allow_math_changes, "require_delete_approval": args.no_silent_delete,
    }
    try:
        if args.snapshot is not None:
            if args.target is None: ap.error("target is required with --snapshot")
            print(f"POLISH SNAPSHOT SAVED -> {save_polish_snapshot(args.target, args.snapshot)}"); return 0
        if args.check_snapshot is not None:
            if args.target is None: ap.error("target is required with --check-snapshot")
            res = check_polish_snapshot(args.target, args.check_snapshot, **kw)
        elif args.old and args.new:
            res = compare_texts(_collect_dir_text(args.old.expanduser().resolve()), _collect_dir_text(args.new.expanduser().resolve()), **kw)
        elif args.since and args.target: res = compare_git_ref(args.target, args.since, head_ref=args.head, **kw)
        else: ap.error("provide `--snapshot`, `--check-snapshot`, `<target> --since <git_ref>`, or `--old <p1> --new <p2>`")
    except (OSError, RuntimeError, ValueError) as exc: print(f"polish_diff: {exc}", file=sys.stderr); return 2
    if args.json: print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"POLISH DIFF [{'PASS' if res['passed'] else 'FAIL'}]  errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for e in res["errors"]: print(f"  ERROR: {e}")
        for w in res["warnings"]: print(f"  WARN : {w}")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
