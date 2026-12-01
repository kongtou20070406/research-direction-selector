---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, worker-delegated mechanical fixes with prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Checks

Fix layout overflows, tables, floats, and page budgets without changing manuscript wording or numbers.

## 1. Workflow and Prose Preservation

1. **Dispatch with skill checks**: Run `scripts/dispatch_gpt.py --skill latex-typeset` on the target `.tex` paths. It inlines these typesetting rules and references for the worker, snapshots prose tokens (`--snapshot-prose`), and runs `--verify-prose` on return so wording and numbers stay unchanged.
2. **Compile and audit**: The worker runs edit → compile → `layout_audit.py` until `errors == 0`, writes logs to disk, and returns a short summary (`<=15` lines).
3. **Visual page review**: Inspect `.gate_cache/typeset_preview/page_*.png` (`--render-annotated`) visually. If meeting a venue page limit requires cutting sentences or resizing figures, the worker stops and reports the exact overflow height so the lead model tightens prose (`paper-write`) or adjusts figures (`paper-figure-craft`).

## 2. Disallowed Formatting Shortcuts

Never use or accept any of these shortcuts:
- Negative vertical space (`\vspace{-4pt}` or larger, `\vskip -...`) to force page limits.
- Spacing or margin overrides (`\baselinestretch`, `\linespread`, `\addtolength{\textheight}` / `\textwidth` / `\parskip`).
- Unreadable table shrinking (`\tiny`, `\scalebox`/`\resizebox` `< 0.80`); minimum readable table size is `\footnotesize` (`\small` preferred).
- Vertical table rules (`|c|c|`) or raw `\hline` instead of `booktabs`; `[H]` float placement that leaves mid-page whitespace gaps.

## 3. Recommended Fix Order

1. **Log and PDF check first**: Locate exact `.tex` line numbers from `Overfull \hbox/\vbox` and check PDF box collisions, margin overflows, orphan headings, and whitespace gaps.
2. **Equations and URLs**: Break wide two-column displays with `aligned` / `multline`, `\allowbreak`, and `xurl` + `\emergencystretch=1em`.
3. **Tables and floats**: Use `booktabs` (`\toprule`/`\midrule`/`\bottomrule`), `tabularx` (`X` columns) or `\setlength{\tabcolsep}{4pt}` + `\small`, place table captions **above** tables, use `[t]` / `[tp]` (never `[H]`), and place `figure*` / `table*` 1–2 paragraphs *before* their first mention.
4. **Page tightening**: Apply `\looseness=-1` on paragraphs with 1–3 trailing words on a last line, trim excess table column padding, or ask the lead model to shorten prose.
5. **Shared source tree**: Keep one `latex/sections_en/` + `latex/sections_zh/` tree; place all venue/arXiv wrappers (`main_*.tex`) and `paper_gate*.json` configs inside `latex/` so all PDFs build from the same sections.

## Read on Demand

- [Venue recipes & XeLaTeX CJK](references/venue-recipes.md) · [LaTeX fix examples](references/fix-cookbook.md)
