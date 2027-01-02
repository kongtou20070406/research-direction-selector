"""Read-only stack health & ledger freshness (`rds doctor`)."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import importlib
import importlib.util
import io
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.routes_check as _routes_check
import rds.kernel.sync as _sync

REPO_ROOT = Path(__file__).resolve().parents[2]
_FRESH_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".gate_cache", ".worktrees", ".rds",
    "node_modules", "venv", ".venv", "checkpoints", "wandb", "dist", "build",
})
_FRESH_NOISE_PREFIXES = ("prompt_", "manifest_", "paper_gate_report", "template")
_MAX_SCAN_BYTES = 2 * 1024 * 1024
_HARD_GATE_TOKEN_RE = re.compile(r"\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest)\b", re.I)
GOAL_GATE_LINE_RE = re.compile(r"(?:\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest|hard\s*gate)\b|硬门槛|硬性关口|门禁)", re.I)
_NEGATED_GATE_RE = re.compile(
    r"(?:不作为|并非|不是|非阻断|无|免|跳过|严禁作为|not\s+a|no\s+workflow|never\s+a|exempt\s+from)"
    r".{0,24}(?:硬门槛|硬性关口|门禁|hard\s*gate|workflow\s*gate|gate)",
    re.I,
)


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def find_goal_gate_lines(text: str) -> list[dict]:
    """Return GOAL.md lines mixing workflow gates, ignoring explicit negated disclaimers."""
    return [
        {"line": i, "text": r.strip()[:120]}
        for i, r in enumerate(text.splitlines(), 1)
        if GOAL_GATE_LINE_RE.search(r) and not (_NEGATED_GATE_RE.search(r) and not _HARD_GATE_TOKEN_RE.search(r))
    ]


def read_jsonl_tail(path: Path, *, max_bytes: int = 2 * 1024 * 1024, max_lines: int = 2000) -> tuple[list[dict], bool]:
    """Bounded tail reader for JSONL ledgers (<=max_bytes and <=max_lines); returns `(rows, truncated)`."""
    try:
        st = os.lstat(path)
        if path.is_symlink() or _fs.stat_is_reparse_or_link(st, str(path)) or not path.is_file():
            return [], False
        truncated = st.st_size > max_bytes
        with path.open("rb") as fh:
            if truncated:
                fh.seek(st.st_size - max_bytes)
            raw = fh.read(max_bytes).decode("utf-8-sig" if not truncated else "utf-8", errors="replace")
    except OSError:
        return [], False
    if truncated:
        raw = raw.split("\n", 1)[1] if "\n" in raw else ""
    lines = raw.splitlines()
    if len(lines) > max_lines:
        lines, truncated = lines[-max_lines:], True
    rows: list[dict] = []
    for ln in lines:
        if ln.strip():
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(ln), dict):
                    rows.append(obj)
    return rows, truncated


def _fmt_ts(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def _fmt_iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _is_fresh_noise(p: Path) -> bool:
    low = p.name.lower()
    if low.startswith(_FRESH_NOISE_PREFIXES) or low in ("readme.md", "license", "changelog.md", "number_provenance.json"):
        return True
    try:
        return p.stat().st_size > _MAX_SCAN_BYTES
    except OSError:
        return True


def _extract_artifact_headline(p: Path) -> str:
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="replace")[:4096]
    except OSError:
        return ""
    if p.suffix.lower() == ".md":
        title = ""
        for ln in raw.splitlines()[:20]:
            s = ln.strip()
            if not s or s.startswith(("<!--", "---")):
                continue
            if s.startswith("#"):
                return s.lstrip("#").strip()[:110]
            if not title and len(s) >= 8:
                title = s
        return title[:110]
    if p.suffix.lower() == ".json":
        with contextlib.suppress(ValueError):
            obj = json.loads(raw)
            if isinstance(obj, dict):
                for k in ("headline", "summary"):
                    val = obj.get(k)
                    if isinstance(val, str) and val.strip():
                        return val.strip()[:110]
                parts = [f"{k}={obj[k]}" for k in ("verdict", "status", "best_model", "pass", "ok") if k in obj and not isinstance(obj[k], (dict, list))]
                if parts:
                    return ", ".join(parts)[:110]
    return ""


def _collect_primary_artifacts(root: Path) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[Path] = set()

    def _add(p: Path, kind: str, bucket: str) -> None:
        with contextlib.suppress(OSError):
            rp = p.resolve()
            if rp in seen or not rp.is_file() or (st := rp.stat()).st_size > _MAX_SCAN_BYTES:
                return
            seen.add(rp)
            items.append({
                "path": rp.relative_to(root).as_posix() if (root in rp.parents or rp == root) else rp.name,
                "abs_path": str(rp), "kind": kind, "bucket": bucket,
                "mtime": float(st.st_mtime), "mtime_str": _fmt_ts(st.st_mtime),
            })

    if (cards_dir := root / "cards").is_dir():
        for p in cards_dir.glob("*.md"):
            if not _is_fresh_noise(p):
                _add(p, "card", "cards")
    doc_dirs = [root / "docs", *(p for p in (root / "experiments").glob("*/docs") if p.is_dir())] if (root / "experiments").is_dir() else [root / "docs"]
    for d in doc_dirs:
        if d.is_dir():
            for p in d.glob("*.md"):
                if not _is_fresh_noise(p):
                    _add(p, "doc", f"doc:{d.parent.name}")
    if (ro_dir := root / "research_outputs").is_dir():
        for p in ro_dir.rglob("*.md"):
            rel_parts = p.relative_to(ro_dir).parts
            if not any(part in _FRESH_SKIP_DIRS for part in rel_parts[:-1]) and not _is_fresh_noise(p):
                _add(p, "report", f"report:{rel_parts[0] if len(rel_parts) > 1 else 'root'}")
    if (root / "RESULTS.json").is_file():
        _add(root / "RESULTS.json", "results", "results:root")
    if (res_dir := root / "results").is_dir():
        for p in res_dir.rglob("*.json"):
            if not any(part in _FRESH_SKIP_DIRS for part in p.relative_to(res_dir).parts[:-1]) and not _is_fresh_noise(p):
                _add(p, "results", f"results:{p.relative_to(res_dir).parts[0]}")
    if (exp_dir := root / "experiments").is_dir():
        for sub in exp_dir.iterdir():
            if not sub.is_dir() or sub.name in _FRESH_SKIP_DIRS:
                continue
            for rd in [sub / "results", *(d / "results" for d in sub.iterdir() if d.is_dir() and d.name not in _FRESH_SKIP_DIRS)]:
                if rd.is_dir():
                    for p in rd.glob("*.json"):
                        if not _is_fresh_noise(p):
                            _add(p, "results", f"exp:{sub.name}")
    if (scratch_dir := root / "scratch").is_dir():
        for p in scratch_dir.glob("*.json"):
            if not _is_fresh_noise(p):
                _add(p, "results", "scratch")
    for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl"):
        if (kp := root / rel).is_file():
            _add(kp, "kb", f"kb:{kp.stem}")
    return items


def _select_diverse_newer(items: list[dict[str, Any]], cutoff_ts: float, max_items: int) -> list[dict[str, Any]]:
    newer = sorted((it for it in items if it["mtime"] > cutoff_ts), key=lambda it: it["mtime"], reverse=True)
    picked: list[dict[str, Any]] = []
    seen_buckets: set[tuple[str, str]] = set()
    used_paths: set[str] = set()
    for it in newer:
        key = (it["kind"], it["bucket"])
        if key not in seen_buckets:
            seen_buckets.add(key)
            used_paths.add(it["abs_path"])
            picked.append(it)
            if len(picked) >= max_items:
                return picked
    for it in newer:
        if it["abs_path"] not in used_paths:
            used_paths.add(it["abs_path"])
            picked.append(it)
            if len(picked) >= max_items:
                break
    return picked


def _norm_key(raw: str | Path) -> str:
    p = Path(str(raw).strip()).expanduser()
    try:
        s = str(p.resolve()) if p.exists() else str(p)
    except OSError:
        s = str(p)
    s = s.replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


def _shared_subline_kbs(root: Path, prof: dict[str, Any]) -> list[tuple[str, bool, Path]]:
    raw_v = prof.get("vault")
    if not isinstance(raw_v, str) or not raw_v.strip():
        return []
    vault = Path(raw_v.strip()).expanduser()
    data_dir = next((vault / rel for rel in (Path("知识库") / "_数据", Path("knowledge") / "_data") if (vault / rel).is_dir()), None)
    if data_dir is None:
        return []
    reg_file = next((data_dir / fn for fn in ("项目.json", "projects.json") if (data_dir / fn).is_file()), None)
    reg = _fs.read_json_safe(reg_file) if reg_file else None
    if not isinstance(reg, dict):
        return []
    tkey, out = _norm_key(root), []
    for name, cfg in reg.items():
        if not isinstance(cfg, dict) or str(cfg.get("status") or "active").lower() not in ("active", ""):
            continue
        rstr = str(cfg.get("root") or "").strip()
        srcs = [str(s) for s in (cfg.get("sources") or []) if isinstance(s, str) and s.strip()]
        if (_norm_key(rstr) if rstr else "") != tkey and not any(_norm_key(s) == tkey or _norm_key(s).startswith(tkey + "/") for s in srcs):
            continue
        if (kb := data_dir / f"{name}.jsonl").is_file():
            out.append((str(name), bool(rstr and Path(rstr).name.lower() == str(name).lower()), kb.resolve()))
    return out


def scan_freshness(
    project_root: Path, *, profile: dict[str, Any] | None = None, lag_hours: float = 1.0, max_newer: int = 4,
) -> dict[str, Any]:
    """Compare top-level ledgers against primary artifacts and shared-root sub-line KBs."""
    root = Path(project_root).expanduser().resolve()
    prof = profile if isinstance(profile, dict) else (_profile.load_profile() or {})
    artifacts = _collect_primary_artifacts(root)
    newest_ts = max((it["mtime"] for it in artifacts), default=0.0)
    ledgers: dict[str, float] = {}
    for fn in ("STATUS.md", "BELIEFS.md", "NOTEBOOK.md", "program.json"):
        if (p := root / fn).is_file():
            with contextlib.suppress(OSError):
                ledgers[fn] = float(p.stat().st_mtime)
    ref_name = "STATUS.md" if "STATUS.md" in ledgers else (max(ledgers, key=ledgers.get) if ledgers else "")
    ref_ts = ledgers.get(ref_name, 0.0)
    lag_sec = max(0.0, float(lag_hours)) * 3600.0
    stale_ledgers = sorted(
        (
            {"file": fn, "mtime": _fmt_iso(lts), "mtime_short": _fmt_ts(lts), "lag_hours": round((newest_ts - lts) / 3600.0, 1)}
            for fn, lts in ledgers.items() if newest_ts > 0.0 and (newest_ts - lts) >= lag_sec
        ),
        key=lambda x: x["lag_hours"], reverse=True,
    )
    newer_picked = _select_diverse_newer(artifacts, ref_ts + lag_sec, max_newer) if (ref_ts > 0.0 and newest_ts > ref_ts + lag_sec) else []
    shared_kbs = _shared_subline_kbs(root, prof)
    kb_lag, active_kb_lag = [], []
    primary_kb = next((kp for _, is_p, kp in shared_kbs if is_p), None)
    if primary_kb is not None:
        pkb_ts = primary_kb.stat().st_mtime
        for _, is_p, skp in shared_kbs:
            if not is_p:
                skp_ts = skp.stat().st_mtime
                if skp_ts - pkb_ts >= lag_sec:
                    msg = f"{skp.name}({_fmt_ts(skp_ts)}) > {primary_kb.name}({_fmt_ts(pkb_ts)})"
                    kb_lag.append(msg)
                    if ref_ts <= 0.0 or skp_ts > ref_ts + lag_sec:
                        active_kb_lag.append(msg)
    is_stale = bool(newer_picked) or bool(active_kb_lag)
    ref_lag_h = round((newest_ts - ref_ts) / 3600.0, 1) if (ref_ts > 0.0 and newest_ts > ref_ts) else 0.0
    summary_line = ""
    if is_stale:
        top_refs = ", ".join(f"{Path(it['path']).name}({it['mtime_str']})" for it in newer_picked[:4])
        if top_refs:
            head = f"{ref_name}({_fmt_ts(ref_ts)}) 落后 {ref_lag_h:.1f}h" if ref_name else "顶层台账滞后"
            summary_line = f"{head}；先核更新一手产物: {top_refs}"
        elif active_kb_lag:
            summary_line = f"子线知识库未并回主线: {'; '.join(active_kb_lag[:2])}"
    return {
        "stale": is_stale, "ref_ledger": ref_name, "ref_lag_hours": ref_lag_h,
        "max_lag_hours": max((x["lag_hours"] for x in stale_ledgers), default=0.0),
        "stale_ledgers": stale_ledgers,
        "newer_artifacts": [
            {"path": it["path"], "kind": it["kind"], "mtime": it["mtime_str"], "mtime_iso": _fmt_iso(it["mtime"]), "headline": _extract_artifact_headline(Path(it["abs_path"]))}
            for it in newer_picked
        ],
        "shared_sublines": [nm for nm, is_p, _ in shared_kbs if not is_p],
        "kb_lag": kb_lag, "hub_stale": False, "hub_mtime": "", "summary_line": summary_line,
    }


def _check_skills() -> tuple[str, str]:
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = int(_sync.status() or 0)
        return ("OK", "installed links and copies match") if rc == 0 else ("WARN", "skill mirrors out of sync; run `rds sync`")
    except SystemExit as exc:
        return ("OK", "installed links and copies match") if int(exc.code or 0) == 0 else ("WARN", "skill mirrors out of sync")
    except Exception as exc:
        return ("WARN", f"sync check error: {exc}")


def _check_routes() -> tuple[str, str]:
    try:
        errs = _routes_check.run_checks()
        return ("OK", "repo link and path checks passed") if not errs else ("FAIL", f"{len(errs)} route/contract error(s): {errs[0][:90]}")
    except Exception as exc:
        return ("FAIL", str(exc))


def _check_env(*, detailed: bool = False) -> tuple[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    tools = ("rds", "proofline", "obelisk", "pi", "xelatex", "gh") if detailed else ("rds", "proofline", "obelisk", "pi")
    statuses = []
    for c in tools:
        if c == "rds":
            statuses.append("rds=OK" if shutil.which("rds") else "rds=missing(run `rds ops install-cli`)")
        elif c == "proofline":
            statuses.append(f"proofline={'OK' if (shutil.which('proofline') or importlib.util.find_spec('proofline')) else 'missing'}")
        else:
            statuses.append(f"{c}={'OK' if shutil.which(c) else 'missing'}")
    return ("OK", f"python {py_ver}, backend={_profile.detect_provider_backend()}, tools: {', '.join(statuses)}")


def _check_resources() -> tuple[str, str]:
    hw = _try_import("rds.compute.hardware")
    if hw is not None and hasattr(hw, "resolve_active_guard"):
        info = hw.resolve_active_guard(_profile.load_profile(), include_storage=False)
        return ("OK", hw.format_guard_summary(info["resources"], info["guard"]))
    return ("OK", f"cpu_count={os.cpu_count() or 1}")


def _check_storage() -> tuple[str, str]:
    st = _fs.resolve_storage_guard(_profile.load_profile())
    summary, alerts = _fs.format_storage_summary(st), st.get("alerts") or []
    return ("WARN", f"{summary}; ALERTS: {'; '.join(alerts)}") if alerts else ("OK", summary)


def _check_frontier() -> tuple[str, str]:
    fr_mod = _try_import("rds.memory.frontier")
    if fr_mod is None or not hasattr(fr_mod, "frontier_freshness"):
        return ("OK", "frontier module optional")
    fr = fr_mod.frontier_freshness()
    if fr["total"] == 0:
        return ("OK", "no frontier.jsonl yet")
    if fr["stale"]:
        return ("WARN", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago > {fr['stale_days']}d)")
    return ("OK", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago)")


def _check_tasks(*, skip: bool = False) -> tuple[str, str]:
    if skip:
        return ("OK", "skipped (--no-tasks)")
    hub_dir = _profile.resolve_colab_hub_dir()
    return ("OK", f"colab hub dir={hub_dir.name}, daemon_pid={'present' if (hub_dir / 'daemon.pid').is_file() else 'none'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack (0 LLM tokens, read-only).")
    ap.add_argument("--env", action="store_true", help="Include expanded toolchain status")
    ap.add_argument("--no-tasks", action="store_true", help="Skip background scheduler/daemon inspection")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rows = [
        ("skills", *_check_skills()), ("routes", *_check_routes()),
        ("env", *_check_env(detailed=bool(args.env))), ("resources", *_check_resources()),
        ("storage", *_check_storage()), ("frontier", *_check_frontier()),
        ("tasks", *_check_tasks(skip=bool(args.no_tasks))),
    ]
    if args.json:
        print(json.dumps([{"check": k, "status": s, "details": d} for k, s, d in rows], ensure_ascii=False, indent=2))
    else:
        print(f"{'CHECK':10s} {'STATUS':6s} DETAILS")
        for k, s, d in rows:
            print(f"{k:10s} {s:6s} {d}")
    return 1 if any(s == "FAIL" for _, s, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
