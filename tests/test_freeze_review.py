"""freeze_review.py: both reviews dispatched, stamped with what was sent, and checked mechanically."""

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("freeze_review", ROOT / "skills/paper-write/scripts/freeze_review.py")
fr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fr)


def _draft(tmp_path: Path) -> Path:
    d = tmp_path / "draft"
    for sub, text in (("sections_en", "# Abstract\nWe show X.\n"), ("sections_zh", "# 摘要\n我们证明 X。\n")):
        (d / sub).mkdir(parents=True)
        (d / sub / "00_abstract.md").write_text(text, encoding="utf-8")
    return d


AUDIT_OK = {"verdict": "PASS", "findings": [], "items": [
    {"rule": "claim entailment", "scope": "sections_en/00_abstract.md sections_zh/00_abstract.md",
     "exact_quote": "We show X.", "evidence_ref": "ledger row 1", "verdict": "PASS"}]}
EDIT_OK = {"verdict": "PASS", "summary": "fine", "findings": []}


def _runner(replies: dict, calls: list):
    def run(prompt, model, cwd, out, effort, timeout):
        calls.append((model, prompt))
        r = replies[model]
        return r if isinstance(r, str) else "```json\n" + json.dumps(r) + "\n```"
    return run


def test_both_pass_and_hash_is_stamped_by_the_script(tmp_path):
    calls = []
    problems = fr.run(_draft(tmp_path), "d" * 64, tmp_path / "out", runner=_runner(
        {fr.AUDITOR: AUDIT_OK, fr.EDITOR: EDIT_OK}, calls), retry_delay=0)
    assert problems == []
    audit = json.loads((tmp_path / "out/audit.json").read_text(encoding="utf-8"))
    assert audit["manuscript_sha256"] == "d" * 64 and audit["auditor"] == fr.AUDITOR
    assert {m for m, _ in calls} == {fr.AUDITOR, fr.EDITOR}
    assert all("We show X." in p for _, p in calls)  # reviewers read the drafts, not a summary


def test_editorial_revise_blocks(tmp_path):
    problems = fr.run(_draft(tmp_path), "d" * 64, tmp_path / "out", runner=_runner(
        {fr.AUDITOR: AUDIT_OK, fr.EDITOR: {**EDIT_OK, "verdict": "REVISE"}}, []), retry_delay=0)
    assert any("editorial" in p and "REVISE" in p for p in problems)


def test_open_major_finding_with_pass_blocks(tmp_path):
    bad = {**AUDIT_OK, "findings": [{"id": "F1", "severity": "major", "type": "unsupported_claim",
                                      "status": "unresolved", "evidence": "x", "countercheck": "y",
                                      "resolution": "z"}]}
    problems = fr.run(_draft(tmp_path), "d" * 64, tmp_path / "out", runner=_runner(
        {fr.AUDITOR: bad, fr.EDITOR: EDIT_OK}, []), retry_delay=0)
    assert any("open major finding" in p for p in problems)
    brief = (tmp_path / "out/lead_action_brief.md").read_text(encoding="utf-8")
    assert "| F1 | — | unsupported_claim | x | z |" in brief


def test_unparseable_reply_is_retried_once_then_blocks(tmp_path):
    calls = []
    problems = fr.run(_draft(tmp_path), "d" * 64, tmp_path / "out", runner=_runner(
        {fr.AUDITOR: "sorry, no json", fr.EDITOR: EDIT_OK}, calls), retry_delay=0)
    assert sum(m == fr.AUDITOR for m, _ in calls) == 2
    assert any("no parseable JSON" in p for p in problems)
    assert (tmp_path / "out/lead_action_brief.md").is_file()


def test_dry_run_calls_no_model(tmp_path):
    calls = []
    assert fr.run(_draft(tmp_path), "d" * 64, tmp_path / "out", runner=_runner({}, calls), dry_run=True) == []
    assert calls == [] and (tmp_path / "out/prompt_audit.md").is_file()
    assert not (tmp_path / "out/lead_action_brief.md").exists()
    for name in ("audit", "editorial"):
        prompt_text = (tmp_path / f"out/prompt_{name}.md").read_text(encoding="utf-8")
        assert all(phrase in prompt_text for phrase in (
            "numeric scores", "accept/reject slogans", "rewrite manuscript prose", "structured facts only"
        ))
    prompt = (tmp_path / "out/prompt_audit.md").read_text(encoding="utf-8")
    for field in ("affirmative_core", "regime_boundary", "math_counterexample", "number_mismatch",
                  "missing_control", "lean_mismatch", "scope_caveat", "must be minor and advisory",
                  "never block PASS or request apologetic disclaimers in the Abstract or Introduction"):
        assert field in prompt
    ed_prompt = (tmp_path / "out/prompt_editorial.md").read_text(encoding="utf-8")
    for phrase in ("audit-scar buildup", "locally archived", "asymmetric cost disclosure", "undersold_claim"):
        assert phrase in ed_prompt
    # Default AUDIT_TASK example uses .tex; Markdown drafts swap cleanly to .md.
    assert "sections_en/03_method.tex" in fr.AUDIT_TASK
    assert "sections_en/03_method.md" in prompt


def test_lineage_independence_check_and_rereview_lock(tmp_path, monkeypatch):
    prof = tmp_path / "prof.json"
    prof.write_text(json.dumps({"models": {"lead": "gemini-2.5-pro"}}), encoding="utf-8")
    monkeypatch.setenv("RDS_PROFILE", str(prof))
    fr.rds_profile._load_cached.cache_clear()

    # Same-lineage auditor blocked when --require-cross-lineage is set without fallback
    same_probs = fr.run(
        _draft(tmp_path), "d" * 64, tmp_path / "out_same",
        auditor="gemini-2.5-flash", editor="gpt-4.1",
        require_cross_lineage=True, dry_run=True,
    )
    assert any("shares vendor lineage" in p for p in same_probs)

    # Distinct lineage passes and stamps cross-lineage onto audit.json
    calls = []
    d2 = _draft(tmp_path / "d2")
    ok_probs = fr.run(
        d2, "e" * 64, tmp_path / "out_cross",
        auditor="gpt-4.1", editor="gpt-4.1-mini",
        require_cross_lineage=True,
        runner=_runner({"gpt-4.1": AUDIT_OK, "gpt-4.1-mini": EDIT_OK}, calls),
        retry_delay=0,
    )
    assert ok_probs == []
    stamped = json.loads((tmp_path / "out_cross/audit.json").read_text(encoding="utf-8"))
    assert stamped["auditor_lineage"] == "openai-gpt" and stamped["independence_level"] == "cross-lineage"

    # Re-review attempting to switch auditor lineage from openai-gpt -> anthropic-claude is blocked (anti-shopping)
    shop_probs = fr.run(
        d2, "e" * 64, tmp_path / "out_shop",
        prior_audit=tmp_path / "out_cross/audit.json",
        auditor="claude-sonnet-4-5", editor="gpt-4.1-mini", dry_run=True,
    )
    assert any("Reviewer lineage changed across re-review" in p for p in shop_probs)


def test_tex_default_digest_and_dict_table_bindings(tmp_path):
    paper = tmp_path / "tex_paper"
    for sub, body in (("sections_en", "\\section{Abstract}\nScore is 0.85.\n"), ("sections_zh", "\\section{摘要}\n得分为0.85。\n")):
        (paper / sub).mkdir(parents=True)
        (paper / sub / "00_abstract.tex").write_text(body, encoding="utf-8")
    bindings = tmp_path / "bindings.json"
    bindings.write_text(
        json.dumps({
            "bindings": [{"file": "sections_en/00_abstract.tex", "display": "0.85", "ledger": "r.json", "key": "acc"}],
            "tab1": {"source": "r.json", "sha256": "a" * 64, "rows": {"Ours": {"acc": "0.85"}}},
        }),
        encoding="utf-8",
    )
    out = tmp_path / "out_tex"
    assert fr.run(paper, None, out, bindings=bindings, dry_run=True) == []
    prompt = (out / "prompt_audit.md").read_text(encoding="utf-8")
    assert "sections_en/03_method.tex" in prompt
    assert "Auto-table ledger bindings" in (out / "brief.md").read_text(encoding="utf-8")
