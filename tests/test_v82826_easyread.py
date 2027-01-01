"""Regression tests for v8.28.26 Easy-Read Chinese PDF fixes (compile compat, typography, Markdown UX, integrity gate)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "skills" / "paper-write" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from rds.doc import bilingual as bh  # noqa: E402


def test_compile_compat_opt_pkgs_icml_frontmatter_and_log_error(tmp_path: Path):
    pdir = tmp_path / "icml_compat"
    pdir.mkdir()
    (pdir / "refs.bib").write_text(
        "@article{smith2025, author={Smith, Alex}, title={Fast Models}, year={2025}}\n",
        encoding="utf-8",
    )
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\n"
        "\\usepackage{hyperref}\n"
        "\\newcommand{\\theHalgorithm}{\\arabic{algorithm}}\n"
        "\\renewcommand{\\theHsection}{S\\arabic{section}}\n"
        "\\newcommand{\\ours}{ProtoNet}\n"
        "\\newcommand*{\\wrap}[1]{\\mathbf{#1}}\n"
        "\\icmltitlerunning{Short ICML Running}\n"
        "\\begin{document}\n"
        "\\twocolumn[\n"
        "  \\icmltitle{Unified \\ours{} Analysis}\n"
        "  \\icmlsetsymbol{equal}{*}\n"
        "  \\begin{icmlauthorlist}\n"
        "    \\icmlauthor{Alice}{u1}\n"
        "  \\end{icmlauthorlist}\n"
        "  \\icmlaffiliation{u1}{Example University}\n"
        "  \\icmlcorrespondingauthor{Alice}{alice@example.edu}\n"
        "  \\icmlkeywords{Machine Learning, Optimization}\n"
        "  \\vskip 0.3in\n"
        "]\n"
        "\\printAffiliationsAndNotice{}\n"
        "\\begin{abstract}We evaluate \\ours{} in Eq.~\\eqref{eq:1}~\\citep{smith2025}.\\end{abstract}\n"
        "\\section{Method: Overview}\\label{sec:m}\n"
        "\\needspace{2\\baselineskip}\n"
        "\\paragraph{Core Idea.}\nBody prose with checkmark \\ding{51} and \\makecell{A\\\\B}.\n"
        "\\begin{equation}\\label{eq:1}y = \\wrap{x}\\end{equation}\n"
        "\\begin{algorithm}\\caption{Step}\\begin{algorithmic}[1]\\STATE $x \\gets 1$\\end{algorithmic}\\end{algorithm}\n"
        "\\begin{table}\\caption{Results}\\resizebox{\\columnwidth}{!}{\\begin{tabular}{lc}\\rowcolor{customhl}A & 1\\\\\\cellcolor{gray!10}B & 2\\end{tabular}}\\end{table}\n"
        "\\FloatBarrier\n"
        "\\section*{Limitations}\nHonest failure regimes.\n"
        "\\bibliography{refs}\n\\end{document}\n",
        encoding="utf-8",
    )
    out_tex = tmp_path / "icml_out.tex"
    res = bh.build_easyread_pdf(pdir / "main.tex", paper_root=pdir, compile_pdf=False, emit_tex=out_tex)
    assert res["ok"] is True
    tex = out_tex.read_text(encoding="utf-8")

    # Preamble safety: \providecommand, no \theH*, always xurl + \emergencystretch + \pagestyle{plain}
    assert "\\providecommand{\\ours}{ProtoNet}" in tex
    assert "\\providecommand*{\\wrap}[1]{\\mathbf{#1}}" in tex
    assert "theHalgorithm" not in tex and "theHsection" not in tex
    assert "xurl" in tex and "\\emergencystretch=2em" in tex and "\\pagestyle{plain}" in tex
    assert "left=1.8cm,right=1.8cm" in tex and "zihao=5,a4paper,UTF8" in tex
    # Auto-detected optional packages + fallback \providecolor for undefined \rowcolor name
    for pkg in ("colortbl", "algorithm", "algorithmic", "placeins", "needspace", "makecell", "pifont", "adjustbox"):
        assert f"\\usepackage{{{pkg}}}" in tex, pkg
    assert "\\providecolor{customhl}{gray}{0.94}" in tex
    # ICML front-matter parsed cleanly: title extracted, boilerplate dropped, no bare [...] leak
    assert "\\title{Unified \\ours{} Analysis}" in tex and "\\maketitle" in tex
    for leak in ("\\icmltitle", "\\icmlauthor", "\\icmlaffiliation", "\\icmlsetsymbol", "\\icmlkeywords", "\\printAffiliationsAndNotice", "\\icmltitlerunning"):
        assert leak not in tex, leak
    # Clean heading marks, no [待译] inside headings or \paragraph, no [short] on \section*
    assert "\\section[Method: Overview]{Method: Overview}\\label{sec:m}" in tex
    assert "\\section*{Limitations}" in tex and "\\section*[" not in tex
    assert "\\paragraph{Core Idea.}" in tex
    assert "\\erpend{[待译]}Body prose" in tex
    assert "\\resizebox" not in tex and "\\adjustbox{max width=\\textwidth}" in tex

    # Mixed-case \State triggers algpseudocode (not algorithmic)
    alg_dir = tmp_path / "algpseudo"
    alg_dir.mkdir()
    (alg_dir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\twocolumn[\\section{Intro [1]} Hello world.]\n"
        "\\begin{algorithm}\\begin{algorithmic}\\State $a \\gets b$\\end{algorithmic}\\end{algorithm}\n"
        "\\begin{verbatim}\\resizebox{\\linewidth}{!}{keep_verbatim}\\end{verbatim}\n"
        "\\end{document}\n",
        encoding="utf-8",
    )
    alg_tex_p = tmp_path / "algpseudo.tex"
    assert bh.build_easyread_pdf(alg_dir / "main.tex", paper_root=alg_dir, compile_pdf=False, emit_tex=alg_tex_p)["ok"] is True
    alg_tex = alg_tex_p.read_text(encoding="utf-8")
    assert "\\usepackage{algpseudocode}" in alg_tex and "\\usepackage{algorithmic}" not in alg_tex
    assert "\\section[{Intro [1]}]{Intro [1]}" in alg_tex
    assert "\\resizebox{\\linewidth}{!}{keep_verbatim}" in alg_tex

    # Negative: xelatex failure extracts ~15 lines around first ^! in paper.log (never truncates macro name!)
    def _fake_fail(cmd, **kw):
        cwd = Path(kw["cwd"])
        noise = "\n".join(f"Trailing filler line {i} " + ("x" * 60) for i in range(60))
        (cwd / "paper.log").write_text(
            "Pre-line 1\nPre-line 2\n! Undefined control sequence.\nl.172 \\verySpecificFailingMacro\n"
            "                                 {arg}\nHere is context.\n" + noise,
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 1, stdout="truncated tail only\n" + noise, stderr="")

    with mock.patch.object(bh.shutil, "which", return_value="/usr/bin/fake"), mock.patch.object(bh.subprocess, "run", side_effect=_fake_fail):
        r_fail = bh.build_easyread_pdf(pdir / "main.tex", paper_root=pdir, compile_pdf=True)
        assert r_fail["ok"] is False
        assert "! Undefined control sequence." in r_fail["error"]
        assert "\\verySpecificFailingMacro" in r_fail["error"]
        assert "Trailing filler line 50" not in r_fail["error"]

    # Live xelatex compilation of full ICML-compat paper when installed
    if shutil.which("xelatex"):
        r_live = bh.build_easyread_pdf(pdir / "main.tex", paper_root=pdir, out_pdf=tmp_path / "icml_live.pdf", compile_pdf=True)
        assert r_live["ok"] is True and (tmp_path / "icml_live.pdf").read_bytes().startswith(b"%PDF-")


def test_bilingual_headers_quiet_pending_markdown_ux_fuzzy_prune_and_integrity(tmp_path: Path, capsys):
    pdir = tmp_path / "ux_paper"
    pdir.mkdir()
    (pdir / "refs.bib").write_text("@article{k1, author={Ada}, title={T}, year={2025}}\n", encoding="utf-8")
    tex_p = pdir / "main.tex"
    tex_p.write_text(
        "\\documentclass{article}\n\\begin{document}\n"
        "\\title{Compact Study}\n"
        "\\section{Experimental Protocol}\\label{sec:exp}\n"
        "\\paragraph{Setup.}\nWe evaluate stability with $x > 0$ in Eq.~\\eqref{eq:s} and~\\citep{k1}.\n\n"
        "Second detailed paragraph explaining ablation sensitivity across three seeds with $\\alpha = 0.5$ and full diagnostics.\n\n"
        "Third independent paragraph discussing memory footprint and latency trade-offs across hardware tiers.\n"
        "\\begin{table}\\caption{Summary table.}\\resizebox{\\linewidth}{!}{\\begin{tabular}{ll}A&B\\end{tabular}}\\end{table}\n"
        "\\bibliography{refs}\\end{document}\n",
        encoding="utf-8",
    )

    # 1. --quiet-pending emits minimal gray [EN] only on body/caption, never on headings/\paragraph
    q_tex_p = tmp_path / "quiet.tex"
    assert bh.main([str(pdir), "--quiet-pending", "--no-compile", "--emit-tex", str(q_tex_p)]) == 0
    q_tex = q_tex_p.read_text(encoding="utf-8")
    assert "[待译]" not in q_tex
    assert "\\ergray{\\textsf{\\footnotesize [EN]}}\\," in q_tex
    assert "\\section[Experimental Protocol]{Experimental Protocol}" in q_tex
    assert "\\paragraph{Setup.}" in q_tex
    assert "\\adjustbox{max width=\\textwidth}" in q_tex and "\\resizebox" not in q_tex

    # 2. Markdown chunk export (--chunk-chars) + partial translation + directory import + en snippet persistence
    chunk_dir = tmp_path / "pending_chunks"
    assert bh.main([str(pdir), "--export-pending", str(chunk_dir), "--chunk-chars", "120"]) == 0
    chunks = sorted(chunk_dir.glob("chunk_*.md"))
    assert len(chunks) >= 2, chunks
    joined_md = "\n".join(c.read_text(encoding="utf-8") for c in chunks)
    assert "<!-- RDS_BLOCK hash=" in joined_md

    # Translate blocks inside chunks (leaving 1 block unmodified to verify partial MD skip!)
    units = bh.collect_translatable_units(bh._load_project(tex_p, paper_root=pdir)["en_doc"])
    h_sec = next(u["hash"] for u in units if u["kind"].startswith("section_"))
    h_p1 = next(u["hash"] for u in units if "eqref" in u["en"])
    h_p2 = next(u["hash"] for u in units if "Second detailed" in u["en"])
    h_p3 = next(u["hash"] for u in units if "Third independent" in u["en"])

    for cp in chunks:
        txt = cp.read_text(encoding="utf-8")
        txt = txt.replace("Experimental Protocol", "实验协议")
        txt = txt.replace(
            "We evaluate stability with $x > 0$ in Eq.~\\eqref{eq:s} and~\\citep{k1}.",
            "我们在式~\\eqref{eq:s} 中检验 $x > 0$ 的稳定性~\\citep{k1}。",
        )
        txt = txt.replace(
            "Second detailed paragraph explaining ablation sensitivity across three seeds with $\\alpha = 0.5$ and full diagnostics.",
            "第二段详述三随机种子下的消融敏感性（$\\alpha = 0.5$）及完整诊断。",
        )
        # Deliberately leave Third independent paragraph unmodified!
        cp.write_text(txt, encoding="utf-8")

    bi_tex_p = tmp_path / "bi.tex"
    assert bh.main([str(pdir), "--apply-zh", str(chunk_dir), "--bilingual", "--no-compile", "--emit-tex", str(bi_tex_p)]) == 0
    bi_tex = bi_tex_p.read_text(encoding="utf-8")
    # Bilingual section heading has CLEAN short mark [实验协议] (NO English parenthetical in [short]!)
    assert "\\section[实验协议]{实验协议\\texorpdfstring{\\ {\\small\\normalfont\\ergray{(Experimental Protocol)}}}{}}" in bi_tex
    cache_blocks = json.loads((pdir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"]
    assert h_sec in cache_blocks and h_p1 in cache_blocks and h_p2 in cache_blocks
    assert h_p3 not in cache_blocks  # unmodified English block in MD was NOT imported as fake ZH!
    # Cache always persists `en` snippet for future fuzzy recycling
    assert "ablation sensitivity" in cache_blocks[h_p2].get("en", "")

    # 3. Single .md export with fuzzy recycling (>= 0.75) after minor English edit + --prune-cache
    tex_p.write_text(
        tex_p.read_text(encoding="utf-8").replace("three seeds with $\\alpha = 0.5$", "five seeds with $\\alpha = 0.5$"),
        encoding="utf-8",
    )
    single_md = tmp_path / "pending_after_edit.md"
    assert bh.main([str(pdir), "--export-pending", str(single_md)]) == 0
    md_out = single_md.read_text(encoding="utf-8")
    assert "<!-- FUZZY_ZH: 第二段详述三随机种子下的消融敏感性（$\\alpha = 0.5$）及完整诊断。 -->" in md_out
    # Unrelated Third paragraph should NOT get a false fuzzy match
    p3_seg = md_out.split(f"hash={h_p3}")[1].split("<!-- RDS_BLOCK")[0]
    assert "FUZZY_ZH" not in p3_seg

    # --prune-cache drops stale h_p2 orphan while keeping live h_sec and h_p1
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 0
    pruned_blocks = json.loads((pdir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"]
    assert h_p2 not in pruned_blocks and h_sec in pruned_blocks and h_p1 in pruned_blocks

    # 4. Negative integrity gate on --apply-zh: unbalanced $, dropped \cite, dropped \eqref MUST be rejected
    bad_md = tmp_path / "bad_apply.md"
    bad_json = tmp_path / "bad_apply.json"
    units2 = bh.collect_translatable_units(bh._load_project(tex_p, paper_root=pdir)["en_doc"])
    h_p2_new = next(u["hash"] for u in units2 if "five seeds" in u["en"])
    # Create 3 bad entries + 1 good entry
    bad_json.write_text(
        json.dumps([
            {"hash": h_p1, "zh": "丢掉引用的译文 $x > 0$ 式~\\eqref{eq:s}。"},       # drops \citep{k1}
            {"hash": h_p2_new, "zh": "未闭合数学 $\\alpha = 0.5 坏掉。"},             # unbalanced $
            {"hash": h_p3, "zh": "第三段讨论显存与时延权衡（花费 \\$5，\\verb|$|）。"},  # valid (escaped \$ & verb)
        ], ensure_ascii=False),
        encoding="utf-8",
    )
    capsys.readouterr()
    assert bh.main([str(pdir), "--apply-zh", str(bad_json), "--no-compile", "--json"]) == 0
    cap = capsys.readouterr()
    assert "rejected" in cap.err and "dropped cite keys: k1" in cap.err and "unbalanced math delimiters" in cap.err
    out_obj = json.loads(cap.out)
    assert len(out_obj["rejected_translations"]) == 2
    after_bad = json.loads((pdir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"]
    assert h_p2_new not in after_bad  # broken math NEVER written into cache!
    assert "丢掉引用" not in after_bad[h_p1]["zh"]  # old valid h_p1 NOT overwritten by broken entry!
    assert h_p3 in after_bad  # valid sibling entry WAS written!

    # Dropped \eqref also rejected via single .md import
    bad_md.write_text(f"<!-- RDS_BLOCK hash={h_p1} kind=para -->\n丢掉公式编号的译文 $x > 0$~\\citep{{k1}}。\n", encoding="utf-8")
    capsys.readouterr()
    assert bh.main([str(pdir), "--apply-zh", str(bad_md), "--no-compile"]) == 0
    assert "dropped ref keys: eq:s" in capsys.readouterr().err
    assert "丢掉公式编号" not in json.loads((pdir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"][h_p1]["zh"]

    # 5. Security guards preserved for .md / dir export and --prune-cache on malformed cache
    assert bh.main([str(pdir), "--export-pending", str(tex_p), "--chunk-chars", "50"]) == 2
    bad_cdir = tmp_path / "bad_prune"
    bad_cdir.mkdir()
    (bad_cdir / "main.tex").write_text("\\begin{document}Hi there.\\end{document}\n", encoding="utf-8")
    (bad_cdir / "zh_cache.json").write_text("{corrupt", encoding="utf-8")
    assert bh.main([str(bad_cdir), "--prune-cache", "--no-compile"]) == 2
    assert (bad_cdir / "zh_cache.json").read_text(encoding="utf-8") == "{corrupt"


def test_r1_easyread_prune_guard_authoritative_apply_icml_abstract_math_alignment_and_export_prune(tmp_path: Path, capsys):
    # 1. Partial --en section without \begin{document} MUST refuse --prune-cache (rc=2) without wiping zh_cache.json
    pdir = tmp_path / "partial_prune"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "refs.bib").write_text("@article{k1, author={Ada}, title={T}, year={2025}}\n", encoding="utf-8")
    (pdir / "sections" / "s1.tex").write_text("\\section{Intro}\\label{sec:s1}\nIntro cites~\\citep{k1} and Eq.~\\ref*{eq:1}.\n", encoding="utf-8")
    (pdir / "sections" / "s2.tex").write_text("\\section{Method}\nSecond section content stays cached.\n", encoding="utf-8")
    (pdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n\\input{sections/s1}\n\\input{sections/s2}\n\\bibliography{refs}\\end{document}\n",
        encoding="utf-8",
    )
    units = bh.collect_translatable_units(bh._load_project(pdir / "main.tex", paper_root=pdir)["en_doc"])
    h_s1 = next(u["hash"] for u in units if "Intro cites" in u["en"])
    h_s2 = next(u["hash"] for u in units if "Second section" in u["en"])
    cache_p = pdir / "zh_cache.json"
    cache_p.write_text(json.dumps({"schema": "rds_bilingual_cache_v1", "blocks": {h_s1: {"zh": "引言~\\citep{k1}，式~\\ref*{eq:1}。"}, h_s2: {"zh": "第二节保留。"}, "stale0000000": {"zh": "过期。"}}}, ensure_ascii=False), encoding="utf-8")
    capsys.readouterr()
    assert bh.main([str(pdir), "--en", str(pdir / "sections" / "s1.tex"), "--prune-cache", "--no-compile"]) == 2
    assert "begin{document}" in capsys.readouterr().err
    kept_blocks = json.loads(cache_p.read_text(encoding="utf-8"))["blocks"]
    assert {h_s1, h_s2, "stale0000000"} <= set(kept_blocks)
    # Positive: full-document main.tex DOES prune stale entry while keeping both live sections
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 0
    pruned = json.loads(cache_p.read_text(encoding="utf-8"))["blocks"]
    assert h_s1 in pruned and h_s2 in pruned and "stale0000000" not in pruned

    # 2. --apply-zh uses authoritative en_by_hash[h] (ignores spoofed it["en"]), rejects unknown hashes, guards non-dict JSON array items
    attack_json = tmp_path / "attack_apply.json"
    attack_json.write_text(json.dumps([
        "non_dict_str",
        123,
        None,
        {"hash": h_s1, "en": "spoofed clean text without cite", "zh": "丢掉引用的伪造译文。"},
        {"hash": "deadbeefcafe", "en": "fake", "zh": "未知哈希注入。"},
        {"hash": h_s2, "zh": "第二节更新译文 \\[x = y + 1\\] 与 $$z = 2$$ 见 \\ref*{sec:s1}。"},
    ], ensure_ascii=False), encoding="utf-8")
    capsys.readouterr()
    assert bh.main([str(pdir), "--apply-zh", str(attack_json), "--no-compile", "--json"]) == 0
    cap = capsys.readouterr()
    out_obj = json.loads(cap.out)
    reasons = [r["reason"] for r in out_obj["rejected_translations"]]
    assert any("dropped cite keys: k1" in r for r in reasons), reasons
    assert any("unknown hash" in r for r in reasons), reasons
    assert reasons.count("non-dict item") == 3, reasons
    after_blk = json.loads(cache_p.read_text(encoding="utf-8"))["blocks"]
    assert "deadbeefcafe" not in after_blk
    assert "丢掉引用" not in after_blk[h_s1]["zh"]
    assert "第二节更新译文" in after_blk[h_s2]["zh"]

    # 3. _check_zh_integrity & _sanitize_zh_tex alignment on \[...\], $$...$$, and \ref* (+ negative injection & unbalanced \[)
    aligned_zh = "结论见~\\ref*{sec:s1}，公式 \\[a + b = c\\] 与 $$u = v^2$$ 均保留。"
    assert bh._check_zh_integrity("See~\\ref*{sec:s1}.", aligned_zh) is None
    san_ok = bh._sanitize_zh_tex(aligned_zh)
    assert "\\ref*{sec:s1}" in san_ok and "\\[a + b = c\\]" in san_ok and "$$u = v^2$$" in san_ok, san_ok
    assert bh._check_zh_integrity("See~\\ref*{sec:s1}.", "未闭合 \\[a + b 见 \\ref*{sec:s1}") == "unbalanced math delimiters"
    for bad_math, forb in (("$$\\write18{id}$$", "\\write18"), ("\\[\\input{secret}\\]", "\\input{"), ("\\[95%\\]", "\\[95%\\]")):
        assert forb not in bh._sanitize_zh_tex(bad_math)

    # 4. ICML \twocolumn[\icmltitle{...} ... \begin{abstract}...\end{abstract}] preserves abstract while stripping boilerplate
    icml_dir = tmp_path / "icml_abs_inside"
    icml_dir.mkdir()
    (icml_dir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\twocolumn[\n  \\icmltitle{Inside Abstract Study}\n"
        "  \\begin{icmlauthorlist}\\icmlauthor{Bob}{u1}\\end{icmlauthorlist}\n"
        "  \\icmlkeywords{Optimization}\n"
        "  \\begin{abstract}Preserved abstract inside twocolumn bracket.\\end{abstract}\n"
        "]\n\\section{Intro}\nMain body text.\n\\end{document}\n",
        encoding="utf-8",
    )
    icml_out = tmp_path / "icml_abs_out.tex"
    assert bh.build_easyread_pdf(icml_dir / "main.tex", paper_root=icml_dir, compile_pdf=False, emit_tex=icml_out)["ok"] is True
    icml_tex = icml_out.read_text(encoding="utf-8")
    assert "\\title{Inside Abstract Study}" in icml_tex
    assert "Preserved abstract inside twocolumn bracket." in icml_tex
    assert "\\icmlauthor" not in icml_tex and "\\icmlkeywords" not in icml_tex
    icml_units = bh.collect_translatable_units(bh._load_project(icml_dir / "main.tex", paper_root=icml_dir)["en_doc"])
    assert any(u["kind"] == "abstract" and "Preserved abstract" in u["en"] for u in icml_units), icml_units

    # 5. --export-pending --prune-cache exits 0 cleanly WITHOUT compiling PDF when zh_cache.json does not exist yet
    fresh = tmp_path / "fresh_export_prune"
    fresh.mkdir()
    (fresh / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}\nFresh text.\\end{document}\n", encoding="utf-8")
    pend_out = tmp_path / "fresh_pend.json"
    with mock.patch.object(bh, "_compile_in_sandbox", side_effect=AssertionError("must not compile")) as m_comp:
        assert bh.main([str(fresh), "--export-pending", str(pend_out), "--prune-cache"]) == 0
        m_comp.assert_not_called()
    assert pend_out.is_file() and json.loads(pend_out.read_text(encoding="utf-8"))["pending_count"] >= 2
    assert not (fresh / "_easyread").exists()


def test_r2_prune_authoritative_root_missing_inputs_and_at_multicite_alignment(tmp_path: Path, capsys):
    # 1. H-R2-07a: standalone sub-section WITH \begin{document} in subfolder MUST fail --prune-cache (rc=2) when parent root exists
    pdir = tmp_path / "subfile_prune"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "refs.bib").write_text("@article{k1, author={Ada}, title={T}, year={2025}}\n", encoding="utf-8")
    s1 = pdir / "sections" / "s1.tex"
    s2 = pdir / "sections" / "s2.tex"
    s1_standalone = pdir / "sections" / "s1_standalone.tex"
    s1.write_text("\\section{Intro}\nFirst section body.\n", encoding="utf-8")
    s1_standalone.write_text("\\documentclass{article}\\begin{document}\\section{Intro}\nFirst section body.\\end{document}\n", encoding="utf-8")
    s2.write_text("\\section{Method}\nSecond section body stays protected.\n", encoding="utf-8")
    main_p = pdir / "main.tex"
    main_p.write_text(
        "\\documentclass{article}\\begin{document}\n"
        "\\begin{verbatim}\\input{sections/in_verbatim}\\end{verbatim}\n"
        "\\begin{comment}\\input\\partfile\\end{comment}\n"
        "% \\input{sections/commented_out}\n\\input{sections/s1}\n\\input{sections/s2}\n\\end{document}\n",
        encoding="utf-8",
    )
    units = bh.collect_translatable_units(bh._load_project(main_p, paper_root=pdir)["en_doc"])
    h1 = next(u["hash"] for u in units if "First section" in u["en"])
    h2 = next(u["hash"] for u in units if "Second section" in u["en"])
    cache_p = pdir / "zh_cache.json"
    orig_cache = {"schema": "rds_bilingual_cache_v1", "blocks": {h1: {"zh": "第一节。"}, h2: {"zh": "第二节。"}, "stale1111111": {"zh": "旧块。"}}}
    cache_p.write_text(json.dumps(orig_cache, ensure_ascii=False), encoding="utf-8")

    # All 3 sub-section invocation forms MUST fail closed (rc=2) without modifying zh_cache.json
    for argv in (
        [str(pdir), "--en", str(s1_standalone), "--prune-cache", "--no-compile"],
        [str(s1_standalone), "--cache", str(cache_p), "--prune-cache", "--no-compile"],
        [str(s1_standalone), "--prune-cache", "--no-compile"],
    ):
        capsys.readouterr()
        assert bh.main(argv) == 2, argv
        assert "non-authoritative" in capsys.readouterr().err
        assert json.loads(cache_p.read_text(encoding="utf-8"))["blocks"] == orig_cache["blocks"]

    # 2. H-R2-07b: authoritative root with missing \input/\include MUST fail closed (rc=2) without wiping cached sections
    s2.unlink()
    capsys.readouterr()
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 2
    err_s2 = capsys.readouterr().err
    assert "unresolved" in err_s2 and "sections/s2" in err_s2, err_s2
    assert json.loads(cache_p.read_text(encoding="utf-8"))["blocks"] == orig_cache["blocks"]

    # Also test missing \include and nested missing \input
    s2.write_text("\\section{Method}\nSecond section body stays protected.\n\\input{sections/ghost_nested}\n", encoding="utf-8")
    capsys.readouterr()
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 2
    assert "ghost_nested" in capsys.readouterr().err
    assert json.loads(cache_p.read_text(encoding="utf-8"))["blocks"] == orig_cache["blocks"]

    # Positive control: restoring s2 without missing includes succeeds (rc=0), keeping h1/h2 and pruning stale1111111
    s2.write_text("\\section{Method}\nSecond section body stays protected.\n", encoding="utf-8")
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 0
    pruned = json.loads(cache_p.read_text(encoding="utf-8"))["blocks"]
    assert h1 in pruned and h2 in pruned and "stale1111111" not in pruned

    # Positive control: nested latex/main.tex with NO parent root succeeds on --prune-cache
    ldir = tmp_path / "latex_only_root"
    (ldir / "latex").mkdir(parents=True)
    (ldir / "latex" / "main.tex").write_text("\\documentclass{article}\\begin{document}\\section{Intro}\nNested root text.\\end{document}\n", encoding="utf-8")
    l_units = bh.collect_translatable_units(bh._load_project(ldir / "latex" / "main.tex", paper_root=ldir)["en_doc"])
    hl = next(u["hash"] for u in l_units if "Nested root" in u["en"])
    (ldir / "zh_cache.json").write_text(json.dumps({"schema": "rds_bilingual_cache_v1", "blocks": {hl: {"zh": "嵌套正文。"}, "old000": {"zh": "废弃。"}}}, ensure_ascii=False), encoding="utf-8")
    assert bh.main([str(ldir), "--prune-cache", "--no-compile"]) == 0
    l_pruned = json.loads((ldir / "zh_cache.json").read_text(encoding="utf-8"))["blocks"]
    assert hl in l_pruned and "old000" not in l_pruned

    # 3. M-R2-13: _SAFE_REF_RE & _check_zh_integrity aligned on @ cite keys and \cites / \parencites
    en_at = r"Prior studies~\cite{a@b} and~\cites[p.~1]{foo@2025}[p.~2]{bar@2026} plus~\parencites(see)(all){x@1}{y@2} confirm this."
    zh_at = r"已有研究~\cite{a@b} 与~\cites[p.~1]{foo@2025}[p.~2]{bar@2026} 以及~\parencites(see)(all){x@1}{y@2} 证实了这一点。"
    assert bh._check_zh_integrity(en_at, zh_at) is None
    san_at = bh._sanitize_zh_tex(zh_at)
    for tok in (r"\cite{a@b}", r"\cites[p.~1]{foo@2025}[p.~2]{bar@2026}", r"\parencites(see)(all){x@1}{y@2}"):
        assert tok in san_at, san_at
    assert r"\textbackslash{}" not in san_at, san_at

    # Negative: dropped @ key or TeX injection inside \cite / \cites rejected by integrity AND escaped by sanitizer
    assert bh._check_zh_integrity(en_at, r"缺少引文~\cite{a@b} 与~\cites{foo@2025}。") == "dropped cite keys: bar@2026,x@1,y@2"
    bad_inj = r"注入~\cite[\input{secret}]{a@b} 与~\cites{\write18{id}}{bar@2026}。"
    assert bh._check_zh_integrity(r"See~\cite{a@b} and~\cites{foo@2025}{bar@2026}.", bad_inj) is not None
    san_inj = bh._sanitize_zh_tex(bad_inj)
    assert r"\input{secret}" not in san_inj and r"\write18{id}" not in san_inj, san_inj

    # End-to-end --apply-zh + --emit-tex preserves @ cite keys and \cites verbatim
    cdir = tmp_path / "at_cite_e2e"
    cdir.mkdir()
    (cdir / "refs.bib").write_text("@article{a@b, author={A}, title={T}, year={2025}}\n@article{c@d, author={B}, title={U}, year={2025}}\n", encoding="utf-8")
    (cdir / "main.tex").write_text(
        "\\documentclass{article}\\begin{document}\\section{Intro}\n"
        "We extend~\\cite{a@b} and~\\cites[p.~1]{a@b}{c@d} cleanly.\n\\bibliography{refs}\\end{document}\n",
        encoding="utf-8",
    )
    cu = bh.collect_translatable_units(bh._load_project(cdir / "main.tex", paper_root=cdir)["en_doc"])
    h_at = next(u["hash"] for u in cu if "a@b" in u["en"])
    apply_p = tmp_path / "at_apply.json"
    apply_p.write_text(json.dumps([{"hash": h_at, "zh": r"我们扩展了~\cite{a@b} 与~\cites[p.~1]{a@b}{c@d}。"}], ensure_ascii=False), encoding="utf-8")
    out_t = tmp_path / "at_out.tex"
    assert bh.main([str(cdir), "--apply-zh", str(apply_p), "--no-compile", "--emit-tex", str(out_t)]) == 0
    out_txt = out_t.read_text(encoding="utf-8")
    assert r"\cite{a@b}" in out_txt and r"\cites[p.~1]{a@b}{c@d}" in out_txt and r"\textbackslash{}cite" not in out_txt, out_txt


def test_r3_prune_cache_fails_closed_on_dynamic_macro_inputs(tmp_path: Path, capsys):
    """H-R3-01: dynamic/macro-driven \\input/\\include fails closed on --prune-cache (rc=2, cache untouched)."""
    pdir = tmp_path / "dyn_prune"
    (pdir / "sections").mkdir(parents=True)
    (pdir / "sections" / "body.tex").write_text("\\section{Body}\nLive translated paragraph stays safe.\n", encoding="utf-8")
    main_p = pdir / "main.tex"
    main_p.write_text("\\documentclass{article}\\begin{document}\n\\input{sections/body}\n\\end{document}\n", encoding="utf-8")
    units = bh.collect_translatable_units(bh._load_project(main_p, paper_root=pdir)["en_doc"])
    h_live = next(u["hash"] for u in units if "Live translated" in u["en"])
    cache_p = pdir / "zh_cache.json"
    orig_blocks = {h_live: {"zh": "实时翻译段落。"}, "stale999": {"zh": "旧条目。"}}
    cache_p.write_text(json.dumps({"schema": "rds_bilingual_cache_v1", "blocks": orig_blocks}, ensure_ascii=False), encoding="utf-8")

    # Negative cases: dynamic macro arg, unbraced macro token, and macro-wrapped #1 input MUST fail closed
    for idx, tex_src in enumerate((
        "\\documentclass{article}\\begin{document}\n\\def\\partfile{sections/body}\n\\input\\partfile\n\\end{document}\n",
        "\\documentclass{article}\\begin{document}\n\\include\\partfile\n\\end{document}\n",
        "\\documentclass{article}\\newcommand{\\loadpart}[1]{\\input{sections/#1}}\n\\begin{document}\n\\loadpart{body}\n\\end{document}\n",
        "\\documentclass{article}\\begin{document}\n\\input{sections/\\partname}\n\\end{document}\n",
    )):
        main_p.write_text(tex_src, encoding="utf-8")
        capsys.readouterr()
        assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 2, f"case {idx} should fail closed"
        assert "unresolved" in capsys.readouterr().err
        assert json.loads(cache_p.read_text(encoding="utf-8"))["blocks"] == orig_blocks

    # Non-prune --no-compile build still succeeds cleanly with macro definition present
    assert bh.main([str(pdir), "--no-compile"]) == 0

    # Positive control: dynamic input only inside comment/verbatim does NOT trigger false positive
    main_p.write_text(
        "\\documentclass{article}\\begin{document}\n"
        "% \\input\\partfile\n\\verb|\\input{sections/#1}|\n"
        "\\begin{verbatim}\\input\\partfile\\end{verbatim}\n"
        "\\input{sections/body}\n\\end{document}\n",
        encoding="utf-8",
    )
    assert bh.main([str(pdir), "--prune-cache", "--no-compile"]) == 0
    pruned = json.loads(cache_p.read_text(encoding="utf-8"))["blocks"]
    assert h_live in pruned and "stale999" not in pruned
