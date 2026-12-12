"""Offline 0%-FP pre-AI calibration & 13-rule recall test suite for `plain_check.py` (0 LLM tokens)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_plain_check():
    p = ROOT / "skills" / "research-lead" / "scripts" / "plain_check.py"
    spec = importlib.util.spec_from_file_location("_test_cal_plain_check", p)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 12 primary-source COMPLETE verbatim pre-AI arXiv abstracts (2015-2022) across General ML, CV, ACL/TACL, Systems & Archival
PRE_AI_ABSTRACTS: dict[str, str] = {
    "ResNet_2015": (
        "Deeper neural networks are more difficult to train. We present a residual learning framework to ease the "
        "training of networks that are substantially deeper than those used previously. We explicitly reformulate the "
        "layers as learning residual functions with reference to the layer inputs, instead of learning unreferenced "
        "functions. We provide comprehensive empirical evidence showing that these residual networks are easier to "
        "optimize, and can gain accuracy from considerably increased depth. On the ImageNet dataset we evaluate "
        "residual nets with a depth of up to 152 layers---8x deeper than VGG nets but still having lower complexity. "
        "An ensemble of these residual nets achieves 3.57% error on the ImageNet test set. This result won the 1st "
        "place on the ILSVRC 2015 classification task. We also present analysis on CIFAR-10 with 100 and 1000 layers. "
        "The depth of representations is of central importance for many visual recognition tasks. Solely due to our "
        "extremely deep representations, we obtain a 28% relative improvement on the COCO object detection dataset. "
        "Deep residual nets are foundations of our submissions to ILSVRC & COCO 2015 competitions, where we also won "
        "the 1st places on the tasks of ImageNet detection, ImageNet localization, COCO detection, and COCO segmentation."
    ),
    "Transformer_2017": (
        "The dominant sequence transduction models are based on complex recurrent or convolutional neural networks in "
        "an encoder-decoder configuration. The best performing models also connect the encoder and decoder through an "
        "attention mechanism. We propose a new simple network architecture, the Transformer, based solely on attention "
        "mechanisms, dispensing with recurrence and convolutions entirely. Experiments on two machine translation "
        "tasks show these models to be superior in quality while being more parallelizable and requiring significantly "
        "less time to train. Our model achieves 28.4 BLEU on the WMT 2014 English-to-German translation task, improving "
        "over the existing best results, including ensembles by over 2 BLEU. On the WMT 2014 English-to-French "
        "translation task, our model establishes a new single-model state-of-the-art BLEU score of 41.8 after training "
        "for 3.5 days on eight GPUs, a small fraction of the training costs of the best models from the literature. "
        "We show that the Transformer generalizes well to other tasks by applying it successfully to English "
        "constituency parsing both with large and limited training data."
    ),
    "ViT_2020": (
        "While the Transformer architecture has become the de-facto standard for natural language processing tasks, "
        "its applications to computer vision remain limited. In vision, attention is either applied in conjunction with "
        "convolutional networks, or used to replace certain components of convolutional networks while keeping their "
        "overall structure in place. We show that this reliance on CNNs is not necessary and a pure transformer "
        "applied directly to sequences of image patches can perform very well on image classification tasks. When "
        "pre-trained on large amounts of data and transferred to multiple mid-sized or small image recognition "
        "benchmarks (ImageNet, CIFAR-100, VTAB, etc.), Vision Transformer (ViT) attains excellent results compared "
        "to state-of-the-art convolutional networks while requiring substantially fewer computational resources to train."
    ),
    "MAE_2021": (
        "This paper shows that masked autoencoders (MAE) are scalable self-supervised learners for computer vision. "
        "Our MAE approach is simple: we mask random patches of the input image and reconstruct the missing pixels. "
        "It is based on two core designs. First, we develop an asymmetric encoder-decoder architecture, with an "
        "encoder that operates only on the visible subset of patches (without mask tokens), along with a lightweight "
        "decoder that reconstructs the original image from the latent representation and mask tokens. Second, we "
        "find that masking a high proportion of the input image, e.g., 75%, yields a nontrivial and meaningful "
        "self-supervisory task. Coupling these two designs enables us to train large models efficiently and "
        "effectively: we accelerate training (by 3x or more) and improve accuracy. Our scalable approach allows for "
        "learning high-capacity models that generalize well: e.g., a vanilla ViT-Huge model achieves the best accuracy "
        "(87.8%) among methods that use only ImageNet-1K data. Transfer performance in downstream tasks outperforms "
        "supervised pre-training and shows promising scaling behavior."
    ),
    "ConvNeXt_2022": (
        "The \"Roaring 20s\" of visual recognition began with the introduction of Vision Transformers (ViTs), which "
        "quickly superseded ConvNets as the state-of-the-art image classification model. A vanilla ViT, on the other "
        "hand, faces difficulties when applied to general computer vision tasks such as object detection and semantic "
        "segmentation. It is the hierarchical Transformers (e.g., Swin Transformers) that reintroduced several ConvNet "
        "priors, making Transformers practically viable as a generic vision backbone and demonstrating remarkable "
        "performance on a wide variety of vision tasks. However, the effectiveness of such hybrid approaches is still "
        "largely credited to the intrinsic superiority of Transformers, rather than the inherent inductive biases of "
        "convolutions. In this work, we reexamine the design spaces and test the limits of what a pure ConvNet can "
        "achieve. We gradually \"modernize\" a standard ResNet toward the design of a vision Transformer, and discover "
        "several key components that contribute to the performance difference along the way. The outcome of this "
        "exploration is a family of pure ConvNet models dubbed ConvNeXt. Constructed entirely from standard ConvNet "
        "modules, ConvNeXts compete favorably with Transformers in terms of accuracy and scalability, achieving 87.8% "
        "ImageNet top-1 accuracy and outperforming Swin Transformers on COCO detection and ADE20K segmentation, while "
        "maintaining the simplicity and efficiency of standard ConvNets."
    ),
    "FlashAttention_2022": (
        "Transformers are slow and memory-hungry on long sequences, since the time and memory complexity of "
        "self-attention are quadratic in sequence length. Approximate attention methods have attempted to address "
        "this problem by trading off model quality to reduce the compute complexity, but often do not achieve "
        "wall-clock speedup. We argue that a missing principle is making attention algorithms IO-aware -- accounting "
        "for reads and writes between levels of GPU memory. We propose FlashAttention, an IO-aware exact attention "
        "algorithm that uses tiling to reduce the number of memory reads/writes between GPU high bandwidth memory "
        "(HBM) and GPU on-chip SRAM. We analyze the IO complexity of FlashAttention, showing that it requires fewer "
        "HBM accesses than standard attention, and is optimal for a range of SRAM sizes. We also extend FlashAttention "
        "to block-sparse attention, yielding an approximate attention algorithm that is faster than any existing "
        "approximate attention method. FlashAttention trains Transformers faster than existing baselines: 15% "
        "end-to-end wall-clock speedup on BERT-large (seq. length 512) compared to the MLPerf 1.1 training speed "
        "record, 3$\\times$ speedup on GPT-2 (seq. length 1K), and 2.4$\\times$ speedup on long-range arena (seq. "
        "length 1K-4K). FlashAttention and block-sparse FlashAttention enable longer context in Transformers, yielding "
        "higher quality models (0.7 better perplexity on GPT-2 and 6.4 points of lift on long-document classification) "
        "and entirely new capabilities: the first Transformers to achieve better-than-chance performance on the Path-X "
        "challenge (seq. length 16K, 61.4% accuracy) and Path-256 (seq. length 64K, 63.1% accuracy)."
    ),
    "Khandelwal_ACL2018": (
        "We know very little about how neural language models (LM) use prior linguistic context. In this paper, we "
        "investigate the role of context in an LSTM LM, through ablation studies. Specifically, we analyze the "
        "increase in perplexity when prior context words are shuffled, replaced, or dropped. On two standard "
        "datasets, Penn Treebank and WikiText-2, we find that the model is capable of using about 200 tokens of "
        "context on average, but sharply distinguishes nearby context (recent 50 tokens) from the distant history. "
        "The model is highly sensitive to the order of words within the most recent sentence, but ignores word order "
        "in the long-range context (beyond 50 tokens), suggesting the distant past is modeled only as a rough semantic "
        "field or topic. We further find that the neural caching model (Grave et al., 2017b) especially helps the LSTM "
        "to copy words from within this distant context. Overall, our analysis not only provides a better understanding "
        "of how neural LMs use their context, but also sheds light on recent success from cache-based models."
    ),
    "Weiss_ACL2018": (
        "While Recurrent Neural Networks (RNNs) are famously known to be Turing complete, this relies on infinite "
        "precision in the states and unbounded computation time. We consider the case of RNNs with finite precision "
        "whose computation time is linear in the input length. Under these limitations, we show that different RNN "
        "variants have different computational power. In particular, we show that the LSTM and the Elman-RNN with "
        "ReLU activation are strictly stronger than the RNN with a squashing activation and the GRU. This is achieved "
        "because LSTMs and ReLU-RNNs can easily implement counting behavior. We show empirically that the LSTM does "
        "indeed learn to effectively use the counting mechanism."
    ),
    "Hahn_TACL2020": (
        "Transformers are emerging as the new workhorse of NLP, showing great success across tasks. Unlike LSTMs, "
        "transformers process input sequences entirely through self-attention. Previous work has suggested that the "
        "computational capabilities of self-attention to process hierarchical structures are limited. In this work, we "
        "mathematically investigate the computational power of self-attention to model formal languages. Across both "
        "soft and hard attention, we show strong theoretical limitations of the computational abilities of "
        "self-attention, finding that it cannot model periodic finite-state languages, nor hierarchical structure, "
        "unless the number of layers or heads increases with input length. These limitations seem surprising given the "
        "practical success of self-attention and the prominent role assigned to hierarchical structure in linguistics, "
        "suggesting that natural language can be approximated well with models that are too weak for the formal "
        "languages typically assumed in theoretical linguistics."
    ),
    "Merrill_ACL2019": (
        "Recent neural network architectures such as the basic recurrent neural network (RNN) and Gated Recurrent "
        "Unit (GRU) have gained prominence as end-to-end learning architectures for natural language processing tasks. "
        "But what is the computational power of such systems? We prove that finite precision RNNs with one hidden "
        "layer and ReLU activation and finite precision GRUs are exactly as computationally powerful as deterministic "
        "finite automata. Allowing arbitrary precision, we prove that RNNs with one hidden layer and ReLU activation "
        "are at least as computationally powerful as pushdown automata. If we also allow infinite precision, infinite "
        "edge weights, and nonlinear output activation functions, we prove that GRUs are at least as computationally "
        "powerful as pushdown automata. All results are shown constructively."
    ),
    "Sukhbaatar_NeurIPS2015": (
        "We introduce a neural network with a recurrent attention model over a possibly large external memory. The "
        "architecture is a form of Memory Network (Weston et al., 2015) but unlike the model in that work, it is "
        "trained end-to-end, and hence requires significantly less supervision during training, making it more generally "
        "applicable in realistic settings. It can also be seen as an extension of RNNsearch to the case where multiple "
        "computational steps (hops) are performed per output symbol. The flexibility of the model allows us to apply "
        "it to tasks as diverse as (synthetic) question answering and to language modeling. For the former our "
        "approach is competitive with Memory Networks, but with less supervision. For the latter, on the Penn TreeBank "
        "and Text8 datasets our approach demonstrates comparable performance to RNNs and LSTMs. In both cases we show "
        "that the key concept of multiple computational hops yields improved results."
    ),
    "UMAP_2018": (
        "UMAP (Uniform Manifold Approximation and Projection) is a novel manifold learning technique for dimension "
        "reduction. UMAP is constructed from a theoretical framework based in Riemannian geometry and algebraic "
        "topology. The result is a practical scalable algorithm that applies to real world data. The UMAP algorithm "
        "is competitive with t-SNE for visualization quality, and arguably preserves more of the global structure with "
        "superior run time performance. Furthermore, UMAP has no computational restrictions on embedding dimension, "
        "making it viable as a general purpose dimension reduction technique for machine learning."
    ),
}


def test_zero_false_positives_on_12_pre_ai_classics_and_clean_acl_manuscript():
    pc = _load_plain_check()
    pnc_dir = str(ROOT / "skills" / "paper-write" / "scripts")
    if pnc_dir not in sys.path:
        sys.path.insert(0, pnc_dir)
    import paper_narrative_checks as pnc  # noqa: E402

    for name, txt in PRE_AI_ABSTRACTS.items():
        res = pc.check_prose(txt, venue="auto")
        bw = [f for f in res["findings"] if f["severity"] in ("blocker", "warn")]
        assert bw == [], f"Unexpected blocker/warn FP on {name}: {bw}"
        assert res["audit_counts"]["blocker"] == 0 and res["audit_counts"]["warn"] == 0
        # Also verify 0 errors & 0 warnings in paper_narrative_checks on the full verbatim abstract
        tex = f"\\begin{{abstract}}\n{txt}\n\\end{{abstract}}\n"
        r_pnc = pnc.check_narrative_texts([(f"{name}.tex", tex)])
        assert r_pnc["errors"] == [] and r_pnc["warnings"] == [], f"Unexpected narrative FP on {name}: {r_pnc}"

    clean_acl = (
        "\\documentclass{article}\n\\usepackage{acl}\n\\begin{document}\n"
        "\\begin{abstract}We measure context sensitivity in recurrent language models by perturbing prior tokens. "
        "Perplexity rises sharply under local shuffling but changes little beyond fifty tokens.\\end{abstract}\n"
        "\\section{Introduction}\nLanguage models condition on long histories, yet the effective span of word-order "
        "information remains poorly characterized. We isolate local and distant context through controlled perturbations "
        "and evaluate on Penn Treebank and WikiText-2.\n"
        "\\section{Method}\nFor each evaluation prefix, we shuffle or drop tokens outside a window of $k$ words. "
        "Our code is available at \\url{https://github.com/anonymous/context-probe}.\n"
        "\\section{Experiments}\nWindowed shuffling raises perplexity by 18.4 points when $k=10$ (paired bootstrap $p < 0.01$, "
        "95\\% CI [17.1, 19.8]), significantly outperforming unconditioned baselines. Beyond 50 tokens, shuffling causes "
        "less than 0.6 points of change, indicating a clear boundary where exact order fails to transfer.\n"
        "\\section{Limitations}\nOur perturbations evaluate English corpora and recurrent checkpoints only; failure modes on "
        "morphologically rich languages and long-context transformers remain outside this study.\n"
        "\\end{document}\n"
    )
    res_acl = pc.check_prose(clean_acl, venue="acl")
    bw_acl = [f for f in res_acl["findings"] if f["severity"] in ("blocker", "warn")]
    assert bw_acl == [], f"Clean ACL manuscript triggered FP: {bw_acl}"
    assert res_acl["doc_scope"] == "manuscript" and res_acl["audit_risk"] == "low"


def test_high_recall_on_all_13_new_rules_and_arr_blockers():
    pc = _load_plain_check()

    # 1. Intro cliché + rigid contribution + acronym inflation + AI vocab + evasive spin + unsupported significantly
    ai_draft = (
        "\\begin{abstract}In recent years, deep learning has achieved remarkable breakthroughs across a wide range of tasks. "
        "We delve into a tapestry of methods that seamlessly bridge domains.\\end{abstract}\n"
        "\\section{Introduction}\n"
        "In recent years, our system plays an increasingly important role. We introduce Adaptive Context Routing (ACR), "
        "Dynamic Memory Alignment (DMA), and Unified Spectral Projection (USP). "
        "First, we propose ACR for scaling. Second, we introduce DMA for memory. Third, extensive experiments validate our method.\n"
        "\\section{Experiments}\n"
        "Our model significantly outperforms every prior baseline on Benchmark X. "
        "On Benchmark Y, our score is slightly lower yet competitive, showing negligible degradation.\n"
    )
    res_ai = pc.check_prose(ai_draft)
    codes = {f["code"] for f in res_ai["findings"]}
    for must in ("STRUCT-INTRO-CLICHE", "STRUCT-RIGID-CONTRIB", "STRUCT-ACRONYM-INFLATION", "RHET-AI-VOCAB", "RHET-UNSUPPORTED-SIGNIFICANT", "RHET-EVASIVE-SPIN"):
        assert must in codes, (must, codes)
    for f in res_ai["findings"]:
        assert f.get("rewrite") and f.get("line", 0) >= 1

    # 2. Rhythm long-run + uniform cadence + booster density
    long_sent = "Moreover, " + " ".join(["token"] * 33) + "."
    uniform_text = "\n\n".join([" ".join([long_sent] * 4)] * 5)
    uniform_text += " Notably, furthermore, crucially, fundamentally, remarkably, compellingly, dramatically we observe gains."
    res_rhy = pc.check_prose(uniform_text)
    rcodes = {f["code"] for f in res_rhy["findings"]}
    assert "RHYTHM-LONG-RUN" in rcodes
    assert "RHYTHM-UNIFORM-CADENCE" in rcodes
    assert "RHET-BOOSTER-DENSITY" in rcodes

    # 3. ACL ARR blockers: missing Limitations, contaminated Limitations, anonymity leak, no boundary honesty
    arr_bad = (
        "\\documentclass{article}\n\\usepackage{acl}\n\\begin{document}\n"
        "\\section{Introduction}\n" + ("Our system works cleanly across every setting. " * 25) + "\n"
        "\\section{Method}\nAs shown in our previous work \\cite{self2024}, code is at https://github.com/realauthor/proj.\n"
        "\\section{Experiments}\n" + ("Scores rise consistently on all tasks. " * 25) + "\n"
        "\\section*{Acknowledgments}\nWe thank Grant 12345.\n"
        "\\end{document}\n"
    )
    res_arr = pc.check_prose(arr_bad, venue="acl")
    acodes = {f["code"] for f in res_arr["findings"]}
    assert "ARR-LIMITATIONS-MISSING" in acodes
    assert "ARR-ANONYMITY-LEAK" in acodes
    assert "ARR-NO-BOUNDARY-HONESTY" in acodes
    assert res_arr["audit_risk"] == "high"

    arr_contam = (
        "\\documentclass{article}\n\\usepackage{acl}\n\\begin{document}\n"
        "\\section{Introduction}\nA.\n\\section{Method}\nB.\n\\section{Experiments}\nC.\n"
        "\\section{Limitations}\nOur method fails on long inputs.\n"
        "\\begin{table}\\begin{tabular}{cc}a&b\\end{tabular}\\end{table}\n\\end{document}\n"
    )
    assert "ARR-LIMITATIONS-CONTAMINATED" in {f["code"] for f in pc.check_prose(arr_contam, venue="acl")["findings"]}


def test_hard_negatives_percent_plain_text_terms_proofs_multifile_and_zh_chat(tmp_path: Path):
    pc = _load_plain_check()

    # 1. Plain text `90%` must NOT swallow the rest of the line!
    plain_pct = "Accuracy reaches 90% and we delve into the tapestry of representations."
    res_pct = pc.check_prose(plain_pct)
    assert res_pct["is_latex"] is False
    assert any(f["code"] == "RHET-AI-VOCAB" for f in res_pct["findings"])

    # 2. Standard ML terms (`additive Gaussian noise`, `surrogate loss`, `bandit arm`, `hyperparameter sweep`) exempt from H05/H06
    ml_terms = "We minimize a surrogate loss under additive Gaussian noise using a bandit arm and a hyperparameter sweep."
    res_ml = pc.check_prose(ml_terms)
    ml_codes = {f["code"] for f in res_ml["findings"]}
    assert "H05-coined-label" not in ml_codes and "H06-draft-label" not in ml_codes

    # 3. Theorem/proof environments exempt from H07-proof-register
    proof_tex = "\\section{Theory}\n\\begin{proof}This reduces to the identity whenever $x=0$ and recovers the bound.\\end{proof}\n"
    assert "H07-proof-register" not in {f["code"] for f in pc.check_prose(proof_tex)["findings"]}

    # 4. Multi-file `\input{}` expansion matches monolithic text identically
    (tmp_path / "sec1.tex").write_text("\\section{Introduction}\n" + " ".join(["word"] * 35) + ". " + " ".join(["word"] * 35) + ".\n", encoding="utf-8")
    (tmp_path / "sec2.tex").write_text(" ".join(["word"] * 35) + ".\n", encoding="utf-8")
    main_f = tmp_path / "main.tex"
    main_f.write_text("\\documentclass{article}\\begin{document}\\input{sec1}\\input{sec2}\\end{document}\n", encoding="utf-8")
    expanded = pc.load_text_with_inputs(main_f)
    assert "RHYTHM-LONG-RUN" in {f["code"] for f in pc.check_prose(expanded)["findings"]}

    # 5. Chinese A/B good example from plain-language-and-habits.md:44 triggers 0 CHAT-ORPHAN-OPTION
    good_zh = "下一步二选一（建议选 A）：A：本地 5090 补局部短卷积（约 6 分钟）；B：直接上 50M 跑 L4 对照（约 2 小时）。"
    assert not any(f["code"] == "CHAT-ORPHAN-OPTION" for f in pc.check_chat(good_zh)["findings"])

    # 6. Non-significant p-value (p = 0.82) MUST still trigger RHET-UNSUPPORTED-SIGNIFICANT even when paired t-test is cited!
    bad_p = "Our method significantly outperforms the baseline across all settings (p = 0.82)."
    assert any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in pc.check_prose(bad_p)["findings"])
    bad_p_named = "Our method significantly outperforms the baseline (paired t-test, p = 0.82)."
    assert any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in pc.check_prose(bad_p_named)["findings"])
    for bypass in (
        "Our method significantly outperforms the baseline (p = 8.2e-1).",
        "Our method significantly outperforms the baseline (p < 0.5).",
    ):
        assert any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in pc.check_prose(bypass)["findings"]), bypass
    good_p = "Our method significantly outperforms the baseline across all settings (paired t-test, p < 0.01)."
    assert not any(f["code"] == "RHET-UNSUPPORTED-SIGNIFICANT" for f in pc.check_prose(good_p)["findings"])

    # 7. Substring `anon` in `CanonicalLab` and `\usepackage[final]{graphicx}` MUST NOT disable ARR-ANONYMITY-LEAK
    sneaky_anon = (
        "\\documentclass{article}\n\\usepackage[final]{graphicx}\n\\usepackage{acl}\n\\begin{document}\n"
        "\\section{Introduction}\nIntro.\n\\section{Method}\nCode at https://github.com/CanonicalLab/proj.\n"
        "\\section{Experiments}\nResults.\n\\section{Limitations}\nFails on OOD inputs.\n\\end{document}\n"
    )
    assert any(f["code"] == "ARR-ANONYMITY-LEAK" for f in pc.check_prose(sneaky_anon, venue="acl")["findings"])

    # 8. Deep anti-AI syntax detectors: RHET-PARTICIPLE-TAIL & RHYTHM-SYMMETRY-CRUTCH (EN + ZH)
    subtle_ai_en = (
        "Our model reaches 85.3% on Benchmark A, demonstrating the effectiveness of subspace projection. "
        "Under shift, error drops 41%, underscoring the importance of geometric priors. "
        "Rather than optimizing all 64 dimensions, we restrict updates to a 3-D dome. "
        "While baseline methods drift into ambient noise, our solver remains on the manifold. "
        "Instead of relying on prior anchors, our solver starts cold. "
        "Not only does it lower error, but it also halves runtime."
    )
    scodes = {f["code"] for f in pc.check_prose(subtle_ai_en)["findings"]}
    assert "RHET-PARTICIPLE-TAIL" in scodes and "RHYTHM-SYMMETRY-CRUTCH" in scodes

    subtle_ai_zh = "该方法不是依赖大算力，而是利用流形约束。旧版本既保留立体感又兼顾留白。该方案并非工程技巧，而是几何必然。"
    assert "RHYTHM-SYMMETRY-CRUTCH" in {f["code"] for f in pc.check_prose(subtle_ai_zh)["findings"]}
