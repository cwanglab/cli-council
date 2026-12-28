# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""各家 AI 还剩多少额度:只读各 CLI 自己留在本机的记录,不碰凭据、不调任何接口。

目前只有 codex 把额度写进本机会话日志(~/.codex/sessions/<年>/<月>/<日>/rollout-*.jsonl 里
token_count 事件的 rate_limits:已用百分比、窗口长度、重置时刻、套餐、余额)。其余 CLI 只在
自己的界面里显示剩余额度,这里如实返回 None(页面上显示"未知"),不猜。
"""
from __future__ import annotations

import glob
import json
import os
import time
from pathlib import Path

CODEX_SESSIONS = Path.home() / ".codex" / "sessions"
_SCAN_LIMIT = 60          # 只看最近的这么多个会话文件


def codex_status(workspace=None) -> dict | None:
    """该工作区(不填=任意)最近一个 codex 会话记下的额度;没有记录返回 None。"""
    ws = str(Path(workspace).expanduser().resolve()) if workspace else ""
    try:
        files = sorted(glob.glob(str(CODEX_SESSIONS / "*" / "*" / "*" / "rollout-*.jsonl")),
                       key=os.path.getmtime, reverse=True)
    except OSError:
        return None
    for p in files[:_SCAN_LIMIT]:
        try:
            with open(p, errors="replace") as f:
                first = f.readline()
                last = ""
                for line in f:
                    if '"rate_limits"' in line and '"used_percent"' in line:
                        last = line
            if ws:
                try:
                    cwd = str(((json.loads(first).get("payload") or {}).get("cwd")) or "")
                except (ValueError, AttributeError):
                    cwd = ""
                if cwd and str(Path(cwd).resolve()) != ws:
                    continue
            if not last:
                continue
            d = json.loads(last)
            rl = (d.get("payload") or {}).get("rate_limits") or {}
            pr = rl.get("primary") or {}
            if "used_percent" not in pr:
                continue
            return {"cli": "codex", "used_percent": float(pr.get("used_percent") or 0.0),
                    "window_minutes": pr.get("window_minutes"), "resets_at": pr.get("resets_at"),
                    "plan": rl.get("plan_type"), "credits": (rl.get("credits") or {}).get("balance"),
                    "recorded": d.get("timestamp"), "source": p}
        except (OSError, ValueError):
            continue
    return None


def describe(q: dict | None) -> str:
    """给人看的一句话;None = 该 CLI 不在本机留额度记录。"""
    if not q:
        return "剩余额度未知(该 CLI 不在本机留额度记录)"
    win = q.get("window_minutes") or 0
    span = "周" if win >= 7 * 24 * 60 else ("日" if win >= 24 * 60 else f"{int(win) // 60} 小时")
    s = f"{span}额度已用 {q['used_percent']:.0f}%"
    if q.get("resets_at"):
        s += ",重置 " + time.strftime("%m-%d %H:%M", time.localtime(float(q["resets_at"])))
    if q.get("credits") not in (None, ""):
        s += f";余额 {q['credits']}"
    return s


def snapshot(roles, workspace=None) -> dict:
    """每个角色:用的哪家、哪个模型、本机记录里的额度(没有就是 None)。"""
    out = {}
    cache: dict = {}
    for r in roles:
        if r.cli not in cache:
            cache[r.cli] = codex_status(workspace) if r.cli == "codex" else None
        out[r.name] = {"cli": r.cli, "model": r.model, "quota": cache[r.cli]}
    return out
