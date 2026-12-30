# Systems & Hardware Infrastructure Toolkit

On-demand capability toolkit for systems, compilers, custom kernels, distributed runtimes, and hardware-efficiency work inside **any** research project (projects stay undivided; invoke this toolkit whenever optimizing or benchmarking systems artifacts).

## 1. Correctness Oracle and Bottleneck First

1. **Oracle before speed:** Define an exact semantic or numerical correctness oracle (e.g., clean `reference/` forward+backward parity, deterministic trace equivalence, or differential reference implementation) **before** optimizing kernels, schedulers, or allocators. Process `exit 0` or valid JSON without oracle verification is never evidence of correctness.
2. **Proofline Roofline (`<= 3x` floor), Dual-IR simulation & VRAM-vs-time toggle:** Model performance and memory as *simulation under physical constraints* via Proofline Roofline (`<= 3x` fusion floor)—separate semantic front-end extraction from hardware lowering, validate on **natural input distributions** (`--data-fill natural`, never distorted zero/constant `FakeTensor` fills on value-sensitive ops), and declare `--objective time|vram|balanced` (`--peak-vram-gb`, `--vram-cap-gb`, and `--disable-vram-tradeoff` to toggle activation-rematerialization slack) via `rds efficiency` before writing custom kernels or launching `>=15m` GPU runs.
3. **Matched baselines and isolation:** Measure speedups on identical hardware, precision, warm-up, batch/sequence shapes, and memory budgets; isolate GPU/CPU slots via `rds resources preflight` leases so co-located noise never contaminates timing.

## 2. Tail Metrics, Resource Accounting, and Failure / Threat Model

1. **Report distributions, not only averages:** Record `p50 / p95 / p99` tail latency, peak memory / HBM footprint, throughput, and worst-case trace alongside mean numbers; expose regimes where the optimization stops helping or regresses.
2. **State the failure and threat model explicitly:** Document concurrency assumptions, crash/recovery invariants, numerical tolerance bounds, and workload regimes outside the guaranteed envelope.
3. **Cross-disciplinary prior art:** Run `rds frontier align --toolkit systems "<bottleneck>"` (OpenAlex + arXiv) so systems venues (`OSDI`, `SOSP`, `ASPLOS`, `VLDB`, `MLSys`, `EuroSys`) are checked alongside arXiv preprints.

## 3. Manuscript & Delivery Alignment

- **Paper craft:** Use `rds brief --venue systems` for systems-focused sections; `paper_gate` auto-detects pure-systems vs. hybrid ML+Math+Systems manuscripts directly from `.tex` content without requiring project-level labels (per-manuscript override via `"toolkits": ["systems"]` in `paper_gate.json`).
- **Lean separation:** Keep clean algorithmic logic in `reference/` and device/system optimizations in `engine/` behind deterministic parity tests.
