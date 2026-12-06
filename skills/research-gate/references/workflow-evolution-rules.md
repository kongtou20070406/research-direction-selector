# 意图驱动的形式化工作流演进（Hilbert Formalization RSI）

所有工作流演进与代码重构均须服从仓库权威纲领 [CHARTER.md](../../../CHARTER.md)（三层边界、上下文与模块体积预算、形式化硬门禁优先于词表巡逻、声明式 `triggers.json` 路由与正反双测准入）。本文件仅规定**单项目补丁隔离**与**五步 RSI 闭环**；严禁无人值守重写 `SKILL.md` 全文。

## 一、项目专属补丁（`@rds-patch`）隔离与升格

单项目缺口优先使用参数化配置（`paper_gate.json`、`knowledge_synonyms.json`）；确需定制脚本或规则时放入 `<项目>/.agents/patches/<name>.{py,sh,md}`，文件前 15 行标注：
```text
# @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
```
在 `>= 2` 个项目复现时经研究者拍板升格为带正反例单测的 `rds-v7` 核心能力并删原补丁；超 30 天未升格或已被 [formal-verification-pyramid.md](formal-verification-pyramid.md) 门禁覆盖时由 `doctor.py --retro` 提示退役。

## 二、五步形式化 RSI 闭环

1. **扫描瓶颈**：运行 `python scripts/doctor.py --project <项目> --retro` 盘点四层形式化覆盖率、未拆解命题与补丁状态。
2. **对齐纲领**：核心边界或 `SKILL.md` 变更须经研究者确认，并核对 [CHARTER.md](../../../CHARTER.md) 全部硬预算（`AGENTS.md`/`SKILL.md <= 60` 行、`must_read <= 2` 文件且 `<= 12 KB`、Python 模块 `<= 1,000` 行）。
3. **加新删旧**：在独立 `git worktree` 实现可判定门禁并配齐正反例变异单测，同步删除被替代的旧启发式规则或冗余说明。
4. **全门禁验收**：零 `.pyc`/缓存残留、零本地路径泄漏，通过 `python -B scripts/check_routes.py --repo-only`、`tests/test_doc_hygiene.py`、`tests/test_readme_contract.py` 与全量 `pytest -p no:cacheprovider`。
5. **合并与同步**：追加 `workflow_updates.jsonl`（单项目填 `"projects": ["<项目>"]`），运行 `python scripts/sync_skills.py` 同步安装镜像。
