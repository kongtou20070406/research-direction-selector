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

**让 AI 更好地辅助和参与人创造、研究的工具体系：把选题立意、核心机理与主干取舍留在人与 AI 的自然共创中，把工程杂活、前沿对齐与零 Token 形式化核验交给确定性底座。**

</div>

RDS 挂在 Claude Code、Codex、Antigravity、Cursor 等编程 Agent 背后安静协同。研究什么问题、推翻哪条教条、哪些成果进主干或留给下一篇，由你通过极简母语决策卡掌舵；隔离改码（`rds ask --fast` / `rds swarm`）、防撞卡租约、前沿查重、候选沙盒暂存与论文数字/证明/图表硬核验，由本地确定性脚本接管。

> **边界说明（30 秒判断是否合适）：** RDS **不是**整夜无人值守自动调参、越权替人拍板吐出 12 页论文的黑箱印钞机。它服务于希望放大自身科学创造力、同时卸掉繁琐工程与校验负担的研究者。

## 帮你省掉哪些事

1. **低摩擦、不添负担：** 日常直接跟 AI 聊天即可，人需要维护的项目文件压在 3 个（`GOAL.md`、`BELIEFS.md`、`RESULTS.json`），命令行收敛在 6 个核心动词（`status`、`frontier`、`ask`、`verify`、`review`、`ops`），后台钩子完全可选。
2. **少盯工程杂活：** 派代理改代码前自动锁住测试文件；开训练前查本地和远程 SSH 显卡，用排队租约防止撞卡；自动控制本地系统盘 scratch 在 5 GB 以内。
3. **少重复造轮子、少踩显而易见的坑：** 动笔加新模块前，可用 `rds frontier align` 拉一遍近一年真实论文和本地笔记（带 ID 校验，不胡编文献）；需要第二视角时，用隔离盲评（`rds review`）或独立提问（`rds ask`）在不带聊天包袱的前提下挑刺。
4. **烧卡和投稿前先跑不花 token 的硬检查：** 用本地 Python 脚本直接查数值漂移、引文真伪、矢量图印刷字号和 LaTeX 溢边，把低级问题拦在花算力和审稿之前。

## 日常怎么用

平时不用背参数，在对话里正常提需求，agent 会在后台调用 `rds`，只把结果、证据和需要拍板的选项拿给你：

| 你在做的事 | 后台自动处理 | 不花 token 的本地检查 |
|---|---|---|
| 看多条线进度 | `rds status --ai` 读取统一状态，提示台账过期或实验停滞 | 台账滞后检查 + 大白话与 A/B 选项核验（`rds plain`） |
| 评估新想法或新损失 | `rds frontier align` 检索近期论文、拆出前人局限并核对本地笔记 | 论文 ID 白名单校验 + 防重复检查 |
| 派代理写代码或跑卡 | `rds ask` 锁测试哈希隔离改码；`rds resources preflight` 协调本地/SSH 多卡 | `(host, gpu)` 防撞卡租约 + scratch 上限（`<= 5 GB`）+ 超时看门狗 |
| 写稿、润色与封板 | 首屏 Pitch 检查、证据与文风分流，以及盲评对照（`rds review`） | `rds verify`（引文、数值溯源、锁事实润色比对、版面检查） |
| 做投稿图表 | HTML/SVG 与 Matplotlib 混合出图（`rds fig compose`）及矢量/视觉核查（`rds fig audit`、`rds fig readability`） | 纯矢量真实印刷字号底线、双盲匿名与图注可读性 |

也可以随时在终端或 CI 里直接敲（`rds setup` 后任意目录可用），按开销分级标明（`[0-token]` / `[联网]` / `[调模型]`）：

```bash
rds status --ai                                              # [0-token] 10 秒看清项目状态
rds frontier align "recurrent latent reasoning"              # [联网+调模型] 查近期相关论文与前人局限
rds verify paper/ --stage language --no-sorry                # [0-token] 纯本地确定性数值、引文、叙事与 PDF 检查
rds verify paper/ --code src/ --with-paper                   # [调模型] 隔离上下文的实验代码对齐审计
rds doctor --hygiene                                         # [0-token] 借口注释、规则膨胀与孤儿脚本体检
rds fig compose fig1.html --charts chart_gen.py --out fig1.pdf  # [0-token] 矢量复合图合成
rds quota --sync-models                                      # [0-token] 预览模型族自动刷新升级（加 --apply 原子写回）
rds ops update --check                                       # [0-token] 分布式检查 RDS 本体与配套工具版本/原生构建状态（加 --apply 安全快进并同步）
rds ops install-cli                                          # [0-token] 安装或刷新 ~/.local/bin/rds 全局命令
```

## 快速上手

### 方式 A：复制下面这段话发给你的编程 Agent（推荐）

直接发给 Claude Code、Codex、Antigravity、Cursor 或 Gemini CLI——它会先只读检查本机环境，用一条短消息跟你确认选项，再自动配好：

```text
请帮我把 Research Direction Selector（https://github.com/kongtou20070406/research-direction-selector）安装并配置到本地工具目录：
1. 若本地尚未克隆则先 git clone，然后运行 `python scripts/bootstrap.py setup --report-json`，在不修改任何文件的前提下检查本机 CPU/RAM/GPU、SSD/HDD 存储分层、Python 环境、Agent 技能目录、模型后端及缺失依赖。
2. 简要汇总现状（含自动计算的 CPU/GPU 防卡顿上限，以及热权重放固态盘、冷归档放机械盘、系统盘 scratch <= 5 GB 的分层建议），在同一条回复里向我确认：
   - 是否采纳自动嗅探出的 CPU/GPU/存储上限，以及要安装哪些 Python 可选依赖（`paper`、`formal` 或 `all`）？
   - 要安装哪些可选配套工具：Proofline、Obelisk（需 Node >=22.13）以及/或 Cadence（`paper-ai-detector`）？
   - 是否关联 Obsidian/笔记目录（`--vault`）、开启自动前沿检索（`--enable-frontier-brain`），并初始化第一个项目（`probe` / `paper` / `program`）。
3. 等我确认后，带所选参数运行 `python scripts/bootstrap.py setup --yes`（会一并安装 `~/.local/bin/rds`），最后运行 `rds doctor --env --no-tasks` 完成验收。
```

### 方式 B：终端手动安装

```bash
git clone https://github.com/kongtou20070406/research-direction-selector.git
cd research-direction-selector

python scripts/bootstrap.py setup        # 识别后端、链接技能并安装全局 `~/.local/bin/rds`
pip install -e ".[all]"                  # 可选：安装论文与形式化检查依赖
rds init path/to/your-project --mode probe   # 模式：probe | paper | program
rds doctor --env --no-tasks
```

环境前提、多后端路由（`codex` / `claude` / `openai-http` / `magpie`）、版本升级及可选钩子说明见 [DEPLOY.md](DEPLOY.md)。

## 核心设计原则

1. **只认原始证据，不认口头结论：** 主模型先按机理形成判断，协作者必须交单测、反例或 Z3/Lean 证书等可复现证据，最终方向始终由人把关。
2. **干净的 `reference/` 与加速的 `engine/` 分离：** 核心模型用极简原生 PyTorch 留在 `reference/`（对应论文公式）；`Triton`/`CUDA`/`torch.compile` 加速放到 `engine/`，靠前反向数值等价单测兜底。
3. **先跑确定性检查，再进人工或模型审稿：** 论文数字绑定 `RESULTS.json` / `number_provenance.json`，图表先过纯矢量字号检查，全套代理共用精简科研准则（`rds taste`）。
4. **单一状态源：** 人类可见状态集中在 `GOAL.md`、`BELIEFS.md` 与 `RESULTS.json`；`rds hub` 把 `.rds/hub_state.json` 同步到 Obsidian Markdown、6 标签 HTML 面板和 `rds status --ai`。

三层目录边界（`scripts/`、`skills/`、`extras/`）、CI 体积预算（单文件 `<= 1,000` 行、零历史例外）与完整命令表见 [CHARTER.md](CHARTER.md)。

## 推荐搭配的开源工具

- **[Proofline](https://github.com/kongtou20070406/proofline)** — C++23 零 GPU PyTorch Roofline 建模、可编辑源码导出与优化规划引擎（自带 `proofline skill`，通过 `companions.json` 与 `rds ops update` 分布式协同更新）。
- **[Obelisk](https://github.com/tommy0103/obelisk)** — 本地 SQLite 历史会话索引，跨会话或上下文压缩后快速查回原始记录。
- **[HoloCadence-1D (`paper-ai-detector`)](https://github.com/chengqing198-lang/paper-ai-detector)** — 纯 CPU（约 0.12 秒/篇）、不看用词的一维小波段落节奏检查器，作为非阻断 `rds cadence` 使用。

## 升级与 v6 归档

- **升级：** 安全小版本通过 `post-merge` 钩子和 `rds sync` 自动同步，不动你的自定义配置；跨大版本或新增保护项只提示一次 `rds setup --upgrade`（见 [DEPLOY.md](DEPLOY.md)）。
- **v6 历史归档：** `v6.3.0` 代码库（`native/`、`rds_models/`、`schemas/`）保留在 [`legacy/v6`](https://github.com/kongtou20070406/research-direction-selector/tree/legacy/v6) 分支。

## 参与贡献

欢迎提 Issue、PR 与工作流改进建议，详见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 开源协议

本项目基于 [Apache License 2.0](LICENSE) 开源。`skills/paper-write/references/ars/` 下的上游署名与变更记录遵循其上游 [CC BY-NC 4.0](skills/paper-write/references/ars/VENDORED.md) 非商业协议；`skills/research-lead/` 下的大白话汇报规范与 27 条机器草稿习惯检查改编自 [mizorewww/ml-paper-audit](https://github.com/mizorewww/ml-paper-audit)（MIT 协议）。
