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

import argparse
from collections import Counter
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import latex_text  # noqa: E402
from latex_text import strip_tex_comments as _strip_comments  # noqa: E402

_FILE_BOUNDARY = "\n% --- RDS_FILE_BOUNDARY ---\n"

_MATH_ENV_RE = re.compile(
    r"\\begin\{(equation\*?|align\*?|gather\*?|multline\*?|flalign\*?|eqnarray\*?)\}(.*?)\\end\{\1\}",
    re.S,
)
_BRACKET_MATH_RE = re.compile(r"(?<!\\)\\\[(.*?)(?<!\\)\\\]", re.S)
_TABLE_ENV_RE = re.compile(r"\\begin\{(tabular\*?|tabularx|longtable)\}(.*?)\\end\{\1\}", re.S)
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
_STAT_NUM_RE = re.compile(r"(?<![A-Za-z_\\])(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s*\\%|%)?|(?<![A-Za-z0-9_\\])\.\d+(?:\s*\\%|%)?")
_HEDGE_EN_RE = re.compile(
    r"\b(?:although|albeit|caveat|to\s+some\s+extent|to\s+a\s+limited\s+extent|"
    r"within\s+the\s+scope\s+of\s+(?:this|our)|in\s+our\s+(?:tested|experimental)\s+setting|"
    r"we\s+(?:acknowledge|caution|do\s+not\s+claim)\b|it\s+should\s+be\s+noted\s+that|"
    r"may\s+not\s+(?:generali[sz]e|hold|transfer)|this\s+does\s+not\s+(?:imply|establish))\b",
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
            if name in ("number_provenance.json", "polish_snapshot.json", "prose_snapshot.json"):
                out["tex"].append(p)
            else:
                out["results"].append(p)
        elif low.endswith((".tex", ".sty", ".cls", ".md")):
            out["tex"].append(p)
        elif low.endswith(".bib"):
            out["bib"].append(p)
        elif "figures" in parts or low.endswith((".pdf", ".png", ".svg", ".html", ".jpg")):
            out["figures"].append(p)
        elif low.endswith((".py", ".sh", ".ipynb", ".yaml", ".yml", ".toml")):
            out["code"].append(p)
        else:
            out["other"].append(p)
    return out


def _extract_tex_body(chunk: str) -> str:
    text = _strip_comments(chunk)
    if "\\begin{document}" in text:
        text = text.split("\\begin{document}", 1)[1]
        if "\\end{document}" in text:
            text = text.split("\\end{document}", 1)[0]
    return text


def _norm_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _parse_num_token(tok: str) -> tuple[float, int, bool] | None:
    s = tok.strip().replace("\\", "").replace(" ", "").replace(",", "")
    is_pct = s.endswith("%")
    if is_pct:
        s = s[:-1]
    if not s:
        return None
    try:
        val = float(s)
    except ValueError:
        return None
    decimals = len(s.split(".", 1)[1]) if "." in s else 0
    return val, decimals, is_pct


def number_explained_by_old(tok: str, old_tokens: set[str]) -> bool:
    """Return True if `tok` matches an old number verbatim or via legitimate rounding / ratio<->percent conversion."""
    norm_new = tok.strip().replace("\\", "").replace(" ", "").replace(",", "")
    if norm_new in {t.strip().replace("\\", "").replace(" ", "").replace(",", "") for t in old_tokens}:
        return True
    parsed = _parse_num_token(tok)
    if parsed is None:
        return True
    v_new, dec_new, is_pct_new = parsed
    # Single-digit non-decimal integers without '%' (e.g. "3 steps", "2 baselines") are structural prose counts
    if dec_new == 0 and not is_pct_new and abs(v_new) < 10:
        return True
    tol = 0.55 * (10.0 ** (-dec_new)) + 1e-9
    old_vals: list[float] = []
    for ot in old_tokens:
        op = _parse_num_token(ot)
        if op is None:
            continue
        v_old, _, is_pct_old = op
        old_vals.append(v_old)
        scales = [1.0]
        if is_pct_new and not is_pct_old:
            scales.append(100.0)
        elif is_pct_old and not is_pct_new:
            scales.append(0.01)
        elif not is_pct_new and not is_pct_old:
            scales.extend([100.0, 0.01])
        for sc in scales:
            cand = v_old * sc
            if abs(cand - v_new) <= tol:
                return True
    # Allow derived summary anchors from pairs of existing numbers (diff, ratio "2x", relative % change)
    uniq = sorted(set(old_vals))[:_MAX_PAIR_POOL]
    for i, a in enumerate(uniq):
        for b in uniq[i + 1 :]:
            cands = [b - a]
            if abs(a) > 1e-12:
                cands.extend([b / a, (b - a) / abs(a) * 100.0])
            if abs(b) > 1e-12:
                cands.append((b - a) / abs(b) * 100.0)
            for c in cands:
                if abs(c - v_new) <= tol or abs(c * 100.0 - v_new) <= tol:
                    return True
    return False


def _count_text_units(text: str) -> int:
    clean = re.sub(r"\\[a-zA-Z]+\*?(?:\[[^\]]*\])?", " ", text)
    en_words = len(re.findall(r"[A-Za-z]{2,}", clean))
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", clean))
    return en_words + zh_chars


def extract_facts(raw_text: str) -> dict[str, Any]:
    chunks = raw_text.split(_FILE_BOUNDARY) if _FILE_BOUNDARY in raw_text else [raw_text]
    text = "\n\n".join(_extract_tex_body(c) for c in chunks)

    math_blocks: Counter[str] = Counter()
    for m in _MATH_ENV_RE.finditer(text):
        math_blocks[_norm_ws(m.group(2))] += 1
    for m in _BRACKET_MATH_RE.finditer(text):
        math_blocks[_norm_ws(m.group(1))] += 1

    table_rows: Counter[str] = Counter()
    for m in _TABLE_ENV_RE.finditer(text):
        body = m.group(2)
        # Drop leading column spec `{...}` (and optional width arg for tabularx/tabular*)
        body = re.sub(r"^\s*(?:\[[^\]]*\])?(?:\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}){1,2}", "", body, count=1)
        for row in body.split("\\\\"):
            nr = _norm_ws(row)
            if nr and not _RULE_ONLY_RE.fullmatch(nr):
                table_rows[nr] += 1

    cites: set[str] = set(latex_text.cite_keys(text))

    # Prose with display math, tables, citations, refs, labels, layout settings, and model designators stripped
    prose = _MATH_ENV_RE.sub(" ", text)
    prose = _BRACKET_MATH_RE.sub(" ", prose)
    prose = _TABLE_ENV_RE.sub(" ", prose)
    prose = latex_text.strip_cites(prose, " ")
    prose = _LAYOUT_CMD_RE.sub(" ", prose)
    prose = re.sub(r"\\(?:[cC]ref|ref|eqref|autoref|label|url|href|input|include)\*?(?:\[[^\]]*\])*\{[^}]*\}", " ", prose)
    prose_for_nums = _TEX_DIM_RE.sub(" ", prose)
    prose_for_nums = _NON_STAT_DESIGNATORS_RE.sub(" ", prose_for_nums)
    prose_for_nums = re.sub(r"[A-Za-z\\][_^]\{?[0-9]+\}?", " ", prose_for_nums)
    prose_nums = [m.group(0) for m in _STAT_NUM_RE.finditer(prose_for_nums)]

    # Include numbers from tables as valid rounding sources for prose summary anchors
    table_nums = [m.group(0) for row in table_rows for m in _STAT_NUM_RE.finditer(row)]
    all_old_sources = set(prose_nums) | set(table_nums)

    hedges = len(_HEDGE_EN_RE.findall(prose)) + len(_HEDGE_ZH_RE.findall(prose))
    lim_units = sum(_count_text_units(m.group(1)) for m in _LIMITATIONS_SEC_RE.finditer(text))

    return {
        "table_rows": table_rows,
        "math_blocks": math_blocks,
        "cites": cites,
        "prose_nums": prose_nums,
        "all_nums": all_old_sources,
        "hedges": hedges,
        "limitations_units": lim_units,
    }


def compare_texts(
    old_text: str,
    new_text: str,
    *,
    stage: str = "language",
    scope_allowance: int = 0,
    changed_files: list[str] | None = None,
    allow_cite_changes: bool = False,
    allow_math_changes: bool = False,
    max_hedge_delta: int = 2,
    max_limitations_delta: int = 80,
) -> dict[str, Any]:
    """Compare old vs. new manuscript text under stage-separated edit discipline (science|story|language|visual)."""
    eff_stage = (stage or "language").strip().lower()
    if eff_stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; expected one of {STAGES}")
    old_f, new_f = extract_facts(old_text), extract_facts(new_text)
    file_cls = classify_changed_files(changed_files)
    evidence_files = file_cls["results"] + file_cls["code"]
    errors: list[str] = []
    warnings: list[str] = []

    added_rows = list((new_f["table_rows"] - old_f["table_rows"]).elements())
    removed_rows = list((old_f["table_rows"] - new_f["table_rows"]).elements())
    table_changed = bool(added_rows or removed_rows)
    added_m = list((new_f["math_blocks"] - old_f["math_blocks"]).elements())
    removed_m = list((old_f["math_blocks"] - new_f["math_blocks"]).elements())
    added_c = sorted(new_f["cites"] - old_f["cites"])
    removed_c = sorted(old_f["cites"] - new_f["cites"])
    unexplained = sorted({
        tok for tok in new_f["prose_nums"]
        if not number_explained_by_old(tok, old_f["all_nums"])
    })
    hedge_delta = int(new_f["hedges"]) - int(old_f["hedges"])
    lim_delta = int(new_f["limitations_units"]) - int(old_f["limitations_units"])

    if eff_stage == "science":
        evidence_changed = bool(evidence_files) or bool(added_m) or table_changed
        if hedge_delta > scope_allowance and not evidence_changed:
            errors.append(
                f"SCOPE-SCI-DISCLAIMER: science edit added +{hedge_delta} hedge/caveat clause(s) without changing "
                f"code, results, tables, or equations (allowed={scope_allowance}); fix evidence instead of adding disclaimers"
            )
        elif hedge_delta > max(1, scope_allowance):
            warnings.append(
                f"SCOPE-SCI-HEDGE: science edit added +{hedge_delta} hedge clauses alongside evidence changes; state scope once plainly"
            )
    elif eff_stage == "story":
        if evidence_files:
            errors.append(f"SCOPE-STORY-EVIDENCE: story edit touched code/results ({', '.join(evidence_files[:4])})")
        if unexplained:
            errors.append(
                f"PROSE_NEW_UNEXPLAINED_NUM: story edit introduced number(s) not traceable to prior prose/tables: {', '.join(unexplained[:10])}"
            )
        if not allow_math_changes and added_m:
            errors.append(f"MATH_CHANGED: story edit added +{len(added_m)} new display equation(s) (e.g. {added_m[0][:80]!r})")
        if table_changed and unexplained:
            errors.append("TABLE_ROW_CHANGED: story edit modified table contents with unexplained new values")
        if hedge_delta > 0:
            errors.append(f"SCOPE-STORY-HEDGE: story edit increased hedges by +{hedge_delta}; cut defensive clauses instead of adding them")
        if not allow_cite_changes and (added_c or removed_c):
            warnings.append(f"CITE_CHANGED: story edit altered citations (added={added_c[:6]}, removed={removed_c[:6]})")
    elif eff_stage == "visual":
        if evidence_files:
            errors.append(f"SCOPE-VIS-EVIDENCE: visual edit touched code/results ({', '.join(evidence_files[:4])})")
        if table_changed:
            errors.append(f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during visual pass")
        if not allow_math_changes and (added_m or removed_m):
            errors.append(f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during visual pass")
        if unexplained:
            errors.append(f"PROSE_NEW_UNEXPLAINED_NUM: visual pass introduced unexplained numbers: {', '.join(unexplained[:10])}")
        if hedge_delta > 0:
            errors.append(f"SCOPE-VIS-HEDGE: visual pass added +{hedge_delta} hedge clause(s)")
    else:
        # Default strict `language` polish guard (backward compatible)
        if evidence_files or file_cls["figures"]:
            errors.append(f"SCOPE-LANG-FILES: language pass touched non-prose files ({', '.join((evidence_files + file_cls['figures'])[:4])})")
        if table_changed:
            sample = (added_rows or removed_rows)[0][:90]
            errors.append(
                f"TABLE_ROW_CHANGED: +{len(added_rows)}/-{len(removed_rows)} table row(s) changed during polish (e.g. {sample!r})"
            )
        if not allow_math_changes and (added_m or removed_m):
            sample = (added_m or removed_m)[0][:80]
            errors.append(
                f"MATH_CHANGED: +{len(added_m)}/-{len(removed_m)} display equation(s) changed during polish (e.g. {sample!r})"
            )
        if not allow_cite_changes and (added_c or removed_c):
            errors.append(
                f"CITE_CHANGED: citation keys drifted during polish (added={added_c[:6]}, removed={removed_c[:6]})"
            )
        if unexplained:
            errors.append(
                f"PROSE_NEW_UNEXPLAINED_NUM: polish introduced number(s) not traceable to prior prose/tables: {', '.join(unexplained[:10])}"
            )
        if hedge_delta > max_hedge_delta:
            warnings.append(
                f"HEDGE_INCREASE: defensive hedge phrases increased by +{hedge_delta} ({old_f['hedges']} -> {new_f['hedges']}); avoid papering over evidence gaps with caveats"
            )

    if lim_delta > max_limitations_delta:
        warnings.append(
            f"LIMITATIONS_BLOAT: Limitations grew by +{lim_delta} words/chars ({old_f['limitations_units']} -> {new_f['limitations_units']})"
        )

    return {
        "passed": not errors,
        "stage": eff_stage,
        "errors": errors,
        "warnings": warnings,
        "metrics": {
            "table_rows_old": sum(old_f["table_rows"].values()),
            "table_rows_new": sum(new_f["table_rows"].values()),
            "math_blocks_old": sum(old_f["math_blocks"].values()),
            "math_blocks_new": sum(new_f["math_blocks"].values()),
            "cites_old": len(old_f["cites"]),
            "cites_new": len(new_f["cites"]),
            "unexplained_new_nums": unexplained,
            "hedge_delta": hedge_delta,
            "limitations_delta": lim_delta,
            "changed_files": {k: v for k, v in file_cls.items() if v},
        },
    }


def _collect_dir_text(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding="utf-8-sig", errors="replace")
    files = sorted(p for p in path.rglob("*") if p.is_file() and p.suffix.lower() in {".tex", ".md"} and ".gate_" not in p.as_posix())
    return _FILE_BOUNDARY.join(p.read_text(encoding="utf-8-sig", errors="replace") for p in files)


def _git_root(path: Path) -> Path:
    cwd = path if path.is_dir() else path.parent
    proc = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"not inside a git repository: {cwd}")
    return Path(proc.stdout.strip()).resolve()


def compare_git_ref(
    target: Path,
    since_ref: str,
    *,
    head_ref: str | None = None,
    stage: str = "language",
    scope_allowance: int = 0,
    allow_cite_changes: bool = False,
    allow_math_changes: bool = False,
) -> dict[str, Any]:
    """Compare manuscript .tex/.md files under `target` against `since_ref` (vs. working tree or `head_ref`)."""
    tgt = target.expanduser().resolve()
    root = _git_root(tgt)
    rel = tgt.relative_to(root).as_posix()
    ls_cmd = ["git", "ls-tree", "-r", "--name-only", since_ref] + ([] if rel in ("", ".") else ["--", rel])
    proc_ls = subprocess.run(ls_cmd, cwd=root, capture_output=True, text=True, check=False)
    if proc_ls.returncode != 0:
        raise RuntimeError(f"git ls-tree {since_ref} failed: {proc_ls.stderr.strip()}")
    old_files = sorted(f for f in proc_ls.stdout.splitlines() if f.lower().endswith((".tex", ".md")))
    old_chunks: list[str] = []
    for f in old_files:
        p = subprocess.run(["git", "show", f"{since_ref}:{f}"], cwd=root, capture_output=True, check=False)
        if p.returncode == 0:
            old_chunks.append(p.stdout.decode("utf-8-sig", errors="replace"))
    old_text = _FILE_BOUNDARY.join(old_chunks)

    diff_args = ["git", "diff", "--name-only", f"{since_ref}..{head_ref}" if head_ref else since_ref]
    p_diff = subprocess.run(diff_args, cwd=root, capture_output=True, text=True, check=False)
    changed = [ln.strip() for ln in (p_diff.stdout or "").splitlines() if ln.strip()] if p_diff.returncode == 0 else []

    if head_ref:
        ls_new = ["git", "ls-tree", "-r", "--name-only", head_ref] + ([] if rel in ("", ".") else ["--", rel])
        p_ln = subprocess.run(ls_new, cwd=root, capture_output=True, text=True, check=False)
        if p_ln.returncode != 0:
            raise RuntimeError(f"git ls-tree {head_ref} failed: {p_ln.stderr.strip()}")
        new_files = sorted(f for f in p_ln.stdout.splitlines() if f.lower().endswith((".tex", ".md")))
        new_chunks = []
        for f in new_files:
            p = subprocess.run(["git", "show", f"{head_ref}:{f}"], cwd=root, capture_output=True, check=False)
            if p.returncode == 0:
                new_chunks.append(p.stdout.decode("utf-8-sig", errors="replace"))
        new_text = _FILE_BOUNDARY.join(new_chunks)
    else:
        new_text = _collect_dir_text(tgt)

    res = compare_texts(
        old_text,
        new_text,
        stage=stage,
        scope_allowance=scope_allowance,
        changed_files=changed,
        allow_cite_changes=allow_cite_changes,
        allow_math_changes=allow_math_changes,
    )
    res["since"] = since_ref
    res["head"] = head_ref or "WORKTREE"
    return res


def save_polish_snapshot(target: Path, out_path: Path) -> Path:
    """Persist pre-polish manuscript text to JSON so `--check-snapshot` needs no git commit."""
    tgt = target.expanduser().resolve()
    raw = _collect_dir_text(tgt)
    facts = extract_facts(raw)
    out = out_path.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "target": str(tgt),
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "raw_text": raw,
        "summary": {
            "table_rows": sum(facts["table_rows"].values()),
            "math_blocks": sum(facts["math_blocks"].values()),
            "cites": len(facts["cites"]),
            "hedges": facts["hedges"],
            "limitations_units": facts["limitations_units"],
        },
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return out


def check_polish_snapshot(
    target: Path,
    snap_path: Path,
    *,
    stage: str = "language",
    scope_allowance: int = 0,
    allow_cite_changes: bool = False,
    allow_math_changes: bool = False,
) -> dict[str, Any]:
    """Compare current manuscript under `target` against a saved polish snapshot."""
    sp = snap_path.expanduser().resolve()
    if not sp.is_file():
        raise FileNotFoundError(f"polish snapshot not found: {sp}")
    snap = json.loads(sp.read_text(encoding="utf-8-sig"))
    old_text = str(snap.get("raw_text") or "")
    new_text = _collect_dir_text(target.expanduser().resolve())
    res = compare_texts(
        old_text,
        new_text,
        stage=stage,
        scope_allowance=scope_allowance,
        allow_cite_changes=allow_cite_changes,
        allow_math_changes=allow_math_changes,
    )
    res["snapshot"] = str(sp)
    res["snapshot_created_at"] = snap.get("created_at")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("target", type=Path, nargs="?", default=None, help="Paper directory or .tex file")
    ap.add_argument("--since", default=None, help="Git ref/commit to compare against (working tree or --head)")
    ap.add_argument("--head", default=None, help="Optional target git ref (default: working tree)")
    ap.add_argument("--stage", choices=STAGES, default="language", help="Edit stage contract (science|story|language|visual)")
    ap.add_argument("--scope-allowance", type=int, default=0, help="Allowed scope/hedge additions for legitimate estimand narrowing in science stage")
    ap.add_argument("--snapshot", type=Path, default=None, help="Save pre-polish snapshot JSON at this path and exit")
    ap.add_argument("--check-snapshot", type=Path, default=None, help="Compare current target against saved snapshot JSON")
    ap.add_argument("--old", type=Path, default=None, help="Snapshot file/directory before polish (non-git mode)")
    ap.add_argument("--new", type=Path, default=None, help="Snapshot file/directory after polish (non-git mode)")
    ap.add_argument("--allow-cite-changes", action="store_true")
    ap.add_argument("--allow-math-changes", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    try:
        if args.snapshot is not None:
            if args.target is None:
                ap.error("target is required with --snapshot")
            saved = save_polish_snapshot(args.target, args.snapshot)
            print(f"POLISH SNAPSHOT SAVED -> {saved}")
            return 0
        if args.check_snapshot is not None:
            if args.target is None:
                ap.error("target is required with --check-snapshot")
            res = check_polish_snapshot(
                args.target,
                args.check_snapshot,
                stage=args.stage,
                scope_allowance=args.scope_allowance,
                allow_cite_changes=args.allow_cite_changes,
                allow_math_changes=args.allow_math_changes,
            )
        elif args.old and args.new:
            res = compare_texts(
                _collect_dir_text(args.old.expanduser().resolve()),
                _collect_dir_text(args.new.expanduser().resolve()),
                stage=args.stage,
                scope_allowance=args.scope_allowance,
                allow_cite_changes=args.allow_cite_changes,
                allow_math_changes=args.allow_math_changes,
            )
        elif args.since and args.target:
            res = compare_git_ref(
                args.target,
                args.since,
                head_ref=args.head,
                stage=args.stage,
                scope_allowance=args.scope_allowance,
                allow_cite_changes=args.allow_cite_changes,
                allow_math_changes=args.allow_math_changes,
            )
        else:
            ap.error("provide `--snapshot`, `--check-snapshot`, `<target> --since <git_ref>`, or `--old <p1> --new <p2>`")
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"polish_diff: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if res["passed"] else "FAIL"
        print(f"POLISH DIFF [{status}]  errors={len(res['errors'])} warnings={len(res['warnings'])}")
        for e in res["errors"]:
            print(f"  ERROR: {e}")
        for w in res["warnings"]:
            print(f"  WARN : {w}")
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
