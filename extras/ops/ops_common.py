"""Shared personal-ops helpers for extras/ops/ and optional callers.

Single source of truth for:
- Windows Toast notifications (``notify_windows``)
- Local NVIDIA GPU queries via ``nvidia-smi`` (``probe_local_gpu``)
- Proofline zero-GPU profiler discovery/loading (``candidate_proofline_roots``, ``load_proofline``)
- Atomic file writes, advisory locks, and process-liveness checks
"""

from __future__ import annotations

from contextlib import contextmanager
import errno
import importlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

sys.dont_write_bytecode = True

OPS_DIR = Path(__file__).resolve().parent
REPO_ROOT = OPS_DIR.parents[1]
ROOT_SCRIPTS = REPO_ROOT / "scripts"
GATE_SCRIPTS = REPO_ROOT / "skills" / "research-gate" / "scripts"
WIN_NO_WINDOW = {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)} if os.name == "nt" else {}


def load_rds_profile():
    """Import scripts/rds_profile.py through sys.modules so monkeypatches stay shared."""
    scripts_str = str(ROOT_SCRIPTS)
    if scripts_str not in sys.path:
        sys.path.insert(0, scripts_str)
    return importlib.import_module("rds_profile")


def load_module(path: Path, name: str):
    """Load a Python module from an explicit file path."""
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module {name!r} from {path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def resolve_ops_or_gate(name: str) -> Path | None:
    """Locate ``<name>.py`` in extras/ops/ first, falling back to skills/research-gate/scripts/."""
    for folder in (OPS_DIR, GATE_SCRIPTS):
        cand = folder / f"{name}.py"
        if cand.is_file():
            return cand
    return None


def write_atomic(path: Path, content: str) -> None:
    """Atomically write UTF-8 text via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        staged.write_text(content, encoding="utf-8")
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def _xml_escape(text: object) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("'", "''")


def notify_windows(
    title: str,
    body: str,
    *,
    blocking: bool = True,
    timeout: int = 15,
    skip_in_pytest: bool = False,
) -> bool:
    """Best-effort Windows Toast notification (strictly opt-in via RDS_TOAST_NOTIFY=1)."""
    if os.name != "nt" or sys.platform != "win32":
        return False
    if skip_in_pytest and os.environ.get("PYTEST_CURRENT_TEST"):
        return False
    if os.environ.get("RDS_TOAST_NOTIFY", "").strip() != "1":
        return False
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null;"
        "$x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>{_xml_escape(title)}</text><text>{_xml_escape(body)}</text></binding></visual></toast>');"
        "$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe';"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($x))"
    )
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps]
    if blocking:
        try:
            subprocess.run(cmd, capture_output=True, timeout=timeout, check=False, **WIN_NO_WINDOW)
            return True
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            **WIN_NO_WINDOW,
        )
        return True
    except OSError:
        return False


def probe_local_gpu(*, fixture_env: str = "COLAB_HUB_LOCAL_GPU_JSON_FILE", runner=None) -> dict | None:
    """Query live local NVIDIA GPU metrics to guard against OOM, overheat, or untracked jobs."""
    if fixture_env and (fixture := os.environ.get(fixture_env)):
        raw = Path(fixture).read_text(encoding="utf-8-sig").strip()
        return json.loads(raw) if raw and raw != "null" else None
    run_fn = subprocess.run if runner is None else runner
    extra = WIN_NO_WINDOW if (os.name == "nt" and (runner is None or runner is subprocess.run)) else {}
    query = [
        "nvidia-smi",
        "--query-gpu=name,utilization.gpu,utilization.memory,memory.used,memory.free,memory.total,temperature.gpu",
        "--format=csv,noheader,nounits",
    ]
    try:
        res = run_fn(query, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, check=False, **extra)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if res.returncode != 0 or not (res.stdout or "").strip():
        return None
    parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
    if len(parts) < 7:
        return None
    try:
        return {
            "name": parts[0],
            "gpu_util": float(parts[1]),
            "mem_util": float(parts[2]),
            "mem_used_mib": float(parts[3]),
            "free_mib": float(parts[4]),
            "mem_total_mib": float(parts[5]),
            "temp_c": float(parts[6]),
        }
    except ValueError:
        return None


def candidate_proofline_roots(repo_root: Path | None = None) -> tuple[list[Path], bool]:
    """Return (candidate_roots, is_explicit) for discovering an optional Proofline checkout."""
    profile_root = ""
    try:
        profile_root = load_rds_profile().profile_str("proofline_root", "")
    except (ImportError, OSError, ValueError):
        profile_root = ""
    explicit = (
        os.environ.get("RDS_PROOFLINE_ROOT")
        or os.environ.get("PROOFLINE_ROOT")
        or profile_root
    ).strip()
    if explicit:
        if explicit.lower() in {"0", "false", "none", "off"}:
            return [], True
        cand = Path(explicit).expanduser()
        if cand.name == "proofline" and (cand / "__init__.py").is_file():
            cand = cand.parent
        return [cand], True
    roots: list[Path] = []
    for base in (REPO_ROOT, repo_root):
        if base is None:
            continue
        try:
            parent = Path(base).expanduser().resolve().parent
        except OSError:
            continue
        for sibling in ("proofline-v3", "proofline"):
            sib = parent / sibling
            if (sib / "proofline" / "__init__.py").is_file() and sib not in roots:
                roots.append(sib)
    return roots, False


def _evict_proofline_modules() -> None:
    for mod_name in [k for k in sys.modules if k == "proofline" or k.startswith("proofline.")]:
        sys.modules.pop(mod_name, None)


def _probe_proofline_module(mod) -> bool:
    """Verify lazy proofline exports (and any required C++ _native backend) actually load."""
    try:
        has_presets = hasattr(mod, "GPU_PRESETS")
        has_parse = hasattr(mod, "parse_device_spec")
        return bool(has_presets or has_parse)
    except (ImportError, OSError, RuntimeError):
        return False


def load_proofline(
    repo_root: Path | None = None,
    *,
    require_torch: bool = False,
    warn_prefix: str = "",
):
    """Import proofline if installed or discoverable via env/profile/sibling checkout."""
    roots, is_explicit = candidate_proofline_roots(repo_root)
    if is_explicit:
        if not roots or not (roots[0] / "proofline" / "__init__.py").is_file():
            if warn_prefix:
                print(f"{warn_prefix}: proofline root unavailable", file=sys.stderr)
            return None
        root_str = str(roots[0])
        if root_str not in sys.path:
            sys.path.insert(0, root_str)

    def _try_import() -> object | None:
        if require_torch:
            importlib.import_module("torch")
        mod = importlib.import_module("proofline")
        if _probe_proofline_module(mod):
            return mod
        _evict_proofline_modules()
        raise ImportError(
            "proofline imported but lazy/native backend failed to initialize "
            "(rebuild native extension, e.g. `pip install -e <proofline_dir>`)"
        )

    try:
        return _try_import()
    except ImportError as first_exc:
        if not is_explicit:
            for cand in roots:
                cand_str = str(cand)
                if cand_str not in sys.path:
                    sys.path.insert(0, cand_str)
                _evict_proofline_modules()
                try:
                    return _try_import()
                except ImportError:
                    continue
        if warn_prefix:
            print(f"{warn_prefix}: {first_exc}", file=sys.stderr)
        return None


def pid_alive(pid) -> bool:
    """Return True if process ``pid`` is currently alive on Windows or POSIX."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        cmd = ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"]
        result = subprocess.run(cmd, capture_output=True, check=True, **WIN_NO_WINDOW)
        return f'","{pid}","'.encode("ascii") in result.stdout
    try:
        child, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        child = 0
    if child:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def file_lock(path: Path, *, wait: bool = False):
    """Hold an OS advisory file lock until close, including after process death."""
    with path.open("a+b") as file:
        acquired = False
        while not acquired:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN}:
                    raise
                if not wait:
                    yield False
                    return
                time.sleep(0.2)
        yield True
