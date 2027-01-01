"""Zero-token tests for RDS v9.3.0: Proofline v2.3.0 adaptation & distributed update engine."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "extras" / "ops", ROOT / "skills" / "research-gate" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import bootstrap  # noqa: E402
import doctor  # noqa: E402
import formal_check  # noqa: E402
from rds.compute import hardware as ops_common  # noqa: E402  # noqa: E402
import rds_cli  # noqa: E402
from rds.kernel import update as rds_update  # noqa: E402  # noqa: E402
import sync_skills  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "RDS Test")
    env.setdefault("GIT_AUTHOR_EMAIL", "rds-test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "RDS Test")
    env.setdefault("GIT_COMMITTER_EMAIL", "rds-test@example.com")
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=True,
    )
    return (proc.stdout or "").strip()


def _init_git_pair(tmp_path: Path, name: str, files: dict[str, str]) -> tuple[Path, Path]:
    bare = tmp_path / f"{name}.git"
    bare.mkdir(parents=True)
    _git(bare, "init", "--bare")
    work = tmp_path / f"{name}_seed"
    work.mkdir(parents=True)
    _git(work, "init", "-b", "main")
    for rel, content in files.items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "initial")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-u", "origin", "main")

    clone = tmp_path / name
    subprocess.run(
        ["git", "clone", "-b", "main", str(bare), str(clone)],
        capture_output=True,
        text=True,
        check=True,
    )
    return bare, clone


def _make_unbuilt_proofline_v23(root: Path) -> Path:
    (root / "proofline" / "skills" / "proofline").mkdir(parents=True, exist_ok=True)
    (root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.24)\nproject(proofline)\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "proofline"\nversion = "2.3.0"\n', encoding="utf-8")
    (root / "proofline" / "skills" / "proofline" / "SKILL.md").write_text(
        "---\nname: proofline\ndescription: Proofline v2.3 self-hosted skill\n---\n# Proofline\n",
        encoding="utf-8",
    )
    (root / "proofline" / "__init__.py").write_text(
        "__version__ = '2.3.0'\n"
        "def __getattr__(name):\n"
        "    raise ImportError(\"cannot import name 'hardware' from 'proofline._native'\")\n",
        encoding="utf-8",
    )
    return root


def _make_healthy_proofline_v23(root: Path) -> Path:
    (root / "proofline" / "skills" / "proofline").mkdir(parents=True, exist_ok=True)
    (root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.24)\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname = "proofline"\nversion = "2.3.0"\n', encoding="utf-8")
    (root / "proofline" / "skills" / "proofline" / "SKILL.md").write_text(
        "---\nname: proofline\ndescription: Proofline v2.3 self-hosted skill\n---\n# Proofline\n",
        encoding="utf-8",
    )
    (root / "proofline" / "_native.py").write_text("NATIVE_OK = True\n", encoding="utf-8")
    (root / "proofline" / "__init__.py").write_text(
        "__version__ = '2.3.0'\n"
        "GPU_PRESETS = {'a100_80gb': {'hbm_bw_gb_s': 2039.0}}\n"
        "class ConcurrentWorkloadSpec:\n    pass\n"
        "def parse_device_spec(spec): return {'name': spec}\n"
        "def diagnose(*a, **kw): return {'ok': True}\n"
        "def optimize_module(*a, **kw): return {'ok': True}\n"
        "def capture(*a, **kw): return {'ok': True}\n"
        "def compile(*a, **kw): return {'ok': True}\n"
        "def export_source(*a, **kw): return ''\n"
        "def load_config(*a, **kw): return {}\n"
        "def solve(*a, **kw): return {'ok': True}\n"
        "def analyze_concurrent_workloads(*a, **kw): return {'ok': True}\n",
        encoding="utf-8",
    )
    return root


def test_companions_manifest_and_bootstrap_dynamic_specs() -> None:
    manifest = rds_update.load_companions_manifest(ROOT)
    assert manifest["schema"] == "rds-companions/v1"
    assert manifest["self"]["name"] == "rds"
    comps = manifest["companions"]
    assert {"proofline", "obelisk", "cadence"} <= set(comps.keys())
    pl = comps["proofline"]
    assert pl["min_version"] == "2.0.0"
    assert "CMakeLists.txt" in pl["native_build_markers"]
    assert pl["editable_rebuild_argv"]
    assert pl["skill_name"] == "proofline"
    assert pl["skill_rel_path"] == "proofline/skills/proofline"
    assert set(comps.keys()) <= set(bootstrap.COMPANION_SPECS.keys())

    # No dead argparse flags in rds/kernel/update.py
    import test_doc_hygiene

    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "kernel" / "update.py") == []


def test_proofline_v23_capability_probe_unbuilt_and_healthy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unbuilt = _make_unbuilt_proofline_v23(tmp_path / "pl_unbuilt")
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(unbuilt))
    monkeypatch.setattr(ops_common.shutil, "which", lambda _cmd: None)
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()

    pr = ops_common.probe_proofline_capabilities(repo_root=tmp_path)
    assert pr["installed"] is True
    assert pr["usable"] is False
    assert pr["version"] == "2.3.0"
    assert pr["native_engine"] is False
    assert pr["needs_native_rebuild"] is True
    assert "pip install -e" in str(pr["rebuild_hint"])
    assert Path(str(pr["skill_dir"])).name == "proofline"
    assert pr["capabilities"]["skill_cli"] is True
    assert pr["capabilities"]["capture"] is False

    lvl, lbl = ops_common.format_proofline_env_status(repo_root=tmp_path)
    assert lvl == "WARN" and "REBUILD_NEEDED" in lbl

    # doctor._check_env preserves OK in brief mode and escalates WARN in detailed mode
    monkeypatch.setattr(doctor, "REPO_ROOT", tmp_path)
    st_brief, msg_brief = doctor._check_env(detailed=False)
    st_det, msg_det = doctor._check_env(detailed=True)
    assert st_brief == "OK" and "proofline=REBUILD_NEEDED(" in msg_brief
    assert st_det == "WARN" and "proofline=REBUILD_NEEDED(" in msg_det

    # Healthy v2.3.0 package exposes all v2.3.0 capabilities
    healthy = _make_healthy_proofline_v23(tmp_path / "pl_healthy")
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(healthy))
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()

    pr_ok = ops_common.probe_proofline_capabilities(repo_root=tmp_path)
    assert pr_ok["installed"] is True
    assert pr_ok["usable"] is True
    assert pr_ok["version"] == "2.3.0"
    assert pr_ok["native_engine"] is True
    assert pr_ok["needs_native_rebuild"] is False
    assert all(pr_ok["capabilities"].values())
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()


def test_formal_check_refuses_broken_proofline_and_surfaces_rebuild_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unbuilt = _make_unbuilt_proofline_v23(tmp_path / "pl_broken_fc")
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(unbuilt))
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()

    monkeypatch.setattr(formal_check.shutil, "which", lambda _cmd: None)
    assert formal_check._import_proofline(root=tmp_path) is None
    res = formal_check._run_proofline_hardware(hardware="a100_80gb", py_module=None, root=tmp_path)
    assert res["ok"] is True
    assert res["skipped"] is True
    assert res["needs_native_rebuild"] is True
    assert "pip install -e" in res["rebuild_hint"]
    assert "needs rebuild" in res["note"]
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()


def test_distributed_update_ff_only_rebuild_dirty_diverged_and_pinned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = {
        "schema": "rds-companions/v1",
        "self": {"name": "rds", "branch": "main"},
        "companions": {
            "proofline": {
                "repo": "https://example.invalid/proofline",
                "branch": "main",
                "min_version": "2.0.0",
                "env_root_keys": [],
                "local_dir_names": [],
                "native_build_markers": ["CMakeLists.txt"],
                "editable_rebuild_argv": ["{python}", "-m", "pip", "install", "-e", "{local_root}"],
                "skill_name": "proofline",
                "skill_rel_path": "proofline/skills/proofline",
            }
        },
    }
    _, rds_clone = _init_git_pair(
        tmp_path,
        "rds_repo",
        {
            "companions.json": json.dumps(manifest, indent=2),
            "pyproject.toml": '[project]\nname = "rds"\nversion = "9.3.0"\n',
        },
    )
    bare_pl, pl_clone = _init_git_pair(
        tmp_path,
        "proofline_repo",
        {
            "CMakeLists.txt": "cmake_minimum_required(VERSION 3.24)\n# v1\n",
            "pyproject.toml": '[project]\nname = "proofline"\nversion = "2.3.0"\n',
            "proofline/__init__.py": (
                "__version__ = '2.3.0'\n"
                "GPU_PRESETS = {'a100_80gb': {}}\n"
                "def parse_device_spec(s): return {'name': s}\n"
            ),
            "proofline/skills/proofline/SKILL.md": "---\nname: proofline\n---\n# Skill\n",
        },
    )
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(pl_clone))
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()

    # Push a native C++ update to upstream proofline bare repo
    pusher = tmp_path / "pl_pusher"
    subprocess.run(["git", "clone", "-b", "main", str(bare_pl), str(pusher)], capture_output=True, check=True)
    (pusher / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.24)\n# v2 native\n", encoding="utf-8")
    (pusher / "src").mkdir(exist_ok=True)
    (pusher / "src" / "kernel.cpp").write_text("int k() { return 1; }\n", encoding="utf-8")
    _git(pusher, "add", ".")
    _git(pusher, "commit", "-m", "native update")
    _git(pusher, "push", "origin", "main")

    prof = {"companions": {"proofline": {"root": str(pl_clone)}}}
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)

    # 1) Online check sees behind == 1
    chk = rds_update.check_updates(repo_root=rds_clone, only=["proofline"], online=True, profile=prof, home=home)
    pl_c = chk["components"][0]
    assert pl_c["status"] == "update_available"
    assert pl_c["git"]["behind"] == 1

    # 2) Apply fast-forwards and triggers editable rebuild on CMakeLists.txt/.cpp change
    rebuilds: list[list[str]] = []
    real_run = subprocess.run

    def _runner(argv, **kw):
        if "pip" in argv:
            rebuilds.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="rebuilt ok\n", stderr="")
        return real_run(argv, **kw)

    res = rds_update.apply_updates(
        repo_root=rds_clone,
        only=["proofline"],
        profile=prof,
        home=home,
        runner=_runner,
    )
    assert res["ok"] is True
    assert res["actions"][0]["action"] == "updated_and_rebuilt"
    assert len(rebuilds) == 1
    assert (pl_clone / "src" / "kernel.cpp").is_file()

    # 3) Dirty tree fails closed and leaves local edits untouched
    dirty_file = pl_clone / "CMakeLists.txt"
    dirty_file.write_text("# local unsaved edit\n", encoding="utf-8")
    chk_dirty = rds_update.check_updates(repo_root=rds_clone, only=["proofline"], online=False, profile=prof, home=home)
    assert chk_dirty["components"][0]["status"] == "dirty_blocked"
    res_dirty = rds_update.apply_updates(repo_root=rds_clone, only=["proofline"], profile=prof, home=home, runner=_runner)
    assert res_dirty["ok"] is False
    assert res_dirty["actions"][0]["action"] == "skipped_dirty"
    assert dirty_file.read_text(encoding="utf-8") == "# local unsaved edit\n"

    # 4) Diverged local branch fails closed under git pull --ff-only
    _git(pl_clone, "add", "CMakeLists.txt")
    _git(pl_clone, "commit", "-m", "local diverge")
    (pusher / "CMakeLists.txt").write_text("# upstream diverge\n", encoding="utf-8")
    _git(pusher, "add", "CMakeLists.txt")
    _git(pusher, "commit", "-m", "upstream diverge")
    _git(pusher, "push", "origin", "main")
    head_before = _git(pl_clone, "rev-parse", "HEAD")
    res_div = rds_update.apply_updates(repo_root=rds_clone, only=["proofline"], profile=prof, home=home, runner=_runner)
    assert res_div["ok"] is False
    assert res_div["actions"][0]["action"] == "pull_failed"
    assert _git(pl_clone, "rev-parse", "HEAD") == head_before

    # 5) Pinned companion is skipped cleanly
    pinned_prof = {"companions": {"proofline": {"root": str(pl_clone), "pin": "2.2.0"}}}
    chk_pin = rds_update.check_updates(repo_root=rds_clone, only=["proofline"], online=False, profile=pinned_prof, home=home)
    assert chk_pin["components"][0]["status"] == "pinned"
    res_pin = rds_update.apply_updates(
        repo_root=rds_clone, only=["proofline"], profile=pinned_prof, home=home, runner=_runner
    )
    assert res_pin["ok"] is True
    assert res_pin["actions"][0]["action"] == "pinned"
    __import__('rds.compute.proofline', fromlist=['_evict_proofline_modules'])._evict_proofline_modules()


def test_companion_skill_sync_non_destructive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pl_root = _make_unbuilt_proofline_v23(tmp_path / "proofline_sk")
    monkeypatch.setenv("RDS_PROOFLINE_ROOT", str(pl_root))
    home = tmp_path / "home"
    (home / ".claude" / "skills").mkdir(parents=True)
    custom_dir = home / ".codex" / "skills" / "proofline"
    custom_dir.mkdir(parents=True)
    (custom_dir / "SKILL.md").write_text("my-custom-skill\n", encoding="utf-8")

    prof = {"companions": {"proofline": {"root": str(pl_root)}}}
    first = rds_update.sync_companion_skills(repo_root=ROOT, profile=prof, home=home)
    by_target = {Path(r["target"]).parent.parent.name: r["action"] for r in first if r.get("target")}
    assert by_target[".claude"] == "linked"
    assert by_target[".codex"] == "skipped_copy"
    assert (custom_dir / "SKILL.md").read_text(encoding="utf-8") == "my-custom-skill\n"
    assert sync_skills.link_state(home / ".claude" / "skills" / "proofline", pl_root / "proofline" / "skills" / "proofline") == "linked"

    # Second call is idempotent
    second = rds_update.sync_companion_skills(repo_root=ROOT, profile=prof, home=home)
    by_target_2 = {Path(r["target"]).parent.parent.name: r["action"] for r in second if r.get("target")}
    assert by_target_2[".claude"] == "already_linked"
    assert by_target_2[".codex"] == "skipped_copy"


def test_rds_cli_update_routing_and_v930_readability_guard(capsys: pytest.CaptureFixture[str]) -> None:
    rc1 = rds_cli.main(["ops", "update", "--check", "--json", "--only", "rds"])
    out1 = capsys.readouterr().out
    assert rc1 == 0
    data1 = json.loads(out1)
    assert data1["schema"] == "rds-companions/v1"
    assert data1["components"][0]["name"] == "rds"

    rc2 = rds_cli.main(["update", "--check", "--only", "rds"])
    out2 = capsys.readouterr().out
    assert rc2 == 0 and "RDS UPDATE CHECK" in out2

    with pytest.raises(SystemExit) as exc:
        rds_update.main(["--check", "--apply"])
    assert exc.value.code == 2

    # Readability guard on v9.3.0 core modules
    for rel in ("rds/kernel/update.py", "rds/compute/hardware.py"):
        lines = (ROOT / rel).read_text(encoding="utf-8-sig").splitlines()
        assert len(lines) <= 1_000, f"{rel} exceeded 1,000L cap"
        over_180 = [i + 1 for i, ln in enumerate(lines) if len(ln) > 180]
        assert over_180 == [], f"{rel} has >180-char lines: {over_180}"
