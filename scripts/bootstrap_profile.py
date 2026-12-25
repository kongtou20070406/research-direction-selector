"""Local profile creation/upgrade, global CLI shim installer, and zero-glue project onboarding."""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

REPO = Path(__file__).resolve().parents[1]
_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import rds_fs_util  # noqa: E402
import rds_profile  # noqa: E402
import rds_resources  # noqa: E402
import rds_storage  # noqa: E402


def _check_brief(project_dir: Path, repo: Path = REPO) -> tuple[bool, list[str]]:
    spec = importlib.util.spec_from_file_location("experience_brief", repo / "scripts" / "experience_brief.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.check_config(project_dir)


def _auto_detect_frontier_worker(data: dict[str, Any]) -> tuple[str, list[str]]:
    """Auto-select a portable default `frontier-worker` model & `research` pool across any user/device."""
    models_map = data.get("models") if isinstance(data.get("models"), dict) else {}
    pools = data.get("quota_pools") if isinstance(data.get("quota_pools"), dict) else {}
    existing_fw = str(models_map.get("frontier-worker") or "").strip()
    existing_pool = [str(x).strip() for x in (pools.get("research") or []) if str(x).strip()]
    if existing_fw and existing_pool:
        return existing_fw, existing_pool
    cands: list[str] = []
    for role in ("frontier-worker", "research-worker", "pi-worker", "independent-reviewer", "engineering-worker"):
        val = str(models_map.get(role) or "").strip()
        if val and val not in cands:
            cands.append(val)
    for tier in ("research", "review", "fast", "coding"):
        for m in (pools.get(tier) or []):
            s = str(m).strip()
            if s and s not in cands:
                cands.append(s)
    if not cands:
        api_key, _, default_m = rds_profile.openai_http_credentials()
        if api_key and default_m:
            cands.append(default_m)
    chosen = existing_fw or (cands[0] if cands else "")
    pool = existing_pool or cands[:4]
    return chosen, pool


def _default_resource_guard() -> dict[str, Any]:
    guard = rds_resources.compute_resource_guard(rds_resources.probe_machine_resources())
    return {
        "auto_probed": True,
        "max_cpu_threads": guard["max_cpu_threads"],
        "max_cpu_fraction": 0.50,
        "min_free_cores": 4,
        "process_priority": guard["process_priority"],
        "max_vram_fraction": guard["vram_fraction"],
        "min_free_vram_gb": guard["min_free_vram_gb"],
        "min_free_ram_gb": guard["min_free_ram_gb"],
    }


def _default_storage_guard() -> dict[str, Any]:
    st_guard = rds_storage.resolve_storage_guard(scan_scratch=False)
    return {
        "auto_probed": True,
        "hot_weights_root": st_guard.get("hot_weights_root", ""),
        "cold_archive_root": st_guard.get("cold_archive_root", ""),
        "system_min_free_gb": st_guard.get("system_min_free_gb", 50.0),
        "system_scratch_max_gb": st_guard.get("system_scratch_max_gb", 5.0),
    }


def write_local_profile(
    profile_path: Path,
    *,
    pointer_path: Path = rds_profile.POINTER_FILE,
    vault: Path | None = None,
    lead_model: str = "",
    worker_model: str = "",
    provider_backend: str = "",
    dashboard_format: str = "html",
    enable_frontier_brain: bool = False,
    force: bool = False,
) -> tuple[str, Path]:
    """Create ~/.config/rds/profile.json and pointer file without clobbering an existing profile unless forced."""
    if not force and pointer_path.is_file():
        existing = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()
        if existing.is_file():
            return "kept", existing
    payload: dict[str, Any] = {
        "id": "local",
        "rds_version": rds_profile.current_rds_version(),
        "dashboard_format": dashboard_format,
        "local_resource_guard": _default_resource_guard(),
        "storage_guard": _default_storage_guard(),
    }
    if provider_backend.strip() and provider_backend.strip() != "auto":
        payload["provider_backend"] = provider_backend.strip()
    if vault is not None:
        payload["vault"] = vault.resolve().as_posix()
    models: dict[str, str] = {}
    if lead_model.strip():
        models["lead"] = lead_model.strip()
    if worker_model.strip():
        models["engineering-worker"] = worker_model.strip()
        models.setdefault("frontier-worker", worker_model.strip())
    if models:
        payload["models"] = models
    fw_m, res_pool = _auto_detect_frontier_worker(payload)
    if fw_m:
        payload.setdefault("models", {})["frontier-worker"] = fw_m
        payload.setdefault("models", {}).setdefault("research-worker", fw_m)
    if res_pool:
        payload.setdefault("quota_pools", {})["research"] = res_pool
    if enable_frontier_brain:
        payload["frontier_alignment"] = {
            "enabled": True,
            "auto_spawn": True,
            "days": 365,
            "max_papers": 10,
            "cooldown_sec": 300,
            "ttl_hours": 12,
            "auto_save_papers": True,
        }
    rds_fs_util.atomic_write_json(profile_path, payload, indent=2, fsync=True)
    rds_fs_util.atomic_write_text(pointer_path, str(profile_path.resolve()) + "\n", encoding="utf-8", newline="\n")
    return "written", profile_path.resolve()


def upgrade_local_profile(
    profile_path: Path,
    *,
    pointer_path: Path,
    vault: Path | None = None,
) -> tuple[str, Path, list[str]]:
    """Non-destructively backfill newly introduced guardrails and bump `rds_version` in an existing profile."""
    target = profile_path
    if pointer_path.is_file():
        cand = Path(pointer_path.read_text(encoding="utf-8-sig").strip()).expanduser()
        if cand.is_file():
            target = cand
    if not target.is_file():
        st, out = write_local_profile(target, pointer_path=pointer_path, vault=vault, force=False)
        return st, out, ["created_fresh_profile"]
    try:
        loaded = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"profile {target} is corrupt or unreadable ({exc}); refused to overwrite") from exc
    if not isinstance(loaded, dict):
        raise ValueError(
            f"profile {target} root is {type(loaded).__name__} (expected JSON object); refused to overwrite"
        )
    data = dict(loaded)
    added: list[str] = []
    if "local_resource_guard" not in data:
        data["local_resource_guard"] = _default_resource_guard()
        added.append("local_resource_guard")
    if "storage_guard" not in data:
        data["storage_guard"] = _default_storage_guard()
        added.append("storage_guard")
    if vault is not None and not data.get("vault"):
        data["vault"] = vault.resolve().as_posix()
        added.append("vault")
    fw_m, res_pool = _auto_detect_frontier_worker(data)
    if fw_m and not (isinstance(data.get("models"), dict) and data["models"].get("frontier-worker")):
        data.setdefault("models", {})["frontier-worker"] = fw_m
        added.append(f"models.frontier-worker={fw_m}")
    if res_pool and not (isinstance(data.get("quota_pools"), dict) and data["quota_pools"].get("research")):
        data.setdefault("quota_pools", {})["research"] = res_pool
        added.append("quota_pools.research")
    new_ver = rds_profile.current_rds_version()
    if data.get("rds_version") != new_ver:
        data["rds_version"] = new_ver
        added.append(f"rds_version={new_ver}")
    rds_fs_util.atomic_write_json(target, data, indent=2, fsync=True)
    return "upgraded", target.resolve(), added


def install_global_cli_shim(
    repo: Path = REPO,
    bin_dir: Path | None = None,
    *,
    home: Path | None = None,
    platform_name: str | None = None,
    python_exe: str | None = None,
) -> dict[str, Any]:
    """Install a portable global `rds` CLI shim into ~/.local/bin (Windows .cmd / POSIX sh)."""
    h = Path(home) if home is not None else Path.home()
    target_dir = Path(bin_dir) if bin_dir is not None else (h / ".local" / "bin")
    target_dir.mkdir(parents=True, exist_ok=True)
    is_win = (platform_name if platform_name is not None else os.name) == "nt"
    py = str(python_exe or sys.executable)
    cli_path = str((Path(repo).resolve() / "scripts" / "rds_cli.py"))
    if is_win:
        shim = target_dir / "rds.cmd"
        body = f'@echo off\r\nset PYTHONDONTWRITEBYTECODE=1\r\n"{py}" -E -s -X utf8 -B "{cli_path}" %*\r\n'
        shim.write_bytes(body.encode("utf-8"))
    else:
        shim = target_dir / "rds"
        body = (
            "#!/bin/sh\n"
            "export PYTHONDONTWRITEBYTECODE=1\n"
            f"exec {shlex.quote(py)} -E -s -X utf8 -B {shlex.quote(cli_path)} \"$@\"\n"
        )
        shim.write_text(body, encoding="utf-8", newline="\n")
        try:
            shim.chmod(0o755)
        except OSError:
            pass
    raw_path = os.environ.get("PATH", "")
    norm_target = os.path.normcase(str(target_dir.resolve()))
    on_path = False
    for entry in raw_path.split(os.pathsep):
        if not entry.strip():
            continue
        try:
            if os.path.normcase(str(Path(entry).expanduser().resolve())) == norm_target:
                on_path = True
                break
        except OSError:
            continue
    hint = (
        f"add {target_dir} to your PATH to run `rds` from any directory"
        if not on_path
        else f"`rds` is ready on PATH ({shim})"
    )
    return {
        "ok": True,
        "shim_path": str(shim),
        "bin_dir": str(target_dir),
        "on_path": on_path,
        "hint": hint,
    }


def init_project(
    project_dir: Path,
    *,
    name: str,
    mode: str,
    vault: Path | None = None,
    role: str = "research",
    paper_dir: Path | None = None,
    shared_repo: Path | None = None,
    memory_dir: Path | None = None,
    repo: Path = REPO,
) -> dict[str, Any]:
    """Onboard a project (probe / paper / program) with zero glue scripts; --vault is optional."""
    if mode not in ("probe", "paper", "program"):
        raise ValueError(f"unsupported mode: {mode}")
    if role not in ("research", "tool"):
        raise ValueError(f"unsupported role: {role}")
    proj = project_dir.resolve()
    proj.mkdir(parents=True, exist_ok=True)

    k_paths: list[str] = []
    vroot: Path | None = vault.resolve() if vault is not None else None
    reg_path: Path | None = None
    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        data_dir.mkdir(parents=True, exist_ok=True)
        cross = data_dir / "跨项目.jsonl"
        if not cross.exists():
            cross.write_text("", encoding="utf-8")
        k_paths.append(cross.as_posix())
        local_kb = data_dir / f"{name}.jsonl"
        if local_kb.is_file():
            k_paths.append(local_kb.as_posix())

    checklists = {
        "probe": "- 灵感探针：用最简可复现实验、小反例或预言机基准快速验证关键假说，只报告实际跑过的结果。",
        "paper": "- 专题成文：正文与视觉由主模型负责；日常 arXiv 出 PDF，用 % gate-sorry/TBD 记清待补数，定稿前清零。",
        "program": "- 长期科学探索：开干前定好可证伪假说、干净基线和判错线；探索与修错免卡，正负发现沉淀入知识库。",
    }
    nb_path = proj / "NOTEBOOK.md"
    if not nb_path.exists():
        nb_path.write_text(
            "# Project Notebook\n\n"
            "<!-- Keep <=40 lines; update in place rather than appending logs. -->\n\n"
            "## Verified Core Mechanisms & Lemmas\n"
            "- (Record ablation-verified mechanisms, proved invariants, and what breaks when removed.)\n\n"
            "## Reusable Code, Formal & Eval Entrypoints\n"
            "- (List canonical reference/, engine/, eval/, or proof/benchmark paths; reuse before writing new scripts.)\n\n"
            "## Recent Probe Findings & Ruled-Out Pitfalls\n"
            "- (Jot down uncarded probe numbers, counterexamples, and dead ends immediately.)\n",
            encoding="utf-8",
        )

    brief_path = proj / ".agents" / "brief.json"
    if not brief_path.is_file() or not brief_path.read_text(encoding="utf-8").strip():
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        cfg: dict[str, Any] = {
            "project": name,
            "mode": mode,
            "notebook": "NOTEBOOK.md",
            "knowledge": k_paths,
            "checklist": checklists[mode],
        }
        if memory_dir is not None:
            cfg["memory_dir"] = memory_dir.resolve().as_posix()
        brief_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if shared_repo is not None:
        sroot = shared_repo.resolve()
        sroot.mkdir(parents=True, exist_ok=True)
        template = repo / "skills" / "research-gate" / "assets" / "shared-repo"
        for src in template.rglob("*"):
            if src.is_file():
                dst = sroot / src.relative_to(template)
                if not dst.exists():
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)

    if role == "research":
        starters = {
            "GOAL.md": (
                f"# {name} — Research Goal\n\n- Mode: `{mode}`\n- Core problem & falsifiable criterion:\n"
                "  - (Define what counts as a real advance and what would falsify the current direction.)\n"
            ),
            "BELIEFS.md": (
                f"# {name} — Working Beliefs & Falsification Log\n\n"
                "| ID | Claim | Status | Evidence / Falsifier |\n"
                "|---|---|---|---|\n"
                "| B1 | (State first testable assumption) | open | (Link probe or run) |\n"
            ),
            "RESULTS.json": json.dumps({"project": name, "mode": mode, "metrics": {}}, ensure_ascii=False, indent=2) + "\n",
        }
        for fname, content in starters.items():
            fp = proj / fname
            if not fp.exists():
                fp.write_text(content, encoding="utf-8")

    reg_issues: list[str] = []
    if vroot is not None:
        data_dir = vroot / "知识库" / "_数据"
        lib = f"{name}成果库" if role == "research" else ""
        if lib:
            (vroot / lib / "论文草稿").mkdir(parents=True, exist_ok=True)
            home = vroot / lib / "00-总览（先看这页）.md"
            if not home.exists():
                home.write_text(f"# {name} 成果库总览\n\n- 项目模式：`{mode}`\n", encoding="utf-8")

        reg_path = data_dir / "项目.json"
        reg: dict[str, Any] | None = {}
        if reg_path.is_file():
            try:
                loaded = json.loads(reg_path.read_text(encoding="utf-8-sig"))
                if not isinstance(loaded, dict):
                    reg = None
                    reg_issues.append(
                        f"registry {reg_path} root is {type(loaded).__name__} (expected JSON object); refused to overwrite"
                    )
                else:
                    reg = loaded
            except (OSError, ValueError) as exc:
                reg = None
                reg_issues.append(f"registry {reg_path} is corrupt or unreadable ({exc}); refused to overwrite")
        if reg is not None:
            entry = dict(reg.get(name, {})) if isinstance(reg.get(name), dict) else {}
            entry.update({"role": role, "status": "active", "root": proj.as_posix(), "mode": mode})
            if lib:
                entry["library"] = lib
            pdir = paper_dir.resolve() if paper_dir is not None else (proj if (proj / "paper_gate.json").is_file() else None)
            if pdir is not None:
                pdirs = list(entry.get("paper_dirs", [])) if isinstance(entry.get("paper_dirs"), list) else []
                if pdir.as_posix() not in pdirs:
                    pdirs.append(pdir.as_posix())
                entry["paper_dirs"] = pdirs
            if shared_repo is not None:
                entry["shared_repo"] = shared_repo.resolve().as_posix()
            reg[name] = entry
            rds_fs_util.atomic_write_json(reg_path, reg, indent=2, fsync=True)

    ok, issues = _check_brief(proj, repo=repo)
    all_issues = [*issues, *reg_issues]
    return {"ok": ok and not reg_issues, "issues": all_issues, "brief": brief_path, "registry": reg_path}
