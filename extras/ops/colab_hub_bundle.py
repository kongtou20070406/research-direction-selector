"""Bundle staging, input-drift SHA-256, log extraction, and pool-session helpers for colab_hub."""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import ops_common  # noqa: E402

CU_RATES = {
    "H100": 15.0, "A100": 8.5, "G4": 5.5, "L4": 3.5, "T4": 1.5,
    "CPU_HIGHMEM": 0.5, "CPU": 0.1, "LOCAL": 0.0,
}

DEFAULT_MAX_PACK_MB = 50.0
_PACK_IGNORE_DIRS = {"__pycache__", ".git", ".pytest_cache", ".mypy_cache"}

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_RICH_BOX_RE = re.compile(r"[\u2500-\u257f]+")

_EXC_LINE_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Interrupt|Fault)"
    r"|AssertionError|SystemExit|KeyError|IndexError|TypeError|ValueError"
    r"|RuntimeError|OSError|ImportError)(?:\s*:.*)?$"
)
_ERR_HINT_RE = re.compile(
    r"cuda out of memory|sha-?256 mismatch|400 bad request|403 forbidden|404 not found"
    r"|\b(?:fatal|error):\s|segmentation fault|\bkilled\b",
    re.I,
)
_LOG_NOISE_RE = re.compile(
    r"^(?:\[SALVAGED\]|\[colab_runner\]\s*(?:remote worker exited\b|Artifact recovery failed|Stop failed|Remote cleanup failed|Poll command failed)"
    r"|\[colab\]\s*(?:A new version of Colab CLI|Run 'colab update'|To silence this check)"
    r"|\[pool\]\s*Switched Colab account\b"
    r"|Traceback \(most recent call last\):|File \".*\", line \d+|During handling of the above exception"
    r"|The above exception was the direct cause|[~^]+$)"
)
_INFRA_NOTE_RE = re.compile(
    r"^(?:exceeded max_wait_sec|dependency\s+\S+|lease forcibly released|cancelled\b"
    r"|allocation failed|worker timed out|cannot start runner|cannot launch\b"
    r"|runner exited unexpectedly|remote session vanished|detached\b|reattach(?:ing|ed)\b|local watcher lost)",
    re.I,
)
_DETACH_NOTE_TOKENS = (
    "awaiting reattach",
    "awaiting remote probe",
    "awaiting artifact recovery",
    "local watcher lost",
)


def _to_wsl_path(path: Path) -> str:
    value = path.as_posix()
    return f"/mnt/{value[0].lower()}/{value[3:]}" if re.match(r"^[A-Za-z]:/", value) else value


def _shell_path(path):
    return _to_wsl_path(path) if os.name == "nt" and not os.environ.get("COLAB_HUB_BASH") else path.as_posix()


def _serialize_extra_pack(raw, repo):
    if not raw:
        return ""
    out = []
    for piece in raw.split(","):
        item = piece.strip()
        if not item:
            continue
        if "::" in item:
            src_s, dest_s = item.split("::", 1)
        elif ":" in item and not (len(item) >= 2 and item[1] == ":" and item.count(":") == 1):
            src_s, dest_s = item.rsplit(":", 1)
        else:
            src_s, dest_s = item, Path(item).name
        src_p = Path(src_s.strip()).expanduser()
        src_p = src_p.resolve() if src_p.is_absolute() else (repo / src_p).resolve()
        if not src_p.exists():
            raise ValueError(f"--extra-pack source not found: {src_s}")
        dest_rel = Path(dest_s.strip())
        if dest_rel.anchor or ".." in dest_rel.parts or not str(dest_rel).strip():
            raise ValueError(f"invalid --extra-pack destination: {dest_s}")
        out.append(f"{src_p}::{dest_rel.as_posix()}")
    return ",".join(out)


def _shell_extra_pack(serialized):
    if not serialized:
        return ""
    parts = []
    for item in serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        parts.append(f"{_shell_path(Path(src_s))}::{dest_s}")
    return ",".join(parts)


def _estimate(args, hub_dir):
    gpu = args.gpu.strip().upper()
    if gpu not in CU_RATES:
        raise ValueError(f"unknown --gpu tier: {args.gpu}")
    if args.hours < 0 or args.jobs <= 0:
        raise ValueError("--hours must be non-negative and --jobs positive")
    rate = CU_RATES[gpu]
    per_job = round(rate * args.hours, 2)
    total_est = round(per_job * args.jobs, 2)
    total_bal = None
    cache = hub_dir / "pool_cache.json"
    if cache.is_file():
        try:
            pool = json.loads(cache.read_text(encoding="utf-8"))
            bals = [float(a["balance"]) for a in pool.get("accounts") or [] if a.get("balance") is not None]
            if bals:
                total_bal = round(sum(bals), 2)
        except (OSError, ValueError):
            pass
    pct = round(100.0 * total_est / total_bal, 2) if (total_bal and total_bal > 0) else None
    payload = {
        "gpu": gpu, "cu_per_hour": rate, "hours": args.hours, "jobs": args.jobs,
        "per_job_cu": per_job, "total_cu": total_est, "pool_balance_cu": total_bal, "pct_of_balance": pct,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        bal_str = f" / balance {total_bal:.2f} CU ({pct:.1f}%)" if total_bal is not None and pct is not None else ""
        print(f"ESTIMATE {args.jobs}x {gpu} @ {args.hours:g}h (~{rate:g} CU/h) = {total_est:.2f} CU{bal_str}")
    return 0


def _strip_ansi(text: str | None) -> str:
    return _ANSI_ESCAPE_RE.sub("", text or "")


def _clean_cli_text(text: str | None) -> str:
    return " ".join(_RICH_BOX_RE.sub(" ", _strip_ansi(text)).split())


def _timestamp_age_sec(raw_ts: str | None, *, now_ts: float | None = None) -> float | None:
    s = str(raw_ts or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        ts_epoch = dt.timestamp()
    except (ValueError, OSError, OverflowError):
        return None
    ref = time.time() if now_ts is None else float(now_ts)
    return max(0.0, ref - ts_epoch)


def _job_age_sec(job, *, now_ts: float | None = None) -> float:
    keys = set(job.keys())
    raw = (job["started_at"] if "started_at" in keys and job["started_at"] else None) or (
        job["created_at"] if "created_at" in keys else None
    )
    age = _timestamp_age_sec(raw, now_ts=now_ts)
    return 0.0 if age is None else age


def _extract_pool_sessions(entries) -> set[str]:
    names: set[str] = set()
    if isinstance(entries, list):
        for item in entries:
            if isinstance(item, str) and item.strip():
                names.add(item.strip())
            elif isinstance(item, dict):
                val = str(item.get("name") or item.get("session") or "").strip()
                if val:
                    names.add(val)
    elif isinstance(entries, dict):
        for k, v in entries.items():
            if isinstance(v, list):
                names.update(_extract_pool_sessions(v))
            elif isinstance(v, dict):
                val = str(v.get("name") or v.get("session") or k or "").strip()
                if val:
                    names.add(val)
    return names


def _pool_inspection_complete(pool: dict | None, account: str | None = None) -> bool:
    if not isinstance(pool, dict):
        return False
    si = pool.get("server_inspection")
    if not isinstance(si, dict) or si.get("complete") is not True:
        return False
    errs = si.get("errors")
    if isinstance(errs, dict) and account and account in errs:
        return False
    inspected_accounts = si.get("accounts")
    if isinstance(inspected_accounts, list) and inspected_accounts and account:
        if account not in inspected_accounts:
            return False
    return True


def _session_absent_from_complete_pool(pool: dict | None, session: str | None, account: str | None = None) -> bool:
    sess = str(session or "").strip()
    if not sess or not _pool_inspection_complete(pool, account):
        return False
    if sess in _extract_pool_sessions(pool.get("vanished")):
        return True
    live_sessions = _extract_pool_sessions(pool.get("sessions")) | _extract_pool_sessions(pool.get("server"))
    return sess not in live_sessions


def _session_missing(result) -> bool:
    flat = _clean_cli_text(f"{result.stderr or ''}\n{result.stdout or ''}")
    return bool(result.returncode and re.search(
        r"(?:session|runtime|assignment)\b.{0,160}?\b(?:not found|not in (?:the )?pool|does not exist"
        r"|no longer exists|vanished|unknown|expired|unallocated)\b"
        r"|(?:unknown|no such|no active|missing) (?:colab )?(?:session|runtime|assignment)",
        flat, re.I,
    ))


def _salvaged(job) -> int:
    salvage_dir = Path(job["out_dir"]) / "_salvaged"
    if not salvage_dir.is_dir():
        return 0
    return sum(
        1 for p in salvage_dir.rglob("*")
        if p.is_file() and p.stat().st_size > 0
        and p.name.lower() != "run.log" and p.suffix.lower() != ".log"
    )


def _extract_error_from_log(log_path: Path, rc: int, *, prefix: str = "runner") -> str:
    if rc == 0:
        return f"{prefix} exited 0"
    try:
        with log_path.open("rb") as fh:
            size = fh.seek(0, os.SEEK_END)
            fh.seek(max(0, size - 65536))
            raw = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return f"{prefix} exited {rc}"
    cleaned = []
    runner_msgs = []
    for line in raw.splitlines():
        s = _strip_ansi(line).strip()
        if not s:
            continue
        if s.startswith("[worker]"):
            s = s[len("[worker]"):].strip()
        if not s or _LOG_NOISE_RE.search(s):
            continue
        if s.startswith("[colab_runner]"):
            msg = s[len("[colab_runner]"):].strip()
            if msg:
                runner_msgs.append(msg)
            continue
        cleaned.append(s)
    chosen = ""
    for line in reversed(cleaned):
        if _EXC_LINE_RE.match(line) or _ERR_HINT_RE.search(line):
            chosen = line
            break
    if not chosen and runner_msgs:
        chosen = runner_msgs[-1]
    if not chosen and cleaned:
        chosen = cleaned[-1]
    if not chosen:
        return f"{prefix} exited {rc}"
    summary = " ".join(chosen.split())[:220]
    return f"exit {rc}: {summary}"


def _root_error_signature(note: str) -> str:
    text = " ".join(str(note or "").split()).strip()
    if not text:
        return ""
    text = re.sub(r"^(?:exit\s+\d+|(?:runner|local)\s+exited\s+\d+)\s*:\s*", "", text, flags=re.I).strip()
    if not text or _INFRA_NOTE_RE.search(text):
        return ""
    text = re.sub(r"0x[0-9a-fA-F]+", "0xADDR", text)
    text = re.sub(r"\bjob_\d{8}_\d{6}_[0-9a-fA-F]{6}\b", "job_ID", text)
    return text


def _walk_size_bytes(path: Path, label_prefix: str, items: list[tuple[int, str]], seen: set[Path]):
    try:
        resolved = path.resolve()
    except OSError:
        return 0
    if path.is_symlink() or not path.exists():
        return 0
    if path.is_file():
        if resolved in seen:
            return 0
        seen.add(resolved)
        sz = path.stat().st_size
        items.append((sz, label_prefix))
        return sz
    total = 0
    for cur_root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if d not in _PACK_IGNORE_DIRS and not (Path(cur_root) / d).is_symlink()]
        for fname in files:
            if fname.endswith(".pyc"):
                continue
            fp = Path(cur_root) / fname
            if fp.is_symlink():
                continue
            try:
                rfp = fp.resolve()
                if rfp in seen:
                    continue
                seen.add(rfp)
                sz = fp.stat().st_size
            except OSError:
                continue
            total += sz
            rel = fp.relative_to(path).as_posix()
            items.append((sz, f"{label_prefix}/{rel}"))
    return total


def _estimate_pack_bytes(repo: Path, pack: str, extra_pack_serialized: str, data_files: str) -> tuple[int, list[tuple[int, str]]]:
    total = 0
    items: list[tuple[int, str]] = []
    seen: set[Path] = set()
    for part in (pack or "").split(","):
        part = part.strip()
        if not part:
            continue
        entries = [part] if (repo / part).exists() else part.split()
        for entry in entries:
            rel = Path(entry)
            if rel.anchor or ".." in rel.parts:
                continue
            src = repo / rel
            if src.exists():
                total += _walk_size_bytes(src, rel.as_posix(), items, seen)
    for item in (extra_pack_serialized or "").split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        if src_p.exists():
            total += _walk_size_bytes(src_p, dest_s, items, seen)
    for item in (data_files or "").split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        if rel.anchor or ".." in rel.parts:
            continue
        src = repo / rel
        if src.is_file():
            total += _walk_size_bytes(src, f"data/{rel.name}", items, seen)
    items.sort(key=lambda pair: pair[0], reverse=True)
    return total, items[:3]


def _stage_extra_pack(stage: Path, extra_pack_serialized: str):
    if not extra_pack_serialized:
        return
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".git", ".pytest_cache", ".mypy_cache")
    for item in extra_pack_serialized.split(","):
        item = item.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s)
        dst = stage / Path(dest_s)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src_p.is_dir():
            shutil.copytree(src_p, dst, dirs_exist_ok=True, ignore=ignore)
        else:
            shutil.copy2(src_p, dst)


def _stage_data_files(repo: Path, stage: Path, data_files: str):
    if not data_files:
        return
    (stage / "data").mkdir(exist_ok=True)
    for item in data_files.split(","):
        item = item.strip()
        if not item:
            continue
        rel = Path(item)
        src = (repo / rel).resolve()
        if rel.anchor or ".." in rel.parts or not src.is_relative_to(repo) or not src.is_file():
            raise ValueError(f"data file must be a repo-relative file: {item}")
        dst = stage / "data" / rel.name
        if dst.exists() and rel != Path("data") / rel.name:
            raise ValueError(f"duplicate packed data basename: {rel.name}")
        shutil.copy2(src, dst)


def _run_preflight_smoke(
    script: str, repo: Path, pack: str, extra_pack_serialized: str, data_files: str,
    smoke_args: list[str], *, expect_ckpt: bool, expect_json: bool,
):
    guard = runpy.run_path(str(ops_common.GATE_SCRIPTS / "torch_guard.py"))
    if not extra_pack_serialized and not data_files:
        return guard["run_isolated_smoke"](
            script, repo_root=repo, pack_paths=[pack], smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
        )
    with tempfile.TemporaryDirectory() as tmp:
        stage, out_dir = Path(tmp) / "stage", Path(tmp) / "smoke_out"
        stage.mkdir()
        out_dir.mkdir()
        guard["_copy_pack"](repo, stage, [pack])
        _stage_extra_pack(stage, extra_pack_serialized)
        _stage_data_files(repo, stage, data_files)
        entry = (stage / script).resolve()
        if not entry.is_relative_to(stage.resolve()) or not entry.is_file():
            raise FileNotFoundError(f"entry script not in packed stage: {script}")
        return guard["_run_smoke"](
            entry, stage, out_dir, isolated=True, smoke_args=smoke_args,
            expect_ckpt=expect_ckpt, expect_json=expect_json,
            python_exe=sys.executable, timeout=300,
        )


def _append_train_out_extra_pack(extra_pack_serialized: str, dep_out_dir: Path, job_out_dir: Path) -> str:
    if not dep_out_dir.is_dir():
        return extra_pack_serialized
    existing_items = [p.strip() for p in (extra_pack_serialized or "").split(",") if p.strip()]
    existing_dests = {p.split("::", 1)[1].strip("/") for p in existing_items if "::" in p}
    if "train_out" in existing_dests:
        return extra_pack_serialized
    dep_res = dep_out_dir.resolve()
    job_res = job_out_dir.resolve()
    skip_names = {"_salvaged", "_checkpoints", "run.log"}
    added = []
    for child in sorted(dep_res.iterdir()):
        if child.name in skip_names or child.is_symlink():
            continue
        child_res = child.resolve()
        if job_res == child_res or job_res.is_relative_to(child_res):
            continue
        added.append(f"{child_res}::train_out/{child.name}")
    return ",".join([*existing_items, *added])


def _compute_inputs_sha256(repo: Path, script: str, pack: str, extra_pack_serialized: str = "", data_files: str = "") -> str:
    h = hashlib.sha256()
    seen: set[Path] = set()
    entries: list[tuple[str, Path]] = []

    def _add_path(label: str, path: Path) -> None:
        try:
            rp = path.resolve()
        except OSError:
            return
        if not rp.exists():
            entries.append((f"MISSING:{label}", rp))
            return
        if rp.is_file():
            if rp not in seen:
                seen.add(rp)
                entries.append((label, rp))
        elif rp.is_dir():
            for child in sorted(rp.rglob("*")):
                if any(part in _PACK_IGNORE_DIRS for part in child.parts) or child.suffix == ".pyc":
                    continue
                if child.is_file():
                    rc = child.resolve()
                    if rc not in seen:
                        seen.add(rc)
                        rel = child.relative_to(rp).as_posix()
                        entries.append((f"{label}/{rel}", rc))

    if script:
        _add_path(f"script:{script}", repo / script)
    for raw in (pack or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"pack:{item}", repo / item)
    for raw in (extra_pack_serialized or "").split(","):
        item = raw.strip()
        if not item:
            continue
        src_s, dest_s = item.split("::", 1) if "::" in item else (item, Path(item).name)
        src_p = Path(src_s.strip())
        if not src_p.is_absolute():
            src_p = repo / src_p
        _add_path(f"extra:{dest_s}", src_p)
    for raw in (data_files or "").split(","):
        item = raw.strip()
        if item:
            _add_path(f"data:{item}", repo / item)

    for label, path in sorted(entries, key=lambda kv: kv[0]):
        h.update(label.encode("utf-8"))
        h.update(b"\0")
        if not label.startswith("MISSING:") and path.is_file():
            try:
                h.update(path.read_bytes())
            except OSError:
                h.update(b"<UNREADABLE>")
        h.update(b"\0")
    return h.hexdigest()


def _check_launch_input_drift(job) -> str:
    """Verify current workspace script/packed inputs match submit-time smoke-verified SHA-256."""
    keys = set(job.keys())
    expected_inputs = str(job["inputs_sha256"] or "") if "inputs_sha256" in keys else ""
    expected_script = str(job["script_sha256"] or "") if "script_sha256" in keys else ""
    if not expected_inputs and not expected_script:
        return ""
    repo = Path(job["repo_root"])
    script = str(job["script"] or "")
    if not script:
        return ""
    script_path = (repo / script).resolve()
    if not script_path.is_file():
        return f"input drift detected before launch: script missing ({script})"
    if expected_script:
        actual_script = hashlib.sha256(script_path.read_bytes()).hexdigest()
        if actual_script != expected_script:
            return (
                f"input drift detected since submit/smoke for {script}: "
                f"expected sha256={expected_script[:12]}, got {actual_script[:12]}; resubmit after verifying"
            )
    if expected_inputs:
        actual_inputs = _compute_inputs_sha256(
            repo, script, str(job["pack"] or ""),
            str(job["extra_pack"] or "") if "extra_pack" in keys else "",
            str(job["data_files"] or ""),
        )
        if actual_inputs != expected_inputs:
            return (
                f"packed input drift detected since submit/smoke for {script}: "
                f"expected bundle sha256={expected_inputs[:12]}, got {actual_inputs[:12]}; resubmit after verifying"
            )
    return ""
