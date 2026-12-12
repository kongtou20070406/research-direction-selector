# Pre-AI-Era Human Paper Specimens Across Five Venue Traditions (2015–2022)

Primary-source verbatim excerpts verified directly from arXiv LaTeX/API records (2015–2022) across five research traditions: General ML, Computer Vision, Language Research (ACL/TACL), Systems & Efficiency, and Archival/General Science. Use these specimens to calibrate narrative restraint, evidence placement, caption breathing room, and structural tension without blog tone.

## 1. Pre-AI Empirical Distribution & Caption Baseline

- **Pre-AI ICML Abstracts (3,183 PMLR papers, 2019–2022)**: median **146–163 words**, median **0 empirical result numbers** (p90 = 2, 96.4%–97.3% `<= 3`, max = 10). Select only the numbers required to answer the central question; zero numbers is normal for conceptual, theoretical, or discovery papers.
- **82 Real Human Figure Captions (8 landmark 2015–2022 arXiv LaTeX sources, excluding panel markers `(a)/(b)/(left)/(right)`)**:

| Paper | Tradition | Figs | Median Words | Fig. 1 Words | Fig. 1 Parens | Fig. 1 Nums |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| **ResNet** (He et al., CVPR 2016) | CV / General ML | 7 | 37 | 32 | 0 | 3 |
| **Transformer** (Vaswani et al., NeurIPS 2017) | General ML / NLP | 5 | 43 | 4 | 0 | 0 |
| **DDPM** (Ho et al., NeurIPS 2020) | General ML | 26 | 7 | 10 | 0 | 2 |
| **ViT** (Dosovitskiy et al., ICLR 2021) | General ML / CV | 13 | 33 | 58 | 0 | 0 |
| **NeRF** (Mildenhall et al., ECCV 2020) | CV | 8 | 94 | 85 | 1 | 1 |
| **MAE** (He et al., CVPR 2022) | CV | 11 | 37 | 78 | 2 | 1 |
| **ConvNeXt** (Liu et al., CVPR 2022) | CV | 4 | 60 | 71 | 0 | 2 |
| **FlashAttention** (Dao et al., NeurIPS 2022) | Systems / ML | 8 | 18 | 104 | 4 | 1 |

- **Caption lesson**: **0 / 82** captions contain `>= 5` non-panel parentheses (median 0 parens, 1 number). Longer captions (NeRF 85w, MAE 78w, FlashAttention 104w) stay readable because they walk through visual structure in full sentences rather than parenthetical scorecards reciting bars, hardware tags (`L4`), `ns`, or `+3/-0` (note: FlashAttention Fig. 1's 4 parens are hardware/bandwidth definitions `HBM`/`SRAM`, not metric soup).

## 2. Verbatim Pre-AI Abstracts Across Five Venue Traditions (arXiv Primary Source)

### A. General ML (`ICML / NeurIPS / ICLR`) — Minimal Bet & Clear Mechanism

- **ViT (Dosovitskiy et al., ICLR 2021, arXiv:2010.11929v2 — 117w, 0 result numbers)**:
  > While the Transformer architecture has become the de-facto standard for natural language processing tasks, its applications to computer vision remain limited. In vision, attention is either applied in conjunction with convolutional networks, or used to replace certain components of convolutional networks while keeping their overall structure in place. We show that this reliance on CNNs is not necessary and a pure transformer applied directly to sequences of image patches can perform very well on image classification tasks. When pre-trained on large amounts of data and transferred to multiple mid-sized or small image recognition benchmarks (ImageNet, CIFAR-100, VTAB, etc.), Vision Transformer (ViT) attains excellent results compared to state-of-the-art convolutional networks while requiring substantially fewer computational resources to train.
  - *Writing problem solved*: States the prevailing architectural assumption, rejects it cleanly, and explicitly states the holding condition (*"When pre-trained on large amounts of data"*) with zero result clutter.
  - *Transfer caveat*: Number-free abstracts fit conceptual/scaling bets; pure systems speedups still need key quantitative anchors.

- **Transformer (Vaswani et al., NeurIPS 2017, arXiv:1706.03762v7 — 166w, 3 result anchors)**:
  > The dominant sequence transduction models are based on complex recurrent or convolutional neural networks in an encoder-decoder configuration. The best performing models also connect the encoder and decoder through an attention mechanism. We propose a new simple network architecture, the Transformer, based solely on attention mechanisms, dispensing with recurrence and convolutions entirely. Experiments on two machine translation tasks show these models to be superior in quality while being more parallelizable and requiring significantly less time to train. Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving over the existing best results, including ensembles by over 2 BLEU. On the WMT 2014 English-to-French translation task, our model establishes a new single-model state-of-the-art BLEU score of 41.8 after training for 3.5 days on eight GPUs, a small fraction of the training costs of the best models from the literature. We show that the Transformer generalizes well to other tasks by applying it successfully to English constituency parsing both with large and limited training data.
  - *Writing problem solved*: Clean structural simplification paired with only the 2 headline translation scores and training-cost anchor that directly validate the architectural claim.

- **End-To-End Memory Networks (Sukhbaatar et al., NeurIPS 2015, arXiv:1503.08895v5 — 149w, 0 result numbers)**:
  > We introduce a neural network with a recurrent attention model over a possibly large external memory. The architecture is a form of Memory Network (Weston et al., 2015) but unlike the model in that work, it is trained end-to-end, and hence requires significantly less supervision during training, making it more generally applicable in realistic settings. ... In both cases we show that the key concept of multiple computational hops yields improved results.
  - *Writing problem solved*: Credits the closest prior work directly in sentence 2 and isolates the exact operational difference (end-to-end training with less supervision) without overclaiming.

### B. Computer Vision (`CVPR / ICCV / ECCV`) — Observable Failure & Clean Design Space

- **ResNet (He et al., CVPR 2016, arXiv:1512.03385v1 — 198w, 2 main result numbers)**:
  > Deeper neural networks are more difficult to train. We present a residual learning framework to ease the training of networks that are substantially deeper than those used previously. We explicitly reformulate the layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced functions. We provide comprehensive empirical evidence showing that these residual networks are easier to optimize, and can gain accuracy from considerably increased depth. On the ImageNet dataset we evaluate residual nets with a depth of up to 152 layers---8x deeper than VGG nets but still having lower complexity. An ensemble of these residual nets achieves 3.57% error on the ImageNet test set. ... Solely due to our extremely deep representations, we obtain a 28% relative improvement on the COCO object detection dataset.
  - *Writing problem solved*: 7-word first sentence states the hard empirical obstacle; exact reformulation follows in sentence 3; only 2 headline numbers carry the empirical payoff.

- **MAE (He et al., CVPR 2022, arXiv:2111.06377v3 — 163w, 2 result anchors)**:
  > This paper shows that masked autoencoders (MAE) are scalable self-supervised learners for computer vision. Our MAE approach is simple: we mask random patches of the input image and reconstruct the missing pixels. It is based on two core designs. First, we develop an asymmetric encoder-decoder architecture, with an encoder that operates only on the visible subset of patches (without mask tokens), along with a lightweight decoder that reconstructs the original image from the latent representation and mask tokens. Second, we find that masking a high proportion of the input image, e.g., 75%, yields a nontrivial and meaningful self-supervisory task. Coupling these two designs enables us to train large models efficiently and effectively: we accelerate training (by 3x or more) and improve accuracy. Our scalable approach allows for learning high-capacity models that generalize well: e.g., a vanilla ViT-Huge model achieves the best accuracy (87.8%) among methods that use only ImageNet-1K data.
  - *Writing problem solved*: Couples two simple design choices so the reader sees why efficiency and representation quality reinforce each other, with zero inline math.

- **ConvNeXt (Liu et al., CVPR 2022, arXiv:2201.03545v2 — 206w, 1 result number)**:
  > ... It is the hierarchical Transformers (e.g., Swin Transformers) that reintroduced several ConvNet priors, making Transformers practically viable as a generic vision backbone and demonstrating remarkable performance on a wide variety of vision tasks. However, the effectiveness of such hybrid approaches is still largely credited to the intrinsic superiority of Transformers, rather than the inherent inductive biases of convolutions. In this work, we reexamine the design spaces and test the limits of what a pure ConvNet can achieve. We gradually "modernize" a standard ResNet toward the design of a vision Transformer, and discover several key components that contribute to the performance difference along the way. ... Constructed entirely from standard ConvNet modules, ConvNeXts compete favorably with Transformers in terms of accuracy and scalability, achieving 87.8% ImageNet top-1 accuracy and outperforming Swin Transformers on COCO detection and ADE20K segmentation, while maintaining the simplicity and efficiency of standard ConvNets.
  - *Writing problem solved*: Identifies a concrete attribution confusion in the field (Transformer architecture vs. ConvNet priors) and states the exact experimental test without defensive hedging.

### C. Language Research (`ACL / EMNLP / TACL`) — Phenomenon, Construct Validity & Formal Boundaries

- **Khandelwal et al. (ACL 2018, arXiv:1805.04623v1 — 172w, 2 measurement findings)**:
  > We know very little about how neural language models (LM) use prior linguistic context. In this paper, we investigate the role of context in an LSTM LM, through ablation studies. Specifically, we analyze the increase in perplexity when prior context words are shuffled, replaced, or dropped. On two standard datasets, Penn Treebank and WikiText-2, we find that the model is capable of using about 200 tokens of context on average, but sharply distinguishes nearby context (recent 50 tokens) from the distant history. The model is highly sensitive to the order of words within the most recent sentence, but ignores word order in the long-range context (beyond 50 tokens), suggesting the distant past is modeled only as a rough semantic field or topic.
  - *Writing problem solved*: Opens with an honest 14-word statement of ignorance (zero "In recent years" cliché), specifies the exact perturbation probe, and reports a crisp empirical boundary (`50` vs. `200` tokens) plus cautious interpretation (*"suggesting..."*).

- **Weiss et al. (ACL 2018, arXiv:1805.04908v1 — 108w, 0 result numbers)**:
  > While Recurrent Neural Networks (RNNs) are famously known to be Turing complete, this relies on infinite precision in the states and unbounded computation time. We consider the case of RNNs with finite precision whose computation time is linear in the input length. Under these limitations, we show that different RNN variants have different computational power. In particular, we show that the LSTM and the Elman-RNN with ReLU activation are strictly stronger than the RNN with a squashing activation and the GRU. This is achieved because LSTMs and ReLU-RNNs can easily implement counting behavior. We show empirically that the LSTM does indeed learn to effectively use the counting mechanism.
  - *Writing problem solved*: Pinpoints the exact unrealistic assumption behind textbook folklore (infinite precision, unbounded time), replaces it with realistic constraints, and separates architectures via one concrete mechanism (counting).

- **Hahn (TACL 2020, arXiv:1906.06755v2 — 136w, 0 result numbers)**:
  > ... Previous work has suggested that the computational capabilities of self-attention to process hierarchical structures are limited. In this work, we mathematically investigate the computational power of self-attention to model formal languages. Across both soft and hard attention, we show strong theoretical limitations of the computational abilities of self-attention, finding that it cannot model periodic finite-state languages, nor hierarchical structure, unless the number of layers or heads increases with input length. These limitations seem surprising given the practical success of self-attention and the prominent role assigned to hierarchical structure in linguistics, suggesting that natural language can be approximated well with models that are too weak for the formal languages typically assumed in theoretical linguistics.
  - *Writing problem solved*: Frames the tension between practical success and formal limits calmly, deriving a substantive implication for the field rather than overclaiming empirical failure.

- **Merrill (ACL 2019, arXiv:1906.06349v2 — 119w, 0 result numbers)**:
  > Recent neural network architectures such as the basic recurrent neural network (RNN) and Gated Recurrent Unit (GRU) have gained prominence as end-to-end learning architectures for natural language processing tasks. But what is the computational power of such systems? We prove that finite precision RNNs with one hidden layer and ReLU activation and finite precision GRUs are exactly as computationally powerful as deterministic finite automata. ... All results are shown constructively.
  - *Writing problem solved*: One crisp 9-word organizing question followed by exact boundary-separated formal results.

### D. Systems & Efficiency (`MLSys / OSDI / SOSP` & Systems-ML) — Bottleneck First

- **FlashAttention (Dao et al., NeurIPS 2022, arXiv:2205.14135v2 — 237w, 7 workload-matched anchors)**:
  > Transformers are slow and memory-hungry on long sequences, since the time and memory complexity of self-attention are quadratic in sequence length. Approximate attention methods have attempted to address this problem by trading off model quality to reduce the compute complexity, but often do not achieve wall-clock speedup. We argue that a missing principle is making attention algorithms IO-aware -- accounting for reads and writes between levels of GPU memory. We propose FlashAttention, an IO-aware exact attention algorithm that uses tiling to reduce the number of memory reads/writes between GPU high bandwidth memory (HBM) and GPU on-chip SRAM. ... FlashAttention trains Transformers faster than existing baselines: 15% end-to-end wall-clock speedup on BERT-large (seq. length 512) compared to the MLPerf 1.1 training speed record, 3x speedup on GPT-2 (seq. length 1K), and 2.4x speedup on long-range arena (seq. length 1K-4K).
  - *Writing problem solved*: Exposes why FLOP-reducing approximations fail on wall-clock speed before proposing IO-awareness; reports end-to-end speedups tied to concrete sequence lengths and MLPerf records.
  - *Transfer caveat*: Systems papers justify denser quantitative abstracts ONLY when each number pins a distinct workload regime or hardware bottleneck.

### E. Archival & General Science (`JMLR / TPAMI / Nature`) — Unified Principle & Broad Utility

- **UMAP (McInnes et al., 2018, arXiv:1802.03426v3 — 87w, 0 result numbers)**:
  > UMAP (Uniform Manifold Approximation and Projection) is a novel manifold learning technique for dimension reduction. UMAP is constructed from a theoretical framework based in Riemannian geometry and algebraic topology. The result is a practical scalable algorithm that applies to real world data. The UMAP algorithm is competitive with t-SNE for visualization quality, and arguably preserves more of the global structure with superior run time performance. Furthermore, UMAP has no computational restrictions on embedding dimension, making it viable as a general purpose dimension reduction technique for machine learning.
  - *Writing problem solved*: Connects theoretical foundations directly to practical scope and broad reuse in 87 plain words.

## 3. Verbatim Pre-2023 Figure Captions & Section Openings

- **ResNet (2015) Fig. 1 (32w, 0 parens)**:
  > Training error (left) and test error (right) on CIFAR-10 with 20-layer and 56-layer "plain" networks. The deeper network has higher training error, and thus test error. Similar phenomena on ImageNet is presented in Fig. 4.
- **ViT (2020) Fig. 1 (58w, 0 parens, 0 nums)**:
  > Model overview. We split an image into fixed-size patches, linearly embed each of them, add position embeddings, and feed the resulting sequence of vectors to a standard Transformer encoder. In order to perform classification, we use the standard approach of adding an extra learnable "classification token" to the sequence.
- **MAE (2021) Fig. 1 (78w, 2 parens, 1 num)**:
  > Our MAE architecture. During pre-training, a large random subset of image patches (e.g., 75%) is masked out. The encoder is applied to the small subset of visible patches. Mask tokens are introduced after the encoder, and the full set of encoded patches and mask tokens is processed by a small decoder that reconstructs the original image in pixels. After pre-training, the decoder is discarded and the encoder is applied to uncorrupted images (full sets of patches) for recognition tasks.
- **ConvNeXt (2022) Fig. 1 (71w, 0 parens, 2 nums)**:
  > ImageNet-1K classification results for ConvNets and vision Transformers. Each bubble's area is proportional to FLOPs of a variant in a model family. ImageNet-1K/22K models here take 224^2/384^2 images respectively. ResNet and ViT results were obtained with improved training procedures over the original papers. We demonstrate that a standard ConvNet model can achieve the same level of scalability as hierarchical vision Transformers while being much simpler in design.
- **ResNet (2015) §1 Question (12-word human question, never a 45-word 4-constraint checklist)**:
  > Driven by the significance of depth, a question arises: Is learning better networks as easy as stacking more layers?
- **FlashAttention (2022) §1 Root-Cause Diagnosis**:
  > Although these methods reduce the compute requirements to linear or near-linear in sequence length, many of them do not display wall-clock speedup against standard attention and have not gained wide adoption. One main reason is that they focus on FLOP reduction (which may not correlate with wall-clock speed) and tend to ignore overheads from memory access (IO).
- **MAE (2021) §3 Method Opener (zero inline math; 94.1% zero-math sentences in full body)**:
  > Our masked autoencoder (MAE) is a simple autoencoding approach that reconstructs the original signal given its partial observation. Like all autoencoders, our approach has an encoder that maps the observed signal to a latent representation, and a decoder that reconstructs the original signal from the latent representation. Unlike classical autoencoders, we adopt an asymmetric design that allows the encoder to operate only on the partial, observed signal (without mask tokens) and a lightweight decoder that reconstructs the full signal from the latent representation and mask tokens.

## 4. Caption Contrast (Over-Compressed Soup -> Standard Academic Caption)

- **Over-Compressed Caption (160w, 13 non-panel parentheses, 26 numbers — blocked by `CAPTION-UNREADABLE-SOUP`)**:
  > *Effective inversion. (a) Real 64-D manifold (official env): Top-3 SVD (99.4% variance) forms a dome (R^2=0.958); baseline floats in 61-D noise (0.31-0.53), whereas Ours (Method-X) snaps to 0 (cutting MSE 4x, 0.022->0.006). (b) Matching oracle (n=75), OOD (n=45), fault (n=30): matches ID (86.7% L4) and reverses OOD (61.9% vs. 33.3%) and fault (83.3% vs. 60.0%). (c) Dissection (n=75): baseline (68.0% ns) stalls while bias removal lifts SR (81.3%->85.3%, +3/-0).*
- **Pre-2023 Human Standard (52w, 0 non-panel parens, 1 num — CLEAN PASS)**:
  > **Subspace physics inversion in frozen world models.** (a) Encoder embeddings float off the 3-D physics manifold, whereas our subspace Gauss-Newton update snaps onto it and moves smoothly along it. (b) Across in-distribution planning, extreme OOD, and motor-fault tests, it matches the privileged oracle in-distribution and outperforms it under shift. (c) Ablating prior-anchor bias and off-manifold noise isolates both sources of gain.
