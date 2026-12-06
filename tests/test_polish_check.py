"""polish_check.py: flags a long non-passing run of one method family; a PASS or a new family resets it."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("polish_check", ROOT / "skills/research-gate/scripts/polish_check.py")
pc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pc)


def _e(card, verdict, title, head, kind=None):
    e = {"card": card, "verdict": verdict, "title": title, "headline_metric": head}
    if kind:
        e["change_kind"] = kind
    return e


def test_flags_tuning_run_with_all_signals():
    entries = [_e("01", "PASS", "Base v1", "Benchmark-A ep 0.40")] + [
        _e(f"0{i}", "FAIL", f"ModelA v{i} (tweak)", f"Benchmark-A fresh ep 0.5{i}0", "tune") for i in range(2, 7)]
    res = pc.check(entries, min_run=4, band=0.06)
    assert res["flagged"] and res["run"] == ["02", "03", "04", "05", "06"]
    assert all(res["signals"].values()) and res["benchmarks"] == ["Benchmark-A"]


def test_pass_or_new_family_breaks_the_run():
    tuned = [_e(f"0{i}", "PARTIAL", f"ModelA v{i}", "Benchmark-A ep 0.5") for i in range(1, 4)]
    assert not pc.check(tuned + [_e("09", "PASS", "ModelA v9", "x")])["flagged"]
    res = pc.check(tuned + [_e("10", "FAIL", "Spectral probe", "Benchmark-B ep 0.3")])
    assert not res["flagged"] and res["run"] == ["10"]


def test_new_mechanism_is_not_tuning_only():
    entries = [_e(f"0{i}", "FAIL", f"M v{i}", "Bench 0.5", "tune" if i < 4 else "new") for i in range(1, 6)]
    res = pc.check(entries)
    assert res["flagged"] and res["signals"]["tuning_only"] is False


def test_signal_combination_does_not_flag_same_family_alone():
    # Positive non-polishing: same family + same benchmark, but wide gains and new mechanisms -> NOT flagged
    improving = [
        _e("01", "FAIL", "ModelA v1", "Benchmark-A r2=0.20", "new"),
        _e("02", "FAIL", "ModelA v2", "Benchmark-A r2=0.45", "new"),
        _e("03", "FAIL", "ModelA v3", "Benchmark-A r2=0.68", "new"),
        _e("04", "FAIL", "ModelA v4", "Benchmark-A r2=0.82", "new"),
    ]
    res_imp = pc.check(improving, min_run=4, band=0.03)
    assert res_imp["signals"]["same_family"] is True
    assert res_imp["signals"]["same_bench"] is True
    assert res_imp["signals"]["narrow_band"] is False
    assert res_imp["signals"]["tuning_only"] is False
    assert res_imp["flagged"] is False

    # Same family across different benchmarks with coincidental narrow values and new mechanisms -> NOT flagged
    cross_bench = [
        _e("01", "FAIL", "ModelA v1", "Bench-A r2=0.50", "new"),
        _e("02", "FAIL", "ModelA v2", "Bench-B r2=0.51", "new"),
        _e("03", "FAIL", "ModelA v3", "Bench-C r2=0.52", "new"),
        _e("04", "FAIL", "ModelA v4", "Bench-D r2=0.51", "new"),
    ]
    res_cross = pc.check(cross_bench, min_run=4, band=0.03)
    assert res_cross["signals"]["same_bench"] is False
    assert res_cross["signals"]["narrow_band"] is True
    assert res_cross["flagged"] is False

    # Negative polishing: narrow_band + tuning_only (2 corroborating signals even without shared bench) -> FLAGGED
    tuning_flat = [
        _e("01", "FAIL", "ModelA v1", "val_loss=0.410", "tune"),
        _e("02", "FAIL", "ModelA v2", "val_loss=0.415", "tune"),
        _e("03", "FAIL", "ModelA v3", "val_loss=0.412", "tune"),
        _e("04", "FAIL", "ModelA v4", "val_loss=0.414", "tune"),
    ]
    res_flat = pc.check(tuning_flat, min_run=4, band=0.03)
    assert res_flat["signals"]["narrow_band"] is True
    assert res_flat["signals"]["tuning_only"] is True
    assert res_flat["flagged"] is True


def test_metric_extraction_ignores_hyperparameters_and_versions():
    assert pc.extract_metric("Benchmark-A lr=0.001 wd=0.04 mse=0.012") == 0.012
    assert pc.extract_metric("Benchmark-A v2.1 lr=0.05 acc=0.01") == 0.01
    assert pc.extract_metric("Benchmark-A disp_r2=-0.12 lr=0.001") == -0.12
    assert pc.extract_metric("Benchmark-A lr=0.001 wd=0.04") is None

    # Only hyperparameters in headline (no real metric) must NOT trigger narrow_band via lr=0.001 / wd=0.04
    only_hparams = [
        _e(f"0{i}", "FAIL", f"ModelA v{i}", f"Benchmark-A lr=0.00{i} wd=0.04", "new")
        for i in range(1, 5)
    ]
    res_hp = pc.check(only_hparams, min_run=4, band=0.03)
    assert res_hp["signals"]["narrow_band"] is False
    assert "metric_range" not in res_hp
    assert res_hp["flagged"] is False

    # Hyperparameter wd=0.04 is constant, while true target mse jumps widely (0.01 -> 0.50) -> NOT narrow_band
    widely_varying_mse = [
        _e("01", "FAIL", "ModelA v1", "Benchmark-A wd=0.04 mse=0.010", "new"),
        _e("02", "FAIL", "ModelA v2", "Benchmark-A wd=0.04 mse=0.120", "new"),
        _e("03", "FAIL", "ModelA v3", "Benchmark-A wd=0.04 mse=0.310", "new"),
        _e("04", "FAIL", "ModelA v4", "Benchmark-A wd=0.04 mse=0.500", "new"),
    ]
    res_mse = pc.check(widely_varying_mse, min_run=4, band=0.03)
    assert res_mse["metric_range"] == [0.01, 0.5]
    assert res_mse["signals"]["narrow_band"] is False
    assert res_mse["flagged"] is False
