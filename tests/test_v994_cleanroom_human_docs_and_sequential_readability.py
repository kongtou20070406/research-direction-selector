"""Tests for Universal Route-B Clean-Room Human Document Pipeline & Cross-Format Sequential Readability."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
TESTS = ROOT / "tests"
for _p in (SCRIPTS, TESTS):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from rds.doc import audit_prefix as rcp  # noqa: E402
import rds_cli  # noqa: E402
from rds.doc import cleanroom as rhd  # noqa: E402
import test_doc_hygiene  # noqa: E402


def test_cross_format_markdown_causal_prefix_dag_and_slices() -> None:
    bad_md = (
        "# Spatial State Mixer Note\n\n"
        "In `exp2_ortho_v4` and `abl3_seed42_fp32`, we pool coarse summaries in $O(m \\log m)$ time (see Table 3).\n\n"
        "## 1. Preliminaries and Setup\n"
        "| Symbol | Meaning |\n|---|---|\n| $u$ | width |\n| $v$ | gain |\n| $w$ | decay |\n\n"
        "## 2. Core Analysis\n"
        "**Theorem 1.** For every bounded input, using the operator defined later in Section 4, convergence holds.\n\n"
        "## 3. Experiments\n"
        "Let $m = 16$ regions (`SECRET_LATER_SECTION`).\n"
    )
    dag = rcp.scan_causal_prefix_dag(bad_md)
    assert dag["doc_format"] == "markdown"
    codes = {f["code"] for f in dag["faults"]}
    assert {
        "PREFIX_UNGLOSSED_INSIDER_SLUG",
        "PREFIX_ORPHAN_SYMBOL",
        "PREFIX_FORWARD_EXHIBIT_JUMP",
        "PREFIX_SETUP_SPOILER_TABLE",
        "PREFIX_THEOREM_BEFORE_INTUITION",
        "PREFIX_FORWARD_SECTION_DEPENDENCY",
    } <= codes

    slices = rcp.build_causal_prefix_slices(bad_md, mode="all_sections")
    assert len(slices) == 4
    assert "SECRET_LATER_SECTION" not in slices[0]["visible_prefix"]
    assert "SECRET_LATER_SECTION" not in slices[1]["visible_prefix"]
    assert "SECRET_LATER_SECTION" not in slices[2]["visible_prefix"]

    # Counterfactual: Clean sequential Chinese + English Markdown with fenced LaTeX snippet passes with 0 faults
    clean_md = (
        "# 局部与全局分离的网格特征混合笔记\n\n"
        "把二维图像拉成一维序列会打断上下相邻像素的距离。我们将特征图划分为 $m$ 个粗块，在 $O(m \\log m)$ 时间内交换全局上下文（见表 1）。\n\n"
        "```latex\n\\section{Code Example Ignored By Prose Scanner}\n$O(z \\log z)$\n```\n\n"
        "## 1. 具体例子与机制\n"
        "先看一个 $4 \\times 4$ 网格上的模糊核恢复实验：3 步局部邻域更新保留锐利边缘，随后粗块汇总补齐长程亮度。\n\n"
        "## 2. 收敛边界\n"
        "当每个位置的局部权重绝对值之和严格小于 1 时，多步迭代在不同测试分辨率下都保持有界。**定理 1.** 上述更新存在唯一平衡点。\n"
    )
    clean_dag = rcp.scan_causal_prefix_dag(clean_md)
    assert clean_dag["ok"] is True, clean_dag["faults"]


def test_topological_fact_sheet_dag_validation_and_toposort() -> None:
    inverted_sheet = {
        "schema": "rds.human_doc_factsheet.v1",
        "genre": "theory_note",
        "title": "Equilibrium Capacity",
        "reader_baseline": ["Lipschitz continuity"],
        "units": [
            {
                "id": "U1",
                "heading": "Capacity Bound",
                "role": "evidence",
                "requires": ["cumulative_gain"],
                "provides": ["capacity_bound"],
                "concrete_anchor": "Fixed-margin capacity stays constant across infinite depth at 0.09 error.",
                "facts": ["Error drops from 0.14 to 0.09 on 256 sequences."],
            },
            {
                "id": "U2",
                "heading": "Cumulative Gain Definition",
                "role": "mechanism",
                "requires": ["Lipschitz continuity"],
                "provides": ["cumulative_gain"],
                "concrete_anchor": "Two-node chain toy example.",
                "facts": ["Define cumulative perturbation gain across depth."],
            },
        ],
    }
    chk_bad = rhd.validate_fact_sheet_dag(inverted_sheet)
    assert chk_bad["ok"] is False
    assert any("TOPOLOGICAL_PREREQ_INVERSION" in e for e in chk_bad["errors"])

    sorted_sheet = rhd.toposort_fact_sheet(inverted_sheet)
    chk_sorted = rhd.validate_fact_sheet_dag(sorted_sheet)
    assert chk_sorted["ok"] is True, chk_sorted["errors"]
    assert [u["id"] for u in sorted_sheet["units"]] == ["U2", "U1"]

    # Host path and unglossed run-slug leak in Fact-Sheet are deterministically blocked
    leaky_sheet = dict(sorted_sheet)
    leaky_sheet["units"] = [
        {
            **sorted_sheet["units"][0],
            "facts": ["See Z:\\PrivateWorkspace\\secret_dir\\run.py for exp2_ortho_v4 numbers."],
        }
    ]
    chk_leak = rhd.validate_fact_sheet_dag(leaky_sheet)
    assert chk_leak["ok"] is False
    assert any("FACT_SHEET_HOST_PATH_LEAK" in e for e in chk_leak["errors"])
    assert any("FACT_SHEET_UNGLOSSED_CODENAME" in e for e in chk_leak["errors"])


def test_bilingual_ai_smell_detection_and_zero_fp_on_live_repo_docs() -> None:
    smelly_zh = (
        "随着人工智能技术的日新月异与飞速发展，下面我们将详细探讨这一机制。\n\n"
        "正如你刚才问的那样，这个词可以直白理解为一种映射。我越来越感觉到，真正重要的不是参数堆积，"
        "也不是单纯拉长上下文，而是实现能力的结构性跃迁。这一过程构建了完整反馈闭环，实现了经验沉淀与全方位赋能。\n\n"
        "问题从哪里来？谁需要结果？如何验证闭环？未来可期，这必将开启崭新的篇章。\n"
    )
    res_bad = __import__("rds.doc.audit_prose", fromlist=["audit_human_document"]).audit_human_document(smelly_zh, name="essay.md", genre="essay")
    assert res_bad["ok"] is False
    smell_codes = {f["code"] for f in res_bad["ai_smell"]["findings"]}
    assert {
        "DOC_EMPTY_THROAT_CLEARING",
        "DOC_CHAT_OR_TOOL_RESIDUE",
        "DOC_FORMULAIC_CONTRAST_OR_QCHAIN",
        "DOC_BUREAUCRATIC_PACKAGING",
        "DOC_HOLLOW_OPTIMISTIC_ENDING",
    } <= smell_codes
    assert res_bad["upstream_repair"] is not None
    assert res_bad["upstream_repair"]["strategy"] == "UPSTREAM_REGENERATE_FROM_BREAK"

    # Counterfactual 1: Legitimate control-theory note using "反馈控制系统" and "通信链路" has 0 false positives
    control_note = (
        "# 离散反馈控制系统的延迟裕度测量\n\n"
        "> 结论：在 20 ms 通信链路抖动下，一阶阻尼器把稳态超调从 18.4% 压到 4.2%（n=200）。\n\n"
        "我们先在双节点弹簧玩具系统上测试状态反馈控制回路，再核对饱和非线性下的稳定边界。\n"
    )
    res_ctrl = __import__('rds.doc.audit_prose', fromlist=['audit_human_document']).audit_human_document(control_note, name="control_memo.md")
    assert res_ctrl["ok"] is True, res_ctrl

    # Counterfactual 2: Every live human-facing root Markdown doc in RDS repo passes with 0 false positives
    for rel in ("README.md", "README.zh-CN.md", "CHARTER.md", "AGENTS.md", "CONTRIBUTING.md", "DEPLOY.md"):
        p = ROOT / rel
        if p.is_file():
            live_res = __import__('rds.doc.audit_prose', fromlist=['audit_human_document']).audit_human_document(p)
            assert live_res["ok"] is True, f"Unexpected FP on live repo doc {rel}: {live_res}"


def test_cleanroom_write_upstream_repair_and_rewrite_comprehension_gate(tmp_path: Path, capsys) -> None:
    sheet = {
        "schema": "rds.human_doc_factsheet.v1",
        "genre": "decision_memo",
        "title": "Damped Grid Update Probe",
        "reader_baseline": ["2D feature grid"],
        "units": [
            {
                "id": "U1",
                "heading": "Problem & Verdict",
                "role": "problem",
                "requires": ["2D feature grid"],
                "provides": ["local_damping"],
                "concrete_anchor": "Bounding 3x3 weights reduced validation error from 0.14 to 0.09 (95% CI, n=200).",
                "facts": ["Validation error dropped from 0.14 to 0.09 across 95% confidence checks."],
            },
            {
                "id": "U2",
                "heading": "Resolution Boundary",
                "role": "boundary",
                "requires": ["local_damping"],
                "provides": ["resolution_boundary"],
                "concrete_anchor": "4x resolution extrapolation test.",
                "facts": ["At 4x resolution without damping, activation norm diverges; with local damping it stays bounded."],
            },
        ],
    }

    # Simulated Pass-1 writer produces AI smell; Pass-2 upstream repair regenerates clean human prose preserving numbers
    calls: list[str] = []

    def _fake_writer(prompt: str, ctx_name: str, ctx_body: str, model: str) -> tuple[bool, str]:
        calls.append(prompt)
        assert ctx_name == "factsheet.json"
        if len(calls) == 1:
            return (
                True,
                "# Damped Grid Update Probe\n\n"
                "In recent years, deep learning has witnessed remarkable progress. "
                "Validation error dropped from 0.14 to 0.09 across 95% checks, paving the way for exciting future breakthroughs.\n",
            )
        return (
            True,
            "# Damped Grid Update Probe\n\n"
            "> Verdict: Bounding 3x3 neighborhood update weights reduced validation error from 0.14 to 0.09 (95% CI, n=200).\n\n"
            "## 1. Problem & Local Damping\n"
            "On a 2D feature grid, unconstrained multi-step updates amplify high-gain regions. "
            "Bounding local update weights keeps each step stable and lowers validation error from 0.14 to 0.09 across 95% checks.\n\n"
            "## 2. Resolution Boundary\n"
            "At 4x test resolution without damping, activation norms diverge; with bounded local weights they remain stable.\n",
        )

    out_md = tmp_path / "memo.md"
    w_res = rhd.run_cleanroom_write(sheet, out_path=out_md, writer_fn=_fake_writer)
    assert w_res["ok"] is True, w_res
    assert w_res["repaired_upstream"] is True
    assert len(calls) == 2 and out_md.is_file()

    # Rewrite gate MUST REJECT a candidate that removes AI smell by dropping numbers/formulas or adding forward jumps
    src_note = tmp_path / "note.md"
    src_note.write_text(
        "# 步长边界测试\n\n"
        "正如你刚才问的那样，当收缩率满足 $q < 1$ 时，验证误差可能从 0.14 降到 0.09（见 [[基础引理]]）。\n"
        "在非正态矩阵下短步瞬态仍尚不明确，需要进一步核对谱伪谱上界。\n",
        encoding="utf-8",
    )

    def _fact_dropping_rewriter(prompt: str, ctx_name: str, ctx_body: str, model: str) -> tuple[bool, str]:
        return (
            True,
            "# 步长边界测试\n\n"
            "按后文第 4 节才定义的算子，这一改动彻底根除所有误差。\n",
        )

    bad_rw = rhd.run_cleanroom_rewrite(src_note, in_place=True, writer_fn=_fact_dropping_rewriter)
    assert bad_rw["ok"] is False
    err_blob = " ".join(bad_rw["errors"])
    assert "FACT_NUMBER_LOST" in err_blob
    assert "FACT_MATH_LOST" in err_blob
    assert "FACT_LINK_LOST" in err_blob
    assert "FACT_EPISTEMIC_OVERCLAIM" in err_blob
    assert "COMPREHENSION_REGRESSION_REJECTED" in err_blob
    assert "0.14" in src_note.read_text(encoding="utf-8")

    # CLI wiring: `rds doc audit`, `rds doc plan`, `rds verify <doc.md>`, and zero dead argparse flags
    rc_aud = rds_cli.main(["doc", "audit", str(out_md), "--json"])
    aud_out = json.loads(capsys.readouterr().out)
    assert rc_aud == 0 and aud_out["ok"] is True

    rc_ver = rds_cli.main(["verify", str(out_md), "--json"])
    ver_out = json.loads(capsys.readouterr().out)
    assert rc_ver == 0 and ver_out["ok"] is True and "human_doc" in ver_out["checks_run"]

    rc_ver_bad = rds_cli.main(["verify", str(src_note), "--json"])
    ver_bad_out = json.loads(capsys.readouterr().out)
    assert rc_ver_bad == 1 and ver_bad_out["ok"] is False

    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "doc" / "cleanroom.py") == []
    assert test_doc_hygiene.find_noop_argparse_flags(ROOT / "rds" / "doc" / "cleanroom.py") == []


def test_adversarial_security_parity_and_edge_cases(tmp_path: Path) -> None:
    # 1. Non-list string fields & inline secret in Fact-Sheet are deterministically blocked
    bad_schema_sheet = {
        "schema": "rds.human_doc_factsheet.v1",
        "genre": "handoff",
        "title": "Secret token sk-1234567890abcdef12345678",
        "reader_baseline": "not_a_list",
        "units": [
            {
                "id": "U1",
                "heading": "Start",
                "requires": "not_a_list",
                "provides": ["p1"],
                "concrete_anchor": "Test",
                "facts": "not_a_list_either",
            }
        ],
    }
    chk = rhd.validate_fact_sheet_dag(bad_schema_sheet)
    assert chk["ok"] is False
    eb = " ".join(chk["errors"])
    assert "FACT_SHEET_SECRET_LEAK" in eb
    assert "MALFORMED_LIST_FIELD" in eb

    # 2. Cyclic dependency in `toposort_fact_sheet` sets `toposort_cycle_detected` and fails `validate_fact_sheet_dag`
    cyclic = {
        "schema": "rds.human_doc_factsheet.v1",
        "genre": "theory_note",
        "title": "Cycle",
        "reader_baseline": [],
        "units": [
            {"id": "U1", "heading": "A", "requires": ["b"], "provides": ["a"], "concrete_anchor": "x", "facts": ["x"]},
            {"id": "U2", "heading": "B", "requires": ["a"], "provides": ["b"], "concrete_anchor": "y", "facts": ["y"]},
        ],
    }
    cyc_sorted = rhd.toposort_fact_sheet(cyclic)
    cyc_chk = rhd.validate_fact_sheet_dag(cyc_sorted)
    assert cyc_chk["ok"] is False and any("TOPOLOGICAL_DEPENDENCY_CYCLE" in e for e in cyc_chk["errors"])

    # 3. Outer ```markdown transport fence does NOT blind the AI-smell scanner
    fenced_slop = "```markdown\n# Note\n\n随着人工智能的飞速发展，下面我们将详细探讨。\n\n未来可期。\n```\n"
    fenced_aud = __import__('rds.doc.audit_prose', fromlist=['audit_human_document']).audit_human_document(fenced_slop, name="fenced.md")
    assert fenced_aud["ok"] is False
    assert any(f["code"] == "DOC_EMPTY_THROAT_CLEARING" for f in fenced_aud["ai_smell"]["findings"])

    # 4. Token-exact parity rejects `1.2 -> 11.2`, `$x=y$ -> $x=yz$`, negation drop, and uncertainty drop
    src_exact = (
        "# Calibration Check\n\n"
        "For $x=y$ (see [guide](docs/api.md)), gain is 1.2% across n=200 runs, "
        "which does not improve accuracy and may saturate at 4x scale.\n"
    )
    spoof_cand = (
        "# Calibration Check\n\n"
        "For $x=yz$, gain is 11.2% across runs and improves accuracy at scale.\n"
    )
    par = rhd.verify_fact_parity(src_exact, spoof_cand)
    assert par["ok"] is False
    pe = " ".join(par["errors"])
    assert "FACT_NUMBER_LOST" in pe
    assert "FACT_MATH_LOST" in pe
    assert "FACT_LINK_LOST" in pe
    assert "FACT_EPISTEMIC_OVERCLAIM" in pe
    assert "FACT_NEGATION_POLARITY_LOST" in pe

    # 5. Reversible placeholder vault preserves local paths and YAML frontmatter on `--in-place` rewrite without exposing path to LLM
    note_p = tmp_path / "vault_note.md"
    note_p.write_text(
        "---\ntype: note\n---\n# 算子耗时核对\n\n"
        "正如你刚才问的那样，脚本 `Z:\\PrivateHost\\bench\\run.py` 实测延迟为 4.2 ms（n=200）。\n",
        encoding="utf-8",
    )
    seen_inputs: list[str] = []

    def _clean_rewriter(prompt: str, ctx_name: str, ctx_body: str, model: str) -> tuple[bool, str]:
        seen_inputs.append(ctx_body)
        assert "PrivateHost" not in ctx_body
        return (
            True,
            "```markdown\n# 算子耗时核对\n\n"
            "> 结论：脚本 `<HOST_PATH_1>` 实测延迟为 4.2 ms（n=200）。\n```\n",
        )

    rw_ok = rhd.run_cleanroom_rewrite(note_p, in_place=True, writer_fn=_clean_rewriter)
    assert rw_ok["ok"] is True, rw_ok
    final_disk = note_p.read_text(encoding="utf-8")
    assert "Z:\\PrivateHost\\bench\\run.py" in final_disk
    assert final_disk.startswith("---\ntype: note\n---")

    # 6. Scientific Markdown edge cases (`I/O (input/output)`, `$x \in \mathbb{R}^{n \times k}$`, `## 引言与背景`, `$5 to $10`) have 0 FPs
    sci_md = (
        "# Systems I/O Throughput Note\n\n"
        "Disk I/O (sequential read) costs $5 to $10 per terabyte. Given $x \\in \\mathbb{R}^{n \\times k}$, "
        "matrix projection runs in $O(n k)$ time (see Sec. 2 (Setup) for hardware).\n\n"
        "## 引言与背景\n"
        "我们在 16 核机器上实测吞吐从 1.4 GB/s 提升到 2.8 GB/s。\n\n"
        "```markdown\n## References\nInside code block must not truncate.\n```\n\n"
        "## 2. C# & Python Bindings\n"
        "Bindings share zero-copy buffers across 2.8 GB/s streams.\n"
    )
    sci_aud = __import__('rds.doc.audit_prose', fromlist=['audit_human_document']).audit_human_document(sci_md, name="sci.md")
    assert sci_aud["ok"] is True, sci_aud
    assert len(rcp.build_causal_prefix_slices(sci_md, mode="all_sections")) == 3
