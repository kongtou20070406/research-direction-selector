# RDS v7 Design & Research Charter

This charter captures the design philosophy behind **Research Direction Selector (RDS)** and the canonical CLI reference for maintainers and CI.

---

## Epigraphs

> “In dealing with mathematical problems, specialization plays, as I believe, a still more important part than generalization. Perhaps in most cases where we unsuccessfully seek the answer to a question, the cause of the failure lies in the fact that problems simpler and easier than the one in hand have been either not at all or incompletely solved. Everything depends, then, on finding those easier problems and on solving them by means of devices as perfect as possible and of concepts capable of generalization.”
>
> “An old French mathematician said: ‘A mathematical theory is not to be considered complete until you have made it so clear that you can explain it to the first man whom you meet on the street.’ ... for what is clear and easily comprehended attracts, the complicated repels us.”
>
> “Besides, it is an error to believe that rigor in the proof is the enemy of simplicity. On the contrary, we find it confirmed by numerous examples that the rigorous method is at the same time the simpler and the more easily comprehended. The very effort for rigor forces us to find out simpler methods of proof.”
>
> “...every definite mathematical problem must necessarily be susceptible of an exact settlement, either in the form of an actual answer to the question asked, or by the proof of the impossibility of its solution...”
> — **David Hilbert**, *“Mathematical Problems”*, ICM Paris (1900)

> “Anything at all that can be the object of scientific thought becomes dependent on the axiomatic method, and thereby indirectly on mathematics, as soon as it is ripe for the formation of a theory.”
> — **David Hilbert**, *“Axiomatisches Denken”*, *Mathematische Annalen* (1918)

> „Für uns gibt es kein Ignorabimus, und meiner Meinung nach auch für die Naturwissenschaft überhaupt nicht. Statt des törichten Ignorabimus heiße im Gegenteil unsere Losung: Wir müssen wissen. Wir werden wissen.“
> — **David Hilbert**, *“Naturerkennen und Logik”*, Königsberg (1930)

> “The first principle is that you must not fool yourself—and you are the easiest person to fool. So you have to be very careful about that. After you’ve not fooled yourself, it’s easy not to fool other scientists. You just have to be honest in a conventional way after that.” / “What I cannot create, I do not understand.”
> — **Richard P. Feynman** (1974, 1988)

> “Strong inference consists of applying the following steps to every problem in science, formally and explicitly and regularly: 1) Devising alternative hypotheses; 2) Devising a crucial experiment (or several of them), with alternative possible outcomes, each of which will, as nearly as possible, exclude one or more of the hypotheses; 3) Carrying out the experiment so as to get a clean result; 1′) Recycling the procedure...”
> — **John R. Platt**, *Science* 146 (1964) · **T. C. Chamberlin**, *Science* 15 (1890)

> “The purpose of computing is insight, not numbers. ... The choice of the particular formula, or algorithm, influences not only the computing but also how we are to understand the results when they are obtained.”
> — **Richard W. Hamming**, *Numerical Methods for Scientists and Engineers* (1962)

---

## 1. Workflow Charter & Research Manifesto

1. **50/50 Mechanism & Verification Fleet**: Split effort evenly between formal/deterministic checks (`pytest`, `Hypothesis`, `SymPy`/`Z3`, `Lean 4`, `Proofline`, read-only audits) and minimal native-PyTorch execution. One researcher directs a **Lead model** (framing, `reference/`, per-device `engine/` kernels, `eval/` entry points + failure-sample probes, prose, figures, LaTeX), parallel **engineering workers** (closed baselines/plumbing behind locked test SHAs), and parallel **independent reviewers** (read-only proofs, counterexamples, and full-repo red-team checks).
2. **Three Researcher Decisions Only**: Escalate only (a) research direction, (b) goal/constraint/budget boundary changes, and (c) milestone sign-off. Preempt waiting cleanly on mid-run researcher messages without killing active jobs.
3. **Solve (`solve`) vs. Paper (`paper`) & Three Modes (`probe` / `paper` / `program`)**: Keep internal discovery (`solve`/`probe`) fast and ceremony-free (`<=10`-line counterexamples, 1-seed causal probes, `formal_check.py --mode solve`); enforce full peer-persuasion gates (`Stage 1` validation selection, locked `Table 1..N` skeletons, matched 3-seed IEEE FP32 paired 95% CIs, zero `sorry`, algebraic `RESULTS.json` binding) in `paper` mode; track multi-paper proposition trees (`program.json`) and reusable JSONL knowledge registries (`knowledge.py`) in `program` mode.
4. **Hilbert Formalization & Simplicity**: Decompose stalled propositions (`program.py decompose`), convert recurring failure modes from prompt word lists into mutation-tested formal gates, keep `reference/` 1:1 with paper equations, and keep main-text theorems to `<=5` symbols and `<=5` steps bound to `code_ref`.
5. **Companion Ecosystem**: Pairs with **[Proofline](https://github.com/kongtou20070406/proofline)** (0-GPU Roofline + Z3 + Lean 4 kernel contracts) and **[Obelisk](https://github.com/tommy0103/obelisk)** (cross-session SQLite evidence recall) alongside advisory `experience_brief.py` and SHA-256 `handoff.py` bundles.

---

## 2. CLI Reference (Verified in CI by `tests/test_doc_hygiene.py`)

```bash
# 1. Setup & project onboarding
python scripts/bootstrap.py setup --report-json
python scripts/bootstrap.py setup --yes --extras paper,formal --install-companions proofline,obelisk
python scripts/bootstrap.py --init-project <dir> --name <name> --mode paper [--vault <notes_dir>]
python scripts/doctor.py --env --no-tasks

# 2. Proposition tree, formal checks, GPU hub, knowledge & data probes
python skills/research-gate/scripts/program.py check path/to/program.json --root .
python skills/research-gate/scripts/program.py decompose path/to/program.json --id W3 --out-dir scratch/decomp_W3
python skills/research-gate/scripts/formal_check.py --mode solve --py-module src/reference/model.py --z3-check proofs/bounds.py
python skills/research-gate/scripts/program_board.py path/to/program.json --out board.html --knowledge <notes_dir>/知识库/_数据
python skills/research-gate/scripts/colab_hub.py submit --gpus LOCAL,H100,A100 --script train.py --out-dir runs/exp1
python skills/research-gate/scripts/nightly_vault.py --vault <notes_dir>
python skills/research-gate/scripts/prior_art_check.py cards/001_example.md
python skills/research-gate/scripts/data_shortcut_probe.py --train train.npz --eval eval.npz
python skills/research-gate/scripts/knowledge.py search <notes_dir>/知识库/_数据/*.jsonl -q "query"
python skills/research-gate/scripts/knowledge.py ingest-markdown <local.jsonl> --from-card cards/001_example.md
python skills/research-gate/scripts/polish_check.py ledger/experiments.jsonl

# 3. Worker dispatch, AST purity & archive bundle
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
