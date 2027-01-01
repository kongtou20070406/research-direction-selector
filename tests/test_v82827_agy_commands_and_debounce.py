"""Dual positive & negative regression suite for v8.28.27 Antigravity `/` menu skill-dir sync and invocationNum debounce."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.kernel import sync as rds_command_skill_sync  # noqa: E402  # noqa: E402
from rds.kernel import command_sync as rds_command_sync  # noqa: E402  # noqa: E402
from rds.kernel import commands as rds_commands  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402
import sync_skills  # noqa: E402


def _make_cmd_md(name: str, desc: str = "Demo command.", body: str = "Do the thing.") -> str:
    return f"---\nname: {name}\ndescription: {json.dumps(desc)}\ndisable-model-invocation: true\n---\n\n{body}\n"


def _make_dir_link(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    else:
        os.symlink(target, link, target_is_directory=True)


def test_antigravity_skill_dir_sync_lifecycle_and_zero_takeover(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Plain human v1.", body="Body v1."), encoding="utf-8")
    (repo / "commands" / "unslop.md").write_text(_make_cmd_md("unslop", desc="Cut AI tells.", body="Cut slop."), encoding="utf-8")

    # 1. Absent ~/.gemini/config is NEVER created
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    res_empty = rds_commands.sync_commands(repo, home=empty_home)
    assert res_empty["targets"] == [] and not (empty_home / ".gemini").exists()

    # 2. Existing ~/.gemini/config creates skills/ and mirrors <name>/SKILL.md without touching unrelated skills
    home = tmp_path / "home"
    skills = home / ".gemini" / "config" / "skills"
    (skills / "gpuhub").mkdir(parents=True)
    (skills / "gpuhub" / "SKILL.md").write_text("---\nname: gpuhub\ndescription: GPU cluster.\n---\nKeep me.\n", encoding="utf-8")
    # Unmanaged skill matching a command name (even with identical bytes!) MUST conflict, never be taken over
    (skills / "bro").mkdir()
    canon_bro = rds_commands.render_canonical_command(rds_commands.load_command("bro", repo / "commands"))
    (skills / "bro" / "SKILL.md").write_text(canon_bro, encoding="utf-8", newline="\n")

    res1 = rds_commands.sync_commands(repo, home=home)
    assert str(skills / "bro") in res1["conflicts"]
    assert str(skills / "unslop" / "SKILL.md") in res1["written"]
    assert (skills / "gpuhub" / "SKILL.md").read_text(encoding="utf-8").endswith("Keep me.\n")
    mf1 = json.loads((skills / rds_commands.MANIFEST_FILENAME).read_text(encoding="utf-8"))
    assert set(mf1["files"].keys()) == {"unslop/SKILL.md"}

    # Remove unmanaged bro/ so RDS manages both cleanly; status reports OK
    (skills / "bro" / "SKILL.md").unlink()
    (skills / "bro").rmdir()
    assert sync_skills.sync_commands_cli(repo, home=home) == 0
    lines_ok, bad_ok = rds_commands.commands_status(repo, home=home)
    assert bad_ok == 0 and any(ln.startswith("OK  cmds") and str(skills) in ln for ln in lines_ok), lines_ok

    # 3. Managed update refreshes SKILL.md cleanly; local user edit is protected as conflict
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="Plain human v2.", body="Body v2."), encoding="utf-8")
    res_upd = rds_commands.sync_commands(repo, home=home)
    assert res_upd["conflicts"] == [] and str(skills / "bro" / "SKILL.md") in res_upd["written"]
    assert "Body v2." in (skills / "bro" / "SKILL.md").read_text(encoding="utf-8")

    (skills / "unslop" / "SKILL.md").write_text("# User customized unslop\n", encoding="utf-8")
    res_edit = rds_commands.sync_commands(repo, home=home)
    assert str(skills / "unslop" / "SKILL.md") in res_edit["conflicts"]
    assert (skills / "unslop" / "SKILL.md").read_text(encoding="utf-8") == "# User customized unslop\n"

    # 4. Windows case-variant dir rename (bro -> Bro) stays unchanged, NEVER stale/deleted
    if os.name == "nt":
        (skills / "bro").rename(skills / "Bro")
        res_case = rds_commands.sync_commands(repo, home=home, dry_run=True)
        assert res_case["removed"] == []
        assert any(Path(p).parent.name.lower() == "bro" for p in res_case["unchanged"]), res_case
        (skills / "Bro").rename(skills / "bro")

    # 5. Stale removal removes SKILL.md + empty dir, but preserves extra user files inside that dir
    (skills / "bro" / "user_notes.txt").write_text("keep my note\n", encoding="utf-8")
    (repo / "commands" / "bro.md").unlink()
    st_lines, st_bad = rds_commands.commands_status(repo, home=home)
    assert st_bad == 2 and any("stale=bro" in ln and "conflict=1" in ln for ln in st_lines), st_lines
    res_rm = rds_commands.sync_commands(repo, home=home)
    assert str(skills / "bro" / "SKILL.md") in res_rm["removed"]
    assert not (skills / "bro" / "SKILL.md").exists()
    assert (skills / "bro" / "user_notes.txt").read_text(encoding="utf-8") == "keep my note\n"


def test_antigravity_skill_dir_security_symlinks_hardlinks_and_rollback(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    (repo / "commands").mkdir(parents=True)
    (repo / "commands" / "bro.md").write_text(_make_cmd_md("bro", desc="v1", body="v1."), encoding="utf-8")
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="s1", body="s1."), encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()

    # 1. Symlink/junction at intermediate parent `.gemini` or `.gemini/config` or `skills` is rejected
    for rel_link in (Path(".gemini"), Path(".gemini/config"), Path(".gemini/config/skills")):
        h = tmp_path / f"h_{rel_link.name}"
        (h / rel_link.parent).mkdir(parents=True, exist_ok=True)
        _make_dir_link(h / rel_link, outside)
        res = rds_commands.sync_commands(repo, home=h)
        assert res["conflicts"] and res["written"] == [] and list(outside.iterdir()) == []

    # 2. Symlink/junction on individual skill dir `<skills>/bro` is rejected; sibling `story` still syncs
    home = tmp_path / "home_sec"
    skills = home / ".gemini" / "config" / "skills"
    skills.mkdir(parents=True)
    _make_dir_link(skills / "bro", outside)
    res_sub = rds_commands.sync_commands(repo, home=home)
    assert str(skills / "bro") in res_sub["conflicts"]
    assert str(skills / "story" / "SKILL.md") in res_sub["written"]
    assert list(outside.iterdir()) == []

    # 3. External hardlink (`st_nlink > 1`) on managed `story/SKILL.md` blocks overwrite & delete
    ext_hl = tmp_path / "ext_hardlink.md"
    os.link(skills / "story" / "SKILL.md", ext_hl)
    (repo / "commands" / "story.md").write_text(_make_cmd_md("story", desc="s2", body="s2."), encoding="utf-8")
    res_hl = rds_commands.sync_commands(repo, home=home)
    assert str(skills / "story" / "SKILL.md") in res_hl["conflicts"]
    assert "s1." in ext_hl.read_text(encoding="utf-8")
    ext_hl.unlink()

    # 4. Malformed manifest entries (`bro.md` flat key or `../esc/SKILL.md`) rejected on skill_dir layout
    bad_dir = tmp_path / "bad_mf"
    bad_dir.mkdir()
    for bad_key in ("bro.md", "../esc/SKILL.md", "con/SKILL.md", "bro/other.md"):
        (bad_dir / rds_commands.MANIFEST_FILENAME).write_text(
            json.dumps({"schema": 1, "files": {bad_key: "a" * 64}}), encoding="utf-8",
        )
        assert rds_command_sync._read_manifest(bad_dir, layout="skill_dir")[1] is not None, bad_key

    # 5. Transactional rollback on manifest commit failure removes created dir and restores removed dir
    home_rb = tmp_path / "home_rb"
    sk_rb = home_rb / ".gemini" / "config" / "skills"
    sk_rb.mkdir(parents=True)
    assert sync_skills.sync_commands_cli(repo, home=home_rb) == 0
    bro_orig = (sk_rb / "bro" / "SKILL.md").read_bytes()
    (repo / "commands" / "bro.md").unlink()
    (repo / "commands" / "added.md").write_text(_make_cmd_md("added", desc="Add", body="Added."), encoding="utf-8")

    mpath = sk_rb / rds_commands.MANIFEST_FILENAME
    real_remove = rds_command_skill_sync.remove_skill_entry
    swapped = {"done": False}

    def sabotage_manifest(tdir: Path, tdir_ident, dest: Path, ident, rec_sha: str, mod):
        res_t = real_remove(tdir, tdir_ident, dest, ident, rec_sha, mod)
        if res_t[0] and dest == sk_rb / "bro" / "SKILL.md" and not swapped["done"]:
            swapped["done"] = True
            mpath.unlink()
            mpath.mkdir()
        return res_t

    monkeypatch.setattr(rds_command_skill_sync, "remove_skill_entry", sabotage_manifest)
    res_rb = rds_commands.sync_commands(repo, home=home_rb)
    assert swapped["done"] is True and str(mpath) in res_rb["conflicts"]
    assert res_rb["written"] == [] and res_rb["removed"] == []
    assert (sk_rb / "bro" / "SKILL.md").read_bytes() == bro_orig
    assert not (sk_rb / "added").exists()
    monkeypatch.setattr(rds_command_skill_sync, "remove_skill_entry", real_remove)

    # 6. Global ~/.agents/skills/<name> shadowing conflict (zero silent shadowing)
    home_sh = tmp_path / "home_shadow"
    (home_sh / ".gemini" / "config" / "skills").mkdir(parents=True)
    (home_sh / ".agents" / "skills" / "story").mkdir(parents=True)
    (home_sh / ".agents" / "skills" / "story" / "SKILL.md").write_text("---\nname: story\ndescription: User.\n---\nMine.\n", encoding="utf-8")
    res_sh = rds_commands.sync_commands(repo, home=home_sh)
    assert any("story" in c for c in res_sh["conflicts"])
    assert not (home_sh / ".gemini" / "config" / "skills" / "story").exists()
    assert str(home_sh / ".gemini" / "config" / "skills" / "added" / "SKILL.md") in res_sh["written"]

    # 7. Rollback refuses to populate an unrelated replacement dir AND survives PermissionError on one entry
    home_rb2 = tmp_path / "home_rb2"
    sk_rb2 = home_rb2 / ".gemini" / "config" / "skills"
    sk_rb2.mkdir(parents=True)
    repo2 = tmp_path / "repo2"
    (repo2 / "commands").mkdir(parents=True)
    (repo2 / "commands" / "alpha.md").write_text(_make_cmd_md("alpha", body="Alpha."), encoding="utf-8")
    (repo2 / "commands" / "beta.md").write_text(_make_cmd_md("beta", body="Beta."), encoding="utf-8")
    assert sync_skills.sync_commands_cli(repo2, home=home_rb2) == 0
    (repo2 / "commands" / "alpha.md").unlink()
    (repo2 / "commands" / "beta.md").unlink()
    mpath2 = sk_rb2 / rds_commands.MANIFEST_FILENAME
    swapped2 = {"done": False}

    def sabotage_with_replacement_dir(tdir: Path, tdir_ident, dest: Path, ident, rec_sha: str, mod):
        res_t = real_remove(tdir, tdir_ident, dest, ident, rec_sha, mod)
        if res_t[0] and dest == sk_rb2 / "alpha" / "SKILL.md" and not swapped2["done"]:
            swapped2["done"] = True
            (sk_rb2 / "alpha").mkdir()
            (sk_rb2 / "alpha" / "unrelated.txt").write_text("user dir\n", encoding="utf-8")
            mpath2.unlink()
            mpath2.mkdir()
        return res_t

    monkeypatch.setattr(rds_command_skill_sync, "remove_skill_entry", sabotage_with_replacement_dir)
    res_rb2 = rds_commands.sync_commands(repo2, home=home_rb2)
    assert any("rollback_failed:" in c and "alpha" in c for c in res_rb2["conflicts"]), res_rb2
    assert not (sk_rb2 / "alpha" / "SKILL.md").exists()
    assert (sk_rb2 / "alpha" / "unrelated.txt").read_text(encoding="utf-8") == "user dir\n"
    assert (sk_rb2 / "beta" / "SKILL.md").is_file()  # second entry still restored cleanly!
    monkeypatch.setattr(rds_command_skill_sync, "remove_skill_entry", real_remove)

    # 8. Manifest size cap prevents writing unreadable >MANIFEST_MAX_BYTES manifest (rolls back cleanly)
    monkeypatch.setattr(rds_command_sync, "MANIFEST_MAX_BYTES", 32)
    home_cap = tmp_path / "home_cap"
    (home_cap / ".gemini" / "config" / "skills").mkdir(parents=True)
    res_cap = rds_commands.sync_commands(repo, home=home_cap)
    assert any(rds_commands.MANIFEST_FILENAME in c for c in res_cap["conflicts"])
    assert not (home_cap / ".gemini" / "config" / "skills" / "story").exists()
    monkeypatch.undo()


def test_skill_router_astra_r1_debounce_edge_cases(tmp_path: Path) -> None:
    proj = tmp_path / "proj_e"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\n", encoding="utf-8")
    prof = tmp_path / "prof_e.json"
    prof.write_text(json.dumps({"compact_warn_tokens": 384_000, "cold_read_challenge": {"enabled": False}, "frontier_alignment": {"enabled": False}}), encoding="utf-8")
    tr = tmp_path / "tr_e.jsonl"
    tr.write_text(json.dumps({"type": "USER", "input_tokens": 100}) + "\n", encoding="utf-8")

    # 1. Empty prompt at turn B inv0 clears prompt_sig so /bro at turn B inv1 is NOT swallowed
    c_a, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-emp", transcript_path=tr, turn_id="tA", invocation_num=0)
    assert "[Slash Command: /bro]" in c_a
    skill_router._build_hook_parts("", cwd=proj, profile_path=prof, session_id="s-emp", transcript_path=tr, turn_id="tB", invocation_num=0)
    c_b, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-emp", transcript_path=tr, turn_id="tB", invocation_num=1)
    assert "[Slash Command: /bro]" in c_b

    # 2. 0 -> 1 -> 0 with UNCHANGED transcript establishes a fresh turn on second inv0
    r0, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-010", transcript_path=tr, invocation_num=0)
    r1, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-010", transcript_path=tr, invocation_num=1)
    r2, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-010", transcript_path=tr, invocation_num=0)
    assert "[Slash Command: /bro]" in r0 and r1 == "" and "[Slash Command: /bro]" in r2

    # 3. /bro -> ok -> /bro within same turn_id injects second /bro cleanly
    q0, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-q", transcript_path=tr, turn_id="t1", invocation_num=0)
    q1, _ = skill_router._build_hook_parts("ok", cwd=proj, profile_path=prof, session_id="s-q", transcript_path=tr, turn_id="t1", invocation_num=1)
    q2, _ = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-q", transcript_path=tr, turn_id="t1", invocation_num=2)
    assert "[Slash Command: /bro]" in q0 and q1 == "" and "[Slash Command: /bro]" in q2

    # 4. Sessionless non-empty prompt at invocation_num=1 is NOT discarded
    sl, _ = skill_router._build_hook_parts("/aicheck x", cwd=proj, profile_path=prof, session_id="", transcript_path=tr, invocation_num=1)
    assert "[Slash Command: /aicheck]" in sl

    # 5. Watermark rearming after compaction observed on debounced invocationNum=1
    tr_wm = tmp_path / "tr_wm.jsonl"
    tr_wm.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 390_000}) + "\n", encoding="utf-8")
    _, u_warn1 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-wm", transcript_path=tr_wm, invocation_num=0)
    assert "390k" in u_warn1
    tr_wm.write_text(json.dumps({"type": "COMPACT_BOUNDARY", "output_tokens": 100}) + "\n", encoding="utf-8")
    skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-wm", transcript_path=tr_wm, invocation_num=1)
    tr_wm.write_text(json.dumps({"type": "PLANNER_RESPONSE", "status": "DONE", "input_tokens": 392_000}) + "\n", encoding="utf-8")
    _, u_warn2 = skill_router._build_hook_parts("/bro", cwd=proj, profile_path=prof, session_id="s-wm", transcript_path=tr_wm, invocation_num=0)
    assert "392k" in u_warn2

    # 6. CLI: changing invocationId does NOT defeat agy debouncing, and claude ignores invocationNum
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    agy_cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "skill_router.py"), "agy", "--profile", str(prof)]
    p_a0 = subprocess.run(agy_cmd, input=json.dumps({"conversationId": "inv-id-s", "cwd": str(proj), "lastUserInput": "/bro", "transcriptPath": str(tr), "invocationId": "id-0", "invocationNum": 0}), capture_output=True, text=True, encoding="utf-8", env=env, check=True)
    p_a1 = subprocess.run(agy_cmd, input=json.dumps({"conversationId": "inv-id-s", "cwd": str(proj), "lastUserInput": "/bro", "transcriptPath": str(tr), "invocationId": "id-1", "invocationNum": 1}), capture_output=True, text=True, encoding="utf-8", env=env, check=True)
    assert "[Slash Command: /bro]" in p_a0.stdout and p_a1.stdout.strip() == ""

    cl_cmd = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "skill_router.py"), "claude", "--profile", str(prof)]
    p_cl = subprocess.run(cl_cmd, input=json.dumps({"cwd": str(proj), "prompt": "/bro", "invocationNum": 1}), capture_output=True, text=True, encoding="utf-8", env=env, check=True)
    assert "[Slash Command: /bro]" in p_cl.stdout


def test_skill_router_invocation_num_debounces_mid_turn_repeat_injections(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    goal = proj / "GOAL.md"
    goal.write_text("# Goal\n", encoding="utf-8")
    prof = tmp_path / "prof.json"
    prof.write_text(json.dumps({"cold_read_challenge": {"enabled": False}, "frontier_alignment": {"enabled": False}}), encoding="utf-8")
    tr = tmp_path / "transcript.jsonl"
    tr.write_text(json.dumps({"type": "USER", "input_tokens": 100}) + "\n", encoding="utf-8")

    # 1. Turn 1 step 0 (invocationNum=0): injects /unslop ONCE
    c0, u0 = skill_router._build_hook_parts(
        "/unslop clean Section 4", cwd=proj, profile_path=prof, session_id="agy-s1", transcript_path=tr, invocation_num=0,
    )
    assert "[Slash Command: /unslop]" in c0 and u0 == ""
    _, cache0 = skill_router._load_router_cache(proj, "agy-s1")

    # 2. Turn 1 steps 1..2 (invocationNum=1, 2): even after transcript grows AND GOAL.md edits, ZERO repeat injection!
    tr.write_text(tr.read_text(encoding="utf-8") + json.dumps({"type": "TOOL", "input_tokens": 250}) + "\n", encoding="utf-8")
    goal.write_text("# Goal updated by tool\n", encoding="utf-8")
    c1, u1 = skill_router._build_hook_parts(
        "/unslop clean Section 4", cwd=proj, profile_path=prof, session_id="agy-s1", transcript_path=tr, invocation_num=1,
    )
    assert c1 == "" and u1 == ""
    _, cache1 = skill_router._load_router_cache(proj, "agy-s1")
    assert cache1["turn_idx"] == cache0["turn_idx"] == 1

    # 3. Mid-turn newly queued user prompt (different prompt text even at invocationNum=2) DOES route once, then step 3 suppresses!
    c2_new, _ = skill_router._build_hook_parts(
        "/aicheck Section 4", cwd=proj, profile_path=prof, session_id="agy-s1", transcript_path=tr, invocation_num=2,
    )
    assert "[Slash Command: /aicheck]" in c2_new
    c3_dup, _ = skill_router._build_hook_parts(
        "/aicheck Section 4", cwd=proj, profile_path=prof, session_id="agy-s1", transcript_path=tr, invocation_num=3,
    )
    assert c3_dup == ""

    # 4. Turn 2 step 0 (invocationNum=0 again, grown transcript): SAME /aicheck re-injects cleanly ONCE!
    tr.write_text(tr.read_text(encoding="utf-8") + json.dumps({"type": "PLANNER_RESPONSE", "input_tokens": 400}) + "\n", encoding="utf-8")
    c_t2, _ = skill_router._build_hook_parts(
        "/aicheck Section 4", cwd=proj, profile_path=prof, session_id="agy-s1", transcript_path=tr, invocation_num=0,
    )
    assert "[Slash Command: /aicheck]" in c_t2

    # 5. Normal skill-matching prompt also debounces mid-turn follow-ups on invocationNum > 0
    s0, _ = skill_router._build_hook_parts(
        "帮我写论文的方法部分和引言", cwd=proj, profile_path=prof, session_id="agy-s2", transcript_path=tr, invocation_num=0,
    )
    assert "paper-write" in s0
    tr.write_text(tr.read_text(encoding="utf-8") + json.dumps({"type": "TOOL", "input_tokens": 450}) + "\n", encoding="utf-8")
    s1, _ = skill_router._build_hook_parts(
        "帮我写论文的方法部分和引言", cwd=proj, profile_path=prof, session_id="agy-s2", transcript_path=tr, invocation_num=1,
    )
    assert s1 == ""

    # 6. CLI stdin JSON test (`invocationNum`: 0 injects, 1 suppresses, boolean True rejected safely)
    assert skill_router._extract_invocation_num({"invocationNum": True}) is None
    assert skill_router._extract_invocation_num({"invocationNum": -1}) is None
    assert skill_router._extract_invocation_num({"invocationNum": 0}) == 0
    assert skill_router._extract_invocation_num({"invocationNum": 3}) == 3

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    cli_base = [sys.executable, "-E", "-s", "-X", "utf8", "-B", str(SCRIPTS / "skill_router.py"), "agy", "--profile", str(prof)]
    p0 = subprocess.run(
        cli_base,
        input=json.dumps({"conversationId": "cli-s1", "cwd": str(proj), "lastUserInput": "/unslop test", "transcriptPath": str(tr), "invocationNum": 0}),
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert "[Slash Command: /unslop]" in p0.stdout
    tr.write_text(tr.read_text(encoding="utf-8") + json.dumps({"type": "TOOL", "input_tokens": 500}) + "\n", encoding="utf-8")
    p1 = subprocess.run(
        cli_base,
        input=json.dumps({"conversationId": "cli-s1", "cwd": str(proj), "lastUserInput": "/unslop test", "transcriptPath": str(tr), "invocationNum": 1}),
        capture_output=True, text=True, encoding="utf-8", env=env, check=True,
    )
    assert p1.stdout.strip() == ""
