"""Research program ops, legacy freeze/verify, AND Live-Verified Handoff v2 (`pack` & `verify`).

Consolidates `skills/research-gate/scripts/program_cli.py` + Handoff v2 (`rds_v8_collab_handoff_spec.md` §3).
Target latency: `pack < 2.0s`, `verify < 1.0s`, single-block kickoff `<= 25` lines.
Exit codes for `verify`: `0 = CLEAN`, `1 = WARN_DRIFT`, `2 = BLOCKING_DRIFT`.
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
import uuid
from pathlib import Path
from typing import Any, Callable, Sequence

sys.dont_write_bytecode = True

from rds.kernel import fs as _fs  # noqa: E402
from rds.solve import belief as _belief  # noqa: E402
from rds.solve import program as _prog  # noqa: E402
from rds.solve import run_fsm as _fsm  # noqa: E402

_PRIOR_ART_RE = re.compile(r"prior\s*art|arXiv:\d{4}\.\d{4,5}|https?://|先行工作|文献|相关工作", re.I)
HANDOFF_SCHEMA = "rds.handoff.v2"


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _run_git(root: Path, args: list[str], *, timeout: float = 2.0, strip: bool = True) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL, check=False,
        )
        raw = proc.stdout or ""
        return proc.returncode, (raw.strip() if strip else raw.rstrip("\r\n"))
    except (OSError, subprocess.TimeoutExpired):
        return 124, ""


def _capture_git_snapshot(root: Path) -> dict[str, Any]:
    rc_b, branch = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    rc_h, head_sha = _run_git(root, ["rev-parse", "HEAD"])
    if rc_b != 0 or rc_h != 0:
        probe_errs: list[str] = []
        if rc_b == 124 or rc_h == 124:
            probe_errs.append(f"rev-parse timeout/error (rc_b={rc_b}, rc_h={rc_h})")
        return {
            "is_git": False, "probe_ok": not probe_errs, "probe_errors": probe_errs,
            "branch": "", "head_sha": "", "upstream": "", "ahead": 0, "behind": 0,
            "dirty_count": 0, "dirty_files": [], "untracked_files": [], "dirty_patch_sha256": "", "worktrees": [],
        }
    probe_errors: list[str] = []
    _, upstream = _run_git(root, ["rev-parse", "--abbrev-ref", "@{u}"])
    ahead = behind = 0
    if upstream:
        rc_lr, lr = _run_git(root, ["rev-list", "--left-right", "--count", f"{upstream}...HEAD"])
        if rc_lr == 0 and len(parts := lr.split()) == 2:
            behind, ahead = int(parts[0]), int(parts[1])
    rc_p, porcelain = _run_git(root, ["status", "--porcelain"], strip=False)
    if rc_p != 0:
        probe_errors.append(f"git status --porcelain failed (rc={rc_p})")
    dirty_files, untracked_files = [], []
    for ln in porcelain.splitlines():
        if len(ln) >= 4:
            code, rel = ln[:2], ln[3:].rstrip("\r\n").replace("\\", "/")
            if rel.startswith(".rds/handoff/") or rel in (".rds/", ".rds"):
                continue
            (untracked_files if code == "??" else dirty_files).append(rel)
    rc_d, diff_txt = _run_git(root, ["diff", "HEAD"], strip=False)
    if rc_d != 0:
        probe_errors.append(f"git diff HEAD failed (rc={rc_d})")
    diff_sha = hashlib.sha256(diff_txt.encode("utf-8")).hexdigest()[:16] if diff_txt else ""
    rc_w, wt_raw = _run_git(root, ["worktree", "list", "--porcelain"], strip=False)
    if rc_w != 0:
        probe_errors.append(f"git worktree list failed (rc={rc_w})")
    worktrees: list[dict[str, str]] = []
    cur: dict[str, str] = {}
    for ln in [*wt_raw.splitlines(), ""]:
        if not ln.strip():
            if cur.get("path"):
                worktrees.append(cur)
            cur = {}
        elif ln.startswith("worktree "):
            p = Path(ln[9:].strip())
            try:
                rel_p = p.resolve().relative_to(root.resolve()).as_posix() or "."
            except ValueError:
                rel_p = p.name
            cur["path"] = ln[9:].strip()
            cur["rel_path"] = rel_p
        elif ln.startswith("HEAD "):
            cur["head_sha"] = ln[5:].strip()[:12]
        elif ln.startswith("branch "):
            cur["branch"] = ln[7:].strip().replace("refs/heads/", "")
    return {
        "is_git": True, "probe_ok": not probe_errors, "probe_errors": probe_errors,
        "branch": branch, "head_sha": head_sha, "upstream": upstream,
        "ahead": ahead, "behind": behind, "dirty_count": len(dirty_files) + len(untracked_files),
        "dirty_files": sorted(dirty_files), "untracked_files": sorted(untracked_files),
        "dirty_patch_sha256": diff_sha, "worktrees": worktrees,
    }


def _probe_remote_pr(root: Path, *, enabled: bool, timeout: float = 1.2) -> dict[str, Any]:
    if not enabled:
        return {"probed": False, "number": None, "state": "", "head_sha": "", "mergeable": ""}
    try:
        proc = subprocess.run(
            ["gh", "pr", "view", "--json", "number,state,headRefOid,mergeable"],
            cwd=str(root), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, stdin=subprocess.DEVNULL, check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            obj = json.loads(proc.stdout)
            return {"probed": True, "number": obj.get("number"), "state": str(obj.get("state") or ""), "head_sha": str(obj.get("headRefOid") or ""), "mergeable": str(obj.get("mergeable") or "")}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return {"probed": False, "number": None, "state": "UNKNOWN", "head_sha": "", "mergeable": ""}


def _capture_active_jobs(root: Path, extra_jobs: Sequence[dict[str, Any]] = ()) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = [dict(j) for j in extra_jobs if isinstance(j, dict)]
    leases_p = root / ".rds" / "run_leases.json"
    if leases_p.is_file():
        try:
            rows = json.loads(leases_p.read_text(encoding="utf-8-sig"))
            for r in (rows if isinstance(rows, list) else []):
                if isinstance(r, dict) and not r.get("resource_released"):
                    pid = r.get("pid")
                    status = "UNKNOWN_PID" if not isinstance(pid, int) else ("RUNNING" if _fs.pid_alive(pid, default_invalid=False) else "EXITED")
                    jobs.append({"kind": "local_pid", "id": str(r.get("run_id") or r.get("lease_token") or ""), "pid": int(pid) if isinstance(pid, int) else None, "host": str(r.get("host") or ""), "process_start_time": r.get("process_start_time"), "status": status, "expected_artifact": str(r.get("expected_artifact") or "")})
        except (OSError, ValueError) as exc:
            jobs.append({"kind": "lease_probe_error", "id": "run_leases.json", "pid": None, "status": "PROBE_ERROR", "error": str(exc)[:120], "expected_artifact": ""})
    return jobs


def _render_kickoff_prompt(ho: dict[str, Any]) -> str:
    git = ho["live_snapshot"]["git"]
    sl = ho["state_slice"]
    trk = sl.get("active_main_track") or {}
    slots = sl.get("slots") or {}
    champ = (slots.get("champion") or {}).get("human_name") or "(none)"
    base = (slots.get("baseline") or {}).get("human_name") or "(none)"
    chals = ", ".join((c.get("human_name") or "") for c in (slots.get("challengers") or [])[:2] if isinstance(c, dict)) or "(none)"
    tbs = ", ".join((t.get("mechanism_class") or "") for t in (sl.get("tombstones") or [])[:2] if isinstance(t, dict)) or "(none)"
    ep = ho["epistemic"]
    facts = ep.get("verified_facts") or []
    infs = ep.get("agent_inferences") or []
    confs = ep.get("open_conflicts") or []
    crits = ep.get("unverified_criteria") or []
    ma = ho["memory_anchors"]
    lines = [
        "```markdown",
        f"Resume `{ho['project_id']}` (`{git.get('branch') or 'nogit'}@{(git.get('head_sha') or 'none')[:7]}`, mode=`{ho['mode']}`, handoff=`{ho['handoff_id']}`).",
        f"First run `rds handoff verify`, then continue main track: **{trk.get('title') or '(unset)'}**.",
        "",
        "## Verified Facts",
        *[f"- {f['claim']} (`{f['pointer']}`)" for f in facts[:3]],
        f"- Slots: ★ {champ} | ☆ {base} | △ {chals} | ✗ {tbs}",
        "## Agent Inferences",
        *([f"- {x}" for x in infs[:2]] or ["- (none)"]),
        "## Open Conflicts",
        *([f"- {x}" for x in confs[:2]] or ["- none"]),
        "## Unverified Criteria & Exact Next Step",
        *([f"- Unverified: {x}" for x in crits[:2]] or ["- Unverified: (none)"]),
        f"- Next step: {ep['exact_next_step']}",
        f"- Memory anchors (`--no-refresh`): `obelisk:{ma.get('obelisk_session_id') or 'none'}` ({len(ma.get('anchor_uuids') or [])} UUIDs)",
        "```",
    ]
    return "\n".join(lines[:25])


def _render_handoff_md(ho: dict[str, Any]) -> str:
    ep = ho["epistemic"]
    return _belief.render_handoff_template(
        verified_facts=[f"{f['claim']} ({f['pointer']})" for f in ep["verified_facts"]],
        agent_inferences=ep["agent_inferences"],
        open_conflicts=ep["open_conflicts"],
        unverified_criteria=ep["unverified_criteria"],
        next_step=ep["exact_next_step"],
    )


def pack_handoff_v2(
    project_root: Path | None = None, *, with_pr: bool = False, source_conversation_id: str = "",
    obelisk_session_id: str = "", anchor_uuids: Sequence[dict[str, str]] = (),
    tracekb_refs: Sequence[str] = (), verified_facts: Sequence[dict[str, str]] = (),
    agent_inferences: Sequence[str] = (), open_conflicts: Sequence[str] = (),
    unverified_criteria: Sequence[str] = (), exact_next_step: str = "",
    active_jobs: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """Capture live 0-token reality into `.rds/handoff/latest.{json,md}` + `<=25L` single-block kickoff."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    facts = [dict(f) for f in verified_facts]
    if any(not str(f.get("pointer") or "").strip() for f in facts):
        return {"ok": False, "exit_code": 2, "errors": ["ANTI_FOSSILIZATION: every verified_facts item requires a non-empty pointer"]}
    next_step = str(exact_next_step or "").strip()
    if not next_step:
        return {"ok": False, "exit_code": 2, "errors": ["ANTI_FOSSILIZATION: exact_next_step is required"]}

    st = _fs.read_json_safe(root / ".rds" / "state.json") or {}
    git_snap = _capture_git_snapshot(root)
    pr_snap = _probe_remote_pr(root, enabled=with_pr)
    jobs = _capture_active_jobs(root, active_jobs)
    now_iso = _utc_now()
    ho_id = f"ho_{_dt.datetime.now(_dt.timezone.utc).strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}"
    ho: dict[str, Any] = {
        "schema": HANDOFF_SCHEMA,
        "handoff_id": ho_id,
        "created_at": now_iso,
        "project_id": str(st.get("domain_slug") or st.get("project_id") or root.name),
        "state_rev": int(st.get("state_rev") if st.get("state_rev") is not None else (st.get("revision") or 0)),
        "mode": str(st.get("mode") or st.get("profile") or "research"),
        "live_snapshot": {"git": git_snap, "remote_pr": pr_snap, "active_jobs": jobs},
        "state_slice": {
            "active_main_track": st.get("active_main_track") or {},
            "side_quests": list(st.get("side_quests") or []),
            "slots": st.get("slots") or st.get("promoted_slots") or {"champion": None, "baseline": None, "challengers": []},
            "anonymous_probes": list(st.get("anonymous_probes") or []),
            "tombstones": list(st.get("tombstones") or []),
        },
        "epistemic": {
            "verified_facts": facts,
            "agent_inferences": [str(x) for x in agent_inferences],
            "open_conflicts": [str(x) for x in open_conflicts],
            "unverified_criteria": [str(x) for x in unverified_criteria],
            "exact_next_step": next_step,
        },
        "memory_anchors": {
            "source_conversation_id": source_conversation_id,
            "obelisk_session_id": obelisk_session_id,
            "anchor_uuids": list(anchor_uuids),
            "tracekb_refs": list(tracekb_refs),
        },
        "verified_by_sessions": [],
    }
    ho_dir = root / ".rds" / "handoff"
    hist_p = ho_dir / "history" / f"{ho_id}.json"
    latest_json, latest_md = ho_dir / "latest.json", ho_dir / "latest.md"
    kickoff = _render_kickoff_prompt(ho)
    md_text = _render_handoff_md(ho)
    _fs.atomic_write_json(latest_json, ho)
    _fs.atomic_write_json(hist_p, ho)
    _fs.atomic_write_text(latest_md, md_text)
    return {"ok": True, "exit_code": 0, "handoff_id": ho_id, "latest_json": str(latest_json), "latest_md": str(latest_md), "kickoff_prompt": kickoff, "handoff": ho}


def verify_handoff_v2(
    handoff_path: Path | None = None, *, project_root: Path | None = None, with_pr: bool = False,
    obelisk_check_fn: Callable[[list[dict[str, str]]], list[str]] | None = None,
) -> dict[str, Any]:
    """1-second live drift detector. Exit codes: `0 = CLEAN`, `1 = WARN_DRIFT`, `2 = BLOCKING_DRIFT`."""
    root = Path(project_root).expanduser().resolve() if project_root is not None else Path.cwd().resolve()
    hp = Path(handoff_path).expanduser().resolve() if handoff_path is not None else (root / ".rds" / "handoff" / "latest.json")
    ho = _fs.read_json_safe(hp)
    if not isinstance(ho, dict) or ho.get("schema") != HANDOFF_SCHEMA:
        return {"ok": False, "status": "BLOCKING_DRIFT", "exit_code": 2, "drifts": [{"code": "HANDOFF_MISSING_OR_INVALID", "severity": "BLOCKING", "detail": str(hp)}], "summary": "missing/invalid handoff"}
    drifts: list[dict[str, str]] = []
    snap = ho.get("live_snapshot") or {}
    snap_git = snap.get("git") or {}
    if snap_git.get("is_git") or snap_git.get("probe_ok") is False:
        live_git = _capture_git_snapshot(root)
        if snap_git.get("probe_ok") is False:
            drifts.append({"code": "SNAPSHOT_GIT_PROBE_FAILED", "severity": "WARN", "detail": "; ".join(snap_git.get("probe_errors") or ["pack-time git probe failed"])})
        if snap_git.get("is_git") and (not live_git.get("is_git") or not live_git.get("probe_ok", True)):
            errs = "; ".join(live_git.get("probe_errors") or ["git repository unreachable"])
            drifts.append({"code": "GIT_PROBE_FAILED", "severity": "BLOCKING", "detail": errs})
        elif snap_git.get("is_git"):
            if live_git.get("branch") != snap_git.get("branch"):
                drifts.append({"code": "GIT_BRANCH_CHANGED", "severity": "BLOCKING", "detail": f"{snap_git.get('branch')} -> {live_git.get('branch')}"})
            if live_git.get("head_sha") != snap_git.get("head_sha"):
                drifts.append({"code": "GIT_HEAD_DIVERGED", "severity": "BLOCKING", "detail": f"{str(snap_git.get('head_sha'))[:7]} -> {str(live_git.get('head_sha'))[:7]}"})
            if live_git.get("dirty_files") != snap_git.get("dirty_files") or live_git.get("dirty_patch_sha256") != snap_git.get("dirty_patch_sha256"):
                drifts.append({"code": "DIRTY_TREE_CHANGED", "severity": "BLOCKING", "detail": "tracked dirty files or diff SHA changed"})
            if set(live_git.get("untracked_files") or []) - set(snap_git.get("untracked_files") or []):
                drifts.append({"code": "NEW_UNTRACKED_FILES", "severity": "WARN", "detail": "new untracked file(s) appeared"})
            live_wts = {w.get("rel_path") for w in (live_git.get("worktrees") or [])}
            for wt in (snap_git.get("worktrees") or []):
                if wt.get("rel_path") not in live_wts:
                    drifts.append({"code": "WORKTREE_MISSING", "severity": "BLOCKING", "detail": f"missing worktree {wt.get('rel_path')}"})
    for job in (snap.get("active_jobs") or []):
        if job.get("kind") == "lease_probe_error":
            drifts.append({"code": "LEASE_PROBE_FAILED", "severity": "WARN", "detail": str(job.get("error") or "run_leases unreadable")})
            continue
        pid = job.get("pid")
        art = str(job.get("expected_artifact") or "").strip()
        art_ok = bool(art and (root / art).exists())
        if pid is None:
            drifts.append({"code": "JOB_PID_MISSING", "severity": "WARN", "detail": f"{job.get('id')} has no live PID"})
        elif isinstance(pid, int) and not _fs.pid_alive(pid, default_invalid=False):
            if art_ok:
                drifts.append({"code": "JOB_COMPLETED_READY", "severity": "INFO", "detail": f"{job.get('id')} finished with {art}"})
            else:
                drifts.append({"code": "JOB_INTERRUPTED", "severity": "BLOCKING", "detail": f"{job.get('id')} pid={pid} dead without artifact"})
    snap_pr = snap.get("remote_pr") or {}
    if with_pr or snap_pr.get("probed"):
        live_pr = _probe_remote_pr(root, enabled=True, timeout=0.6)
        if not live_pr.get("probed"):
            drifts.append({"code": "PR_PROBE_UNAVAILABLE", "severity": "WARN", "detail": f"PR#{snap_pr.get('number') or '?'} gh probe failed"})
        elif snap_pr.get("probed") and live_pr.get("probed") and (live_pr.get("state") != snap_pr.get("state") or live_pr.get("head_sha") != snap_pr.get("head_sha")):
            drifts.append({"code": "PR_STATE_DRIFT", "severity": "BLOCKING", "detail": f"PR#{snap_pr.get('number')} {snap_pr.get('state')} -> {live_pr.get('state')}"})
    live_st = _fs.read_json_safe(root / ".rds" / "state.json") or {}
    live_rev = int(live_st.get("state_rev") if live_st.get("state_rev") is not None else (live_st.get("revision") or 0))
    snap_rev = int(ho.get("state_rev") or 0)
    if live_rev != snap_rev:
        drifts.append({"code": "STATE_REV_ADVANCED" if live_rev > snap_rev else "STATE_REV_REGRESSED", "severity": "BLOCKING", "detail": f"rev {snap_rev} -> {live_rev}"})
    created_ts = _fs.parse_iso_ts(ho.get("created_at"))
    if created_ts is not None and (_dt.datetime.now(_dt.timezone.utc).timestamp() - created_ts) > 86400:
        drifts.append({"code": "HANDOFF_STALE_24H", "severity": "WARN", "detail": "handoff older than 24h"})
    anchors = ((ho.get("memory_anchors") or {}).get("anchor_uuids") or [])
    if anchors and obelisk_check_fn is not None:
        if missing_a := obelisk_check_fn(anchors):
            drifts.append({"code": "ANCHOR_UNINDEXED", "severity": "WARN", "detail": f"unindexed anchor(s): {','.join(missing_a[:3])}"})
    has_block = any(d["severity"] == "BLOCKING" for d in drifts)
    has_warn = any(d["severity"] == "WARN" for d in drifts)
    status, exit_code = ("BLOCKING_DRIFT", 2) if has_block else (("WARN_DRIFT", 1) if has_warn else ("CLEAN", 0))
    codes = ",".join(d["code"] for d in drifts) or "0 drift"
    return {"ok": exit_code == 0, "handoff_id": ho.get("handoff_id"), "status": status, "exit_code": exit_code, "drifts": drifts, "summary": f"{status} ({codes})"}


def _bundle_digest(payload_without_bundle: dict) -> str:
    return hashlib.sha256((json.dumps(payload_without_bundle, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")).hexdigest()[:16]


def freeze_handoff(plan_path: Path, out_path: Path) -> dict[str, Any]:
    plan_p, out_p = Path(plan_path).expanduser().resolve(), Path(out_path).expanduser().resolve()
    raw = json.loads(plan_p.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict):
        return {"ok": False, "errors": [f"handoff plan root must be object: {plan_p}"]}
    checksums, missing = {}, []
    for rel in (raw.get("files") or raw.get("artifacts") or []):
        rp = Path(str(rel))
        cand = rp.resolve() if rp.is_absolute() else (plan_p.parent / rp).resolve()
        if not cand.is_file():
            missing.append(str(rel)); continue
        key = str(rel) if (rp.is_absolute() or out_p.parent == plan_p.parent) else Path(os.path.relpath(cand, out_p.parent)).as_posix()
        checksums[key] = hashlib.sha256(cand.read_bytes()).hexdigest()
    if missing:
        return {"ok": False, "errors": [f"missing handoff file(s): {', '.join(missing)}"], "missing": missing}
    base = {k: v for k, v in raw.items() if k != "_bundle_sha256"}
    base["_frozen_sha256"] = checksums
    digest = _bundle_digest(base)
    _fs.atomic_write_json(out_p, {**base, "_bundle_sha256": digest})
    return {"ok": True, "out": str(out_p), "files_hashed": len(checksums), "bundle_sha256": digest}


def pack_handoff(
    project_root: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Convenience Handoff v2 entry returning top-level `schema == 'rds.handoff.v2'` fields."""
    res = pack_handoff_v2(project_root, **kwargs)
    ho = res.get("handoff") if isinstance(res.get("handoff"), dict) else {}
    return {**ho, **res}


def verify_frozen_handoff(frozen_path: Path) -> dict[str, Any]:
    fp = Path(frozen_path).expanduser().resolve()
    if not fp.is_file():
        return {"ok": False, "errors": [f"frozen handoff not found: {fp}"]}
    data = _fs.read_json_safe(fp)
    if not isinstance(data, dict):
        return {"ok": False, "errors": ["invalid JSON handoff"]}
    errors: list[str] = []
    exp_b = str(data.get("_bundle_sha256") or "").strip()
    if not exp_b or _bundle_digest({k: v for k, v in data.items() if k != "_bundle_sha256"}) != exp_b:
        errors.append("bundle sha256 mismatch or missing")
    for rel, exp in (data.get("_frozen_sha256") or {}).items():
        p = Path(rel) if Path(rel).is_absolute() else (fp.parent / rel)
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest() != exp:
            errors.append(f"sha256 drift or missing: {rel}")
    return {"ok": not errors, "errors": errors}


def verify_handoff(
    frozen_path: Path,
    *,
    root: Path | None = None,
    project_root: Path | None = None,
    with_pr: bool = False,
    obelisk_check_fn: Callable[[list[dict[str, str]]], list[str]] | None = None,
) -> dict[str, Any]:
    """Dispatch Handoff v2 snapshots to `verify_handoff_v2` and legacy frozen plans to `verify_frozen_handoff`."""
    fp = Path(frozen_path).expanduser().resolve()
    data = _fs.read_json_safe(fp) if fp.is_file() else None
    eff_root = project_root if project_root is not None else root
    if (isinstance(data, dict) and data.get("schema") == HANDOFF_SCHEMA) or eff_root is not None:
        return verify_handoff_v2(fp, project_root=eff_root, with_pr=with_pr, obelisk_check_fn=obelisk_check_fn)
    return verify_frozen_handoff(fp)


def _extract_runner_proposal(stdout_text: str) -> dict[str, Any] | None:
    text = (stdout_text or "").strip()
    if not text:
        return None
    for ln in reversed(text.splitlines()):
        ln = ln.strip()
        if not ln.startswith("{"):
            continue
        try:
            ev = json.loads(ln)
        except ValueError:
            continue
        if isinstance(ev, dict) and isinstance(ev.get("leaves"), list):
            return ev
        msg = ev.get("message") if isinstance(ev, dict) else None
        if isinstance(msg, dict) and isinstance(msg.get("content"), list):
            for part in msg["content"]:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    raw = part["text"].strip()
                    if raw.startswith("{"):
                        try:
                            parsed = json.loads(raw)
                            if isinstance(parsed, dict) and isinstance(parsed.get("leaves"), list):
                                return parsed
                        except ValueError:
                            pass
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict) and isinstance(parsed.get("leaves"), list):
            return parsed
    except ValueError:
        pass
    return None


def split_goal_or_proposition(target: Path, *, prop_id: str = "", out_dir: Path, execute_pi: bool = False, model: str = "", runner=None) -> dict[str, Any]:
    target = Path(target)
    if not target.is_file():
        raise FileNotFoundError(f"split target not found: {target}")
    if target.suffix.lower() == ".json":
        data = json.loads(target.read_text(encoding="utf-8-sig"))
        prop = next((p for p in (data.get("propositions") or []) if isinstance(p, dict) and str(p.get("id")) == prop_id), None) if prop_id else None
        if prop_id and prop is None:
            raise ValueError(f"proposition {prop_id!r} not found")
        label = prop_id or "NORTH_STAR"
        stmt = str((prop or {}).get("statement") or _prog.extract_north_star_text(data))
    else:
        label, stmt = (prop_id or "GOAL"), next((ln.strip().lstrip("#>-* ") for ln in target.read_text(encoding="utf-8-sig", errors="replace").splitlines() if len(ln.strip()) >= 8), target.name)
    out_dir.mkdir(parents=True, exist_ok=True)
    mode = "packet"
    proposal: dict[str, Any] | None = None
    if execute_pi:
        prompt = f"Split {label}: {stmt}. Return JSON {{\"parent\": {json.dumps(prop_id or None)}, \"leaves\": [...]}}."
        if runner is not None:
            proc = runner(["pi", "--print", prompt, *([ "--model", model] if model else [])], capture_output=True, text=True, check=False)
            proposal = _extract_runner_proposal(str(getattr(proc, "stdout", "") or ""))
            if proposal is not None:
                mode = "harness"
        else:
            from rds.compute import harness as _harness

            res = _harness.spawn(prompt, model=model or None, cwd=str(out_dir))
            proposal = _extract_runner_proposal(str(res.get("output") or res.get("stdout") or ""))
            if proposal is not None:
                mode = "harness"
    if proposal is None:
        pfx = f"{prop_id}." if prop_id else "P"
        proposal = {"schema": "rds-split-proposal/v1", "source": str(target), "parent": prop_id or None, "target_statement": stmt, "leaves": [{"id": f"{pfx}{i}", "parent": prop_id or None, "status": "open", "angle": ang, "statement": f"{ang} leaf for {label}"} for i, ang in enumerate(("mechanism", "boundary", "rival"), 1)]}
    pf = out_dir / "split_proposal.json"
    _fs.atomic_write_json(pf, proposal)
    return {"ok": True, "mode": mode, "id": label, "out_dir": str(out_dir), "files": [str(pf)], "proposal": proposal}


def decompose_proposition(path: Path, prop_id: str, out_dir: Path, *, execute_pi: bool = False, model: str = "", runner=None) -> dict[str, Any]:
    return split_goal_or_proposition(path, prop_id=prop_id, out_dir=out_dir, execute_pi=execute_pi, model=model, runner=runner)


def check_prior_art(card_path: Path) -> dict[str, Any]:
    if not card_path.is_file():
        return {"ok": False, "errors": [f"file not found: {card_path}"]}
    txt = card_path.read_text(encoding="utf-8-sig", errors="replace")
    hits = _PRIOR_ART_RE.findall(txt)
    ok = len(hits) >= 1 and len(txt.strip()) >= 80
    return {"ok": ok, "hits": len(hits), "errors": [] if ok else [f"no prior-art evidence in {card_path.name}"]}


def main_handoff(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rds handoff", description="Live-Verified Handoff v2 (`pack`, `verify`, `freeze`).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_pk = sub.add_parser("pack")
    p_pk.add_argument("--root", type=Path, default=None)
    p_pk.add_argument("--with-pr", action="store_true")
    p_pk.add_argument("--session-id", default="")
    p_pk.add_argument("--facts-json", type=Path, default=None)
    p_pk.add_argument("--next-step", default="Run `rds handoff verify` and resume the active main track.")
    p_pk.add_argument("--json", action="store_true")
    p_vf = sub.add_parser("verify")
    p_vf.add_argument("handoff", nargs="?", type=Path, default=None)
    p_vf.add_argument("--root", type=Path, default=None)
    p_vf.add_argument("--with-pr", action="store_true")
    p_vf.add_argument("--compact", action="store_true")
    p_vf.add_argument("--json", action="store_true")
    p_fz = sub.add_parser("freeze")
    p_fz.add_argument("plan", type=Path); p_fz.add_argument("--out", type=Path, required=True)
    p_st = sub.add_parser("status")
    p_st.add_argument("--root", type=Path, default=None)
    p_st.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        res = verify_handoff_v2(project_root=a.root)
        print(json.dumps(res, ensure_ascii=False, indent=2) if a.json else f"Handoff {res.get('handoff_id') or 'latest'}: {res['summary']}")
        return int(res["exit_code"])
    if a.cmd == "pack":
        fj = _fs.read_json_safe(a.facts_json) if a.facts_json else {}
        res = pack_handoff_v2(a.root, with_pr=a.with_pr, obelisk_session_id=a.session_id, verified_facts=(fj or {}).get("verified_facts") or [], agent_inferences=(fj or {}).get("agent_inferences") or [], open_conflicts=(fj or {}).get("open_conflicts") or [], unverified_criteria=(fj or {}).get("unverified_criteria") or [], exact_next_step=(fj or {}).get("exact_next_step") or a.next_step)
        print(json.dumps(res, ensure_ascii=False, indent=2) if a.json else (res.get("kickoff_prompt") or "\n".join(res.get("errors") or [])))
        return int(res.get("exit_code", 0 if res.get("ok") else 2))
    if a.cmd == "freeze":
        res = freeze_handoff(a.plan, a.out)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["ok"] else 1
    res = verify_handoff_v2(a.handoff, project_root=a.root, with_pr=a.with_pr)
    print(json.dumps(res, ensure_ascii=False, indent=2) if a.json else f"Handoff {res.get('handoff_id') or 'latest'}: {res['summary']}")
    return int(res["exit_code"])


def run_cli(prog_mod: Any, argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "run":
        return _fsm.main(raw[1:])
    if raw and raw[0] in ("evolve", "handoff-check"):
        return _belief.main(raw)
    if raw and raw[0] == "handoff":
        return main_handoff(raw[1:])
    ap = argparse.ArgumentParser(prog="rds program", description="Research program DAG & operations CLI.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_chk = sub.add_parser("check"); p_chk.add_argument("program", type=Path); p_chk.add_argument("--root", type=Path, default=None)
    p_rol = sub.add_parser("rollup"); p_rol.add_argument("program", type=Path)
    p_spl = sub.add_parser("split"); p_spl.add_argument("target", type=Path); p_spl.add_argument("--id", default=""); p_spl.add_argument("--out-dir", type=Path, required=True)
    p_dec = sub.add_parser("decompose"); p_dec.add_argument("program", type=Path); p_dec.add_argument("--id", required=True); p_dec.add_argument("--out-dir", type=Path, required=True)
    p_frz = sub.add_parser("freeze"); p_frz.add_argument("plan", type=Path); p_frz.add_argument("--out", type=Path, required=True)
    p_ver = sub.add_parser("verify"); p_ver.add_argument("frozen", type=Path)
    p_pa = sub.add_parser("prior-art"); p_pa.add_argument("card", type=Path)
    p_al = sub.add_parser("align"); p_al.add_argument("program", type=Path)
    p_vr = sub.add_parser("verify-run"); p_vr.add_argument("target", type=Path)
    p_sr = sub.add_parser("seal-run"); p_sr.add_argument("run_dir", nargs="?", type=Path, default=None); p_sr.add_argument("--out-dir", dest="out_dir", type=Path, default=None); p_sr.add_argument("--run-id", default=""); p_sr.add_argument("--proposition", required=True); p_sr.add_argument("--pass-line", required=True); p_sr.add_argument("--falsify-line", required=True); p_sr.add_argument("--command", default=""); p_sr.add_argument("--eval-file", action="append", type=Path, default=[]); p_sr.add_argument("--root", "--repo-root", dest="root", type=Path, default=None); p_sr.add_argument("--goal-link", default=""); p_sr.add_argument("--intent", default="ceiling_lift"); p_sr.add_argument("--stage", default=""); p_sr.add_argument("--degraded-from", default=""); p_sr.add_argument("--force", action="store_true")
    p_cal = sub.add_parser("calibrate")
    p_cal.add_argument("--met-pass-line", choices=("true", "false", "unknown"), default="unknown")
    p_cal.add_argument("--hit-falsify-line", action="store_true")
    p_cal.add_argument("--out-of-domain", action="store_true")
    p_cal.add_argument("--ci-crosses-zero", action="store_true")
    p_cal.add_argument("--underpowered", action="store_true")
    p_cal.add_argument("--no-causal-probe", action="store_true")
    p_cal.add_argument("--no-baseline", action="store_true")
    p_cal.add_argument("--run-spec", type=Path, default=None)
    p_cal.add_argument("--degraded-fallback", action="store_true")
    p_cal.add_argument("--degraded-from", default="")
    p_cal.add_argument("--unmatched-stabilizers", action="store_true")
    p_cal.add_argument("--stage", default="")
    args = ap.parse_args(raw)
    if args.cmd == "check":
        res = prog_mod.check_program(args.program, root=args.root)
    elif args.cmd == "rollup":
        res = {"ok": True, **prog_mod.rollup_propositions(prog_mod.load(args.program))}
    elif args.cmd == "split":
        res = split_goal_or_proposition(args.target, prop_id=args.id, out_dir=args.out_dir)
    elif args.cmd == "decompose":
        res = decompose_proposition(args.program, args.id, args.out_dir)
    elif args.cmd == "freeze":
        res = freeze_handoff(args.plan, args.out)
    elif args.cmd == "verify":
        res = verify_handoff(args.frozen)
    elif args.cmd == "align":
        res = prog_mod.align_program(args.program)
    elif args.cmd == "verify-run":
        res = prog_mod.verify_run_spec(args.target)
    elif args.cmd == "seal-run":
        eff_dir = args.out_dir or args.run_dir
        if eff_dir is None:
            ap.error("seal-run requires run_dir or --out-dir")
        res = prog_mod.seal_run_spec(eff_dir, run_id=(args.run_id or eff_dir.name), proposition=args.proposition, pass_line=args.pass_line, falsify_line=args.falsify_line, command=args.command, eval_files=args.eval_file or None, repo_root=args.root, goal_link=args.goal_link, intent=args.intent, stage=args.stage, degraded_from=args.degraded_from, force=args.force)
    elif args.cmd == "calibrate":
        mp = None if args.met_pass_line == "unknown" else (args.met_pass_line == "true")
        try:
            res = prog_mod.calibrate_result(
                met_pass_line=mp, hit_falsify_line=args.hit_falsify_line,
                in_target_domain=not args.out_of_domain, ci_crosses_zero=args.ci_crosses_zero,
                underpowered=args.underpowered, causal_probe_ran=not args.no_causal_probe,
                baseline_compared=not args.no_baseline, run_spec=args.run_spec,
                degraded_fallback=args.degraded_fallback, degraded_from=args.degraded_from,
                unmatched_stabilizers=args.unmatched_stabilizers, stage=args.stage,
            )
        except ValueError as exc:
            res = {"ok": False, "error": str(exc)}
    else:
        res = check_prior_art(args.card)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1
