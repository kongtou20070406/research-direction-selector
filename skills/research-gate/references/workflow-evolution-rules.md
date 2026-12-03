# 意图驱动的形式化工作流演进（Hilbert Formalization RSI）

工作流的目标是服务科学发现与诚实论证，而非充当死盯脚本行数或禁用词表的被动看门人。本仓库保留 [agent-workflow-evidence.md](agent-workflow-evidence.md) E3/E4/E12 的实证安全护栏（**禁止无人值守自动改写 `SKILL.md` 全文，每一条自动门禁必须配齐正反例变异单测**），同时将演进核心升级为**希尔伯特形式化原则（*Wir müssen wissen, wir werden wissen*）**：**每当出现重复的研究盲区、幻觉或状态机漏洞时，不再往提示词里堆砌口号或脆弱词表，而是将其转化为可判定的数学、语义或状态机检验**（详见 [formal-verification-pyramid.md](formal-verification-pyramid.md)）。

## 一、三条核心准则

1. **严格区分「攻关难题（`solve`）」与「产出论文（`paper`）」**：
   - **攻关难题（`solve` — 说服自己）**：只需最快证伪或确证机制本身的干净证据——3 行反例、单种子/玩具环境受控因果探针、`Hypothesis` 性质检验、`Z3 unsat` 步进界或零 GPU `Proofline` 瓶颈下界（`formal_check.py --mode solve`）。严禁把同行评审仪式（外部基线矩阵、三种子大表、`TABLE_PLAN`、审稿防御焦虑）泄漏进探索期；辅助引理允许暂留 `sorry`。
   - **产出论文（`paper` — 说服怀疑的同行）**：机制确证后再切换至外部证明标准——公开基准、同配方基线、三种子纯 IEEE FP32 配对 95% 置信区间、零 `sorry`/隐式公理（`formal_check.py --mode paper`）、正文论断与 `RESULTS.json` 置信区间符号及加速比的代数一致性（`verify_manuscript_formal.py`）。置信区间跨零或阴性结果如实陈述，门禁对诚实零结果与单算式经验论文保持零误报。
2. **以可判定形式化门禁替代提示词唠叨，以「大拆小、小合大」替代盲调或死锁**：
   - 遇到未来动作泄漏、零残差偏置、并发租约竞态或夸大显著性等盲区，直接固化进 `formal_check.py`（`Hypothesis` / `Z3` / `Lean 4` + AST 符号绑定 / `Proofline`）、`RuleBasedStateMachine` 或 `verify_manuscript_formal.py` 代数校验，并淘汰过时的字面量词表与死板符号计数。
   - 当命题过大或主线连续两轮未过判错线（`data_shortcut_probe.py --check-stall-history`），不靠盲调第 3 组超参，也不只报死胡同错误，而是调用 `program.py decompose <program.json> --id <prop_id>` 拆解可判定子命题（同一路线内合取 AND、跨路线析取 OR），并发派发 3 路只读 `independent-reviewer`（Z3/Python 必要前提反例搜索、弱化中间引理拆解、`Proofline`/CPU 竞争瓶颈诊断）。
3. **反形式主义剧场与双样本验证（E3/E4/E12）**：
   - 任何形式化检验必须作用于真实算子/状态转移或 `reference/` AST 常量，禁止把待证结论当假设重抄一遍。
   - 每新增或修改一条门禁，必须在 `tests/` 同时提供**正例**（含诚实阴性结果、单算式最简模型、合法幅值差异开环数据）与**反例变异**（故意偷看 `a_{t+1}`、`f(c,0)!=0`、`gamma>1`、跨零 CI 宣称显著领先），确保真漏洞必拦、诚实科学零误伤。

## 二、项目专属补丁（`@rds-patch`）隔离与升格机制

单项目临时需求优先复用现有参数化入口（如 `colab_hub.py --extra-pack/--setup-cmd/--after/warm`、`formal_check.py`、`program.py decompose`）；确属单项目专属缺口时，不写无标记平行 `colab_*.sh`/`sniper_*.sh` 壳子，也不污染全局规则：

1. **项目内打标隔离**：放入 `<项目>/.agents/patches/<name>.{py,sh,md}`，文件前 15 行内注明：
   ```text
   # @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
   ```
2. **升格与退役**：在 `>= 2` 个项目复现或确属通用能力时，经研究者拍板后抽象为带正反例单测的 `rds-v7` 核心能力并删除原补丁；超过 30 天未升格或已被形式化门禁取代时，由 `doctor.py --retro` 提示清理。

## 三、意图驱动的五步形式化 RSI 闭环

1. **0-token 形式化覆盖与瓶颈扫描**：运行 `scripts/doctor.py --project <项目> --retro`，自动盘点四层形式化验证覆盖率（`Hypothesis` / `Z3` / `Lean 4` / `Proofline` / `formal_check.py`）、`program.json` 未拆解大命题（`too_big` / `resplit`）、worker/门禁真实失败模式与补丁状态。
2. **研究者对齐意图**：涉及核心方向、边界变更或 `SKILL.md` 规则调整时由研究者拍板，严禁无人值守整篇重写 `SKILL.md`（保持入口文件精炼，`AGENTS.md <= 60` 行、`SKILL.md <= 80` 行）。
3. **隔离分支形式化实现**：在独立 `git worktree` 中将模糊经验转化为可判定门禁或拆解工具，配齐正反例变异测试，同时删掉被替代的启发式正则或旧规则。
4. **机械与路由双门禁验收**：通过 `scripts/check_routes.py --repo-only`、全量 `pytest -p no:cacheprovider`（零 `.pyc`/`.hypothesis` 残留、零本地隐私路径）及必要的 `eval_skill_use.py --compare-ref main` 校验。
5. **合并热更新与旧启发式退役**：合入主干后追加 `workflow_updates.jsonl`（单项目填 `"projects": ["<项目>"]`），同步技能镜像并清理已被形式化门禁覆盖的提示词补丁。
