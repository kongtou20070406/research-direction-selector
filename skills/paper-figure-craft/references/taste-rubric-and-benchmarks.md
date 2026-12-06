# Figure Audit Criteria and Grading Tiers

Every generated figure runs through a 9-axis check (`scripts/audit_figure_taste.py`, `0–100` composite score) calibrated against published conference figures before delivery.

## Scored Dimensions (100 Points Total)

| # | Dimension | Max Pts | Target / Threshold | What It Catches |
|---|---|---:|---|---|
| 1 | **Visual-vs-Prose Discipline** (`prose_box_12`) | `12` | Concise captions (`<= 85` words), zero prose blocks (`>= 10` words), rich geometry primitives | Box-and-arrow text walls with no physical/geometric depiction |
| 2 | **Zero ASCII-Math Gate** (`math_typo_15`) | `15` | `0` raw `R^2`, `z_hat`, `h_{t+1}`, `->`, `<=`, `>=` outside LaTeX `$...$` or SVG sub/sup tags | Unrendered Markdown/code math |
| 3 | **Ink Density & Whitespace** (`whitespace_12`) | `12` | `ink_ratio` in `[0.06, 0.38]`, clean rims `< 15%`, local p95 congestion `< 0.55` | Crammed multi-row panels with colored boxes filling the page |
| 4 | **Chromatic & Pastel Cap** (`color_harmony_12`) | `12` | Large fill saturation `S_95 <= 0.25`, distinct hue clusters `<= 5` | Garish high-saturation box fills |
| 5 | **Clean Canvas and Vector Styling** (`editorial_craft_15`) | `15` | Pure `#FFFFFF` canvas (`>= 65%` for diagrams), **0 drop shadows, 0 glossy gradients, 0 SaaS gray outer cards, 0 Tailwind defaults, 0 ortho CAD pipes** | AI-generated web-dashboard cards, fake UI pills, KPI stat footers |
| 6 | **Perceptual Contrast & Grayscale** (`accessibility_9`) | `9` | Foreground-to-bg proxy `>= 4.5:1`, luminance spread `>= 0.12` | Faint text or curves indistinguishable in B/W print |
| 7 | **Typographic Hierarchy** (`typography_9`) | `9` | Native LaTeX or `>= 7.0 pt` min print scale with clear hierarchy | Tiny unreadable subscripts or uniform sizing |
| 8 | **Geometric Alignment & Framing** (`alignment_8`) | `8` | Wide landscape balance, clean rims, CI ribbons instead of jagged error bars | Spiky error bars, clipped labels, tight margins |
| 9 | **Focal Anchor & Data-Ink** (`focal_anchor_8`) | `8` | Focal accent fraction `[0.004, 0.25]` separating *Ours* from muted baselines | Uniform bright colors so nothing stands out |

**Grading Tiers**: `>= 90 ORAL` · `82–89.9 ACCEPT` · `72–81.9 BORDERLINE` · `< 72 REJECT`. Both **`ascii_math_violations == 0`** and visual inspection (`read_file`) are mandatory regardless of score.
