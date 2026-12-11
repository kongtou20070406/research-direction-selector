# Pre-AI-Era Human Paper Specimens (2015–2022)

Verbatim arXiv LaTeX excerpts from 8 landmark pre-LLM-era papers (2015–2022) to anchor prose rhythm, caption breathing room, and clinical restraint. Read this before drafting Figure 1 captions, Introductions, or Method openings whenever prose starts feeling compressed, breathless, or AI-generated.

## 1. Empirical Baseline: 82 Real Human Figure Captions (2015–2022)

Measured directly from arXiv LaTeX sources (excluding panel markers `(a)/(b)/(left)/(right)`):

| Paper | Figs | Median Words | Fig. 1 Words | Fig. 1 Parens | Fig. 1 Nums |
| --- | --- | --- | --- | --- | --- |
| **ResNet** (He et al., 2015) | 7 | 37 | 32 | 0 | 3 |
| **Transformer** (Vaswani et al., 2017) | 5 | 43 | 4 | 0 | 0 |
| **DDPM** (Ho et al., 2020) | 26 | 7 | 10 | 0 | 2 |
| **ViT** (Dosovitskiy et al., 2020) | 13 | 33 | 58 | 0 | 0 |
| **NeRF** (Mildenhall et al., 2020) | 8 | 94 | 85 | 1 | 1 |
| **MAE** (He et al., 2021) | 11 | 37 | 78 | 2 | 1 |
| **ConvNeXt** (Liu et al., 2022) | 4 | 60 | 71 | 0 | 2 |
| **FlashAttention** (Dao et al., 2022) | 8 | 18 | 104 | 4 | 1 |

**What separates readable human captions from AI-slop captions**:
- **0 out of 82** figure captions across all 8 classics have `>= 5` non-panel parenthetical clauses; **median = 0 parens, median = 1 number**.
- Even longer human captions (MAE 78w, NeRF 85w, ConvNeXt 93w) stay effortless to read because they are **3–5 calm, complete sentences** explaining what the reader sees — never bold-tag bullet soup stuffed with 10+ parenthetical stats, hardware tags (`L4`), `ns`, `+3/-0`, or every bar's value repeated from the plot.

## 2. Verbatim Pre-2023 Figure Captions (Learn the Breathing Room)

- **ResNet (2015) Fig. 1 (32w, 0 parens)** — *one visual fact + one takeaway, zero fluff*:
  > Training error (left) and test error (right) on CIFAR-10 with 20-layer and 56-layer "plain" networks. The deeper network has higher training error, and thus test error. Similar phenomena on ImageNet is presented in Fig. 4.

- **ViT (2020) Fig. 1 (58w, 0 parens, 0 nums)** — *plain left-to-right walk through the diagram*:
  > Model overview. We split an image into fixed-size patches, linearly embed each of them, add position embeddings, and feed the resulting sequence of vectors to a standard Transformer encoder. In order to perform classification, we use the standard approach of adding an extra learnable "classification token" to the sequence.

- **MAE (2021) Fig. 1 (78w, 2 parens, 1 num)** — *peak Kaiming He clarity; explains pre-train vs. test-time in 4 plain sentences*:
  > Our MAE architecture. During pre-training, a large random subset of image patches (e.g., 75%) is masked out. The encoder is applied to the small subset of visible patches. Mask tokens are introduced after the encoder, and the full set of encoded patches and mask tokens is processed by a small decoder that reconstructs the original image in pixels. After pre-training, the decoder is discarded and the encoder is applied to uncorrupted images (full sets of patches) for recognition tasks.

- **ConvNeXt (2022) Fig. 1 (71w, 0 parens, 2 nums)** — *defines visual encoding first, then states the 1-sentence conclusion without reciting a single accuracy number from the chart*:
  > ImageNet-1K classification results for ConvNets and vision Transformers. Each bubble's area is proportional to FLOPs of a variant in a model family. ImageNet-1K/22K models here take 224^2/384^2 images respectively. ResNet and ViT results were obtained with improved training procedures over the original papers. We demonstrate that a standard ConvNet model can achieve the same level of scalability as hierarchical vision Transformers while being much simpler in design.

- **NeRF (2020) Fig. 2 (75w, 1 paren, 0 nums)** — *multi-panel `(a)–(d)` woven into ONE flowing sentence instead of 4 choppy bold prefixes*:
  > An overview of our neural radiance field scene representation and differentiable rendering procedure. We synthesize images by sampling 5D coordinates (location and viewing direction) along camera rays (a), feeding those locations into an MLP to produce a color and volume density (b), and using volume rendering techniques to composite these values into an image (c). This rendering function is differentiable, so we can optimize our scene representation by minimizing the residual between synthesized and ground truth observed images (d).

## 3. Verbatim Pre-2023 Intro & Method Openings (Calm Restraint)

- **ViT (2020) §1 Opening** — *sets up cross-domain contrast calmly, then states the simplest possible hypothesis*:
  > Self-attention-based architectures, in particular Transformers, have become the model of choice in natural language processing (NLP)... In computer vision, however, convolutional architectures remain dominant... Inspired by the Transformer scaling successes in NLP, we experiment with applying a standard Transformer directly to images, with the fewest possible modifications.

- **ResNet (2015) §1 Question** — *when asking a question, ask ONE 12-word human question (never a 45-word 4-constraint checklist)*:
  > Driven by the significance of depth, a question arises: Is learning better networks as easy as stacking more layers?

- **FlashAttention (2022) §1 Root-Cause Diagnosis** — *names why prior fixes fail before naming the method*:
  > Although these methods reduce the compute requirements to linear or near-linear in sequence length, many of them do not display wall-clock speedup against standard attention and have not gained wide adoption. One main reason is that they focus on FLOP reduction (which may not correlate with wall-clock speed) and tend to ignore overheads from memory access (IO).

- **MAE (2021) §3 Method Opener** — *states the whole design in 3 plain English sentences before a single equation*:
  > Our masked autoencoder (MAE) is a simple autoencoding approach that reconstructs the original signal given its partial observation. Like all autoencoders, our approach has an encoder that maps the observed signal to a latent representation, and a decoder that reconstructs the original signal from the latent representation. Unlike classical autoencoders, we adopt an asymmetric design that allows the encoder to operate only on the partial, observed signal (without mask tokens) and a lightweight decoder that reconstructs the full signal from the latent representation and mask tokens.

- **ConvNeXt (2022) §2 Ablation Roadmap Opener** — *transparent step-by-step experimental narrative*:
  > In this section, we provide a trajectory going from a ResNet to a ConvNet that bears a resemblance to Transformers... At a high level, our explorations are directed to investigate and follow different levels of designs from a Swin Transformer while maintaining the network's simplicity as a standard ConvNet. Our starting point is a ResNet-50 model.

**Empirical inline-math restraint in landmark DL Methods** (main body outside tables/display equations):
- **MAE (2021)**: **94.1%** zero-math sentences (`0.06 $/sent`, 0 equations in §3 Approach — Masking, Encoder, Decoder, Target are all pure plain English).
- **ViT (2020)**: **92.4%** zero-math sentences (`0.16 $/sent`; puts all 4 defining equations in one display block Eq. 1–4 and writes the rest in plain English).
- **ConvNeXt (2022)**: **86.2%** zero-math sentences (`0.36 $/sent`, 0 long inline formulas).
- **ResNet (2015)**: **80.7%** zero-math sentences (`0.26 $/sent`; only 2 defining residual display equations in §3).
- **Rule of thumb**: Never write a PyTorch forward pass as a 6-symbol inline-math sentence. Say it in plain words; reserve display equations for the 1–3 core operators/losses.

## 4. Caption Anti-Slop Contrast (AI Soup -> Pre-2023 Human Standard)

- **AI-Slop Caption (160w, 13 non-panel parens, 26 nums — BLOCKED by `CAPTION-UNREADABLE-SOUP`)**:
  > *Effective inversion. (a) Real 64-D manifold (official env): Top-3 SVD (99.4% variance) forms a dome (R^2=0.958); baseline floats in 61-D noise (0.31-0.53), whereas Ours (Sub-GN) snaps to 0 (cutting MSE 4x, 0.022->0.006). (b) Matching oracle (n=75), OOD (n=45), fault (n=30): matches ID (86.7% L4) and reverses OOD (61.9% vs. 33.3%) and fault (83.3% vs. 60.0%). (c) Dissection (n=75): baseline (68.0% ns) stalls while bias removal lifts SR (81.3%->85.3%, +3/-0).*
- **Pre-2023 Human Standard (52w, 0 non-panel parens, 1 num — CLEAN PASS)**:
  > **Subspace physics inversion in frozen world models.** (a) Encoder embeddings float off the 3-D physics manifold, whereas our subspace Gauss-Newton update snaps onto the manifold and moves smoothly along it. (b) Across in-distribution planning, extreme OOD, and motor-fault tests, it matches the privileged oracle in-distribution and outperforms it under shift. (c) Ablating prior-anchor bias and off-manifold noise isolates both sources of gain.

## 5. 2025 Clean-Layout Specimens (CODI & PROPER — What to Adopt vs. Skip)

Modern ACL/arXiv papers that keep pre-AI visual restraint while packing strong empirical evidence:

- **Adopt — Page-1 Single-Column Compact Teaser (`Fig. 1`)**:
  - *PROPER (ACL 2025)*: top-right single-column conceptual contrast (`Macro / Meso / Micro`, solid vs. dashed path); **46w, 0 nums, 0 parens**, bolding only the 7-word core contrast.
  - *CODI (arXiv:2502.21074v3)*: left ultra-low-text 4-paradigm schematic + right minimal scatter payoff (`#tokens` vs. accuracy, red star top-left); **3.7 eq-lines, 0 bar numbers, zero `BEST` stickers**.
- **Adopt — Visual State Icons & Paired Proof**:
  - *PROPER Fig. 2*: 3-stage left-to-right flow with flame/snowflake (`Tuning` vs. `Frozen`) visual legend (4.8 eq-lines, 0 nums).
  - *PROPER Fig. 3 & CODI Fig. 6*: pair an internal trajectory/probing visual (t-SNE path or latent `z_1..z_6` decoded tokens) directly beside concrete qualitative text so the mechanism is visible at a glance.
  - *PROPER §4.1*: explicit `RQ1–RQ6` mapping 1-to-1 to subsections, with bold claim-sentence paragraph headers including honest reporting of regimes where baselines win.
- **Skip — AI/Hype Habits Even Strong Papers Slip Into**:
  - Do NOT copy `"novel"` / `"We are the first to propose"` / `"Extensive experiments show..."` boilerplate, generic `"New Framework:" / "Empirical Performance:"` contribution labels, or unverified typo/cross-ref slips (`PERPRO`, `KV-Cahce`, wrong `Figure 6` ref) that `rds verify` + `rds fig readability` catch mechanically.
