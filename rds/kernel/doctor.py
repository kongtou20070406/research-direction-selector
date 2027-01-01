"""Read-only stack health, context hygiene, project retro, and ledger freshness (`rds doctor`)."""

from __future__ import annotations

import argparse
import collections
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
import tokenize
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.routes_check as _routes_check
import rds.kernel.sync as _sync
import rds.kernel.workspace as _ws

REPO_ROOT = Path(__file__).resolve().parents[2]

_PATCH_DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")
_HYGIENE_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".hypothesis", "node_modules", "_deps", "vendor",
    "third_party", "runs", "archive", "scratch", "tests", ".venv", "venv", "dist", "build", ".gate_cache",
})
_FRESH_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".gate_cache", ".worktrees", ".rds",
    "node_modules", "venv", ".venv", "checkpoints", "wandb", "dist", "build",
})
_FRESH_NOISE_PREFIXES = ("prompt_", "manifest_", "paper_gate_report", "template")
_MAX_SCAN_BYTES = 2 * 1024 * 1024
_HYGIENE_RULE_CAPS = {"agents.md": 60, "claude.md": 80, "skill.md": 60}
_HYGIENE_ORPHAN_EXEMPT = frozenset({
    "__init__.py", "rds_cli.py", "doctor.py", "bootstrap.py", "check_routes.py", "sync_skills.py", "setup.py",
    "rds_swarm_mcp.py",
})
_HYGIENE_JS_EXTS = frozenset({".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs"})
_HYGIENE_SH_EXTS = frozenset({".sh", ".bash"})
_HYGIENE_REF_EXTS = frozenset({".py", ".md", ".json", ".toml", ".yml", ".yaml", ".sh", ".bash", ".ps1"})
_HYGIENE_SCAN_EXTS = _HYGIENE_JS_EXTS | _HYGIENE_SH_EXTS | _HYGIENE_REF_EXTS
_HYGIENE_MAX_BYTES = 2_000_000
_EXCUSE_RE = re.compile(
    r"(?<![A-Za-z0-9_])(?:workaround|hack|compat(?:ibility)?|temporary|temp(?![A-Za-z0-9_])|todo|fixme|xxx|"
    r"keep\s+for|for\s+now|quick\s+fix|band-?aid|kludge|do\s+not\s+remove|legacy\s+(?:compat|shim|hack|workaround))(?![A-Za-z0-9_])",
    re.IGNORECASE,
)
_ANCHOR_RE = re.compile(
    r"https?://|(?<![A-Za-z0-9_])arxiv:|(?<![A-Za-z0-9_])(?:ADR|GH)-\d+(?![0-9A-Za-z_])|"
    r"(?<![A-Za-z0-9_])(?:PR|issue)\s*#?\d+(?![0-9A-Za-z_])|(?<![A-Za-z0-9_])obelisk:|"
    r"(?<![A-Za-z0-9_])Eq\.?\s*\(|(?<![A-Za-z0-9_])(?:RFC|PEP)\s*\d+(?![0-9A-Za-z_])",
    re.IGNORECASE,
)
_PRAGMA_RE = re.compile(r"^\s*(?:(?:noqa|pragma|pylint|fmt|ruff):|type:\s*ignore)", re.IGNORECASE)
_JS_TOK_RE = re.compile(r'"(?:\\[\s\S]|[^"\\\n])*"|\'(?:\\[\s\S]|[^\'\\\n])*\'|`(?:\\[\s\S]|[^`\\])*`|(?P<block>/\*[\s\S]*?(?:\*/|$))|(?P<line>//[^\n]*)')
_SH_TOK_RE = re.compile(r"\$'(?:\\[\s\S]|[^'\\])*'|'[^']*'|\"(?:\\[\s\S]|[^\"\\])*\"|\\[\s\S]|(?<![^ \t\r\n;|&()])(?P<line>#[^\n]*)")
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


def _is_reparse(p: str, st: os.stat_result) -> bool:
    return _fs.stat_is_reparse_or_link(st, p)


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
        if path.is_symlink() or _is_reparse(str(path), st) or not path.is_file():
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


def _norm_path_key(raw: str | Path) -> str:
    p = Path(str(raw).strip()).expanduser()
    try:
        s = str(p.resolve()) if p.exists() else str(p)
    except OSError:
        s = str(p)
    s = s.replace("\\", "/").rstrip("/")
    return s.lower() if os.name == "nt" else s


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
    prof = profile if isinstance(profile, dict) else (_profile.load_profile() or {})
    _, data_dir = _vault_data_dir(prof)
    if data_dir is None:
        return []
    reg_file = next((data_dir / fn for fn in ("项目.json", "projects.json") if (data_dir / fn).is_file()), None)
    if reg_file is None:
        return []
    reg = _fs.read_json_safe(reg_file)
    if not isinstance(reg, dict):
        return []
    target_key = _norm_path_key(project_root)
    matches: list[dict[str, Any]] = []
    for name, cfg in reg.items():
        if not isinstance(cfg, dict) or str(cfg.get("status") or "active").lower() not in ("active", ""):
            continue
        rstr = str(cfg.get("root") or "").strip()
        rkey = _norm_path_key(rstr) if rstr else ""
        srcs = [str(s) for s in (cfg.get("sources") or []) if isinstance(s, str) and s.strip()]
        src_hit = any(_norm_path_key(s) == target_key or _norm_path_key(s).startswith(target_key + "/") for s in srcs)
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
                title = s.lstrip("#").strip()
                break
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


def _collect_primary_artifacts(root: Path, shared_entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[Path] = set()

    def _add(p: Path, kind: str, bucket: str, display: str | None = None) -> None:
        with contextlib.suppress(OSError):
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
    for ent in shared_entries:
        if isinstance(kp := ent.get("kb_path"), Path) and kp.is_file():
            _add(kp, "kb", f"kb:{ent['name']}", display=f"KB/{kp.name}")
    return items


def _select_diverse_newer(items: list[dict[str, Any]], cutoff_ts: float, max_items: int) -> list[dict[str, Any]]:
    newer = sorted((it for it in items if it["mtime"] > cutoff_ts), key=lambda it: it["mtime"], reverse=True)
    if not newer:
        return []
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


def scan_freshness(
    project_root: Path,
    *,
    profile: dict[str, Any] | None = None,
    lag_hours: float = 1.0,
    max_newer: int = 4,
) -> dict[str, Any]:
    """Compare top-level ledgers & Vault hub against primary artifacts and shared-root sub-line KBs."""
    root = Path(project_root).expanduser().resolve()
    prof = profile if isinstance(profile, dict) else (_profile.load_profile() or {})
    shared = discover_shared_root_projects(root, profile=prof)
    artifacts = _collect_primary_artifacts(root, shared)
    newest_art = max(artifacts, key=lambda it: it["mtime"]) if artifacts else None
    newest_ts = newest_art["mtime"] if newest_art else 0.0

    ledgers: dict[str, float] = {}
    for fn in ("STATUS.md", "BELIEFS.md", "NOTEBOOK.md", "program.json"):
        p = root / fn
        if p.is_file():
            with contextlib.suppress(OSError):
                ledgers[fn] = float(p.stat().st_mtime)
    ref_name = "STATUS.md" if "STATUS.md" in ledgers else (max(ledgers, key=ledgers.get) if ledgers else "")
    ref_ts = ledgers.get(ref_name, 0.0)
    lag_sec = max(0.0, float(lag_hours)) * 3600.0

    stale_ledgers: list[dict[str, Any]] = []
    if newest_ts > 0.0:
        for fn, lts in ledgers.items():
            if (newest_ts - lts) >= lag_sec:
                stale_ledgers.append({"file": fn, "mtime": _fmt_iso(lts), "mtime_short": _fmt_ts(lts), "lag_hours": round((newest_ts - lts) / 3600.0, 1)})
    stale_ledgers.sort(key=lambda x: x["lag_hours"], reverse=True)

    newer_picked = _select_diverse_newer(artifacts, ref_ts + lag_sec, max_newer) if (ref_ts > 0.0 and newest_ts > ref_ts + lag_sec) else []
    kb_lag, active_kb_lag = [], []
    primary_kb = next((e["kb_path"] for e in shared if e["is_primary"] and e.get("kb_path")), None)
    if primary_kb is not None:
        pkb_ts = primary_kb.stat().st_mtime
        for ent in shared:
            skp = ent.get("kb_path")
            if not ent["is_primary"] and isinstance(skp, Path) and skp.is_file():
                skp_ts = skp.stat().st_mtime
                if skp_ts - pkb_ts >= lag_sec:
                    msg = f"{skp.name}({_fmt_ts(skp_ts)}) > {primary_kb.name}({_fmt_ts(pkb_ts)})"
                    kb_lag.append(msg)
                    if ref_ts <= 0.0 or skp_ts > ref_ts + lag_sec:
                        active_kb_lag.append(msg)
    vault, _ = _vault_data_dir(prof)
    hub_stale, hub_mtime_str = False, ""
    if vault is not None and (hs := vault / ".rds" / "hub_state.json").is_file():
        hts = float(hs.stat().st_mtime)
        hub_mtime_str = _fmt_iso(hts)
        if newest_ts > 0.0 and (newest_ts - hts) >= lag_sec:
            hub_stale = True

    is_stale = bool(newer_picked) or bool(active_kb_lag)
    max_lag_h = max((x["lag_hours"] for x in stale_ledgers), default=0.0)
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
        "stale": is_stale,
        "ref_ledger": ref_name,
        "ref_lag_hours": ref_lag_h,
        "max_lag_hours": max_lag_h,
        "stale_ledgers": stale_ledgers,
        "newer_artifacts": [
            {
                "path": it["path"], "kind": it["kind"], "mtime": it["mtime_str"],
                "mtime_iso": _fmt_iso(it["mtime"]), "headline": _extract_artifact_headline(Path(it["abs_path"])),
            }
            for it in newer_picked
        ],
        "shared_sublines": [e["name"] for e in shared if not e["is_primary"]],
        "kb_lag": kb_lag,
        "hub_stale": hub_stale,
        "hub_mtime": hub_mtime_str,
        "summary_line": summary_line,
    }


def _is_excuse_body(body: str) -> bool:
    return bool(body and _EXCUSE_RE.search(body) and not _PRAGMA_RE.match(body) and not _ANCHOR_RE.search(body))


def _scan_comment_excuses(text: str, ext: str) -> list[tuple[int, str]]:
    hits: list[tuple[int, str]] = []
    if ext == ".py":
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT and _is_excuse_body(tok.string.lstrip("#").strip()):
                    hits.append((tok.start[0], tok.string.strip()[:120]))
        except (tokenize.TokenError, IndentationError):
            pass
        return hits
    pat = _JS_TOK_RE if ext in _HYGIENE_JS_EXTS else (_SH_TOK_RE if ext in _HYGIENE_SH_EXTS else None)
    if pat is None:
        return hits
    line, pos = 1, 0
    for m in pat.finditer(text):
        gd = m.groupdict()
        raw = gd.get("line") or gd.get("block")
        if raw is None:
            continue
        line, pos = line + text.count("\n", pos, m.start()), m.start()
        if gd.get("block"):
            for off, bl in enumerate(raw.splitlines()):
                if _is_excuse_body(bl.strip().removeprefix("/*").removesuffix("*/").lstrip("*").strip()):
                    hits.append((line + off, bl.strip()[:120]))
        elif _is_excuse_body(raw[2:].strip() if raw.startswith("//") else raw.lstrip("#").strip()):
            hits.append((line, raw.strip()[:120]))
    return hits


def _hygiene_result(
    *, ok: bool, complete: bool = False, files_scanned: int = 0, truncated: bool = False,
    skipped: list[dict] = (), excuses: list[dict] = (), bloated: list[dict] = (),
    orphans: list[str] = (), orphans_complete: bool = False, error: str | None = None,
) -> dict:
    return {
        "ok": ok, "complete": complete, "files_scanned": files_scanned, "truncated": truncated,
        "total_skipped_files": len(skipped), "skipped_files": list(skipped)[:25],
        "total_excuse_comments": len(excuses), "excuse_comments": list(excuses)[:25],
        "bloated_rules": list(bloated), "orphan_scripts": list(orphans),
        "orphan_scripts_complete": orphans_complete, "error": error,
    }


def scan_context_hygiene(project_dir: Path, *, max_files: int = 400) -> dict:
    """Zero-token static hygiene audit: unanchored excuse comments, oversized rule docs, zero-caller scripts."""
    root = Path(project_dir).expanduser().resolve()
    if not root.is_dir():
        return _hygiene_result(ok=False, error=f"project directory not found: {root}")
    limit, seen_dirs = max(0, int(max_files)), set()
    with contextlib.suppress(OSError):
        rst = os.lstat(root)
        if rst.st_dev and rst.st_ino:
            seen_dirs.add((rst.st_dev, rst.st_ino))
    scripts_dir, remaining = root / "scripts", {}
    with contextlib.suppress(OSError):
        if scripts_dir.is_dir() and not scripts_dir.is_symlink() and not _is_reparse(str(scripts_dir), os.lstat(scripts_dir)):
            for f in sorted(scripts_dir.glob("*.py")):
                with contextlib.suppress(OSError):
                    if f.is_file() and not f.is_symlink() and not _is_reparse(str(f), os.lstat(f)) and f.name.casefold() not in _HYGIENE_ORPHAN_EXEMPT:
                        remaining[f.stem.casefold()] = f.relative_to(root).as_posix()
    stem_re = (
        re.compile(
            r"(?<![A-Za-z0-9_])(?:" + "|".join(re.escape(s) for s in sorted(remaining, key=len, reverse=True)) + r")(?![A-Za-z0-9_])",
            re.IGNORECASE,
        )
        if remaining
        else None
    )

    all_excuses, bloated_rules, all_skipped = [], [], []
    files_scanned, truncated, queue = 0, False, collections.deque([root])
    while queue and not truncated:
        cur = queue.popleft()
        try:
            with os.scandir(cur) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError:
            all_skipped.append({"file": cur.relative_to(root).as_posix() if cur != root else ".", "reason": "unreadable_dir"})
            continue
        for entry in entries:
            name_cf, p = entry.name.casefold(), Path(entry.path)
            rel = p.relative_to(root).as_posix()
            try:
                if entry.is_symlink():
                    continue
                st = entry.stat(follow_symlinks=False)
                if _is_reparse(entry.path, st):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name_cf not in _HYGIENE_SKIP_DIRS:
                        dkey = (st.st_dev, st.st_ino) if (st.st_dev and st.st_ino) else None
                        if dkey is None or dkey not in seen_dirs:
                            if dkey is not None:
                                seen_dirs.add(dkey)
                            queue.append(p)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                all_skipped.append({"file": rel, "reason": "unreadable"})
                continue
            ext = p.suffix.lower()
            if ext not in _HYGIENE_SCAN_EXTS and name_cf not in _HYGIENE_RULE_CAPS:
                continue
            if files_scanned >= limit:
                truncated = True
                break
            if st.st_size > _HYGIENE_MAX_BYTES:
                all_skipped.append({"file": rel, "reason": "oversize"})
                continue
            try:
                text = p.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                all_skipped.append({"file": rel, "reason": "unreadable"})
                continue
            files_scanned += 1
            cap = _HYGIENE_RULE_CAPS.get(name_cf)
            if cap is not None and (n_lines := len(text.splitlines())) > cap:
                bloated_rules.append({"file": rel, "lines": n_lines, "cap": cap})
            all_excuses.extend({"file": rel, "line": ln, "text": sn} for ln, sn in _scan_comment_excuses(text, ext))
            if remaining and stem_re is not None and ext in _HYGIENE_REF_EXTS and not (
                ext == ".py" and (name_cf.startswith("test_") or name_cf.endswith("_test.py"))
            ):
                rel_nc = os.path.normcase(rel)
                for m in stem_re.finditer(text):
                    if (s := m.group(0).casefold()) in remaining and os.path.normcase(remaining[s]) != rel_nc:
                        del remaining[s]

    all_excuses.sort(key=lambda item: (item["file"], item["line"]))
    bloated_rules.sort(key=lambda item: item["file"])
    all_skipped.sort(key=lambda item: item["file"])
    return _hygiene_result(
        ok=(not all_excuses and not bloated_rules), complete=(not truncated and not all_skipped),
        files_scanned=files_scanned, truncated=truncated, skipped=all_skipped, excuses=all_excuses,
        bloated=bloated_rules, orphans=[] if truncated else sorted(remaining.values()), orphans_complete=not truncated,
    )


def _check_skills() -> tuple[str, str]:
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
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


def _check_taste() -> tuple[str, str]:
    mod = _try_import("rds.memory.taste")
    if mod is None:
        return ("WARN", "rds.memory.taste unavailable")
    tp = mod.resolve_taste_path()
    quotes = mod.parse_aphorisms(mod.load_taste_text())
    return ("OK", f"{len(quotes)} primary-source aphorisms ({tp.name})") if quotes else ("WARN", f"empty taste file: {tp}")


def _check_env(*, detailed: bool = False) -> tuple[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    tools = ("rds", "proofline", "obelisk", "cadence", "pi", "xelatex", "gh") if detailed else ("rds", "proofline", "obelisk", "cadence", "pi")
    statuses, overall = [], "OK"
    pl_mod = _try_import("rds.compute.proofline")
    ob_mod = _try_import("rds.memory.telemetry")
    for c in tools:
        if c == "rds":
            statuses.append("rds=OK" if shutil.which("rds") else "rds=missing(run `rds ops install-cli`)")
        elif c == "proofline":
            if pl_mod and hasattr(pl_mod, "format_proofline_env_status"):
                pl_st, pl_lbl = pl_mod.format_proofline_env_status(repo_root=REPO_ROOT)
                overall = "WARN" if (detailed and pl_st == "WARN") else overall
                statuses.append(pl_lbl)
            else:
                statuses.append(f"proofline={'OK' if (shutil.which('proofline') or importlib.util.find_spec('proofline')) else 'missing'}")
        elif c == "obelisk":
            if not shutil.which("obelisk"):
                statuses.append("obelisk=missing")
            elif detailed and ob_mod and hasattr(ob_mod, "inspect_runtime_health"):
                oh = ob_mod.inspect_runtime_health(timeout=8)
                ver_lbl = f"{oh.get('version') or '?'}/{oh.get('session_storage_mode') or '?'}" if oh.get("ok") else "installed"
                statuses.append(f"obelisk=OK({ver_lbl})")
            else:
                statuses.append("obelisk=OK")
        elif c == "cadence":
            statuses.append(f"cadence={'OK' if (shutil.which('paper-ai-detector') or importlib.util.find_spec('paper_ai_detector')) else 'missing'}")
        else:
            statuses.append(f"{c}={'OK' if shutil.which(c) else 'missing'}")
    return (overall, f"python {py_ver}, backend={_profile.detect_provider_backend()}, tools: {', '.join(statuses)}")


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
        return ("OK", "no frontier.jsonl yet (seed via `rds frontier scan` / `rds frontier add`)")
    if fr["stale"]:
        return ("WARN", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago > {fr['stale_days']}d) — run `rds frontier scan`")
    return ("OK", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago)")


def _check_upgrade() -> tuple[str, str]:
    upg = _profile.check_upgrade_reinit()
    if upg.get("requires_human"):
        return ("WARN", f"{upg['reason']} — guide user through delta re-init (`{upg['apply_cmd']}`)")
    if upg.get("auto_upgradeable"):
        return ("OK", f"v{upg['installed_version']} (minor auto-upgrade ready on main/rds sync; profile={upg['profile_version']})")
    return ("OK", f"v{upg['installed_version']} (profile={upg['profile_version'] or 'none'})")


def _check_tasks(*, skip: bool = False, probe_gpuhub_fn=None) -> tuple[str, str]:
    if skip:
        return ("OK", "skipped (--no-tasks)")
    hub_dir = _profile.resolve_colab_hub_dir()
    parts, status = [f"colab hub dir={hub_dir.name}, daemon_pid={'present' if (hub_dir / 'daemon.pid').is_file() else 'none'}"], "OK"
    try:
        hw = _try_import("rds.compute.hardware")
        if hw is not None and hasattr(hw, "probe_gpuhub"):
            gh_bin = hw.find_gpuctl() if hasattr(hw, "find_gpuctl") else shutil.which("gpuctl")
            gh_cfg = hw.resolve_gpuhub_config() if hasattr(hw, "resolve_gpuhub_config") else {"url": ""}
            if probe_gpuhub_fn is not None or gh_bin or gh_cfg.get("url"):
                st = (probe_gpuhub_fn or hw.probe_gpuhub)()
                if st.get("authenticated") and st.get("reachable"):
                    free_tot = sum(int(c.get("free") or 0) for c in (st.get("classes") or []) if c.get("window_open"))
                    sp = f", storage {st['storage_used_pct']}%" if isinstance(st.get("storage_used_pct"), (int, float)) else ""
                    parts.append(f"gpuhub=OK ({st.get('user') or 'signed-in'}, {free_tot} free GPUs{sp})")
                elif st.get("installed") and not st.get("authenticated"):
                    status, parts = "WARN", [*parts, f"gpuhub=LOGIN_REQUIRED (`gpuctl login --url {gh_cfg.get('url') or '<URL>'}`)"]
                else:
                    status, parts = "WARN", [*parts, f"gpuhub=UNREACHABLE ({str(st.get('error') or 'probe failed')[:60]})"]
    except Exception as exc:
        status, parts = "WARN", [*parts, f"gpuhub=ERROR ({str(exc)[:60]})"]
    return (status, " | ".join(parts))


def run_project_retro(project_dir: Path, *, today: dt.date | None = None) -> list[tuple[str, str, str]]:
    """Run 0-token retro diagnostics on a project: program schema, stalls, @rds-patch age, GOAL purity, hygiene."""
    root = project_dir.expanduser().resolve()
    now_d = today or dt.date.today()
    rows: list[tuple[str, str, str]] = []
    if not root.is_dir():
        return [("project", "FAIL", f"project directory not found: {root}")]

    prog_p = root / "program.json"
    if prog_p.is_file():
        pm = _try_import("rds.solve.program")
        if pm is not None:
            chk = pm.check_program(prog_p, root=root)
            roll = pm.rollup_propositions(pm.load(prog_p))
            c = roll["counts"]
            detail = f"confirmed={c['confirmed']} unproven={c['unproven']} falsified={c['falsified']} ood={c['out_of_domain']} ready={len(roll['ready_leaves'])}"
            if not chk["ok"]:
                rows.append(("program", "FAIL", f"{detail}; errors={chk['errors'][:2]}"))
            elif roll["legacy_statuses"]:
                rows.append(("program", "WARN", f"{detail}; {len(roll['legacy_statuses'])} legacy status(es) -> run `rds program check {prog_p}`"))
            else:
                rows.append(("program", "OK", detail))
    else:
        rows.append(("program", "OK", "no program.json (probe/paper mode)"))

    patches_dir = root / ".agents" / "patches"
    if patches_dir.is_dir():
        stale, total_p = [], 0
        for f in sorted(patches_dir.iterdir()):
            if not f.is_file():
                continue
            total_p += 1
            m = _PATCH_DATE_RE.search("\n".join(f.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:15]))
            if m:
                with contextlib.suppress(ValueError):
                    if (age := (now_d - dt.date.fromisoformat(m.group(1))).days) > 30:
                        stale.append(f"{f.name}({age}d)")
        rows.append(("patches", "WARN", f"{total_p} patch(es); >30d review/promote: {', '.join(stale)}") if stale else ("patches", "OK", f"{total_p} patch(es), all <=30d"))

    goal_p = root / "GOAL.md"
    if goal_p.is_file():
        gtxt = goal_p.read_text(encoding="utf-8-sig", errors="replace")
        rows.append(
            ("goal", "WARN", "GOAL.md contains workflow gate tokens; keep GOAL pure and move gates to RDS interlocks/calibrators")
            if find_goal_gate_lines(gtxt)
            else ("goal", "OK", "GOAL.md free of workflow gate clutter")
        )

    cards_dir = root / "cards"
    if cards_dir.is_dir():
        n_cards = len([p for p in cards_dir.glob("*.md") if p.name.upper() != "TEMPLATE.MD"])
        brief = _fs.read_json_safe(root / ".agents" / "brief.json") or {}
        if n_cards > 0 and brief.get("experiment_record") != "run_spec":
            rows.append(("records", "WARN", f"{n_cards} markdown card(s); new runs can use automatic `rds program run exec` (run_spec.sealed.json)"))
        else:
            rows.append(("records", "OK", f"experiment_record={brief.get('experiment_record', 'default')} (cards={n_cards} read-only)"))

    ledger_p = root / "ledger" / "experiments.jsonl"
    if ledger_p.is_file():
        lrows, l_trunc = read_jsonl_tail(ledger_p)
        t_note = " (tail truncated)" if l_trunc else ""
        sym = _try_import("rds.solve.symbolic")
        if sym is not None and hasattr(sym, "check_stall_history"):
            st = sym.check_stall_history(lrows)
            rows.append(
                ("stall", "WARN", f"stall on `{st['family']}` (span={st['span']}){t_note}; run `rds program split`")
                if st.get("flagged")
                else ("stall", "OK", f"checked {len(lrows)} ledger row(s){t_note}, no stall")
            )
            if st.get("boomerang"):
                rows.append((
                    "boomerang", "INFO",
                    f"advisory (ASYMMETRIC_PATIENCE_CHECK): `{st['family']}` flat on comparable evals "
                    f"after 1-shot `{st['challenger']}`; verify falsification vs engineering blocker",
                ))

    fr = scan_freshness(root)
    rows.append(("freshness", "WARN", fr["summary_line"]) if fr.get("stale") else ("freshness", "OK", f"top-level ledgers up to date ({fr.get('ref_ledger') or 'no ledger'})"))

    hyg = scan_context_hygiene(root)
    orph_note = f", orphans={len(hyg['orphan_scripts'])}" if hyg["orphan_scripts"] else ""
    if hyg["ok"] and hyg["complete"]:
        rows.append(("hygiene", "OK", f"scanned {hyg['files_scanned']} file(s), 0 excuse comments, 0 bloated rules{orph_note}"))
    else:
        ptrs = [f"{e['file']}:{e['line']}" for e in hyg["excuse_comments"][:2]]
        if len(ptrs) < 2:
            ptrs.extend(f"{b['file']}:{b['lines']}L" for b in hyg["bloated_rules"][: 2 - len(ptrs)])
        inc = (["truncated"] if hyg["truncated"] else []) + ([f"skipped={hyg['total_skipped_files']}"] if hyg["total_skipped_files"] else [])
        err_s = f", error={hyg['error']}" if hyg.get("error") else ""
        inc_s = f", incomplete({'/'.join(inc)})" if inc else ""
        ptr_s = f" (e.g. {', '.join(ptrs)})" if ptrs else ""
        rows.append((
            "hygiene", "WARN",
            f"excuse_comments={hyg['total_excuse_comments']}, bloated_rules={len(hyg['bloated_rules'])}"
            f"{orph_note}{err_s}{inc_s}{ptr_s} -> run `rds doctor --hygiene`",
        ))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack and optional project retro health (0 LLM tokens, read-only).")
    ap.add_argument("--env", action="store_true", help="Include expanded companion & toolchain status")
    ap.add_argument("--no-tasks", action="store_true", help="Skip background scheduler/daemon inspection")
    ap.add_argument("--project", type=Path, default=None, help="Project directory to inspect for schema/patch/stall health")
    ap.add_argument("--retro", action="store_true", help="Run full project retro audit (auto-discovers project if --project omitted)")
    ap.add_argument("--hygiene", action="store_true", help="Run 0-token context-hygiene audit only")
    ap.add_argument("--strict", action="store_true", help="With --hygiene, exit 1 when hygiene warnings or incomplete scans occur")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.hygiene:
        proj = args.project if args.project is not None else Path(_ws.discover_workspace()["project_root"])
        rep = scan_context_hygiene(proj)
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            status, trunc = ("OK" if (rep["ok"] and rep["complete"]) else "WARN"), (" (truncated)" if rep["truncated"] else "")
            skip_s = f" skipped={rep['total_skipped_files']}" if rep["total_skipped_files"] else ""
            orph_s = str(len(rep["orphan_scripts"])) if rep["orphan_scripts_complete"] else "skipped(truncated)"
            lines = [
                f"HYGIENE [{status}] files={rep['files_scanned']}{trunc}{skip_s} "
                f"excuse_comments={rep['total_excuse_comments']} bloated_rules={len(rep['bloated_rules'])} orphan_scripts={orph_s}"
            ]
            if rep.get("error"):
                lines.append(f"  ERROR : {rep['error']}")
            lines.extend(f"  RULE  : {b['file']} ({b['lines']}L > {b['cap']}L)" for b in rep["bloated_rules"])
            lines.extend(f"  EXCUSE: {e['file']}:{e['line']} {e['text']}" for e in rep["excuse_comments"][:10])
            if rep["total_excuse_comments"] > 10:
                lines.append(f"  ... and {rep['total_excuse_comments'] - 10} more excuse comment(s)")
            lines.extend(f"  ORPHAN: {o}" for o in rep["orphan_scripts"][:10])
            if len(rep["orphan_scripts"]) > 10:
                lines.append(f"  ... and {len(rep['orphan_scripts']) - 10} more orphan script(s)")
            lines.extend(f"  SKIP  : {s['file']} ({s['reason']})" for s in rep["skipped_files"][:5])
            print("\n".join(lines))
        return 1 if (rep.get("error") or (args.strict and (not rep["ok"] or not rep["complete"]))) else 0

    rows = [
        ("skills", *_check_skills()), ("routes", *_check_routes()), ("taste", *_check_taste()),
        ("env", *_check_env(detailed=bool(args.env))), ("resources", *_check_resources()),
        ("storage", *_check_storage()), ("frontier", *_check_frontier()),
        ("upgrade", *_check_upgrade()), ("tasks", *_check_tasks(skip=bool(args.no_tasks))),
    ]
    if args.project is not None or args.retro:
        proj = args.project if args.project is not None else Path(_ws.discover_workspace()["project_root"])
        rows.extend(run_project_retro(proj))

    if args.json:
        print(json.dumps([{"check": k, "status": s, "details": d} for k, s, d in rows], ensure_ascii=False, indent=2))
    else:
        print(f"{'CHECK':10s} {'STATUS':6s} DETAILS")
        for k, s, d in rows:
            print(f"{k:10s} {s:6s} {d}")
    return 1 if any(s == "FAIL" for _, s, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
