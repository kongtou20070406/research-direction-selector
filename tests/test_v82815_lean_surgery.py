"""v8.28.15 Lean Surgery: 20-case behavioral replay, paired byte-reduction CI, and `rds status --ai --brief` tests."""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SKILLS = ROOT / "skills"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import rds_cli  # noqa: E402
import rds_status  # noqa: E402
import skill_router  # noqa: E402

# Immutable pre-surgery `main` (9f406d6) UTF-8 byte baselines per skill.
MAIN_BASELINES: dict[str, dict[str, object]] = {
    "research-gate": {
        "must_read": {"SKILL.md": 7_251},
        "top_then": 577,
        "subroute_then": {"handoff": 208},
    },
    "research-lead": {
        "must_read": {"SKILL.md": 5_615},
        "top_then": 755,
        "subroute_then": {"plain-habits": 170},
    },
    "paper-write": {
        "must_read": {"SKILL.md": 5_020, "references/writing-craft.md": 6_975},
        "top_then": 910,
        "subroute_then": {"method-story": 354, "objection": 219, "revise": 475},
    },
    "paper-figure-craft": {
        "must_read": {"SKILL.md": 4_526},
        "top_then": 449,
        "subroute_then": {},
    },
    "latex-typeset": {
        "must_read": {"SKILL.md": 2_854, "references/venue-recipes.md": 2_582},
        "top_then": 267,
        "subroute_then": {},
    },
}


def _skill_load_bytes_live(
    skill: str,
    matched_subroute_ids: list[str],
    *,
    include_conditional_refs: set[str] | None = None,
) -> int:
    sdir = SKILLS / skill
    cfg = json.loads((sdir / "triggers.json").read_text(encoding="utf-8-sig"))
    loaded_files: set[str] = set()
    total = 0
    for rel in cfg.get("must_read") or []:
        if isinstance(rel, str) and (sdir / rel).is_file() and rel not in loaded_files:
            loaded_files.add(rel)
            total += len((sdir / rel).read_text(encoding="utf-8-sig").encode("utf-8"))
    total += len(str(cfg.get("then") or "").encode("utf-8"))
    for sr in cfg.get("subroutes") or []:
        if not isinstance(sr, dict):
            continue
        sid = str(sr.get("id") or "")
        if sid in matched_subroute_ids:
            total += len(str(sr.get("then") or "").encode("utf-8"))
            ref_file = str(sr.get("ref") or "").split("#", 1)[0].strip()
            if include_conditional_refs and ref_file in include_conditional_refs and ref_file not in loaded_files:
                if (sdir / ref_file).is_file():
                    loaded_files.add(ref_file)
                    total += len((sdir / ref_file).read_text(encoding="utf-8-sig").encode("utf-8"))
    for rel in include_conditional_refs or ():
        if rel not in loaded_files and (sdir / rel).is_file():
            loaded_files.add(rel)
            total += len((sdir / rel).read_text(encoding="utf-8-sig").encode("utf-8"))
    return total


def _skill_load_bytes_main(skill: str, matched_subroute_ids: list[str]) -> int:
    base = MAIN_BASELINES[skill]
    total = sum(int(v) for v in dict(base["must_read"]).values()) + int(base["top_then"])
    sr_map = dict(base["subroute_then"])
    for sid in matched_subroute_ids:
        total += int(sr_map.get(sid, 0))
    return total


def _load_skill_bundle_text(skill: str) -> str:
    sdir = SKILLS / skill
    cfg = json.loads((sdir / "triggers.json").read_text(encoding="utf-8-sig"))
    chunks = [str(cfg.get("then") or "")]
    for rel in cfg.get("must_read") or []:
        p = sdir / str(rel)
        if p.is_file():
            chunks.append(p.read_text(encoding="utf-8-sig"))
    for sr in cfg.get("subroutes") or []:
        if isinstance(sr, dict):
            chunks.append(str(sr.get("then") or ""))
            chunks.append(str(sr.get("ref") or ""))
    return "\n".join(chunks)


# 20-case behavioral replay: 5 skills x 4 scenarios
# (should_trigger, adjacent_non_trigger, multi_skill_combo, boundary_constraint).
REPLAY_CASES: list[dict[str, object]] = [
    # --- 1. research-gate ---
    {
        "id": "rg_should_trigger",
        "skill": "research-gate",
        "kind": "should_trigger",
        "prompt": "帮我先评审一下这个新架构和损失函数设计，定好可证伪的判错线再开训",
        "expect_skills": ["research-gate"],
        "forbid_skills": ["paper-write", "latex-typeset"],
        "expect_subroutes": [],
        "expect_must_read": {"research-gate": ["SKILL.md"]},
    },
    {
        "id": "rg_adjacent_non_trigger",
        "skill": "research-gate",
        "kind": "adjacent_non_trigger",
        "prompt": "今天下午三点记得买杯咖啡，顺便看下明天的天气预报",
        "expect_skills": [],
        "forbid_skills": ["research-gate"],
        "expect_subroutes": [],
    },
    {
        "id": "rg_multi_skill_combo",
        "skill": "research-gate",
        "kind": "multi_skill_combo",
        "prompt": "用主管模式用大白话全局盘点一下进度，顺便评审这个新架构的判错线",
        "expect_skills": ["research-gate", "research-lead"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": [],
    },
    {
        "id": "rg_boundary_handoff",
        "skill": "research-gate",
        "kind": "boundary_constraint",
        "prompt": "请画完整的数据流图，准备换窗口交接给新窗口（handoff）",
        "expect_skills": ["research-gate"],
        "forbid_skills": ["paper-figure-craft"],
        "expect_subroutes": ["handoff"],
        "expect_bundle_tokens": ("research-gate", ("confirmed", "falsified", "unproven")),
    },
    # --- 2. research-lead ---
    {
        "id": "rl_should_trigger",
        "skill": "research-lead",
        "kind": "should_trigger",
        "prompt": "用主管模式全局盘点一下多支线进度，帮我排一下优先级",
        "expect_skills": ["research-lead"],
        "forbid_skills": ["paper-write", "latex-typeset"],
        "expect_subroutes": [],
        "expect_must_read": {"research-lead": ["SKILL.md"]},
    },
    {
        "id": "rl_adjacent_non_trigger",
        "skill": "research-lead",
        "kind": "adjacent_non_trigger",
        "prompt": "帮我写一个 PyTorch 训练脚本并跑一下单测",
        "expect_skills": ["research-gate"],
        "forbid_skills": ["research-lead"],
        "expect_subroutes": [],
    },
    {
        "id": "rl_multi_skill_combo",
        "skill": "research-lead",
        "kind": "multi_skill_combo",
        "prompt": "先用主管模式帮我选下一步方向，顺便润色一下论文摘要",
        "expect_skills": ["research-lead", "paper-write"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": [],
    },
    {
        "id": "rl_boundary_plain_habits",
        "skill": "research-lead",
        "kind": "boundary_constraint",
        "prompt": "请用大白话讲清楚当前进度，别写报告腔和AI味",
        "expect_skills": ["research-lead"],
        "forbid_skills": ["paper-write"],
        "expect_subroutes": ["plain-habits"],
        "expect_bundle_tokens": ("research-lead", ("rds status --ai", "plain-language-and-habits.md")),
    },
    # --- 3. paper-write ---
    {
        "id": "pw_should_trigger",
        "skill": "paper-write",
        "kind": "should_trigger",
        "prompt": "帮我起草这篇论文的摘要和引言，保留负结果边界",
        "expect_skills": ["paper-write"],
        "forbid_skills": ["latex-typeset", "paper-figure-craft"],
        "expect_subroutes": [],
        "expect_must_read": {"paper-write": ["SKILL.md", "references/writing-craft.md"]},
    },
    {
        "id": "pw_adjacent_non_trigger",
        "skill": "paper-write",
        "kind": "adjacent_non_trigger",
        "prompt": "帮我搜一下最近关于状态空间模型的论文并同步记录",
        "expect_skills": [],
        "forbid_skills": ["paper-write"],
        "expect_subroutes": [],
    },
    {
        "id": "pw_multi_skill_combo",
        "skill": "paper-write",
        "kind": "multi_skill_combo",
        "prompt": "帮我画一张方法架构主图，并顺便起草论文的摘要说明",
        "expect_skills": ["paper-write", "paper-figure-craft"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": [],
    },
    {
        "id": "pw_boundary_objection",
        "skill": "paper-write",
        "kind": "boundary_constraint",
        "prompt": "审稿人说我们没有对比最强基线，帮我准备 rebuttal 回应这个质疑",
        "expect_skills": ["paper-write"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": ["objection"],
        "expect_bundle_tokens": ("paper-write", ("writing-craft.md", "rebuttal.md")),
    },
    # --- 4. paper-figure-craft ---
    {
        "id": "pfc_should_trigger",
        "skill": "paper-figure-craft",
        "kind": "should_trigger",
        "prompt": "帮我用 matplotlib 画一张论文实验对比折线图，调好配色",
        "expect_skills": ["paper-figure-craft"],
        "forbid_skills": ["paper-write", "latex-typeset"],
        "expect_subroutes": [],
        "expect_must_read": {"paper-figure-craft": ["SKILL.md"]},
    },
    {
        "id": "pfc_adjacent_non_trigger",
        "skill": "paper-figure-craft",
        "kind": "adjacent_non_trigger",
        "prompt": "帮我把这段论文 figure 的 caption 润色顺一下",
        "expect_skills": ["paper-write"],
        "forbid_skills": ["paper-figure-craft"],
        "expect_subroutes": [],
    },
    {
        "id": "pfc_multi_skill_combo",
        "skill": "paper-figure-craft",
        "kind": "multi_skill_combo",
        "prompt": "帮我重画论文架构示意图，同时检查一下双栏排版有没有 overfull hbox",
        "expect_skills": ["paper-figure-craft", "latex-typeset"],
        "forbid_skills": ["paper-write"],
        "expect_subroutes": [],
    },
    {
        "id": "pfc_boundary_audit",
        "skill": "paper-figure-craft",
        "kind": "boundary_constraint",
        "prompt": "用 tikz 画一张论文 teaser 架构图，按步骤检查物理与视觉缺陷",
        "expect_skills": ["paper-figure-craft"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": [],
        "expect_bundle_tokens": ("paper-figure-craft", ("audit", "palettes-and-typography.md")),
    },
    # --- 5. latex-typeset ---
    {
        "id": "lt_should_trigger",
        "skill": "latex-typeset",
        "kind": "should_trigger",
        "prompt": "帮我修一下论文的双栏公式溢出和三线表排版，检查 overfull hbox",
        "expect_skills": ["latex-typeset"],
        "forbid_skills": ["paper-write", "paper-figure-craft"],
        "expect_subroutes": [],
        "expect_must_read": {"latex-typeset": ["SKILL.md"]},
    },
    {
        "id": "lt_adjacent_non_trigger",
        "skill": "latex-typeset",
        "kind": "adjacent_non_trigger",
        "prompt": "训练时梯度和显存溢出，帮我排查一下 fp16 nan 溢出原因",
        "expect_skills": ["research-gate"],
        "forbid_skills": ["latex-typeset"],
        "expect_subroutes": [],
    },
    {
        "id": "lt_multi_skill_combo",
        "skill": "latex-typeset",
        "kind": "multi_skill_combo",
        "prompt": "这篇论文定稿前既要润色正文，又要压页并修复双栏表格溢出",
        "expect_skills": ["paper-write", "latex-typeset"],
        "forbid_skills": ["paper-figure-craft"],
        "expect_subroutes": [],
    },
    {
        "id": "lt_boundary_venue_conditional",
        "skill": "latex-typeset",
        "kind": "boundary_constraint",
        "prompt": "帮我把论文换成 NeurIPS 模板并检查页数限制与匿名性，只修排版",
        "expect_skills": ["latex-typeset"],
        "forbid_skills": ["paper-write"],
        "expect_subroutes": ["venue-recipes"],
        "conditional_refs": {"latex-typeset": {"references/venue-recipes.md"}},
        "expect_bundle_tokens": ("latex-typeset", ("venue-recipes.md", "layout_audit.py")),
    },
]


def test_20_case_behavioral_replay_and_paired_40pct_reduction(tmp_path: Path) -> None:
    assert len(REPLAY_CASES) == 20
    # Verify exact 5 skills x 4 scenarios coverage
    by_skill: dict[str, set[str]] = {}
    for c in REPLAY_CASES:
        by_skill.setdefault(str(c["skill"]), set()).add(str(c["kind"]))
    assert set(by_skill) == set(MAIN_BASELINES)
    for skill, kinds in by_skill.items():
        assert kinds == {"should_trigger", "adjacent_non_trigger", "multi_skill_combo", "boundary_constraint"}, skill

    # Populate a synthetic manuscript workspace so state_trigger predicates evaluate cleanly
    manuscript_dir = tmp_path / "paper_ws"
    manuscript_dir.mkdir()
    (manuscript_dir / "main.tex").write_text("\\documentclass{article}\n" + ("body " * 60) + "\n", encoding="utf-8")

    paired_reductions: list[tuple[str, int, int, float]] = []
    for case in REPLAY_CASES:
        hits = skill_router.match_skills(str(case["prompt"]), cwd=manuscript_dir)
        hit_skills = [h["skill"] for h in hits]
        hit_subroutes = [str(sr.get("id") or "") for h in hits for sr in (h.get("subroutes") or [])]

        for exp in case["expect_skills"]:
            assert exp in hit_skills, f"{case['id']}: expected {exp} in {hit_skills}"
        for forb in case["forbid_skills"]:
            assert forb not in hit_skills, f"{case['id']}: forbidden {forb} appeared in {hit_skills}"
        for exp_sr in case["expect_subroutes"]:
            assert exp_sr in hit_subroutes, f"{case['id']}: expected subroute {exp_sr} in {hit_subroutes}"

        for sk, exp_mr in dict(case.get("expect_must_read") or {}).items():
            matched = next(h for h in hits if h["skill"] == sk)
            assert list(matched["must_read"]) == exp_mr, f"{case['id']}: unexpected must_read for {sk}: {matched['must_read']}"

        if "expect_bundle_tokens" in case:
            sk_name, tokens = case["expect_bundle_tokens"]
            bundle_txt = _load_skill_bundle_text(str(sk_name))
            for tok in tokens:
                assert tok in bundle_txt, f"{case['id']}: critical constraint {tok!r} missing from {sk_name} bundle"

        # Paired byte accounting across all triggering turns (including conditional loads on venue tasks)
        if hits:
            cond_map: dict[str, set[str]] = dict(case.get("conditional_refs") or {})
            b_old = 0
            b_new = 0
            for h in hits:
                sk = h["skill"]
                sids = [str(sr.get("id") or "") for sr in (h.get("subroutes") or [])]
                b_old += _skill_load_bytes_main(sk, sids)
                b_new += _skill_load_bytes_live(sk, sids, include_conditional_refs=cond_map.get(sk))
            red = 1.0 - (b_new / b_old)
            paired_reductions.append((str(case["id"]), b_old, b_new, red))

    # Also verify paper-write revise & method-story subroutes remain intact on populated manuscript
    rev_hits = skill_router.match_skills("请帮我改稿润色论文正文，去补丁感", cwd=manuscript_dir)
    assert any(sr.get("id") == "revise" for h in rev_hits for sr in h.get("subroutes") or [])
    ms_hits = skill_router.match_skills("先有方法，想写论文，怎么写故事线和引言？", cwd=manuscript_dir)
    assert any(sr.get("id") == "method-story" for h in ms_hits for sr in h.get("subroutes") or [])

    # Paired replay median reduction >= 40%
    assert len(paired_reductions) >= 15
    med_red = statistics.median(r for _, _, _, r in paired_reductions)
    assert med_red >= 0.40, f"Paired median reduction {med_red:.3f} < 0.40: {paired_reductions}"

    # Static default-load (must_read + top_then) median reduction across all 5 skills >= 40%
    static_reds = []
    for sk in MAIN_BASELINES:
        b_old = _skill_load_bytes_main(sk, [])
        b_new = _skill_load_bytes_live(sk, [])
        assert b_new < b_old, f"{sk} did not shrink: {b_new} >= {b_old}"
        static_reds.append(1.0 - (b_new / b_old))
    assert statistics.median(static_reds) >= 0.40, f"Static median reduction < 0.40: {static_reds}"


# ---------------------------------------------------------------------------
# `rds status --ai --brief` Contract & Adversarial Stress Suite
# ---------------------------------------------------------------------------


def test_status_brief_schema_exact_bounds_and_adversarial_inputs() -> None:
    # 1. Exact maximum content budget (32 + 16 + 16 + 88 + 64 = 216B + 78B JSON/LF = 294B <= 300B, truncated=False)
    exact_fit = {
        "project": "p" * 32,
        "stage": "s" * 16,
        "state": "t" * 16,
        "next": "n" * 88,
        "blocker": "b" * 64,
    }
    wire_exact = rds_status.build_status_brief(exact_fit)
    assert wire_exact.endswith("\n") and not wire_exact.endswith("\n\n")
    assert rds_status.byte_bpe_upper_bound(wire_exact) == 294 <= 300
    parsed_exact = json.loads(wire_exact)
    assert set(parsed_exact) == {"project", "stage", "state", "next", "blocker", "truncated"}
    assert parsed_exact["truncated"] is False
    for k, v in exact_fit.items():
        assert parsed_exact[k] == v

    # 2. Exceeding any single field by 1 byte flips truncated=True and keeps wire <= 294B
    over_one = dict(exact_fit, blocker="b" * 65)
    wire_over = rds_status.build_status_brief(over_one)
    assert rds_status.byte_bpe_upper_bound(wire_over) <= 294 <= 300
    parsed_over = json.loads(wire_over)
    assert parsed_over["truncated"] is True and len(parsed_over["blocker"]) == 64

    # 3. Adversarial strings: all-CJK, 4-byte emoji, quotes, backslashes, control chars, Windows UNC, POSIX, lone surrogate
    adversarial_cases = [
        {
            "project": "零残差循环世界模型验证项目名称超长测试",
            "stage": "论文精修阶段超长测试",
            "state": "需要人工拍板状态超长",
            "next": "执行全量三随机种子验证并检查双栏排版溢出与图表物理缺陷门禁超长操作摘要测试内容",
            "blocker": "门禁阻断：主表基线缺少配对置信区间并且存在退化回退路径需要立刻修复超长阻断信息",
        },
        {
            "project": "🚀🔥🧪📊" * 12,
            "stage": "🎯⚡" * 10,
            "state": "🛑✅" * 10,
            "next": 'run "quote" \\path\\to\\file\n\t\r\x00\x01\x1f 🚀' * 6,
            "blocker": 'err:\x00\x07\x08\x0c\x1b "escaped" \\\\server\\share\\dir\\sub\\file.py' * 3,
        },
        {
            "project": r"\\fileserver01\research\projects\loop_model_v3\sub",
            "stage": "/mnt/c/stage/review",
            "state": "blocked\x1fstate",
            "next": r"\\unc-host\share\dir\run_eval.py --out /mnt/data/very/long/posix/path/results.json",
            "blocker": "bad surrogate: \ud800 and quotes \"\" and slashes \\\\\\\\",
        },
    ]
    for payload in adversarial_cases:
        wire = rds_status.build_status_brief(payload)
        assert wire.endswith("\n") and not wire.endswith("\n\n")
        assert "\n" not in wire[:-1]
        n_bytes = rds_status.byte_bpe_upper_bound(wire)
        assert n_bytes == len(wire.encode("utf-8")) <= 300
        obj = json.loads(wire)
        assert set(obj) == {"project", "stage", "state", "next", "blocker", "truncated"}
        assert isinstance(obj["truncated"], bool) and obj["truncated"] is True
        for key, lim in rds_status.BRIEF_LIMITS.items():
            ser_len = len(json.dumps(obj[key], ensure_ascii=False).encode("utf-8")) - 2
            assert ser_len <= lim, f"{key} serialized content {ser_len}B > {lim}B"


def test_status_cli_matrix_via_rds_cli_and_zero_rds_cli_diff(tmp_path: Path) -> None:
    proj = tmp_path / "demo_brief_proj"
    proj.mkdir()
    (proj / "GOAL.md").write_text("# Goal\nVerify minimal zero-residual fixed point.\n", encoding="utf-8")

    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    cli_py = str(SCRIPTS / "rds_cli.py")

    def _run(*args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            [sys.executable, "-E", "-s", "-X", "utf8", "-B", cli_py, "status", str(proj), *args],
            capture_output=True,
            env=env,
            check=False,
            timeout=30,
        )

    # 1. Human mode preserved
    r_human = _run()
    assert r_human.returncode == 0
    assert b"Project : demo_brief_proj" in r_human.stdout

    # 2. Full JSON preserved byte-for-byte across --ai, --json, --ai --verbose, --json --verbose
    r_ai = _run("--ai")
    r_json = _run("--json")
    r_ai_v = _run("--ai", "--verbose")
    r_json_v = _run("--json", "--verbose")
    for r in (r_ai, r_json, r_ai_v, r_json_v):
        assert r.returncode == 0
    full_obj = json.loads(r_ai.stdout.decode("utf-8"))
    assert "project_root" in full_obj and "next_cmd" in full_obj
    assert json.loads(r_json.stdout.decode("utf-8")) == full_obj
    assert json.loads(r_ai_v.stdout.decode("utf-8")) == full_obj
    assert json.loads(r_json_v.stdout.decode("utf-8")) == full_obj

    # 3. --ai --brief and --json --brief emit compact <=300B JSON with single trailing LF (no extra newline)
    expected_next_trunc = (len(json.dumps(full_obj["next_cmd"], ensure_ascii=False).encode("utf-8")) - 2) > 88
    for flags in (("--ai", "--brief"), ("--json", "--brief")):
        r_b = _run(*flags)
        assert r_b.returncode == 0, r_b.stderr.decode("utf-8", errors="replace")
        raw = r_b.stdout
        assert raw.endswith(b"\n") and not raw.endswith(b"\n\n") and b"\r\n" not in raw
        assert len(raw) <= 300
        brief_obj = json.loads(raw.decode("utf-8"))
        assert set(brief_obj) == {"project", "stage", "state", "next", "blocker", "truncated"}
        assert brief_obj["project"] == "demo_brief_proj"
        assert brief_obj["stage"] == "explore"
        assert brief_obj["blocker"] == ""
        assert brief_obj["truncated"] is expected_next_trunc

    # Short next_cmd workspace (no GOAL.md -> next="rds formal --mode solve") confirms truncated=False end-to-end
    short_proj = tmp_path / "short_p"
    short_proj.mkdir()
    r_short = subprocess.run(
        [sys.executable, "-E", "-s", "-X", "utf8", "-B", cli_py, "status", str(short_proj), "--ai", "--brief"],
        capture_output=True,
        env=env,
        check=False,
        timeout=30,
    )
    assert r_short.returncode == 0 and len(r_short.stdout) <= 300
    short_obj = json.loads(r_short.stdout.decode("utf-8"))
    assert short_obj["project"] == "short_p" and short_obj["stage"] == "init" and short_obj["truncated"] is False

    # 4. --brief without --ai/--json -> exit 2 telling caller to pass --ai
    r_err = _run("--brief")
    assert r_err.returncode == 2
    assert "--ai" in r_err.stderr.decode("utf-8", errors="replace")

    # 5. --brief --verbose mutually exclusive -> exit 2
    for flags in (("--ai", "--brief", "--verbose"), ("--brief", "--verbose")):
        r_mux = _run(*flags)
        assert r_mux.returncode == 2

    # 6. Blocked project surfaces top defect in `blocker` and `state="blocked"`
    (proj / "program.json").write_text('{"north_star": "", "propositions": []}', encoding="utf-8")
    r_blk = _run("--ai", "--brief")
    assert r_blk.returncode == 0 and len(r_blk.stdout) <= 300
    blk_obj = json.loads(r_blk.stdout.decode("utf-8"))
    assert blk_obj["state"] == "blocked" and blk_obj["blocker"] != ""

    # 7. Contract: scripts/rds_cli.py has 0 diff vs main (status forwards flags cleanly without editing rds_cli.py)
    if (ROOT / ".git").exists():
        diff_proc = subprocess.run(
            ["git", "-C", str(ROOT), "diff", "main", "--", "scripts/rds_cli.py"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if diff_proc.returncode == 0:
            assert diff_proc.stdout.strip() == "", f"scripts/rds_cli.py must stay 0-diff vs main:\n{diff_proc.stdout}"
