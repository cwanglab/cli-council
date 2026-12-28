# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""各家默认模型:角色(或 coordinator)没写 model 时用哪个。

存在本机 ~/.config/cli-council/model-defaults.json,所有模板通用、不进仓库;在网页「运行配置」里设置。
形如 {"claude": {"model": "claude-opus-5-5", "effort": "xhigh"}, "codex": {"model": "", "effort": ""}}。
model 为空 = 用该 CLI 自己的默认。这里只记用户的选择,不改任何 CLI 的全局配置。
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

PATH = Path.home() / ".config" / "cli-council" / "model-defaults.json"


def load() -> dict:
    try:
        d = json.loads(PATH.read_text())
    except (OSError, ValueError):
        return {}
    return {cli: {"model": str(v.get("model") or ""), "effort": str(v.get("effort") or "")}
            for cli, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def save(defaults: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=PATH.parent, prefix=".model-defaults-", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(defaults, stream, ensure_ascii=False, indent=1)
        tmp.replace(PATH)
    finally:
        tmp.unlink(missing_ok=True)


def apply(role, defaults: dict | None = None) -> None:
    """角色没写 model 才用默认;默认的 effort 只随默认的 model 一起用——角色自己指定了别的
    模型时,不把默认 effort 套上去(那个档位它未必支持)。"""
    d = (load() if defaults is None else defaults).get(role.cli) or {}
    if role.model or not (d.get("model") or d.get("effort")):
        return
    role.model = d.get("model", "")
    if not role.effort:
        role.effort = d.get("effort", "")
