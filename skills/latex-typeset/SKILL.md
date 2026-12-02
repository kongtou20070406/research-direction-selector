---
name: latex-typeset
description: Audit and polish LaTeX manuscript layout, tables, multi-line equations, float placement, venue page limits (ICML, NeurIPS, ICLR, arXiv), and XeLaTeX CJK typography via closed-loop PDF diagnosis, prose-preservation verification, and final visual PNG review. 论文 LaTeX 排版与版面视觉审计（溢出定位、三线表、双栏公式折行、浮动体排布、顶会压页与中文 XeLaTeX 排版）。Do NOT use for drafting or rewriting paper prose (-> paper-write) or designing/drawing standalone figures (-> paper-figure-craft).
---

# LaTeX Typesetting and Layout Checks

Fix layout overflows, tables, floats, and page budgets without changing manuscript wording or numbers.

## 1. Workflow and Prose Preservation

1. **Lead-direct layout fixes with prose lock**: The lead model edits `.tex` layout directly (never delegating `.tex` edits to coding workers). Before pure formatting or page-limit passes, snapshot prose tokens with `layout_audit.py --snapshot-prose` and run `--verify-prose` afterward so wording and numbers stay unchanged.
2. **Single-pass batch compile and audit**: Run `python skills/latex-typeset/scripts/layout_audit.py MAIN_TEX --log LOG --pdf PDF --json` (or `paper_gate.py PAPER_ROOT --fix --layout-check`) once to collect all bilingual overflows with exact `.tex:line` locations, deduplicate by file and line, fix all items in one batched `apply_edits` call, and recompile + `--verify-prose` once (never fix one `Overfull` box at a time in a compile loop).
3. **Visual page review**: Render and inspect `.gate_cache/typeset_preview/page_*.png` (`--render-annotated`) only on venue-wrapper switches, tight page limits, or final delivery; when main session context exceeds 150k tokens, offload intermediate page-image checks to a clean-context built-in subagent returning text-only coordinates. If meeting a venue page limit requires cutting sentences or resizing figures, tighten prose via `paper-write` or adjust figures via `paper-figure-craft`.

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
