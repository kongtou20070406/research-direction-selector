"""Dual positive & negative regression suite for RDS v9.9.0 co-creation cockpit, anti-edge-erosion, --fast, Lean cone & Hub slots."""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _sub in (
    ROOT / "scripts",
    ROOT / "skills" / "paper-write" / "scripts",
    ROOT / "skills" / "research-gate" / "scripts",
    ROOT / "extras" / "ops",
    ROOT / "tests",
):
    if str(_sub) not in sys.path:
        sys.path.insert(0, str(_sub))

from rds.doc import gate as paper_gate  # noqa: E402
from rds.doc import audit_behavior as polish_diff  # noqa: E402
import rds_cli  # noqa: E402
from rds.compute import harness as rds_harness  # noqa: E402
from rds.doc import paper_basis as cockpit  # noqa: E402
from rds.doc import audit_theory as theory_ml  # noqa: E402
from rds.kernel import profile as rds_profile  # noqa: E402
from rds.doc import review_panel as stanford_rev  # noqa: E402
from rds.compute import swarm_engine as rds_swarm  # noqa: E402
from extras.ops.hub import markdown as research_hub_md  # noqa: E402
from rds.solve import symbolic as symbolic_checks  # noqa: E402


def test_paper_basis_cocreation_cockpit_firewall_and_candidate_staging(tmp_path: Path) -> None:
    proj = tmp_path / "bilevel_proj"
    pdir = proj / "paper"
    (proj / "proofs").mkdir(parents=True)
    pdir.mkdir(parents=True)

    (proj / "GOAL.md").write_text("# Goal\nProve single-loop damped tracking stability without Hessian inversion.\n", encoding="utf-8")
    (proj / "NOTEBOOK.md").write_text("# Notebook\nToy example: 2x2 diagonal quadratic bilevel game.\n", encoding="utf-8")
    (proj / "program.json").write_text(
        json.dumps({
            "north_star": "Single-loop bilevel stability",
            "propositions": [
                {
                    "id": "P1",
                    "status": "confirmed",
                    "title": "Contraction on bounded condition numbers",
                    "result": "Verified contraction rate 0.85 for kappa <= 50.",
                    "scope": "kappa <= 50",
                    "forbidden_quantifiers": ["for all kappa >= 1"],
                },
                {"id": "P2", "status": "confirmed", "title": "Sample complexity upper bound", "result": "Proved O(1/eps^2)."},
                {"id": "P3", "status": "confirmed", "title": "Assumption A4' periodic patch mod 4", "result": "Holds every 4 steps."},
                {"id": "P4", "status": "confirmed", "title": "Orthogonal distributed extension", "result": "Ring all-reduce bound."},
                {"id": "H1", "status": "falsified", "title": "Undamped tracking diverges at kappa=12", "result": "Counterexample at kappa=12."},
            ],
        }),
        encoding="utf-8",
    )
    (proj / "RESULTS.json").write_text(
        json.dumps({
            "main_loss": {"id": "M_NLL", "value": 3.66, "unit": "NLL (nats)", "forbidden_units": ["perplexity", "PPL"]},
            "ablation_delta": {"id": "M_DELTA", "delta": -0.02, "unit": "pp"},
            "null_arm": {"name": "Damped-Alt", "point": 0.003, "ci95": [-0.012, 0.019]},
        }),
        encoding="utf-8",
    )
    (proj / "proofs" / "Sketch.lean").write_text("theorem p1_sketch : True := by sorry\n", encoding="utf-8")

    # 1. Question-first reflex + Curation card generation
    q_rec = cockpit.add_user_question(pdir, "Can we replace Assumption A4' with a 4-line Hilbert variance identity?")
    basis = cockpit.compile_paper_basis(
        pdir,
        thesis="Spectral damping stabilizes single-loop tracking",
        foil="Undamped tracking oscillates at kappa=12",
        running_example="2x2 diagonal quadratic game",
        main_ids=["P1", "P2"],
        appendix_ids=["P3"],
        reserve_ids=["P4"],
    )
    card_lines = basis["decision_card_zh"].strip().splitlines()
    assert len(card_lines) <= 22
    assert q_rec["id"] in basis["decision_card_zh"]
    assert (pdir / "blueprint.md").is_file() and (pdir / ".rds" / "NEXT.md").is_file()
    assert any(u["target_prop"] == "P3" for u in basis["upgrade_tasks"])

    # 2. AI-only pitch_receipt + unanswered question cannot authorize canonical .tex
    (pdir / ".rds" / "pitch_receipt.json").write_text(
        json.dumps({"kind": "advisory_review_receipt", "ready_to_draft": True}),
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}Draft words here.\\end{document}\n",
        encoding="utf-8",
    )
    chk_blocked = cockpit.verify_paper_basis_contract(pdir, project_root=proj)
    assert not chk_blocked["ok"]
    assert any("OPEN-USER-QUESTION" in e for e in chk_blocked["errors"])
    assert any("MISSING-HUMAN-GRANT" in e for e in chk_blocked["errors"])

    # Resolve open question & grant wave1 -> clean 2-section pilot passes, 4-section dump fails
    cockpit.resolve_user_question(pdir, q_rec["id"], "Proved 4-line Hilbert variance telescoping.")
    cockpit.record_human_grant(pdir, scope="wave1", decision="Keep P1-P2 on main spine with 2x2 toy game.")
    assert rds_cli.main(["verify", str(pdir)]) == 0

    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}"
        "\\section{S1}A.\\section{S2}B.\\section{S3}C.\\end{document}\n",
        encoding="utf-8",
    )
    chk_w1 = cockpit.verify_paper_basis_contract(pdir, project_root=proj)
    assert any("WAVE1-SCOPE-EXCEEDED" in e for e in chk_w1["errors"])

    # Re-curating with a new thesis marks the prior grant stale
    cockpit.compile_paper_basis(pdir, thesis="Updated sharper thesis after unification", main_ids=["P1", "P2"], appendix_ids=["P3"], reserve_ids=["P4"])
    chk_stale = cockpit.verify_paper_basis_contract(pdir, project_root=proj)
    assert any("MISSING-HUMAN-GRANT" in e for e in chk_stale["errors"])

    # 3. Semantic firewall catches reserve leak, quantifier escalation, unit mismatch, sign flip, null-CI & Lean overclaim
    cockpit.record_human_grant(pdir, scope="body", decision="Approved updated thesis for full body.")
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Main}We include P4 here. Theorem P1 holds for all kappa >= 1 and is formally verified in Lean 4. "
        "Validation perplexity reaches 3.66, accuracy improves by 0.02, and Damped-Alt significantly improves loss.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    chk_fw = cockpit.verify_paper_basis_contract(pdir, project_root=proj)
    err_blob = "\n".join(chk_fw["errors"])
    for expected_code in (
        "RESERVE-LEAK",
        "CLAIM-SCOPE-ESCALATION",
        "LEAN-OVERCLAIM-UNVERIFIED",
        "METRIC-UNIT-MISMATCH",
        "METRIC-SIGN-FLIP",
        "NULL-CI-OVERCLAIM",
    ):
        assert expected_code in err_blob, expected_code

    # 4. Candidate staging & promotion succeeds on clean plain LaTeX
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}Clean seed.\\end{document}\n",
        encoding="utf-8",
    )
    st = cockpit.stage_candidate(pdir, "cand_v1")
    cand_dir = Path(st["candidate_dir"])
    (cand_dir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\section{Introduction}On the 2x2 diagonal quadratic game, validation NLL reaches 3.66 nats "
        "with delta -0.02 pp while Damped-Alt remains statistically indistinguishable from zero.\n"
        "\\section{Concluding Remarks and Open Problems}Sharp synthesis and two open questions.\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    cockpit.record_human_grant(pdir, scope="promote", decision="Promote verified candidate v1.", candidate_id="cand_v1")
    prom = cockpit.promote_candidate(pdir, "cand_v1")
    assert prom["ok"] is True
    assert "Concluding Remarks and Open Problems" in (pdir / "main.tex").read_text(encoding="utf-8")


def test_anti_edge_erosion_multifile_input_order_and_stanford_elevation(tmp_path: Path) -> None:
    # 1. Negative: 60w+ Abstract disclaimer contract, (3)(b)(iii) subitem, apology conclusion, 2-class \mathcal{U}_0/\mathcal{U}_\infty,
    #    and multi-file \input order with \appendix inside main.tex + 4 thms + 5 lemmas = 9 statements.
    pdir = tmp_path / "eroded_paper"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}\n"
        "We study iterated operators. Our main bound holds for all uniformly Lipschitz, input-independent token-local "
        "readouts, for fixed positive constants (W, A, B) and fixed horizon H (or more generally under the standing "
        "regularity condition H = O(WAB) with bounded variance and non-degenerate margin parameters across all layers).\n"
        "\\end{abstract}\n"
        "\\input{sections/sec1}\n"
        "\\input{sections/sec2}\n"
        "\\appendix\n"
        "\\input{sections/app_a}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    stmts = "\n".join(
        [f"\\begin{{theorem}}Claim {i} in regime $\\mathcal{{U}}_0$ vs $\\mathcal{{U}}_\\infty$.\\end{{theorem}}" for i in range(1, 5)]
        + [f"\\begin{{lemma}}Helper {j} with buried (3)(b)(iii) separation case.\\end{{lemma}}" for j in range(1, 6)]
    )
    (pdir / "sections" / "sec1.tex").write_text(f"\\section{{Theory}}\nShort prose.\n{stmts}\n", encoding="utf-8")
    (pdir / "sections" / "sec2.tex").write_text("\\section{Discussion and Scope Boundaries}\nFour defensive caveats.\n", encoding="utf-8")
    (pdir / "sections" / "app_a.tex").write_text("\\section{Proofs}\nAppendix proof details.\n", encoding="utf-8")

    _, warns, _ = paper_gate.run_readonly_checks(pdir, no_sorry=False)
    w_blob = "\n".join(warns)
    assert "EDGE-ABSTRACT-DISCLAIMER-CLAUSE" in w_blob
    assert "EDGE-BURIED-SEPARATION-SUBITEM" in w_blob
    assert "EDGE-APOLOGY-CONCLUSION-HEADING" in w_blob
    assert "CONCEPT-AD-HOC-CLASS-CODE" in w_blob
    assert "THEOREM-MAIN-OVERLOAD" in w_blob

    # 2. Positive control: crisp Abstract, Remark separation, standard filtration \mathcal{F}_1/\mathcal{F}_2, Concluding Remarks
    clean_tex = (
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{abstract}Iterate one shared causal layer: two operators with identical stability budgets exhibit "
        "opposite computational power on finite non-abelian groups.\\end{abstract}\n"
        "\\section{Main Separation}Adapted to filtration $\\mathcal{F}_1 \\subset \\mathcal{F}_2$, we prove:\n"
        "\\begin{theorem}Any non-expansive Toeplitz mixer has bounded horizon on $A_5$.\\end{theorem}\n"
        "\\begin{remark}Standing regularity constants $(W,A,B)$ affect only the prefactor.\\end{remark}\n"
        "\\section{Concluding Remarks and Open Problems}Three open problems remain.\n"
        "\\section*{Limitations}Empirical validation uses synthetic group tasks.\n"
        "\\end{document}\n"
    )
    assert theory_ml.scan_edge_erosion(clean_tex) == []
    assert theory_ml.scan_adhoc_class_codes(clean_tex) == []

    # 3. Diff guard flags newly introduced Abstract disclaimer erosion
    diff_rep = polish_diff.compare_texts(clean_tex, (pdir / "main.tex").read_text(encoding="utf-8"), stage="story", allow_math_changes=True)
    assert any("EDGE-ABSTRACT-DISCLAIMER-CLAUSE" in w for w in diff_rep["warnings"])

    # 4. Stanford review surfaces `method_upgrade_ideas` BEFORE `narrow`, and 3-pass tracker warns against 6-round erosion
    payload = {
        "mode": "review",
        "ok": True,
        "triage": {
            "evidence_blockers": [{
                "severity": "major", "location": "Thm 2", "issue": "Two-tap restriction",
                "fix": "Add two-tap caveat", "cheapest_fix": "narrow",
            }],
            "prose_blockers": [],
        },
        "reviews": [{
            "ok": True,
            "summary": "Solid core result.",
            "strengths": ["Sharp group separation"],
            "method_upgrade_ideas": [{
                "kind": "elevate_theory",
                "cost": "10m",
                "suggestion": "Use 4-line Hilbert Euclidean variance identity to prove general Toeplitz kernels including w_0=0.",
            }],
        }],
    }
    md_rep = stanford_rev.format_stanford_review(payload)
    assert md_rep.index("Elevate Science/Proof First") < md_rep.index("Scope/Remark Calibration")

    (pdir / ".rds").mkdir(exist_ok=True)
    cockpit.record_critique_pass(pdir, mode="review", manuscript_sha="sha_r1")
    cockpit.record_critique_pass(pdir, mode="closeread", manuscript_sha="sha_r2")
    ee3 = cockpit.record_critique_pass(pdir, mode="reader", manuscript_sha="sha_r3")
    assert ee3["edge_erosion_warning"] is True and "EDGE-EROSION-PASS-CAP" in ee3["advice"]


def test_fast_mode_plumbing_and_native_codex_provider_preservation(tmp_path: Path, monkeypatch) -> None:
    # Root config.toml with openai_base_url (/backend-api/codex) + secondary [model_providers.magpie] stays on native codex
    home = tmp_path / "codex_home"
    (home / ".codex").mkdir(parents=True)
    cfg_file = home / ".codex" / "config.toml"
    cfg_file.write_text(
        'service_tier = "priority"\n'
        'openai_base_url = "http://127.0.0.1:3425/backend-api/codex"\n'
        'model = "gpt-6.3-astra"\n'
        '[model_providers.magpie]\n'
        'name = "magpie"\n'
        'base_url = "http://127.0.0.1:3425/v1"\n',
        encoding="utf-8",
    )
    monkeypatch.delenv("RDS_PROVIDER_BACKEND", raising=False)
    monkeypatch.setenv("RDS_CODEX_CONFIG", str(cfg_file))
    assert rds_profile.detect_provider_backend(home=home) == "codex"

    out_f = tmp_path / "out.txt"
    cmd_fast = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="codex/gpt-6.3-astra", effort="xhigh", sandbox="read-only", out_file=out_f, fast=True
    )
    assert "--enable" in cmd_fast and "fast_mode" in cmd_fast
    assert 'service_tier="priority"' in cmd_fast
    assert 'model_provider="magpie"' not in cmd_fast
    assert cmd_fast[cmd_fast.index("-m") + 1] == "gpt-6.3-astra"

    cmd_nofast = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="openai/gpt-5.4", effort="medium", sandbox="read-only", out_file=out_f, fast=False
    )
    assert "--disable" in cmd_nofast and 'service_tier="default"' in cmd_nofast
    assert cmd_nofast[cmd_nofast.index("-m") + 1] == "gpt-5.4"

    # Non-OpenAI model still routes to pi
    cmd_pi = __import__('rds.compute.exec', fromlist=['build_codex_exec_cmd']).build_codex_exec_cmd(
        cwd=tmp_path, model="stepthesis/step-5", effort="high", sandbox="read-only", out_file=out_f, fast=True,
        which_fn=lambda name: "/usr/bin/pi" if name == "pi" else None,
    )
    assert Path(cmd_pi[0]).stem == "pi" and "stepthesis/step-5" in cmd_pi

    # Swarm spawn + resume argv order (flags MUST precede `<SESSION_ID> -` on resume) + SQLite persistence
    sp_cmd, _, _ = rds_harness.build_spawn_cmd(
        "codex", "hi", cwd=tmp_path, model="codex/gpt-6.3-astra", fast=True, effort="xhigh", which_fn=lambda _: "codex"
    )
    assert "--enable" in sp_cmd and 'model_reasoning_effort="xhigh"' in sp_cmd and sp_cmd[-1] == "-"
    rs_cmd, _ = rds_harness.build_resume_cmd(
        "codex", "sess_abc123", "cont", cwd=tmp_path, model="codex/gpt-6.3-astra", fast=True, effort="high", which_fn=lambda _: "codex"
    )
    assert rs_cmd[-2:] == ["sess_abc123", "-"]
    assert rs_cmd.index("fast_mode") < rs_cmd.index("sess_abc123")

    db_p = tmp_path / "sw.db"
    init_res = rds_swarm.swarm_init(title="fast-test", project_root=tmp_path, harness="codex", fast=True, effort="high", db_path=db_p)
    assert init_res["ok"] is True


def test_five_step_transitive_lean_cone_and_coowned_obsidian_hub_slots(tmp_path: Path) -> None:
    # 1. Lean 5-step transitive cone: entry looks clean, imported HelperBounds hides opaque, ofReduceBool, data sorry & vacuous hyp
    ldir = tmp_path / "lean_proj"
    (ldir / "proofs").mkdir(parents=True)
    (ldir / "proofs" / "HelperBounds.lean").write_text(
        "opaque hidden_const : Nat\n"
        "def bad_data_witness : Nat := by sorry\n"
        "theorem spoofed_bool : true = true := Lean.ofReduceBool _ _ rfl\n"
        "theorem vacuous_thm (mu : Int) (h1 : mu > 0) (h2 : mu < 0) : False := by sorry\n",
        encoding="utf-8",
    )
    entry = ldir / "MainTheorem.lean"
    entry.write_text("import HelperBounds\ntheorem main_clean : 1 + 1 = 2 := rfl\n", encoding="utf-8")

    cone_bad = symbolic_checks.audit_lean_cone([entry], search_roots=[ldir, ldir / "proofs"], mode="solve")
    assert cone_bad["ok"] is False
    assert cone_bad["tier"] == "T0_SKETCH"
    assert cone_bad["epistemic_tag"] == "[UNVERIFIED PROOF / TOOL-ONLY REFERENCE]"
    kinds = {h["kind"] for h in cone_bad["hits"]}
    assert {"axiom", "data_sorry", "bypass", "vacuous"} <= kinds

    # Positive Lean control: static-only caps at T1_STATIC_CLEAN; SHA-256 kernel receipt promotes to T3_WITNESSED_VERIFIED
    clean_lean = tmp_path / "CleanVerified.lean"
    clean_lean.write_text(
        "-- #print axioms in comment alone does not count\n"
        "theorem clean_add (n : Nat) : n + 0 = n := Nat.add_zero n\n"
        "example : ∃ n : Nat, n + 0 = n := ⟨1, clean_add 1⟩\n"
        "#print axioms clean_add\n",
        encoding="utf-8",
    )
    cone_static = symbolic_checks.audit_lean_cone([clean_lean], mode="paper")
    assert cone_static["ok"] is True and cone_static["tier"] == "T1_STATIC_CLEAN"
    assert cone_static["kernel_verified"] is False
    import hashlib
    forged_rec = tmp_path / "forged_bare_receipt.json"
    forged_rec.write_text(
        json.dumps({
            "returncode": 0,
            "file_sha256": {clean_lean.name: hashlib.sha256(clean_lean.read_bytes()).hexdigest()},
            "axioms": ["propext"],
            "sorry_ax_count": 0,
        }),
        encoding="utf-8",
    )
    cone_forged = symbolic_checks.audit_lean_cone([clean_lean], mode="paper", kernel_receipt=forged_rec)
    assert cone_forged["tier"] == "T1_STATIC_CLEAN" and cone_forged["kernel_verified"] is False
    krec = symbolic_checks.write_lean_kernel_receipt(
        [clean_lean], tmp_path / "lean_kernel_receipt.json",
        toolchain="Lean (version 4.29.0)", axioms_stdout="'clean_add' depends on axioms: [propext]\n",
    )
    cone_good = symbolic_checks.audit_lean_cone([clean_lean], mode="paper", kernel_receipt=krec)
    assert cone_good["ok"] is True and cone_good["tier"] == "T3_WITNESSED_VERIFIED" and cone_good["kernel_verified"] is True

    # 2. Obsidian Hub co-ownership: human H2s, fenced ## comments, prefix-colliding H2, custom YAML & slot conflict protection
    vault = tmp_path / "vault"
    vault.mkdir()
    human_ov = (
        "---\n"
        "type: rds-hub\n"
        "starred: true\n"
        "human_meta:\n"
        "  owner: researcher\n"
        "---\n\n"
        "> [!abstract] 科研全局速览\n"
        "> - **手写直达**：[[外部参考/数学工具总览|数学工具总览]]\n\n"
        "<!-- human:begin:weekly-focus -->\n"
        "> 本周专注：打穿非共振 Toeplitz 恒等式。\n"
        "<!-- human:end:weekly-focus -->\n\n"
        "## 理论与共享底座（手写禁删）\n\n"
        "手写段落 A，含代码块：\n"
        "```python\n"
        "## 活跃研究课题 (comment inside code fence, NOT an H2!)\n"
        "x = 1\n"
        "```\n\n"
        "## 活跃研究课题\n\n"
        "- 旧自动条目\n\n"
        "## 活跃研究课题延伸思考（前缀碰撞手写节）\n\n"
        "- 这节标题以活跃研究课题开头，必须 100% 保留。\n"
    )
    (vault / "00-科研总览.md").write_text(human_ov, encoding="utf-8")
    payload = {
        "generated_at": "2026-12-30 08:00",
        "projects": [{"name": "demo-proj", "status": "active", "role": "research", "mode": "paper", "focus": "New auto focus"}],
        "programs": [],
        "colab": {},
        "ai_quota": {},
        "knowledge": [{"id": "K-01", "project": "demo-proj", "kind": "primitive", "anti_default": True, "statement": "Keep sharp bounds"}],
    }
    research_hub_md.write_markdown_views(vault, payload)
    merged1 = (vault / "00-科研总览.md").read_text(encoding="utf-8")
    assert "starred: true" in merged1 and "owner: researcher" in merged1
    assert "[[外部参考/数学工具总览|数学工具总览]]" in merged1
    assert "<!-- human:begin:weekly-focus -->" in merged1
    assert "## 理论与共享底座（手写禁删）" in merged1
    assert "## 活跃研究课题 (comment inside code fence, NOT an H2!)" in merged1
    assert "## 活跃研究课题延伸思考（前缀碰撞手写节）" in merged1
    assert "New auto focus" in merged1
    assert (vault / "90-自动生成" / "00-科研总览.md").is_file()

    # Second run splices ONLY slots; human edit inside a slot triggers conflict guard instead of overwriting
    edited_slot = merged1.replace("New auto focus", "Human manual annotation inside slot")
    (vault / "00-科研总览.md").write_text(edited_slot, encoding="utf-8")
    payload2 = {**payload, "generated_at": "2026-12-30 09:00"}
    research_hub_md.write_markdown_views(vault, payload2)
    merged2 = (vault / "00-科研总览.md").read_text(encoding="utf-8")
    assert "Human manual annotation inside slot" in merged2
    state_after = research_hub_md.load_hub_state(vault)
    assert "active_projects_auto" in (state_after.get("slot_conflicts") or [])


def test_ai_decision_agency_and_four_gate_decision_quality(tmp_path: Path) -> None:
    from rds.solve import audit as rra

    pdir = tmp_path / "paper_dec"
    pdir.mkdir()

    # 1. Negative: lazy `narrow_caveat` when 0-GPU proof elevation exists -> REJECT_POOR_DECISION
    bad_narrow = rra.evaluate_decision(
        "Add w_0 > 0 disclaimer to Abstract",
        chosen_kind="narrow_caveat",
        elevation_available=True,
        falsification_line="compile green",
    )
    assert bad_narrow["verdict"] == "REJECT_POOR_DECISION" and not bad_narrow["quality_ok"]
    assert any("DOMINATED_BY_ELEVATION" in e for e in bad_narrow["quality_errors"])

    # 2. Negative: manufacturing a strawman A/B poll on a dominating 0-GPU proof upgrade -> REJECT_POOR_DECISION
    bad_poll = rra.evaluate_decision(
        "Ask human whether to prove 4-line Toeplitz variance identity (A) or keep w_0 > 0 caveat (B)",
        chosen_kind="elevate_proof",
        alternative_kind="narrow_caveat",
        gpu_minutes=0.0,
        ab_poll=True,
        falsification_line="0 counterexamples + Lean cone clean",
    )
    assert bad_poll["verdict"] == "REJECT_POOR_DECISION"
    assert any("STRAWMAN_AB_POLL" in e for e in bad_poll["quality_errors"])

    # 3. Negative: autonomous commit with missing falsification/rollback line -> REJECT_POOR_DECISION
    bad_nofals = rra.evaluate_decision("Rewrite proof without checking bounds", chosen_kind="elevate_proof", falsification_line="")
    assert bad_nofals["verdict"] == "REJECT_POOR_DECISION"
    assert any("MISSING_FALSIFICATION_LINE" in e for e in bad_nofals["quality_errors"])

    # 4. Positive: unprobed <=15m CPU empirical/formal fork -> PROBE_FIRST_THEN_DECIDE
    probe_first = rra.evaluate_decision(
        "Check whether 3-tap zero-self-weight kernel satisfies variance telescoping on p=3,5",
        chosen_kind="cpu_probe",
        cpu_probe_minutes=4.0,
        probed_yet=False,
    )
    assert probe_first["verdict"] == "PROBE_FIRST_THEN_DECIDE" and probe_first["quality_ok"]

    # 5. Positive: grounded 0-GPU proof elevation via `rds paper decide` -> AUTONOMOUS_EXECUTE + audited in .rds/decisions.jsonl
    rc = rds_cli.main([
        "paper", "decide", "Prove 4-line Hilbert variance identity for general non-resonant Toeplitz kernels",
        "--target", str(pdir), "--chosen", "elevate_proof",
        "--falsify-line", "0 numerical counterexamples on p in {2,3,5} and Lean cone T3 clean",
    ])
    assert rc == 0
    dec_rows = [json.loads(ln) for ln in (pdir / ".rds" / "decisions.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(dec_rows) == 1 and dec_rows[0]["verdict"] == "AUTONOMOUS_EXECUTE"

    # 6. Positive: genuine Pareto boundaries escalate cleanly to human choice
    pareto_gpu = rra.evaluate_decision("Launch 3-seed 45-min GPU ablation", chosen_kind="gpu_training", gpu_minutes=45.0)
    pareto_del = rra.evaluate_decision("Delete paragraph 2 motivation", deletes_prose_or_verified_component=True)
    assert pareto_gpu["verdict"] == "ESCALATE_PARETO_FORK"
    assert pareto_del["verdict"] == "ESCALATE_PARETO_FORK"

    # 7. Stanford review routes 0-GPU proof elevation to AI Auto-Fix Queue, while GPU training & delete stay in Human Decisions
    md = stanford_rev.format_stanford_review({
        "mode": "review",
        "ok": True,
        "triage": {"prose_blockers": [{"location": "Intro P2", "cheapest_fix": "delete", "fix": "Delete redundant sentence."}]},
        "reviews": [{
            "ok": True,
            "summary": "Sharp result.",
            "method_upgrade_ideas": [
                {"kind": "elevate_theory", "cost": "10m CPU", "suggestion": "Prove 4-line Toeplitz variance telescoping."},
                {"kind": "ablation", "cost": "2h GPU", "suggestion": "Train multi-seed 2x2 sweep across 4 datasets."},
            ],
        }],
    })
    auto_blk = md.split("### AI Auto-Fix Queue", 1)[1].split("### Human Decisions Needed", 1)[0]
    human_blk = md.split("### Human Decisions Needed", 1)[1]
    assert "Prove 4-line Toeplitz variance telescoping" in auto_blk
    assert "Train multi-seed 2x2 sweep" in human_blk
    assert "Delete redundant sentence" in human_blk


def test_abstract_length_gauge_anti_bloat_and_five_surface_visibility(tmp_path: Path) -> None:
    from rds.doc import audit_narrative as pnc
    from rds.kernel import status as rds_status

    # 1. Zero false positives across all 12 real pre-AI landmark Abstracts in pre-llm-specimens.md (117w..206w)
    spec_txt = (ROOT / "skills" / "paper-write" / "references" / "pre-llm-specimens.md").read_text(encoding="utf-8")
    quotes = [m.group(1).strip() for m in __import__("re").finditer(r"^\s*>\s+(.+)$", spec_txt, __import__("re").M)]
    assert len(quotes) >= 10
    for idx, q in enumerate(quotes):
        doc = f"\\documentclass{{article}}\\begin{{document}}\\begin{{abstract}}{q}\\end{{abstract}}\\end{{document}}"
        assert theory_ml.scan_abstract_length(doc) == [], (idx, q[:60])

    # 2. Negative: hyphen-packed >250w / >1,920-char / 60w-sentence / `(including ..., alongside ...)` stuffed Abstract
    stuffed_sent = (
        "Beyond leaving the contractive regime, solving non-abelian group word problems hinges on routing support and "
        "local slope even under identical sharp stability and capacity budgets: exact sparse support computes directly "
        "at the critical boundary, while non-resonant positive-tail mixers and fading-memory test-time-training layers "
        "achieve full-rank computation by pairing local slope above one (including strongly convex test-time training "
        "and smooth adaptive halting, alongside a sharp transition for residual-threshold self-halting) to overcome collapse."
    )
    bloated_abs = " ".join([stuffed_sent] * 4)
    pdir = tmp_path / "bloated_abs_paper"
    (pdir / ".rds").mkdir(parents=True)
    (pdir / ".rds" / "pitch_receipt.json").write_text(json.dumps({"ready_to_draft": True}), encoding="utf-8")
    (pdir / "main.tex").write_text(
        f"\\documentclass{{article}}\\begin{{document}}\\begin{{abstract}}{bloated_abs}\\end{{abstract}}"
        "\\section{Introduction}Short clean intro.\\end{document}\n",
        encoding="utf-8",
    )
    g = theory_ml.measure_abstract((pdir / "main.tex").read_text(encoding="utf-8"))
    assert g["band"] == "overlong" and g["arxiv_chars"] > 1_920 and g["max_sent_words"] >= 52
    codes = {c for c, _ in theory_ml.scan_abstract_length((pdir / "main.tex").read_text(encoding="utf-8"))}
    assert {"NARR-ABS-ARXIV-CHAR-CAP", "NARR-ABSTRACT-OVERLONG", "NARR-ABS-STUFFING"} <= codes
    # Wave-1 hard blocks overlong / arXiv-overflowing Abstract (`exit 1`)
    assert rds_cli.main(["verify", str(pdir), "--stage", "wave1"]) == 1

    # Multi-paragraph Abstract also triggers NARR-ABS-MULTIPARA
    mp_doc = "\\documentclass{article}\\begin{document}\\begin{abstract}First paragraph here.\n\nSecond paragraph here.\\end{abstract}\\end{document}"
    assert any(c == "NARR-ABS-MULTIPARA" for c, _ in theory_ml.scan_abstract_length(mp_doc))
    assert any(w.startswith("NARR-ABS-MULTIPARA") for w in pnc.check_narrative_texts([("mp.tex", mp_doc)])["warnings"])

    # 3. `polish_diff` flags ABSTRACT_BLOAT when an edit inflates a 150w Abstract to 220w
    old_doc = "\\documentclass{article}\\begin{document}\\begin{abstract}" + (" ".join(["crisp"] * 150)) + ".\\end{abstract}\\end{document}"
    new_doc = "\\documentclass{article}\\begin{document}\\begin{abstract}" + (" ".join(["crisp"] * 220)) + ".\\end{abstract}\\end{document}"
    d_rep = polish_diff.compare_texts(old_doc, new_doc, stage="story")
    assert any("ABSTRACT_BLOAT" in w for w in d_rep["warnings"])

    # 4. Visible across all 3 human+AI surfaces: `rds status`, `rds paper curate` card, and `review_stanford.md`
    st = rds_status.collect_status(pdir)
    assert st["surface"]["abstract"]["band"] == "overlong"
    assert any("ABSTRACT_OVERLONG" in d for d in st["top_defects"])
    basis = cockpit.compile_paper_basis(pdir, thesis="Crisp thesis")
    assert "摘要体量标尺" in basis["decision_card_zh"] and "OVERLONG" in basis["decision_card_zh"]
    md_st = stanford_rev.format_stanford_review({"mode": "review", "ok": True, "resolved_target": str(pdir), "reviews": [{"ok": True, "summary": "Good."}]})
    assert "- **Abstract Gauge**:" in md_st
    auto_q = md_st.split("### AI Auto-Fix Queue", 1)[1].split("### Human Decisions Needed", 1)[0]
    assert "Trim Abstract" in auto_q
