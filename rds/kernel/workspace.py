"""Side-effect-free workspace discovery, composable toolkits, hook signals, and model-family freshness (`rds.kernel.workspace`)."""

from __future__ import annotations

import datetime as dt
import os
import re
import stat
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Sequence

from . import fs

sys.dont_write_bytecode = True

# ---------------------------------------------------------------------------
# Workspace & artifact discovery
# ---------------------------------------------------------------------------

_PROJECT_MARKERS = (".rds/state.json", ".agents/brief.json", "GOAL.md", "program.json", "NOTEBOOK.md", "STATUS.md", ".git")
_GATE_SUMMARY_RE = re.compile(r"errors\s+(\d+)\s*\|\s*sorry\s+(\d+)\s*\|\s*warnings\s+(\d+)")
_BIB_CMD_RE = re.compile(r"\\(?:bibliography|addbibresource)\{([^}]+)\}")
_PRUNE_DIRS = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".hypothesis",
    ".gate_cache", "runs", "scratch", "lit", "literature", "external", "third_party", "vendor",
    "archive", "_archive", "legacy", "old", "tests", "wandb", "outputs", "checkpoints",
    "research_outputs", "figures", "data", "datasets", "logs", "build", "dist",
})
_PRUNE_PREFIXES = (".", "_", "figures_", "figs_")
_EXCLUDED_TEX_DIRS = frozenset({".gate_cache", ".gate_backup", "reviews", "review_out", "archive", ".git"})
_FOCUS_TOK_RE = re.compile(r"[A-Za-z0-9]{3,}|[\u4e00-\u9fff]{2,}")

# ---------------------------------------------------------------------------
# Hook signal patterns (single source for router, taste/brief & frontier_align)
# ---------------------------------------------------------------------------

CONFIRM_TOK = (
    r"(?:选\s*[a-d]|[a-d]|ok(?:ay)?|yes|no|go|done|"
    r"继续(?:吧)?|好的?|行|可以|确认|收到|执行|"
    r"去做吧|开始吧|下一步|就这样|没问题|按这个来|按方案来|同意)"
)
CONFIRM_RE = re.compile(
    rf"{CONFIRM_TOK}(?:[\s,，、;；.!。！？~～]+{CONFIRM_TOK})*[\s,，、;；.!。！？~～]*",
    re.I,
)
COMPACT_RE = re.compile(r"^\s*/compact(?:\s|$)", re.I)
FRONTIER_CONTINUATION_RE = re.compile(
    r"^\s*(?:继续|下一步|(?:continue|next|proceed|go\s+on)\b)",
    re.I,
)
RESUME_UTTERANCE_RE = re.compile(
    r"^\s*(?:resume(?:\s+handoff)?|继续(?:上次|主线)?|接续(?:上次|交接)?|换窗口继续)\s*[!！。.]*$",
    re.I,
)

# ---------------------------------------------------------------------------
# Universal project profiles & composable toolkits
# ---------------------------------------------------------------------------

UNIVERSAL_PROFILES: tuple[str, ...] = ("research", "paper", "dev", "hybrid")
SUPPORTED_TOOLKITS: tuple[str, ...] = ("math", "ml", "systems")

TOOLKIT_ALIASES: dict[str, str] = {
    "math": "math", "mathematics": "math", "pure-math": "math", "theory": "math", "tcs": "math", "formal": "math",
    "ml": "ml", "ai": "ml", "dl": "ml", "nlp": "ml", "cv": "ml", "rl": "ml", "empirical": "ml",
    "systems": "systems", "system": "systems", "infra": "systems", "infrastructure": "systems", "sys": "systems",
    "compiler": "systems", "compilers": "systems", "hardware": "systems", "distributed": "systems",
    "kernel": "systems", "kernels": "systems", "os": "systems", "db": "systems",
}

TOOLKITS: dict[str, dict[str, Any]] = {
    "math": {
        "label": "Mathematics & Formal Proofs",
        "reference": "skills/research-gate/references/theory-construction.md",
        "optional_extra": "formal",
        "default_venue": "math",
        "literature_sources": ("arxiv", "openalex"),
        "solo_paper_gate_exempt": (
            "narr-abs-ci", "narr-abs-pval", "narr-prose-num-stuff",
            "page1-subject-ellipsis", "lab-report-register", "tab-no-dedicated-ablation",
        ),
    },
    "ml": {
        "label": "ML & Empirical Experiments",
        "reference": "skills/research-gate/references/formal-verification-pyramid.md",
        "optional_extra": "paper",
        "default_venue": "icml",
        "literature_sources": ("arxiv", "openalex"),
        "solo_paper_gate_exempt": (),
    },
    "systems": {
        "label": "Systems & Hardware Infrastructure",
        "reference": "skills/research-gate/references/systems-toolkit.md",
        "optional_extra": "companions",
        "default_venue": "mlsys",
        "literature_sources": ("openalex", "arxiv"),
        "solo_paper_gate_exempt": ("narr-abs-pval", "page1-subject-ellipsis", "caption-dense"),
    },
}

PROJECT_PROFILES: tuple[str, ...] = (
    "empirical_ml", "pure_math_lean", "systems_compiler", "exploratory_solve", "knowledge_synthesis",
)

PROFILE_SPECS: dict[str, dict[str, Any]] = {
    "empirical_ml": {
        "toolkits": ("ml",), "default_venue": "icml", "requires_random_seeds": True,
        "exempt_baroque_theory_drift": False, "exempt_helper_lemma_count": False, "exempt_hardware_caption_shorthand": False,
    },
    "pure_math_lean": {
        "toolkits": ("math",), "default_venue": "math", "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True, "exempt_helper_lemma_count": True, "exempt_hardware_caption_shorthand": False,
    },
    "systems_compiler": {
        "toolkits": ("systems",), "default_venue": "mlsys", "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True, "exempt_helper_lemma_count": False, "exempt_hardware_caption_shorthand": True,
    },
    "exploratory_solve": {
        "toolkits": ("ml",), "default_venue": "", "requires_random_seeds": False,
        "exempt_baroque_theory_drift": False, "exempt_helper_lemma_count": True, "exempt_hardware_caption_shorthand": True,
    },
    "knowledge_synthesis": {
        "toolkits": ("math",), "default_venue": "", "requires_random_seeds": False,
        "exempt_baroque_theory_drift": True, "exempt_helper_lemma_count": True, "exempt_hardware_caption_shorthand": True,
    },
}

_TEX_COMMENT_RE = re.compile(r"(?<!\\)%[^\n]*")
_THEOREM_ENV_RE = re.compile(r"\\begin\{(?:theorem|lemma|proposition|corollary|proof|conjecture)\*?\}", re.I)
_TABLE_ENV_RE = re.compile(r"\\begin\{(?:table|tabular|tabularx|tabulary|longtable)\*?\}", re.I)
_ML_EMPIRICAL_RE = re.compile(
    r"\b(?:neural\s+networks?|transformers?|attention\s+(?:maps?|heads?|weights?)|"
    r"effective\s+receptive\s+fields?|receptive\s+fields?|ERFs?|backbones?|pretrain(?:ed|ing)?|"
    r"fine-?tun(?:ed|ing)?|perplexity|BPB|PSNR|SSIM|FID|BLEU|ROUGE|F1\s+score|"
    r"ablation|hyperparameters?|checkpoints?|training\s+loss|validation\s+loss|"
    r"datasets?|benchmarks?|ImageNet|CIFAR|WikiText|FineWeb|GSM8K)\b",
    re.I,
)
_SYSTEMS_SIGNAL_RE = re.compile(
    r"\b(?:tail\s+latency|p99(?:\.9)?|throughput|memory\s+(?:allocator|bandwidth|footprint)|"
    r"kernel\s+(?:launch|fusion)|CUDA\s+kernel|Triton\s+kernel|compiler\s+pass|"
    r"scheduler|lock-?free|syscall|page\s+fault|cache\s+miss|HBM|SRAM|IOPS|QPS|"
    r"consensus\s+protocol|distributed\s+(?:storage|runtime|system)|"
    r"file\s+system|roofline|OSDI|SOSP|ASPLOS|EuroSys|VLDB|MLSys)\b",
    re.I,
)
_FAMILY_MODEL_RE = re.compile(
    r"^(?:(?P<gpt>gpt)-(?P<gv>[0-9]+(?:\.[0-9]+)*)(?P<gs>-astra)"
    r"|(?P<claude>claude-(?:sonnet|opus|haiku))-(?P<cv>[0-9]{1,2}(?:[.-][0-9]{1,2})*)"
    r"|(?P<gemini>gemini)-(?P<mv>[0-9]+(?:\.[0-9]+)*)(?P<ms>-(?:pro|flash)(?:-preview)?))$",
    re.I,
)


def find_project_root(start: Path | None = None) -> Path:
    """Walk up from `start` (or CWD) to find the enclosing RDS/git project root."""
    cur = (start or Path.cwd()).expanduser().resolve()
    if cur.is_file():
        cur = cur.parent
    probe = cur
    for _ in range(7):
        if any((probe / m).exists() for m in _PROJECT_MARKERS):
            return probe
        if probe.parent == probe:
            break
        probe = probe.parent
    return cur


def infer_domain_slug(project_root: Path | None) -> str:
    """Derive a stable lowercase `domain_slug` for `.rds/state.json` and SessionStart telemetry."""
    root = find_project_root(project_root)
    st = fs.read_json_safe(root / ".rds" / "state.json")
    if isinstance(st, dict) and str(st.get("domain_slug") or "").strip():
        return str(st["domain_slug"]).strip().lower()
    brief = fs.read_json_safe(root / ".agents" / "brief.json")
    raw = str((brief or {}).get("project") or (brief or {}).get("name") or root.name).strip().lower()
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-")
    return slug or "default"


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
    if suffix == ".tex" and (_EXCLUDED_TEX_DIRS & set(cand.relative_to(pdir_res).parts[:-1])):
        return None
    return cand


def _is_doc_root(p: Path) -> bool:
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    clean = re.sub(r"(?<!\\)(?:\\\\)*%[^\n]*", "", raw)
    return "\\begin{document}" in clean and not (
        "\\begin{tikzpicture}" in clean and "\\section" not in clean and "\\begin{abstract}" not in clean
    )


def _rank_tex(p: Path) -> tuple[int, str]:
    s = p.stem.lower()
    return (0 if s in ("main", "paper", "manuscript") else (1 if s.startswith(("main", "paper", "manuscript")) else 2), p.name.lower())


def _pick_main_tex(directory: Path, *, allow_any: bool = True) -> Path | None:
    texs = [s for p in sorted(directory.glob("*.tex")) if (s := _safe_child(directory, p.name, ".tex")) is not None]
    if not texs:
        return None
    docs = [p for p in texs if _is_doc_root(p)]
    cands = docs or (texs if allow_any else [])
    if not cands:
        return None
    pool = [p for p in cands if not p.stem.lower().endswith(("_zh", "-zh"))] or cands
    return min(pool, key=_rank_tex)


def _find_bib(paper_dir: Path | None, main_tex: Path | None) -> Path | None:
    if paper_dir is None or not paper_dir.is_dir():
        return None
    pdir_res = paper_dir.resolve()
    if main_tex is not None and main_tex.is_file() and main_tex.resolve().is_relative_to(pdir_res):
        txt = main_tex.read_text(encoding="utf-8-sig", errors="replace")
        for m in _BIB_CMD_RE.finditer(txt):
            for raw in m.group(1).split(","):
                name = raw.strip()
                if not name:
                    continue
                bname = name if name.endswith(".bib") else f"{name}.bib"
                for base in dict.fromkeys((main_tex.resolve().parent, pdir_res)):
                    try:
                        cand = (base / bname).resolve(strict=True)
                    except OSError:
                        continue
                    if cand.is_file() and cand.suffix.lower() == ".bib" and cand.is_relative_to(pdir_res):
                        return cand
    bibs = sorted(paper_dir.glob("*.bib"))
    return bibs[0] if bibs else None


def _layout_from_gate(paper_dir: Path, gate_cfg: Path) -> dict[str, Path | None]:
    cfg = fs.read_json_safe(gate_cfg) or {}
    main_tex = _safe_child(paper_dir, cfg.get("main_tex") or cfg.get("main"), ".tex") or _pick_main_tex(paper_dir)
    pdf_path: Path | None = None
    if str(cfg.get("pdf") or "").strip():
        pdf_path = _safe_child(paper_dir, cfg.get("pdf"), ".pdf")
    elif main_tex is not None:
        pdf_path = _safe_child(paper_dir, main_tex.with_suffix(".pdf"), ".pdf") or _safe_child(
            paper_dir, f"{main_tex.stem}.pdf", ".pdf"
        )
    return {
        "paper_dir": paper_dir, "gate_cfg": gate_cfg, "main_tex": main_tex,
        "pdf": pdf_path, "bib": _find_bib(paper_dir, main_tex),
    }


def _find_paper_layout(
    project_root: Path,
    hint: Path | None = None,
    *,
    focus: str = "",
    brief_paper_dir: str | None = None,
) -> dict[str, Path | None]:
    if hint is not None:
        h = hint.expanduser().resolve()
        if h.is_file():
            pdir = h.parent
            cfg_p = pdir / "paper_gate.json"
            if h.suffix.lower() == ".bib":
                return {"paper_dir": pdir, "gate_cfg": cfg_p if cfg_p.is_file() else None, "main_tex": None, "pdf": None, "bib": h}
            if h.suffix.lower() == ".pdf":
                tex_c = h.with_suffix(".tex")
                main_t = tex_c if tex_c.is_file() else None
                return {"paper_dir": pdir, "gate_cfg": cfg_p if cfg_p.is_file() else None, "main_tex": main_t, "pdf": h, "bib": _find_bib(pdir, main_t)}
            if h.suffix.lower() == ".tex":
                pdf_c: Path | None = h.with_suffix(".pdf") if h.with_suffix(".pdf").is_file() else None
                if cfg_p.is_file():
                    gcfg = fs.read_json_safe(cfg_p) or {}
                    cfg_mt = _safe_child(pdir, gcfg.get("main_tex") or gcfg.get("main"), ".tex")
                    if str(gcfg.get("pdf") or "").strip() and (cfg_mt is None or cfg_mt == h):
                        pdf_c = _safe_child(pdir, gcfg.get("pdf"), ".pdf")
                return {"paper_dir": pdir, "gate_cfg": cfg_p if cfg_p.is_file() else None, "main_tex": h, "pdf": pdf_c, "bib": _find_bib(pdir, h)}
            return {"paper_dir": pdir, "gate_cfg": cfg_p if cfg_p.is_file() else None, "main_tex": h, "pdf": None, "bib": _find_bib(pdir, None)}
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
        bp = Path(brief_paper_dir)
        bp = bp if bp.is_absolute() else (project_root / bp)
        if bp.is_dir():
            if (bp / "paper_gate.json").is_file():
                return _layout_from_gate(bp, bp / "paper_gate.json")
            chosen = _pick_main_tex(bp)
            pdf_c = chosen.with_suffix(".pdf") if chosen and chosen.with_suffix(".pdf").is_file() else None
            return {"paper_dir": bp, "gate_cfg": None, "main_tex": chosen, "pdf": pdf_c, "bib": _find_bib(bp, chosen)}

    focus_toks = {t.lower() for t in _FOCUS_TOK_RE.findall(focus or "")}
    gate_hits: list[tuple[int, int, int, Path]] = []
    tex_hits: list[tuple[int, int, int, Path, Path]] = []
    queue: list[tuple[Path, int]] = [(project_root, 0)]
    seen_dirs: set[Path] = set()
    while queue:
        cur, depth = queue.pop(0)
        if cur in seen_dirs:
            continue
        seen_dirs.add(cur)
        rel_str = cur.relative_to(project_root).as_posix().lower() if cur != project_root else ""
        overlap = sum(1 for tok in focus_toks if tok in rel_str)
        gate_p = cur / "paper_gate.json"
        if gate_p.is_file():
            try:
                mt_ns = gate_p.stat().st_mtime_ns
            except OSError:
                mt_ns = 0
            gate_hits.append((overlap, -depth, mt_ns, cur))
        elif depth <= 3:
            texs = [p for p in sorted(cur.glob("*.tex")) if p.is_file()]
            if depth == 0 or cur.name.lower() in ("latex", "paper", "manuscript", "draft"):
                chosen = _pick_main_tex(cur)
            else:
                std = [p for p in texs if p.name.lower() in ("main.tex", "main_en.tex", "paper.tex", "manuscript.tex")]
                chosen = min(std, key=_rank_tex) if std else None
            if chosen is not None:
                try:
                    mt_ns = chosen.stat().st_mtime_ns
                except OSError:
                    mt_ns = 0
                tex_hits.append((overlap, -depth, mt_ns, cur, chosen))
        if depth >= 4:
            continue
        try:
            children = sorted(p for p in cur.iterdir() if p.is_dir())
        except OSError:
            continue
        for child in children:
            low = child.name.lower()
            if low in _PRUNE_DIRS or low.startswith(_PRUNE_PREFIXES):
                continue
            queue.append((child, depth + 1))

    if gate_hits:
        best_dir = max(gate_hits, key=lambda item: (item[0], item[1], item[2], str(item[3])))[3]
        return _layout_from_gate(best_dir, best_dir / "paper_gate.json")
    if tex_hits:
        _, _, _, paper_dir, main_tex = max(tex_hits, key=lambda item: (item[0], item[1], item[2], str(item[3])))
        pdf_path = main_tex.with_suffix(".pdf") if main_tex.with_suffix(".pdf").is_file() else None
        return {"paper_dir": paper_dir, "gate_cfg": None, "main_tex": main_tex, "pdf": pdf_path, "bib": _find_bib(paper_dir, main_tex)}
    return {"paper_dir": None, "gate_cfg": None, "main_tex": None, "pdf": None, "bib": None}


def _latest_file(roots: list[Path], pattern: str) -> Path | None:
    hits: list[Path] = []
    for r in roots:
        if r.is_dir():
            hits.extend(p for p in r.rglob(pattern) if fs.is_safe_project_file(p, r, max_bytes=2 * 1024 * 1024))
    if not hits:
        return None
    return max(hits, key=lambda p: (p.stat().st_mtime_ns, str(p)))


def _parse_status_md(path: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"focus": "", "in_progress": "", "unbooked": ""}
    if not path.is_file():
        return out
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        ln = raw.strip()
        for prefix, key in (
            ("- 当前主攻：", "focus"), ("- Current Focus:", "focus"),
            ("- 进行中：", "in_progress"), ("- In progress:", "in_progress"),
            ("- 已完成但未入账", "unbooked"),
        ):
            if ln.startswith(prefix):
                out[key] = ln[len(prefix) :].lstrip("：: ").strip()
    return out


def _git_dirty_files(project_root: Path) -> list[str]:
    if not any((p / ".git").exists() for p in (project_root, *project_root.parents[:3])):
        return []
    win_kw = {"creationflags": fs.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=project_root, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False, **win_kw,
        )
    except OSError:
        return []
    if proc.returncode != 0:
        return []
    return [ln[3:].strip() for ln in proc.stdout.splitlines() if len(ln) > 3]


def run_cache_dir(base_dir: Path) -> Path:
    """Return `.gate_cache/rds_runs` inside `base_dir` (auto-ignored by submission archive checks)."""
    return base_dir / ".gate_cache" / "rds_runs"


def make_run_dir(base_dir: Path, prefix: str) -> Path:
    """Create a collision-free timestamped output directory under `.gate_cache/rds_runs/`."""
    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = run_cache_dir(base_dir) / f"{prefix}_{ts}_{uuid.uuid4().hex[:6]}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def discover_workspace(start: Path | None = None, *, include_git: bool = True) -> dict[str, Any]:
    """Build a complete zero-token snapshot of the active research project & paper artifacts."""
    project_root = find_project_root(start)
    brief = fs.read_json_safe(project_root / ".agents" / "brief.json") or {}
    state_obj = fs.read_json_safe(project_root / ".rds" / "state.json") or {}
    status_info = _parse_status_md(project_root / "STATUS.md")
    active_track = state_obj.get("active_main_track") if isinstance(state_obj.get("active_main_track"), dict) else {}
    track_title = str(active_track.get("title") or active_track.get("objective") or "").strip()
    focus_str = (
        status_info["focus"]
        or track_title
        or str((brief.get("focus") or {}).get("note") if isinstance(brief.get("focus"), dict) else (brief.get("focus") or ""))
    )
    layout = _find_paper_layout(
        project_root, hint=start, focus=focus_str,
        brief_paper_dir=str(brief["paper_dir"]) if brief.get("paper_dir") else None,
    )
    paper_dir = layout["paper_dir"]

    prog_counts: dict[str, int] = {}
    if prog := fs.read_json_safe(project_root / "program.json"):
        nodes = prog.get("nodes") or prog.get("propositions") or []
        if isinstance(nodes, list):
            for n in nodes:
                if isinstance(n, dict):
                    st = str(n.get("status") or "unknown").lower()
                    prog_counts[st] = prog_counts.get(st, 0) + 1

    gate_report_info: dict[str, Any] | None = None
    if paper_dir is not None:
        rep_p = paper_dir / "paper_gate_report.md"
        if rep_p.is_file():
            head = "\n".join(rep_p.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:6])
            if m := _GATE_SUMMARY_RE.search(head):
                gate_report_info = {
                    "path": str(rep_p), "errors": int(m.group(1)),
                    "sorry": int(m.group(2)), "warnings": int(m.group(3)),
                }

    scan_roots = [r for r in (
        run_cache_dir(paper_dir) if paper_dir else None,
        run_cache_dir(project_root),
        (paper_dir / ".rds") if paper_dir else None,
        project_root / ".rds",
        (paper_dir / "reviews") if paper_dir else None,
        project_root / "reviews",
    ) if r is not None]

    latest_pitch = _latest_file(scan_roots, "pitch_summary.json")
    latest_panel = _latest_file(scan_roots, "panel_summary.json")
    latest_compare = _latest_file(scan_roots, "compare_summary.json")
    latest_advisor = _latest_file(scan_roots, "advisor_summary.json")
    polish_snap = (paper_dir / ".gate_cache" / "polish_snapshot.json") if paper_dir else (project_root / ".gate_cache" / "polish_snapshot.json")
    prose_snap = (paper_dir / ".gate_cache" / "prose_snapshot.json") if paper_dir else (project_root / ".gate_cache" / "prose_snapshot.json")

    dirty = _git_dirty_files(project_root) if include_git else []
    univ_profile = infer_universal_profile(project_root, has_paper=paper_dir is not None)
    return {
        "project_root": str(project_root),
        "project_name": str(brief.get("project") or brief.get("name") or state_obj.get("project_id") or project_root.name),
        "domain_slug": infer_domain_slug(project_root),
        "universal_profile": univ_profile,
        "mode": str(brief.get("mode") or state_obj.get("mode") or ("program" if prog_counts else ("paper" if paper_dir else "probe"))),
        "focus": focus_str,
        "status_in_progress": status_info["in_progress"],
        "status_unbooked": status_info["unbooked"],
        "program_counts": prog_counts,
        "paper_dir": str(paper_dir) if paper_dir else None,
        "gate_cfg": str(layout["gate_cfg"]) if layout["gate_cfg"] else None,
        "main_tex": str(layout["main_tex"]) if layout["main_tex"] else None,
        "pdf": str(layout["pdf"]) if layout["pdf"] else None,
        "bib": str(layout["bib"]) if layout["bib"] else None,
        "gate_report": gate_report_info,
        "latest_pitch": str(latest_pitch) if latest_pitch else None,
        "latest_panel": str(latest_panel) if latest_panel else None,
        "latest_compare": str(latest_compare) if latest_compare else None,
        "latest_advisor": str(latest_advisor) if latest_advisor else None,
        "polish_snapshot": str(polish_snap) if polish_snap.is_file() else None,
        "prose_snapshot": str(prose_snap) if prose_snap.is_file() else None,
        "dirty_files": dirty,
        "dirty_tex_files": [f for f in dirty if f.lower().endswith(".tex")],
    }


def infer_universal_profile(project_root: Path | None, *, has_paper: bool | None = None) -> str:
    """Classify project into universal RDS v8 profile (`research | paper | dev | hybrid`)."""
    if project_root is None or not Path(project_root).is_dir():
        return "research"
    root = Path(project_root).resolve()
    st = fs.read_json_safe(root / ".rds" / "state.json")
    if isinstance(st, dict):
        p = str(st.get("profile") or st.get("mode") or "").strip().lower()
        if p in UNIVERSAL_PROFILES:
            return p
    paper = has_paper if has_paper is not None else ((root / "paper").is_dir() or (root / "papers").is_dir() or any(root.glob("*.tex")))
    research = (root / "GOAL.md").is_file() or (root / "program.json").is_file() or (root / "cards").is_dir()
    dev = (root / "pyproject.toml").is_file() or (root / "package.json").is_file() or (root / "Cargo.toml").is_file() or (root / "tests").is_dir()
    if research and paper:
        return "hybrid"
    if research and dev:
        return "hybrid"
    if research:
        return "research"
    if paper:
        return "paper"
    if dev:
        return "dev"
    return "research"


# ---------------------------------------------------------------------------
# Composable toolkits & project domain profiles
# ---------------------------------------------------------------------------

def normalize_toolkits(raw: str | Sequence[str] | None, *, strict: bool = False) -> tuple[str, ...]:
    """Normalize toolkit name(s) or aliases into canonical ordered tuple `(math, ml, systems)`."""
    if raw is None:
        return ()
    tokens: list[str] = []
    if isinstance(raw, str):
        tokens = [p.strip().lower() for p in re.split(r"[,;\s+]+", raw) if p.strip()]
    else:
        for item in raw:
            if isinstance(item, str):
                tokens.extend(p.strip().lower() for p in re.split(r"[,;\s+]+", item) if p.strip())
    found, unknown = set(), []
    for tok in tokens:
        if tok in TOOLKIT_ALIASES:
            found.add(TOOLKIT_ALIASES[tok])
        elif tok in ("all", "cross", "cross-disciplinary", "general", "science"):
            continue
        else:
            unknown.append(tok)
    if unknown and strict:
        opts = ", ".join(SUPPORTED_TOOLKITS)
        raise ValueError(f"unsupported toolkit(s): {', '.join(unknown)} (expected {opts}, or aliases like infra/theory)")
    return tuple(tk for tk in SUPPORTED_TOOLKITS if tk in found)


def literature_source_order(toolkits: Sequence[str] | None = None) -> tuple[str, ...]:
    norm = normalize_toolkits(toolkits)
    return ("openalex", "arxiv") if norm == ("systems",) else ("arxiv", "openalex")


def paper_gate_exempt_checks(toolkits: Sequence[str] | None) -> tuple[str, ...]:
    norm = normalize_toolkits(toolkits)
    if not norm:
        return ()
    sets = [set(TOOLKITS[tk]["solo_paper_gate_exempt"]) for tk in norm]
    return tuple(sorted(set.intersection(*sets))) if sets else ()


def infer_manuscript_toolkits(file_texts: Sequence[tuple[str, str]]) -> dict[str, Any]:
    cleaned = "\n\n".join(_TEX_COMMENT_RE.sub("", txt or "") for _, txt in file_texts)
    theorem_count = len(_THEOREM_ENV_RE.findall(cleaned))
    table_count = len(_TABLE_ENV_RE.findall(cleaned))
    ml_hits = sorted({m.group(0).lower() for m in _ML_EMPIRICAL_RE.finditer(cleaned)})
    sys_hits = sorted({m.group(0).lower() for m in _SYSTEMS_SIGNAL_RE.finditer(cleaned)})

    active: list[str] = []
    has_math = theorem_count >= 2
    has_sys = len(sys_hits) >= 2
    has_ml = bool(ml_hits) or (table_count > 0 and not has_sys)
    if has_math:
        active.append("math")
    if has_ml:
        active.append("ml")
    if has_sys:
        active.append("systems")
    if not active:
        active = ["ml"]
    return {
        "toolkits": tuple(tk for tk in SUPPORTED_TOOLKITS if tk in active),
        "signals": {
            "theorem_envs": theorem_count, "tables": table_count,
            "ml_terms": ml_hits[:8], "systems_terms": sys_hits[:8],
        },
    }


def resolve_manuscript_toolkits(file_texts: Sequence[tuple[str, str]], *, cfg: dict[str, Any] | None = None) -> tuple[str, ...]:
    conf = cfg if isinstance(cfg, dict) else {}
    if conf.get("toolkits"):
        explicit = normalize_toolkits(conf["toolkits"])
        if explicit:
            return explicit
    if conf.get("domain"):
        explicit = normalize_toolkits(str(conf["domain"]))
        if explicit:
            return explicit
    return infer_manuscript_toolkits(file_texts)["toolkits"]


def format_toolkit_hint(toolkits: Sequence[str] | None) -> str:
    norm = normalize_toolkits(toolkits)
    if not norm:
        return (
            "Cross-disciplinary (bridge ML, mathematics/theory, dynamical systems, "
            "information theory, and systems/hardware terminology)"
        )
    labels = ", ".join(f"{TOOLKITS[tk]['label']} ({tk})" for tk in norm)
    return f"Active toolkits: {labels}; also bridge adjacent mathematical, ML, and systems subfields"


def infer_project_profile(project_root: Path | None, *, explicit: str = "") -> dict[str, Any]:
    """Zero-token project-level domain profile detector."""
    exp = (explicit or "").strip().lower()
    if exp in PROFILE_SPECS:
        return {"profile": exp, "source": "explicit", **PROFILE_SPECS[exp]}
    if project_root is None or not Path(project_root).is_dir():
        return {"profile": "empirical_ml", "source": "default", **PROFILE_SPECS["empirical_ml"]}
    root = Path(project_root).resolve()
    p_obj = fs.read_json_safe(root / ".rds" / "session_pins.json")
    dp = str((p_obj or {}).get("domain_profile") or "").strip().lower()
    if dp in PROFILE_SPECS:
        return {"profile": dp, "source": "session_pins", **PROFILE_SPECS[dp]}

    has_paper = (root / "paper").is_dir() or (root / "papers").is_dir() or any(root.glob("*.tex"))
    lean_cnt = len(list(root.glob("*.lean"))) + sum(
        len(list((root / d).rglob("*.lean"))) for d in ("proofs", "lean") if (root / d).is_dir()
    )
    has_lean = (root / "lakefile.lean").is_file() or (root / "lakefile.toml").is_file() or lean_cnt > 0
    sys_dirs = ("src", "csrc", "kernels", "include")
    cpp_cnt = len(list(root.glob("*.cu"))) + len(list(root.glob("*.cpp"))) + sum(
        len(list((root / d).glob("*.cpp"))) + len(list((root / d).glob("*.cu"))) + len(list((root / d).glob("*.rs")))
        for d in sys_dirs if (root / d).is_dir()
    )
    py_sys_cue = any(root.glob("*profiler*.py")) or any(root.glob("*roofline*.py")) or any(root.glob("*kernel*.py"))
    if not py_sys_cue and (root / "pyproject.toml").is_file():
        ptxt = (root / "pyproject.toml").read_text(encoding="utf-8-sig", errors="replace").lower()
        py_sys_cue = any(k in ptxt for k in ("roofline", "compiler", "triton", "cuda-kernel", "proofline"))
    has_sys = (root / "CMakeLists.txt").is_file() or (root / "Cargo.toml").is_file() or cpp_cnt > 0 or py_sys_cue
    has_ml_train = (
        any(root.glob("train*.py"))
        or (root / "cards").is_dir()
        or (root / "ledger" / "experiments.jsonl").is_file()
        or any((root / d).is_dir() and any((root / d).glob("train*.py")) for d in ("scripts", "src", "experiments"))
    )
    has_kb = (root / ".obsidian").is_dir() or (root / "知识库").is_dir() or (
        not has_ml_train and not has_lean and not has_sys and not has_paper
        and len(list(root.glob("*.md"))) >= 2 and not any(root.glob("*.py"))
        and not (root / "GOAL.md").is_file()
    )

    if has_kb and not has_ml_train and not has_lean and not has_sys:
        prof = "knowledge_synthesis"
    elif has_lean and not has_ml_train and (not has_sys or lean_cnt > cpp_cnt):
        prof = "pure_math_lean"
    elif has_sys and not has_ml_train:
        prof = "systems_compiler"
    elif not has_paper and not (root / "program.json").is_file() and not has_ml_train:
        prof = "exploratory_solve"
    else:
        prof = "empirical_ml"
    return {"profile": prof, "source": "inferred", **PROFILE_SPECS[prof]}


# ---------------------------------------------------------------------------
# Pure model-family version parsing & freshness matching
# ---------------------------------------------------------------------------

def model_family_parts(name: str) -> tuple[str, str, tuple[int, ...], str, bool, str, str] | None:
    """Parse whitelisted versioned model IDs; returns None for unversioned, date-pinned, or step-* IDs."""
    body, sep, tag = str(name or "").strip().partition("@")
    provider, slash, bare = body.partition("/") if "/" in body else ("", "", body)
    if slash and (not provider or not bare or "/" in bare):
        return None
    match = _FAMILY_MODEL_RE.fullmatch(bare)
    if not match:
        return None
    if match.group("gpt"):
        fam, vraw, suf = "gpt", match.group("gv"), match.group("gs").lower()
    elif match.group("claude"):
        fam, vraw, suf = match.group("claude").lower(), match.group("cv"), ""
    else:
        fam, vraw, suf = "gemini", match.group("mv"), match.group("ms").lower()
    ver = tuple(int(part) for part in re.split(r"[.-]", vraw))
    while len(ver) > 1 and ver[-1] == 0:
        ver = ver[:-1]
    return fam, suf, ver, bare, bool(slash), provider, sep + tag


def resolve_latest_in_family(model: str, online_models: set[str] | None) -> str:
    """Return the highest strictly-newer online version in the same whitelisted model family."""
    base = model_family_parts(model)
    if base is None or not online_models:
        return model
    fam, suf, ver, _, qual, prov, tag = base
    best: tuple[tuple[int, ...], str] | None = None
    chosen = ""
    for cand in online_models:
        parts = model_family_parts(cand)
        if not parts or (parts[0], parts[1]) != (fam, suf) or parts[4] != qual:
            continue
        if parts[6] and parts[6] != tag:
            continue
        if (qual and parts[5].lower() != prov.lower()) or parts[2] <= ver:
            continue
        key = (parts[2], parts[3])
        if best is None or key > best:
            best, chosen = key, parts[3]
    if not chosen:
        return model
    return f"{prov}/{chosen}{tag}" if qual else f"{chosen}{tag}"


def is_excluded_model(model: str, excluded: set[str], provider_fn) -> bool:
    low = model.strip().lower()
    if not low:
        return False
    body = low.partition("@")[0]
    prov = provider_fn(low)
    return low in excluded or body in excluded or body.split("/", 1)[-1] in excluded or (bool(prov) and prov in excluded)


def is_alias_token(token: str, role_aliases: frozenset[str]) -> bool:
    low = token.strip().lower()
    return low in role_aliases or low == "auto" or low.startswith("auto:")
