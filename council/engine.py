# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Cli-Council coordinates real CLI sessions with paced dispatch.

Dispatch constraints:
  1. SERIAL BY DEFAULT. Wait for the active turn before sending another.
     One exception, off unless the template asks for it (2026-11-23): flow entries marked
     `parallel = true` work at the same time, the way a person keeps several terminals busy:
     dispatches still go out one at a time with the pacing gap between, without waiting for
     the one before to finish. A role (one terminal session) is never in a group twice.
     The rule is per run. Runs in different workspaces have their own terminals and may go on
     at the same time, like two desks of work (2026-11-23); one workspace still has one run.
  2. INTER-TURN PACING. A mandatory gap (+jitter) between turns; cannot be set to 0.
  3. RATE LIMITS. Pause for a decision by default. Recheck the target, report and
     cancellation state before any policy-authorized resend.
  4. NO NETWORK/CREDENTIAL TRICKS. The engine never touches proxy/VPN env, never copies
     or rotates credentials. It drives whatever is already logged in, as a human would.
  5. HARD CEILING. max_turns_per_run caps total turns even if config is misconfigured.

Architecture: P0 (roles are real CLI sessions), T1 (content via files),
T2 (pointer-line dispatch), T3 (readiness + DEAD guard + WAITING_HUMAN), T4 (nonce
completion via file+pane), T12 (append-only journal).

Execution modes include fixed rotation, scripted flow and a coordinator session.
All roles share a workspace. Visibility settings control the context in each prompt.
"""
from __future__ import annotations

from contextlib import contextmanager
import difflib
import fcntl
import hashlib
import json
import os
import random
import shlex
import re
import shutil
import sys
import tempfile
import threading
import tomllib
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from . import adapters, events, guidance, hostos, ledger, modeldefaults, quota, switching, tmuxio


# --------------------------------------------------------------------------- config
_NAME_RE = re.compile(r"^[A-Za-z0-9_\-]+\Z")
# 撞限判定只看屏幕末尾这么多行(当下状态,不翻历史),并隔这么久确认第二拍。
_LIMIT_WINDOW = 40
_LIMIT_WAIT_POLL = 15.0      # CLI 自己在等额度窗口时的轮询间隔(秒)
_AUTO_CONTINUE = re.compile(r"continuing automatically(?: at (\S+))?", re.I)
_RESET_CLOCK = re.compile(       # "resets 1am" / "resets at 3:30pm" / "try again at 2 PM" / "resets at 13:00"
    r"(?:reset(?:s)?|try again|available|retry)\W{0,3}(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b(?!\s*(?:hour|hr|min|day|week|month))", re.I)
_RESET_DELTA = re.compile(       # "resets in 2 hours 5 minutes" / "try again in 45 min"
    r"(?:reset(?:s)?|try again|available|retry)\W{0,3}in\s+(?:(\d+)\s*h(?:ours?|rs?)?)?\s*(?:(\d+)\s*m(?:in(?:ute)?s?)?)?", re.I)


def _parse_reset_time(text: str) -> float | None:
    """从撞限横幅里读"什么时候恢复"(本地时间的 epoch);读不到返回 None。
    时刻式("resets 1am"):今天该时刻,已过则明天;时长式("in 2 hours 5 minutes"):现在起算。"""
    m = _RESET_DELTA.search(text)
    if m and (m.group(1) or m.group(2)):
        return _now() + int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60
    m = _RESET_CLOCK.search(text)
    if not m:
        return None
    h, mi, ap = int(m.group(1)), int(m.group(2) or 0), (m.group(3) or "").lower()
    if ap == "pm" and h < 12:
        h += 12
    elif ap == "am" and h == 12:
        h = 0
    if not ap and m.group(2) is None:     # 裸 "resets 3" 不可信
        return None
    if h > 23 or mi > 59:
        return None
    lt = time.localtime()
    target = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0, -1))
    if target <= _now():
        target += 86400
    return target
_LIMIT_CONFIRM_WAIT = 5.0
# 撞限恢复 / 压缩之后重发本轮指针时附上的一句:它之前已经做了一部分
_RESUME_NOTE = " 本轮此前被中断:先检查哪些步骤已完成(含报告文件),不要重复。"


@dataclass
class Role:
    name: str
    cli: str
    prompt: str
    visibility: str = "full"        # "full" | "product_only"
    command: str = ""               # custom launch command; "" = the cli's default
    model: str = ""                 # 模型别名/全名(如 claude 的 opus/fable、kimi 的 k3)
    effort: str = ""                # 推理强度(claude: low..max / agy: low..high / codex: ultra 等);空=CLI 默认
    # 额度用尽时使用备选链。每项写 "模型" 或 "cli:模型[:effort]",
    # 例:["opus", "codex:gpt-6-astra:xhigh", "kimi:kimi-code/k3"]。按顺序换,换完仍撞限才停。
    fallback: tuple = ()
    # autonomy: "full"(默认:完全不问,claude=--dangerously-skip-permissions;2026-09-10 用户要求所有会话默认免问)
    #           | "workspace"(工作区内编辑自动放行+Bash/读取免问,区外编辑仍会问) | "ask"(一切照问)
    autonomy: str = "full"
    # strip_mcp:启动该角色的 CLI 时精简掉 MCP 服务器(见 adapters.no_mcp);由 load() 从 council 设置注入。
    strip_mcp: bool = False
    # 事件通道:CLI 自己把生命周期事件写进这个日志,引擎不必只靠读屏。
    # 由 load() 按工作区+角色名填成稳定路径;hooks_file 是给 claude 的独立 --settings 文件。
    event_log: str = ""
    hooks_file: str = ""
    # 项目级会话前缀(由 load() 按 workspace 路径哈希注入):不同项目的同名角色各有自己的
    # 终端会话,可同时存活、随项目切换而联动,不再互相杀(2026-09-01)。
    session_prefix: str = "cc"

    @property
    def session(self) -> str:
        return f"{self.session_prefix}_{self.name}"

    @property
    def legacy_session(self) -> str:
        """改名前的全局会话名——用于认领已有上下文的老会话。"""
        return f"cc_{self.name}"

    def launch_command(self) -> str:
        """启动命令。显式 command 优先(用户写死的最权威,原样使用);否则按 CLI 默认命令
        拼上 model / autonomy 开关(各 CLI 的开关名见 adapters,2026-09-01 逐个实测)。"""
        if self.command.strip():
            return self.command.strip()
        ad = adapters.get(self.cli)
        parts = [ad.launch]
        if self.model.strip():
            if not ad.model_flag:
                raise ValueError(
                    f"role {self.name!r}: cli={self.cli!r} 不支持 model 字段,"
                    f"请把选模型的参数写进 command")
            parts += [ad.model_flag, self.model.strip()]
        if self.effort.strip():
            if self.cli == "kimi":
                # Kimi accepts effort only in its session-local /model picker.
                if self.effort.strip().lower() not in switching.KIMI_EFFORTS:
                    raise ValueError(f"role {self.name!r}: Kimi effort 只支持 low、high 或 max")
            elif ad.effort_tpl:
                parts.append(ad.effort_tpl.format(self.effort.strip()))
            else:
                raise ValueError(f"role {self.name!r}: cli={self.cli!r} 没有 effort 命令行开关")
        if self.autonomy == "workspace":
            parts += list(ad.auto_workspace)
        elif self.autonomy == "full":
            parts += list(ad.auto_full)
        if self.strip_mcp and ad.no_mcp:
            parts += list(ad.no_mcp)
        # 事件钩子:只给 claude 挂一份**独立**的 settings(不碰用户自己的 ~/.claude/settings.json)
        if self.hooks_file and self.cli == "claude":
            parts += ["--settings", shlex.quote(self.hooks_file)]
        return " ".join(parts)

    def launch_line(self) -> str:
        """真正敲进 shell 的那一行 = 环境变量前缀 + 启动命令。

        前缀让 CLI 的 hook 知道"我是谁、事件写哪"。刻意用可见的前缀而不是 tmux set-environment:
        ① 窗格里原样可见(工具的一贯原则:你看得见我敲了什么);② set-environment 只影响之后
        新建的进程,对已经跑起来的那个 shell 无效。启动命令本身(= 会话身份)不含前缀,
        所以事件通道的上线不会让所有会话被判定"启动命令已变"而重建。"""
        cmd = self.launch_command()
        if not (self.event_log and self.cli != "echo"):
            return cmd
        env = events.env_for(self.name, self.cli, Path(self.event_log))
        return " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items()) + " " + cmd


@dataclass
class Council:
    workspace: Path
    roles: list[Role]
    order: list[str]
    coordinator: Role | None = None   # role1: directs the dialogue step by step
    # 发言剧本:每个条目=一次"出场"(role 可重复出现),各带这次出场专属的默认 prompt。
    # 有剧本时先按剧本走(有 coordinator 则每步再补全 briefing),走完仍未收敛才进入动态导演。
    flow: list = field(default_factory=list)          # [(role_name, step_prompt), ...]
    # 剧本模式下 coordinator 是否在每个角色出场前先插一个 turn 补 briefing。
    # 默认 False。每次出场前补充 briefing 会额外消耗一个 turn。
    # 需要它逐步补 briefing 时在模板里显式 briefing_each_step = true。
    coordinator_briefings: bool = False
    principles: str = ""              # 用户统一原则/必用 skills — 注入每一次发言的 prompt
    converge_guard: bool = True       # 收敛闸门:门控角色未 APPROVE 则驳回收敛宣告
    judge_screens: bool = True        # 规则认不出某角色的画面时,先请 coordinator(现成会话,零 API)看一眼再问人(2026-10-07)
    strip_mcp: bool = True            # 精简 MCP:launch 时给支持的 CLI 加 no_mcp(见 adapters),消除 MCP 认证噪音
    gate_role: str = ""               # 收敛门控角色;空=自动识别(名含 review / product_only)
    pane_width: int = 200             # tmux 窗格固定几何(T14);笔记本屏建议 140×40
    pane_height: int = 50
    max_rounds: int = 2
    until_converge: bool = False
    # BAN-SAFETY knobs (safe defaults; gap has a hard floor):
    gap_seconds: float = 25.0
    jitter_seconds: float = 10.0
    turn_timeout: float = 3600.0      # 2026-10-08:默认从 300 秒提到 1 小时——真 CLI 的一轮(写长文件、起草模板)常超 5 分钟,到点会被 Esc 打断
    ready_timeout: float = 90.0
    max_turns_per_run: int = 40
    # 撞限 / 额度将尽时怎么办:
    #   ask(默认)= 暂停,通知你,等你在网页上选;continue = 充值继续(立刻重发本轮指针);
    #   wait(pause 同义)= 等重置时刻(横幅 / codex 日志 / limit_retry_minutes)再从这一步继续;
    #   switch = 按该角色的 fallback 备选链换 AI;stop = 硬停留档。
    #   continue 连撞 3 次、wait 遇到额度耗尽型或等满 limit_max_waits 次、switch 没有可用备选 → 都改为问你。
    on_rate_limit: str = "ask"
    limit_retry_minutes: float = 60.0
    limit_max_waits: int = 8
    # rotate_roles 列出参与互换的角色。coordinator 写 ROTATE: yes 时,引擎在派发前
    # 让它们循环换位(每个角色接过前一位的 cli/模型/effort)。空 = 不启用。rotate_watch 是目标文件的
    # glob(相对工作区),引擎据此量"自上次互换以来正文改了多少"写进 coordinator 的提示词。
    rotate_roles: list = field(default_factory=list)
    rotate_watch: list = field(default_factory=list)
    # 并行组采用与 flow 等长的布尔表,True = 该条目与上一条同时跑(模板里写 parallel = true)。
    # 默认全 False = 严格串行,行为与此前完全一样。同一组里一个角色只能出现一次(一个终端一次干一件事),
    # 派发仍然一个一个发、之间照旧隔 pace();并行的只是"等它们干完"这一段。
    flow_parallel: list = field(default_factory=list)

    template_path: Path | None = None
    template_revision: tuple = ()

    GAP_FLOOR = 8.0                 # cannot pace faster than this, ever.

    def role(self, name: str) -> Role:
        for r in self.roles:
            if r.name == name:
                return r
        raise KeyError(f"role {name!r} not in template")

    def flow_group(self, fi: int) -> list[int]:
        """从剧本第 fi 条(0 起)开始的并行组:它自己 + 紧跟着的、标了 parallel 的条目。没标就只有它自己。"""
        out = [fi]
        while out[-1] + 1 < len(self.flow) and out[-1] + 1 < len(self.flow_parallel) and self.flow_parallel[out[-1] + 1]:
            out.append(out[-1] + 1)
        return out


def _parallel_clash(members: list) -> str:
    """members = [(role_name, cli), ...],一个并行组。返回不能并行的原因;可以并行返回空串。
    同一角色在组内只能出现一次。不同角色可以使用同一家 CLI。"""
    seen = set()
    for name, _cli in members:
        if name in seen:
            return f"角色 {name!r} 在同一个并行组里出现了两次(一个终端会话一次只能干一件事)"
        seen.add(name)
    return ""


def flow_parallel_error(entries: list) -> str:
    """entries = [(role_name, cli, parallel), ...],整本剧本。并行标记有错返回原因,没错返回空串。
    模板加载(load)与网页保存(webui._validate_template_data)共用,两边说的是同一句话。"""
    if entries and entries[0][2]:
        return "剧本第 1 条不能标「与上一条同时跑」(parallel = true):它前面没有可以一起跑的条目"
    i = 0
    while i < len(entries):
        j = i
        while j + 1 < len(entries) and entries[j + 1][2]:
            j += 1
        if j > i:
            why = _parallel_clash([(entries[k][0], entries[k][1]) for k in range(i, j + 1)])
            if why:
                return f"剧本第 {i + 1}–{j + 1} 条的并行组不成立:{why}"
        i = j + 1
    return ""


def ws_key(workspace) -> str:
    """工作区的指纹:它的终端会话名前缀,也是它的运行锁文件名。两处用同一个,不会各算各的。"""
    canonical = Path(workspace).expanduser().resolve()
    return "cc" + hashlib.sha1(str(canonical).encode()).hexdigest()[:6]


def _lock_holder(path: Path) -> dict | None:
    """一个锁文件 → 握着它的活 run:{pid, run_id, workspace, file};没人握着(文件不在、写坏、进程已死)是 None。
    别的用户的进程查不了(EPERM)也算活着。workspace 是 None = 0.16.3 之前的引擎写的锁,没记工作区。"""
    try:
        parts = path.read_text().split(maxsplit=2)
        pid, run_id = int(parts[0]), parts[1]
    except (OSError, ValueError, IndexError):
        return None
    try:
        os.kill(pid, 0)
    except PermissionError:
        pass
    except OSError:
        return None
    return {"pid": pid, "run_id": run_id, "workspace": parts[2].strip() if len(parts) > 2 else None, "file": path}


def live_runs(legacy: Path, lock_dir: Path) -> list[dict]:
    """正在跑的全部 run。legacy = 0.16.30 及更早那把全机一把的锁(升级时还在跑的老引擎握着它),
    lock_dir = 现在每个工作区一把的锁目录。"""
    files = [legacy] + (sorted(lock_dir.iterdir()) if lock_dir.is_dir() else [])
    return [r for r in map(_lock_holder, files) if r]


def live_run(legacy: Path, lock_dir: Path, workspace) -> dict | None:
    """这个工作区正在跑的 run;没有是 None。没记工作区的老锁当作哪个工作区都占着。"""
    own = _lock_holder(lock_dir / ws_key(workspace))
    if own:
        return own
    old = _lock_holder(legacy)
    return old if old and (old["workspace"] is None or Path(old["workspace"]).expanduser().resolve() == Path(workspace).expanduser().resolve()) else None


def load(config_path: Path, workspace: Path | None = None,
         task_override: str | None = None) -> tuple[Council, str]:
    source = Path(config_path).expanduser().resolve()
    raw, revision = _template_source(source)
    data = tomllib.loads(raw.decode())
    c = data.get("council", {})
    ws = Path(workspace or c.get("workspace", "./workspace")).expanduser().resolve()
    strip_mcp = bool(c.get("strip_mcp", True))   # 默认精简 MCP(消噪音);模板写 strip_mcp=false 可保留 MCP
    roles = [
        Role(
            name=r["name"], cli=r["cli"], prompt=r.get("prompt", ""),
            visibility=r.get("visibility", "full"),
            command=r.get("command", ""),
            model=r.get("model", ""),
            effort=r.get("effort", ""),
            autonomy=r.get("autonomy", "full"),
            fallback=tuple(str(x) for x in r.get("fallback", [])),
        )
        for r in data.get("roles", [])
    ]
    prefix = ws_key(ws)
    model_defaults = modeldefaults.load()      # 网页「运行配置」里设的各家默认模型(角色没写 model 时用)
    for r in roles:
        modeldefaults.apply(r, model_defaults)   # 放在下面 launch_command() 校验之前
        r.session_prefix = prefix
        r.strip_mcp = strip_mcp
        r.event_log = str(events.log_path(ws, r.name))
        r.hooks_file = str(ws / ".council" / "hooks" / f"claude-{r.name}.json")
        if not _NAME_RE.match(r.name):
            raise ValueError(f"角色名 {r.name!r} 非法:只允许 字母数字-_ (保护 tmux 会话名与页面)")
        if r.cli == "other" and not r.command.strip():
            raise ValueError(f"role {r.name!r}: cli=\"other\" 必须显式给出 command(含所需 flags)")
        if r.autonomy not in ("ask", "workspace", "full"):
            raise ValueError(f"role {r.name!r}: autonomy 只能是 ask|workspace|full")
        r.launch_command()   # 提前校验 model 与该 CLI 是否兼容,别等到启动才炸
    order = c.get("order") or [r.name for r in roles]
    names = [r.name for r in roles]
    clash = sorted({(a, b) for a in names for b in names if a != b and b.startswith(a)})
    if clash:
        # tmux 的 -t 是前缀匹配(tmux 3.4 实测):短名会话死后 has-session/send-keys 会命中长名会话,
        # 指令打进别的角色。会话名 = cc<hash>_<角色名>,所以只看角色名
        raise ValueError(f"角色名互为前缀 {clash}:tmux 按前缀匹配会话名,请改名(如 lead/leader → lead/leader2)")
    unknown = [n for n in order if n not in {r.name for r in roles}]
    if unknown:
        # 此前不校验:拼错名字要到 preflight 才以裸 KeyError 炸出来(2026-09-22)
        raise ValueError(f"order 引用了未定义的角色 {unknown}(模板里已定义: {[r.name for r in roles]})")
    rotate_roles = [str(x) for x in c.get("rotate_roles", [])]
    bad = [n for n in rotate_roles if n not in names]
    if bad:
        raise ValueError(f"rotate_roles 引用了未定义的角色 {bad}(coordinator 不参与互换)")
    if rotate_roles and (len(rotate_roles) < 2 or len(set(rotate_roles)) != len(rotate_roles)):
        raise ValueError(f"rotate_roles 至少要两个不重复的角色:{rotate_roles}")
    cd = data.get("coordinator", {})
    coordinator = None
    if cd.get("enabled"):
        coordinator = Role(name="_coordinator", cli=cd.get("cli", "claude"),
                           prompt=cd.get("prompt", ""), command=cd.get("command", ""),
                           model=cd.get("model", ""),
                           effort=cd.get("effort", ""),
                           autonomy=cd.get("autonomy", "full"),
                           fallback=tuple(str(x) for x in cd.get("fallback", [])),
                           session_prefix=prefix)
        modeldefaults.apply(coordinator, model_defaults)
        coordinator.strip_mcp = strip_mcp
        # 事件通道同样挂给 coordinator(2026-09-22):此前只有普通角色有 event_log/hooks_file,
        # 于是"CLI 报告 Stop 后 90 秒无合格报告就如实收尾""权限类 Notification 立刻等人"对
        # coordinator(决策/briefing/plan 起草)全部不生效——9-20 那次 coordinator 反问挂 7 分钟
        # 无人知,正是缺这条。coordinator 多为 claude,同样走独立 --settings,不碰用户全局配置。
        coordinator.event_log = str(events.log_path(ws, coordinator.name))
        coordinator.hooks_file = str(ws / ".council" / "hooks" / f"claude-{coordinator.name}.json")
        if coordinator.cli == "other" and not coordinator.command.strip():
            raise ValueError('coordinator: cli="other" 必须显式给出 command(含所需 flags)')
    known = {r.name for r in roles}
    flow = []
    for f in data.get("flow", []):
        rn = f.get("role", "")
        if rn not in known:
            raise ValueError(f"flow 条目引用了不存在的角色 {rn!r}")
        flow.append((rn, f.get("prompt", "")))
    flow_parallel = [bool(f.get("parallel", False)) for f in data.get("flow", [])]
    by_name = {r.name: r for r in roles}
    why = flow_parallel_error([(rn, by_name[rn].cli, par) for (rn, _p), par in zip(flow, flow_parallel)])
    if why:
        raise ValueError(why)
    council = Council(
        workspace=ws, roles=roles, order=order, coordinator=coordinator,
        template_path=source, template_revision=revision,
        principles=data.get("principles", ""),
        flow=flow,
        coordinator_briefings=bool(cd.get("briefing_each_step", False)),
        converge_guard=bool(c.get("converge_guard", True)),
        judge_screens=bool(c.get("judge_screens", True)),
        strip_mcp=strip_mcp,
        gate_role=str(c.get("gate_role", "")),
        pane_width=int(c.get("pane_width", 200)),
        pane_height=int(c.get("pane_height", 50)),
        max_rounds=int(c.get("max_rounds", 2)),
        until_converge=bool(c.get("until_converge", False)),
        gap_seconds=float(c.get("gap_seconds", 25.0)),
        jitter_seconds=float(c.get("jitter_seconds", 10.0)),
        turn_timeout=float(c.get("turn_timeout", 3600.0)),
        ready_timeout=float(c.get("ready_timeout", 90.0)),
        max_turns_per_run=int(c.get("max_turns_per_run", 40)),
        on_rate_limit=str(c.get("on_rate_limit", "ask")),
        limit_retry_minutes=float(c.get("limit_retry_minutes", 60.0)),
        limit_max_waits=int(c.get("limit_max_waits", 8)),
        rotate_roles=rotate_roles,
        rotate_watch=[str(x) for x in c.get("rotate_watch", [])],
        flow_parallel=flow_parallel,
    )
    task = task_override if task_override is not None else data.get("task", "")
    return council, task


# --------------------------------------------------------------------------- helpers
def _now() -> float:
    return time.time()


def _notify(title: str, msg: str) -> None:
    sys.stdout.write("\a")  # terminal bell
    sys.stdout.flush()
    hostos.notify(title, msg)


class DecisionConflict(ValueError):
    """The requested pause is no longer open for this answer (HTTP 409)."""


@contextmanager
def template_write_lock(directory: Path):
    """Cross-process lock. All template writers must lock the same parent directory."""
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def _save_json(path: Path, data: dict) -> None:
    _atomic_write(path, (json.dumps(data, ensure_ascii=False) + "\n").encode())


def read_pause(run_dir: Path) -> dict | None:
    """Atomic snapshot, including the latest receipt. None means no versioned pause file."""
    try:
        data = json.loads((Path(run_dir) / "pause.json").read_text())
    except FileNotFoundError:
        return None
    except ValueError as exc:
        raise DecisionConflict("暂停记录无法核实") from exc
    if not isinstance(data, dict) or data.get("run_id") != Path(run_dir).name:
        raise DecisionConflict("暂停记录与运行不匹配")
    if data.get("status") not in ("idle", "pending", "received", "accepted", "cancelled", "rejected"):
        raise DecisionConflict("暂停状态无法核实")
    if data["status"] == "pending":
        choices = data.get("allowed_choices")
        if (not isinstance(choices, list) or not choices or not all(isinstance(c, str) for c in choices)
                or not isinstance(data.get("pause_id"), str) or not re.fullmatch("[a-f0-9]{32}", data["pause_id"])
                or "decision" in data):
            raise DecisionConflict("暂停问题无法核实")
        if data.get("why") == "turn_ceiling" and any(
                type(data.get(k)) is not int for k in ("ceiling", "turns_done", "need")):
            raise DecisionConflict("暂停记录中的硬顶无法核实")
    return data


def _validate_answer(pause: dict, answer: dict) -> None:
    if any(not isinstance(answer.get(key), str) or not answer[key].strip()
           for key in ("request_id", "pause_id", "run_id")):
        raise DecisionConflict("需要运行、暂停和请求编号")
    if any(answer[k] != pause.get(k) for k in ("run_id", "pause_id")):
        raise DecisionConflict("运行或暂停已变更")
    choice, value = answer.get("choice"), answer.get("value")
    if choice not in pause["allowed_choices"]:
        raise DecisionConflict("本次暂停不接受此选项")
    if not isinstance(value, str):
        raise ValueError("回答必须是文本")
    if choice == "feedback" and not value.strip():
        raise ValueError("反馈不能为空")
    if choice == "switch" and value and not re.fullmatch(r"[\w.\-]+(:[\w.\-/]*){0,2}", value):
        raise ValueError("更换 AI 的写法是 cli[:模型[:effort]]")
    if choice == "raise":
        revision = answer.get("template_revision")
        if revision is not None and revision != pause.get("template_revision"):
            raise DecisionConflict("模板版本与暂停时不匹配")
        if pause.get("why") != "turn_ceiling":
            raise DecisionConflict("不是硬顶问题")
        minimum = max(pause["ceiling"] + 1, pause["turns_done"] + pause["need"])
        if not value.isdecimal() or int(value) < minimum:
            raise ValueError(f"新硬顶必须是至少 {minimum} 的整数")


def _receipt(answer: dict) -> dict:
    return {k: v for k, v in answer.items() if k not in ("value", "choice")}


def _read_claim(root: Path) -> dict | None:
    """Under the run lock, import a paired WebUI answer only once both files agree.
    An unbound plaintext answer must never answer a modern question.
    """
    pause = read_pause(root)
    body, sidecar = root / "decision", root / "decision.meta.json"
    if not pause or not body.exists():
        return pause
    try:
        if pause.get("status") != "pending":
            raise DecisionConflict("暂停已结束")
        meta = json.loads(sidecar.read_text())
        if not isinstance(meta, dict):
            raise DecisionConflict("缺少回答信息")
        _validate_answer(pause, meta)
        value = meta["value"]
        expected = meta["choice"] + (":" + value if value else "")
        if body.read_text().removesuffix("\n") != expected:
            raise DecisionConflict("回答内容与请求不一致")
    except (FileNotFoundError, ValueError):
        body.rename(root / f"decision.stale-{uuid.uuid4().hex}")
        return pause
    answer = {k: meta[k] for k in ("run_id", "pause_id", "request_id", "choice", "value")}
    answer.update(status="received", ok=True, template_updated=meta.get("template_updated") is True)
    pause = dict(pause, status="received", decision=answer)
    _save_json(root / "pause.json", pause)
    sidecar.unlink(missing_ok=True)
    body.unlink(missing_ok=True)
    return pause


def submit_decision(run_dir: Path, *, run_id: str, pause_id: str, request_id: str,
                    choice: str, value: str = "", template_revision: str | None = None) -> dict:
    """Claim one pending question. Callers select the live directory using the workspace lock.
    Retries with the same IDs and payload return the latest receipt, including after adoption.
    """
    root = Path(run_dir)
    if root.name != run_id or not isinstance(pause_id, str) or not re.fullmatch("[a-f0-9]{32}", pause_id):
        raise DecisionConflict("运行或暂停编号不匹配")
    if not isinstance(value, str):
        raise ValueError("回答必须是文本")
    answer = dict(run_id=run_id, pause_id=pause_id, request_id=request_id, choice=choice,
                  value=value.strip() if choice == "feedback" else " ".join(value.split()))
    if choice == "raise" and template_revision is not None:
        answer["template_revision"] = template_revision
    with template_write_lock(root):
        pause = _read_claim(root)
        used = root / f"decision.used-{pause_id}.json"
        if used.exists():
            prior = json.loads(used.read_text())
        elif pause and pause.get("pause_id") == pause_id:
            prior = pause.get("decision")
        else:
            raise DecisionConflict("提问已变更")
        if isinstance(prior, dict):
            if all(prior.get(k) == v for k, v in answer.items() if k != "template_revision"):
                return _receipt(prior)
            raise DecisionConflict("该问题已有回答")
        if not pause or pause.get("pause_id") != pause_id or used.exists():
            raise DecisionConflict("无法核实原回答")
        live = Engine.live_run(root.parents[2])
        control = root / "control"
        if (not live or live["run_id"] != run_id or pause.get("status") != "pending"
                or (control.exists() and "stop" in control.read_text())):
            raise DecisionConflict("该暂停已经结束")
        _validate_answer(pause, answer)
        answer.update(ok=True, status="received", template_updated=False)
        _save_json(root / "pause.json", dict(pause, status="received", decision=answer))
        return _receipt(answer)


def _template_source(path: Path) -> tuple[bytes, tuple]:
    with path.open("rb") as f:
        stat = os.fstat(f.fileno())
        raw = f.read()
    return raw, (stat.st_dev, stat.st_ino, hashlib.sha256(raw).hexdigest())


def _save_ceiling(council: Council, n: int) -> None:
    """Modify only the loaded [council] key, never a similar line in a multiline prompt."""
    path = council.template_path
    if path is None:
        raise ValueError("未绑定模板")
    with template_write_lock(path.parent):
        raw, revision = _template_source(path)
        if path.is_symlink() or revision != council.template_revision:
            raise ValueError("模板已更改,未覆盖")
        text = raw.decode()
        expected = tomllib.loads(text)
        section = expected.setdefault("council", {})
        exists = "max_turns_per_run" in section
        section["max_turns_per_run"] = n
        pattern = (r"^[ \t]*max_turns_per_run[ \t]*=[ \t]*(?P<number>\+?[\d_]+)" if exists else
                   r"^[ \t]*\[council\][ \t]*(?:#[^\r\n]*)?(?=\r?$)")
        for match in re.finditer(pattern, text, re.M):
            if exists:
                start, end = match.span("number")
                replacement = str(n)
            else:
                start = end = match.end()
                replacement = ("\r\n" if "\r\n" in text else "\n") + f"max_turns_per_run = {n}"
            changed = text[:start] + replacement + text[end:]
            try:
                if tomllib.loads(changed) != expected:
                    continue
            except ValueError:
                continue
            if _template_source(path)[1] != revision:
                raise ValueError("模板已更改,未覆盖")
            _atomic_write(path, changed.encode(), path.stat().st_mode & 0o777)
            council.template_revision = _template_source(path)[1]
            return
        raise ValueError("无法安全地只修改模板硬顶")


class AlreadyResumed(Exception):
    """A report or CLI continuation arrived between the resend check and a terminal write."""


class InputBlocked(Exception):
    def __init__(self, reason: str, pasted: bool):
        self.pasted = pasted
        super().__init__(reason)


class Stop(Exception):
    """Raised to unwind the run cleanly (rate limit, circuit breaker, user stop)."""


# ---- 模型互换的纯函数(2026-10-17;测试直接调用) ----
_VER_RE = re.compile(r"-v(\d+)(?=\.md$)")
_ROTATE_LINE = re.compile(r"^ROTATE:\s*(yes|true|1)\s*$", re.M | re.I)


def _latest_docs(workspace: Path, patterns) -> dict:
    """rotate_watch 匹配到的文件按"同一篇文档"分组(文件名去掉 -vN),每组只取版本号最大的一份:
    {组名: {"path": 相对路径, "text": 全文}}。这样 v11 → v12 换版本号不会被当成整篇重写。"""
    best: dict = {}
    for pat in patterns:
        for f in sorted(Path(workspace).glob(pat)):
            if not f.is_file():
                continue
            rel = f.relative_to(workspace)
            m = _VER_RE.search(f.name)
            key = str(rel.parent / _VER_RE.sub("", f.name))
            ver = int(m.group(1)) if m else -1
            if key not in best or ver > best[key][0]:
                best[key] = (ver, f, str(rel))
    out = {}
    for key, (_, f, rel) in best.items():
        try:
            out[key] = {"path": rel, "text": f.read_text(errors="replace")}
        except OSError:
            continue
    return out


def _body_change(base: dict, now: dict) -> dict:
    """两次快照(_latest_docs 的结果)之间正文改了多少:逐篇按行 diff,数增删的行。"""
    changed, docs = 0, []
    for key in sorted(set(base) | set(now)):
        a = (base.get(key) or {}).get("text", "").splitlines()
        b = (now.get(key) or {}).get("text", "").splitlines()
        if a == b:
            continue
        changed += sum(1 for ln in difflib.unified_diff(a, b, lineterm="", n=0)
                       if ln[:1] in "+-" and not ln.startswith(("+++", "---")))
        docs.append(key)
    total = sum(len((v or {}).get("text", "").splitlines()) for v in now.values())
    return {"changed": changed, "total": total, "docs": docs}


def _rotated(specs: list) -> list:
    """循环换位:每个角色接过前一位的 (cli, 模型, effort),第一位接最后一位的。"""
    return list(specs[-1:]) + list(specs[:-1]) if len(specs) > 1 else list(specs)


def _spec_str(spec) -> str:
    cli, model, effort = spec
    return ":".join(x for x in (cli, model or "默认", effort) if x)


# --------------------------------------------------------------------------- engine
# coordinator 的对话摘要长度保护(2026-09-20,见 Engine._reports_so_far 的事故说明)。
# ⚠ 一律按**字节**算,不是字符:中文一个字符 3 字节,按字符设 180k 会放行约 315KB,
# 照样撞破 Read 的 256KB 上限(2026-09-20 自查时发现)。实测那份摘要 115,751 字符 = 202,521 字节。
# 取 150KB:加上指令部分(约 15KB)后整个 prompt 文件仍显著低于 262,144。
_DIGEST_TOTAL_MAX = 150_000          # 字节
_DIGEST_RECENT_TURNS = 6      # 最近这些轮保留全文
_DIGEST_OLD_KEEP = 4_000      # 更早的每份报告保留的字符数
_VERDICT_LINE = re.compile(r"^\s*VERDICT:\s*\w+", re.I)
# Only a marker at the start of a line asks the operator. Accept Markdown bullets and
# emphasis, including when the question follows on the next line. ASK-PI: is a legacy alias.
_ASK_HUMAN = re.compile(r"^[ \t]*(?:[-*•>][ \t]*)?[`*_]{0,2}ASK-(?:HUMAN|PI)[`*_]{0,2}:[`*_]{0,2}[ \t]*(.*?)[ \t]*[`*_]{0,2}$", re.M | re.I)
# 请 coordinator 看一眼屏幕(2026-10-07):它回答一次的时限;它说 BUSY 后至少再等这么久才再看
_JUDGE_TIMEOUT = 240.0
_JUDGE_BUSY_WAIT = 300.0
# 起草一份完整模板至少给这么久(2026-10-08 15:31:空白底板没写 turn_timeout,引擎按 300 秒把正在起草的 coordinator 打断,
# 5 分钟的 token 白烧):模板写得再短,起草也不低于它
_PLAN_TIMEOUT = 3600.0
# 角色 prompt 里"到目前为止的对话"同样必须有上限(2026-10-02:validator 第 33 步的 prompt 271,233 字节,
# 此前 _shared_context 把每一轮每个角色的报告全文都拼进去,只有 coordinator 那份有保护)。
_CTX_RECENT = 6               # 最近这些份报告保留全文
_CTX_OLD_KEEP = 3_000         # 更早的每份保留的字节数(VERDICT 行始终保留)
_CTX_TOTAL_MAX = 120_000      # 整段的字节硬顶;整个 prompt 仍超 CLI 读取上限时再对半缩


def _verdict(text: str) -> tuple[str, str]:
    """Only a single, standalone protocol line outside Markdown examples is a vote."""
    votes = []
    fence = ""
    for line in text.splitlines():
        if fence:
            if re.fullmatch(r" {0,3}" + fence[0] + "{%d,}" % len(fence) + r"[ \t]*", line):
                fence = ""
            continue
        m = re.match(r" {0,3}(```+|~~~+)", line)
        if m:
            fence = m[1]
        elif re.match(r"^VERDICT[ \t]*:", line, re.I):
            m = re.fullmatch(r"VERDICT:[ \t]*(APPROVE|CHANGES)[ \t]*", line)
            if not m:
                return "", "VERDICT 格式不明确"
            votes.append(m[1])
    if len(votes) != 1:
        return "", "VERDICT 重复或冲突" if votes else "缺少独立的 VERDICT 行"
    return votes[0], "" if votes[0] == "APPROVE" else "VERDICT: CHANGES"


def _report_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


class Engine:
    # 并行组(Council.flow_parallel)用到的状态。放在类上当默认值:不走 __init__ 的裸实例(老测试)也有。
    _io_lock = threading.RLock()        # journal / status:几个组员的线程同时写,一行不能撕成两半
    _pause_lock = threading.RLock()     # 暂停面板一次只显示一个问题,组员排队等前一个问题答完
    _group_lock = threading.RLock()     # 并行组的组员各自在自己的线程里交稿记账(turn 数、检查点):一次只进一个
    _group_span = (0, 0)                # 正在跑的并行组占的 step 号(首, 尾);(0, 0) = 没有组在跑
    _group_live: frozenset = frozenset()   # 正在并行跑的那一组的角色名;空 = 没有并行组在跑(平时)
    _group_abort = ""                   # 某个组员的线程要求停 run(原因);其余组员下一次轮询就跟着停
    _dispatched_at: dict = {}           # 角色 → 它自己最近一次派发的墙钟时间(__init__ 里换成实例自己的)

    def __init__(self, council: Council, task: str, dry: bool = False,
                 resume_run_id: str | None = None, template: str = ""):
        self.c = council
        self.task = task
        self.dry = dry
        self.resume_run_id = resume_run_id
        self.template = template     # 记进检查点,resume 时才能沿用同一套角色
        self.run_id = resume_run_id or (
            time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6])
        self.state_dir = council.workspace / ".council" / "runs" / self.run_id
        self.rounds_dir = self.state_dir / "rounds"
        self.journal_path = self.state_dir / "journal.jsonl"
        self.status_path = self.state_dir / "status.txt"
        self.control_path = self.state_dir / "control"
        self._limit_waits: set = set()   # 已通报过的 (角色, 恢复时刻),只报一次
        self._limit_attempts: dict[str, int] = {}   # 角色 → 连续等窗口的次数(turn 成功即清零)
        self._limit_waited: dict[str, str] = {}     # 角色 → 已经等过一个窗口的那幅撞限画面(原样再见到不算新撞限)
        self._fallback_at: dict[str, int] = {}      # 角色 → 备选链已用到第几项
        self._events = events.Reader()              # CLI 事件通道(比读屏准;没有事件时自动退回读屏)
        self._dispatched_wall = 0.0                 # 最近一次派发的墙钟时间(判报告文件是不是这次写的)
        self._ready_panes: dict[str, tmuxio.Pane] = {}
        self._sent_panes: dict[str, tmuxio.Pane | None] = {}
        self._resending: dict[str, tuple[Path, str]] = {}
        self._dispatched_at = {}                    # 同上,按角色记:并行组里几个角色各有各的派发时间
        self._limit_prose: dict[str, dict] = {}     # 角色 → 派发前屏幕上就有的"像撞限"的行(它自己的正文,不是横幅)
        self._prose_noted: set = set()              # 本次派发已记过"是正文不是横幅"的角色(只记一次)
        self._quota_warned: set = set()             # 已就"额度将尽"处理过的角色(codex 每轮都可能再弹同一提示)
        self._ceiling_warned = False                # "快到 turn 硬顶"只通知一次
        self._judging = False                       # 正在请 coordinator 看屏幕(它自己的画面认不出时不能再请它)
        self.product_notes = council.workspace / "COUNCIL_NOTES.md"
        self.checkpoint_path = self.state_dir / "state.json"
        self.consecutive_fail = 0
        self.turns_done = 0
        self._resume: dict = {}

    # ---- checkpoint: 中断/恢复的唯一权威状态(2026-09-01) ----
    def save_checkpoint(self, **kw) -> None:
        """逐 turn 落盘可恢复状态。产出与报告本来就在盘上,这里只存'走到哪一步'。"""
        if self.dry:
            return
        st = {"run_id": self.run_id, "task": self.task, "order": self.c.order,
              "template": self.template,
              "turns_done": self.turns_done, "consecutive_fail": self.consecutive_fail,
              "workspace": str(self.c.workspace), "updated": time.strftime("%F %T"),
              # 手动活动侦测的基线(ledger.scan 用):council 最后看到的 git HEAD 与各终端日志大小
              "git_head": (ledger.git_state(self.c.workspace) or {}).get("head", ""),
              "pane_log_sizes": ledger.pane_log_sizes(self.c.workspace),
              "pane_content_sigs": ledger.pane_content_sigs(self.c.workspace)}
        st.update(kw)
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            # 原子写:同目录临时文件 → fsync → rename。此前直接 write_text,写到一半断电/被杀会留下半个 JSON,
            # 续跑读不出来就静默从头重跑(多出真实厂商调用)
            tmp = self.checkpoint_path.with_name(self.checkpoint_path.name + ".tmp")
            with open(tmp, "w") as f:
                f.write(json.dumps(st, ensure_ascii=False, indent=2))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.checkpoint_path)
        except OSError as e:
            self.status(f"⚠ 检查点写入失败(不影响本 turn): {e}")

    def load_checkpoint(self) -> dict:
        try:
            text = self.checkpoint_path.read_text()
        except OSError:
            return {}
        try:
            d = json.loads(text)
        except json.JSONDecodeError as e:
            raise Stop(f"检查点 {self.checkpoint_path} 损坏({e}),拒绝续跑——否则会静默从头重跑;修好或改名后再续")
        self.turns_done = int(d.get("turns_done", 0))
        self.consecutive_fail = int(d.get("consecutive_fail", 0))
        self._resume = d
        return d

    def _latest_turns(self) -> dict:
        """Latest attempt per speaker. A new dispatch invalidates even a successful older vote."""
        attempts = {}
        try:
            lines = self.journal_path.read_text(errors="replace").splitlines()
        except OSError:
            return attempts
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict) or ev.get("kind") not in ("dispatch", "turn_done", "turn_adopted", "turn_timeout"):
                continue
            name, step = ev.get("role"), ev.get("round")
            if name not in self.c.order:
                continue
            sent, done = attempts.get(name, ({}, {}))
            if ev["kind"] == "turn_timeout":
                # A busy CLI may have produced a report worth keeping. It cannot vote.
                if sent and not done and step in (None, sent["round"]):
                    sent["timed_out"] = True
            elif not isinstance(step, int) or step < 1:
                attempts.pop(name, None)
            elif ev["kind"] == "dispatch":
                attempts[name] = (ev, {})
            elif sent.get("round") == step:
                attempts[name] = (sent, ev)
            else:
                attempts.pop(name, None)  # never fall back to an older turn after an orphan receipt
        return attempts

    def _last_result_from_disk(self, role_name: str, step: int, attempts=None) -> dict | None:
        if not role_name or role_name not in self.c.order:
            return None
        if attempts is None:
            attempts = self._latest_turns()
        sent, done = attempts.get(role_name, ({}, {}))
        ck = self._resume
        if (ck.get("last_role") == role_name and ck.get("last_step", ck.get("step")) == step
                and (ck.get("last_status", "ok") != "ok" or ck.get("run_id", self.run_id) != self.run_id)):
            return None
        if (sent.get("round") != step or not done or sent.get("timed_out")
                or any(ev.get("run_id", self.run_id) != self.run_id for ev in (sent, done))
                or bool(sent.get("dry")) != self.dry):
            return None
        status = done.get("status", "ok" if done["kind"] == "turn_adopted" else "")
        if status != "ok":
            return None
        path = self.rounds_dir / str(step) / f"{role_name}.report.md"
        try:
            text = path.read_text(errors="replace")
            modified = path.stat().st_mtime
        except OSError:
            return None
        nonce = sent.get("nonce")
        if nonce:
            if done.get("nonce", nonce) != nonce or not text.strip() or text.rstrip().splitlines()[-1] != nonce:
                return None
        else:
            start, finish = sent.get("t"), done.get("t")
            if not (isinstance(start, (int, float)) and isinstance(finish, (int, float))
                    and 0 < start <= finish and start - 2 <= modified <= finish + 2):
                return None   # pre-nonce runs need both a successful receipt and a fresh file
        if done.get("report_hash") and done["report_hash"] != _report_hash(text):
            return None
        verdict, reason = _verdict(text)
        return dict(role=role_name, round=step, status=status, report=text, verdict=verdict, reason=reason)

    # ---- persistence (T12) ----
    def journal(self, **event) -> None:
        event["t"] = _now()
        with self._io_lock:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with open(self.journal_path, "a") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def status(self, line: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        msg = f"[{stamp}] {line}"
        with self._io_lock:
            print(msg, flush=True)
            try:
                self.status_path.write_text(msg + "\n")
            except Exception:
                pass

    def stop_requested(self) -> bool:
        if self._group_abort:            # 并行组里有组员要求停 run:其余组员跟着停
            return True
        return self.control_path.exists() and "stop" in self.control_path.read_text()

    # ---- lifecycle ----
    def preflight(self) -> dict:
        gap = max(self.c.gap_seconds, self.c.GAP_FLOOR)
        if self.c.coordinator or self.c.flow or self.c.until_converge:
            # 动态/到收敛:轮次不可预知,唯一可靠口径是硬上限
            est_turns = self.c.max_turns_per_run
        else:
            est_turns = min(len(self.c.order) * self.c.max_rounds, self.c.max_turns_per_run)
        est_seconds = est_turns * (gap + self.c.jitter_seconds / 2)
        clis = sorted({self.c.role(n).cli for n in self.c.order}
                      | ({self.c.coordinator.cli} if self.c.coordinator else set()))
        return {
            "roles": len(self.c.order), "coordinator": bool(self.c.coordinator),
            "flow": len(self.c.flow), "until_converge": self.c.until_converge,
            "order": self.c.order, "rounds": self.c.max_rounds,
            "est_turns": est_turns, "gap_floor": gap, "clis": clis,
            "est_minutes": round(est_seconds / 60, 1),
            "workspace": str(self.c.workspace), "dry": self.dry,
            "vendor_contact": any(cli != "echo" for cli in clis),
        }

    def start_sessions(self) -> None:
        self.c.workspace.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # keep run state out of git if this is a repo
        gi = self.c.workspace / ".council" / ".gitignore"
        gi.parent.mkdir(parents=True, exist_ok=True)
        gi.write_text("*\n")
        launch_list = ([self.c.coordinator] if self.c.coordinator else []) + \
                      [self.c.role(n) for n in _unique(self.c.order)]
        if self.dry:
            for role in launch_list:
                self.status(f"[dry] would launch {role.name} ({role.cli}) in {role.session}")
                self.journal(kind="launch", role=role.name, cli=role.cli, dry=True)
            return
        for role in launch_list:
            ad = adapters.get(role.cli)
            # 项目级命名前的老会话:若工作目录与本工作区一致且 CLI 相符,认领改名而非杀掉——
            # 保住它已有的对话上下文(2026-09-01 迁移路径)。
            if (not tmuxio.session_exists(role.session)
                    and tmuxio.session_exists(role.legacy_session)):
                lp = tmuxio.pane_path(role.legacy_session)
                lc = tmuxio.session_cli(role.legacy_session)
                if lp and Path(lp).resolve() == self.c.workspace and lc in (role.cli, ""):
                    if tmuxio.rename_session(role.legacy_session, role.session):
                        self.status(f"认领旧会话 {role.legacy_session} → {role.session}(上下文保留)")
            if tmuxio.session_exists(role.session):
                tagged = tmuxio.session_cli(role.session)
                pane_ws = tmuxio.pane_path(role.session)
                if pane_ws and Path(pane_ws).resolve() != self.c.workspace:
                    # session belongs to ANOTHER workspace: relative pointers would
                    # resolve against the wrong directory — recreate (audit M3)
                    self.status(f"session {role.session} 的工作目录是 {pane_ws},"
                                f"非当前工作区 — 重建")
                    tmuxio.kill_session(role.session)
                    time.sleep(0.3)
                elif tagged != role.cli and (tagged or not self._legacy_cli(role)):
                    # Only adopt an untagged session with an identifiable foreground CLI.
                    self.status(f"session {role.session} runs '{tagged or '?'}' but role wants "
                                f"'{role.cli}' — recreating")
                    tmuxio.kill_session(role.session)
                    time.sleep(0.3)
                elif (tmuxio.session_launch(role.session)
                      and tmuxio.session_launch(role.session) != role.launch_command()):
                    # 启动命令变了。只改了模型/effort 且该 CLI 能在会话内换(council/switching.py:claude、kimi)
                    # → 在会话里换,上下文保住;否则(改了权限/启动命令、
                    # CLI 不支持)复用旧会话会让新设置静默失效,必须重建。仅在"已记录过启动命令"时才重建——
                    # 更早创建、没有记录的会话不强杀(2026-09-01)。
                    old = tmuxio.session_launch(role.session)
                    if self._switch_in_place(role, old):
                        self.journal(kind="launch", role=role.name, cli=role.cli, reused=True, switched=True)
                        time.sleep(0.6)
                        continue
                    self.status(f"session {role.session} 的启动命令已变:"
                                f"旧[{old}] → 新[{role.launch_command()}] — 重建以生效")
                    tmuxio.kill_session(role.session)
                    time.sleep(0.3)
                elif tmuxio.is_shell(role.session):
                    self.status(f"session {role.session} exists but CLI not running; relaunching")
                    self._prepare_hooks(role)
                    tmuxio.type_command(role.session, role.launch_line())
                    tmuxio.set_cli_tag(role.session, role.cli)
                    self.journal(kind="launch", role=role.name, cli=role.cli, reused=True)
                    time.sleep(0.6)
                    continue
                else:
                    self.status(f"session {role.session} exists; reusing")
                    tmuxio.set_cli_tag(role.session, role.cli)
                    self.journal(kind="launch", role=role.name, cli=role.cli, reused=True)
                    time.sleep(0.6)
                    continue
            self.status(f"launching {role.name} ({role.cli}) in {role.session}")
            self._prepare_hooks(role)
            tmuxio.new_session(role.session, [], str(self.c.workspace), env=ad.env,
                               cli_tag=role.cli, launch_tag=role.launch_command(),
                               width=self.c.pane_width, height=self.c.pane_height)
            time.sleep(0.4)
            tmuxio.type_command(role.session, role.launch_line())
            self.journal(kind="launch", role=role.name, cli=role.cli)
            time.sleep(0.6)  # stagger launches (never concurrent requests anyway)
        self._settle_launches(launch_list)

    def _prepare_hooks(self, role: Role) -> None:
        """启动前落地事件通道:建事件目录,给 claude 写那份独立 settings。失败不影响启动
        (事件通道只是"更准的信号",没有它一切退回读屏)。"""
        if not (role.event_log and events.available()):
            return
        try:
            Path(role.event_log).parent.mkdir(parents=True, exist_ok=True)
            if role.cli == "claude" and role.hooks_file:
                events.claude_settings(Path(role.hooks_file))
        except OSError as e:
            self.status(f"⚠ {role.name}: 事件通道准备失败({e}),本次退回纯读屏")

    def _settle_launches(self, roles, timeout: float = 30.0) -> None:
        """启动后立刻巡检各角色窗格,自动清掉可跳过的启动提示(trust 弹窗、codex 升级菜单、agy 调查),
        不等到派发前才处理——网页镜像里也就不会挂着弹窗等人(2026-09-16 用户反馈)。
        前 4 秒不判"就绪"(提示可能还没画出来);之后连续两拍就绪且不在等人的角色才不再巡检
        (kimi 的就绪正则很松,启动回显就能匹配,单拍判定会漏掉随后才弹出的 trust 框)。"""
        start = _now()
        pending = {r.name: r for r in roles}
        quiet: dict[str, int] = {}
        sent: dict[tuple, float] = {}      # 同一提示 5 秒内不重发(CLI 可能还没处理上一次按键)
        while pending and _now() - start < timeout:
            self._check_stop()
            for name, role in list(pending.items()):
                ad = adapters.get(role.cli)
                screen = tmuxio.capture(role.session, lines=60)
                hit = ad.dismissable(screen)
                if hit:
                    label, keys = hit
                    quiet[name] = 0
                    if _now() - sent.get((name, label), 0) < 5:
                        continue
                    sent[(name, label)] = _now()
                    self.status(f"↩  {role.name}: 自动处理启动提示「{label}」")
                    self.journal(kind="auto_dismiss", role=role.name, what=label)
                    for k in keys:
                        self._check_stop()
                        tmuxio.send_key(role.session, k)
                        time.sleep(0.4)
                    self._after_dismiss(role, label)
                    continue
                idle = ad.idle_re or ad.ready_re
                if _now() - start >= 4 and idle.search(screen) and not ad.is_waiting_human(screen):
                    quiet[name] = quiet.get(name, 0) + 1
                    if quiet[name] >= 2:
                        pending.pop(name)
                else:
                    quiet[name] = 0
            time.sleep(1.0)

    def ensure_ready(self, role: Role) -> None:
        ad = adapters.get(role.cli)
        if not self.dry:
            # ledger 第 1 层:窗格全量日志。放在这里而不是各个启动分支,是因为这是所有
            # 派发路径(新建/复用/认领/恢复/coordinator)的唯一汇合点;幂等,零成本。
            ledger.ensure_pane_log(self.c.workspace, role.session)
        end = _now() + self.c.ready_timeout
        last = None
        stable = 0
        busy_since = 0.0
        judged = 0
        tried_kimi_effort = False
        while True:
            self._check_stop()
            if _now() >= end:
                # 等满 ready_timeout 还认不出它是空闲还是在忙:以前在这里 Stop。现在(2026-10-07)先请 coordinator 看一眼
                # (它现成的会话,零 API;最多 3 次),它也说不清才问你并记住答案。
                verdict = self._judge_screen(role) if judged < 3 else ""
                judged += 1
                if verdict == "READY":
                    return
                if verdict == "BUSY":                 # 模型说它在忙:再等一阵(至少 5 分钟),到点规则还认不出就再看一眼
                    end = _now() + max(self.c.ready_timeout, _JUDGE_BUSY_WAIT)
                    last, stable, busy_since = None, 0, 0.0
                    continue
                if verdict == "WAITING":              # 模型说它在等人:通知你,等画面变了再看
                    self._wait_for_screen_change(role, "coordinator 看了它的画面:它在等人处理(权限/登录/菜单)")
                    end = _now() + self.c.ready_timeout
                    last, stable, busy_since = None, 0, 0.0
                    continue
                ad, end = self._ask_not_ready(role)
                if end is None:
                    return
                last, stable, busy_since = None, 0, 0.0
                continue
            if self.stop_requested():
                raise Stop("user stop")
            if not self._session_alive(role):
                # 会话没了就重建,不白等 ready_timeout(2026-10-05);重建也起不来才停,并说明原因
                self.status(f"⚠ {role.name}: tmux 会话 {role.session} 不存在 — 重建")
                self.journal(kind="session_gone", role=role.name, session=role.session, relaunch=True)
                if not self._launch_role_session(role, role.launch_command()):
                    raise Stop(f"{role.name}: 会话 {role.session} 消失且重建失败(窗格是裸 shell)")
                ad = adapters.get(role.cli)
                end = _now() + self.c.ready_timeout
                continue
            screen = tmuxio.capture(role.session)
            lim = self._cli_limit_state(role)
            if lim.startswith("waiting"):
                self._note_limit_wait(role, lim.partition(":")[2])
                end = _now() + self.c.ready_timeout
                time.sleep(_LIMIT_WAIT_POLL)
                continue
            # 派发前的画面里有撞限文案、但输入框已空闲:那是它上一轮的正文或处理过的旧横幅,不是"现在撞限"
            # (2026-10-02 coordinator 决策里写了一行 "Rate limit: the codex validator hit one.",引擎当成
            # 撞限白等了 1 小时)。真撞限会在派发之后重新显示出来,由 _await_completion 处理。
            if not lim and not ad.is_ready(screen) and self._limit_confirmed(role, ad):
                retry_at = self._handle_limit(role)
                self._wait_for_reset(role, retry_at)
                ad = adapters.get(role.cli)        # 可能已换 CLI
                end = _now() + self.c.ready_timeout
                continue
            hit = ad.dismissable(screen)      # 例:codex 的"有新版本"菜单——按键跳过,不算等人
            if hit:
                label, keys = hit
                self.status(f"↩  {role.name}: 自动跳过启动提示「{label}」")
                self.journal(kind="auto_dismiss", role=role.name, what=label)
                for k in keys:
                    self._check_stop()
                    tmuxio.send_key(role.session, k)
                    time.sleep(0.4)
                time.sleep(1.5)
                self._after_dismiss(role, label)    # codex 的"额度将尽"提示:按你设的默认做法处理(可能暂停等你)
                ad = adapters.get(role.cli)
                end = _now() + self.c.ready_timeout
                continue
            if ad.is_waiting_human(screen):
                self._handle_waiting(role, "startup interaction required")
                end = _now() + self.c.ready_timeout  # reset after human clears it
                continue
            if role.cli == "kimi":
                state, _ = adapters.kimi_composer(screen)
                if state == "draft":
                    # A plain capture cannot distinguish a prediction from a real draft.
                    verified = self._target_screen(role, tmuxio.pane_info(role.session))
                    if adapters.kimi_composer(verified)[0] == "empty":
                        screen, state = verified, "empty"
                if state not in ("empty", "busy"):
                    why = {"draft": "输入框里有未提交的草稿", "menu": "正在选择模型",
                           "unknown": "无法确认输入框为空"}[state]
                    self._handle_waiting(role, f"Kimi: {why},请处理原终端")
                    end, last, stable = _now() + self.c.ready_timeout, None, 0
                    continue
            key = ad.quiesce_key(screen)       # 抹掉恒动装饰再比(codex 空闲页有微光动画)
            same, moved = last is not None and key == last, last is not None and key != last
            last = key
            ready = ad.is_ready(screen)
            busy = bool(ad.busy_re.search(screen))
            if (busy or (moved and not ready)) and (not busy_since or _now() - busy_since < self.c.turn_timeout):
                # 它还在干活,不是坏了:交了稿还在收尾时(2026-09-30 codex 写完报告又干了 9 分钟),
                # 此前 120 秒一到就 Stop,整个 run 被杀两次。忙着就接着等,最多等一个 turn_timeout(然后问你)。
                # "画面还在变"也算忙:compacting、thinking、各家的动画措辞不同,忙碌指纹认不全——认不全的
                # 以前都成了 "not ready within 120s"。
                if not busy_since:
                    busy_since = _now()
                    self.status(f"…  {role.name}: 还在忙上一件事({'忙碌标记' if busy else '画面还在变'}),等它忙完再派")
                    self.journal(kind="wait_busy", role=role.name, how="busy_re" if busy else "motion")
                end = max(end, _now() + self.c.ready_timeout)   # 只延后,不缩短你在暂停面板里给的"再等"窗口
                stable = 0
                time.sleep(3)
                continue
            if ready:
                stable = stable + 1 if same else 0
                if stable >= 2:          # quiescent + ready fingerprint
                    if role.cli == "kimi":
                        pane = tmuxio.pane_info(role.session)
                        if not pane:
                            self._handle_waiting(role, "无法核实 Kimi 窗格")
                            continue
                        effort = role.effort.strip().lower()
                        if effort and not role.command.strip():
                            verified = self._target_screen(role, pane)
                            status = list(switching.KIMI_STATUS.finditer(verified))
                            if not status or adapters.kimi_composer(verified)[0] != "empty":
                                raise Stop("review required: 无法核实 Kimi 输入框或当前推理强度")
                            if (status[-1]["effort"] or "").lower() != effort:
                                if tried_kimi_effort:
                                    raise Stop("review required: Kimi 推理强度与请求不符")
                                tried_kimi_effort = True
                                self._check_stop()
                                why = switching.switch(switching.PaneIO(role.session), "kimi", "", effort)
                                if why:
                                    raise Stop(f"review required: Kimi 会话推理强度未确认，{why}")
                                end, last, stable = _now() + self.c.ready_timeout, None, 0
                                continue
                        self._ready_panes[role.name] = pane
                    return
            time.sleep(1.5)

    def _judge_screen(self, role: Role) -> str:
        """规则无法判断画面时，请 coordinator 的 CLI 会话协助分类。把那块屏幕的
        最后 40 行写进一份提示词,让它回答 READY / BUSY / WAITING / UNKNOWN(文件 .council/runs/<run>/judge/NNN-<角色>.md)。
        判 READY 时顺手把这个画面记进 guidance(以后不再问);其余交回 ensure_ready 处理。
        不用的情形:dry、模板关了 judge_screens、没有 coordinator、coordinator 是 echo、被看的就是 coordinator、正在判、
        并行组正在跑(coordinator 只有一个终端,几个组员的线程不能同时找它;组开跑前已逐个确认过就绪)。
        返回 verdict 或 ""(没判/没答上来)。"""
        coord = self.c.coordinator
        if (self.dry or not self.c.judge_screens or not coord or coord.cli == "echo" or coord.name == role.name
                or (coord.session and coord.session == role.session) or self._judging or self._group_live):
            return ""
        screen = tmuxio.capture(role.session)
        tail = "\n".join(screen.rstrip().splitlines()[-40:])
        if not tail.strip():
            return ""
        self._judging = True
        try:
            sd = self.state_dir / "judge"
            sd.mkdir(parents=True, exist_ok=True)
            used = [int(p.name[:3]) for p in sd.glob("[0-9][0-9][0-9]-*.prompt.md")]
            n = max(used, default=0) + 1                            # 续跑后接着编号,不覆盖上一个引擎进程留下的
            out = sd / f"{n:03d}-{role.name}.md"
            pf = sd / f"{n:03d}-{role.name}.prompt.md"
            nonce = f"CC-DONE-{uuid.uuid4().hex[:8]}"
            # 文件最后一行也要 token:_await_completion 认文件里的 token 最快最稳,只靠屏幕上打印的那行会慢且可能滚走
            pf.write_text(f"""# cli-council screen check — 判断另一个终端的状态(不是你的终端)

下面是角色 {role.name}({role.cli} CLI)的终端屏幕最后 {len(tail.splitlines())} 行的原文。只看这些文字,判断它现在处于哪种状态:
- READY   空闲:输入框空着、没有在生成、没有弹窗,可以给它发下一条指令
- BUSY    在干活:生成中、思考中、压缩上下文、跑工具、动画、刚结束还在收尾
- WAITING 在等人:权限/信任/登录弹窗、选择菜单、要人按键确认
- UNKNOWN 看不出来

不要碰那个终端,不要做任何别的事。把答案写入文件 {out},恰好三行:
STATE: <READY|BUSY|WAITING|UNKNOWN>
WHY: <一句话>
{nonce}
然后也在终端里单独打印这一行 token:{nonce}

```text
{tail}
```
""")
            self.status(f"🔎 {role.name}: 规则认不出它的画面,请 coordinator({coord.cli})看一眼")
            self.journal(kind="judge_dispatch", role=role.name, n=n)
            st = self._judge_turn(coord, pf, out, nonce)
            self.pace()                                            # 它也算一次派发:防封间隔照常
            txt = out.read_text(errors="replace") if out.exists() else ""
            m = re.search(r"^\s*STATE:\s*(READY|BUSY|WAITING|UNKNOWN)", txt, re.M | re.I)
            verdict = m.group(1).upper() if m else ""
            wm = re.search(r"^\s*WHY:\s*(.+?)\s*$", txt, re.M)
            why = wm.group(1) if wm else ""
            self.journal(kind="judge", role=role.name, n=n, status=st, verdict=verdict or "none", why=why[:160])
            self.status(f"🔎 coordinator 判定 {role.name}:{verdict or '没答上来'}{(' — ' + why[:80]) if why else ''}")
            if verdict == "READY":
                line, pattern = guidance.fingerprint(screen)
                note = f"coordinator 判定:{why}"[:200]
                if pattern and guidance.remember(role.cli, "ready", pattern, line, note, str(self.c.workspace)):
                    self.journal(kind="guidance", role=role.name, cli=role.cli, line=line, note=note)
                    self.status(f"📌 记住了:{role.cli} 的这种画面 = 空闲({line[:60]})")
            return verdict
        finally:
            self._judging = False

    def _judge_turn(self, coord: Role, prompt_file: Path, out: Path, nonce: str) -> str:
        """让 coordinator 回答一次屏幕判断:派发指针、等它写完(用 judge 自己的短超时,不是整个 turn_timeout)。"""
        self.ensure_ready(coord)
        pointer = f"[cli-council screen check] Read the file {prompt_file} and follow it exactly, then stop."
        if not self._dispatch(coord, pointer, judge=prompt_file.name):
            return "refused"
        old = self.c.turn_timeout
        self.c.turn_timeout = min(old, _JUDGE_TIMEOUT)
        try:
            return self._await_completion(coord, out, nonce)
        finally:
            self.c.turn_timeout = old

    def _wait_for_screen_change(self, role: Role, why: str) -> None:
        self._wait_for_human(role, why, require_change=True)

    def _ask_not_ready(self, role: Role):
        """等满 ready_timeout 仍无法判断画面时，向操作员显示终端底部内容供选择。
          ready    它空着,派活;并把这个画面记进 guidance 文件,下次同样的画面不再问(值 = 你的一句解释,可空)
          once     它空着,派活,只这一次,不记
          wait     它在忙,再等它最多一个 turn_timeout(期间空下来就派)
          relaunch 重开它的终端,再等就绪
          stop     停止 run
        返回 (adapter, 新的等待截止时刻);截止时刻 None = 现在就派。dry 模式没人可问,_pause_for_decision 照旧 Stop。"""
        screen = tmuxio.capture(role.session)
        shown = [ln.rstrip() for ln in screen.splitlines() if ln.strip()][-12:]
        line, pattern = guidance.fingerprint(screen)
        d = self._pause_for_decision(
            "not_ready",
            f"{role.name}({role.cli})的画面 {self.c.ready_timeout:.0f} 秒内没认出是空闲还是在忙——看一眼它的终端再选",
            ["ready", "once", "wait", "relaunch", "stop"],
            role=role.name, cli=role.cli, session=role.session, screen="\n".join(shown), line=line)
        choice, note = d["choice"], d["value"]
        if choice == "stop":
            raise Stop(f"user stop ({role.name} not ready)")
        if choice in ("ready", "once"):
            if choice == "ready" and pattern:
                guidance.remember(role.cli, "ready", pattern, line, note, str(self.c.workspace))
                self.journal(kind="guidance", role=role.name, cli=role.cli, line=line, note=note)
                self.status(f"📌 记住了:{role.cli} 的这种画面 = 空闲({line[:60]})")
            return adapters.get(role.cli), None
        if choice == "relaunch":
            self.status(f"↻ {role.name}: 按你的选择重开终端")
            self.journal(kind="relaunch", role=role.name, why="not_ready")
            if not self._launch_role_session(role, role.launch_command()):
                raise Stop(f"{role.name}: 重开终端失败(窗格是裸 shell)")
            return adapters.get(role.cli), _now() + self.c.ready_timeout
        self.status(f"…  {role.name}: 按你的选择再等它最多 {self.c.turn_timeout:.0f} 秒")
        return adapters.get(role.cli), _now() + self.c.turn_timeout

    @staticmethod
    def _legacy_cli(role: Role) -> bool:
        pane = tmuxio.pane_info(role.session)
        return bool(pane and not pane.in_mode and not pane.identity[-1]
                    and tmuxio.matches_cli(pane.command, role.cli))

    def _target_screen(self, role: Role, bound: tmuxio.Pane | None) -> str:
        """Verify both sides of a capture. An empty result is never permission to type."""
        pane = tmuxio.pane_info(role.session)
        if (not pane or not bound or pane.identity != bound.identity or pane.in_mode
                or not pane.command or pane.command != bound.command):
            return ""
        tag = pane.identity[-1]
        if tag != role.cli and (tag or not tmuxio.matches_cli(pane.command, role.cli)
                                or tmuxio.session_cli(role.session)):
            return ""
        command = pane.command.rsplit("/", 1)[-1].lower()
        if role.cli == "kimi" and not re.fullmatch(r"kimi(?:-code)?|python(?:3(?:\.\d+)?)?|node|bun|uv", command):
            return ""
        if command in tmuxio.SHELL_NAMES and not tmuxio.has_live_cli(pane.target):
            return ""
        frame = tmuxio.capture_result(pane.target, lines=0, esc=role.cli == "kimi")
        if not frame.ok or not frame.text.strip() or tmuxio.pane_info(role.session) != pane:
            return ""
        if role.cli == "kimi" and "\x1b[" in frame.text:
            plain = adapters.kimi_visible_input(frame.text)
            if adapters.kimi_composer(plain)[0] != "draft":
                return plain
            cursor = tmuxio.pane_cursor(pane.target)
            cleaned = adapters.kimi_visible_input(frame.text, cursor)
            if cleaned != plain:
                # Never drop text if the cursor, pane or colored frame changed.
                again = tmuxio.capture_result(pane.target, lines=0, esc=True)
                if (not again.ok or again.text != frame.text or tmuxio.pane_cursor(pane.target) != cursor
                        or tmuxio.pane_info(role.session) != pane):
                    return ""
            return cleaned
        return frame.text

    def _guard_input(self, role: Role, bound: tmuxio.Pane | None, text: str, pasted: bool) -> None:
        self._check_stop()
        screen = self._target_screen(role, bound)
        ad = adapters.get(role.cli)
        reason = ""
        if not screen:
            reason = "无法核实原窗格、前台进程或画面"
        elif ad.is_waiting_human(screen) or ad.dismissable(screen) or ad.busy_re.search(screen):
            reason = "终端忙碌或正在等待操作"
        elif (role.name in self._resending and not pasted
              and (not ad.is_ready(screen) or ad.needs_compact(screen))):
            reason = "重发前无法确认终端已就绪"
        elif pasted and adapters.visible_input_changed(role.cli, screen, text):
            reason = "输入已改变，请核对并手动提交"
        elif role.cli == "kimi":
            state, _ = adapters.kimi_composer(screen)
            if pasted and not adapters.composer_matches(role.cli, screen, text):
                reason = "Kimi 输入已改变,请核对并手动提交"
            elif not pasted and state != "empty":
                reason = {"draft": "Kimi 有未发草稿", "menu": "Kimi 正在选择模型"}.get(state, "Kimi 输入框无法核实")
        self._check_stop()
        if reason:
            raise InputBlocked(reason, pasted)

    def _dispatch_review(self, role: Role, reason: str) -> None:
        answer = self._pause_for_decision("dispatch_review", f"{role.name}: {reason}",
                                          ["continue", "stop"], role=role.name, session=role.session)
        if answer["choice"] != "continue":
            raise Stop("user stop")
        self._check_stop()

    def _dispatch(self, role: Role, pointer: str, **ev) -> bool:
        """派发指针行。DEAD 护栏拒绝注入时记为失败并返回 False——绝不让异常把整个 run 崩掉
        (2026-09-10 一次 run:kimi 状态栏被误判成裸 shell,RuntimeError 直接杀死 run;见 tmuxio.is_shell)。"""
        self._check_stop()
        bound = self._ready_panes.pop(role.name, None) or tmuxio.pane_info(role.session)
        try:
            self._dispatched_wall = time.time()   # _await_completion 只认这之后写的报告文件
            self._dispatched_at[role.name] = self._dispatched_wall
            # 派发前屏幕上已有的撞限文案记下来:之后再见到同样的行(同样的次数)不算撞限——那是它自己的正文
            ad = adapters.get(role.cli)
            seen: dict = {}
            for ln in tmuxio.capture(role.session, lines=_LIMIT_WINDOW).splitlines():
                if ad.limit_re.search(ln):
                    seen[ln.strip()] = seen.get(ln.strip(), 0) + 1
            self._limit_prose[role.name] = seen
            self._prose_noted.discard(role.name)
            if role.event_log:
                # 只认这次派发之后的事件。此前只有角色 turn 在派发前清掉旧事件,coordinator 决策/briefing
                # 不清:续跑的新引擎从文件开头读,把历史上的 5 个 Stop 当成"coordinator 已经结束"
                # (2026-09-30 19:09 与 19:14),它若超过 90 秒才写出决定,这一步就会被判失败。
                self._events.drain(Path(role.event_log))
            self._check_stop()

            def check(pasted):
                if role.name in self._resending and self._resume_observed(role, *self._resending[role.name]):
                    raise AlreadyResumed()
                if role.cli != "echo":
                    self._guard_input(role, bound, pointer, pasted)
                if role.name in self._resending:
                    report, nonce = self._resending[role.name]
                    if self._resume_observed(role, report, nonce):
                        raise AlreadyResumed()

            while True:
                try:
                    tmuxio.dispatch_line(bound.target if bound else role.session, pointer,
                                         cancel=lambda: self.stop_requested(), before_write=check)
                    break
                except InputBlocked as blocked:
                    self._dispatch_review(role, str(blocked))
                    if blocked.pasted:
                        return True  # human confirmed manual submission, never append or press Enter again
            if bound:
                self._sent_panes[role.name] = bound
            if role.cli != "echo":            # echo 自测角色是瞬间执行的 Python REPL,不需要也不适用
                self._confirm_submitted(role, pointer, bound=bound, **ev)
            return True
        except tmuxio.PasteCancelled as e:
            if e.pasted:
                self.status(f"⏸ {role.name}: 已粘贴但未提交,请核对输入框")
                self.journal(kind="paste_unsubmitted", role=role.name)
            raise Stop("user stop") from e
        except RuntimeError as e:
            self.status(f"✗ {role.name}: 派发被拒 — {e}")
            self.journal(kind="dispatch_refused", role=role.name, error=str(e)[:200], **ev)
            return False

    def _confirm_submitted(self, role: Role, pointer: str, *, bound=None, **ev) -> None:
        """Retry swallowed Enter at most three times, only on the original, unchanged input."""
        self._check_stop()
        bound = bound or tmuxio.pane_info(role.session)
        ad = adapters.get(role.cli)
        for attempt in range(1, 4):
            deadline = _now() + 12
            while True:
                self._check_stop()
                screen = self._target_screen(role, bound)
                self._check_stop()
                if (not screen or ad.busy_re.search(screen) or ad.is_waiting_human(screen)
                        or ad.dismissable(screen) or not adapters.composer_matches(role.cli, screen, pointer)):
                    return
                if _now() >= deadline:
                    break
                time.sleep(1)
            if role.name in self._resending and self._resume_observed(role, *self._resending[role.name]):
                return
            self._check_stop()
            tmuxio.send_key(bound.target, "Enter")
            self.status(f"↻  {role.name}: 指令还停在输入框里,补按回车(第 {attempt} 次)")
            self.journal(kind="resubmit", role=role.name, attempt=attempt, **ev)

    def _check_stop(self) -> None:
        if self.stop_requested():
            raise Stop("user stop")

    def _handle_waiting(self, role: Role, why: str) -> None:
        self._wait_for_human(role, why)

    def _wait_for_human(self, role: Role, why: str, *, require_change: bool = False) -> None:
        """A missing or unrecognised frame says nothing about a pending human request."""
        self._check_stop()
        ad = adapters.get(role.cli)
        bound = tmuxio.pane_info(role.session)
        self.status(f"⏸  {role.name}: WAITING_HUMAN — {why}. Attach and clear it:  {tmuxio.attach_hint()}")
        _notify("cli-council: needs you", f"{role.name}: {why}")
        self.journal(kind="waiting_human", role=role.name, why=why)
        baseline = None
        failures = gone = 0
        first = True
        while True:
            self._check_stop()
            if not (require_change and first):
                time.sleep(3)
            first = False
            self._check_stop()
            if not self._session_alive(role):
                gone += 1
                if gone >= 2:
                    self.journal(kind="session_gone", role=role.name, session=role.session)
                    raise Stop(f"review required: {role.session} 消失,请核实原终端")
                continue
            gone = 0
            if bound is None:
                bound = tmuxio.pane_info(role.session)
            screen = self._target_screen(role, bound)
            if not screen:
                # Rebind only while observing a human wait, never during paste,
                # Enter or a retry. A replacement must provide its own evidence.
                cand = tmuxio.pane_info(role.session)
                if (cand and bound and cand.identity != bound.identity and not cand.in_mode
                        and cand.identity[-1] in ("", role.cli)
                        and tmuxio.matches_cli(cand.command, role.cli)):
                    bound, baseline, failures = cand, None, 0
                    continue
            if re.search(r"\w|[❯›>]", screen):
                key = ad.quiesce_key(screen)
                if require_change and baseline is None:
                    baseline = key
                    continue
                if ad.is_waiting_human(screen) or ad.dismissable(screen) or key == baseline:
                    failures = 0
                    continue
                if role.cli == "kimi" and adapters.kimi_composer(screen)[0] not in ("empty", "busy"):
                    continue
                if ad.busy_re.search(screen) or ad.is_ready(screen):
                    current = tmuxio.pane_info(role.session)
                    self._check_stop()
                    if current and current == bound:
                        self.status(f"▶  {role.name}: interaction cleared, resuming")
                        self.journal(kind="waiting_cleared", role=role.name)
                        return
            failures += 1
            if failures == 1:
                self.status(f"⏸  {role.name}: 终端或画面待核实,继续等候 — {why} ({role.session})")

    def _limit_confirmed(self, role: Role, ad) -> bool:
        """撞限判定必须"确认两拍"——假阳性会硬停整个 run,代价极高。

        判据刻意不用"忙碌指纹":各 CLI 措辞不同又随版本变(2026-09-07 勘误:codex 0.145.0
        生成中确实显示 "esc to interrupt",此前"从不显示"的记录有误;判据本就不依赖它)。
        改用一个对所有 CLI 都成立的事实:**真撞限意味着 CLI 停下来了**。

        CLI 正在写文件、滚 diff 时,某一行碰巧长得像限流文案——2026-09-02 就是一段 diff
        的行号 "429 +part of materials science..." 命中了裸 \b429\b,把一个已跑到第
        23 分钟、马上就要成功的 turn 连同整个 run 一起杀掉。这类行几秒后必然滚走;
        真横幅则会一直挂在屏幕底部不动。所以隔几秒再看一眼:横幅仍在 **且** 屏幕没变,
        才算数。

        代价是可能漏判(屏幕不静止的真撞限),这是刻意选的方向:漏判只损失一个 turn
        (拿不到报告会自然超时,harness 兜得住),误判却会毁掉几十分钟的工作。
        另:只看最后 40 行——撞限是"当下状态",不该去 200 行历史里翻。
        """
        first = tmuxio.capture(role.session, lines=_LIMIT_WINDOW)
        if not ad.is_rate_limited(first):
            return False
        # 派发前就在屏幕上的行(同样的次数)不是对这次派发的回应:是它上一轮写的正文,或已处理过的旧横幅。
        # 真横幅是新出现的行——同样的文字再出现一次,次数就多了,照样算。
        prose = self._limit_prose.get(role.name, {})
        now_counts: dict = {}
        for ln in first.splitlines():
            if ad.limit_re.search(ln):
                now_counts[ln.strip()] = now_counts.get(ln.strip(), 0) + 1
        if now_counts and all(now_counts[k] <= prose.get(k, 0) for k in now_counts):
            if role.name not in self._prose_noted:        # 每次派发只记一次:此前每 2 秒记一条,一轮下来几百行,
                self._prose_noted.add(role.name)          # 把网页读的最近 400 行 journal 挤满(2026-10-05 续跑实测 11 条/决策)
                self.journal(kind="limit_false_alarm", role=role.name,
                             note="撞限文案派发前就在屏幕上 → 是正文/旧横幅,不停 run")
            return False
        if first.strip() == self._limit_waited.get(role.name):
            return False        # 这幅画面对应的窗口已经等过了,横幅只是还没滚走;派发后画面一变仍会重新判定
        self._check_stop()
        time.sleep(_LIMIT_CONFIRM_WAIT)
        self._check_stop()
        second = tmuxio.capture(role.session, lines=_LIMIT_WINDOW)
        if not ad.is_rate_limited(second):
            self.journal(kind="limit_false_alarm", role=role.name,
                         note="疑似撞限文案几秒后已滚走 → 判定为正文,不停 run")
            return False
        if ad.quiesce_key(first) != ad.quiesce_key(second):
            self.journal(kind="limit_false_alarm", role=role.name,
                         note="疑似撞限但屏幕仍在变化 → CLI 还在干活,不停 run")
            return False
        return True

    def _cli_limit_state(self, role: Role) -> str:
        """CLI 是否在**自己**等额度窗口。Claude Code 撞限后挂「Usage limit reached · continuing
        automatically at 1am · esc or type to cancel」并到点自动续跑(2026-09-16 22:39 实测:引擎按
        撞限硬停了,它 1am 自动续、01:57 把整轮报告写完,引擎却早已退出)。这不是"撞墙",是"在等窗口":
        引擎跟着等即可——绝不能发 Esc(会取消自动继续),也不算重试(引擎什么都不发)。
        只看最后 40 行里最后一次出现:带 "at <时刻>" → "waiting:<时刻>";「Usage limit reset ·
        continuing automatically」(无 at)→ "resumed"(已恢复,那几行还没滚走,别再拿去判撞限);否则 ""。"""
        win = tmuxio.capture(role.session, lines=_LIMIT_WINDOW)
        last = None
        for last in _AUTO_CONTINUE.finditer(win):
            pass
        if last is None:
            return ""
        return f"waiting:{last.group(1)}" if last.group(1) else "resumed"

    def _note_limit_wait(self, role: Role, when: str) -> None:
        if (role.name, when) in self._limit_waits:
            return
        self._limit_waits.add((role.name, when))
        self.status(f"⏳ {role.name} ({role.cli}) 撞限,但 CLI 自己会在 {when} 自动继续 — 跟着等"
                    f"(计时暂停,不硬停、不重试)")
        self.journal(kind="limit_wait", role=role.name, cli=role.cli, resumes_at=when)
        _notify("cli-council: 撞限等待", f"{role.name} ({role.cli}) 将于 {when} 自动继续,引擎在等")

    def _session_alive(self, role: Role) -> bool:
        """该角色的 tmux 会话还在不在(单独成方法:测试里替换它,免得碰真实 tmux)。"""
        return tmuxio.session_exists(role.session)

    def _switch_in_place(self, role: Role, old_cmd: str) -> bool:
        """启动命令只在模型/effort 上变了、CLI 又能在会话内换(council/switching.py)→ 在窗格里换,不杀会话。
        窗格必须空闲;换成功后改写记录的启动命令。任何一步不行都返回 False,交给原来的重建路径。"""
        new_cmd = role.launch_command()
        if role.command.strip() or not switching.supported(role.cli):
            return False
        ad = adapters.get(role.cli)
        if not switching.only_model_effort_changed(ad, old_cmd, new_cmd) or tmuxio.is_shell(role.session):
            return False
        screen = tmuxio.capture(role.session, lines=60)
        if role.cli == "kimi" and adapters.kimi_composer(screen)[0] != "empty":
            raise Stop("review required: Kimi 输入框忙碌或存在草稿，未重建会话")
        if ad.busy_re.search(screen) or not ad.is_ready(screen):
            self.status(f"{role.name}: 窗格不空闲,不能在会话内换模型——按旧办法重建")
            return False
        self.status(f"🔀 {role.name}: 在会话内换到 {role.model or '默认模型'} / {role.effort or '默认 effort'}(上下文保留)")
        why = switching.switch(switching.PaneIO(role.session), role.cli, role.model, role.effort,
                               launch_line=role.launch_line())
        if why:
            if role.cli == "kimi":
                raise Stop(f"review required: Kimi 会话切换未确认，{why}")
            self.status(f"⚠ {role.name}: 会话内换模型没成({why})——重建会话")
            self.journal(kind="switch_failed", role=role.name, why=why)
            return False
        tmuxio.set_launch(role.session, new_cmd)
        tmuxio.set_cli_tag(role.session, role.cli)
        self.journal(kind="role_switched", role=role.name, cli=role.cli, frm=old_cmd, to=new_cmd)
        return True

    def _launch_role_session(self, role: Role, cmd: str) -> bool:
        """重建该角色的终端会话并启动 cmd;返回它是否真的起来了(起不来时窗格是裸 shell)。"""
        if role.cli == "claude" and role.hooks_file:
            # 2026-10-02 事故:validator 从 codex 换到 claude,claude 启动即报
            # "Settings file not found: …/hooks/claude-validator.json" 退回 shell——hooks 文件只在
            # 启动时给 claude 角色写过,换过来的角色没有。
            events.claude_settings(Path(role.hooks_file))
        ad = adapters.get(role.cli)
        tmuxio.kill_session(role.session)
        time.sleep(0.5)
        tmuxio.new_session(role.session, [], str(self.c.workspace), env=ad.env,
                           cli_tag=role.cli, launch_tag=cmd,
                           width=self.c.pane_width, height=self.c.pane_height)
        time.sleep(0.5)
        # 敲的是 launch_line()(带 COUNCIL_EVENT_* 前缀),不是裸的启动命令:2026-10-05 自查,换备选后
        # hook 照常触发却不知道事件写哪,事件通道静默失效、读屏悄悄接管
        tmuxio.type_command(role.session, role.launch_line())
        ledger.ensure_pane_log(self.c.workspace, role.session)
        self._settle_launches([role], timeout=60.0)
        return not tmuxio.is_shell(role.session)

    def _switch_role(self, role: Role, spec: str = "") -> bool:
        """把角色换到 spec(你选的 "cli[:模型[:effort]]")或备选链的下一项,重建会话并返回 True;
        换不成返回 False(原 CLI 会话会重新拉起,窗格不留裸 shell)。
        角色的产出契约是文件,换 CLI 只丢该角色的对话上下文,不影响已完成的报告。"""
        candidates: list[str] = [spec.strip()] if spec.strip() else []
        while not candidates and self._fallback_at.get(role.name, 0) < len(role.fallback):
            i = self._fallback_at.get(role.name, 0)
            self._fallback_at[role.name] = i + 1
            if role.fallback[i].strip():
                candidates.append(role.fallback[i].strip())
        for cand in candidates:
            parts = [p.strip() for p in cand.split(":")]
            old = (role.cli, role.model, role.effort)
            old_cmd = role.launch_command()
            try:
                adapters.get(parts[0])
                role.cli, role.model = parts[0], (parts[1] if len(parts) > 1 else "")
                role.effort = parts[2] if len(parts) > 2 else ""
            except KeyError:
                role.model = parts[0]
                if len(parts) > 1:
                    role.effort = parts[1]
            try:
                cmd = role.launch_command()
            except ValueError:
                role.effort = ""                      # 该 CLI 不支持所选 effort
                try:
                    cmd = role.launch_command()
                except ValueError as e:
                    self.status(f"⚠ {role.name}: 备选 {cand!r} 不可用({e})— 试下一个")
                    role.cli, role.model, role.effort = old
                    continue
            self.status(f"🔀 {role.name}: 换到 {cand!r},重建会话后从这一步继续")
            self.journal(kind="role_fallback", role=role.name, frm=f"{old[0]}:{old[1] or '默认'}",
                         to=f"{role.cli}:{role.model or '默认'}", command=cmd)
            _notify("cli-council: 换模型继续", f"{role.name}: {old[0]}:{old[1]} → {role.cli}:{role.model}")
            if self._launch_role_session(role, cmd):
                if role.name in self._sent_panes:
                    self._sent_panes[role.name] = tmuxio.pane_info(role.session)
                self._limit_attempts.pop(role.name, None)
                self._limit_waited.pop(role.name, None)
                return True
            tail = " | ".join(ln.strip() for ln in tmuxio.capture(role.session, lines=6).splitlines() if ln.strip())[-300:]
            self.status(f"✗ {role.name}: 备选 {cand!r} 起不来(窗格退回 shell):{tail} — 拉回原来的 {old[0]}")
            self.journal(kind="fallback_failed", role=role.name, spec=cand, screen=tail)
            role.cli, role.model, role.effort = old
            self._launch_role_session(role, old_cmd)
        if spec.strip() or not candidates:
            return False
        if self._fallback_at.get(role.name, 0) < len(role.fallback):   # 这一项起不来,试链上的下一项
            return self._switch_role(role)
        return False

    # ---- 暂停等你决定(2026-10-03:到硬顶、撞限、额度将尽都不再默默停掉或默默等两天) ----
    def _pause_for_decision(self, why: str, reason: str, options: list, **extra) -> dict:
        """Serialize parallel questions. Only the current bound receipt or an independent stop can release one."""
        if self.dry:
            raise Stop(f"{why}: {reason}")
        self._check_stop()
        while not self._pause_lock.acquire(timeout=2):
            if self.stop_requested():
                raise Stop("user stop")
        try:
            return self._pause_locked(why, reason, options, **extra)
        finally:
            self._pause_lock.release()

    def _pause_locked(self, why: str, reason: str, options: list, **extra) -> dict:
        root = self.state_dir
        root.mkdir(parents=True, exist_ok=True)
        path = root / "pause.json"
        legacy = root / "decision"
        if why == "turn_ceiling" and self.c.template_revision:
            extra["template_revision"] = self.c.template_revision[2]
        while True:
            pause = dict(extra, why=why, reason=reason, run_id=self.run_id, pause_id=uuid.uuid4().hex,
                         allowed_choices=options, options=options, status="pending")
            with template_write_lock(root):
                if legacy.exists():
                    legacy.rename(root / f"decision.stale-{uuid.uuid4().hex}")
                _save_json(path, pause)
            self.journal(kind="paused", **pause)
            self.status(f"⏸ {reason} — council decide <选项> --pause-id {pause['pause_id']} --workspace {self.c.workspace}")
            _notify("cli-council: 等你决定", reason)
            while True:
                with template_write_lock(root):
                    current = _read_claim(root)
                    if not current or current.get("pause_id") != pause["pause_id"]:
                        raise Stop("review required: 暂停记录已更换")
                    answer = current.get("decision")
                    if self.stop_requested():
                        if isinstance(answer, dict):
                            answer.update(status="cancelled", ok=False)
                        _save_json(path, dict(current, status="cancelled"))
                        self.journal(kind="pause_cleared", why=why, choice="stop", status="cancelled",
                                     run_id=self.run_id, pause_id=pause["pause_id"])
                        raise Stop("user stop")
                    if current.get("status") == "received" and isinstance(answer, dict):
                        try:
                            _validate_answer(pause, answer)
                        except ValueError as exc:
                            self.status(f"⚠ {exc},请重新回答")
                            _save_json(path, dict(pause, status="rejected"))
                            break
                        choice, value = answer["choice"], answer["value"]
                        already_saved = answer.get("template_updated") is True
                        answer = {k: answer[k] for k in ("run_id", "pause_id", "request_id", "choice", "value")}
                        answer.update(status="accepted", ok=True, template_updated=False)
                        _save_json(path, dict(pause, status="accepted", decision=answer))
                        self.journal(kind="pause_cleared", why=why, **answer)
                        if choice == "raise":
                            self.c.max_turns_per_run = int(value)
                            try:
                                if already_saved:
                                    # Transitional WebUI versions saved before writing a receipt.
                                    tpl = self.c.template_path
                                    if (not tpl or tomllib.loads(tpl.read_text())
                                            .get("council", {}).get("max_turns_per_run") != int(value)):
                                        raise ValueError("无法确认网页已保存新硬顶")
                                else:
                                    _save_ceiling(self.c, int(value))
                                answer["template_updated"] = True
                            except (OSError, ValueError) as exc:
                                answer["template_error"] = str(exc)
                                self.status(f"⚠ 本次运行已提高硬顶,模板未保存: {exc}")
                            _save_json(path, dict(pause, status="accepted", decision=answer))
                        _save_json(root / f"decision.used-{pause['pause_id']}.json", answer)
                        self.status(f"▶ 你选了「{choice}」,继续")
                        return {"choice": choice, "value": value}
                time.sleep(2)

    def _check_ceiling(self, need: int = 1) -> None:
        """下一步还要 need 个 turn。到硬顶不再默默停掉:
        暂停等你选——提高硬顶继续,或停止。剩 4 个以内先通知一次,好让你提前改。"""
        left = self.c.max_turns_per_run - self.turns_done
        if left <= 4 and not self._ceiling_warned and not self.dry:
            self._ceiling_warned = True
            self.status(f"⚠ turn 硬顶 {self.c.max_turns_per_run} 只剩 {left} 个;到顶会暂停问你")
            self.journal(kind="ceiling_near", left=left, ceiling=self.c.max_turns_per_run)
            _notify("cli-council: 快到 turn 硬顶", f"只剩 {left} 个 turn(硬顶 {self.c.max_turns_per_run});到顶会暂停问你")
        while self.turns_done + need > self.c.max_turns_per_run:
            if self.dry:
                self.status("⛔ hit max_turns_per_run ceiling — stopping")
                raise Stop("turn ceiling")
            previous = self.c.max_turns_per_run
            d = self._pause_for_decision(
                "turn_ceiling", f"已到 turn 硬顶 {self.c.max_turns_per_run}(已用 {self.turns_done},下一步要 {need} 个)",
                ["raise", "stop"], turns_done=self.turns_done, ceiling=self.c.max_turns_per_run, need=need)
            if d["choice"] == "stop":
                raise Stop("user stop (turn ceiling)")
            try:
                new = int(d["value"])
            except ValueError:
                new = 0
            if new <= previous:
                self.status(f"⚠ 新硬顶 {d['value']!r} 不大于现在的 {self.c.max_turns_per_run},再问一次")
                continue
            self.c.max_turns_per_run = new
            decision = (read_pause(self.state_dir) or {}).get("decision", {})
            self.journal(kind="ceiling_raised", ceiling=new, template_updated=decision.get("template_updated", False),
                         template_error=decision.get("template_error", ""))
            self.status(f"▶ 硬顶提高到 {new},继续")

    def _reset_time(self, role: Role, win: str) -> float:
        """这家什么时候恢复:横幅里写的时刻 → codex 自己日志里的 resets_at → limit_retry_minutes。"""
        parsed = _parse_reset_time(win) if win else None
        if parsed:
            return parsed + 180
        q = quota.codex_status(self.c.workspace) if role.cli == "codex" else None
        if q and q.get("resets_at") and float(q["resets_at"]) > _now():
            return float(q["resets_at"]) + 180
        return _now() + self.c.limit_retry_minutes * 60

    def _ask_limit(self, role: Role, reason: str, win: str, permanent: bool, why: str = "rate_limit") -> dict:
        reset_at = self._reset_time(role, win)
        roles = [self.c.role(n) for n in self.c.order] + ([self.c.coordinator] if self.c.coordinator else [])
        return self._pause_for_decision(
            why, reason, ["continue", "wait", "switch", "stop"],
            role=role.name, cli=role.cli, model=role.model, permanent=permanent, reset_at=reset_at,
            quota=quota.snapshot(roles, self.c.workspace), fallback=list(role.fallback))

    def _after_dismiss(self, role: Role, label: str) -> None:
        """自动按掉的启动提示里,codex 的"临近额度,换小模型?"说明这家额度将尽:按你设的默认做法处理,每个角色一次。"""
        if "额度提醒" not in label or role.name in self._quota_warned:
            return
        self._quota_warned.add(role.name)
        q = quota.codex_status(self.c.workspace) if role.cli == "codex" else None
        reason = f"{role.name}({role.cli}{':' + role.model if role.model else ''})额度将尽:{quota.describe(q)}"
        self.journal(kind="quota_warning", role=role.name, cli=role.cli, quota=q)
        policy = (self.c.on_rate_limit or "ask").lower()
        policy = {"pause": "wait"}.get(policy, policy)
        if policy == "continue":
            self.status(f"⚠ {reason} — 默认做法是继续(充值继续),不停")
            _notify("cli-council: 额度将尽", reason)
            return
        if policy == "stop":
            raise Stop(f"rate limit (quota warning): {reason}")
        if policy == "switch" and self._switch_role(role):
            return
        if policy == "wait":
            retry_at = self._reset_time(role, "")
            self.status(f"⏸ {reason} — 默认做法是等重置:等到 {time.strftime('%m-%d %H:%M', time.localtime(retry_at))}")
            self.journal(kind="limit_wait", role=role.name, cli=role.cli, retry_at=retry_at, attempt=0, parsed=False)
            self._wait_for_reset(role, retry_at)
            return
        d = self._ask_limit(role, reason, "", False, why="quota_warning")
        if d["choice"] == "stop":
            raise Stop("user stop (quota warning)")
        if d["choice"] == "wait":
            self._wait_for_reset(role, self._reset_time(role, ""))
        elif d["choice"] == "switch" and not self._switch_role(role, d["value"]):
            self.status(f"⚠ {role.name}: 换不成 {d['value'] or '备选链'},仍用 {role.cli} 继续")

    def _handle_limit(self, role: Role) -> float:
        """撞限处置。返回可以继续的时刻(epoch);0 = 立刻重发本轮指针(调用方负责)。
        on_rate_limit:ask(默认)暂停问你 | continue 充值继续 | wait 等重置 | switch 换备选 | stop 硬停。
        continue 连撞 3 次、wait 遇到额度耗尽型或等满 limit_max_waits 次、switch 换不成 → 都改为问你。"""
        self.journal(kind="rate_limit", role=role.name, cli=role.cli)
        win = tmuxio.capture(role.session, lines=_LIMIT_WINDOW)
        permanent = adapters.is_limit_permanent(win)
        n = self._limit_attempts.get(role.name, 0) + 1
        self._limit_attempts[role.name] = n
        policy = (self.c.on_rate_limit or "ask").lower()
        policy = {"pause": "wait"}.get(policy, policy)
        reason = f"{role.name}({role.cli}{':' + role.model if role.model else ''}){'额度已耗尽' if permanent else '撞限'}(第 {n} 次)"
        if policy == "stop":
            _notify("cli-council: RATE LIMIT", f"{role.name} ({role.cli}) hit a limit — stopping")
            self.status(f"🛑 {reason}. STOPPING the run — will NOT retry (on_rate_limit=stop).")
            raise Stop("rate limit")
        if policy == "continue" and n > 2:
            self.status(f"⚠ {reason}:默认「充值继续」已连撞 3 次,改为问你")
            policy = "ask"
        if policy == "continue":
            self.status(f"⚠ {reason} — 默认做法是充值继续:立刻重发本轮指针")
            _notify("cli-council: 撞限", f"{reason};按默认「充值继续」重发")
            return 0.0
        if policy == "wait" and (permanent or n > self.c.limit_max_waits):
            self.status(f"⚠ {reason}:{'额度耗尽型,等重置没有意义' if permanent else f'已等了 {n - 1} 个窗口仍撞限'},改为问你")
            policy = "ask"
        if policy == "switch":
            if self._switch_role(role):
                return 0.0
            self.status(f"⚠ {reason}:没有可用的备选,改为问你")
            policy = "ask"
        if policy == "ask":
            d = self._ask_limit(role, reason, win, permanent)
            if d["choice"] == "stop":
                raise Stop("user stop (rate limit)")
            if d["choice"] == "continue":
                return 0.0
            if d["choice"] == "switch":
                if self._switch_role(role, d["value"]):
                    return 0.0
                self.status(f"⚠ {role.name}: 换不成 {d['value'] or '备选链'},再问一次")
                return self._handle_limit(role)
            # d["choice"] == "wait"
        self._limit_waited[role.name] = win.strip()
        retry_at = self._reset_time(role, win)
        when = time.strftime("%m-%d %H:%M", time.localtime(retry_at))
        self.status(f"⏸  {reason} — 等到 {when} 再从这一步继续")
        self.journal(kind="limit_wait", role=role.name, cli=role.cli, retry_at=retry_at,
                     attempt=n, parsed=bool(_parse_reset_time(win)))
        _notify("cli-council: 撞限等待", f"{role.name} ({role.cli}) 撞限,{when} 从这一步继续(第 {n} 次)")
        return retry_at

    def _wait_for_reset(self, role: Role, retry_at: float, report_file: Path | None = None,
                        nonce: str = "") -> str:
        """等到 retry_at。期间只看:用户是否点了停止;CLI 是否自己续跑并写完了报告(Claude Code 的
        自动继续)。返回 "resumed"(CLI 自己续上了)或 "ready"(到点,该重发指针了)。"""
        while True:
            if self._resume_observed(role, report_file, nonce):
                return "resumed"
            remaining = retry_at - _now()
            if remaining <= 0:
                self.journal(kind="limit_reset_checked", role=role.name, retry_at=retry_at)
                return "ready"
            time.sleep(min(_LIMIT_WAIT_POLL, remaining))

    def _resume_observed(self, role: Role, report: Path | None, nonce: str) -> bool:
        self._check_stop()
        if report is not None and self._report_has_nonce(report, nonce):
            return True
        state = self._cli_limit_state(role)
        self._check_stop()
        return bool(state)  # includes the CLI's own waiting banner, which typing would cancel

    def _resend(self, role: Role, text: str, report: Path, nonce: str, **ev) -> bool:
        """Recheck at the call site and retain the same binding through paste and Enter."""
        bound = self._sent_panes.get(role.name)
        screen = self._target_screen(role, bound)
        ad = adapters.get(role.cli)
        if self._resume_observed(role, report, nonce) or ad.busy_re.search(screen):
            return True
        if (not screen or not ad.is_ready(screen) or ad.needs_compact(screen)
                or ad.is_waiting_human(screen) or ad.dismissable(screen)
                or (role.cli == "kimi" and adapters.kimi_composer(screen)[0] != "empty")):
            self._dispatch_review(role, "无法确认原终端已就绪,未重发。请在原终端核实或手动继续")
            return True
        self._ready_panes[role.name] = bound
        self._resending[role.name] = (report, nonce)
        try:
            self.journal(kind="resend_attempt", role=role.name, **ev)
            self._check_stop()
            ok = self._dispatch(role, text, **ev)
            self.journal(kind="resend_result", role=role.name, sent=ok, **ev)
            return ok
        except AlreadyResumed:
            self.status(f"▶ {role.name}: 交稿或自行续跑,取消重发。如已粘贴请核对输入框")
            self.journal(kind="resend_result", role=role.name, sent=False, resumed=True, **ev)
            return True
        finally:
            self._resending.pop(role.name, None)
            self._ready_panes.pop(role.name, None)

    def _compact(self, role: Role, cmd: str, report: Path, nonce: str) -> str:
        """A timeout is inconclusive. Only a fresh idle frame can authorise one resend."""
        ad = adapters.get(role.cli)
        bound = self._sent_panes.get(role.name)
        if not bound:
            self._dispatch_review(role, "压缩前无法核实原终端,请人工检查")
            return "unknown"

        def check(pasted):
            if self._resume_observed(role, report, nonce):
                raise AlreadyResumed()
            self._guard_input(role, bound, cmd, pasted)
            if not pasted:
                screen = self._target_screen(role, bound)
                if not screen or not ad.needs_compact(screen) or not ad.is_ready(screen):
                    raise InputBlocked("终端已变化", False)
            if self._resume_observed(role, report, nonce):
                raise AlreadyResumed()

        self._check_stop()
        try:
            tmuxio.dispatch_line(bound.target, cmd, cancel=lambda: self.stop_requested(), before_write=check)
        except tmuxio.PasteCancelled as exc:
            if exc.pasted:
                self.status(f"⏸ {role.name}: 压缩指令已粘贴未提交,请核实")
            raise Stop("user stop") from exc
        except AlreadyResumed:
            return "resumed"
        except InputBlocked as exc:
            self._dispatch_review(role, f"压缩时{exc},请在原终端核实")
            return "unknown"
        except RuntimeError as exc:
            self.journal(kind="dispatch_refused", role=role.name, error=str(exc)[:200])
            return "dead"
        last = "无"
        for _ in range(60):
            self._check_stop()
            time.sleep(2)
            self._check_stop()
            if not self._session_alive(role):
                self.journal(kind="session_gone", role=role.name, session=role.session)
                return "dead"
            if self._resume_observed(role, report, nonce):
                return "resumed"
            screen = self._target_screen(role, bound)
            if not screen:
                continue
            last = time.strftime("%H:%M:%S", time.localtime(_now()))
            if ad.needs_compact(screen) or ad.dismissable(screen) or ad.is_waiting_human(screen):
                continue
            if ad.is_ready(screen):
                return "ready"
            if ad.busy_re.search(screen) and not re.search(r"compact|压缩", screen, re.I):
                return "resumed"
        self._dispatch_review(role, f"压缩等待超时,未重发。最后有效画面时间 {last},请人工检查")
        return "unknown"

    # ---- one turn ----
    def compose_prompt(self, role: Role, rnd: int, nonce: str, addendum: str = "",
                       step_default: str = "") -> str:
        # 整个 prompt 必须低于 CLI 的读取上限,否则角色根本读不进自己的指令(2026-10-02 validator 271KB):
        # 对话摘要先按 _CTX_TOTAL_MAX 拼,仍超就对半缩,直到放得下
        budget = _CTX_TOTAL_MAX
        while True:
            text = self._compose_prompt(role, rnd, nonce, addendum, step_default, budget)
            if len(text.encode()) <= self.READ_LIMIT - 8 * 1024 or budget < 8_000:
                return text
            budget //= 2

    def _compose_prompt(self, role: Role, rnd: int, nonce: str, addendum: str,
                        step_default: str, budget: int) -> str:
        shared = self._shared_context(role, rnd, budget)
        stepsec = (f"\n## 本次出场的默认要求(该角色这一次发言专属,用户预设)\n{step_default.strip()}\n"
                   if step_default.strip() else "")
        briefing = (f"\n## Coordinator briefing for THIS turn\n{addendum.strip()}\n"
                    if addendum.strip() else "")
        principles = (f"\n## 全体统一原则(每次发言都必须遵守;其中要求的 skills 必须实际使用)\n"
                      f"{self.c.principles.strip()}\n" if self.c.principles.strip() else "")
        feedback = self._feedback_section()
        return f"""# cli-council turn — turn {rnd}, role: {role.name}

## The task
{self.task}
{principles}
## Your role
{role.prompt}
{stepsec}{briefing}{feedback}
## Shared context
{shared}

## Ground rules (do NOT violate)
- Do your real work by reading/editing files in this folder: {self.c.workspace}
- Do NOT run `git commit`, `git reset`, or any git write.
- Do NOT change proxy / VPN / network settings, and do NOT touch anything outside this folder.

## How to finish (REQUIRED — this is the ONLY completion signal)
1. Write your report to this exact file (relative to the folder above):
   {self._report_rel(role, rnd)}
   The report must contain: what you changed and why (or "no changes" + reasoning),
   then a line `VERDICT: APPROVE` (ship it) or `VERDICT: CHANGES` (more work needed),
   and its very LAST line must be exactly this token: {nonce}
   如果任务范围、优先级或方案选择需要操作员决定，请在 VERDICT 前另起一行，以 ASK-HUMAN: 开头。
   写明需要查看的文件、待决定的问题和可选方案。例如
   ASK-HUMAN: 请查看 docs/options.md。命令行输出默认使用表格还是 JSON？
   引擎在交稿后暂停，操作员的回复将进入后续提示词。例行审阅无需提问。
2. Then ALSO print the same token alone on its own line in the terminal.
"""

    def _report_rel(self, role: Role, rnd: int) -> str:
        return f".council/runs/{self.run_id}/rounds/{rnd}/{role.name}.report.md"

    def _shared_context(self, role: Role, rnd: int, budget: int = _CTX_TOTAL_MAX) -> str:
        """到目前为止的报告。有上限:最近 _CTX_RECENT 份全文,更早的截到 _CTX_OLD_KEEP 字节但保留 VERDICT 行,
        整段超过 budget 字节就从最早的丢起(每处截断/省略都写明原文路径,角色需要就自己去读)。"""
        pre = ""
        if getattr(self, "_manual_notice", ""):
            pre = (f"⚠ 上次 run 之后有 council 之外的手动活动({self._manual_notice})。"
                   f"详情在 {self.product_notes.name} 的「手动活动」一节——先读它再动手,"
                   f"不要重做也不要撤销那些改动。\n\n")
        if role.visibility == "product_only":
            return pre + (f"Inspect the current files in {self.c.workspace} yourself. "
                          f"A running summary is in {self.product_notes.name} (read-only).")
        # full: previous round's reports + this round's earlier roles
        items = []
        lo, hi = getattr(self, "_group_span", (0, 0))
        for r in range(1, rnd + 1):
            if lo <= r < rnd <= hi:            # 并行组的组员互相独立:同组别人已经交的稿不给看
                continue
            rd = self.rounds_dir / str(r)
            if not rd.exists():
                continue
            for name in self.c.order:
                if r == rnd and name == role.name:
                    break
                f = rd / f"{name}.report.md"
                if f.exists():
                    items.append((r, name, f))
        chunks = []
        for i, (r, name, f) in enumerate(items):
            body = f.read_text(errors="replace").strip()
            if i < len(items) - _CTX_RECENT and len(body.encode()) > _CTX_OLD_KEEP:
                verdicts = [ln for ln in body.splitlines() if _VERDICT_LINE.match(ln)]
                body = (body.encode()[:_CTX_OLD_KEEP].decode("utf-8", "ignore").rstrip()
                        + f"\n…[早期报告已截断:原文 {len(body.encode()):,} 字节,全文在 {f}]"
                        + ("\n" + "\n".join(verdicts) if verdicts else ""))
            chunks.append(f"### round {r} · {name}\n{body}")
        if not chunks:
            return pre + "(you are first to speak; nothing yet)"
        dropped = 0
        while len(chunks) > 1 and len("\n\n".join(chunks).encode()) > budget:
            chunks.pop(0)
            dropped += 1
        head = (f"[更早的 {dropped} 份报告已从本摘要中省略以守住 CLI 的读取上限;全文在 {self.rounds_dir}/<轮次>/ 下]\n\n"
                if dropped else "")
        return pre + head + "\n\n".join(chunks)

    def _adopt_finished_report(self, role: Role, rnd: int, report_file: Path) -> dict | None:
        """引擎停了(如撞限硬停)、CLI 却自己把这一轮做完了:续跑时认领盘上这份报告,不重发、不重做
        (2026-09-17 author r3:引擎 22:39 硬停,Claude Code 1am 自动续、01:57 写完报告;若照常重派,
        旧报告里的 VERDICT 行还会在它刚空闲的一瞬被"idle-confirmed"误收,两个 turn 同时在跑)。
        只认"日志里这一轮派发过的 nonce 出现在报告里、且没记过 turn_done/turn_adopted"的报告,
        防止把陈旧文件当成果。"""
        if self.dry or not report_file.exists() or not self.journal_path.exists():
            return None
        txt = report_file.read_text(errors="replace")
        sent, done = self._latest_turns().get(role.name, ({}, {}))
        nonce = sent.get("nonce")
        if (sent.get("round") != rnd or sent.get("dry") or sent.get("timed_out")
                or sent.get("run_id", self.run_id) != self.run_id
                or done or not nonce or not txt.strip() or txt.rstrip().splitlines()[-1] != nonce):
            return None
        self.status(f"✓ {role.name}: round {rnd} 的报告已在盘上(CLI 在引擎停止后自己完成了)— 认领,不重做")
        self.journal(kind="turn_adopted", role=role.name, round=rnd, nonce=nonce, report_hash=_report_hash(txt))
        return {"role": role.name, "round": rnd, "status": "ok", "report": txt}

    def run_turn(self, role: Role, rnd: int, addendum: str = "",
                 step_default: str = "", flow_index: int | None = None) -> dict:
        res, pending = self._begin_turn(role, rnd, addendum, step_default, flow_index)
        return res if pending is None else self._finish_turn(role, rnd, pending)

    def _begin_turn(self, role: Role, rnd: int, addendum: str = "",
                    step_default: str = "", flow_index: int | None = None) -> tuple:
        """一个 turn 的前半:写提示词、确认就绪、派发。返回 (结果, 待收稿):这一轮不用等(报告已在盘上被认领、
        dry、派发被拒)时给结果;否则给 _finish_turn 要的 (报告文件, 完成标记, 派发指针)。两者恰有一个是 None。
        拆成两半是为了并行组:几个角色先各自派发,再同时等(_run_group)。"""
        rd = self.rounds_dir / str(rnd)
        rd.mkdir(parents=True, exist_ok=True)
        nonce = f"CC-DONE-{uuid.uuid4().hex[:8]}"
        prompt_file = rd / f"{role.name}.prompt.md"
        report_file = rd / f"{role.name}.report.md"
        adopted = self._adopt_finished_report(role, rnd, report_file)
        if adopted is not None:
            return adopted, None
        if self.resume_run_id and not self.dry and report_file.exists() and report_file.stat().st_size:
            prior = self._last_result_from_disk(role.name, rnd)
            if prior is not None:
                return prior, None
            raise Stop(f"review required: {role.name} 第 {rnd} 步已有无法核实的报告,未重发。请检查 {report_file}")
        # 与 coordinator 同一条防线(2026-09-22):visibility=full 会把此前所有轮的报告全文拼进
        # prompt,轮数一多同样能撞破 CLI 的 256KB 读取上限——此前这里直接写盘、无任何检查,
        # 9-20 事故的护栏只加在了 coordinator 路径上。超标时大声报警(状态行+journal),不静默超时。
        self._guard_prompt_size(prompt_file,
                                self.compose_prompt(role, rnd, nonce, addendum, step_default),
                                f"角色 {role.name}")
        # a short, human-readable pointer + summary (D5 echo-summary lives in the line)
        summary = (self.task or "").replace("\n", " ")[:60]
        rel_prompt = f".council/runs/{self.run_id}/rounds/{rnd}/{role.name}.prompt.md"
        if role.cli == "echo":
            # Python one-liner for the zero-vendor REPL role: read the prompt, write a
            # real report (exercising the file path), then print the nonce. The nonce is
            # concatenated from fragments so its literal never appears in the typed
            # line's echo (T4: no t=0 false positive).
            rel_report = self._report_rel(role, rnd)
            frag = f"'{nonce[:3]}' + '{nonce[3:]}'"
            pointer = (
                f"import pathlib; n = {frag}; p = pathlib.Path('{rel_report}'); "
                f"p.parent.mkdir(parents=True, exist_ok=True); "
                f"_t = open('{rel_prompt}').read(); "
                f"p.write_text('selftest: prompt read (%d chars)\\nVERDICT: APPROVE\\n%s\\n' % (len(_t), n)); "
                f"print(n)"
            )
        else:
            pointer = (f"[cli-council r{rnd}/{role.name} · task: {summary}] "
                       f"Read the file {rel_prompt} and follow it exactly, then stop.")

        self.status(f"→ round {rnd}: dispatching to {role.name} ({role.cli})")
        if self.dry:
            # dry-run is a pure logic rehearsal: no tmux, no readiness, no waiting.
            self.status(f"   [dry-run] would send: {pointer[:80]}...")
            report_file.write_text(f"(dry-run) {role.name} placeholder\nVERDICT: APPROVE\n{nonce}\n")
            self.journal(kind="dispatch", role=role.name, round=rnd, nonce=nonce, dry=True, **({"fi": flow_index} if flow_index is not None else {}))
            return {"role": role.name, "round": rnd, "status": "ok",
                    "report": report_file.read_text(errors="replace")}, None
        self.ensure_ready(role)
        # fi = 剧本第几条(0 起);页面据此高亮正在执行的那张卡片。此前页面从检查点推算,而检查点
        # 在一轮**结束后**才写:第 1 步没有高亮,之后一直高亮的是上一条(2026-09-30)。
        self.journal(kind="dispatch", role=role.name, round=rnd, nonce=nonce, **({"fi": flow_index} if flow_index is not None else {}))
        if not self._dispatch(role, pointer, round=rnd):
            return {"role": role.name, "round": rnd, "status": "dead", "report": ""}, None
        return None, (report_file, nonce, pointer)

    def _finish_turn(self, role: Role, rnd: int, pending: tuple) -> dict:
        """一个 turn 的后半:等它交稿(撞限、等人、超时都在 _await_completion 里处理),返回结果。"""
        report_file, nonce, pointer = pending
        status = self._await_completion(role, report_file, nonce, pointer)
        if status == "ok":
            self._limit_attempts.pop(role.name, None)
        return {"role": role.name, "round": rnd, "status": status,
                "report": report_file.read_text(errors="replace") if report_file.exists() else ""}

    @staticmethod
    def _report_has_nonce(report_file: Path, nonce: str) -> bool:
        """报告里已有完成标记 = 这一轮已经交稿:屏幕上再像撞限文案也只是它自己的总结,不再判撞限,直接走收稿判定。
        例如，已完成的报告可能在总结中提到测试服务返回 HTTP 429。先检查报告，避免误判 CLI 限流。"""
        if not nonce or not report_file.exists():
            return False
        return bool(re.search(r"(?<![\w-])" + re.escape(nonce) + r"(?![\w-])",
                              report_file.read_text(errors="replace")))

    def _await_completion(self, role: Role, report_file: Path, nonce: str, pointer: str = "") -> str:
        """Completion signals, strongest first (audit 2026-08-29 hardened):
        1. nonce INSIDE the file (agents are told to end the report with it) — immediate;
        2. VERDICT:/TURN DONE in file, ONLY once the pane is back at its idle UI —
           prevents accepting a half-written report while the CLI is still working;
        3. nonce visible in pane, ONLY at idle — the literal sits in the prompt file and
           some CLIs render file contents mid-turn (t≈0 false positive otherwise).
        A turn-timeout that lands on a human-interaction screen pauses for the human and
        RE-ENTERS the wait with a fresh deadline (never abandons a live turn).
        BAN-SAFETY: a rate-limit banner during the wait triggers the hard-stop path.
        """
        ad = adapters.get(role.cli)
        end = _now() + self.c.turn_timeout
        # 2026-09-30 一次长 run 两次把没做完的 turn 当成做完:
        # - 续跑重做第 20 步,上次那份 _decision.md 还在(里面恰有 "VERDICT:"),coordinator 的后台
        #   agent 在跑时主界面看着空闲 → 旧文件被当成新决策,validator 收到的是过时的 briefing;
        # - validator 用工具显示了自己提示词里"最后一行必须是 CC-DONE-…"那一行,codex 两次工具调用
        #   之间忙碌标记消失一瞬 → 58 秒就判完成。
        # 所以:信号 2 只认这次派发之后写的文件;信号 3 只认单独成行的完成标记(提示词要求的就是单独一行)。
        # 并行组里别的组员后派发会改掉 _dispatched_wall,所以组员认自己那一次的时间
        fresh_since = (self._dispatched_at.get(role.name, self._dispatched_wall)
                       if role.name in self._group_live else self._dispatched_wall) - 2.0
        done_line = re.compile(r"^[\s•●⏺>*-]*" + re.escape(nonce) + r"\s*$", re.M)
        # 信号 1(报告里有完成标记)也要等它真的停手:2026-09-30 scout r11 先写了完成标记、又改了 12.6 分钟报告,
        # 补上"8 个网页全部抓取失败 / STATUS: PARTIAL";引擎一见标记就收,lead r13 拿到的是没有这几行的版本,
        # 据此关闭 OI-6、写出"8 个网页已存档"(实为 0 字节)——validator r19 判为 P0。
        # 现在:报告两次轮询之间没再变、且屏幕底部不在忙,才算交稿;忙碌标记卡住时,报告 10 分钟
        # (不超过半个 turn_timeout)不变也收;到 turn_timeout 时报告已带标记,中止它后照样收下。
        done_sig, done_since = None, 0.0
        waiting_seen = False
        compact_attempted = False
        tools = 0
        while True:
            self._check_stop()
            while _now() < end:
                # ---- 事件通道:CLI 自己说的比读屏准 ----
                # Stop / idle_prompt 只记录、不判输赢:此前"Stop 后 90 秒没报告就判失败"会把正在等后台 agent、
                # 或被循环类 hook 叫回去接着做的一轮判死。
                # 交稿与否只看报告和屏幕(下方),最长等 turn_timeout,到点时报告已带标记照样收下。
                for ev in (self._events.read_new(Path(role.event_log)) if role.event_log else []):
                    k = events.kind(ev)
                    if k in ("PreToolUse", "UserPromptSubmit"):
                        tools += k == "PreToolUse"
                        continue
                    if k == "Notification":
                        pay = ev.get("payload") or {}
                        msg = str(pay.get("message") or "")
                        # claude 的 Notification 有两类(2026-09-20 实测):
                        #   notification_type=idle_prompt「Claude is waiting for your input」
                        #     = 它闲着在等输入(通常是这一轮已经停了却没写报告),不是要人批准;
                        #   其余(权限请求之类)才是真的需要人。
                        self.journal(kind="cli_event", role=role.name, event=k,
                                     type=pay.get("notification_type", ""), message=msg[:120])
                        if pay.get("notification_type") == "idle_prompt":
                            continue
                        self._handle_waiting(role, f"CLI 报告需要人处理:{msg[:80] or k}")
                        end = _now() + self.c.turn_timeout
                        continue
                    if k == "Stop":             # 它说这一轮停了(只记录;可能还有后台 agent 或 hook 让它继续)
                        self.journal(kind="cli_event", role=role.name, event=k, tools=tools)
                        self.status(f"·  {role.name}: CLI 报告本轮停下(调用了 {tools} 次工具)— 等它交稿")
                    elif k in ("SessionStart", "PreCompact"):
                        self.journal(kind="cli_event", role=role.name, event=k)
                if self.stop_requested():
                    raise Stop("user stop")
                if not self._session_alive(role):
                    # 会话整个没了(被关、tmux 服务器退出):capture 返回空、is_shell 对空屏永远 False,
                    # 此前会空等整个 turn_timeout(1 小时)。按失败结算,下次派发前 ensure_ready 重建(2026-10-05)
                    self.status(f"✗ {role.name}: tmux 会话 {role.session} 不存在了 — 这一轮按失败处理,下次派发前重建")
                    self.journal(kind="session_gone", role=role.name, session=role.session)
                    return "dead"
                if tmuxio.is_shell(role.session):
                    self.status(f"✗ {role.name}: CLI exited (pane fell back to shell)")
                    return "dead"
                screen = tmuxio.capture(role.session)
                lim = self._cli_limit_state(role)
                if lim.startswith("waiting"):
                    self._note_limit_wait(role, lim.partition(":")[2])
                    end = _now() + self.c.turn_timeout   # 等窗口的时间不计入 turn 超时;恢复后再给一整段
                    time.sleep(_LIMIT_WAIT_POLL)
                    continue
                reported = self._report_has_nonce(report_file, nonce)
                if not lim and not reported and self._limit_confirmed(role, ad):
                    if role.name not in self._sent_panes:
                        self._sent_panes[role.name] = tmuxio.pane_info(role.session)
                    if self._resume_observed(role, report_file, nonce):
                        continue
                    retry_at = self._handle_limit(role)
                    how = self._wait_for_reset(role, retry_at, report_file, nonce)
                    ad = adapters.get(role.cli)  # a confirmed fallback can change both CLI and pane
                    if how == "ready" and pointer.strip():
                        if not self._resend(role, pointer + _RESUME_NOTE, report_file, nonce, redispatch=True):
                            return "dead"
                    end = _now() + self.c.turn_timeout
                    continue
                cf = ad.needs_compact(screen)
                if cf and not compact_attempted and not reported and not lim and ad.is_ready(screen):
                    compact_attempted = True
                    if role.name not in self._sent_panes:
                        self._sent_panes[role.name] = tmuxio.pane_info(role.session)
                    label, cmd = cf
                    self.status(f"🗜  {role.name}: {label} — 自动执行 {cmd} 后核实状态")
                    self.journal(kind="auto_compact", role=role.name, what=label, cmd=cmd)
                    how = self._compact(role, cmd, report_file, nonce)
                    self.journal(kind="compact_result", role=role.name, outcome=how)
                    if how == "dead":
                        return "dead"
                    if how == "ready" and pointer.strip():
                        if not self._resend(role, pointer + _RESUME_NOTE, report_file, nonce, after_compact=True):
                            return "dead"
                    end = _now() + self.c.turn_timeout
                    continue
                # turn 中途出现"要人处理"的画面(权限弹窗、planner 反问一句澄清问题……):立刻标
                # WAITING_HUMAN + 通知,别干等到 turn_timeout。2026-09-20 实测:coordinator 起草时
                # 反问"principles 和 task 说的是两件事,要按哪个做?",网页上「起草中…」挂了 7 分钟
                # 毫无提示,而该模板 turn_timeout=7200——真等下去是 2 小时。
                # 要求"连续两拍都在等且不忙":模型正文里写出类似措辞时不会误判(下一拍就变了)。
                if ad.is_waiting_human(screen) and not ad.busy_re.search(screen):
                    if waiting_seen:
                        self._handle_waiting(role, "turn 中途出现需要人处理的画面(权限/登录/反问)")
                        end = _now() + self.c.turn_timeout
                        waiting_seen = False
                    else:
                        waiting_seen = True
                        time.sleep(2.0)
                    continue
                waiting_seen = False
                hit = ad.dismissable(screen)      # turn 中途也可能弹可跳过的提示(agy 体验调查);别等到超时
                if hit:
                    label, keys = hit
                    self.status(f"↩  {role.name}: 自动跳过提示「{label}」")
                    self.journal(kind="auto_dismiss", role=role.name, what=label)
                    for k in keys:
                        self._check_stop()
                        tmuxio.send_key(role.session, k)
                        time.sleep(0.4)
                    time.sleep(1.5)
                    continue
                if report_file.exists():
                    txt = report_file.read_text(errors="replace")
                    if reported:
                        sig = (report_file.stat().st_mtime, len(txt))
                        busy = bool(ad.busy_re.search("\n".join(screen.splitlines()[-15:])))
                        if sig != done_sig:                  # 第一次见到,或它又改了报告:下一拍再看
                            done_sig, done_since = sig, _now()
                        elif not busy or _now() - done_since >= min(600.0, self.c.turn_timeout / 2):
                            self.status(f"✓ {role.name}: report received"
                                        + ("(忙碌标记一直没消失,报告已长时间未变)" if busy else ""))
                            return "ok"
                        time.sleep(2.0)
                        continue
                    if (("VERDICT:" in txt or "=== TURN DONE ===" in txt)
                            and ad.is_ready(screen) and report_file.stat().st_mtime >= fresh_since):
                        time.sleep(1.0)
                        self.status(f"✓ {role.name}: report received (idle-confirmed)")
                        return "ok"
                if done_line.search(screen) and ad.is_ready(screen):
                    time.sleep(2.0)
                    self.status(f"✓ {role.name}: completion token seen")
                    return "ok"
                time.sleep(2.0)
            self._check_stop()
            if ad.is_waiting_human(tmuxio.capture(role.session)):
                self._handle_waiting(role, "blocked at an interactive prompt during its turn")
                end = _now() + self.c.turn_timeout
                continue
            # T21:超时必须先中止对方,否则它继续跑而引擎已去派发下一个角色
            # —— 那就同时有两个 CLI 在动,直接违反"严格串行"(2026-09-01 实战暴露)。
            scr = tmuxio.capture(role.session)
            why = ad.error_hint(scr)
            self.status(f"✗ {role.name}: turn timed out after {self.c.turn_timeout:.0f}s"
                        + (f" — 屏幕上的错误: {why}" if why else ""))
            for key in ad.interrupt_keys:
                self._check_stop()
                tmuxio.send_key(role.session, key)
                time.sleep(1.0)
            for _ in range(10):          # 等它真的回到空闲
                self._check_stop()
                time.sleep(2)
                self._check_stop()
                s2 = tmuxio.capture(role.session)
                if ad.is_ready(s2) and not ad.is_waiting_human(s2):
                    self.status(f"   已中止 {role.name} 的当前 turn,该会话回到空闲")
                    break
            else:
                self.status(f"   ⚠ {role.name} 中止后仍未回到空闲,下一次派发前会再等")
            # 报告已带完成标记(它自己说交稿了),只是到点时还显示在忙:中止之后收下,不把做完的一轮当作失败
            kept = self._report_has_nonce(report_file, nonce)
            self.journal(kind="turn_timeout", role=role.name, error=why, kept_report=kept)
            if kept:
                self.status(f"✓ {role.name}: 报告已带完成标记,超时时它仍显示在忙 — 已中止,报告收下")
                return "ok"
            return "timeout"

    # ---- director mode: the coordinator decides each next step ----
    # CLI 的文件读取上限(Claude Code 实测 256KB;其它家未逐一实测,取同一保守值)。
    # 超过就等于把一份"读不进来的指令"甩给角色——2026-09-20 的死循环就是这么来的。
    READ_LIMIT = 256 * 1024

    def _guard_prompt_size(self, path: Path, text: str, who: str) -> None:
        """写 prompt 文件,并在它大到 CLI 读不动时**大声报警**(而不是静静地让 turn 超时)。"""
        path.write_text(text)
        n = len(text.encode())
        if n > self.READ_LIMIT:
            msg = (f"{who} 的 prompt 文件 {n:,} 字节,超过 CLI 的读取上限 "
                   f"{self.READ_LIMIT:,} —— 该角色将无法一次读入自己的指令,"
                   f"这一步大概率会超时。请缩短对话摘要(见 _reports_so_far 的长度保护)。")
            self.status(f"⚠ {msg}")
            self.journal(kind="prompt_too_large", role=who, bytes=n, limit=self.READ_LIMIT)

    def _reports_so_far(self, upto_step: int) -> str:
        """给 coordinator 看的"到目前为止的对话",**必须有上限**。

        2026-09-20 事故:此处原本把每一轮每个角色的报告**全文**拼进去,毫无长度保护。
        18 轮 × 8 角色之后 `_coordinator.prompt.md` 到了 343,796 字节,而 Claude Code 的
        Read 工具上限是 **256KB**,原始报错:
          「File content (335.7KB) exceeds maximum allowed size (256KB)」
        派发指针只说"读这个文件并照做",于是 coordinator 根本读不进自己的指令,只能用
        offset/limit 一次啃 ~5KB,啃不完 1800s 预算 → 连续两次 turn_timeout →
        `coordinator failed twice` → `--keep-going` 重启 → 文件一字未变 → 死循环。
        实测烧掉 4 小时 40 分,turns_done 纹丝不动。

        策略:最近几轮留全文(决策主要依据),更早的截断成头部摘录,并**始终保留
        VERDICT 行**(收敛判定要用)。整体再加硬上限,保证文件不随轮次无限膨胀。
        """
        chunks = []
        lo, hi = getattr(self, "_group_span", (0, 0))
        for s in range(1, upto_step):
            if lo <= s and upto_step <= hi:    # 给并行组的组员写 briefing:同组别人已经交的稿不带进去
                continue
            sd = self.rounds_dir / str(s)
            if not sd.exists():
                continue
            for f in sorted(sd.glob("*.report.md")):
                if f.name.startswith("_"):
                    continue
                body = f.read_text(errors="replace").strip()
                recent = s > upto_step - _DIGEST_RECENT_TURNS
                if not recent and len(body.encode()) > _DIGEST_OLD_KEEP:
                    verdicts = [ln for ln in body.splitlines() if _VERDICT_LINE.match(ln)]
                    body = (body.encode()[:_DIGEST_OLD_KEEP].decode("utf-8", "ignore").rstrip()
                            + f"\n…[早期报告已截断:原文 {len(body.encode()):,} 字节,"
                              f"全文在 {self.rounds_dir}/{s}/{f.name}]"
                            + ("\n" + "\n".join(verdicts) if verdicts else ""))
                chunks.append(f"### turn {s} · {f.name[:-10]}\n{body}")
        if not chunks:
            return "(no turns yet — the dialogue is just starting)"
        out = "\n\n".join(chunks)
        if len(out.encode()) > _DIGEST_TOTAL_MAX:   # 兜底硬顶(字节):丢最早的,保最近的
            while chunks and len("\n\n".join(chunks).encode()) > _DIGEST_TOTAL_MAX:
                chunks.pop(0)
            out = ("[更早的轮次已从本摘要中省略以守住长度上限;全文在 "
                   f"rounds/*/ 下]\n\n" + "\n\n".join(chunks))
        return out

    def _parse_decision(self, text: str) -> dict | None:
        m = re.search(r"^DECISION:\s*(NEXT|CONVERGED|ASK)\s*$", text, re.M | re.I)
        if not m:
            return None
        kind = m.group(1).upper()
        if kind == "CONVERGED":
            body = re.split(r"^FINAL:[ \t]*", text, maxsplit=1, flags=re.M)
            return {"converged": True, "next": "",
                    "text": body[1].strip() if len(body) > 1 else ""}
        if kind == "ASK":           # Form C(2026-10-07):coordinator 请操作员决定后再派下一位
            body = re.split(r"^QUESTION:[ \t]*", text, maxsplit=1, flags=re.M)
            return {"converged": False, "next": "", "ask": True,
                    "text": body[1].strip() if len(body) > 1 else ""}
        rm = re.search(r"^ROLE:\s*([A-Za-z0-9_\-]+)\s*$", text, re.M)
        if not rm or rm.group(1) not in self.c.order:
            return None
        body = re.split(r"^BRIEFING:[ \t]*", text, maxsplit=1, flags=re.M)
        # ROTATE 只认 BRIEFING 之前的那一行(briefing 正文里提到它不算);模板没启用互换时忽略
        rotate = bool(self.c.rotate_roles and _ROTATE_LINE.search(body[0]))
        return {"converged": False, "next": rm.group(1),
                "text": body[1].strip() if len(body) > 1 else "", "rotate": rotate}

    def _operator_directive(self, step: int) -> dict | None:
        """操作员指定下一位:run 目录下的 next.md(与 _decision.md 同格式,只接受 DECISION: NEXT)。
        2026-09-30:用户决定"下一次必须派 scout",写进 principles 后 coordinator 两次都没照办——
        能写进规则的只是建议,操作员的决定要由引擎执行。用一次即改名存档(不删),格式不对就交回 coordinator。"""
        f = self.state_dir / "next.md"
        if not f.exists():
            return None
        text = f.read_text(errors="replace")
        used = f.with_name(f"next.used-step{step}.md")
        f.rename(used)
        d = self._parse_decision(text)
        if d is None or d["converged"] or d.get("ask"):
            self.status(f"⚠ 操作员指令格式不对(只接受 DECISION: NEXT + 有效 ROLE),已存为 {used.name},改由 coordinator 决定")
            self.journal(kind="operator_directive", step=step, ok=False)
            return None
        sd = self.rounds_dir / str(step)
        sd.mkdir(parents=True, exist_ok=True)
        (sd / "_decision.md").write_text(text)
        self.status(f"→ turn {step}: 操作员指定 {d['next']}(本步不经 coordinator)")
        self.journal(kind="operator_directive", step=step, role=d["next"], ok=True)
        return d

    # ---- 反馈检查点 ----
    def _feedback_dir(self) -> Path:
        return self.state_dir / "feedback"

    def _feedback_section(self) -> str:
        """你此前给过的反馈,原文进入之后每个角色与 coordinator 的提示词(最近 8 条全文,更早的指路径)。"""
        fdir = self._feedback_dir()
        files = (sorted(fdir.glob("step*.md"), key=lambda f: (f.stat().st_mtime_ns, f.name))   # 按给出的先后
                 if fdir.is_dir() else [])
        if not files:
            return ""
        head = f"(更早的 {len(files) - 8} 条在 {fdir})\n\n" if len(files) > 8 else ""
        body = "\n\n".join(f.read_text(errors="replace").strip() for f in files[-8:])
        return ("\n## 操作员的反馈 — 必须遵从;优先级高于 coordinator briefing、剧本默认要求与此前任何报告,"
                "与之冲突的既有结论要改\n" + head + body + "\n")

    def _ask_feedback(self, step: int, question: str, who: str, report: Path | None = None, source: str = "") -> bool:
        """暂停请你反馈。触发:角色报告里的 `ASK-HUMAN:` 行(source=report)、coordinator 的 DECISION: ASK(coordinator)、
        网页「✋ 插话」/ run 目录下的 ask 文件(ask)。面板给你看问题与报告;你的反馈存到 feedback/stepNNN.md,
        从此进入所有后续提示词(_feedback_section)。dry 模式没人可问,记一笔跳过。返回是否收到了反馈。"""
        if self.dry:
            self.journal(kind="feedback_skipped", step=step, source=source, dry=True)
            return False
        excerpt = report.read_text(errors="replace")[:3000] if report and report.exists() else ""
        # 真服务器走查(2026-10-07):插话时标题曾是"你 等你反馈:你按了…",别扭;按来源措辞
        reason = ("你按了「✋ 插话」:下一步派发前等你的反馈" if source == "ask"
                  else f"{who} 等你反馈:{' '.join(question.split())[:120]}")
        d = self._pause_for_decision(
            "feedback", reason, ["feedback", "continue", "stop"],
            step=step, role=who, question=question, source=source, report=str(report) if report else "", excerpt=excerpt)
        if d["choice"] == "stop":
            raise Stop("user stop (feedback)")
        text = d["value"].strip()
        if d["choice"] == "continue" or not text:
            self.journal(kind="feedback", step=step, source=source, none=True)
            self.status("▶ 你没有反馈,继续")
            return False
        fdir = self._feedback_dir()
        fdir.mkdir(parents=True, exist_ok=True)
        f = fdir / f"step{step:03d}.md"
        n = 2
        while f.exists():
            f = fdir / f"step{step:03d}-{n}.md"
            n += 1
        when = f"第 {step} 步之后" if step else "开始前"
        f.write_text(f"### {when} · {time.strftime('%Y-%m-%d %H:%M')} · 针对:{' '.join(question.split())[:200]}\n\n{text}\n")
        self.journal(kind="feedback", step=step, source=source, file=str(f), text=text[:300])
        self.status(f"📝 收到你的反馈({len(text)} 字),已进入之后所有提示词:{f.name}")
        return True

    def _maybe_ask_from_report(self, step: int, role: Role, res: dict) -> None:
        """角色在报告里写了 `ASK-HUMAN: …`(提示词告诉它:需要操作员决定时才写)→ 交稿后暂停请你回答。
        问题 = 那一行 + 紧接着的非空行(到空行、VERDICT 行或完成标记为止;自查 2026-10-07:此前把 VERDICT 行和
        完成标记也当成了问题的一部分),最多 1500 字。"""
        if res.get("status") != "ok":
            return
        text = res.get("report", "")
        m = _ASK_HUMAN.search(text)
        if not m:
            return
        extra = []
        for ln in text[m.end():].split("\n")[1:]:
            s = ln.strip()
            if not s or _VERDICT_LINE.match(ln) or s.startswith("CC-DONE-"):
                break
            extra.append(s)
        first = m.group(1).strip("`*_ \t")
        q = "\n".join(x for x in [first] + extra if x)[:1500]
        if not q:                                            # 只有标记没有问题(例如一行孤零零的 **ASK-HUMAN:**):不算
            return
        self._ask_feedback(step, q, role.name, self.rounds_dir / str(step) / f"{role.name}.report.md", source="report")

    def _honour_ask_request(self, step: int) -> None:
        """网页「✋ 插话」(/api/ask)或你手工放的 run 目录 ask 文件:下一步派发前暂停等你的反馈。用一次即改名存档。"""
        f = self.state_dir / "ask"
        if not f.exists():
            return
        f.rename(f.with_name(f"ask.used-step{step}"))
        self.journal(kind="ask_request", step=step)
        self._ask_feedback(step, "看一眼最新的报告/产出,写下你的反馈:要改什么、选哪个、为什么", "你", source="ask")

    # ---- 模型互换(2026-10-17;见 Council.rotate_roles) ----
    def _rotate_file(self) -> Path:
        return self.state_dir / "rotate.json"

    def _rotate_state(self) -> dict:
        try:
            d = json.loads(self._rotate_file().read_text())
        except (OSError, ValueError):
            return {}
        return d if isinstance(d, dict) else {}

    def _save_rotate_state(self, st: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        tmp = self._rotate_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(st, ensure_ascii=False))
        tmp.replace(self._rotate_file())

    def _rotation_specs(self) -> list:
        return [(r.cli, r.model, r.effort) for r in (self.c.role(n) for n in self.c.rotate_roles)]

    def _prepare_rotation(self) -> None:
        """启动 / 续跑时:上次互换过、模板里这几个角色仍是同一组模型(只是排列不同)→ 沿用互换后的分配;
        模板换了模型组 → 以模板为准,互换记录重新计。没有基线就以现在的正文为基线。"""
        if not self.c.rotate_roles:
            return
        st = self._rotate_state()
        specs = self._rotation_specs()
        saved = [tuple((st.get("assign") or {}).get(n) or ()) for n in self.c.rotate_roles]
        if st.get("count") and sorted(saved) != sorted(specs):
            self.status("模板里参与互换的模型组变了:以模板为准,互换记录重新计")
            st = {}
        elif st.get("count") and saved != specs:
            for n, s in zip(self.c.rotate_roles, saved):
                r = self.c.role(n)
                r.cli, r.model, r.effort = s
            got = {n: _spec_str(s) for n, s in zip(self.c.rotate_roles, saved)}
            self.status("续跑:沿用上次互换后的模型分配(" + ";".join(f"{k}={v}" for k, v in got.items()) + ")")
            self.journal(kind="rotate_restored", assign=got)
        if not st.get("base"):
            st.update(base=_latest_docs(self.c.workspace, self.c.rotate_watch), t=time.time(),
                      count=int(st.get("count", 0)),
                      assign={n: list(s) for n, s in zip(self.c.rotate_roles, self._rotation_specs())})
            self._save_rotate_state(st)

    def _rotation_section(self) -> str:
        """coordinator 提示词里的一节:现在谁用什么模型、互换后变成什么、自上次互换以来正文改了多少(引擎实测)。"""
        if not self.c.rotate_roles:
            return ""
        st = self._rotate_state()
        specs = self._rotation_specs()
        ch = _body_change(st.get("base") or {}, _latest_docs(self.c.workspace, self.c.rotate_watch))
        pct = f"约 {100.0 * ch['changed'] / ch['total']:.1f}%" if ch["total"] else "—"
        since = (f"上次互换在第 {st.get('step')} 步(累计 {st.get('count')} 次)" if st.get("count") else
                 f"还没互换过;基线 = {time.strftime('%m-%d %H:%M', time.localtime(st.get('t') or time.time()))} 启动时的正文")
        pairs = lambda ss: ";".join(f"{n} = {_spec_str(s)}" for n, s in zip(self.c.rotate_roles, ss))
        return f"""
## 模型互换(模板 rotate_roles 启用;引擎执行,coordinator 不参与)
- 现在:{pairs(specs)}
- 写 ROTATE: yes 时,派发前换成:{pairs(_rotated(specs))}(每个角色接过前一位的模型;换了的角色新开会话,靠文件交接)
- 正文改动(引擎实测,自上次互换以来,按同一篇文档的最新版本逐行比较):增删 {ch['changed']} 行 / 现共 {ch['total']} 行({pct});改过的文档:{'、'.join(ch['docs']) or '无'}。{since}
- 用法:在 Form A 的 ROLE 行下面加一行 `ROTATE: yes`。何时互换以操作员的反馈为准。
"""

    def _rotate_models(self, step: int) -> None:
        """coordinator 写了 ROTATE: yes:派发前让 rotate_roles 循环换位(换了的角色重建会话到新模型)。
        某个角色换不成就留在原模型并把原会话拉回来,其余照换;结果记 journal 与 rotate.json(续跑时沿用)。"""
        roles = [self.c.role(n) for n in self.c.rotate_roles]
        old = [(r.cli, r.model, r.effort) for r in roles]
        done, failed = {}, {}
        for r, o, n in zip(roles, old, _rotated(old)):
            if o == n:
                done[r.name] = _spec_str(n)
                continue
            r.cli, r.model, r.effort = n
            try:
                cmd = r.launch_command()
            except ValueError as e:
                r.cli, r.model, r.effort = o
                failed[r.name] = f"{_spec_str(n)}({e})"
                continue
            self.status(f"🔄 {r.name}: {_spec_str(o)} → {_spec_str(n)}")
            if self.dry or self._launch_role_session(r, cmd):
                done[r.name] = _spec_str(n)
                for d in (self._fallback_at, self._limit_attempts, self._limit_waited):
                    d.pop(r.name, None)
                continue
            failed[r.name] = f"{_spec_str(n)} 起不来,留在 {_spec_str(o)}"
            r.cli, r.model, r.effort = o
            self._launch_role_session(r, r.launch_command())
        st = self._rotate_state()
        st.update(step=step, t=time.time(), count=int(st.get("count", 0)) + 1,
                  assign={r.name: [r.cli, r.model, r.effort] for r in roles},
                  base=_latest_docs(self.c.workspace, self.c.rotate_watch))
        self._save_rotate_state(st)
        self.journal(kind="rotate", step=step, assign=done, failed=failed)
        msg = "按 coordinator 的 ROTATE 互换模型:" + ";".join(f"{k}={v}" for k, v in done.items())
        self.status(f"🔄 {msg}" + (f";没换成:{failed}" if failed else ""))
        _notify("cli-council: 模型互换", msg[:200])

    def direct_step(self, step: int) -> dict | None:
        """One coordinator decision turn: who speaks next (any role, any number of
        times) with what briefing — or CONVERGED with the final answer."""
        coord = self.c.coordinator
        sd = self.rounds_dir / str(step)
        sd.mkdir(parents=True, exist_ok=True)
        decision_file = sd / "_decision.md"
        decision_rel = f".council/runs/{self.run_id}/rounds/{step}/_decision.md"
        nonce = f"CC-DONE-{uuid.uuid4().hex[:8]}"
        if self.dry or coord.cli == "echo":
            # scripted dialogue for selftests: everyone once, then role #1 AGAIN
            # (proves a role can speak multiple times), then converge. If a flow just
            # finished (phase-1 did the work), converge immediately.
            seq = list(self.c.order) + [self.c.order[0]]
            if self.c.flow:
                content = "DECISION: CONVERGED\nFINAL:\n[scripted] 剧本已走完,收敛。"
            elif step <= len(seq):
                content = (f"DECISION: NEXT\nROLE: {seq[step - 1]}\nBRIEFING:\n"
                           f"[scripted] turn {step}: focus on the task.")
            else:
                content = ("DECISION: CONVERGED\nFINAL:\n"
                           "[scripted] all roles spoke (one twice) and confirmed; converged.")
            if self.dry:
                decision_file.write_text(content)
            else:
                frag = f"'{nonce[:3]}' + '{nonce[3:]}'"
                pointer = (f"import pathlib; n = {frag}; p = pathlib.Path({str(decision_file)!r}); "
                           f"p.parent.mkdir(parents=True, exist_ok=True); "
                           f"p.write_text({content!r}); print(n)")
                self.status(f"→ turn {step}: coordinator (echo) deciding")
                self.ensure_ready(coord)
                if not self._dispatch(coord, pointer, step=step):
                    return None
                if self._await_completion(coord, decision_file, nonce) != "ok":
                    return None
            self.journal(kind="decision", step=step, scripted=True)
            return self._parse_decision(decision_file.read_text(errors="replace"))
        roles_desc = "\n".join(
            f"- {n} (cli: {self.c.role(n).cli}): "
            f"{(self.c.role(n).prompt.splitlines() or [''])[0]}"
            for n in self.c.order)
        principles = (f"\n## 全体统一原则\n{self.c.principles.strip()}\n"
                      if self.c.principles.strip() else "")
        rotate_opt = ("\n(Optional in Form A, only as the model-rotation section above describes: a line "
                      "`ROTATE: yes` right after the ROLE line — the engine rotates the models before dispatching ROLE.)"
                      if self.c.rotate_roles else "")
        prompt = f"""# cli-council coordinator decision — turn {step}

## The task
{self.task}
{principles}
## Your coordinator instructions
{coord.prompt}
{self._feedback_section()}
## Roles available (you decide who speaks next; any role may speak any number of times)
{roles_desc}
{self._rotation_section()}
## Dialogue so far
(为守住你的单文件读取上限,较早轮次的报告可能已截断,但每处截断都标注了原文的完整路径。
你有权也应当按需去读那些原文——决策需要哪轮的细节就读哪轮,不必全读。)
{self._reports_so_far(step)}

## What to do now (REQUIRED — strict format)
Write the file {decision_rel} in EXACTLY one of these three forms:

Form A — someone should speak next:
DECISION: NEXT
ROLE: <one role name from the list>
BRIEFING:
<what this role must do THIS turn — specific, actionable, honest about open problems>{rotate_opt}

Form B — the work is genuinely finished:
DECISION: CONVERGED
FINAL:
<the final answer / where the deliverables are>

Form C — the operator needs to decide on scope, priorities or an unresolved trade-off.
DECISION: ASK
QUESTION:
<Identify the decision, relevant files and available options.>
The engine pauses and includes the answer in your next prompt under "操作员的反馈".
Reserve questions for decisions that require the operator's judgement.

Discipline: when a reviewer-type role reports problems, the responsible role MUST speak
next to address them — never skip past unresolved findings. Declare CONVERGED only after
the reviewer explicitly confirmed (VERDICT: APPROVE in its latest report).
Then print this token ALONE on its own line: {nonce}
"""
        self._guard_prompt_size(sd / "_coordinator.prompt.md", prompt, "coordinator")
        prompt_rel = f".council/runs/{self.run_id}/rounds/{step}/_coordinator.prompt.md"
        pointer = (f"[cli-council turn {step}/coordinator] "
                   f"Read the file {prompt_rel} and follow it exactly, then stop.")
        self.status(f"→ turn {step}: coordinator ({coord.cli}) deciding next speaker")
        self.ensure_ready(coord)
        self.journal(kind="decision_dispatch", step=step, nonce=nonce)
        if not self._dispatch(coord, pointer, step=step):
            return None
        st = self._await_completion(coord, decision_file, nonce)
        self.journal(kind="decision", step=step, status=st)
        if not decision_file.exists():
            return None
        d = self._parse_decision(decision_file.read_text(errors="replace"))
        if d is None:
            time.sleep(2)   # guard against a partially-written file at first read
            d = self._parse_decision(decision_file.read_text(errors="replace"))
        return d

    def compose_step_briefing(self, step: int, role: Role, step_prompt: str,
                              k: int, total: int) -> str:
        """剧本模式:coordinator 为该角色的这次出场补全 briefing(用户预设 verbatim 保留)。
        Fail-open:失败/超时则该步只用用户预设默认 prompt 继续走剧本。"""
        coord = self.c.coordinator
        sd = self.rounds_dir / str(step)
        sd.mkdir(parents=True, exist_ok=True)
        bf = sd / "_briefing.md"
        nonce = f"CC-DONE-{uuid.uuid4().hex[:8]}"
        if self.dry:
            bf.write_text(f"(dry) briefing for {role.name}, 出场 {k}/{total}")
            self.journal(kind="briefing", step=step, dry=True)
            return bf.read_text()
        if coord.cli == "echo":
            frag = f"'{nonce[:3]}' + '{nonce[3:]}'"
            canned = f"[echo-coordinator] 出场 {k}/{total} briefing for {role.name}."
            pointer = (f"import pathlib; n = {frag}; p = pathlib.Path({str(bf)!r}); "
                       f"p.parent.mkdir(parents=True, exist_ok=True); "
                       f"p.write_text({canned!r}); print(n)")
        else:
            principles = (f"\n## 全体统一原则\n{self.c.principles.strip()}\n"
                          if self.c.principles.strip() else "")
            prompt = f"""# cli-council 剧本步骤补全 — turn {step}(出场 {k}/{total}: {role.name})

## The task
{self.task}
{principles}
## Your coordinator instructions
{coord.prompt}
{self._feedback_section()}
## 该角色职责(verbatim,不得改写)
{role.prompt}

## 该次出场的用户预设默认 prompt(verbatim,不得改写;会与你的 briefing 一同发给它)
{step_prompt}

## Dialogue so far
(为守住你的单文件读取上限,较早轮次的报告可能已截断,但每处截断都标注了原文的完整路径。
你有权也应当按需去读那些原文——决策需要哪轮的细节就读哪轮,不必全读。)
{self._reports_so_far(step)}

## What to do now (REQUIRED)
把这次出场的补全 briefing 写入文件 {bf}
——结合任务与已有报告把默认要求具体化(指名文件/问题/验收点),不复述职责与默认 prompt,30 行内。
然后单独打印这一行 token: {nonce}
"""
            (sd / "_briefing.prompt.md").write_text(prompt)
            pointer = (f"[cli-council turn {step}/coordinator briefing] "
                       f"Read the file {sd / '_briefing.prompt.md'} and follow it exactly, then stop.")
        self.status(f"→ turn {step}: coordinator 为 {role.name}(出场 {k}/{total}) 补全 briefing")
        self.ensure_ready(coord)
        if not self._dispatch(coord, pointer, step=step):
            return ""
        st = self._await_completion(coord, bf, nonce)
        self.journal(kind="briefing", step=step, status=st)
        return bf.read_text(errors="replace") if bf.exists() else ""

    def _gate_role_name(self) -> str:
        """收敛门控角色:显式 gate_role 优先;否则自动识别(名含 review 或 product_only)。"""
        if self.c.gate_role and self.c.gate_role in self.c.order:
            return self.c.gate_role
        for n in self.c.order:
            if "review" in n.lower() or self.c.role(n).visibility == "product_only":
                return n
        return ""

    def _vote_error(self, result: dict | None, attempts: dict, *, allow_changes=False) -> str:
        if not result:
            return "缺少可核实的本轮报告"
        name = result["role"]
        verified = self._last_result_from_disk(name, result.get("round"), attempts)
        if (not verified or result.get("status") != "ok" or result.get("run_id", self.run_id) != self.run_id
                or verified["report"] != result.get("report")):
            return f"{name}: 无法核实最近一次派发、完成标记或成功记录"
        if allow_changes and verified["verdict"] == "CHANGES":
            return ""
        return f"{name}: {verified['reason']}" if verified["reason"] else ""

    def _gate_votes(self, last_result: dict | None, attempts: dict) -> list:
        gate = self._gate_role_name()
        if not last_result or not gate or last_result.get("role") == gate:
            return [last_result]
        step = attempts.get(gate, ({}, {}))[0].get("round")
        end = last_result.get("round")
        start = end - len(self.c.flow) + 1 if end and self.c.flow and not self.c.coordinator else 1
        review = self._last_result_from_disk(gate, step, attempts) if step and end and start <= step <= end else None
        return [last_result, review]

    def _gate_satisfied(self, last_result: dict | None) -> tuple[bool, str]:
        """The most recent reviewer and the last speaker must each approve."""
        attempts = self._latest_turns()
        for result in self._gate_votes(last_result, attempts):
            problem = self._vote_error(result, attempts)
            if problem:
                return False, problem
        return True, ""

    def _check_repeat(self, results: list, *, flow=False) -> None:
        """A valid CHANGES can start another pass. An ambiguous vote needs human review."""
        attempts = self._latest_turns()
        votes = self._gate_votes(results[-1], attempts) if flow else results
        for result in votes:
            if result and result.get("status") in ("dead", "timeout") and not result.get("report"):
                continue  # the existing circuit breaker governs failures with no report
            reason = self._vote_error(result, attempts, allow_changes=True)
            if reason:
                raise Stop(f"review required: {reason}。报告已保留,请人工核实")

    # ---- 并行组(2026-11-23;见 Council.flow_parallel) ----
    def _group_settled(self, members: list) -> dict:
        """续跑时:这一组里哪些组员上次已经交过稿(journal 里最后一次派发之后有 turn_done)。
        返回 {step: 结果};交过的不再派(与串行一样:做完的步不重做,失败的步也不重做)。"""
        if self.dry or not self.journal_path.exists():
            return {}
        want = {(role.name, s) for s, _fi, role, _p in members}
        state: dict = {}
        for line in self.journal_path.read_text(errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            key = (ev.get("role"), ev.get("round"))
            if key not in want:
                continue
            if ev.get("kind") == "dispatch":
                state.pop(key, None)
            elif ev.get("kind") == "turn_done":
                state[key] = ev.get("status", "ok")
        out = {}
        for (name, s), st in state.items():
            f = self.rounds_dir / str(s) / f"{name}.report.md"
            out[s] = {"role": name, "round": s, "status": st,
                      "report": f.read_text(errors="replace") if f.exists() else ""}
        return out

    def _briefing_on_disk(self, step: int) -> str | None:
        """续跑时:这一步的 briefing 上次已经写好(journal 里有 status=ok)就直接用,不再麻烦 coordinator 一次。"""
        f = self.rounds_dir / str(step) / "_briefing.md"
        if self.dry or not f.exists() or not self.journal_path.exists():
            return None
        ok = False
        for line in self.journal_path.read_text(errors="replace").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("kind") == "briefing" and ev.get("step") == step:
                ok = ev.get("status") == "ok" and not ev.get("dry")
        return f.read_text(errors="replace") if ok else None

    def _run_group(self, step0: int, group: list, passes: int, rejects: int,
                   last_result: dict | None, last_step: int) -> list:
        """跑一个并行组:剧本第 group[0]..group[-1] 条(0 起)同时进行,step 号 = step0+1 起,一条一个。
        返回各组员的结果(按剧本顺序)。做法和人同时开着几个终端一样:
          - briefing 先由 coordinator 一条一条写完,之后才开始派发(coordinator 只有一个终端);
          - 第一次派发一个一个发,两次之间照旧隔 pace(),只是不等上一个干完。组员撞限 / 压缩上下文 / 换 CLI
            之后的重派由它自己的线程发,和串行时一样不另外排队;
          - 组员之间互相看不到:提示词与 briefing 不带同组别人的报告,COUNCIL_NOTES 等整组交齐才一起写入。
        每个组员一交稿就记进 journal 并存检查点(mode=flow-group,游标停在组的开头):中途停了,
        续跑时交过稿的不重做。"""
        flow = self.c.flow
        members = [(step0 + 1 + k, fi, self.c.role(flow[fi][0]), flow[fi][1]) for k, fi in enumerate(group)]
        results = self._group_settled(members)
        earlier = set(results)                          # 上一次(停止之前)交的稿
        todo = [m for m in members if m[0] not in results]
        names = [m[2].name for m in members]
        open_ = [True]

        def checkpoint() -> None:
            self.save_checkpoint(step=step0, fi=group[0], passes=passes, rejects=rejects,
                                 last_role=(last_result or {}).get("role", ""), last_step=last_step,
                                 mode="flow-group")

        def settle(s: int, res: dict) -> None:          # 组员在自己的线程里调用:一次只进一个
            with self._group_lock:
                if not open_[0]:                        # 组已经收尾(3 分钟没停下来的线程后来才交):留给续跑认领
                    return
                self.turns_done += 1
                self._record_turn(res)
                results[s] = res
                checkpoint()

        self._group_span = (members[0][0], members[-1][0])
        try:
            self.status(f"⇉ turn {members[0][0]}–{members[-1][0]}: 并行组 {' + '.join(names)}"
                        + (f"(其中 {len(results)} 个上次已交稿,不重做)" if results else ""))
            self.journal(kind="group_start", steps=[m[0] for m in members], roles=names, fis=list(group),
                         settled=sorted(results))
            with_brief = bool(self.c.coordinator and self.c.coordinator_briefings)
            briefings = {s: self._briefing_on_disk(s) for s, _fi, _role, _p in todo} if with_brief else {}
            # 整组要几个 turn 一次问清:组员各 1 个,还没写的 briefing 各 1 个(到顶就在开跑前暂停问你,不跑到一半)
            self._check_ceiling(len(todo) + sum(1 for b in briefings.values() if b is None))
            for s, fi, role, prompt in todo:
                if with_brief and briefings[s] is None:
                    briefings[s] = self.compose_step_briefing(s, role, prompt, fi + 1, len(flow))
                    self.turns_done += 1
                    checkpoint()                        # 写一条存一次:这时停下,续跑不会少算已经花掉的 turn
                    self.pace()
            checkpoint()
            if self.dry or len(todo) < 2:
                for i, (s, fi, role, prompt) in enumerate(todo):
                    if i:
                        self.pace()
                    settle(s, self.run_turn(role, s, briefings.get(s, ""), step_default=prompt, flow_index=fi))
            else:
                self._run_group_live(todo, briefings, settle)
            # 整组交齐了才写进共享的 NOTES(按剧本顺序):还在干活的组员读不到别人的报告
            noted = (self.product_notes.read_text(errors="replace")
                     if earlier and self.product_notes.exists() else "")
            for m in members:
                res = results[m[0]]
                if m[0] in earlier and f"\n## round {res['round']} · {res['role']} [" in noted:
                    continue                            # 上次停在"写完 NOTES、还没存检查点"之间:不写第二遍
                self._note(res)
            self.journal(kind="group_done", steps=[m[0] for m in members],
                         status={results[m[0]]["role"]: results[m[0]]["status"] for m in members})
            return [results[m[0]] for m in members]
        finally:
            with self._group_lock:
                open_[0] = False
                self._group_span = (0, 0)

    def _run_group_live(self, todo: list, briefings: dict, settle) -> None:
        """并行组的真正并行部分:逐个派发(之间隔 pace()),每个组员一条线程等它交稿,交了由这条线程自己记账。
        任何一个组员要停 run(你点了停止、撞限后选了 stop、出了没料到的错)→ 其余组员下一次轮询就跟着停,
        停因原样交回主线程。CLI 自己手头的那一轮不会被打断(与串行时点停止一样),续跑时认领或重派。"""
        for _s, _fi, role, _p in todo:
            self.ensure_ready(role)            # 还没有组员在干活:画面认不出时可以请 coordinator 看;组开跑后就不能了
        self._group_live = frozenset(role.name for _s, _fi, role, _p in todo)
        self._group_abort = ""
        failed: dict = {}                      # step → 组员线程里 Stop 以外的异常
        threads: dict = {}

        def worker(s: int, role: Role, pending: tuple) -> None:
            try:
                settle(s, self._finish_turn(role, s, pending))
            except Stop as e:
                self._group_abort = self._group_abort or str(e) or "stop"
            except BaseException as e:         # 线程里的异常不会自己传到主线程:记下来,主线程收尾后原样抛出
                failed[s] = e
                self._group_abort = self._group_abort or f"{role.name}: {e!r}"

        own = None                             # 主线程自己抛出的异常
        try:
            for i, (s, fi, role, prompt) in enumerate(todo):
                if i:
                    self.pace()                # 两次派发之间的间隔;期间有人要停,这里就抛 Stop
                res, pending = self._begin_turn(role, s, briefings.get(s, ""), prompt, fi)
                if pending is None:
                    settle(s, res)             # 不用等的:报告已在盘上被认领 / 派发被拒
                else:
                    threads[s] = threading.Thread(target=worker, args=(s, role, pending),
                                                  name=f"council-{role.name}", daemon=True)
                    threads[s].start()
            while not self._group_abort and any(t.is_alive() for t in threads.values()):
                time.sleep(0.5)
        except BaseException as e:
            own = e
            self._group_abort = self._group_abort or (str(e) if isinstance(e, Stop) else f"engine: {e!r}") or "stop"
            raise
        finally:
            deadline = time.monotonic() + 180  # 轮询间隔都是秒级;压缩上下文那一段最长约 2 分钟不看停止标记
            for t in threads.values():
                t.join(timeout=max(0.0, deadline - time.monotonic()))
            stuck = [t.name for t in threads.values() if t.is_alive()]
            if stuck:
                self.status(f"⚠ 并行组收尾:{', '.join(stuck)} 3 分钟内没停下来(线程随进程结束)")
            reason = self._group_abort
            self._group_live = frozenset()
            self._group_abort = ""
            errors = [failed[s] for s in threads if s in failed]
            if own is None or isinstance(own, Stop):
                # 主线程自己的 Stop 多半只是"跟着停"(pace 里看到停止标记):真正的停因是组员先报的那个
                if errors:
                    raise errors[0]
                if reason and reason != str(own or ""):
                    raise Stop(reason)

    def _run_directed(self) -> str:
        r = self._resume            # 恢复态(空 dict = 全新开始)
        rejects = int(r.get("rejects", 0))
        fails = 0
        step = int(r.get("step", 0))
        flow = list(self.c.flow)
        fi = int(r.get("fi", 0))          # 剧本游标
        passes = int(r.get("passes", 0))  # 无 coordinator 时剧本已完整走过几遍
        # 上一位发言者的报告在哪一步:通常就是 step;coordinator 的 ASK 之后存的检查点(mode=asked)另记 last_step,
        # 否则续跑后门控找不到那份报告,紧接着的 CONVERGED 会被白驳回一次(自查 2026-10-07)
        last_step = int(r.get("last_step", step)) if r else 0
        last_result = self._last_result_from_disk(r.get("last_role", ""), last_step) if r else None
        if r:
            self.status(f"续跑:step={step} 剧本游标={fi}/{len(flow)} 已重跑={passes} 遍"
                        f" 上一位发言者={r.get('last_role') or '—'}"
                        f"{'(报告已从盘上恢复)' if last_result else ''}")
        while True:
            self._honour_ask_request(step)        # 你按了「✋ 插话」:派下一步前先听你的
            # 下一步要几个 turn:剧本步 1 个(coordinator 逐步 briefing 再 +1);剧本走完后决策 + 派发 2 个。
            # 到顶不默默停,暂停问你(此前决策先耗掉 1 个、派发前才发现到顶,白用一次 coordinator)
            # ---------- 阶段一:发言剧本(每次出场使用用户预设的默认 prompt) ----------
            group = self.c.flow_group(fi) if fi < len(flow) else []
            turns = None                          # 这一圈在剧本里跑完的 [(step, 角色, 结果), ...]
            if len(group) > 1:
                # 并行组:这几条同时跑(各占一个 step 号,与串行时的编号一样),全部交稿后才往下走
                results = self._run_group(step, group, passes, rejects, last_result, last_step)
                turns = [(step + 1 + k, self.c.role(res["role"]), res) for k, res in enumerate(results)]
                step += len(group)
                fi = group[-1] + 1
                last_result, last_step = results[-1], step
                self.save_checkpoint(step=step, fi=fi, passes=passes, rejects=rejects,
                                     last_role=results[-1]["role"], last_status=results[-1]["status"],
                                     mode="flow")
            elif fi < len(flow):
                self._check_ceiling(2 if (self.c.coordinator and self.c.coordinator_briefings) else 1)
                step += 1
                step_role, step_prompt = flow[fi]
                fi += 1
                role = self.c.role(step_role)
                briefing = ""
                if self.c.coordinator and self.c.coordinator_briefings:
                    briefing = self.compose_step_briefing(step, role, step_prompt, fi, len(flow))
                    self.turns_done += 1
                    self.pace()
                    self._check_ceiling(1)
                res = self.run_turn(role, step, briefing, step_default=step_prompt, flow_index=fi - 1)
                self.turns_done += 1
                self.harvest(res)
                last_result, last_step = res, step
                self.save_checkpoint(step=step, fi=fi, passes=passes, rejects=rejects,
                                     last_role=res["role"], last_status=res["status"],
                                     mode="flow")
                turns = [(step, role, res)]
            if turns is not None:
                for _s, _role, res in turns:
                    if res["status"] in ("dead", "timeout"):
                        self.consecutive_fail += 1
                        if self.consecutive_fail >= 3:
                            self.status("⛔ circuit breaker: 3 consecutive failed turns — stopping")
                            raise Stop("circuit breaker")
                    else:
                        self.consecutive_fail = 0
                for s, role, res in turns:
                    self._maybe_ask_from_report(s, role, res)    # 它写了 ASK-HUMAN:→ 暂停请你回答
                self.pace()
            if fi == len(flow) and not self.c.coordinator:
                # 纯剧本模式:门控通过即收敛;否则整本重跑。
                # until_converge=true → 运行到收敛(不受遍数限制,仅受 max_turns_per_run 硬顶);
                # false → 最多 max_rounds 遍。
                ok, _why = self._gate_satisfied(last_result)
                if ok:
                    self.status("🎉 剧本走完且门控通过 — converged")
                    self.journal(kind="converged", step=step)
                    return "converged"
                self.status(f"门控未通过: {_why}")
                self._check_repeat([last_result], flow=True)
                passes += 1
                if not self.c.until_converge and passes >= self.c.max_rounds:
                    self.status(f"剧本已重复 {passes} 遍仍未通过门控 — 按遍数上限停止")
                    return "max_rounds"
                tail = "(运行到收敛模式,仅受硬顶保护)" if self.c.until_converge else ""
                self.status(f"门控未通过,剧本第 {passes + 1} 遍重跑{tail}")
                fi = 0
                self.save_checkpoint(step=step, fi=0, passes=passes,
                                    rejects=rejects, last_role="", mode="flow-restart")
                continue
            if turns is not None:
                continue
            # ---------- 阶段二:coordinator 动态决策(剧本走完或无剧本) ----------
            self._check_ceiling(2 if self.c.coordinator else 1)
            step += 1
            decision = self._operator_directive(step)
            if decision is None:
                decision = self.direct_step(step)
                self.turns_done += 1
                if not self.dry:
                    self.pace()
            if decision is None:
                fails += 1
                self.status(f"⚠ coordinator decision failed/unparsable ({fails}/2)")
                if fails >= 2:
                    raise Stop("coordinator failed twice")
                continue
            fails = 0
            if decision.get("ask"):                           # Form C:coordinator 请你拍板,回答进入它下一次决策的提示词
                self._ask_feedback(step, decision["text"] or "coordinator 请你看一眼目前的结果并给出意见",
                                   "coordinator", source="coordinator")
                self.save_checkpoint(step=step, fi=fi, passes=passes, rejects=rejects,   # 这一步(决策)已用掉,续跑别重编号
                                     last_role=(last_result or {}).get("role", ""), last_step=last_step, mode="asked")
                continue
            if decision["converged"]:
                ok_guard, why = self._gate_satisfied(last_result)
                if self.c.converge_guard and not ok_guard:
                    rejects += 1
                    self.save_checkpoint(step=step, fi=fi, passes=passes, rejects=rejects,
                                        last_role=(last_result or {}).get("role", ""),
                                        last_step=last_step, mode="guard-reject")
                    self.status(f"⚠ 收敛宣告被驳回({rejects}/2):{why}")
                    # feed the rejection BACK into the dialogue so the coordinator can
                    # actually correct course instead of repeating itself (audit N2)
                    (self.rounds_dir / str(step)).mkdir(parents=True, exist_ok=True)
                    (self.rounds_dir / str(step) / "guard.report.md").write_text(
                        f"[engine 收敛闸门] 你在 turn {step} 的 CONVERGED 宣告被驳回:{why}。"
                        f"请先派出该角色完成确认(或派责任角色修复其指出的问题),再考虑收敛。\n")
                    if rejects >= 2:
                        raise Stop("convergence rejected twice")
                    continue
                with open(self.product_notes, "a") as f:
                    f.write(f"\n## ✅ CONVERGED — coordinator final answer\n\n{decision['text']}\n")
                self.journal(kind="converged", step=step)
                self.status(f"🎉 converged at turn {step} — final answer in {self.product_notes.name}")
                return "converged"
            self._check_ceiling(1)                            # 决策已耗 1 turn,派发前再校验
            if decision.get("rotate"):                        # coordinator 写了 ROTATE: yes:先互换模型再派发
                self._rotate_models(step)
            role = self.c.role(decision["next"])
            res = self.run_turn(role, step, decision["text"])
            self.turns_done += 1
            self.harvest(res)
            last_result, last_step = res, step
            self.save_checkpoint(step=step, fi=fi, passes=passes, rejects=rejects,
                                 last_role=res["role"], last_status=res["status"],
                                 mode="directed")
            if res["status"] in ("dead", "timeout"):
                self.consecutive_fail += 1
                if self.consecutive_fail >= 3:
                    self.status("⛔ circuit breaker: 3 consecutive failed turns — stopping")
                    raise Stop("circuit breaker")
            else:
                self.consecutive_fail = 0
            self._maybe_ask_from_report(step, role, res)         # 它写了 ASK-HUMAN:→ 暂停请你回答
            if not self.dry:
                self.pace()

    # ---- planning phase: coordinator DRAFTS the whole template; user edits; then init ----
    def plan_template(self, draft_path: Path) -> str:
        coord = self.c.coordinator
        if not coord:
            raise SystemExit("该模板未启用 coordinator,无法起草")
        self.c.workspace.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        ad = adapters.get(coord.cli)
        if tmuxio.session_exists(coord.session):
            old = tmuxio.session_launch(coord.session)
            if (tmuxio.session_cli(coord.session) != coord.cli
                    or (old and old != coord.launch_command())):
                # 只改了模型/effort 且能在会话内换 → 换掉、不重建(2026-10-09);否则必须重建——
                # 改完模型名再起草不能还用旧会话的错模型(2026-09-16)
                if tmuxio.session_cli(coord.session) == coord.cli and self._switch_in_place(coord, old):
                    self.status("planner 会话已在会话内换到新的模型/effort(上下文保留)")
                else:
                    self.status(f"planner 会话启动命令已变:旧[{old}] → 新[{coord.launch_command()}] — 重建")
                    tmuxio.kill_session(coord.session)
                    time.sleep(0.3)
        if not tmuxio.session_exists(coord.session):
            self.status(f"launching planner ({coord.cli}) in {coord.session}")
            tmuxio.new_session(coord.session, [], str(self.c.workspace), env=ad.env,
                               cli_tag=coord.cli, launch_tag=coord.launch_command(),
                               width=self.c.pane_width, height=self.c.pane_height)
            time.sleep(0.4)
            self._prepare_hooks(coord)
            tmuxio.type_command(coord.session, coord.launch_line())
        elif tmuxio.is_shell(coord.session):
            self._prepare_hooks(coord)
            tmuxio.type_command(coord.session, coord.launch_line())
        nonce = f"CC-DONE-{uuid.uuid4().hex[:8]}"
        principles = (f"\n## 用户统一原则(必须原样放进 principles 字段)\n{self.c.principles.strip()}\n"
                      if self.c.principles.strip() else "")
        # 本机真装了哪些 CLI 就只让 coordinator 在这些里选(2026-09-16:此前写死 gemini,而 Gemini CLI 已停服、
        # 本机用的是继任者 agy,草稿里就会出现跑不起来的角色)。
        installed = [k for k in ("claude", "codex", "kimi", "agy", "muse")   # gemini CLI 已停服,不再提供
                     if shutil.which(adapters.get(k).launch.split()[0])]
        clis = " / ".join(installed) or "claude / codex / kimi / agy"
        example = (
            'task = ""\nprinciples = "…统一原则…"\n\n[coordinator]\nenabled = true\ncli = "claude"\n'
            'model = "sonnet"        # 导演只写 briefing,便宜模型即可;留空=该 CLI 默认\n'
            'effort = "high"\n'
            'prompt = "…导演职责…"\n\n[council]\nworkspace = "./workspace"\n'
            'order = ["author", "reviewer"]\ngate_role = "reviewer"\nmax_rounds = 2\n'
            'gap_seconds = 25\nturn_timeout = 900\n\n[[roles]]\nname = "author"\ncli = "claude"\n'
            'model = "opus"          # 模型:claude opus/sonnet/fable · codex gpt-6-astra · kimi kimi-code/k3 · agy 留空;留空=该 CLI 默认\n'
            'effort = "max"          # 推理强度:claude low/medium/high/xhigh/max · agy low/medium/high · codex ultra 等;kimi low/high/max(仅会话内)\n'
            '# autonomy = "full"     # 权限:默认 full(完全不问);workspace=区内编辑自动+Bash免问;ask=一切照问\n'
            '# command = "claude --continue"   # 可选:自定义启动命令(含 flags);写了则 model/effort/autonomy 不再自动拼\n'
            'prompt = """使命:(为最终交付物的哪一部分负责,一句话)\n输入:(读哪些具体文件/上一位的报告)\n'
            '产出:(写到哪个文件、什么格式、什么粒度)\n验收:(什么算合格;如何自检——可运行的检查/逐项核对清单)\n'
            '边界:(不做什么:不改别人的产物、不做 git 写)\n报告格式:改了什么 / 证据(文件+位置) / 未解决项 / VERDICT"""\n\n'
            '[[roles]]\nname = "reviewer"\ncli = "kimi"\nmodel = "kimi-code/k3"\n'
            'visibility = "product_only"\nprompt = """使命:…\n输入:…\n产出:…\n验收:…\n边界:…\n报告格式:…"""\n\n'
            '# 发言剧本:每条=一次出场,role 可重复,每次出场都写这次专属的默认 prompt\n'
            '[[flow]]\nrole = "author"\nprompt = """第1次出场(初稿)·目的:…\n输入:…\n产出:(具体文件/章节)\n'
            '完成判定:…\n交接:(给下一位留下什么)"""\n\n'
            '[[flow]]\nrole = "reviewer"\nprompt = """第1次出场(初审)·目的:…\n输入:…\n产出:审阅文件,逐条 位置/问题/证据/严重度\n'
            '完成判定:全部问题列完,确无问题才 VERDICT: APPROVE\n交接:…"""\n\n'
            '[[flow]]\nrole = "author"\nprompt = """第2次出场(修复)·目的:…\n输入:审阅文件\n产出:问题→处理方式一一对应,不许漏项\n'
            '完成判定:…\n交接:…"""\n\n'
            '[[flow]]\nrole = "reviewer"\nprompt = """第2次出场(复核)·目的:只核上次指出的问题是否真正解决、修复是否引入新错\n'
            '输入:…\n产出:逐条确认关闭\n完成判定:全部关闭才 VERDICT: APPROVE\n交接:…"""\n')
        prompt = f"""# cli-council 规划任务:为下面的任务起草一份完整的委员会模板(TOML)

## 任务
{self.task}
{principles}
## 可用的 agent CLI(本机已安装,只能从这里选)
{clis};或 other(必须同时给出 command 启动命令,可带 flags,例如 command = "mytool --yes")。
每个角色写明 cli,并尽量写明 model 与 effort(可选值见示例里的注释;不确定就留空=该 CLI 默认)。
不同专长的角色尽量用不同家的模型(异构视角);coordinator 只写 briefing,用便宜模型即可。

## 你要产出什么
把一份**完整、有效的 TOML 模板**写到这个文件(绝对路径): {draft_path}
要求:
- **先规划再写**:动笔前把任务拆成明确的 交付物清单 / 验收标准 / 风险点,写进 principles 字段作为全体统一原则;
  角色与剧本必须服务于这份清单,不许凭空安排。
- 角色划分合理(3~6 个,该有的审阅/修复闭环要有;不同专长用不同家的模型);coordinator 段写清导演纪律
  (审阅未通过必须派回修复;APPROVE 后才收敛)。
- **每个角色的 prompt 必须按示例里的六项规格写全**:① 使命 ② 输入 ③ 产出 ④ 验收(含可运行/可逐项核对的自检)
  ⑤ 边界 ⑥ 报告格式。不许空话,不许"尽量/做好/注意"这类不可验收的词,每一项都要点名这个任务里的具体文件、章节、检查项。
- **剧本([[flow]])要写完整的 初稿 → 审 → 修 → 复核 出场序列,每次出场一条,每条 prompt 按示例里的五项规格写**:
  ① 第几次出场·本次目的 ② 本次必须读的具体输入 ③ 本次必须产出的具体东西 ④ 完成判定
  (审阅类逐条 位置/问题/证据/严重度;修复类问题→处理一一对应;复核类逐条确认关闭) ⑤ 交接。
  同一角色多次出场时,每次的 prompt 必须不同、递进,不许复制。
- **反馈检查点**：需要操作员决定方案、范围或优先级时，要求角色在报告的 VERDICT 行前另写一行，
  以 ASK-HUMAN: 开头，列明参考文件、待决定的问题和可选项。引擎收到报告后会暂停，回复原文进入后续提示词。
  例行审阅无需设置检查点。
- 所有 prompt 都要贴合这个任务本身(点名交付物、章节、检查项、读者/使用者是谁),不要写成能套任何任务的通用话。
- 用户之后会人工审改这份草稿,再据此初始化终端——你只负责起草,不启动任何东西。
- 严格遵循此结构示例(字段名不得自创):
{example}
写完后,单独打印这一行 token: {nonce}
"""
        pfile = self.state_dir / "plan.prompt.md"
        pfile.write_text(prompt)
        if coord.cli == "echo":
            canned = example.replace('task = ""', f'task = ""\n# echo 起草的示例草稿')
            frag = f"'{nonce[:3]}' + '{nonce[3:]}'"
            pointer = (f"import pathlib; n = {frag}; p = pathlib.Path({str(draft_path)!r}); "
                       f"p.parent.mkdir(parents=True, exist_ok=True); "
                       f"p.write_text({canned!r}); print(n)")
        else:
            pointer = (f"[cli-council plan] Read the file {pfile} and follow it exactly, "
                       f"then stop.")
        self.status(f"→ planner ({coord.cli}) drafting template …")
        self.ensure_ready(coord)
        if not self._dispatch(coord, pointer):
            return "failed: planner pane is not running a CLI (dispatch refused)"
        old_timeout = self.c.turn_timeout
        self.c.turn_timeout = max(old_timeout, _PLAN_TIMEOUT)
        try:
            st = self._await_completion(coord, draft_path, nonce)
        finally:
            self.c.turn_timeout = old_timeout
        if not draft_path.exists():
            return f"failed: planner ended '{st}' and wrote no draft"
        import tomllib
        try:
            tomllib.loads(draft_path.read_text())
        except Exception as e:
            return f"draft written but INVALID TOML ({e}) — 打开人工修复: {draft_path}"
        self.status(f"✓ 草稿已生成: {draft_path} — 请在编辑器里审改后再初始化/启动")
        return "ok"

    def pace(self) -> None:
        """Mandatory inter-turn gap (BAN-SAFETY). Cannot go below the floor."""
        if self.dry:
            return   # dry-run is a logic rehearsal; pacing protects vendors, not logic
        gap = max(self.c.gap_seconds, self.c.GAP_FLOOR) + random.uniform(0, self.c.jitter_seconds)
        self.status(f"… ban-safety pause {gap:.1f}s before next turn")
        slept = 0.0
        while slept < gap:
            if self.stop_requested():
                raise Stop("user stop")
            time.sleep(min(1.0, gap - slept))
            slept += 1.0

    def harvest(self, result: dict) -> None:
        """Fold a turn's report into the shared notes (harness-written; T9)."""
        self._note(result)
        self._record_turn(result)

    def _record_turn(self, result: dict) -> None:
        self.journal(kind="turn_done", role=result["role"], round=result["round"],
                     status=result["status"], report_hash=_report_hash(result["report"]))

    def _note(self, result: dict) -> None:
        block = (f"\n## round {result['round']} · {result['role']} "
                 f"[{result['status']}]\n\n{result['report'].strip()}\n")
        with open(self.product_notes, "a") as f:
            f.write(block)

    def round_converged(self, results_this_round: list[dict]) -> bool:
        if (not results_this_round or sorted(r["role"] for r in results_this_round) != sorted(self.c.order)
                or len({r.get("round") for r in results_this_round}) != 1):
            return False
        attempts = self._latest_turns()
        for result in results_this_round:
            problem = self._vote_error(result, attempts)
            if problem:
                self.status(f"门控未通过: {problem}")
                return False
        return True

    GLOBAL_LOCK = Path(__file__).resolve().parent.parent / ".council-running"   # 0.16.30 及更早:全机一把。现在只读不写
    LOCK_DIR = Path(__file__).resolve().parent.parent / ".council-running.d"    # 每个工作区一把,文件名 = ws_key

    def _acquire_global_lock(self) -> None:
        """One council run per WORKSPACE, across web AND terminal starts (audit H2).
        Until 0.16.30 this was one run per machine. Two runs in one workspace would share
        the same terminals and the same COUNCIL_NOTES.md; runs in different workspaces share
        nothing (session names carry the workspace's key), so they may run at the same time.
        Dry runs are exempt (no vendor contact).

        原子创建(O_CREAT|O_EXCL):此前是"检查存在 → 写文件"两步,两个终端同时
        `council run` 可能双双通过检查(TOCTOU)(2026-09-22)。"""
        old = _lock_holder(self.GLOBAL_LOCK)     # 升级前启动、还在跑的老引擎握的是这把
        if old and old["workspace"] in (None, str(self.c.workspace)):
            raise Stop(f"这个工作区已有一个 council run 正在进行(见 {self.GLOBAL_LOCK})——同一个工作区一次只跑一个,请先停止它")
        lock = self.LOCK_DIR / ws_key(self.c.workspace)
        lock.parent.mkdir(parents=True, exist_ok=True)
        # "看锁 → 清 stale → 建锁 → 写入"整段在锁目录的 flock 里做。只靠 O_EXCL 还留着两个窗口(2026-12-27):
        # 锁文件先建成空的、随后才写入 pid,此刻赶到的另一个启动者把空文件当成死 run 的残留删掉重建;
        # 两个启动者同时看到同一把死锁,后删的那个删掉的是前一个刚建好的锁。两种情况都是两个 run 进了同一个工作区。
        with template_write_lock(lock.parent):
            for _ in range(2):                   # 第二次机会只用于"刚清掉 stale 锁"之后
                try:
                    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                except FileExistsError:
                    if _lock_holder(lock):
                        raise Stop(f"这个工作区已有一个 council run 正在进行(见 {lock})——同一个工作区一次只跑一个,请先停止它")
                    lock.unlink(missing_ok=True)   # stale lock from a dead process
                    continue
                with os.fdopen(fd, "w") as f:
                    f.write(f"{os.getpid()} {self.run_id} {self.c.workspace}\n")
                return
        raise Stop(f"无法获取运行锁(见 {lock})——请先停止这个工作区的 run 或删除该文件")

    def _release_global_lock(self) -> None:
        try:
            lock = self.LOCK_DIR / ws_key(self.c.workspace)
            with template_write_lock(lock.parent):
                owner = lock.read_text().split(maxsplit=2)[:2]
                if owner == [str(os.getpid()), self.run_id]:
                    lock.unlink()
        except OSError:
            pass

    @classmethod
    def live_run(cls, workspace) -> dict | None:
        return live_run(cls.GLOBAL_LOCK, cls.LOCK_DIR, workspace)

    def run(self) -> str:
        # A fresh --workspace may not exist yet: create it before ANY write
        # (bug found by the user's first real run, 2026-08-28).
        self.c.workspace.mkdir(parents=True, exist_ok=True)
        if not self.dry:
            try:
                self._acquire_global_lock()
            except Stop as e:
                self.status(f"■ {e}")
                return f"stopped: {e}"
        try:
            return self._run_locked()
        finally:
            if not self.dry:
                self._release_global_lock()

    def _run_locked(self) -> str:
        if not self.dry:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            with template_write_lock(self.state_dir):
                _save_json(self.state_dir / "pause.json", dict(run_id=self.run_id, status="idle"))
        # 不覆盖上一个 run 的说明文件:先归档,再在新文件头留指针(2026-09-01 修)。
        # 旧行为是 write_text,新 run 一开始就把上次的全部记录抹掉——产出本体不受影响,
        # 但人类可读的过程记录会丢,这与"续着干"的需求直接冲突。
        # 扫描自上次运行以来的手动提交、文件变更和终端活动。
        # ⚠ 必须先算出来再进 resume 分支:此前顺序相反,resume 写入 NOTES 时 _manual_md 还没
        # 赋值(getattr 拿到 ""),"手动活动"一节永远不会出现在恢复运行时的 COUNCIL_NOTES 里(2026-09-22)。
        self._manual_md = ""
        self._manual_notice = ""
        if not self.dry:
            sc = ledger.scan(self.c.workspace)
            if not ledger.is_empty(sc):
                self._manual_md = ledger.render_md(sc)
                self._manual_notice = ledger.notice_line(sc)
                self.journal(kind="manual_activity", since=sc["since"], baseline_run=sc["baseline_run"],
                             manual=len(sc["manual"]), commits=len(sc["commits"]),
                             files=sc["n_files"], panes=sorted(sc["pane_growth"]))
                self.status(f"⚠ 上次 run 之后有 council 之外的活动:{self._manual_notice}"
                            f" —— 已写入 COUNCIL_NOTES,并会出现在每个角色的 prompt 里")
        if self.resume_run_id:
            # 恢复:沿用原 run 目录与 journal,不归档不覆盖 NOTES,只追加一条恢复标记。
            # 先清掉上次中断留下的 stop 标记,否则一启动就又停(2026-09-01 测试发现)。
            if self.control_path.exists():
                self.control_path.unlink()
                self.status("已清除上次中断留下的 stop 标记")
            try:
                ck = self.load_checkpoint()
            except Stop as e:                  # 检查点损坏:如实停下并说明,不静默从头重跑(2026-10-05)
                self.status(f"■ {e}")
                self.journal(kind="run_stop", reason=str(e))
                return f"stopped: {e}"
            with open(self.product_notes, "a") as f:
                f.write(f"\n## ⏸→▶ 恢复运行 {time.strftime('%F %T')}"
                        f"(从 turn {ck.get('step', '?')} 继续)\n")
                if self._manual_md:
                    f.write("\n" + self._manual_md)
            self.journal(kind="resume", from_step=ck.get("step"), turns_done=self.turns_done)
            self.status(f"恢复 run {self.run_id}:已完成 {self.turns_done} turns,"
                        f"从 turn {ck.get('step', '?')} 之后继续")
        prev_ptr = ""
        if not self.resume_run_id and self.product_notes.exists() and self.product_notes.stat().st_size > 0:
            self.state_dir.mkdir(parents=True, exist_ok=True)   # 归档目录可能还不存在
            archived = self.state_dir / "COUNCIL_NOTES.prev.md"
            archived.write_text(self.product_notes.read_text(errors="replace"))
            rel = archived.relative_to(self.c.workspace) if self.c.workspace in archived.parents \
                else archived
            prev_ptr = f"\n> 上一个 run 的过程记录已归档:`{rel}`\n"
            self.status(f"上次的 COUNCIL_NOTES 已归档 → {rel}")
        if not self.resume_run_id:
            self.product_notes.write_text(
                f"# Council notes — task\n\n{self.task}\n{prev_ptr}"
                + ("\n" + self._manual_md if self._manual_md else ""))
            self.journal(kind="run_start", task=self.task, order=self.c.order,
                         rounds=self.c.max_rounds, dry=self.dry)
        try:
            self._prepare_rotation()          # 续跑沿用上次互换后的分配(须在启动会话之前)
            self.start_sessions()
            if self.c.coordinator or self.c.flow:
                return self._run_directed()   # 导演/剧本模式:出场序列 + 动态对话,无固定轮
            rnd = 0
            while True:
                rnd += 1
                if not self.c.until_converge and rnd > self.c.max_rounds:
                    return "max_rounds"
                cap = "∞(到收敛)" if self.c.until_converge else str(self.c.max_rounds)
                self.status(f"===== ROUND {rnd}/{cap} =====")
                results = []
                for name in self.c.order:
                    self._honour_ask_request(self.turns_done)
                    self._check_ceiling(1)
                    role = self.c.role(name)
                    res = self.run_turn(role, rnd)
                    self.turns_done += 1
                    self.harvest(res)
                    if res["status"] in ("dead", "timeout"):
                        self.consecutive_fail += 1
                        if self.consecutive_fail >= 3:
                            self.status("⛔ circuit breaker: 3 consecutive failed turns — stopping")
                            raise Stop("circuit breaker")
                    else:
                        self.consecutive_fail = 0
                    results.append(res)
                    self.save_checkpoint(step=rnd, fi=0, passes=rnd, rejects=0,
                                         last_role=res["role"], last_status=res["status"],
                                         mode="legacy")
                    self._maybe_ask_from_report(rnd, role, res)
                    if name != self.c.order[-1]:
                        self.pace()
                if self.round_converged(results):
                    self.status(f"🎉 converged after round {rnd} (all roles APPROVE)")
                    self.journal(kind="converged", round=rnd)
                    return "converged"
                self._check_repeat(results)
                self.pace()   # 轮间间隔
        except Stop as e:
            self.status(f"■ run ended: {e}")
            self.journal(kind="run_stop", reason=str(e))
            return f"stopped: {e}"
        finally:
            self.status(f"run {self.run_id} finished. state: {self.state_dir}")


def _unique(seq):
    seen = set()
    out = []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out
