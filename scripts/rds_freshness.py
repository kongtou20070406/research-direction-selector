"""Zero-token ledger staleness & shared-root sub-line discovery (`rds_freshness`).

Prevents fresh sessions from trusting outdated top-level summaries (`STATUS.md`,
`NOTEBOOK.md`, `program.json`, root KB `.jsonl`, or Vault `hub_state.json`) when
newer primary artifacts (experiment cards, tech docs, result reports, or shared-root
sub-line KBs) already exist on disk.
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".gate_cache", ".worktrees", ".rds",
    "node_modules", "venv", ".venv", "checkpoints", "wandb", "dist", "build",
})
_NOISE_PREFIXES = ("prompt_", "manifest_", "paper_gate_report", "template")
_MAX_SCAN_BYTES = 2 * 1024 * 1024


def _norm_path_key(raw: str | Path) -> str:
    p = Path(str(raw).strip()).expanduser()
    try:
        s = str(p.resolve()) if p.exists() else str(p)
    except OSError:
        s = str(p)
    s = s.replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


def _load_profile(profile: dict[str, Any] | None = None) -> dict[str, Any]:
    if isinstance(profile, dict):
        return profile
    try:
        sdir = str(Path(__file__).resolve().parent)
        if sdir not in sys.path:
            sys.path.insert(0, sdir)
        import rds_profile

        loaded = rds_profile.load_profile()
        return loaded if isinstance(loaded, dict) else {}
    except Exception:
        return {}


def _vault_data_dir(profile: dict[str, Any]) -> tuple[Path | None, Path | None]:
    raw = profile.get("vault")
    if not isinstance(raw, str) or not raw.strip():
        return None, None
    vault = Path(raw.strip()).expanduser()
    if not vault.is_dir():
        return None, None
    for rel in (Path("知识库") / "_数据", Path("knowledge") / "_data"):
        cand = vault / rel
        if cand.is_dir():
            return vault, cand
    return vault, None


def discover_shared_root_projects(
    project_root: Path | None,
    profile: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return active Vault registry entries sharing `project_root` (including sub-lines)."""
    if project_root is None:
        return []
    prof = _load_profile(profile)
    _, data_dir = _vault_data_dir(prof)
    if data_dir is None:
        return []
    reg_file = next((data_dir / fn for fn in ("项目.json", "projects.json") if (data_dir / fn).is_file()), None)
    if reg_file is None:
        return []
    try:
        reg = json.loads(reg_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if not isinstance(reg, dict):
        return []

    target_key = _norm_path_key(project_root)
    matches: list[dict[str, Any]] = []
    for name, cfg in reg.items():
        if not isinstance(cfg, dict):
            continue
        if str(cfg.get("status") or "active").lower() not in ("active", ""):
            continue
        rstr = str(cfg.get("root") or "").strip()
        rkey = _norm_path_key(rstr) if rstr else ""
        srcs = [str(s) for s in (cfg.get("sources") or []) if isinstance(s, str) and s.strip()]
        src_hit = any(
            _norm_path_key(s) == target_key or _norm_path_key(s).startswith(target_key + "/")
            for s in srcs
        )
        if rkey != target_key and not src_hit:
            continue
        kb = data_dir / f"{name}.jsonl"
        matches.append({
            "name": str(name),
            "is_primary": Path(rstr).name.lower() == str(name).lower() if rstr else False,
            "kb_path": kb.resolve() if kb.is_file() else None,
            "sources": srcs,
            "library": str(cfg.get("library") or "").strip(),
        })
    matches.sort(key=lambda m: (0 if m["is_primary"] else 1, m["name"].lower()))
    return matches


def _fmt_ts(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def _fmt_iso(ts: float) -> str:
    return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _is_noise_file(p: Path) -> bool:
    low = p.name.lower()
    if low.startswith(_NOISE_PREFIXES) or low in ("readme.md", "license", "changelog.md", "number_provenance.json"):
        return True
    try:
        return p.stat().st_size > _MAX_SCAN_BYTES
    except OSError:
        return True


def _extract_artifact_headline(p: Path) -> str:
    """Extract a concise 1-line title/verdict from a Markdown card/report or JSON summary (0 LLM tokens)."""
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
                title = s.lstrip("#").strip()
                break
            if not title and len(s) >= 8:
                title = s
        return title[:110]
    if p.suffix.lower() == ".json":
        try:
            obj = json.loads(raw)
        except ValueError:
            return ""
        if isinstance(obj, dict):
            for k in ("headline", "summary"):
                val = obj.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()[:110]
            parts = [f"{k}={obj[k]}" for k in ("verdict", "status", "best_model", "pass", "ok") if k in obj and not isinstance(obj[k], (dict, list))]
            if parts:
                return ", ".join(parts)[:110]
    return ""


def _collect_primary_artifacts(root: Path, shared_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collect primary research outputs (cards, docs, reports, results, KBs) with mtimes."""
    items: list[dict[str, Any]] = []
    seen: set[Path] = set()

    def _add(p: Path, kind: str, bucket: str, display: str | None = None) -> None:
        try:
            rp = p.resolve()
            if rp in seen or not rp.is_file():
                return
            st = rp.stat()
            if st.st_size > _MAX_SCAN_BYTES:
                return
            seen.add(rp)
            items.append({
                "path": display if display else (rp.relative_to(root).as_posix() if (root in rp.parents or rp == root) else rp.name),
                "abs_path": str(rp),
                "kind": kind,
                "bucket": bucket,
                "mtime": float(st.st_mtime),
                "mtime_str": _fmt_ts(st.st_mtime),
            })
        except OSError:
            pass

    # 1. Experiment cards
    cards_dir = root / "cards"
    if cards_dir.is_dir():
        for p in cards_dir.glob("*.md"):
            if not _is_noise_file(p):
                _add(p, "card", "cards")

    # 2. Top-level & experiment docs
    for d in [root / "docs", *(p for p in (root / "experiments").glob("*/docs") if p.is_dir())] if (root / "experiments").is_dir() else [root / "docs"]:
        if d.is_dir():
            for p in d.glob("*.md"):
                if not _is_noise_file(p):
                    _add(p, "doc", f"doc:{d.parent.name}")

    # 3. Research output reports (bounded walk, skipping prompt/manifest noise)
    ro_dir = root / "research_outputs"
    if ro_dir.is_dir():
        for p in ro_dir.rglob("*.md"):
            rel_parts = p.relative_to(ro_dir).parts
            if any(part in _SKIP_DIRS for part in rel_parts[:-1]) or _is_noise_file(p):
                continue
            top_sub = rel_parts[0] if len(rel_parts) > 1 else "root"
            _add(p, "report", f"report:{top_sub}")

    # 4. Key result JSONs (root RESULTS.json, results/, experiments/*/results/, experiments/*/*/results/, scratch/)
    if (root / "RESULTS.json").is_file():
        _add(root / "RESULTS.json", "results", "results:root")
    res_dir = root / "results"
    if res_dir.is_dir():
        for p in res_dir.rglob("*.json"):
            if any(part in _SKIP_DIRS for part in p.relative_to(res_dir).parts[:-1]) or _is_noise_file(p):
                continue
            top_sub = p.relative_to(res_dir).parts[0]
            _add(p, "results", f"results:{top_sub}")
    exp_dir = root / "experiments"
    if exp_dir.is_dir():
        for sub in exp_dir.iterdir():
            if not sub.is_dir() or sub.name in _SKIP_DIRS:
                continue
            cand_dirs = [sub / "results"] + [d / "results" for d in sub.iterdir() if d.is_dir() and d.name not in _SKIP_DIRS]
            for rd in cand_dirs:
                if not rd.is_dir():
                    continue
                for p in rd.glob("*.json"):
                    if not _is_noise_file(p):
                        _add(p, "results", f"exp:{sub.name}")
    scratch_dir = root / "scratch"
    if scratch_dir.is_dir():
        for p in scratch_dir.glob("*.json"):
            if not _is_noise_file(p):
                _add(p, "results", "scratch")

    # 5. Project-local & shared-root sub-line KBs
    for rel in ("knowledge.jsonl", "ledger/knowledge.jsonl", ".rds/knowledge.jsonl"):
        kp = root / rel
        if kp.is_file():
            _add(kp, "kb", f"kb:{kp.stem}")
    for ent in shared_entries:
        kp = ent.get("kb_path")
        if isinstance(kp, Path) and kp.is_file():
            _add(kp, "kb", f"kb:{ent['name']}", display=f"KB/{kp.name}")

    return items


def _select_diverse_newer(items: list[dict[str, Any]], cutoff_ts: float, max_items: int) -> list[dict[str, Any]]:
    """Select newest artifacts past `cutoff_ts`, capped per (kind, bucket) so one burst never hides other tracks."""
    newer = [it for it in items if it["mtime"] > cutoff_ts]
    if not newer:
        return []
    newer.sort(key=lambda it: it["mtime"], reverse=True)
    picked: list[dict[str, Any]] = []
    seen_buckets: set[tuple[str, str]] = set()
    used_paths: set[str] = set()
    # Pass 1: newest artifact from each distinct (kind, bucket)
    for it in newer:
        key = (it["kind"], it["bucket"])
        if key in seen_buckets:
            continue
        seen_buckets.add(key)
        used_paths.add(it["abs_path"])
        picked.append(it)
        if len(picked) >= max_items:
            return picked
    # Pass 2: fill any remaining slots by raw recency
    for it in newer:
        if it["abs_path"] in used_paths:
            continue
        used_paths.add(it["abs_path"])
        picked.append(it)
        if len(picked) >= max_items:
            break
    return picked


def scan_freshness(
    project_root: Path,
    *,
    profile: dict[str, Any] | None = None,
    lag_hours: float = 1.0,
    max_newer: int = 4,
) -> dict[str, Any]:
    """Compare top-level ledgers & Vault hub against primary artifacts and shared-root sub-line KBs."""
    root = Path(project_root).expanduser().resolve()
    prof = _load_profile(profile)
    shared = discover_shared_root_projects(root, profile=prof)
    artifacts = _collect_primary_artifacts(root, shared)
    newest_art = max(artifacts, key=lambda it: it["mtime"]) if artifacts else None
    newest_ts = newest_art["mtime"] if newest_art else 0.0

    ledgers: dict[str, float] = {}
    for fn in ("STATUS.md", "BELIEFS.md", "NOTEBOOK.md", "program.json"):
        p = root / fn
        if p.is_file():
            try:
                ledgers[fn] = float(p.stat().st_mtime)
            except OSError:
                pass

    # Reference ledger: prefer STATUS.md (primary human/AI readout), else newest of BELIEFS/NOTEBOOK/program.json
    ref_name = "STATUS.md" if "STATUS.md" in ledgers else (max(ledgers, key=ledgers.get) if ledgers else "")
    ref_ts = ledgers.get(ref_name, 0.0)
    lag_sec = max(0.0, float(lag_hours)) * 3600.0

    stale_ledgers: list[dict[str, Any]] = []
    if newest_ts > 0.0:
        for fn, lts in ledgers.items():
            diff_h = (newest_ts - lts) / 3600.0
            if (newest_ts - lts) >= lag_sec:
                stale_ledgers.append({"file": fn, "mtime": _fmt_iso(lts), "mtime_short": _fmt_ts(lts), "lag_hours": round(diff_h, 1)})
    stale_ledgers.sort(key=lambda x: x["lag_hours"], reverse=True)

    newer_picked = _select_diverse_newer(artifacts, ref_ts + lag_sec, max_newer) if (ref_ts > 0.0 and newest_ts > ref_ts + lag_sec) else []

    # Check shared-root sub-line KB ahead of root KB
    kb_lag: list[str] = []
    primary_kb = next((e["kb_path"] for e in shared if e["is_primary"] and e.get("kb_path")), None)
    if primary_kb is not None:
        pkb_ts = primary_kb.stat().st_mtime
        for ent in shared:
            skp = ent.get("kb_path")
            if not ent["is_primary"] and isinstance(skp, Path) and skp.is_file():
                if skp.stat().st_mtime - pkb_ts >= lag_sec:
                    kb_lag.append(f"{skp.name}({_fmt_ts(skp.stat().st_mtime)}) > {primary_kb.name}({_fmt_ts(pkb_ts)})")

    # Check Vault hub_state.json freshness
    vault, _ = _vault_data_dir(prof)
    hub_stale = False
    hub_mtime_str = ""
    if vault is not None:
        hs = vault / ".rds" / "hub_state.json"
        if hs.is_file():
            hts = float(hs.stat().st_mtime)
            hub_mtime_str = _fmt_iso(hts)
            if newest_ts > 0.0 and (newest_ts - hts) >= lag_sec:
                hub_stale = True

    is_stale = bool(newer_picked) or bool(kb_lag)
    max_lag_h = max((x["lag_hours"] for x in stale_ledgers), default=0.0)
    ref_lag_h = round((newest_ts - ref_ts) / 3600.0, 1) if (ref_ts > 0.0 and newest_ts > ref_ts) else 0.0

    summary_line = ""
    if is_stale:
        head = f"{ref_name}({_fmt_ts(ref_ts)}) 落后 {ref_lag_h:.1f}h" if ref_name else "顶层台账滞后"
        top_refs = ", ".join(f"{Path(it['path']).name}({it['mtime_str']})" for it in newer_picked[:4])
        if not top_refs and kb_lag:
            top_refs = "; ".join(kb_lag[:2])
        summary_line = f"{head}；先核更新一手产物: {top_refs}"

    return {
        "stale": is_stale,
        "ref_ledger": ref_name,
        "ref_lag_hours": ref_lag_h,
        "max_lag_hours": max_lag_h,
        "stale_ledgers": stale_ledgers,
        "newer_artifacts": [
            {
                "path": it["path"],
                "kind": it["kind"],
                "mtime": it["mtime_str"],
                "mtime_iso": _fmt_iso(it["mtime"]),
                "headline": _extract_artifact_headline(Path(it["abs_path"])),
            }
            for it in newer_picked
        ],
        "shared_sublines": [e["name"] for e in shared if not e["is_primary"]],
        "kb_lag": kb_lag,
        "hub_stale": hub_stale,
        "hub_mtime": hub_mtime_str,
        "summary_line": summary_line,
    }
