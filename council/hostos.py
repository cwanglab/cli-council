# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""宿主系统差异(macOS / Linux)全部收在这一个文件里(2026-09-09 Linux 版)。

Linux 分支:
  · 打开文件/目录  → xdg-open(有桌面时);没有桌面就把路径提示给用户
  · 弹终端 attach  → 依次找 x-terminal-emulator / gnome-terminal / konsole / xfce4-terminal /
                     kitty / alacritty / xterm;没有桌面(SSH 到服务器)就把 attach 命令打印出来
  · 选目录对话框   → zenity / kdialog;都没有就让用户直接在输入框填路径
  · 系统通知       → notify-send;没有就只响终端铃
所有函数都不许抛异常影响 run:桌面功能只是锦上添花。
"""
from __future__ import annotations

import re
import shlex
import os
import shutil
import subprocess
import sys
from pathlib import Path

IS_MAC = sys.platform == "darwin"
_SOCKET = "cli-council"


def headless() -> bool:
    """COUNCIL_HEADLESS=1:任何平台都不弹窗口、不发通知,只给文字提示(自测/CI/服务器用)。"""
    return os.environ.get("COUNCIL_HEADLESS", "") not in ("", "0", "false", "no")


def has_display() -> bool:
    if headless():
        return False
    if IS_MAC:
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _applescript_quote(text: str) -> str:
    """Keep Unicode literal. AppleScript rejects JSON Unicode escape sequences."""
    clean = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", text)
    return '"' + clean.replace("\\", "\\\\").replace('"', '\\"') + '"'


def notify(title: str, msg: str) -> None:
    try:
        if IS_MAC and not headless():
            subprocess.run(["osascript", "-e",
                            f'display notification {_applescript_quote(msg)} with title {_applescript_quote(title)}'],
                           capture_output=True, timeout=5)
        elif has_display() and shutil.which("notify-send"):
            subprocess.run(["notify-send", "--", title, msg], capture_output=True, timeout=5)
    except Exception:
        pass


def open_path(target: Path) -> str | None:
    """用桌面打开文件/目录。返回 None=已交给桌面;否则返回一句给用户看的提示。"""
    if IS_MAC and not headless():
        subprocess.run(["open", str(target)], capture_output=True)
        return None
    if has_display() and shutil.which("xdg-open"):
        subprocess.Popen(["xdg-open", str(target)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
        return None
    return f"没有桌面环境(或 COUNCIL_HEADLESS),请自行打开: {target}"


_TERMINALS = (("x-terminal-emulator", "-e"), ("gnome-terminal", "--"), ("konsole", "-e"),
              ("xfce4-terminal", "-x"), ("kitty",), ("alacritty", "-e"), ("xterm", "-e"))


def open_terminal_attached(attach_dir: Path, session: str, cols: int, rows: int,
                           title: str = "", stem: str | None = None) -> str | None:
    """弹一个系统终端窗口 attach 到角色的 tmux 会话。

    返回 None=窗口已弹出;否则返回一句提示(Linux 无桌面时告诉用户手动 attach 的命令)。
    脚本先用 xterm 控制序列把窗口撑到固定几何(T14:client 尺寸不能反流 TUI)。
    """
    attach_dir.mkdir(exist_ok=True)
    attach = shlex.join(["tmux", "-L", _SOCKET, "attach", "-t", session])
    tmux_bin = "tmux"
    if IS_MAC:
        tmux_bin = (shutil.which("tmux") or shutil.which("tmux", path="/opt/homebrew/bin:/usr/local/bin")
                    or "tmux")
    command = shlex.join([tmux_bin, "-L", _SOCKET, "attach", "-t", session])
    safe_title = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", title)
    fallback = 'export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"\n' if IS_MAC and tmux_bin == "tmux" else ""
    body = ("#!/bin/bash\n" + fallback
            + f"printf '\\e[8;{int(rows) + 4};{int(cols) + 4}t'\n"
            + (f"printf '\\e]0;%s\\a' {shlex.quote(safe_title)}\n" if title else "")
            + f"exec {command}\n")
    name = Path(stem or session).name
    if IS_MAC and not headless():
        f = attach_dir / f"{name}.command"   # .command:open 会交给 Terminal.app 执行
        f.write_text(body)
        f.chmod(0o755)
        subprocess.run(["open", str(f)], capture_output=True)
        return None
    f = attach_dir / f"{name}.sh"
    f.write_text(body)
    f.chmod(0o755)
    if has_display():
        for term in _TERMINALS:
            if shutil.which(term[0]):
                try:
                    subprocess.Popen([*term, str(f)], stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True)
                    return None
                except OSError:
                    continue
    return f"没有图形终端可弹(SSH/无桌面),请在任意终端执行: {attach}"


def pick_dir(title: str) -> tuple[int, dict]:
    """"选择文件夹"对话框 → (http 状态码, json)。"""
    if IS_MAC and not headless():
        return _pick_dir_mac(title)
    t = title or "选择文件夹"
    if has_display():
        cmd = None
        if shutil.which("zenity"):
            cmd = ["zenity", "--file-selection", "--directory", f"--title={t}"]
        elif shutil.which("kdialog"):
            cmd = ["kdialog", "--getexistingdirectory", str(Path.home()), "--title", t]
        if cmd:
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=300)
            except subprocess.TimeoutExpired:
                return 200, {"canceled": True, "note": "5 分钟无人选择,对话框已关闭"}
            if r.returncode != 0:
                return 200, {"canceled": True}
            return 200, {"path": r.stdout.decode(errors="replace").strip().rstrip("/") or "/"}
    return 200, {"canceled": True,
                 "note": "没有图形目录选择器(无桌面 / COUNCIL_HEADLESS,Linux 需 zenity 或 kdialog),请直接在工作区输入框里填路径"}


def _pick_dir_mac(title: str) -> tuple[int, dict]:
    """macOS 原生"选择文件夹"对话框。

    刻意不用 `tell application "System Events"`:那需要自动化授权,后台进程会被
    静默拒绝(-1743,2026-09-01 实测)。顶层 activate + 裸 choose folder 走
    StandardAdditions 自绘 UI,不发 Apple Events,零授权即可弹出。
    """
    t = _applescript_quote(title or "选择文件夹")
    script = ("activate\n"
              f'POSIX path of (choose folder with prompt {t} '
              "default location (path to home folder))")
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, timeout=300)
    except subprocess.TimeoutExpired:
        return 200, {"canceled": True, "note": "5 分钟无人选择,对话框已关闭"}
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace")
        if "-128" in err or "cancel" in err.lower():   # User canceled
            return 200, {"canceled": True}
        return 500, {"error": f"选目录失败: {err.strip()[:200]}"}   # 决不再吞错
    return 200, {"path": r.stdout.decode(errors="replace").strip().rstrip("/") or "/"}
