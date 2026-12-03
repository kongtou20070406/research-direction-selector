"""Run paper_gate.py automatically when a LaTeX paper's sources are saved (0 LLM tokens).

    pythonw paper_gate_watch.py PAPER_DIR [PAPER_DIR ...] [--quiet 30] [--fix] [--once]

Polls ``*.tex``, ``*.bib`` and ``paper_gate.json`` under each paper folder every few seconds. Once
the files have been quiet for ``--quiet`` seconds after a change, it runs
``paper_gate.py PAPER_DIR --compile`` (``--fix`` adds the auto-fixes; off by default so a background
run never rewrites a file someone is still editing). The gate writes ``paper_gate_report.md`` and
copies the PDF to ``deliver_as`` only when it passes, as when run by hand. A failure, and the first
pass after a failure, show a Windows notification. One watcher per machine (lock file). Meant to be
started at logon by Task Scheduler; ``--once`` checks once and exits (for tests and manual use).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True
GATE = Path(__file__).resolve().parent / "paper_gate.py"
CENTER = Path(__file__).resolve().parents[2] / "research-gate" / "scripts" / "command_center.py"
PATTERNS = ("*.tex", "*.bib", "*.sty", "*.cls", "paper_gate*.json", "*.png", "*.svg", "*.jpg")
LOCK = Path(os.environ.get("TEMP", ".")) / "paper_gate_watch.lock"


def discover_papers(vault: Path | None, explicit: list[Path]) -> list[Path]:
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        try:
            rp = p.resolve()
        except OSError:
            return
        if (rp / "paper_gate.json").is_file() and rp not in seen:
            seen.add(rp)
            found.append(rp)

    for p in explicit:
        _add(p)
    if vault is None:
        return found
    reg = vault / "知识库" / "_数据" / "项目.json"
    if not reg.is_file():
        return found
    try:
        projects = json.loads(reg.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return found
    if not isinstance(projects, dict):
        return found
    for cfg in projects.values():
        if not isinstance(cfg, dict):
            continue
        root = (vault / cfg["root"]) if isinstance(cfg.get("root"), str) and cfg["root"].strip() else None
        raw_dirs: list[str] = []
        if isinstance(cfg.get("paper_dirs"), list):
            raw_dirs.extend(d for d in cfg["paper_dirs"] if isinstance(d, str) and d.strip())
        if isinstance(cfg.get("paper_dir"), str) and cfg["paper_dir"].strip():
            raw_dirs.append(cfg["paper_dir"])
        if root is not None:
            raw_dirs.append(str(root))
        for raw in raw_dirs:
            cand = Path(raw)
            if not cand.is_absolute():
                cand = (vault / cand) if (vault / cand).exists() else ((root / cand) if root is not None else (vault / cand))
            _add(cand)
        lib = cfg.get("library")
        if isinstance(lib, str) and lib.strip():
            drafts = vault / lib / "论文草稿"
            if drafts.is_dir():
                for latex_dir in sorted(drafts.glob("*/latex")):
                    _add(latex_dir)
    return found


def snapshot(paper: Path) -> dict[str, float]:
    out = {}
    for pat in PATTERNS:
        for p in paper.rglob(pat):
            if "autofix" in p.parts[-2].lower() or any(part.startswith(".") for part in p.relative_to(paper).parts):
                continue
            try:
                out[str(p)] = p.stat().st_mtime
            except OSError:
                pass
    return out


def notify(title: str, body: str) -> None:
    if os.name != "nt" or os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return
    esc = lambda s: s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")
    ps = ("[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
          "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
          f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{esc(title)}</text><text>{esc(body)}</text></binding></visual></toast>');"
          "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
          "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))")
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, timeout=30, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        pass


def configs(paper: Path) -> list[Path]:
    """paper_gate.json first, then any variant such as paper_gate_zh.json (one build per config)."""
    return sorted(paper.glob("paper_gate*.json"), key=lambda p: (p.name != "paper_gate.json", p.name))


def _affected_configs(paper: Path, changed_paths: set[str]) -> list[Path]:
    all_cfgs = configs(paper) or [paper / "paper_gate.json"]
    if not changed_paths or len(all_cfgs) <= 1:
        return all_cfgs
    zh_only = True
    en_only = True
    for raw in changed_paths:
        p = Path(raw)
        try:
            parts = [part.lower() for part in p.relative_to(paper).parts]
        except ValueError:
            parts = [part.lower() for part in p.parts]
        stem = p.stem.lower()
        is_zh = any("sections_zh" in part or part.endswith("_zh") for part in parts) or stem.endswith("_zh")
        is_en = any("sections_en" in part or part.endswith("_en") for part in parts) or stem.endswith("_en") or stem in ("main_en", "main_arxiv_en", "paper_gate")
        if is_zh and not is_en:
            en_only = False
        elif is_en and not is_zh:
            zh_only = False
        else:
            return all_cfgs
    if zh_only and not en_only:
        sub = [c for c in all_cfgs if "_zh" in c.stem.lower()]
        return sub or all_cfgs
    if en_only and not zh_only:
        sub = [c for c in all_cfgs if "_zh" not in c.stem.lower()]
        return sub or all_cfgs
    return all_cfgs


def run_gate(paper: Path, fix: bool, runner=subprocess.run, target_configs: list[Path] | None = None) -> tuple[bool, str]:
    cfgs = target_configs or configs(paper) or [paper / "paper_gate.json"]
    multi = len(cfgs) > 1

    def _run_one(cfg: Path) -> tuple[bool, str]:
        cmd = [sys.executable.replace("pythonw.exe", "python.exe"), "-E", "-s", "-X", "utf8", "-B", str(GATE), str(paper),
               "--compile", "--config", str(cfg)]
        if fix:
            cmd.append("--fix")
        p = runner(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        head = next((l for l in (p.stdout or "").splitlines() if l.startswith("errors ")), f"rc={p.returncode}")
        label = f"{cfg.stem}: {head}" if multi else head
        return p.returncode == 0, label

    def _distinct_stems(items: list[Path]) -> bool:
        stems: list[str] = []
        for cfg_p in items:
            try:
                mt = json.loads(cfg_p.read_text(encoding="utf-8-sig")).get("main_tex", cfg_p.stem)
            except (OSError, ValueError):
                mt = cfg_p.stem
            stems.append(Path(str(mt)).stem.lower() if os.name == "nt" else Path(str(mt)).stem)
        return len(set(stems)) == len(stems)

    if multi and runner is subprocess.run and _distinct_stems(cfgs):
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(cfgs))) as pool:
            outcomes = list(pool.map(_run_one, cfgs))
    else:
        outcomes = [_run_one(cfg) for cfg in cfgs]
    ok_all = all(ok for ok, _ in outcomes)
    heads = [head for _, head in outcomes]
    return ok_all, "；".join(heads)


class Watcher:
    def __init__(self, papers: list[Path], quiet: float, fix: bool, runner=subprocess.run, notifier=notify,
                 vault: Path | None = None, refresh_dashboard: bool = True):
        self.explicit = list(papers)
        self.vault = vault
        self.refresh_dashboard = refresh_dashboard
        self.papers = discover_papers(vault, self.explicit) if vault is not None else list(papers)
        self.quiet, self.fix, self.runner, self.notifier = quiet, fix, runner, notifier
        self.seen = {p: snapshot(p) for p in self.papers}
        self.changed_at: dict[Path, float] = {}
        self.changed_files: dict[Path, set[str]] = {}
        self.last_ok: dict[Path, bool] = {}

    def tick(self, now: float) -> list[tuple[Path, bool, str]]:
        if self.vault is not None:
            for p in discover_papers(self.vault, self.explicit):
                if p not in self.seen:
                    self.papers.append(p)
                    self.seen[p] = snapshot(p)
        results = []
        for paper in self.papers:
            snap = snapshot(paper)
            if snap != self.seen[paper]:
                diff_paths = {k for k in set(snap) | set(self.seen[paper]) if snap.get(k) != self.seen[paper].get(k)}
                self.changed_files.setdefault(paper, set()).update(diff_paths)
                self.seen[paper] = snap
                self.changed_at[paper] = now
            if paper in self.changed_at and now - self.changed_at[paper] >= self.quiet:
                del self.changed_at[paper]
                dirty = self.changed_files.pop(paper, set())
                cfgs = _affected_configs(paper, dirty)
                ok, head = run_gate(paper, self.fix, self.runner, target_configs=cfgs)
                after_snap = snapshot(paper)
                if not self.fix and after_snap != snap:
                    mid_dirty = {k for k in set(after_snap) | set(snap) if after_snap.get(k) != snap.get(k)}
                    self.changed_files.setdefault(paper, set()).update(mid_dirty)
                    self.changed_at[paper] = now
                self.seen[paper] = after_snap  # the gate's own writes are not a new edit
                if not ok:
                    self.notifier(f"论文门禁未通过：{paper.name}", f"{head}。详情见 paper_gate_report.md")
                elif self.last_ok.get(paper) is False:
                    self.notifier(f"论文门禁恢复通过：{paper.name}", head)
                self.last_ok[paper] = ok
                if self.vault is not None and self.refresh_dashboard and CENTER.is_file():
                    py = sys.executable.replace("pythonw.exe", "python.exe")
                    self.runner([py, "-E", "-s", "-X", "utf8", "-B", str(CENTER), "--vault", str(self.vault)],
                                capture_output=True, text=True, check=False,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                results.append((paper, ok, head))
        return results


def watchexec_command(papers: list[Path], *, quiet: float, fix: bool, vault: Path | None = None) -> list[str] | None:
    """Build an event-driven watchexec command when watchexec is installed (replaces polling)."""
    exe = shutil.which("watchexec")
    if not exe or not papers:
        return None
    py = sys.executable.replace("pythonw.exe", "python.exe")
    cmd = [
        exe, "--postpone", "--debounce", f"{max(1, int(quiet))}s",
        "-e", "tex,bib,sty,cls,json,png,svg,jpg",
    ]
    for p in papers:
        cmd.extend(["-w", str(p)])
    inner = [py, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()), "--once"]
    if fix:
        inner.append("--fix")
    if vault is not None:
        inner.extend(["--vault", str(vault)])
    else:
        inner.extend(str(p) for p in papers)
    return [*cmd, "--", *inner]


def _watch_script_mtimes() -> dict[str, int]:
    snap: dict[str, int] = {}
    for p in (Path(__file__).resolve(), GATE, GATE.with_name("paper_gate_checks.py"), CENTER):
        try:
            snap[str(p)] = p.stat().st_mtime_ns
        except OSError:
            snap[str(p)] = 0
    return snap


def _spawn_self(argv: list[str] | None) -> None:
    cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if os.name == "nt":
        kw["creationflags"] = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def _changed_paths_from_env(extra: list[str] | None = None) -> set[Path]:
    raw_items: list[str] = list(extra or [])
    for key in (
        "WATCHEXEC_WRITTEN_PATH",
        "WATCHEXEC_CREATED_PATH",
        "WATCHEXEC_REMOVED_PATH",
        "WATCHEXEC_RENAMED_PATH",
    ):
        val = os.environ.get(key, "").strip()
        if not val:
            continue
        for part in val.split(os.pathsep):
            if part.strip():
                raw_items.append(part.strip())
    common = os.environ.get("WATCHEXEC_COMMON_PATH", "").strip()
    out: set[Path] = set()
    for item in raw_items:
        p = Path(item)
        if not p.is_absolute() and common:
            p = Path(common) / p
        try:
            out.add(p.expanduser().resolve())
        except OSError:
            out.add(p)
    return out


def _plan_once_runs(papers: list[Path], changed: set[Path]) -> list[tuple[Path, list[Path] | None]]:
    """Map changed file paths onto only the affected paper directories and language configs."""
    if not changed:
        return [(p, None) for p in papers]
    plan: list[tuple[Path, list[Path] | None]] = []
    for p in papers:
        p_res = p.resolve()
        dirty: set[str] = set()
        for cp in changed:
            try:
                cp.relative_to(p_res)
            except ValueError:
                continue
            dirty.add(str(cp))
        if dirty:
            plan.append((p, _affected_configs(p, dirty)))
    return plan or [(p, None) for p in papers]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("papers", type=Path, nargs="*")
    ap.add_argument("--vault", type=Path, default=None, help="Obsidian vault root to auto-discover papers from 项目.json")
    ap.add_argument("--list", action="store_true", help="print discovered paper directories and exit")
    ap.add_argument("--quiet", type=float, default=30)
    ap.add_argument("--interval", type=float, default=5)
    ap.add_argument("--fix", action="store_true")
    ap.add_argument("--once", action="store_true", help="run the gate on affected papers once and exit")
    ap.add_argument("--changed-files", nargs="*", default=[], help="optional changed file paths to scope --once incrementally")
    ap.add_argument("--poll", action="store_true", help="force built-in polling loop even when watchexec is installed")
    a = ap.parse_args(argv)
    papers = discover_papers(a.vault, a.papers)
    if a.list:
        for p in papers:
            print(p)
        return 0
    if a.once:
        if a.papers and len(papers) < len(a.papers):
            return 1
        all_ok = True
        changed = _changed_paths_from_env(a.changed_files)
        for p, cfgs in _plan_once_runs(papers, changed):
            ok, head = run_gate(p, a.fix, target_configs=cfgs)
            print(p.name, ok, head)
            all_ok &= ok
        if a.vault is not None and CENTER.is_file():
            py = sys.executable.replace("pythonw.exe", "python.exe")
            subprocess.run([py, "-E", "-s", "-X", "utf8", "-B", str(CENTER), "--vault", str(a.vault)],
                           capture_output=True, text=True, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return 0 if all_ok else 1
    if not a.poll:
        we_cmd = watchexec_command(papers, quiet=a.quiet, fix=a.fix, vault=a.vault)
        if we_cmd is not None:
            win_kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            return subprocess.run(we_cmd, check=False, **win_kw).returncode
    try:
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:  # stale lock from a crash: take it over if its process is gone
            raw_pid = LOCK.read_text().strip()
            pid = int(raw_pid or 0)
            if pid <= 0:
                alive = (time.time() - LOCK.stat().st_mtime) < 2.0
            elif os.name == "nt":
                out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True,
                                     encoding="mbcs", errors="replace",
                                     creationflags=subprocess.CREATE_NO_WINDOW).stdout
                alive = str(pid) in (out or "")  # tasklist speaks the console code page (GBK here)
            else:
                try:
                    os.kill(pid, 0)
                    alive = True
                except ProcessLookupError:
                    alive = False
                except PermissionError:
                    alive = True
        except (OSError, ValueError, LookupError):
            alive = False
        if alive:
            return 0
        LOCK.unlink(missing_ok=True)
        fd = os.open(LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    boot_mtimes = _watch_script_mtimes()
    reload_needed = False
    try:
        w = Watcher(papers, a.quiet, a.fix, vault=a.vault)
        while True:
            w.tick(time.time())
            if _watch_script_mtimes() != boot_mtimes:
                reload_needed = True
                break
            time.sleep(a.interval)
    finally:
        LOCK.unlink(missing_ok=True)
    if reload_needed:
        _spawn_self(argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
