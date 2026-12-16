"""Automatic zero-context Cold-Read PI Challenge & 0-token tunnel-vision detector.

Addresses the empirically verified sunk-cost blind spot of long executing sessions:
1. 0-token deterministic detector catches 4 real failure patterns (<5 ms):
   - FRAGMENTATION_ALERT (>=3 disconnected confirmed branches / patchwork list)
   - UNEXPLAINED_BOUNDARY (failure regime wrapped or relegated without root cause)
   - STACKING_OR_STALL (tuning stall or stacking extra backbones/wrappers on a plateau)
   - UPSTREAM_DOWNSTREAM_SPLIT (saturated upstream proxy while downstream stays stuck)
2. Detached zero-context Cold-Read PI worker reviews ONLY a sterile <=1,200-char
   digest (never the long chat transcript) and writes `.rds/cold_read_latest.json`.
3. Dual-channel hook notifies BOTH the main model (`additionalContext`) and the
   researcher (`user_md`) automatically with <=2 sharp PI counter-questions.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

sys.dont_write_bytecode = True
SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import rds_frontier_worker as fw  # noqa: E402
import rds_profile  # noqa: E402
import rds_workspace  # noqa: E402

_PATCHWORK_RE = re.compile(
    r"(?:[3-9]\s*(?:项|条|个)(?:独立|并列)?(?:原创)?(?:学术)?发现|发现\s*[34]|4\s+independent\s+findings|patchwork)",
    re.I,
)
_UNIFIED_WRAPPER_RE = re.compile(
    r"(?:大一统(?:算子|解法|框架)|unified\s+(?:operator|wrapper|framework)|ensemble\s+kalman|uki/eki|bundled\s+gradients)",
    re.I,
)
_STACKING_RE = re.compile(
    r"(?:第二(?:互补)?骨干|再(?:加|叠)一个(?:门控|分支|模块|骨干)|256-?D\s*融合|second\s+backbone|stack\s+another\s+(?:gate|module|branch)|双流球面|球面切向门控)",
    re.I,
)
_NEGATION_RE = re.compile(
    r"(?:\b(?:do\s+not|don't|never|avoid|without|not\s+to|stop|refuse\s+to)\b|不要|切勿|避免|不再|拒绝|别再?)",
    re.I,
)
_UPSTREAM_SAT_RE = re.compile(
    r"(?:(?:auc|acc(?:uracy)?|f1|r\^?2|score|iou|sr|top-?1|precision|recall|上游|准确率|精度|成功率|胜率)[^\n]{0,24}0\.99\d*|100\.0%[^\n]{0,40}(?:卡|停|未过|随机|0\.[012]))",
    re.I,
)
_HPARAM_NUM_RE = re.compile(r"\b(?:beta\d*|gamma|decay|momentum|ema|rho|alpha|eps(?:ilon)?)\s*=\s*0\.99\d*", re.I)
_DOWNSTREAM_STUCK_RE = re.compile(r"(?:卡死|没过|离\s*\d+\s*目标|负增益|停滞|plateau|stuck|still\s+fails|bottleneck|失效)", re.I)


def cold_read_config(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    raw = prof.get("cold_read_challenge") if isinstance(prof.get("cold_read_challenge"), dict) else {}
    # 0-token deterministic trap alerts default ON; detached LLM calls are an independent opt-in toggle.
    enabled = bool(raw.get("enabled", True))
    auto_spawn_llm = bool(raw.get("auto_spawn_llm", False))
    return {
        "enabled": enabled,
        "auto_spawn_llm": auto_spawn_llm,
        "cooldown_sec": max(60, int(raw.get("cooldown_sec", 600))),
        "ttl_hours": max(1.0, float(raw.get("ttl_hours", 12.0))),
    }


def _latest_path(root: Path) -> Path:
    return root / ".rds" / "cold_read_latest.json"


def _status_path(root: Path) -> Path:
    return root / ".rds" / "cold_read_status.json"


def _read_json(path: Path) -> dict[str, Any]:
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _age_seconds(ts_iso: str) -> float:
    if not ts_iso:
        return 1e12
    try:
        dt = _dt.datetime.fromisoformat(ts_iso.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone().replace(tzinfo=None)
        return max(0.0, (_dt.datetime.now() - dt).total_seconds())
    except ValueError:
        return 1e12


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            h = ctypes.windll.kernel32.OpenProcess(0x100000, False, int(pid))
            if not h:
                return False
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _short_file(path: Path, limit: int) -> str:
    if not path.is_file():
        return ""
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8-sig", errors="replace").splitlines() if ln.strip() and not ln.strip().startswith("<!--")]
    return " ".join(lines)[:limit]


def detect_tunnel_vision(
    project_root: Path | None = None,
    *,
    prompt: str = "",
    advisories: list[str] | None = None,
    stall_info: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """0-token deterministic detector for the 4 empirically validated research tunnel-vision traps."""
    root = (project_root or Path.cwd()).resolve()
    adv_list = [str(a) for a in (advisories or [])]
    adv_blob = "\n".join(adv_list)
    p_text = (prompt or "").strip()

    signals: list[dict[str, str]] = []
    questions: list[str] = []

    def _add(code: str, reason: str, question: str) -> None:
        if any(s["code"] == code for s in signals):
            return
        signals.append({"code": code, "reason": reason})
        if len(questions) < 2 and question not in questions:
            questions.append(question)

    if "FRAGMENTATION_ALERT" in adv_blob or _PATCHWORK_RE.search(p_text):
        _add(
            "FRAGMENTATION_ALERT",
            "Multiple independent findings/branches accumulated without one unifying mechanism.",
            "思考建议：这几条结论彼此独立，背后是否存在同一个更底层的统一机制或低维结构，可以将碎片收束为单一发现？",
        )

    if "UNEXPLAINED_BOUNDARY" in adv_blob or (_UNIFIED_WRAPPER_RE.search(p_text) and _DOWNSTREAM_STUCK_RE.search(p_text)):
        _add(
            "UNEXPLAINED_BOUNDARY",
            "Failure regime may be wrapped in a heavier operator before isolating its first-principles root cause.",
            "思考建议：在引入更重的统一封装前，先用 5 分钟切片核实：当前失效边界的第一性物理或机制原因是什么？",
        )

    def _match_non_negated(pat: re.Pattern[str], text: str) -> bool:
        for m in pat.finditer(text):
            prefix = text[max(0, m.start() - 32) : m.start()]
            if not _NEGATION_RE.search(prefix):
                return True
        return False

    has_boomerang = isinstance(stall_info, dict) and bool(stall_info.get("boomerang"))
    if has_boomerang:
        fam = str(stall_info.get("family") or "F").strip()
        chal = str(stall_info.get("challenger") or "C").strip()
        _add(
            "ASYMMETRIC_PATIENCE_CHECK",
            f"{fam} shows limited change on comparable evaluations after returning from a single {chal} attempt.",
            f"{fam} 近期在可比评测上变化有限，{chal} 仅尝试一次后回到了 {fam}。{chal} 已被有效证伪，还是仍有工程障碍未排除？继续推进 {chal} 和继续投入 {fam} 各需多少成本、还能检验什么、分别在什么条件下停止？",
        )

    stall_only = isinstance(stall_info, dict) and bool(stall_info.get("flagged")) and not has_boomerang
    if stall_only or _match_non_negated(_STACKING_RE, p_text):
        _add(
            "STACKING_OR_STALL",
            "Stacking extra backbones/constraints or tuning stall detected before testing simpler premises.",
            "思考建议：在继续叠加模块或约束前，若去掉当前最重的前提假设（或先完成现有单模端到端错因拆解），瓶颈是否仍然存在？",
        )

    p_no_hparam = _HPARAM_NUM_RE.sub(" ", p_text)
    if _UPSTREAM_SAT_RE.search(p_no_hparam) and _DOWNSTREAM_STUCK_RE.search(p_text):
        _add(
            "UPSTREAM_DOWNSTREAM_SPLIT",
            "Upstream proxy metric looks near ceiling while downstream end-to-end target remains stuck.",
            "思考建议：上游代理指标接近上限而下游指标停滞，上游训练或预训练目标是否漏掉了下游真正要解的结构问题？",
        )

    goal_snip = _short_file(root / "GOAL.md", 300)
    status_snip = _short_file(root / "STATUS.md", 320)
    prop_snip = re.sub(r"\s+", " ", p_text)[:520]
    sig_codes = [s["code"] for s in signals]
    digest_parts = [
        f"Project: {root.name}",
        f"Goal: {goal_snip}" if goal_snip else "",
        f"Status: {status_snip}" if status_snip else "",
        f"Triggered Traps: {', '.join(sig_codes)}" if sig_codes else "Triggered Traps: none",
        f"Current Proposal/Report: {prop_snip}" if prop_snip else "",
    ]
    digest = "\n".join(p for p in digest_parts if p)[:1200]
    sig_hash = hashlib.sha256(f"{sig_codes}|{prop_snip[:160]}".encode("utf-8")).hexdigest()[:12]
    return {
        "triggered": bool(signals),
        "signals": signals,
        "pi_questions": questions,
        "digest": digest,
        "signature": sig_hash,
    }


def _deterministic_challenge(det: dict[str, Any]) -> dict[str, Any]:
    sigs = det.get("signals") or []
    if not sigs:
        return {
            "verdict": "proceed",
            "sunk_cost_blind_spot": "No obvious fragmentation, stacking stall, or unexplained boundary trap detected.",
            "hidden_assumption_to_drop": "Verify the strongest dumb baseline before adding any new architectural complexity.",
            "pi_questions_for_user": [
                "如果把当前方案砍掉一半复杂度，核心增益还能保留多少？",
            ],
        }
    return {
        "verdict": "stop_and_diagnose" if len(sigs) >= 2 else "challenge",
        "sunk_cost_blind_spot": sigs[0]["reason"],
        "hidden_assumption_to_drop": "Question the heaviest presupposed constraint or wrapper before running more training.",
        "pi_questions_for_user": list(det.get("pi_questions") or [])[:2],
    }


def run_cold_read_challenge(
    project_root: Path | None = None,
    *,
    proposal: str = "",
    advisories: list[str] | None = None,
    stall_info: dict[str, Any] | None = None,
    model: str = "",
    profile: dict[str, Any] | None = None,
    caller: Callable[..., tuple[str, str]] | None = None,
    allow_network: bool = True,
    offline: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Run a strictly zero-context Cold-Read PI review on a sterile <=1,200-char digest."""
    root = (project_root or Path.cwd()).resolve()
    prof = profile if isinstance(profile, dict) else rds_profile.load_profile()
    det = detect_tunnel_vision(root, prompt=proposal, advisories=advisories, stall_info=stall_info)
    force_deterministic = bool(offline) or (not allow_network and caller is None)
    if force_deterministic:
        target = {"transport": "deterministic", "model": "deterministic-offline"}
    else:
        target = fw.resolve_worker_target(model=model, profile=prof, allow_network=allow_network)
    now_iso = _dt.datetime.now().isoformat(timespec="seconds")
    st_path = _status_path(root)
    if not dry_run:
        fw._write_json(st_path, {"status": "running", "pid": os.getpid(), "started_at": now_iso, "signature": det["signature"]})

    worker_error = ""
    challenge: dict[str, Any] | None = None
    if not force_deterministic and (caller is not None or target.get("transport") != "deterministic"):
        cold_prompt = (
            "You are a thoughtful, zero-context Research Peer performing a 30-second COLD READ to help a scientist avoid sunk-cost tunnel vision.\n"
            "Your tone is collegial and helpful—give sharp thinking prompts that lift cognitive load, never bossy orders.\n"
            "You have NO prior history with this project—judge strictly from the sterile card below:\n\n"
            f"{det['digest']}\n\n"
            "Offer: (1) the single sharpest sunk-cost blind spot worth checking, "
            "(2) one hidden assumption or heavy constraint worth questioning, and "
            "(3) at most 2 concise, plain-language thinking prompts to help the researcher decide their next move.\n"
            "Write all JSON string values in the SAME language as the Current Proposal/Report (concise Chinese if Chinese, English if English).\n"
            "Return ONLY valid JSON matching:\n"
            '{"verdict": "proceed|challenge|stop_and_diagnose", '
            '"sunk_cost_blind_spot": "<1 concise sentence>", '
            '"hidden_assumption_to_drop": "<1 concise sentence>", '
            '"pi_questions_for_user": ["<thinking prompt 1>", "<thinking prompt 2>"]}'
        )
        fn = caller or fw._call_llm_text
        raw, err = fn(cold_prompt, target, cwd=root, timeout=90, max_tokens=None)
        if err:
            worker_error = err
        parsed = fw._extract_json_payload(raw) if raw else None
        if isinstance(parsed, dict) and parsed.get("sunk_cost_blind_spot"):
            verdict = str(parsed.get("verdict") or "challenge").lower().strip()
            if verdict not in ("proceed", "challenge", "stop_and_diagnose"):
                verdict = "challenge"
            qs = [str(q).strip()[:220] for q in (parsed.get("pi_questions_for_user") or []) if str(q).strip()][:2]
            challenge = {
                "verdict": verdict,
                "sunk_cost_blind_spot": str(parsed.get("sunk_cost_blind_spot") or "").strip()[:300],
                "hidden_assumption_to_drop": str(parsed.get("hidden_assumption_to_drop") or "").strip()[:260],
                "pi_questions_for_user": qs or det["pi_questions"][:2],
            }

    used_fallback = challenge is None
    if challenge is None:
        challenge = _deterministic_challenge(det)

    payload = {
        "schema": "rds.cold_read.v1",
        "generated_at": now_iso,
        "project_root": str(root),
        "signature": det["signature"],
        "worker_model": target["model"] if not used_fallback else "deterministic-offline",
        "used_fallback": used_fallback,
        "worker_error": worker_error,
        "deterministic_signals": det["signals"],
        "challenge": challenge,
    }
    if not dry_run:
        fw._write_json(_latest_path(root), payload)
        fw._write_json(st_path, {
            "status": "done", "pid": os.getpid(), "finished_at": now_iso,
            "signature": det["signature"], "verdict": challenge["verdict"],
        })
    return payload


def spawn_cold_read_async(
    project_root: Path | None = None,
    *,
    proposal: str = "",
    profile: dict[str, Any] | None = None,
    offline: bool = False,
    spawner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    root = (project_root or Path.cwd()).resolve()
    cfg = cold_read_config(profile)
    st = _read_json(_status_path(root))
    if st.get("status") == "running" and _pid_alive(int(st.get("pid") or 0)):
        return {"spawned": False, "reason": "already_running", "pid": int(st.get("pid") or 0)}
    last_ts = str(st.get("finished_at") or st.get("started_at") or "")
    if last_ts and _age_seconds(last_ts) < cfg["cooldown_sec"]:
        return {"spawned": False, "reason": "cooldown"}

    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()), "--root", str(root)]
    if offline:
        cmd.append("--offline")
    if proposal.strip():
        cmd.extend(["--proposal", proposal.strip()[:700]])
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
    kw: dict[str, Any] = {
        "cwd": str(root), "env": env,
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
    else:
        kw["start_new_session"] = True
    try:
        proc = (spawner or subprocess.Popen)(cmd, **kw)
        pid = int(getattr(proc, "pid", 0) or 0)
        fw._write_json(_status_path(root), {
            "status": "running", "pid": pid,
            "started_at": _dt.datetime.now().isoformat(timespec="seconds"),
        })
        return {"spawned": True, "pid": pid}
    except OSError as exc:
        return {"spawned": False, "reason": f"spawn_failed: {exc}"}


def summarize_for_status(
    project_root: Path,
    *,
    advisories: list[str] | None = None,
    stall_info: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Compact 0-token summary for `rds status --ai` (silent/None when healthy)."""
    det = detect_tunnel_vision(project_root, advisories=advisories, stall_info=stall_info)
    cached = _read_json(_latest_path(project_root))
    cfg = cold_read_config()
    fresh_cached = bool(cached) and _age_seconds(str(cached.get("generated_at") or "")) <= cfg["ttl_hours"] * 3600.0
    ch = (cached.get("challenge") or {}) if fresh_cached else {}
    verdict = str(ch.get("verdict") or ("challenge" if det["triggered"] else "proceed"))
    if not det["triggered"] and verdict == "proceed":
        return None
    qs = list(ch.get("pi_questions_for_user") or det["pi_questions"])[:2]
    return {
        "verdict": verdict,
        "signals": [s["code"] for s in det["signals"]],
        "blind_spot": str(ch.get("sunk_cost_blind_spot") or (det["signals"][0]["reason"] if det["signals"] else "")),
        "pi_questions": qs,
        "source": cached.get("worker_model") if fresh_cached else "deterministic-0tok",
    }


def _extract_last_assistant_text(transcript_path: Path | None, max_chars: int = 900) -> str:
    """Read tail <=16 KB of a JSONL transcript to inspect the executing AI's own latest report (0-token)."""
    if transcript_path is None or not transcript_path.is_file():
        return ""
    try:
        size = transcript_path.stat().st_size
        with transcript_path.open("rb") as fh:
            if size > 16_384:
                fh.seek(size - 16_384)
            chunk = fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""
    for line in reversed(chunk.splitlines()):
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        role = str(rec.get("role") or rec.get("type") or "").lower()
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else rec
        role = role or str(msg.get("role") or "").lower()
        if "assistant" not in role and "model" not in role:
            continue
        content = msg.get("text") or msg.get("content") or ""
        if isinstance(content, list):
            content = " ".join(str(b.get("text") or "") for b in content if isinstance(b, dict))
        txt = re.sub(r"\s+", " ", str(content or "")).strip()
        if len(txt) >= 30:
            return txt[:max_chars]
    return ""


def hook_cold_read_challenge(
    prompt: str,
    *,
    cwd: Path,
    profile: dict[str, Any] | None = None,
    session_cache: dict[str, Any] | None = None,
    same_prompt: bool = False,
    transcript_path: Path | None = None,
    spawner: Callable[..., Any] | None = None,
) -> tuple[str, str, dict[str, Any]]:
    """PreInvocation / UserPromptSubmit hook returning (context_for_ai, user_md_banner, cache_updates)."""
    cfg = cold_read_config(profile)
    if not cfg["enabled"]:
        return "", "", {}
    cache = dict(session_cache or {})
    updates: dict[str, Any] = {}
    root = Path(rds_workspace.discover_workspace(cwd)["project_root"])
    ctx_parts: list[str] = []
    user_lines: list[str] = []

    # 1. Inject any finished fresh zero-context LLM Cold-Read PI challenge (once per generated_at)
    latest = _read_json(_latest_path(root))
    if latest and _age_seconds(str(latest.get("generated_at") or "")) <= cfg["ttl_hours"] * 3600.0:
        gen_ts = str(latest.get("generated_at") or "")
        ch = latest.get("challenge") or {}
        verdict = str(ch.get("verdict") or "proceed")
        if gen_ts and cache.get("cold_read_injected_ts") != gen_ts and verdict in ("challenge", "stop_and_diagnose"):
            qs = [str(q) for q in (ch.get("pi_questions_for_user") or [])[:2]]
            lines = [
                f"[RDS Cold-Read PI Challenge · {verdict} · worker={latest.get('worker_model')}]",
                f"- Possible blind spot: {ch.get('sunk_cost_blind_spot', '')}",
                f"- Assumption worth questioning: {ch.get('hidden_assumption_to_drop', '')}",
                "- Suggestion: Self-check or falsify this before committing more patches/compute, and share the thinking prompts below with the researcher if direction is affected.",
            ]
            for idx, q in enumerate(qs, 1):
                lines.append(f"  Q{idx}: {q}")
            ctx_parts.append("\n".join(lines))
            if qs:
                user_lines.append(
                    f"> **[RDS Cold-Read PI · 辅助思考建议]** {ch.get('sunk_cost_blind_spot', '')} — 可供参考的角度：{' / '.join(qs)}"
                )
            updates["cold_read_injected_ts"] = gen_ts

    # 2. 0-token deterministic trap detection across BOTH user prompt AND executing AI's latest report
    if not same_prompt:
        ai_tail = _extract_last_assistant_text(transcript_path)
        scan_text = "\n".join(p for p in (prompt.strip(), ai_tail) if p)
        det = detect_tunnel_vision(root, prompt=scan_text)
        already_covered_by_llm = bool(ctx_parts) and str(latest.get("signature") or "") == det["signature"]
        if det["triggered"] and not already_covered_by_llm and cache.get("cold_read_sig") != det["signature"]:
            codes = ", ".join(s["code"] for s in det["signals"])
            qs = det["pi_questions"][:2]
            alert_lines = [
                f"[RDS Auto Tunnel-Vision Alert · {codes}]",
                "- Quick sanity check before stacking code or GPU runs — verify these angles or share them with the researcher to assist thinking:",
            ]
            for idx, q in enumerate(qs, 1):
                alert_lines.append(f"  Q{idx}: {q}")
            ctx_parts.append("\n".join(alert_lines))
            if qs and not user_lines:
                user_lines.append(f"> **[RDS 辅助思考 · {codes}]** {qs[0]}")
            updates["cold_read_sig"] = det["signature"]
            if cfg["auto_spawn_llm"]:
                spawn_cold_read_async(root, proposal=scan_text, profile=profile, spawner=spawner)
        elif det["triggered"] and already_covered_by_llm:
            updates["cold_read_sig"] = det["signature"]

    return "\n\n".join(ctx_parts), "\n".join(user_lines), updates


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-context Cold-Read PI Challenge & 0-token tunnel-vision detector.")
    ap.add_argument("target", nargs="?", type=Path, default=None, help="Optional project dir or proposal markdown file")
    ap.add_argument("--root", type=Path, default=None, help="Project root directory")
    ap.add_argument("--proposal", default="", help="Short report/proposal text to cold-read")
    ap.add_argument("--model", default="", help="Optional worker model override")
    ap.add_argument("--async", dest="run_async", action="store_true", help="Spawn detached background Cold-Read PI")
    ap.add_argument("--status", action="store_true", help="Show latest cached Cold-Read PI receipt")
    ap.add_argument("--offline", action="store_true", help="Force 0-token deterministic mode (no LLM calls)")
    ap.add_argument("--json", action="store_true", help="Emit JSON output")
    args = ap.parse_args(argv)

    proposal_text = args.proposal
    base_root = args.root
    if args.target is not None:
        if args.target.is_file():
            proposal_text = proposal_text or args.target.read_text(encoding="utf-8-sig", errors="replace")[:1500]
            base_root = base_root or args.target.parent
        elif args.target.is_dir():
            base_root = base_root or args.target
    root = Path(rds_workspace.discover_workspace(base_root)["project_root"])

    if args.status:
        out = {"latest": _read_json(_latest_path(root)), "status": _read_json(_status_path(root))}
        print(json.dumps(out, ensure_ascii=False, indent=2) if args.json else f"COLD READ STATUS: {out['status'].get('status', 'idle')} (verdict={out['latest'].get('challenge', {}).get('verdict', 'none')})")
        return 0
    if args.run_async:
        res = spawn_cold_read_async(root, proposal=proposal_text, offline=bool(args.offline))
        print(json.dumps(res, ensure_ascii=False, indent=2) if args.json else f"COLD READ ASYNC: spawned={res['spawned']} ({res.get('reason') or res.get('pid')})")
        return 0

    res = run_cold_read_challenge(root, proposal=proposal_text, model=args.model, allow_network=not args.offline, offline=bool(args.offline))
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        ch = res["challenge"]
        print(f"RDS COLD-READ PI [{ch['verdict'].upper()}] worker={res['worker_model']}")
        print(f"  Blind spot : {ch['sunk_cost_blind_spot']}")
        print(f"  Drop check : {ch['hidden_assumption_to_drop']}")
        for idx, q in enumerate(ch.get("pi_questions_for_user") or [], 1):
            print(f"  PI Q{idx}      : {q}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
