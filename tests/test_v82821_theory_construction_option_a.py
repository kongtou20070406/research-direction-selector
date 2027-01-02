"""Tests for v8.28.21 Option A: progressive-disclosure theory construction ref, primary taste anchors, and isolated subroute."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
SCRIPTS = ROOT / "scripts"
for _p in (str(SCRIPTS), str(ROOT / "tests" / "helpers")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import routes_check as check_routes  # noqa: E402
from rds.memory import taste as rds_taste  # noqa: E402  # noqa: E402
import skill_router  # noqa: E402


def test_scientific_taste_theory_anchors_and_clinical_core_budget() -> None:
    taste_path = ROOT / "skills" / "research-gate" / "references" / "scientific-taste.md"
    text = taste_path.read_text(encoding="utf-8-sig")

    # Compact Clinical Core must remain strictly <= 1,380 UTF-8 bytes
    compact = rds_taste.build_taste_block(compact=True, anchor_limit=0)
    assert len(compact.encode("utf-8")) <= 1380

    # All 4 new primary-source theory anchors parse cleanly with exact count and single-quote format
    expected_authors = ("Imre Lakatos", "John von Neumann", "Vladimir I. Arnold", "William P. Thurston")
    quotes = rds_taste.parse_aphorisms(text)
    theory_quotes = [q for q in quotes if q["section"] == "5. Theory Construction & Anti-Degeneration"]
    assert Counter(q["author"] for q in theory_quotes) == Counter(expected_authors)

    # Raw Section 5 Markdown bullets must each hold exactly one verbatim italicized quote (no `"* / *"`)
    sec5 = text.split("## 5. Theory Construction & Anti-Degeneration", 1)[1].split("\n## ", 1)[0].strip()
    sec5_bullets = [ln.strip() for ln in sec5.splitlines() if ln.strip().startswith("- **")]
    assert len(sec5_bullets) == len(expected_authors)
    for bullet in sec5_bullets:
        assert '"* / *"' not in bullet and '" / "' not in bullet
        assert bullet.count('*"') == 1 and bullet.count('"*') == 1


def test_theory_construction_ref_budgets_anchor_and_correctness() -> None:
    sdir = ROOT / "skills" / "research-gate"
    ref_path = sdir / "references" / "theory-construction.md"
    assert ref_path.is_file()
    text = ref_path.read_text(encoding="utf-8-sig")
    assert len(text.splitlines()) <= 55
    assert "What this does NOT prove" in text
    # Lakatos lemma-incorporation logical direction (never "fold its negation")
    assert "fold its negation" not in text.lower()
    assert "Identify the failed lemma" in text
    # Research-gate SKILL.md stays under strict 3,584B raw-byte & UTF-8 cap and links Theory ref
    skill_path = sdir / "SKILL.md"
    skill_raw = skill_path.read_bytes()
    assert len(skill_raw) <= 3_584
    skill_txt = skill_raw.decode("utf-8-sig")
    assert len(skill_txt.encode("utf-8")) <= 3_584
    assert "[Theory](references/theory-construction.md)" in skill_txt
    # Subroute anchor resolves unambiguously
    trig = json.loads((sdir / "triggers.json").read_text(encoding="utf-8-sig"))
    assert check_routes.validate_trigger_subroutes(sdir, sdir / "triggers.json", trig) == []
    sr = next(s for s in trig["subroutes"] if s["id"] == "theory")
    assert sr["require_skill"] is True
    assert len(sr["then"].encode("utf-8")) <= 221
    assert "--" not in sr["ref"]


def test_theory_subroute_positive_and_adversarial_non_collision() -> None:
    skills_dir = ROOT / "skills"

    # Positive: research-gate intent + theory construction intent activates `theory` subroute
    pos_prompts = (
        "帮我立项推演这套新的数学理论，先做最小反例再定判错线",
        "Vet this proposal: construct a new mathematical theory for recurrent bounds with falsifiable counterexamples.",
        "用强推论做一次理论构造路线攻关，检查隐藏假设",
    )
    for prompt in pos_prompts:
        hits = skill_router.match_skills(prompt, skills_dir=skills_dir, max_skills=4)
        rg = next((h for h in hits if h["skill"] == "research-gate"), None)
        assert rg is not None, f"Expected research-gate on {prompt!r}"
        sub_ids = [sr["id"] for sr in rg["subroutes"]]
        assert "theory" in sub_ids, f"Expected theory subroute on {prompt!r}, got {sub_ids}"

    # Negative: Astra adversarial counterexamples (including prompts that literally match
    # `theory` subroute keywords!) MUST NEVER trigger `theory` subroute nor hijack other skills
    non_theory_prompts = (
        ("请润色论文中建立理论框架的段落", False),
        ("Develop a theory section for our paper", False),
        ("Please proofread the theory construction section.", False),
        ("用 LaTeX 排版定理的形式化证明", False),
        ("What does dual pricing mean?", False),
        ("画一张建立理论框架的流程图", False),
        ("我不想建立新理论框架", False),
        ("起草论文理论部分和定理叙述", False),
        ("帮我读懂这篇论文中定理的反例", True),  # existing top-level `反例` may match research-gate, never `theory`
    )
    # Directly verify our negative probes DO match `theory` subroute regexes on their own,
    # proving `require_skill: true` is actively enforcing isolation.
    trig = json.loads((skills_dir / "research-gate" / "triggers.json").read_text(encoding="utf-8-sig"))
    theory_sr = next(sr for sr in trig["subroutes"] if sr["id"] == "theory")
    for active_probe in ("请润色论文中建立理论框架的段落", "画一张建立理论框架的流程图", "Please proofread the theory construction section."):
        assert skill_router.match_trigger_patterns(theory_sr["keywords"], active_probe), active_probe

    for prompt, allow_rg in non_theory_prompts:
        hits = skill_router.match_skills(prompt, skills_dir=skills_dir, max_skills=4)
        rg = next((h for h in hits if h["skill"] == "research-gate"), None)
        if not allow_rg:
            assert rg is None, f"research-gate hijacked {prompt!r}: matched={rg['matched']}, subroutes={rg['subroutes']}"
        elif rg is not None:
            sub_ids = [sr["id"] for sr in rg["subroutes"]]
            assert "theory" not in sub_ids, f"theory subroute false-fired on {prompt!r}"
