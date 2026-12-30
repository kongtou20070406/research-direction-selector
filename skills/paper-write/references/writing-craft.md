# Manuscript Writing Craft

Insight-led papers for zero-background readers. **Every claim must be supported; every number must earn its place.**

## 1. Core Principles & 4-Beat Outsider Convention

1. **Evidence integrity**: State what is known, where it fails, and the central question; separate contradictions from gaps.
2. **Inspectable reasoning**: Link observations/assumptions to claims via explicit inference (methods: operation & changed quantity; findings: decisive control; theory: assumptions & implication). Never write `motivates` as `supports`.
3. **Narrative economy**: Place data/proofs where they change what follows; tables hold grids; prose keeps conclusions & boundaries.
4. **4-Beat Outsider Funnel**: `1. Importance -> 2. Prior Landscape -> 3. Pain Point -> 4. What We Solve`. Never penalize it as "AI template"—cut empty throat-clearing (*"In recent years..."*) or zip-archive/lab-report dumps.

## 2. Academic Voice & L5->L1 Experience Contract

- **L5->L1 Generative Rhythm**: `L5` 4-Beat Funnel -> `L4` Insight Loop -> `L3` Entity Bridge + Concrete Closure (cut bare `This/It`, `Moreover,` stacks, hollow endings) -> `L2` Crisp `<=16w` Anchor + Burstiness (break 20–34w runs & `, demonstrating` tails) -> `L1` Concrete Subject + Active Verb (cut nominalization/passive stacks & `facilitates/leverages`).
- **Evidence-calibrated force**: Tension via counterexamples (no blog/lab logs, Q&A `<=1`, 20-num/100w readbacks). `HoloCadence-1D` is advisory.
- Plain verbs & field terms; cut jargon, antitheses, uncited `"commonly assumed"` claims. When a verified fact has a non-obvious consequence, state it explicitly and give the inference that licenses it.
- **Readable technical exposition**: Zero-forward-ref order (*Phenomenon -> Minimal Object -> Intuition -> Single-Claim Theorem -> Sketch -> Numerics*); split 3+ part theorems, keep Theorem headlines crisp (bounds in `Setup`/`Remark`, never 60w Abstract caveats or `(3)(b)(iii)`), define symbols at first use, use canonical terms (no coined metaphors or `\mathcal{U}_0`), ban run codenames.

## 3. Venues, Caliper & 3-Layer Abstraction

**2-paper venue caliper** (silent `blueprint.md`, `<=3y`; no copied phrasing): **ML** (ICML/NeurIPS/ICLR: gap -> controls) · **Vision** (CVPR/ECCV: failure -> diagnostics) · **Language** (ACL/EMNLP: validity, Limitations) · **Systems** (MLSys/OSDI: bottleneck -> cost) · **Science** (Nature/Science: consequence -> rivals).

| Section | 3-Layer Abstraction & Evidence Placement |
| --- | --- |
| **Title / Abstract** | Plain verbs (no `Beyond`/`Towards`, jargon). 4 outsider beats (0–3 nums); no math/constants/scheduling. |
| **Intro / Related** | Plain-verb 4-beat funnel (no premature math, checklist Qs, `\textbf{Method.}` bullets). Group Related by mechanism. |
| **Method** | Plain headings; variables, computation, assumptions; separate Inference/KV Caching subsection; no leaderboards. |
| **Experiments** | Insight Loop (`Principle -> Mechanism -> 1–2 Anchors -> Counterfactual -> Remark`, ~1–3 nums/100w); zero rebuttal tone, recitation, SHA-256. |
| **Limitations / Conclusion** | `Concluding Remarks and Open Problems` (synthesis + open problems—**never replays Abstract** or `Scope Boundaries` apologies; no floats in ACL Limitations). |
| **Appendix** | Proofs, full tables, seeds/hardware/protocol, controls, sweeps. |

## 4. Figures, Tables & Easy-Read ZH PDF

- **Figures**: One role (`motivation|mechanism|evidence|boundary|reference`); captions `<=120w` main / `<=60w` secondary (`<=3` parens), no `BEST`/`=Oracle`.
- **Audit vs. Prose**: 3-seed grids, `↑`/`↓`, `n`, 95% CIs, worst seeds in Tables/Appendix (1 question/table); prose gives conclusions & boundaries.
- **Easy-Read ZH PDF**: Sole EN `.tex` (`rds bilingual <dir>`); keep ML terms EN (`oracle`, `token`, `logits`, `KV cache`, `RoPE`).

## Calm Revision Discipline

- **Zero paperwork, exemplars & delete gate**: `<=30s` sign-off on native-language 1-sentence/para §1 beats; read 2 section-matched exemplars, pin an **Identity + Killing-Evidence Lock**, and **never silently delete sentences** (Keep/Relocate/Delete first).
- **Table-first remediation, Page-1 firewall & whole-paragraph rewrite**: Draft unconstrained, then A/B/C cuts (`Relocate -> Cut duplicates -> Merge setup -> Word-squeeze LAST`); evict defenses to §2/§4/Tables/Appendix; rewrite via `rds brief --paper`; single-section close-read; drop lone single-subsections & 1–3 word widow lines ([gates-and-freeze.md](gates-and-freeze.md)).
