# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""会话内换模型 / effort —— 不重启、不丢上下文(2026-10-09)。

此前网页的「应用并重启」= 杀掉会话按新命令重开,角色已有的对话全丢。各 CLI 其实都能在会话里换,但只能走
它们**仅本会话**的路径——铁律:绝不写用户 CLI 的全局默认(~/.claude/settings.json、~/.codex/config.toml、
~/.kimi-code/config.toml、~/.gemini/antigravity-cli/settings.json …)。

2026-10-09 在一次性 tmux socket 上逐个实测(只敲斜杠命令、不发 prompt,零 token;原始截屏在 tests/fixtures/switch-*):
  claude 2.1.295  `/model` 选单:↑/↓ 选模型、←/→ 调 effort、按 **s** →「Set model to X for this session only [with Y effort]」,
                  横幅随之重画,settings.json 不变。⚠ 直接 `/model <名>` 打印「saved as your default for new sessions」、
                  `/effort <档>` 同样写默认(实测把 settings.json 的 model / modelSettings 改了)——都不能用。
  kimi 2.1.1      `/model` 对话框:输入即过滤、←/→ 调 thinking、**Alt+S** →「Switched to X with thinking Y for this session only.」,
                  config.toml 不变;Enter 会改默认——不用。
  agy 1.3.2       `/model` 选单的 Enter 和直接的 `/effort <档>` 都写 ~/.gemini/antigravity-cli/settings.json 的 model
                  (实测「Model set to Gemini 3.1 Pro (Low)」「Effort set to medium」之后默认跟着变)→ 只能重启。
  codex 0.154.0   `/model` 选单只有 Enter,确认后打印「Saved default model and reasoning effort」= 写 config.toml → 只能重启。
  muse 1.4.4      `/model` 选单的 Enter 写 settings.json 的 model、`/effort` 写 model_reasoning_efforts(都实测),没有「仅本会话」;
                  但 `muse resume <id> --model X -c 'reasoning_effort="Y"'` 会把对话原样续上并按新开关跑(实测:状态栏变成新的
                  模型·effort、之前的回答还在)→ 走「/quit 再续开」,对话由 muse 自己恢复。⚠ effort 必须用 `-c`(仅本次运行):
                  `--reasoning-effort` 开关启动即写 settings.json 的全局默认(实测),adapters 已改用 `-c`。

接口:switch(io, cli, model, effort, launch_line="") -> ""(成功)或失败原因;io 是 PaneIO(tmux),测试用假的。
失败时按 Esc 关掉选单——会话保持原样,从不留下一个打开的选单。
"""
from __future__ import annotations

import json
import re
import time
import tomllib
from pathlib import Path

from . import tmuxio


class PaneIO:
    """一个窗格的读屏/按键(都走 tmuxio;粘贴与逐字输入都带 DEAD 护栏:裸 shell 不敲)。"""

    def __init__(self, session: str, socket: str = tmuxio.SOCKET):
        self.session, self.socket = session, socket

    def screen(self) -> str:
        return tmuxio.capture(self.session, socket=self.socket, lines=80)

    def key(self, key: str) -> None:
        tmuxio.send_key(self.session, key, socket=self.socket)

    def line(self, text: str) -> None:            # 一条斜杠命令 + Enter
        tmuxio.paste_text(self.session, text, socket=self.socket, submit=True)

    def literal(self, text: str) -> None:         # 往搜索框里打字,不按 Enter
        tmuxio.send_literal(self.session, text, socket=self.socket)

    def shell_line(self, command: str) -> None:   # CLI 退出后往 shell 里敲一条启动命令(等 shell 提示符出现)
        tmuxio.type_command(self.session, command, socket=self.socket)

    def is_shell(self) -> bool:
        return tmuxio.is_shell(self.session, socket=self.socket)

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)


def _until(io, pred, timeout: float, step: float = 0.3):
    """轮询读屏直到 pred(screen) 为真;返回 (screen, pred 的结果)。按次数轮询(不看墙钟),测试里 wait 可为空操作。"""
    screen, hit = "", None
    for _ in range(max(1, int(timeout / step))):
        screen = io.screen()
        hit = pred(screen)
        if hit:
            return screen, hit
        io.wait(step)
    return screen, None


# ---------------------------------------------------------------- 哪些 CLI 能在会话内换
_UNSUPPORTED = {
    "codex": "codex 的 /model 选单只有「Enter 确认」,确认即写 ~/.codex/config.toml 的全局默认"
             "(实测打印 Saved default model and reasoning effort)——铁律不碰全局配置,只能重启",
    "agy": "agy 的 /model 选单和 /effort 都会写 ~/.gemini/antigravity-cli/settings.json 的默认模型(实测)"
           "——铁律不碰全局配置,只能重启",
    "gemini": "gemini 未实测会话内切换——只能重启",
    "other": "自定义 CLI 不知道怎么在会话内换——只能重启",
    "echo": "echo 测试角色没有模型可换",
}


def supported(cli: str) -> bool:
    return cli in _SWITCHERS


def unsupported_reason(cli: str) -> str:
    return _UNSUPPORTED.get(cli, f"{cli} 未实测会话内切换——只能重启")


# 0.16.22 之前记录的 muse 启动命令用的是 `--reasoning-effort X`(它会写全局默认,已改成 -c);老会话的记录里还是这个样子,
# 比对时同样当作 effort 段去掉,这样下次启动能续开而不是重建
_LEGACY_EFFORT = {"muse": re.compile(r"\s--reasoning-effort\s+\S+(?=\s)")}


def _strip_model_effort(ad, cmd: str) -> str:
    """把启动命令里的模型、effort 段去掉,剩下的是"身份其余部分"(权限、MCP、hooks…)。"""
    s = f" {cmd} "
    if ad.model_flag:
        s = re.sub(rf"\s{re.escape(ad.model_flag)}\s+\S+(?=\s)", " ", s)
    if ad.effort_tpl and "{}" in ad.effort_tpl:
        pre, suf = ad.effort_tpl.split("{}", 1)
        s = re.sub(rf"\s{re.escape(pre)}.+?{re.escape(suf)}(?=\s)", " ", s)
    legacy = _LEGACY_EFFORT.get(ad.key)
    if legacy is not None:
        s = legacy.sub(" ", s)
    return " ".join(s.split())


def only_model_effort_changed(ad, old_cmd: str, new_cmd: str) -> bool:
    """两条启动命令是否**只**在模型 / effort 上不同(其余开关一字不差)。相同命令返回 False(没什么可换)。"""
    if not old_cmd or not new_cmd or old_cmd.strip() == new_cmd.strip():
        return False
    return _strip_model_effort(ad, old_cmd) == _strip_model_effort(ad, new_cmd)


# ---------------------------------------------------------------- claude
CLAUDE_ALIASES = Path.home() / ".cache" / "cli-council" / "claude-aliases.json"
_CL_OPEN = "s to use this session only"
_CL_ROW = re.compile(r"^\s*(?P<cur>❯\s*)?(?:[↑↓]\s*)?(?P<n>\d+)\.\s+(?P<name>\S.*?)(?:\s+✔)?(?:\s{2,}.*)?$", re.M)
_CL_GAUGE = re.compile(r"^\s*[^\w\s]*\s*(?P<lvl>low|medium|high|xhigh|max)\s+effort\b.*←/→", re.M | re.I)
_CL_DONE = re.compile(r"Set model to .+? for this session only")
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")      # /effort 报的合法档位顺序(2026-10-09 实测)


def _claude_target(model: str):
    """模型字段 → 选单里要找的行。返回 (家族, 版本) ;版本 "" = 该家族最新(选单按新→旧排,取编号最小的)。"""
    m = model.strip().lower()
    if m == "best":
        # Use only Council's existing, resolved alias. Never guess from picker order.
        try:
            aliases = json.loads(CLAUDE_ALIASES.read_text())
            m = str(aliases.get("best") or "").strip().lower() if isinstance(aliases, dict) else ""
        except (OSError, ValueError):
            return None
        if not m.startswith("claude-"):
            return None
    if m == "default":
        return ("default", "")
    mm = re.fullmatch(r"(?:claude-)?([a-z][a-z0-9]*)(?:-(\d{1,3})(?:-(\d{1,3}))?)?(?:-\d{8})?(?:\[\w+\])?", m)
    if not mm:
        return None
    fam, maj, mn = mm.groups()
    return (fam, (f"{maj}.{mn}" if mn else maj) if maj else "")


def _cl_rows(screen: str):
    return [(int(m.group("n")), m.group("name").strip(), bool(m.group("cur"))) for m in _CL_ROW.finditer(screen)]


def _cl_pick(rows, target):
    fam, ver = target
    cands = []
    for n, name, _ in rows:
        low = name.lower()
        if fam == "default":
            if low.startswith("default"):
                cands.append(n)
        elif ver:
            if low == f"{fam} {ver}":
                cands.append(n)
        elif re.fullmatch(rf"{fam} [\d.]+", low):
            cands.append(n)
    return min(cands) if cands else None


def _claude(io, model: str, effort: str) -> str:
    target = _claude_target(model) if model.strip() else None
    if model.strip() and target is None:
        if model.strip().lower() == "best":
            return "本地清单没有解析出 best,请指定具体型号"
        return f"不认识的 claude 模型名 {model!r}(可用家族名、default 或 claude-<家族>-<版本>)"
    eff = effort.strip().lower()
    if eff and eff not in CLAUDE_EFFORTS:
        return f"claude 的 effort 只认 {'/'.join(CLAUDE_EFFORTS)},不认 {effort!r}"
    done_before = len(_CL_DONE.findall(io.screen()))
    io.line("/model")
    screen, ok = _until(io, lambda s: _CL_OPEN in s, 10)
    if not ok:
        return "claude 的 /model 选单 10 秒内没有打开"
    try:
        if target:
            for _ in range(40):
                rows = _cl_rows(screen)
                cur = next((n for n, _, c in rows if c), None)
                hit = _cl_pick(rows, target)
                if hit is not None and cur == hit:
                    break
                io.key("Down" if hit is None or cur is None or hit > cur else "Up")
                io.wait(0.25)
                screen = io.screen()
            else:
                return f"claude 的 /model 选单里找不到 {model!r}"
        if eff:
            for _ in range(8):
                g = _CL_GAUGE.search(screen)
                if not g:
                    return "claude 的 /model 选单里没看到 effort 标尺(这个模型可能不支持 effort)"
                cur = g.group("lvl").lower()
                if cur == eff:
                    break
                io.key("Right" if CLAUDE_EFFORTS.index(eff) > CLAUDE_EFFORTS.index(cur) else "Left")
                io.wait(0.25)
                screen = io.screen()
            else:
                return f"claude 的 effort 标尺调不到 {eff}"
        io.key("s")
        screen, ok = _until(io, lambda s: len(_CL_DONE.findall(s)) > done_before, 10)
        if not ok:
            return "按 s 之后 10 秒内没看到「Set model to … for this session only」"
        return ""
    except Exception:
        io.key("Escape")
        raise
    finally:
        if _CL_OPEN in io.screen():          # 任何失败都把选单关掉
            io.key("Escape")


# ---------------------------------------------------------------- kimi
KIMI_EFFORTS = ("max", "high", "low")
KIMI_MODE = r"(?:Always Ask|Ask When Needed|Never Ask)"
KIMI_NAME = r"K\d[\w.-]*(?: [A-Za-z0-9][\w.-]*){0,4}?"
KIMI_STATUS = re.compile(
    rf"{KIMI_MODE}[ \t]+(?P<model>{KIMI_NAME})(?P<thinking>[ \t]+thinking(?::[ \t]*(?P<effort>\w+))?)?"
    r"(?=[ \t]{2,}|[ \t]*$|[ \t]+[~/])", re.I | re.M)
_KM_OPEN = "Alt+S session-only"
_KM_ROW = re.compile(r"^\s*(?P<cur>[❯›▶>]\s+)?(?P<name>\S.*?)\s{2,}(?P<prov>\S.*?)(?:\s+← current)?\s*$")
_KM_DONE = re.compile(
    r"(?:Switched to .+? for this session only|Thinking set to \w+ for this session only"
    r"|Already using .+? with thinking \w+)\.?", re.I)
_KM_CONFIRM = re.compile(
    r"(?im)^[\s│┃]*?(?:confirm (?:the )?(?:model switch|switch(?:ing)? (?:model|to))"
    r"|switch (?:the )?models?\?|switch to [^\n]+\?|(?:changing|switching) (?:the )?models? (?:will|may)"
    r"|are you sure you want to switch|model switch confirmation)")
KIMI_CONFIG = Path.home() / ".kimi-code" / "config.toml"


def _kimi_model_config(model: str) -> dict:
    try:
        info = tomllib.loads(KIMI_CONFIG.read_text()).get("models", {}).get(model)
        return info if isinstance(info, dict) else {}
    except (OSError, ValueError, AttributeError):
        return {}


def _kimi_display(model: str) -> str:
    return str(_kimi_model_config(model).get("display_name") or model.rsplit("/", 1)[-1])


def _km_dom(screen: str) -> bool:
    return "Select a model" in screen and "Session only" in screen


def kimi_model_menu(screen: str) -> bool:
    """Recognize both picker layouts without treating a quoted /model command as a menu."""
    return (_KM_OPEN in screen or _km_dom(screen)
            or ("Select a model" in screen and bool(_km_rows(screen))))


def _km_rows(screen: str):
    """Read visible model rows, ignoring controls, tabs, headings and the effort gauge."""
    dom = _km_dom(screen)
    out, inside = [], False
    for ln in screen.splitlines():
        t = ln.strip("│┃ ")
        if dom and "Select a model" in t:
            inside = True
            continue
        if t.startswith("All "):
            inside = True
            continue
        if not inside:
            continue
        if t.startswith("Thinking") or "Session only" in t:
            break
        if (not t or t.startswith(("Search:", "Tab ", "↑↓", "Esc ", "Apply "))
                or re.fullmatch(r"\d+\s*/\s*\d+", t)):
            continue
        m = _KM_ROW.match(t)
        if m and (not dom or re.match(r"K\d", m.group("name"), re.I) or m.group("cur")):
            out.append((m.group("name").strip(), bool(m.group("cur"))))
        elif dom and (m := re.fullmatch(rf"([❯›▶>])?\s*({KIMI_NAME})(?:\s+← current)?", t, re.I)):
            out.append((m.group(2), bool(m.group(1))))
    return out


_KM_GAUGE = re.compile(r"^\s*(?:\[\s*\w+\s*\]|\w+)(?:\s+(?:\[\s*\w+\s*\]|\w+))+\s*$")   # 「  [ Low ]    High      Max」


def _km_gauge(screen: str):
    """thinking 标尺:返回 (档位列表, 当前档位) ,都小写;对话框里没有就 (None, None)。标尺是「Thinking」那行的下一行。"""
    lines = screen.splitlines()
    for i, ln in enumerate(lines):
        if re.match(r"^Thinking(?:\s*\(|$)", ln.strip("│┃ ")) and i + 1 < len(lines):
            g = lines[i + 1].strip("│ ")
            if _KM_GAUGE.match(g):
                levels = [w.lower() for w in re.findall(r"\w+", g)]
                cur = re.search(r"\[\s*(\w+)\s*\]", g)
                return levels, (cur.group(1).lower() if cur else None)
    return None, None


def _kimi(io, model: str, effort: str) -> str:
    effort = effort.strip().lower()
    if effort and effort not in KIMI_EFFORTS:
        return "Kimi 的会话推理强度可选 low、high 或 max"
    if not (model.strip() or effort):
        return "kimi:没有要换的模型或推理强度"
    before = io.screen()
    if kimi_model_menu(before) or _KM_CONFIRM.search(before):
        return "Kimi 中已有选择或确认对话框，请先手动处理"
    status = list(KIMI_STATUS.finditer(before))
    footer = status[-1] if status else None
    if not model and not footer:
        return "无法核实 Kimi 当前模型"
    info = _kimi_model_config(model) if model else {}
    supported = info.get("support_efforts")
    if effort and isinstance(supported, list) and effort not in supported:
        return f"Kimi 模型 {model} 不支持 {effort}"
    want = (str(info.get("display_name") or model.rsplit("/", 1)[-1]) if model else footer["model"]).lower()
    keep = (footer["effort"] or ("on" if footer["thinking"] else "off")) if footer else ""
    target = effort or keep.lower()
    prior = _KM_DONE.findall(before)

    def completion(screen):
        if _KM_CONFIRM.search(screen):
            return "confirm"
        if not kimi_model_menu(screen):
            receipts = _KM_DONE.findall(screen)
            if receipts and receipts != prior and receipts.count(receipts[-1]) > prior.count(receipts[-1]):
                return "done"
        return ""

    try:
        io.line("/model")
        screen, ok = _until(io, kimi_model_menu, 10)
        if not ok:
            return "kimi 的 /model 对话框 10 秒内没有打开"
        # The DOM picker need not offer a search field. Only navigate visible rows there.
        if not _km_dom(screen) or "Search:" in screen:
            io.literal(want)
            io.wait(0.6)
            screen = io.screen()
        for _ in range(12):
            rows = _km_rows(screen)
            names = [n.lower() for n, _ in rows]
            if not kimi_model_menu(screen) or want not in names:
                return f"kimi 的 /model 对话框里找不到 {model!r}(显示名 {want!r};看到:{names})"
            cur = next((i for i, (_, c) in enumerate(rows) if c), None)
            idx = names.index(want)
            if cur == idx:
                break
            io.key("Down" if cur is None or idx > cur else "Up")
            io.wait(0.25)
            screen = io.screen()
        else:
            return f"kimi 的 /model 对话框里光标到不了 {want!r}"
        for _ in range(8):
            if not kimi_model_menu(screen) or not any(c and n.lower() == want for n, c in _km_rows(screen)):
                return "Kimi 模型选择已改变，请检查终端"
            levels, current = _km_gauge(screen)
            if not target or not levels or current is None or target not in levels:
                if effort:
                    return f"Kimi 选择器无法确认推理强度 {effort}"
                break
            if current == target:
                break
            io.key("Right" if levels.index(target) > levels.index(current) else "Left")
            io.wait(0.25)
            screen = io.screen()
        else:
            return "无法核实 Kimi 的推理强度"
        io.key("M-s")  # Alt+S only. Enter would change the CLI's global default.
        screen, outcome = _until(io, completion, 10)
        if outcome == "confirm":
            return "Kimi 要求确认切换，已取消，请手动检查会话"
        if outcome != "done":
            return "按 Alt+S 后未收到 Kimi 的会话切换回执"
        return ""
    finally:
        # A cancelled confirmation can reveal the picker underneath it.
        for _ in range(2):
            remaining = io.screen()
            if not (_KM_CONFIRM.search(remaining) or kimi_model_menu(remaining)):
                break
            io.key("Escape")
            io.wait(0.2)


# ---------------------------------------------------------------- muse(/quit 后 `muse resume <id>` 带新开关续开)
_MU_QUIT_ID = re.compile(r"run muse resume ([0-9a-f-]{36})")        # 退出时:「To continue this session, run muse resume <id>」
_MU_STATUS = re.compile(r"^\s*muse-[\w.\-]+\s+·.*·\s*(YOLO|on-request|never|untrusted|read-only)\b", re.M)


def _muse(io, model: str, effort: str, launch_line: str) -> str:
    """muse 的 /model、/effort 都写全局默认,但 `muse resume <id>` 会把对话原样续上、并接受新的 --model /
    --reasoning-effort(2026-10-09 实测)。所以:/quit(屏上打印 session id)→ 同一窗格里敲 `muse resume <id> …新开关…`。
    没发过 prompt 的会话 muse 不保留、退出时也不打印 id——那也没有上下文可丢,直接按新开关新开。"""
    cmd = launch_line.strip()
    if not re.match(r"muse(\s|$)", cmd):
        return "muse:没有新的启动命令可续开"
    ids_before = len(_MU_QUIT_ID.findall(io.screen()))
    try:
        io.line("/quit")
    except RuntimeError as e:
        return f"muse 没在跑,敲不了 /quit({e})"
    screen, ok = _until(io, lambda s: io.is_shell(), 30)
    if not ok:
        return "muse 在 /quit 之后 30 秒还没退回 shell"
    ids = _MU_QUIT_ID.findall(screen)
    sid = ids[-1] if len(ids) > ids_before else ""
    resume_cmd = re.sub(r"^muse(?=\s|$)", f"muse resume {sid}", cmd, count=1) if sid else cmd
    try:
        io.shell_line(resume_cmd)
    except RuntimeError as e:
        return f"续开命令敲不进去({e})"
    screen, ok = _until(io, lambda s: bool(_MU_STATUS.search(s)) and (not sid or f"resumed session {sid}" in s), 90)
    if not ok:
        return f"敲了「{resume_cmd}」,90 秒内没见到 muse 的状态栏" + ("和「resumed session」" if sid else "")
    return ""


_SWITCHERS = {"claude": _claude, "kimi": _kimi, "muse": _muse}


def switch(io, cli: str, model: str, effort: str, launch_line: str = "") -> str:
    """把 cli 的会话换到 model / effort(空字符串 = 不动),上下文保留。返回 "" 表示成功,否则是原因(会话保持原样)。
    launch_line = 按新设置拼好的完整启动行(muse 续开时要用;claude/kimi 不看)。"""
    fn = _SWITCHERS.get(cli)
    if fn is None:
        return unsupported_reason(cli)
    if fn is _muse:
        return _muse(io, model or "", effort or "", launch_line or "")
    return fn(io, model or "", effort or "")
