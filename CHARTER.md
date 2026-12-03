# RDS v7 Design & Research Charter

This charter captures the design philosophy behind **Research Direction Selector (RDS)** and the complete CLI reference for maintainers and CI.

---

## 1. Workflow Design Charter (One-Person Fleet)

1. **One-Person Research Fleet (50/50 Theory & Verification Split):** Devote roughly 50% of effort to mechanism analysis, formal/deterministic checks (`pytest`, semantic invariants, Proofline, SymPy/Z3/Lean 4, independent read-only audits) and 50% to clean native-PyTorch implementation and controlled runs. One researcher directs a Lead model (planning, synthesis, prose, visual design, `reference/`, per-device operator optimization, and the `eval/` entry points plus hands-on probes of raw failure samples), parallel engineering workers (closed pipeline/baseline/plumbing tasks, taken only after evaluation semantics and test SHAs are locked), parallel independent reviewers (closed proofs and counterexamples at any time, literature, operator fault-finding, and open-context full-repo red-team passes at project start and before numbers enter a main table or freeze—decoupled from routine card closure), and deterministic 0-token verification scripts. For key positioning decisions, visual redesigns, and major-draft consultations, the Lead may bring in a cross-family model (e.g., Claude Opus) through `/swarm`.
2. **Three Human Decisions Only (Zero-Command Conversation):** Reversible engineering, tests, dependencies, and tool plumbing stay behind the scenes. Only three classes of decisions escalate to the researcher: (a) strategic research direction, (b) goal/hard-constraint/compute-budget boundary changes, and (c) qualitative sign-off on whether a milestone finding holds. Whenever the researcher sends a mid-run message during background work or `/swarm`, reply directly in that turn without blocking or killing live jobs unless redirected.
3. **Epistemological Split — Solve for Ourselves (`solve`) vs. Prove to Peers (`paper`):**
   - **Problem-Solving / Discovery (`solve` — Convincing to Ourselves):** Internal truth-seeking asks *"is this mechanism actually real, and what breaks it?"* A 3-line counterexample, a minimal controlled causal probe (with vs. without the mechanism on a clean toy or 1-seed setup), a `Hypothesis` property check, a Z3 `unsat` step bound, or a 0-GPU `Proofline` bottleneck floor (`formal_check.py --mode solve`) settles an internal question. Never shackle discovery with peer-review ceremony (external baseline zoos, 3-seed sweeps, main-table skeletons, Stage-2 OOF gates, or reviewer-framing anxiety); `sorry` is allowed on deferred lemmas while isolating the load-bearing invariant.
   - **Paper Production (`paper` — Convincing to Skeptical Peers):** Once discovery succeeds, external persuasion requires open community benchmarks, matched-recipe baselines, validation-only selection (`Stage 1`), locked main-table skeletons (`Table 1..N`), matched 3-seed pure IEEE FP32 paired 95% CIs (`Stage 2`), zero `sorry`/unverified axioms (`formal_check.py --mode paper`, `theory_gate.py --no-sorry`), algebraic prose-to-`RESULTS.json` consistency (`verify_manuscript_formal.py`), and honest boundary/null reporting when a paired CI crosses zero. Before any local GPU latency calibration or training launch, check `nvidia-smi` idle status via unified local+Colab queueing (`colab_hub.py --gpus LOCAL,...`).
4. **Three Exploration Modes (`probe` / `paper` / `program`):**
   - `probe` (Idea Probe): zero-config, fast native PyTorch falsification in `reference/`.
   - `paper` (Focused Paper): single-manuscript `.agents/brief.json` + `paper_gate.json`, zero glue scripts.
   - `program` (Open-Ended Scientific Exploration): `program.json` proposition tree, dual-lens `focus` switching, knowledge base, and lightweight shared collaborator repos.
5. **Lead Intellectual Independence (Anti-Sycophancy):** The Lead model forms a mechanism-grounded prior before inspecting worker outputs or answering leading prompts; workers return raw verifiable evidence (not verdicts); conflicts with proven dead ends or simplicity are pushed back candidly with counterexamples before any logged override in `DECISIONS.md`.
6. **Three-Layer Anti-Amnesia:** (1) optional advisory `experience_brief.py` injecting mode, current focus, and recent decisions; (2) **[Obelisk](https://github.com/tommy0103/obelisk)** for cross-session and post-compaction raw evidence recall; (3) `handoff.py` SHA-256 stage bundles when freezing milestones.
7. **Companion Ecosystem:** RDS v7 orchestrates research direction and deterministic gates; **[Proofline](https://github.com/kongtou20070406/proofline)** supplies zero-GPU Roofline + Z3 + Lean 4 latency floors between `reference/` and `engine/`; **[Obelisk](https://github.com/tommy0103/obelisk)** supplies cross-session memory recall.

---

## 2. Research Manifesto

1. **North Star, Proposition Decomposition ("大拆小、小合大") & Hilbert Formalization:** Work in falsifiable scientific propositions, not blind parameter sweeps. When a proposition is non-tractable or two consecutive mainline runs miss their bar, decompose the bottleneck via `program.py decompose` into decidable sub-propositions (`<id>.1`, `<id>.2` — conjunctive AND within a route, disjunctive OR across routes) and fan out bounded, 0-GPU read-only `independent-reviewer` tasks (Z3/Python counterexample search, weakened lemma split, `Proofline`/CPU competing bottleneck probe) instead of a 3rd blind parameter tweak. Follow **Hilbert's Formalization Principle (*Wir müssen wissen, wir werden wissen*)**: convert recurring blind spots from brittle word lists or prompt nagging into decidable formal gates (`Hypothesis`, `SymPy`/`Z3`, `Lean 4`, `Proofline`, state-machine invariants), each backed by positive and negative mutation tests.
2. **Code Understandability & Simplicity:** Keep core models in minimal native PyTorch under `reference/` (1:1 with paper equations, checked by AST purity). Isolate device-specific fused kernels (`Triton`/`CUDA`/`torch.compile`) in `engine/` behind forward+backward parity tests—only after `proofline` confirms meaningful headroom.
3. **Theory Understandability & Simplicity:** Main-text theorems start with a 2-sentence intuition, use `<=5` active symbols and `<=5` proof steps, and bind `code_ref` / `code_symbols` to `reference/`.
4. **What-not-How Innovation:** Frame claims around the bottleneck solved and invariant uncovered, matched against same-recipe baselines and zero-tuning cross-domain checks.

---

## 3. CLI Reference (For Maintainers & CI)

```bash
# 1. Guided first-time setup or standalone/vault project onboarding
python scripts/bootstrap.py setup
python scripts/bootstrap.py --init-project <dir> --name <name> --mode paper [--vault <notes_dir>]

# 2. Proposition tree, decomposition, formal checks, unified GPU hub & nightly sync
python skills/research-gate/scripts/program.py check  path/to/program.json --root .
python skills/research-gate/scripts/program.py decompose path/to/program.json --id W3 --out-dir scratch/decomp_W3
python skills/research-gate/scripts/formal_check.py --mode solve --py-module src/reference/model.py --z3-check proofs/bounds.py
python skills/research-gate/scripts/program_board.py path/to/program.json --out board.html --knowledge <notes_dir>/知识库/_数据
python skills/research-gate/scripts/colab_hub.py submit --gpus LOCAL,H100,A100 --script train.py --out-dir runs/exp1
python skills/research-gate/scripts/nightly_vault.py --vault <notes_dir>
python skills/research-gate/scripts/prior_art_check.py cards/001_example.md
python skills/research-gate/scripts/data_shortcut_probe.py --train train.npz --eval eval.npz
python skills/research-gate/scripts/knowledge.py search <notes_dir>/知识库/_数据/*.jsonl -q "query"
python skills/research-gate/scripts/polish_check.py ledger/experiments.jsonl

# 3. Worker dispatch, AST purity check & handoff bundle
python scripts/dispatch_gpt.py --repo . --task-id T1 --allow src/x.py --protect tests \
    --prompt-file task.md --pytest-target tests --ledger ledger/worker_experience.jsonl
python skills/research-gate/scripts/accept_worker_deliverable.py --repo-root . --code-quality src/reference
python skills/research-gate/scripts/handoff.py freeze PLAN.json --out PLAN.frozen.json

# 4. Manuscript tables, layout/PDF gate, theory gate & freeze review
python skills/paper-write/scripts/verify_manuscript_formal.py --results-to-tex RESULTS.json --out-tex tables/auto_t1.tex
python skills/paper-write/scripts/paper_gate.py path/to/paper --fix --compile --layout-check --render-pages
python skills/paper-write/scripts/theory_gate.py path/to/paper --no-sorry
python skills/paper-write/scripts/freeze_review.py --draft-dir draft --digest <sha256> --out-dir freeze/ --prior-audit audit.json
```
