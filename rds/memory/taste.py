"""Scientific taste Clinical Core, Graph-First `<500`-token `rds memory wake`, and transition-deduped delta brief."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Sequence

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.kernel import profile as _profile  # noqa: E402
from rds.kernel import workspace as _ws  # noqa: E402

MAX_CHARS = 1800
WAKE_DEFAULT_MAX_TOKENS = 499
WAKE_CHAR_PER_TOKEN = 3.5
_CACHE_VERSION = 2

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_TASTE_PATH = _REPO_ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
_QUOTE_RE = re.compile(r"^-\s+\*\*([^*]+)\*\*([^:：]*)[:：]\s*(.+)$")
_FOCUS_RE = re.compile(r"^\s*-\s*(?:当前主攻|Current Focus)[:：]\s*(.+)$", re.M)


def _load_profile_dict() -> dict[str, Any]:
    try:
        prof = _profile.load_profile()
        return prof if isinstance(prof, dict) else {}
    except Exception:
        return {}


def resolve_taste_path(project_root: Path | None = None, profile: dict[str, Any] | None = None, *, repo_root: Path | None = None) -> Path:
    if (root := project_root or repo_root):
        for cand in (Path(root) / "TASTE.md", Path(root) / ".rds" / "TASTE.md"):
            if cand.is_file():
                return cand
    prof = profile if isinstance(profile, dict) else _load_profile_dict()
    if isinstance(custom := prof.get("taste_file"), str) and custom.strip():
        p = Path(custom.strip())
        if not p.is_absolute() and isinstance(prof.get("private_refs_dir"), str):
            p = Path(prof["private_refs_dir"]).parent / p
        if p.is_file():
            return p
    return DEFAULT_TASTE_PATH


def parse_aphorisms(text: str) -> list[dict[str, str]]:
    items, section = [], "Epistemology"
    for line in (raw.strip() for raw in text.splitlines()):
        if line.startswith("## "):
            section = line[3:].strip()
        elif (m := _QUOTE_RE.match(line)):
            items.append({"section": section, "author": m.group(1).strip(), "meta": m.group(2).strip(), "quote": m.group(3).strip()})
    return items


def load_taste_text(project_root: Path | None = None, profile: dict[str, Any] | None = None, *, path: Path | None = None) -> str:
    try:
        return (Path(path) if path is not None else resolve_taste_path(project_root=project_root, profile=profile)).read_text(encoding="utf-8-sig").strip()
    except OSError:
        return ""


def extract_clinical_core(text: str, *, max_chars: int = 0) -> str:
    lines, in_core = [], False
    for raw in text.splitlines():
        if (s := raw.strip()).startswith("## "):
            if in_core:
                break
            in_core = "clinical core" in s.lower()
        elif in_core:
            lines.append(raw.rstrip())
    out = "\n".join(lines).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out


def build_taste_block(
    *, query: str = "", project_root: Path | None = None, profile: dict[str, Any] | None = None,
    compact: bool = False, anchor_limit: int = 3, max_chars: int = 0,
) -> str:
    del query, anchor_limit
    raw, parts = load_taste_text(project_root=project_root, profile=profile), []
    if compact:
        if (core := extract_clinical_core(raw)):
            parts.extend(["Epistemic Priors (3-anchor clinical core):", core])
        elif (quotes := parse_aphorisms(raw)):
            parts.extend(["Epistemic Priors:", *(f"- {q['author']}: {q['quote'].split(' / ')[0].strip()}" for q in quotes)])
    elif raw:
        parts.append(raw)
    out = "\n".join(parts).strip()
    return (out[: max_chars - 1].rstrip() + "…") if max_chars > 0 and len(out) > max_chars else out


def _estimate_tokens(text: str) -> int:
    cjk = len(re.findall(r"[\u3400-\u9fff]", text))
    return int(cjk * 0.9 + max(0, len(text) - cjk) / 3.8) + (1 if text else 0)


def _find_local_graph_dir(root: Path) -> Path | None:
    for s in ("context_graph", "graph"):
        try:
            if (root / ".rds" / s / "nodes.jsonl").is_file():
                return root / ".rds" / s
        except OSError:
            continue
    return None


def _extract_focus(root: Path) -> str:
    for fn in ("STATUS.md", "NOTEBOOK.md", "GOAL.md"):
        p = root / fn
        if not p.is_file():
            continue
        try:
            txt = p.read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            continue
        if (m := _FOCUS_RE.search(txt)):
            return m.group(1).strip()
        for raw in txt.splitlines():
            s = raw.strip().lstrip("#>-* ").strip()
            if len(s) >= 8 and not s.startswith(("<!--", "---")):
                return s[:160]
    return ""


def build_wake_context(
    project_root: Path | None = None, *, state: dict[str, Any] | None = None, profile: dict[str, Any] | None = None,
    env: dict[str, str] | None = None, tracekb_root: Path | None = None,
    handoff_verify_fn: Callable[[Path], dict[str, Any]] | None = None, obelisk_hints: Sequence[str] = (),
    max_tokens: int = WAKE_DEFAULT_MAX_TOKENS, local_only: bool = True, no_refresh: bool = True,
) -> dict[str, Any]:
    """Build `<500`-token Graph-First SessionStart wake pack via `compile_working_context_pack`."""
    del profile, env, tracekb_root
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    st = state if isinstance(state, dict) else (_fs.read_json_safe(root / ".rds" / "state.json") or {})
    dom = str(st.get("domain_slug") or st.get("project_id") or root.name)
    mode = str(st.get("mode") or st.get("profile") or "research")
    rev = int(st.get("state_rev") if st.get("state_rev") is not None else (st.get("revision") or 0))
    trk = st.get("active_main_track") if isinstance(st.get("active_main_track"), dict) else {}
    trk_title = str(trk.get("title") or trk.get("objective") or _extract_focus(root) or "(unset)")[:110]
    goal_ref = str(trk.get("goal_ref") or trk.get("acceptance_ref") or "GOAL.md")

    if (lgdir := _find_local_graph_dir(root)) is not None:
        try:
            from rds.memory import ctx_graph as _cg, ctx_lenses as _cl
            g = _cg.ContextGraph(lgdir, auto_init=False, read_only=True)
            try:
                if int(g.stats().get("node_count") or 0) > 0:
                    hdr = f"[RDS Wake · domain={dom} · mode={mode} · rev={rev}] Main: {trk_title} (goal: {goal_ref})"
                    ftr = "Graph CLI: rds memory graph <pack|apply|run|challenge|analogy|audit|search>"
                    eff_t, max_c = min(499, max(16, int(max_tokens))), max(120, min(MAX_CHARS, int(max_tokens * WAKE_CHAR_PER_TOKEN)))
                    pk = _cl.compile_working_context_pack(g, task=(trk_title if trk_title != "(unset)" else ""), budget=max(1, eff_t - _estimate_tokens(f"{hdr}\n{ftr}") - 4))
                    body = [hdr] if (_estimate_tokens(f"{hdr}\n{ftr}") <= eff_t and len(hdr) + len(ftr) + 1 <= max_c) else []
                    for ln in (ln for ln in str(pk.get("rendered") or "").splitlines() if ln.strip()):
                        trial = "\n".join([*body, ln, ftr])
                        if _estimate_tokens(trial) <= eff_t and len(trial) <= max_c:
                            body.append(ln)
                    gtxt = "\n".join([*body, ftr])
                    return {
                        "schema": "rds.wake.v1", "domain_slug": dom, "mode": mode, "state_rev": rev,
                        "local_only": bool(local_only), "no_refresh": bool(no_refresh),
                        "estimated_tokens": _estimate_tokens(gtxt), "char_count": len(gtxt),
                        "tracekb_hints": [], "graph_pack_nodes": int(pk.get("node_count") or 0), "text": gtxt,
                    }
            finally:
                g.close()
        except Exception:
            pass

    lines = [f"[RDS Wake · domain={dom} · mode={mode} · rev={rev}] Main: {trk_title} (goal: {goal_ref})"]
    for oh in list(obelisk_hints)[:2]:
        lines.append(f"Mem: {str(oh)[:110]}")
    if (ho_path := root / ".rds" / "handoff" / "latest.json").is_file() and handoff_verify_fn is not None:
        try:
            hv = handoff_verify_fn(ho_path)
            lines.append(f"Handoff: {hv.get('status', 'UNKNOWN')} ({str(hv.get('summary', ''))[:70]})")
        except Exception:
            lines.append("Handoff: PRESENT (verify skipped)")
    max_chars = max(200, min(MAX_CHARS, int(max_tokens * WAKE_CHAR_PER_TOKEN)))
    text = "\n".join(lines).strip()
    if len(text) > max_chars:
        text = text[: max_chars - 1].rstrip() + "…"
    est_tok = _estimate_tokens(text)
    return {
        "schema": "rds.wake.v1", "domain_slug": dom, "mode": mode, "state_rev": rev,
        "local_only": bool(local_only), "no_refresh": bool(no_refresh),
        "estimated_tokens": est_tok, "char_count": len(text), "tracekb_hints": [], "text": text,
    }


build_memory_wake = build_wake_context


def format_wake_hook_payload(wake: dict[str, Any], *, client: str = "agy") -> dict[str, Any]:
    txt = str(wake.get("text") or "")
    if client == "claude":
        return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": txt}}
    return {"injectSteps": [{"systemMessage": {"systemMessage": txt}}]}


def _brief_cache_path(root: Path, session_id: str) -> Path:
    d = Path(tempfile.gettempdir()) / "rds_brief_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{hashlib.sha256(f'{root}:{session_id}'.encode('utf-8')).hexdigest()[:16]}.json"


def _clip_delta_line(prefix: str, text: str, max_len: int) -> str:
    clean = " ".join((text or "").splitlines()).strip()
    if not clean:
        return ""
    if len(prefix) + len(clean) <= max_len:
        return prefix + clean
    avail = max_len - len(prefix) - 1
    return "" if avail < 6 else (prefix + clean[:avail].rstrip() + "…")


def build_brief(
    cwd: Path, *, prompt: str = "", profile_path: Path | None = None,
    session_id: str = "", delta_only: bool = False, same_prompt: bool = False,
) -> str:
    """Graph-First transition-deduped delta brief."""
    del prompt, same_prompt
    prof = _profile.load_profile(profile_path) if profile_path else _load_profile_dict()
    root = _ws.find_project_root(cwd)
    delta_hdr = str(prof.get("delta_header") or "[State Delta]")
    cfile = _brief_cache_path(root, session_id) if session_id else None
    prev = (_fs.read_json_safe(cfile) or {}) if cfile is not None else {}
    is_delta = bool(session_id and delta_only and isinstance(prev, dict) and prev)
    if (local_gdir := _find_local_graph_dir(root)) is None:
        return ""
    from rds.memory import ctx_labels as _clb
    cur_alerts: dict[str, str] = {}
    if is_delta:
        prev_seq = int(prev.get("last_graph_seq") or 0)
        prev_alerts = prev.get("seen_alerts") if isinstance(prev.get("seen_alerts"), dict) else {}
        cur_seq, g_lines = _clb.build_graph_delta_lines(
            local_gdir, prev_seq, limit=3, seen_alerts=prev_alerts, alerts_out=cur_alerts,
        )
        delta_parts = [c for gl in g_lines if (c := _clip_delta_line("", gl, 200))]
        if cfile is not None:
            _fs.atomic_write_json(cfile, {"cache_version": _CACHE_VERSION, "last_graph_seq": max(prev_seq, cur_seq), "seen_alerts": dict(list(cur_alerts.items())[-64:])})
        return "" if not delta_parts else (delta_hdr + "\n" + "\n".join(delta_parts))
    init_seq, _ = _clb.build_graph_delta_lines(local_gdir, 10**12, limit=1, alerts_out=cur_alerts)
    if cfile is not None:
        _fs.atomic_write_json(cfile, {"cache_version": _CACHE_VERSION, "last_graph_seq": init_seq, "seen_alerts": dict(list(cur_alerts.items())[-64:])})
    return ""


def build(cwd: Path, prompt: str = "", **kw: Any) -> str:
    return build_brief(Path(cwd), prompt=prompt, **kw)


def check_config(project_dir: Path) -> tuple[bool, list[str]]:
    root = Path(project_dir).resolve()
    if any((root / m).exists() for m in (".rds/context_graph/nodes.jsonl", ".rds/state.json", "GOAL.md", "NOTEBOOK.md")):
        return True, []
    return False, [f"No .rds/context_graph, .rds/state.json, GOAL.md, or NOTEBOOK.md under {root}"]


def main_wake(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds memory wake", description="Emit <500-token SessionStart context pack.")
    ap.add_argument("--root", type=Path, default=None)
    ap.add_argument("--client", choices=("agy", "claude", "codex", "pi"), default="agy")
    ap.add_argument("--format", dest="fmt", choices=("hook", "text", "json"), default="text")
    ap.add_argument("--local-only", action="store_true", default=True)
    ap.add_argument("--no-refresh", action="store_true", default=True)
    ap.add_argument("--max-tokens", type=int, default=WAKE_DEFAULT_MAX_TOKENS)
    args = ap.parse_args(argv)
    wake = build_wake_context(args.root or Path.cwd(), max_tokens=min(499, max(64, args.max_tokens)), local_only=args.local_only, no_refresh=args.no_refresh)
    if args.fmt == "hook":
        print(wake["text"] if args.client in ("codex", "pi") else json.dumps(format_wake_hook_payload(wake, client=args.client), ensure_ascii=False))
    elif args.fmt == "json":
        print(json.dumps(wake, ensure_ascii=False, indent=2))
    else:
        print(wake["text"])
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "wake":
        return main_wake(raw[1:])
    ap = argparse.ArgumentParser(prog="rds taste", description="Show primary-source scientific taste Clinical Core.")
    ap.add_argument("--query", "-q", default="")
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--compact", action="store_true")
    ap.add_argument("--anchors", type=int, default=0)
    ap.add_argument("--check", nargs="?", const=Path("."), default=None, type=Path)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(raw)
    if args.check is not None:
        ok, issues = check_config(args.check)
        print("BRIEF_CHECK OK" if ok else "BRIEF_CHECK FAIL: " + "; ".join(issues))
        return 0 if ok else 1
    if args.json:
        payload = {
            "taste_path": str(resolve_taste_path(project_root=args.project)),
            "aphorisms": parse_aphorisms(load_taste_text(project_root=args.project)),
            "empirical_anchors": [],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(build_taste_block(query=args.query, project_root=args.project, compact=args.compact, anchor_limit=args.anchors))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
