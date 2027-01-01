"""Tests for v8.28.3 context cap accounting, line-range slicing, strict mode, and rds ask forwarding."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.compute import dispatch as dg
import rds_cli


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _dispatch_kwargs(repo: Path, **overrides):
    kwargs = {
        "repo": repo,
        "task_id": "test",
        "prompt": "test",
        "sandbox": "read-only",
        "pure_reasoning": True,
        "timeout": 10,
    }
    kwargs.update(overrides)
    return kwargs


def _forbidden(*args, **kwargs):
    raise AssertionError("forbidden side effect reached")


def _block_dispatch_side_effects(monkeypatch):
    monkeypatch.setattr(dg.subprocess, "run", _forbidden)
    monkeypatch.setattr(__import__("rds.memory.taste", fromlist=["build_taste_block"]), "build_taste_block", _forbidden)
    monkeypatch.setattr(__import__("rds.solve.supervisor", fromlist=["git_changed_files"]), "git_changed_files", _forbidden)
    monkeypatch.setattr(__import__("tempfile"), "TemporaryDirectory", _forbidden)


def test_default_caps():
    assert dg.DEFAULT_CONTEXT_FILE_CAP == 200_000
    assert dg.DEFAULT_CONTEXT_TOTAL_CAP == 480_000


def test_zero_caps_disable_truncation(tmp_path):
    first = _write(tmp_path / "a.txt", "a" * 250_000)
    second = _write(tmp_path / "b.txt", "b" * 250_000)
    truncations = []
    packed, missing = dg._pack_context_files(
        tmp_path, [first, second], per_file_cap=0, total_cap=0, truncations_out=truncations
    )
    assert missing == [] and truncations == []
    assert "a" * 250_000 in packed and "b" * 250_000 in packed


@pytest.mark.parametrize("per_file_cap,total_cap", [(-1, 10), (10, -1), (-1, -1)])
def test_negative_caps_fail_before_side_effects(monkeypatch, per_file_cap, total_cap):
    class NoResolve:
        def resolve(self):
            raise AssertionError("repo resolution must not run")

    _block_dispatch_side_effects(monkeypatch)
    monkeypatch.setattr(dg, "_resolve_default_worker_model", lambda sandbox: "model")
    result = dg.dispatch_worker(
        **_dispatch_kwargs(NoResolve(), per_file_cap=per_file_cap, total_cap=total_cap, runner=_forbidden)
    )
    assert result["returncode"] == 2
    assert result["context_truncations"] == []
    assert "non-negative" in result["stderr"]


def test_exact_content_only_accounting_and_single_record(tmp_path):
    first = _write(tmp_path / "a.txt", "abcdefghij")
    second = _write(tmp_path / "b.txt", "klmnopqrst")
    truncations, invalid = [], []
    packed, missing = dg._pack_context_files(
        tmp_path, [first, second], per_file_cap=6, total_cap=10,
        truncations_out=truncations, invalid_out=invalid,
    )
    assert missing == [] and invalid == []
    assert "abcdef" in packed and "klmn" in packed
    assert truncations == [
        {"path": "a.txt", "kept_chars": 6, "orig_chars": 10, "reason": "per_file_cap"},
        {"path": "b.txt", "kept_chars": 4, "orig_chars": 10, "reason": "total_cap"},
    ]
    assert sum(item["kept_chars"] for item in truncations) == 10


def test_both_caps_produce_one_decisive_record(tmp_path):
    path = _write(tmp_path / "a.txt", "abcdefghij")
    truncations = []
    packed, missing = dg._pack_context_files(
        tmp_path, [path], per_file_cap=8, total_cap=3, truncations_out=truncations
    )
    assert missing == [] and "abc" in packed
    assert truncations == [{"path": "a.txt", "kept_chars": 3, "orig_chars": 10, "reason": "total_cap"}]


def test_omitted_total_cap_record_and_small_remaining_kept(tmp_path):
    first = _write(tmp_path / "a.txt", "abc")
    second = _write(tmp_path / "b.txt", "defgh")
    truncations = []
    packed, missing = dg._pack_context_files(
        tmp_path, [first, second], per_file_cap=0, total_cap=3, truncations_out=truncations
    )
    assert missing == [] and "FILE OMITTED" in packed and "b.txt" in packed
    assert truncations == [{"path": "b.txt", "kept_chars": 0, "orig_chars": 5, "reason": "omitted_total_cap"}]

    trunc2 = []
    packed2, _ = dg._pack_context_files(
        tmp_path, [first, second], per_file_cap=0, total_cap=5, truncations_out=trunc2
    )
    assert "de" in packed2 and trunc2 == [{"path": "b.txt", "kept_chars": 2, "orig_chars": 5, "reason": "total_cap"}]


def test_valid_line_slice_precedes_caps(tmp_path):
    path = _write(tmp_path / "a.py", "one\ntwo\nthree\nfour\nfive\n")
    truncations = []
    packed, missing = dg._pack_context_files(
        tmp_path, [f"{path}:2-4"], per_file_cap=100, total_cap=100, truncations_out=truncations
    )
    assert missing == [] and "a.py:2-4" in packed and "two\nthree\nfour" in packed
    assert "one" not in packed and "five" not in packed and truncations == []

    trunc2 = []
    packed2, _ = dg._pack_context_files(
        tmp_path, [f"{path}:2-4"], per_file_cap=5, total_cap=100, truncations_out=trunc2
    )
    assert "two\nt" in packed2
    assert trunc2 == [{"path": "a.py:2-4", "kept_chars": 5, "orig_chars": 15, "reason": "per_file_cap"}]


@pytest.mark.parametrize("suffix", [":0-2", ":-1-2", ":3-2", ":1-9999", ":abc-2", ":2-"])
def test_invalid_ranges_are_not_missing(tmp_path, suffix):
    path = _write(tmp_path / "a.py", "one\ntwo\nthree\n")
    invalid = []
    packed, missing = dg._pack_context_files(
        tmp_path, [f"{path}{suffix}"], truncations_out=[], invalid_out=invalid
    )
    assert packed == "" and missing == [] and len(invalid) == 1


def test_empty_file_range_is_invalid(tmp_path):
    path = _write(tmp_path / "empty.txt", "")
    invalid = []
    _, missing = dg._pack_context_files(tmp_path, [f"{path}:1-1"], invalid_out=invalid)
    assert missing == [] and "empty" in invalid[0]


def test_windows_drive_range_token_is_split_safely():
    m = dg._RANGE_RE.match(r"C:\foo\bar.py:10-25")
    assert m is not None
    assert (m.group(1), int(m.group(2)), int(m.group(3))) == (r"C:\foo\bar.py", 10, 25)


@pytest.mark.skipif(os.name != "nt", reason="Windows absolute-path integration")
def test_windows_absolute_path_slice(tmp_path):
    path = _write(tmp_path / "a.py", "one\ntwo\nthree\n")
    packed, missing = dg._pack_context_files(tmp_path, [f"{path}:2-3"])
    assert missing == [] and "a.py:2-3" in packed and "two\nthree" in packed


@pytest.mark.skipif(os.name == "nt", reason="POSIX colon filename")
def test_literal_colon_filename_wins_over_range_parsing(tmp_path):
    path = _write(tmp_path / "foo.py:1-5", "literal\n")
    packed, missing = dg._pack_context_files(tmp_path, [path])
    assert missing == [] and "foo.py:1-5" in packed and "literal" in packed


def test_comma_resolution_prefers_whole_existing_token_and_splits_unresolved(tmp_path):
    _write(tmp_path / "a,b.py", "comma\n")
    _write(tmp_path / "a.py", "one\ntwo\n")
    _write(tmp_path / "b.py", "three\nfour\n")
    assert dg.resolve_context_tokens(tmp_path, ["a,b.py"]) == ["a,b.py"]
    assert dg.resolve_context_tokens(tmp_path, ["a.py,b.py"]) == ["a.py", "b.py"]
    assert dg.resolve_context_tokens(tmp_path, ["a.py:1-1,b.py:2-2"]) == ["a.py:1-1", "b.py:2-2"]
    packed, missing = dg._pack_context_files(tmp_path, dg.resolve_context_tokens(tmp_path, ["a.py:1-1,b.py:2-2"]))
    assert missing == [] and "one" in packed and "four" in packed


@pytest.mark.parametrize("raw", [b"abc\x00def", b"\xff\xfe\xfa"])
def test_binary_and_invalid_utf8_are_rejected(tmp_path, raw):
    path = tmp_path / "bad.bin"
    path.write_bytes(raw)
    invalid = []
    packed, missing = dg._pack_context_files(tmp_path, [path], invalid_out=invalid)
    assert packed == "" and missing == [] and len(invalid) == 1


def test_utf8_sig_is_decoded(tmp_path):
    path = tmp_path / "bom.txt"
    path.write_bytes(b"\xef\xbb\xbfhello\n")
    packed, missing = dg._pack_context_files(tmp_path, [path])
    assert missing == [] and "hello" in packed and "\ufeff" not in packed


def test_symlink_inside_and_outside_labeling(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    inside = _write(repo / "inside.txt", "inside\n")
    outside = _write(tmp_path / "outside.txt", "outside\n")
    try:
        (repo / "out_link.txt").symlink_to(outside)
        (tmp_path / "in_link.txt").symlink_to(inside)
    except OSError as exc:
        pytest.skip(f"symlink unavailable: {exc}")
    packed, missing = dg._pack_context_files(repo, [repo / "out_link.txt", tmp_path / "in_link.txt"])
    assert missing == [] and "[external:outside.txt]" in packed and "=== FILE: inside.txt ===" in packed


def test_strict_context_fails_before_runner_and_temp(tmp_path, monkeypatch):
    path = _write(tmp_path / "a.txt", "abcdef")
    _block_dispatch_side_effects(monkeypatch)
    monkeypatch.setattr(dg, "_resolve_default_worker_model", lambda sandbox: "model")
    result = dg.dispatch_worker(
        **_dispatch_kwargs(tmp_path, context_files=[path], per_file_cap=3, strict_context=True, runner=_forbidden)
    )
    assert result["returncode"] == 2
    assert result["context_truncations"] == [{"path": "a.txt", "kept_chars": 3, "orig_chars": 6, "reason": "per_file_cap"}]
    assert "strict context refused" in result["stderr"]


@pytest.mark.parametrize("kind", ["missing", "invalid", "binary"])
def test_context_errors_fail_before_dispatch_side_effects(tmp_path, monkeypatch, kind):
    path = tmp_path / "a.txt"
    if kind == "binary":
        path.write_bytes(b"bad\x00data")
        token = str(path)
    elif kind == "invalid":
        path = _write(path, "one\ntwo\n")
        token = f"{path}:0-1"
    else:
        token = str(path)
    _block_dispatch_side_effects(monkeypatch)
    monkeypatch.setattr(dg, "_resolve_default_worker_model", lambda sandbox: "model")
    result = dg.dispatch_worker(**_dispatch_kwargs(tmp_path, context_files=[token], runner=_forbidden))
    assert result["returncode"] == 2 and result["context_truncations"] == []


def test_strict_context_with_pure_and_no_context_passes(tmp_path, monkeypatch):
    monkeypatch.setattr(dg, "_resolve_default_worker_model", lambda sandbox: "model")
    monkeypatch.setattr(dg._profile, "detect_provider_backend", lambda: "test")
    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["build_codex_exec_cmd"]), "build_codex_exec_cmd", lambda **kwargs: ["fake"])
    monkeypatch.setattr(__import__("rds.memory.frontier_align", fromlist=["record_offload_event"]), "record_offload_event", lambda *a, **kw: None)

    def fake_exec(cmd, **kwargs):
        kwargs["out_file"].write_text("ok", encoding="utf-8")
        return SimpleNamespace(returncode=0, actual_model="model", stdout="", stderr="")

    monkeypatch.setattr(__import__("rds.compute.exec", fromlist=["run_agent_exec"]), "run_agent_exec", fake_exec)
    result = dg.dispatch_worker(**_dispatch_kwargs(tmp_path, strict_context=True, runner=_forbidden))
    assert result["returncode"] == 0 and result["ok"] is True and result["context_truncations"] == []


def test_error_result_and_ledger_always_include_truncations(tmp_path):
    ledger = tmp_path / "ledger.jsonl"
    result = dg._error_result(
        task_id="t", model="m", requested_model="m", sandbox="read-only", returncode=2,
        msg="bad", timeout=10, idle_timeout=__import__("rds.compute.exec", fromlist=["UNSET_IDLE_TIMEOUT"]).UNSET_IDLE_TIMEOUT,
        context_truncations=[{"path": "a", "kept_chars": 0, "orig_chars": 1, "reason": "total_cap"}],
        ledger=ledger,
    )
    record = json.loads(ledger.read_text(encoding="utf-8").strip())
    assert record["context_truncations"] == result["context_truncations"]


@pytest.mark.parametrize("flags", [["--thread", "thread-id"], ["--async"], ["--purpose", "challenge"]])
def test_retired_peer_flags_rejected_without_dispatch(monkeypatch, capsys, flags):
    monkeypatch.setattr(dg, "main", _forbidden)
    assert rds_cli._cmd_ask([*flags, "question"]) == 2
    assert "was retired" in capsys.readouterr().err


def test_ask_rejects_missing_or_flag_as_value(monkeypatch, capsys):
    monkeypatch.setattr(dg, "main", _forbidden)
    assert rds_cli._cmd_ask(["--model", "--strict-context", "question"]) == 2
    assert "requires a value" in capsys.readouterr().err
    assert rds_cli._cmd_ask(["--max-context-chars"]) == 2
    assert "requires a value" in capsys.readouterr().err
    assert rds_cli._cmd_ask(["--unknown-flag", "question"]) == 2
    assert "unknown option" in capsys.readouterr().err


def test_rds_ask_forwards_new_flags_and_resolves_context(tmp_path, monkeypatch):
    _write(tmp_path / "a.py", "one\n")
    _write(tmp_path / "b.py", "two\n")
    captured = {}

    monkeypatch.setattr(rds_cli.rds_workspace, "discover_workspace", lambda target=None: {"project_root": str(tmp_path)})
    monkeypatch.setattr(dg, "main", lambda argv: (captured.__setitem__("argv", argv) or 0))
    rc = rds_cli._cmd_ask([
        "--context", "a.py:1-1,b.py:1-1", "--max-context-file-chars", "10",
        "--max-context-chars", "20", "--strict-context", "--pure", "--json", "question",
    ])
    assert rc == 0
    argv = captured["argv"]
    assert argv.count("--context") == 2 and "a.py:1-1" in argv and "b.py:1-1" in argv
    assert argv[argv.index("--max-context-file-chars") + 1] == "10"
    assert argv[argv.index("--max-context-chars") + 1] == "20"
    assert "--strict-context" in argv and "--pure" in argv and "--json" in argv


def test_main_propagates_rc2_and_gate_fail_exits_1(monkeypatch, tmp_path):
    base = {"ok": False, "task_id": "t", "model": "m", "returncode": 2, "reply": "", "stderr": "bad", "gate": {"errors": []}, "context_truncations": []}
    monkeypatch.setattr(dg, "dispatch_worker", lambda **kwargs: base)
    assert dg.main(["--repo", str(tmp_path), "--prompt", "x"]) == 2
    monkeypatch.setattr(dg, "dispatch_worker", lambda **kwargs: {**base, "returncode": 0})
    assert dg.main(["--repo", str(tmp_path), "--prompt", "x"]) == 1


def test_warning_goes_to_stderr_and_json_stdout_stays_clean(monkeypatch, tmp_path, capsys):
    result = {
        "ok": True, "task_id": "t", "model": "m", "returncode": 0, "reply": "ok",
        "stderr": "", "gate": {"errors": []},
        "context_truncations": [{"path": "a.py", "kept_chars": 2, "orig_chars": 5, "reason": "per_file_cap"}],
    }
    monkeypatch.setattr(dg, "dispatch_worker", lambda **kwargs: result)
    rc = dg.main(["--repo", str(tmp_path), "--prompt", "x", "--json"])
    cap = capsys.readouterr()
    assert rc == 0
    assert json.loads(cap.out)["context_truncations"] == result["context_truncations"]
    assert "[WARN] context truncated: a.py" in cap.err


def test_rds_cli_stays_under_650_lines():
    # Per-module 1,000L cap enforced centrally by test_doc_hygiene.check_python_module_line_budget
    import test_doc_hygiene
    assert test_doc_hygiene.check_python_module_line_budget(SCRIPTS.parent) == []
