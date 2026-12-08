"""Build a low-cognitive-load, project-scoped brief with un-truncated anti-default insights (0 LLM tokens)."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_profile  # noqa: E402
import rds_taste  # noqa: E402

MAX_CHARS = 1800
_KB_STATEMENT_LIMIT = 340
_FOCUS_RE = re.compile(r"^\s*-\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        return ""


def _first_lines(path: Path, max_lines: int = 8, max_chars: int = 420) -> str:
    txt = _read_text(path)
    if not txt:
        return ""
    lines = [l.rstrip() for l in txt.splitlines() if l.strip()][:max_lines]
    out = "\n".join(lines)
    return (out[: max_chars - 1].rstrip() + "…") if len(out) > max_chars else out


def _detect_project_root(cwd: Path) -> Path:
    cur = cwd.resolve()
    for cand in (cur, *cur.parents):
        if any((cand / m).exists() for m in ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "program.json", ".agents", ".rds")):
            return cand
    return cur


def _extract_focus(root: Path) -> str:
    for fn in ("BELIEFS.md", "STATUS.md", "NOTEBOOK.md", "GOAL.md"):
        txt = _read_text(root / fn)
        if not txt:
            continue
        m = _FOCUS_RE.search(txt)
        if m:
            return m.group(1).strip()
        for raw in txt.splitlines():
            s = raw.strip().lstrip("#>-* ").strip()
            if len(s) >= 8 and not s.startswith(("<!--", "---")):
                return s[:180]
    return ""


def build_brief(
    cwd: Path,
    *,
    prompt: str = "",
    profile_path: Path | None = None,
    session_id: str = "",
    delta_only: bool = False,
) -> str:
    """Build deterministic project brief: 3-file core state + un-truncated empirical anchors + Decision Card contract."""
    prof = rds_profile.load_profile(profile_path) if profile_path else rds_profile.load_profile()
    root = _detect_project_root(cwd)
    title = str(prof.get("title") or "[Project Context Brief]")
    delta_hdr = str(prof.get("delta_header") or "[State Delta]")
    max_chars = max(1200, int(prof.get("max_chars") or MAX_CHARS))

    sections: list[str] = []
    focus = _extract_focus(root)
    if focus:
        sections.append(f"当前焦点：{focus}")

    # 3-file human surface (GOAL.md / BELIEFS.md or NOTEBOOK.md / RESULTS.json)
    belief_file = root / "BELIEFS.md" if (root / "BELIEFS.md").is_file() else root / "NOTEBOOK.md"
    nb = _first_lines(belief_file, max_lines=6, max_chars=360)
    if nb:
        lbl = str(prof.get("notebook_label") or "BELIEFS / NOTEBOOK")
        sections.append(f"{lbl}\n{nb}")

    # Un-truncated anti-default / dead-end / primitive anchors (up to 340 chars each!)
    anchors = rds_taste.select_empirical_anchors(
        query=prompt or focus,
        project_root=root,
        profile=prof,
        limit=3,
        max_chars=_KB_STATEMENT_LIMIT,
    )
    if anchors:
        kb_lbl = str(prof.get("knowledge_label") or "知识库（完整反默认锚点）")
        lines = [f"- {a['id']} [{a['kind']}] {a['statement']}" for a in anchors]
        sections.append(f"{kb_lbl}\n" + "\n".join(lines))

    reminder = str(prof.get("brief_reminder") or "汇报遵循 10 秒拍板卡（结论+指标↑/↓ · 新认知 · 2-3互斥选项 · 折叠细节）；内部文件藏于 .rds/。")
    sections.append(reminder)

    body = "\n\n".join(s for s in sections if s.strip())
    if len(body) > max_chars:
        body = body[: max_chars - 1].rstrip() + "…"

    # Session delta cache: avoid repeating identical brief blocks across consecutive turns
    if session_id:
        cache_dir = Path(tempfile.gettempdir()) / "rds_brief_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cfile = cache_dir / f"{hashlib.sha256(f'{root}:{session_id}'.encode('utf-8')).hexdigest()[:16]}.json"
        prev = {}
        if cfile.is_file():
            try:
                prev = json.loads(cfile.read_text(encoding="utf-8"))
            except ValueError:
                prev = {}
        cur_sig = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
        anchor_sigs = [a["id"] for a in anchors]
        if delta_only and prev.get("sig") == cur_sig:
            return ""
        if delta_only and prev:
            new_anchors = [a for a in anchors if a["id"] not in set(prev.get("anchors") or [])]
            cfile.write_text(json.dumps({"sig": cur_sig, "anchors": anchor_sigs}, ensure_ascii=False), encoding="utf-8")
            if not new_anchors:
                return ""
            return delta_hdr + "\n" + "\n".join(f"- {a['id']} [{a['kind']}] {a['statement']}" for a in new_anchors)
        cfile.write_text(json.dumps({"sig": cur_sig, "anchors": anchor_sigs}, ensure_ascii=False), encoding="utf-8")

    return f"{title}\n\n{body}"


def check_config(project_dir: Path) -> tuple[bool, list[str]]:
    """Validate optional .agents/brief.json or 3-file GOAL/BELIEFS project surface (called by bootstrap.py)."""
    root = Path(project_dir).resolve()
    issues: list[str] = []
    bp = root / ".agents" / "brief.json"
    if bp.is_file():
        try:
            cfg = json.loads(bp.read_text(encoding="utf-8-sig"))
            if not isinstance(cfg, dict):
                issues.append(".agents/brief.json must be a JSON object")
        except ValueError as exc:
            issues.append(f".agents/brief.json invalid JSON: {exc}")
    elif not any((root / m).exists() for m in ("GOAL.md", "BELIEFS.md", "NOTEBOOK.md", "program.json")):
        issues.append(f"No .agents/brief.json, GOAL.md, BELIEFS.md, or NOTEBOOK.md found under {root}")
    return (not issues, issues)


def build(cwd: Path, prompt: str = "", **kw) -> str:
    return build_brief(Path(cwd), prompt=prompt, **kw)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build project-scoped brief with un-truncated empirical anchors.")
    ap.add_argument("--cwd", type=Path, default=Path("."))
    ap.add_argument("--prompt", default="")
    ap.add_argument("--profile", type=Path, default=None)
    ap.add_argument("--session-id", default="")
    ap.add_argument("--delta", action="store_true")
    ap.add_argument("--check", nargs="?", const=Path("."), default=None, type=Path, help="Validate project brief/surface config.")
    args = ap.parse_args(argv)
    if args.profile is not None:
        rds_profile.set_cli_profile(args.profile)
    if args.check is not None:
        ok, issues = check_config(args.check)
        print("BRIEF_CHECK OK" if ok else "BRIEF_CHECK FAIL: " + "; ".join(issues))
        return 0 if ok else 1
    out = build_brief(args.cwd, prompt=args.prompt, profile_path=args.profile, session_id=args.session_id, delta_only=args.delta)
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
