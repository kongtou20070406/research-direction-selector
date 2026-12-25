"""Zero-config workspace discovery for the unified `rds` research cockpit CLI.

Locates the active project root, mode, focus, paper directory, main .tex, .bib,
latest gate/review artifacts, and git dirty state without requiring manual paths.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
import rds_domains  # noqa: E402
import rds_fs_util  # noqa: E402

_PROJECT_MARKERS = (".agents/brief.json", "GOAL.md", "program.json", "NOTEBOOK.md", "STATUS.md", ".git")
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


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    return rds_fs_util.read_json_safe(path)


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
    return "\\begin{document}" in clean and not ("\\begin{tikzpicture}" in clean and "\\section" not in clean and "\\begin{abstract}" not in clean)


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


def _layout_from_gate(paper_dir: Path, gate_cfg: Path) -> dict[str, Path | None]:
    cfg = _read_json_safe(gate_cfg) or {}
    main_tex = _safe_child(paper_dir, cfg.get("main_tex") or cfg.get("main"), ".tex") or _pick_main_tex(paper_dir)
    pdf_path: Path | None = None
    if str(cfg.get("pdf") or "").strip():
        pdf_path = _safe_child(paper_dir, cfg.get("pdf"), ".pdf")
    elif main_tex is not None:
        pdf_path = _safe_child(paper_dir, main_tex.with_suffix(".pdf"), ".pdf") or _safe_child(paper_dir, f"{main_tex.stem}.pdf", ".pdf")
    return {
        "paper_dir": paper_dir,
        "gate_cfg": gate_cfg,
        "main_tex": main_tex,
        "pdf": pdf_path,
        "bib": _find_bib(paper_dir, main_tex),
    }


def _find_paper_layout(
    project_root: Path,
    hint: Path | None = None,
    *,
    focus: str = "",
    brief_paper_dir: str | None = None,
) -> dict[str, Path | None]:
    """Locate paper_dir, paper_gate.json, main_tex, pdf_path, and bib_path."""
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
                return {
                    "paper_dir": pdir,
                    "gate_cfg": cfg_p if cfg_p.is_file() else None,
                    "main_tex": main_t,
                    "pdf": h,
                    "bib": _find_bib(pdir, main_t),
                }
            if h.suffix.lower() == ".tex":
                pdf_c: Path | None = h.with_suffix(".pdf") if h.with_suffix(".pdf").is_file() else None
                if cfg_p.is_file():
                    gcfg = _read_json_safe(cfg_p) or {}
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


def _is_safe_regular(p: Path, root: Path, *, max_bytes: int = 2 * 1024 * 1024) -> bool:
    try:
        st = os.lstat(p)
        if rds_fs_util.stat_is_reparse_or_link(st, p):
            return False
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return False
        rp, rr = p.resolve(strict=True), root.resolve(strict=True)
        return rp.is_relative_to(rr)
    except OSError:
        return False


def _latest_file(roots: list[Path], pattern: str) -> Path | None:
    hits: list[Path] = []
    for r in roots:
        if r.is_dir():
            hits.extend(p for p in r.rglob(pattern) if _is_safe_regular(p, r))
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
    win_kw = {"creationflags": rds_fs_util.WIN_NO_WINDOW} if os.name == "nt" else {}
    try:
        proc = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=project_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            **win_kw,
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
    import uuid

    ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = run_cache_dir(base_dir) / f"{prefix}_{ts}_{uuid.uuid4().hex[:6]}"
    out.mkdir(parents=True, exist_ok=True)
    return out


def discover_workspace(start: Path | None = None, *, include_git: bool = True) -> dict[str, Any]:
    """Build a complete zero-token snapshot of the active research project & paper artifacts."""
    project_root = find_project_root(start)
    brief = _read_json_safe(project_root / ".agents" / "brief.json") or {}
    status_info = _parse_status_md(project_root / "STATUS.md")
    focus_str = status_info["focus"] or str((brief.get("focus") or {}).get("note") if isinstance(brief.get("focus"), dict) else (brief.get("focus") or ""))
    layout = _find_paper_layout(
        project_root,
        hint=start,
        focus=focus_str,
        brief_paper_dir=str(brief["paper_dir"]) if brief.get("paper_dir") else None,
    )
    paper_dir = layout["paper_dir"]

    prog_counts: dict[str, int] = {}
    if prog := _read_json_safe(project_root / "program.json"):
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
                    "path": str(rep_p),
                    "errors": int(m.group(1)),
                    "sorry": int(m.group(2)),
                    "warnings": int(m.group(3)),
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
    return {
        "project_root": str(project_root),
        "project_name": str(brief.get("project") or brief.get("name") or project_root.name),
        "mode": str(brief.get("mode") or ("program" if prog_counts else ("paper" if paper_dir else "probe"))),
        "domain": rds_domains.normalize_domain(brief.get("domain")),
        "focus": status_info["focus"] or str((brief.get("focus") or {}).get("note") if isinstance(brief.get("focus"), dict) else (brief.get("focus") or "")),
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
