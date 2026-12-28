<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-light.svg">
    <img alt="Cli-Council — 基于 tmux 的防封号、零 API 多 CLI 编排引擎" src="docs/assets/hero-dark.svg" width="960">
  </picture>
</p>

<p align="center">
  <strong>把复杂任务写成一份可编辑的多模型剧本（Playbook），由 Coordinator 担任编剧与导演，在真实 <code>tmux</code> CLI 会话中实现真正的多智能体协同 —— 人类与外部 AI 代理均可全程操控。</strong><br>
  <sub>零 API 密钥 · 零全局配置改动 · 完整保留原生 Skills 与实时接管 · 由 <a href="https://cwanglab.github.io"><strong>cwanglab</strong></a> 研发维护</sub>
</p>

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/stargazers"><img src="https://img.shields.io/github/stars/cwanglab/cli-council?style=flat-square&logo=github&label=Stars&color=f59e0b&labelColor=161b22" alt="GitHub Stars"></a>
  <a href="https://github.com/cwanglab/cli-council/releases"><img src="https://img.shields.io/github/downloads/cwanglab/cli-council/total?style=flat-square&logo=github&label=Downloads&color=10b981&labelColor=161b22" alt="发布下载量"></a>
  <a href="https://github.com/cwanglab/cli-council"><img src="https://komarev.com/ghpvc/?username=cwanglab-cli-council&label=Views&color=38bdf8&style=flat-square" alt="README 浏览量"></a>
  <a href="https://github.com/cwanglab/cli-council/releases/latest"><img src="https://img.shields.io/github/v/release/cwanglab/cli-council?style=flat-square&label=Release&color=6366f1&labelColor=161b22" alt="最新版本"></a><br>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.1-EA580C?style=flat-square&labelColor=161B22" alt="许可证 MITNC-1.1"></a>
  <a href="#支持的-cli-与跨平台能力"><img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-30363D?style=flat-square&labelColor=161B22" alt="支持 macOS 与 Linux"></a>
  <a href="#60-秒快速开始"><img src="https://img.shields.io/badge/Python-3.11%2B-30363D?style=flat-square&labelColor=161B22" alt="Python 3.11+"></a>
  <a href="docs/GUI-VALIDATION.md"><img src="https://img.shields.io/badge/Tests-619%2B%20passing-10B981?style=flat-square&labelColor=161B22" alt="619+ 项测试通过"></a>
  <a href="#安全边界许可协议与防盗存证"><img src="https://img.shields.io/badge/Zero%20Telemetry-100%25%20Local-30363D?style=flat-square&labelColor=161B22" alt="零遥测 100% 本地运行"></a>
</p>

<p align="center">
  <sub>以上 Stars / Downloads / Views 仅为 GitHub 与徽章被动计数 —— Cli-Council 本身 100% 本地运行、零客户端遥测。</sub><br>
  <a href="README.md">English</a> · <strong>简体中文</strong>
</p>

---

> **「导演 + 剧本」多智能体协同范式**：把复杂任务交给 **Cli-Council**（既可由人类操作，也可由外部 AI 代理调用），由 **Coordinator（编剧与导演）** 配置几乎所有主流编码 CLI 角色（`Codex`、`Gemini/Agy`、`Kimi`、`Claude`、`Muse` 或自定义 CLI）并生成可编辑的 TOML 剧本；执行时**实时高亮当前步骤**，支持随时插话或切入终端接管、额度耗尽自动暂停等待或热切换模型，并提供精准定位卡顿的详尽运行日志。

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-story-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-story-light.svg">
    <img alt="Cli-Council 剧本全生命周期：提交任务给导演 → 实时高亮执行剧本 → 随时插话接管、额度自动暂停换模与卡顿定位日志 → 完工后继续演进或分支" src="docs/assets/workflow-story-dark.svg" width="960">
  </picture>
</p>

<p align="center">
  <img src="docs/assets/studio-demo-zh.gif" alt="Cli-Council Studio 六幕故事演示：导演编剧与剧本高亮、多模型工作台与原生 Skills、随时插话决策与终端接管、额度耗尽自动暂停与换模、随时查看产物与卡顿定位日志、角色隔离与剧本演进" width="960">
</p>

<p align="center">
  <sub><em>六幕故事全流程演示（<code>code-audit.toml</code> · <code>./demo-workspace/cache-engine</code> PR #142）：(1) 剧本实时高亮正在执行的第 2 步 → (2) 多模型终端协同调用原生 Skills → (3) 运行中 <code>ASK-HUMAN</code> 插话纠偏 → (4) 额度用尽自动暂停与热切换 LLM → (5) 内联预览中间/最终产物与 <code>journal.jsonl</code> 卡顿诊断 → (6) 角色隔离与剧本续写/另存演进。</em></sub>
</p>

---

## 剧本式多模型协作是如何工作的？

| 阶段 | Cli-Council 的核心机制 | 人类 / 外部 AI 代理如何操控 |
| :--- | :--- | :--- |
| **1. 任务交给编剧与导演** | 人类**或其它 AI 代理**把复杂任务交给 Cli-Council；**Coordinator（编剧与导演）** 配置各主流模型角色（`Codex`、`Gemini/Agy`、`Kimi`、`Claude`、`Muse`、自定义 CLI）并起草可编辑的 TOML 剧本。 | `council plan` 或工作台「剧本编辑 / 角色与模型」 |
| **2. 剧本运行与步骤高亮** | 按序、并行组（`parallel = true`）或动态导演模式推进，**在剧本视图中实时高亮当前正在执行的步骤（`▶ 正在执行`）**。 | 工作台 `#playbook`（`aria-current="step"`）与顶部进度栏 |
| **3. 随时打断与中途纠偏** | 可随时与导演对话插话、响应 `ASK-HUMAN`，**或**直接切入任意角色的真实 `tmux` / 网页终端打断并调整工作 —— 人类和外部 AI 代理均可操作。 | 「插话」、`ASK-HUMAN`、`council decide` 或 `tmux -L cli-council attach` |
| **4. 无缝复用原生 CLI Skills** | 直接驱动本机真实 CLI，因此几乎所有原生 **Skills、工具链、沙箱与 MCP 服务**都可在**单个角色**或**全部角色**上零改造无缝使用。 | 完整保留原生 CLI 登录与技能生态，零封装锁死 |
| **5. 共享文件协作 + 选择性隔离** | 推荐角色通过**共享工作区文件与落盘报告**交接（节省 Token、结果可审计；允许角色直接对话但通常更费 Token，不建议作为主力）；同时可对评审角色做**选择性隔离**。 | 按角色配置 `visibility = "full"`（看全部报告）或 `"product_only"`（只看产出盲评） |
| **6. 随时查看最终与中间产物** | 运行中或结束后随时列出并内联预览代码改动、各步骤阶段报告与 `COUNCIL_NOTES.md`。 | 工作台「产物与报告」（`#artifacts`）与 `.council/runs/<id>/` |
| **7. Token 额度耗尽自动暂停** | 当某家模型耗尽额度或触发限流时，引擎**自动安全暂停**且不丢任何进度 —— 支持**等待额度重置**或**立即切换其它 LLM 继续执行**。 | `on_rate_limit = "ask" \| "wait" \| "switch"` 与备选模型链 |
| **8. 详尽日志与卡顿定位** | 每次派发、防封等待、核验结果、暂停原因与屏幕检测均落盘留痕，**精准定位卡在哪个步骤、为什么卡住**，保障任务高效收尾。 | 工作台「运行记录」（`#logs`）与结构化 `journal.jsonl` |
| **9. 完工后灵活演进与分支** | 对结果不满意？可从剧本末尾**追加步骤继续执行**、**另起新剧本**，或从**任意历史步骤**的落盘产物出发继续分支探索。 | 追加步骤 + `resume --force`；「另存(复制)」/ `council plan`；基于 `.council/runs/<id>/rounds/<stepK>/` 分支（一键 UI 续写与 `--from-step` 已列入 [`ROADMAP.md`](docs/ROADMAP.md)） |

---

## 为什么选择 Cli-Council？

常见的多智能体编码框架通常直接封装底层模型 API，不仅产生高昂的按 Token 计费成本，还会丢失各大编码 CLI 原生自带的工具链、沙箱、MCP 服务、上下文压缩与权限审批机制。**Cli-Council** 坚持截然不同的工程路线：在独立的 `tmux` 套接字（`tmux -L cli-council`）中直接调度**你本机已登录的真实 CLI**。引擎将完整提示词写入文件，通过 tmux 缓冲区投递单行短指令，依据落盘报告与独立完成标记（nonce）核验交付，并在需要人类决策或触及额度限流时把控制权干净地交回给你。

| 对比维度 | **Cli-Council** | API Agent 框架 | 手动切换终端标签页 |
| :--- | :--- | :--- | :--- |
| **费用与凭据** | **零 API 费用** —— 直接复用各 CLI 已有订阅与本机登录 | 需单独申请 API Key 并按 Token 计费 | 复用已有登录 |
| **防封号节奏保护** | **强制节奏地板**（默认 `15–25s` + 随机抖动，底层 `≥ 8s` 硬地板） | 无保护突发高频请求 | 全靠人工控制 |
| **原生 CLI 能力** | **100% 完整保留** —— 原生工具、MCP、Skills、沙箱与压缩机制 | 需重新拼接近似实现 | 完整保留 |
| **额度耗尽容错** | **自动暂停 → 等待重置 或 热切换另一家 LLM 续跑** | 报错中断，需手动重跑 | 手动复制上下文 |
| **实时人工/代理接管** | **任意时刻无缝接管** —— 导演插话、`council decide` 或 `tmux attach` | 通常只能中断重来 | 仅手动操作 |
| **崩溃恢复与并发锁** | **崩溃安全** `journal.jsonl`、`state.json`、按工作区加锁、原子 `pause.json` | 视框架而定，难与真实终端对齐 | 无 |

---

## 界面实拍

工作台（`/studio`）与经典控制台（`/`）均提供**原生中英文双语界面（`EN / 中文`）** —— 默认英文，顶部栏一键无刷新切换中文（支持 `?lang=zh` / `?lang=en`），切换过程中不断开实时终端流、不丢失未保存的剧本草稿。

### 1. 剧本编辑与实时执行步骤高亮

手动编排或由导演起草可编辑 TOML 剧本，支持串行与并行组（勾选「与上一条同时跑」）。运行中，工作台会用琥珀色边框实时高亮正在执行的步骤（`#2 ▶ 正在执行`），并提供单步注入与「另存(复制)」演进入口。

<p align="center">
  <img src="docs/assets/studio-playbook-zh.png" alt="Cli-Council Studio 中文剧本编辑视图：展示 code-audit.toml 中第 1 步 maintainer 完成、第 2 步 logic-reviewer 琥珀色高亮正在执行、第 3 步 test-reviewer 并行隔离" width="960">
</p>

### 2. 多窗格实时终端工作台（Studio）

同屏观察各角色的真实 `tmux` 会话与原生 CLI Skills 运行过程，随时切换全览或专注模式、检查运行进度与交付证据，并一键弹出系统原生终端接管，全程不中断引擎调度。

<p align="center">
  <img src="docs/assets/studio-hero-zh.png" alt="Cli-Council Studio 中文实时多窗格工作台：展示 Kimi K3.2 logic-reviewer 与 Codex gpt-5.4 maintainer" width="960">
</p>

### 3. 运行中插话纠偏与原子决策闸门（`pause.json`）

当角色遇到架构取舍（`ASK-HUMAN:`）或操作员主动点击「插话」时，引擎自动暂停并展示完整证据摘录与结构化决策栏；CLI（`council decide`）与网页端原子互斥认领，将人类或外部 AI 代理的指导直接注入后续提示词。

<p align="center">
  <img src="docs/assets/studio-decision-zh.png" alt="Cli-Council Studio 中文人工决策闸门：展示 ASK-HUMAN 提问、报告摘录、反馈输入框与下方实时终端" width="960">
</p>

### 4. Token 额度耗尽自动暂停与热切换 LLM（`on_rate_limit`）

当某家模型的额度用尽或触及限流窗口时，Cli-Council 在下一次派发前自动安全暂停，汇总各角色剩余额度快照，支持一键**「充值继续」**、**「暂停等 reset」**或直接**「更换 AI」**（例如从 Codex 无缝切至 Kimi K3.2 接着跑），全程保留剧本进度与历史产出。

<p align="center">
  <img src="docs/assets/studio-ratelimit-zh.png" alt="Cli-Council Studio 中文额度耗尽自动暂停面板：展示各角色额度表、暂停等 reset、更换 AI 选择 Kimi K3.2 按钮与下方保留的 maintainer 终端" width="960">
</p>

### 5. 可视化角色、隔离策略与模型编辑器

直观配置每个角色的 CLI、模型型号、推理强度（effort）、报告可见范围（`看全部报告` / `只看产出` 盲评隔离）、权限档位（`每次都问` / `workspace` / `full`）与会话内热切换（`应用到终端`），表单与 TOML 源码编辑器共用版本锁防止覆盖草稿。

<p align="center">
  <img src="docs/assets/webui-template-zh.png" alt="Cli-Council 中文角色与模型编辑器：展示 Codex maintainer 与 Kimi K3.2 logic-reviewer 配置与版本安全保存栏" width="960">
</p>

---

## 系统架构

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
    <img alt="Cli-Council 系统架构：操作层、零 API 编排内核与独立 tmux 套接字三层隔离" src="docs/assets/architecture-dark.svg" width="960">
  </picture>
</p>

- **提示词落盘与完成标记核验**：完整提示词（全局原则、角色指令、当前步骤要求及允许共享的历史报告）统一写入 `<workspace>/.council/runs/<run_id>/`。引擎通过 `tmux` 缓冲区仅发送单行指向指令，回车前核对输入框内容；仅当磁盘报告、本轮独立 nonce 与独立结论行（`VERDICT: APPROVE` / `VERDICT: CHANGES`）一致时才确认完成。
- **前景进程与屏幕指纹守卫**：每次派发前复核绑定窗格与前台进程（CLI 退回 `bash`/`zsh` 时坚决拒发），通过适配器指纹识别空闲、忙碌、压缩、权限框和额度提示，保护输入框内未提交草稿与已打开的菜单。
- **原子 `pause.json` 人工决策闸门**：角色可在报告中写 `ASK-HUMAN:`（兼容旧标记 `ASK-PI:`），导演可提交 `DECISION: ASK`，操作员也可随时点击「插话」。命令行（`council decide`）与网页工作台共用 `pause.json` 单次认领锁与幂等 `request_id` 回执。
- **纯回环实时终端流**：工作台（`/studio`）与经典控制台（`/`）复用同一后端，仅绑定 `127.0.0.1`，通过本地 PTY → SSE → 内置 `xterm.js` 渲染实时终端，并启用 `ignore-size` 确保浏览器缩放绝不干扰角色窗格尺寸。

---

## 60 秒快速开始

**环境要求**：Python `3.11+`（**仅依赖标准库，零第三方 Python 包**）、`tmux 3.0+`（网页实时终端需 `tmux 3.2+`）与 `Git`，支持 **macOS** 与 **Linux**。

```sh
# 1. 克隆仓库并将 bin/council 软链到 PATH
git clone https://github.com/cwanglab/cli-council.git
cd cli-council
mkdir -p ~/.local/bin && ln -sf "$PWD/bin/council" ~/.local/bin/council

# 2. 用零 AI 离线回显模板做一次干跑验证
council run selftest.toml --workspace /tmp/council-demo --dry --yes

# 3. 启动 Cli-Council 工作台（仅本机回环 http://127.0.0.1:7788/studio）
python3 -m council.studio --port 7788
```

<details>
<summary><strong>运行隔离的离线三角色 echo 完整演练（零 AI 调用、零额度消耗、独立临时 tmux）</strong></summary>

```sh
(
  set -e
  demo=$(mktemp -d /tmp/council-demo.XXXXXXXX)
  export TMUX_TMPDIR="$demo" COUNCIL_HEADLESS=1
  unset TMUX TMUX_PANE
  trap 'tmux -S "$demo/tmux-$(id -u)/cli-council" kill-server 2>/dev/null || true' EXIT
  council run selftest.toml --workspace "$demo/dry" --dry --yes
  council run selftest.toml --workspace "$demo/echo" --yes
)
```

成功后终端显示 `outcome : converged` 并输出报告与运行目录。如果只想纯内存预览工作台界面（不启动 `tmux`、不探测任何本地 CLI），可运行：

```sh
python3 -m tests.studio_preview --port 8780 --lang zh
# 打开 http://127.0.0.1:8780/studio?lang=zh （也可随时点击顶部 EN / 中文 切换）
```

</details>

### 常用命令

```sh
council plan pair-review.toml --workspace /path/to/repo --task "重构缓存 TTL" --out draft.toml
council run code-audit.toml --workspace /path/to/repo --task "审计 PR #142" --dry
council run code-audit.toml --workspace /path/to/repo --task "审计 PR #142"
council decide 'feedback:保留 O(1) 惰性淘汰并增加有界 sweep_expired(64)' --workspace /path/to/repo
council decide 'switch:kimi:K3.2' --workspace /path/to/repo   # 额度暂停时热切换 LLM
council ls                             # 列出 cli-council 套接字上的角色会话
tmux -L cli-council attach             # 终端实时接管（Ctrl-b 再按 d 分离）
council manual --workspace /path/to/repo
council stop --workspace /path/to/repo
council resume --workspace /path/to/repo          # 断点续跑（或加 --force 从末尾继续延伸）
```

> **同一工作区请使用同一份安装管理**：按工作区区分的运行锁保存在 `<安装根目录>/.council-running.d/`，不同代码副本之间不共享锁；不同工作区可同时并行运行。

---

## 内置剧本模板

所有内置模板均以纯 TOML 格式存放在 [`templates/`](templates/) 目录。面向真实 CLI 的公开模板默认显式配置 `autonomy = "ask"`，沿用各 CLI 自身的审批规则。

| 模板 | 角色 / CLI | 编排模式与可验证行为 |
| :--- | :--- | :--- |
| [`code-audit.toml`](templates/code-audit.toml) | `maintainer`、`logic-reviewer`、`test-reviewer`（Claude 与 Codex） | 先梳理改动范围，再由逻辑与测试两位只读评审**并行审计**（`parallel = true`、`visibility = "product_only"`） |
| [`pair-review.toml`](templates/pair-review.toml) | `author`、`reviewer`、`_coordinator`（Claude 与 Codex） | 实现 → 独立盲评 → 修复 → 复核，由导演驱动后续调度，仅在评审通过当前文件后收敛 |
| [`doc-review.toml`](templates/doc-review.toml) | `writer`、`editor`（Claude 与 Codex） | 作者先通过 **`ASK-HUMAN:`** 询问目标读者，再根据反馈写稿并由编辑按成品复核 |
| [`selftest.toml`](templates/selftest.toml) | `alpha`、`beta`、`gamma`（`echo`） | 离线三角色固定轮换自测（不联网、不耗额度） |
| [`selftest-flow.toml`](templates/selftest-flow.toml) | `alpha`、`beta`（`echo`） | 离线剧本 `[[flow]]` 自测，验证同一角色多次出场接收各自独立指令 |
| [`selftest-coordinated.toml`](templates/selftest-coordinated.toml) | `alpha`、`beta`、`_coordinator`（`echo`） | 离线导演动态调度与收敛闸门自测 |

### 最小剧本示例

```toml
task = "审计 cache-engine PR #142 的并发竞争条件与缺失的边界测试。"
principles = "通过工作区文件与落盘报告协作。引用精确文件路径、行号与可复现的测试命令。"

[council]
workspace = "./workspace"
order = ["maintainer", "logic-reviewer", "test-reviewer"]
gate_role = "logic-reviewer"
max_rounds = 2
max_turns_per_run = 12
gap_seconds = 18
jitter_seconds = 6
on_rate_limit = "ask"   # ask | wait | switch | continue | stop

[[roles]]
name = "maintainer"
cli = "codex"
autonomy = "ask"
prompt = "梳理 PR 改动范围、不变量与受影响的调用方。"

[[roles]]
name = "logic-reviewer"
cli = "kimi"
autonomy = "ask"
visibility = "product_only"
prompt = "追踪并发与失效路径；遇到设计取舍时输出 ASK-HUMAN。"

[[roles]]
name = "test-reviewer"
cli = "agy"
autonomy = "ask"
visibility = "product_only"
prompt = "隔离运行针对性测试，指出尚未覆盖的边界条件。"

[[flow]]
role = "maintainer"
prompt = "整理 PR 范围与验收标准。"

[[flow]]
role = "logic-reviewer"
prompt = "核查锁顺序与 TTL 过期边界条件。"

[[flow]]
role = "test-reviewer"
parallel = true
prompt = "隔离运行测试套件并报告缺失的回归用例。"
```

---

## 支持的 CLI 与跨平台能力

Cli-Council 在 **macOS** 与 **Linux** 上保持统一的版本、模板格式、暂停协议与终端接口（无桌面服务器可设 `COUNCIL_HEADLESS=1`）。各适配器均在**不修改全局 CLI 配置**的前提下处理就绪、忙碌、弹窗与限流检测。

| CLI 适配器 | `cli` 键 | 核心适配与会话特性 | macOS | Linux |
| :--- | :---: | :--- | :---: | :---: |
| **Codex CLI** | `codex` | 会话级 `-m` 与推理强度（`-c`）、工作区写沙箱、自动跳过升级与降级提示框 | ✅ | ✅ |
| **Gemini / Antigravity** | `agy`, `gemini` | 原生 Skills 与系统钥匙串登录、`--mode accept-edits`、会话级强度、后台任务态识别 | ✅ | ✅ |
| **Kimi CLI（含 K3.2）** | `kimi` | 型号按版本排序、`low`/`high`/`max` 强度、会话内 `/model` 与 `Alt+S` 切换、输入草稿与菜单保护 | ✅ | ✅ |
| **Claude Code** | `claude` | `--model` / `--effort`、自动压缩（compacting）与生成计时识别、会话内模型切换 | ✅ | ✅ |
| **Muse Code** | `muse` | 会话级 `-c reasoning_effort`（不污染全局配置）、工作区沙箱与信任处理 | ✅ | ✅ |
| **自定义交互式 CLI** | `other` | 通过显式 `command = "..."` 接入任意终端工具；静默检测 + 报告文件/nonce 核验 | ✅ | ✅ |
| **离线 Echo REPL** | `echo` | 零成本本地 Python REPL 角色，用于离线回归与 CI 验证 | ✅ | ✅ |

- **平台工具与 PATH**：macOS 使用系统终端、`open` 与 AppleScript（Finder 启动自动补齐 Homebrew 与用户命令目录）；Linux 支持 `xdg-open`、`notify-send`、`zenity`、`kdialog`，非交互标准 PATH 下自动补齐已存在的 `~/.local/bin`、`~/.kimi-code/bin`、`~/.npm-global/bin`。
- **本地数据目录**：每次运行保存在 `<workspace>/.council/runs/<run_id>/`（含 `journal.jsonl`、`state.json`、`pause.json`、提示与报告）；反馈笔记默认保存在 `~/.local/state/cli-council/feedback.md`（可用 `COUNCIL_FEEDBACK_FILE` 指定）；非敏感模型默认值与屏幕规则保存在 `~/.config/cli-council/`。

---

## 安全边界、许可协议与防盗存证

### 本机安全边界
- **仅本机回环 + 防 DNS 重绑定**：`python3 -m council.studio`（`7788`）与 `council web`（`7787`）均只绑定 `127.0.0.1`，默认只接受 `localhost`、`*.localhost` 或 IP 地址的 `Host` 头，拒绝普通域名的 DNS 重绑定请求（HTTP `403`）。若经自定义域名或保留 Host 的反向代理访问，启动前请显式配置白名单：
  ```sh
  COUNCIL_ALLOWED_HOSTS=console.internal,review.internal python3 -m council.studio --port 7788
  ```
- **可信单用户模型**：控制台本身不设登录认证，且能操作本地文件与终端。请勿直接暴露到公网；远程访问请通过 SSH 端口转发或带身份认证的反向代理。

### 许可证：MIT + No Capture License (MITNC-1.1)
- Cli-Council 的原创代码、文档与视觉资源以**源码可用（source-available）**方式发布，采用 **MIT + No Capture License (`MITNC-1.1`)**（`SPDX-License-Identifier: LicenseRef-MITNC-1.1`）。完整授权范围、顺延条款与排除规定见 [`LICENSE`](LICENSE)。
- **第三方组件例外**：`council/vendor/xterm/` 中的内置前端终端组件仍分别遵循其上游 **MIT 许可证**：
  - [`xterm.js 5.5.0`](council/vendor/xterm/LICENSE.xterm)
  - [`@xterm/addon-fit 0.10.0`](council/vendor/xterm/LICENSE.addon-fit)

### 署名保护（CMI）与密码学存证
- **版权管理信息（CMI）声明**：[`NOTICE`](NOTICE)、[`LICENSE`](LICENSE) 与源码头部的署名、版权及来源元数据均属于受 **17 U.S.C. § 1202(c)** 及等效国际法保护的版权管理信息，任何复制与衍生分发均须完整保留。
- **不可篡改时间戳与多方存证**：版本哈希、作者声明及第三方时间戳证明 —— 包含 **RFC 3161** 权威时间戳回执（`.tsr`）、**OpenTimestamps** 比特币区块锚定证明（`.ots`）、**Software Heritage (`SWHID`)** 永久归档快照与 **Zenodo DOI** 记录 —— 均在 [`PROVENANCE.md`](PROVENANCE.md) 公开发布并可供独立核验。

---

## 常见问题（FAQ）

<details>
<summary><strong>Cli-Council 需要 API Key 吗？会有账号封禁风险吗？</strong></summary>

不需要。Cli-Council 不索要任何 API Key、不抓取凭据、不代理 OAuth/Token，也绝不修改各 CLI 的全局配置。它在独立的 `tmux` 套接字（`tmux -L cli-council`）中直接驱动你本机已登录的官方 CLI，并强制执行防封号节奏地板（默认 `15–25s` + 随机抖动，底层 `≥ 8s` 硬地板），使交互节奏贴近真实人工终端操作。

</details>

<details>
<summary><strong>Cli-Council 与 CrewAI、AutoGPT 或 LangGraph 有什么区别？</strong></summary>

传统 API Agent 框架通过封装模型 HTTP 接口按 Token 计费，并重新拼凑工具循环，丢掉了各大编码 CLI 原生自带的 Skills、沙箱、MCP 服务和上下文压缩机制。Cli-Council 是零第三方依赖的 Python 标准库编排引擎，在透明可观察的 `tmux` 窗格中直接驱动真实交互式 CLI —— 人类或外部 AI 代理可在运行中随时暂停、插话、查看 diff 或直接接管任意终端。

</details>

<details>
<summary><strong>Cli-Council 会收集遥测或上报使用数据吗？</strong></summary>

绝不收集。Cli-Council 100% 运行在本机 `127.0.0.1` 回环地址上，零遥测、零埋点、零外部上报。README 顶部展示的 Stars、Release Downloads 与 Views 仅为 GitHub 及徽章平台的被动统计计数。

</details>

<details>
<summary><strong>可以从任意步骤断点续跑、追加延伸或分叉一个剧本吗？</strong></summary>

可以。当前版本支持中断续跑（`council resume`）、完工后从末尾追加步骤继续执行（追加步骤 + `council resume --force`）、另存为新剧本（`另存(复制)` / `council plan`），以及基于 `.council/runs/<id>/rounds/<stepK>/` 落盘产物从任意历史步骤发起新探索；原生 `--from-step` 参数与 Studio 一键分支图已列入 [`docs/ROADMAP.md`](docs/ROADMAP.md)。

</details>

<details>
<summary><strong>为什么采用 MITNC-1.1 许可证而不是标准 MIT？</strong></summary>

`MITNC-1.1`（MIT + No Capture License）允许普通个人、科研人员与商业团队免费使用、修改与再分发 Cli-Council，前提是完整保留 `LICENSE`、[`NOTICE`](NOTICE)、文件级版权头及版权管理信息（CMI，17 U.S.C. § 1202(c)），不得删改署名。该协议真正排除的对象是**被排除方（Excluded Parties）**——即使用公开第三方作品训练通用/基础大模型，却对公开发布的前沿模型施加不对称科研限制或仅向特邀/独家渠道开放不对称圈地的 AI 模型机构（及其托管/分销该受限模型的中介），同时禁止未经授权删改署名与 CMI。本项目关于许可证与相关声明的立场及解释权仅代表 [cwanglab](https://cwanglab.github.io)；版本真实性由 [`CITATION.cff`](CITATION.cff) 与 [`PROVENANCE.md`](PROVENANCE.md) 中的密码学时间戳共同背书。

</details>

---

## 社区、Star 趋势与贡献者

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/discussions"><strong>GitHub Discussions</strong></a> ·
  <a href="CONTRIBUTING.md"><strong>贡献指南</strong></a> ·
  <a href="SECURITY.md"><strong>安全策略</strong></a> ·
  <a href="docs/ROADMAP.md"><strong>路线图</strong></a> ·
  <a href="PROVENANCE.md"><strong>来源与时间戳存证</strong></a>
</p>

<p align="center">
  <a href="https://www.star-history.com/#cwanglab/cli-council&Date">
   <picture>
     <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date&theme=dark" />
     <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date" />
     <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date" width="760" />
   </picture>
  </a>
</p>

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/graphs/contributors">
    <img src="https://contrib.rocks/image?repo=cwanglab/cli-council" alt="Contributors" />
  </a>
</p>

---

## 署名、立场声明与引用

Cli-Council 由 [cwanglab](https://cwanglab.github.io) 研发维护。本项目的所有立场、许可证声明及解释权仅代表 **cwanglab**，不代表任何高校或第三方机构的官方立场或背书。

如在学术论文、技术报告、基准评测或工程研究中使用 Cli-Council，请通过 GitHub 页面右侧的 **Cite this repository**（基于 [`CITATION.cff`](CITATION.cff)）或以下 BibTeX 条目引用：

```bibtex
@software{cwanglab_cli_council_2026,
  author       = {{cwanglab}},
  title        = {{Cli-Council: Ban-Safe, Zero-API Multi-CLI Orchestration over tmux}},
  version      = {0.17.4},
  year         = {2026},
  url          = {https://github.com/cwanglab/cli-council},
  note         = {Website: https://cwanglab.github.io},
  license      = {LicenseRef-MITNC-1.1}
}
```

---

## 文档索引

| 文档 | 说明 |
| :--- | :--- |
| [`docs/DESIGN-QA.md`](docs/DESIGN-QA.md) | 架构设计问答（`T1–T25`）、派发安全、暂停协议与隔离边界 |
| [`docs/GUI-HANDOFF-2026-09-22.md`](docs/GUI-HANDOFF-2026-09-22.md) | 工作台与经典控制台复用边界及操作说明 |
| [`docs/GUI-VALIDATION.md`](docs/GUI-VALIDATION.md) | Python 合约、Node VM、私有 tmux 与无头 Playwright 验证步骤 |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | 演进路线图（含 `--from-step` 步骤分支与收敛后一键续写）与贡献边界 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) | 本地开发与测试规范、零 AI 署名守卫及私密漏洞披露通道 |
| [`CHANGELOG.md`](CHANGELOG.md) | `0.10` 至 `0.17.4` 版本更新日志 |
| [`PROVENANCE.md`](PROVENANCE.md) | 密码学版本指纹、RFC 3161 `.tsr`、OpenTimestamps `.ots`、SWHID 与 Zenodo DOI |
| [`NOTICE`](NOTICE) · [`CITATION.cff`](CITATION.cff) · [`LICENSE`](LICENSE) | 署名与 CMI 声明、学术引用元数据及 `MITNC-1.1` 完整条款 |

---

<p align="center">
  <sub>由 <a href="https://cwanglab.github.io"><strong>cwanglab</strong></a> 维护 · 立场与解释权仅代表 cwanglab · MITNC-1.1 · 零客户端遥测</sub>
</p>
