"""Read-only stack & project retro health check (`rds doctor`): skills, routes, taste, companions, patches, and schema."""

from __future__ import annotations

import argparse
import collections
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import re
import shutil
import sys
import tokenize
from pathlib import Path

sys.dont_write_bytecode = True

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parent
for _p in (SCRIPTS_DIR, REPO_ROOT / "extras" / "ops"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import check_routes  # noqa: E402
import ops_common  # noqa: E402
import rds_frontier  # noqa: E402
import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import rds_storage  # noqa: E402
import rds_taste  # noqa: E402
import rds_workspace  # noqa: E402
import sync_skills  # noqa: E402

_PATCH_DATE_RE = re.compile(r"date=(\d{4}-\d{2}-\d{2})")
_HYGIENE_SKIP_DIRS = frozenset({
    ".git", "__pycache__", ".pytest_cache", ".hypothesis", "node_modules", "_deps", "vendor",
    "third_party", "runs", "archive", "scratch", "tests", ".venv", "venv", "dist", "build", ".gate_cache",
})
_HYGIENE_RULE_CAPS = {"agents.md": 60, "claude.md": 80, "skill.md": 60}
_HYGIENE_ORPHAN_EXEMPT = frozenset({"__init__.py", "rds_cli.py", "doctor.py", "bootstrap.py", "check_routes.py", "sync_skills.py", "setup.py"})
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
_is_reparse = lambda p, st: rds_fs_util.stat_is_reparse_or_link(st, p)
_HARD_GATE_TOKEN_RE = re.compile(r"\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest)\b", re.I)
GOAL_GATE_LINE_RE = re.compile(r"(?:\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest|hard\s*gate)\b|硬门槛|硬性关口|门禁)", re.I)
_NEGATED_GATE_RE = re.compile(
    r"(?:不作为|并非|不是|非阻断|无|免|跳过|严禁作为|not\s+a|no\s+workflow|never\s+a|exempt\s+from)"
    r".{0,24}(?:硬门槛|硬性关口|门禁|hard\s*gate|workflow\s*gate|gate)",
    re.I,
)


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
        if path.is_symlink() or _is_reparse(str(path), st) or not path.is_file(): return [], False
        truncated = st.st_size > max_bytes
        with path.open("rb") as fh:
            if truncated: fh.seek(st.st_size - max_bytes)
            raw = fh.read(max_bytes).decode("utf-8-sig" if not truncated else "utf-8", errors="replace")
    except OSError: return [], False
    if truncated: raw = raw.split("\n", 1)[1] if "\n" in raw else ""
    lines = raw.splitlines()
    if len(lines) > max_lines: lines, truncated = lines[-max_lines:], True
    rows: list[dict] = []
    for ln in lines:
        if ln.strip():
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(ln), dict): rows.append(obj)
    return rows, truncated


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
                            if dkey is not None: seen_dirs.add(dkey)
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


def _load_gate_mod(name: str):
    return rds_fs_util.load_gate_module(REPO_ROOT, name, prefix="_rds_doc_")


def _check_skills() -> tuple[str, str]:
    try:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = int(sync_skills.status() or 0)
        return ("OK", "installed links and copies match") if rc == 0 else ("WARN", "skill mirrors out of sync; run `rds sync`")
    except SystemExit as exc:
        return ("OK", "installed links and copies match") if int(exc.code or 0) == 0 else ("WARN", "skill mirrors out of sync")
    except Exception as exc:
        return ("WARN", f"sync check error: {exc}")


def _check_routes() -> tuple[str, str]:
    try:
        errs = check_routes.run_checks()
        return ("OK", "repo link and path checks passed") if not errs else ("FAIL", f"{len(errs)} route/contract error(s): {errs[0][:90]}")
    except Exception as exc:
        return ("FAIL", str(exc))


def _check_taste() -> tuple[str, str]:
    tp = rds_taste.resolve_taste_path()
    quotes = rds_taste.parse_aphorisms(rds_taste.load_taste_text())
    return ("OK", f"{len(quotes)} primary-source aphorisms ({tp.name})") if quotes else ("WARN", f"empty taste file: {tp}")


def _check_env(*, detailed: bool = False) -> tuple[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    tools = ("rds", "proofline", "obelisk", "cadence", "pi", "xelatex", "gh") if detailed else ("rds", "proofline", "obelisk", "cadence", "pi")
    statuses, overall = [], "OK"
    for c in tools:
        if c == "rds":
            statuses.append("rds=OK" if shutil.which("rds") else "rds=missing(run `rds ops install-cli`)")
        elif c == "proofline":
            pl_st, pl_lbl = ops_common.format_proofline_env_status(repo_root=REPO_ROOT)
            overall = "WARN" if (detailed and pl_st == "WARN") else overall
            statuses.append(pl_lbl)
        elif c == "obelisk":
            if not shutil.which("obelisk"):
                statuses.append("obelisk=missing")
            elif detailed:
                import obelisk_bridge as _ob_mod

                oh = _ob_mod.inspect_runtime_health(timeout=8)
                ver_lbl = f"{oh.get('version') or '?'}/{oh.get('session_storage_mode') or '?'}" if oh.get("ok") else "installed"
                statuses.append(f"obelisk=OK({ver_lbl})")
            else:
                statuses.append("obelisk=OK")
        elif c == "cadence":
            statuses.append(f"cadence={'OK' if (shutil.which('paper-ai-detector') or importlib.util.find_spec('paper_ai_detector')) else 'missing'}")
        else:
            statuses.append(f"{c}={'OK' if shutil.which(c) else 'missing'}")
    return (overall, f"python {py_ver}, backend={rds_profile.detect_provider_backend()}, tools: {', '.join(statuses)}")


def _check_resources() -> tuple[str, str]:
    info = rds_resources.resolve_active_guard(rds_profile.load_profile(), include_storage=False)
    return ("OK", rds_resources.format_guard_summary(info["resources"], info["guard"]))


def _check_storage() -> tuple[str, str]:
    st = rds_storage.resolve_storage_guard(rds_profile.load_profile())
    summary, alerts = rds_storage.format_storage_summary(st), st.get("alerts") or []
    return ("WARN", f"{summary}; ALERTS: {'; '.join(alerts)}") if alerts else ("OK", summary)


def _check_frontier() -> tuple[str, str]:
    fr = rds_frontier.frontier_freshness()
    if fr["total"] == 0: return ("OK", "no frontier.jsonl yet (seed via `rds frontier scan` / `rds frontier add`)")
    if fr["stale"]: return ("WARN", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago > {fr['stale_days']}d) — run `rds frontier scan`")
    return ("OK", f"{fr['total']} entries, latest {fr['latest_date']} ({fr['age_days']}d ago)")


def _check_upgrade() -> tuple[str, str]:
    upg = rds_profile.check_upgrade_reinit()
    if upg.get("requires_human"): return ("WARN", f"{upg['reason']} — guide user through delta re-init (`{upg['apply_cmd']}`)")
    if upg.get("auto_upgradeable"): return ("OK", f"v{upg['installed_version']} (minor auto-upgrade ready on main/rds sync; profile={upg['profile_version']})")
    return ("OK", f"v{upg['installed_version']} (profile={upg['profile_version'] or 'none'})")


def _check_tasks(*, skip: bool = False, probe_gpuhub_fn=None) -> tuple[str, str]:
    if skip: return ("OK", "skipped (--no-tasks)")
    hub_dir = rds_profile.resolve_colab_hub_dir()
    parts, status = [f"colab hub dir={hub_dir.name}, daemon_pid={'present' if (hub_dir / 'daemon.pid').is_file() else 'none'}"], "OK"
    try:
        import rds_gpuhub

        gh_bin, gh_cfg = rds_gpuhub.find_gpuctl(), rds_gpuhub.resolve_gpuhub_config()
        if probe_gpuhub_fn is not None or gh_bin or gh_cfg["url"]:
            st = (probe_gpuhub_fn or rds_gpuhub.probe_gpuhub)()
            if st.get("authenticated") and st.get("reachable"):
                free_tot = sum(int(c.get("free") or 0) for c in (st.get("classes") or []) if c.get("window_open"))
                sp = f", storage {st['storage_used_pct']}%" if isinstance(st.get("storage_used_pct"), (int, float)) else ""
                parts.append(f"gpuhub=OK ({st.get('user') or 'signed-in'}, {free_tot} free GPUs{sp})")
            elif st.get("installed") and not st.get("authenticated"):
                status, parts = "WARN", [*parts, f"gpuhub=LOGIN_REQUIRED (`gpuctl login --url {gh_cfg['url'] or '<URL>'}`)"]
            else:
                status, parts = "WARN", [*parts, f"gpuhub=UNREACHABLE ({str(st.get('error') or 'probe failed')[:60]})"]
    except Exception as exc:
        status, parts = "WARN", [*parts, f"gpuhub=ERROR ({str(exc)[:60]})"]
    return (status, " | ".join(parts))


def run_project_retro(project_dir: Path, *, today: dt.date | None = None) -> list[tuple[str, str, str]]:
    """Run 0-token retro diagnostics on a project: program schema, stalls, @rds-patch age, GOAL purity, legacy cards."""
    root = project_dir.expanduser().resolve()
    now_d = today or dt.date.today()
    rows: list[tuple[str, str, str]] = []
    if not root.is_dir():
        return [("project", "FAIL", f"project directory not found: {root}")]

    prog_p = root / "program.json"
    if prog_p.is_file():
        pm = _load_gate_mod("program")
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
        brief = rds_fs_util.read_json_safe(root / ".agents" / "brief.json") or {}
        if n_cards > 0 and brief.get("experiment_record") != "run_spec":
            rows.append(("records", "WARN", f"{n_cards} legacy markdown card(s); new runs can use automatic `rds program run exec` (run_spec.sealed.json)"))
        else:
            rows.append(("records", "OK", f"experiment_record={brief.get('experiment_record', 'default')} (legacy cards={n_cards} read-only)"))

    ledger_p = root / "ledger" / "experiments.jsonl"
    if ledger_p.is_file():
        lrows, l_trunc = read_jsonl_tail(ledger_p)
        t_note = " (tail truncated)" if l_trunc else ""
        st = _load_gate_mod("data_shortcut_probe").check_stall_history(lrows)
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

    import rds_freshness

    fr = rds_freshness.scan_freshness(root)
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
            f"excuse_comments={hyg['total_excuse_comments']}, bloated_rules={len(hyg['bloated_rules'])}{orph_note}{err_s}{inc_s}{ptr_s} -> run `rds doctor --hygiene`",
        ))
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack and optional project retro health (0 LLM tokens, read-only).")
    ap.add_argument("--env", action="store_true", help="Include expanded companion & toolchain status")
    ap.add_argument("--no-tasks", action="store_true", help="Skip background scheduler/daemon inspection")
    ap.add_argument("--project", type=Path, default=None, help="Project directory to inspect for schema/patch/stall health")
    ap.add_argument("--retro", action="store_true", help="Run full project retro audit (auto-discovers project if --project omitted)")
    ap.add_argument("--hygiene", action="store_true", help="Run 0-token context-hygiene audit only (excuse comments, rule caps, orphan scripts)")
    ap.add_argument("--strict", action="store_true", help="With --hygiene, exit 1 when hygiene warnings or incomplete scans occur")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.hygiene:
        proj = args.project if args.project is not None else Path(rds_workspace.discover_workspace()["project_root"])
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
        proj = args.project if args.project is not None else Path(rds_workspace.discover_workspace()["project_root"])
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
