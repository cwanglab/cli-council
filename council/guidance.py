# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""你教给引擎的画面含义(2026-10-07)。

CLI 的提示和页脚会随版本变化。
现在认不出就暂停问你(engine.Engine._ask_not_ready);你选「它空着,派活」并勾着「记住」时,那个画面记在这里,
下次同样的画面不再问。文件 ~/.config/cli-council/guidance.jsonl:所有模板、所有工作区通用,不进仓库
(环境变量 COUNCIL_GUIDANCE_FILE 可改,测试用)。每行一条 JSON:
  {"cli": "agy", "kind": "ready", "pattern": "<正则>", "line": "<当时屏幕最下面那行有字的原话>",
   "note": "<你的一句解释>", "t": <epoch>, "workspace": "<当时的工作区>"}
kind 目前只有 ready。pattern 由那行原话生成:数字换成 \\d+(任务计数会变)、空白换成 \\s+、其余按字面,整行匹配。
匹配时只看屏幕最下面 3 行有字的行,并且仍受该 CLI 的忙碌指纹(busy_re)否决。记错了就删掉那一行(明文)。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

PATH = Path(os.environ.get("COUNCIL_GUIDANCE_FILE") or (Path.home() / ".config" / "cli-council" / "guidance.jsonl"))

_cache: tuple = ()      # (path, mtime_ns, size, entries)


def pattern_for(line: str) -> str:
    """一行原话 → 正则:数字 \\d+、空白 \\s+、其余按字面;整行匹配(允许首尾空白)。空行 → ""。"""
    out = []
    for m in re.finditer(r"\d+|\s+|[^\d\s]+", line.strip()):
        tok = m.group()
        out.append(r"\d+" if tok.isdigit() else r"\s+" if tok.isspace() else re.escape(tok))
    return r"^\s*" + "".join(out) + r"\s*$" if out else ""


def _telling_lines(screen: str) -> list[str]:
    """有字的行(跳过纯边框/装饰/空行),自上而下,已去首尾空白。"""
    return [ln.strip() for ln in screen.splitlines() if re.search(r"\w", ln)]


def fingerprint(screen: str) -> tuple[str, str]:
    """(屏幕最下面一行有字的原话, 它的正则);没有有字的行 → ("", "")。"""
    lines = _telling_lines(screen)
    if not lines:
        return "", ""
    return lines[-1], pattern_for(lines[-1])


def load() -> list[dict]:
    """文件里的记录(带编译好的 rx);文件没变就用缓存;没有文件 → []。坏行跳过。"""
    global _cache
    try:
        st = PATH.stat()
    except OSError:
        return []
    key = (str(PATH), st.st_mtime_ns, st.st_size)
    if _cache and _cache[:3] == key:
        return _cache[3]
    entries = []
    for ln in PATH.read_text(errors="replace").splitlines():
        try:
            e = json.loads(ln)
            if not isinstance(e, dict) or not e.get("cli") or not e.get("pattern"):
                continue
            e["rx"] = re.compile(str(e["pattern"]), re.I)
        except (ValueError, TypeError, re.error):
            continue
        entries.append(e)
    _cache = key + (entries,)
    return entries


def remember(cli: str, kind: str, pattern: str, line: str, note: str = "", workspace: str = "") -> bool:
    """追加一条;同 cli、同 kind、同 pattern 已有则不重复(返回 False)。"""
    if not pattern:
        return False
    if any(e.get("cli") == cli and e.get("kind") == kind and e.get("pattern") == pattern for e in load()):
        return False
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"cli": cli, "kind": kind, "pattern": pattern, "line": line, "note": note,
                            "t": time.time(), "workspace": workspace}, ensure_ascii=False) + "\n")
    return True


def says_ready(cli: str, screen: str) -> bool:
    """你教过的"空闲"画面:屏幕最下面 3 行有字的行里,有一行命中该 CLI 的某条 ready 记录。"""
    rules = [e for e in load() if e.get("cli") == cli and e.get("kind") == "ready"]
    if not rules:
        return False
    tail = _telling_lines(screen)[-3:]
    return any(e["rx"].search(ln) for e in rules for ln in tail)
