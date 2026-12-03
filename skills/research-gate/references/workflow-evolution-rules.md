# 工作流改版与 RSI 自我改进纲领

工作流用于减少重复杂务与跨会话信息丢失，避免让人手工维护流程。**本仓库明确不追求无人值守自动改写规则或脚本**（依据 [agent-workflow-evidence.md](agent-workflow-evidence.md) E3/E4/E12：模型自生成 Skill 与整篇重写规则都会导致退化，未配正反例测试的门禁误报率高），而是采用「0-token 证据观察 -> 人工拍板 -> 隔离小步修改与双门禁 -> 热更新广播 -> 定期做减法退役」的手工 RSI 闭环。

## 一、三条核心准绳

1. **三种模式与防混淆**：`probe`（零配置快验）/ `paper`（单篇短任务，零胶水脚本）/ `program`（长远研究树）。通用 4 条底线留在这里，领域禁令留各项目 `GOAL.md`、`NOTEBOOK.md` 或 `.agents/brief.json`。
2. **讨论清再开跑，禁实验挂账**：实验卡开跑前讨论清假说、基线与证伪线，不靠“盲试挂账”碰运气；`% gate-sorry` 与 `TBD` 仅用于进行中的论文草稿待补数字，且在 `--no-sorry` 定稿时清零。
3. **先看真摩擦，先做减法**：改前对照真实报错或 `doctor.py --retro`；优先删旧规则、修误报或改配置，不轻易增脚本。保持 `AGENTS.md <= 60` 行、`SKILL.md <= 80` 行，单次只做小步增量（动核心原则与触发范围须经用户拍板），机械门禁配正反例单测，绝不整篇重写 `SKILL.md`。

## 二、引导模型不手搓：项目专属补丁标记与升格机制

遇到现有工作流没覆盖的需求时，**禁止在项目根目录或 `scripts/` 随手写无标记的平行壳子（如 `colab_job_v5.sh`、`sniper_*.sh` 或一次性审稿提示词）**。按以下三步决定改动落点：

1. **先查参数化复用**：先确认 `rds-v7` 现有参数能否直接满足（如 `colab_hub.py --extra-pack/--setup-cmd/--after/warm/estimate`、`review_panel.py`、`dispatch_gpt.py --session-*`）。能复用则不写新脚本。
2. **确属单项目刚需 -> 打标写入项目专属补丁（不污染全局）**：
   - **项目内补丁（首选）**：放入 `<项目>/.agents/patches/<name>.{py,sh,md}`，文件前 15 行内必须含机器可读标记：
     ```text
     # @rds-patch project=<项目名> id=<短标识> date=<YYYY-MM-DD> reason="<真实缺口>" promote_if=">=2 projects or core gap"
     ```
     `doctor.py --retro` 与 `accept_worker_deliverable.py` 会放行 `.agents/patches/` 并自动登记追踪，同时拦截/告警项目其余位置未标记的平行 `colab_*.sh`/`sniper_*.sh`。
   - **RDS 侧定向补丁（核心工具确缺旋钮时）**：只加默认关闭的显式 opt-in 开关（不改其他项目默认行为），在代码处标 `# @rds-patch project=<项目名> id=<短标识>`；如需热更新广播，在 `workflow_updates.jsonl` 里写 `"projects": ["<项目名>"]` 限定只对该项目会话生效。
3. **自我革新升格与退役**：
   - **升格（Promote）**：某项项目补丁在 `>= 2` 个项目重复出现，或在单项目验证稳定且属通用能力时，经研究者拍板后合入 `rds-v7` 主干并补单测，随即**删除原项目补丁**。
   - **退役（Retire）**：项目补丁超过 30 天未升格、或所属项目归档/已被新功能取代时，`doctor.py --retro` 自动提醒复审并清理，保持工作流有进有出。

## 三、五步手工 RSI 自我改进流程

1. **0-token 证据采集**：运行 `scripts/doctor.py --project <项目> --retro` 或查看指挥台 RSI 卡片，按需抽查近期跨会话重复手搓脚本、Colab/worker 失败模式与路由命中情况；每次只收拢 `<= 3` 条带证据路径的提案（至少包含 1 条减法或退役审视）。
2. **人工拍板（过改前四问）**：由研究者明确选定改哪条、删哪条、暂缓哪条；不未经确认修改核心原则、触发范围或删减已验证承重机制。
3. **隔离分支小步改动**：若 `RDS_ColabHub_Daemon` 等后台守护进程在跑，使用独立 `git worktree` 开发，避免中间态触发自重载；只做最小增量修改，并把本次修掉的真实口语摩擦补成 1 条 `tests/` 或 `tests/skill_eval/` 回归用例。
4. **双门禁验收**：
   - 机械门禁：`scripts/check_routes.py --repo-only` + `pytest` 全量单测 + 跨平台 CI（含 Windows 无弹窗与路径兼容）。
   - 行为门禁：凡改动 `SKILL.md` 或 `triggers.json`，按需运行 `scripts/eval_skill_use.py <cases.json> --compare-ref main`，`protected` 用例零退化方可合并。
5. **合并即热更新与减法收口**：squash 合并至主干后，追加 1 条精炼条目至 `workflow_updates.jsonl`（全局省略 `projects`，单项目定向填 `"projects": ["<项目>"]`），同步全部工具链与看板，让在跑会话下一轮无感生效，并清理已过时广播条目。

## 四、改前四问（自检提示词）

```text
1. 解决哪条已经真实出现的摩擦或失忆风险？（给出具体日志、脚本或对话证据）
2. 能否靠删旧规则、修误报、改配置或打 1 条项目专属 @rds-patch 解决，而不污染全局？
3. 这次改哪几处？有没有把单项目领域禁令或实验挂账漏洞混进通用规则？
4. 改完后用哪条单测、真实口语或 --compare-ref 用例确认生效且无副作用？
```
