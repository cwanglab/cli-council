# Copyright (c) 2026 cwanglab (https://cwanglab.github.io)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Local web console for cli-council — stdlib only, binds 127.0.0.1 ONLY.

v3: full template editing in the page (add/remove roles, per-role prompt/cli/command,
execution order, coordinator settings) + live terminal mirrors of the REAL tmux panes.
The key-send bar exists ONLY as a rescue channel for login/permission screens — a normal
run is fully automatic: coordinator composes each role's briefing, harness dispatches in
order. Zero-API / zero-credential rules apply (docs/DESIGN-QA.md v0.5 T7): we never log in for
you — we only mirror terminals and forward keys you explicitly send.
"""
from __future__ import annotations

import base64
import codecs
import hashlib
import ipaddress
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__ as _VERSION
from . import adapters, engine, events, ledger, modeldefaults, switching, tmuxio
from . import hostos

ROOT = Path(__file__).resolve().parent.parent
_procs: dict[str, subprocess.Popen] = {}
# 每个会话"实际在跑的模型·effort"(从窗格横幅读,adapters.identity)。缓存:横幅只在启动时打印一次,
# 干活后会滚出可视区,缓存住第一次读到的值,之后即使横幅没了也照常显示(2026-09-16)。
_IDENTITY: dict[str, str] = {}
_START_LOCK = threading.Lock()   # audit H2: close the check→spawn TOCTOU window
_TEMPLATE_LOCK = threading.RLock()   # C05: serialize template read-check-write / rename / ceiling updates
# 会话名:旧全局式 cc_<role> 与项目级 cc<workspace-hash>_<role> 都要认(2026-09-01 改名后)
_SESSION_RE = re.compile(r"^cc[a-z0-9]{0,12}_[A-Za-z0-9_\-]+\Z")
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]+\Z")
_TPL_RE = re.compile(r"^[A-Za-z0-9_\-]+\.toml\Z")
KEY_WHITELIST = {"Enter", "Escape", "Up", "Down", "Left", "Right", "Tab", "Space", "C-c", "BSpace"}
CLI_CHOICES = ["claude", "codex", "agy", "kimi", "muse", "other", "echo"]   # gemini CLI 已停服(2026-06),用 agy


# ------------------------------------------------------------------ template io
# Form saves rebuild TOML from fields. Keep the notice on shipped examples
# and their copies without adding a copyright claim to personal templates.
_TEMPLATE_NOTICE = """# Copyright (c) 2026 cwanglab (https://cwanglab.github.io)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council
"""


def _template_mtimes() -> dict:
    """各模板在磁盘上的修改时间:页面据此发现"当前模板被别人改了"(如 coordinator 交稿后又改)。"""
    return {p.name: p.stat().st_mtime for p in (ROOT / "templates").glob("*.toml")}


def _templates() -> list[str]:
    return sorted(p.name for p in (ROOT / "templates").glob("*.toml"))


def _template_revision_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _read_template_bytes(path: Path) -> tuple[bytes, float, str]:
    mtime = path.stat().st_mtime
    raw = path.read_bytes()
    return raw, mtime, _template_revision_bytes(raw)


def _write_template_atomic(path: Path, text: str) -> tuple[str, float]:
    """Same-dir atomic write so concurrent readers never observe half-written TOML."""
    raw = text.encode("utf-8")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return _template_revision_bytes(raw), path.stat().st_mtime


def _template_json(name: str, with_revision: bool = False) -> dict:
    path = ROOT / "templates" / name
    with _TEMPLATE_LOCK:
        raw_bytes, mtime, rev = _read_template_bytes(path)
    data = tomllib.loads(raw_bytes.decode("utf-8"))
    c = data.get("council", {})
    co = data.get("coordinator", {})
    raw = data.get("roles", [])
    order = c.get("order") or [r["name"] for r in raw]
    by = {r["name"]: r for r in raw}
    def role_json(r):
        return {"name": r["name"], "cli": r.get("cli", "claude"),
                "command": r.get("command", ""),
                "model": r.get("model", ""),
                "effort": r.get("effort", ""),
                "autonomy": r.get("autonomy", "full"),
                "visibility": r.get("visibility", "full"),
                # fallback(额度耗尽备选链)此前不透传:网页点一次"保存模板"就静默丢失(2026-09-22 修复)
                "fallback": list(r.get("fallback", [])),
                "prompt": r.get("prompt", "")}
    roles = [role_json(by[n]) for n in order if n in by]
    roles += [role_json(r) for r in raw if r["name"] not in order]
    out = {
        "mtime": mtime,
        "task": data.get("task", ""),
        "principles": data.get("principles", ""),
        "council": {   # 全量透传,缺省与 engine.load 一致(往返无损,audit H3)
            "workspace": c.get("workspace", "./workspace"),
            "max_rounds": c.get("max_rounds", 2),
            "until_converge": bool(c.get("until_converge", False)),
            "gap_seconds": c.get("gap_seconds", 25.0),
            "jitter_seconds": c.get("jitter_seconds", 10.0),
            "turn_timeout": c.get("turn_timeout", 3600.0),     # 缺省与 engine.load 一致(2026-10-08 起 1 小时);此前是 300,表单保存即把超时砍成 5 分钟
            "ready_timeout": c.get("ready_timeout", 90.0),
            "max_turns_per_run": c.get("max_turns_per_run", 40),
            "on_rate_limit": c.get("on_rate_limit", "ask"),    # 缺省必须与 engine.load 一致(2026-10-03 起默认 ask=暂停问你)
            "limit_retry_minutes": c.get("limit_retry_minutes", 60.0),   # 以下两个字段此前不透传,网页保存即丢
            "limit_max_waits": c.get("limit_max_waits", 8),
            "converge_guard": bool(c.get("converge_guard", True)),
            "judge_screens": bool(c.get("judge_screens", True)),   # 此前不透传:模板写了 false,网页保存一次就悄悄变回 true
            "strip_mcp": bool(c.get("strip_mcp", True)),
            "gate_role": c.get("gate_role", ""),
            "pane_width": c.get("pane_width", 200),
            "pane_height": c.get("pane_height", 50),
            "rotate_roles": list(c.get("rotate_roles", [])),   # 2026-10-17 模型互换;不透传则网页保存即丢
            "rotate_watch": list(c.get("rotate_watch", [])),
        },
        "coordinator": {"enabled": bool(co.get("enabled")), "cli": co.get("cli", "claude"),
                        "command": co.get("command", ""), "prompt": co.get("prompt", ""),
                        "briefing_each_step": bool(co.get("briefing_each_step", False)),
                        "model": co.get("model", ""),
                        "effort": co.get("effort", ""),
                        "fallback": list(co.get("fallback", [])),   # 与角色同理,此前网页保存即丢
                        "autonomy": co.get("autonomy", "full")},
        "roles": roles,
        "flow": [{"role": f.get("role", ""), "prompt": f.get("prompt", ""),
                  "parallel": bool(f.get("parallel", False))}       # 与上一条同时跑(并行组,2026-11-23)
                 for f in data.get("flow", [])],
    }
    if raw_bytes.startswith(_TEMPLATE_NOTICE.encode()):
        out["retain_notice"] = True
    if with_revision:
        out["name"] = name
        out["revision"] = rev
    return out


def _tstr(s) -> str:
    return json.dumps(str(s), ensure_ascii=False)   # JSON string == valid TOML basic string


def _serialize_template(d: dict) -> str:
    c, co, roles = d.get("council", {}), d.get("coordinator", {}), d.get("roles", [])
    L = ["# 由 cli-council 网页控制台保存", f"task = {_tstr(d.get('task', ''))}"]
    if d.get("retain_notice"):
        L.insert(0, _TEMPLATE_NOTICE)
    if d.get("principles", "").strip():
        L.append(f"principles = {_tstr(d['principles'])}")
    L.append("")
    if co.get("enabled"):
        L += ["[coordinator]", "enabled = true", f"cli = {_tstr(co.get('cli', 'claude'))}"]
        if co.get("command"):
            L.append(f"command = {_tstr(co['command'])}")
        if co.get("model"):
            L.append(f"model = {_tstr(co['model'])}")
        if co.get("effort"):
            L.append(f"effort = {_tstr(co['effort'])}")
        L.append(f"autonomy = {_tstr(co.get('autonomy') or 'full')}")
        if co.get("fallback"):
            L.append("fallback = [" + ", ".join(_tstr(x) for x in co["fallback"]) + "]")
        if co.get("briefing_each_step"):
            L.append("briefing_each_step = true")
        L += [f"prompt = {_tstr(co.get('prompt', ''))}", ""]
    L += ["[council]", f"workspace = {_tstr(c.get('workspace', './workspace'))}"]
    L.append("order = [" + ", ".join(_tstr(r["name"]) for r in roles) + "]")
    L.append(f"max_rounds = {int(c.get('max_rounds', 2) or 2)}")
    L.append("until_converge = " + ("true" if c.get("until_converge") else "false"))
    for k in ("gap_seconds", "jitter_seconds", "turn_timeout", "ready_timeout"):
        v = c.get(k)
        if v not in (None, ""):
            L.append(f"{k} = {float(v):g}")
    if c.get("max_turns_per_run") not in (None, ""):
        L.append(f"max_turns_per_run = {int(c['max_turns_per_run'])}")
    if c.get("on_rate_limit"):
        L.append(f"on_rate_limit = {_tstr(c['on_rate_limit'])}")
    if c.get("limit_retry_minutes") not in (None, ""):
        L.append(f"limit_retry_minutes = {float(c['limit_retry_minutes']):g}")
    if c.get("limit_max_waits") not in (None, ""):
        L.append(f"limit_max_waits = {int(c['limit_max_waits'])}")
    L.append("converge_guard = " + ("true" if c.get("converge_guard", True) else "false"))
    L.append("strip_mcp = " + ("true" if c.get("strip_mcp", True) else "false"))
    if not c.get("judge_screens", True):          # 默认 true 不写出,已有模板的保存结果不变
        L.append("judge_screens = false")
    if c.get("gate_role"):
        L.append(f"gate_role = {_tstr(c['gate_role'])}")
    if int(c.get("pane_width", 200) or 200) != 200:
        L.append(f"pane_width = {int(c['pane_width'])}")
    if int(c.get("pane_height", 50) or 50) != 50:
        L.append(f"pane_height = {int(c['pane_height'])}")
    for k in ("rotate_roles", "rotate_watch"):
        if c.get(k):
            L.append(f"{k} = [" + ", ".join(_tstr(x) for x in c[k]) + "]")
    L.append("")
    for r in roles:
        L += ["[[roles]]", f"name = {_tstr(r['name'])}", f"cli = {_tstr(r.get('cli', 'claude'))}"]
        if r.get("command"):
            L.append(f"command = {_tstr(r['command'])}")
        if r.get("model"):
            L.append(f"model = {_tstr(r['model'])}")
        if r.get("effort"):
            L.append(f"effort = {_tstr(r['effort'])}")
        L.append(f"autonomy = {_tstr(r.get('autonomy') or 'full')}")
        if r.get("fallback"):
            L.append("fallback = [" + ", ".join(_tstr(x) for x in r["fallback"]) + "]")
        if r.get("visibility") and r["visibility"] != "full":
            L.append(f"visibility = {_tstr(r['visibility'])}")
        L += [f"prompt = {_tstr(r.get('prompt', ''))}", ""]
    for f in d.get("flow", []):
        L += ["[[flow]]", f"role = {_tstr(f['role'])}"]
        if f.get("parallel"):
            L.append("parallel = true")
        L += [f"prompt = {_tstr(f.get('prompt', ''))}", ""]
    return "\n".join(L)


def _validate_template_data(d: dict) -> str | None:
    """网页编辑器状态(JSON)的合法性检查;返回错误文案,合法则 None。保存与起草共用。
    只有 coordinator、没有角色的模板是合法的"空白底板":起草时 coordinator 会设计角色(2026-10-08 用户从空模板起草,
    被"至少要有一个角色"挡住);没有 coordinator 也没有角色才拒绝。启动零角色模板由 _start_run 单独拒绝。"""
    roles = d.get("roles") or []
    co = d.get("coordinator") or {}
    if not roles and not co.get("enabled"):
        return "至少要有一个角色,或启用 coordinator 让它起草出角色"
    names = [r.get("name", "") for r in roles]
    if len(set(names)) != len(names) or not all(_NAME_RE.match(n) for n in names):
        return "角色名必须唯一且只含 字母数字-_"
    for r in roles:
        if r.get("cli") not in CLI_CHOICES:
            return f"角色 {r.get('name')} 的 cli 非法"
        if r.get("cli") == "other" and not (r.get("command") or "").strip():
            return f"角色 {r.get('name')}: cli=other 必须填写自定义启动命令(可带 flags)"
    co = d.get("coordinator") or {}
    if co.get("enabled") and co.get("cli") == "other" and not (co.get("command") or "").strip():
        return "coordinator: cli=other 必须填写自定义启动命令"
    for f in d.get("flow", []):
        if f.get("role") not in names:
            return f"剧本条目引用了不存在的角色 {f.get('role')!r}"
    cli_of = {r.get("name"): r.get("cli") for r in roles}
    why = engine.flow_parallel_error([(f.get("role"), cli_of[f.get("role")], bool(f.get("parallel")))
                                      for f in d.get("flow", [])])
    return why or None


SHIPPED_TEMPLATES = {"pair-review.toml", "code-audit.toml", "doc-review.toml",
                     "selftest.toml", "selftest-flow.toml", "selftest-coordinated.toml"}


def _rename_template(body: dict) -> tuple[int, dict]:
    """把模板文件改名(2026-09-16 用户要求:起草出来的 draft-时分秒.toml 想改成有意义的名字)。
    随仓库发布的模板不许改(selftest.sh 与 README 按名字引用);目标已存在不覆盖。"""
    name, new = body.get("name", ""), (body.get("new") or "").strip()
    if not _TPL_RE.match(name) or not _TPL_RE.match(new):
        return 400, {"error": "模板名只能是 字母数字-_ 并以 .toml 结尾"}
    if name in SHIPPED_TEMPLATES:
        return 400, {"error": f"{name} 是随仓库发布的模板,不能改名;请用「另存」复制一份再改"}
    exp_rev = body.get("expected_revision")
    src, dst = ROOT / "templates" / name, ROOT / "templates" / new
    with _TEMPLATE_LOCK, engine.template_write_lock(src.parent):
        if not src.is_file():
            if exp_rev is not None:
                return 409, {"error": f"模板已被改名或删除: {name}", "conflict": "missing"}
            return 404, {"error": f"模板不存在: {name}"}
        if exp_rev is not None:
            _, _, cur_rev = _read_template_bytes(src)
            if cur_rev != exp_rev:
                return 409, {"error": f"模板 {name} 在磁盘上已被修改(版本冲突),请先核对后再改名",
                             "conflict": "revision_mismatch", "current_revision": cur_rev}
        if dst.exists():
            return 409, {"error": f"已存在同名模板: {new}", "conflict": "exists"}
        src.rename(dst)
        _, _, cur_rev = _read_template_bytes(dst)
    out = {"ok": True, "name": new}
    if exp_rev is not None or body.get("with_revision"):
        out["revision"] = cur_rev
    return 200, out


def _save_template(body: dict) -> tuple[int, dict]:
    name = body.get("name", "")
    d = body.get("data") or {}
    if not _TPL_RE.match(name):
        return 400, {"error": "模板名只能是 字母数字-_ 并以 .toml 结尾"}
    source_name = body.get("source_name")
    save_as = bool(body.get("save_as"))
    overwrite = bool(body.get("overwrite"))
    exp_rev = body.get("expected_revision")
    if source_name and not save_as and source_name != name:
        return 409, {"error": f"目标模板 {name} 与读取来源 {source_name} 不一致,已拒绝写入并保留草稿",
                     "conflict": "name_mismatch"}
    err = _validate_template_data(d)
    if err:
        return 400, {"error": err}
    # 保存顶部输入框中指定的工作区，避免重载模板后切换到默认目录。
    ws = (body.get("workspace") or "").strip()
    if ws:
        d.setdefault("council", {})["workspace"] = str(Path(ws).expanduser())
    text = _serialize_template(d)
    try:
        tomllib.loads(text)   # round-trip validation before touching disk
    except Exception as e:
        return 500, {"error": f"序列化自检失败: {e}"}
    path = ROOT / "templates" / name
    with _TEMPLATE_LOCK, engine.template_write_lock(path.parent):
        if save_as:
            if path.exists():
                _, _, cur_rev = _read_template_bytes(path)
                if not overwrite:
                    return 409, {"error": f"已存在同名模板 {name},请确认是否覆盖",
                                 "conflict": "exists", "current_revision": cur_rev}
                if exp_rev is not None and cur_rev != exp_rev:
                    return 409, {"error": f"目标模板 {name} 在确认期间已被修改,请重新核对",
                                 "conflict": "revision_mismatch", "current_revision": cur_rev}
        elif exp_rev is not None:
            if not path.is_file():
                return 409, {"error": f"模板 {name} 已被改名或删除,已保留你的草稿", "conflict": "missing"}
            _, _, cur_rev = _read_template_bytes(path)
            if cur_rev != exp_rev:
                return 409, {"error": f"模板 {name} 在磁盘上已被修改(版本冲突),已保留你的草稿",
                             "conflict": "revision_mismatch", "current_revision": cur_rev}
        new_rev, new_mtime = _write_template_atomic(path, text)
    return 200, {"ok": True, "name": name,
                 "workspace": (d.get("council") or {}).get("workspace", ""),
                 "revision": new_rev, "mtime": new_mtime}


def _save_template_raw(body: dict) -> tuple[int, dict]:
    name = body.get("name", "")
    if not _TPL_RE.match(name):
        return 400, {"error": "非法模板名"}
    source_name = body.get("source_name")
    exp_rev = body.get("expected_revision")
    want_rev = bool(exp_rev is not None or body.get("with_revision") or source_name)
    if source_name and source_name != name:
        return 409, {"error": f"目标模板 {name} 与读取来源 {source_name} 不一致,已拒绝写入并保留草稿",
                     "conflict": "name_mismatch"}
    text = body.get("text", "")
    try:
        tomllib.loads(text)
    except Exception as e:
        return 400, {"error": f"TOML 语法错误: {e}"}
    path = ROOT / "templates" / name
    with _TEMPLATE_LOCK, engine.template_write_lock(path.parent):
        if exp_rev is not None:
            if not path.is_file():
                return 409, {"error": f"模板 {name} 已被改名或删除,已保留你的源码草稿", "conflict": "missing"}
            _, _, cur_rev = _read_template_bytes(path)
            if cur_rev != exp_rev:
                return 409, {"error": f"模板 {name} 在磁盘上已被修改(版本冲突),已保留你的源码草稿",
                             "conflict": "revision_mismatch", "current_revision": cur_rev}
        new_rev, new_mtime = _write_template_atomic(path, text)
    if want_rev:
        return 200, {"ok": True, "name": name, "revision": new_rev, "mtime": new_mtime}
    return 200, {"ok": True}


# ------------------------------------------------------------------ runtime helpers
_CLI_DEFAULT: dict[str, str] = {}


def _login_shell() -> str:
    """council 在 tmux 里给角色敲命令;tmux 的 default-command 为空时,它以**登录 shell**
    启动 default-shell,而 default-shell 默认取 $SHELL。所以要知道角色里敲下的 `claude`
    实际是什么,必须问同一个 shell,不能写死 bash(Mac 的登录 shell 是 zsh)。"""
    import pwd
    sh = os.environ.get("SHELL", "")
    if not sh:
        try:
            sh = pwd.getpwuid(os.getuid()).pw_shell
        except KeyError:
            sh = ""
    return sh or "/bin/sh"


def _shell_definition(cmd: str) -> str:
    """在用户的登录 shell 里(交互 + 登录,与 tmux 会话同源)查 `cmd` 解析成什么,**连函数体一起**。
    2026-09-29 Mac 实测:zsh 的 `type` 对函数只打印一句 "claude is a shell function from …",
    不打印函数体——参考实现照搬 `bash -ic 'type claude'` 在 Mac 上既问错了 shell,换成 zsh 也
    看不到函数里写死的 `--model`。zsh 用 `whence -f`(函数给全文、别名给展开式、命令给路径);
    bash 的 `type` 本来就打印函数体。"""
    sh = _login_shell()
    query = f"whence -f {shlex.quote(cmd)}" if Path(sh).name == "zsh" else f"type {shlex.quote(cmd)}"
    try:
        r = subprocess.run([sh, "-ilc", query], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        return r.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _cli_default(cli: str) -> str:
    """安装好的 CLI 的**默认** 模型·effort,从它自己的配置/别名读(不必启动会话)。
    留空 model/effort 时角色就跑这个默认;读不到(如 agy 无静态默认)返回 ""——靠启动后的横幅。"""
    if cli in _CLI_DEFAULT:
        return _CLI_DEFAULT[cli]
    out = ""
    try:
        if cli == "kimi":
            import tomllib
            d = tomllib.loads((Path.home() / ".kimi-code" / "config.toml").read_text())
            m = d.get("default_model", ""); e = d.get("default_effort", "") or d.get("thinking", {}).get("effort", "")
            out = f"{m} · {e}".strip(" ·")
        elif cli == "codex":
            import tomllib
            d = tomllib.loads((Path.home() / ".codex" / "config.toml").read_text())
            out = f"{d.get('model','')} · {d.get('model_reasoning_effort','')}".strip(" ·")
        elif cli == "claude":
            # council 敲的是 `claude`,走用户交互 shell:若有别名/函数钉了 --model 就以它为准;
            # 没钉(2026-09-29 起本机已去掉)就是 settings.model,再没有就是 Claude Code 自己解析的 default。
            import json, re as _re
            mm = _re.search(r"""--model(?:=|\s+)(?:"([^"]+)"|'([^']+)'|([^\s"']+))""", _shell_definition("claude"))
            model = next((g for g in mm.groups() if g), "") if mm else ""
            try:
                st = json.loads((Path.home() / ".claude" / "settings.json").read_text())
            except Exception:
                st = {}
            if not model:
                model = str(st.get("model", "")).replace("[1m]", "")
            if not model:
                try:
                    model = _re.sub(r"\[[^\]]*\]$", "", json.loads(_ALIAS_CACHE.read_text()).get("default", ""))
                except (OSError, ValueError):
                    model = ""
            eff = (st.get("modelSettings", {}).get(model, {}) or {}).get("effortLevel", "") or st.get("effortLevel", "")
            out = f"{model} · {eff}".strip(" ·")
        elif cli == "muse":
            # muse 自己的设置;凭据在同目录的 auth.json,不读。本函数的 claude 分支里 import 过 json,
            # json 因而是整个函数的局部名,这里不重新 import 会 UnboundLocalError 并被下面的 except 吞掉
            import json
            d = json.loads((Path.home() / ".config" / "muse" / "settings.json").read_text())
            out = f"{d.get('model', '')} · {d.get('reasoning_effort', '')}".strip(" ·")
        # agy: no static default source found (2026-09-16) — shown only from the live banner
    except Exception:
        out = ""
    _CLI_DEFAULT[cli] = out
    return out


_CATALOG: dict = {}


# ---- 模型清单一律从 CLI 自己读,不写死任何型号或 effort。
# 2026-09-16 的第一版把 Claude 型号手写成一张表,Opus 5.5 发布后就对不上了——那张表本来
# 就不该存在:Claude Code 本体里带着完整注册表,Codex 本地有服务器下发的模型缓存。


def _exe_text(cmd: str) -> tuple[str, str]:
    """(真实可执行文件路径, 按 latin-1 解码的内容);找不到返回 ("", "")。"""
    p = shutil.which(cmd)
    if not p:
        return "", ""
    real = os.path.realpath(p)
    try:
        return real, Path(real).read_bytes().decode("latin-1")
    except OSError:
        return real, ""


def _help_choices(text: str, flag: str) -> list[str]:
    """从 --help 文本里取某个开关的枚举值(形如 `--effort … (low|medium|high)` 或 `: a|b|c`)。"""
    i = text.find(flag)
    if i < 0:
        return []
    m = re.search(r"([a-z]+(?:\|[a-z]+)+)|\(([a-z]+(?:,\s*[a-z]+)+)\)", text[i:i + 400])
    if not m:
        return []
    return m.group(1).split("|") if m.group(1) else [x.strip() for x in m.group(2).split(",")]


def _claude_registry(text: str, levels: list[str]) -> list[dict]:
    """Claude Code 本体里的模型注册表:{id:"claude-…",family:"…",display_name:"…",…,capabilities:[…]}。
    levels 是 `claude --help` 里 --effort 的档位(低→高)。某档位若在注册表里有专门的 capability
    (`<档位>_effort`,如 xhigh_effort)就只给带它的模型;其余档位给带 `effort` 的模型。"""
    dedicated = {lv for lv in levels if f'"{lv}_effort"' in text}
    out: dict = {}
    for m in re.finditer(r'\{id:"(claude-[a-z0-9-]+)",family:"([a-z]+)",display_name:"([^"]+)"', text):
        if m.group(1) in out:
            continue
        obj = text[m.start(): m.start() + 3000]
        nxt = obj.find('{id:"claude-', 10)
        obj = obj[: nxt if nxt > 0 else 3000]
        caps = re.search(r"capabilities:\[([^\]]*)\]", obj)
        caps = re.findall(r'"([a-z0-9_]+)"', caps.group(1)) if caps else []
        effs = [lv for lv in levels if f"{lv}_effort" in caps or (lv not in dedicated and "effort" in caps)]
        de = re.search(r'default_effort:"([a-z]+)"', obj)
        rank = re.search(r"advisor_rank:(\d+)", obj)
        cutoff = re.search(r'knowledge_cutoff:"([^"]+)"', obj)
        out[m.group(1)] = {"id": m.group(1), "family": m.group(2), "name": m.group(3),
                           "efforts": effs[::-1], "default_effort": de.group(1) if de else "",
                           "rank": int(rank.group(1)) if rank else 0,
                           "cutoff": cutoff.group(1) if cutoff else ""}
    ver = lambda mid: tuple(int(x) for x in re.findall(r"-(\d+)(?=-|$)", mid) if len(x) < 8)
    return sorted(out.values(), key=lambda r: (r["rank"], ver(r["id"])), reverse=True)


_ALIAS_CACHE = Path.home() / ".cache" / "cli-council" / "claude-aliases.json"


def _claude_try(exe: str, model: str, extra: list | None = None) -> tuple[str, str, float]:
    """让 Claude Code 用这个型号(或别名)回一个字:(实际用到的型号, 出错原因, 花费美元)。
    型号不存在或账号无权使用时,Claude Code 直接报错、不产生调用。"""
    try:
        r = subprocess.run([exe, "--model", model, "-p", "Reply with the single word OK.",
                            "--output-format", "json", "--strict-mcp-config", *(extra or [])],
                           cwd=tempfile.gettempdir(), capture_output=True, text=True, timeout=120,
                           stdin=subprocess.DEVNULL)
        d = json.loads(r.stdout[r.stdout.find("{"):])
    except subprocess.TimeoutExpired as e:          # 默认文字带整条命令行(含型号),会被误读成「报错点名了型号」
        return "", f"TimeoutExpired: {e.timeout}s 没有回应", 0.0
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return "", f"{type(e).__name__}: {e}"[:160], 0.0
    usage = d.get("modelUsage") or {}
    cost = float(d.get("total_cost_usd") or 0)
    if d.get("is_error") or not usage:
        return "", str(d.get("result") or "没有调用记录")[:160], cost
    return max(usage, key=lambda k: (usage[k] or {}).get("outputTokens", 0)), "", cost


# 刷新时尽量避免加载额外上下文、工具和插件。
#   --safe-mode           关掉 CLAUDE.md/技能/插件/hooks/MCP;说明写明认证与模型选择照常(仍认 settings 里的默认)
#   --tools ""            不加载内置工具定义
#   --no-session-persistence  不在 ~/.claude/projects 下留会话记录
# 不能用 --bare:它要求 ANTHROPIC_API_KEY、不读 OAuth,违反"只走订阅登录"。
# 各开关按 `claude --help` 探测,旧版本没有就不加(宁可贵,也不让调用因未知开关失败)。
# 2026-11-11 复核:本机 Claude Code 2.1.285 的 `--help` 仍有这三个开关,`--safe-mode` 的说明仍写明 "Auth, model selection ... work normally"。
_CLAUDE_PROBE_FLAGS = (("--safe-mode",), ("--no-session-persistence",), ("--tools", ""))


def _claude_probe_flags(exe: str) -> list[str]:
    try:
        r = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        h = r.stdout + r.stderr
    except (OSError, subprocess.SubprocessError):
        return []
    return [a for flag in _CLAUDE_PROBE_FLAGS if re.search(re.escape(flag[0]) + r"\b", h) for a in flag]


def _claude_cache_key(exe: str) -> str:
    """Cache key for Claude alias probes. Native installs put the version in the
    filename; npm/Homebrew installs reuse a static name (`cli.js` / `claude`), so
    include mtime+size when the file is readable on disk."""
    name = Path(exe).name
    if re.fullmatch(r"\d+\.\d+(?:\.\d+)*", name):
        return name
    try:
        st = os.stat(exe)
        return f"{name}@{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        return name


def _claude_probe(exe: str, candidates: list[str], resolve: bool) -> dict:
    """Claude Code 自己的 best / default 解析成什么,以及每个候选型号本账号能不能用。
    本地没有这些信息,只能各让 Claude Code 答一个字;所以只在「刷新各家模型列表」时做,
    结果按 Claude Code 版本存盘,平时读缓存、不花额度。"""
    version = _claude_cache_key(exe)
    if not resolve:
        try:
            cached = json.loads(_ALIAS_CACHE.read_text())
            return cached if cached.get("version") == version else {}
        except (OSError, ValueError):
            return {}
    from concurrent.futures import ThreadPoolExecutor
    extra = _claude_probe_flags(exe)
    base = lambda mid: re.sub(r"\[[^\]]*\]$", "", mid or "")
    # 第一轮:best / default 各自解析成哪个型号;第二轮只实测**还没被证明可用**的型号——
    # best、default 解析出的型号已经真实回过话,不必再花一次(它俩往往正是最贵的两个)。
    with ThreadPoolExecutor(max_workers=2) as pool:
        res = dict(zip(["best", "default"], pool.map(lambda m: _claude_try(exe, m, extra), ["best", "default"])))
    proven = {base(res[k][0]) for k in ("best", "default") if res[k][0]}
    rest = [m for m in candidates if m not in proven]
    if rest:
        with ThreadPoolExecutor(max_workers=len(rest)) as pool:
            res.update(zip(rest, pool.map(lambda m: _claude_try(exe, m, extra), rest)))
    for m in candidates:
        if m in proven:
            res.setdefault(m, (m, "", 0.0))
    got = {"version": version, "checked_at": time.strftime("%Y-%m-%d %H:%M"),
           "best": base(res["best"][0]), "default": base(res["default"][0]),
           "cost_usd": round(sum(v[2] for v in res.values()), 4),
           "calls": sum(1 for k, v in res.items() if v[2] or v[1] or k in ("best", "default")),
           "flags": " ".join(a if a else '""' for a in extra),
           "access": {m: base(res[m][0]) == m for m in candidates},
           "errors": {m: v[1] for m, v in res.items() if v[1]}}
    _ALIAS_CACHE.parent.mkdir(parents=True, exist_ok=True)
    _ALIAS_CACHE.write_text(json.dumps(got, ensure_ascii=False))
    return got


def _claude_effort_levels(exe: str) -> list[str]:
    """`claude --help` 里 --effort 的全部档位(低→高)。"""
    try:
        r = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return []
    return _help_choices(r.stdout + r.stderr, "--effort")


def _claude_catalog(resolve: bool) -> dict:
    exe, text = _exe_text("claude")
    levels = _claude_effort_levels(exe) if exe else []
    reg = _claude_registry(text, levels)
    if not reg:
        return {"models": [], "efforts": [], "best_model": "", "best_effort": "",
                "source": f"没能从 Claude Code 本体读出模型注册表({exe or '找不到 claude'})"}
    # 每个系列只留最新一版(注册表里还带着 Opus 4、Sonnet 3.5 这类旧型号,只为兼容旧配置)
    ver = lambda mid: tuple(int(x) for x in re.findall(r"-(\d+)(?=-|$)", mid) if len(x) < 8)
    newest: dict = {}
    for r in reg:
        if r["family"] not in newest or ver(r["id"]) > ver(newest[r["family"]]["id"]):
            newest[r["family"]] = r
    latest = [r for r in reg if newest.get(r["family"]) is r]
    probe = _claude_probe(exe, [r["id"] for r in latest], resolve)
    access, errors = probe.get("access") or {}, probe.get("errors") or {}
    # 实测调用失败不等于本账号用不了。只有登录、网络都没问题(best/default 至少一个回了话)且报错点名
    # 这个型号,才算用不了;登录失效、断网、超时的报错不点名型号,那是环境问题。2026-09-30 Mac:claude
    # 升级后 OAuth 过期,7 次调用全部失败,原判定把每个型号都当成"本账号不可用"藏掉,清单只剩两个别名。
    env_failed = bool(probe) and not (probe.get("best") or probe.get("default"))
    env_error = (errors.get("best") or errors.get("default") or "") if env_failed else ""

    def usable(mid: str):                              # True 能用 / False 本账号用不了 / None 没能验证
        if mid not in access:
            return None
        return True if access[mid] else (False if not env_failed and mid in errors.get(mid, "") else None)
    by_id = {r["id"]: r for r in reg}
    best = probe.get("best", "")
    models = []
    for key, what in (("best", "Claude Code 自选最强"), ("default", "你在 Claude Code 里设的默认")):
        tgt = by_id.get(probe.get(key, ""))
        entry = {"id": key, "label": f"{key} — {what}" + (f"(现为 {tgt['name']})" if tgt else "(刷新后显示)")}
        if tgt:                                        # 解析出来才知道档位;没解析就不给 efforts,前端用通用档位
            entry["efforts"] = tgt["efforts"]
        models.append(entry)
    for r in latest:
        if usable(r["id"]) is False:
            continue                                   # 验证过、本账号用不了(如 Mythos)——不列
        models.append({"id": r["id"], "efforts": r["efforts"], "default_effort": r["default_effort"],
                       "label": (f"{r['name']}(知识截至 {r['cutoff']})" if r["cutoff"] else r["name"])
                                + ("" if usable(r["id"]) else " · 未验证能否使用")})
    union = [lv for lv in reversed(levels) if any(lv in r["efforts"] for r in latest)]
    hidden = [by_id[r["id"]]["name"] for r in latest if usable(r["id"]) is False]
    return {"models": models, "efforts": union, "best_model": best, "newest": [r["id"] for r in latest],
            "best_effort": (by_id[best]["efforts"] or [""])[0] if best in by_id else "",
            "probe": dict({k: probe.get(k) for k in ("checked_at", "cost_usd", "errors", "calls", "flags")},
                          hidden=hidden, env_error=env_error) if probe else {},
            "source": f"Claude Code {Path(exe).name} 本体注册表(每个系列取最新一版)"
                      + (";尚未验证可用性,请点「刷新各家模型列表」" if not probe
                         else f";⚠ {probe['checked_at']} 实测失败:{env_error[:120]}——各型号能否使用没有验证,一个也没隐藏"
                         if env_failed else f";{probe['checked_at']} 实测可用")
                      + (f";本账号不可用、已隐藏:{'、'.join(hidden)}" if hidden else "")}


def _cli_version(cmd: str) -> str:
    """`<cmd> --version` 输出里的第一个版本号;读不到返回 ""。"""
    try:
        r = subprocess.run([cmd, "--version"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    m = re.search(r"\d+\.\d+(?:\.\d+)?(?:[-.][\w.]+)?", r.stdout + r.stderr)
    return m.group(0) if m else ""


def _codex_fresh_path() -> Path:
    """刷新时 `codex debug models` 输出的副本,存在 cli-council 自己的缓存目录(不碰 ~/.codex)。"""
    return Path.home() / ".cache" / "cli-council" / "codex-models.json"


def _codex_visible(catalog: dict) -> list:
    return [m.get("slug") for m in sorted(catalog.get("models", []), key=lambda m: m.get("priority", 999))
            if m.get("visibility") == "list"]


def _codex_catalog() -> dict:
    """codex 服务器按**客户端版本**下发的模型目录(0.145 客户端拿到的没有 GPT-6,0.155.1 有),含每个模型
    支持的 reasoning 档位与排序。两个来源,都记着是哪个版本的 codex 给的:
    - ~/.codex/models_cache.json:codex 自己的缓存。本机不同版本的 codex 会轮流改写它——2026-09-29 Mac
      实测 5 分钟内先后出现 0.145.0 与 0.155.1 写入的版本(本机还跑着 9 月 16、19 日启动的旧版 codex 进程)。
    - 刷新时 `codex debug models` 的输出副本:缓存已由本机同版本写入时,实测该命令不改写缓存,只打印目录,
      所以要自己存下来(连同本机版本),刷新才算真的刷新。
    按「写入的版本 == 本机 `codex --version`」选,同版本里取较新的。**不按新旧**:旧客户端在刷新之后
    再写一次缓存,按新旧就会换回旧目录。都对不上时取较新的,并在来源里写明版本不符。"""
    installed = _cli_version("codex")
    src = []
    for path, label, when_key, when_word in (
            (Path.home() / ".codex" / "models_cache.json", "~/.codex/models_cache.json", "fetched_at", "拉取于"),
            (_codex_fresh_path(), "刷新时 codex debug models 的输出", "saved_at", "存于")):
        try:
            d = json.loads(path.read_text())
            src.append((bool(installed) and d.get("client_version") == installed, path.stat().st_mtime,
                        d, label, when_key, when_word))
        except (OSError, ValueError):
            pass
    if not src:
        return {"models": [], "efforts": [], "best_model": "", "best_effort": "",
                "source": "找不到 ~/.codex/models_cache.json(启动一次 codex 就会生成)"}
    match, _, cache, which, when_key, when_word = max(src, key=lambda x: x[:2])
    rows = sorted((m for m in cache.get("models", []) if m.get("visibility") == "list"),
                  key=lambda m: m.get("priority", 999))
    models = []
    for m in rows:
        lv = [x.get("effort") if isinstance(x, dict) else x for x in m.get("supported_reasoning_levels") or []]
        models.append({"id": m["slug"], "label": m.get("display_name") or m["slug"],
                       "efforts": [e for e in lv if e][::-1], "default_effort": m.get("default_reasoning_level", "")})
    union = []
    for mm in models:
        union += [e for e in mm["efforts"] if e not in union]
    best = models[0] if models else {}
    # 只有带 Z 的时间才标 UTC;别的格式原样给出,不猜时区
    when = re.sub(r"T(\d\d:\d\d)[\d:.]*Z$", r" \1 UTC", str(cache.get(when_key) or ""))
    source = f"{which}(codex {cache.get('client_version') or '版本不明'}" + (f",{when_word} {when}" if when else "") + ")"
    if installed and not match:
        source += f";⚠ 本机 codex 是 {installed},这份目录不是它的,可能缺型号——请点「刷新各家模型列表」"
    return {"models": models, "efforts": union, "best_model": best.get("id", ""),
            "best_effort": (best.get("efforts") or [""])[0], "source": source}


def _muse_version(wrapper: str) -> str:
    """muse 包装脚本当前启用的版本(它自己读的 .muse-version)。"""
    try:
        return (Path(os.path.realpath(wrapper)).parent / ".muse-version").read_text().strip()
    except OSError:
        return ""


def _drop_older_claude(models: list, newest_ids: list) -> tuple[list, list]:
    """过滤其他 CLI 清单中已有更新版本的 Claude 型号。系列按注册表 id 去掉版本号后的前缀认(claude-opus-5-5 → claude-opus-),不写死系列名;
    注册表里没有的系列不评判。版本号取法与 _claude_catalog 相同。返回 (留下的, 去掉的 id)。"""
    ver = lambda mid: tuple(int(x) for x in re.findall(r"-(\d+)(?=-|$)", mid) if len(x) < 8)
    stems = {re.sub(r"(-\d+)+$", "", n) + "-": ver(n) for n in newest_ids}
    keep, dropped = [], []
    for m in models:
        stem = max((s for s in stems if m["id"].startswith(s)), key=len, default=None)
        (dropped if stem and ver(m["id"]) < stems[stem] else keep).append(m)
    return keep, [m["id"] for m in dropped]


def _muse_catalog_file() -> Path | None:
    """muse 按账号下发的模型目录:~/.local/share/muse/model-catalog/<provider>__<profile>.json。
    有多份时取最近更新的那份。muse 没有非交互刷新它的命令。"""
    try:
        files = sorted((Path.home() / ".local" / "share" / "muse" / "model-catalog").glob("*.json"),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return None
    return files[0] if files else None


def _muse_account_models(f: Path) -> list:
    """muse 模型目录里本账号看得见的型号(visibility == visible)。按发布日期新→旧,同一天保持目录里的先后,
    ★ 取第一个(原来在同版本号的 1.3 与 1.3-contributor 之间取决于 set 的迭代顺序)。effort 用每个型号自己的
    reasoning_effort_variants(高→低):没给这项就不写 efforts(页面退回 muse --help 的通用档位),给了空表就是
    不支持。muse 给的说明原样附在名字后——带 -contributor 的版本写着"你的内容可能被用于产品改进"。"""
    rows = [r for r in json.loads(f.read_text()).get("rows", [])
            if isinstance(r, dict) and r.get("model_id") and r.get("visibility") == "visible"]
    rows.sort(key=lambda r: str(r.get("release_date") or ""), reverse=True)      # 稳定排序:同日期保持原序
    out = []
    for r in rows:
        m = {"id": r["model_id"], "label": (r.get("display_label") or r["model_id"])
             + (f"({r['release_date']})" if r.get("release_date") else "")
             + (f" — {r['description']}" if r.get("description") else "")}
        if "reasoning_effort_variants" in r:
            m["efforts"] = [v["tier"] for v in (r["reasoning_effort_variants"] or [])
                            if isinstance(v, dict) and v.get("tier")][::-1]
        out.append(m)
    return out


def _muse_active_binary(wrapper: str) -> Path | None:
    """muse 真正运行的程序:与包装脚本同目录的 muse-bin-<.muse-version>(与它的 active_binary 同一规则)。"""
    v = _muse_version(wrapper)
    b = Path(os.path.realpath(wrapper)).parent / f"muse-bin-{v}"
    return b if v and b.is_file() else None


def _kimi_catalog() -> dict:
    """Kimi has no startup effort flag. The in-session picker supports per-model levels."""
    models = []
    try:
        d = tomllib.loads((Path.home() / ".kimi-code" / "config.toml").read_text())
        for key, item in d.get("models", {}).items():
            name = str(item.get("display_name") or key.rsplit("/", 1)[-1])
            size = int(item.get("max_context_size", 0))
            support = item.get("support_efforts") or []
            efforts = [v for v in switching.KIMI_EFFORTS if v in support]
            label = f"{name}(ctx {size // 1024}k" + (",effort " + "/".join(efforts) if efforts else "") + ")"
            match = re.search(r"\d+(?:\.\d+)*", name)
            version = tuple(map(int, match[0].split("."))) if match else ()
            models.append(((version, size), dict(id=key, label=label, efforts=efforts,
                          support_efforts=support, default_effort=item.get("default_effort", ""))))
    except (AttributeError, OSError, TypeError, ValueError):
        pass
    # Prefer the latest generation, including a newer Flash release, then context size.
    ranked = [entry for _, entry in sorted(models, key=lambda pair: pair[0], reverse=True)]
    levels = [v for v in switching.KIMI_EFFORTS if any(v in m["efforts"] for m in ranked)]
    best = ranked[0] if ranked else {}
    return {"models": ranked, "efforts": levels, "best_model": best.get("id", ""),
            "best_effort": (best.get("efforts") or [""])[0], "effort_locked": not levels,
            "effort_note": "仅本会话，经 /model 的 Alt+S 应用，启动命令不带 effort",
            "source": "~/.kimi-code/config.toml"}


def _catalog(refresh: bool = False) -> dict:
    """每个 CLI 的 模型清单 + 每个模型支持的 effort + 最新最强(★),给网页的下拉列表用。
    全部从 CLI 自己读(见上方各函数);读不到就如实说读不到,不拿旧数据充数。"""
    global _CATALOG
    if _CATALOG and not refresh:
        return _CATALOG
    if refresh:
        _CLI_DEFAULT.clear()
    import tomllib
    cat: dict = {"claude": _claude_catalog(resolve=refresh), "codex": _codex_catalog()}
    cat["kimi"] = _kimi_catalog()
    # agy:`agy models` 实时列表;按 版本号 > 系列(flash 在其他系列之后)> effort 排序,第一个即最新最强
    am: list = []
    try:
        r = subprocess.run(["agy", "models"], capture_output=True, text=True, timeout=45,
                           stdin=subprocess.DEVNULL)
        for ln in r.stdout.splitlines():
            if "\t" in ln:
                i, l = ln.split("\t", 1)
                am.append({"id": i.strip(), "label": l.strip()})
    except Exception:
        pass
    _eff_rank = {"max": 5, "xhigh": 4, "high": 3, "medium": 2, "low": 1}
    def _rank(m):
        # 次版本号可省(gemini-4-argon-high),系列名不限于 pro/flash;支持 max/xhigh/high/medium/low。
        # 非 gemini-* 型号保留在 gemini-* 之后,按 effort 档位次序区分而不是全部归零。
        mm = re.match(r"gemini-(\d+)(?:\.(\d+))?-([a-z]+)(?:-(max|xhigh|high|medium|low))?$", m["id"])
        if mm:
            return (2, int(mm.group(1)), int(mm.group(2) or 0), 1 if mm.group(3) == "flash" else 2,
                    _eff_rank.get(mm.group(4) or "", 0))
        em = re.search(r"-(max|xhigh|high|medium|low)$", m["id"])
        return (1 if em else 0, 0, 0, 0, _eff_rank.get(em.group(1), 0) if em else 0)
    am.sort(key=_rank, reverse=True)
    try:
        r = subprocess.run(["agy", "--help"], capture_output=True, text=True, timeout=30,
                           stdin=subprocess.DEVNULL)
        ae = _help_choices(r.stdout + r.stderr, "--effort")[::-1]      # agy 把帮助写在 stderr
    except (OSError, subprocess.SubprocessError):
        ae = []
    cat["agy"] = {"models": am, "efforts": ae, "best_model": am[0]["id"] if am else "",
                  "best_effort": ae[0] if ae else "", "source": "agy models + agy --help(实时)"}
    # muse:没有 `models` 子命令(`muse models` 会被当成 prompt 起会话)。`muse` 是个更新脚本,真正的程序是
    # 它旁边的 muse-bin-*;型号取自那个程序(带 -internal 的内部版不列),effort 取自 `muse --help`。
    mm: list = []; me: list = []; msrc = ""
    wrapper = shutil.which("muse")
    if wrapper:
        mf = _muse_catalog_file()
        try:
            mm = _muse_account_models(mf) if mf else []
        except (OSError, ValueError):
            mm = []
        if mm:
            msrc = (f"muse {_muse_version(wrapper)} 按账号下发的模型目录 {mf.name}"
                    f"({time.strftime('%Y-%m-%d %H:%M', time.localtime(mf.stat().st_mtime))} 更新)")
        else:
            active = _muse_active_binary(wrapper)
            if active:
                ids = set(re.findall(r"muse-spark-\d+(?:\.\d+)*(?![\w.-])", active.read_bytes().decode("latin-1")))
                ver = lambda s: tuple(int(x) for x in re.findall(r"\d+", s))
                mm = [{"id": i, "label": i} for i in sorted(ids, key=ver, reverse=True)]
            msrc = (f"muse {_muse_version(wrapper)} 程序内的型号(没找到 muse 按账号下发的模型目录 "
                    "~/.local/share/muse/model-catalog/,型号不分账号)")
        try:
            r = subprocess.run(["muse", "--help"], capture_output=True, text=True, timeout=30,
                               stdin=subprocess.DEVNULL)
            me = _help_choices(r.stdout + r.stderr, "--reasoning-effort")[::-1]
        except (OSError, subprocess.SubprocessError):
            me = []
    if me:                                                      # 目录里的档位顺序不可靠(muse 1.4.14 按字母排):按 muse --help 的档位高→低重排
        for m in mm:
            if m.get("efforts"):
                m["efforts"] = sorted(m["efforts"], key=lambda t: me.index(t) if t in me else len(me))
    best_eff = mm[0].get("efforts", me) if mm else me          # ★ 自己的档位;没给才用通用档位
    cat["muse"] = {"models": mm, "efforts": me, "best_model": mm[0]["id"] if mm else "",
                   "best_effort": best_eff[0] if best_eff else "",
                   "source": f"{msrc or 'muse 未安装'} + muse --help(实时)"}
    # 别家 CLI 里比 Claude Code 注册表旧的 Claude 型号不列(如 agy 的 Opus 4.6),并写明去掉了哪些
    newest = cat["claude"].get("newest") or []
    for k in ("codex", "agy", "kimi", "muse"):
        keep, dropped = _drop_older_claude(cat[k]["models"], newest) if k in cat else ([], [])
        if dropped:
            cat[k]["models"] = keep
            if cat[k]["best_model"] in dropped:
                b = keep[0] if keep else {}
                e = b.get("efforts", cat[k]["efforts"])
                cat[k]["best_model"], cat[k]["best_effort"] = b.get("id", ""), (e[0] if e else "")
            cat[k]["source"] += f";去掉了比 Claude Code 注册表旧的 Claude 型号:{'、'.join(dropped)}"
    mdef = modeldefaults.load()
    for k in cat:
        cat[k]["default_hint"] = _cli_default(k)
        cat[k]["council_default"] = mdef.get(k) or {"model": "", "effort": ""}
    cat["echo"] = {"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": "本地 python REPL,无模型"}
    cat["other"] = {"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": "自定义命令,模型写在 command 里"}
    _CATALOG = cat
    return cat



def _codex_save_fresh(stdout: str, client_version: str) -> dict | None:
    """把 `codex debug models` 的输出连同给出它的 codex 版本、存下的时间(UTC)存成 cli-council 的副本,
    并与 ~/.codex/models_cache.json 对比。输出不是带 models 的 JSON 时返回 None(不存,也不假装刷新成功)。"""
    try:
        fresh = json.loads(stdout)
    except ValueError:
        return None
    if not isinstance(fresh, dict) or not isinstance(fresh.get("models"), list) or not fresh["models"]:
        return None
    path = _codex_fresh_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(fresh, client_version=client_version,
                                   saved_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                              ensure_ascii=False))
    tmp.replace(path)
    try:
        cached = _codex_visible(json.loads((Path.home() / ".codex" / "models_cache.json").read_text()))
    except (OSError, ValueError):
        cached = None
    vis = _codex_visible(fresh)
    return {"n": len(vis), "same": cached == vis, "cache_missing": cached is None}


def _claude_update_facts(exe0: str, v0: str, exe1: str, v1: str) -> str:
    """`claude update` 前后可核对的事实:版本号、程序落点,以及 versions/ 里未下载完的残留。
    Mac 实测(2026-09-02):原生安装的更新器曾在下载阶段挂住,在 versions/ 留下 0 字节文件——
    这种残留如实写出来,不删(是否清理由用户决定)。"""
    facts = f"版本 {v0 or '?'} → {v1 or '?'}" if v1 != v0 else f"版本未变,仍是 {v1 or '?'}"
    if exe1 != exe0:
        facts += f";程序 {Path(exe0).name} → {Path(exe1).name}"
    vdir = Path(exe1).parent if exe1 and Path(exe1).parent.name == "versions" and Path(exe1).parent.is_dir() else None
    partial = sorted(f"{f.name}({f.stat().st_size} 字节)" for f in (vdir.iterdir() if vdir else [])
                     if f.is_file() and f.stat().st_size < 1_000_000)
    if partial:
        facts += f";⚠ {vdir} 里有未下载完的残留:{'、'.join(partial)}(未删除)"
    return facts


def _codex_refresh_facts(before: tuple, after: tuple) -> str:
    """`codex debug models` 前后可核对的事实:codex 缓存的 fetched_at,以及写缓存的客户端版本。"""
    (f0, c0), (f1, c1) = before, after
    s = (f"缓存 fetched_at {f0 or '?'}Z → {f1 or '?'}Z" if f1 != f0
         else f"缓存 fetched_at 未变({f1 or '?'}Z)")
    return s + (f";写缓存的客户端 {c0 or '?'} → {c1 or '?'}" if c1 != c0 else f";客户端 {c1 or '?'}")


def _refresh_models() -> tuple[int, dict]:
    """「刷新各家模型列表」:让每家 CLI 真的去更新,再重新读。能强制更新的就强制,做不到的如实写出来。
    - claude:`claude update`(新型号随 Claude Code 版本发布),再让 Claude Code 实测 best/default/各型号可用性
    - codex:`codex debug models`——打印本机 codex 所用的模型目录;连同版本另存一份(它不一定改写
      ~/.codex/models_cache.json,见 _codex_catalog)
    - muse:型号编在程序里;把更新间隔置 0 跑一次,让它的更新脚本立刻检查新版本
    - agy:`agy models` 本来就是实时查询
    - kimi:没有非交互的刷新命令,型号表只在 Kimi 启动时由它自己更新;这里只能重新读 config.toml"""
    log: list = []

    def step(cli: str, what: str, cmd: list, env: dict | None = None,
             timeout: int = 300) -> subprocess.CompletedProcess | None:
        if not shutil.which(cmd[0]):
            log.append({"cli": cli, "what": what, "ok": False, "detail": "未安装"})
            return
        t = time.time()
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env,
                               cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL)
            lines = [x for x in (r.stdout + "\n" + r.stderr).splitlines() if x.strip() and not x.lstrip().startswith(("{", "[", "\"", "}"))]
            log.append({"cli": cli, "what": what, "ok": r.returncode == 0,
                        "detail": (lines[-1].strip() if lines else f"退出码 {r.returncode}")[:200],
                        "secs": round(time.time() - t, 1)})
            return r
        except subprocess.TimeoutExpired:
            log.append({"cli": cli, "what": what, "ok": False, "secs": timeout,
                        "detail": f"{timeout}s 超时,已中止"})

    # claude:记录更新前后的版本号与程序落点——不能只写"退出码 0"。
    # 原生安装的 `claude update` 可能在下载阶段挂住并在 versions/ 里留下 0 字节文件;设超时并事后检查残留。
    cexe0 = os.path.realpath(shutil.which("claude") or "")
    cv0 = _cli_version("claude")
    step("claude", "claude update(检查并安装新版本)", ["claude", "update"], timeout=240)
    if shutil.which("claude"):
        facts = _claude_update_facts(cexe0, cv0, os.path.realpath(shutil.which("claude") or ""),
                                     _cli_version("claude"))
        log[-1]["detail"] = f"{facts};{log[-1]['detail']}"[:300]
    # codex:目录由服务器下发,`codex debug models` 会重新拉取并写回缓存;记录拉取时间与写缓存的
    # 客户端版本的前后值(Mac 实测该缓存曾由旧版 0.145 客户端写入,而本机 codex 已是 0.155)。
    def _codex_cache_meta() -> tuple[str, str]:
        try:
            d = json.loads((Path.home() / ".codex" / "models_cache.json").read_text())
            return str(d.get("fetched_at", ""))[:19], str(d.get("client_version", ""))
        except (OSError, ValueError):
            return "", ""
    cf0, cc0 = _codex_cache_meta()
    cxv = _cli_version("codex") if shutil.which("codex") else ""
    r = step("codex", "codex debug models(读本机 codex 所用的模型目录)", ["codex", "debug", "models"])
    if shutil.which("codex"):
        facts = _codex_refresh_facts((cf0, cc0), _codex_cache_meta())
        fresh = _codex_save_fresh(r.stdout, cxv) if (r is not None and r.returncode == 0) else None
        if fresh is None:
            facts += ";没能从 codex debug models 的输出读出目录,清单仍用 codex 自己的缓存"
            log[-1]["ok"] = False
        else:
            facts += (f";本机 codex {cxv or '版本不明'} 的目录 {fresh['n']} 个可见型号,"
                      + ("~/.codex/models_cache.json 不存在" if fresh["cache_missing"]
                         else "与 ~/.codex/models_cache.json 一致" if fresh["same"]
                         else "与 ~/.codex/models_cache.json 不一致(那份缓存可能由其他版本的 codex 写入)")
                      + ";已连同版本存为 cli-council 的副本,清单取与本机 codex 同版本的目录")
        log[-1]["detail"] = facts
    mw = shutil.which("muse")
    mv0 = _muse_version(mw) if mw else ""
    # MUSE_SYNC_UPDATE=1:让它的更新脚本当场检查并装好新版本再返回(默认是丢到后台,返回时还是旧版本)
    step("muse", "muse 同步检查并安装新版本", ["muse", "--help"], env=dict(os.environ, MUSE_SYNC_UPDATE="1"))
    if mw:
        # 超时/失败也写版本:2026-09-30 Mac 上 1.4.0 → 1.4.1 下载用了约 5 分钟,300s 被中止,
        # 原来只写"300s 超时,已中止",看不出 .muse-version 其实已经指向新版本
        mv1 = _muse_version(mw)
        if log[-1]["ok"]:
            facts = f"{mv0} → {mv1}" if mv1 != mv0 else f"已是最新 {mv1}"
        else:
            facts = log[-1]["detail"] + (f";版本 {mv0} → {mv1}(.muse-version 已指向新版本)" if mv1 != mv0
                                         else f";版本未变,仍是 {mv1}")
        mf = _muse_catalog_file()
        facts += (f";型号目录 {mf.name} 最后更新于 "
                  f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(mf.stat().st_mtime))}(muse 没有非交互刷新它的命令)"
                  if mf else ";没找到 muse 按账号下发的型号目录")
        log[-1]["detail"] = facts
    cat = _catalog(refresh=True)
    pr = cat["claude"].get("probe") or {}
    log.append({"cli": "claude", "what": "让 Claude Code 实测 best / default / 各型号能否使用",
                "ok": bool(cat["claude"].get("best_model")),
                "detail": f"best={cat['claude'].get('best_model') or '?'},{pr.get('calls', '?')} 次调用,花费约 ${pr.get('cost_usd', 0)}"
                          + (f"(开关 {pr['flags']})" if pr.get("flags") else "(未加省钱开关:该版本 claude 不支持)")
                          + (f";⚠ 实测失败:{pr['env_error'][:120]}——没有据此隐藏任何型号" if pr.get("env_error")
                             else (f";本账号不可用、已隐藏:{'、'.join(pr['hidden'])}" if pr.get("hidden") else "")
                             + (f";另有 {len(pr['errors']) - len(pr.get('hidden') or [])} 个报错,相关型号标为未验证"
                                if len(pr.get("errors") or {}) > len(pr.get("hidden") or []) else ""))})
    log.append({"cli": "agy", "what": "agy models(实时查询)", "ok": bool(cat["agy"]["models"]),
                "detail": f"{len(cat['agy']['models'])} 个型号"})
    try:
        kt = time.strftime("%Y-%m-%d %H:%M", time.localtime((Path.home() / ".kimi-code" / "config.toml").stat().st_mtime))
    except OSError:
        kt = "?"
    log.append({"cli": "kimi", "what": "重新读取 ~/.kimi-code/config.toml", "ok": bool(cat["kimi"]["models"]),
                "detail": f"Kimi 没有非交互的刷新命令,型号表由它启动时自行更新(该文件最后更新于 {kt})"})
    return 200, {"catalog": cat, "log": log}


def _save_model_defaults(body: dict) -> tuple[int, dict]:
    """保存各家默认模型。只接受当前清单里有的型号、以及该型号支持的档位——不收拼写错或已下线的。"""
    want = body.get("defaults")
    if not isinstance(want, dict):
        return 400, {"error": "defaults 必须是 {cli: {model, effort}}"}
    cat = _catalog()
    out: dict = {}
    for cli, v in want.items():
        c = cat.get(cli)
        if c is None or cli in ("echo", "other") or not isinstance(v, dict):
            return 400, {"error": f"未知的 CLI: {cli!r}"}
        model, effort = str(v.get("model") or ""), str(v.get("effort") or "")
        m = next((x for x in c.get("models", []) if x["id"] == model), None)
        if model and m is None:
            return 400, {"error": f"{cli} 的清单里没有 {model!r};请先刷新各家模型列表"}
        allowed = m["efforts"] if m is not None and "efforts" in m else c.get("efforts", [])
        if effort and (c.get("effort_locked") or effort not in allowed):
            return 400, {"error": f"{cli} 的 {model or '默认模型'} 不支持 effort {effort!r}(可选: {allowed or '无'})"}
        out[cli] = {"model": model, "effort": effort}
    modeldefaults.save(out)
    _catalog(refresh=False)
    for k, c in _CATALOG.items():
        c["council_default"] = out.get(k) or {"model": "", "effort": ""}
    return 200, {"ok": True, "defaults": out}

def _identity(session: str) -> str:
    """会话里实际在跑的"模型 · effort";读深一点的回滚区,读到就缓存(横幅只打一次)。"""
    try:
        tag = tmuxio.session_cli(session)
        ad = adapters.get(tag) if tag else None
        ident = ad.identity(tmuxio.capture(session, lines=1500)) if ad else ""
    except (KeyError, RuntimeError):
        ident = ""
    if ident:
        _IDENTITY[session] = ident
    return _IDENTITY.get(session, "")


def _tail(p: Path, n: int = 60) -> str:
    if not p.exists():
        return ""
    return "\n".join(p.read_text(errors="replace").splitlines()[-n:])


def _live_run_dir(ws: Path) -> Path | None:
    """正在跑的 run 目录;没有活 run 就退回目录名最新的。

    「目录名最新 ≠ 正在跑的」:`council resume` 续跑的是**旧** run(不新建目录)。
    停止按钮(2026-09-20)栽在这上;progress/状态/journal 用 _newest 是同一个病——
    续跑期间网页会把高亮和日志指向一个早已结束的 run。统一以这个工作区的运行锁里的 run id 为准
    (并确认那个 pid 还活着),三处共用这一个函数,不再各写各的。
    """
    runs_dir = ws / ".council" / "runs"
    run_id = _lock_run_id(ws)
    if run_id and (runs_dir / run_id).is_dir():
        return runs_dir / run_id
    # 退回目录名最新的 council run。起草(council plan)也在 runs/ 下建目录,它不是 run:跳过
    # (2026-10-05 15:28:用户点「起草模板」,页面把起草目录当成停掉的 run,显示「■ 已停止(进程已退出…)」)
    xs = [d for d in sorted(runs_dir.glob("*")) if d.is_dir() and not _is_plan_run(d)] if runs_dir.exists() else []
    return xs[-1] if xs else None


def _is_plan_run(d: Path) -> bool:
    """起草目录:只有 plan.prompt.md + status.txt,没有 journal(engine.plan 写的)。"""
    return (d / "plan.prompt.md").is_file() and not (d / "journal.jsonl").is_file()


_PLANNING_STALE_S = 2 * 3600   # 服务重启后没有起草进程句柄:起草记录超过这个时长仍是"起草中"就不再信它(turn_timeout 量级)


def _planning(ws: Path) -> dict | None:
    """这个工作区正在起草模板吗?最近一次起草记录仍是 running / waiting,且起草子进程活着
    (服务重启丢了句柄时:记录还新鲜)。返回 {draft, since, waiting} 或 None。"""
    for rec in _plans():
        if rec.get("workspace") != str(ws):
            continue
        if rec.get("state") not in ("running", "waiting"):
            return None                      # 最近一次起草已经结束(ok / failed)
        proc = _procs.get(str(ws))
        if proc is not None:
            if proc.poll() is not None:
                return None                  # 进程已退出而日志没写结局(被杀):不算起草中
        elif time.time() - float(rec.get("t", 0)) > _PLANNING_STALE_S:
            return None
        return {"draft": rec.get("draft", ""), "since": float(rec.get("t", 0)),
                "waiting": rec.get("state") == "waiting"}
    return None


def _live_runs() -> list[dict]:
    """所有正在跑的 run(pid 仍活着):[{run_id, workspace}]。锁由引擎写:0.16.31 起每个工作区一把
    (.council-running.d/),更早的引擎是全机一把(.council-running)——升级前启动、还在跑的 run 握的是那把。
    锁的第三段(工作区)是 0.16.3 起才写的,旧引擎的锁只有两段 → workspace 为 None。"""
    return [{"run_id": r["run_id"], "workspace": r["workspace"]}
            for r in engine.live_runs(ROOT / ".council-running", ROOT / ".council-running.d")]


def _lock_info(ws: Path | None = None) -> dict | None:
    """这个工作区里正在跑的那个 run:{run_id, workspace};没有就是 None。不给 ws = 任何工作区里的(第一个)。
    没记工作区的老锁(workspace 为 None)算在每个工作区头上:不知道它在哪,就当它可能在这。"""
    runs = _live_runs()
    if ws is not None:
        runs = [r for r in runs if r["workspace"] in (None, str(ws))]
    return runs[0] if runs else None


def _lock_run_id(ws: Path | None = None) -> str | None:
    """这个工作区里正在跑的那个 run 的 id;没有活 run 就是 None。"""
    info = _lock_info(ws)
    return info["run_id"] if info else None


def _newest(globdir: Path, pattern: str) -> Path | None:
    xs = sorted(globdir.glob(pattern)) if globdir.exists() else []
    return xs[-1] if xs else None


def _load_council(template: str, workspace: str | None):
    return engine.load(ROOT / "templates" / template, workspace=workspace or None,
                       task_override="(webui)")[0]


def _any_running(ws: Path | None = None, session: str | None = None) -> bool:
    """这个工作区正忙吗:有 council run 在跑——网页启动的、终端启动的都算(看引擎的运行锁)——或正在起草模板
    (起草占着 coordinator 的会话;服务重启后进程句柄没了,靠起草记录的新鲜度判断)。
    不给 ws 而给 session:问的是这个终端会话所在的工作区(会话名前缀就是工作区的指纹)。两个都不给:任何工作区。

    0.16.30 及更早全机只许一个 run,这里问的一直是"任何工作区"。0.16.31 起一个工作区一个 run:
    两个工作区的终端、报告、COUNCIL_NOTES 互不相干,可以同时跑;只有同一个工作区才互相挡。"""
    key = engine.ws_key(ws) if ws is not None else session.split("_", 1)[0] if session else None

    def here(w) -> bool:                     # w = 正忙的那个工作区;None = 没记工作区的老锁/老记录,不知道在哪,算谁都忙
        return key is None or not w or engine.ws_key(w) == key

    if any(p.poll() is None and here(w) for w, p in _procs.items()):
        return True
    for rec in _plans():
        if rec.get("state") in ("running", "waiting") and str(rec.get("workspace", "")) not in _procs \
                and time.time() - float(rec.get("t", 0)) <= _PLANNING_STALE_S and here(rec.get("workspace")):
            return True
    return any(here(r["workspace"]) for r in _live_runs())


def _roles(template: str, workspace: str | None) -> list[dict]:
    council = _load_council(template, workspace)
    out, seen = [], set()
    members = ([council.coordinator] if council.coordinator else []) + \
              [council.role(n) for n in council.order]
    for r in members:
        if r.name in seen:
            continue
        seen.add(r.name)
        out.append({"name": r.name, "cli": r.cli, "session": r.session,
                    "command": r.launch_command(),
                    "coordinator": r.name == "_coordinator",
                    "default": _cli_default(r.cli),
                    "alive": tmuxio.session_exists(r.session)})
    plan = next((p for p in _plans() if p["draft"] == template and p["planner_alive"]), None)
    if plan:                              # 起草它的 coordinator 在起草时的工作区里,不在本模板的工作区里
        out.append({"name": "_planner", "cli": "claude", "session": plan["planner_session"],
                    "command": f"起草本模板的 coordinator(起草时工作区 {plan['workspace']})",
                    "coordinator": True, "planner": True, "default": "", "alive": True})
    return out


_AGENT_STATE: dict = {}        # session → {state, source, since, tool, last}
_EV_READER = events.Reader()
_STALE_S = 180                 # 超过这么久没有任何新证据 → unverifiable(不许说"空闲/完成")
_AGREES = {"done": "idle", "idle": "idle", "working": "working", "waiting": "waiting"}  # hook 结论 → 与之相容的读屏结果


def _agent_state(role) -> dict:
    """根据事件与屏幕证据判断角色当前状态。
    ① **证据分层并记来源**:hook 事件是权威的,读屏只是兜底,来源与置信度写进结果,
       将来更好的信号可以直接压过旧信号,消费端不用改。
    ② **没观察到就别声称**:拿不到新证据时给 `unverifiable`("34 分钟没有更新"),
       绝不说"空闲"或"已完成"——窗格还活着而读不到,不等于它闲着。
    状态取值:working / waiting(要人) / done / idle / unverifiable / dead。
    """
    sess = role.session
    prev = _AGENT_STATE.get(sess, {})
    now = time.time()
    if not tmuxio.session_exists(sess):
        st = {"state": "dead", "source": "tmux", "since": prev.get("since", now), "tool": "", "last": ""}
        if prev.get("state") != "dead":
            st["since"] = now
        _AGENT_STATE[sess] = st
        return st
    state = source = ""
    tool = prev.get("tool", "")
    last = prev.get("last", "")
    # ---- 一层:CLI 自己报的事件(权威) ----
    log = Path(role.event_log) if getattr(role, "event_log", "") else None
    if log and log.is_file():
        for ev in _EV_READER.read_new(log):
            k = events.kind(ev)
            pay = ev.get("payload") or {}
            if k == "PreToolUse":
                state, source = "working", "hook"
                tool = str(pay.get("tool_name") or "")
            elif k == "UserPromptSubmit":
                state, source, tool = "working", "hook", ""
            elif k == "Notification":
                if pay.get("notification_type") == "idle_prompt":
                    state, source = "idle", "hook"
                else:
                    state, source = "waiting", "hook"
                    last = str(pay.get("message") or "")[:120]
            elif k == "Stop":
                state, source = "done", "hook"
                last = str(pay.get("last_assistant_message") or "")[:160]
                tool = ""
    # ---- 二层:读屏(兜底) ----
    if not state:
        try:
            ad = adapters.get(role.cli)
            scr = tmuxio.capture(sess, lines=60)
            hit = ad.dismissable(scr)
            if hit:                            # 引擎几秒内就会自己按掉的启动提示(trust/升级菜单),不是等你
                state, source, tool = "working", "screen", f"自动处理启动提示「{hit[0]}」"
            elif ad.is_waiting_human(scr):
                state, source = "waiting", "screen"
                lines = [x.strip() for x in scr.splitlines()[-15:] if ad.waiting_re.search(x)]
                last = (lines[-1] if lines else "它的终端里有一个需要人来选或确认的画面")[:160]
            elif ad.busy_re.search(scr):
                state, source = "working", "screen"
            elif ad.is_ready(scr):
                state, source = "idle", "screen"
        except (KeyError, OSError):
            pass
        # 读屏只是兜底:它若只是印证了上一次 hook 的结论(hook 报 done、屏上是空闲提示符),就保留
        # hook 的结论与来源、只刷新 seen;否则两秒后 done 就被改写成 idle、来源翻成 screen,
        # 和上面规矩①正相反。读屏与 hook 矛盾时仍以读屏为准——它更新,也防 hook 漏报时卡死。
        if state and prev.get("source") == "hook" and _AGREES.get(prev.get("state")) == state:
            st = dict(prev, seen=now)
            _AGENT_STATE[sess] = st
            return st
    if state:
        changed = state != prev.get("state")
        st = {"state": state, "source": source, "tool": tool, "last": last,
              "since": now if changed else prev.get("since", now), "seen": now}
        _AGENT_STATE[sess] = st
        return st
    # ---- 三层:没有任何证据 ----
    seen = prev.get("seen", 0)
    if prev and now - seen < _STALE_S:
        return prev
    st = {"state": "unverifiable", "source": "none", "tool": "", "last": "",
          "since": prev.get("since", now), "seen": seen or now}
    _AGENT_STATE[sess] = st
    return st


def _agents(template: str, workspace: str | None) -> dict:
    """页面用的一次性快照:每个角色的状态 + 各状态计数。"""
    council = _load_council(template, workspace)
    members = ([council.coordinator] if council.coordinator else []) + \
              [council.role(n) for n in _unique_names(council.order)]
    rows, counts = [], {}
    for r in members:
        st = _agent_state(r)
        counts[st["state"]] = counts.get(st["state"], 0) + 1
        rows.append({"name": r.name, "cli": r.cli, "session": r.session,
                     "coordinator": r.name == "_coordinator", **st})
    return {"agents": rows, "counts": counts, "t": time.time()}


def _unique_names(order):
    seen, out = set(), []
    for n in order:
        if n not in seen:
            seen.add(n)
            out.append(n)
    return out


def _plan_status(cdir: Path) -> dict:
    """最近一次起草的结局:running / ok(draft 名) / failed(原因)。给页面用,免得失败了还一直显示"起草中"。"""
    log = _newest(cdir, "web-*-plan.log")
    return _plan_log_status(log) if log else {}


_PLANS = ROOT / ".council" / "plans.jsonl"     # 每次网页发起的起草都记一行,与当前工作区无关


def _plans() -> list[dict]:
    """最近 3 天网页发起的起草,新的在前:状态、草稿名、草稿是否已在磁盘、起草用的 coordinator 会话。
    2026-09-29:起草结果此前只记在发起它的那个标签页的内存里(PENDING_DRAFT),标签页一刷新、
    换了标签页、或页面工作区变了,起草完就没人去载入草稿,也找不到起草会话。"""
    try:
        lines = _PLANS.read_text().splitlines()[-20:]
    except OSError:
        return []
    out = []
    for ln in reversed(lines):
        try:
            rec = json.loads(ln)
        except ValueError:
            continue
        if time.time() - float(rec.get("t", 0)) > 3 * 86400:
            continue
        log = Path(rec.get("log", ""))
        st = _plan_log_status(log) if log.is_file() else {"state": "unknown"}
        draft = ROOT / "templates" / str(rec.get("draft", ""))
        m = re.search(r"launching planner \(\w+\) in (\S+)", _tail(log, 400) if log.is_file() else "")
        sess = m.group(1) if m else ""
        out.append({**st, "log": log.name, "workspace": rec.get("workspace", ""), "draft": rec.get("draft", ""),
                    "t": rec.get("t", 0), "draft_exists": draft.is_file(),
                    "draft_mtime": draft.stat().st_mtime if draft.is_file() else 0,
                    "planner_session": sess, "planner_alive": bool(sess) and tmuxio.session_exists(sess)})
    return out


def _plan_log_status(log: Path) -> dict:
    txt = _tail(log, 6)
    if "wrote no draft" in txt or txt.strip().startswith("failed") or "\nfailed" in "\n" + txt or "INVALID TOML" in txt:
        reason = [l for l in txt.splitlines() if l.strip()]
        return {"state": "failed", "log": log.name, "reason": " / ".join(reason[-3:])[:400]}
    if "draft:" in txt or "草稿已生成" in txt:
        return {"state": "ok", "log": log.name}
    if "WAITING_HUMAN" in txt:      # planner 反问/权限画面:别再显示"起草中",直接说要人
        line = [l for l in txt.splitlines() if "WAITING_HUMAN" in l]
        return {"state": "waiting", "log": log.name,
                "reason": (line[-1] if line else "")[:300]}
    return {"state": "running", "log": log.name, "reason": (txt.splitlines() or [""])[-1][:200]}


_RESUMABLE_CACHE: dict = {}


def _norm_task(s: str) -> str:
    return " ".join((s or "").split())


def _resumable(ws: Path) -> dict | None:
    """该工作区最近一个可续跑的 run(有检查点、未收敛)。网页据此提供「继续上次未完成」,
    「启动」在同模板同任务时也接着它跑(2026-09-17 用户要求:撞限/中断之后要从未完成的地方继续,不是从头)。
    与 `council resume` 共用同一套 run 扫描(__main__._runs_of),两处判定一致;5 秒缓存,页面 2.5 秒轮询一次。"""
    key = str(ws)
    sig = _run_sig(ws)
    hit = _RESUMABLE_CACHE.get(key)
    if hit and time.time() - hit[0] < 5 and hit[2] == sig:
        return hit[1]
    val = None
    try:
        from . import __main__ as cli       # 延迟导入:__main__ 也导入本模块
        for d, ck in cli._runs_of(ws):
            if ck.get("turns_done") and not ck.get("_converged"):
                val = {"run_id": d.name, "template": ck.get("template", ""), "task": ck.get("task", ""),
                       "turns_done": ck.get("turns_done"), "step": ck.get("step"),
                       "last_role": ck.get("last_role", ""), "updated": ck.get("updated", "")}
                break
    except Exception:
        val = None
    _RESUMABLE_CACHE[key] = (time.time(), val, sig)
    return val


def _run_sig(ws: Path) -> tuple:
    """最新 run 的 journal.jsonl 与 state.json 的 mtime。它们一变(收敛、停止、续跑)resumable 缓存立刻失效:
    此前 5 秒缓存让页面在「✅ 完成」旁边还挂着「继续上次未完成」(2026-10-05 真服务 echo 走查抓到)。"""
    d = _live_run_dir(ws)
    if not d:
        return ()
    out: list = [d.name]
    for n in ("journal.jsonl", "state.json"):
        try:
            out.append((d / n).stat().st_mtime_ns)
        except OSError:
            out.append(0)
    return tuple(out)


def _resume_match(ws: Path, template: str, task: str) -> dict | None:
    """「启动」是否应接着上次未完成的 run:同模板、同任务(网页任务框留空=模板里的 task),且有未收敛检查点。"""
    rs = _resumable(ws)
    if not rs:
        return None
    # 检查点里的 template 可能是**全路径**(网页启动时 `council run <全路径>`,检查点原样记下),
    # 而这里传入的是下拉框里的文件名——直接比等永远不等,「启动接着上次」对首轮网页 run 从不触发。
    # 与 paintProgress 的 same 判定同款病(2026-09-20 只修了那一处),统一按文件名比。
    rs_tpl = (rs.get("template") or "").replace("\\", "/").split("/")[-1] or template
    if rs_tpl != template:
        return None
    try:
        want = engine.load(ROOT / "templates" / template, workspace=str(ws),
                           task_override=(task or None))[1]
    except Exception:
        return None
    return rs if _norm_task(want) == _norm_task(rs.get("task", "")) else None


def _spawn_council(ws: Path, cmd: list[str]) -> Path:
    (ws / ".council").mkdir(parents=True, exist_ok=True)
    log = ws / ".council" / f"web-{time.strftime('%Y%m%d-%H%M%S')}.log"
    env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    with open(log, "w") as lf:
        _procs[str(ws)] = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT,
                                           env=env, start_new_session=True)
    return log


def _start_resume(body: dict) -> tuple[int, dict]:
    """「⏯ 继续上次未完成」:接着该工作区最近一个未收敛的检查点跑(等价于 council resume)。"""
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    rs = _resumable(ws)
    if not rs:
        return 400, {"error": "该工作区没有可续跑的 run(没有检查点,或已收敛)"}
    # 检查点里的 template 可能是全路径(见 _resume_match 的说明),按文件名还原成模板名再查表
    ck_tpl = (rs.get("template") or "").replace("\\", "/").split("/")[-1]
    template = ck_tpl if ck_tpl in _templates() else body.get("template", "")
    if template not in _templates():
        return 400, {"error": f"检查点的模板 {rs.get('template')!r} 已不存在(改过名?)——在下拉里选对应模板后再点"}
    with _START_LOCK:
        if _any_running(ws):
            return 409, {"error": "这个工作区已有 council 运行中(一个工作区一次只跑一个)——请先停止"}
        log = _spawn_council(ws, [sys.executable, "-m", "council", "resume", rs["run_id"],
                                  "--workspace", str(ws), "--template", template, "--keep-going"])
    return 200, {"ok": True, "log": str(log), "run_id": rs["run_id"], "step": rs.get("step"),
                 "turns_done": rs.get("turns_done")}


def _progress(ws: Path) -> dict:
    """现在跑到哪一步、谁在跑。

    只读最新 run 的 journal 与检查点,不猜:最后一条 dispatch 之后若还没有同一轮的 turn_done,
    那个角色就是**正在执行**的;检查点里的 fi 是剧本游标(已推进到的下一条),所以正在执行的
    剧本条目下标 = fi-1。coordinator 的决策/briefing 也算一步。
    """
    run_dir = _live_run_dir(ws)
    planning = _planning(ws)
    if not run_dir:
        return _planning_progress(planning, {}) if planning else {"state": "none"}
    out: dict = {"run_id": run_dir.name}
    ck: dict = {}
    try:
        ck = json.loads((run_dir / "state.json").read_text())
        out["step"] = ck.get("step")
        out["flow_index"] = (ck.get("fi") or 0) - 1
        out["template"] = ck.get("template", "")
        out["turns_done"] = ck.get("turns_done")
    except (OSError, ValueError):
        pass
    role = None
    started = 0.0
    # 并行组(2026-11-23):group_start..group_done 之间几个角色同时在跑。role / since / flow_index 仍只报一个
    # (最近派发、还没交稿的那个),另给 running 列出全部;等人处理的也可能不止一个
    group: set = set()
    running: dict = {}                        # 角色 → (派发时刻, 剧本序号, 步号),只记并行组里的
    waits: list = []                          # 在等人处理的角色,按出现先后
    disp_fi = None                            # None = 这份 journal 的派发还没记剧本序号(旧 run),退回检查点推算
    after_decision = False                    # 上一条是 coordinator 的决策:接下来的派发是导演临时派的,不在剧本里
    # run 的五态:journal 里的 paused / pause_cleared /
    # converged / run_stop 决定它,再用全局锁确认引擎是否还活着
    pause: dict | None = None
    done = False
    stop_reason: str | None = None
    state_since = 0.0
    try:
        lines = (run_dir / "journal.jsonl").read_text(errors="replace").splitlines()
        tail = max(0, len(lines) - 400)
        for i in range(tail - 1, -1, -1):         # 并行组可以跑很久:组的开头滚出了最近 400 行,就从组的开头读起
            if '"group_done"' in lines[i]:
                break
            if '"group_start"' in lines[i]:
                tail = i
                break
        for idx, line in enumerate(lines[tail:], start=tail):
            try:
                e = json.loads(line)
            except ValueError:
                continue
            k = e.get("kind")
            if k == "dispatch":
                role, started = e.get("role"), e.get("t", 0)
                out["step"] = e.get("round", out.get("step"))
                if role in group:              # 并行组里别的组员还在等人:只清这一个角色自己的
                    waits[:] = [w for w in waits if w != role]
                else:
                    waits.clear()
                    running.clear()
                out.pop("cli_stopped", None)   # 上一个角色的"CLI 已报告结束"不属于这一轮
                if "fi" in e:                  # 引擎派发时记下的剧本第几条(0 起);导演临时派的没有 → 不在剧本里
                    disp_fi = e["fi"]
                elif disp_fi is not None or after_decision:
                    # 旧 journal 没有 fi:剧本走完后 coordinator 派的修复轮,检查点的 fi 还停在剧本末尾,
                    # 退回去推算会一直高亮最后一张卡片(2026-09-30:lead 在干活,页面高亮的是 panel)
                    disp_fi = -1
                after_decision = False
                if role in group:
                    running[role] = (started, disp_fi, out.get("step"))
            elif k == "group_start":
                group, running = set(e.get("roles") or []), {}
            elif k == "group_done":
                group, running = set(), {}
            elif k == "decision_dispatch":
                role, started, disp_fi = "_coordinator", e.get("t", 0), (-1 if disp_fi is not None else None)
                out.pop("cli_stopped", None)
            elif k == "decision":
                after_decision = True
                if role == "_coordinator":
                    role = None
            elif k == "judge_dispatch":            # coordinator 正在看某角色的画面(2026-10-07):和决策一样算它在执行
                role, started = "_coordinator", e.get("t", 0)
            elif k == "judge":                     # 看完了:它不再"正在执行"
                role = None
            elif k == "converged":
                done, role, pause = True, None, None
                waits.clear()
                group, running = set(), {}
                state_since = e.get("t", 0)
            elif k == "run_stop":
                stop_reason, role, pause = e.get("reason", ""), None, None
                waits.clear()
                group, running = set(), {}
                state_since = e.get("t", 0)
            elif k in ("run_start", "resume"):
                stop_reason, done, pause = None, False, None
                group, running = set(), {}
                state_since = e.get("t", 0)
            elif k == "paused":
                pause = {kk: v for kk, v in e.items() if kk != "kind"}
                if not pause.get("pause_id"):
                    pause["pause_id"] = f"legacy:{run_dir.name}:{idx}:{pause.get('why', '')}:{pause.get('t', '')}"
                    pause["pause_id_legacy"] = True
                state_since = e.get("t", 0)
            elif k == "pause_cleared":
                pause = None
                state_since = e.get("t", 0)
            elif k in ("turn_done", "turn_adopted") and e.get("role", role) in group:
                r = e.get("role", role)        # 并行组的一个组员交稿了:其余的还在跑
                running.pop(r, None)
                waits[:] = [w for w in waits if w != r]
                if r == role:
                    role = None
                    out.pop("cli_stopped", None)
                    if running:                # 改报还在跑的组员里最近派发的那个
                        role = max(running, key=lambda n: running[n][0])
                        started, disp_fi, out["step"] = running[role]
            elif k in ("turn_done", "turn_adopted") and e.get("role", role) == role:
                role = None
                waits.clear()
            elif k == "cli_event" and e.get("role") == role and e.get("event") == "Stop":
                out["cli_stopped"] = True
            elif k == "waiting_human":
                waits[:] = [w for w in waits if w != e.get("role", "")] + [e.get("role", "")]
            elif k == "waiting_cleared":
                waits[:] = [w for w in waits if w != e.get("role")] if e.get("role") in group else []
    except OSError:
        pass
    if waits:
        out["waiting"] = waits[-1]
        out["waiting_all"] = list(waits)      # 并行组里可以有几个角色同时在等你
    # 只有真在跑的 run 才会"有人正在执行 / 在等你"。引擎在某一轮中途被杀(崩溃、OOM、手动停)
    # 时 journal 停在一条没收尾的 dispatch 上,照样报 role 的话,终端面板会一直挂着
    # 「▶ 正在执行 N分」、工作台也把它当成当前角色(2026-09-23 复现:没有引擎在跑,author 报已执行 180 分)。
    alive = _lock_run_id(ws) == run_dir.name
    if not alive:
        role = None
        out.pop("waiting", None)
        out.pop("waiting_all", None)
        out.pop("cli_stopped", None)
    if role and disp_fi is not None:
        out["flow_index"] = disp_fi
    if role:
        out["role"] = role
        out["since"] = started
        out["elapsed"] = max(0, int(time.time() - started)) if started else None
        # 正在执行的全部角色(并行组里不止一个;平时就是 role 自己),按派发先后
        live = running if role in running else {role: (started, out.get("flow_index"), out.get("step"))}
        out["running"] = [{"role": n, "since": t, "elapsed": max(0, int(time.time() - t)) if t else None,
                           "flow_index": fi if fi is not None else -1, "step": st}
                          for n, (t, fi, st) in sorted(live.items(), key=lambda kv: kv[1][0])]
    if alive:
        # pause.json is authoritative even before journal append, after a claim,
        # or when a long-running parallel group has pushed the event out of the tail.
        try:
            current = engine.read_pause(run_dir)
        except (engine.DecisionConflict, OSError) as exc:
            pause = None  # Never offer a stale journal question on a damaged modern run.
            out["pause_error"] = str(exc)
        else:
            if current is not None:
                pause = current if current.get("status") == "pending" else None
        if pause:
            out["state"], out["pause"] = "paused", pause
        elif out.get("waiting"):
            out["state"] = "waiting_human"
        else:
            out["state"] = "running"
    else:
        out["state"] = "done" if done else "stopped"
        if not done:
            out["stop_reason"] = stop_reason or "进程已退出,没有记录停止原因"
        if planning:                        # 没有 run 在跑、但 coordinator 正在起草模板:显示起草,不显示上一个 run 的结局
            return _planning_progress(planning, out)
    out["state_since"] = state_since
    return out


def _planning_progress(pl: dict, prev: dict) -> dict:
    """起草中的进度:coordinator 是正在执行的角色(面板标「正在执行」),不高亮剧本;保留上一个 run 的 id 供页面参考。"""
    since = pl.get("since") or 0.0
    return {"run_id": prev.get("run_id"), "turns_done": prev.get("turns_done"), "template": prev.get("template", ""),
            "state": "planning", "role": "_coordinator", "since": since,
            "elapsed": max(0, int(time.time() - since)) if since else None,
            "draft": pl.get("draft", ""), "plan_waiting": bool(pl.get("waiting")), "state_since": since}


_DECISIONS = ("raise", "continue", "wait", "switch", "stop", "ready", "once", "relaunch",   # ready/once/relaunch:派发前认不出画面
              "feedback")                                                                   # feedback:反馈检查点(2026-10-07)
_DECIDE_LOCK = threading.RLock()
_DECIDE_RECEIPTS: dict[tuple[str, str], dict] = {}


def _set_template_ceiling(tpl: str, n: int, expected_revision: str | None = None) -> bool:
    """把模板里的 max_turns_per_run 改成 n:只动那一行(注释与其它内容原样保留),没有就插在 [council] 后;
    改完重新解析确认。失败返回 False(引擎内存里的硬顶照样提高,只是下次续跑要再提一次)。"""
    p = Path(tpl)
    if not p.is_absolute():
        p = ROOT / "templates" / p.name
    if not p.parent.is_dir():
        return False
    with _TEMPLATE_LOCK, engine.template_write_lock(p.parent):
        if not p.is_file():
            return False
        raw_bytes, _, cur_rev = _read_template_bytes(p)
        if expected_revision is not None and cur_rev != expected_revision:
            return False
        text = raw_bytes.decode("utf-8")
        new, k = re.subn(r"(?m)^(\s*max_turns_per_run\s*=\s*)\d+", rf"\g<1>{n}", text, count=1)
        if not k:
            new, k = re.subn(r"(?m)^\[council\][ \t]*$", f"[council]\nmax_turns_per_run = {n}", text, count=1)
        if not k:
            return False
        try:
            if int(tomllib.loads(new)["council"]["max_turns_per_run"]) != n:
                return False
        except Exception:
            return False
        _write_template_atomic(p, new)
    return True


def _write_file_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _decide(body: dict) -> tuple[int, dict]:
    """Submit a bound answer. Only engines without pause.json need the legacy files."""
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    choice = str(body.get("choice") or "").strip()
    target = _live_run_dir(ws)
    if not target or _lock_run_id(ws) != target.name:
        return 409, {"error": "没有正在跑的 run(暂停等你决定的 run 必须还在跑)", "code": "no_live_run"}
    try:
        # A resume publishes its first pause under this lock. Never let that happen
        # between detecting a legacy run and writing its decision or template.
        with engine.template_write_lock(target):
            if engine.read_pause(target) is None:
                with _DECIDE_LOCK:
                    return _decide_legacy(body, ws, target, choice)
    except (engine.DecisionConflict, OSError) as exc:
        return 409, {"error": str(exc)}

    req_run_id, req_pause_id, req_id = (body.get(k) for k in ("run_id", "pause_id", "request_id"))
    if not all(isinstance(i, str) and i.strip() for i in (req_run_id, req_pause_id, req_id)):
        return 409, {"error": "需要运行、暂停和请求编号"}
    value, tpl_rev = body.get("value", ""), body.get("template_revision")
    try:
        # submit_decision takes the run lock again and rechecks the live question.
        # A received claim is not acceptance. Only the engine may persist a raise.
        receipt = engine.submit_decision(target, run_id=req_run_id, pause_id=req_pause_id,
                                         request_id=req_id, choice=choice, value=value,
                                         template_revision=tpl_rev)
    except (engine.DecisionConflict, OSError) as exc:
        return 409, {"error": str(exc)}
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, receipt


def _decide_legacy(body: dict, ws: Path, target: Path, choice: str) -> tuple[int, dict]:
    """Old engines consume decision files and depend on the WebUI to save a raise."""
    raw = str(body.get("value") or "")
    # feedback 保留换行(整段原文进提示词);其它选项的值压成一行(decision 文件按第一个冒号切,ready 的值是你随手写的解释)
    value = raw.strip() if choice == "feedback" else " ".join(raw.split())
    if choice not in _DECISIONS:
        return 400, {"error": f"无效选项 {choice!r}(可选:{', '.join(_DECISIONS)})"}
    if choice == "feedback" and not value:
        return 400, {"error": "反馈是空的——没有意见就点「没有意见,继续」"}
    raise_n = None
    if choice == "raise":
        try:
            raise_n = int(value)
        except ValueError:
            return 400, {"error": "新硬顶要是整数"}
    if choice == "switch" and value and not re.match(r"^[\w.\-]+(:[\w.\-/]*){0,2}$", value):
        return 400, {"error": "更换 AI 的写法是 cli[:模型[:effort]]"}
    req_run_id = str(body.get("run_id") or "").strip()
    req_pause_id = str(body.get("pause_id") or "").strip()
    req_id = str(body.get("request_id") or "").strip()
    tpl_rev = body.get("template_revision")
    if req_run_id and req_run_id != target.name:
        return 409, {"error": f"运行已切换(请求针对 {req_run_id},当前是 {target.name}),已保留你的草稿",
                     "code": "stale_run", "current_run_id": target.name}
    if req_id and (target.name, req_id) in _DECIDE_RECEIPTS:
        prev = _DECIDE_RECEIPTS[(target.name, req_id)]
        if prev.get("_choice") == choice and prev.get("_value") == value and (
                not req_pause_id or prev.get("pause_id") == req_pause_id):
            resp = {k: v for k, v in prev.items() if not k.startswith("_")}
            resp["idempotent"] = True
            return 200, resp
        return 409, {"error": "同一 request_id 被用于不同的决定内容,已拒绝", "code": "request_conflict"}
    has_journal = (target / "journal.jsonl").is_file()
    strict = bool(has_journal or req_run_id or req_pause_id or req_id)
    cur_pause: dict = {}
    cur_pause_id = ""
    if strict:
        prog = _progress(ws)
        if prog.get("state") != "paused" or not prog.get("pause"):
            return 409, {"error": "当前没有等待决定的暂停问题(可能已处理或已继续),已保留你的草稿",
                         "code": "not_paused", "current_run_id": target.name}
        cur_pause = prog["pause"]
        cur_pause_id = str(cur_pause.get("pause_id") or "")
        if req_pause_id and cur_pause_id and req_pause_id != cur_pause_id:
            return 409, {"error": "该提问已过期或已切换为新问题,已保留你的草稿",
                         "code": "stale_pause", "current_run_id": target.name, "current_pause_id": cur_pause_id}
        allowed = cur_pause.get("options")
        if isinstance(allowed, list) and allowed and choice not in allowed:
            return 409, {"error": f"当前暂停不允许选项 {choice!r}(仅允许:{', '.join(allowed)}),已保留你的草稿",
                         "code": "disallowed_choice", "allowed_options": allowed}
    dec_file = target / "decision"
    meta_file = target / "decision.meta.json"
    if strict and dec_file.exists():
        if meta_file.is_file():
            try:
                existing = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                existing = {}
            if req_id and existing.get("request_id") == req_id and existing.get("pause_id") == cur_pause_id:
                return 200, {"ok": True, "run_id": target.name, "pause_id": cur_pause_id,
                             "request_id": req_id, "template_updated": bool(existing.get("template_updated")),
                             "idempotent": True}
        return 409, {"error": "该问题已由另一个窗口提交了回答,等待引擎读取,已保留你的草稿",
                     "code": "already_answered", "current_run_id": target.name, "current_pause_id": cur_pause_id}
    if choice == "raise" and cur_pause.get("ceiling") is not None:
        try:
            cur_ceil = int(cur_pause["ceiling"])
        except (TypeError, ValueError):
            cur_ceil = None
        if cur_ceil is not None and raise_n <= cur_ceil:
            return 400, {"error": f"新硬顶({raise_n})必须大于当前硬顶({cur_ceil})"}
    updated = False
    template_conflict = False
    if choice == "raise":
        try:
            tpl = json.loads((target / "state.json").read_text()).get("template", "")
        except (OSError, ValueError):
            tpl = ""
        if tpl:
            updated = _set_template_ceiling(tpl, raise_n, expected_revision=tpl_rev) if tpl_rev is not None \
                else _set_template_ceiling(tpl, raise_n)
            if tpl_rev is not None and not updated:
                template_conflict = True
    meta = {"run_id": target.name, "pause_id": cur_pause_id, "request_id": req_id,
            "choice": choice, "value": value, "template_updated": updated, "t": time.time()}
    _write_file_atomic(meta_file, json.dumps(meta, ensure_ascii=False) + "\n")
    _write_file_atomic(dec_file, f"{choice}:{value}\n" if value else f"{choice}\n")
    resp = {"ok": True, "run_id": target.name, "pause_id": cur_pause_id,
            "template_updated": updated}
    if req_id:
        resp["request_id"] = req_id
    if template_conflict:
        resp["template_conflict"] = True
    if req_id:
        if len(_DECIDE_RECEIPTS) >= 200:
            _DECIDE_RECEIPTS.pop(next(iter(_DECIDE_RECEIPTS)))
        _DECIDE_RECEIPTS[(target.name, req_id)] = {**resp, "_choice": choice, "_value": value}
    return 200, resp


def _ask_request(body: dict) -> tuple[int, dict]:
    """「✋ 插话」:在正在跑的 run 目录放一个 ask 文件,引擎派下一步之前暂停等你的反馈(2026-10-07)。"""
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    target = _live_run_dir(ws)
    if not target or _lock_run_id(ws) != target.name:
        return 409, {"error": "没有正在跑的 run"}
    (target / "ask").write_text(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
    return 200, {"ok": True, "run_id": target.name,
                 "note": "已记下:当前这一步做完、派下一步之前会暂停等你的反馈(面板会出现在进度条位置,并有桌面通知)"}


def _state(ws: Path) -> dict:
    cdir = ws / ".council"
    weblog = _newest(cdir, "web-*.log")
    run_dir = _live_run_dir(ws)          # 状态/journal 也要指向正在跑的那个,不是最新目录
    return {
        "plan": _plan_status(cdir),
        "templates": _templates(), "workspace": str(ws), "running": _any_running(ws),
        "version": _VERSION,                 # 页面据此发现服务端换了代码,自动刷新自己(旧标签页不会自己变新)
        "live": _lock_info(ws),              # 这个工作区里正在跑的 run
        "elsewhere": [r for r in _live_runs() if r["workspace"] not in (None, str(ws))],   # 别的工作区里正在跑的:页面要说得出来
        "plans": _plans(), "template_mtimes": _template_mtimes(),
        "resumable": _resumable(ws), "progress": _progress(ws),
        "weblog": _tail(weblog) if weblog else "",
        "status": _tail(run_dir / "status.txt", 3) if run_dir else "",
        "journal": _tail(run_dir / "journal.jsonl", 12) if run_dir else "",
        "notes": _tail(ws / "COUNCIL_NOTES.md", 40),
        "manual": ledger.summary_cheap(ws) if ws.exists() else {},
    }


def _files(ws: Path) -> dict:
    items = []
    if ws.exists():
        entries = []
        for p in ws.iterdir():
            if p.name == ".council":
                continue
            try:
                entries.append((p.stat().st_mtime, p))
            except OSError:      # broken symlink etc. — never crash the listing
                continue
        for mt, p in sorted(entries, reverse=True):
            try:
                st = p.stat()
                items.append({"name": p.name + ("/" if p.is_dir() else ""),
                              "size": st.st_size if p.is_file() else 0,
                              "mtime": time.strftime("%m-%d %H:%M", time.localtime(mt))})
            except OSError:      # deleted between the two passes — skip, don't crash
                continue
    runs = sorted((ws / ".council" / "runs").glob("*"))
    return {"files": items[:30], "latest_run": str(runs[-1]) if runs else "",
            "notes": str(ws / "COUNCIL_NOTES.md")}


_FILE_VIEW_CAP = 256 * 1024          # 正文查看最多回传 256 KB,超大报告不冻结页面


def _file_content(ws: Path, name: str) -> tuple[int, dict]:
    """网页内查看单个工作区顶层文件的正文(0.12.0,审查项 #2)。

    只允许读 _files 列出的同一集合:工作区**顶层**的常规文件。目录、
    .council 内部、符号链接穿出工作区、任何带路径分隔符的名字一律拒绝。
    前 8 KB 内出现 NUL 视为二进制,只回元信息不回内容。
    """
    if (not name or "/" in name or "\\" in name
            or name in (".", "..", ".council")):
        return 400, {"error": "只允许查看工作区顶层的文件"}
    target = (ws / name).resolve()
    if target.parent != ws:
        return 400, {"error": "只允许查看工作区内的文件"}
    if not target.exists():
        return 404, {"error": f"不存在: {name}(还没有产出?)"}
    if not target.is_file():
        return 400, {"error": f"{name} 是目录;请用「打开工作区」按钮查看"}
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return 400, {"error": "只允许查看常规文件"}
            size = info.st_size
            raw = os.read(fd, _FILE_VIEW_CAP + 1)
        finally:
            os.close(fd)
    except OSError as e:
        return 400, {"error": f"读取失败: {e}"}
    if b"\x00" in raw[:8192]:
        return 200, {"ok": True, "name": name, "size": size, "binary": True}
    truncated = len(raw) > _FILE_VIEW_CAP
    # Leave a split final code point pending only when the preview cut the file.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    return 200, {"ok": True, "name": name, "size": size, "binary": False,
                 "truncated": truncated,
                 "text": decoder.decode(raw[:_FILE_VIEW_CAP], final=not truncated)}


# ------------------------------------------------------- live terminal stream (0.13.0)
# 网页实时终端:xterm.js 渲染 + 本地 pty 里跑 `tmux attach -f ignore-size`,SSE 推流。
# 这条 PTY 路只读不写:本文件从不写 pty 的 master 端,所以从这里注入不了任何输入;键盘输入仍全部走
# /api/keys 的既有护栏(裸 shell 拒键 / 运行中锁输入 / 等人画面白名单),两条路不漂移。
# 不用 `attach -r`(0.16.27+mac.1):tmux 3.7 起 send-keys 拒绝"目标客户端只读"——不带 -c 时目标客户端是
# 最近活跃的已附着客户端,可以是别的会话上的。网页一开实时终端,引擎派发的回车和网页打键就都报
# "client is read-only"。ignore-size 保留 -r 原来的另一半:看的人不改窗口尺寸。attach -f 需要 tmux ≥ 3.2。
# 实时终端的架构与后续改进见 docs/ROADMAP.md。

_STREAM_HEARTBEAT_S = 15.0
# 浏览器对同一主机只给 6 条并发连接。一个标签页把 6 条全占住(0.16.3 之前的旧页面代码 6 个终端全开实时流;
# 或同一浏览器开了两个新页面),它自己的状态轮询、按钮点击就再也发不出去——2026-10-05 02:00 用户的旧标签页:
# 服务重启后 6 条流自动重连,「打开工作区」等按钮"一点用都没有"、状态停在"空闲"。页面端的 MAX_LIVE 只管新页面;
# 服务端再按客户端地址限流:超过的流直接 503,新旧页面代码收到关闭的 EventSource 都会把那个面板退回轮询镜像,
# 浏览器至少留 2 条连接给其它请求。
_MAX_STREAMS_PER_CLIENT = 4
_STREAM_CLIENTS: dict[str, int] = {}
_STREAM_LOCK = threading.Lock()


def _stream_admit(client: str) -> bool:
    """这个客户端地址还能再开一条实时流吗?能则计数(流结束时调用方必须 _stream_release)。"""
    with _STREAM_LOCK:
        n = _STREAM_CLIENTS.get(client, 0)
        if n >= _MAX_STREAMS_PER_CLIENT:
            return False
        _STREAM_CLIENTS[client] = n + 1
        return True


def _stream_release(client: str) -> None:
    with _STREAM_LOCK:
        n = _STREAM_CLIENTS.get(client, 0) - 1
        if n > 0:
            _STREAM_CLIENTS[client] = n
        else:
            _STREAM_CLIENTS.pop(client, None)


def _pane_dims(session: str, socket: str = tmuxio.SOCKET) -> tuple[int, int]:
    """attach 客户端的尺寸:pane 实际宽高,再加客户端自己的状态栏行数。

    比 pane 小的客户端会把窗格挤缩。状态栏画在客户端里、占的是客户端的行——只给 pane 的
    行数,窗格就有一行显示不下,网页里看不到(2026-09-23 Linux 实测:50 行窗格只显示 49 行,
    缺第 1 行)。会话是 window-size manual,客户端多出的这一行不会改变窗格本身。
    """
    try:
        out = tmuxio._tmux("display-message", "-p", "-t", session,
                           "-F", "#{pane_width} #{pane_height} #{status}",
                           socket=socket).stdout.decode()
        w, h, status = (out.split() + ["on"])[:3]
        bar = 0 if status == "off" else int(status) if status.isdigit() else 1
        cols, rows = int(w), int(h) + bar
        if 20 <= cols <= 500 and 5 <= rows <= 200:
            return cols, rows
    except Exception:
        pass
    return 180, 42


def _term_stream_events(session: str, socket: str = tmuxio.SOCKET, client_fd: int | None = None):
    """产出一个会话的实时输出事件:('meta', dict) → ('data', bytes)* → ('exit', str)。

    生成器与 HTTP 层解耦,测试可直接驱动。HTTP 层在连接断开时必须 close() 本生成器:
    finally 里只结束 attach 客户端进程,tmux 会话本身不受任何影响。
    client_fd:HTTP 层传入的客户端 socket。SSE 的客户端在请求之后不再发任何字节,它一旦可读就是关了连接
    (关页/刷新):立刻结束,不等下一次心跳——否则 attach 客户端和实时流名额要挂到 _STREAM_HEARTBEAT_S 之后才释放,
    刷新页面后的头 15 秒拿不到实时流(0.16.5 真服务实测)。
    """
    import fcntl
    import pty as _pty
    import select
    import struct
    import termios

    cols, rows = _pane_dims(session, socket)
    yield ("meta", {"cols": cols, "rows": rows})
    master, slave = _pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    try:
        proc = subprocess.Popen(
            ["tmux", "-L", socket, "attach-session", "-f", "ignore-size", "-t", session],
            stdin=slave, stdout=slave, stderr=slave, close_fds=True,
            start_new_session=True, env=dict(os.environ, TERM="xterm-256color"))
    except OSError as e:                 # tmux 缺失等:干净收摊,不漏 fd
        os.close(master)
        os.close(slave)
        yield ("exit", f"无法启动 attach: {e}")
        return
    os.close(slave)
    watch = [master] if client_fd is None else [master, client_fd]
    try:
        while True:
            # 先读再查活:attach 刚退出时 pty 缓冲里可能还有最后一屏,必须先排空(0.13.1)
            ready, _, _ = select.select(watch, [], [], _STREAM_HEARTBEAT_S)
            if client_fd is not None and client_fd in ready:
                return                   # 浏览器关了连接:名额与 attach 客户端立刻释放(finally)
            if not ready:
                if proc.poll() is not None:
                    yield ("exit", f"attach 已退出(rc={proc.returncode})——会话可能已结束")
                    return
                yield ("ping", b"")
                continue
            try:
                chunk = os.read(master, 65536)
            except OSError:          # pty 对端随 attach 退出而关闭
                yield ("exit", "pty closed")
                return
            if not chunk:
                yield ("exit", "eof")
                return
            yield ("data", chunk)
    finally:
        try:
            os.close(master)
        except OSError:
            pass
        if proc.poll() is None:      # 只杀 attach 客户端;tmux 会话继续存活
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()


def _sse_frame(kind: str, payload) -> bytes:
    """单条 SSE 帧(meta/data/ping/exit),独立成函数便于契约测试。"""
    if kind == "meta":
        return ("event: meta\ndata: " + json.dumps(payload) + "\n\n").encode()
    if kind == "data":
        return b"data: " + base64.b64encode(payload) + b"\n\n"
    if kind == "ping":
        return b": ping\n\n"
    return ("event: exit\ndata: " + json.dumps({"reason": payload},
            ensure_ascii=False) + "\n\n").encode()


def _openws(body: dict) -> tuple[int, dict]:
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    target = Path(body.get("path") or ws).expanduser().resolve()
    if not (target == ws or ws in target.parents):
        return 400, {"error": "只允许打开工作区内的路径"}
    if not target.exists():
        return 404, {"error": f"不存在: {target}(还没有产出?)"}
    note = hostos.open_path(target)
    return 200, ({"ok": True, "note": note} if note else {"ok": True})


def _prepare_hooks(role) -> None:
    """网页单独启动某个角色时,同样把事件通道准备好(与 Engine._prepare_hooks 一致)。"""
    if not (getattr(role, "event_log", "") and events.available()):
        return
    try:
        Path(role.event_log).parent.mkdir(parents=True, exist_ok=True)
        if role.cli == "claude" and role.hooks_file:
            events.claude_settings(Path(role.hooks_file))
    except OSError:
        pass


def _settle_async(session: str, cli: str, timeout: float = 90.0) -> None:
    """网页「启动此CLI」/「应用到终端」后在后台巡检窗格,自动清掉 trust 弹窗、codex 升级菜单等启动提示
    (2026-09-16 用户反馈:每次启动都要人工回车)。启动完成(严格指纹)且不在等人即停;90s 兜底
    (kimi 冷启动 12 秒后才弹 trust,多个 CLI 同时启动时更慢)。"""
    def run():
        try:
            ad = adapters.get(cli)
        except KeyError:
            return
        start = time.time()
        quiet = 0
        sent: dict[str, float] = {}      # 同一提示 5 秒内不重发
        idle = ad.idle_re or ad.ready_re
        while time.time() - start < timeout:
            if not tmuxio.session_exists(session):
                return
            screen = tmuxio.capture(session, lines=60)
            hit = ad.dismissable(screen)
            if hit:
                quiet = 0
                if time.time() - sent.get(hit[0], 0) >= 5:
                    sent[hit[0]] = time.time()
                    for k in hit[1]:
                        tmuxio.send_key(session, k)
                        time.sleep(0.4)
                time.sleep(1.0)
                continue
            # 同 Engine._settle_launches:4 秒后连续两拍"启动完成"且不在等人才收工
            if time.time() - start >= 4 and idle.search(screen) and not ad.is_waiting_human(screen):
                quiet += 1
                if quiet >= 2:
                    return
            else:
                quiet = 0
            time.sleep(1.0)
    threading.Thread(target=run, daemon=True).start()


def _apply_in_place(council, role, role_name: str) -> tuple[int, dict]:
    """「应用到终端」(2026-10-09):会话活着时,只改了模型/effort 且 CLI 能在会话内换(council/switching.py)
    → 在会话里换,上下文保留;其它情况回 409 + needs_relaunch,由人确认后再走原来的 relaunch(会丢上下文)。
    运行中也可以——它不发任何模型请求、不破坏严格串行;但正被引擎驱动的角色(并行组里是每一个组员)、或窗格不空闲的,不动。"""
    new_cmd = role.launch_command()
    old_cmd = tmuxio.session_launch(role.session)
    tagged = tmuxio.session_cli(role.session)
    if tagged and tagged != role.cli:
        return 409, {"needs_relaunch": True,
                     "error": f"终端里跑的是 {tagged},角色现在要 {role.cli}:换 CLI 只能重启(该角色已有对话上下文会丢)"}
    same_command = bool(old_cmd and old_cmd.strip() == new_cmd.strip())
    session_effort = bool(role.cli == "kimi" and role.effort and same_command)
    if same_command and not session_effort:
        return 200, {"ok": True, "unchanged": True, "session": role.session, "command": new_cmd,
                     "identity": _identity(role.session)}
    ad = adapters.get(role.cli)
    if (role.command.strip() or not old_cmd
            or (not session_effort and not switching.only_model_effort_changed(ad, old_cmd, new_cmd))):
        return 409, {"needs_relaunch": True,
                     "error": "改的不只是模型/effort(权限、启动命令,或这个旧会话没记录过启动命令):只能重启生效"
                              "(该角色已有对话上下文会丢)"}
    if not switching.supported(role.cli):
        return 409, {"needs_relaunch": True, "error": switching.unsupported_reason(role.cli)}
    screen = tmuxio.capture(role.session, lines=60)
    if (ad.busy_re.search(screen) or not ad.is_ready(screen)
            or (role.cli == "kimi" and adapters.kimi_composer(screen)[0] != "empty")):
        return 409, {"busy": True, "error": f"{role_name} 的终端不在空闲输入框(在忙或在等人)——等它这一轮结束再点"}
    if _any_running(council.workspace):
        p = _progress(council.workspace)
        group = [x.get("role") for x in p.get("running") or []]      # 并行组:被驱动的不止一个
        if (p.get("role") == role_name and p.get("state") in ("running", "planning")) \
                or (len(group) > 1 and role_name in group):
            return 409, {"busy": True, "error": f"council 正在驱动 {role_name},等它这一步结束再应用"}
    why = switching.switch(switching.PaneIO(role.session), role.cli, role.model, role.effort,
                           launch_line=role.launch_line())
    if why:
        return 409, {"needs_relaunch": role.cli != "kimi", "error": f"会话内换模型没成:{why}"}
    tmuxio.set_launch(role.session, new_cmd)
    tmuxio.set_cli_tag(role.session, role.cli)
    _IDENTITY.pop(role.session, None)
    ledger.record(council.workspace, kind="model_switch", role=role_name, session=role.session,
                  frm=old_cmd, to=new_cmd)
    return 200, {"ok": True, "switched": True, "session": role.session, "command": new_cmd,
                 "identity": _identity(role.session)}


def _launch_role(template: str, role_name: str, workspace: str | None,
                 relaunch: bool = False, apply: bool = False) -> tuple[int, dict]:
    council = _load_council(template, workspace)
    if role_name == "_coordinator" and council.coordinator:
        role = council.coordinator
    else:
        role = council.role(role_name)
    # apply=「应用到终端」:会话活着就先试会话内切换(不丢上下文);没起来的照常启动(没有上下文可丢)
    if apply and tmuxio.session_exists(role.session) and not tmuxio.is_shell(role.session):
        return _apply_in_place(council, role, role_name)
    # relaunch=重启应用编辑后的权限/启动命令(或 CLI 不支持会话内切换时的模型/effort):必须重建会话才能让
    # 新启动命令生效,代价是该角色已有对话上下文丢失。运行中禁止——重建一个被引擎驱动的会话会打断严格串行。
    if relaunch and _any_running(council.workspace):
        return 409, {"error": "council 运行中,不能重启角色应用新设置(会打断严格串行);先停止 run 再改"}
    council.workspace.mkdir(parents=True, exist_ok=True)
    if tmuxio.session_exists(role.session):
        pane_ws = tmuxio.pane_path(role.session)
        if (relaunch
                or tmuxio.session_cli(role.session) != role.cli
                or (pane_ws and Path(pane_ws).resolve() != council.workspace)):
            tmuxio.kill_session(role.session)
            time.sleep(0.3)
    if not tmuxio.session_exists(role.session):
        with _session_key_lock(role.session):
            _KEY_SEQ_STATE.pop(role.session, None)
        tmuxio.new_session(role.session, [], str(council.workspace), cli_tag=role.cli,
                           launch_tag=role.launch_command(),
                           width=council.pane_width, height=council.pane_height)
        time.sleep(0.4)
        _prepare_hooks(role)
        tmuxio.type_command(role.session, role.launch_line())
        _settle_async(role.session, role.cli)
    elif tmuxio.is_shell(role.session):
        _prepare_hooks(role)
        tmuxio.type_command(role.session, role.launch_line())
        _settle_async(role.session, role.cli)
    ledger.ensure_pane_log(council.workspace, role.session)
    return 200, {"ok": True, "session": role.session, "command": role.launch_command(),
                 "relaunched": bool(relaunch)}


_INJECT_MAX = 20000


def _inject_prompt(body: dict) -> tuple[int, dict]:
    """把剧本里某一步的 prompt 送进对应角色的真实终端。

    submit=False:只填进 composer **不按 Enter** —— 人可以在那个终端里改完自己发。
    submit=True :填入并回车,让该角色立刻单独跑这一步。
    两种都是"手动干预":不产报告文件、不参与收敛判定,但**会记进** .council/manual.jsonl
    并镜像到最新 run 的 journal(ledger 第 2 层,2026-09-07)——下一次 run 开始时会被
    侦测并写进 COUNCIL_NOTES 与各角色 prompt。它服务的是 P0——角色本来就是真实会话。
    """
    text = (body.get("text") or "").strip()
    if not text:
        return 400, {"error": "这一步的 prompt 是空的"}
    if len(text) > _INJECT_MAX:
        return 400, {"error": f"prompt 太长({len(text)} 字符 > {_INJECT_MAX})——"
                              f"长内容请落文件再用指针行(T2)"}
    role_name = body.get("role", "")
    try:
        council = _load_council(body.get("template", ""), body.get("workspace") or None)
        role = (council.coordinator
                if role_name == "_coordinator" and council.coordinator
                else council.role(role_name))
    except Exception as e:
        return 400, {"error": f"角色解析失败: {e}"}
    if _any_running(council.workspace):
        # 与 /api/keys 的救急打键不同:那边可在"等人画面"放行几个按键;这里注入的是
        # 一整条 prompt,等于凭空开一个新请求,直接破坏"严格串行"这条防封第一铁律。
        # 这个工作区运行中一律拒绝,没有例外。(别的工作区在跑不相干:那是另一组终端。)
        return 409, {"error": "council 运行中——注入 prompt 会破坏严格串行(防封第一铁律)。"
                              "先停止本次 run 再手动干预。"}
    if not tmuxio.session_exists(role.session):
        return 400, {"error": f"{role_name} 的终端还没起来——先点该角色面板的「启动此CLI」"}
    try:
        tmuxio.paste_text(role.session, text, submit=bool(body.get("submit")))
    except RuntimeError as e:
        return 409, {"error": str(e)}
    ledger.ensure_pane_log(council.workspace, role.session)
    ledger.record(council.workspace, kind="manual_inject", role=role_name, session=role.session,
                  submit=bool(body.get("submit")), text=text[:400])
    return 200, {"ok": True, "session": role.session,
                 "submitted": bool(body.get("submit"))}


def _pick_dir(title: str) -> tuple[int, dict]:
    """"选择文件夹"对话框:macOS 原生 / Linux zenity|kdialog / 无桌面则提示手填(见 hostos)。"""
    return hostos.pick_dir(title)


def _open_system_terminal(session: str, cols: int = 200, rows: int = 50) -> str | None:
    """弹系统终端 attach 到会话;返回 None=已弹出,否则是给用户看的提示(Linux 无桌面)。"""
    return hostos.open_terminal_attached(ROOT / ".attach", session, cols, rows)


# 终端自动应答的形状(ESC 已被网页剥掉):CSI 回复 "[?1;2c" "[>0;276;0c" "[24;80R",OSC 回复 "]10;rgb:…\" "]11;…"
_TERMINAL_REPLY_RE = re.compile(r"^(\[[?>=]?[\d;]*[A-Za-z]|\]\d+;[^\s]*)$")
_KEY_LOCKS_GUARD = threading.Lock()
_SESSION_KEY_LOCKS: dict[str, threading.Lock] = {}
# A new tab or a reconnected terminal must never evict another live pane's
# sequence. Retire a session's streams together, under its own input lock.
_KEY_SEQ_STATE: dict[str, dict[tuple[str, str], int]] = {}


def _session_key_lock(session: str) -> threading.Lock:
    with _KEY_LOCKS_GUARD:
        lock = _SESSION_KEY_LOCKS.get(session)
        if lock is None:
            lock = threading.Lock()
            _SESSION_KEY_LOCKS[session] = lock
        return lock


def _resolve_session_workspace(session: str, hinted: str | None = None) -> Path | None:
    """Resolve canonical workspace root for manual key ledger recording (M-10)."""
    if hinted:
        try:
            p = Path(hinted).expanduser().resolve()
            if p.is_dir():
                return p
        except OSError:
            pass
    prefix = session.split("_", 1)[0] if "_" in session else ""
    if prefix:
        for r in _live_runs():
            w = r.get("workspace")
            if w and engine.ws_key(w) == prefix:
                try:
                    return Path(w).expanduser().resolve()
                except OSError:
                    pass
    ws = tmuxio.pane_path(session)
    if ws:
        try:
            return Path(ws).expanduser().resolve()
        except OSError:
            return Path(ws)
    return None


def _send_keys(body: dict) -> tuple[int, dict]:
    session = body.get("session", "")
    if not _SESSION_RE.match(session):
        return 400, {"error": f"unknown session {session!r}"}
    input_seq = body.get("input_seq")
    seq_num: int | None = None
    if input_seq is not None:
        try:
            seq_num = int(input_seq)
        except (TypeError, ValueError):
            return 400, {"error": "invalid input_seq"}
        if seq_num < 1:
            return 400, {"error": "invalid input_seq"}
    input_source = str(body.get("input_source") or "")
    pane_instance = str(body.get("pane_instance") or "")
    seq_key = (pane_instance, input_source)

    with _session_key_lock(session):
        if not tmuxio.session_exists(session):
            _KEY_SEQ_STATE.pop(session, None)
            return 400, {"error": f"unknown session {session!r}"}
        if seq_num is not None:
            last_seq = _KEY_SEQ_STATE.get(session, {}).get(seq_key, 0)
            if seq_num <= last_seq:
                return 409, {"error": f"输入序号 {seq_num} 已处理或过期(已应用到 {last_seq})",
                             "code": "duplicate_seq", "applied_seq": last_seq}
            if seq_num > last_seq + 1:
                return 409, {"error": f"输入序号缺号(收到 {seq_num},期望 {last_seq + 1}),已拒绝乱序提交",
                             "code": "out_of_order", "expected_seq": last_seq + 1, "applied_seq": last_seq}
        if _any_running(session=session):
            # Lock only protects AUTOMATED dispatch from interleaving. A pane sitting at a
            # human-interaction screen (trust / permission / login) is exactly what the
            # rescue channel exists for — let those through. Per-session adapter fingerprint
            # (via the @council_cli tag), NOT the global wordlist: model output that merely
            # mentions 'login'/'(y/n)' must not unlock the pane (audit W7).
            tag = tmuxio.session_cli(session)
            try:
                wad = adapters.get(tag) if tag else None
            except KeyError:
                wad = None
            screen = tmuxio.capture(session, lines=40)
            if not (wad and wad.is_waiting_human(screen)):
                return 409, {"error": "council 运行中且该终端不在等人画面——打键被锁定防交织;"
                                      "若确需干预请先停止,或去系统终端"}
        text = body.get("text") or ""
        key = body.get("key") or ""
        # 先校验再动手:此前白名单检查在文本发送之后才做,key 非法时 text 已经发出去了(2026-09-22)
        if key and key not in KEY_WHITELIST:
            return 400, {"error": f"key {key!r} not allowed"}
        if text and _TERMINAL_REPLY_RE.match(text):
            # 终端对查询的自动应答(DA "[?1;2c"、OSC 颜色 "]11;rgb:…\"),不是人打的字。网页端已不再转发;
            # 这里再挡一道,老标签页也打不进去(2026-10-05)
            receipt = {"ok": True, "ignored": "terminal reply, not typed by a person", "text": text[:40]}
            if seq_num is not None:
                _KEY_SEQ_STATE.setdefault(session, {})[seq_key] = seq_num
                receipt["applied_seq"] = seq_num
            return 200, receipt
        if text and tmuxio.is_shell(session):
            # 与 paste_text 同一条 T3 防线(SAFETY):CLI 崩回 shell 时,从这里注入的文字+回车会被
            # 当作 shell 命令执行。自动派发与手动救急共用这一个判定,两条路径不得漂移。
            return 409, {"error": f"终端 {session} 已退回 shell(CLI 不在运行)——拒绝注入文本(DEAD 护栏);"
                                  "请先用「启动此CLI」重启该角色"}
        if text:
            # "--" 结束 tmux 的选项解析:以 "-" 开头的文字("--resume"、"-5"、"- 列表项")此前被 send-keys 当成自己的
            # 选项——认不出的报错(请求无应答、字没打进去),认得的(-l/-R/-X…)被吞掉却回 ok。其余文字的参数不变。
            dashes = ("--",) if text.startswith("-") else ()
            tmuxio._tmux("send-keys", "-t", session, "-l", *dashes, text)
        if key:
            tmuxio._tmux("send-keys", "-t", session, key)
        elif text and body.get("enter", True):
            tmuxio._tmux("send-keys", "-t", session, "Enter")
        if seq_num is not None:
            _KEY_SEQ_STATE.setdefault(session, {})[seq_key] = seq_num
        ws = _resolve_session_workspace(session, body.get("workspace"))
        if ws:   # 只记"按了什么键/几个字符",不记内容——救急通道是输登录码的地方
            ledger.record(ws, kind="manual_key", session=session, key=key or None,
                          text_len=len(text), enter=bool(body.get("enter", True)))
        if seq_num is not None:
            return 200, {"ok": True, "applied_seq": seq_num}
        return 200, {"ok": True}


def _start_run(body: dict) -> tuple[int, dict]:
    template = body.get("template", "")
    if template not in _templates():
        return 400, {"error": f"unknown template {template!r}"}
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    dry = bool(body.get("dry"))
    task = (body.get("task") or "").strip()
    try:
        council = _load_council(template, str(ws))
    except Exception as e:
        return 400, {"error": f"模板无法加载: {e}"}
    if not council.roles:
        return 400, {"error": "这个模板还没有角色,不能启动——先点「让 coordinator 起草模板」让它设计角色与剧本,审改后再启动"}
    members = list(council.roles) + ([council.coordinator] if council.coordinator else [])
    vendor = any(r.cli != "echo" for r in members)
    if not dry and vendor and not body.get("confirm"):
        return 400, {"error": "该模板会驱动真实订阅 CLI:请勾选确认框"}
    with _START_LOCK:                    # audit H2: 全局单运行 + 消除双击 TOCTOU
        if not dry and _any_running(ws):
            return 409, {"error": "这个工作区已有 council 运行中(一个工作区一次只跑一个,含终端启动的 run)——请先停止"}
        # 同模板同任务且有未收敛的检查点:接着上次未完成的 step 继续,不从头开始(2026-09-17 用户要求);
        # 勾了 fresh(「从头开始」按钮)或 dry-run 才新开一个 run。
        rs = None if (dry or body.get("fresh")) else _resume_match(ws, template, task)
        if rs:
            cmd = [sys.executable, "-m", "council", "resume", rs["run_id"],
                   "--workspace", str(ws), "--template", template, "--keep-going"]
        else:
            cmd = [sys.executable, "-m", "council", "run", str(ROOT / "templates" / template),
                   "--workspace", str(ws), "--yes"]
            if task:
                cmd += ["--task", task]
            if dry:
                cmd += ["--dry"]
            else:
                cmd += ["--keep-going"]       # 网页启动的 run 一律自动续跑(2026-09-18)
        log = _spawn_council(ws, cmd)
    return 200, {"ok": True, "log": str(log), "resumed": (rs or {}).get("run_id", ""),
                 "step": (rs or {}).get("step")}


def _start_plan(body: dict) -> tuple[int, dict]:
    template = body.get("template", "")
    if template not in _templates():
        return 400, {"error": f"unknown template {template!r}"}
    task = (body.get("task") or "").strip()
    if not task:
        return 400, {"error": "起草需要任务描述——先在顶栏填任务"}
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
    # 起草用编辑器里**当前**的 coordinator 设置(勾选/CLI/模型/effort/prompt),不必先"保存模板",
    # 也不把这些编辑写回磁盘上的模板(2026-09-16:用户在 selftest.toml 上勾了 coordinator 直接点起草,
    # 服务器只看磁盘文件,回了"该模板未启用 coordinator")。来源落在工作区 .council/ 下,不污染 templates/。
    src = ROOT / "templates" / template
    data = body.get("data")
    if data:
        err = _validate_template_data(data)
        if err:
            return 400, {"error": err}
        (ws / ".council").mkdir(parents=True, exist_ok=True)
        src = ws / ".council" / f"plan-source-{time.strftime('%Y%m%d-%H%M%S')}.toml"
        with _TEMPLATE_LOCK, engine.template_write_lock(src.parent):
            _write_template_atomic(src, _serialize_template(data))
    try:
        council = engine.load(src, workspace=str(ws), task_override="(webui)")[0]
    except Exception as e:
        return 400, {"error": f"模板无法加载: {e}"}
    if not council.coordinator:
        return 400, {"error": "还没启用 coordinator:在下面「模板编辑」里勾上「启用 coordinator(role1)」、选好它的 CLI,再点起草"}
    if council.coordinator.cli != "echo" and not body.get("confirm"):
        return 400, {"error": "起草会驱动真实订阅 CLI(coordinator):请勾选确认框"}
    with _START_LOCK:
        if _any_running(ws):
            return 409, {"error": "这个工作区已有 council 运行中(一个工作区一次只跑一个)——请先停止"}
        (ws / ".council").mkdir(parents=True, exist_ok=True)
        out = (body.get("out") or "").strip() or f"draft-{time.strftime('%H%M%S')}.toml"
        if not _TPL_RE.match(out):
            return 400, {"error": "草稿文件名只能是 字母数字-_ 并以 .toml 结尾"}
        if (ROOT / "templates" / out).exists():
            return 409, {"error": f"已存在同名模板: {out},换个名字"}
        log = ws / ".council" / f"web-{time.strftime('%Y%m%d-%H%M%S')}-plan.log"
        cmd = [sys.executable, "-m", "council", "plan", str(src),
               "--workspace", str(ws), "--task", task, "--out", out]
        env = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        with open(log, "w") as lf:
            _procs[str(ws)] = subprocess.Popen(cmd, cwd=ROOT, stdout=lf, stderr=subprocess.STDOUT,
                                               env=env, start_new_session=True)
        _PLANS.parent.mkdir(parents=True, exist_ok=True)
        with open(_PLANS, "a") as pf:
            pf.write(json.dumps({"log": str(log), "workspace": str(ws), "draft": out, "t": time.time()},
                                ensure_ascii=False) + "\n")
    return 200, {"ok": True, "draft": out}


_FEEDBACK = Path.home() / ".local" / "state" / "cli-council" / "feedback.md"
_FB_HEADER = (
    "# cli-council 用户反馈收集\n\n"
    "> 网页控制台「📝 反馈」框写入,存在本机用户状态目录,不会混入代码仓库。\n")


def _feedback_path() -> Path:
    env = os.environ.get("COUNCIL_FEEDBACK_FILE", "").strip()
    if env:
        return Path(env).expanduser()
    return _FEEDBACK


def _feedback_add(body: dict) -> tuple[int, dict]:
    """把一条用户反馈追加进本机状态目录的 feedback.md(不在代码仓库内,避免误提交)。

    只记录,不打断任何 run;run 上下文(模板/工作区/run id)由服务端补,用户只管写想法。"""
    text = (body.get("text") or "").strip()
    if not text:
        return 400, {"error": "反馈内容为空"}
    if len(text) > 20_000:
        return 400, {"error": "太长了(>20000 字符),精简一下"}
    ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()   # 运行锁按解析后的路径认工作区
    run_dir = _live_run_dir(ws) if ws.exists() else None
    entry = (f"\n## {time.strftime('%Y-%m-%d %H:%M')} · 模板 {body.get('template') or '?'}"
             f" · 工作区 {ws.name}{' · run ' + run_dir.name if run_dir else ''}\n\n"
             f"- 状态: 待讨论\n\n{text}\n")
    fp = _feedback_path()
    fp.parent.mkdir(parents=True, exist_ok=True)
    new_file = not fp.exists()
    with fp.open("a", encoding="utf-8") as f:
        if new_file:
            f.write(_FB_HEADER)
        f.write(entry)
    return 200, {"ok": True, "total": fp.read_text(encoding="utf-8").count("\n## "), "file": str(fp)}


def _feedback_list() -> dict:
    fp = _feedback_path()
    if not fp.exists():
        return {"total": 0, "open": 0, "tail": ""}
    t = fp.read_text(encoding="utf-8", errors="replace")
    return {"total": t.count("\n## "), "open": t.count("- 状态: 待讨论"), "tail": t[-6000:]}


def _stop(ws: Path) -> tuple[int, dict]:
    """停止请求写进**正在跑的那个 run**(2026-09-20:此前写进目录名最新的,续跑收不到)。"""
    target = _live_run_dir(ws)
    if not target:
        return 404, {"error": "no runs under this workspace"}
    (target / "control").write_text("stop\n")
    return 200, {"ok": True, "run_id": target.name}


# ------------------------------------------------------------------ page
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<script src="/studio-assets/i18n.js"></script>
<title>cli-council</title>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="/vendor/xterm.css">
<style>
 html.localizing body{visibility:hidden}
 body{font:13px/1.5 -apple-system,"PingFang SC",sans-serif;margin:0;background:#101416;color:#dde5e9}
 .console-footer{padding:8px 12px;color:#8a99a3;text-align:center;font-size:11px;white-space:nowrap}
 .council-credit a{color:inherit;text-decoration:none}
 .council-credit a:hover,.council-credit a:focus-visible{text-decoration:underline;text-underline-offset:2px}
 .bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;background:#171d21;
   border-bottom:1px solid #262f35;padding:10px 14px;position:sticky;top:0;z-index:5}
 .bar b{font-size:15px;margin-right:4px}
 .bar .studio-link{color:#94bfff;text-decoration:none;font-size:12px}
 #language-switch{display:inline-flex;align-items:center;padding:2px;gap:1px;border-radius:7px;
   background:var(--surface,#101416);border:1px solid var(--line,#364147);flex:none}
 #language-switch input{border:0;padding:4px 7px;font:600 11px/16px system-ui,sans-serif;cursor:pointer;
   background:transparent;color:var(--secondary,#b9c6d1);border-radius:4px}
 #language-switch input[aria-pressed=true]{color:var(--on-accent,#101416);background:var(--blue,#aad4ff)}
 #language-switch input:focus-visible{outline:2px solid currentColor}
 #progbar,#err,#manual{overflow-wrap:anywhere;min-width:0}
 #progbar :is(input,select,button,textarea,pre){box-sizing:border-box;max-width:100%}
 body:not(:has(.studio-app)) :is(.bar,.edit,.panel) :is(input,textarea,select,button){box-sizing:border-box;max-width:100%}
 @media(max-width:650px){
   .bar{position:static}
   .bar,.edit{overflow-wrap:anywhere}
   .console-footer{font-size:min(11px,3.13vw)}
   .edit :is(.row,.rrow,.savebar),.panel .kin{flex-wrap:wrap}
 }
 select,input,textarea{background:#0e1316;color:#dde5e9;border:1px solid #2a343b;border-radius:6px;
   padding:6px 8px;font:inherit}
 textarea{font:12px/1.5 inherit;resize:vertical}
 #task{width:320px;height:30px} #ws{width:230px}
 button{padding:6px 12px;border:0;border-radius:6px;font:inherit;cursor:pointer;background:#2a343b;color:#dde5e9}
 #go{background:#1e7a5a;color:#fff;font-weight:600} #stopb{background:#7a2e24;color:#fff}
 .chk{display:flex;gap:5px;align-items:center;font-size:12px;color:#b9c6cd}
 .pill{padding:1px 10px;border-radius:99px;font-size:12px}.on{background:#1e7a5a;color:#fff}.off{background:#2a343b;color:#93a3ac}
 .pill.warn{background:#7a5a10;color:#ffd47a}
 #manual{background:#3d2f0e;color:#ffd47a;padding:6px 14px;font-size:12px;border-bottom:1px solid #6b5420}
 #err{color:#ff8d79;font-size:12px;width:100%}
 .notex{background:none;border:0;color:#8a99a3;font-size:15px;line-height:1;cursor:pointer;padding:0 6px;margin:0}
 .notex:hover{color:#e6edf3}
 section{margin:12px 14px}
 h2{font-size:12px;letter-spacing:.08em;color:#8a99a3;text-transform:uppercase;margin:0 0 8px}
 .edit{background:#151b1f;border:1px solid #262f35;border-radius:10px;padding:12px}
 .row{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin-bottom:10px;font-size:12px;color:#b9c6cd}
 .row input[type=number]{width:70px}
 .coord{border:1px dashed #35525e;border-radius:8px;padding:10px;margin-bottom:10px}
 .coord textarea{width:100%;min-height:64px;box-sizing:border-box}
 #rolecards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(420px,100%),1fr));gap:10px}
 .rc{background:#12181c;border:1px solid #2a343b;border-radius:8px;padding:10px}
 .rc .rrow{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:6px;align-items:center}
 .rc input.nm{width:110px;font-weight:700}.rc input.cmd{flex:1;font:11px ui-monospace,Menlo,monospace}
 .rc textarea{width:100%;min-height:84px;box-sizing:border-box}
 .rc .mini{padding:3px 8px;font-size:11px}
 .savebar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:10px}
 #saveas{width:180px}
 #terms{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(660px,100%),1fr));gap:12px}
 #terms.layout-1col{grid-template-columns:minmax(0,1fr)}
 #terms.layout-2col{grid-template-columns:repeat(2,minmax(0,1fr))}
 #viewbar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 8px;font-size:12px;color:#8a99a3}
 #viewbar button{padding:2px 9px;font-size:11px}#viewbar button.on{outline:1px solid #7fd0b2;color:#7fd0b2}
 .panel{background:#151b1f;border:1px solid #262f35;border-radius:10px;overflow:hidden}
 .phead{display:flex;flex-wrap:wrap;gap:10px;align-items:center;padding:7px 12px;background:#1a2126;border-bottom:1px solid #262f35}
 .phead .nm{font-weight:700}.phead .cli{color:#7fd0b2}.phead .cmd{color:#8a99a3;font:11px ui-monospace,Menlo,monospace;min-width:0;overflow-wrap:anywhere}
 .phead .co{color:#e0b050;font-size:11px;border:1px solid #5b4a1e;border-radius:99px;padding:0 8px}
 .dot{width:8px;height:8px;border-radius:99px;background:#3a464e}.dot.live{background:#37c98b}
 /* 状态灯:一列 20px 的固定通道,眼睛只扫这一条。
    working 用纯 CSS 转圈——一圈一天、12 步/秒,不碰 JS、不触发重排,1Hz 轮询下也不会重启动画。 */
 .lane{display:inline-flex;width:20px;height:20px;align-items:center;justify-content:center;flex:0 0 auto}
 .lane .g{width:9px;height:9px;border-radius:99px;background:#4a565e}
 .lane .g.working{background:none;border:2px solid #e0b050;border-top-color:transparent;
   animation:lane-spin 86400s steps(1036800,end) infinite}
 .lane .g.waiting{background:var(--attention)}
 .lane .g.done{background:#37c98b}
 .lane .g.idle{background:#3a464e}
 .lane .g.unverifiable{background:none;border:1.5px dashed #e0a24a}
 .lane .g.dead{background:#5a2a22}
 @keyframes lane-spin{to{transform:rotate(86400turn)}}
 @media(prefers-reduced-motion:reduce){.lane .g.working{animation:none;border-top-color:#e0b050}}
 /* 两种注意力色:橙=此刻卡在你身上,琥珀=发生过但你还没看。除此之外什么都不上色。 */
 :root{--attention:#e8792e;--attention-text:#f0a06a;--unread:#e0b050}
 .panel[data-state="waiting"]{border-color:color-mix(in srgb,var(--attention) 45%,transparent);
   background:color-mix(in srgb,var(--attention) 7%,#151b1f)}
 .panel[data-active]{outline:2px solid #e0b050;box-shadow:0 0 14px rgba(224,176,80,.22)}
 .rc[aria-current="step"]{background:color-mix(in srgb,#e0b050 22%,#151b1f);border-color:#e0b050!important;
   outline:2px solid #e0b050;outline-offset:2px;box-shadow:0 0 14px rgba(224,176,80,.35)}
 .counts{font:10px ui-monospace,Menlo,monospace;font-variant-numeric:tabular-nums;color:#8a99a3}
 .counts b{color:#cfd8dd;font-weight:700}
 .phead .sec{color:#8a99a3;font-size:11px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:38ch}
 .phead button{font-size:12px;padding:3px 9px}
 .phead .pz{margin-left:auto;color:#e0b050;font-size:11px;white-space:nowrap}
 .phead button+button{margin-left:0}
 pre.term{margin:0;padding:10px 12px;height:420px;overflow:auto;background:#0b0f12;
   font:11px/1.38 ui-monospace,Menlo,monospace;white-space:pre;color:#cfd8dd;cursor:text}
 pre.term:focus{outline:2px solid #1e7a5a;outline-offset:-2px}
 details.krow{background:#12181c;border-top:1px solid #262f35;padding:4px 10px}
 details.krow summary{cursor:pointer;font-size:11px;color:#78868f}
 .kin{display:flex;flex-wrap:wrap;gap:6px;padding:6px 0;align-items:center}
 .kin input{flex:1;min-width:140px;font:12px ui-monospace,Menlo,monospace}
 .kin button{font-size:11px;padding:4px 8px}
 details.logs{margin:0 14px 16px}details.logs summary{cursor:pointer;color:#8a99a3;font-size:12px}
 details.logs pre{background:#0b0f12;border:1px solid #262f35;border-radius:8px;padding:8px 10px;
   font:11px/1.5 ui-monospace,Menlo,monospace;white-space:pre-wrap;max-height:220px;overflow:auto}
 .a0{color:#cfd8dd}.b1{font-weight:700}
 .f30{color:#3f4850}.f31{color:#ff7b6b}.f32{color:#54c78a}.f33{color:#e0b050}.f34{color:#6aa8ff}
 .f35{color:#c690e8}.f36{color:#5fc6d4}.f37{color:#dde5e9}.f90{color:#68757d}.f91{color:#ff9a8c}
 .f92{color:#7bd8a5}.f93{color:#eac071}.f94{color:#8ebcff}.f95{color:#d5a8f0}.f96{color:#83d5e0}.f97{color:#fff}
</style></head><body>
<div class="bar">
 <b>Cli-Council</b>
 <div id="language-switch" role="group" aria-label="语言">
  <input type="button" data-lang="en" lang="en" value="EN" aria-label="切换到英文">
  <input type="button" data-lang="zh" lang="zh-CN" value="中文" aria-label="切换到中文">
 </div>
 <a class="studio-link" href="/studio" data-ui-link target="_blank" rel="noopener">工作台 ↗</a>
 <span id="st" class="pill off">空闲</span>
 <select id="tpl" title="模板"></select>
 <textarea id="task" placeholder="任务(--task)"></textarea>
 <input id="ws" title="工作区(角色的 cwd 与产出目录)。写 ~/xxx 或绝对路径最稳;相对路径按 cli-council 目录解析。点「保存模板」会把它一起存进模板"><button id="wspick" title="用系统对话框选择工作区文件夹">📁 选目录</button>
 <span class="chk" title="默认勾上(记住你的选择)。只有全部角色都是 echo 的自测模板和 Dry-run 不需要它;其它任何模板启动、起草都驱动真实订阅 CLI"><input type="checkbox" id="ok" checked><span>确认驱动真实 CLI</span></span>
 <button id="go">▶ 启动(全自动)</button><button id="dryb">Dry-run</button><button id="stopb">停止</button><button id="askb" title="run 在跑时:当前这一步做完、派下一步之前暂停,等你写反馈;反馈原文进入之后所有角色和 coordinator 的提示词">✋ 插话</button>
 <button id="resumeb" hidden style="background:#2b4d3a" title="接着该工作区最近一个未收敛的检查点跑(= council resume)">⏯ 继续上次未完成</button><button id="freshb" hidden title="忽略上次的检查点,重新开始一个 run">从头开始</button>
 <span id="err"></span><button id="errx" class="notex" title="关掉这条提示(同样的话不再出现;新的提示照常出现)" hidden>×</button>
</div>
<div id="counts" class="counts" style="margin:6px 0 0"></div>
<div id="progbar" style="display:none;margin:6px 0 0;padding:6px 10px;border-radius:6px;background:#1b2027;border:1px solid #2b333c;font-size:13px"></div>
<details id="unsent" hidden><summary>上次未提交的反馈（仅保存在此页面，可展开复制）</summary>
<pre id="unsentText" style="white-space:pre-wrap;overflow-wrap:anywhere"></pre></details>
<div id="manual" hidden></div><button id="manualx" class="notex" title="关掉这条横幅(内容不变时不再出现;有新活动会再出现)" hidden>×</button>

<section><h2>模板编辑 — 角色 / 顺序 / prompt / coordinator(改完点保存)</h2>
<div class="edit">
 <div class="row">
  运行模式 <select id="e_mode">
    <option value="conv">🏁 运行到收敛为止(仅受硬顶保护)</option>
    <option value="cap">最多 N 遍/轮(期间收敛即提前结束)</option></select>
  N/轮数 <input type="number" id="e_rounds" min="1">
  硬顶(总 turns) <input type="number" id="e_maxt" min="1" title="max_turns_per_run:防失控的绝对上限">
  turn 间隔(秒,防封地板 8) <input type="number" id="e_gap" min="8">
  单 turn 超时(秒) <input type="number" id="e_tt" min="30" placeholder="3600">
  撞限/额度将尽时 <select id="e_orl" title="某家 AI 撞限或额度将尽时怎么办(on_rate_limit)。每次问我 = 暂停、通知你、在上方选;其它 = 不问,照默认办(默认办法行不通时仍会改为问你)">
    <option value="ask">每次问我(暂停等我选)</option>
    <option value="continue">充值继续</option>
    <option value="wait">暂停等 reset</option>
    <option value="switch">更换 AI(按该角色的备选链)</option>
    <option value="stop">停止 run</option></select>
  <span class="chk"><input type="checkbox" id="e_stripmcp"><span title="claude 角色启动加 --strict-mcp-config,不加载 MCP,消除“N 个 MCP 需认证”的启动噪音">精简MCP</span></span>
 </div>
 <div id="mdefs" style="margin:8px 0;padding:8px 10px;border:1px solid #2b333c;border-radius:6px">
  <div class="row"><b>各家默认模型</b><span style="color:#8a99a3">角色没指定模型时用;存在本机,所有模板通用</span>
   <button onclick="saveModelDefaults()">保存默认</button>
   <button id="md_refresh" onclick="refreshModels()" title="claude update、codex 从服务器拉目录、muse 检查新版本、agy 实时查询,并让 Claude Code 实测各型号能否使用(几次极短调用)">刷新各家模型列表</button>
   <span id="md_msg"></span></div>
  <div id="md_rows"></div>
  <div id="md_log" style="font-size:12px;color:#8a99a3;white-space:pre-wrap"></div>
 </div>
 <div class="coord">
  <div class="row" style="margin-bottom:6px">
   <span class="chk"><input type="checkbox" id="c_on"><b>启用 coordinator(role1)</b></span>
   <select id="c_cli"></select>
   <span style="color:#8a99a3">导演模式:每一步决定谁发言+briefing,任意角色可发言任意次;reviewer APPROVE 后才许收敛。</span>
   <button onclick="planTpl()" style="background:#35525e">🧭 让 coordinator 起草模板(你审改后再启动)</button>
   <input id="c_draftname" placeholder="草稿文件名(留空=draft-时分秒.toml)" style="width:200px" title="起草生成的模板文件名,例如 my-task.toml;不带 .toml 会自动补">
   <span id="c_modelwrap"></span><span id="c_effortwrap"></span>
   <select id="c_auto" title="权限:默认全放行(不问);workspace=区内编辑自动+Bash/读免问、区外编辑会问">
     <option value="full">全放行(默认,不问)</option>
     <option value="workspace">工作区内自动放行</option>
     <option value="ask">每次都问</option></select>
   <input id="c_cmd" placeholder="coordinator 自定义启动命令(可带 flags;cli=other 必填)" style="width:240px">
   <button class="mini" id="c_apply" style="background:#24503a" onclick="applyCoord()"
     title="保存并应用到 coordinator 的终端:只改模型/effort 时 claude、kimi 在会话内切换(上下文保留);其它改动会再问一次后重启(丢上下文;运行中不可用)">✔ 应用到终端</button>
  </div>
  <textarea id="c_prompt" placeholder="coordinator 的默认 prompt(告诉它如何为各角色撰写 briefing)"></textarea>
 </div>
 <label style="font-size:12px;color:#8a99a3;display:block;margin:4px 0">全体统一原则(注入每个角色<b>每一次</b>发言的 prompt——例如先跑测试再下结论、最小改动、写明依据与文件路径等,角色第 1 次和第 n 次收到时都会带着)</label>
 <textarea id="e_prin" style="width:100%;min-height:56px;box-sizing:border-box;margin-bottom:10px"></textarea>
 <div id="rolecards"></div>
 <label style="font-size:12px;color:#8a99a3;display:block;margin:12px 0 4px"><b>发言剧本(flow)</b> — 每一条=一次"出场",同一角色可多次出现,<b>每次出场都有自己的默认 prompt</b>(第 1 次初稿、第 3 次按 review 修复……)。留空剧本=完全由 coordinator 动态决定。剧本走完:有 coordinator 则由它接管直到收敛;无 coordinator 则门控通过即收敛,否则整本重跑(最多"轮数"遍)。<br><b>手动干预</b>:每条右侧「✎ 填入终端」把这段 prompt 塞进该角色终端但不回车(你可以在终端里改完自己发),「▶ 单步执行」填入并回车。两者都不计入 run 的账本(不写 journal、不产报告文件、不参与收敛判定),且 <b>run 运行中一律拒绝</b>(会破坏严格串行)。<br><b>同时跑</b>:第 2 条起每条有「与上一条同时跑」。勾上的条目和它前面那条组成一组,组里的角色一起干活、各等各的结果。同一组里不能有同一厂商的两个 CLI(gemini 与 agy 算同一家),也不能有同一个角色;不勾就和以前一样一个一个跑。</label>
 <div id="flowcards"></div>
 <div class="savebar" style="margin-top:6px"><button onclick="addFlow()">+ 添加出场</button></div>
 <div class="savebar">
  <button onclick="addRole()">+ 添加角色</button>
  <button onclick="updateModels()" style="background:#35525e" title="先做一次与运行配置里「刷新各家模型列表」相同的真实刷新(更新各家 CLI、从服务器拉目录、让 Claude Code 实测各型号能否使用,会产生少量费用、可能要几分钟),再把所有角色与 coordinator 设为各家最新最强模型 + 该模型支持的最大 effort;读不到最强的 CLI 保持原样不动">🔄 更新模型列表(全部设为最新最强+最大 effort)</button>
  <button onclick="saveTpl()" style="background:#1e7a5a;color:#fff">保存到当前模板</button>
  另存为 / 改名为 <input id="saveas" placeholder="my-task.toml"><button onclick="saveAs()">另存(复制)</button><button onclick="renameTpl()" title="把当前模板文件改成这个名字(随仓库发布的 4 个模板不能改)">改名</button>
  <span style="color:#78868f;font-size:12px">coordinator 逐步决定谁下一个发言(任意角色可发言任意次);卡片顺序只是初始参考</span>
 </div>
 <details style="margin-top:10px"><summary style="cursor:pointer;color:#8a99a3;font-size:12px">TOML 源码编辑(与上方表单等价,二选一保存)</summary>
  <textarea id="rawtoml" style="width:100%;min-height:220px;box-sizing:border-box;font:11px/1.5 ui-monospace,Menlo,monospace;margin-top:6px"></textarea>
  <div class="savebar"><button onclick="loadRaw()">重新载入</button>
   <button onclick="saveRaw()" style="background:#1e7a5a;color:#fff">保存源码</button></div>
 </details>
</div></section>

<section><h2>共同工作区与产出</h2><div class="edit">
 <div class="savebar" style="margin-top:0">
  <button onclick="openWS('ws')">🗂 打开工作区</button>
  <button onclick="openWS('notes')">打开产出说明 COUNCIL_NOTES.md</button>
  <button onclick="openWS('run')">打开最新 run 目录(prompt/报告/决策/journal)</button>
 </div>
 <pre id="files" style="background:#0b0f12;border:1px solid #262f35;border-radius:8px;padding:8px 10px;font:11px/1.6 ui-monospace,Menlo,monospace;max-height:180px;overflow:auto;margin-top:8px">(工作区为空)</pre>
 <div id="fileviewbar" style="display:none;margin-top:6px;font-size:12px;color:#8a99a3"><span id="fileviewname" style="color:#cfe3ef"></span> <button onclick="closeFileView()" style="margin-left:8px">收起</button></div>
 <pre id="fileview" style="display:none;background:#0b0f12;border:1px solid #35525e;border-radius:8px;padding:8px 10px;font:11px/1.6 ui-monospace,Menlo,monospace;max-height:320px;overflow:auto;margin-top:6px;white-space:pre-wrap;word-break:break-all"></pre>
</div></section>

<section><h2>📝 反馈(哪里不满意,随手记 — 之后跟 Claude 逐条过,落成改进)</h2><div class="edit">
 <div style="font-size:12px;color:#8a99a3;margin-bottom:6px">例:「coordinator 起草的剧本缺了收尾环节」「以后写作类任务要先定验收标准」。只写入本机用户状态目录 ~/.local/state/cli-council/feedback.md(自动带上模板/工作区/run 上下文),不进 git 仓库,也不打断任何 run。</div>
 <textarea id="fbtext" style="width:100%;height:60px" placeholder="这次 run 哪里不对 / 以后这类任务应该怎么做…"></textarea>
 <div class="row" style="margin-top:6px;align-items:center"><button id="fbsend" style="background:#1e7a5a;color:#fff">提交反馈</button>
  <span id="fbnote" style="font-size:12px;color:#7fd0b2"></span><span style="flex:1"></span>
  <span style="font-size:12px;color:#68757d">已收 <b id="fbcount">0</b> 条 · 待讨论 <b id="fbopen">0</b> 条</span></div>
 <details style="margin-top:6px"><summary style="font-size:12px;color:#8a99a3;cursor:pointer">查看最近反馈</summary>
  <pre id="fblist" style="background:#0b0f12;border:1px solid #262f35;border-radius:8px;padding:8px 10px;font:11px/1.6 ui-monospace,Menlo,monospace;max-height:220px;overflow:auto;white-space:pre-wrap">(还没有反馈)</pre></details>
</div></section>

<section><h2>终端(真实 CLI 会话实时镜像 — <b style="color:#7fd0b2">点击终端后可直接用键盘操作</b>:trust/登录选择用 ↑↓+Enter;运行时 prompt 自动敲入)<span id="termhint" style="margin-left:8px;color:#e0b050;font-weight:normal;text-transform:none;letter-spacing:0"></span></h2>
<div id="terms"></div></section>

<details class="logs"><summary>运行日志 / journal / 产出说明</summary>
 <pre id="weblog"></pre><pre id="journal"></pre><pre id="notes"></pre></details>
<footer class="console-footer"><span class="council-credit">Cli-Council %VERSION% · <a href="https://cwanglab.github.io" target="_blank" rel="noopener noreferrer">cwanglab</a> · MITNC-1.1</span></footer>
<script>
UI.mount();
const $=id=>document.getElementById(id);
const CLIS=%CLIS%;
const esc=s=>String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
function ansi(t){
  t=t.replace(/\x1b\][^\x07\x1b]*(\x07|\x1b\\)/g,'').replace(/\x1b\[[0-9;?]*[A-Za-ln-z]/g,'');
  let out='',cls=['a0'];const parts=t.split(/(\x1b\[[0-9;]*m)/);
  for(const p of parts){
    const m=p.match(/^\x1b\[([0-9;]*)m$/);
    if(m){const codes=(m[1]||'0').split(';');
      for(const c of codes){ if(c==='0'||c==='')cls=['a0'];
        else if(c==='1')cls.push('b1');
        else if(/^(3[0-7]|9[0-7])$/.test(c))cls=cls.filter(x=>!/^f/.test(x)).concat('f'+c);}
    } else if(p) out+='<span class="'+cls.join(' ')+'">'+p.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')+'</span>';
  }
  return out;
}
async function jget(u){const r=await fetch(u);const j=await r.json();try{Object.defineProperty(j,'_status',{value:r.status});}catch(e){}return j;}
async function jpost(u,b){const r=await fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify(b)});const j=await r.json();try{Object.defineProperty(j,'_status',{value:r.status});}catch(e){}UI.text($('err'),j.error||'');return j}

/* ---------------- template editor ---------------- */
let T=null,CATALOG={};
/* ---------------- 各家默认模型(运行配置) ---------------- */
let MDEF={};
const MD_CLIS=()=>Object.keys(CATALOG).filter(k=>k!=='echo'&&k!=='other');
function renderModelDefaults(){const box=$('md_rows');if(!box)return;
  UI.html(box,MD_CLIS().map(cli=>{const c=CATALOG[cli]||{},d=MDEF[cli]||{};
    return `<div class="row" style="margin:3px 0"><b style="display:inline-block;min-width:56px">${esc(cli)}</b>`
      +modelSel(cli,d.model,`id="md_m_${cli}" onchange="mdSet('${cli}','model',this.value)"`,`用 ${cli} 自己的默认${c.default_hint?': '+c.default_hint:''}`)
      +effortSel(cli,d.model,d.effort,`id="md_e_${cli}" onchange="mdSet('${cli}','effort',this.value)"`)
      +`<span style="color:#8a99a3;font-size:12px" title="${esc(c.source||'')}">${esc(c.source||'')}</span></div>`;}).join(''));}
function mdSet(cli,k,v){if(v==='__custom__'){renderModelDefaults();return;}
  MDEF[cli]=Object.assign({model:'',effort:''},MDEF[cli]||{},{[k]:v});
  if(k==='model'){const m=((CATALOG[cli]||{}).models||[]).find(x=>x.id===v);   // 换型号后,新型号不支持的档位清掉
    if(m&&Array.isArray(m.efforts)&&MDEF[cli].effort&&!m.efforts.includes(MDEF[cli].effort))MDEF[cli].effort='';}
  renderModelDefaults();}
async function loadModelDefaults(){const j=await jget('/api/model_defaults');MDEF=(j&&j.defaults)||{};renderModelDefaults();}
async function saveModelDefaults(){const j=await jpost('/api/model_defaults',{defaults:MDEF});
  $('md_msg').style.color=j.ok?'#7fd0b2':'#ff8d79';UI.text($('md_msg'),j.ok?'已保存 ✓(之后启动的角色生效)':(j.error||'保存失败'));
  if(j.ok){MDEF=j.defaults;CATALOG=await jget('/api/models');renderModelDefaults();renderEditor();}}
async function refreshModels(){const b=$('md_refresh');b.disabled=true;$('md_msg').style.color='';
  UI.text($('md_msg'),'正在让各家 CLI 更新并重新读取(claude update、codex 服务器目录、Claude 型号实测…约 1 分钟)');
  try{const j=await jpost('/api/models/refresh',{});
    if(!j.catalog){UI.text($('md_msg'),j.error||'刷新失败');return null;}
    CATALOG=j.catalog;renderModelDefaults();
    UI.text($('md_log'),(j.log||[]).map(x=>`${x.ok?'✓':'✗'} ${x.cli}: ${x.what} — ${x.detail||''}${x.secs!=null?'('+x.secs+'s)':''}`).join('\n'));
    $('md_msg').style.color='#7fd0b2';UI.text($('md_msg'),'已刷新 '+new Date().toLocaleTimeString('en-GB'));return j;}
  finally{b.disabled=false;}}
function modelSel(cli,val,attr,emptyLabel){const c=CATALOG[cli]||{};const ms=c.models||[];val=val||'';
  const cd=c.council_default||{};
  const empty=emptyLabel||(cd.model||cd.effort?`默认: ${cd.model||'CLI 自己的'}${cd.effort?' · '+cd.effort:''}(运行配置里设的)`
                                             :`CLI 默认${c.default_hint?': '+c.default_hint:''}`);
  let o=`<option value="" ${val===''?'selected':''}>(${esc(empty)})</option>`;
  if(val&&!ms.some(m=>m.id===val))o+=`<option value="${esc(val)}" selected>${esc(val)} (自填)</option>`;
  const opt=m=>`<option value="${esc(m.id)}" ${m.id===val?'selected':''}>${esc(m.label||m.id)}${m.id===c.best_model?(cli==='kimi'?' ★最新':' ★最强'):''}</option>`;
  o+=ms.filter(m=>!m.group).map(opt).join('');
  [...new Set(ms.filter(m=>m.group).map(m=>m.group))].forEach(g=>{
    o+=`<optgroup label="${esc(g)}">`+ms.filter(m=>m.group===g).map(opt).join('')+'</optgroup>';});
  o+=`<option value="__custom__">自定义…</option>`;
  return `<select ${attr} title="模型;★=该 CLI 当前最新最强;清单来源:${esc(c.source||'')};点「更新模型列表」重新从 CLI 读取">${o}</select>`;}
// effort 跟着所选模型走:每个模型只列它自己支持的档位(清单里带 efforts 的用它的,否则用该 CLI 的通用档位)
function effortSel(cli,model,val,attr){const c=CATALOG[cli]||{};val=val||'';
  if(c.effort_locked)return `<select ${attr} disabled title="${esc(c.effort_note||'')}"><option value="">${esc(c.effort_note||'由 CLI 配置决定')}</option></select>`;
  const m=(c.models||[]).find(x=>x.id===model);
  // 有 efforts 字段 = 清单确知该模型的档位(空 = 不支持调 effort);没有这个字段才退回该 CLI 的通用档位
  if(m&&Array.isArray(m.efforts)&&!m.efforts.length)
    return `<select ${attr} disabled title="该模型不支持调 effort"><option value="">(该模型不支持调 effort)</option></select>`;
  const es=(m&&Array.isArray(m.efforts))?m.efforts:(c.efforts||[]);
  let o=`<option value="" ${val===''?'selected':''}>(effort: ${m&&m.default_effort?'该模型默认 '+esc(m.default_effort):'CLI 默认'})</option>`;
  if(val&&!es.includes(val))o+=`<option value="${esc(val)}" selected>${esc(val)} ⚠ ${m?'该模型不支持':'自填'}</option>`;
  o+=es.map((e,k)=>`<option value="${esc(e)}" ${e===val?'selected':''}>${esc(e)}${k===0?' ★最大':''}</option>`).join('');
  return `<select ${attr} title="推理强度，★ 表示最大档位。${esc(c.effort_note||'')}">${o}</select>`;}
function setModel(i,sel){if(sel.value==='__custom__'){const v=prompt(UI.t('模型名(留空=CLI 默认)'),T.roles[i].model||'');if(v!==null)T.roles[i].model=v.trim();}else T.roles[i].model=sel.value;
  collect();renderEditor();}                         // 换模型要重画 effort 下拉(档位随模型变)
function setCoordModel(sel){if(sel.value==='__custom__'){const v=prompt(UI.t('coordinator 模型名(留空=CLI 默认)'),T.coordinator.model||'');if(v!==null)T.coordinator.model=v.trim();}else T.coordinator.model=sel.value;
  collect();renderEditor();}
async function updateModels(){                       // 刷新清单,并把所有角色+coordinator 设为各家最新最强+最大 effort
  collect();const r=await refreshModels();if(!r)return;
  const apply=(o,cli)=>{const c=CATALOG[cli];if(c&&c.best_model){o.model=c.best_model;o.effort=c.best_effort||'';}};  // 没读到最强就别动,免得清空成 CLI 默认
  T.roles.forEach(r=>apply(r,r.cli));apply(T.coordinator,T.coordinator.cli);renderEditor();
  $('err').style.color='#7fd0b2';UI.text($('err'),'模型清单已刷新,所有角色与 coordinator 已设为最新最强 + 最大 effort;点「保存到当前模板」写入,或各角色「应用到终端」立即生效');
  setTimeout(()=>{$('err').textContent='';$('err').style.color='';},6000);}
function cliSel(v,attr){return `<select ${attr}>`+CLIS.map(c=>`<option ${c===v?'selected':''}>${c}</option>`).join('')+'</select>'}
function renderEditor(){
  $('e_rounds').value=T.council.max_rounds;
  $('e_mode').value=T.council.until_converge?'conv':'cap';
  $('e_maxt').value=T.council.max_turns_per_run;
  $('e_gap').value=T.council.gap_seconds;$('e_tt').value=T.council.turn_timeout??3600;
  $('e_orl').value=({pause:'wait'})[T.council.on_rate_limit]||T.council.on_rate_limit||'ask';
  $('e_stripmcp').checked=T.council.strip_mcp!==false;
  $('e_prin').value=T.principles||'';T.flow=T.flow||[];renderFlow();
  $('c_on').checked=T.coordinator.enabled;$('c_prompt').value=T.coordinator.prompt;
  $('c_cmd').value=T.coordinator.command||'';
  $('c_auto').value=T.coordinator.autonomy||'full';
  $('c_cli').innerHTML=CLIS.map(c=>`<option ${c===T.coordinator.cli?'selected':''}>${c}</option>`).join('');
  $('c_cli').onchange=()=>{collect();renderEditor();};
  UI.html($('c_modelwrap'),modelSel(T.coordinator.cli,T.coordinator.model,'id="c_model" onchange="setCoordModel(this)"'));
  UI.html($('c_effortwrap'),effortSel(T.coordinator.cli,T.coordinator.model,T.coordinator.effort,'id="c_effort" onchange="T.coordinator.effort=this.value"'));
  UI.html($('rolecards'),T.roles.map((r,i)=>`<div class="rc">
    <div class="rrow">
      <input class="nm" value="${esc(r.name)}" onchange="T.roles[${i}].name=this.value">
      ${cliSel(r.cli,`onchange="collect();T.roles[${i}].cli=this.value;renderEditor()"`)}
      <select onchange="T.roles[${i}].visibility=this.value">
        <option value="full" ${r.visibility!=='product_only'?'selected':''}>看全部报告</option>
        <option value="product_only" ${r.visibility==='product_only'?'selected':''}>只看产出</option></select>
      <button class="mini" onclick="mv(${i},-1)">↑</button><button class="mini" onclick="mv(${i},1)">↓</button>
      <button class="mini" style="background:#5a2a22" onclick="rmRole(${i})">删</button>
    </div>
    <div class="rrow">
      ${modelSel(r.cli,r.model,`onchange="setModel(${i},this)"`)}
      ${effortSel(r.cli,r.model,r.effort,`onchange="T.roles[${i}].effort=this.value"`)}
      <select onchange="T.roles[${i}].autonomy=this.value"
        title="权限:默认全放行(不问,claude=--dangerously-skip-permissions);workspace=区内编辑自动+Bash/读免问,区外编辑会弹窗→WAITING_HUMAN">
        <option value="full" ${(r.autonomy||'full')==='full'?'selected':''}>全放行(默认,不问)</option>
        <option value="workspace" ${r.autonomy==='workspace'?'selected':''}>工作区内自动放行</option>
        <option value="ask" ${r.autonomy==='ask'?'selected':''}>每次都问</option></select>
      <button class="mini" style="background:#24503a" onclick="applyRole(${i})"
        title="保存并应用到它的终端:只改模型/effort 时 claude、kimi 在会话内切换(上下文保留,运行中空闲时也行);改权限/启动命令、或 codex/agy 换模型,会再问一次后重启(丢上下文;运行中不可用)">✔ 应用到终端</button>
    </div>
    <div class="rrow"><input class="cmd" placeholder="自定义启动命令(留空=按上面的模型/权限自动生成;写了则完全按你写的)"
      value="${esc(r.command)}" onchange="T.roles[${i}].command=this.value"></div>
    <textarea placeholder="这个角色的默认 prompt(职责/纪律)" onchange="T.roles[${i}].prompt=this.value">${esc(r.prompt)}</textarea>
  </div>`).join(''));
}
function roleSel(v,attr){
  const has=T.roles.some(r=>r.name===v);
  const miss=(v&&!has)?`<option value="${esc(v)}" selected>⚠ ${esc(v)} (已删除)</option>`:'';
  return `<select ${attr}>`+miss+T.roles.map(r=>`<option value="${esc(r.name)}" ${r.name===v?'selected':''}>${esc(r.name)}</option>`).join('')+'</select>'}
function collectFlow(){
  if(!T||!T.flow)return;
  T.flow.forEach((f,i)=>{
    const fp=$('fp'+i);if(fp)f.prompt=fp.value;
    const fpar=$('fpar'+i);if(fpar)f.parallel=!!fpar.checked;
  });
}
function renderFlow(){
  if(T.flow.length)T.flow[0].parallel=false;   // 第 1 条前面没有条目可以一起跑(上移、删除之后也成立)
  UI.html($('flowcards'),T.flow.map((f,i)=>`<div class="rc" id="fc${i}" style="margin-bottom:8px">
    <div class="rrow"><b id="fn${i}">#${i+1}</b> ${roleSel(f.role,`onchange="T.flow[${i}].role=this.value"`)}
      <button class="mini" onclick="fmv(${i},-1)">↑</button><button class="mini" onclick="fmv(${i},1)">↓</button>
      <button class="mini" style="background:#5a2a22" onclick="collectFlow();T.flow.splice(${i},1);renderFlow()">删</button>
      ${i?`<label style="font-size:12px;color:#8a99a3" title="勾上:这一条和上一条同时跑(并行组)。同一个角色不能在一组里出现两次;coordinator 先把组里每条的 briefing 写完,再逐个派发(不等上一个干完),然后一起等结果"><input type="checkbox" id="fpar${i}" ${f.parallel?'checked':''} onchange="T.flow[${i}].parallel=this.checked"> 与上一条同时跑</label>`:''}
      <span style="flex:1"></span>
      <button class="mini" onclick="inject(${i},false)"
        title="把左边这段 prompt 填进该角色的终端但【不回车】——你可以在那个终端里改完自己按 Enter">✎ 填入终端</button>
      <button class="mini" style="background:#24503a" onclick="inject(${i},true)"
        title="填入并直接回车,让该角色单独跑这一步(不计入 run 账本)">▶ 单步执行</button></div>
    <textarea id="fp${i}" placeholder="这次出场的默认 prompt(coordinator 只在其上补全,不改写)"
      onchange="T.flow[${i}].prompt=this.value">${esc(f.prompt)}</textarea></div>`).join('')
    ||'<span style="color:#68757d;font-size:12px">(无剧本 — 全动态导演模式)</span>');
}
async function inject(i,submit){
  // 送当前 textarea 里的实时内容(不是盘上已保存的),这样"网页里改一改再发"就能用
  const el=$('fp'+i), role=T.flow[i].role, text=el?el.value:(T.flow[i].prompt||'');
  const j=await jpost('/api/inject',{template:$('tpl').value,workspace:$('ws').value,
    role:role,text:text,submit:submit});
  if(j.ok){$('err').style.color='#7fd0b2';
    UI.text($('err'),submit
      ? `已发给 ${role} 并回车 ▶ —— 去下面它的终端看`
      : `已填入 ${role} 的终端,未发送 ✎ —— 去那个终端改完自己按 Enter`);
    setTimeout(()=>{$('err').textContent='';$('err').style.color='';},4000);}
}
function fmv(i,d){collectFlow();const j=i+d;if(j<0||j>=T.flow.length)return;
  [T.flow[i],T.flow[j]]=[T.flow[j],T.flow[i]];renderFlow();}
function addFlow(){collectFlow();if(!T.roles.length)return;
  T.flow.push({role:T.roles[0].name,prompt:'',parallel:false});renderFlow();}
function collect(){
  if(!T||!T.council)return;
  T.council.max_rounds=+$('e_rounds').value||2;
  T.council.until_converge=($('e_mode').value==='conv');
  T.council.max_turns_per_run=+$('e_maxt').value||40;
  T.council.gap_seconds=$('e_gap').value===''?25:+$('e_gap').value;
  T.council.turn_timeout=+$('e_tt').value||3600;
  T.council.on_rate_limit=$('e_orl').value||'ask';
  T.council.strip_mcp=$('e_stripmcp').checked;
  T.coordinator.enabled=$('c_on').checked;T.coordinator.cli=$('c_cli').value;
  T.coordinator.prompt=$('c_prompt').value;T.coordinator.command=$('c_cmd').value;
  if($('c_model'))T.coordinator.model=$('c_model').value;
  if($('c_effort'))T.coordinator.effort=$('c_effort').value;
  T.coordinator.autonomy=$('c_auto').value;
  T.principles=$('e_prin').value;T.task=$('task').value;   // 原来是 T.task||'',从不读框 → 改了任务再保存会悄悄丢掉
  const w=$('ws').value.trim();            // 工作区跟着模板保存(否则换模板就丢)
  if(w)T.council.workspace=w;
  const rcBox=$('rolecards');
  const cards=rcBox&&rcBox.querySelectorAll?rcBox.querySelectorAll('.rc'):[];
  if(cards.length===T.roles.length){
    cards.forEach((card,i)=>{
      const nm=card.querySelector('input.nm');if(nm)T.roles[i].name=nm.value;
      const cmd=card.querySelector('input.cmd');if(cmd)T.roles[i].command=cmd.value;
      const ta=card.querySelector('textarea');if(ta)T.roles[i].prompt=ta.value;
    });
  }
  collectFlow();
}
let FI=null;
let LOAD_SEQ=0,RAW_LOAD_SEQ=0,TPL_LOADING=false,FORM_STALE=false;
let LOADED={name:'',mtime:0,revision:'',tomlWs:'',tomlTask:'',snap:'',editVer:0},DISK_WARNED={};
let RAW_STATE={name:'',mtime:0,revision:'',baselineText:'',editVer:0,stale:false};
if($('rawtoml')&&$('rawtoml').addEventListener){
  $('rawtoml').addEventListener('input',()=>{RAW_STATE.editVer++;});
}
function isFormDirty(){return !!(T&&LOADED.name&&snapT()!==LOADED.snap);}
function isRawDirty(){return !!(RAW_STATE.name&&$('rawtoml')&&$('rawtoml').value!==RAW_STATE.baselineText);}
function hasAnyUnsaved(){return isFormDirty()||isRawDirty();}
async function loadRaw(explicit=true){
  if(explicit&&isRawDirty()){
    if(!confirm(UI.t('TOML 源码有未保存的改动，确定重新载入磁盘版本并覆盖源码草稿吗？')))return false;
  }
  const t=$('tpl').value;const seq=++RAW_LOAD_SEQ;const tplSeq=LOAD_SEQ;
  const j=await jget('/api/template_raw?name='+encodeURIComponent(t)+'&with_revision=1');
  if(seq!==RAW_LOAD_SEQ||tplSeq!==LOAD_SEQ||$('tpl').value!==t)return false;
  if(j.error){UI.text($('err'),j.error);return false;}
  $('rawtoml').value=j.text;
  RAW_STATE={name:j.name||t,mtime:j.mtime||0,revision:j.revision||'',baselineText:j.text,editVer:RAW_STATE.editVer+1,stale:false};
  return true;
}
async function saveRaw(){
  if(TPL_LOADING){$('err').style.color='#ff8d79';UI.text($('err'),'模板正在加载中，请稍候再保存');return false;}
  const sourceName=RAW_STATE.name;
  if(!sourceName||sourceName!==$('tpl').value){
    $('err').style.color='#ff8d79';UI.text($('err'),'源码来源与当前所选模板不一致，请先重新载入后再保存');return false;}
  if(!RAW_STATE.revision){
    $('err').style.color='#ff8d79';UI.text($('err'),'缺少源码版本信息，请先重新载入后再保存（拒绝无版本覆盖）');return false;}
  if(isFormDirty()){
    if(!confirm(UI.t('TOML 源码和上方表单两边都有未保存的改动。\n\n点「确定」保存 TOML 源码（上方表单草稿会保留，不会被覆盖，并标为旧版本）；\n点「取消」放弃本次保存，继续核对。')))return false;
  }
  const frozenText=$('rawtoml').value;
  const expectedRevision=RAW_STATE.revision;
  const frozenEditVer=RAW_STATE.editVer;
  const j=await jpost('/api/template_raw',{name:sourceName,source_name:sourceName,
    expected_revision:expectedRevision,text:frozenText,with_revision:true});
  if(!j.ok){
    if(j._status===409){$('err').style.color='#e0b050';}
    return false;
  }
  // A response for another editor must not advance this template's revision.
  if(sourceName!==RAW_STATE.name||sourceName!==$('tpl').value||RAW_STATE.revision!==expectedRevision)return false;
  const editedDuringSave=($('rawtoml').value!==frozenText||RAW_STATE.editVer!==frozenEditVer);
  RAW_STATE.revision=j.revision||RAW_STATE.revision;
  RAW_STATE.mtime=j.mtime||RAW_STATE.mtime;
  RAW_STATE.stale=false;
  RAW_STATE.baselineText=frozenText;
  if(isFormDirty()){
    FORM_STALE=true;
    $('err').style.color='#7fd0b2';UI.text($('err'),'源码已保存 ✓（上方表单草稿已保留，未覆盖；如需以磁盘为准请重新载入）');
  }else{
    await loadTpl({keepRawDraft:editedDuringSave});
    $('err').style.color='#7fd0b2';UI.text($('err'),'源码已保存 ✓');
    setTimeout(()=>{if($('err').textContent===UI.t('源码已保存 ✓')){$('err').textContent='';$('err').style.color='';}},1500);
  }
  return true;
}
let PENDING_DRAFT=null;
function lsGet(k,d){try{const v=localStorage.getItem(k);return v===null?d:JSON.parse(v)}catch(e){return d}}
function lsSet(k,v){try{localStorage.setItem(k,JSON.stringify(v))}catch(e){}}
function snapT(){collect();const x=JSON.parse(JSON.stringify(T||{}));   // 工作区/任务框另有记忆,不算"编辑器改动"
  delete x.task;delete x.mtime;delete x.revision;delete x.name;if(x.council)delete x.council.workspace;return JSON.stringify(x);}
// 记下你在当前模板上手改、但没存进模板文件的工作区/任务;换模板、刷新页面后换回来原样恢复
function rememberOverrides(){if(!LOADED.name)return;const m=lsGet('cc_tpl_mem',{}),o={};
  const w=$('ws').value,k=$('task').value;
  if(w&&w!==LOADED.tomlWs)o.ws=w; if(k!==LOADED.tomlTask)o.task=k;
  if(Object.keys(o).length)m[LOADED.name]=o;else delete m[LOADED.name];lsSet('cc_tpl_mem',m);}
async function planTpl(){
  const task=$('task').value.trim();
  if(!task){$('err').style.color='#ff8d79';UI.text($('err'),'起草需要任务:先在顶栏“任务”框里填要做什么,再点起草');$('task').focus();return;}
  collect();                                   // 起草用编辑器当前状态,不必先保存模板
  if(!$('c_on').checked){$('err').style.color='#ff8d79';UI.text($('err'),'先在下面「模板编辑」里勾上「启用 coordinator(role1)」并选好它的 CLI,再点起草');$('c_on').focus();return;}
  if($('c_cli').value!=='echo'&&!$('ok').checked){$('err').style.color='#ff8d79';UI.text($('err'),'起草会驱动真实 CLI(coordinator):请先勾选顶栏“确认驱动真实 CLI”');return;}
  const j=await jpost('/api/plan',{template:$('tpl').value,task,workspace:$('ws').value,confirm:$('ok').checked,data:T,
    out:tomlName($('c_draftname').value)});
  if(j.ok){PENDING_DRAFT=j.draft;$('err').style.color='#7fd0b2';
    UI.text($('err'),`coordinator 起草中… 生成后会自动切到 ${j.draft} 供你审改(约一两分钟)`);}
}
/* 「应用到终端」:保存模板,然后让服务端决定——只改了模型/effort 且 CLI 能在会话内换(claude、kimi)就在会话里换,
   上下文保留;其它情况服务端回 needs_relaunch,这里再问一次才重启(重启会丢该角色的对话上下文;运行中不可用)。 */
function applied(msg){$('err').style.color='#7fd0b2';UI.text($('err'),msg);
  setTimeout(()=>{if($('err').textContent===UI.t(msg)){$('err').textContent='';$('err').style.color='';}},8000);}
async function applyTo(name){
  if(TPL_LOADING){UI.text($('err'),'模板正在加载中，请稍候');return;}
  collect();
  const sourceName=LOADED.name||$('tpl').value;
  const payload={name:sourceName,source_name:sourceName,data:T,workspace:$('ws').value};
  if(LOADED.revision)payload.expected_revision=LOADED.revision;
  const s=await jpost('/api/template',payload);
  if(!s.ok)return;
  if(s.revision)LOADED.revision=s.revision;
  if(s.mtime)LOADED.mtime=s.mtime;
  LOADED.snap=snapT();
  const body={template:sourceName,role:name,workspace:$('ws').value};
  let j=await jpost('/api/launch',{...body,apply:true});
  if(j.ok){
    applied(j.switched?`已在会话内把 ${name} 换到 ${j.identity||j.command}(上下文保留)`
      :j.unchanged?`${name} 的终端已经是这个设置,没什么要改`:`已用新设置启动 ${name}:${j.command||''}`);
    return;
  }
  if(!j.needs_relaunch)return;                       // 在忙/被驱动中:错误已显示,等一会儿再点
  if(!confirm(UI.t(`${name}:${j.error}\n\n现在重启它的终端?(该角色已有的对话上下文会丢失;council 运行中不可用)`)))return;
  j=await jpost('/api/launch',{...body,relaunch:true});
  if(j.ok)applied(`已用新设置重启 ${name}:${j.command||''}`);
}
function applyRole(i){return applyTo(T.roles[i].name)}
function applyCoord(){return applyTo('_coordinator')}
async function pickWS(){
  const b=$('wspick');b.disabled=true;UI.text(b,'📁 选择中…(看屏幕上的系统对话框)');
  try{
    const j=await jpost('/api/pickdir',{title:UI.t('选择共同工作区(角色读写与最终产出所在的文件夹)')});
    if(j.path){$('ws').value=j.path;await loadRoles();}
    else if(j.note)UI.text($('err'),j.note);
  }finally{b.disabled=false;UI.text(b,'📁 选目录');}
}
$('wspick').onclick=pickWS;
async function openWS(kind){
  const path=kind==='ws'?$('ws').value:(kind==='run'?(FI&&FI.latest_run):(FI&&FI.notes));
  if(!path){UI.text($('err'),'还没有对应目录/文件');return}
  const j=await jpost('/api/openws',{workspace:$('ws').value,path});
  UI.text($('err'),j.note||j.error||'');
}
/* ---- 网页内查看产物正文(0.12.0,审查项 #2):点击文件名展开,再点收起 ---- */
let FILESSIG='',VIEWING='',FILE_VIEW_SEQ=0;
function paintFiles(files){
  const box=$('files');box.textContent='';
  if(!files.length){UI.text(box,'(工作区为空)');return;}
  files.forEach(f=>{
    const line=document.createElement('div');
    line.appendChild(document.createTextNode(`${f.mtime}  ${String(f.size).padStart(9)}  `));
    if(f.name.endsWith('/'))line.appendChild(document.createTextNode(f.name));
    else{const a=document.createElement('a');a.href='#';a.textContent=f.name;
      a.style.color='#7fb4ff';UI.attr(a,'title','在网页内查看正文(文本文件,最多显示 256 KB)');
      a.onclick=ev=>{ev.preventDefault();viewFile(f.name);};
      line.appendChild(a);}
    box.appendChild(line);
  });
}
async function viewFile(name){
  if(VIEWING===name){closeFileView();return;}
  const seq=++FILE_VIEW_SEQ,wsVal=$('ws').value||'';
  const j=await jget('/api/file?workspace='+encodeURIComponent(wsVal)
    +'&name='+encodeURIComponent(name));
  if(seq!==FILE_VIEW_SEQ||($('ws').value||'')!==wsVal)return;
  if(j.error){UI.text($('err'),j.error);return;}
  VIEWING=name;
  UI.text($('fileviewname'),j.binary
    ?`${name} · ${j.size} 字节 · 二进制文件,网页内不显示;请用上方「打开工作区」查看`
    :`${name} · ${j.size} 字节`+(j.truncated?' · 文件过大,只显示前 256 KB':''));
  const view=$('fileview');
  view.textContent=j.binary?'':j.text;
  view.style.display=j.binary?'none':'';
  $('fileviewbar').style.display='';
}
function closeFileView(){FILE_VIEW_SEQ++;VIEWING='';$('fileviewbar').style.display='none';$('fileview').style.display='none';}
function mv(i,d){collect();const j=i+d;if(j<0||j>=T.roles.length)return;
  [T.roles[i],T.roles[j]]=[T.roles[j],T.roles[i]];renderEditor();}
function rmRole(i){collect();
  const r=T.roles[i];if(!r)return;
  const refs=(T.flow||[]).map((f,idx)=>f.role===r.name?idx+1:0).filter(Boolean);
  if(refs.length){
    if(!confirm(UI.t(`角色 "${r.name}" 仍被发言剧本第 ${refs.join('、')} 条引用。删除后这些步骤会标为缺失（不会悄悄改派给其他角色），请随后修正。确认删除吗？`)))return;
  }
  T.roles.splice(i,1);renderEditor();}
function addRole(){collect();T.roles.push({name:'role'+(T.roles.length+1),cli:'claude',command:'',autonomy:'full',effort:'',
  visibility:'full',prompt:''});renderEditor();}
async function saveTpl(){
  if(TPL_LOADING){$('err').style.color='#ff8d79';UI.text($('err'),'模板正在加载中，请稍候再保存');return false;}
  collect();
  const sourceName=LOADED.name;
  if(!sourceName||sourceName!==$('tpl').value){
    $('err').style.color='#ff8d79';UI.text($('err'),'表单来源与当前所选模板不一致，请先重新载入后再保存');return false;}
  if(!LOADED.revision){
    $('err').style.color='#ff8d79';UI.text($('err'),'缺少模板版本信息，请先重新载入后再保存（拒绝无版本覆盖）');return false;}
  const rawDirty=isRawDirty();
  if(rawDirty){
    if(!confirm(UI.t('表单和 TOML 源码两边都有未保存的改动。\n\n点「确定」保存上方表单（TOML 源码草稿会保留，不会被覆盖，并标为旧版本）；\n点「取消」放弃本次保存，继续核对。')))return false;
  }
  const frozenSnap=snapT();
  const frozenData=JSON.parse(JSON.stringify(T));
  const wsVal=$('ws').value;
  const expectedRevision=LOADED.revision;
  const j=await jpost('/api/template',{name:sourceName,source_name:sourceName,
    expected_revision:expectedRevision,data:frozenData,workspace:wsVal});
  if(!j.ok){
    if(j._status===409){$('err').style.color='#e0b050';}
    return false;
  }
  const m=lsGet('cc_tpl_mem',{});delete m[sourceName];lsSet('cc_tpl_mem',m);
  if(j.workspace)$('ws').value=j.workspace;
  const editedDuringSave=(snapT()!==frozenSnap);
  LOADED.revision=j.revision||LOADED.revision;
  LOADED.mtime=j.mtime||LOADED.mtime;
  LOADED.tomlWs=j.workspace||wsVal;
  LOADED.tomlTask=frozenData.task||'';
  FORM_STALE=false;
  if(!editedDuringSave){
    LOADED.snap=frozenSnap;
    if(!rawDirty){await loadRaw(false);}
    else{RAW_STATE.stale=true;}
  }else if(rawDirty){
    RAW_STATE.stale=true;
  }
  await loadRoles();
  $('err').style.color='#7fd0b2';
  UI.text($('err'),rawDirty?'已保存 ✓（TOML 源码草稿已保留，未覆盖）':'已保存 ✓');
  setTimeout(()=>{if($('err').textContent===UI.t('已保存 ✓')){$('err').textContent='';$('err').style.color='';}},1500);
  return true;
}
function tomlName(v){v=(v||'').trim();return v&&!v.endsWith('.toml')?v+'.toml':v;}
async function renameTpl(){
  if(TPL_LOADING){UI.text($('err'),'模板正在加载中，请稍候');return;}
  if(hasAnyUnsaved()){
    $('err').style.color='#e0b050';
    UI.text($('err'),'有未保存的表单或源码草稿，请先保存或另存为新模板，再执行改名。');
    return;
  }
  if(LOADED.name!==$('tpl').value){UI.text($('err'),'模板来源不一致，请先重新载入');return;}
  const cur=LOADED.name||$('tpl').value,name=tomlName($('saveas').value);if(!name||name===cur)return;
  const payload={name:cur,new:name,with_revision:true};
  if(LOADED.revision)payload.expected_revision=LOADED.revision;
  const j=await jpost('/api/template_rename',payload);
  if(!j.ok||LOADED.name!==cur||$('tpl').value!==cur)return;
  // Rename moves the same bytes. Keep both editors, including edits made during the request.
  const option=Array.from($('tpl').options).find(o=>o.value===cur);
  if(option){option.value=name;option.textContent=name;}
  $('tpl').value=name;
  LOADED.name=name;LOADED.revision=j.revision||LOADED.revision;
  if(T)T.name=name;
  if(RAW_STATE.name===cur){RAW_STATE.name=name;RAW_STATE.revision=j.revision||RAW_STATE.revision;}
  lsSet('cc_last_tpl',name);
  $('saveas').value='';$('err').style.color='#7fd0b2';UI.text($('err'),'已改名为 '+name);
  setTimeout(()=>{if($('err').textContent===UI.t('已改名为 '+name))$('err').textContent='';},2500);
}
async function saveAs(){
  if(TPL_LOADING){UI.text($('err'),'模板正在加载中，请稍候');return;}
  collect();const name=tomlName($('saveas').value);if(!name)return;
  const body={name,save_as:true,source_name:LOADED.name||$('tpl').value,data:T,workspace:$('ws').value};
  let j=await jpost('/api/template',body);
  if(!j.ok&&j._status===409&&j.conflict==='exists'){
    if(!confirm(UI.t(`已存在同名模板 ${name}，确定覆盖它吗？`)))return;
    j=await jpost('/api/template',{...body,overwrite:true,expected_revision:j.current_revision});
  }
  if(j.ok){
    const keepRaw=isRawDirty();
    await refreshTplList(name);
    await loadTpl({keepRawDraft:keepRaw});
    if(keepRaw){RAW_STATE.stale=true;$('err').style.color='#e0b050';UI.text($('err'),`已另存为 ${name}（原 TOML 源码草稿已保留）`);}
  }
}
async function refreshTplList(sel){const s=await jget('/api/state?workspace=');
  $('tpl').innerHTML='';s.templates.forEach(t=>$('tpl').add(new Option(t,t)));
  if(sel)$('tpl').value=sel;}
async function loadTpl(opts={}){
  const t=$('tpl').value;
  const seq=++LOAD_SEQ;
  TPL_LOADING=true;
  try{
    const formP=jget('/api/template?name='+encodeURIComponent(t)+'&with_revision=1');
    const rawP=opts.keepRawDraft?Promise.resolve(null):jget('/api/template_raw?name='+encodeURIComponent(t)+'&with_revision=1');
    const [j,rj]=await Promise.all([formP,rawP]);
    if(seq!==LOAD_SEQ||$('tpl').value!==t)return false;
    if(j.error)throw new Error(j.error);
    if(!opts.keepRawDraft&&(!rj||rj.error||!j.revision||rj.revision!==j.revision)){
      throw new Error(rj?.error||'表单和源码版本不一致，已保留编辑内容，请重新载入模板');
    }
    T=j;
    FORM_STALE=false;
    const ws=(j.council&&j.council.workspace)||'';
    if(ws)$('ws').value=ws;
    $('task').value=j.task||'';
    const mem=(lsGet('cc_tpl_mem',{})[t])||{};
    if(mem.ws)$('ws').value=mem.ws;
    if(mem.task!==undefined)$('task').value=mem.task;
    renderEditor();
    if(!opts.keepRawDraft){
      $('rawtoml').value=rj.text;
      RAW_STATE={name:rj.name||t,mtime:rj.mtime||j.mtime||0,revision:rj.revision||j.revision||'',
        baselineText:rj.text,editVer:RAW_STATE.editVer+1,stale:false};
    }
    LOADED={name:j.name||t,mtime:j.mtime||0,revision:j.revision||'',tomlWs:ws,tomlTask:j.task||'',snap:snapT(),editVer:LOADED.editVer+1};
    await loadRoles(seq,t);
    if(seq!==LOAD_SEQ||$('tpl').value!==t)return false;
    lsSet('cc_last_tpl',t);
    return true;
  }catch(e){
    if(seq===LOAD_SEQ&&$('tpl').value===t){
      $('err').style.color='#ff8d79';
      UI.text($('err'),'模板读取失败，'+(e?.message||String(e)));
    }
    return false;
  }finally{
    if(seq===LOAD_SEQ)TPL_LOADING=false;
  }
}

/* ---------------- terminals ---------------- */
let roles=[];
function panel(r){
  const tag=r.planner?'<span class="co">起草本模板的 coordinator</span>':r.coordinator?'<span class="co">coordinator</span>':'';
  return `<div class="panel" data-role="${esc(r.name)}" data-session="${esc(r.session)}">
    <div class="phead"><i class="lane" id="l_${r.name}" title="状态"><span class="g idle"></span></i><span class="dot" id="d_${r.name}" hidden></span>
      <span class="nm">${esc(r.name)}</span>${tag}<span class="cli">${esc(r.cli)}</span>
      <span id="id_${r.name}" style="color:#e0b050;font-size:11px" title="实际在跑的 模型·effort(启动后从窗格横幅读)。启动前显示灰色「默认≈」=该 CLI 自己配置里的默认(留空 model/effort 时就跑它)。若两者不符=默认被更新、或会话在你改设置前启动的(到「角色与模型」点该角色的「应用到终端」)">${r.default?`<span style="color:#8a99a3">默认≈ ${esc(r.default)}</span>`:''}</span>
      <span class="sec" id="s_${r.name}"></span>
      <span class="cmd">$ ${esc(r.command)}</span>
      <span class="pz" id="p_${r.name}"></span>
      <button onclick="copyTerm('${esc(r.name)}')" title="复制这个终端当前可见的全部文本">📋 复制</button>
      ${r.planner?'':`<button onclick="launch('${esc(r.name)}')">启动此CLI</button>`}
      <button onclick="openTerm('${r.session}')">弹系统终端</button></div>
    <pre class="term" id="t_${r.name}" tabindex="0" title="点击后可直接用键盘操作(↑↓/Enter/Esc/字符)"
      oncompositionstart="imeOf(this).composing=true" oncompositionend="imeOf(this).composing=false" onblur="imeOf(this).composing=false"
      onkeydown="termKey(event,'${r.session}','${esc(r.name)}')">(未启动)</pre>
    <div class="xhost" id="x_${r.name}" style="display:none;height:420px;background:#0b0f12;padding:4px 0 4px 8px;box-sizing:border-box"></div>
    <details class="krow"><summary>救急输入(仅登录/权限弹窗时用;正常运行全自动,无需打字)</summary>
      <div class="kin"><input id="k_${r.name}"
        oninput="this.dataset.editVer=String((+this.dataset.editVer||0)+1)"
        oncompositionstart="imeOf(this).composing=true" oncompositionend="imeOf(this).composing=false" onblur="imeOf(this).composing=false"
        onkeydown="rescueKey(event,'${esc(r.name)}','${r.session}')">
      <button onclick="sendText('${esc(r.name)}','${r.session}')">发送⏎</button>
      ${['Enter','Escape','Up','Down','Tab','y','n','C-c'].map(k=>
        `<button onclick="sendKey('${r.session}','${k}')">${k}</button>`).join('')}</div></details>
  </div>`;
}
let ROLES_LOAD_SEQ=0;
function updatePanelMeta(card,r){
  if(!card||!card.querySelector)return;
  const cliEl=card.querySelector('.cli');if(cliEl)cliEl.textContent=r.cli;
  const cmdEl=card.querySelector('.cmd');if(cmdEl)cmdEl.textContent='$ '+r.command;
  const idEl=$('id_'+r.name);
  if(idEl&&(!idEl.textContent||idEl.textContent.startsWith(UI.t('默认≈')))){
    UI.html(idEl,r.default?`<span style="color:#8a99a3">默认≈ ${esc(r.default)}</span>`:'');
  }
}
async function loadRoles(tplSeq,targetTpl){
  const rSeq=++ROLES_LOAD_SEQ;
  const t=targetTpl||$('tpl').value, ws=encodeURIComponent($('ws').value||'');
  const j=await jget(`/api/roles?template=${encodeURIComponent(t)}&workspace=${ws}`);
  if(rSeq!==ROLES_LOAD_SEQ)return;
  if(tplSeq!==undefined&&(tplSeq!==LOAD_SEQ||$('tpl').value!==t))return;
  if(j.error){UI.text($('err'),j.error);return}
  const sameBinding=roles.length===j.length&&roles.length>0&&roles.every((old,idx)=>{
    const nw=j[idx];
    return old.name===nw.name&&old.session===nw.session&&$('k_'+old.name)&&$('t_'+old.name);
  });
  if(sameBinding){
    roles=j;
    roles.forEach(r=>{
      const pre=$('t_'+r.name);
      updatePanelMeta(pre&&pre.closest?pre.closest('.panel'):null,r);
    });
    upgradeTerms();
    return;
  }
  const keepSessions=new Set(j.map(r=>r.session));
  Object.keys(XTERMS).forEach(s=>{if(!keepSessions.has(s))teardownTerm(s);});
  Object.keys(ENDED_SCREENS).forEach(s=>{if(!keepSessions.has(s))delete ENDED_SCREENS[s];});
  const container=$('terms');
  const existingPanels=new Map();
  if(container&&container.querySelectorAll){
    container.querySelectorAll(':scope > .panel').forEach(p=>{
      const k=(p.dataset&&p.dataset.role)+'\0'+(p.dataset&&p.dataset.session);
      if(p.dataset&&p.dataset.role&&p.dataset.session)existingPanels.set(k,p);
    });
  }
  roles=j;
  if(existingPanels.size>0&&typeof document.createElement==='function'&&container.appendChild){
    const wantKeys=new Set(j.map(r=>r.name+'\0'+r.session));
    existingPanels.forEach((p,k)=>{if(!wantKeys.has(k)&&p.remove)p.remove();});
    j.forEach(r=>{
      const k=r.name+'\0'+r.session;
      let node=existingPanels.get(k);
      if(node){
        updatePanelMeta(node,r);
        container.appendChild(node);
      }else{
        const tmp=document.createElement('div');
        UI.html(tmp,panel(r));
        node=tmp.firstElementChild;
        if(node)container.appendChild(node);
      }
    });
  }else{
    resetXterms();
    UI.html(container,roles.map(panel).join(''));
  }
  upgradeTerms();
}
const IME_STATE=new WeakMap();
function imeOf(el){
  if(!el||typeof el!=='object')return {composing:false};
  let st=IME_STATE.get(el);
  if(!st){st={composing:false};IME_STATE.set(el,st);}
  return st;
}
function isImeEvent(ev,el){
  if(!ev)return false;
  const st=imeOf(el||ev.target);
  return !!(ev.isComposing||ev.keyCode===229||ev.which===229||st.composing);
}
let RESCUE_SEND_SEQ=0;
function rescueKey(ev,name,session){
  const el=$('k_'+name)||ev.target;
  if(isImeEvent(ev,el))return;
  if(ev.key==='Enter'){
    if(ev.preventDefault)ev.preventDefault();
    sendText(name,session);
  }
}
const INPUT_SOURCE='web-'+Date.now()+'-'+Math.random().toString(36).slice(2,8);
const PANE_INPUT_QUEUES={};
function getPaneQueue(session,instId){
  let q=PANE_INPUT_QUEUES[session];
  const id=instId||0;
  if(!q){q={queue:[],running:false,paused:false,applied:{},epoch:0,instId:id};PANE_INPUT_QUEUES[session]=q;}
  else if(id&&q.instId&&q.instId!==id){
    clearPaneQueue(session,q.instId,'终端会话已更换');
    q.instId=id;
  }else if(id&&!q.instId){
    q.instId=id;
  }
  return q;
}
function clearPaneQueue(session,instId,reason){
  const q=PANE_INPUT_QUEUES[session];
  if(!q)return;
  if(instId&&q.instId&&q.instId!==instId)return;
  const dropped=q.queue.length;
  for(const item of q.queue.splice(0))item.resolve({ok:false,paused:true,error:'终端会话已更换，输入未发送'});
  q.paused=false;
  q.epoch++;
  q.applied={};
  q.instId=0;
  if(dropped&&reason){
    const r=roles.find(x=>x.session===session);
    if(r)note(r.name,`⚠ ${reason}，已取消未发出的 ${dropped} 项输入，请核对真实终端`);
  }
}
function enqueuePaneInput(session,name,payload,opts={}){
  const xt=XTERMS[session];
  const instId=opts.instId??(xt&&xt.instId)??0;
  const q=getPaneQueue(session,instId);
  if(q.paused&&!q.running&&q.queue.length===0){
    q.paused=false;
  }
  const canCoalesce=!opts.noCoalesce&&!payload.key&&!payload.enter&&typeof payload.text==='string'&&payload.text.length>0&&payload.text.length<=64;
  if(canCoalesce&&q.queue.length>0){
    const last=q.queue[q.queue.length-1];
    if(!last.noCoalesce&&!last.payload.key&&!last.payload.enter&&typeof last.payload.text==='string'
       &&last.instId===instId&&(last.payload.text.length+payload.text.length)<=64){
      last.payload.text+=payload.text;
      return last.promise;
    }
  }
  let resolveFn;
  const promise=new Promise(res=>{resolveFn=res;});
  q.queue.push({payload:{...payload},name,instId,noCoalesce:!!opts.noCoalesce,resolve:resolveFn,promise});
  if(!q.running)drainPaneQueue(session);
  return promise;
}
async function drainPaneQueue(session){
  const q=PANE_INPUT_QUEUES[session];
  if(!q||q.running)return;
  q.running=true;
  try{
    while(q.queue.length>0&&!q.paused){
      const item=q.queue.shift();
      if(item.instId&&q.instId&&item.instId!==q.instId){
        item.resolve({ok:false,error:'终端会话已更换，输入未发送'});
        continue;
      }
      const epoch=q.epoch,instKey=String(item.instId||0)+(epoch?':e'+epoch:'');
      const seq=(q.applied[instKey]||0)+1;
      const body={...item.payload,input_source:INPUT_SOURCE,input_seq:seq,
        pane_instance:instKey};
      if($('ws')&&$('ws').value)body.workspace=$('ws').value;
      let j=null;
      try{
        j=await jpost('/api/keys',body);
      }catch(e){
        j={ok:false,error:'网络或超时错误，送达状态未知'};
      }
      // A response from a previous connection can't acknowledge or pause its replacement.
      if(epoch!==q.epoch){item.resolve({ok:false,error:'终端连接已更换，请核对终端'});continue;}
      const failed=!j||!j.ok||(j._status&&j._status>=400);
      if(failed){
        if(j&&['out_of_order','duplicate_seq'].includes(j.code)&&Number.isSafeInteger(j.applied_seq)&&j.applied_seq>=0)
          q.applied[instKey]=j.applied_seq;
        q.paused=true;
        const dropped=q.queue.length;
        while(q.queue.length){
          const rest=q.queue.shift();
          rest.resolve({ok:false,paused:true,error:'前序输入失败，后续输入已暂停'});
        }
        const errMsg=(j&&j.error)||'送达状态未知';
        if(item.name){
          note(item.name,`🔒 ${errMsg}${dropped?`（已暂停后续 ${dropped} 项输入含回车，请核对真实终端）`:'（请核对真实终端）'}`);
        }
        item.resolve(j||{ok:false,error:errMsg});
        break;
      }
      q.applied[instKey]=Number.isSafeInteger(j.applied_seq)&&j.applied_seq>=seq?j.applied_seq:seq;
      item.resolve(j);
    }
  }finally{
    q.running=false;
  }
}
async function launch(name){await jpost('/api/launch',{template:$('tpl').value,role:name,workspace:$('ws').value});}
async function sendText(name,session){
  const el=$('k_'+name);if(!el||!el.value)return;
  const text=el.value;
  const ver=el.dataset.editVer||'0';
  const seq=++RESCUE_SEND_SEQ;
  el.dataset.lastSendSeq=String(seq);
  const j=await enqueuePaneInput(session,name,{session,text,enter:true},{noCoalesce:true});
  if(j&&j.ok&&$('k_'+name)===el&&el.value===text&&(el.dataset.editVer||'0')===ver&&el.dataset.lastSendSeq===String(seq)){
    el.value='';
    el.dataset.editVer=String((+ver||0)+1);
  }
}
async function sendKey(session,k){
  const r=roles.find(x=>x.session===session);
  const name=r?r.name:'';
  if(k==='y'||k==='n') await enqueuePaneInput(session,name,{session,text:k,enter:false},{noCoalesce:true});
  else await enqueuePaneInput(session,name,{session,key:k},{noCoalesce:true});}
const KMAP={ArrowUp:'Up',ArrowDown:'Down',ArrowLeft:'Left',ArrowRight:'Right',
  Enter:'Enter',Escape:'Escape',Tab:'Tab',Backspace:'BSpace'};
async function termKey(ev,session,name){     // 点击镜像获得焦点后,键盘直接透传真实 pane
  const el=$('t_'+name)||ev.target;
  if(isImeEvent(ev,el))return;               // C07: 输入法组合期绝不拦截或发键
  if(ev.metaKey)return;                      // 放过 Cmd-C 复制等浏览器快捷键
  ev.preventDefault();
  let body=null;
  if(ev.ctrlKey){if(ev.key.toLowerCase()==='c')body={session,key:'C-c'};else return;}
  else{const k=KMAP[ev.key];
    if(k)body={session,key:k};
    else if(ev.key===' ')body={session,key:'Space'};
    else if(ev.key.length===1)body={session,text:ev.key,enter:false};
    else return;}
  await enqueuePaneInput(session,name,body,{noCoalesce:!!body.key});
}
/* ---------------- xterm 实时终端(0.13.0) ----------------
   显示:PTY attach(只读不写)经 SSE 推流(/api/term/stream);输入:与 termKey 同一映射、
   同一条 /api/keys 护栏,服务器端锁定语义完全一致。流起不来(会话未启动/网络断/老部署)
   自动回退原轮询镜像,两条显示路径可随时互切。方案评估见 docs/ROADMAP.md。 */
let XTERMS={},XTERM_READY=false;
(function(){
  if(location.search.indexOf('noxterm')!==-1)return;   // 测试/排障钩子:强制走轮询镜像路径
  const load=(src,ok)=>{const s=document.createElement('script');s.src=src;
    s.onload=ok;s.onerror=()=>{};document.head.appendChild(s);};
  load('/vendor/xterm.js',()=>load('/vendor/addon-fit.js',()=>{XTERM_READY=true;upgradeTerms();}));
})();
function xtermInput(session,name,d,instId){
  let body=null;
  if(d==='\r')body={session,key:'Enter'};
  else if(d==='\x1b')body={session,key:'Escape'};
  else if(d==='\t')body={session,key:'Tab'};
  else if(d==='\x7f')body={session,key:'BSpace'};
  else if(d==='\x03')body={session,key:'C-c'};
  else if(d==='\x1b[A')body={session,key:'Up'};
  else if(d==='\x1b[B')body={session,key:'Down'};
  else if(d==='\x1b[C')body={session,key:'Right'};
  else if(d==='\x1b[D')body={session,key:'Left'};
  else if(d.charCodeAt(0)===0x1b)return;             // 其它转义序列一律不转发:xterm 对窗格里 CLI 发出的终端查询
                                                     // (DA/DSR/OSC 10/11 颜色)会自动作答,页面一打开就把 "[?1;2c"
                                                     // "]11;rgb:…\" 当文字 POST 给全部 6 个终端(2026-10-05 实测每次开页 24 条;
                                                     // run 在跑时被服务器 409 挡住,没在跑时按代码会照发——窗格日志里尚未见到
                                                     // 实际进入的记录)。Home/F 键等本来也不支持。
  else{const t=d.replace(/[\x00-\x1f\x7f]/g,'');   // 剥掉全部控制符(含 \r\n):粘贴的多行
    if(t)body={session,text:t,enter:false};}        // 不会变成逐行回车执行,与单行输入框同语义
  if(!body)return;
  enqueuePaneInput(session,name,body,{instId,noCoalesce:!!body.key});
}
/* 字体参数唯一定义(0.13.3):探针与 Terminal 共用,改一处即全改,不会两处漂移 */
const XT_FONT_SIZE=11, XT_FONT_FAMILY='ui-monospace,Menlo,monospace';
let CHARW11=0;
function measureCharW(){                    // 等宽字体的单字符宽度(探针实测,不猜)
  if(CHARW11)return CHARW11;
  const p=document.createElement('span');
  p.style.cssText=`position:absolute;visibility:hidden;white-space:pre;font:${XT_FONT_SIZE}px ${XT_FONT_FAMILY}`;
  p.textContent='0'.repeat(100);document.body.appendChild(p);
  CHARW11=p.getBoundingClientRect().width/100||6.62;p.remove();
  return CHARW11;
}
function adaptXterm(host,term,cols,rows){
  /* 渲染层自适应(0.13.2,复审):pane 几何固定(engine T14 屏幕识别依赖,不动),渲染层
     完全跟随容器——整屏按可用宽度等比缩放(CSS transform,纯视觉;终端行列不变、
     选区坐标由浏览器换算),宿主高度=行数×实测行高×缩放。任何面板宽度下整屏都完整
     可见,永不裁边。窄网格是"瞥一眼"视图,细读用「专注」/选中面板(双倍宽)或
     浏览器缩放。 */
  const avail=(host.clientWidth||(host.parentElement&&host.parentElement.clientWidth)||800)-10;
  const naturalW=cols*measureCharW();
  const s=Math.min(1,avail/naturalW)*VIEW_ZOOM;   // VIEW_ZOOM:用户手动缩放(0.14.0)
  const inner=host.querySelector('.xterm');
  if(inner){inner.style.transformOrigin='0 0';
    inner.style.transform=Math.abs(s-1)<0.001?'':`scale(${s})`;}
  // 手动放大超过可用宽时,宿主出横向滚动条,而不是静默裁掉右侧
  host.style.overflowX=naturalW*s>avail+2?'auto':'';
  fitXtermHost(host,term,rows,s);
}
function fitXtermHost(host,term,rows,scale){
  // 宿主高度必须装下缩放后的全部行;写死高度会裁掉全屏界面底部(prompt 所在行)(0.13.1)。
  // 行高在字体就绪后才能测准,所以调用点都异步量一次。
  const apply=()=>{
    const rowEl=host.querySelector('.xterm-rows > div');
    const rh=rowEl&&rowEl.offsetHeight;
    if(rh)host.style.height=(rows*rh*(scale||1)+10)+'px';
  };
  requestAnimationFrame(()=>setTimeout(apply,50));
}
/* ---- 视图布局与缩放(0.14.0) ----
   布局:自动(默认,断点自适应)/两列/单列(单列下终端接近全尺寸,细读最舒服);
   缩放:50%–150% 手动倍率(放大超宽时宿主出横向滚动条,不裁切)。
   两者都存 localStorage,刷新/重开页面保留。新旧两界面共用(#terms 同一 DOM)。 */
let VIEW_LAYOUT=localStorage.getItem('cc_layout')||'auto';
let VIEW_ZOOM=Math.min(1.5,Math.max(0.5,parseFloat(localStorage.getItem('cc_zoom')||'1')||1));
function refitAll(){Object.keys(XTERMS).forEach(s=>{const xt=XTERMS[s];
  const r=roles.find(x=>x.session===s),host=r&&$('x_'+r.name);
  if(host&&(xt.cols||xt.live))adaptXterm(host,xt.term,xt.cols||xt.term.cols,xt.rows||xt.term.rows);});}
function applyView(){
  const t=$('terms');if(!t)return;
  t.classList.toggle('layout-1col',VIEW_LAYOUT==='1col');
  t.classList.toggle('layout-2col',VIEW_LAYOUT==='2col');
  localStorage.setItem('cc_layout',VIEW_LAYOUT);
  localStorage.setItem('cc_zoom',String(VIEW_ZOOM));
  ['auto','2col','1col'].forEach(m=>{const b=$('vl_'+m);if(b)b.classList.toggle('on',VIEW_LAYOUT===m);});
  const z=$('vzoom');if(z)z.textContent=Math.round(VIEW_ZOOM*100)+'%';
  refitAll();   // 布局改变宽度→ResizeObserver 也会补一枪;缩放不改宽度,必须手动 refit
}
function viewControls(){
  const terms=$('terms');if(!terms||$('viewbar'))return;
  const bar=document.createElement('div');bar.id='viewbar';
  UI.html(bar,`<span>视图</span>
    <button id="vl_auto" title="按窗口宽度自动分 1–3 列">自动</button><button id="vl_2col" title="固定两列并排">两列</button><button id="vl_1col" title="从上到下单列,终端接近全尺寸">单列</button>
    <span style="margin-left:12px">缩放</span>
    <button id="vz_out" title="缩小 10%">A−</button><span id="vzoom" style="min-width:40px;text-align:center">100%</span><button id="vz_in" title="放大 10%(超过面板宽度会出横向滚动条,不裁切)">A+</button>
    <button id="vz_reset" title="布局与缩放都恢复默认">复位</button>`);
  terms.parentElement.insertBefore(bar,terms);
  $('vl_auto').onclick=()=>{VIEW_LAYOUT='auto';applyView()};
  $('vl_2col').onclick=()=>{VIEW_LAYOUT='2col';applyView()};
  $('vl_1col').onclick=()=>{VIEW_LAYOUT='1col';applyView()};
  $('vz_out').onclick=()=>{VIEW_ZOOM=Math.max(0.5,+(VIEW_ZOOM-0.1).toFixed(2));applyView()};
  $('vz_in').onclick=()=>{VIEW_ZOOM=Math.min(1.5,+(VIEW_ZOOM+0.1).toFixed(2));applyView()};
  $('vz_reset').onclick=()=>{VIEW_ZOOM=1;VIEW_LAYOUT='auto';applyView()};
  applyView();
}
// 浏览器对同一主机最多 6 条并发连接(HTTP/1.1):6 个终端全开实时流(每个一条 SSE)会把 /api/state 等轮询饿死——
// 2026-10-05 真服务实测:xterm 全开时 30 秒内 /api/state 只成功 1 次,页面显示"进度已 30 秒没更新";关掉 xterm 则 12 次。
// 所以实时流最多 MAX_LIVE 条:正在执行的角色优先,其余按顺序;没拿到名额的面板走每秒一次的轮询镜像。
const MAX_LIVE=3;
const ENDED_MAX_CHARS=200000,ENDED_MAX_LINES=2000;
let TERM_INST_SEQ=0;
const ENDED_SCREENS={},DRAINING_TERMS={},TERM_POLL_SEQ={};
function liveCount(){return Object.keys(XTERMS).length;}
function clearEndedScreens(){Object.keys(ENDED_SCREENS).forEach(s=>delete ENDED_SCREENS[s]);}
function extractXtermText(term){
  const buf=term&&term.buffer&&term.buffer.active;
  if(!buf)return {text:'',lines:0,truncated:false};
  const out=[];
  for(let i=0;i<buf.length;i++){const l=buf.getLine(i);out.push(l?l.translateToString(true):'');}
  let t=out.join('\n').replace(/[ \t]+$/gm,'').replace(/\n{3,}/g,'\n\n').trim();
  let arr=t?t.split('\n'):[];
  let truncated=false;
  if(arr.length>ENDED_MAX_LINES){arr=arr.slice(-ENDED_MAX_LINES);t=arr.join('\n');truncated=true;}
  if(t.length>ENDED_MAX_CHARS){t=t.slice(-ENDED_MAX_CHARS);arr=t.split('\n');truncated=true;}
  return {text:t,lines:arr.length,truncated};
}
function showEndedSnapshot(r,snap,msg){
  const host=$('x_'+r.name),pre=$('t_'+r.name);
  if(host){host.style.display='none';}
  if(pre){
    pre.style.display='';
    pre.dataset.endedSnapshot='1';
    if(!selInside(pre)){
      const stick=pre.scrollTop+pre.clientHeight>=pre.scrollHeight-8;
      if(snap.text)pre.textContent=snap.text;else UI.text(pre,'(无输出)');
      if(stick)pre.scrollTop=pre.scrollHeight;
    }
  }
  note(r.name,msg);
}
function handleTermExit(r,xt){
  if(XTERMS[r.session]!==xt)return;
  xt.live=false;xt.exited=true;xt.inputDisabled=true;
  delete XTERMS[r.session];
  if(xt.es){try{xt.es.close();}catch(e){}xt.es=null;}
  if(xt.ro){try{xt.ro.disconnect();}catch(e){}xt.ro=null;}
  if(typeof clearPaneQueue==='function')clearPaneQueue(r.session,xt.instId,'实时流已断开');
  DRAINING_TERMS[r.session]=xt;
  const now=Date.now();
  const snap0=extractXtermText(xt.term);
  ENDED_SCREENS[r.session]={role:r.name,session:r.session,instId:xt.instId,...snap0,endedAt:now,state:'checking'};
  showEndedSnapshot(r,ENDED_SCREENS[r.session],'⛔ 连接已断，正在确认会话状态…');
  const finish=()=>{
    const snap=extractXtermText(xt.term);
    if(DRAINING_TERMS[r.session]===xt)delete DRAINING_TERMS[r.session];
    try{xt.term.dispose();}catch(e){}
    if(!XTERMS[r.session]){
      const host=$('x_'+r.name);if(host){host.style.display='none';host.innerHTML='';}
      const cur=ENDED_SCREENS[r.session];
      if(cur&&cur.instId===xt.instId){
        Object.assign(cur,snap);
        const msg=cur.state==='ended'
          ?`⛔ 会话已结束 · 末屏只读快照 (${new Date(cur.endedAt).toLocaleTimeString('en-GB')}${cur.truncated?' · 已截断':''})`
          :'⛔ 连接已断，正在确认会话状态…';
        showEndedSnapshot(r,cur,msg);
      }
    }
  };
  try{xt.term.write('',finish);}catch(e){finish();}
}
// 正在执行的角色:并行组里不止一个(服务器的 running 列表),平时就是 PROG.role
function isRunning(name){return !!PROG&&(PROG.role===name||(PROG.running||[]).some(x=>x.role===name));}
function wantLive(r){const order=[...roles].sort((a,b)=>isRunning(b.name)-isRunning(a.name));
  return order.slice(0,MAX_LIVE).some(x=>x.session===r.session);}
function upgradeTerm(r){
  if(!XTERM_READY||XTERMS[r.session])return;
  const host=$('x_'+r.name),pre=$('t_'+r.name);
  if(!host||!pre)return;
  if(!wantLive(r))return;                       // 没拿到实时流名额:留在轮询镜像(tickTerms 会标明)
  if(liveCount()>=MAX_LIVE){const v=roles.find(x=>XTERMS[x.session]&&!wantLive(x));if(!v)return;teardownTerm(v.session);}
  const instId=++TERM_INST_SEQ;
  const term=new Terminal({scrollback:2000,fontSize:XT_FONT_SIZE,
    fontFamily:XT_FONT_FAMILY,
    theme:{background:'#0b0f12',foreground:'#c9d4dc'}});
  const xt={term,es:null,live:false,exited:false,inputDisabled:false,instId,cols:0,rows:0,ro:null,role:r.name,session:r.session};
  XTERMS[r.session]=xt;
  term.open(host);
  term.onData(d=>{if(XTERMS[r.session]!==xt||xt.instId!==instId||xt.inputDisabled||xt.exited)return;xtermInput(r.session,r.name,d,instId);});
  term.attachCustomKeyEventHandler(ev=>!(ev.metaKey||(ev.ctrlKey&&ev.shiftKey))); // Cmd/Ctrl+Shift 留给浏览器
  // meta 失败时 xt.cols=0,用 xt.live 兜底:首帧后容器尺寸变化仍按 term 当前行列重排(0.13.3)
  xt.ro=new ResizeObserver(()=>{if(XTERMS[r.session]===xt&&(xt.cols||xt.live))adaptXterm(host,term,xt.cols||term.cols,xt.rows||term.rows);});
  xt.ro.observe(host);                       // 容器变宽变窄(专注/窗口/侧栏)即时重排
  // 字体就绪后行高可能变化:复测一次,替代对 setTimeout(50) 时机的单点依赖(0.13.3)
  if(document.fonts&&document.fonts.ready)
    document.fonts.ready.then(()=>{if(XTERMS[r.session]===xt&&(xt.cols||xt.live))
      adaptXterm(host,term,xt.cols||term.cols,xt.rows||term.rows);});
  const es=new EventSource('/api/term/stream?session='+encodeURIComponent(r.session));
  xt.es=es;
  es.addEventListener('meta',ev=>{if(XTERMS[r.session]!==xt||xt.instId!==instId)return;try{const m=JSON.parse(ev.data);
    xt.cols=m.cols;xt.rows=m.rows;term.resize(m.cols,m.rows);
    adaptXterm(host,term,m.cols,m.rows);}catch(e){}});
  es.onmessage=ev=>{
    if(XTERMS[r.session]!==xt||xt.instId!==instId)return;
    if(!xt.live){xt.live=true;delete ENDED_SCREENS[r.session];if(pre.dataset)delete pre.dataset.endedSnapshot;
      pre.style.display='none';host.style.display='';note(r.name,'⚡ 实时');
      try{adaptXterm(host,term,xt.cols||term.cols,xt.rows||term.rows);}catch(e){}}
    term.write(Uint8Array.from(atob(ev.data),c=>c.charCodeAt(0)));};
  es.addEventListener('exit',()=>{if(XTERMS[r.session]!==xt||xt.instId!==instId)return;handleTermExit(r,xt);});
  es.onerror=()=>{if(XTERMS[r.session]!==xt||xt.instId!==instId)return;
    if(es.readyState===EventSource.CLOSED||!xt.live){
      if(xt.live)handleTermExit(r,xt); else teardownTerm(r.session);
    }};
}
function teardownTerm(session){
  const xt=XTERMS[session];if(!xt)return;
  xt.live=false;xt.exited=true;xt.inputDisabled=true;
  delete XTERMS[session];
  if(xt.es)xt.es.close();
  if(xt.ro)xt.ro.disconnect();
  if(typeof clearPaneQueue==='function')clearPaneQueue(session,xt.instId,'终端连接已重置');
  xt.term.dispose();
  roles.forEach(r=>{if(r.session===session){          // 回退轮询镜像:宿主藏起,pre 交还 tickTerms
    const host=$('x_'+r.name),pre=$('t_'+r.name);
    if(host){host.style.display='none';host.innerHTML='';}
    if(pre)pre.style.display='';note(r.name,'');}});
}
function resetXterms(){Object.keys(XTERMS).forEach(teardownTerm);clearEndedScreens();}
function upgradeTerms(){roles.forEach(upgradeTerm);}
function selInside(el){const s=window.getSelection();
  return !!(s&&!s.isCollapsed&&s.rangeCount&&el.contains(s.getRangeAt(0).commonAncestorContainer));}
function note(name,msg){const p=$('p_'+name);if(p)UI.text(p,msg);}
async function copyTextFallback(text,el){
  try{
    if(navigator.clipboard&&navigator.clipboard.writeText){
      await navigator.clipboard.writeText(text);
      return true;
    }
  }catch(e){}
  try{
    if(typeof document.createElement==='function'&&document.body&&document.execCommand){
      const ta=document.createElement('textarea');ta.value=text;ta.style.cssText='position:fixed;opacity:0';
      document.body.appendChild(ta);ta.select();const ok=document.execCommand('copy');ta.remove();
      if(ok)return true;
    }
  }catch(e){}
  if(el&&typeof document.createRange==='function'){
    try{
      const rg=document.createRange();rg.selectNodeContents(el);
      const sel=window.getSelection();sel.removeAllRanges();sel.addRange(rg);
    }catch(e){}
  }
  return false;
}
async function copyTerm(name){
  const r=roles.find(x=>x.name===name),xt=r&&XTERMS[r.session];
  if(xt&&xt.live){                              // 实时模式:从 xterm 缓冲区取文本
    const t=extractXtermText(xt.term).text;
    const ok=await copyTextFallback(t,null);
    if(ok){note(name,`✓ 已复制 ${t?t.split('\n').length:0} 行`);setTimeout(()=>note(name,''),2500);}
    else note(name,'复制被拒:请直接在终端里选中后 Cmd+C / Ctrl+C');
    return;
  }
  const draining=r&&DRAINING_TERMS[r.session];
  const ended=r&&ENDED_SCREENS[r.session];
  if(draining||ended){
    const t=draining?extractXtermText(draining.term).text:ended.text;
    const ok=await copyTextFallback(t,$('t_'+name));
    if(ok){note(name,`✓ 已复制末屏 ${t?t.split('\n').length:0} 行`);setTimeout(()=>note(name,''),2500);}
    else note(name,'已全选 → 按 Cmd+C / Ctrl+C(刷新已暂停)');
    return;
  }
  const el=$('t_'+name);if(!el)return;
  // 取渲染后的纯文本(不含 ANSI),并去掉 tmux 给窗格右侧补的填充空白
  const txt=el.innerText.replace(/[ \t]+$/gm,'').replace(/\n{3,}/g,'\n\n').trim();
  const ok=await copyTextFallback(txt,el);
  if(ok){note(name,`✓ 已复制 ${txt?txt.split('\n').length:0} 行`);setTimeout(()=>note(name,''),2500);}
  else note(name,'已全选 → 按 Cmd+C / Ctrl+C(刷新已暂停)');
}
// done = CLI 自己报告这一轮停了;停了 ≠ 做完 ≠ 成功(它可能在等后台任务,也可能是报错收场),所以不说"已完成"
const ST_LABEL={working:'正在干活',waiting:'要你处理',done:'本轮已停',idle:'空闲',unverifiable:'没有新消息',dead:'未启动'};
let AGENTS={};
function ago(t){const s=Math.max(0,Math.floor(Date.now()/1000-t));
  return s<60?s+'秒':s<3600?Math.floor(s/60)+'分':s<86400?Math.floor(s/3600)+'小时':Math.floor(s/86400)+'天';}
function focusRole(name){             // 跳到这个角色的终端面板(工作台里先切到终端页)
  const nav=document.querySelector('[data-studio-page="workbench"]');if(nav&&!nav.classList.contains('active'))nav.click();
  const el=$('t_'+name)||$('x_'+name),panel=el&&el.closest('.panel');
  if(!panel)return;
  panel.scrollIntoView({block:'center',behavior:'smooth'});
  // 实时终端显示时键盘进的是 xterm 内部的 textarea(term.focus() 聚焦的就是它);容器 div 没有
  // tabindex,focus() 无效,焦点会留在刚点的链接上(2026-09-30 Mac 实测)。preventScroll:别打断上面的平滑居中
  const x=$('x_'+name),live=x&&x.style.display!=='none';
  (live?(x.querySelector('textarea.xterm-helper-textarea')||x):el).focus({preventScroll:true});}
async function tickAgents(){
  if(!$('tpl').value)return;                  // 页面刚打开、模板下拉还没填好:别拿空模板名去问(会 400)
  const j=await jget('/api/agents?template='+encodeURIComponent($('tpl').value)
                     +'&workspace='+encodeURIComponent($('ws').value||''));
  if(!j||!j.agents)return;
  AGENTS={};j.agents.forEach(a=>AGENTS[a.name]=a);
  for(const a of j.agents){
    const lane=$('l_'+a.name);if(lane)
      {lane.innerHTML=`<span class="g ${a.state}"></span>`;
       UI.attr(lane,'title',`${ST_LABEL[a.state]||a.state} · ${ago(a.since)}前起 · 依据:${a.source}`);}
    const sec=$('s_'+a.name);
    if(sec){   // 次要行按优先级:没消息 > 正在用的工具 > 它最后说的话 > 状态词
      const tool=(a.state==='working'||a.state==='waiting')&&a.tool;
      const status=a.state==='unverifiable'?`${ago(a.since)}没有新消息`:tool||a.last||ST_LABEL[a.state]||'';
      if(a.state!=='unverifiable'&&!tool&&a.last){
        // The last terminal line belongs to the session, even when it matches a UI label.
        sec.textContent=a.last;sec.title=a.last;
      }else{UI.text(sec,status);UI.attr(sec,'title',status);}}
    const panel=lane&&lane.closest('.panel');
    if(panel){panel.dataset.state=a.state;
      if(isRunning(a.name))panel.setAttribute('data-active','');else panel.removeAttribute('data-active');}
  }
  const c=j.counts||{},bits=[];
  const wt=j.agents.filter(a=>a.state==='waiting');
  if(wt.length)bits.push(`<span style="color:var(--attention)">⚠ 要你处理:`+wt.map(a=>
    `<a href="#" onclick="focusRole('${esc(a.name)}');return false" title="点这里跳到它的终端">${esc(a.name)}</a>`
    +(a.last?`(屏幕上:${esc(a.last.slice(0,70))})`:'')).join('、')+'</span>');
  if(c.working)bits.push(`<span style="color:#e0b050">● ${c.working} 在干活</span>`);
  if(c.done)bits.push(`<span style="color:#37c98b">✓ ${c.done} 已完成</span>`);
  if(c.unverifiable)bits.push(`<span style="color:#e0a24a">◌ ${c.unverifiable} 没消息</span>`);
  if(c.idle)bits.push(`<span>· ${c.idle} 空闲</span>`);
  if(c.dead)bits.push(`<span style="color:#8a99a3">○ ${c.dead} 未启动</span>`);
  const el=$('counts');if(el)UI.html(el,bits.join('　'));
}
async function tickTerms(){
  if(PROG_AT&&Date.now()-PROG_AT>=10000){       // 进度过时:撤掉剧本高亮,进度条说实话
    (T.flow||[]).forEach((f,i)=>{const c=$('fc'+i),g=$('fn'+i);if(c)c.removeAttribute('aria-current');if(g)g.innerHTML='#'+(i+1);});
    const t=$('progbar');if(t){t.style.display='';
      UI.text(t,`⚠ 进度已 ${Math.round((Date.now()-PROG_AT)/1000)} 秒没更新(与服务器失联,或标签页被浏览器冻结)—— 正在重试`);}}
  for(const r of roles){
    const pSeq=(TERM_POLL_SEQ[r.session]||0)+1;
    TERM_POLL_SEQ[r.session]=pSeq;
    const j=await jget('/api/term?session='+r.session);
    if(TERM_POLL_SEQ[r.session]!==pSeq)continue;
    const d=$('d_'+r.name);if(!d)continue;
    d.className='dot'+(j.alive?' live':'');
    const card=d.closest('.panel');           // 该角色的终端面板(见 panel())
    // 三态:等人(红,最要紧——run 停着等你)> 正在执行(琥珀) > 其它(无)
    // 进度超过 10 秒没更新(标签页被浏览器冻结/节流、与服务器失联)就不再标"正在执行":宁可不标,
    // 也不能把过时的角色当成现在(2026-09-30:validator 已跑 17 分钟,页面还挂着「lead 正在执行 2分」)
    const fresh=Date.now()-PROG_AT<10000;
    if(card){const wait=fresh&&!!(PROG&&(PROG.waiting_all||[PROG.waiting]).includes(r.name));
      const act=fresh&&!wait&&isRunning(r.name);
      const col=wait?'#d9534f':'#e0b050';
      card.style.outline=(act||wait)?('2px solid '+col):'';
      card.style.boxShadow=(act||wait)?('0 0 14px '+(wait?'rgba(217,83,79,.30)':'rgba(224,176,80,.22)')):'';
      let b=card.querySelector('.runbadge');
      if((act||wait)&&!b){b=document.createElement('span');b.className='runbadge';
        b.style.cssText='margin-left:6px;padding:1px 6px;border-radius:9px;background:#e0b050;color:#141a1f;font-size:11px;font-weight:700';
        card.querySelector('.phead').insertBefore(b, card.querySelector('.cmd'));}
      if(b){b.style.background=wait?'#d9534f':'#e0b050';b.style.color=wait?'#fff':'#141a1f';
        UI.text(b,wait?'⏸ 等你处理'
          :(act?('▶ 正在执行'+(PROG.elapsed!=null?' '+Math.floor(PROG.elapsed/60)+'分':'')):''));}
      if(b&&!act&&!wait)b.remove();}
    const idel=$('id_'+r.name);
    if(idel&&j.identity)idel.textContent='▶ '+j.identity;   // 实际在跑的模型;覆盖灰色「默认≈」
    if(j.alive){const el=$('t_'+r.name);
      if(ENDED_SCREENS[r.session]){delete ENDED_SCREENS[r.session];if(el&&el.dataset)delete el.dataset.endedSnapshot;}
      if(DRAINING_TERMS[r.session])delete DRAINING_TERMS[r.session];
      if(XTERM_READY&&!XTERMS[r.session])upgradeTerm(r);   // CLI 后启动的会话也升级为实时
      if(XTERMS[r.session]&&XTERMS[r.session].live)continue; // 实时流已接管显示,跳过镜像重绘
      // 选区保护:每秒 innerHTML 覆盖会把用户刚拖出来的选区冲掉 —— 表现就是"根本没法复制"。
      // 有选区就跳过这一拍不重绘,松开后自动恢复(2026-09-03 用户反馈)。
      if(selInside(el)){note(r.name,'⏸ 有选区,已暂停刷新');continue;}
      if(!el.dataset.hold)note(r.name,(XTERM_READY&&!wantLive(r))?'镜像 · 每秒刷新(实时流名额留给正在执行的角色)':'');
      const stick=el.scrollTop+el.clientHeight>=el.scrollHeight-8;
      el.innerHTML=ansi(j.text);if(stick)el.scrollTop=el.scrollHeight;}
    else if(ENDED_SCREENS[r.session]){
      const snap=ENDED_SCREENS[r.session];
      snap.state='ended';
      showEndedSnapshot(r,snap,`⛔ 会话已结束 · 末屏只读快照 (${new Date(snap.endedAt).toLocaleTimeString('en-GB')}${snap.truncated?' · 已截断':''})`);
    }
  }
}
let SERVER_VER='';
async function tickState(){
  const ws=encodeURIComponent($('ws').value||'');
  const s=await jget('/api/state?workspace='+ws);
  // 服务端换了版本(部署了修复):这个标签页跑的还是旧页面代码,它自己不会变新——自动刷新一次;
  // 编辑器里有没保存的改动就不自动刷,只提示。2026-10-05:用户盯着一个 01:40 就冻住的旧标签页,以为 run 还在跑
  if(s.version){if(!SERVER_VER)SERVER_VER=s.version;
    else if(s.version!==SERVER_VER){
      if(!LOADED.name||!hasAnyUnsaved()){location.reload();return;}
      $('err').style.color='#e0b050';UI.text($('err'),`服务已更新到 ${s.version},这个页面还是旧代码——保存改动后按 F5`);}}
  if(!$('tpl').options.length){if(!Object.keys(CATALOG).length){CATALOG=await jget('/api/models');await loadModelDefaults();}
    s.templates.forEach(t=>$('tpl').add(new Option(t,t)));
    const last=lsGet('cc_last_tpl','');
    $('tpl').value=s.templates.includes(last)?last:(s.templates.includes('pair-review.toml')?'pair-review.toml':s.templates[0]);
    $('ws').value=s.workspace;await loadTpl();}
  else if(s.templates.length!==$('tpl').options.length){   // 新草稿出现时刷新下拉
    const cur=$('tpl').value;$('tpl').innerHTML='';
    s.templates.forEach(t=>$('tpl').add(new Option(t,t)));$('tpl').value=cur;}
  if(PENDING_DRAFT&&s.plan&&s.plan.state==='waiting'){   // planner 在等你回答(反问/权限画面)
    $('err').style.color='#e0b050';
    UI.text($('err'),'coordinator 在等你处理一个画面(很可能是它对任务有疑问要你选):'
      +'去下面 coordinator 的终端面板直接用 ↑↓+Enter 回答,或点「弹系统终端」;答完它会自己继续。');}
  if(PENDING_DRAFT&&s.plan&&s.plan.state==='failed'){        // 起草失败:说原因,别再显示"起草中"
    PENDING_DRAFT=null;$('err').style.color='#ff8d79';
    UI.text($('err'),'起草失败:'+(s.plan.reason||'见运行日志')+'  —— 常见原因:coordinator 模型名不合法(claude 用 fable / opus / sonnet 或全名 claude-fable-5-1)、未登录、超时');}
  // 新一次起草已经在跑,上一次失败的提示却还挂着:换成起草中
  if(s.progress&&s.progress.state==='planning'&&$('err').textContent.startsWith(UI.t('起草失败:'))){
    $('err').style.color='#7fd0b2';UI.text($('err'),`coordinator 起草中… 生成后会自动载入 ${s.progress.draft||'草稿'} 供你审改`);}
  rememberOverrides();
  // 起草完成 → 自动载入草稿。以服务器的起草记录为准,不再依赖发起它的那个标签页的内存(2026-09-29:
  // 此前"文件一出现就载一次、不论成败",会载入写到一半的草稿、刷新页面后再也不载)。
  const plan=(s.plans||[]).find(p=>p.state==='ok'&&p.draft_exists),now=Date.now()/1000;
  if(plan&&!lsGet('cc_plans_loaded',[]).includes(plan.log)&&now-plan.t<86400&&now-plan.draft_mtime>3){
    if(![...$('tpl').options].some(o=>o.value===plan.draft))$('tpl').add(new Option(plan.draft,plan.draft));
    if(hasAnyUnsaved()){
      if(!DISK_WARNED['plan:'+plan.log]){DISK_WARNED['plan:'+plan.log]=1;$('err').style.color='#e0b050';
        UI.text($('err'),`新草稿 ${plan.draft} 已生成，但当前模板有未保存改动（表单或源码），未自动切换；保存后可在下拉中打开`);}
    }else{
      $('tpl').value=plan.draft;
      if(await loadTpl()){lsSet('cc_plans_loaded',[plan.log,...lsGet('cc_plans_loaded',[])].slice(0,30));PENDING_DRAFT=null;
        const o=[...$('tpl').options].find(x=>x.value===plan.draft);if(o)UI.text(o,'🆕 '+plan.draft+'(刚起草)');
        $('err').style.color='#7fd0b2';UI.text($('err'),`草稿 ${plan.draft} 已生成并载入`
          +(plan.planner_alive?';起草它的 coordinator 终端在下面「_planner」面板':'')+',审改后即可启动');}}}
  // 当前模板在磁盘上被改了(如 coordinator 交稿后又改、或你让它改):表单和源码都没动过才自动重载,否则提示、不覆盖
  const cur=$('tpl').value,mt=(s.template_mtimes||{})[cur];
  if(LOADED.name===cur&&mt&&LOADED.mtime&&mt>LOADED.mtime+0.001){
    if(!hasAnyUnsaved()){if(await loadTpl()){$('err').style.color='#7fd0b2';
        UI.text($('err'),`模板 ${cur} 在磁盘上被更新了(例如 coordinator 改了它),已重新载入`);}}
    else if(!DISK_WARNED[cur+mt]){DISK_WARNED[cur+mt]=1;$('err').style.color='#e0b050';
      UI.html($('err'),`模板 ${esc(cur)} 在磁盘上被改了,但编辑器里有你未保存的改动（表单或源码）,所以没有自动覆盖。 `
        +`<button onclick="loadTpl()">丢弃我的改动,载入磁盘上的版本</button>`);}}
  // run 的五态来自服务器(journal + 运行锁),不是"有没有进程"的二态
  const P=s.progress||{};let ST=P.state||(s.running?'running':'none');
  // 0.16.31 起一个工作区一个 run:s.running / s.live 说的是页面当前选的这个工作区,s.elsewhere 是别的工作区里在跑的。
  // 锁说这里在跑、journal 还没跟上(刚启动的头几秒)→ 按运行中显示;没记工作区的老锁不知道在哪 → 仍说"别的工作区"。
  const others=s.elsewhere||[];
  if(s.running&&s.live&&!['running','paused','waiting_human'].includes(ST))ST=s.live.workspace===s.workspace?'running':'elsewhere';
  const LBL={none:['未开始','off'],running:['▶ 运行中','on'],paused:['⏸ 暂停 · 等你决定','warn'],
    waiting_human:['⚠ 卡住 · 等你处理','warn'],done:['✅ 完成','on'],stopped:['■ 已停止','off'],
    elsewhere:['▶ 运行中(别的工作区)','on'],planning:['📝 起草中','warn']};
  const lb=LBL[ST]||LBL.none;
  // 别的工作区有 run 在跑:不挡这里启动,但不能不说(2026-10-05 实测:开页头 10 秒显示"未开始",其实别处正跑着)
  UI.text($('st'),lb[0]+(ST==='stopped'&&P.stop_reason?'('+P.stop_reason+')':'')+(others.length?` · 别的工作区在跑 ${others.length} 个`:''));
  $('st').title=others.map(o=>o.run_id+' · '+o.workspace).join('\n');$('st').className='pill '+lb[1];
  $('go').disabled=s.running;
  const r=s.resumable,showR=!!r&&!s.running;          // 有未收敛的检查点:给「继续上次未完成」,启动也接着跑
  $('resumeb').hidden=!showR;$('freshb').hidden=!showR;
  if(showR){UI.text($('resumeb'),`⏯ 继续上次未完成(${r.run_id} · 已完成 ${r.turns_done} turns · 到 step ${r.step}${r.last_role?' · 上一位 '+r.last_role:''})`);
    UI.attr($('resumeb'),'title','模板 '+(r.template||'?')+' · 检查点 '+(r.updated||'')+' —— 同模板同任务时「▶ 启动」也会接着它继续');
    UI.text($('go'),(r.template===$('tpl').value)?'▶ 启动(接着上次 step '+r.step+' 之后继续)':'▶ 启动(全自动)');}
  else UI.text($('go'),'▶ 启动(全自动)');
  UI.text($('termhint'),s.running
    ?'　⚠ 运行中:网页打键仅在权限/登录画面开放;要自由输入请用面板上的「弹系统终端」,或先点“停止”':'');
  const m=s.manual||{},mp=[];
  if(m.manual)mp.push(m.manual+' 条网页手动干预');
  if(!s.running){if(m.git_moved)mp.push('git 有 council 没见过的新提交');
    if(m.panes_active)mp.push(m.panes_active+' 个终端有 council 没收到报告的活动');}
  $('manual').hidden=!mp.length;
  if(mp.length)UI.text($('manual'),'⚠ 自 '+(m.since||'上次 run')+' 以来 council 之外有:'+mp.join('、')
    +' —— 下次启动 run 会写进 COUNCIL_NOTES 并进每个角色的 prompt;明细:council manual --workspace '+$('ws').value);
  paintProgress(s.progress||{}, s.running, s.live, others);
  UI.bind($('progbar'));
  (T?.flow||[]).forEach((_,i)=>UI.bind($('fn'+i)));
  $('weblog').textContent=s.weblog||' ';$('journal').textContent=s.journal||' ';$('notes').textContent=s.notes||' ';
  FI=await jget('/api/files?workspace='+ws);
  if(FI.files){
    const sig=JSON.stringify(FI.files);   // 列表没变就不重建 DOM:点击/选区不被轮询打断
    if(sig!==FILESSIG){FILESSIG=sig;paintFiles(FI.files);}
    if(VIEWING&&!FI.files.some(f=>f.name===VIEWING))closeFileView();   // 正在看的文件被删了
  }
}
// 进度高亮:剧本里正在执行的那一条、以及正在干活的那个终端面板(2026-09-20)
let PROG={},PROG_AT=0;
function paintProgress(p,running,live,others){
  PROG=p||{};PROG_AT=Date.now();
  // "这个工作区里有没有在跑"看服务器给的五态,不看 running:没记工作区的老锁说在跑、却可能跑在别的工作区(2026-10-05)
  const here=p.state?['running','paused','waiting_human'].includes(p.state):!!running;
  // 跑的和正在编辑的不是同一个模板就别乱标。⚠ 检查点里存的是模板**全路径**
  // (如 /tmp/demo/templates/x.toml),下拉框里是文件名——直接比对永远不等,
  // 剧本卡片高亮从来没亮过(2026-09-20 E2E 实测抓到)。按文件名比。
  const same=!p.template||String(p.template).split('/').pop()===$('tpl').value;
  const idx=(here&&same)?p.flow_index:-1;
  const many=(here&&p.running&&p.running.length>1)?p.running:null;   // 并行组:几条同时在跑
  const lit=(many&&same)?many.map(x=>x.flow_index):[idx];
  (T.flow||[]).forEach((f,i)=>{
    const card=$('fc'+i),tag=$('fn'+i);if(!card||!tag)return;
    const on=lit.includes(i);
    if(on)card.setAttribute('aria-current','step');else card.removeAttribute('aria-current');
    tag.innerHTML=on?`#${i+1} <span style="color:#e0b050">▶ 正在执行</span>`:`#${i+1}`;
  });
  const t=$('progbar');
  if(!t)return;
  if(here&&p.pause_error){
    if(ACTIVE_PAUSE&&$('dc_fb')?.value)keepFeedbackDraft($('dc_fb').value);
    ACTIVE_PAUSE=null;
    t.dataset.key='';
    t.textContent='无法核实当前暂停问题，请检查运行记录。'+p.pause_error;
    t.style.display='';
    return;
  }
  if(here&&p.state==='paused'&&p.pause){         // 暂停等你决定:绑定 run_id + pause_id,只在暂停事件变了才重画
    const pid=p.pause.pause_id||('legacy:'+(p.run_id||'')+':'+(p.pause.t||'')+':'+(p.pause.why||''));
    const key='pause:'+(p.run_id||'')+':'+pid;
    ACTIVE_PAUSE={run_id:p.run_id||'',pause_id:pid,why:p.pause.why||'',options:p.pause.options||null,
      template_revision:p.pause.template_revision||(same?LOADED.revision:null)};
    if(t.dataset.key!==key){
      const prevDraft=$('dc_fb')&&$('dc_fb').value?String($('dc_fb').value):'';
      t.dataset.key=key;t.innerHTML=pausePanel(p.pause);if($('dc_cli'))dcModels();
      if(prevDraft){keepFeedbackDraft(prevDraft);$('err').style.color='#e0b050';
        UI.text($('err'),'暂停问题已切换，上一题的反馈草稿已保留，未自动提交。');}
    }
    t.style.display='';return;
  }
  ACTIVE_PAUSE=null;
  t.dataset.key='';
  if(p.state==='planning'){                       // coordinator 正在起草模板:不是停掉的 run(2026-10-05 用户点「起草模板」后看到「■ 已停止」)
    const m=Math.floor((p.elapsed||0)/60);
    t.innerHTML=`📝 <b style="color:#ffd47a">coordinator 正在起草模板</b>`+(p.draft?` → templates/${esc(p.draft)}`:'')+` · 已 ${m}分`
      +(p.plan_waiting?' · <b style="color:#d9534f">它在等你回答一个问题——到「_coordinator」面板看</b>':' · 写完会自动载入;面板「_coordinator」能看到它在写;起草期间不能启动 run');
    t.style.display='';return;
  }
  if(!here&&running&&live&&!live.workspace){      // 没记工作区的老锁(0.16.3 之前的引擎):有 run 在跑,不知道在哪
    t.innerHTML=`▶ 有 run 正在跑(${esc(live.run_id||'')}),不在当前工作区——把工作区栏改成它的路径就能看到进度`;
    t.style.display='';return;
  }
  if(!here&&others&&others.length){              // 这里没在跑,别的工作区有(刚开页还没切过去,或你改了工作区栏):列出来,一点就切过去
    t.innerHTML=`▶ 别的工作区有 ${others.length} 个 run 正在跑(不影响在这里启动):`+others.map(o=>`<code>${esc(o.workspace)}</code>(${esc(o.run_id||'')})`
      +` <button data-ws="${esc(o.workspace)}" onclick="$('ws').value=this.dataset.ws;loadRoles().then(tickState)">切到它</button>`).join(' · ');
    t.style.display='';return;
  }
  if(here&&p.waiting){
    t.innerHTML=`⏸ <b style="color:#ffd47a">${(p.waiting_all||[p.waiting]).join('、')}</b> 在等你处理它终端里的一个画面`
      +` — 下面该角色的终端面板已标黄,点进去用 ↑↓+Enter 回答`;
    t.style.display='';
  } else if(many){
    t.innerHTML=`▶ 同时在跑 ${many.length} 个:`+many.map(x=>`第 ${x.step||'?'} 步 <b style="color:#e0b050">${esc(x.role)}</b>`
      +(x.flow_index>=0&&same?`(剧本第 ${x.flow_index+1} 条)`:'')+` 已 ${Math.floor((x.elapsed||0)/60)}分`).join(' · ');
    t.style.display='';
  } else if(here&&p.role){
    const m=Math.floor((p.elapsed||0)/60),sec=(p.elapsed||0)%60;
    t.innerHTML=`▶ 第 ${p.step||'?'} 步 · <b style="color:#e0b050">${p.role}</b> 正在执行`
      +(p.flow_index>=0&&same?` · 剧本第 ${p.flow_index+1}/${(T.flow||[]).length} 条`:'')
      +` · 已 ${m}分${sec}秒`+(p.cli_stopped?' · CLI 已报告结束,等报告落盘':'');
    t.style.display='';
  } else if(here){                                 // run 在跑、此刻没有角色在执行:两次派发之间(防封间隔、coordinator 决策中)。
    // 此前这里落到下面的「■ 已停止」分支:每轮间隔里进度条都写着"已停止",标签却是"运行中"(2026-10-05 真服务走查抓到)
    t.innerHTML=`▶ 运行中 · run ${esc(p.run_id||'')}`+(p.step?` · 已到第 ${p.step} 步`:'')+(p.turns_done!=null?` · 已用 ${p.turns_done} turn`:'')
      +` · 两次派发之间(防封间隔 / coordinator 在决定下一步)`;
    t.style.display='';
  } else if(p.run_id){
    t.innerHTML=(p.state==='done'?'✅ 已完成':'■ 已停止'+(p.stop_reason?'('+esc(p.stop_reason)+')':''))
      +` · run ${p.run_id}`+(p.step?` · 第 ${p.step} 步`:'')+(p.turns_done!=null?` · 已用 ${p.turns_done} turn`:'');t.style.display='';
  } else t.style.display='none';
}
// 「⏸ 暂停等你决定」面板:到硬顶 → 提高硬顶/停止;撞限或额度将尽 → 1 充值继续 / 2 等 reset / 3 更换 AI / 停止
function quotaText(q){const w=q.window_minutes||0,span=w>=10080?'周':(w>=1440?'日':Math.round(w/60)+' 小时');
  let s=`${span}额度已用 ${Math.round(q.used_percent)}%`;if(q.resets_at)s+=',重置 '+new Date(q.resets_at*1000).toLocaleString('en-GB');
  if(q.credits!=null&&q.credits!=='')s+=';余额 '+q.credits;return s;}
function pausePanel(pz){
  let h=`⏸ <b style="color:#ffd47a">暂停等你决定</b> · ${esc(pz.reason||'')}<div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:8px;align-items:center">`;
  if(pz.why==='feedback'){                         // 反馈检查点:角色/coordinator/你自己(✋ 插话)请你看一眼再往下走(2026-10-07)
    h+=`<div style="width:100%">${pz.source==='ask'?'<b style="color:#ffd47a">✋ 插话</b>':`<b style="color:#ffd47a">${esc(pz.role||'')}</b> 问你:`}<div data-verbatim style="white-space:pre-wrap;margin:4px 0 6px">${esc(pz.question||'')}</div>`
      +(pz.report?`报告 <code>${esc(pz.report)}</code> <button class="mini" onclick="openReport(this.dataset.p)" data-p="${esc(pz.report)}">打开</button>`:'')
      +(pz.excerpt?`<pre data-verbatim style="max-height:220px;overflow:auto;margin:6px 0 0;padding:6px;background:#0b0f12;border:1px solid #2b3a44;font-size:11px;white-space:pre-wrap">${esc(pz.excerpt)}</pre>`:'')+`</div>`
      +`<textarea id="dc_fb" rows="5" style="width:100%" placeholder="你的反馈:要改什么、选哪个、为什么。原文会进入之后每个角色和 coordinator 的提示词,优先级高于剧本和此前的报告"></textarea>`
      +`<button onclick="decide('feedback',$('dc_fb').value)" style="background:#1e7a5a;color:#fff">提交反馈并继续</button>`
      +`<button onclick="decide('continue','')">没有意见,继续</button>`;
  } else if(pz.why==='not_ready'){                 // 派发前认不出画面:给你看它最下面几行,你来判断,答案可记住(2026-10-07)
    h+=`<pre ${pz.screen?'data-verbatim':''} style="width:100%;max-height:150px;overflow:auto;margin:0;padding:6px;background:#0b0f12;border:1px solid #2b3a44;font-size:11px;white-space:pre-wrap">${esc(pz.screen||'(空屏)')}</pre>`
      +`<span>这画面是什么意思?(可不填)<input id="dc_note" placeholder="例:它在后台跑着一个任务,等于空闲" style="width:260px"></span>`
      +`<label title="记进 ~/.config/cli-council/guidance.jsonl:下次这种画面(数字可不同)直接当空闲,不再问"><input type="checkbox" id="dc_rem" checked>记住这个画面</label>`
      +`<button onclick="decide($('dc_rem').checked?'ready':'once',$('dc_note').value)" style="background:#1e7a5a;color:#fff">它空着,派活</button>`
      +`<button onclick="decide('wait','')" title="再等它最多一个 turn_timeout;期间它空下来就派">它在忙,再等</button>`
      +`<button onclick="decide('relaunch','')" title="关掉它的终端、重新启动这个 CLI,再等就绪">重开它的终端</button>`
      +`<span style="color:#8a99a3">下面「${esc(pz.role||'')}」面板是它的实时画面</span>`;
  } else if(pz.why==='dispatch_review'){
    h+=`请先在终端检查输入并按需手动提交。<button onclick="decide('continue','')">已处理，继续</button>`;
  } else if(pz.why==='turn_ceiling'){
    const c=+pz.ceiling||0,minimum=Math.max(c+1,(+pz.turns_done||0)+(+pz.need||1));
    h+=`新硬顶 <input type="number" id="dc_n" min="${minimum}" value="${Math.max(minimum,c+16)}" style="width:80px"> `
      +`<button onclick="decide('raise',$('dc_n').value)" style="background:#1e7a5a;color:#fff">提高硬顶并继续</button>`;
  } else {
    const q=pz.quota||{};
    h+=`<table style="width:100%;font-size:12px;border-collapse:collapse">`+Object.keys(q).map(n=>{const r=q[n]||{},qq=r.quota;
      return `<tr><td style="padding:2px 6px"><b>${esc(n)}</b></td><td style="padding:2px 6px">${esc(r.cli||'')}${r.model?':'+esc(r.model):''}</td>`
        +`<td style="padding:2px 6px;color:${qq?'#ffd47a':'#8a99a3'}">${qq?esc(quotaText(qq)):'剩余额度未知(该 CLI 不在本机留记录)'}</td></tr>`;}).join('')+`</table>`;
    const when=pz.reset_at?new Date(pz.reset_at*1000).toLocaleString('en-GB'):'';
    h+=`<button onclick="decide('continue','')" style="background:#1e7a5a;color:#fff">1 充值继续</button>`
      +`<button onclick="decide('wait','')" title="等到重置时刻再从这一步继续">2 暂停等 reset${when?'(到 '+esc(when)+')':''}</button>`
      +`<span>3 更换 AI: ${cliSel('',`id="dc_cli" onchange="dcModels()"`)} <select id="dc_model"></select> `
      +`<button onclick="decide('switch',dcSpec())">换到它并继续</button>`
      +(pz.fallback&&pz.fallback.length?` <button onclick="decide('switch','')" title="备选链:${esc(pz.fallback.join(' → '))}">按备选链换</button>`:'')+`</span>`;
  }
  return h+`<button onclick="decide('stop','')" style="background:#7a2e24;color:#fff">停止 run</button></div>`;}
function dcModels(){const cli=$('dc_cli').value,ms=((CATALOG[cli]||{}).models||[]);
  UI.html($('dc_model'),`<option value="">(${esc(cli)} 默认模型)</option>`+ms.map(m=>`<option value="${esc(m.id)}">${esc(m.label||m.id)}</option>`).join(''));}
function dcSpec(){const cli=$('dc_cli').value,m=$('dc_model').value;return cli+(m?':'+m:'');}
async function openReport(p){const j=await jpost('/api/openws',{workspace:$('ws').value,path:p});UI.text($('err'),j.note||j.error||'');}
let ACTIVE_PAUSE=null,PAUSE_REQ_IDS={};
function keepFeedbackDraft(text){
  $('unsentText').textContent=text;
  $('unsent').hidden=!text;
  $('unsent').open=false;
}
async function decide(choice,value){
  if(!ACTIVE_PAUSE){$('err').style.color='#e0b050';UI.text($('err'),'当前没有可回答的暂停问题，已保留你的草稿');return false;}
  const val=value||'';
  const reqKey=JSON.stringify([ACTIVE_PAUSE.run_id,ACTIVE_PAUSE.pause_id,choice,val]);
  if(!PAUSE_REQ_IDS[reqKey])PAUSE_REQ_IDS[reqKey]='req-'+Date.now()+'-'+Math.random().toString(36).slice(2,8);
  const payload={workspace:$('ws').value,choice,value:val,
    run_id:ACTIVE_PAUSE.run_id,pause_id:ACTIVE_PAUSE.pause_id,request_id:PAUSE_REQ_IDS[reqKey]};
  if(choice==='raise'&&ACTIVE_PAUSE.template_revision)payload.template_revision=ACTIVE_PAUSE.template_revision;
  const j=await jpost('/api/decide',payload);
  if(j.error){
    if(j._status===409&&choice==='feedback')keepFeedbackDraft(val);
    $('err').style.color=j._status===409?'#e0b050':'';
    UI.text($('err'),j.error);
    return false;
  }
  if(j.ok){
    if(choice==='feedback'&&$('unsentText').textContent===val)keepFeedbackDraft('');
    const msg='已提交:'+choice+(val?':'+val:'')
      +(j.template_updated?'(模板的硬顶已改为 '+val+',编辑器已按新值重新载入)':(j.template_conflict?'(引擎已收到,但模板在磁盘上已被修改,未自动写回模板)':''))
      +' — 引擎几秒内继续';
    $('err').style.color='#7fd0b2';UI.text($('err'),msg);
    await tickState();                 // 提高硬顶改了模板文件,这一拍会重载模板并把提示换成"模板在磁盘上被更新了":重载完再把提示放回去
    $('err').style.color='#7fd0b2';UI.text($('err'),msg);}
  return true;}
async function openTerm(s){const j=await jpost('/api/open',{session:s,template:$('tpl').value,workspace:$('ws').value});
  UI.text($('err'),j.note||j.error||'');}
$('tpl').onchange=()=>{
  if(LOADED.name&&$('tpl').value!==LOADED.name&&hasAnyUnsaved()){
    if(!confirm(UI.t('当前模板有未保存的改动（表单或 TOML 源码），切换模板将丢弃这些未保存草稿。确定切换吗？'))){
      $('tpl').value=LOADED.name;return;
    }
  }
  rememberOverrides();loadTpl();
}; $('ws').onchange=()=>{closeFileView();clearEndedScreens();loadRoles();};
// 「确认驱动真实 CLI」默认勾上并记住:对用户来说每次启动都是真 CLI,没勾只会让「启动」静静地什么都不做
// (2026-10-06 第三遍因此一夜没启动)。只有 echo 自测模板与 Dry-run 不需要它。
$('ok').checked=lsGet('cc_confirm',true); $('ok').onchange=()=>lsSet('cc_confirm',$('ok').checked);
$('go').onclick=async()=>{               // 同步禁用防双击(audit H2 前端半)
  $('go').disabled=true;
  const j=await jpost('/api/run',{template:$('tpl').value,task:$('task').value,
    workspace:$('ws').value,confirm:$('ok').checked});
  if(j.ok&&j.resumed){$('err').style.color='#7fd0b2';
    UI.text($('err'),'检测到同模板同任务的未完成 run '+j.resumed+':接着 step '+(j.step||'?')+' 之后继续(要重新开始请点「从头开始」)');}
  if(!j.ok)$('go').disabled=false;};
$('resumeb').onclick=async()=>{
  $('resumeb').disabled=true;
  const j=await jpost('/api/resume',{template:$('tpl').value,workspace:$('ws').value});
  $('err').style.color=j.ok?'#7fd0b2':'#ff8d79';
  UI.text($('err'),j.ok?('续跑 '+j.run_id+':已完成 '+j.turns_done+' turns,接着 step '+(j.step||'?')+' 之后继续'):(j.error||''));
  $('resumeb').disabled=false;};
$('freshb').onclick=async()=>{
  if(!confirm(UI.t('忽略上次未完成的检查点,重新开始一个 run?(旧 run 的产出与记录都保留,只是不再续跑它)')))return;
  const j=await jpost('/api/run',{template:$('tpl').value,task:$('task').value,
    workspace:$('ws').value,confirm:$('ok').checked,fresh:true});
  $('err').style.color=j.ok?'#7fd0b2':'#ff8d79';UI.text($('err'),j.ok?'已从头开始新 run':(j.error||''));};
$('dryb').onclick=()=>jpost('/api/run',{template:$('tpl').value,task:$('task').value,
  workspace:$('ws').value,dry:true});
$('stopb').onclick=()=>jpost('/api/stop',{workspace:$('ws').value});
$('askb').onclick=async()=>{const j=await jpost('/api/ask',{workspace:$('ws').value});$('err').style.color=j.ok?'#7fd0b2':'';UI.text($('err'),j.note||j.error||'');};
// 提示可以关掉:× 记住被关掉的那句话;之后每一拍若又写回同一句就再清掉,
// 新的提示照常出现。用 MutationObserver 而不是改几十处 textContent 赋值。
const DISMISSED={};
function noticeSync(){const e=$('err'),m=$('manual');
  if(e.textContent&&e.textContent===DISMISSED.err)e.textContent='';
  $('errx').hidden=!e.textContent;
  if(!m.hidden&&m.textContent===DISMISSED.manual)m.hidden=true;
  $('manualx').hidden=m.hidden;}
new MutationObserver(noticeSync).observe($('err'),{childList:true,characterData:true,subtree:true});
new MutationObserver(noticeSync).observe($('manual'),{childList:true,characterData:true,subtree:true,attributes:true,attributeFilter:['hidden']});
$('errx').onclick=()=>{DISMISSED.err=$('err').textContent;$('err').textContent='';};
$('manualx').onclick=()=>{DISMISSED.manual=$('manual').textContent;$('manual').hidden=true;};
async function loadFeedback(){const j=await jget('/api/feedback');
  $('fbcount').textContent=j.total||0;$('fbopen').textContent=j.open||0;
  if(j.tail)$('fblist').textContent=j.tail;}
$('fbsend').onclick=async()=>{const t=$('fbtext').value.trim();
  if(!t){UI.text($('fbnote'),'(空的就不记)');return}
  $('fbsend').disabled=true;
  const j=await jpost('/api/feedback',{workspace:$('ws').value,template:$('tpl').value,text:t});
  $('fbsend').disabled=false;
  if(j.ok){$('fbtext').value='';UI.text($('fbnote'),'✓ 已记入反馈文件(第 '+j.total+' 条)');loadFeedback();}
  else UI.text($('fbnote'),j.error||'失败');};
loadFeedback();
viewControls();
tickState();setInterval(tickState,2500);setInterval(tickTerms,1000);
// 切回这个标签页时立刻刷新:后台标签页的定时器会被浏览器节流甚至冻结,不等下一拍
document.addEventListener('visibilitychange',()=>{if(!document.hidden){tickState();tickTerms();}});
tickAgents();setInterval(tickAgents,2000);
</script></body></html>"""
PAGE = PAGE.replace("%CLIS%", json.dumps(CLI_CHOICES)).replace("%VERSION%", _VERSION)


# ------------------------------------------------------------------ http layer
_HOST_RE = re.compile(r"(\[[0-9a-fA-F:.]+\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?")
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def _host_name(value: str) -> str | None:
    """Validate one Host authority without DNS, normalizing case and a single DNS root dot."""
    match = _HOST_RE.fullmatch(value.strip(" \t"))
    if not match or (match[2] and not 1 <= int(match[2]) <= 65535):
        return None
    name = match[1].lower()
    if name.startswith("["):
        try:
            return str(ipaddress.IPv6Address(name[1:-1]))
        except ValueError:
            return None
    name = name.removesuffix(".")
    if len(name) > 253 or not all(_DNS_LABEL.fullmatch(label) for label in name.split(".")):
        return None
    return name


def _foreign_host(host: str | None) -> bool:
    """A rebound site can supply a matching Origin and X-Forwarded-Host. Check Host itself."""
    name = _host_name(host) if host is not None else None
    if name is None:
        return True
    if name == "localhost" or name.endswith(".localhost"):
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        allowed = re.split(r"[,\s]+", os.environ.get("COUNCIL_ALLOWED_HOSTS", ""))
        return not any(name == _host_name(item) for item in allowed if item)
    return False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _respond(self, code: int, mime: str, data: bytes, extra=()) -> None:
        """写完整响应。浏览器关页/刷新/断网会先断开,往死 socket 写字会抛 BrokenPipe——
        那是正常的客户端生命周期,不是服务器错误:静默收摊,不喷 traceback(0.14.1,
        用户实机抓到:刷新页面瞬间旧的流请求 404 写回死连接,控制台喷了一坨栈)。"""
        try:
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            for k, v in extra:
                self.send_header(k, v)
            if code == 403:
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            if getattr(self, "command", None) != "HEAD":
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _json(self, code: int, obj) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode()
        self._respond(code, "application/json; charset=utf-8", data)

    def parse_request(self) -> bool:
        """Apply the Host gate before dispatching any console or Studio route."""
        if not super().parse_request():
            return False
        hosts = self.headers.get_all("Host", [])
        if not hosts and self.request_version == "HTTP/1.0":
            return True
        if len(hosts) == 1 and not _foreign_host(hosts[0]):
            return True
        self.close_connection = True
        name = _host_name(hosts[0]) if len(hosts) == 1 else None
        hint = (f"若信任该代理域名，启动前设置 COUNCIL_ALLOWED_HOSTS={name}"
                if name else "请使用唯一且有效的 Host 头，例如 127.0.0.1:7788")
        self._json(403, {"error": "拒绝访问，Host 头无效或主机名未获准。" + hint})
        return False

    def _cross_site(self) -> bool:
        """别的网站借你的浏览器发来的 POST。本服务没有登录,能 POST 就能往 CLI 里打字、改模板的
        启动命令,所以只认本页面自己发的:浏览器的 POST 都带 Origin,它必须等于本请求的 Host
        (经反向代理时是 X-Forwarded-Host——网页跨站加不上这个头)。curl/urllib/测试不带 Origin,放行。"""
        origin = self.headers.get("Origin")
        if origin is None:
            return False
        try:
            netloc = urlparse(origin).netloc.lower()
        except ValueError:
            return True
        hosts = {(self.headers.get(h) or "").lower() for h in ("Host", "X-Forwarded-Host")}
        return not netloc or netloc not in hosts

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            self._respond(200, "text/html; charset=utf-8", PAGE.encode())
        elif u.path == "/studio-assets/i18n.js":
            asset = Path(__file__).with_name("studio_assets") / "i18n.js"
            self._respond(200, "text/javascript; charset=utf-8", asset.read_bytes(), (("Cache-Control", "no-cache"),))
        elif u.path == "/api/state":
            ws = Path(q.get("workspace", [""])[0] or (ROOT / "workspace")).expanduser().resolve()
            self._json(200, _state(ws))
        elif u.path == "/api/template":
            t = q.get("name", [""])[0]
            if t not in _templates():
                return self._json(400, {"error": f"unknown template {t!r}"})
            with_rev = q.get("with_revision", [""])[0] in ("1", "true", "yes")
            try:
                self._json(200, _template_json(t, with_revision=True) if with_rev else _template_json(t))
            except Exception as e:
                self._json(400, {"error": f"模板解析失败: {e}"})
        elif u.path == "/api/template_raw":
            t = q.get("name", [""])[0]
            if t not in _templates():
                return self._json(400, {"error": f"unknown template {t!r}"})
            with_rev = q.get("with_revision", [""])[0] in ("1", "true", "yes")
            with _TEMPLATE_LOCK:
                raw_bytes, mtime, rev = _read_template_bytes(ROOT / "templates" / t)
            text = raw_bytes.decode("utf-8")
            if with_rev:
                self._json(200, {"name": t, "text": text, "revision": rev, "mtime": mtime})
            else:
                self._json(200, {"text": text})
        elif u.path == "/api/feedback":
            self._json(200, _feedback_list())
        elif u.path == "/api/models":         # 只读缓存;刷新会装新版本、发验证调用,只走 POST /api/models/refresh
            self._json(200, _catalog())
        elif u.path == "/api/model_defaults":
            self._json(200, {"defaults": modeldefaults.load()})
        elif u.path == "/api/files":
            ws = Path(q.get("workspace", [""])[0] or (ROOT / "workspace")).expanduser().resolve()
            self._json(200, _files(ws))
        elif u.path == "/api/file":
            ws = Path(q.get("workspace", [""])[0] or (ROOT / "workspace")).expanduser().resolve()
            code, obj = _file_content(ws, q.get("name", [""])[0])
            self._json(code, obj)
        elif u.path == "/api/roles":
            t = q.get("template", [""])[0]
            if t not in _templates():
                return self._json(400, {"error": f"unknown template {t!r}"})
            try:
                self._json(200, _roles(t, q.get("workspace", [""])[0] or None))
            except FileNotFoundError as e:
                if e.filename == "tmux":
                    return self._json(503, {"error": "找不到 tmux，请安装后重试"})
                self._json(400, {"error": f"模板无法加载: {e}"})
            except Exception as e:      # e.g. other-without-command in hand-edited TOML
                self._json(400, {"error": f"模板无法加载: {e}"})
        elif u.path == "/api/agents":
            try:
                self._json(200, _agents(q.get("template", [""])[0],
                                        q.get("workspace", [""])[0] or None))
            except Exception as e:
                self._json(400, {"error": str(e)[:200]})
        elif u.path in ("/api/term", "/api/term/stream"):
            s = q.get("session", [""])[0]
            if not _SESSION_RE.match(s):
                return self._json(400, {"error": "bad session"})
            try:
                alive = tmuxio.session_exists(s)
                if u.path == "/api/term":
                    text = tmuxio.capture(s, lines=60, esc=True) if alive else ""
                    return self._json(200, {"alive": alive, "text": text,
                                            "identity": _identity(s) if alive else ""})
            except FileNotFoundError as e:
                if e.filename != "tmux":
                    raise
                return self._json(503, {"error": "找不到 tmux，请安装后重试"})
            if not alive:
                return self._json(404, {"error": f"no such session {s!r}"})
            # 同一浏览器的实时流封顶(见 _MAX_STREAMS_PER_CLIENT):经反向代理时按转发来的首跳地址算
            fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
            client = fwd or str((getattr(self, "client_address", None) or ("?",))[0])
            if not _stream_admit(client):
                return self._json(503, {"error": f"这个浏览器到本服务的实时流已达 {_MAX_STREAMS_PER_CLIENT} 条上限,"
                                                 "这一路改用轮询镜像(关掉多余的标签页即可恢复)"})
            try:
                # SSE:此后这个线程随连接存活;断开时生成器 finally 只杀 attach 客户端
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                conn = getattr(self, "connection", None)
                gen = _term_stream_events(s, client_fd=conn.fileno() if conn is not None else None)
                try:
                    for kind, payload in gen:
                        self.wfile.write(_sse_frame(kind, payload))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass                # 浏览器关页/断网:静默收摊
                finally:
                    gen.close()
            finally:
                _stream_release(client)
        elif u.path.startswith("/vendor/"):
            vendored = {        # 白名单:vendored xterm.js(0.13.0),原界面与新界面共用
                "xterm.js": ("xterm.min.js", "text/javascript; charset=utf-8"),
                "xterm.css": ("xterm.min.css", "text/css; charset=utf-8"),
                "addon-fit.js": ("addon-fit.min.js", "text/javascript; charset=utf-8"),
            }.get(u.path.removeprefix("/vendor/"))
            if not vendored:
                return self._json(404, {"error": "not found"})
            try:
                data = (Path(__file__).parent / "vendor" / "xterm" / vendored[0]).read_bytes()
            except OSError as e:     # vendor 文件缺失(半截检出):报错而不是裸崩
                return self._json(500, {"error": f"vendor 资源缺失: {e}"})
            self._respond(200, vendored[1], data, (("Cache-Control", "max-age=86400"),))
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self._cross_site():
            return self._json(403, {"error": "拒绝跨站请求:只接受本页面自己发出的操作"})
        lengths = [v.strip(" \t") for k, v in self.headers.items() if k.lower() == "content-length"]
        length = lengths[0] if lengths else "0"
        if ("Transfer-Encoding" in self.headers or len(lengths) > 1
                or not re.fullmatch(r"[0-9]+", length)):
            self.close_connection = True
            return self._json(400, {"error": "bad request framing"})
        length = length.lstrip("0") or "0"
        if len(length) > 8 or int(length) > 16 * 1024 * 1024:
            self.close_connection = True
            return self._json(413, {"error": "request body exceeds 16 MiB"})
        n = int(length)
        try:
            raw = self.rfile.read(n)
            if len(raw) != n:
                raise ValueError("incomplete request body")
            body = json.loads(raw.decode("utf-8")) if n else {}
            if not isinstance(body, dict):
                raise ValueError("JSON object expected")
        except (ValueError, RecursionError, OSError):
            self.close_connection = True
            return self._json(400, {"error": "expected a UTF-8 JSON object"})
        if self.path == "/api/run":
            return self._json(*_start_run(body))
        if self.path == "/api/resume":
            return self._json(*_start_resume(body))
        if self.path == "/api/plan":
            return self._json(*_start_plan(body))
        if self.path == "/api/models/refresh":
            return self._json(*_refresh_models())
        if self.path == "/api/model_defaults":
            return self._json(*_save_model_defaults(body))
        if self.path == "/api/feedback":
            return self._json(*_feedback_add(body))
        if self.path == "/api/stop":
            ws = Path(body.get("workspace") or (ROOT / "workspace")).expanduser().resolve()
            return self._json(*_stop(ws))
        if self.path == "/api/decide":
            return self._json(*_decide(body))
        if self.path == "/api/ask":
            return self._json(*_ask_request(body))
        if self.path == "/api/inject":
            return self._json(*_inject_prompt(body))
        if self.path == "/api/keys":
            return self._json(*_send_keys(body))
        if self.path == "/api/template":
            return self._json(*_save_template(body))
        if self.path == "/api/template_rename":
            return self._json(*_rename_template(body))
        if self.path == "/api/template_raw":
            return self._json(*_save_template_raw(body))
        if self.path == "/api/openws":
            return self._json(*_openws(body))
        if self.path == "/api/pickdir":
            return self._json(*_pick_dir(body.get("title", "")))
        if self.path == "/api/launch":
            t = body.get("template", "")
            if t not in _templates():
                return self._json(400, {"error": f"unknown template {t!r}"})
            try:
                return self._json(*_launch_role(t, body.get("role", ""), body.get("workspace") or None,
                                                 bool(body.get("relaunch")), bool(body.get("apply"))))
            except Exception as e:
                return self._json(400, {"error": str(e)})
        if self.path == "/api/open":
            s = body.get("session", "")
            if not _SESSION_RE.match(s) or not tmuxio.session_exists(s):
                return self._json(400, {"error": "session 不存在,先启动"})
            cols, rows = 200, 50
            try:
                cc = _load_council(body.get("template", ""), body.get("workspace") or None)
                cols, rows = cc.pane_width, cc.pane_height
            except Exception:
                pass
            note = _open_system_terminal(s, cols, rows)
            return self._json(200, ({"ok": True, "note": note} if note else {"ok": True}))
        self._json(404, {"error": "not found"})


def serve(port: int = 7787) -> None:
    # Classic stays at / and can open Studio against the very same sessions.
    from .studio import StudioHandler
    srv = ThreadingHTTPServer(("127.0.0.1", port), StudioHandler)
    print(f"cli-council 控制台: http://127.0.0.1:{port}   (仅本机可访问;Ctrl-C 停止)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
