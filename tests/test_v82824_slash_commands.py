"""Dual positive & negative regression suite for v8.28.24 human-invoked RDS slash commands."""

from __future__ import annotations

import datetime as _dt
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import check_routes  # noqa: E402
from rds.kernel import command_sync as rds_command_sync  # noqa: E402  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402
import sync_skills  # noqa: E402

EXPECTED_COMMANDS = {"abstract", "aicheck", "bro", "closeread", "elevate", "handoff", "lakatos", "sanity", "sharpen", "story", "swarm-it", "unify", "unslop"}


def _make_cmd_md(name: str, desc: str = "Demo command.", dmi: str = "true", body: str = "Do the thing.") -> str:
    return f"---\nname: {name}\ndescription: {json.dumps(desc)}\ndisable-model-invocation: {dmi}\n---\n\n{body}\n"


def test_live_commands_catalog_contract_and_zero_skill_bloat() -> None:
    assert rds_commands.validate_commands(ROOT) == []
    cmds = rds_commands.list_commands(ROOT / "commands")
    assert set(cmds.keys()) == EXPECTED_COMMANDS
    for name, meta in cmds.items():
        assert meta["disable_model_invocation"] is True, name
        assert meta["description"], name
        raw = str(meta["raw"])
        assert len(raw.splitlines()) <= rds_commands.COMMAND_MAX_LINES
        assert len(raw.encode("utf-8")) <= rds_commands.COMMAND_MAX_BYTES
    aicheck_body = str(cmds["aicheck"]["body"])
    assert "strictly read-only" in aicheck_body.lower() and "NEVER edit any file" in aicheck_body
    assert rds_commands.load_command("readme") is None
    skill_dirs = sorted(p.name for p in (ROOT / "skills").iterdir() if (p / "SKILL.md").is_file())
    assert skill_dirs == ["latex-typeset", "paper-figure-craft", "paper-write", "research-gate", "research-lead"]
    assert check_routes.main(["--repo-only"]) == 0


def test_single_canonical_gate_yaml_strictness_and_client_reserved_sets(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cdir = repo / "commands"
    cdir.mkdir(parents=True)
    (repo / "skills" / "paper-write").mkdir(parents=True)

    # 1. Reserved commands from all 3 clients (Antigravity, Claude, Codex: /new, /fork) rejected across all 4 entrypoints
    for reserved in ("grill-me", "review", "new", "fork"):
        (cdir / f"{reserved}.md").write_text(_make_cmd_md(reserved), encoding="utf-8")

    # 2. Skill collision rejected across validate, list, load, match
    (cdir / "paper-write.md").write_text(_make_cmd_md("paper-write"), encoding="utf-8")

    # 3. disable-model-invocation: false + YAML case-alias bypass rejected across validate, list, load, match
    (cdir / "dmi-false.md").write_text(_make_cmd_md("dmi-false", dmi="false"), encoding="utf-8")
    (cdir / "case-bypass.md").write_text(
        "---\nname: case-bypass\ndescription: x\ndisable-model-invocation: false\nDISABLE-MODEL-INVOCATION: true\n---\nbody\n",
        encoding="utf-8",
    )
    (cdir / "quoted-bool.md").write_text(
        '---\nname: quoted-bool\ndescription: x\ndisable-model-invocation: "true"\n---\nbody\n',
        encoding="utf-8",
    )
    (cdir / "block-desc.md").write_text(
        "---\nname: block-desc\ndescription: >\n  folded text\ndisable-model-invocation: true\n---\nbody\n",
        encoding="utf-8",
    )
    (cdir / "surrogate.md").write_text(
        '---\nname: surrogate\ndescription: "\\ud800"\ndisable-model-invocation: true\n---\nbody\n',
        encoding="utf-8",
    )
    (cdir / "bad-utf8.md").write_bytes(b"\xff\xfe---\nname: bad-utf8\n---\nbody\n")
    (cdir / "bloat.md").write_text(_make_cmd_md("bloat", body=("x" * 70 + "\n") * 31), encoding="utf-8")
    (cdir / "Bad_Name.md").write_text("no fm\n", encoding="utf-8")

    # Valid sibling command still loads cleanly when checked in isolation
    (cdir / "good.md").write_text(_make_cmd_md("good", desc="Valid command."), encoding="utf-8")

    errs = rds_commands.validate_commands(repo)
    for reserved in ("grill-me", "review", "new", "fork"):
        assert any(f"/{reserved}" in e for e in errs), errs
    assert any("skills/paper-write" in e for e in errs), errs
    assert any("dmi-false.md" in e and "disable-model-invocation: true" in e for e in errs), errs
    assert any("case-bypass.md" in e and "Duplicate or case-alias" in e for e in errs), errs
    assert any("quoted-bool.md" in e and "disable-model-invocation: true" in e for e in errs), errs
    assert any("block-desc.md" in e and ("unsupported YAML" in e or "Unsupported indented" in e) for e in errs), errs
    assert any("surrogate.md" in e and "surrogate" in e for e in errs), errs
    assert any("bad-utf8.md" in e and "UTF-8" in e for e in errs), errs
    assert any("bloat.md" in e and "line budget exceeded" in e for e in errs), errs
    assert any("bloat.md" in e and "byte budget exceeded" in e for e in errs), errs
    assert any("Bad_Name.md" in e for e in errs), errs

    # Single-gate parity: list/load/match reject EVERY invalid command above without raising UnicodeError
    listed = rds_commands.list_commands(cdir)
    assert list(listed.keys()) == ["good"]
    for bad_name in ("grill-me", "review", "new", "fork", "paper-write", "dmi-false", "case-bypass", "quoted-bool", "block-desc", "surrogate", "bad-utf8", "bloat"):
        assert rds_commands.load_command(bad_name, commands_dir=cdir) is None, bad_name
        assert rds_commands.match_leading_command(f"/{bad_name} test", commands_dir=cdir) is None, bad_name

    # Sync aborts without touching home when source validation fails
    home = tmp_path / "home"
    (home / ".claude" / "commands").mkdir(parents=True)
    res_bad = rds_commands.sync_commands(repo, home=home)
    assert res_bad["source_state"] == "invalid" and res_bad["written"] == [] and res_bad["removed"] == []
    assert not (home / ".claude" / "commands" / "good.md").exists()


def test_leading_command_matching_positive_and_negative() -> None:
    hit_bro = rds_commands.match_leading_command("/bro")
    assert hit_bro is not None and hit_bro[0]["name"] == "bro" and hit_bro[1] == ""

    hit_up = rds_commands.match_leading_command("  /UNSLOP   clean Section 4 ")
    assert hit_up is not None and hit_up[0]["name"] == "unslop" and hit_up[1] == "clean Section 4"

    hit_zh = rds_commands.match_leading_command("/story：检查一下摘要和引言\n第二行")
    assert hit_zh is not None and hit_zh[0]["name"] == "story" and "检查一下摘要和引言" in hit_zh[1]

    hit_colon_sp = rds_commands.match_leading_command("/story: check spine")
    assert hit_colon_sp is not None and hit_colon_sp[0]["name"] == "story" and hit_colon_sp[1] == "check spine"

    hit_colon_eol = rds_commands.match_leading_command("/story:")
    assert hit_colon_eol is not None and hit_colon_eol[0]["name"] == "story" and hit_colon_eol[1] == ""

    hit_ml = rds_commands.match_leading_command("/abstract\n\nHere is my draft.")
    assert hit_ml is not None and hit_ml[0]["name"] == "abstract" and hit_ml[1] == "Here is my draft."

    # Negative: POSIX paths with colons, backslashes, mid-sentence mentions, reserved commands, traversal
    for non_cmd in (
        "我感觉就 /unslop 和 /story 有用",
        "Run /abstract on section 1",
        "/story:/tmp/file",
        "/story:foo/bar",
        "/story\\file",
        "/abstract/main.tex",
        "/story.tex",
        "/bro_v2",
        "/handoff,foo",
        "/etc/hosts",
        "/compact /story",
        "/review this PR",
        "/new fresh chat",
        "/fork branch",
        "/grill-me on design",
        "/unknowncmd hello",
        "/../README.md",
        "/readme",
    ):
        assert rds_commands.match_leading_command(non_cmd) is None, non_cmd


def test_skill_router_dispatch_dedup_no_transcript_and_fast_path_suppression(tmp_path: Path, monkeypatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\n", encoding="utf-8")
    (proj / ".rds").mkdir()
    now_iso = _dt.datetime.now().isoformat(timespec="seconds")
    (proj / ".rds" / "frontier_align_latest.json").write_text(
        json.dumps({"align_id": "fa-1", "generated_at": now_iso, "summary": "pending"}),
        encoding="utf-8",
    )
    prof = tmp_path / "prof.json"
    prof.write_text(
        json.dumps({
            "compact_warn_tokens": 384_000,
            "frontier_alignment": {"enabled": True, "ttl_hours": 12.0},
        }),
        encoding="utf-8",
    )

    # 1. Same explicit command repeated in a session WITHOUT transcript MUST still inject both times (never swallowed)
    out_notr1 = skill_router.build_hook_output("/bro", cwd=proj, profile_path=prof, session_id="notr-sess")
    out_notr2 = skill_router.build_hook_output("/bro", cwd=proj, profile_path=prof, session_id="notr-sess")
    assert "[Slash Command: /bro]" in out_notr1
    assert "[Slash Command: /bro]" in out_notr2
    assert "[Matched Skills]" not in out_notr1 and "[Matched Skills]" not in out_notr2

    # 2. With reliable transcript: intra-turn repeat hits fast-path and suppresses frontier without consuming cache;
    #    watermark still obeys standard _apply_watermark rules, and next turn (grown transcript) re-injects the SAME /bro!
    tr = tmp_path / "transcript.jsonl"
    tr.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 390_000}) + "\n", encoding="utf-8")

    fa_calls = {"n": 0}
    from rds.memory import frontier_align as rds_frontier_align

    monkeypatch.setattr(rds_frontier_align, "hook_frontier_brain", lambda *a, **k: (fa_calls.__setitem__("n", fa_calls["n"] + 1) or "", {}))

    c1, u1 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tr-sess", transcript_path=tr)
    assert "[Slash Command: /bro]" in c1 and "~390k / 384k" in u1
    # Intra-turn repeat: identical prompt + identical non-empty transcript sig -> fast-path dedup, ZERO frontier calls
    c_dup, u_dup = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tr-sess", transcript_path=tr)
    assert c_dup == "" and u_dup == ""
    assert fa_calls["n"] == 0
    _, cache_after_dup = skill_router._load_router_cache(proj, "tr-sess")
    assert "seen_align_id" not in cache_after_dup

    # Next turn: transcript grows -> SAME /bro re-injects cleanly (and still suppresses frontier)
    tr.write_text(
        tr.read_text(encoding="utf-8")
        + json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 450_000}) + "\n",
        encoding="utf-8",
    )
    c2, u2 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tr-sess", transcript_path=tr)
    assert "[Slash Command: /bro]" in c2 and "~450k / 384k" in u2
    assert fa_calls["n"] == 0

    # 2b. Explicit turn_id takes precedence over transcript_sig (a initial -> inject, b unchanged -> inject, b changed -> dedup)
    tr_tid = tmp_path / "tr_tid.jsonl"
    tr_tid.write_text(json.dumps({"type": "USER", "input_tokens": 100}) + "\n", encoding="utf-8")
    ta, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tid-sess", transcript_path=tr_tid, turn_id="a")
    assert "[Slash Command: /bro]" in ta
    tb_same_tr, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tid-sess", transcript_path=tr_tid, turn_id="b")
    assert "[Slash Command: /bro]" in tb_same_tr
    tr_tid.write_text(tr_tid.read_text(encoding="utf-8") + json.dumps({"type": "TOOL", "input_tokens": 200}) + "\n", encoding="utf-8")
    tb_changed_tr, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tid-sess", transcript_path=tr_tid, turn_id="b")
    assert tb_changed_tr == ""

    # 3. Fast-path zero-import invariant: bare confirmation & /compact never import rds_commands
    clean_proj = tmp_path / "clean_proj"
    clean_proj.mkdir()
    (clean_proj / "GOAL.md").write_text("# Clean Goal\n", encoding="utf-8")
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {str(SCRIPTS)!r})\n"
        "import skill_router\n"
        f"c1, u1 = skill_router._build_hook_parts('好，去做吧', cwd=skill_router.Path({str(clean_proj)!r}))\n"
        f"c2, u2 = skill_router._build_hook_parts('/compact keep summary', cwd=skill_router.Path({str(clean_proj)!r}))\n"
        "print(json.dumps({'c1': c1, 'c2': c2, 'loaded': 'rds_commands' in sys.modules}))\n"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", probe],
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert json.loads(proc.stdout) == {"c1": "", "c2": "", "loaded": False}

    # 4. CLI test mode
    cli = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "skill_router.py"), "test", "/story 检查主线"],
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert "- slash-command: /story" in cli.stdout


def test_sync_manifest_ownership_conflicts_empty_missing_and_case_safety(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Plain human."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="Spine audit."), encoding="utf-8")

    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)
    # Unmanaged user files: one mentioning HTML marker, one matching bro.md text verbatim -> NEITHER taken over or deleted!
    personal = cc / "personal.md"
    personal.write_text("# My note mentioning <!-- rds-managed-command -->\n", encoding="utf-8")
    unmanaged_bro = cc / "bro.md"
    unmanaged_bro.write_text(rds_commands.render_canonical_command(rds_commands.load_command("bro", repo / "commands")), encoding="utf-8")

    res1 = rds_commands.sync_commands(repo, home=home)
    assert str(unmanaged_bro) in res1["conflicts"]
    assert personal.is_file() and res1["removed"] == []
    assert str(cc / "story.md") in res1["written"]
    assert not (home / ".codex").exists()

    # Remove unmanaged bro.md so RDS can install and manage both cleanly
    unmanaged_bro.unlink()
    assert sync_skills.sync_commands_cli(repo, home=home) == 0
    lines_ok, bad_ok = rds_commands.commands_status(repo, home=home)
    assert bad_ok == 0 and all(ln.startswith("OK  cmds") for ln in lines_ok)

    # Local user edit to a managed command is protected as conflict (never overwritten!)
    (cc / "story.md").write_text("# Locally edited by user\n", encoding="utf-8")
    res_edit = rds_commands.sync_commands(repo, home=home)
    assert str(cc / "story.md") in res_edit["conflicts"]
    assert (cc / "story.md").read_text(encoding="utf-8") == "# Locally edited by user\n"

    # Windows case-variant test: rename bro.md -> Bro.md on case-insensitive FS; MUST be unchanged, NEVER stale/removed!
    if os.name == "nt":
        (cc / "bro.md").rename(cc / "Bro.md")
        res_case = rds_commands.sync_commands(repo, home=home, dry_run=True)
        assert res_case["removed"] == []
        assert any(Path(p).name.lower() == "bro.md" for p in res_case["unchanged"]), res_case

    # Valid empty commands dir reports stale for unmodified managed bro.md (and conflict for user-edited story.md)
    (repo / "commands" / "bro.md").unlink()
    (repo / "commands" / "story.md").unlink()
    st_lines, st_bad = rds_commands.commands_status(repo, home=home)
    assert st_bad == 2 and any("stale=bro" in ln and "conflict=1" in ln for ln in st_lines), st_lines

    # Missing commands dir reports source error in status AND deletes nothing in sync
    shutil.rmtree(repo / "commands")
    miss_lines, miss_bad = rds_commands.commands_status(repo, home=home)
    assert miss_bad >= 1 and any("source missing" in ln for ln in miss_lines)
    res_miss = rds_commands.sync_commands(repo, home=home)
    assert res_miss["source_state"] == "missing" and res_miss["removed"] == []
    assert any(p.name.lower() == "bro.md" for p in cc.iterdir())


def test_sync_manifest_sha_refresh_on_unchanged_and_toctou_guards(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)

    # 1. Version A synced -> user pre-applies official Version B -> sync refreshes manifest SHA to B -> upgrade to C succeeds cleanly!
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vA", body="Version A."), encoding="utf-8")
    assert sync_skills.sync_commands_cli(repo, home=home) == 0

    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vB", body="Version B."), encoding="utf-8")
    canonical_b = rds_commands.render_canonical_command(rds_commands.load_command("bro", repo / "commands"))
    (cc / "bro.md").write_text(canonical_b, encoding="utf-8", newline="\n")
    res_b = rds_commands.sync_commands(repo, home=home)
    assert res_b["conflicts"] == [] and str(cc / "bro.md") in res_b["unchanged"]

    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vC", body="Version C."), encoding="utf-8")
    res_c = rds_commands.sync_commands(repo, home=home)
    assert res_c["conflicts"] == [] and str(cc / "bro.md") in res_c["written"]
    assert "Version C." in (cc / "bro.md").read_text(encoding="utf-8")

    # 2. Exclusive creation & re-verified atomic replacement/unlink checks: refuse existing files and mid-flight edits
    race_new = cc / "raced.md"
    race_new.write_text("user raced in\n", encoding="utf-8")
    assert rds_commands._exclusive_write_new(race_new, "overwrite attempt\n") is False
    assert race_new.read_text(encoding="utf-8") == "user raced in\n"

    ident = rds_commands._file_identity(cc / "bro.md")
    stale_sha = rds_commands._sha256_lf("older content\n")
    assert rds_commands._atomic_replace_checked(cc, cc / "bro.md", ident, stale_sha, "overwrite\n") is False
    assert rds_commands._checked_unlink(cc / "bro.md", ident, stale_sha) is False
    assert "Version C." in (cc / "bro.md").read_text(encoding="utf-8")


def test_sync_rejects_symlink_or_junction_target_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    target_link = home / ".claude" / "commands"
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(target_link), str(outside)],
            check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        os.symlink(outside, target_link, target_is_directory=True)

    lines, bad = rds_commands.commands_status(ROOT, home=home)
    assert bad >= 1 and any("conflict=1" in ln for ln in lines), lines
    res = rds_commands.sync_commands(ROOT, home=home)
    assert res["conflicts"] and res["written"] == [] and res["removed"] == []
    assert list(outside.iterdir()) == []


def test_check_routes_runs_command_gate_even_with_empty_mirror(tmp_path: Path) -> None:
    bad_repo = tmp_path / "bad_repo"
    (bad_repo / "commands").mkdir(parents=True)
    (bad_repo / "commands" / "new.md").write_text(_make_cmd_md("new"), encoding="utf-8")

    assert check_routes.main(["--repo-only", "--mirror", "", "--source-repo", str(bad_repo)]) == 1
    assert check_routes.main(["--mirror", "", "--source-repo", str(bad_repo), "--skills-root", str(tmp_path / "none")]) == 1


def test_wheel_packages_all_commands_and_loads_outside_source_tree(tmp_path: Path) -> None:
    setuptools_bm = pytest.importorskip("setuptools.build_meta")
    stage = tmp_path / "stage"
    stage.mkdir()
    for fname in ("pyproject.toml", "LICENSE", "README.md"):
        shutil.copy2(ROOT / fname, stage / fname)
    shutil.copytree(ROOT / "scripts", stage / "scripts", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(ROOT / "commands", stage / "commands")
    if (ROOT / "rds").is_dir():
        shutil.copytree(ROOT / "rds", stage / "rds", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

    dist = tmp_path / "dist"
    dist.mkdir()
    orig_cwd = os.getcwd()
    try:
        os.chdir(stage)
        whl_name = setuptools_bm.build_wheel(str(dist))
    finally:
        os.chdir(orig_cwd)

    site = tmp_path / "site"
    with zipfile.ZipFile(dist / whl_name) as zf:
        whl_names = set(zf.namelist())
        zf.extractall(site)

    # Verify rds declarative JSON & asset package data ship inside wheel when present in source
    if (ROOT / "rds" / "doc" / "data").is_dir():
        for jf in sorted((ROOT / "rds" / "doc" / "data").glob("*.json")):
            rel_jf = jf.relative_to(ROOT).as_posix()
            assert rel_jf in whl_names, f"Wheel missing package data: {rel_jf}"
    if (ROOT / "rds" / "compute" / "assets").is_dir():
        for af in sorted((ROOT / "rds" / "compute" / "assets").iterdir()):
            if af.is_file():
                rel_af = af.relative_to(ROOT).as_posix()
                assert rel_af in whl_names, f"Wheel missing compute asset: {rel_af}"

    work = tmp_path / "outside_work"
    work.mkdir()
    probe = (
        "import json, sys\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(site)!r})\n"
        "from rds.kernel import commands as rds_commands\n"
        "cmds = sorted(rds_commands.list_commands().keys())\n"
        "hit = rds_commands.match_leading_command('/bro explain')\n"
        # P2-5: patch COMMANDS_DIR to absent so _packaged_commands_root() (importlib.resources) fallback actually runs!
        f"rds_commands.COMMANDS_DIR = Path({str(work)!r}) / 'missing_commands'\n"
        "src_dir, src_pkg = rds_commands._resolve_commands_source(None)\n"
        "pkg_cmds = sorted(rds_commands.list_commands().keys())\n"
        "pkg_hit = rds_commands.match_leading_command('/bro explain')\n"
        "print(json.dumps({'cmds': cmds, 'bro': hit[0]['name'] if hit else None, "
        "'pkg_used': src_dir is None and src_pkg is not None, 'pkg_cmds': pkg_cmds, "
        "'pkg_bro': pkg_hit[0]['name'] if pkg_hit else None}))\n"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", "-c", probe],
        cwd=work, capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    data = json.loads(proc.stdout)
    assert set(data["cmds"]) == EXPECTED_COMMANDS and data["bro"] == "bro"
    assert data["pkg_used"] is True and set(data["pkg_cmds"]) == EXPECTED_COMMANDS and data["pkg_bro"] == "bro"


def test_r3_fix1_yaml_scalar_strictness_matches_pyyaml(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cdir = repo / "commands"
    cdir.mkdir(parents=True)

    # Every malformed/ambiguous YAML scalar rejected (block indicators >2-/|2+, colons, inline comments, -/? prefixes, null/bool/num/date, tabs, missing space after :)
    bad_scalars = [
        ">2-", "|2+", ">", "|", ">foo", "|bar",
        "a: b", "a:", ":b",
        "# comment", "hello # inline comment",
        "- item", "-", "? key", "?",
        "null", "Null", "NULL", "~",
        "true", "True", "false", "FALSE", "yes", "Yes", "no", "NO", "on", "ON", "off", "Off",
        "123", "08.5", ".inf", "-.inf", ".nan", "2026-01-01",
        "=", "<<", "foo\tbar", "hello\t", "\tfoo",
    ]
    for idx, val in enumerate(bad_scalars):
        name = f"bad-{idx}"
        raw = f"---\nname: {name}\ndescription: {val}\ndisable-model-invocation: true\n---\n\nBody.\n"
        (cdir / f"{name}.md").write_text(raw, encoding="utf-8")

    # Missing space after ':' is not a valid YAML mapping
    (cdir / "nospace.md").write_text(
        "---\nname: nospace\ndescription:foo\ndisable-model-invocation: true\n---\n\nBody.\n",
        encoding="utf-8",
    )

    # Valid plain, double-quoted, and single-quoted scalars still pass (and match PyYAML when installed)
    good_cases = {
        "plain-ok": ("Plain human description.", "Plain human description."),
        "dquote-ok": ('"a: b # c >2- null"', "a: b # c >2- null"),
        "squote-ok": ("'it''s ok: # null'", "it's ok: # null"),
    }
    for name, (raw_val, _) in good_cases.items():
        (cdir / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: {raw_val}\ndisable-model-invocation: true\n---\n\nBody.\n",
            encoding="utf-8",
        )

    errs = rds_commands.validate_commands(repo)
    for idx in range(len(bad_scalars)):
        assert any(f"bad-{idx}.md" in e for e in errs), (bad_scalars[idx], errs)
    assert any("nospace.md" in e for e in errs), errs

    listed = rds_commands.list_commands(cdir)
    assert set(listed.keys()) == set(good_cases.keys())
    for name, (_, expected_desc) in good_cases.items():
        loaded = rds_commands.load_command(name, commands_dir=cdir)
        assert loaded is not None and loaded["description"] == expected_desc

    try:
        import yaml  # type: ignore
    except ImportError:
        yaml = None
    if yaml is not None:
        for name, (raw_val, expected_desc) in good_cases.items():
            parsed = yaml.safe_load(f"name: {name}\ndescription: {raw_val}\ndisable-model-invocation: true\n")
            assert parsed["description"] == expected_desc


def test_r3_fix2_atomic_replace_verifies_after_temp_write_and_docstring(tmp_path: Path, monkeypatch) -> None:
    assert "zero-TOCTOU" not in (rds_commands.sync_commands.__doc__ or "")
    assert "re-verified atomic replacement" in (rds_commands.sync_commands.__doc__ or "")

    cc = tmp_path / "cmds"
    cc.mkdir()
    dest = cc / "bro.md"
    dest.write_text("original managed v1\n", encoding="utf-8")
    ident = rds_commands._file_identity(dest)
    rec_sha = rds_commands._sha256_lf("original managed v1\n")

    real_excl = rds_commands._exclusive_write_new
    race_fired = {"done": False}

    def racing_excl(path: Path, content: str) -> bool:
        ok = real_excl(path, content)
        # External editor saves to `dest` AFTER temp file is written and BEFORE `os.replace()`
        if ok and path.suffix == ".tmp" and not race_fired["done"]:
            race_fired["done"] = True
            dest.write_text("# external editor save mid-flight\n", encoding="utf-8")
        return ok

    monkeypatch.setattr(rds_command_sync, "_exclusive_write_new", racing_excl)
    assert rds_commands._atomic_replace_checked(cc, dest, ident, rec_sha, "managed v2\n") is False
    assert race_fired["done"] is True
    assert dest.read_text(encoding="utf-8") == "# external editor save mid-flight\n"
    assert list(cc.glob(".rds-tmp-*.tmp")) == []


def test_r3_fix3_hardlink_conflict_and_no_cross_name_ownership_hijack(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "old.md").write_text(_make_cmd_md("old", desc="Old v1.", body="Old body."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="Story v1.", body="Story v1."), encoding="utf-8")

    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home) == 0

    old_p = cc / "old.md"
    bro_p = cc / "bro.md"
    story_p = cc / "story.md"
    old_orig = old_p.read_text(encoding="utf-8")
    story_orig = story_p.read_text(encoding="utf-8")

    # 1. Cross-name hardlink in target dir: user hardlinks unmanaged bro.md -> managed old.md
    os.link(old_p, bro_p)
    # 2. External hardlink: user hardlinks managed story.md -> outside note (only 1 entry in cc, st_nlink == 2)
    ext_note = tmp_path / "external_note.md"
    os.link(story_p, ext_note)

    # Source removes old.md, adds modified bro.md, and updates story.md
    (repo / "commands" / "old.md").unlink()
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Bro v2.", body="New bro body."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="Story v2.", body="Story v2."), encoding="utf-8")

    res = rds_commands.sync_commands(repo, home=home)
    assert str(bro_p) in res["conflicts"]
    assert str(old_p) in res["conflicts"]
    assert str(story_p) in res["conflicts"]
    assert res["written"] == [] and res["removed"] == []
    assert bro_p.read_text(encoding="utf-8") == old_orig
    assert old_p.read_text(encoding="utf-8") == old_orig
    assert story_p.read_text(encoding="utf-8") == story_orig
    assert ext_note.read_text(encoding="utf-8") == story_orig
    mf = json.loads((cc / rds_commands.MANIFEST_FILENAME).read_text(encoding="utf-8"))["files"]
    assert "old.md" in mf and "bro.md" not in mf
    assert rds_commands._verify_live_target(story_p, rds_commands._file_identity(story_p), rds_commands._sha256_lf(story_orig)) is False

    # 3. Distinct dir entries sharing an inode are flagged as conflict even if st_nlink reports 1
    dup_dir = tmp_path / "dup_inodes"
    dup_dir.mkdir()
    (dup_dir / "a.md").write_text("a\n", encoding="utf-8")
    (dup_dir / "b.md").write_text("b\n", encoding="utf-8")
    monkeypatch.setattr(rds_command_sync, "_lstat_id_nlink", lambda _p: ((1, 42), 1))
    _, by_id, multi_ids = rds_commands._scan_target_index(dup_dir)
    assert len(by_id[(1, 42)]) == 2 and (1, 42) in multi_ids


def test_r3_fix4_strict_lowercase_md_suffix_and_no_overwrite(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    cdir = repo / "commands"
    cdir.mkdir(parents=True)
    up_file = cdir / "bro.MD"
    up_file.write_text(_make_cmd_md("bro", desc="Upper suffix."), encoding="utf-8")

    # Single uppercase .MD file fails validate_command_file / validate_commands / sync and is invisible to list/load/match
    _, f_errs = rds_commands.validate_command_file(up_file, repo_root=repo)
    assert any("lowercase `.md`" in e for e in f_errs), f_errs
    v_errs = rds_commands.validate_commands(repo)
    assert any("bro.MD" in e and "lowercase `.md`" in e for e in v_errs), v_errs
    assert rds_commands.list_commands(cdir) == {}
    assert rds_commands.load_command("bro", commands_dir=cdir) is None
    assert rds_commands.match_leading_command("/bro hi", commands_dir=cdir) is None

    home = tmp_path / "home"
    (home / ".claude" / "commands").mkdir(parents=True)
    res_bad = rds_commands.sync_commands(repo, home=home)
    assert res_bad["source_state"] == "invalid" and res_bad["written"] == []

    # Simulate case-sensitive Linux directory containing both `bro.md` and `bro.MD`
    up_file.unlink()
    low_file = cdir / "bro.md"
    low_file.write_text(_make_cmd_md("bro", desc="Canonical lower.", body="Lower body."), encoding="utf-8")

    class _FakeEnt:
        def __init__(self, name: str, path: Path) -> None:
            self.name = name
            self.path = str(path)

    class _FakeScan:
        def __init__(self, items: list[_FakeEnt]) -> None:
            self._items = items
        def __enter__(self):
            return iter(self._items)
        def __exit__(self, *a):
            return False

    real_scandir = os.scandir

    def fake_scandir(p):
        if Path(p) == cdir:
            return _FakeScan([_FakeEnt("bro.MD", cdir / "bro.MD"), _FakeEnt("bro.md", low_file)])
        return real_scandir(p)

    monkeypatch.setattr(os, "scandir", fake_scandir)
    state, cmds, errs = rds_commands._scan_source_commands(repo)
    assert state == "invalid" and cmds == {} and any("bro.MD" in e for e in errs)
    listed = rds_commands.list_commands(cdir)
    assert list(listed.keys()) == ["bro"] and listed["bro"]["description"] == "Canonical lower."


def test_r3_fix5_skill_collision_case_insensitive_on_single_file_load(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "skills").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Bro cmd."), encoding="utf-8")

    # Simulate case-sensitive Linux where skills/Bro exists on disk (so (skills / "bro").is_dir() would be False)
    class _DirEnt:
        def __init__(self, name: str) -> None:
            self.name = name
        def is_dir(self) -> bool:
            return True

    class _ScanCtx:
        def __enter__(self):
            return iter([_DirEnt("Bro")])
        def __exit__(self, *a):
            return False

    real_scandir = os.scandir
    monkeypatch.setattr(os, "scandir", lambda p: _ScanCtx() if Path(p) == repo / "skills" else real_scandir(p))

    assert not (repo / "skills" / "bro").is_dir()
    assert rds_commands._skill_collides("bro", repo_root=repo, skill_names=None) is True
    assert rds_commands.load_command("bro", commands_dir=repo / "commands") is None
    assert rds_commands.match_leading_command("/bro explain", commands_dir=repo / "commands") is None
    assert rds_commands.list_commands(repo / "commands") == {}
    assert any("skills/bro" in e for e in rds_commands.validate_commands(repo))


def test_r3_fix6_exclusive_write_new_loops_short_writes_and_unlinks_partial(tmp_path: Path, monkeypatch) -> None:
    real_write = os.write

    # 1. Short writes (1 byte per os.write call) complete full payload intact
    calls = {"n": 0}

    def one_byte_write(fd: int, buf) -> int:
        calls["n"] += 1
        return real_write(fd, bytes(buf)[:1])

    monkeypatch.setattr(os, "write", one_byte_write)
    ok_dest = tmp_path / "short_ok.md"
    assert rds_commands._exclusive_write_new(ok_dest, "hello!\n") is True
    assert calls["n"] == 7 and ok_dest.read_text(encoding="utf-8") == "hello!\n"

    # 2. Zero-byte return mid-write fails and unlinks partial file
    zero_calls = {"n": 0}

    def zero_on_second(fd: int, buf) -> int:
        zero_calls["n"] += 1
        if zero_calls["n"] == 1:
            return real_write(fd, bytes(buf)[:1])
        return 0

    monkeypatch.setattr(os, "write", zero_on_second)
    zero_dest = tmp_path / "short_zero.md"
    assert rds_commands._exclusive_write_new(zero_dest, "abcdef\n") is False
    assert not zero_dest.exists()

    # 3. OSError mid-write fails and unlinks partial file
    err_calls = {"n": 0}

    def err_on_second(fd: int, buf) -> int:
        err_calls["n"] += 1
        if err_calls["n"] == 1:
            return real_write(fd, bytes(buf)[:2])
        raise OSError("disk full")

    monkeypatch.setattr(os, "write", err_on_second)
    err_dest = tmp_path / "short_err.md"
    assert rds_commands._exclusive_write_new(err_dest, "abcdef\n") is False
    assert not err_dest.exists()


def test_r3_fix7_sync_rolls_back_unmodified_new_files_on_manifest_failure(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Bro."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="Story."), encoding="utf-8")

    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)

    real_excl = rds_command_sync._exclusive_write_new

    def fail_manifest(dest: Path, content) -> bool:
        if dest.name == rds_commands.MANIFEST_FILENAME:
            # Simulate concurrent user edit on story.md while bro.md stays untouched
            (cc / "story.md").write_text("# user edited mid-sync\n", encoding="utf-8")
            return False
        return real_excl(dest, content)

    monkeypatch.setattr(rds_command_sync, "_exclusive_write_new", fail_manifest)
    res1 = rds_commands.sync_commands(repo, home=home)
    assert str(cc / rds_commands.MANIFEST_FILENAME) in res1["conflicts"]
    assert f"rollback_failed: {cc / 'story.md'}" in res1["conflicts"]
    assert not (cc / "bro.md").exists()
    assert str(cc / "bro.md") not in res1["written"]
    assert (cc / "story.md").read_text(encoding="utf-8") == "# user edited mid-sync\n"

    # Once manifest commit works again, rolled-back bro.md installs cleanly while edited story.md stays protected as conflict
    monkeypatch.setattr(rds_command_sync, "_exclusive_write_new", real_excl)
    res2 = rds_commands.sync_commands(repo, home=home)
    assert str(cc / "bro.md") in res2["written"]
    assert str(cc / "story.md") in res2["conflicts"]
    assert (cc / "story.md").read_text(encoding="utf-8") == "# user edited mid-sync\n"


def test_r3_fix8_skill_router_slow_path_watermark_uses_cmd_same_turn(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    goal = proj / "GOAL.md"
    goal.write_text("# Goal\n", encoding="utf-8")
    prof = tmp_path / "prof.json"
    prof.write_text(
        json.dumps({
            "compact_warn_tokens": 384_000,
            "cold_read_challenge": {"enabled": False},
            "frontier_alignment": {"enabled": False},
        }),
        encoding="utf-8",
    )

    # 1. New turn_id with IDENTICAL transcript_sig (same_prompt=True, cmd_same_turn=False) -> slow path MUST emit watermark!
    tr1 = tmp_path / "tr_new_turn.jsonl"
    tr1.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 100_000}) + "\n", encoding="utf-8")
    st_orig = tr1.stat()
    c1, u1 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="wm-slow-1", transcript_path=tr1, turn_id="t1")
    assert "[Slash Command: /bro]" in c1 and u1 == ""

    # Rewrite with exact same byte length + mtime so transcript_sig is unchanged while tokens cross 384k
    tr1.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 400_000}) + "\n", encoding="utf-8")
    os.utime(tr1, ns=(st_orig.st_atime_ns, st_orig.st_mtime_ns))
    c2, u2 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="wm-slow-1", transcript_path=tr1, turn_id="t2")
    assert "[Slash Command: /bro]" in c2 and "~400k / 384k" in u2

    # 2. Same turn_id with GROWN transcript + watch change forcing slow path (same_prompt=False, cmd_same_turn=True) -> MUST suppress watermark!
    tr2 = tmp_path / "tr_same_turn.jsonl"
    tr2.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 100_000}) + "\n", encoding="utf-8")
    c3, u3 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="wm-slow-2", transcript_path=tr2, turn_id="t1")
    assert "[Slash Command: /bro]" in c3 and u3 == ""

    tr2.write_text(
        tr2.read_text(encoding="utf-8")
        + json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 450_000}) + "\n",
        encoding="utf-8",
    )
    goal.write_text("# Goal updated to force slow path\n", encoding="utf-8")
    c4, u4 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="wm-slow-2", transcript_path=tr2, turn_id="t1")
    assert "[Slash Command: /bro]" not in c4 and u4 == ""


def test_r4_01_and_p2_2_yaml_literal_stems_canonical_roundtrip_and_budget(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    cdir = repo / "commands"
    cdir.mkdir(parents=True)

    # 1. YAML boolean/null literal stems rejected even when frontmatter `name` is quoted
    for stem in ("on", "off", "yes", "no", "true", "false", "null", "y", "n"):
        (cdir / f"{stem}.md").write_text(
            f'---\nname: "{stem}"\ndescription: "Valid desc."\ndisable-model-invocation: true\n---\n\nBody.\n',
            encoding="utf-8",
        )
    errs = rds_commands.validate_commands(repo)
    for stem in ("on", "off", "yes", "no", "true", "false", "null", "y", "n"):
        assert any(f"{stem}.md" in e and "YAML boolean/null literal stem" in e for e in errs), (stem, errs)
        assert rds_commands.load_command(stem, commands_dir=cdir) is None
        assert rds_commands.match_leading_command(f"/{stem} hi", commands_dir=cdir) is None
    assert rds_commands.list_commands(cdir) == {}

    # 2. Windows reserved device stems rejected
    for dev in ("con", "nul", "aux", "prn", "com1", "lpt1"):
        cmd, derrs = rds_commands.validate_command_text(
            dev, _make_cmd_md(dev), label=f"commands/{dev}.md",
        )
        assert cmd is None and any("Windows reserved" in e for e in derrs), (dev, derrs)
        assert rds_commands.load_command(dev, commands_dir=cdir) is None

    # 3. P2-2a: 30-line source without blank line after `---` renders 31 canonical lines -> rejected
    raw_30 = (
        "---\nname: tight\ndescription: \"Ok.\"\ndisable-model-invocation: true\n---\n"
        + "".join(f"line {i}\n" for i in range(25))
    )
    assert len(raw_30.splitlines()) == 30
    cmd30, errs30 = rds_commands.validate_command_text("tight", raw_30, label="commands/tight.md")
    assert cmd30 is None and any("Canonical command line budget exceeded" in e for e in errs30), errs30

    # 4. P2-2b: <=1800B source whose unquoted description expands >1800B after JSON escaping -> rejected
    raw_desc = 'a "quoted" ' * 40
    raw_body = "x" * (1800 - len(f"---\nname: tightb\ndescription: {raw_desc}\ndisable-model-invocation: true\n---\n\n\n") - 2)
    raw_b = f"---\nname: tightb\ndescription: {raw_desc}\ndisable-model-invocation: true\n---\n\n{raw_body}\n"
    assert len(raw_b.encode("utf-8")) <= rds_commands.COMMAND_MAX_BYTES
    cmd_b, errs_b = rds_commands.validate_command_text("tightb", raw_b, label="commands/tightb.md")
    assert cmd_b is None and any("Canonical command byte budget exceeded" in e for e in errs_b), errs_b

    # 5. Live catalog canonical round-trip V(R(c)) == c, plus CRLF multiline body round-trip
    crlf_doc = "---\r\nname: crlf-ok\r\ndescription: \"Windows CRLF.\"\r\ndisable-model-invocation: true\r\n---\r\n\r\nLine 1.\r\nLine 2.\r\n"
    crlf_cmd, crlf_errs = rds_commands.validate_command_text("crlf-ok", crlf_doc, label="commands/crlf-ok.md")
    assert crlf_errs == [] and crlf_cmd is not None and crlf_cmd["body"] == "Line 1.\nLine 2."
    for name, meta in rds_commands.list_commands(ROOT / "commands").items():
        canon = rds_commands.render_canonical_command(meta)
        rt, rt_errs = rds_commands.validate_command_text(name, canon, label=f"commands/{name}.md")
        assert rt_errs == [] and rt is not None
        assert rt["name"] == meta["name"] and rt["description"] == meta["description"] and rt["body"] == meta["body"]


def test_r4_02_windows_extension_case_never_bricks_manifest(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vA", body="Body A."), encoding="utf-8")

    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home) == 0

    if os.name == "nt":
        # Rename installed bro.md -> Bro.MD and refresh manifest on vB pre-applied, then real commit on vC
        (cc / "bro.md").rename(cc / "Bro.MD")
        (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vB", body="Body B."), encoding="utf-8")
        canon_b = rds_commands.render_canonical_command(rds_commands.load_command("bro", repo / "commands"))
        (cc / "Bro.MD").write_text(canon_b, encoding="utf-8", newline="\n")

        res_b = rds_commands.sync_commands(repo, home=home)
        assert res_b["conflicts"] == [] and res_b["removed"] == []
        mf_b = json.loads((cc / rds_commands.MANIFEST_FILENAME).read_text(encoding="utf-8"))["files"]
        assert list(mf_b.keys()) == ["bro.md"]
        lines_b, bad_b = rds_commands.commands_status(repo, home=home)
        assert bad_b == 0 and all(ln.startswith("OK  cmds") for ln in lines_b), lines_b

        (cc / "Bro.MD").rename(cc / "BRO.MD")
        (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vC", body="Body C."), encoding="utf-8")
        res_c = rds_commands.sync_commands(repo, home=home)
        assert res_c["conflicts"] == [] and len(res_c["written"]) == 1
        mf_c = json.loads((cc / rds_commands.MANIFEST_FILENAME).read_text(encoding="utf-8"))["files"]
        assert list(mf_c.keys()) == ["bro.md"]
        lines_c, bad_c = rds_commands.commands_status(repo, home=home)
        assert bad_c == 0 and all(ln.startswith("OK  cmds") for ln in lines_c), lines_c


def test_r4_03_strict_manifest_schema_keys_sha_and_boundary(tmp_path: Path) -> None:
    cc = tmp_path / "cmds"
    cc.mkdir()
    mpath = cc / rds_commands.MANIFEST_FILENAME
    good_sha = "a" * 64

    bad_manifests = [
        json.dumps({"schema": True, "files": {}}),
        json.dumps({"schema": 1, "files": {}, "extra": 1}),
        json.dumps({"schema": 1, "files": {"bro.md": "not-hex"}}),
        json.dumps({"schema": 1, "files": {"bro.md": "A" * 64}}),
        json.dumps({"schema": 1, "files": {"Bro.md": good_sha}}),
        json.dumps({"schema": 1, "files": {"bro.MD": good_sha}}),
        json.dumps({"schema": 1, "files": {"C:bro.md": good_sha}}),
        json.dumps({"schema": 1, "files": {"con.md": good_sha}}),
        json.dumps({"schema": 1, "files": {"../escape.md": good_sha}}),
        '{"schema": 1, "files": {"bro.md": "' + good_sha + '", "bro.md": "' + ("b" * 64) + '"}}',
        '{"schema": 1, "files": {"bro.md": "' + good_sha + '", "BRO.md": "' + ("b" * 64) + '"}}',
    ]
    for payload in bad_manifests:
        mpath.write_text(payload, encoding="utf-8")
        files, err = rds_commands._read_manifest(cc)
        assert files == {} and err is not None, payload

    # Valid canonical manifest succeeds
    mpath.write_text(json.dumps({"schema": 1, "files": {"bro.md": good_sha}}), encoding="utf-8")
    files, err = rds_commands._read_manifest(cc)
    assert err is None and files == {"bro.md": good_sha}

    # Hardlinked manifest rejected
    link_copy = tmp_path / "mf_hardlink.json"
    os.link(mpath, link_copy)
    files_hl, err_hl = rds_commands._read_manifest(cc)
    assert files_hl == {} and err_hl is not None


def test_r4_04_manifest_failure_rolls_back_creates_updates_and_removes(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vA", body="Version A."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="vA", body="Story A."), encoding="utf-8")
    (repo / "commands" / "old.md").write_text(_make_cmd_md("old", desc="vA", body="Old A."), encoding="utf-8")

    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home) == 0
    old_orig_bytes = (cc / "old.md").read_bytes()

    # Source updates bro->vB and story->vB, removes old, creates fresh
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vB", body="Version B."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="vB", body="Story B."), encoding="utf-8")
    (repo / "commands" / "old.md").unlink()
    (repo / "commands" / "fresh.md").write_text(_make_cmd_md("fresh", desc="v1", body="Fresh."), encoding="utf-8")

    real_replace = rds_command_sync._write_temp_atomic_replace

    def fail_mf(tdir: Path, dest: Path, content, *, pre_replace=None) -> bool:
        if dest.name == rds_commands.MANIFEST_FILENAME:
            # User edits story.md mid-flight -> rollback must NEVER overwrite user edit!
            (cc / "story.md").write_text("# user edit mid-sync\n", encoding="utf-8")
            return False
        return real_replace(tdir, dest, content, pre_replace=pre_replace)

    monkeypatch.setattr(rds_command_sync, "_write_temp_atomic_replace", fail_mf)
    res1 = rds_commands.sync_commands(repo, home=home)
    assert str(cc / rds_commands.MANIFEST_FILENAME) in res1["conflicts"]
    assert not (cc / "fresh.md").exists() and str(cc / "fresh.md") not in res1["written"]
    assert "Version A." in (cc / "bro.md").read_text(encoding="utf-8") and str(cc / "bro.md") not in res1["written"]
    assert (cc / "old.md").read_bytes() == old_orig_bytes and str(cc / "old.md") not in res1["removed"]
    assert (cc / "story.md").read_text(encoding="utf-8") == "# user edit mid-sync\n"

    # Once manifest commit recovers and bro upgrades to vC, bro upgrades cleanly (no permanent conflict!)
    monkeypatch.setattr(rds_command_sync, "_write_temp_atomic_replace", real_replace)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vC", body="Version C."), encoding="utf-8")
    res2 = rds_commands.sync_commands(repo, home=home)
    assert str(cc / "bro.md") in res2["written"] and "Version C." in (cc / "bro.md").read_text(encoding="utf-8")
    assert str(cc / "fresh.md") in res2["written"]
    assert str(cc / "old.md") in res2["removed"] and not (cc / "old.md").exists()
    assert str(cc / "story.md") in res2["conflicts"] and (cc / "story.md").read_text(encoding="utf-8") == "# user edit mid-sync\n"

    # Empty-manifest unlink() failure also rolls back untouched removes so manifest and disk stay consistent
    repo2 = tmp_path / "repo2"
    (repo2 / "commands").mkdir(parents=True)
    (repo2 / "commands" / "solo.md").write_text(_make_cmd_md("solo", desc="Solo.", body="Solo body."), encoding="utf-8")
    home2 = tmp_path / "home2"
    cc2 = home2 / ".claude" / "commands"
    cc2.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo2, home=home2) == 0
    solo_bytes = (cc2 / "solo.md").read_bytes()
    (repo2 / "commands" / "solo.md").unlink()
    real_unlink = Path.unlink

    def fail_mf_unlink(self: Path, *a, **kw):
        if self.name == rds_commands.MANIFEST_FILENAME:
            raise PermissionError("locked manifest")
        return real_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", fail_mf_unlink)
    res_empty = rds_commands.sync_commands(repo2, home=home2)
    assert str(cc2 / rds_commands.MANIFEST_FILENAME) in res_empty["conflicts"]
    assert (cc2 / "solo.md").read_bytes() == solo_bytes and res_empty["removed"] == []


def test_r4_05_empty_prompt_does_not_corrupt_command_dedup(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\n", encoding="utf-8")
    prof = tmp_path / "prof.json"
    prof.write_text(
        json.dumps({"cold_read_challenge": {"enabled": False}, "frontier_alignment": {"enabled": False}}),
        encoding="utf-8",
    )
    tr = tmp_path / "tr.jsonl"
    tr.write_text(json.dumps({"type": "USER", "input_tokens": 100}) + "\n", encoding="utf-8")

    # Sequence /bro@t1 -> ""@t2 -> /bro@t2 MUST inject /bro in t2 (never swallowed by stale prompt_sig!)
    c1, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="empty-dedup", transcript_path=tr, turn_id="t1")
    assert "[Slash Command: /bro]" in c1
    c_empty, _ = skill_router._build_hook_parts("", cwd=proj, profile_path=prof, session_id="empty-dedup", transcript_path=tr, turn_id="t2")
    assert "[Slash Command: /bro]" not in c_empty
    c2, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="empty-dedup", transcript_path=tr, turn_id="t2")
    assert "[Slash Command: /bro]" in c2
    # Intra-turn repeat in t2 still deduplicates cleanly
    c2_dup, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="empty-dedup", transcript_path=tr, turn_id="t2")
    assert c2_dup == ""


def test_r4_p2_1_yaml_unicode_spaces_separators_and_decoded_controls() -> None:
    bad_docs = [
        "---\nname: demo\ndescription: \"Ok.\"\ndisable-model-invocation: true\u00a0\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\x0bline\ndisable-model-invocation: true\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\x0cline\ndisable-model-invocation: true\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\x85line\ndisable-model-invocation: true\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\x9fline\ndisable-model-invocation: true\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\u2028line\ndisable-model-invocation: true\n---\n\nBody.\n",
        "---\nname: demo\ndescription: ok\u2029line\ndisable-model-invocation: true\n---\n\nBody.\n",
        '---\nname: demo\ndescription: "bad\\u0085ctrl"\ndisable-model-invocation: true\n---\n\nBody.\n',
        '---\nname: demo\ndescription: "bad\\u2028sep"\ndisable-model-invocation: true\n---\n\nBody.\n',
        '---\nname: demo\ndescription: "bad\\u0000nul"\ndisable-model-invocation: true\n---\n\nBody.\n',
        '---\nname: demo\ndescription: "bad\\nline"\ndisable-model-invocation: true\n---\n\nBody.\n',
    ]
    for doc in bad_docs:
        cmd, errs = rds_commands.validate_command_text("demo", doc, label="commands/demo.md")
        assert cmd is None and errs, repr(doc)


def test_r4_p2_3_and_p2_4_lock_write_failure_cleanup_and_mkdir_isolation(tmp_path: Path, monkeypatch) -> None:
    # P2-3: PID write failure inside _target_dir_lock must unlink lockfile (never orphan .rds-commands.lock)
    cc = tmp_path / "lock_dir"
    cc.mkdir()
    real_write = os.write
    monkeypatch.setattr(os, "write", lambda _fd, _buf: (_ for _ in ()).throw(OSError("ENOSPC")))
    with pytest.raises(OSError):
        with rds_command_sync._target_dir_lock(cc):
            pass
    assert not (cc / rds_commands.LOCK_FILENAME).exists()
    monkeypatch.setattr(os, "write", real_write)
    with rds_command_sync._target_dir_lock(cc):
        assert (cc / rds_commands.LOCK_FILENAME).is_file()
    assert not (cc / rds_commands.LOCK_FILENAME).exists()

    # P2-4: PermissionError on .claude/commands mkdir records conflict and still syncs .codex/prompts
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Bro."), encoding="utf-8")
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".codex").mkdir(parents=True)
    bad_claude = home / ".claude" / "commands"
    real_mkdir = Path.mkdir

    def guarded_mkdir(self: Path, *a, **kw):
        if self == bad_claude:
            raise PermissionError("denied")
        return real_mkdir(self, *a, **kw)

    monkeypatch.setattr(Path, "mkdir", guarded_mkdir)
    res = rds_commands.sync_commands(repo, home=home)
    assert any(str(bad_claude) in c for c in res["conflicts"]), res
    assert str(home / ".codex" / "prompts" / "bro.md") in res["written"]
    assert (home / ".codex" / "prompts" / "bro.md").is_file()


def test_r4_p2_5_scan_skill_names_oserror_and_module_split_contract(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "skills").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Bro."), encoding="utf-8")

    real_is_dir = Path.is_dir

    def boom_skills(self: Path) -> bool:
        if self == repo / "skills":
            raise PermissionError("unreadable skills")
        return real_is_dir(self)

    monkeypatch.setattr(Path, "is_dir", boom_skills)
    assert rds_commands._scan_skill_names(repo) is None
    assert rds_commands._skill_collides("bro", repo_root=repo, skill_names=None) is True
    assert rds_commands._scan_source_commands(repo)[0] == "invalid"
    assert rds_commands.list_commands(repo / "commands") == {}
    assert rds_commands.load_command("bro", commands_dir=repo / "commands") is None

    # Backward-compatible re-export checks (module size enforced centrally by test_doc_hygiene)
    for attr in (
        "plan_command_sync", "sync_commands", "commands_status", "MANIFEST_FILENAME", "LOCK_FILENAME",
        "_exclusive_write_new", "_atomic_replace_checked", "_checked_unlink", "_file_identity", "_sha256_lf",
    ):
        assert hasattr(rds_commands, attr), attr


def test_r5_polish_all_seven_guards(tmp_path: Path, monkeypatch) -> None:
    # 1. R5-01 & R5-04: manifest pre_replace/exclusive-create + empty-manifest swapped to dir triggers rollback & rollback_failed
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vA", body="Body A."), encoding="utf-8")
    home = tmp_path / "home"
    cc = home / ".claude" / "commands"
    cc.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home) == 0
    bro_orig = (cc / "bro.md").read_bytes()

    # Empty-manifest delete: swap manifest to a directory after removing bro.md -> commit_ok=False -> bro.md restored!
    (repo / "commands" / "bro.md").unlink()
    mpath = cc / rds_commands.MANIFEST_FILENAME
    real_unlink = rds_command_sync._checked_unlink
    swapped = {"done": False}

    def swap_mf_to_dir(dest: Path, expected_ident, expected_sha: str) -> bool:
        if dest == cc / "bro.md" and not swapped["done"]:
            ok = real_unlink(dest, expected_ident, expected_sha)
            if ok:
                swapped["done"] = True
                mpath.unlink()
                mpath.mkdir()
            return ok
        return real_unlink(dest, expected_ident, expected_sha)

    monkeypatch.setattr(rds_command_sync, "_checked_unlink", swap_mf_to_dir)
    res_swap = rds_commands.sync_commands(repo, home=home)
    assert swapped["done"] is True and str(mpath) in res_swap["conflicts"]
    assert (cc / "bro.md").read_bytes() == bro_orig and res_swap["removed"] == []
    monkeypatch.setattr(rds_command_sync, "_checked_unlink", real_unlink)
    mpath.rmdir()

    # 2. R5-02: _target_dir_lock does NOT unlink a swapped lockfile with a different inode
    ldir = tmp_path / "lock_swap"
    ldir.mkdir()
    lp = ldir / rds_commands.LOCK_FILENAME
    with rds_command_sync._target_dir_lock(ldir):
        lp.unlink()
        lp.write_text("other-holder\n", encoding="utf-8")
    assert lp.is_file() and lp.read_text(encoding="utf-8") == "other-holder\n"

    # 3. R5-05 & R5-06: physical CRLF+BOM bytes > 1,800 rejected by validate_command_file; \ufffe/\uffff rejected
    cdir = tmp_path / "cmd_phys"
    cdir.mkdir()
    # 20 CRLF lines + 3-byte UTF-8 BOM: LF text is <=1,800B, physical file is >1,800B
    hdr = "---\nname: phys\ndescription: \"Ok.\"\ndisable-model-invocation: true\n---\n\n"
    line = ("a" * 87) + "\n"  # 20 * 88 = 1760; + hdr (71) > 1800? adjust precisely:
    body_lines = [("a" * 80) for _ in range(21)]
    lf_text = hdr + "\n".join(body_lines) + "\n"
    pad = rds_commands.COMMAND_MAX_BYTES - len(lf_text.encode("utf-8"))
    lf_text = lf_text[:-1] + ("b" * pad) + "\n"
    assert len(lf_text.encode("utf-8")) == rds_commands.COMMAND_MAX_BYTES
    phys_bytes = b"\xef\xbb\xbf" + lf_text.replace("\n", "\r\n").encode("utf-8")
    assert len(phys_bytes) > rds_commands.COMMAND_MAX_BYTES
    phys_p = cdir / "phys.md"
    phys_p.write_bytes(phys_bytes)
    cmd_phys, errs_phys = rds_commands.validate_command_file(phys_p)
    assert cmd_phys is None and any("byte budget exceeded" in e for e in errs_phys), errs_phys
    for bad_u in ('---\nname: u\ndescription: "x\\ufffey"\ndisable-model-invocation: true\n---\n\nBody.\n',
                  '---\nname: u\ndescription: "x\\uffffy"\ndisable-model-invocation: true\n---\n\nBody.\n',
                  "---\nname: u\ndescription: x\ufffey\ndisable-model-invocation: true\n---\n\nBody.\n"):
        assert rds_commands.validate_command_text("u", bad_u, label="commands/u.md")[0] is None

    # 4. R5-08: manifest >65_536B and RecursionError JSON caught cleanly without aborting sibling client sync
    home_r = tmp_path / "home_rec"
    c_cl = home_r / ".claude" / "commands"
    c_cx = home_r / ".codex" / "prompts"
    c_cl.mkdir(parents=True)
    c_cx.mkdir(parents=True)
    (c_cl / rds_commands.MANIFEST_FILENAME).write_text("[" * 2000 + "]" * 2000, encoding="utf-8")
    assert rds_commands._read_manifest(c_cl)[1] is not None
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vA", body="Body A."), encoding="utf-8")
    res_rec = rds_commands.sync_commands(repo, home=home_r)
    assert any(str(c_cl / rds_commands.MANIFEST_FILENAME) in c for c in res_rec["conflicts"])
    assert str(c_cx / "bro.md") in res_rec["written"]
    (c_cl / rds_commands.MANIFEST_FILENAME).write_text(" " * (rds_command_sync.MANIFEST_MAX_BYTES + 10), encoding="utf-8")
    assert "exceeds" in (rds_commands._read_manifest(c_cl)[1] or "")

    # 5. R5-10: duplicate intra-turn /bro (fast-path & slow-path) does NOT increment turn_idx
    proj = tmp_path / "proj_tidx"
    proj.mkdir()
    goal = proj / "GOAL.md"
    goal.write_text("# Goal\n", encoding="utf-8")
    prof = tmp_path / "prof_tidx.json"
    prof.write_text(json.dumps({"cold_read_challenge": {"enabled": False}, "frontier_alignment": {"enabled": False}}), encoding="utf-8")
    tr = tmp_path / "tr_tidx.jsonl"
    tr.write_text(json.dumps({"type": "USER", "input_tokens": 50}) + "\n", encoding="utf-8")
    skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tidx-s", transcript_path=tr, turn_id="t1")
    _, cache1 = skill_router._load_router_cache(proj, "tidx-s")
    skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tidx-s", transcript_path=tr, turn_id="t1")
    _, cache2 = skill_router._load_router_cache(proj, "tidx-s")
    goal.write_text("# Goal changed to force slow path\n", encoding="utf-8")
    skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="tidx-s", transcript_path=tr, turn_id="t1")
    _, cache3 = skill_router._load_router_cache(proj, "tidx-s")
    assert cache1["turn_idx"] == cache2["turn_idx"] == cache3["turn_idx"] == 1

    # 6. R5-11: commands_status() reports drifted when disk matches source vB while manifest still records vA
    home_st = tmp_path / "home_st"
    cc_st = home_st / ".claude" / "commands"
    cc_st.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home_st) == 0
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="vB", body="Body B."), encoding="utf-8")
    canon_b = rds_commands.render_canonical_command(rds_commands.load_command("bro", repo / "commands"))
    (cc_st / "bro.md").write_text(canon_b, encoding="utf-8", newline="\n")
    st_lines, st_bad = rds_commands.commands_status(repo, home=home_st)
    assert st_bad == 1 and any("drifted=bro" in ln for ln in st_lines), st_lines
    assert sync_skills.sync_commands_cli(repo, home=home_st) == 0
    ok_lines, ok_bad = rds_commands.commands_status(repo, home=home_st)
    assert ok_bad == 0 and all(ln.startswith("OK  cmds") for ln in ok_lines), ok_lines
