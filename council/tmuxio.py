# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Thin, safe wrapper over tmux for cli-council.

Design tenets this file implements:
- T1: tmux is the INPUT/CONTROL channel only. Content is delivered via files, never
  scraped from the scrollback. capture_pane() here is used ONLY for control signals
  (readiness fingerprint, completion nonce, limit banner, crash-to-shell).
- T2: dispatch is a single short line delivered via load-buffer + paste-buffer (-p
  bracketed paste) then one Enter. The full prompt travels by file, so the pane never
  receives multi-line/special-char text.
- T3 (DEAD guard, SAFETY CRITICAL): before every send we verify the pane's foreground
  process is NOT a plain shell. A crashed CLI falls back to zsh; injecting a prompt into
  a shell would execute it. We refuse to send in that case.

All tmux calls go through a dedicated socket ("cli-council") so we never touch the
user's normal tmux server.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
import re
import shlex
import sys
from pathlib import Path
import subprocess
import time
import uuid


def _bootstrap_path(path: str, platform: str) -> str:
    """Complete a desktop/service PATH without changing existing command precedence."""
    entries = path.split(os.pathsep)
    if not {"/bin", "/usr/bin"}.issubset(entries):
        return path  # explicitly restricted PATH, including an empty one
    if platform == "darwin":
        directories = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.kimi-code/bin")
    elif platform == "linux":
        system = {"/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin"}
        if not system.issuperset(entries):
            return path  # custom toolchain / caller-managed search path
        directories = ("~/.local/bin", "~/.kimi-code/bin", "~/.npm-global/bin")
    else:
        return path
    for directory in directories:
        expanded = os.path.expanduser(directory)
        if platform == "linux" and (not os.path.isabs(expanded) or not os.path.isdir(expanded)
                                    or os.pathsep in expanded):
            continue
        if expanded not in entries:
            entries.append(expanded)
    return os.pathsep.join(entries)


os.environ["PATH"] = _bootstrap_path(os.environ.get("PATH", os.defpath), sys.platform)


SOCKET = "cli-council"
# Foreground process names that mean "the CLI is NOT running" -> never inject.
# 最后一行以 % / $ / # 结尾 ⇒ 裸 shell 提示符。两个护栏都以此为准:
# 进程树判定会被 shell 初始化的瞬时子进程(conda 等)骗到,而 CLI 的状态栏从不以这些字符结尾。
_SHELL_PROMPT_RE = re.compile(r"[%$#]\s*$")

SHELL_NAMES = {"bash", "zsh", "sh", "fish", "dash", "ksh", "tcsh", "-bash", "-zsh"}


def _tmux(*args: str, socket: str = SOCKET, input_text: str | None = None,
          check: bool = True) -> subprocess.CompletedProcess:
    cmd = ["tmux", "-L", socket, *args]
    r = subprocess.run(
        cmd,
        input=input_text.encode() if input_text is not None else None,
        capture_output=True,
        timeout=5 if args[0] in ("capture-pane", "display-message") else None,
    )
    if check and r.returncode != 0:
        raise RuntimeError(
            f"tmux {' '.join(args)} failed ({r.returncode}): {r.stderr.decode(errors='replace').strip()}"
        )
    return r


def server_running(socket: str = SOCKET) -> bool:
    return _tmux("has-session", check=False, socket=socket).returncode == 0 or \
        subprocess.run(["tmux", "-L", socket, "list-sessions"],
                       capture_output=True).returncode == 0


def session_exists(name: str, socket: str = SOCKET) -> bool:
    return subprocess.run(["tmux", "-L", socket, "has-session", "-t", name],
                          capture_output=True).returncode == 0


def session_launch(name: str, socket: str = SOCKET) -> str:
    """创建时记录的启动命令(@council_launch);''=更早创建、未记录。"""
    r = _tmux("show-options", "-t", name, "-v", "@council_launch", socket=socket, check=False)
    return r.stdout.decode(errors="replace").strip()


def session_cli(name: str, socket: str = SOCKET) -> str:
    """The cli tag stamped at creation (@council_cli); '' for pre-tag/foreign sessions."""
    r = _tmux("show-options", "-t", name, "-v", "@council_cli", socket=socket, check=False)
    return r.stdout.decode(errors="replace").strip()


def set_cli_tag(name: str, cli: str, socket: str = SOCKET) -> None:
    """Record the verified CLI when adopting or reusing an older session."""
    _tmux("set-option", "-t", name, "@council_cli", cli, socket=socket)


def matches_cli(command: str, cli: str) -> bool:
    """Direct executable names only. A generic interpreter cannot identify an untagged CLI."""
    direct = {"claude": ("claude", "claude-code"), "kimi": ("kimi", "kimi-code"),
              "codex": ("codex",), "muse": ("muse",), "agy": ("agy", "antigravity"),
              "gemini": ("gemini",)}
    return command.rsplit("/", 1)[-1].lower() in direct.get(cli, ())


def set_launch(name: str, launch_tag: str, socket: str = SOCKET) -> None:
    """会话内换过模型/effort 后改写记录的启动命令(@council_launch),否则下次启动一比对"命令变了"
    又会把保住的会话杀掉重建(2026-10-09)。"""
    _tmux("set-option", "-t", name, "@council_launch", launch_tag, socket=socket, check=False)


def new_session(name: str, launch_cmd: list[str], cwd: str,
                width: int = 200, height: int = 50,
                env: dict | None = None, socket: str = SOCKET,
                cli_tag: str = "", launch_tag: str = "") -> None:
    """Start a role session running an interactive login shell, fixed geometry (T14).

    We start the shell (not the CLI directly) so the CLI is later launched by *typing*
    its command so aliases, functions and environment match an interactive launch.
    """
    if session_exists(name, socket):
        raise RuntimeError(f"session {name!r} already exists")
    # tmux expands formats in -c and pipe-pane before any shell sees the path.
    args = ["new-session", "-d", "-s", name, "-x", str(width), "-y", str(height),
            "-c", os.fspath(cwd).replace("#", "##")]
    _tmux(*args, socket=socket)
    # Fixed geometry so a later `attach` from a different-sized client can't reflow the
    # TUI and corrupt fingerprint/nonce detection (T14).
    _tmux("set-option", "-t", name, "window-size", "manual", socket=socket, check=False)
    # tmux 3.8 起 mouse 默认 on:attach 着的终端滚一下滚轮,窗格就进 copy-mode,之后引擎粘贴不带括号、
    # Enter 被 copy-mode 吞掉,派发静默失效(2026-11-11 tmux 3.8 实测)。council 会话固定关掉,同 3.8 之前。
    _tmux("set-option", "-t", name, "mouse", "off", socket=socket, check=False)
    if cli_tag:
        _tmux("set-option", "-t", name, "@council_cli", cli_tag, socket=socket, check=False)
    if launch_tag:
        _tmux("set-option", "-t", name, "@council_launch", launch_tag, socket=socket, check=False)
    if env:
        for k, v in env.items():
            _tmux("set-environment", "-t", name, k, v, socket=socket, check=False)


def type_command(name: str, command: str, socket: str = SOCKET) -> None:
    """Type a launch command into the pane's shell and press Enter (faithful launch).

    Refuses when a CLI is already alive in the pane: otherwise the launch command lands in
    the CLI's composer and gets sent as a prompt (2026-09-01 incident).
    """
    # 新建会话后 shell 提示符可能还没渲染出来 —— 先等它出现,别一看不像就拒绝
    # (2026-09-01:1.2s 后就判定失败,导致 CLI 没被启动)。
    for _ in range(16):
        if is_shell(name, socket):
            break
        time.sleep(0.5)
    else:
        raise RuntimeError(
            f"REFUSING to type a launch command into {name!r}: the pane never showed a shell "
            f"prompt in 8s (a CLI is likely running — the command would become a prompt)")
    _tmux("send-keys", "-t", name, "-l", command, socket=socket)
    _tmux("send-keys", "-t", name, "Enter", socket=socket)


def pane_path(name: str, socket: str = SOCKET) -> str:
    r = _tmux("display-message", "-p", "-t", name, "#{pane_current_path}",
              socket=socket, check=False)
    return r.stdout.decode(errors="replace").strip()


def pane_current_command(name: str, socket: str = SOCKET) -> str:
    r = _tmux("display-message", "-p", "-t", name, "#{pane_current_command}",
              socket=socket, check=False)
    return r.stdout.decode(errors="replace").strip()


def pane_pid(name: str, socket: str = SOCKET) -> int:
    r = _tmux("display-message", "-p", "-t", name, "#{pane_pid}", socket=socket, check=False)
    try:
        return int(r.stdout.decode(errors="replace").strip())
    except ValueError:
        return 0


def _descendant_comms(root: int) -> list[str]:
    """Every process below `root` (comm names). Used to tell "CLI alive" from "CLI dead"."""
    if not root:
        return []
    out = subprocess.run(["ps", "-Ao", "pid=,ppid=,comm="], capture_output=True).stdout.decode(
        errors="replace")
    kids: dict[int, list[tuple[int, str]]] = {}
    for ln in out.splitlines():
        parts = ln.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        kids.setdefault(ppid, []).append((pid, parts[2]))
    comms: list[str] = []
    stack = [root]
    seen = {root}                      # PID 复用能让 ps 快照里的父子关系成环;不记已访问会无限循环(2026-10-05)
    while stack:
        for cpid, comm in kids.get(stack.pop(), []):
            if cpid in seen:
                continue
            seen.add(cpid)
            comms.append(comm)
            stack.append(cpid)
    return comms


def looks_like_shell(name: str, socket: str = SOCKET) -> bool:
    """屏幕最后一行是裸 shell 提示符 ⇒ 该 pane 里没有 CLI 在前台。"""
    lines = [l for l in capture(name, socket=socket, lines=20).splitlines() if l.strip()]
    return bool(lines) and bool(_SHELL_PROMPT_RE.search(lines[-1].rstrip()))


def has_live_cli(name: str, socket: str = SOCKET) -> bool:
    """Is a real CLI running inside this pane?

    Judged by the pane's process TREE, not `#{pane_current_command}` — 2026-09-01 disaster:
    codex's npm launcher is a shell wrapper (`sh -> node -> codex`), so tmux reports the
    pane's foreground command as "bash" while codex is perfectly alive. The old
    foreground-only check therefore declared a healthy CLI dead, and the engine typed the
    launch command straight into codex's composer. Any non-shell descendant means alive.
    """
    for comm in _descendant_comms(pane_pid(name, socket)):
        base = comm.rsplit("/", 1)[-1].lstrip("-")
        if base and base not in SHELL_NAMES:
            return True
    return False


def is_shell(name: str, socket: str = SOCKET) -> bool:
    """CLI 是否真的没在跑:屏幕末行像裸 shell 提示符 **且** 进程树里没有非 shell 进程,两个证据都要。

    2026-09-10 实战:kimi 的状态栏末尾恰好以 %/$ 结尾,单看屏幕就把活着的 kimi 判成"已退出"——
    start_sessions 把启动命令当 prompt 敲进 kimi 的输入框,随后 dispatch 的 DEAD 护栏又拒绝注入并
    抛异常,整个 run 崩掉(2026-09-10 21:18,一次 run)。单看进程树也不行(shell 初始化的瞬时子进程会骗人),
    所以取交集:只有屏幕像 shell 且树里确无 CLI 才算死。"""
    return looks_like_shell(name, socket) and not has_live_cli(name, socket)


@dataclass(frozen=True)
class Pane:
    identity: tuple  # server PID, session id, pane id, pane PID, CLI tag
    command: str
    in_mode: bool

    @property
    def target(self) -> str:
        return self.identity[2]


def pane_info(name: str, socket: str = SOCKET) -> Pane | None:
    """Resolve an exact session once, including its active pane and shell process instance."""
    fmt = ("#{session_name}\t#{pid}\t#{session_id}\t#{pane_id}\t#{pane_pid}\t"
           "#{@council_cli}\t#{pane_in_mode}\t#{pane_current_command}")
    try:
        r = _tmux("display-message", "-p", "-t", name, fmt, socket=socket, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    fields = r.stdout.decode(errors="replace").rstrip("\n").split("\t")
    if (r.returncode or len(fields) != 8 or fields[0] != name or not all(fields[1:5])
            or not fields[3].startswith("%")):
        return None
    return Pane(tuple(fields[1:6]), fields[7], fields[6] != "0")


@dataclass(frozen=True)
class CaptureResult:
    ok: bool
    returncode: int | None
    text: str
    at: float


def pane_cursor(target: str, socket: str = SOCKET) -> tuple[int, int] | None:
    """Return zero-based column and row within the visible pane."""
    try:
        r = _tmux("display-message", "-p", "-t", target, "#{cursor_x} #{cursor_y}",
                  socket=socket, check=False)
        if not r.returncode:
            x, y = map(int, r.stdout.split())
            return x, y
    except (OSError, ValueError, subprocess.TimeoutExpired):
        pass
    return None


def capture_result(name: str, socket: str = SOCKET, lines: int = 200, esc: bool = False) -> CaptureResult:
    args = ["capture-pane", "-p", "-t", name, "-S", f"-{lines}"]
    if esc:
        args.insert(1, "-e")   # keep SGR color escapes (for the web mirror)
    try:
        r = _tmux(*args, socket=socket, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return CaptureResult(False, None, "", time.time())
    return CaptureResult(r.returncode == 0, r.returncode, r.stdout.decode(errors="replace"), time.time())


def capture(name: str, socket: str = SOCKET, lines: int = 200, esc: bool = False) -> str:
    return capture_result(name, socket, lines, esc).text


class PasteCancelled(Exception):
    def __init__(self, pasted: bool):
        self.pasted = pasted
        super().__init__("paste cancelled")


def paste_text(name: str, text: str, socket: str = SOCKET,
               settle: float = 0.35, submit: bool = True, *,
               cancel: Callable[[], bool] | None = None,
               before_write: Callable[[bool], None] | None = None) -> None:
    """Bracketed-paste text into the pane; press Enter only when submit=True.

    submit=False 是给**人**用的:把 prompt 填进 composer 但不发送,人可以在真实终端里
    改完再自己按 Enter。这正是 P0 的应有之义——角色是真实会话,harness 不该是唯一
    能对它说话的人(2026-09-02 用户要求)。括号粘贴模式下换行是字面字符,不会被
    TUI 当成提交,所以多行 prompt 也安全。

    Refuses to send if the pane has fallen back to a shell (T3 DEAD guard, SAFETY).
    自动派发与手动注入共用这一条防线,免得两条路径日后漂移。
    """
    def check(pasted: bool) -> None:
        if cancel and cancel():
            raise PasteCancelled(pasted)
        try:
            if (cancel or before_write) and is_shell(name, socket):
                raise RuntimeError(f"REFUSING to inject: pane {name!r} shows a bare shell prompt (DEAD guard).")
            if before_write:
                before_write(pasted)
        except Exception as exc:
            if cancel and cancel():
                raise PasteCancelled(pasted) from exc
            raise
        if cancel and cancel():
            raise PasteCancelled(pasted)

    if cancel and cancel():
        raise PasteCancelled(False)
    if not (cancel or before_write) and is_shell(name, socket):
        raise RuntimeError(f"REFUSING to inject: pane {name!r} shows a bare shell prompt (DEAD guard).")
    buf = f"ccbuf_{uuid.uuid4().hex}"
    _tmux("load-buffer", "-b", buf, "-", input_text=text, socket=socket)
    try:
        check(False)
        _tmux("paste-buffer", "-p", "-d", "-b", buf, "-t", name, socket=socket)
    except Exception:
        _tmux("delete-buffer", "-b", buf, socket=socket, check=False)
        raise
    if submit:
        if cancel and cancel():
            raise PasteCancelled(True)
        time.sleep(settle)
        if cancel or before_write:
            check(True)
        _tmux("send-keys", "-t", name, "Enter", socket=socket)


def dispatch_line(name: str, text: str, socket: str = SOCKET, settle: float = 0.35, *,
                  cancel: Callable[[], bool] | None = None,
                  before_write: Callable[[bool], None] | None = None) -> None:
    """Deliver one control line. Automatic callers can veto either write."""
    paste_text(name, text, socket=socket, settle=settle, submit=True,
               cancel=cancel, before_write=before_write)


def pane_piped(name: str, socket: str = SOCKET) -> bool:
    r = _tmux("display-message", "-p", "-t", name, "#{pane_pipe}", socket=socket, check=False)
    return r.stdout.decode(errors="replace").strip() == "1"


def pipe_pane(name: str, path: str, socket: str = SOCKET) -> bool:
    """把窗格的**全部**输出持续追加到文件——谁打的字都逃不掉(ledger 第 1 层)。

    -o: 已经开着就不重复开(幂等)。这不违反 T1(pane 不当内容数据源):日志只用于
    "council 之外发生过什么"的事后取证,不进报告链。
    """
    if pane_piped(name, socket):
        return False
    # 经 bin/pane-log 过滤:丢掉纯动画重绘并给文件封顶——codex 的微光动画曾把窗格日志灌到
    # 1.7GB/把 /home 撑满(2026-09-18)。脚本不在(权限/裁剪安装)时退回原来的 cat。
    writer = Path(__file__).resolve().parent.parent / "bin" / "pane-log"
    cmd = (f"{shlex.quote(sys.executable)} {shlex.quote(str(writer))} {shlex.quote(path)}"
           if writer.is_file() else f"cat >> {shlex.quote(path)}")
    r = _tmux("pipe-pane", "-o", "-t", name, cmd.replace("#", "##"), socket=socket, check=False)
    return r.returncode == 0


def send_key(name: str, key: str, socket: str = SOCKET) -> None:
    """发送一个功能键(如 Escape)——用于安全中止,不经 dispatch 的 DEAD 护栏。"""
    _tmux("send-keys", "-t", name, key, socket=socket, check=False)


def send_literal(name: str, text: str, socket: str = SOCKET) -> None:
    """逐字敲进去、不按 Enter(往选单的搜索框里打字);拒绝对裸 shell 敲(DEAD 护栏)。"""
    if is_shell(name, socket):
        raise RuntimeError(f"REFUSING to type into {name!r}: the pane shows a bare shell prompt (DEAD guard).")
    _tmux("send-keys", "-l", "-t", name, text, socket=socket, check=False)


def rename_session(old: str, new: str, socket: str = SOCKET) -> bool:
    """认领一个已有会话(保留其 CLI 上下文)而不是杀掉重建。"""
    r = _tmux("rename-session", "-t", old, new, socket=socket, check=False)
    return r.returncode == 0


def kill_session(name: str, socket: str = SOCKET) -> None:
    _tmux("kill-session", "-t", name, socket=socket, check=False)


def kill_server(socket: str = SOCKET) -> None:
    subprocess.run(["tmux", "-L", socket, "kill-server"], capture_output=True)


def attach_hint(socket: str = SOCKET) -> str:
    return f"tmux -L {socket} attach   (detach with Ctrl-b d)"
