"""Read-only stack health, ledger freshness, CLI shim installer, and project init (`rds doctor`)."""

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
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import rds.kernel.fs as _fs
import rds.kernel.profile as _profile
import rds.kernel.sync as _sync_mod

REPO_ROOT = REPO = Path(__file__).resolve().parents[2]
rds_profile = _profile
write_local_profile, upgrade_local_profile = _profile.write_local_profile, _profile.upgrade_local_profile
_auto_detect_frontier_worker = _profile._auto_detect_frontier_worker
AGENT_DIRS = (".claude/skills", ".codex/skills", ".gemini/config/skills", ".agents/skills")
_MAX_SCAN_BYTES = 2 * 1024 * 1024
_HARD_GATE_TOKEN_RE = re.compile(r"\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest)\b", re.I)
GOAL_GATE_LINE_RE = re.compile(r"(?:\b(?:card_gate|paper_gate|prereg\.launch\.sealed|pytest|hard\s*gate)\b|硬门槛|硬性关口|门禁)", re.I)
_NEGATED_GATE_RE = re.compile(
    r"(?:不作为|并非|不是|非阻断|无|免|跳过|严禁作为|not\s+a|no\s+workflow|never\s+a|exempt\s+from)"
    r".{0,24}(?:硬门槛|硬性关口|门禁|hard\s*gate|workflow\s*gate|gate)", re.I,
)


def _sync():
    return _sync_mod


def _try_import(mod_name: str) -> Any | None:
    try:
        return importlib.import_module(mod_name)
    except Exception:
        return None


def skills(repo: Path = REPO) -> list[str]:
    return sorted(p.name for p in (repo / "skills").iterdir() if (p / "SKILL.md").is_file())


def plan(home: Path, repo: Path = REPO, magpie: Path | None = None) -> list[tuple[str, Path, Path]]:
    dirs = [home / ".agents" / "skills"] if magpie else [home / d for d in AGENT_DIRS if (home / d).is_dir()]
    out = []
    for name in skills(repo):
        target = repo / "skills" / name
        for d in dirs:
            link = d / name
            act = {"linked": "ok", "missing": "link"}.get(_sync_mod.link_state(link, target), "skip-existing")
            if magpie and (home / ".config" / "magpie" / "library" / "skills" / name).exists():
                act = "ok"
            out.append((act, link, target))
    return out


def apply(steps: list[tuple[str, Path, Path]], magpie: Path | None, repo: Path = REPO) -> int:
    handed = []
    for action, link, target in steps:
        if action == "link":
            _sync_mod.make_link(link, target)
            handed.append(link.name)
            print(f"linked {link} -> {target}")
        elif action == "skip-existing":
            print(f"left alone {link}: a folder with this name exists; compare it with {target} before replacing it")
    if magpie and handed:
        subprocess.run([str(magpie), "library", "skill", "hand-over", *handed], check=False)
    _sync_mod.install_hook(repo)
    return 0


def find_goal_gate_lines(text: str) -> list[dict]:
    return [
        {"line": i, "text": r.strip()[:120]}
        for i, r in enumerate(text.splitlines(), 1)
        if GOAL_GATE_LINE_RE.search(r) and not (_NEGATED_GATE_RE.search(r) and not _HARD_GATE_TOKEN_RE.search(r))
    ]


def read_jsonl_tail(path: Path, *, max_bytes: int = _MAX_SCAN_BYTES, max_lines: int = 2000) -> tuple[list[dict], bool]:
    try:
        st = os.lstat(path)
        if path.is_symlink() or _fs.stat_is_reparse_or_link(st, str(path)) or not path.is_file():
            return [], False
        trunc = st.st_size > max_bytes
        with path.open("rb") as fh:
            if trunc:
                fh.seek(st.st_size - max_bytes)
            raw = fh.read(max_bytes).decode("utf-8-sig" if not trunc else "utf-8", errors="replace")
    except OSError:
        return [], False
    lines = (raw.split("\n", 1)[1] if "\n" in raw else "" if trunc else raw).splitlines() if trunc else raw.splitlines()
    if len(lines) > max_lines:
        lines, trunc = lines[-max_lines:], True
    rows: list[dict] = []
    for ln in lines:
        if ln.strip():
            with contextlib.suppress(ValueError):
                if isinstance(obj := json.loads(ln), dict):
                    rows.append(obj)
    return rows, trunc


def scan_freshness(project_root: Path, *, profile: dict[str, Any] | None = None, lag_hours: float = 1.0, max_newer: int = 4) -> dict[str, Any]:
    del profile
    root, arts = Path(project_root).expanduser().resolve(), []
    specs = ((root / "cards", "*.md", "card"), (root / "results", "*.json", "results"), (root / "scratch", "*.json", "results"))
    cands = [(p, k) for d, pat, k in specs if d.is_dir() for p in d.glob(pat)]
    if (root / "RESULTS.json").is_file():
        cands.append((root / "RESULTS.json", "results"))
    for p, kind in cands:
        with contextlib.suppress(OSError):
            if p.is_file() and (st := p.stat()).st_size <= _MAX_SCAN_BYTES:
                mt = float(st.st_mtime)
                arts.append({"path": p.relative_to(root).as_posix(), "kind": kind, "mtime": dt.datetime.fromtimestamp(mt).strftime("%m-%d %H:%M"), "ts": mt})
    ledgers = {fn: float((root / fn).stat().st_mtime) for fn in ("STATUS.md", "BELIEFS.md", "NOTEBOOK.md") if (root / fn).is_file()}
    ref = "STATUS.md" if "STATUS.md" in ledgers else (max(ledgers, key=ledgers.get) if ledgers else "")
    ref_ts, newest_ts = ledgers.get(ref, 0.0), max((a["ts"] for a in arts), default=0.0)
    newer = sorted((a for a in arts if ref_ts > 0.0 and a["ts"] > ref_ts + max(0.0, float(lag_hours)) * 3600.0), key=lambda x: x["ts"], reverse=True)[:max_newer]
    lag_h = round((newest_ts - ref_ts) / 3600.0, 1) if (ref_ts > 0.0 and newest_ts > ref_ts) else 0.0
    summary = f"{ref} 落后 {lag_h:.1f}h; newer: {', '.join(Path(a['path']).name for a in newer)}" if newer else ""
    return {
        "stale": bool(newer), "ref_ledger": ref, "ref_lag_hours": lag_h,
        "newer_artifacts": [{k: a[k] for k in ("path", "kind", "mtime")} for a in newer], "summary_line": summary,
    }


def install_global_cli_shim(
    repo: Path = REPO, bin_dir: Path | None = None, *, home: Path | None = None, platform_name: str | None = None, python_exe: str | None = None,
) -> dict[str, Any]:
    target_dir = Path(bin_dir) if bin_dir is not None else ((Path(home) if home is not None else Path.home()) / ".local" / "bin")
    target_dir.mkdir(parents=True, exist_ok=True)
    is_win, py, cli_p = ((platform_name if platform_name is not None else os.name) == "nt"), str(python_exe or sys.executable), str(Path(repo).resolve() / "scripts" / "rds_cli.py")
    if is_win:
        shim = target_dir / "rds.cmd"
        shim.write_bytes(f'@echo off\r\nset PYTHONDONTWRITEBYTECODE=1\r\n"{py}" -E -s -X utf8 -B "{cli_p}" %*\r\n'.encode("utf-8"))
    else:
        shim = target_dir / "rds"
        shim.write_text(f'#!/bin/sh\nexport PYTHONDONTWRITEBYTECODE=1\nexec {shlex.quote(py)} -E -s -X utf8 -B {shlex.quote(cli_p)} "$@"\n', encoding="utf-8", newline="\n")
        with contextlib.suppress(OSError):
            shim.chmod(0o755)
    norm_t = os.path.normcase(str(target_dir.resolve()))
    on_path = any(
        os.path.normcase(str(Path(e).expanduser().resolve())) == norm_t
        for e in os.environ.get("PATH", "").split(os.pathsep) if e.strip() and os.path.exists(os.path.expanduser(e))
    )
    hint = f"`rds` is ready on PATH ({shim})" if on_path else f"add {target_dir} to your PATH to run `rds`"
    return {"ok": True, "shim_path": str(shim), "bin_dir": str(target_dir), "on_path": on_path, "hint": hint}


def init_project(
    project_dir: Path, *, name: str, mode: str, vault: Path | None = None, role: str = "research",
    paper_dir: Path | None = None, shared_repo: Path | None = None, memory_dir: Path | None = None, repo: Path = REPO,
) -> dict[str, Any]:
    del repo
    if mode not in ("probe", "paper", "program") or role not in ("research", "tool"):
        raise ValueError(f"unsupported mode/role: {mode}/{role}")
    proj, k_paths, reg_path, reg_issues = project_dir.resolve(), [], None, []
    proj.mkdir(parents=True, exist_ok=True)
    if (vroot := vault.resolve() if vault is not None else None) is not None:
        ddir = vroot / "知识库" / "_数据"
        ddir.mkdir(parents=True, exist_ok=True)
        if not (cross := ddir / "跨项目.jsonl").exists():
            cross.write_text("", encoding="utf-8")
        k_paths.append(cross.as_posix())
        if (lkb := ddir / f"{name}.jsonl").is_file():
            k_paths.append(lkb.as_posix())
    if not (nb := proj / "NOTEBOOK.md").exists():
        nb.write_text("# Project Notebook\n\n## Verified Core Mechanisms\n- (TBD)\n", encoding="utf-8")
    bp = proj / ".agents" / "brief.json"
    if not bp.is_file() or not bp.read_text(encoding="utf-8").strip():
        bp.parent.mkdir(parents=True, exist_ok=True)
        cfg = {"project": name, "mode": mode, "notebook": "NOTEBOOK.md", "knowledge": k_paths, **({"memory_dir": memory_dir.resolve().as_posix()} if memory_dir else {})}
        bp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if role == "research":
        res_j = json.dumps({"project": name, "mode": mode, "metrics": {}}, indent=2) + "\n"
        for fn, body in (("GOAL.md", f"# {name} — Research Goal\n\n- Mode: `{mode}`\n"), ("RESULTS.json", res_j)):
            if not (fp := proj / fn).exists():
                fp.write_text(body, encoding="utf-8")
    if vroot is not None:
        reg_path, reg = vroot / "知识库" / "_数据" / "项目.json", {}
        if reg_path.is_file():
            try:
                loaded = json.loads(reg_path.read_text(encoding="utf-8-sig"))
                if not isinstance(loaded, dict):
                    reg, reg_issues = None, [f"registry {reg_path} root is {type(loaded).__name__}; refused to overwrite"]
                else:
                    reg = loaded
            except (OSError, ValueError) as exc:
                reg, reg_issues = None, [f"registry {reg_path} is corrupt ({exc}); refused to overwrite"]
        if reg is not None:
            entry = {**(reg[name] if isinstance(reg.get(name), dict) else {}), "role": role, "status": "active", "root": proj.as_posix(), "mode": mode}
            if paper_dir is not None:
                entry["paper_dirs"] = list(dict.fromkeys([*(entry.get("paper_dirs") or []), paper_dir.resolve().as_posix()]))
            if shared_repo is not None:
                entry["shared_repo"] = shared_repo.resolve().as_posix()
            reg[name] = entry
            _fs.atomic_write_json(reg_path, reg, indent=2, fsync=True)
    return {"ok": bp.is_file() and not reg_issues, "issues": reg_issues, "brief": bp, "registry": reg_path}


def _check_env(*, detailed: bool = False) -> tuple[str, str]:
    py_v = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    tools = ("rds", "proofline", "obelisk", "pi", "xelatex", "gh") if detailed else ("rds", "proofline", "obelisk", "pi")
    def _st(c: str) -> str:
        ok = bool(shutil.which(c) or (c == "proofline" and importlib.util.find_spec("proofline")))
        return f"{c}=OK" if ok else (f"{c}=missing(run `rds ops install-cli`)" if c == "rds" else f"{c}=missing")
    return "OK", f"python {py_v}, backend={_profile.detect_provider_backend()}, tools: {', '.join(_st(c) for c in tools)}"


def _check_frontier() -> tuple[str, str]:
    if callable(ff := getattr(_try_import("rds.memory.frontier"), "frontier_freshness", None)):
        try:
            info = ff(Path.cwd()) or {}
            if info.get("stale"):
                return "WARN", f"frontier timeline stale ({info.get('age_days')}d > {info.get('stale_days')}d)"
            return "OK", f"frontier entries={info.get('total', 0)}"
        except Exception as exc:
            return "WARN", f"frontier check error: {exc}"
    return "OK", "frontier unavailable"


def _run_checks(*, detailed: bool = False) -> list[tuple[str, str, str]]:
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            sk = ("OK", "installed links and copies match") if int(_sync_mod.status() or 0) == 0 else ("WARN", "skill mirrors out of sync; run `rds sync`")
    except Exception as exc:
        sk = ("WARN", f"sync check error: {exc}")
    hw = _try_import("rds.compute.hardware")
    if hw is not None and hasattr(hw, "resolve_active_guard"):
        info = hw.resolve_active_guard(_profile.load_profile(), include_storage=False)
        res_s = hw.format_guard_summary(info["resources"], info["guard"])
    else:
        res_s = f"cpu_count={os.cpu_count() or 1}"
    st = _fs.resolve_storage_guard(_profile.load_profile())
    st_s, alerts = _fs.format_storage_summary(st), st.get("alerts") or []
    return [
        ("skills", *sk),
        ("env", *_check_env(detailed=detailed)),
        ("resources", "OK", res_s),
        ("storage", "WARN" if alerts else "OK", f"{st_s}; ALERTS: {'; '.join(alerts)}" if alerts else st_s),
        ("frontier", *_check_frontier()),
    ]


def main_bootstrap(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Project onboarding (`rds init`).")
    ap.add_argument("--init-project", type=Path, required=True)
    ap.add_argument("--name")
    ap.add_argument("--mode", choices=("probe", "paper", "program"), default="paper")
    ap.add_argument("--role", choices=("research", "tool"), default="research")
    ap.add_argument("--vault", type=Path, default=None)
    args = ap.parse_args(argv)
    vault = args.vault or (Path(v).expanduser() if (v := _profile.profile_str("vault", "").strip()) else None)
    res = init_project(args.init_project, name=args.name or args.init_project.resolve().name, mode=args.mode, vault=vault, role=args.role)
    print(f"INIT_PROJECT {'OK' if res['ok'] else 'FAIL'} -> {res['brief']}")
    return 0 if res["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check the local RDS research stack (0 LLM tokens, read-only).")
    for fl in ("--env", "--no-tasks", "--json"):
        ap.add_argument(fl, action="store_true")
    args = ap.parse_args(argv)
    rows = _run_checks(detailed=bool(args.env))
    if args.json:
        print(json.dumps([{"check": k, "status": s, "details": d} for k, s, d in rows], ensure_ascii=False, indent=2))
    else:
        print(f"{'CHECK':10s} {'STATUS':6s} DETAILS\n" + "\n".join(f"{k:10s} {s:6s} {d}" for k, s, d in rows))
    return 1 if any(s == "FAIL" for _, s, _ in rows) else 0


if __name__ == "__main__":
    raise SystemExit(main())
