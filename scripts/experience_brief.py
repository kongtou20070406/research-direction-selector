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

import rds_freshness  # noqa: E402
import rds_frontier  # noqa: E402
import rds_profile  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402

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
    return Path(rds_workspace.discover_workspace(cwd)["project_root"])


def _extract_optin_brief_status(root: Path) -> str:
    """Honor an explicit `.agents/brief.json` `status` block only when opted in."""
    bp = root / ".agents" / "brief.json"
    if not bp.is_file():
        return ""
    try:
        cfg = json.loads(bp.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    st = cfg.get("status") if isinstance(cfg, dict) else None
    if not isinstance(st, dict) or not st.get("file"):
        return ""
    raw = _read_text(root / str(st["file"]))
    if not raw:
        return ""
    start_m = str(st.get("start") or "")
    end_m = str(st.get("end") or "")
    if start_m and start_m in raw:
        raw = raw.split(start_m, 1)[1]
        if "\n" in raw:
            raw = raw.split("\n", 1)[1]
    if end_m and end_m in raw:
        raw = raw.split(end_m, 1)[0]
    lines = [l.rstrip() for l in raw.splitlines() if l.strip()][:6]
    return "\n".join(lines)[:320]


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
    optin_status = _extract_optin_brief_status(root)
    if optin_status:
        sections.append(optin_status)

    fresh = rds_freshness.scan_freshness(root, profile=prof, max_newer=4)
    if fresh.get("stale"):
        art_lines = [
            f"- `{a['path']}` ({a['mtime']}, {a['kind']})" + (f" — {a['headline']}" if a.get("headline") else "")
            for a in (fresh.get("newer_artifacts") or [])[:4]
        ]
        hdr = f"[台账过期告警] {fresh['ref_ledger']} 落后 {fresh['ref_lag_hours']}h（先核更新一手产物，勿盲信旧摘要）" if fresh.get("ref_ledger") else "[台账过期告警] 存在更新的一手产物"
        sections.append(hdr + ("\n" + "\n".join(art_lines) if art_lines else ""))

    # Rolling Frontier Timeline (external recent papers + internal recent pivots + async digest)
    tl_pack = rds_frontier.build_timeline(root, profile=prof, hours=72, limit=4)
    tl_events = [e for e in (tl_pack.get("events") or []) if e.get("source") in ("external_frontier", "timeline")][:4]
    fr_meta = tl_pack.get("frontier_freshness") or {}
    dig_line = ""
    dig_p = root / ".rds" / "timeline_digest_last.json"
    if dig_p.is_file():
        try:
            dig_obj = json.loads(dig_p.read_text(encoding="utf-8-sig"))
            hl = str(((dig_obj.get("digest") or {}).get("headline") or "")).strip()
            if hl:
                dig_line = f"- [异步摘要 · {dig_obj.get('generated_at', '')}] {hl[:140]}"
        except (OSError, ValueError):
            pass
    if tl_events or fr_meta.get("stale") or dig_line:
        tl_lines = ([dig_line] if dig_line else []) + [f"- [{e['ts'][:10]} · {e['track']}] {e['summary'][:140]}" for e in tl_events]
        if fr_meta.get("stale"):
            tl_lines.append(f"- [STALE_FRONTIER] 外界前沿时间线已 {fr_meta['age_days']} 天未扫描，大改或立项前先跑 `rds frontier scan --days 90`")
        sections.append("前沿时间线\n" + "\n".join(tl_lines))

    # 3-file human surface (GOAL.md / BELIEFS.md + NOTEBOOK.md / RESULTS.json)
    belief_file = root / "BELIEFS.md" if (root / "BELIEFS.md").is_file() else root / "NOTEBOOK.md"
    nb = _first_lines(belief_file, max_lines=6, max_chars=360)
    nb_secondary = _first_lines(root / "NOTEBOOK.md", max_lines=4, max_chars=240) if (root / "BELIEFS.md").is_file() and (root / "NOTEBOOK.md").is_file() else ""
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
        lines = []
        for a in anchors:
            src_pfx = f"{a['source']}:" if a.get("source") else ""
            meta = f"{a['kind']} · {a['date']}" if a.get("date") else a["kind"]
            lines.append(f"- {src_pfx}{a['id']} [{meta}] {a['statement']}")
        sections.append(f"{kb_lbl}\n" + "\n".join(lines))

    reminder = str(
        prof.get("brief_reminder")
        or "常驻大白话底线：多条更新顶部加 `---` 与单行 `### HH:MM · 事项 · 状态` 分界；首行 `>` 报反直觉发现、只讲增量；表格用人眼直读短名且指标/变量不套反引号；保留5项承重技术细节与完整A/B；内部文件藏于 .rds/。"
    )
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
        anchor_sigs = [
            f"{a.get('source','')}:{a['id']}:{hashlib.sha256(str(a.get('statement') or '').encode('utf-8')).hexdigest()[:8]}"
            for a in anchors
        ]
        fresh_sig = fresh.get("summary_line") or ""
        nb_combined = f"{nb}\n---\n{nb_secondary}" if nb_secondary else nb
        nb_sig = hashlib.sha256(nb_combined.encode("utf-8")).hexdigest()[:12] if nb_combined else ""
        tl_blob = "\n".join(tl_lines) if (tl_events or fr_meta.get("stale") or dig_line) else ""
        tl_sig = hashlib.sha256(tl_blob.encode("utf-8")).hexdigest()[:12] if tl_blob else ""
        cache_obj = {"sig": cur_sig, "anchors": anchor_sigs, "fresh_sig": fresh_sig, "nb_sig": nb_sig, "tl_sig": tl_sig}
        if delta_only and prev.get("sig") == cur_sig and prev.get("nb_sig") == nb_sig and prev.get("anchors") == anchor_sigs:
            return ""
        if delta_only and prev:
            delta_parts: list[str] = []
            if fresh_sig and fresh_sig != prev.get("fresh_sig"):
                delta_parts.append(f"- [台账过期告警] {fresh_sig}")
            if nb_sig and nb_sig != prev.get("nb_sig"):
                shown_nb = (nb_secondary or nb)[:260]
                delta_parts.append(f"- [BELIEFS/NOTEBOOK 更新] {shown_nb}")
            if tl_sig and tl_sig != prev.get("tl_sig"):
                delta_parts.append(f"- [前沿时间线更新] {tl_blob.splitlines()[0][:200]}")
            prev_anc_set = set(prev.get("anchors") or [])
            new_anchors = [a for a, sig in zip(anchors, anchor_sigs) if sig not in prev_anc_set]
            for a in new_anchors:
                src_pfx = f"{a['source']}:" if a.get("source") else ""
                meta = f"{a['kind']} · {a['date']}" if a.get("date") else a["kind"]
                delta_parts.append(f"- {src_pfx}{a['id']} [{meta}] {a['statement']}")
            cfile.write_text(json.dumps(cache_obj, ensure_ascii=False), encoding="utf-8")
            if not delta_parts:
                return ""
            return delta_hdr + "\n" + "\n".join(delta_parts)
        cfile.write_text(json.dumps(cache_obj, ensure_ascii=False), encoding="utf-8")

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
