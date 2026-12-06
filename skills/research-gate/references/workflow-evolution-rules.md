# 意图驱动的形式化工作流演进（Hilbert Formalization RSI）

工作流服务于科学发现与诚实论证，遵循**希尔伯特形式化原则（*Wir müssen wissen, wir werden wissen*）**：每当出现重复的研究盲区、幻觉或状态机漏洞时，不堆砌提示词口号或脆弱词表，而是将其转化为可判定的数学、语义或状态机门禁（见 [formal-verification-pyramid.md](formal-verification-pyramid.md)），并保留人工审定护栏（**禁止无人值守自动重写 `SKILL.md` 全文，每条门禁必须配齐正反例变异单测**）。

## 一、核心演进准则

1. **以形式化门禁替代提示词唠叨，严分 `solve` 与 `paper`**（定义见 [SKILL.md](../SKILL.md)）：将未来动作泄漏、零残差偏置、并发租约竞态与跨零 CI 夸大固化进 `formal_check.py`、`RuleBasedStateMachine` 或 `verify_manuscript_formal.py`；命题过大或连续两轮未过线时调用 `program.py decompose` 拆解可判定子命题并派发 3 路只读 `independent-reviewer`，而非盲调超参。
2. **反形式主义剧场与正反双测**：检验必须作用于真实算子/状态转移或 `reference/` AST 常量；每次新增或修改门禁均须在 `tests/` 同时覆盖**正例**（含诚实阴性结果、极简模型）与**故意破坏不变量的反例变异**。

## 二、项目专属补丁（`@rds-patch`）隔离与升格

单项目缺口优先复用参数化入口；确需定制时放入 `<项目>/.agents/patches/<name>.{py,sh,md}`，文件前 15 行标注：
```text
# @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
```
在 `>= 2` 个项目复现时经研究者拍板升格为带正反例单测的 `rds-v7` 核心能力并删原补丁；超 30 天未升格或已被形式化门禁覆盖时由 `doctor.py --retro` 提示退役。

## 三、五步形式化 RSI 闭环

1. **扫描瓶颈**：运行 `python scripts/doctor.py --project <项目> --retro` 盘点四层形式化覆盖率、未拆解命题与补丁状态。
2. **对齐意图**：核心边界或 `SKILL.md` 变更须经研究者确认（`AGENTS.md <= 60` 行、`SKILL.md <= 80` 行）。
3. **隔离实现**：在独立 `git worktree` 实现可判定门禁并配齐正反例单测，同步删去被替代的旧启发式规则。
4. **双门禁验收**：通过 `python -B scripts/check_routes.py --repo-only` 与 `python -B -m pytest -p no:cacheprovider`（零 `.pyc`/`.hypothesis`、零本地路径泄漏）。
5. **合并与同步**：追加 `workflow_updates.jsonl`（单项目填 `"projects": ["<项目>"]`），运行 `scripts/sync_skills.py` 与 `magpie library sync`。
