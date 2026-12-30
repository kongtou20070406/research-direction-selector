# Scientific Paper Storytelling Playbook (Primary-Source Craft)

On-demand playbook for turning raw experimental logs, ablations, and theorem memos into a clear, memorable scientific narrative. Grounded in eight primary-source exposition frameworks plus empirical semantic-graph analysis across seven venues (`pre-llm-specimens.md`).

## 1. Eight Primary-Source Narrative Anchors

| Source | Core Narrative Principle | AI Failure Mode Cured |
| --- | --- | --- |
| **Uri Alon** (*Molecular Cell*, 2009) | **Separate the `Cloud` from the `A -> C` story**: research meanders (`A -> dead ends -> patches -> C`), but the paper reconstructs the shortest direct path from shared background `A` to insight `C`. | Dumping chronological lab logs, defensive patches, and dead branches into main text. |
| **Mensh & Kording** (*PLOS Comput. Biol.*, 2017) | **One Central Contribution (Rule 1) + Fractal `C-C-C` (`Context -> Content -> Conclusion`, Rule 3)** across paper, section, and paragraph; prune or demote non-central positive results. | Kitchen-sink papers pushing 8–12 parallel claims; paragraphs stating facts without answering *"So what?"* |
| **Joshua Schimel** (*Writing Science*, 2012) | **`ABT` (`And -> But -> Therefore`) tension engine**: establish shared ground (`And`), strike one concrete contradiction/bottleneck (`But`), and derive the resolution (`Therefore`)—never `And -> And -> And` (`AAA`). | Inventory abstracts and Beat-4 semicolon shopping lists (*"We prove A; furthermore B; additionally C"*). |
| **Simon Peyton Jones** (MSR) | **Whiteboard intuition first + Single Running Example**: convey one reusable insight ("ping") over coffee before formalism, threading **one** concrete toy example through problem, mechanism, and formalism. | Dropping abstract general-dimension notation in §2 and switching toy setups every section. |
| **Bill Freeman** (MIT) & **Devi Parikh** | **Talk-First ordering + 3-Minute Figure-Spine Skim**: reviewers form their verdict by the end of §1; align on a coarse bulleted story skeleton first, and make `Title + Abstract + Fig 1 + Headings + Table 1` tell 80% standalone. | One-shot 12-page `.tex` dumps; cramming 3 unrelated theorems into Figure 1; hollow *"Future Work"* endings. |
| **Gopen & Swan** (*American Scientist*, 1990) | **Topic Position (familiar link at sentence start) -> Stress Position (highest-impact new claim at sentence end)**. | Opening sentences with `Moreover,` or undefined nouns and burying key findings before `, demonstrating effectiveness` tails. |
| **Paul Halmos** (1970) & **Terence Tao** | **No *ab nihilo* definitions + Special-Case Ladder + Proof Roadmap**: work out $n=1$ or $\mathbb{R}^2$ before general spaces, test sharpness by dropping hypotheses, and state the 1-sentence proof strategy before algebra. | Monolithic multi-part theorems before intuition; 20-line unguided algebra walls hiding the one clever step. |
| **Lipton & Steinhardt** (2019) & **Olah & Carter** (*Distill*, 2017) | **Explanation vs. Speculation + Anti-Mathiness + Interpretive Labor**: separate tested causal explanations from labeled hypotheses (`We hypothesize`), never dress simple ideas in decorative notation, and absorb complexity for the reader. | Inline `$...$` smoke screens ("mathiness") and unverified intuitions stated as proven mechanisms. |

## 2. Six Executable Moves Before Drafting `.tex`

1. **Pick ONE Opening Foil (never open with generic *"In recent years"* or `AAA` reporting)**:
   - *Paradox Foil* (ResNet): adding capacity should at least match the shallower model via identity, **but** training error rises.
   - *Wrong-Yardstick Foil* (FlashAttention): approximations cut FLOPs, **but** miss wall-clock speedup because HBM–SRAM IO dominates.
   - *Misattribution Foil* (ConvNeXt / ViT): gains credited to module A actually come from inductive bias B under matched recipes.
   - *Folklore-Collapse Foil* (Weiss / Hahn): textbook guarantees hold under infinite precision or memory-erasing global contraction, **but** break under realistic finite-precision / long-memory constraints.
2. **Thread ONE Running Toy Example & Climb the Special-Case Ladder (`n = 1 -> n = 2 -> general n`)**:
   - Introduce **one** hand-calculable object at the end of §1 or start of §2 (e.g., a 2-token scalar recursion, a $2 \times 2$ non-normal matrix, or a 3-pixel step edge) and reuse that **exact** object to show (i) where prior methods fail, (ii) how your operator/coordinates resolve it, and (iii) why the theorem's critical threshold is tight.
   - For broad unifying frameworks, explain outsider intuition without cliché metaphors by bridging two concrete domains and climbing familiar low-order instances ($n=1$ classical case $\to n=2$ concrete milestone $\to$ general-$n$ structural transfer).
3. **Lead Every Non-Trivial Theorem or Design Move with Its `1-Sentence Key Trick`**:
   - Before derivations, state *why naive calculation stalls* and *which bridge unlocks it* (e.g., *"Direct differentiation hits combinatorial sums; rewriting the exponent as a single KL divergence locks the unique peak via $D_{\mathrm{KL}} \ge 0$ without calculus"*).
4. **Pass the 3-Minute Reviewer Skim Test**:
   - Mask everything except `Title`, `Abstract`, `Figure 1 + Caption` (1 figure = 1 central visual claim), `Section/Subsection Headings` (mechanism/finding phrases, never vague `More Analysis`), `Table 1`, and `Conclusion S1–S2`. Verify those six pieces form a closed, symbol-free `ABT` story.
5. **Execute Fractal `C-C-C` & `Topic -> Stress` Closure in Every Paragraph**:
   - Open from an established entity (`Topic Position`), advance one step (`Content`), and place the decisive contrast, bound, or boundary in the final words before the period (`Stress Position`)—deleting parenthetical disclaimers and participial commentary tails.
6. **Structure Experiments as an Inquiry Loop, Not a Table Announcer (*ViT^3* / *Khandelwal*)**:
   - Order subsections by the reader's natural skepticism: (1) Does the core effect hold under matched budgets? (2) Does a counterfactual control rule out the simplest rival explanation? (3) Where does the predicted failure boundary appear in practice?
