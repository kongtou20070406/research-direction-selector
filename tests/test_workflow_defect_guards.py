"""Regression coverage for preflight, recovery, and PyTorch workflow defects."""

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from textwrap import dedent
import time
from types import SimpleNamespace

import pytest


SCRIPTS = Path(__file__).resolve().parents[1] / "skills/research-gate/scripts"
COLAB_RUNNER = Path(__file__).resolve().parents[1] / "extras/ops/colab_runner.sh"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = _load("torch_guard")
gate = _load("accept_worker_deliverable")
center = _load("command_center")


def _bash_command():
    if os.name != "nt":
        bash = shutil.which("bash")
        return [bash] if bash else None
    for env in ("ProgramFiles", "ProgramFiles(x86)"):
        if env in os.environ:
            bash = Path(os.environ[env]) / "Git/bin/bash.exe"
            if bash.is_file():
                return [str(bash)]
    bash = shutil.which("bash")
    if bash and "windowsapps" not in bash.lower():
        return [bash]
    wsl = shutil.which("wsl.exe")
    if wsl:
        cmd = [wsl, "--exec", "bash"]
        try:
            probe = subprocess.run([*cmd, "-c", "command -v python3 && command -v timeout"],
                                   capture_output=True, check=False, timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if probe.returncode == 0:
            return cmd
    return None


def _write(path, source):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dedent(source).lstrip("\n"), encoding="utf-8", newline="\n")
    return path


def _mock_pool(repo):
    shim = _write(repo / "shim" / "colab-pool.sh", """
        #!/usr/bin/env bash
        exec "$PYTHON_BIN" "$MOCK_POOL" "$@"
        """)
    shim.chmod(0o755)
    _write(shim.with_name("pool.py"), """
        from pathlib import Path
        import shutil
        import subprocess
        import sys

        base = Path(__file__).resolve().parents[1]
        content, events = base / "remote_content", base / "events.log"
        args = sys.argv[1:]
        if args[:1] == ["--colab-command"]:
            args = args[2:]
        action, session, *extra = args

        def log(event):
            with events.open("a", encoding="utf-8") as out:
                out.write(event + "\\n")

        if action == "new":
            log("new")
            content.mkdir(exist_ok=True)
        elif action == "upload":
            source, remote = extra
            log("upload:" + Path(remote).name)
            shutil.copyfile(source, content / Path(remote).name)
        elif action == "exec":
            log("exec")
            source = Path(extra[extra.index("-f") + 1]).read_text(encoding="utf-8")
            source = source.replace("/content", content.as_posix())
            sys.exit(subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", source]).returncode)
        elif action == "download":
            remote, dest = extra
            assert "stop" not in events.read_text(encoding="utf-8").splitlines()
            path = content / Path(remote).name
            log("download:" + path.name)
            if not path.is_file():
                sys.exit(1)
            shutil.copyfile(path, dest)
        elif action == "stop":
            log("stop")
            shutil.rmtree(content)
        else:
            raise SystemExit(f"unexpected mock pool command: {args}")
        """)
    return shim


def _run_colab(bash, repo, shim, script, *flags):
    def shell_path(path):
        if len(bash) == 1:
            return path.as_posix()
        return subprocess.check_output([bash[0], "--exec", "wslpath", "-a", path.as_posix()],
                                       text=True, timeout=10).strip()

    python = Path(sys.executable).as_posix() if len(bash) == 1 else "python3"
    setup = ('export PATH="/usr/bin:/bin:$PATH" COLAB_POOL="$1" MOCK_POOL="$2" PYTHON_BIN="$3" '
             'MSYS2_ARG_CONV_EXCL="/content/"; '
             'shift 3; exec bash "$@"')
    return subprocess.run(
        [*bash, "-c", setup, "bash", shell_path(shim), shell_path(shim.with_name("pool.py")), python,
         shell_path(COLAB_RUNNER), "--repo-root", shell_path(repo), "--script", script,
         "--pack", script, "--out-dir", shell_path(repo / "out"), "--use-pool",
         "--no-notify", "--poll-sec", "1", "--timeout", "15", *flags],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
    )


def test_negative_1_fake_or_clobbered_smoke_and_ast_inplace_overwrite(tmp_path):
    broken = _write(tmp_path / "broken.py", """
        import argparse

        class Model:
            def __call__(self):
                return 42

        def prepare_fp32_inference(m):
            m.ready = True
            return {"dtype": "fp32"}

        parser = argparse.ArgumentParser()
        parser.add_argument("--smoke", action="store_true")
        parser.add_argument("--out-dir")
        if parser.parse_args().smoke:
            model = Model()
            model = prepare_fp32_inference(model)
            model()
        """)
    imported = _write(tmp_path / "imported.py", """
        from utils import prepare_fp32_inference
        model = prepare_fp32_inference(model)
        """)
    for path in (broken, imported):
        result = gate.check_code_quality(tmp_path, [path.name])
        assert result["ok"] is False
        assert any("inplace_overwrite" in line for line in result["errors"])

    valid = _write(tmp_path / "valid.py", """
        def prepare_fp32_inference(model):
            return model

        model = prepare_fp32_inference(model)
        """)
    assert gate.check_code_quality(tmp_path, [valid.name])["ok"]

    start = time.monotonic()
    with pytest.raises(RuntimeError, match="TypeError: 'dict' object is not callable"):
        guard.run_isolated_smoke(broken, repo_root=tmp_path, timeout=4)
    assert time.monotonic() - start < 5

    fake = _write(tmp_path / "fake.py", "raise SystemExit(0)\n")
    with pytest.raises(RuntimeError, match="zero non-empty checkpoint"):
        guard.run_isolated_smoke(fake, repo_root=tmp_path, expect_ckpt=True)
    with pytest.raises(RuntimeError, match="zero valid non-empty .json"):
        guard.run_isolated_smoke(fake, repo_root=tmp_path, expect_json=True)


def test_negative_2_missing_common_py_in_pack_caught_before_gpu(tmp_path, monkeypatch):
    _write(tmp_path / "common.py", "MAGIC = 42\n")
    script = "scripts/train.py"
    _write(tmp_path / script, """
        import argparse
        from pathlib import Path
        import common

        parser = argparse.ArgumentParser()
        parser.add_argument("--smoke", action="store_true")
        parser.add_argument("--out-dir", type=Path)
        args = parser.parse_args()
        assert args.smoke and common.MAGIC == 42
        (args.out_dir / "report.json").write_text("{}", encoding="utf-8")
        """)
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    with pytest.raises(RuntimeError, match="ModuleNotFoundError: No module named 'common'"):
        guard.run_isolated_smoke(script, repo_root=tmp_path, pack_paths=[script])
    assert guard.run_isolated_smoke(script, repo_root=tmp_path,
                                    pack_paths=[f"{script},common.py"], expect_json=True)["jsons"] == 1

    bash = _bash_command()
    if bash:
        result = _run_colab(bash, tmp_path, _mock_pool(tmp_path), script)
        assert result.returncode != 0
        assert "ModuleNotFoundError" in result.stderr and "'common'" in result.stderr, result
        assert not (tmp_path / "events.log").exists()


def test_negative_3_worker_crash_salvages_last_pth_before_stop(tmp_path):
    raw = COLAB_RUNNER.read_bytes()
    assert b"\r\n" not in raw
    script = _write(tmp_path / "train_crash.py", """
        import argparse
        from pathlib import Path

        parser = argparse.ArgumentParser()
        parser.add_argument("--smoke", action="store_true")
        parser.add_argument("--out-dir", type=Path)
        args = parser.parse_args()
        if args.smoke:
            (args.out_dir / "smoke.pth").write_bytes(b"synthetic")
            (args.out_dir / "smoke.json").write_text("{}", encoding="utf-8")
            raise SystemExit(0)
        (args.out_dir / "last.pth").write_bytes(b"FIVE_HOURS_A100_WEIGHTS")
        Path("metrics.csv").write_text("loss\\n0.2\\n", encoding="utf-8")
        print("training crashed")
        raise SystemExit(1)
        """)
    bash = _bash_command()
    if bash:
        result = _run_colab(bash, tmp_path, _mock_pool(tmp_path), script.name,
                            "--expect-ckpt", "--expect-json", "--session", "crash")
        assert result.returncode != 0 and "[SALVAGED]" in result.stdout, result
        recovered = tmp_path / "out/_salvaged"
        assert (recovered / "last.pth").read_bytes() == b"FIVE_HOURS_A100_WEIGHTS"
        assert (recovered / "_work/metrics.csv").is_file()
        assert "training crashed" in (recovered / "run.log").read_text(encoding="utf-8")
        events = (tmp_path / "events.log").read_text(encoding="utf-8").splitlines()
        assert events.index("download:crash_salvage.tar.gz") < events.index("stop")
    else:
        # Exercise the same embedded worker even on hosts with no Bash.
        source = raw.decode("utf-8")
        code = re.search(r'worker\.py" <<\'PY\'\n(.*?)\nPY\n', source, re.S)[1]
        wrapper = _write(tmp_path / "_worker_wrapper.py", code)
        _write(tmp_path / "_runner_config.json", json.dumps([script.name, [], []]))
        subprocess.run([sys.executable, "-B", str(wrapper)], cwd=tmp_path, check=True, timeout=5)
        assert (tmp_path / "run.rc").read_text(encoding="utf-8") == "1"
        with tarfile.open(tmp_path.with_name(tmp_path.name + "_salvage.tar.gz")) as archive:
            assert archive.extractfile("last.pth").read() == b"FIVE_HOURS_A100_WEIGHTS"
            assert "_work/metrics.csv" in archive.getnames()
        cleanup = source.split("cleanup() {", 1)[1].split("trap cleanup EXIT", 1)[0]
        assert cleanup.index("salvage_before_stop") < cleanup.index("stop_session_quiet")


def test_negative_4_zero_init_parity_rejected():
    with pytest.raises(AssertionError, match="degenerate zero output"):
        guard.assert_numerical_parity([0.0, 0.0], [0.0, 0.0])
    with pytest.raises(AssertionError, match="degenerate zero gradient"):
        guard.assert_numerical_parity([0.5, -0.2], [0.5, -0.2], grad_ref=[0.0, 0.0], grad_cand=[0.0, 0.0])
    result = guard.assert_numerical_parity([0.5, -0.2], [0.5, -0.2 + 1e-6],
                                           grad_ref=[0.3, 0.1], grad_cand=[0.3, 0.1])
    assert result == {"max_abs": pytest.approx(1e-6), "ref_max": 0.5, "grad_max_abs": 0}


def test_negative_5_cudagraph_pin_memory_rejected():
    loader = SimpleNamespace(pin_memory=True)
    with pytest.raises(ValueError, match="pin_memory=False"):
        guard.validate_cudagraph_loader(loader, use_cudagraph=True)
    with pytest.raises(ValueError, match="pin_memory=False"):
        guard.CapturedStep(lambda x: x, loader=loader, use_cudagraph=True)
    guard.validate_cudagraph_loader(loader, use_cudagraph=False)
    guard.validate_cudagraph_loader(SimpleNamespace(pin_memory=False), use_cudagraph=True)
    assert guard.CapturedStep(lambda x: x + 1, loader=loader, use_cudagraph=False)(1) == 2


def test_command_center_wait_gpu_idle_and_smoke_gate(tmp_path, monkeypatch):
    vault = tmp_path / "vault"
    good_smoke = _write(tmp_path / "smoke.py", """
        import argparse
        from pathlib import Path
        parser = argparse.ArgumentParser()
        parser.add_argument("--smoke", action="store_true")
        parser.add_argument("--out-dir", type=Path)
        args = parser.parse_args()
        assert args.smoke
        (args.out_dir / "smoke.json").write_text("{}", encoding="utf-8")
        """)
    fake_smoke = _write(tmp_path / "fake.py", "raise SystemExit(0)\n")
    polled = []
    utilization = iter(["90, 5000\n5, 100\n", "15, 4096\n7, 100\n"])
    run = subprocess.run

    def runner(cmd, **kwargs):
        if cmd[0] == "nvidia-smi":
            polled.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, stdout=next(utilization), stderr="")
        return run(cmd, **kwargs)

    monkeypatch.setattr(center.subprocess, "run", runner)
    monkeypatch.setattr(center, "query_gpu_brief", lambda: "fake GPU")
    marker = tmp_path / "started"
    cmd = [sys.executable, "-B", "-c",
           "from pathlib import Path; import sys; Path(sys.argv[1]).touch()", str(marker)]
    opts = ["--vault", str(vault), "--no-toast", "--repo-root", str(tmp_path),
            "--wait-gpu-idle", "--gpu-poll-sec", "0", "--expect-json"]
    assert center.main([*opts, "--smoke-script", str(good_smoke), "--wrap", "valid", "--", *cmd]) == 0
    assert marker.is_file() and len(polled) == 2
    marker.unlink()

    log = tmp_path / "wrapped.log"
    assert center.main([*opts, "--log-file", str(log), "--smoke-script", str(fake_smoke),
                        "--wrap", "missing_json", "--", *cmd]) == 2
    assert not marker.exists() and len(polled) == 2
    assert "smoke failed" in log.read_text(encoding="utf-8")
    record = json.loads((vault / "知识库/_数据" / center.LOCAL_GPU_FILE).read_text(encoding="utf-8"))
    assert record["status"] == "fail" and "zero valid" in record["summary"]
    assert "本地 GPU missing_json fail" in (vault / center.PAGE).read_text(encoding="utf-8")


def test_colab_runner_poll_failure_tolerance(tmp_path):
    raw = COLAB_RUNNER.read_bytes()
    assert b"\r\n" not in raw
    source = raw.decode("utf-8")
    assert 'MAX_POLL_FAILURES="${COLAB_RUNNER_MAX_POLL_FAILURES:-20}"' in source
    assert '(( poll_failures < MAX_POLL_FAILURES ))' in source
    bash = _bash_command()
    if not bash:
        return

    def _run_with_poll_faults(run_dir, fail_count, extra_env=""):
        script = _write(run_dir / "ok.py", """
            import argparse
            from pathlib import Path
            ap = argparse.ArgumentParser()
            ap.add_argument("--out-dir", type=Path)
            args = ap.parse_args()
            (args.out_dir / "done.json").write_text('{"ok": true}\\n', encoding="utf-8")
            """)
        shim = _mock_pool(run_dir)
        pool_py = shim.with_name("pool.py")
        orig = pool_py.read_text(encoding="utf-8")
        # Inject fail_count transient poll failures right after start.py exec
        inject = dedent(f"""
            elif action == "exec":
                log("exec")
                src_text = Path(extra[extra.index("-f") + 1]).read_text(encoding="utf-8")
                if 'module["control"]("poll"' in src_text:
                    cnt_p = base / "poll_fail_cnt.txt"
                    seen = int(cnt_p.read_text()) if cnt_p.is_file() else 0
                    if seen < {fail_count}:
                        cnt_p.write_text(str(seen + 1))
                        sys.exit(124)
                source = src_text.replace("/content", content.as_posix())
                sys.exit(subprocess.run([sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", source]).returncode)
        """)
        patched = re.sub(
            r'elif action == "exec":.*?elif action == "download":',
            lambda _: inject.lstrip("\n") + 'elif action == "download":',
            orig,
            flags=re.S,
        )
        assert patched != orig
        pool_py.write_text(patched, encoding="utf-8", newline="\n")

        def shell_path(path):
            if len(bash) == 1:
                return path.as_posix()
            return subprocess.check_output([bash[0], "--exec", "wslpath", "-a", path.as_posix()],
                                           text=True, timeout=10).strip()

        python = Path(sys.executable).as_posix() if len(bash) == 1 else "python3"
        setup = (f'export PATH="/usr/bin:/bin:$PATH" COLAB_POOL="$1" MOCK_POOL="$2" PYTHON_BIN="$3" '
                 f'MSYS2_ARG_CONV_EXCL="/content/" {extra_env}; shift 3; exec bash "$@"')
        return subprocess.run(
            [*bash, "-c", setup, "bash", shell_path(shim), shell_path(pool_py), python,
             shell_path(COLAB_RUNNER), "--repo-root", shell_path(run_dir), "--script", script.name,
             "--pack", script.name, "--out-dir", shell_path(run_dir / "out"), "--use-pool",
             "--no-smoke", "--no-notify", "--poll-sec", "1", "--timeout", "30", "--session", "polltest"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=45,
        )

    # Positive: 4 consecutive lock timeouts (> old limit 3) recover cleanly under default 20
    pos = _run_with_poll_faults(tmp_path / "pos", fail_count=4)
    assert pos.returncode == 0, pos.stderr + pos.stdout
    assert (tmp_path / "pos" / "out" / "done.json").is_file()

    # Negative: explicit cap=2 fails with exact error after 2 consecutive failures
    neg = _run_with_poll_faults(tmp_path / "neg", fail_count=5, extra_env="COLAB_RUNNER_MAX_POLL_FAILURES=2")
    assert neg.returncode != 0 and "worker status unavailable after 2 attempts" in neg.stderr, neg.stderr

    # Invalid value rejected before GPU allocation
    bad = _run_with_poll_faults(tmp_path / "bad", fail_count=0, extra_env="COLAB_RUNNER_MAX_POLL_FAILURES=0")
    assert bad.returncode != 0 and "MAX_POLL_FAILURES must be a positive integer" in bad.stderr, bad.stderr


def test_inplace_overwrite_dict_helper_method_isolation_reference_path_and_wrappers(tmp_path):
    # Dict-returning free function and cross-class method names must NOT false-positive
    clean = _write(tmp_path / "clean.py", """
        def normalize(cfg):
            return {"a": cfg["a"]}

        class Cache:
            def update(self, x):
                self.x = x

        cfg = normalize(cfg)
        state = other.update(state)
        """)
    res_clean = gate.check_code_quality(tmp_path, [clean.name])
    assert res_clean["ok"] is True, res_clean

    # None-returning free function and self.<none_method> inside same class MUST still flag
    none_free = _write(tmp_path / "none_free.py", """
        def mutate_in_place(model):
            model.ready = True

        model = mutate_in_place(model)
        """)
    none_self = _write(tmp_path / "none_self.py", """
        class Cache:
            def update(self, x):
                self.x = x

            def run(self, x):
                x = self.update(x)
                return x
        """)
    for bad in (none_free, none_self):
        r = gate.check_code_quality(tmp_path, [bad.name])
        assert r["ok"] is False and any("inplace_overwrite" in e for e in r["errors"]), r

    # Repo inside an ancestor folder named "reference" must NOT trigger reference_pollution on engine/
    repo_under_ref = tmp_path / "reference" / "demo_repo"
    kern = _write(repo_under_ref / "engine" / "kern.py", "import triton\n")
    assert gate.check_code_quality(repo_under_ref, ["engine/kern.py"])["ok"] is True
    ref_bad = _write(repo_under_ref / "pkg" / "reference" / "m.py", "import triton\n")
    r_ref = gate.check_code_quality(repo_under_ref, ["pkg/reference/m.py"])
    assert r_ref["ok"] is False and any("reference_pollution" in e for e in r_ref["errors"])
    assert kern.is_file() and ref_bad.is_file()

    # Parallel-wrapper exemption: scripts/colab_run.sh + tagged .agents/patches/ exempt; untagged or scripts/patches/ flagged
    _write(tmp_path / "scripts" / "colab_run.sh", "#!/bin/sh\n")
    _write(tmp_path / ".agents" / "patches" / "colab_ok.sh", "# @rds-patch id=p1\n")
    _write(tmp_path / ".agents" / "patches" / "colab_untagged.sh", "#!/bin/sh\n")
    _write(tmp_path / "scripts" / "patches" / "colab_sneaky.sh", "# @rds-patch id=p2\n")
    w = gate.check_parallel_wrappers(
        [
            "scripts/colab_run.sh",
            ".agents/patches/colab_ok.sh",
            ".agents/patches/colab_untagged.sh",
            "scripts/patches/colab_sneaky.sh",
        ],
        [],
        strict=True,
        repo_root=tmp_path,
    )
    assert w["ok"] is False
    assert set(w["flagged"]) == {".agents/patches/colab_untagged.sh", "scripts/patches/colab_sneaky.sh"}


def test_dispatch_gpt_dunders_new_file_tests_worktree_board_and_lock_cleanup(tmp_path, monkeypatch):
    from scripts import dispatch_gpt, sessions

    # 1. __init__ and __call__ kept in AST contract, and new-file target still extracts test names (incl. class tests)
    repo = tmp_path / "main_repo"
    (repo / ".agents").mkdir(parents=True)
    _write(repo / "mod.py", """
        class Layer:
            def __init__(self, dim: int):
                self.dim = dim
            def __call__(self, x):
                return x
            def _helper(self):
                pass
        """)
    _write(repo / "tests" / "test_new.py", """
        def test_top():
            assert True

        class TestSuite:
            def test_method(self):
                assert True
        """)
    c1 = dispatch_gpt.build_interface_contract(repo, ["mod.py"], pytest_target="tests/test_new.py")
    assert "def __init__(self, dim)" in c1 and "def __call__(self, x)" in c1
    assert "test_top" in c1 and "TestSuite.test_method" in c1

    c_new = dispatch_gpt.build_interface_contract(repo, ["src/brand_new.py"], pytest_target="tests/test_new.py")
    assert "test_top" in c_new and "TestSuite.test_method" in c_new

    # 2. Linked git worktree shares main repo's .agents/sessions.json even when wt/.agents does not exist
    (repo / ".git" / "worktrees" / "wt1").mkdir(parents=True)
    wt = tmp_path / "wt1"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {repo / '.git' / 'worktrees' / 'wt1'}\n", encoding="utf-8")
    (repo / ".git" / "worktrees" / "wt1" / "commondir").write_text("../..\n", encoding="utf-8")
    dispatch_gpt._claim_worker_scope(wt, "wt-task", ["mod.py"])
    assert any(s["id"] == "worker:wt-task" for s in sessions.load_active(repo))
    dispatch_gpt._release_worker_scope(wt, "wt-task")
    assert all(s["id"] != "worker:wt-task" for s in sessions.load_active(repo))

    # 3. Snapshot failure inside dispatch() still releases worker scope lock via finally
    prompt = tmp_path / "prompt.md"
    prompt.write_text("Edit mod.py\n", encoding="utf-8")

    def fail_snapshot(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="simulated snapshot boom")

    monkeypatch.setattr(dispatch_gpt.subprocess, "run", fail_snapshot)
    rc = dispatch_gpt.main([
        "--repo", str(repo), "--task-id", "snap-fail", "--allow", "mod.py", "--prompt-file", str(prompt),
    ])
    assert rc == 1
    assert all(s["id"] != "worker:snap-fail" for s in sessions.load_active(repo))

