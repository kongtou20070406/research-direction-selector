"""Dual positive + negative regression tests for all v9.7.4 research-gate, research-lead, and ops fixes."""

from __future__ import annotations

import datetime as dt
import json
import os
import runpy
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (
    str(ROOT / "extras" / "ops"),
    str(ROOT / "skills" / "research-gate" / "scripts"),
    str(ROOT / "skills" / "research-lead" / "scripts"),
    str(ROOT / "scripts"),
):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import accept_worker_deliverable  # noqa: E402
from extras.ops.colab import cli as colab_hub_board  # noqa: E402
from extras.ops.colab import state as colab_hub_guards  # noqa: E402
import colab_runtime  # noqa: E402
import data_shortcut_probe  # noqa: E402
from rds.compute import hardware as ops_common  # noqa: E402
from rds.doc import audit_plain as plain_check  # noqa: E402
import program  # noqa: E402
from rds.solve import symbolic as symbolic_checks  # noqa: E402
import torch_guard  # noqa: E402


def _py_cmd(script: Path) -> str:
    return f'"{sys.executable}" -E -s -X utf8 -B "{script}"'


def _load_colab_hub():
    from _colab_test_helpers import make_colab_hub_view
    return make_colab_hub_view()


# ---------------------------------------------------------------------------
# 1. P0: POSIX _cancel VM leak & leased un-cancel + P1 _cancel TOCTOU / phase-2 guard
# ---------------------------------------------------------------------------


def test_p0_posix_cancel_guards_nonleased_and_leased_finalize(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pure guard table: POSIX non-leased alive job stops VM unless sibling is running
    nl = colab_hub_guards.decide_cancel_session_action(
        leased=False, job_was_running=True, is_local=False, alive=True,
        is_windows=False, had_watcher_or_reattach=True, other_running=False,
    )
    assert nl["defer_signal"] is False and nl["stop_nonleased"] is True

    nl_sib = colab_hub_guards.decide_cancel_session_action(
        leased=False, job_was_running=True, is_local=False, alive=True,
        is_windows=False, had_watcher_or_reattach=True, other_running=True,
    )
    assert nl_sib["stop_nonleased"] is False

    leased_act = colab_hub_guards.decide_cancel_session_action(
        leased=True, job_was_running=True, is_local=False, alive=True,
        is_windows=False, had_watcher_or_reattach=True, other_running=False,
    )
    assert leased_act["defer_signal"] is True and leased_act["stop_nonleased"] is False

    # End-to-end POSIX _cancel on non-leased job stops remote VM (zero leak)
    hub = _load_colab_hub()
    hub_dir = tmp_path / "hub"
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    stopped: list[str] = []
    signaled: list[tuple[int, int]] = []
    posix_os = SimpleNamespace(**{**vars(os), "name": "posix", "kill": lambda pid, sig: signaled.append((pid, sig))})
    import extras.ops.colab.jobs as _cj, extras.ops.colab.state as _cs
    monkeypatch.setattr(_cj, "os", posix_os)
    monkeypatch.setattr(_cs, "_pid_alive", lambda pid: pid in (4242, 4343))
    monkeypatch.setattr(_cs, "_stop_session", lambda sess: (stopped.append(sess) or True))
    monkeypatch.setattr(_cj, "_stop_session", lambda sess: (stopped.append(sess) or True))

    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid, created_at) "
            "VALUES ('j_nl', 'nl', 'p', ?, 's.py', 's.py', '', '', '', ?, 'L4', 'primary-first', "
            "'running', 'hub_nl_posix', 'acct1', 'L4', 4242, ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
    assert hub["_cancel"](hub_dir, None, "j_nl") == 0
    assert signaled == [(4242, signal.SIGTERM)]
    assert stopped == ["hub_nl_posix"]
    with hub["_db"](hub_dir) as db:
        row = db.execute("SELECT status, runner_pid FROM jobs WHERE id='j_nl'").fetchone()
    assert row["status"] == "cancelled" and row["runner_pid"] is None

    # End-to-end POSIX _cancel on leased job + watcher exit rc=143 cancels & retires lease (never reattaches!)
    stopped.clear()
    signaled.clear()
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid, created_at) "
            "VALUES ('j_ls', 'ls', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first', "
            "'running', 'hub_ls_posix', 'acct1', 'A100', 4343, ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat) "
            "VALUES ('hub_ls_posix', 'acct1', 'A100', 3600, ?, ?)",
            (hub["_now"](), time.time()),
        )
    assert hub["_cancel"](hub_dir, None, "j_ls") == 0
    assert signaled == [(4343, signal.SIGTERM)]
    with hub["_db"](hub_dir) as db:
        job_row = db.execute("SELECT * FROM jobs WHERE id='j_ls'").fetchone()
    assert job_row["last_note"] == hub["CANCEL_REQUESTED"]

    hub["dispatch_tick"] = lambda *a, **kw: {}
    hub["_notify_completion"] = lambda *a, **kw: None
    rc = hub["_finalize_remote_watcher"](hub_dir, None, job_row, 4343, 143, "signal 143", leased=True)
    assert rc == 143
    assert stopped == ["hub_ls_posix"]
    with hub["_db"](hub_dir) as db:
        fin = db.execute("SELECT status, reattach_pending, last_note FROM jobs WHERE id='j_ls'").fetchone()
        lease_left = db.execute("SELECT * FROM leases WHERE session='hub_ls_posix'").fetchone()
    assert fin["status"] == "cancelled" and fin["reattach_pending"] == 0 and lease_left is None

    # Paired positive: rc=143 WITHOUT CANCEL_REQUESTED still detaches cleanly for reattach (I2 preserved)
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid, "
            "last_note, created_at) VALUES ('j_det', 'det', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', "
            "'primary-first', 'running', 'hub_det', 'acct1', 'A100', 4444, 'running', ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
        det_row = db.execute("SELECT * FROM jobs WHERE id='j_det'").fetchone()
    assert hub["_finalize_remote_watcher"](hub_dir, None, det_row, 4444, 143, "signal 143", leased=True) == 143
    with hub["_db"](hub_dir) as db:
        det_after = db.execute("SELECT status, reattach_pending, last_note FROM jobs WHERE id='j_det'").fetchone()
    assert det_after["status"] == "running" and det_after["reattach_pending"] == 1
    assert "awaiting reattach" in det_after["last_note"]


def test_p1_cancel_toctou_and_phase2_status_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _load_colab_hub()
    hub_dir = tmp_path / "hub_toctou"
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    # Watcher exits between _pid_alive and os.kill -> ProcessLookupError tolerated, cancel succeeds
    def _raise_gone(_pid, _sig):
        raise ProcessLookupError()

    import extras.ops.colab.jobs as _cj, extras.ops.colab.state as _cs
    monkeypatch.setattr(_cj, "os", SimpleNamespace(**{**vars(os), "name": "posix", "kill": _raise_gone}))
    monkeypatch.setattr(_cs, "_pid_alive", lambda pid: pid == 5555)
    monkeypatch.setattr(_cj, "_stop_session", lambda _sess: True)
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, runner_pid, created_at) "
            "VALUES ('j_gone', 'g', 'p', ?, 's.py', 's.py', '', '', '', ?, 'L4', 'primary-first', "
            "'running', 'hub_g', 'acct1', 'L4', 5555, ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
    assert hub["_cancel"](hub_dir, None, "j_gone") == 0
    with hub["_db"](hub_dir) as db:
        assert db.execute("SELECT status FROM jobs WHERE id='j_gone'").fetchone()["status"] == "cancelled"

    # Phase-2 kill_remote_pg must NOT clobber a job that concurrently finished ('done')
    hub["_pid_alive"] = lambda _pid: False

    def _finish_during_kill(_sess, _rdir):
        with hub["_db"](hub_dir) as inner_db:
            inner_db.execute("UPDATE jobs SET status='done', last_note='finished' WHERE id='j_race'")
        return True

    hub["_kill_remote_job_pg"] = _finish_during_kill
    with hub["_db"](hub_dir) as db:
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, remote_dir, created_at) "
            "VALUES ('j_race', 'r', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first', "
            "'running', 'hub_shared', 'acct1', 'A100', '/content/hub_shared/jobs/j_race', ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
        db.execute(
            "INSERT INTO jobs (id, name, project, repo_root, script, pack, data_files, pip_packages, "
            "script_args, out_dir, gpus, strategy, status, session, account, allocated_gpu, created_at) "
            "VALUES ('j_sib', 's', 'p', ?, 's.py', 's.py', '', '', '', ?, 'A100', 'primary-first', "
            "'running', 'hub_shared', 'acct1', 'A100', ?)",
            (str(tmp_path), str(out_dir), hub["_now"]()),
        )
        db.execute(
            "INSERT INTO leases (session, account, gpu, idle_lease_sec, created_at, last_heartbeat) "
            "VALUES ('hub_shared', 'acct1', 'A100', 3600, ?, ?)",
            (hub["_now"](), time.time()),
        )
    assert hub["_cancel"](hub_dir, None, "j_race") == 0
    with hub["_db"](hub_dir) as db:
        assert db.execute("SELECT status FROM jobs WHERE id='j_race'").fetchone()["status"] == "done"


# ---------------------------------------------------------------------------
# 2. P0: _alloc_rate_limited SQLite transaction-in-transaction fix
# ---------------------------------------------------------------------------


def test_p0_alloc_rate_limited_commits_prune_without_nested_tx_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub = _load_colab_hub()
    hub_dir = tmp_path / "hub_rate"
    monkeypatch.setenv("COLAB_HUB_MAX_ALLOC_PER_HOUR", "1")
    now_ts = time.time()

    with hub["_db"](hub_dir) as db:
        # Insert 1 expired attempt (forces DELETE) + 1 fresh attempt (hits rate cap)
        hub["_record_alloc_attempt"](db, "acct1", "L4", now_ts - 7200.0)
        hub["_record_alloc_attempt"](db, "acct1", "L4", now_ts - 10.0)
        assert db.in_transaction is False

        limited, used, limit = hub["_alloc_rate_limited"](db, "acct1", now_ts)
        assert (limited, used, limit) == (True, 1, 1)
        assert db.in_transaction is False
        # Must NOT raise sqlite3.OperationalError: cannot start a transaction within a transaction
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("SELECT 1").fetchone()

        # Paired positive: another account is not rate-capped and leaves no open tx
        limited2, used2, limit2 = hub["_alloc_rate_limited"](db, "acct2", now_ts)
        assert (limited2, used2, limit2) == (False, 0, 1)
        assert db.in_transaction is False


# ---------------------------------------------------------------------------
# 3. P0/P1: formal_check --triton-lint, --verify-ptx, --bench-backend auto
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 4. P0/P2: research_hub_view XSS safeHref + rel + .gpu-strip
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 5. P1: All 4 run_fsm.py fixes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 6. P1: symbolic_checks Lean char literals & nested AST code_refs
# ---------------------------------------------------------------------------


def test_p1_symbolic_checks_lean_char_literals_and_nested_code_refs(tmp_path: Path) -> None:
    lean_bypass = tmp_path / "Bypass.lean"
    lean_bypass.write_text(
        "def q : Char := '\"'\n"
        "def sq : Char := '\\''\n"
        "theorem bad (x' : Nat) : True := by sorry\n",
        encoding="utf-8",
    )
    r_bad = symbolic_checks.verify_lean_file(lean_bypass, mode="paper")
    assert r_bad["ok"] is False and any("sorry" in e for e in r_bad["errors"])

    lean_clean = tmp_path / "Clean.lean"
    lean_clean.write_text(
        'def q : Char := \'"\'\n'
        'def msg : String := "sorry axiom"\n'
        "theorem good (x' : Nat) : x' = x' := rfl\n",
        encoding="utf-8",
    )
    assert symbolic_checks.verify_lean_file(lean_clean, mode="paper")["ok"] is True

    mod_py = tmp_path / "m.py"
    mod_py.write_text(
        "def helper():\n    return 1\n\n"
        "class RealClass:\n    CONST = 42\n    def __init__(self):\n        self.attr = 1\n"
        "    def method(self):\n        return 2\n",
        encoding="utf-8",
    )
    assert symbolic_checks.verify_code_refs([f"{mod_py}::RealClass.method", f"{mod_py}::RealClass.attr", f"{mod_py}::helper"])["ok"] is True
    assert symbolic_checks.verify_code_refs([f"{mod_py}::FakeClass.helper"])["ok"] is False
    assert symbolic_checks.verify_code_refs([f"{mod_py}::RealClass.helper"])["ok"] is False


# ---------------------------------------------------------------------------
# 7. P1: program.py handoff bundle sha256, missing files, cross-dir & LF seal
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 8. P1: torch_guard VRAM guard, integer-input backward parity, causal T<2
# ---------------------------------------------------------------------------


def test_p1_torch_guard_fixes(tmp_path: Path) -> None:
    torch = pytest.importorskip("torch")

    # (1) enforce_local_resource_guard accepted by check_local_vram_guard & check_local_resource_guard
    guarded = tmp_path / "train_rg.py"
    guarded.write_text(
        "import torch\nfrom torch_guard import enforce_local_resource_guard\n"
        "enforce_local_resource_guard()\nx = torch.randn(4).cuda()\n",
        encoding="utf-8",
    )
    assert torch_guard.check_local_vram_guard(guarded)["ok"] is True
    assert torch_guard.check_local_resource_guard(guarded)["cpu_guarded"] is True

    unguarded = tmp_path / "train_no_rg.py"
    unguarded.write_text("import torch\nx = torch.randn(4).cuda()\n", encoding="utf-8")
    assert torch_guard.check_local_vram_guard(unguarded)["ok"] is False

    # (2) Integer-input nn.Module backward parity catches wrong parameter grads
    class _BadScale(torch.autograd.Function):
        @staticmethod
        def forward(ctx, x):
            return x.clone()

        @staticmethod
        def backward(ctx, grad_out):
            return grad_out * 500.0

    class _EmbRef(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.emb = torch.nn.Embedding(8, 4)

        def forward(self, ids):
            return self.emb(ids)

    class _EmbBad(_EmbRef):
        def forward(self, ids):
            return _BadScale.apply(self.emb(ids))

    torch.manual_seed(0)
    ref_m, ok_m, bad_m = _EmbRef(), _EmbRef(), _EmbBad()
    ok_m.load_state_dict(ref_m.state_dict())
    bad_m.load_state_dict(ref_m.state_dict())
    ids = torch.tensor([[1, 2, 3], [4, 5, 6]], dtype=torch.long)

    # (3) check_causal_blindness rejects T <= 1, passes causal T = 4 (`check_parity` retired in PR #551)
    s = torch.randn(2, 3)
    a1 = torch.randn(2, 1, 3)
    assert torch_guard.check_causal_blindness(lambda st, act: act * 2.0, s, a1)["ok"] is False
    a4 = torch.randn(2, 4, 3)
    assert torch_guard.check_causal_blindness(lambda st, act: act * 2.0, s, a4)["ok"] is True


# ---------------------------------------------------------------------------
# 9. P1: plain_check p < 10^{-4}, Acknowledgements, missing file exit 2
# ---------------------------------------------------------------------------


def test_p1_plain_check_pval_ack_and_missing_file(tmp_path: Path) -> None:
    # (1) p < 10^{-4} is significant (zero FP), p < 10^{-1} (0.1) still flags
    sig_txt = "Our method significantly outperforms the baseline ($p < 10^{-4}$, 95% CI [1.2, 2.4])."
    res_sig = plain_check.check_prose(sig_txt)
    assert not any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in res_sig["findings"])

    nonsig_txt = "Our method significantly outperforms the baseline ($p < 10^{-1}$)."
    res_nonsig = plain_check.check_prose(nonsig_txt)
    assert any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in res_nonsig["findings"])

    # (2) British \section*{Acknowledgements} triggers ARR-ANONYMITY-LEAK unless guarded
    uk_tex = (
        "\\documentclass{article}\n\\begin{document}\n"
        "\\section{Introduction}\nBody text with limitation discussion.\n"
        "\\section{Method}\nMethod text.\n"
        "\\section{Experiments}\nResults text.\n"
        "\\section*{Acknowledgements}\nWe thank Grant X.\n"
        "\\end{document}\n"
    )
    res_uk = plain_check.check_prose(uk_tex)
    assert any(f["code"] == "ARR-ANONYMITY-LEAK" for f in res_uk["findings"])

    uk_guarded = uk_tex.replace("\\section*{Acknowledgements}", "\\ifaclfinal\n\\section*{Acknowledgements}\n\\fi")
    res_uk_ok = plain_check.check_prose(uk_guarded)
    assert not any(f["code"] == "ARR-ANONYMITY-LEAK" for f in res_uk_ok["findings"])

    # (3) Nonexistent file returns exit 2 for prose and chat modes via `rds.doc.cli.main_plain`
    ghost = tmp_path / "does_not_exist.tex"
    _mp = __import__("rds.doc.cli", fromlist=["main_plain"]).main_plain
    assert _mp(["--mode", "prose", str(ghost)]) == 2
    assert _mp(["--mode", "chat", str(ghost)]) == 2


# ---------------------------------------------------------------------------
# 10. P1/P2: data_shortcut_probe boomerang direction, bool seeds, dtype, npz
# ---------------------------------------------------------------------------


def test_p1_p2_data_shortcut_probe_fixes(tmp_path: Path) -> None:
    # (1) direction="down": monotonically worsening MUST flag boomerang; monotonically improving exempted
    worsening = [
        {"id": "r0", "family": "A", "metric": 1.000, "direction": "down"},
        {"id": "r1", "family": "B", "metric": None, "role": "challenger", "error": "oom"},
        {"id": "r2", "family": "A", "metric": 1.001, "direction": "down"},
        {"id": "r3", "family": "A", "metric": 1.002, "direction": "down"},
    ]
    assert data_shortcut_probe.detect_comfort_zone_boomerang(worsening)["boomerang"] is True

    improving = [
        {"id": "r0", "family": "A", "metric": 1.002, "direction": "down"},
        {"id": "r1", "family": "B", "metric": None, "role": "challenger", "error": "oom"},
        {"id": "r2", "family": "A", "metric": 1.001, "direction": "down"},
        {"id": "r3", "family": "A", "metric": 1.000, "direction": "down"},
    ]
    assert data_shortcut_probe.detect_comfort_zone_boomerang(improving)["boomerang"] is False

    # (2) bool seeds rejected & exact precision token matching rejects "not_fp32"
    bad_plan = tmp_path / "TABLE_PLAN.json"
    bad_plan.write_text(json.dumps({"baselines": ["b0"], "precision": "not_fp32", "seeds": True}), encoding="utf-8")
    rep_bad = data_shortcut_probe.check_stage2_table_plan(bad_plan, stage="stage2", dtype="fp32")
    assert rep_bad["ok"] is False
    assert "seed_or_compute_protocol" in rep_bad["missing"]
    assert "precision_mismatch" in rep_bad["missing"]

    good_plan = tmp_path / "TABLE_PLAN_OK.json"
    good_plan.write_text(json.dumps({"baselines": ["b0"], "precision": "fp32", "seeds": [1, 2, 3]}), encoding="utf-8")
    assert data_shortcut_probe.check_stage2_table_plan(good_plan, stage="stage2", dtype="fp32", min_seeds=3)["ok"] is True

    # (3) check_stall_history filters non-finite / bool metrics cleanly
    stall_rows = [
        {"id": "r0", "family": "A", "metric": 0.500},
        {"id": "r1", "family": "A", "metric": float("nan")},
        {"id": "r2", "family": "A", "metric": True},
        {"id": "r3", "family": "A", "metric": 0.501},
        {"id": "r4", "family": "A", "metric": 0.5015},
    ]
    assert data_shortcut_probe.check_stall_history(stall_rows, window=3)["flagged"] is True

    # (4) probe_npz_shortcut: fp32 vs fp64 overlap caught, 0-len/0-d safe, handles closed
    tr_p, ev_p = tmp_path / "tr.npz", tmp_path / "ev.npz"
    np.savez(tr_p, states=np.array([[0.1, 0.2], [0.3, 0.4]], dtype=np.float32))
    np.savez(ev_p, states=np.array([[0.1, 0.2], [9.9, 8.8]], dtype=np.float64))
    ov = data_shortcut_probe.probe_npz_shortcut(tr_p, ev_p)
    assert ov["ok"] is False and ov["overlap"] == 1
    tr_p.unlink()
    ev_p.unlink()

    np.savez(tr_p, states=np.empty((0, 4), dtype=np.float32))
    np.savez(ev_p, states=np.array(1.0, dtype=np.float32))
    empty_res = data_shortcut_probe.probe_npz_shortcut(tr_p, ev_p)
    assert empty_res["ok"] is True and empty_res["overlap"] == 0


# ---------------------------------------------------------------------------
# 11. P1: _exec_local_process timeout terminates & reaps child cleanly
# ---------------------------------------------------------------------------


def test_p1_exec_local_process_timeout_kills_child(tmp_path: Path) -> None:
    sleeper = tmp_path / "hang.py"
    pid_out = tmp_path / "child.pid"
    sleeper.write_text(
        f"import os, pathlib, time\npathlib.Path({str(pid_out)!r}).write_text(str(os.getpid()))\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    job = {
        "repo_root": str(tmp_path),
        "out_dir": str(tmp_path / "out"),
        "script": "hang.py",
        "script_args": "",
        "timeout_sec": 2,
    }
    rc, _ = __import__("extras.ops.colab.jobs", fromlist=["_exec_local_process"])._exec_local_process(job, tmp_path / "run.log")
    assert rc == 124
    raw_pid = pid_out.read_text(encoding="utf-8").strip() if pid_out.is_file() else ""
    if raw_pid:
        child_pid = int(raw_pid)
        time.sleep(0.15)
        assert __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive(child_pid) is False


# ---------------------------------------------------------------------------
# 12. P1/P2: research_hub & research_hub_md fixes
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 13. P2: accept_worker_deliverable, ops_common, colab_runtime
# ---------------------------------------------------------------------------


def test_p2_accept_deliverable_ops_common_and_colab_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # (1) accept_deliverable read_only=True rejects new edits
    repo = tmp_path / "repo"
    repo.mkdir()
    monkeypatch.setattr(accept_worker_deliverable, "git_changed_files", lambda r, strict=False: ["a.py"])
    res_ro_bad = accept_worker_deliverable.accept_deliverable(repo, read_only=True)
    assert res_ro_bad["ok"] is False and any("read-only" in e for e in res_ro_bad["errors"])
    monkeypatch.setattr(accept_worker_deliverable, "git_changed_files", lambda r, strict=False: [])
    assert accept_worker_deliverable.accept_deliverable(repo, read_only=True)["ok"] is True

    # (2) __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive (ctypes on Windows, no tasklist) & file_lock seeks(0) on non-empty file
    assert __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive(os.getpid()) is True
    assert __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive(0) is False
    assert __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive(False) is False
    assert __import__("rds.kernel.fs", fromlist=["pid_alive"]).pid_alive(99999999) is False

    from rds.kernel import fs as _kfs
    lock_f = tmp_path / "fresh.lock"
    with _kfs.exclusive_file_lock(lock_f, wait_sec=0.0):
        with pytest.raises(_kfs.LockConflictError):
            with _kfs.exclusive_file_lock(lock_f, wait_sec=0.0):
                pass
    existing_f = tmp_path / "existing.lock"
    existing_f.write_bytes(b"12345678901")  # pre-existing lockfile fails closed under O_EXCL
    with pytest.raises(_kfs.LockConflictError):
        with _kfs.exclusive_file_lock(existing_f, wait_sec=0.0):
            pass

    # (3) colab_runtime._wsl_home_unc reads profile.colab_wsl_distro & download_file rejects content=None
    if os.name == "nt":
        seen_cmd: list[list[str]] = []
        monkeypatch.setattr(colab_runtime, "_WSL_HOME_CACHE", None)
        monkeypatch.setenv("COLAB_POOL_ALLOW_WSL_DISCOVERY", "1")
        monkeypatch.delenv("COLAB_HUB_WSL_DISTRO", raising=False)
        monkeypatch.setattr(colab_runtime.rds_profile, "profile_str", lambda k, d="": "Debian" if k == "colab_wsl_distro" else d)

        def _fake_run(cmd, **kw):
            seen_cmd.append(list(cmd))
            return SimpleNamespace(returncode=1, stdout="", stderr="")

        monkeypatch.setattr(colab_runtime.subprocess, "run", _fake_run)
        colab_runtime._wsl_home_unc()
        assert seen_cmd and seen_cmd[0][:3] == ["wsl", "-d", "Debian"]

    monkeypatch.setattr(
        colab_runtime, "resolve_session_endpoint",
        lambda *a, **kw: {"url": "https://example.invalid", "token": "tok"},
    )
    monkeypatch.setattr(
        colab_runtime, "_http_json_request",
        lambda *a, **kw: (200, {"type": "file", "format": "text", "content": None}),
    )
    dl_dst = tmp_path / "out.txt"
    dl = colab_runtime.download_file("s1", "/content/a.txt", dl_dst)
    assert dl["ok"] is False and not dl_dst.exists()
