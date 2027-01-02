"""Dual positive & negative tests for RDS v8.5 cross-device storage tiering & scratch guardrails."""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (str(ROOT / "scripts"), str(ROOT / "extras" / "ops")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from rds.kernel import fs as rds_storage  # noqa: E402  # noqa: E402


def test_storage_tier_selection_prefers_non_system_ssd_and_hdd():
    vols = [
        {"mount": "C:/", "media": "SSD", "bus": "NVMe", "total_gb": 1900.0, "free_gb": 320.0, "is_system": True},
        {"mount": "D:/", "media": "SSD", "bus": "NVMe", "total_gb": 1900.0, "free_gb": 460.0, "is_system": False},
        {"mount": "E:/", "media": "HDD", "bus": "SATA", "total_gb": 7450.0, "free_gb": 5500.0, "is_system": False},
    ]
    g = rds_storage.compute_storage_guard(vols, scratch_scan={"total_gb": 1.2, "heavy_files": 0, "top_dirs": []})
    assert g["hot_weights_root"] == "D:/rds_hot" and g["hot_media"] == "SSD"
    assert g["cold_archive_root"] == "E:/ResearchArchive" and g["cold_media"] == "HDD"
    assert g["alerts"] == []
    assert g["env_overrides"]["RDS_HOT_WEIGHTS_DIR"] == "D:/rds_hot"

    # Profile overrides take precedence
    g_ov = rds_storage.compute_storage_guard(
        vols,
        profile={"storage_guard": {"hot_weights_root": "D:/custom_hot", "cold_archive_root": "E:/custom_cold", "system_scratch_max_gb": 3.0}},
        scratch_scan={"total_gb": 0.5, "heavy_files": 0, "top_dirs": []},
    )
    assert g_ov["hot_weights_root"] == "D:/custom_hot" and g_ov["cold_archive_root"] == "E:/custom_cold"
    assert g_ov["system_scratch_max_gb"] == 3.0


def test_storage_guard_alerts_on_low_system_drive_and_bloated_scratch():
    vols = [
        {"mount": "C:/", "media": "SSD", "bus": "NVMe", "total_gb": 500.0, "free_gb": 22.0, "is_system": True},
        {"mount": "D:/", "media": "SSD", "bus": "NVMe", "total_gb": 1000.0, "free_gb": 15.0, "is_system": False},
    ]
    g = rds_storage.compute_storage_guard(
        vols,
        scratch_scan={"total_gb": 18.4, "heavy_files": 4, "top_dirs": [{"id": "conv1", "gb": 18.4}]},
    )
    assert len(g["alerts"]) == 3
    joined = " | ".join(g["alerts"])
    assert "系统盘 C:/" in joined and "热权重固态盘 D:/" in joined and "18.4 GB" in joined

    # Also flags heavy weight files even below total GB cap
    g_heavy = rds_storage.compute_storage_guard(
        [{"mount": "C:/", "media": "SSD", "bus": "NVMe", "total_gb": 1000.0, "free_gb": 300.0, "is_system": True}],
        scratch_scan={"total_gb": 0.2, "heavy_files": 2, "top_dirs": []},
    )
    assert len(g_heavy["alerts"]) == 1 and "2 个 >=50MB" in g_heavy["alerts"][0]


def test_scan_agent_scratch_counts_real_files_and_detects_heavy_weights(tmp_path):
    brain = tmp_path / "brain"
    scr = brain / "conv_abc" / "scratch"
    scr.mkdir(parents=True)
    (scr / "notes.txt").write_text("hello", encoding="utf-8")
    (scr / "model.pt").write_bytes(b"\x00" * (2 * 1024 * 1024))  # 2 MiB

    res = rds_storage.scan_agent_scratch(brain_root=brain, heavy_mb=1.0)
    assert res["heavy_files"] == 1
    assert res["total_gb"] >= 0.0

    # Empty or missing root degrades gracefully
    empty_res = rds_storage.scan_agent_scratch(brain_root=tmp_path / "missing_brain")
    assert empty_res["total_gb"] == 0.0 and empty_res["heavy_files"] == 0


def test_major_minor_upgrade_reinit_detection_and_nondestructive_upgrade(tmp_path):
    import bootstrap  # noqa: E402
    from rds.kernel import profile as rds_profile  # noqa: E402  # noqa: E402
    import skill_router  # noqa: E402

    # 1. Major or minor upgrade triggers reinit; patch upgrade does NOT nag
    assert rds_profile.check_upgrade_reinit({"rds_version": "8.4.1", "vault": "/v"}, current_version="8.5.0")["needed"] is True
    assert rds_profile.check_upgrade_reinit({"rds_version": "8.5.0", "vault": "/v"}, current_version="9.0.0")["needed"] is True
    assert rds_profile.check_upgrade_reinit({"rds_version": "8.5.0", "vault": "/v"}, current_version="8.5.3")["needed"] is False
    assert rds_profile.check_upgrade_reinit({"vault": "/v"}, current_version="8.5.0")["needed"] is True  # legacy profile missing version

    # 2. Non-destructive upgrade preserves custom settings, adds new guardrails, and bumps rds_version
    prof_p = tmp_path / "profile.json"
    ptr_p = tmp_path / "profile_path"
    prof_p.write_text(json.dumps({"id": "custom", "rds_version": "8.3.0", "vault": "/my/vault", "models": {"lead": "m1"}}), encoding="utf-8")
    ptr_p.write_text(str(prof_p), encoding="utf-8")

    # Non-destructive upgrade preserves custom settings, adds new guardrails, and bumps rds_version (`[RDS Upgrade]` hook retired in PR #551)
    state, out_p, added = bootstrap.upgrade_local_profile(prof_p, pointer_path=ptr_p)
    assert state == "upgraded" and out_p == prof_p.resolve()
    upgraded = json.loads(prof_p.read_text(encoding="utf-8"))
    assert upgraded["vault"] == "/my/vault" and upgraded["models"] == {"lead": "m1"}  # custom fields preserved!
    assert "local_resource_guard" in upgraded and "storage_guard" in upgraded
    assert upgraded["rds_version"] == rds_profile.current_rds_version()
    assert any(a.startswith("rds_version=") for a in added)

    # Hook is silent after upgrade completes
    rds_profile._load_cached.cache_clear()
    hook_after = skill_router.build_hook_output("hello", cwd=tmp_path, profile_path=prof_p)
    assert "[RDS Upgrade]" not in hook_after
