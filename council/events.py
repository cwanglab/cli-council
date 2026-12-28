# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""CLI 事件通道:让角色的 CLI 主动汇报状态,替代"读屏猜"。

引擎原本只有一个信号源——tmux 窗格的字符画面。就绪/忙/等人/本轮是否结束全靠正则识别界面,
CLI 一升级换动画换文案就误判(2026-09 这一周的事故几乎全出于此)。而 claude / codex / kimi
自带 hook 机制,能把生命周期事件直接交出来:会话开始(带模型名)、提交了 prompt、调用工具、
**需要人批准**、**本轮结束**、压缩开始/结束。这些是地面真相,不会因为界面改版而变。

事件按角色和会话关联。
这里不需要 HTTP——引擎和 CLI 在同一台机器、同一个文件系统,直接**一行一条追加到文件**最省事,
也最难坏:没有端口冲突、没有令牌、引擎重启/续跑都不丢,`cat >>` 级别的可靠性。

  启动命令前缀注入 COUNCIL_EVENT_LOG / COUNCIL_ROLE / COUNCIL_CLI(窗格里原样可见),
  CLI 的 hook 调 bin/council-hook,把 JSON 事件追加到 <workspace>/.council/events/<角色>.jsonl,
  引擎按字节游标增量读取。

事件只做**加法**:有事件就用更准的信号,没有(CLI 不支持 hook、用户没装、脚本被删)就完全退回
原来的读屏逻辑。任何一环失效都不会让 run 停下来。
"""
from __future__ import annotations

import json
import os
import shlex
from pathlib import Path

HOOK = Path(__file__).resolve().parent.parent / "bin" / "council-hook"

# claude 的 hook 事件名 → 我们关心的语义。其余事件不订阅,少一次进程创建。
#   Notification   = 需要人(权限/等待输入),比任何界面正则都准
#   Stop           = 这一轮真的结束了(它不再生成了)
#   SessionStart   = 会话起来了,payload 里有 session_id
#   PreToolUse     = 开始干活(用于"在忙"判定)
#   PreCompact     = 开始压上下文(压缩期间既不是忙也不是闲,别误判)
CLAUDE_EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "Notification", "Stop", "PreCompact")


def log_path(workspace: Path, role_name: str) -> Path:
    """角色的事件日志。放工作区(而不是 run 目录)下,路径稳定——不会因为换 run 而改变启动命令。"""
    return Path(workspace) / ".council" / "events" / f"{role_name}.jsonl"


def claude_settings(path: Path, events=CLAUDE_EVENTS) -> Path:
    """写一份**只含 hook 的独立 settings 文件**,启动时用 `claude --settings <它>`。

    刻意不动用户的 ~/.claude/settings.json:那是用户自己的配置,工具不该往里塞东西
    (2026-09-20 实测 --settings 的 hook 照常触发,且与用户全局设置合并生效)。
    """
    # command 是一行 shell 命令:安装目录带空格(~/My Projects/…)时不加引号会被拆成两段,hook 全部失败
    entry = [{"hooks": [{"type": "command", "command": shlex.quote(str(HOOK)), "timeout": 5}]}]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hooks": {e: entry for e in events}}, indent=1))
    return path


class Reader:
    """按字节游标增量读取事件日志(每个角色一个)。文件被截断/删除时自动复位。"""

    def __init__(self) -> None:
        self._pos: dict[str, int] = {}

    def drain(self, path: Path) -> None:
        """把游标推到文件末尾:派发前调用,保证之后读到的都是这一轮的新事件。"""
        try:
            self._pos[str(path)] = path.stat().st_size
        except OSError:
            self._pos[str(path)] = 0

    def read_new(self, path: Path) -> list[dict]:
        key = str(path)
        try:
            size = path.stat().st_size
        except OSError:
            return []
        pos = self._pos.get(key, 0)
        if size < pos:            # 被截断(轮转/清空)→ 从头读
            pos = 0
        if size == pos:
            return []
        out: list[dict] = []
        try:
            with open(path, "rb") as f:
                f.seek(pos)
                data = f.read()
        except OSError:
            return []
        # 只消费到最后一个换行:hook 的 printf >> 会把长载荷拆成几次 write(strace 实测约 9KB 拆 3 次),
        # 此前游标直接推到文件尾、半行解析失败就丢,那个事件永久丢失
        cut = data.rfind(b"\n")
        if cut < 0:
            return []                          # 只有半行:等它写完再读
        data = data[:cut + 1]
        self._pos[key] = pos + len(data)
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except ValueError:
                continue          # 半行/被别的写入打断:丢掉,事件通道是尽力而为
        return out


def kind(ev: dict) -> str:
    """事件类型名(各家字段不同,统一取这几个可能的键)。"""
    p = ev.get("payload") or {}
    return str(p.get("hook_event_name") or p.get("event") or p.get("type") or "")


def env_for(role_name: str, cli: str, log: Path) -> dict:
    """注入给 CLI 的环境变量(作为启动命令的前缀 —— 窗格里看得见,不玩隐藏)。"""
    return {"COUNCIL_EVENT_LOG": str(log), "COUNCIL_ROLE": role_name, "COUNCIL_CLI": cli}


def available() -> bool:
    return HOOK.is_file() and os.access(HOOK, os.X_OK)
