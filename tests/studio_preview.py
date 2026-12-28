"""Reproducible, in-memory GUI contract preview; NOT a production Council server.

Run ``python3 -m tests.studio_preview --port 8780`` and open /studio.
For Chinese samples use --lang zh and /studio?lang=zh. Sample prompts, source,
logs and terminal streams are data and stay intact when switching UI language.
All API routes below are fixtures. They never delegate to webui.Handler, execute
commands, inspect CLI configuration, or read/write a Council workspace. Only the
real Studio HTML/CSS/JS assets are read. No terminal or AI CLI is started.

QA controls: GET /__preview__/requests; POST /__preview__/reset;
POST /__preview__/state with e.g. {"running": false}. Changes are in memory only.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import threading
import time
import tomllib
from http.server import ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from council.studio import ASSETS, ASSET_TYPES, StudioHandler, build_page, webui


PREVIEW_WORKSPACE = "/demo/cli-council/workspace"
LABEL = "接口联调演示 · 模拟数据，未连接真实 CLI"
SAMPLE_LANG = "en"


def _sample(en: str, zh: str) -> str:
    return zh if SAMPLE_LANG == "zh" else en



TPL_NAME = re.compile(r"^[A-Za-z0-9_-]+\.toml$")
ROLE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
CLIS = ["claude", "codex", "agy", "kimi", "muse", "other", "echo"]
KEYS = {"Enter", "Escape", "Up", "Down", "Left", "Right", "Tab", "Space", "C-c", "BSpace"}
SHIPPED = webui.SHIPPED_TEMPLATES


def _role(name: str, cli: str, prompt: str) -> dict:
    return dict(name=name, cli=cli, command="", model="", effort="", autonomy="workspace",
                visibility="full", prompt=prompt)


def _template() -> dict:
    return {
        "task": _sample("Deliver a technical research report after peer review and revision.", "完成技术研究报告，经评审修订后交付。"), "principles": _sample("Cite sources for every conclusion. Preserve the original terminals and the complete playbook.", "所有结论注明来源；保留原始终端与完整剧本。"),
        "council": dict(workspace=PREVIEW_WORKSPACE, max_rounds=3, until_converge=True,
                        gap_seconds=25, jitter_seconds=10, turn_timeout=600, ready_timeout=90,
                        max_turns_per_run=40, on_rate_limit="stop", converge_guard=True,
                        strip_mcp=True, gate_role="reviewer", pane_width=200, pane_height=50),
        "coordinator": dict(enabled=True, cli="claude", command="", prompt=_sample("Coordinate the author and reviewer, then confirm final acceptance.", "逐步协调作者与评审，确认最终验收。"),
                            briefing_each_step=True, model="demo-coordinator", effort="high", autonomy="workspace"),
        "roles": [_role("author", "codex", _sample("Write the report and support each conclusion with evidence.", "撰写报告，用明确的证据支持结论。")),
                  _role("reviewer", "claude", _sample("Check the logic, facts and readability. Flag anything that needs revision.", "检查论证、事实与可读性；指出需要修订之处。"))],
        "flow": [dict(role="author", prompt=_sample("Research the requirements and submit a first draft.", "研究需求并提交报告初稿。")),
                 dict(role="reviewer", prompt=_sample("Review the draft. List gaps in the evidence and suggest revisions.", "评审初稿，列出证据缺口与修订建议。")),
                 dict(role="author", prompt=_sample("Revise the report and respond to each review comment.", "根据评审修订报告，并逐条回应。")),
                 dict(role="reviewer", prompt=_sample("Review the revised report and confirm whether it is ready for delivery.", "复核修订版本，通过后给出明确的验收结论。"))],
    }


def _toml_value(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    return json.dumps(str(value), ensure_ascii=False)


def _serialize(data: dict) -> str:
    lines = [_sample("# Preview only. This template exists in memory.", "# 接口联调演示：此模板仅存在于预览服务器内存")]
    for key in ("task", "principles"):
        lines.append(f"{key} = {_toml_value(data.get(key, ''))}")
    for section in ("council", "coordinator"):
        lines += ["", f"[{section}]"]
        values = copy.deepcopy(data.get(section, {}))
        if section == "council":
            values["order"] = [r["name"] for r in data.get("roles", [])]
        lines += [f"{key} = {_toml_value(value)}" for key, value in values.items()]
    for section in ("roles", "flow"):
        for item in data.get(section, []):
            lines += ["", f"[[{section}]]"]
            lines += [f"{key} = {_toml_value(value)}" for key, value in item.items()]
    return "\n".join(lines) + "\n"


def _normalized(data: dict) -> dict:
    """Project parsed TOML into the same form fields, without any disk access."""
    baseline = _template()
    result = {"task": data.get("task", ""), "principles": data.get("principles", ""),
              "council": {**baseline["council"], **data.get("council", {})},
              "coordinator": {**baseline["coordinator"], "enabled": False, **data.get("coordinator", {})},
              "roles": [], "flow": copy.deepcopy(data.get("flow", []))}
    for r in data.get("roles", []):
        result["roles"].append({**_role(r.get("name", ""), "claude", ""), **r})
    order = result["council"].pop("order", [])
    if order:
        positions = {name: i for i, name in enumerate(order)}
        result["roles"].sort(key=lambda r: positions.get(r["name"], len(positions)))
    return result


def _validate(data: dict) -> str | None:
    roles = data.get("roles") or []
    if not roles:
        return "至少要有一个角色"
    names = [r.get("name", "") for r in roles]
    if len(names) != len(set(names)) or any(not ROLE_NAME.fullmatch(n) for n in names):
        return "角色名必须唯一且只含 字母数字-_"
    for role in roles + ([data.get("coordinator", {})] if data.get("coordinator", {}).get("enabled") else []):
        if role.get("cli") not in CLIS:
            return "CLI 类型不合法"
        if role.get("cli") == "other" and not role.get("command", "").strip():
            return "cli=other 必须填写自定义启动命令"
    if any(f.get("role") not in names for f in data.get("flow", [])):
        return "剧本条目引用了不存在的角色"
    return None


def _fixture_catalog() -> dict:
    catalog = {cli: dict(models=[{"id": f"demo-{cli}", "label": _sample(f"{cli} demo model", f"{cli} 演示模型")}],
                         efforts=["high", "medium", "low"], best_model=f"demo-{cli}",
                         best_effort="high", source=_sample("In-memory preview, no CLI started", "内存 fixture，未执行 CLI"), default_hint=_sample("Preview default", "演示默认"),
                         council_default=DATA.model_defaults.get(cli) or {"model": "", "effort": ""})
               for cli in CLIS}
    levels = ["max", "high", "low"]
    catalog["kimi"].update(efforts=levels, best_effort="max", effort_locked=False,
                           effort_note="仅本会话，经 /model 的 Alt+S 应用")
    catalog["kimi"]["models"][0].update(efforts=levels, support_efforts=levels)
    return catalog


class PreviewData:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.reset()

    def reset(self, lang: str | None = None) -> None:
        global SAMPLE_LANG
        if lang in ("en", "zh"):
            SAMPLE_LANG = lang
        self.templates = {"pair-review.toml": _template()}
        self.raw = {name: _serialize(data) for name, data in self.templates.items()}
        self.mtimes = {name: time.time() for name in self.templates}
        self.requests: list[dict] = []
        self.feedback: list[str] = []
        self.model_defaults: dict = {}
        self.state = {
            "workspace": PREVIEW_WORKSPACE, "running": True, "plan": {},
            "progress": dict(run_id="run024", template="pair-review.toml", step=2, flow_index=1,
                             role="reviewer", waiting="reviewer", elapsed=42, since=time.time() - 42,
                             state="waiting_human", turns_done=3),
            "resumable": dict(run_id="run024", template="pair-review.toml", task=_template()["task"],
                              turns_done=1, step=2, last_role="author", updated=_sample("Preview checkpoint", "演示检查点")),
            "weblog": _sample("[Preview] run024 · Draft complete. The reviewer needs permission.", "[模拟] run024：作者初稿完成；reviewer 等待权限处理。"),
            "status": _sample("[Preview] WAITING_HUMAN reviewer", "[模拟] WAITING_HUMAN reviewer"),
            "journal": '\n'.join(json.dumps(e, ensure_ascii=False) for e in [
                dict(kind="turn_done", role="author", round=1),
                dict(kind="dispatch", role="reviewer", round=2),
                dict(kind="waiting_human", role="reviewer", reason=_sample("Sample permission prompt", "模拟权限确认"))]),
            "notes": _sample("# COUNCIL_NOTES\n\nPreview with sample data.\nDraft complete. Waiting for reviewer permissions.", "# COUNCIL_NOTES\n\n接口联调演示，所有内容为模拟数据。\n初稿已完成，等待 reviewer 确认权限后继续。"),
            "manual": {"manual": 0, "git_moved": False, "panes_active": 0, "since": _sample("start of preview", "演示开始")},
        }

    def roles(self, template: str) -> list[dict]:
        data = self.templates[template]
        items = []
        if data["coordinator"].get("enabled"):
            items.append({**data["coordinator"], "name": "_coordinator"})
        items += data["roles"]
        return [dict(name=r["name"], cli=r["cli"], session="ccpreview_" + r["name"],
                     command=r.get("command") or _sample(f"{r['cli']} [simulated launch]", f"{r['cli']} [模拟启动命令]"),
                     coordinator=r["name"] == "_coordinator", default=_sample("Demo model · high", "演示模型 · high"), alive=True)
                for r in items]


DATA = PreviewData()


def _preview_page(page: str) -> str:
    banner = ('<div class="studio-banner" id="preview-mode-banner" '
              'style="background:#7a4313;color:#fff;border-bottom:1px solid #edc58f;min-height:34px;'
              'height:auto;padding:8px 16px;display:flex;gap:12px;flex-wrap:wrap;font:12px/1.5 sans-serif">'
              f'<span id="preview-mode-label" style="font-weight:700">{LABEL}</span>'
              '<span>按钮仅测试接口，无外部动作</span></div>')
    if '<div class="studio-banner">' in page:
        page = re.sub(r'<div class="studio-banner">.*?</div>', lambda _: banner, page, count=1, flags=re.S)
    else:
        page = page.replace("<body>", "<body>" + banner, 1)
    return page.replace("<title>", "<title>[模拟预览] ", 1)


class PreviewHandler(StudioHandler):
    """Never call a parent request handler: every API is an explicit fixture."""

    def do_GET(self) -> None:
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path in ("/studio", "/studio/"):
            return self._asset(_preview_page(build_page()).encode(), "text/html; charset=utf-8")
        if u.path in ("/", "/legacy"):
            return self._asset(_preview_page(webui.PAGE).encode(), "text/html; charset=utf-8")
        if u.path.startswith("/vendor/"):
            return super().do_GET()   # vendored xterm.js 走真实白名单(0.13.0)
        if u.path == "/api/term/stream":
            return self._stream_fixture(q.get("session", [""])[0])
        if u.path.startswith("/studio-assets/"):
            name = u.path.removeprefix("/studio-assets/")
            if name not in ASSET_TYPES:
                return self._json(404, {"error": "not found"})
            return self._asset((ASSETS / name).read_bytes(), ASSET_TYPES[name])
        with DATA.lock:
            if u.path == "/__preview__/requests":
                return self._json(200, copy.deepcopy(DATA.requests))
            if u.path == "/__preview__/state":
                return self._json(200, copy.deepcopy(DATA.state))
            name = q.get("name", ["pair-review.toml"])[0]
            template = q.get("template", ["pair-review.toml"])[0]
            if u.path == "/api/state":
                state = copy.deepcopy(DATA.state)
                state["templates"] = sorted(DATA.templates)
                state["workspace"] = q.get("workspace", [""])[0] or state["workspace"]
                return self._json(200, state)
            if u.path in ("/api/template", "/api/template_raw"):
                if name not in DATA.templates:
                    return self._json(400, {"error": "unknown template"})
                with_rev = q.get("with_revision", [""])[0] in ("1", "true", "yes")
                rev = hashlib.sha256(DATA.raw[name].encode("utf-8")).hexdigest()
                mt = DATA.mtimes.get(name, 0)
                if u.path == "/api/template":
                    value = copy.deepcopy(DATA.templates[name])
                    value["mtime"] = mt
                    if with_rev:
                        value["name"] = name
                        value["revision"] = rev
                else:
                    value = {"text": DATA.raw[name]}
                    if with_rev:
                        value.update({"name": name, "revision": rev, "mtime": mt})
                return self._json(200, value)
            if u.path == "/api/roles":
                if template not in DATA.templates:
                    return self._json(400, {"error": "unknown template"})
                return self._json(200, DATA.roles(template))
            if u.path == "/api/term":
                session = q.get("session", [""])[0]
                text = self._term_text(session)
                if text is None:
                    return self._json(400, {"error": "bad preview session"})
                return self._json(200, dict(alive=True, text=text, identity=_sample("Demo model · high", "演示模型 · high")))
            if u.path == "/api/models":
                return self._json(200, _fixture_catalog())
            if u.path == "/api/agents":              # 与 fixture 的进度一致:author 在干活,reviewer 在等人
                now = time.time()
                agents = [dict(name="author", state="working", source="hook", since=now - 42, tool="Bash", last=""),
                          dict(name="reviewer", state="waiting", source="screen", since=now - 12, tool="",
                               last="Do you trust the files in this folder?")]
                return self._json(200, dict(agents=agents, counts={"working": 1, "waiting": 1}, t=now))
            if u.path == "/api/model_defaults":
                return self._json(200, {"defaults": copy.deepcopy(DATA.model_defaults)})
            if u.path == "/api/files":
                ws = q.get("workspace", [""])[0] or DATA.state["workspace"]
                return self._json(200, dict(files=[dict(name="report-draft.md", size=12480, mtime="09-22 10:24"),
                                                  dict(name="COUNCIL_NOTES.md", size=832, mtime="09-22 10:25"),
                                                  dict(name="references/", size=0, mtime="09-22 10:18")],
                                           latest_run=ws + "/.council/runs/run024", notes=ws + "/COUNCIL_NOTES.md"))
            if u.path == "/api/file":   # 0.12.0 网页内查看正文的 fixture;只服务上面列出的文本文件
                name = q.get("name", [""])[0]
                texts = {
                    "report-draft.md": _sample("# Report draft (sample data)\n\nThis is fixture text for testing the file viewer.\n\n1. Background\n2. Findings\n3. Recommendations\n", "# 报告初稿（模拟数据）\n\n此处为 fixture 正文，仅用于验证网页内查看功能，并非真实产出。\n\n第一节：背景。\n第二节：发现。\n第三节：建议。\n"),
                    "COUNCIL_NOTES.md": _sample("# Delivery notes (sample data)\n\n- Report draft ready. See report-draft.md.\n", "# 产出说明（模拟数据）\n\n- 报告初稿已完成，见 report-draft.md。\n"),
                }
                if name in texts:
                    text = texts[name]
                    return self._json(200, dict(ok=True, name=name, size=len(text.encode()),
                                                binary=False, truncated=False, text=text))
                return self._json(404, {"error": f"不存在: {name}(fixture 只模拟列出的文件)"})
            if u.path == "/api/feedback":
                return self._json(200, dict(total=len(DATA.feedback), open=len(DATA.feedback),
                                           tail="\n\n".join(DATA.feedback) or _sample("(Preview: no feedback yet)", "（模拟：尚未提交反馈）")))
        return self._json(404, {"error": "not found — fixture routes only"})

    def _term_text(self, session: str) -> str | None:
        """轮询镜像与实时流共用的终端文本(两条显示路径内容必须一致)。"""
        if not re.fullmatch(r"ccpreview_[A-Za-z0-9_-]+", session):
            return None
        role = session.removeprefix("ccpreview_")
        waiting = DATA.state.get("progress", {}).get("waiting") == role
        if SAMPLE_LANG == "en":
            return (f"\x1b[36m[Preview · no CLI connected]\x1b[0m\nsession: {session}\n\n"
                    + ("\x1b[33mPermission required — waiting for input\x1b[0m\n"
                       "Allow reading report-draft.md?\n  ❯ Yes, allow once\n    No\n\n"
                       "↑↓ Select · Enter to confirm (preview)" if waiting else
                       f"\x1b[32m{role} · Sample session ready\x1b[0m\n"
                       "Research notes and draft ready.\n"
                       "ANSI preview · no live process.\n\n❯ "))
        return (f"\x1b[36m[{LABEL}]\x1b[0m\n"
                f"session: {session}\n\n"
                + ("\x1b[33mPermission required — 等待你处理\x1b[0m\n"
                   "Allow reading report-draft.md?\n  ❯ Yes, allow once\n    No\n\n"
                   "↑↓ 选择，Enter 确认（仅模拟接口）" if waiting else
                   f"\x1b[32m{role} · 模拟会话已就绪\x1b[0m\n"
                   "研究笔记与初稿已整理。\n此处展示 ANSI 文本和复制交互，无真实进程。\n\n❯ "))

    def _stream_fixture(self, session: str) -> None:
        """0.13.0 实时终端 fixture:meta + 一帧 canned 全屏,之后心跳到浏览器断开。"""
        text = self._term_text(session)
        if text is None:
            return self._json(400, {"error": "bad preview session"})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            for frame in (webui._sse_frame("meta", {"cols": 180, "rows": 42}),
                          webui._sse_frame("data", text.replace("\n", "\r\n").encode())):
                self.wfile.write(frame)
                self.wfile.flush()
            while True:                    # 心跳保活;断开时写失败即收摊(线程随连接结束)
                time.sleep(2)
                self.wfile.write(webui._sse_frame("ping", b""))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_POST(self) -> None:
        try:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= 1_000_000:
                return self._json(413, {"error": "preview request too large"})
            body = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(body, dict):
                raise ValueError("object expected")
        except (ValueError, UnicodeError):
            return self._json(400, {"error": "bad json"})
        path = urlparse(self.path).path
        with DATA.lock:
            if path == "/__preview__/reset":
                DATA.reset(body.get("lang"))
                return self._json(200, {"ok": True, "note": "模拟数据已重置"})
            if path == "/__preview__/state":
                for key, value in body.items():
                    if key == "progress" and isinstance(value, dict):
                        DATA.state.setdefault("progress", {}).update(value)
                    else:
                        DATA.state[key] = value
                return self._json(200, {"ok": True, "state": copy.deepcopy(DATA.state)})
            if not path.startswith("/api/"):
                return self._json(404, {"error": "not found — fixture routes only"})
            record = dict(id=len(DATA.requests) + 1, method="POST", path=path, body=copy.deepcopy(body))
            DATA.requests.append(record)
            if path == "/api/decide":            # 「⏸ 暂停等你决定」的回答:校验 run_id / pause_id / options
                choice = body.get("choice")
                if choice not in ("raise", "continue", "wait", "switch", "stop", "ready", "once", "relaunch", "feedback"):
                    return self._json(400, {"error": "无效选项"})
                prog = DATA.state.setdefault("progress", {})
                cur_run = prog.get("run_id") or "run024"
                if body.get("run_id") and body.get("run_id") != cur_run:
                    return self._json(409, {"error": "运行已切换，已保留草稿", "code": "stale_run"})
                pz = prog.get("pause")
                if pz:
                    cur_pid = pz.get("pause_id") or ""
                    if body.get("pause_id") and cur_pid and body.get("pause_id") != cur_pid:
                        return self._json(409, {"error": "该提问已过期，已保留草稿", "code": "stale_pause"})
                    allowed = pz.get("options")
                    if isinstance(allowed, list) and allowed and choice not in allowed:
                        return self._json(409, {"error": f"当前暂停不允许选项 {choice!r}", "code": "disallowed_choice"})
                prog["state"] = "running"
                prog.pop("pause", None)
                return self._json(200, {"ok": True, "run_id": cur_run,
                                        "pause_id": (pz or {}).get("pause_id", ""),
                                        "template_updated": choice == "raise"})
            try:
                status, result = self._post_fixture(path, body)
            except (KeyError, TypeError, ValueError) as exc:
                status, result = 400, {"error": f"invalid fixture payload: {exc}"}
            record["status"] = status
            return self._json(status, result)

    def _post_fixture(self, path: str, body: dict) -> tuple[int, dict]:
        ok = {"ok": True, "simulated": True, "note": "仅模拟接口，未执行任何外部操作"}
        if path == "/api/models/refresh":
            return 200, {"catalog": _fixture_catalog(), "log": [
                {"cli": cli, "what": _sample("Simulated refresh", "模拟刷新"), "ok": True, "detail": _sample("In-memory preview, no CLI started", "内存 fixture,未执行任何 CLI")} for cli in CLIS]}
        if path == "/api/model_defaults":
            want = body.get("defaults")
            if not isinstance(want, dict) or any(cli not in CLIS for cli in want):
                return 400, {"error": "未知的 CLI"}
            DATA.model_defaults = {cli: {"model": str(v.get("model") or ""), "effort": str(v.get("effort") or "")}
                                   for cli, v in want.items()}
            return 200, {"ok": True, "defaults": copy.deepcopy(DATA.model_defaults)}
        template = body.get("template", "pair-review.toml")
        if path in ("/api/run", "/api/resume", "/api/plan", "/api/launch", "/api/inject") and template not in DATA.templates:
            return 400, {"error": "unknown template"}
        if path in ("/api/run", "/api/resume"):
            if body.get("dry"):
                return 200, {**ok, "log": "内存中的 dry-run.log", "resumed": ""}
            if path == "/api/run" and not body.get("confirm"):
                return 400, {"error": "该模板会驱动真实订阅 CLI：请勾选确认框（本页仅模拟校验）"}
            if DATA.state["running"]:
                return 409, {"error": "已有 council 运行中（模拟严格串行），请先停止"}
            fresh = bool(body.get("fresh"))
            run_id = "run025" if fresh else "run024"
            DATA.state.update(running=True, status=_sample("[Preview] RUNNING", "[模拟] RUNNING"), weblog=_sample("[Preview] Request received. No CLI started.", "[模拟] 请求已接收，未启动 CLI"))
            DATA.state["progress"] = dict(run_id=run_id, template=template, step=1 if fresh else 2,
                                          flow_index=0 if fresh else 1, role="author" if fresh else "reviewer", elapsed=0)
            return 200, {**ok, "log": "内存中的 run.log", "run_id": run_id, "resumed": "" if fresh else run_id,
                         "step": DATA.state["progress"]["step"], "turns_done": 0 if fresh else 1}
        if path == "/api/ask":                 # 「✋ 插话」:模拟引擎记下,下一步派发前暂停等反馈
            if not DATA.state.get("running"):
                return 409, {"error": "没有正在跑的 run"}
            return 200, {**ok, "run_id": DATA.state["progress"].get("run_id"),
                         "note": "已记下:当前这一步做完、派下一步之前会暂停等你的反馈(面板会出现在进度条位置,并有桌面通知)"}
        if path == "/api/stop":
            DATA.state.update(running=False, status=_sample("[Preview] STOPPED", "[模拟] STOPPED"))
            DATA.state["progress"].pop("waiting", None)
            DATA.state["progress"].pop("role", None)
            return 200, {**ok, "run_id": DATA.state["progress"]["run_id"]}
        if path == "/api/plan":
            if DATA.state["running"]:
                return 409, {"error": "已有 council 运行中（模拟），请先停止"}
            data = body.get("data") or DATA.templates[template]
            if not body.get("task", "").strip():
                return 400, {"error": "起草需要任务描述"}
            if not data.get("coordinator", {}).get("enabled"):
                return 400, {"error": "还没启用 coordinator"}
            if data["coordinator"].get("cli") != "echo" and not body.get("confirm"):
                return 400, {"error": "请勾选确认驱动真实 CLI（此处仅模拟校验）"}
            error = _validate(data)
            if error:
                return 400, {"error": error}
            name = body.get("out") or "draft-preview.toml"
            if not TPL_NAME.fullmatch(name):
                return 400, {"error": "非法草稿文件名"}
            if name in DATA.templates:
                return 409, {"error": "已存在同名模板"}
            DATA.templates[name] = copy.deepcopy(data)
            DATA.templates[name]["task"] = body["task"]
            DATA.raw[name] = _serialize(DATA.templates[name])
            DATA.state["plan"] = {"state": "ok", "log": _sample("Sample draft ready", "模拟起草已完成")}
            return 200, {**ok, "draft": name}
        if path == "/api/template":
            name, data = body.get("name", ""), body.get("data", {})
            if not TPL_NAME.fullmatch(name):
                return 400, {"error": "非法模板名"}
            save_as = bool(body.get("save_as"))
            overwrite = bool(body.get("overwrite"))
            exp_rev = body.get("expected_revision")
            source_name = body.get("source_name")
            if source_name and not save_as and source_name != name:
                return 409, {"error": "目标模板与来源不一致", "conflict": "name_mismatch"}
            error = _validate(data)
            if error:
                return 400, {"error": error}
            if save_as and name in DATA.raw:
                cur_rev = hashlib.sha256(DATA.raw[name].encode("utf-8")).hexdigest()
                if not overwrite:
                    return 409, {"error": f"已存在同名模板 {name}", "conflict": "exists", "current_revision": cur_rev}
                if exp_rev is not None and cur_rev != exp_rev:
                    return 409, {"error": "版本冲突", "conflict": "revision_mismatch", "current_revision": cur_rev}
            elif not save_as and exp_rev is not None:
                if name not in DATA.raw:
                    return 409, {"error": "模板不存在或已改名", "conflict": "missing"}
                cur_rev = hashlib.sha256(DATA.raw[name].encode("utf-8")).hexdigest()
                if cur_rev != exp_rev:
                    return 409, {"error": "模板版本冲突", "conflict": "revision_mismatch", "current_revision": cur_rev}
            data = _normalized(copy.deepcopy(data))
            if body.get("workspace"):
                data["council"]["workspace"] = body["workspace"]
            raw_text = _serialize(data)
            DATA.templates[name], DATA.raw[name], DATA.mtimes[name] = data, raw_text, time.time()
            new_rev = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            return 200, {**ok, "name": name, "workspace": data["council"]["workspace"],
                         "revision": new_rev, "mtime": DATA.mtimes[name]}
        if path == "/api/template_raw":
            name, text = body.get("name", ""), body.get("text", "")
            if not TPL_NAME.fullmatch(name):
                return 400, {"error": "非法模板名"}
            exp_rev = body.get("expected_revision")
            source_name = body.get("source_name")
            if source_name and source_name != name:
                return 409, {"error": "目标模板与来源不一致", "conflict": "name_mismatch"}
            if exp_rev is not None:
                if name not in DATA.raw:
                    return 409, {"error": "模板不存在或已改名", "conflict": "missing"}
                cur_rev = hashlib.sha256(DATA.raw[name].encode("utf-8")).hexdigest()
                if cur_rev != exp_rev:
                    return 409, {"error": "源码版本冲突", "conflict": "revision_mismatch", "current_revision": cur_rev}
            try:
                data = _normalized(tomllib.loads(text))
            except (tomllib.TOMLDecodeError, TypeError, AttributeError) as exc:
                return 400, {"error": f"TOML 语法错误: {exc}"}
            DATA.templates[name], DATA.raw[name], DATA.mtimes[name] = data, text, time.time()
            new_rev = hashlib.sha256(text.encode("utf-8")).hexdigest()
            return 200, {**ok, "name": name, "revision": new_rev, "mtime": DATA.mtimes[name]}
        if path == "/api/template_rename":
            name, new = body.get("name", ""), body.get("new", "")
            if not TPL_NAME.fullmatch(name) or not TPL_NAME.fullmatch(new):
                return 400, {"error": "非法模板名"}
            if name in SHIPPED:
                return 400, {"error": "内置模板不能改名，请先另存"}
            if name not in DATA.templates:
                return 404, {"error": "模板不存在"}
            if new in DATA.templates:
                return 409, {"error": "已存在同名模板"}
            DATA.templates[new], DATA.raw[new] = DATA.templates.pop(name), DATA.raw.pop(name)
            DATA.mtimes[new] = DATA.mtimes.pop(name, time.time())
            return 200, {**ok, "name": new}
        if path == "/api/inject":
            if DATA.state["running"]:
                return 409, {"error": "council 运行中，注入 prompt 会破坏严格串行；先停止再手动干预（模拟）"}
            text = body.get("text", "").strip()
            if not text or len(text) > 20000:
                return 400, {"error": "prompt 为空或超过 20000 字符"}
            names = {r["name"] for r in DATA.roles(template)}
            if body.get("role") not in names:
                return 400, {"error": "unknown role"}
            DATA.state["manual"]["manual"] += 1
            return 200, {**ok, "session": "ccpreview_" + body["role"], "submitted": bool(body.get("submit"))}
        if path == "/api/keys":
            session = body.get("session", "")
            if not re.fullmatch(r"ccpreview_[A-Za-z0-9_-]+", session):
                return 400, {"error": "unknown preview session"}
            role = session.removeprefix("ccpreview_")
            if DATA.state["running"] and DATA.state.get("progress", {}).get("waiting") != role:
                return 409, {"error": "council 运行中且该终端不在等人画面，打键被锁定（模拟）"}
            if body.get("key") and body["key"] not in KEYS:
                return 400, {"error": "key not allowed"}
            return 200, ok
        if path == "/api/launch":
            if body.get("relaunch") and DATA.state["running"]:
                return 409, {"error": "council 运行中，不能重启角色应用新设置（模拟）"}
            roles = {r["name"]: r for r in DATA.roles(template)}
            role = roles.get(body.get("role"))
            if not role:
                return 400, {"error": "unknown role"}
            if body.get("apply"):          # 「应用到终端」:模拟一次成功的会话内切换
                return 200, {**ok, "session": role["session"], "command": role["command"],
                             "switched": True, "identity": _sample("Demo model · high", "演示模型 · high")}
            return 200, {**ok, "session": role["session"], "command": role["command"],
                         "relaunched": bool(body.get("relaunch"))}
        if path == "/api/feedback":
            text = body.get("text", "").strip()
            if not text or len(text) > 20000:
                return 400, {"error": "反馈为空或过长"}
            DATA.feedback.append(_sample("[Preview feedback, in memory only]\n", "[模拟反馈，仅内存]\n") + text)
            return 200, {**ok, "total": len(DATA.feedback), "file": "内存中的 FEEDBACK.md"}
        if path == "/api/pickdir":
            return 200, {**ok, "path": PREVIEW_WORKSPACE + "/selected"}
        if path in ("/api/open", "/api/openws"):
            return 200, ok
        return 404, {"error": "not found — fixture routes only"}


def serve(port: int = 8780, lang: str = "en") -> None:
    DATA.reset(lang)
    with ThreadingHTTPServer(("127.0.0.1", port), PreviewHandler) as server:
        print(_sample("Interactive preview · no CLI connected", LABEL), flush=True)
        print(f"http://127.0.0.1:{server.server_port}/studio?lang={lang}", flush=True)
        print("Memory fixtures only. No AI CLI, tmux, or real workspace is accessed.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nPreview stopped; no real sessions were affected.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--lang", choices=("en", "zh"), default="en", help="Language for simulated content")
    args = parser.parse_args()
    serve(args.port, args.lang)
