[English](README.md) · 简体中文

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset=".github/assets/rds-hero-dark.svg">
  <img src=".github/assets/rds-hero-light.svg" alt="Research Direction Selector" width="100%">
</picture>

# Research Direction Selector (RDS)

[![license](https://img.shields.io/badge/license-Apache%202.0-blue.svg?style=flat-square)](LICENSE)
[![tests](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml/badge.svg?branch=main&event=push)](https://github.com/kongtou20070406/research-direction-selector/actions/workflows/test.yml)
[![stars](https://img.shields.io/github/stars/kongtou20070406/research-direction-selector?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/stargazers)
[![v6-legacy](https://img.shields.io/badge/v6%20archive-legacy%2Fv6-lightgrey.svg?style=flat-square)](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6)

**面向科研人员的低摩擦工作流与零 token 验收工具带：把工程胶水、文献跟踪与盲区核查交由系统处理，把精力留给问题、机理与实验。**

</div>

RDS 将一位研究者与**主模型**（假说设计、机理建模、正文与图表）同并行工程代理、实时文献对齐器和零上下文冷眼复核协同组合，支持 Claude Code、Codex、Antigravity、Cursor 及任意命令行 agent。

> **定位与边界（30 秒判断适用性）：** RDS **不是**无人值守的 AutoResearch 自动调参或批量成文循环。选题、方向抉择与前提推翻由研究者掌握；系统负责隔离执行、前沿对齐、算力保护与确定性核验。

## RDS 负责接管哪些工作

1. **压缩工程与运维摩擦：** 人类可见项目状态收敛在 3 个文件（`GOAL.md`、`BELIEFS.md`、`RESULTS.json`）；锁定测试哈希隔离写码、本地/远程 SSH GPU 防撞卡租约与系统盘 scratch 上限（`<= 5 GB`）在后台静默执行。
2. **零上下文冷眼辅助思考：** 长会话易使执行中的 AI 陷入沉没成本惯性。RDS 以零 token（`<5 ms`）扫描项目状态与 AI 最新汇报，识别 4 类结构性陷阱——*结论碎片化*、*未诊断根因的失效边界*、*平台期叠加模块*、*上游代理饱和而下游停滞*——并可静默拉起无历史上下文的冷眼复核（`rds review --mode challenge`），向主模型与研究者提供 1–2 条克制的思考角度。
3. **基于真实文献的前沿对齐（`rds frontier align`）：** 提出新损失或新模块前，自动跨子域扩词、实时检索近期论文并执行候选 ID 白名单核验，拆解前人局限、可复用原语与已知死路。
4. **烧卡与投稿前的零 token 核验：** 数值溯源、纯矢量真实印刷字号图表门禁、锁词 LaTeX 版面审计与先论证后改码核查均以确定性脚本执行，在耗费算力或审稿额度前拦截硬缺陷。

## 日常使用方式

日常只需自然语言与主模型沟通；底层统一为 **6 个核心动词**（`status`、`frontier`、`ask`、`verify`、`review`、`ops`，原有专精别名全部兼容）：

| 科研环节 | 后台执行内容 | 确定性核验 |
|---|---|---|
| 核对多线进展 | `rds status --ai` 读取唯一真源，输出滞后告警与 A/B 决策选项 | 台账滞后雷达 + A/B 与 27 条机器草稿习惯检查（`rds plain`） |
| 识别沉没成本惯性 | 0-token 陷阱扫描 + 可选零上下文冷眼复核（`rds review --mode challenge`） | 按会话去重，向主模型与研究者输出 1–2 条辅助思考建议 |
| 评估新机制或损失 | `rds frontier align` 检索近期论文、拆解前人局限并对照本地笔记 | 候选 ID 防幻觉过滤 + 防重复发明预检 |
| 委派写码或启动训练 | `rds ask` 锁测试哈希隔离写码；`rds resources preflight` 协调本地/SSH 多卡 | 无冲突 `(host, gpu)` FIFO 租约 + scratch 上限（`<= 5 GB`）+ 静默看门狗 |
| 起草、润色与封板 | 三道人审闸门：首屏 Pitch → 证据/贡献强化分流 → 盲评 A/B（`rds review`） | `rds verify`（引文核验、数值溯源、锁事实润色比对、版面检查） |
| 制作投稿级图表 | 两遍自动测格 HTML/SVG + Matplotlib 混合合成（`rds fig compose`）+ 图文联合审计（`rds fig joint`） | 纯矢量真实印刷字号底线、双盲匿名与清单正文同步 |

终端或 CI 中可直接全局调用（`rds setup` 后任意目录生效）：

```bash
rds status --ai                                              # 10 秒状态脉冲，触发陷阱时附带思考建议
rds frontier align "recurrent latent reasoning"              # 实时论文对齐、可复用原语与前人局限拆解
rds review --mode challenge                                  # 零上下文冷眼复核隐含前提与盲区
rds verify paper/ --stage language --code src/ --with-paper  # 一键确定性总检（数值、叙事、版面、代码）
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf
rds ops install-cli                                          # 在 ~/.local/bin 安装/刷新跨平台全局 `rds` 命令
```

## 快速上手

全局 `rds` 命令与标准 agent skills 均开箱即用，后台钩子为**可选项**。

### 方式 A：复制提示词交给编程 Agent 引导安装（推荐）

发送给 Claude Code、Codex、Antigravity、Cursor 或 Gemini CLI——Agent 会先做零改动环境探测，在单条消息内确认配置后自动完成安装：

```text
请帮我把 Research Direction Selector（https://github.com/kongtou20070406/research-direction-selector）安装并配置到本地工具目录：
1. 若本地尚未克隆则先 git clone，然后运行 `python scripts/bootstrap.py setup --report-json`，在不修改任何文件的前提下自动嗅探本机 CPU/RAM/GPU、SSD/HDD 存储分层、Python 环境、Agent 技能目录、模型后端及缺失依赖。
2. 简要汇总现状（含自动计算的 CPU/GPU 日常防卡顿红线，以及热权重放固态盘、冷归档放机械盘、系统盘 scratch <= 5 GB 的存储分层建议），在同一条回复里向我确认：
   - 是否采纳自动嗅探出的 CPU/GPU/存储保护红线，以及要安装哪些 Python 可选依赖（`paper`、`formal` 或 `all`）？
   - 要安装哪些可选配套工具：Proofline、Obelisk（需 Node >=22.13）以及/或 Cadence（`paper-ai-detector`）？
   - 是否关联 Obsidian/笔记目录（`--vault`）、开启自动外挂前沿大脑（`--enable-frontier-brain`），并初始化第一个项目（`probe` / `paper` / `program`）。
3. 等我确认后，带所选参数运行 `python scripts/bootstrap.py setup --yes`（会一并在 `~/.local/bin` 安装全局 `rds` 命令），最后运行 `rds doctor --env --no-tasks` 完成验收。
```

### 方式 B：终端手动安装

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # 探测后端、链接技能并安装全局 `~/.local/bin/rds`
pip install -e ".[all]"                  # 可选：安装论文与形式化检查依赖
rds init path/to/your-project --mode probe   # 模式：probe | paper | program
rds doctor --env --no-tasks
```

环境前提、多后端路由（`codex` / `claude` / `openai-http` / `magpie`）、旧项目迁移（`rds migrate`）及可选钩子配置见 [DEPLOY.md](DEPLOY.md)。

## 核心设计原则

1. **独立核验与零上下文复核：** 主模型在审阅协作者产物前先基于机理形成先验，仅采信可复现原始证据（单测、反例、Z3/Lean 证书），并借助零上下文冷眼复核防范沉没成本偏移。
2. **`reference/` 与 `engine/` 分离：** 核心模型以极简原生 PyTorch 留在 `reference/`（与论文公式逐行对应）；`Triton`/`CUDA`/`torch.compile` 内核隔离至 `engine/` 并受前反向数值等价门禁约束。
3. **数值溯源、矢量图表门禁与临床认识论：** 论文数据绑定 `RESULTS.json` / `number_provenance.json`，图表在视觉签收前通过纯矢量印刷字号门禁，全舰队共享三锚点临床认识论原典（Popper、Campbell & Stanley、Feynman，`rds taste`）。
4. **单一真源：** 人类可见状态固定为 `GOAL.md`、`BELIEFS.md` 与 `RESULTS.json`。`rds hub` 将规范态 `.rds/hub_state.json` 投影至 Obsidian Markdown、6 标签 HTML 面板与 `rds status --ai`。

三层架构边界（`scripts/`、`skills/`、`extras/`）、CI 模块体积预算（`<= 1,000` 行、零历史例外）与完整命令说明见 [CHARTER.md](CHARTER.md)。

## 推荐搭配的开源工具

RDS 可与以下三个可选开源工具协同使用：

- **[Proofline](https://github.com/kongtou20070406/proofline)** — 零 GPU PyTorch Roofline 分析器，在 `reference/` 与 `engine/` 之间输出 Z3 + Lean 4 机器核验时延下界证书。
- **[Obelisk](https://github.com/tommy0103/obelisk)** — 面向历史代理会话与子任务的本地 SQLite 证据索引，用于跨会话与上下文压缩后的原始记录召回。
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — 纯 CPU（约 0.12 秒/篇）、词盲的一维小波段落韵律分析器，作为非阻断 `rds cadence` 挂载。

## 升级与 v6 归档

- **升级机制：** 安全小版本经 `post-merge` 钩子与 `rds sync` 自动同步，不覆盖自定义配置；跨大版本或新增保护项仅提示一次 `rds setup --upgrade`（见 [DEPLOY.md](DEPLOY.md)）。
- **v6 历史归档：** `v6.3.0` 代码库（`native/`、`rds_models/`、`schemas/`）保留在 [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) 分支。

## 参与贡献

欢迎提交 Issue、PR 与工作流改进建议，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开源协议

本项目采用 [Apache License 2.0](LICENSE) 许可。`skills/paper-write/references/ars/` 下的上游署名与变更记录受其上游 [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) 非商业许可约束；`skills/research-lead/` 下的大白话汇报规范与 27 条机器草稿习惯检查改编自 [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit)（MIT 许可）。
