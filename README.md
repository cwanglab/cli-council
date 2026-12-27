# Cli-Council

**0.17.0 · macOS 与 Linux**　[快速开始](#快速开始) · [模板](#模板) · [设计与约束](docs/DESIGN-QA.md) · [路线图](docs/ROADMAP.md) · [更新日志](CHANGELOG.md)

Cli-Council coordinates persistent CLI sessions in tmux. Try the offline Python echo demo first.
For real work, each role uses a local CLI with its own existing login.

Cli-Council 让多个命令行助手在同一工作区里分工、交付和复核。每个角色有独立、可接管的 tmux 会话。
引擎把完整提示词写入文件，向终端输入一行短指令，再核对报告和完成标记。你可以随时查看终端、暂停后回答问题，或从检查点恢复。

## 快速开始

需要 Python 3.11+、tmux 3.0+ 和 Git。网页实时终端需要 tmux 3.2+。
Linux 非交互启动时，若 PATH 仅含标准系统目录且包含 `/usr/bin` 和 `/bin`，
会在末尾补上已存在的 `~/.local/bin`、`~/.kimi-code/bin`、`~/.npm-global/bin`。
自定义 Linux PATH 保持原样。macOS 的 Finder 启动仍会补上 Homebrew 和用户命令目录。

Python 运行时只使用标准库。安装依赖后，从仓库页面复制 HTTPS 或 SSH 地址，在终端中将其填入 `REPO_URL`。

```sh
git clone "$REPO_URL" cli-council
cd cli-council
export PATH="$PWD/bin:$PATH"
council --help
```

也可以在仓库根目录用 `python3 -m council` 代替 `council`。先用临时工作区排练，再启动三个本地 Python 回显角色。
两次运行都不会调用 AI 服务。下面的子 shell 使用单独的 tmux 目录，退出前只关闭演示服务器。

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

成功时终端显示 `outcome : converged`，并打印报告和运行目录。演示输出保留在临时目录中。
真实运行前，先安装所选 CLI 并通过它们自己的登录流程完成认证。只在你信任且已备份的工作区中运行，先检查模板的命令和权限。

### 只预览界面

在仓库根目录运行 `python3 -m tests.studio_preview --port 8780`，打开
[模拟工作台](http://127.0.0.1:8780/studio)。这个入口只使用内存样例，不启动 tmux、CLI 或模型探测。

### 打开本地控制台

```sh
python3 -m council.studio --port 7788
```

同一服务提供[工作台](http://127.0.0.1:7788/studio)和[经典控制台](http://127.0.0.1:7788/)。
也可以单独运行 `council web`，打开 [127.0.0.1:7787](http://127.0.0.1:7787/)。
两种界面使用同一套业务代码。服务只绑定本机回环地址，能操作本地文件和终端，请勿直接暴露到公网。
控制台没有身份验证，同一台机器上的其他用户也可访问，请只在可信的单用户环境中启动。

为防止 DNS 重绑定，控制台和工作台默认只接受 `localhost`、`*.localhost` 或 IP 地址作为 Host。
SSH 端口转发仍可用 `127.0.0.1` 访问。通过自定义域名或保留原 Host 的反向代理访问时，
启动前设置 `COUNCIL_ALLOWED_HOSTS=console.example,review.example`，仅列出自己信任的完整主机名。
匹配时忽略端口和大小写，不支持通配符。代理应自行限制访问和验证用户身份。

选择模板，填写工作区和任务，检查「确认驱动真实 CLI」与权限设置。页面会记住确认框状态，初次使用时默认勾选。
普通启动读取磁盘上的模板，修改后请先保存。表单和 TOML 源码各有草稿，要保留注释或未知字段时请使用源码入口。
切换页面、关闭浏览器或退出 Web 服务不会结束已启动的引擎和会话。操作说明见 [GUI 指南](docs/GUI-HANDOFF-2026-09-22.md)。

## 模板

| 模板 | 运行方式 | 可验证的行为 |
|---|---|---|
| [selftest](templates/selftest.toml) | 本地 echo | 三个角色固定轮换 |
| [selftest-flow](templates/selftest-flow.toml) | 本地 echo | 同一角色可多次出场，每次收到独立指令 |
| [selftest-coordinated](templates/selftest-coordinated.toml) | 本地 echo | 导演动态调度并请求收敛 |
| [pair-review](templates/pair-review.toml) | Claude 与 Codex | 实现、独立评审、修复、复核，导演负责后续调度 |
| [code-audit](templates/code-audit.toml) | Claude 与 Codex | 逻辑和测试两个评审角色并行检查同一份代码 |
| [doc-review](templates/doc-review.toml) | Claude 与 Codex | 作者询问目标读者后写稿，编辑依据成品复核 |

后面三个模板会使用真实 CLI 和账号额度。将下面的 `project` 改为目标工作区的绝对路径。
先执行 `--dry` 查看流程。真实运行会要求确认。

```sh
project=/path/to/project
council run pair-review.toml --workspace "$project" --task "为导出功能补上空输入测试" --dry
council run pair-review.toml --workspace "$project" --task "为导出功能补上空输入测试"
```

长任务可以用 `--task-file FILE` 提供。使用带导演的模板时，
`council plan pair-review.toml --workspace "$project" --task "整理快速开始" --out draft.toml`
会启动导演起草新模板。先人工审阅草稿，再决定是否启动。

### 最小示例

以下 TOML 展示了有审阅门槛的顺序剧本。另存为自己的文件名即可编辑。

```toml
task = "检查 README 中的安装步骤并修复错误示例"
principles = "先复现问题，限制改动范围，报告文件路径、测试命令和结果。"

[council]
workspace = "./workspace"
order = ["writer", "editor"]
gate_role = "editor"
max_rounds = 2
max_turns_per_run = 8
gap_seconds = 15
on_rate_limit = "ask"

[[roles]]
name = "writer"
cli = "claude"
autonomy = "ask"
prompt = "验证并修订安装说明。"

[[roles]]
name = "editor"
cli = "codex"
autonomy = "ask"
visibility = "product_only"
prompt = "按文档执行示例，报告仍然存在的问题。"

[[flow]]
role = "writer"
prompt = "只改必要的文档，并说明验证方法。"

[[flow]]
role = "editor"
prompt = "逐条复核，给出一个明确的结论。"
```

- **角色与权限**　可选 `claude`、`codex`、`kimi`、`agy`、`muse`、`echo`，自定义 `other` 必须指定 `command`。
  示例选择 `autonomy = "ask"`，使用 CLI 自身的审批规则。省略该字段时引擎默认使用 `full`，部分 CLI 会关闭审批或沙箱。
  `workspace` 的实际限制取决于 CLI。自定义 `command` 优先，需自行写明相关开关。
  部分已知的工作区信任对话框会被自动确认。
- **Kimi 模型与推理强度**　型号按版本优先排列，标星表示最新版本。模板可选择模型支持的
  `low`、`high` 或 `max`。引擎在派发前检查状态栏，通过 `/model` 和 Alt+S 仅调整当前会话。
  单独启动终端不会附加推理强度参数。要立即调整已启动的空闲终端，可点击「应用到终端」。
  如需确认切换，请在原终端手动核对。
- **上下文**　`principles` 随每次出场发送。`visibility = "product_only"` 从共享提示中排除之前的角色报告。
  所有角色仍共享文件系统，这个选项不提供访问隔离。
- **调度**　没有剧本和导演时按 `order` 轮换。`[[flow]]` 可以重复使用同一角色。
  `[coordinator]` 中的 `enabled = true` 允许导演在剧本后继续安排发言。
  `briefing_each_step = true` 还会在每次出场前增加一次导演调用。
- **并行**　默认顺序派发。`parallel = true` 让本条与前一条组成并行组，首条不可标记，同一组不能重复使用一个角色。
  派发仍逐一进行，间隔下限为 8 秒。组内工作可重叠，建议用于只读评审。组员全部完成后再继续。
- **停止条件**　固定轮换和纯剧本以 `max_rounds` 限制遍数，`until_converge = true` 可取消遍数限制。
  `max_turns_per_run` 始终限制总发言次数。默认 `on_rate_limit = "ask"`，也可配置 `wait`、`switch`、`continue` 或 `stop`。
  `switch` 使用角色的 `fallback` 列表，条目格式为 `model` 或 `cli:model:effort`。
- **验收**　报告按提示写到指定文件，以本轮标记结束。单独一行写 `VERDICT: APPROVE` 或 `VERDICT: CHANGES`。
  固定轮换要求所有角色通过。默认剧本门控核对最近的评审和最后一位发言者。
  报告、派发或完成证据不一致时需要人工复核，`--keep-going` 会停止自动续跑。

## 暂停和人工反馈

角色可以在报告的结论之前单独写一行，例如

```text
ASK-HUMAN: 快速开始面向首次安装的用户，还是已安装的贡献者？
```

引擎兼容旧标记 `ASK-PI:`。问题可接着写到下一行，遇到空行、结论或完成标记为止。
导演可以提交 `DECISION: ASK`，操作员也可点「插话」。反馈写入本次运行的 `feedback/`，供后续提示使用。
出现需要手动登录、授权或检查草稿的画面时，先到对应终端处理，再按提示继续。

```sh
council decide 'feedback:面向首次安装的用户' --workspace "$project"
council decide 'raise:24' --workspace "$project" --pause-id "$pause_id" --request-id "$request_id"
```

这两条命令分别适用于反馈问题和提高发言上限。CLI 省略暂停编号时会读取当前问题，省略请求编号时会自动生成。
脚本应使用当前问题的 `pause_id` 和每次提交独有的 `request_id`，只在重试同一请求时复用编号。
Web 请求还必须提供 `run_id`。只有一个客户端能认领问题。收到回执后由引擎再次检查，再决定是否接受并写回模板。
模板发生外部变更时保留现有文件，查看最终回执的 `template_updated` 和 `template_error`。

## 观察、停止和恢复

```sh
council ls
tmux -L cli-council attach
council manual --workspace "$project"
council stop --workspace "$project"
council runs --workspace "$project"
council resume --workspace "$project"
```

在 tmux 中按 Ctrl-b 再按 d 可分离。停止引擎会保留会话和检查点。
恢复特定运行时使用 `council resume RUN_ID --workspace "$project"`。旧检查点可能还需要 `--template`。
同一工作区一次只能运行一个任务，不同工作区可以并行。锁保存在安装根目录的 `.council-running.d/`。
**请用同一份安装管理一个工作区**，不同副本之间不共享锁。

## 本地数据与平台

- Cli-Council 通过本地 CLI 工作，不直接调用模型 API，不代办登录，也不修改 CLI 凭据或全局配置。
  正式控制台会读取模型目录、默认设置和可用的额度信息。手动刷新可能执行 CLI 探测或更新命令，并消耗额度。
- `<workspace>/.council/runs/<run_id>/` 保存提示、报告、`journal.jsonl`、`state.json` 和 `pause.json`。
  `COUNCIL_NOTES.md` 是运行摘要。终端输出可能记录在 `.council/panes/`，手动操作记录在 `.council/manual.jsonl`。
  分享文件前请检查这些目录以及报告中的敏感信息。
- 控制台「反馈」页的笔记默认保存在 `~/.local/state/cli-council/feedback.md`，可用 `COUNCIL_FEEDBACK_FILE` 指定路径。
  模型默认值与学习过的屏幕规则保存在 `~/.config/cli-council/`。
- macOS 使用系统终端、`open` 和 AppleScript。Linux 可使用 `xdg-open`、`notify-send`、`zenity` 或 `kdialog`。
  无桌面环境可设置 `COUNCIL_HEADLESS=1`，通过命令行附加 tmux 会话。CLI 更新可能改变屏幕布局，遇到无法识别的状态请先检查实际终端。

## 开发和许可

[架构约束](docs/DESIGN-QA.md) · [浏览器与终端测试](docs/GUI-VALIDATION.md) · [更新日志](CHANGELOG.md)

Cli-Council 的原创内容采用 **MIT + NO CLAUDE License (MITNC-1.0)**，以源码可用（source-available）方式发布。
许可范围、排除条款和再分发条件见 [`LICENSE`](LICENSE)。

`SPDX-License-Identifier: LicenseRef-MITNC-1.0`

`council/vendor/xterm/` 中的 [xterm.js 5.5.0](council/vendor/xterm/LICENSE.xterm)
和 [addon-fit 0.10.0](council/vendor/xterm/LICENSE.addon-fit) 仍各自遵循上游 MIT 许可证。
