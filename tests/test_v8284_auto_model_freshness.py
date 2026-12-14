"""Regression gates for v8.28.4 auto model-family freshness and atomic profile sync."""

from __future__ import annotations

import copy
import json
import stat
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import quota_router as qr
import rds_profile


def _profile(pool: list[str]) -> dict:
    return {"quota_pools": {"coding": pool}}


def _select(pool: list[str], online: set[str], **kwargs) -> dict:
    kwargs.setdefault("cooldowns", {})
    return qr.select_model(
        "auto:coding",
        profile=_profile(pool),
        quotas=[],
        online_models=online,
        allow_network=False,
        **kwargs,
    )


def _write_profile(tmp_path: Path, monkeypatch, data: dict) -> Path:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(rds_profile, "resolve_profile_path", lambda: path)
    return path


@pytest.mark.parametrize(
    ("model", "online", "expected"),
    [
        ("gpt-6-astra", {"gpt-6.3-astra"}, "gpt-6.3-astra"),
        ("gpt-6-astra", {"gpt-6.0-astra"}, "gpt-6-astra"),
        ("gpt-6.0-astra", {"gpt-6-astra"}, "gpt-6.0-astra"),
        ("gpt-6-astra", {"gpt-6.0.1-astra"}, "gpt-6.0.1-astra"),
        ("gpt-5-astra", {"gpt-6-astra"}, "gpt-6-astra"),
        ("gpt-6.3-astra", {"gpt-6-astra"}, "gpt-6.3-astra"),
    ],
)
def test_gate_01_numeric_tuple_ordering_and_zero_normalization(model, online, expected):
    assert qr.resolve_latest_in_family(model, online) == expected


@pytest.mark.parametrize("suffix", ["sol", "luna", "healthcare"])
def test_gate_02_gpt_upgrade_never_changes_variant(suffix):
    model = f"gpt-6-{suffix}"
    assert qr.resolve_latest_in_family(model, {f"gpt-6.3-{suffix}", "gpt-6.3-astra"}) == model
    assert qr.resolve_latest_in_family("gpt-6-astra", {f"gpt-6.3-{suffix}", "gpt-6.3-astra-healthcare"}) == "gpt-6-astra"


def test_gate_03_claude_date_pin_and_family_separation():
    pinned = "claude-sonnet-4-5-20250929"
    assert qr.resolve_latest_in_family(pinned, {"claude-sonnet-4-6"}) == pinned
    assert qr.resolve_latest_in_family("claude-sonnet-4-5", {"claude-sonnet-4-6"}) == "claude-sonnet-4-6"
    assert qr.resolve_latest_in_family("claude-sonnet-4-5", {"claude-opus-4-6"}) == "claude-sonnet-4-5"
    assert qr.resolve_latest_in_family("claude-sonnet-4-6", {"claude-sonnet-4-5"}) == "claude-sonnet-4-6"
    assert qr.resolve_latest_in_family("claude-sonnet-4-5", {"claude-sonnet-4-6-20260101"}) == "claude-sonnet-4-5"


def test_gate_04_gemini_preview_suffix_is_part_of_family():
    assert qr.resolve_latest_in_family("gemini-3.1-pro-preview", {"gemini-3.2-pro-preview"}) == "gemini-3.2-pro-preview"
    assert qr.resolve_latest_in_family("gemini-3.1-pro-preview", {"gemini-3.2-pro", "gemini-3.2-flash-preview"}) == "gemini-3.1-pro-preview"
    assert qr.resolve_latest_in_family("gemini-3.1-pro", {"gemini-3.2-pro-preview"}) == "gemini-3.1-pro"
    assert qr.resolve_latest_in_family("gemini-3.1-flash-preview", {"gemini-3.2-pro-preview"}) == "gemini-3.1-flash-preview"


def test_gate_05_step_is_permanent_noop():
    assert qr.resolve_latest_in_family("step-5", {"step-6", "stepthesis/step-6"}) == "step-5"
    assert qr.resolve_latest_in_family("stepthesis/step-5", {"step-6", "stepthesis/step-6"}) == "stepthesis/step-5"


def test_gate_06_provider_bare_qualified_and_tag_preservation():
    assert qr.resolve_latest_in_family("codex/gpt-6-astra@fast", {"codex/gpt-6.3-astra"}) == "codex/gpt-6.3-astra@fast"
    assert qr.resolve_latest_in_family("gpt-6-astra@fast", {"codex/gpt-6.3-astra"}) == "gpt-6-astra@fast"
    assert qr.resolve_latest_in_family("codex/gpt-6-astra@fast", {"claude/gpt-6.3-astra"}) == "codex/gpt-6-astra@fast"
    assert qr.resolve_latest_in_family("gpt-6-astra@fast", {"gpt-6.3-astra"}) == "gpt-6.3-astra@fast"


@pytest.mark.parametrize("excluded", [{"gpt-6-astra"}, {"gpt-6.3-astra"}, {"codex"}, {"codex/gpt-6-astra"}])
def test_gate_07_exclude_applies_to_original_and_upgraded_names(excluded):
    selected = _select(["codex/gpt-6-astra"], {"codex/gpt-6.3-astra"}, exclude=excluded)
    assert selected["selected"] == ""
    assert selected["ranked"] == []


def test_gate_07_exhausted_fallback_never_selects_excluded_candidate():
    selected = _select(
        ["codex/gpt-6-astra", "claude-sonnet-4-5"],
        {"codex/gpt-6.3-astra", "claude-sonnet-4-6"},
        exclude={"codex/gpt-6.3-astra"},
        cooldowns={
            "codex/gpt-6.3-astra": {"until": time.time() + 600},
            "claude-sonnet-4-6": {"until": time.time() + 600},
        },
    )
    assert selected["selected"] == "claude-sonnet-4-6"


def test_gate_08_old_model_only_cooldown_does_not_block_upgrade():
    selected = _select(
        ["codex/gpt-6-astra"],
        {"codex/gpt-6.3-astra"},
        cooldowns={"codex/gpt-6-astra": {"until": time.time() + 600}},
    )
    assert selected["selected"] == "codex/gpt-6.3-astra"
    assert selected["ranked"][0]["available"] is True


def test_gate_08_provider_cooldown_uses_upgraded_provider():
    selected = _select(
        ["codex/gpt-6-astra"],
        {"codex/gpt-6.3-astra"},
        cooldowns={"codex": {"until": time.time() + 600}},
    )
    assert selected["selected"] == "codex/gpt-6.3-astra"
    assert selected["ranked"][0]["available"] is False
    assert selected["ranked"][0]["summary"] == "429 cooldown"


def test_gate_08_tried_upgraded_model_is_not_selected_again():
    selected = _select(["codex/gpt-6-astra"], {"codex/gpt-6.3-astra"}, exclude={"codex/gpt-6.3-astra"})
    assert selected["selected"] == ""


def test_gate_09_dedup_preserves_first_seen_order_and_profile_structure():
    profile = {
        "quota_pools": {
            "coding": ["gpt-6-astra", "claude-sonnet-4-5", "gpt-6.3-astra", "gpt-6-astra"],
            "review": ["gpt-6-astra"],
        }
    }
    original = copy.deepcopy(profile)
    selected = qr.select_model(
        "auto:coding",
        profile=profile,
        quotas=[],
        online_models={"gpt-6-astra", "gpt-6.3-astra", "claude-sonnet-4-5", "claude-sonnet-4-6"},
        cooldowns={},
        allow_network=False,
    )
    assert [item["model"] for item in selected["ranked"]] == ["gpt-6.3-astra", "claude-sonnet-4-6"]
    assert [item["order"] for item in selected["ranked"]] == [0, 1]
    assert profile == original


@pytest.mark.parametrize("flag", ["missing", None, False])
def test_gate_10_role_model_flag_missing_none_false_is_noop(monkeypatch, flag):
    profile = {"models": {"engineering-worker": "gpt-6-astra"}}
    if flag != "missing":
        profile["auto_model_freshness"] = flag
    monkeypatch.setattr(rds_profile, "load_profile", lambda: profile)
    monkeypatch.delenv("RDS_MODEL_ENGINEERING_WORKER", raising=False)

    def forbidden_fetch(**kwargs):
        pytest.fail("cache fetch must not run when freshness is disabled")

    fake = SimpleNamespace(fetch_gateway_state=forbidden_fetch, resolve_latest_in_family=qr.resolve_latest_in_family)
    monkeypatch.setattr(rds_profile, "_quota_router_mod", lambda: fake)
    assert rds_profile.role_model("engineering-worker") == "gpt-6-astra"


def test_gate_10_role_model_upgrades_resolved_target_with_fresh_cache_only(monkeypatch):
    profile = {"auto_model_freshness": True, "models": {"engineering-worker": "gpt-6-astra"}}
    monkeypatch.setattr(rds_profile, "load_profile", lambda: profile)
    monkeypatch.delenv("RDS_MODEL_ENGINEERING_WORKER", raising=False)
    calls = []

    def fetch(**kwargs):
        calls.append(kwargs)
        return [], {"gpt-6.3-astra"}

    fake = SimpleNamespace(fetch_gateway_state=fetch, resolve_latest_in_family=qr.resolve_latest_in_family)
    monkeypatch.setattr(rds_profile, "_quota_router_mod", lambda: fake)
    assert rds_profile.role_model("engineering-worker") == "gpt-6.3-astra"
    assert calls == [{"allow_network": False, "fresh_only": True}]


def test_gate_10_role_model_does_not_upgrade_direct_raw_model(monkeypatch):
    profile = {"auto_model_freshness": True, "models": {}}
    monkeypatch.setattr(rds_profile, "load_profile", lambda: profile)

    def forbidden_fetch(**kwargs):
        pytest.fail("direct raw model must not trigger freshness fetch")

    fake = SimpleNamespace(fetch_gateway_state=forbidden_fetch, resolve_latest_in_family=qr.resolve_latest_in_family)
    monkeypatch.setattr(rds_profile, "_quota_router_mod", lambda: fake)
    assert rds_profile.role_model("gpt-6-astra") == "gpt-6-astra"


@pytest.mark.parametrize("cache_kind", ["missing", "stale", "fresh"])
def test_gate_10_cache_only_fetch_rejects_missing_and_stale_cache(tmp_path, monkeypatch, cache_kind):
    monkeypatch.setenv("RDS_QUOTA_CACHE_DIR", str(tmp_path))
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "freshness_test")
    monkeypatch.delenv("RDS_QUOTA_LIVE_IN_TEST", raising=False)
    monkeypatch.setattr(qr.time, "time", lambda: 1000.0)
    cache_path = tmp_path / "quota_cache.json"
    if cache_kind != "missing":
        timestamp = 1000.0 if cache_kind == "fresh" else 0.0
        cache_path.write_text(
            json.dumps({"ts": timestamp, "quotas": [], "models": ["gpt-6.3-astra"]}),
            encoding="utf-8",
        )
    before = cache_path.read_bytes() if cache_path.exists() else None
    _, online = qr.fetch_gateway_state(allow_network=False, fresh_only=True)
    assert online == ({"gpt-6.3-astra"} if cache_kind == "fresh" else set())
    after = cache_path.read_bytes() if cache_path.exists() else None
    assert after == before


def test_gate_11_sync_empty_online_set_has_no_writes_or_side_effects(tmp_path, monkeypatch):
    path = _write_profile(tmp_path, monkeypatch, {"models": {"worker": "gpt-6-astra"}})
    before = path.read_bytes()

    def forbidden(*args, **kwargs):
        pytest.fail("empty online set must return before network or writes")

    for name in ("_http_get_json", "_atomic_write_profile", "fetch_gateway_state", "load_cooldowns", "record_rate_limit"):
        monkeypatch.setattr(qr, name, forbidden)
    result = qr.sync_profile_models(apply=True, online_models=set())
    assert result == {"ok": False, "applied": False, "changed": 0, "writes": 0, "changes": []}
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_gate_11_sync_skips_alias_keys_and_values_and_updates_pools(tmp_path, monkeypatch):
    data = {
        "models": {
            "engineering-worker": "gpt-6-astra",
            "raw_alias": "independent-reviewer",
            "concrete": "gpt-6-astra",
            "step_pinned": "stepthesis/step-5",
        },
        "quota_pools": {
            "math": ["codex/gpt-6-astra", "stepthesis/step-5"],
            "review": ["codex/gpt-6-astra"],
        },
    }
    path = _write_profile(tmp_path, monkeypatch, data)
    result = qr.sync_profile_models(
        apply=True,
        online_models={"gpt-6.3-astra", "codex/gpt-6.3-astra", "stepthesis/step-6", "independent-reviewer"},
    )
    assert result["ok"] is True
    assert result["writes"] == 1
    assert result["changes"] == [
        {"alias": "concrete", "from": "gpt-6-astra", "to": "gpt-6.3-astra"},
        {"pool": "math", "index": 0, "from": "codex/gpt-6-astra", "to": "codex/gpt-6.3-astra"},
        {"pool": "review", "index": 0, "from": "codex/gpt-6-astra", "to": "codex/gpt-6.3-astra"},
    ]
    updated = json.loads(path.read_text(encoding="utf-8"))
    assert updated["models"]["engineering-worker"] == "gpt-6-astra"
    assert updated["models"]["raw_alias"] == "independent-reviewer"
    assert updated["models"]["concrete"] == "gpt-6.3-astra"
    assert updated["models"]["step_pinned"] == "stepthesis/step-5"
    assert updated["quota_pools"]["math"] == ["codex/gpt-6.3-astra", "stepthesis/step-5"]
    assert updated["quota_pools"]["review"] == ["codex/gpt-6.3-astra"]


def test_gate_11_sync_default_is_dry_run_and_write_error_sets_ok_false(tmp_path, monkeypatch):
    path = _write_profile(tmp_path, monkeypatch, {"models": {"worker": "gpt-6-astra"}})
    before = path.read_bytes()
    dry = qr.sync_profile_models(online_models={"gpt-6.3-astra"})
    assert dry["ok"] is True and dry["changed"] == 1 and dry["applied"] is False and dry["writes"] == 0
    assert path.read_bytes() == before

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(qr, "_atomic_write_profile", fail_write)
    failed = qr.sync_profile_models(apply=True, online_models={"gpt-6.3-astra"})
    assert failed["ok"] is False and failed["applied"] is False and failed["writes"] == 0
    assert "disk full" in failed["error"]


@pytest.mark.parametrize(
    "unsafe",
    [
        {"st_file_attributes": 0x0400},
        {"st_reparse_tag": 0xA000000C},
        {"st_nlink": 2},
        {"st_mode": stat.S_IFLNK},
        {"st_mode": stat.S_IFDIR},
    ],
)
def test_gate_12_atomic_apply_rejects_unsafe_targets(tmp_path, monkeypatch, unsafe):
    path = tmp_path / "profile.json"
    path.write_text("original", encoding="utf-8")
    info = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=1, st_file_attributes=0, st_reparse_tag=0)
    for key, value in unsafe.items():
        setattr(info, key, value)
    monkeypatch.setattr(qr.os, "lstat", lambda target: info)

    def forbidden_temp(*args, **kwargs):
        pytest.fail("unsafe target must be rejected before temp creation")

    monkeypatch.setattr(qr.tempfile, "NamedTemporaryFile", forbidden_temp)
    with pytest.raises(OSError, match="unsafe profile target"):
        qr._atomic_write_profile(path, "replacement")
    assert path.read_text(encoding="utf-8") == "original"


def test_gate_12_atomic_apply_closes_temp_before_replace(tmp_path, monkeypatch):
    path = tmp_path / "profile.json"
    path.write_text("original", encoding="utf-8")
    real_named_temp = qr.tempfile.NamedTemporaryFile
    real_replace = qr.os.replace
    handles = []

    def tracked_temp(*args, **kwargs):
        handle = real_named_temp(*args, **kwargs)
        handles.append(handle)
        return handle

    def checked_replace(source, destination):
        assert handles and handles[-1].closed is True
        return real_replace(source, destination)

    monkeypatch.setattr(qr.tempfile, "NamedTemporaryFile", tracked_temp)
    monkeypatch.setattr(qr.os, "replace", checked_replace)
    qr._atomic_write_profile(path, "replacement")
    assert path.read_text(encoding="utf-8") == "replacement"
    assert list(tmp_path.iterdir()) == [path]


def test_gate_12_atomic_apply_cleans_failure_and_never_directly_overwrites(tmp_path, monkeypatch):
    path = tmp_path / "profile.json"
    path.write_text("original", encoding="utf-8")

    def failed_replace(source, destination):
        raise OSError("replace failed")

    def forbidden_write_text(self, *args, **kwargs):
        pytest.fail("direct overwrite fallback is forbidden")

    monkeypatch.setattr(qr.os, "replace", failed_replace)
    monkeypatch.setattr(Path, "write_text", forbidden_write_text)
    with pytest.raises(OSError, match="replace failed"):
        qr._atomic_write_profile(path, "replacement")
    assert path.read_text(encoding="utf-8") == "original"
    assert list(tmp_path.iterdir()) == [path]


def test_gate_13_cli_rejects_apply_alone_before_io(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("--apply alone must fail before I/O")

    for name in ("clear_cooldowns", "fetch_gateway_state", "sync_profile_models", "build_quota_report", "load_cooldowns"):
        monkeypatch.setattr(qr, name, forbidden)
    monkeypatch.setattr(rds_profile, "load_profile", forbidden)
    with pytest.raises(SystemExit) as excinfo:
        qr.main(["--apply"])
    assert excinfo.value.code == 2


def test_gate_13_cli_dispatches_sync_and_apply(monkeypatch, capsys):
    calls = []

    def fake_sync(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "applied": True, "changed": 1, "writes": 1, "changes": []}

    monkeypatch.setattr(qr, "sync_profile_models", fake_sync)
    assert qr.main(["--sync-models", "--apply", "--json"]) == 0
    assert calls == [{"apply": True}]
    assert json.loads(capsys.readouterr().out)["writes"] == 1


def test_gate_14_ci_source_size_caps():
    root = Path(__file__).resolve().parents[1]
    profile = root / "scripts" / "rds_profile.py"
    router = root / "scripts" / "quota_router.py"
    assert len(profile.read_text(encoding="utf-8").splitlines()) <= 780
    router_bytes = router.read_bytes()
    assert len(router_bytes.decode("utf-8").splitlines()) <= 1000
    assert len(router_bytes) < 48000
