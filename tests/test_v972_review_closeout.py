"""v9.7.2 tests: Dual-Read Theory Note archive audit & skill router subroute exclusions (PR #551 trimmed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _p in (ROOT / "scripts", ROOT / "skills" / "paper-write" / "scripts"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def test_v972_closeout_and_exemplar_docs_codified() -> None:
    gf = (ROOT / "skills" / "paper-write" / "references" / "gates-and-freeze.md").read_text(encoding="utf-8-sig")
    wc = (ROOT / "skills" / "paper-write" / "references" / "writing-craft.md").read_text(encoding="utf-8-sig")
    mg = (ROOT / "skills" / "paper-write" / "references" / "method-story-guide.md").read_text(encoding="utf-8-sig")
    assert "Review-to-Probe Closeout Protocol" in gf
    assert "check existing tables/controls first" in gf.lower()
    assert "2 section-matched exemplars" in wc.lower()
    assert "identity + killing-evidence lock" in wc.lower()
    assert "a/b/c page-limit cut options" in mg.lower()


def test_skill_system_audit_fixes(tmp_path: Path) -> None:
    import skill_router

    sdir = tmp_path / "skills" / "demo"
    sdir.mkdir(parents=True)
    (sdir / "triggers.json").write_text(
        json.dumps({
            "keywords": ["demo-topic"],
            "subroutes": [{
                "id": "sub1", "label": "sub", "keywords": ["sub-key"], "exclude": ["skip-sub"],
                "ref": "SKILL.md", "then": "run sub",
            }],
        }),
        encoding="utf-8",
    )
    h_pos = skill_router.match_skills("demo-topic with sub-key", skills_dir=tmp_path / "skills")
    assert h_pos and [s["id"] for s in h_pos[0]["subroutes"]] == ["sub1"]
    h_exc = skill_router.match_skills("demo-topic with sub-key and skip-sub", skills_dir=tmp_path / "skills")
    assert h_exc and h_exc[0]["subroutes"] == []

    assert not any(h["skill"] == "research-gate" for h in skill_router.match_skills("帮我解开这个压缩包里的照片"))
    rg_trig = json.loads((ROOT / "skills" / "research-gate" / "triggers.json").read_text(encoding="utf-8-sig"))
    ho = next(s for s in rg_trig["subroutes"] if s["id"] == "handoff")
    assert "4-column" in ho["then"] and "5-part" not in ho["then"]

    fig_sk = (ROOT / "skills" / "paper-figure-craft" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "citing prose" in fig_sk and "--tex-root" in fig_sk

    pw_sk = (ROOT / "skills" / "paper-write" / "SKILL.md").read_text(encoding="utf-8-sig")
    assert "--scored" in pw_sk and "method & structure hold" in pw_sk
