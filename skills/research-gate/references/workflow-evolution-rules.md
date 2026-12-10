# 意图驱动的形式化工作流演进（Hilbert Formalization RSI · Inverted Trust Pyramid）

所有工作流演进与代码重构均须服从仓库权威纲领 [CHARTER.md](../../../CHARTER.md)（三层边界、上下文与模块体积预算、形式化硬门禁优先于词表巡逻、声明式 `triggers.json` 路由与正反双测准入）。本文件结合**倒置信任金字塔**与**五步形式化 RSI 闭环**规范自我修改；严禁无人值守重写 `SKILL.md` 全文。

## 一、五条工程演化铁律（倒置信任金字塔）

1. **教训编入结构，随后删文本指令**：同一纠错写到第二次，立即转为确定性脚本、Schema、Lint 或 CI 门禁，**并删除对应的文字提醒**——留在提示词里的重复叮嘱本身就是结构缺位的症状。99% 防线压到底层确定性检查（测试 / AST / 数值对拍 / Lean / 物理图门禁），`AGENTS.md` 与 `SKILL.md` 只保留最薄判断层。
2. **先减法再加法（Subtract Before You Add）**：扩能力前先删死代码、旧兼容层与低信号规则；新接口定型即全量迁移调用方并删除旧接口。随基础模型能力增强，定期删除不再触发失败的冗余提示词。
3. **三时标记忆自演化**：
   - 会话末 **`reflect`**：记录纠错前先问「能否直接写成结构化门禁？」——一次性事实进知识库，反复出现的缺陷进脚本或单测；
   - 定期 **`meditate`**：由只读 Auditor 扫描过期/重复/冗余规则（不足 3 项早退），再蒸馏跨笔记原则并删低信噪比条目；
   - 偶发 **`ruminate`**：批量检索历史会话（`obelisk`）挖掘重复人工纠错。
4. **先疑状态再疑代码 + 行为级「最常骗人清单」**：排障严守 `状态/锁 -> 环境 -> 配置 -> 持久化文件 -> 代码` 顺序，优先保证操作幂等、共享状态串行/隔离；每个门禁文档必须明示**最常出现假通过的盲区**（例如：离线文献校验跳过、超大结果文件静默丢弃、只跟上一版比的 ETA 漂移、物理 0 缺陷但叙事脱节的图）。
5. **真异构模型对抗审查 + 单行 TSV 决策账**：跨模型审查须调用不同模型家族 CLI（严禁同模型自审），先亮明作者意图再按 `Act / Consider / Noted / Dismissed` 分级裁决；长跑自主演进用单行 TSV（`ts / phase / decision / why / evidence / result`）记指针证据，不堆长篇流水账。

## 二、项目专属补丁（`@rds-patch`）隔离与升格

单项目缺口优先使用参数化配置（`paper_gate.json`、`knowledge_synonyms.json`）；确需定制脚本或规则时放入 `<项目>/.agents/patches/<name>.{py,sh,md}`，文件前 15 行标注：
```text
# @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
```
在 `>= 2` 个项目复现时经研究者拍板升格为带正反例单测的 `rds-v7` 核心能力并删原补丁；超 30 天未升格或已被 [formal-verification-pyramid.md](formal-verification-pyramid.md) 门禁覆盖时由 `doctor.py --retro` 提示退役。

## 三、五步形式化 RSI 闭环

1. **扫描瓶颈**：运行 `python scripts/doctor.py --project <项目> --retro` 盘点四层形式化覆盖率、未拆解命题与补丁状态。
2. **对齐纲领**：核心边界或 `SKILL.md` 变更须经研究者确认，并核对 [CHARTER.md](../../../CHARTER.md) 全部硬预算（`AGENTS.md`/`SKILL.md <= 60` 行、`must_read <= 2` 文件且 `<= 12 KB`、Python 模块 `<= 1,000` 行）。
3. **先删后加 + 隔离验证**：对提示词或核心门禁改动，先在独立目录做正反对照/隔离验证；在独立分支或 `git worktree` 实现可判定门禁并配齐正反例变异单测，同步删除被替代的旧启发式规则或冗余说明。
4. **范围门禁与全量验收**：先查 `git diff --stat` 防改动越界，确保零 `.pyc`/缓存残留、零本地路径泄漏，通过 `python -B scripts/check_routes.py --repo-only`、`tests/test_doc_hygiene.py`、`tests/test_readme_contract.py`、`tests/test_workflow_wiring_and_dead_branches.py` 与全量 `pytest -p no:cacheprovider`。
5. **合并与同步**：追加 `workflow_updates.jsonl`（单项目填 `"projects": ["<项目>"]`），运行 `rds sync` 同步安装镜像。
