"""Tests for v8.28.8 subagent-isolated section work-packets, write-lock plans, --compact envelopes & handoff cards."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for sub in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(sub) not in sys.path:
        sys.path.insert(0, str(sub))

import paper_subagent_pack as psp  # noqa: E402
import rds_cli  # noqa: E402
import review_panel as rp  # noqa: E402


def _clean_prose(n_words: int = 180) -> str:
    unit = (
        "The model processes local patches through a shared spatial kernel while routing coarse context "
        "through a single low-resolution branch. Under matched compute, separating global mixing from "
        "local filtering stabilizes optimization and preserves sharp edges across resolutions. "
    )
    out = []
    while len(" ".join(out).split()) < n_words:
        out.append(unit)
    return " ".join(out)


def _make_multifile_manuscript(base: Path) -> Path:
    (base / "sections").mkdir(parents=True)
    (base / "appendices").mkdir(parents=True)
    (base / ".gate_backup").mkdir(parents=True)

    (base / "sections" / "intro.tex").write_text(
        "\\section{Introduction}\n" + _clean_prose(180) + "\n",
        encoding="utf-8",
    )
    app_refs = " ".join(f"Details appear in Appendix~\\ref{{app:m{i}}}." for i in range(1, 7))
    (base / "sections" / "method.tex").write_text(
        "\\section{Method}\n" + _clean_prose(180) + " " + app_refs + "\n",
        encoding="utf-8",
    )
    (base / "sections" / "analysis.tex").write_text(
        "\\section{Mechanism and Analysis}\n"
        "\\begin{table}\\caption{Matched receptive field and throughput comparison.}\\label{tab:main}"
        "\\begin{tabular}{lcc}Method & A & B\\\\ Ours & 9.01 & 569.2\\\\ Base & 1.80 & 109.42\\\\ \\end{tabular}\\end{table}\n"
        "As summarized in Table~\\ref{tab:main} and Table~\\ref{tab:app_full}, our sweep reports 9.01, 569.2, 1.80, "
        "109.42, 32.14 dB, 31.85 dB, 30.92 dB, 33.41 dB, 34.12 dB, 0.941 SSIM, 0.935 SSIM, +0.42 dB, +0.35 dB, "
        "1.45x speedup, 1.62x speedup, 4.18 ms, 5.22 ms, 6.11 ms, 8.04 ms, and 9.15 ms across 11/11 scenes with "
        "paired bootstrap 95\\% CI, worst scene--seed positive, minimum margin positive, and within noise. "
        + _clean_prose(120)
        + "\n",
        encoding="utf-8",
    )
    (base / "sections" / "appendix_extra.tex").write_text(
        "\\section{Extended Ablations}\n"
        + "".join(f"\\subsection{{Detail {i}}}\\label{{app:m{i}}}\nExtra proof details.\n" for i in range(1, 7))
        + "\\begin{table}\\caption{Full per-seed 95\\% CI grid in appendix.}\\label{tab:app_full}"
        "\\begin{tabular}{lc}Seed & PSNR\\\\ 0 & 32.1\\\\ \\end{tabular}\\end{table}\n",
        encoding="utf-8",
    )
    (base / "sections" / "old.tex").write_text(
        "\\section{Commented Legacy}\nIn 4/5 scenes worst seed minimum margin within noise.\n",
        encoding="utf-8",
    )
    (base / ".gate_backup" / "old.tex").write_text(
        "\\section{Backup Legacy}\nIn 4/5 scenes worst seed minimum margin within noise.\n",
        encoding="utf-8",
    )
    (base / "sections" / "related.tex").write_text(
        "\\section{Related Work}\nPrior spatial mixing blocks trade global context against memory bandwidth.\n",
        encoding="utf-8",
    )
    (base / "sections" / "statements.tex").write_text(
        "\\section{Impact Statement}\nThis work focuses on low-level image restoration.\n",
        encoding="utf-8",
    )
    (base / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\begin{abstract}Separating coarse and local mixing stabilizes restoration without extra compute.\\end{abstract}\n"
        "\\input{sections/intro}\n"
        "\\input{sections/method}\n"
        "\\input{sections/analysis}\n"
        "\\input{sections/related}\n"
        "\\input{sections/statements}\n"
        "% \\input{sections/old}\n"
        "\\appendix\n"
        "\\input{sections/appendix_extra}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    return base


def test_discover_sections_and_write_lock_parallel_vs_serial(tmp_path: Path) -> None:
    multi = _make_multifile_manuscript(tmp_path / "multi")
    disc = psp.discover_manuscript_sections(multi)
    keys = [s["key"] for s in disc["sections"]]
    assert keys == ["abstract", "introduction", "method", "mechanism_and_analysis", "related_work", "impact_statement"], keys
    # Appendix & commented sections excluded from main sections, yet appendix table caption still indexed
    assert "extended_ablations" not in keys
    assert "commented_legacy" not in keys
    assert "tab:main" in disc["exhibits"] and "tab:app_full" in disc["exhibits"]
    sec_by_key = {s["key"]: s for s in disc["sections"]}
    assert sec_by_key["method"]["file"] == "sections/method.tex"
    assert sec_by_key["method"]["parallel_safe"] is True
    assert sec_by_key["mechanism_and_analysis"]["file"] == "sections/analysis.tex"
    assert sec_by_key["mechanism_and_analysis"]["parallel_safe"] is True

    # Single-file manuscript: all sections share main.tex -> parallel_safe MUST be False
    single = tmp_path / "single"
    single.mkdir()
    (single / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        f"\\section{{Method}}\n{_clean_prose(180)}\n"
        f"\\section{{Experiments}}\n{_clean_prose(180)}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    sdisc = psp.discover_manuscript_sections(single)
    assert all(not s["parallel_safe"] for s in sdisc["sections"]), sdisc["sections"]
    assert "experiments" in sdisc["sections"][0]["shared_file_peers"]


def test_build_section_packet_scoping_size_cap_and_all_dirty(tmp_path: Path, capsys) -> None:
    pdir = _make_multifile_manuscript(tmp_path / "paper")
    rev_p = tmp_path / "panel_summary.json"
    rev_p.write_text(json.dumps({
        "ok": True,
        "scoreboard": {"overall_score_6": 4.2, "subscores": {"method": 4.8, "novelty": 4.6, "exposition": 3.5}},
        "major_issues": [
            {"severity": "major", "kind": "presentation", "location": "Section 3 (Mechanism and Analysis)", "issue": "Audit-speak and table dump in analysis prose", "fix": "Move CI tallies to Table 1"},
            {"severity": "major", "kind": "presentation", "location": "Section 2 (Method)", "issue": "Too many Appendix pointers in Method", "fix": "Consolidate to one reference"},
        ],
    }), encoding="utf-8")
    snap_p = tmp_path / "ratchet_base.json"
    pkt_out = pdir / ".rds" / "packets" / "analysis.md"

    rc = rds_cli.main([
        "brief", "analysis", "--paper", str(pdir), "--ratchet", str(snap_p),
        "--review-summary", str(rev_p), "--out", str(pkt_out),
    ])
    stdout = capsys.readouterr().out
    assert rc == 0 and pkt_out.is_file()
    assert stdout.startswith("PACKET_WRITTEN ") and len(stdout) < 350, stdout

    md = pkt_out.read_text(encoding="utf-8")
    assert 'TypeName="self"' in md and 'Model="inherit"' in md
    assert "PARALLEL_SAFE" in md
    assert "sections/analysis.tex" in md
    assert "NARR-PROSE-NUM-WALL" in md and "NARR-AUDIT-SPEAK-IN-PROSE" in md
    assert "NARR-WHACKAMOLE-DEFENSE" not in md  # belongs to Method, NOT Analysis!
    assert "Audit-speak and table dump in analysis prose" in md
    assert "Too many Appendix pointers in Method" not in md  # scoped out!
    assert "`tab:main`" in md and "`tab:app_full`" in md
    assert "<=250-word" in md

    # Hard max-chars cap enforces clean truncation on oversized sections
    full_pkt = psp.build_section_packet(pdir, "analysis", max_chars=24000)
    capped = psp.build_section_packet(pdir, "analysis", max_chars=4200)
    assert capped["ok"] and capped["truncated"] is True and capped["packet_bytes"] <= 4200
    assert "[TRUNCATED" in capped["packet_md"]

    # Batch --all-dirty packs ONLY dirty sections (method + mechanism_and_analysis, skipping clean intro/abstract)
    batch_dir = tmp_path / "batch_packets"
    rc_all = rds_cli.main(["brief", "--paper", str(pdir), "--all-dirty", "--out", str(batch_dir), "--json"])
    batch_out = json.loads(capsys.readouterr().out)
    assert rc_all == 0 and batch_out["ok"] is True
    packed_secs = {p["section"] for p in batch_out["packets"]}
    assert packed_secs == {"method", "mechanism_and_analysis"}, packed_secs
    assert set(batch_out["parallel_batch"]) == {"method", "mechanism_and_analysis"}
    assert batch_out["serial_queue"] == []
    assert (batch_dir / "method.md").is_file() and (batch_dir / "mechanism_and_analysis.md").is_file()

    # Unknown section returns exit 2 cleanly
    rc_bad = rds_cli.main(["brief", "nonexistent_sec", "--paper", str(pdir)])
    _ = capsys.readouterr()
    assert rc_bad == 2


def test_compact_digest_envelopes_verify_and_review_reduction(tmp_path: Path, capsys) -> None:
    pdir = _make_multifile_manuscript(tmp_path / "verify_paper")

    # Full JSON output vs --compact text envelope
    rc_full = rds_cli.main(["verify", str(pdir), "--json"])
    full_out = capsys.readouterr().out
    assert rc_full == 0

    rc_cmp = rds_cli.main(["verify", str(pdir), "--compact"])
    cmp_out = capsys.readouterr().out
    assert rc_cmp == 0
    assert cmp_out.startswith("VERIFY_DIGEST [PASS]")
    assert len(cmp_out.splitlines()) <= 25
    assert "RATCHET words=" in cmp_out and "DISPATCH parallel=[" in cmp_out and "FULL_REPORT:" in cmp_out
    assert (pdir / ".rds" / "verify_latest.json").is_file()

    # --compact --json also stays tiny and structured
    rc_cj = rds_cli.main(["verify", str(pdir), "--compact", "--json"])
    cj = json.loads(capsys.readouterr().out)
    assert rc_cj == 0 and cj["ok"] is True and cj["full_report"] and len(cj["warnings"]) <= 5
    assert set(cj["parallel_batch"]) == {"method", "mechanism_and_analysis"}

    # Review compact envelope cuts verbose 10KB+ review summary by >=85%
    verbose_review = {
        "ok": True,
        "mode": "review",
        "tier": "exposition",
        "recommended_track": "track3_polish",
        "ai_slop_risk": "high",
        "escalation_needed": "none",
        "scoreboard": {"overall_score_6": 4.1, "subscores": {"method": 4.9, "novelty": 4.7, "exposition": 3.4}},
        "major_issues": [
            {"severity": "major", "kind": "presentation", "location": f"Section {i}", "issue": "Verbose table recitation and audit-speak " * 6, "fix": "Move to Table 1"}
            for i in range(1, 10)
        ],
        "raw_reviews": ["Very long reviewer prose essay. " * 250],
    }
    raw_len = len(json.dumps(verbose_review, ensure_ascii=False, indent=2))
    env = psp.format_review_compact(verbose_review, out_dir=tmp_path / "rev_out")
    assert env.startswith("REVIEW_DIGEST [PASS] mode=review tier=exposition overall=4.1/6")
    assert len(env.splitlines()) <= 20
    assert len(env) <= raw_len * 0.15, f"Expected >=85% reduction, got {len(env)} vs {raw_len}"

    # CLI review_panel --dry-run --compact works end-to-end
    rev_out = tmp_path / "rp_dry"
    rc_rp = rp.main([str(pdir), "--dry-run", "--compact", "--out-dir", str(rev_out)])
    rp_stdout = capsys.readouterr().out
    assert rc_rp == 0 and rp_stdout.startswith("REVIEW_DIGEST [") and len(rp_stdout.splitlines()) <= 20


def test_cross_window_handoff_card_and_charter_budgets(tmp_path: Path, capsys) -> None:
    pdir = _make_multifile_manuscript(tmp_path / "handoff_paper")
    card_out = tmp_path / "handoff.md"
    rc = rds_cli.main(["brief", "--handoff", str(pdir), "--out", str(card_out)])
    out = capsys.readouterr().out
    assert rc == 0 and card_out.is_file()
    assert out.startswith("# Manuscript Handoff Card")
    assert len(out.splitlines()) <= 40
    assert "rds brief method --paper" in out and "rds brief mechanism_and_analysis --paper" in out
    assert "flash" in out

    # Charter & line budgets strictly satisfied
    cli_lines = len((ROOT / "scripts" / "rds_cli.py").read_text(encoding="utf-8").splitlines())
    rp_lines = len((ROOT / "skills" / "paper-write" / "scripts" / "review_panel.py").read_text(encoding="utf-8").splitlines())
    pack_lines = len((ROOT / "skills" / "paper-write" / "scripts" / "paper_subagent_pack.py").read_text(encoding="utf-8").splitlines())
    must_read_bytes = sum(
        len((ROOT / "skills" / "paper-write" / rel).read_bytes())
        for rel in ("SKILL.md", "references/writing-craft.md")
    )
    typeset_skill = (ROOT / "skills" / "latex-typeset" / "SKILL.md").read_text(encoding="utf-8")
    assert cli_lines <= 650, cli_lines
    assert rp_lines <= 1000, rp_lines
    assert pack_lines <= 1000, pack_lines
    assert must_read_bytes <= 12288, must_read_bytes
    assert 'Model="flash"' in typeset_skill


def test_cold_review_7_p1_fixes(tmp_path: Path) -> None:
    # P1-1 & P1-4: nested \input child files join write_files, serialize shared children, and resolve build-root first
    d1 = tmp_path / "p1_nested"
    (d1 / "sections").mkdir(parents=True)
    (d1 / "shared_block.tex").write_text("Root shared formula block.\n", encoding="utf-8")
    (d1 / "sections" / "shared_block.tex").write_text("Shadowed wrong file.\n", encoding="utf-8")
    (d1 / "sections" / "method_core.tex").write_text("Core method step details.\n", encoding="utf-8")
    (d1 / "sections" / "method.tex").write_text(
        "\\section{Method}\n\\input{sections/method_core}\n\\input{shared_block}\n",
        encoding="utf-8",
    )
    (d1 / "sections" / "experiments.tex").write_text(
        "\\section{Experiments}\n\\input{shared_block}\n",
        encoding="utf-8",
    )
    # P1-2 & P1-3: \appendix inside an included file propagates globally AND last main section excludes \appendix line
    (d1 / "sections" / "tail.tex").write_text(
        "\\section{Conclusion}\nFinal synthesis line.\n\\appendix\n\\section{Appendix Inside Tail}\nHidden.\n",
        encoding="utf-8",
    )
    (d1 / "sections" / "after_app.tex").write_text(
        "\\section{Late Appendix Section}\nShould never appear in main sections.\n",
        encoding="utf-8",
    )
    (d1 / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\input{sections/method}\n\\input{sections/experiments}\n\\input{sections/tail}\n\\input{sections/after_app}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    disc = psp.discover_manuscript_sections(d1)
    by_key = {s["key"]: s for s in disc["sections"]}
    assert set(by_key) == {"method", "experiments", "conclusion"}, set(by_key)
    # P1-1 & P1-4 assertions
    assert "shared_block.tex" in by_key["method"]["write_files"]
    assert "sections/method_core.tex" in by_key["method"]["write_files"]
    assert "sections/shared_block.tex" not in by_key["method"]["write_files"]  # build root won over parent dir!
    assert by_key["method"]["parallel_safe"] is False and "experiments" in by_key["method"]["shared_file_peers"]
    assert by_key["experiments"]["parallel_safe"] is False and "method" in by_key["experiments"]["shared_file_peers"]
    pkt_m = psp.build_section_packet(d1, "method")
    assert "Core method step details." in pkt_m["packet_md"] and "Root shared formula block." in pkt_m["packet_md"]
    assert "Shadowed wrong file." not in pkt_m["packet_md"]
    # P1-3 assertion: conclusion range excludes the \appendix line (L3)
    assert by_key["conclusion"]["end_line"] == 2 and "\\appendix" not in by_key["conclusion"]["raw_tex"]

    # P1-5: review blocker scoping MUST ignore `kind` and `fix`
    rev = tmp_path / "p5_rev.json"
    rev.write_text(json.dumps({
        "major_issues": [
            {"severity": "major", "kind": "method", "location": "Section 4 (Experiments)", "issue": "Missing seed", "fix": "Add analysis ablation"},
            {"severity": "major", "kind": "presentation", "location": "Section 2 (Method)", "issue": "Unclear notation", "fix": "Clarify weight"},
        ],
    }), encoding="utf-8")
    pkt_m2 = psp.build_section_packet(d1, "method", review_summary=rev)
    assert "Unclear notation" in pkt_m2["packet_md"]
    assert "Missing seed" not in pkt_m2["packet_md"]

    # P1-6: hard UTF-8 byte cap holds even on CJK text & tight caps
    (d1 / "sections" / "cjk.tex").write_text("\\section{中文测试}\n" + ("中文段落验证字节上限。" * 300) + "\n", encoding="utf-8")
    (d1 / "main.tex").write_text("\\documentclass{article}\n\\begin{document}\n\\input{sections/cjk}\n\\end{document}\n", encoding="utf-8")
    pkt_cjk = psp.build_section_packet(d1, "cjk", max_chars=2500)
    assert pkt_cjk["truncated"] is True
    assert pkt_cjk["packet_bytes"] <= 2500, pkt_cjk["packet_bytes"]

    # P1-7: handoff card preserves --ratchet and --review-summary on generated commands
    p7 = _make_multifile_manuscript(tmp_path / "p7_handoff")
    r_snap = tmp_path / "base_snap.json"
    card = psp.build_handoff_card(p7, ratchet_path=r_snap, review_summary=rev)
    assert f'--ratchet "{r_snap}"' in card["card_md"]
    assert f'--review-summary "{rev}"' in card["card_md"]

