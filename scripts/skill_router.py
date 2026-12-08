"""Lean PreInvocation hook (`agy` / `claude` / `codex`): declarative subroute matcher + context brief + watermark."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
SKILLS_DIR = REPO_ROOT / "skills"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import experience_brief  # noqa: E402
import rds_profile  # noqa: E402


def load_skill_triggers(skills_dir: Path = SKILLS_DIR) -> list[dict]:
    out: list[dict] = []
    if not skills_dir.is_dir():
        return out
    for sdir in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        tf = sdir / "triggers.json"
        if not tf.is_file():
            continue
        try:
            cfg = json.loads(tf.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        if isinstance(cfg, dict):
            out.append({"skill": sdir.name, "dir": sdir, "cfg": cfg})
    return out


def match_skills(prompt: str, *, skills_dir: Path = SKILLS_DIR, max_skills: int = 2) -> list[dict]:
    """Declaratively match up to `max_skills` skills & subroutes from `skills/*/triggers.json` (zero hardcoded regexes)."""
    text = prompt or ""
    if not text.strip():
        return []
    hits: list[tuple[int, dict]] = []
    for item in load_skill_triggers(skills_dir):
        cfg = item["cfg"]
        matched_kws: list[str] = []
        for kw in (cfg.get("keywords") or []):
            if isinstance(kw, str) and kw and re.search(kw, text, re.I):
                matched_kws.append(kw)
        sub_hits: list[dict] = []
        for sr in (cfg.get("subroutes") or []):
            if not isinstance(sr, dict):
                continue
            if any(isinstance(k, str) and k and re.search(k, text, re.I) for k in (sr.get("keywords") or [])):
                sub_hits.append(sr)
        if matched_kws or sub_hits:
            score = len(matched_kws) * 2 + len(sub_hits) * 3
            hits.append((score, {"skill": item["skill"], "dir": item["dir"], "must_read": cfg.get("must_read") or [], "subroutes": sub_hits, "matched": matched_kws}))
    hits.sort(key=lambda x: (-x[0], x[1]["skill"]))
    return [h[1] for h in hits[:max_skills]]


def estimate_transcript_tokens(transcript_path: Path | None) -> int:
    """O(1) tail-byte estimate of active transcript tokens (no full-file scan)."""
    if not transcript_path or not transcript_path.is_file():
        return 0
    try:
        size = transcript_path.stat().st_size
        return int(size // 4)
    except OSError:
        return 0


def build_hook_output(
    prompt: str,
    *,
    cwd: Path,
    profile_path: Path | None = None,
    session_id: str = "",
    transcript_path: Path | None = None,
) -> str:
    prof = rds_profile.load_profile(profile_path) if profile_path else rds_profile.load_profile()
    parts: list[str] = []

    brief = experience_brief.build_brief(cwd, prompt=prompt, profile_path=profile_path, session_id=session_id, delta_only=bool(session_id))
    if brief:
        parts.append(brief)

    matches = match_skills(prompt)
    if matches:
        hdr = str(prof.get("skill_header") or "[Matched Skills]")
        lines = [hdr]
        for m in matches:
            refs = [f"skills/{m['skill']}/{r}" for r in m["must_read"]]
            for sr in m["subroutes"]:
                if sr.get("ref"):
                    refs.append(f"skills/{m['skill']}/{sr['ref']}")
            lines.append(f"- {m['skill']}: " + ", ".join(dict.fromkeys(refs)))
            for sr in m["subroutes"]:
                if sr.get("then"):
                    lines.append(f"  -> {sr['then']}")
        parts.append("\n".join(lines))

    limit = int(prof.get("compact_warn_tokens") or 250_000)
    est = estimate_transcript_tokens(transcript_path)
    if limit > 0 and est >= limit:
        banner = str(prof.get("compact_user_banner") or "> Context watermark: ~{active_k}k / {limit_k}k tokens. Consider `/compact`.")
        parts.append(banner.format(active_k=est // 1000, limit_k=limit // 1000))

    return "\n\n".join(p for p in parts if p.strip())


def _read_hook_stdin() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read()
        obj = json.loads(raw) if raw.strip() else {}
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lean PreInvocation hook for agy/claude/codex.")
    ap.add_argument("client", nargs="?", default="agy", choices=("agy", "claude", "codex", "cli"))
    ap.add_argument("--profile", type=Path, default=None)
    ap.add_argument("--cwd", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    args = ap.parse_args(argv)

    payload = _read_hook_stdin()
    prompt = args.prompt or str(payload.get("prompt") or payload.get("user_message") or "")
    cwd = args.cwd or Path(str(payload.get("cwd") or os.getcwd()))
    session_id = str(payload.get("session_id") or payload.get("conversation_id") or "")
    tpath_raw = payload.get("transcript_path")
    tpath = Path(str(tpath_raw)) if isinstance(tpath_raw, str) and tpath_raw.strip() else None

    out = build_hook_output(prompt, cwd=cwd, profile_path=args.profile, session_id=session_id, transcript_path=tpath)
    if not out:
        return 0
    if args.client == "claude":
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": out}}, ensure_ascii=False))
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
