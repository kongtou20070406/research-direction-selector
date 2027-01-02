"""Lean PreInvocation & SessionStart hook (`agy` / `claude` / `codex`): ctx_line pack + TMS delta."""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.state as _state
import rds.kernel.workspace as _ws

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR, WAKE_MAX_CHARS = REPO_ROOT / "skills", 1_800
_PROJECT_MARKERS = (".agents/brief.json", "GOAL.md", "NOTEBOOK.md", "STATUS.md", ".rds/state.json", ".git")
_CJK_L, _CJK_R = re.compile(r"([\u4e00-\u9fff])([A-Za-z0-9_])"), re.compile(r"([A-Za-z0-9_])([\u4e00-\u9fff])")
_USAGE_HINTS = (
    b"input_tokens", b"cache_read_tokens", b"prompt_tokens", b"promptTokenCount", b"last_token_usage",
    b"CHECKPOINT", b"compact_boundary", b"COMPACT_BOUNDARY", b"microcompact_boundary", b"isCompactSummary", b"SUMMARY",
)


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def _find_project_root_fast(start: Path | None) -> Path:
    cur = (start or Path.cwd()).expanduser().resolve()
    probe = cur.parent if cur.is_file() else cur
    for _ in range(7):
        if any((probe / m).exists() for m in _PROJECT_MARKERS):
            return probe
        if probe.parent == probe:
            break
        probe = probe.parent
    return cur


def _stat_tag(label: str, path: Path) -> str:
    try:
        st = path.stat()
        return f"{label}:{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return ""


def _local_graph_dir(root: Path) -> Path | None:
    for s in ("context_graph", "graph"):
        c = root / ".rds" / s
        try:
            if (c / "nodes.jsonl").is_file():
                return c
        except OSError:
            continue
    return None


def _nb_files_sig(root: Path) -> str:
    if (gd := _local_graph_dir(root)) is not None:
        items = (("g_nodes", gd / "nodes.jsonl"), ("g_edges", gd / "edges.jsonl"), (".rds/state.json", root / ".rds" / "state.json"))
    else:
        items = tuple((rel, root / rel) for rel in ("NOTEBOOK.md", "BELIEFS.md", ".rds/state.json"))
    return "|".join(t for lbl, p in items if (t := _stat_tag(lbl, p)))


def match_trigger_patterns(patterns: list[str] | None, text: str) -> list[str]:
    matched, spaced = [], None
    for pat in patterns or []:
        if not isinstance(pat, str) or not pat:
            continue
        if r"\b" in pat and spaced is None:
            spaced = _CJK_R.sub(r"\1 \2", _CJK_L.sub(r"\1 \2", text))
        if re.search(pat, spaced if (r"\b" in pat and spaced is not None) else text, re.I):
            matched.append(pat)
    return matched


def match_skills(
    prompt: str, *, skills_dir: Path = SKILLS_DIR, max_skills: int = 2,
    cwd: Path | None = None, cooldown_state: dict[str, int] | None = None, turn_idx: int = 0,
) -> list[dict]:
    del cwd
    if not (text := (prompt or "").strip()) or not skills_dir.is_dir():
        return []
    hits: list[tuple[int, dict]] = []
    for d in sorted(p for p in skills_dir.iterdir() if p.is_dir()):
        if not isinstance(cfg := _fs.read_json_safe(d / "triggers.json"), dict) or not cfg or match_trigger_patterns(cfg.get("exclude"), text):
            continue
        kws = match_trigger_patterns(cfg.get("keywords"), text) + match_trigger_patterns(cfg.get("paths"), text)
        subs = []
        for sr in (cfg.get("subroutes") or []):
            if not isinstance(sr, dict) or (sr.get("require_skill") and not kws) or match_trigger_patterns(sr.get("exclude"), text):
                continue
            if cooldown_state is not None:
                cd, last_t = int(sr.get("cooldown_turns") or 0), cooldown_state.get(f"{d.name}:{sr.get('id') or sr.get('label') or ''}")
                if cd > 0 and type(last_t) is int and (turn_idx - last_t) < cd:
                    continue
            if match_trigger_patterns(sr.get("keywords"), text):
                subs.append(sr)
        if kws or subs:
            rec = {"skill": d.name, "dir": d, "must_read": cfg.get("must_read") or [], "then": str(cfg.get("then") or ""), "subroutes": subs, "matched": kws}
            hits.append((len(kws) * 2 + len(subs) * 3, rec))
    hits.sort(key=lambda x: (-x[0], x[1]["skill"]))
    return [h[1] for h in hits[:max_skills]]


def _pos_int(val: object) -> int:
    return val if type(val) is int and val > 0 else 0


def _is_compaction_boundary(obj: dict) -> bool:
    t, sub = str(obj.get("type") or "").strip().upper(), str(obj.get("subtype") or "").strip().lower()
    return t in ("CHECKPOINT", "COMPACT_BOUNDARY", "SUMMARY") or sub in ("compact_boundary", "microcompact_boundary") or obj.get("isCompactSummary") is True


def _sum_toks(d: dict, keys: tuple[str, ...]) -> int:
    return sum(_pos_int(d.get(k)) for k in keys)


def _extract_usage_tokens(obj: dict) -> int:
    if str(obj.get("type") or "").strip().upper() == "ERROR_MESSAGE" or str(obj.get("status") or "").strip().upper() == "ERROR":
        return 0
    if tot := _sum_toks(obj, ("input_tokens", "cache_read_tokens", "cache_creation_tokens")):
        return tot
    msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
    u = obj.get("usage") if isinstance(obj.get("usage"), dict) else (msg.get("usage") if isinstance(msg.get("usage"), dict) else None)
    if isinstance(u, dict):
        c_keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
        if ("cache_read_input_tokens" in u or "cache_creation_input_tokens" in u) and (tot := _sum_toks(u, c_keys)):
            return tot
        if (tot := _pos_int(u.get("prompt_tokens"))) or (tot := _sum_toks(u, ("input_tokens", "cache_read_tokens", "cache_creation_tokens"))):
            return tot
    info = (obj.get("payload") or {}).get("info") if isinstance(obj.get("payload"), dict) else None
    if isinstance(last_u := (info.get("last_token_usage") if isinstance(info, dict) else None), dict):
        if tot := _sum_toks(last_u, ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")):
            return tot
    um = obj.get("usageMetadata") if isinstance(obj.get("usageMetadata"), dict) else {}
    return _pos_int(um.get("promptTokenCount")) if um else 0


def estimate_transcript_tokens(transcript_path: Path | None) -> int:
    if not transcript_path or not transcript_path.is_file():
        return 0
    try:
        if (size := transcript_path.stat().st_size) <= 0:
            return 0
        with transcript_path.open("rb") as fh:
            head = fh.read(16)
            head = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
            if not head.lstrip().startswith(b"{"):
                return int(size // 4)
            for tail_cap in (512 * 1024, 4 * 1024 * 1024):
                fh.seek(pos := max(0, size - tail_cap))
                lines = fh.read().splitlines()
                lines, post_b = (lines[1:] if (pos > 0 and lines) else lines), 0
                for raw in reversed(lines):
                    if any(h in raw for h in _USAGE_HINTS):
                        try:
                            obj = json.loads(raw.decode("utf-8-sig", errors="replace"))
                        except ValueError:
                            obj = None
                        if isinstance(obj, dict):
                            if _is_compaction_boundary(obj):
                                return max(int(post_b // 4), _pos_int(obj.get("output_tokens")))
                            if (toks := _extract_usage_tokens(obj)) > 0:
                                return toks
                    post_b += len(raw) + 1
                if pos == 0:
                    return int(size // 4)
            return int(min(size, 4 * 1024 * 1024) // 4)
    except OSError:
        return 0


def _cache_file(root: Path, session_id: str) -> Path | None:
    if not session_id:
        return None
    cdir = Path(tempfile.gettempdir()) / "rds_router_cache"
    cdir.mkdir(parents=True, exist_ok=True)
    return cdir / f"{hashlib.sha256(f'{root}:{session_id}'.encode('utf-8')).hexdigest()[:16]}.json"


def _invoke_brief(cwd: Path, *, prompt: str, profile_path: Path | None, session_id: str, same_prompt: bool) -> str:
    mod = sys.modules.get("experience_brief") or _try_import("rds.memory.taste")
    if not callable(fn := getattr(mod, "build_brief", None) if mod is not None else None):
        return ""
    try:
        return str(fn(cwd, prompt=prompt, profile_path=profile_path, session_id=session_id, delta_only=bool(session_id), same_prompt=same_prompt) or "")
    except Exception:
        return ""


def _build_hook_parts(
    prompt: str, *, cwd: Path, profile_path: Path | None = None, session_id: str = "",
    transcript_path: Path | None = None, turn_id: str = "", invocation_num: int | None = None, _from_cli: bool = False,
) -> tuple[str, str]:
    root, cfile = _find_project_root_fast(cwd), _cache_file(_find_project_root_fast(cwd), session_id)
    prev, p_norm = ((_fs.read_json_safe(cfile) or {}) if cfile is not None else {}), (prompt or "").strip()
    p_sig = hashlib.sha256(p_norm.encode("utf-8")).hexdigest()[:16] if p_norm else ""
    same_p = bool(session_id and p_sig and prev.get("prompt_sig") == p_sig and (not turn_id or prev.get("turn_id") == turn_id))
    nb_sig = _nb_files_sig(root) if session_id else ""
    if type(invocation_num) is int and invocation_num > 0 and session_id and (same_p or not p_norm):
        if nb_sig and "nb_files_sig" in prev and prev.get("nb_files_sig") != nb_sig:
            delta = _invoke_brief(cwd, prompt=prompt, profile_path=profile_path, session_id=session_id, same_prompt=True)
            if cfile is not None:
                _fs.atomic_write_json(cfile, {**prev, "nb_files_sig": nb_sig, "last_inv_num": invocation_num})
            return delta, ""
        return "", ""
    if _from_cli and profile_path is not None:
        _profile.set_cli_profile(profile_path)
    prof = _profile.load_profile(profile_path) if profile_path else _profile.load_profile()
    cur_rev, state_gl = 0, ""
    if (root / ".rds" / "state.json").is_file():
        try:
            st = _state.load_state(root)
            cur_rev = int(st.get("state_rev") or st.get("revision") or 0)
            if session_id and "state_rev" in prev and prev.get("state_rev") != cur_rev and (gl := _state.render_active_glossary(st)):
                state_gl = f"[State Delta rev={cur_rev}]\n" + ("\n".join(gl) if isinstance(gl, list) else str(gl))[:900]
        except Exception:
            pass
    wake_fresh = bool(session_id and prev.get("wake_sent_sha") and prev.get("nb_files_sig") == nb_sig and prev.get("state_rev", 0) == cur_rev)
    parts: list[str] = []
    if not wake_fresh and (b := _invoke_brief(cwd, prompt=prompt, profile_path=profile_path, session_id=session_id, same_prompt=same_p)):
        parts.append(b)
    if state_gl:
        parts.append(state_gl)
    user_md, raw_lim = "", prof.get("compact_warn_tokens")
    try:
        lim = 384_000 if (raw_lim is None or raw_lim == "" or isinstance(raw_lim, bool)) else int(raw_lim)
    except (TypeError, ValueError, OverflowError):
        lim = 384_000
    est, new_c = estimate_transcript_tokens(transcript_path), dict(prev)
    if lim <= 0 or est < lim:
        new_c.pop("compact_warn_tokens", None)
    elif not _ws.COMPACT_RE.match(p_norm):
        suppressed = bool(session_id and (same_p or (not p_norm and bool(prev))))
        last_w = _pos_int(prev.get("compact_warn_tokens"))
        if not suppressed and (not session_id or last_w == 0 or est >= last_w + max(48_000, lim // 8)):
            banner = str(prof.get("compact_user_banner") or "> Context watermark: ~{active_k}k / {limit_k}k tokens. Consider `/compact`.")
            user_md = banner.format(active_k=est // 1000, limit_k=lim // 1000)
            if session_id:
                new_c["compact_warn_tokens"] = est
    if cfile is not None:
        _fs.atomic_write_json(cfile, {**new_c, "prompt_sig": p_sig, "turn_id": turn_id, "nb_files_sig": nb_sig, "state_rev": cur_rev})
    return "\n\n".join(p for p in parts if p.strip()), user_md


def build_hook_output(
    prompt: str, *, cwd: Path, profile_path: Path | None = None, session_id: str = "",
    transcript_path: Path | None = None, turn_id: str = "", invocation_num: int | None = None,
) -> str:
    combined, user_md = _build_hook_parts(
        prompt, cwd=cwd, profile_path=profile_path, session_id=session_id,
        transcript_path=transcript_path, turn_id=turn_id, invocation_num=invocation_num,
    )
    return "\n\n".join(p for p in (combined, user_md) if p.strip())


def build_session_start_wake(cwd: Path | None = None, *, max_chars: int = WAKE_MAX_CHARS, session_id: str = "") -> str:
    root, txt = _find_project_root_fast(cwd), ""
    if _local_graph_dir(root) is not None:
        try:
            hook = _state.DEFAULT_REGISTRAR.get_hook("build_graph_wake")
            if hook is None and (cm := _try_import("rds.kernel.cli")) is not None and hasattr(cm, "ensure_hooks_registered"):
                cm.ensure_hooks_registered()
                hook = _state.DEFAULT_REGISTRAR.get_hook("build_graph_wake")
            if callable(hook) and (cand := str(hook(root, max_tokens=450, max_chars=max_chars) or "").strip()):
                txt = cand[:max_chars]
        except Exception:
            pass
    cur_rev = 0
    if (root / ".rds" / "state.json").is_file():
        try:
            st = _state.load_state(root)
            cur_rev = int(st.get("state_rev") or st.get("revision") or 0)
            if not txt:
                gl = _state.render_active_glossary(st)
                txt = (f"[RDS Session Wake · {root.name}]\n" + ("\n".join(gl) if isinstance(gl, list) else str(gl)))[:max_chars]
        except Exception:
            pass
    if not txt:
        snippets = []
        for fn in ("GOAL.md", "NOTEBOOK.md", "STATUS.md"):
            fp = root / fn
            try:
                if fp.is_file():
                    ln = next((s[:160] for r in fp.read_text(encoding="utf-8-sig", errors="replace").splitlines() if (s := r.strip().lstrip("#>-* ").strip())), "")
                    if ln:
                        snippets.append(f"- {fn}: {ln}")
            except OSError:
                continue
        if snippets:
            txt = (f"[RDS Session Wake · {root.name}]\n" + "\n".join(snippets))[:max_chars]
    if session_id and txt and (cfile := _cache_file(root, session_id)) is not None:
        _fs.atomic_write_json(cfile, {"nb_files_sig": _nb_files_sig(root), "state_rev": cur_rev, "wake_sent_sha": hashlib.sha256(txt.encode("utf-8")).hexdigest()[:16]})
        _invoke_brief(root, prompt="", profile_path=None, session_id=session_id, same_prompt=False)
    return txt


def format_client_response(client: str, combined: str, user_md: str = "") -> dict | str:
    if client == "agy":
        if not combined and not user_md:
            return {}
        return {"injectSteps": [{"systemMessage": {"systemMessage": combined, **({"metadata": {"user_markdown": user_md}} if user_md else {})}}]}
    text = "\n\n".join(p for p in (combined, user_md) if p.strip())
    return ({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}} if text else {}) if client == "claude" else text


def _extract_hook_fields(payload: dict, *, cwd_override: Path | None = None, prompt_override: str = "") -> tuple[str, Path, str, Path | None]:
    prompt = prompt_override or str(payload.get("lastUserInput") or payload.get("prompt") or payload.get("user_message") or "")
    ws = payload.get("workspacePaths")
    raw_cwd = payload.get("cwd") or (ws[0] if isinstance(ws, list) and ws else "")
    sid = str(payload.get("conversationId") or payload.get("sessionId") or payload.get("session_id") or payload.get("conversation_id") or "")
    tp = payload.get("transcriptPath") or payload.get("transcript_path")
    return prompt, cwd_override or Path(str(raw_cwd or os.getcwd())), sid, (Path(str(tp)) if isinstance(tp, str) and tp.strip() else None)


def handle_pre_invocation(
    payload: dict[str, Any], *, client: str = "agy", cwd: Path | None = None,
    profile_path: Path | None = None, prompt_override: str = "", from_cli: bool = False,
) -> dict[str, Any] | str:
    prompt, eff_cwd, sid, tpath = _extract_hook_fields(payload, cwd_override=cwd, prompt_override=prompt_override)
    turn_id = str(payload.get("turnId") or payload.get("turn_id") or "")
    inv = payload.get("invocationNum", payload.get("invocation_num")) if client == "agy" else None
    inv_num = inv if type(inv) is int and inv >= 0 else None
    if inv_num is not None and inv_num > 0 and not sid and not prompt.lstrip().startswith("/"):
        return {} if client in ("agy", "claude") else ""
    combined, user_md = _build_hook_parts(
        prompt, cwd=eff_cwd, profile_path=profile_path, session_id=sid,
        transcript_path=tpath, turn_id=turn_id, invocation_num=inv_num, _from_cli=from_cli,
    )
    return format_client_response(client, combined, user_md)


build_pre_invocation_hook = handle_pre_invocation


def _read_stdin_json() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        buf = getattr(sys.stdin, "buffer", None)
        raw = buf.read() if buf is not None else sys.stdin.read().encode("utf-8", errors="replace")
        obj = json.loads(raw.decode("utf-8-sig", errors="replace")) if raw.strip() else {}
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Lean PreInvocation & SessionStart hook.")
    ap.add_argument("client", nargs="?", default="agy", choices=("agy", "claude", "codex", "cli", "test", "pre-invocation", "wake"))
    ap.add_argument("words", nargs="*")
    ap.add_argument("--client", dest="opt_client", default=None, choices=("agy", "claude", "codex", "cli"))
    ap.add_argument("--format", dest="fmt", default="hook", choices=("hook", "text", "json"))
    ap.add_argument("--profile", type=Path, default=None)
    ap.add_argument("--cwd", type=Path, default=None)
    ap.add_argument("--prompt", default="")
    args = ap.parse_args(argv)
    if args.client == "wake":
        eff_c, (_, eff_cwd, sid, _) = (args.opt_client or "agy"), _extract_hook_fields(_read_stdin_json(), cwd_override=args.cwd)
        txt = build_session_start_wake(args.cwd or eff_cwd, session_id=sid)
        if args.fmt == "hook":
            out = format_client_response(eff_c, txt)
            sys.stdout.buffer.write(json.dumps(out if isinstance(out, dict) else {"text": out}, ensure_ascii=False).encode("utf-8"))
        else:
            print(json.dumps({"ok": True, "text": txt, "chars": len(txt)}, ensure_ascii=False) if args.fmt == "json" else txt)
        return 0
    if args.client == "test":
        print("\n".join(f"- {m['skill']}: {', '.join(m['matched'])}" for m in match_skills(args.prompt or " ".join(args.words), cwd=args.cwd)) or "(no skill matched)")
        return 0
    eff_c = args.opt_client or ("agy" if args.client == "pre-invocation" else args.client)
    try:
        res = handle_pre_invocation(_read_stdin_json(), client=eff_c, cwd=args.cwd, profile_path=args.profile, prompt_override=args.prompt, from_cli=True)
    except Exception:
        if eff_c in ("agy", "claude"):
            if args.client == "pre-invocation":
                sys.stdout.write("{}\n")
            return 0
        raise
    if not res:
        if args.client == "pre-invocation":
            sys.stdout.write("{}\n")
    elif isinstance(res, dict):
        sys.stdout.buffer.write(json.dumps(res, ensure_ascii=False).encode("utf-8"))
    else:
        print(res)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
