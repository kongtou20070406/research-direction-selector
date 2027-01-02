"""Side-effect-free workspace discovery, composable toolkits, hook signals, and model-family freshness."""

from __future__ import annotations

import datetime as dt
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Sequence

from . import fs

sys.dont_write_bytecode = True

_PROJECT_MARKERS = (".rds/state.json", ".agents/brief.json", "GOAL.md", "program.json", "NOTEBOOK.md", "STATUS.md", ".git")
_GATE_SUMMARY_RE = re.compile(r"errors\s+(\d+)\s*\|\s*sorry\s+(\d+)\s*\|\s*warnings\s+(\d+)")
_BIB_CMD_RE = re.compile(r"\\(?:bibliography|addbibresource)\{([^}]+)\}")
_PRUNE_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".hypothesis",
    ".gate_cache", "runs", "scratch", "lit", "literature", "external", "third_party", "vendor",
    "archive", "_archive", "legacy", "old", "tests", "wandb", "outputs", "checkpoints",
    "research_outputs", "figures", "data", "datasets", "logs", "build", "dist",
})
_PRUNE_PREFIXES, _EXCLUDED_TEX_DIRS = (".", "_", "figures_", "figs_"), frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", "archive", ".git"})
_FOCUS_TOK_RE = re.compile(r"[A-Za-z0-9]{3,}|[\u4e00-\u9fff]{2,}")

CONFIRM_TOK = (
    r"(?:选\s*[a-d]|[a-d]|ok(?:ay)?|yes|no|go|done|继续(?:吧)?|好的?|行|可以|确认|收到|执行|"
    r"去做吧|开始吧|下一步|就这样|没问题|按这个来|按方案来|同意)"
)
CONFIRM_RE = re.compile(rf"{CONFIRM_TOK}(?:[\s,，、;；.!。！？~～]+{CONFIRM_TOK})*[\s,，、;；.!。！？~～]*", re.I)
COMPACT_RE = re.compile(r"^\s*/compact(?:\s|$)", re.I)
FRONTIER_CONTINUATION_RE = re.compile(r"^\s*(?:继续|下一步|(?:continue|next|proceed|go\s+on)\b)", re.I)
RESUME_UTTERANCE_RE = re.compile(r"^\s*(?:resume(?:\s+handoff)?|继续(?:上次|主线)?|接续(?:上次|交接)?|换窗口继续)\s*[!！。.]*$", re.I)

UNIVERSAL_PROFILES, SUPPORTED_TOOLKITS = ("research", "paper", "dev", "hybrid"), ("math", "ml", "systems")
TOOLKIT_ALIASES: dict[str, str] = {
    **{k: "math" for k in ("math", "mathematics", "pure-math", "theory", "tcs", "formal")},
    **{k: "ml" for k in ("ml", "ai", "dl", "nlp", "cv", "rl", "empirical")},
    **{k: "systems" for k in ("systems", "system", "infra", "infrastructure", "sys", "compiler", "compilers", "hardware", "distributed", "kernel", "kernels", "os", "db")},
}
_MATH_EXEMPT = ("narr-abs-ci", "narr-abs-pval", "narr-prose-num-stuff", "page1-subject-ellipsis", "lab-report-register", "tab-no-dedicated-ablation")
_SYS_EXEMPT = ("narr-abs-pval", "page1-subject-ellipsis", "caption-dense")
TOOLKITS: dict[str, dict[str, Any]] = {
    k: {
        "label": lbl, "reference": f"skills/research-gate/references/{ref}", "optional_extra": ext,
        "default_venue": ven, "literature_sources": src, "solo_paper_gate_exempt": ex,
    }
    for k, lbl, ref, ext, ven, src, ex in (
        ("math", "Mathematics & Formal Proofs", "theory-construction.md", "formal", "math", ("arxiv", "openalex"), _MATH_EXEMPT),
        ("ml", "ML & Empirical Experiments", "formal-verification-pyramid.md", "paper", "icml", ("arxiv", "openalex"), ()),
        ("systems", "Systems & Hardware Infrastructure", "systems-toolkit.md", "companions", "mlsys", ("openalex", "arxiv"), _SYS_EXEMPT),
    )
}
PROJECT_PROFILES = ("empirical_ml", "pure_math_lean", "systems_compiler", "exploratory_solve", "knowledge_synthesis")
PROFILE_SPECS: dict[str, dict[str, Any]] = {
    k: {
        "toolkits": (tk,), "default_venue": v, "requires_random_seeds": s,
        "exempt_baroque_theory_drift": b, "exempt_helper_lemma_count": h, "exempt_hardware_caption_shorthand": c,
    }
    for k, tk, v, s, b, h, c in (
        ("empirical_ml", "ml", "icml", True, False, False, False),
        ("pure_math_lean", "math", "math", False, True, True, False),
        ("systems_compiler", "systems", "mlsys", False, True, False, True),
        ("exploratory_solve", "ml", "", False, False, True, True),
        ("knowledge_synthesis", "math", "", False, True, True, True),
    )
}
_FAMILY_MODEL_RE = re.compile(
    r"^(?:(?P<gpt>gpt)-(?P<gv>[0-9]+(?:\.[0-9]+)*)(?P<gs>-astra)"
    r"|(?P<claude>claude-(?:sonnet|opus|haiku))-(?P<cv>[0-9]{1,2}(?:[.-][0-9]{1,2})*)"
    r"|(?P<gemini>gemini)-(?P<mv>[0-9]+(?:\.[0-9]+)*)(?P<ms>-(?:pro|flash)(?:-preview)?))$", re.I,
)


def find_project_root(start: Path | None = None) -> Path:
    cur = (start or Path.cwd()).expanduser().resolve()
    probe = cur.parent if cur.is_file() else cur
    for _ in range(7):
        if any((probe / m).exists() for m in _PROJECT_MARKERS):
            return probe
        if probe.parent == probe:
            break
        probe = probe.parent
    return cur


def infer_domain_slug(project_root: Path | None) -> str:
    root = find_project_root(project_root)
    if isinstance(st := fs.read_json_safe(root / ".rds" / "state.json"), dict) and str(st.get("domain_slug") or "").strip():
        return str(st["domain_slug"]).strip().lower()
    brief = fs.read_json_safe(root / ".agents" / "brief.json") or {}
    return re.sub(r"[^a-z0-9._-]+", "-", str(brief.get("project") or brief.get("name") or root.name).strip().lower()).strip("-") or "default"


def _safe_child(paper_dir: Path, raw: Any, suffix: str) -> Path | None:
    if not isinstance(raw, (str, Path)) or not (s := str(raw).strip()):
        return None
    pdir_res = paper_dir.resolve()
    try:
        cand = (pdir_res / s).resolve(strict=True)
    except OSError:
        return None
    if not cand.is_file() or cand.suffix.lower() != suffix or not cand.is_relative_to(pdir_res):
        return None
    return None if (suffix == ".tex" and (_EXCLUDED_TEX_DIRS & set(cand.relative_to(pdir_res).parts[:-1]))) else cand


def _is_doc_root(p: Path) -> bool:
    try:
        clean = re.sub(r"(?<!\\)(?:\\\\)*%[^\n]*", "", p.read_text(encoding="utf-8-sig", errors="replace"))
    except OSError:
        return False
    return "\\begin{document}" in clean and not ("\\begin{tikzpicture}" in clean and "\\section" not in clean and "\\begin{abstract}" not in clean)


def _rank_tex(p: Path) -> tuple[int, str]:
    s = p.stem.lower()
    return (0 if s in ("main", "paper", "manuscript") else (1 if s.startswith(("main", "paper", "manuscript")) else 2), p.name.lower())


def _pick_main_tex(directory: Path, *, allow_any: bool = True) -> Path | None:
    texs = [s for p in sorted(directory.glob("*.tex")) if (s := _safe_child(directory, p.name, ".tex")) is not None]
    cands = [p for p in texs if _is_doc_root(p)] or (texs if allow_any else [])
    return min([p for p in cands if not p.stem.lower().endswith(("_zh", "-zh"))] or cands, key=_rank_tex) if cands else None


def _find_bib(paper_dir: Path | None, main_tex: Path | None) -> Path | None:
    if paper_dir is None or not paper_dir.is_dir():
        return None
    pdir_res = paper_dir.resolve()
    if main_tex is not None and main_tex.is_file() and main_tex.resolve().is_relative_to(pdir_res):
        for m in _BIB_CMD_RE.finditer(main_tex.read_text(encoding="utf-8-sig", errors="replace")):
            for raw in m.group(1).split(","):
                if not (name := raw.strip()):
                    continue
                bname = name if name.endswith(".bib") else f"{name}.bib"
                for base in dict.fromkeys((main_tex.resolve().parent, pdir_res)):
                    try:
                        cand = (base / bname).resolve(strict=True)
                    except OSError:
                        continue
                    if cand.is_file() and cand.suffix.lower() == ".bib" and cand.is_relative_to(pdir_res):
                        return cand
    return (bibs[0] if (bibs := sorted(paper_dir.glob("*.bib"))) else None)


def _layout_from_gate(paper_dir: Path, gate_cfg: Path) -> dict[str, Path | None]:
    cfg = fs.read_json_safe(gate_cfg) or {}
    mt = _safe_child(paper_dir, cfg.get("main_tex") or cfg.get("main"), ".tex") or _pick_main_tex(paper_dir)
    if str(cfg.get("pdf") or "").strip():
        pdf = _safe_child(paper_dir, cfg.get("pdf"), ".pdf")
    elif mt is not None:
        pdf = _safe_child(paper_dir, mt.with_suffix(".pdf"), ".pdf") or _safe_child(paper_dir, f"{mt.stem}.pdf", ".pdf")
    else:
        pdf = None
    return {"paper_dir": paper_dir, "gate_cfg": gate_cfg, "main_tex": mt, "pdf": pdf, "bib": _find_bib(paper_dir, mt)}


def _find_paper_layout(
    project_root: Path, hint: Path | None = None, *, focus: str = "", brief_paper_dir: str | None = None,
) -> dict[str, Path | None]:
    if hint is not None:
        h = hint.expanduser().resolve()
        if h.is_file():
            pdir, g, suf = h.parent, (h.parent / "paper_gate.json" if (h.parent / "paper_gate.json").is_file() else None), h.suffix.lower()
            if suf == ".bib":
                return {"paper_dir": pdir, "gate_cfg": g, "main_tex": None, "pdf": None, "bib": h}
            if suf == ".pdf":
                mt = h.with_suffix(".tex") if h.with_suffix(".tex").is_file() else None
                return {"paper_dir": pdir, "gate_cfg": g, "main_tex": mt, "pdf": h, "bib": _find_bib(pdir, mt)}
            pdf_c = h.with_suffix(".pdf") if (suf == ".tex" and h.with_suffix(".pdf").is_file()) else None
            if suf == ".tex" and g is not None:
                gcfg = fs.read_json_safe(g) or {}
                cfg_mt = _safe_child(pdir, gcfg.get("main_tex") or gcfg.get("main"), ".tex")
                if str(gcfg.get("pdf") or "").strip() and (cfg_mt is None or cfg_mt == h):
                    pdf_c = _safe_child(pdir, gcfg.get("pdf"), ".pdf")
            return {"paper_dir": pdir, "gate_cfg": g, "main_tex": h, "pdf": pdf_c, "bib": _find_bib(pdir, h if suf == ".tex" else None)}
        if h.is_dir():
            probe = h
            for _ in range(4):
                if (probe / "paper_gate.json").is_file():
                    return _layout_from_gate(probe, probe / "paper_gate.json")
                if probe == project_root or probe.parent == probe:
                    break
                probe = probe.parent
            project_root = h

    if brief_paper_dir:
        bp = Path(brief_paper_dir) if Path(brief_paper_dir).is_absolute() else (project_root / brief_paper_dir)
        if bp.is_dir():
            if (bp / "paper_gate.json").is_file():
                return _layout_from_gate(bp, bp / "paper_gate.json")
            mt = _pick_main_tex(bp)
            pdf = mt.with_suffix(".pdf") if (mt and mt.with_suffix(".pdf").is_file()) else None
            return {"paper_dir": bp, "gate_cfg": None, "main_tex": mt, "pdf": pdf, "bib": _find_bib(bp, mt)}

    focus_toks = {t.lower() for t in _FOCUS_TOK_RE.findall(focus or "")}
    gate_hits, tex_hits, queue, seen_dirs = [], [], [(project_root, 0)], set()
    while queue:
        cur, depth = queue.pop(0)
        if cur in seen_dirs:
            continue
        seen_dirs.add(cur)
        rel_str = cur.relative_to(project_root).as_posix().lower() if cur != project_root else ""
        overlap = sum(1 for tok in focus_toks if tok in rel_str)
        if (gp := cur / "paper_gate.json").is_file():
            try:
                gate_hits.append((overlap, -depth, gp.stat().st_mtime_ns, cur))
            except OSError:
                gate_hits.append((overlap, -depth, 0, cur))
        elif depth <= 3:
            if depth == 0 or cur.name.lower() in ("latex", "paper", "manuscript", "draft"):
                chosen = _pick_main_tex(cur)
            else:
                std = [p for p in sorted(cur.glob("*.tex")) if p.is_file() and p.name.lower() in ("main.tex", "main_en.tex", "paper.tex", "manuscript.tex")]
                chosen = min(std, key=_rank_tex) if std else None
            if chosen is not None:
                try:
                    tex_hits.append((overlap, -depth, chosen.stat().st_mtime_ns, cur, chosen))
                except OSError:
                    tex_hits.append((overlap, -depth, 0, cur, chosen))
        if depth < 4:
            try:
                for ch in sorted(p for p in cur.iterdir() if p.is_dir()):
                    if (low := ch.name.lower()) not in _PRUNE_DIRS and not low.startswith(_PRUNE_PREFIXES):
                        queue.append((ch, depth + 1))
            except OSError:
                pass
    if gate_hits:
        bd = max(gate_hits, key=lambda x: (x[0], x[1], x[2], str(x[3])))[3]
        return _layout_from_gate(bd, bd / "paper_gate.json")
    if tex_hits:
        _, _, _, pdir, mt = max(tex_hits, key=lambda x: (x[0], x[1], x[2], str(x[3])))
        pdf = mt.with_suffix(".pdf") if mt.with_suffix(".pdf").is_file() else None
        return {"paper_dir": pdir, "gate_cfg": None, "main_tex": mt, "pdf": pdf, "bib": _find_bib(pdir, mt)}
    return {"paper_dir": None, "gate_cfg": None, "main_tex": None, "pdf": None, "bib": None}


def _latest_file(roots: list[Path], pattern: str) -> Path | None:
    hits = [p for r in roots if r.is_dir() for p in r.rglob(pattern) if fs.is_safe_project_file(p, r, max_bytes=2 * 1024 * 1024)]
    return max(hits, key=lambda p: (p.stat().st_mtime_ns, str(p))) if hits else None


def _parse_status_md(path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"focus": "", "in_progress": "", "unbooked": ""}
    if not path.is_file():
        return out
    pfxs = (("- 当前主攻：", "focus"), ("- Current Focus:", "focus"), ("- 进行中：", "in_progress"), ("- In progress:", "in_progress"), ("- 已完成但未入账", "unbooked"))
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        ln = raw.strip()
        for prefix, key in pfxs:
            if ln.startswith(prefix):
                out[key] = ln[len(prefix):].lstrip("：: ").strip()
    return out


def _git_dirty_files(project_root: Path) -> list[str]:
    if not any((p / ".git").exists() for p in (project_root, *project_root.parents[:3])):
        return []
    win_kw = {"creationflags": fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(["git", "status", "--porcelain"], cwd=project_root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win_kw)
    except OSError:
        return []
    return [ln[3:].strip() for ln in proc.stdout.splitlines() if len(ln) > 3] if proc.returncode == 0 else []


def run_cache_dir(base_dir: Path) -> Path:
    return base_dir / ".gate_cache" / "rds_runs"


def make_run_dir(base_dir: Path, prefix: str) -> Path:
    out = run_cache_dir(base_dir) / f"{prefix}_{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def discover_workspace(start: Path | None = None, *, include_git: bool = True) -> dict[str, Any]:
    root = find_project_root(start)
    brief, st = (fs.read_json_safe(root / ".agents" / "brief.json") or {}), (fs.read_json_safe(root / ".rds" / "state.json") or {})
    sinfo, atrk = _parse_status_md(root / "STATUS.md"), (st.get("active_main_track") if isinstance(st.get("active_main_track"), dict) else {})
    focus = (
        sinfo["focus"] or str(atrk.get("title") or atrk.get("objective") or "").strip()
        or str((brief.get("focus") or {}).get("note") if isinstance(brief.get("focus"), dict) else (brief.get("focus") or ""))
    )
    layout = _find_paper_layout(root, hint=start, focus=focus, brief_paper_dir=(str(brief["paper_dir"]) if brief.get("paper_dir") else None))
    pdir, grep = layout["paper_dir"], None
    if pdir is not None and (rp := pdir / "paper_gate_report.md").is_file():
        if m := _GATE_SUMMARY_RE.search("\n".join(rp.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:6])):
            grep = {"path": str(rp), "errors": int(m.group(1)), "sorry": int(m.group(2)), "warnings": int(m.group(3))}
    sroots = [r for r in (
        run_cache_dir(pdir) if pdir else None, run_cache_dir(root), (pdir / ".rds") if pdir else None,
        root / ".rds", (pdir / "reviews") if pdir else None, root / "reviews",
    ) if r is not None]
    gc, dirty = (pdir or root) / ".gate_cache", (_git_dirty_files(root) if include_git else [])
    return {
        "project_root": str(root), "project_name": str(brief.get("project") or brief.get("name") or st.get("project_id") or root.name),
        "domain_slug": infer_domain_slug(root), "universal_profile": infer_universal_profile(root, has_paper=pdir is not None),
        "mode": str(brief.get("mode") or st.get("mode") or ("paper" if pdir else "probe")), "focus": focus,
        "status_in_progress": sinfo["in_progress"], "status_unbooked": sinfo["unbooked"], "program_counts": {},
        **{k: (str(layout[k]) if layout[k] else None) for k in ("paper_dir", "gate_cfg", "main_tex", "pdf", "bib")}, "gate_report": grep,
        **{k: (str(p) if (p := _latest_file(sroots, pat)) else None) for k, pat in (
            ("latest_pitch", "pitch_summary.json"), ("latest_panel", "panel_summary.json"),
            ("latest_compare", "compare_summary.json"), ("latest_advisor", "advisor_summary.json"),
        )},
        "polish_snapshot": str(ps) if (ps := gc / "polish_snapshot.json").is_file() else None,
        "prose_snapshot": str(ps2) if (ps2 := gc / "prose_snapshot.json").is_file() else None,
        "dirty_files": dirty, "dirty_tex_files": [f for f in dirty if f.lower().endswith(".tex")],
    }


def infer_universal_profile(project_root: Path | None, *, has_paper: bool | None = None) -> str:
    if project_root is None or not Path(project_root).is_dir():
        return "research"
    root = Path(project_root).resolve()
    if isinstance(st := fs.read_json_safe(root / ".rds" / "state.json"), dict) and (p := str(st.get("profile") or st.get("mode") or "").strip().lower()) in UNIVERSAL_PROFILES:
        return p
    paper = has_paper if has_paper is not None else ((root / "paper").is_dir() or (root / "papers").is_dir() or any(root.glob("*.tex")))
    research = (root / "GOAL.md").is_file() or (root / "cards").is_dir()
    dev = any((root / f).is_file() for f in ("pyproject.toml", "package.json", "Cargo.toml")) or (root / "tests").is_dir()
    return "hybrid" if (research and (paper or dev)) else ("research" if research else ("paper" if paper else ("dev" if dev else "research")))


def normalize_toolkits(raw: str | Sequence[str] | None, *, strict: bool = False) -> tuple[str, ...]:
    if raw is None:
        return ()
    tokens = [p.strip().lower() for item in ([raw] if isinstance(raw, str) else [x for x in raw if isinstance(x, str)]) for p in re.split(r"[,;\s+]+", item) if p.strip()]
    found, unknown = set(), []
    for tok in tokens:
        if tok in TOOLKIT_ALIASES:
            found.add(TOOLKIT_ALIASES[tok])
        elif tok not in ("all", "cross", "cross-disciplinary", "general", "science"):
            unknown.append(tok)
    if unknown and strict:
        raise ValueError(f"unsupported toolkit(s): {', '.join(unknown)} (expected {', '.join(SUPPORTED_TOOLKITS)}, or aliases like infra/theory)")
    return tuple(tk for tk in SUPPORTED_TOOLKITS if tk in found)


def literature_source_order(toolkits: Sequence[str] | None = None) -> tuple[str, ...]:
    return ("openalex", "arxiv") if normalize_toolkits(toolkits) == ("systems",) else ("arxiv", "openalex")


def paper_gate_exempt_checks(toolkits: Sequence[str] | None) -> tuple[str, ...]:
    return tuple(sorted(set.intersection(*(set(TOOLKITS[tk]["solo_paper_gate_exempt"]) for tk in norm)))) if (norm := normalize_toolkits(toolkits)) else ()


def infer_project_profile(project_root: Path | None, *, explicit: str = "") -> dict[str, Any]:
    if (exp := (explicit or "").strip().lower()) in PROFILE_SPECS:
        return {"profile": exp, "source": "explicit", **PROFILE_SPECS[exp]}
    if project_root is None or not Path(project_root).is_dir():
        return {"profile": "empirical_ml", "source": "default", **PROFILE_SPECS["empirical_ml"]}
    root = Path(project_root).resolve()
    if (dp := str((fs.read_json_safe(root / ".rds" / "session_pins.json") or {}).get("domain_profile") or "").strip().lower()) in PROFILE_SPECS:
        return {"profile": dp, "source": "session_pins", **PROFILE_SPECS[dp]}
    has_paper = (root / "paper").is_dir() or (root / "papers").is_dir() or any(root.glob("*.tex"))
    lean_cnt = len(list(root.glob("*.lean"))) + sum(len(list((root / d).rglob("*.lean"))) for d in ("proofs", "lean") if (root / d).is_dir())
    has_lean = (root / "lakefile.lean").is_file() or (root / "lakefile.toml").is_file() or lean_cnt > 0
    cpp_cnt = sum(len(list(root.glob(p))) for p in ("*.cu", "*.cpp")) + sum(
        len(list((root / d).glob(p))) for d in ("src", "csrc", "kernels", "include") if (root / d).is_dir() for p in ("*.cpp", "*.cu", "*.rs")
    )
    py_sys = any(any(root.glob(p)) for p in ("*profiler*.py", "*roofline*.py", "*kernel*.py"))
    if not py_sys and (root / "pyproject.toml").is_file():
        ptxt = (root / "pyproject.toml").read_text(encoding="utf-8-sig", errors="replace").lower()
        py_sys = any(k in ptxt for k in ("roofline", "compiler", "triton", "cuda-kernel", "proofline"))
    has_sys = (root / "CMakeLists.txt").is_file() or (root / "Cargo.toml").is_file() or cpp_cnt > 0 or py_sys
    has_ml = (
        any(root.glob("train*.py")) or (root / "cards").is_dir() or (root / "ledger" / "experiments.jsonl").is_file()
        or any((root / d).is_dir() and any((root / d).glob("train*.py")) for d in ("scripts", "src", "experiments"))
    )
    has_kb = (root / ".obsidian").is_dir() or (root / "知识库").is_dir() or (
        not (has_ml or has_lean or has_sys or has_paper or any(root.glob("*.py")) or (root / "GOAL.md").is_file()) and len(list(root.glob("*.md"))) >= 2
    )
    prof = (
        "knowledge_synthesis" if (has_kb and not (has_ml or has_lean or has_sys))
        else ("pure_math_lean" if (has_lean and not has_ml and (not has_sys or lean_cnt > cpp_cnt))
              else ("systems_compiler" if (has_sys and not has_ml) else ("exploratory_solve" if not (has_paper or has_ml) else "empirical_ml")))
    )
    return {"profile": prof, "source": "inferred", **PROFILE_SPECS[prof]}


def model_family_parts(name: str) -> tuple[str, str, tuple[int, ...], str, bool, str, str] | None:
    body, sep, tag = str(name or "").strip().partition("@")
    provider, slash, bare = body.partition("/") if "/" in body else ("", "", body)
    if (slash and (not provider or not bare or "/" in bare)) or not (m := _FAMILY_MODEL_RE.fullmatch(bare)):
        return None
    fam, vraw, suf = (
        ("gpt", m.group("gv"), m.group("gs").lower()) if m.group("gpt")
        else ((m.group("claude").lower(), m.group("cv"), "") if m.group("claude") else ("gemini", m.group("mv"), m.group("ms").lower()))
    )
    ver = tuple(int(p) for p in re.split(r"[.-]", vraw))
    while len(ver) > 1 and ver[-1] == 0:
        ver = ver[:-1]
    return fam, suf, ver, bare, bool(slash), provider, sep + tag


def resolve_latest_in_family(model: str, online_models: set[str] | None) -> str:
    if (base := model_family_parts(model)) is None or not online_models:
        return model
    fam, suf, ver, _, qual, prov, tag = base
    best, chosen = None, ""
    for cand in online_models:
        if not (parts := model_family_parts(cand)) or (parts[0], parts[1]) != (fam, suf) or parts[4] != qual:
            continue
        if (parts[6] and parts[6] != tag) or (qual and parts[5].lower() != prov.lower()) or parts[2] <= ver:
            continue
        if best is None or (parts[2], parts[3]) > best:
            best, chosen = (parts[2], parts[3]), parts[3]
    return (f"{prov}/{chosen}{tag}" if qual else f"{chosen}{tag}") if chosen else model


def is_excluded_model(model: str, excluded: set[str], provider_fn) -> bool:
    if not (low := model.strip().lower()):
        return False
    body, prov = low.partition("@")[0], provider_fn(low)
    return low in excluded or body in excluded or body.split("/", 1)[-1] in excluded or (bool(prov) and prov in excluded)
