"""Build a low-cognitive-load, project-scoped brief with query-gated empirical anchor excerpts (0 LLM tokens)."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_freshness  # noqa: E402
import rds_frontier  # noqa: E402
import rds_hook_signals  # noqa: E402
import rds_profile  # noqa: E402
import rds_research_audit  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402

_now_ts = time.time

MAX_CHARS = 1800
DELTA_MAX_CHARS = 900
SEEN_ANCHORS_CAP = 128
_KB_STATEMENT_LIMIT = 340
_CACHE_VERSION = 2

_FOCUS_RE = re.compile(r"^\s*-\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)
_CONFIRM_TOK = rds_hook_signals.CONFIRM_TOK
_CONFIRM_RE = rds_hook_signals.CONFIRM_RE
_COMPACT_RE = rds_hook_signals.COMPACT_RE
_RDS_META_HOOK_RE = re.compile(
    r"(?:知识库|反常识|反默认(?:认知)?|经验锚点|anti[-_ ]?default).{0,16}(?:钩子|hook|检索|注入|触发|去重|召回)"
    r"|(?:钩子|hook).{0,16}(?:知识库|反常识|反默认|锚点|注入|检索)",
    re.I,
)
_RDS_TARGET_RE = re.compile(
    r"\brds[-_]v?\d+\b|\brds_[\w]+\.py\b|\bskill_router(?:\.py)?\b|"
    r"\bexperience_brief(?:\.py)?\b|\brds_taste(?:\.py)?\b|\brds_status(?:\.py)?\b|"
    r"\brds_frontier(?:\.py)?\b|\bcheck_routes(?:\.py)?\b|\btriggers\.json\b|"
    r"\b(?:colab_hub|research_hub|sync_skills|doctor|dispatch_gpt|rds_swarm)(?:\.py)?\b|"
    r"\b(?:rds|preinvocation)\s+hook\b",
    re.I,
)
_ENGINEERING_RE = re.compile(
    r"\.(?:py|json|toml|md|sh|yml|yaml)\b|--[a-z][\w-]*|"
    r"环境变量|守护进程|重启|端口|磁盘|"
    r"(?<![a-z0-9])(?:pytest|cli|pr|ci|git|pip|npm|ruff|flake8|mypy|pyproject|workflow|"
    r"windows|linux|path|dockerfile|docker)(?![a-z0-9])",
    re.I,
)
_MAINTENANCE_RE = re.compile(
    r"修改|改下|改一下|改改|修复|修一下|修下|修个|优化|重构|提交|提\s*pr|合并|安装|升级|报错|失败|"
    r"配置|参数|单测|路由|缓存|打包|发布|瘦身|清理|跑下|跑一下|排查|调试|检查|查看|重启|同步|"
    r"(?<![a-z0-9])(?:fix|refactor|merge|install|upgrade|lint|commit|push|bump|prune|patch|debug)(?![a-z0-9])",
    re.I,
)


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
    return rds_workspace.find_project_root(cwd)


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


@functools.lru_cache(maxsize=64)
def _is_rds_tool_repo_cached(root_str: str) -> bool:
    r = Path(root_str)
    return (r / "CHARTER.md").is_file() and (r / "scripts" / "check_routes.py").is_file()


def _is_rds_tool_repo(root: Path | str) -> bool:
    return _is_rds_tool_repo_cached(str(root))


def _prompt_sig(prompt: str) -> str:
    norm = (prompt or "").strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16] if norm else ""


def _should_suppress_anchors(
    prompt: str,
    root: Path,
    *,
    same_prompt: bool = False,
    last_prompt_sig: str = "",
) -> bool:
    """O(1) zero-IO hook gate: returns True when automatic KB anchor retrieval must be skipped."""
    if same_prompt:
        return True
    p_norm = (prompt or "").strip()
    if not p_norm:
        return True
    if last_prompt_sig and _prompt_sig(p_norm) == last_prompt_sig:
        return True
    if _COMPACT_RE.match(p_norm) or _CONFIRM_RE.fullmatch(p_norm):
        return True
    if _RDS_META_HOOK_RE.search(p_norm):
        return True
    is_maint = bool(_MAINTENANCE_RE.search(p_norm))
    if _RDS_TARGET_RE.search(p_norm) and is_maint:
        return True
    has_intent = getattr(rds_taste, "has_research_intent", None)
    if callable(has_intent) and has_intent(p_norm):
        return False
    is_eng = bool(_ENGINEERING_RE.search(p_norm))
    if (is_eng and is_maint) or _is_rds_tool_repo(root):
        return callable(has_intent)
    return False


def _anchor_identity(anchor: dict) -> str:
    src = str(anchor.get("source") or "").strip().casefold()
    rid = str(anchor.get("id") or "").strip()
    digest = str(anchor.get("_full_digest") or "").strip()
    if not digest:
        digest = hashlib.sha256(str(anchor.get("statement") or "").strip().encode("utf-8")).hexdigest()[:16]
    raw = json.dumps([src, rid, digest], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _render_anchor_line(anchor: dict) -> str:
    src_pfx = f"{anchor['source']}:" if anchor.get("source") else ""
    meta = f"{anchor['kind']} · {anchor['date']}" if anchor.get("date") else str(anchor.get("kind") or "")
    return f"- {src_pfx}{anchor['id']} [{meta}] {anchor['statement']}"


def _brief_cache_path(root: Path, session_id: str) -> Path:
    cache_dir = Path(tempfile.gettempdir()) / "rds_brief_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{root}:{session_id}".encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{key}.json"


def _load_brief_cache(cfile: Path) -> tuple[dict, bool]:
    """Tolerantly load v2 (or upgrade v1) session cache; returns (normalized_dict, existed)."""
    if not cfile.is_file():
        return {}, False
    try:
        raw = json.loads(cfile.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}, False
    if not isinstance(raw, dict) or not raw:
        return {}, False
    seen_clean: list[str] = []
    if raw.get("cache_version") == _CACHE_VERSION and isinstance(raw.get("seen_anchors"), list):
        seen_set: set[str] = set()
        for item in raw["seen_anchors"]:
            if isinstance(item, str) and item and item not in seen_set:
                seen_clean.append(item)
                seen_set.add(item)
        if len(seen_clean) > SEEN_ANCHORS_CAP:
            seen_clean = seen_clean[-SEEN_ANCHORS_CAP:]
    norm = {
        "cache_version": _CACHE_VERSION,
        "seen_anchors": seen_clean,
        "last_prompt_sig": str(raw.get("last_prompt_sig") or ""),
        "fresh_sig": str(raw.get("fresh_sig") or ""),
        "nb_sig": str(raw.get("nb_sig") or ""),
        "nb_primary_sig": str(raw.get("nb_primary_sig") or ""),
        "nb_sec_sig": str(raw.get("nb_sec_sig") or ""),
        "tl_sig": str(raw.get("tl_sig") or ""),
        "drift_sig": str(raw.get("drift_sig") or ""),
        "turn_count": int(raw.get("turn_count") or 0),
        "last_reflect_ts": float(raw.get("last_reflect_ts") or 0.0),
    }
    return norm, True


def _save_brief_cache(cfile: Path, payload: dict) -> None:
    tmp_path: str | None = None
    try:
        cfile.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cfile.parent, prefix=f".{cfile.stem}.", suffix=".tmp", delete=False
        ) as fh:
            tmp_path = fh.name
            json.dump(payload, fh, ensure_ascii=False)
            fh.flush()
        os.replace(tmp_path, cfile)
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _clip_delta_line(prefix: str, text: str, max_len: int) -> str:
    clean = " ".join((text or "").splitlines()).strip()
    if not clean:
        return ""
    if len(prefix) + len(clean) <= max_len:
        return prefix + clean
    avail = max_len - len(prefix) - 1
    if avail < 6:
        return ""
    return prefix + clean[:avail].rstrip() + "…"


def _merge_seen(prev_seen: list[str], emitted_ids: list[str]) -> list[str]:
    out = list(prev_seen)
    present = set(out)
    for aid in emitted_ids:
        if aid not in present:
            out.append(aid)
            present.add(aid)
    return out[-SEEN_ANCHORS_CAP:] if len(out) > SEEN_ANCHORS_CAP else out


def _select_hook_anchors(prompt: str, root: Path, prof: dict) -> list[dict]:
    fn = getattr(rds_taste, "select_empirical_anchors_detailed", None)
    if callable(fn):
        return fn(query=prompt, project_root=root, profile=prof, limit=3, max_chars=_KB_STATEMENT_LIMIT, mode="hook")
    return rds_taste.select_empirical_anchors(
        query=prompt, project_root=root, profile=prof, limit=3, max_chars=_KB_STATEMENT_LIMIT, mode="hook"
    )


def build_brief(
    cwd: Path,
    *,
    prompt: str = "",
    profile_path: Path | None = None,
    session_id: str = "",
    delta_only: bool = False,
    same_prompt: bool = False,
) -> str:
    """Build deterministic project brief: 3-file core state + query-gated empirical excerpts + Decision Card contract."""
    prof = rds_profile.load_profile(profile_path) if profile_path else rds_profile.load_profile()
    root = _detect_project_root(cwd)
    title = str(prof.get("title") or "[Project Context Brief]")
    delta_hdr = str(prof.get("delta_header") or "[State Delta]")
    max_chars = max(400, int(prof.get("max_chars") or MAX_CHARS))
    kb_lbl = str(prof.get("knowledge_label") or "知识库（相关经验摘录）")

    cfile: Path | None = None
    prev: dict = {}
    has_prev = False
    if session_id:
        cfile = _brief_cache_path(root, session_id)
        prev, has_prev = _load_brief_cache(cfile)

    is_delta = bool(session_id and delta_only and has_prev)
    p_sig = _prompt_sig(prompt)
    last_p_sig = str(prev.get("last_prompt_sig") or "")

    pre_sections: list[str] = []

    fresh = rds_freshness.scan_freshness(root, profile=prof, max_newer=4)
    if fresh.get("stale"):
        art_lines = [
            f"- `{a['path']}` ({a['mtime']}, {a['kind']})" + (f" — {a['headline']}" if a.get("headline") else "")
            for a in (fresh.get("newer_artifacts") or [])[:4]
        ]
        hdr = (
            f"[台账过期告警] {fresh['ref_ledger']} 落后 {fresh['ref_lag_hours']}h（先核更新一手产物，勿盲信旧摘要）"
            if fresh.get("ref_ledger")
            else "[台账过期告警] 存在更新的一手产物"
        )
        pre_sections.append(hdr + ("\n" + "\n".join(art_lines) if art_lines else ""))

    tl_pack = rds_frontier.build_timeline(root, profile=prof, hours=72, limit=4, include_artifacts=False)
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
    tl_lines: list[str] = []
    if tl_events or fr_meta.get("stale") or dig_line:
        tl_lines = ([dig_line] if dig_line else []) + [f"- [{e['ts'][:10]} · {e['track']}] {e['summary'][:140]}" for e in tl_events]
        if fr_meta.get("stale"):
            tl_lines.append(
                f"- [STALE_FRONTIER] 外界前沿时间线已 {fr_meta['age_days']} 天未扫描，大改或立项前先跑 `rds frontier scan \"<topic>\" --days 90`"
            )
        pre_sections.append("前沿时间线\n" + "\n".join(tl_lines))

    has_beliefs = (root / "BELIEFS.md").is_file()
    has_notebook = (root / "NOTEBOOK.md").is_file()
    belief_file = (root / "BELIEFS.md") if has_beliefs else (root / "NOTEBOOK.md")
    nb = _first_lines(belief_file, max_lines=6, max_chars=360)
    nb_secondary = _first_lines(root / "NOTEBOOK.md", max_lines=4, max_chars=240) if (has_beliefs and has_notebook) else ""
    if nb:
        lbl = str(prof.get("notebook_label") or "BELIEFS / NOTEBOOK")
        pre_sections.append(f"{lbl}\n{nb}")

    fresh_sig = str(fresh.get("summary_line") or "")
    nb_primary_sig = hashlib.sha256(nb.encode("utf-8")).hexdigest()[:12] if nb else ""
    nb_sec_sig = hashlib.sha256(nb_secondary.encode("utf-8")).hexdigest()[:12] if nb_secondary else ""
    nb_combined = f"{nb}\n---\n{nb_secondary}" if nb_secondary else nb
    nb_sig = hashlib.sha256(nb_combined.encode("utf-8")).hexdigest()[:12] if nb_combined else ""
    first_tl = tl_lines[0] if tl_lines else ""
    tl_sig = hashlib.sha256(first_tl.encode("utf-8")).hexdigest()[:12] if first_tl else ""

    suppress = _should_suppress_anchors(
        prompt, root, same_prompt=same_prompt, last_prompt_sig=(last_p_sig if is_delta else ""),
    )
    now_t = float(_now_ts())
    has_research_markers = any((root / m).is_file() for m in ("GOAL.md", "NOTEBOOK.md", "BELIEFS.md", "program.json"))
    drift_info = (
        rds_research_audit.scan_upstream_drift(root, now=now_t)
        if (has_research_markers and not _is_rds_tool_repo(root) and not suppress)
        else {"signals": [], "drift_sig": ""}
    )
    drift_signals: list[str] = list(drift_info.get("signals") or [])
    drift_sig = str(drift_info.get("drift_sig") or "")
    if drift_signals and not is_delta:
        pre_sections.append("上游方法/理论漂移信号\n" + "\n".join(f"- {s}" for s in drift_signals[:2]))
    raw_anchors = [] if suppress else _select_hook_anchors(prompt, root, prof)
    prev_seen = list(prev.get("seen_anchors") or [])
    seen_set = set(prev_seen)
    unseen_pairs = [(aid, a) for a in raw_anchors if (aid := _anchor_identity(a)) not in seen_set]
    selected_pairs = unseen_pairs[:1] if is_delta else unseen_pairs[:3]

    next_prompt_sig = p_sig

    if is_delta:
        delta_parts: list[str] = []

        def _delta_total(extra: str = "") -> int:
            items = [*delta_parts, extra] if extra else delta_parts
            return len(delta_hdr) + (1 + len("\n".join(items)) if items else 0)

        def _rem_chars() -> int:
            sep = 1
            return DELTA_MAX_CHARS - _delta_total() - sep
        next_fresh_sig = prev.get("fresh_sig") or ""
        if not fresh_sig:
            next_fresh_sig = ""
        elif fresh_sig != next_fresh_sig:
            line = _clip_delta_line("- [台账过期告警] ", fresh_sig, min(200, _rem_chars()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_fresh_sig = fresh_sig
        next_nb_primary_sig = prev.get("nb_primary_sig") or ""
        next_nb_sec_sig = prev.get("nb_sec_sig") or ""
        if not next_nb_primary_sig and not next_nb_sec_sig and nb_sig and prev.get("nb_sig") == nb_sig:
            next_nb_primary_sig = nb_primary_sig
            next_nb_sec_sig = nb_sec_sig
        prim_changed = bool(nb_primary_sig and nb_primary_sig != next_nb_primary_sig)
        sec_changed = bool(nb_sec_sig and nb_sec_sig != next_nb_sec_sig)
        nb_cap = 220 if (prim_changed and sec_changed) else 280

        if not nb_primary_sig:
            next_nb_primary_sig = ""
        elif prim_changed:
            line = _clip_delta_line("- [BELIEFS/NOTEBOOK 更新] ", nb, min(nb_cap, _rem_chars()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_nb_primary_sig = nb_primary_sig

        if not nb_sec_sig:
            next_nb_sec_sig = ""
        elif sec_changed:
            line = _clip_delta_line("- [NOTEBOOK 更新] ", nb_secondary, min(nb_cap, _rem_chars()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_nb_sec_sig = nb_sec_sig

        next_nb_sig = (
            nb_sig
            if (next_nb_primary_sig == nb_primary_sig and next_nb_sec_sig == nb_sec_sig)
            else (prev.get("nb_sig") or "")
        )
        next_tl_sig = prev.get("tl_sig") or ""
        if not tl_sig:
            next_tl_sig = ""
        elif tl_sig != next_tl_sig:
            line = _clip_delta_line("- [前沿时间线更新] ", first_tl, min(180, _rem_chars()))
            if line and _delta_total(line) <= DELTA_MAX_CHARS:
                delta_parts.append(line)
                next_tl_sig = tl_sig
        emitted_ids: list[str] = []
        for aid, anc in selected_pairs:
            aline = _render_anchor_line(anc)
            if _delta_total(aline) <= DELTA_MAX_CHARS:
                delta_parts.append(aline)
                emitted_ids.append(aid)
                break

        next_drift_sig = prev.get("drift_sig") or ""
        if not drift_sig:
            next_drift_sig = ""
        elif drift_sig != next_drift_sig and drift_signals:
            dline = _clip_delta_line("- ", drift_signals[0], min(220, _rem_chars()))
            if dline and _delta_total(dline) <= DELTA_MAX_CHARS:
                delta_parts.append(dline)
                next_drift_sig = drift_sig

        next_turns = int(prev.get("turn_count") or 0) + 1
        next_reflect_ts = float(prev.get("last_reflect_ts") or 0.0) or now_t
        if has_research_markers and not _is_rds_tool_repo(root) and not suppress:
            elapsed_m = max(0.0, (now_t - next_reflect_ts) / 60.0)
            if nudge := rds_research_audit.build_reflection_nudge(next_turns, elapsed_m, drift_signals=drift_signals):
                rline = _clip_delta_line("- ", nudge, min(240, _rem_chars()))
                if rline and _delta_total(rline) <= DELTA_MAX_CHARS:
                    delta_parts.append(rline)
                    next_turns = 0
                    next_reflect_ts = now_t

        cache_obj = {
            "cache_version": _CACHE_VERSION,
            "seen_anchors": _merge_seen(prev_seen, emitted_ids),
            "last_prompt_sig": next_prompt_sig,
            "fresh_sig": next_fresh_sig,
            "nb_sig": next_nb_sig,
            "nb_primary_sig": next_nb_primary_sig,
            "nb_sec_sig": next_nb_sec_sig,
            "tl_sig": next_tl_sig,
            "drift_sig": next_drift_sig,
            "turn_count": next_turns,
            "last_reflect_ts": next_reflect_ts,
        }
        if cfile is not None:
            _save_brief_cache(cfile, cache_obj)
        if not delta_parts:
            return ""
        return delta_hdr + "\n" + "\n".join(delta_parts)

    reminder = str(prof.get("brief_reminder") or "")
    post_sections = [reminder] if reminder.strip() else []
    body_budget = max(120, max_chars - len(title) - 2)

    emitted_lines: list[str] = []
    emitted_ids = []
    for aid, anc in selected_pairs:
        cand_lines = [*emitted_lines, _render_anchor_line(anc)]
        kb_block = f"{kb_lbl}\n" + "\n".join(cand_lines)
        cand_body = "\n\n".join(s for s in [*pre_sections, kb_block, *post_sections] if s.strip())
        if len(cand_body) <= body_budget:
            emitted_lines = cand_lines
            emitted_ids.append(aid)
        else:
            break

    final_sections = list(pre_sections)
    if emitted_lines:
        final_sections.append(f"{kb_lbl}\n" + "\n".join(emitted_lines))
    final_sections.extend(post_sections)
    body = "\n\n".join(s for s in final_sections if s.strip())
    if len(body) > body_budget:
        body = body[: body_budget - 1].rstrip() + "…"

    if cfile is not None:
        cache_obj = {
            "cache_version": _CACHE_VERSION,
            "seen_anchors": _merge_seen(prev_seen, emitted_ids),
            "last_prompt_sig": next_prompt_sig,
            "fresh_sig": fresh_sig,
            "nb_sig": nb_sig,
            "nb_primary_sig": nb_primary_sig,
            "nb_sec_sig": nb_sec_sig,
            "tl_sig": tl_sig,
            "drift_sig": drift_sig,
            "turn_count": 1,
            "last_reflect_ts": now_t,
        }
        _save_brief_cache(cfile, cache_obj)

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
    ap = argparse.ArgumentParser(description="Build project-scoped brief with query-gated empirical anchor excerpts.")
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
