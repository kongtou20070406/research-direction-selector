# 意图驱动的形式化工作流演进（Hilbert Formalization RSI · Inverted Trust Pyramid）

所有工作流演进与重构均服从 [CHARTER.md](../../../CHARTER.md)，结合**倒置信任金字塔**与**五步 RSI 闭环**规范自我修改；严禁无人值守重写 `SKILL.md` 全文。

## 一、五条工程演化铁律（倒置信任金字塔）

1. **教训编入结构，随后删文本指令**：同一纠错出现第二次，转为确定性脚本、Schema、Lint 或 CI 门禁并**删除对应文字提醒**；99% 防线压到底层确定性检查，`AGENTS.md`/`SKILL.md` 仅留最薄判断层。
2. **先减法再加法 · 禁借口注释与跨代规则修剪**：扩能力前先删死代码、旧兼容层与低信号规则；**严禁无外部真源锚点的借口注释**（`workaround`/`hack`/`compat`/`TODO`/`FIXME` 等），注释只留可核验外链锚点（`URL`/`arXiv:`/`PR#`/`Issue#`/`ADR-`/`obelisk:`/`Eq.()`）或改为 `assert`/单测；每次模型代际升级后运行 `rds doctor --hygiene` 批量修剪过时规则与冗余提示词。
3. **三时标记忆自演化**：会话末 **`reflect`**（一次事实进知识库，重复缺陷进脚本/单测）；定期 **`meditate`**（只读 Auditor 扫过期/冗余规则，不足 3 项早退）；偶发 **`ruminate`**（经 `obelisk` 挖掘跨会话重复人工纠错）。
4. **先疑状态再疑代码 + 假通过盲区清单**：排障严守 `状态/锁 -> 环境 -> 配置 -> 持久化文件 -> 代码` 顺序；每个门禁文档须明示常见假通过盲区（离线跳过校验、超大文件静默略过、相对上版基准漂移、物理无缺但叙事脱节的图）。
5. **真异构对抗审查 + 单行 TSV 决策账**：跨模型审查须调不同模型家族 CLI（禁自审），按 `Act / Consider / Noted / Dismissed` 裁决；长程演进用单行 TSV（`ts / phase / decision / why / evidence / result`）记指针证据。

## 二、项目专属补丁（`@rds-patch`）隔离与升格

单项目缺口优先用参数化配置（`paper_gate.json`、`knowledge_synonyms.json`）；确需定制时放 `<项目>/.agents/patches/<name>.{py,sh,md}` 并在前 15 行标注：
```text
# @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
```
在 `>= 2` 项目复现时经研究者拍板升格为带正反例单测的核心能力并删原补丁；超 30 天未升格或已被 [formal-verification-pyramid.md](formal-verification-pyramid.md) 覆盖时由 `doctor.py --retro` 提示退役。

## 三、五步形式化 RSI 闭环

1. **扫描**：运行 `python scripts/doctor.py --env --no-tasks` 与 `python -B tests/sim/replay_harness.py` 盘点四层覆盖率、工具链状态与回归不变量。
2. **对齐**：核心边界或 `SKILL.md` 变更须经研究者确认，并核对 [CHARTER.md](../../../CHARTER.md) 硬预算。
3. **先删后加 + 隔离验证**：在独立分支/`git worktree` 实现可判定门禁并配正反例变异单测，同步删除被替代的旧规则。
4. **验收**：查 `git diff --stat`、保证零 `.pyc`/缓存与路径泄漏，跑通 `python -B tests/helpers/routes_check.py --repo-only`、`tests/test_doc_hygiene.py`、`tests/test_readme_contract.py`、`tests/test_workflow_wiring_and_dead_branches.py` 与 `pytest -p no:cacheprovider`。
5. **同步**：追加 `workflow_updates.jsonl`（单项目填 `"projects": ["<项目>"]`）并运行 `rds sync`。
