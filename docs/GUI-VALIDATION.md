# Cli-Council 网页与终端验证指南

## 隔离边界

浏览器测试只对 `tests.studio_preview` 的内存样例运行。
真实控制台的 `GET /api/models` 可能执行模型探测，`GET /api/roles` 可能读取本地 CLI 默认值。
仅替换 POST 无法隔离这些读取。请给自动化分配独立进程和端口，避免覆盖正在使用的预览。

在仓库根目录执行下列命令，使用 Python 3.11+。终端测试还需要 tmux。
建议使用独立的临时 HOME、TMPDIR 和 TMUX_TMPDIR，并设置 `COUNCIL_HEADLESS=1`。

```sh
python3 -B -m unittest tests.test_studio_contract tests.test_post_origin tests.test_file_viewer -v
python3 -B -m unittest tests.test_webui_decisions tests.test_term_stream tests.test_studio_terminal -v
python3 -B -m tests.test_adapters
node tests/test_webui_p0_frontend.cjs
python3 -B -m tests.studio_preview --port 8781
```

另开终端执行以下命令。需要 Node.js、Playwright 和本地 Chrome。
可将 `PLAYWRIGHT_MODULE` 设为现有 Playwright 模块的绝对路径。
运行器先检查专用预览接口，随后在后台按顺序创建三个浏览器上下文。
完成后检查输出目录中的 `results.json` 与截图，然后关闭测试用的预览进程。

```sh
node tests/studio_headless_qa.cjs --base http://127.0.0.1:8781 --browser chromium --out output/qa/chromium
```

如需 Firefox 或 WebKit，先安装相应的 Playwright 浏览器，再替换 `--browser` 与输出目录。
多个测试进程不能共用同一组模拟状态。若端口已占用，给独立预览分配其他空闲端口并调整 `--base`。

## 结果应如何解释？

| 检查 | 覆盖范围 |
|---|---|
| Python 合约 | 控件、脚本复用、路由、跨站请求拒绝、文件查看限制 |
| 暂停集成 | 回环 HTTP、命令行与引擎共用的暂停编号、重复请求、写入时机和并发认领 |
| 私有 tmux 测试 | 独立套接字上的 Python 回显进程、终端输入、流生命周期和清理 |
| Node VM | 业务脚本的编辑冲突、草稿保留、流结束后的复制和每个窗格的输入顺序 |
| `studio_browser_qa` | 模板、表单、源码、角色、剧本、运行状态、产物和反馈 |
| `studio_xterm_qa` | xterm.js 实例、缩放、按键映射、导航和焦点 |
| `studio_scroll_qa` | 响应式布局、滚动跟随、救急控件、历史选区与切换模板 |

自动化浏览器使用模拟 API。私有 tmux 测试只运行回显进程。这些检查不能证明供应商 CLI 在特定账号、
模型、网络和终端版本组合下能完成任务。`tests/selftest.sh` 默认会使用命名的 tmux 服务器，
执行前须确认它与现有任务隔离。

## 手动复核要点

1. **窗口与文档**　可见预览用普通浏览器标签页，或 Playwright 的 `viewport: null`。
   对比原生窗口、`outerWidth`、`innerWidth`、根文档、正文与应用容器的宽度。
   扣除浏览器边框与滚动条后，内容区右侧应填满。固定模拟视口只能用于后台尺寸矩阵。
2. **尺寸矩阵**　检查 320×568、390×844、844×390、768×1024、1024×600、1440×900、
   1920×1080、2560×914、3440×1440。检查窄屏页脚、保存栏、横向溢出和滚动容器。
3. **滚动与选择**　在选中和未选中的窗格展开救急输入。原本在底部时应继续显示最新行。
   向上翻阅或选中文本后调整布局，阅读位置和选区应保持。切到剧本再返回终端也要复测。
4. **模板与焦点**　选择仅在当前模板存在的角色，切换模板后进入专注视图，确认可见角色和实际请求目标一致。
5. **断流与输入**　检查最后一屏仍能选择、复制。快速输入字符和回车，核对请求顺序。
   模拟前一请求冲突，确认后续回车不会提交到错误的目标。另一个窗格仍应能独立操作。
