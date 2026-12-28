# Copyright (c) 2026 wanglab @ Heriot-Watt (Heriot-Watt University)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""Out-of-band activity ledger — makes work done OUTSIDE the council visible to it.

The journal records turns dispatched by the engine. Operators can also work directly
in a role session or edit files between runs. Four layers track that activity:

  1. pane logs   — `tmux pipe-pane -o` streams everything a role pane prints to
                   .council/panes/<session>.log, whoever typed it (T1 says the pane is not a
                   data source for CONTENT; it is still the only witness of ACTIVITY).
  2. manual.jsonl — every web-console injection / rescue keystroke is recorded here and
                   mirrored into the newest run's journal.
  3. scan()      — at run start/resume: manual entries, git commits, workspace file changes
                   and pane-log growth since the council's last own action → journal event
                   `manual_activity` + a section in COUNCIL_NOTES.md + a notice line that the
                   engine prepends to every role prompt (so the LLMs actually read it).
  4. `council manual` / `council runs` / web /api/state expose all of it.

Privacy: rescue keystrokes are logged as (key name, text length) only — the rescue channel is
where login codes get typed.
"""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

from . import tmuxio

SKIP_DIRS = {".council", ".git", "node_modules", "__pycache__", ".venv", "venv",
             ".mypy_cache", ".pytest_cache", ".DS_Store", ".idea", ".vscode"}
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\x1b[()][A-Z0-9]|\r")


def cdir(ws) -> Path:
    return Path(ws) / ".council"


def ledger_path(ws) -> Path:
    return cdir(ws) / "manual.jsonl"


def panes_dir(ws) -> Path:
    return cdir(ws) / "panes"


def newest_run_dir(ws) -> Path | None:
    runs = cdir(ws) / "runs"
    if not runs.exists():
        return None
    ds = [d for d in runs.iterdir() if d.is_dir() and (d / "journal.jsonl").exists()]
    # run id = YYYYMMDD-HHMMSS-xxxx,按名字排就是按时间排;目录 mtime 会被事后写入的文件骗
    return max(ds, key=lambda d: d.name) if ds else None


# ---------------------------------------------------------------- 2. manual ledger
def record(ws, **ev) -> None:
    ev.setdefault("t", time.time())
    ev.setdefault("ts", time.strftime("%F %T"))
    p = ledger_path(ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    rd = newest_run_dir(ws)
    if rd:   # 镜像进最新 run 的 journal,网页的 journal 视图与 council runs 都能看到
        with open(rd / "journal.jsonl", "a") as f:
            f.write(json.dumps({**ev, "mirrored": True}, ensure_ascii=False) + "\n")


def read(ws, since_t: float = 0.0) -> list[dict]:
    p = ledger_path(ws)
    if not p.exists():
        return []
    out = []
    for ln in p.read_text(errors="replace").splitlines():
        try:
            e = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if float(e.get("t", 0)) > since_t:
            out.append(e)
    return out


# ---------------------------------------------------------------- 1. pane logs
def pane_log_path(ws, session: str) -> Path:
    return panes_dir(ws) / f"{session}.log"


def ensure_pane_log(ws, session: str) -> bool:
    """Idempotent: start streaming the pane to its log if not already piped."""
    p = pane_log_path(ws, session)
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.touch(mode=0o600)   # 回显里可能有敏感文本;.council 已被引擎 gitignore
    return tmuxio.pipe_pane(session, str(p))


def _tail_bytes(p: Path, n: int) -> bytes:
    """Bounded snapshot of a pane log. Never block a state poll on a FIFO."""
    if n <= 0:
        return b""
    try:
        fd = os.open(p, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                return b""
            size = info.st_size
            tail = os.pread(fd, min(size, n), max(0, size - n))
            if len(tail) < min(size, n):  # pane-log truncated the file during this poll
                size = os.fstat(fd).st_size
                return os.pread(fd, min(size, n), max(0, size - n))
            return tail
        finally:
            os.close(fd)
    except OSError:
        return b""  # log removed, replaced or temporarily unreadable


def pane_log_sizes(ws) -> dict[str, int]:
    d = panes_dir(ws)
    return {f.name[:-4]: f.stat().st_size for f in d.glob("*.log")} if d.exists() else {}


def pane_content_sig(ws, session: str) -> int:
    """终端"内容行"签名:不同的、非状态栏的文本行数。

    为什么不用字节数(2026-09-07 实测):agy 空闲时每 25 秒重绘约 180 B 的状态栏,按字节
    算它永远"有活动"。重绘只是同样几行反复出现——去控制符、剔掉与该 CLI 就绪/忙碌指纹
    匹配的行、去重之后,空闲签名不涨;人或 CLI 真干活会产生大量新的不同行。
    """
    p = pane_log_path(ws, session)
    if not p.exists():
        return 0
    try:
        from . import adapters
        ad = adapters.get(tmuxio.session_cli(session) or "other")
        # "other" accepts any text as potentially ready. It has no status-line fingerprint.
        fp = () if ad.key == "other" else (ad.ready_re, ad.busy_re)
    except Exception:
        fp = ()
    txt = _ANSI.sub("", _tail_bytes(p, 2_000_000).decode("utf-8", "replace"))
    seen = set()
    for ln in txt.splitlines():
        t = ln.strip()
        if len(t) < 4 or any(r.search(t) for r in fp):
            continue
        seen.add(t)
    return len(seen)


def pane_content_sigs(ws) -> dict[str, int]:
    d = panes_dir(ws)
    return {f.name[:-4]: pane_content_sig(ws, f.name[:-4]) for f in d.glob("*.log")} if d.exists() else {}


PANE_ACTIVITY_MIN_LINES = 2   # 人在终端手打一条命令=回显+输出=2 行(2026-09-07 实测 3 会漏判);单行时钟/计数变化不算


def pane_log_tail(ws, session: str, lines: int = 80) -> str:
    p = pane_log_path(ws, session)
    if not p.exists():
        return ""
    txt = _ANSI.sub("", _tail_bytes(p, 200_000).decode("utf-8", "replace"))
    keep = [l for l in txt.splitlines() if l.strip()]
    return "\n".join(keep[-lines:])


# ---------------------------------------------------------------- git / files
def git_state(ws) -> dict | None:
    ws = Path(ws)
    if not (ws / ".git").exists():
        return None

    def g(*a):
        r = subprocess.run(["git", "-C", str(ws), *a], capture_output=True, text=True, timeout=20)
        return r.stdout.strip() if r.returncode == 0 else ""
    return {"head": g("rev-parse", "--short", "HEAD"),
            "dirty": len([l for l in g("status", "--porcelain").splitlines() if l.strip()]),
            "branch": g("branch", "--show-current")}


def git_head_at(ws, t: float) -> str:
    """当前分支在时刻 t 时的 HEAD(短哈希);非 git 仓库或没有更早的提交则返回空串。"""
    ws = Path(ws)
    if not (ws / ".git").exists():
        return ""
    r = subprocess.run(["git", "-C", str(ws), "log", "-1", "--format=%h", f"--before=@{int(t)}", "HEAD"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout.strip() if r.returncode == 0 else ""


def git_commits_since(ws, old_head: str) -> list[str]:
    if not old_head:
        return []
    r = subprocess.run(["git", "-C", str(ws), "log", "--format=%h %ad %s",
                        "--date=format:%m-%d %H:%M", f"{old_head}..HEAD"],
                       capture_output=True, text=True, timeout=20)
    return r.stdout.strip().splitlines() if r.returncode == 0 else []


def files_changed_since(ws, since_t: float, limit: int = 40) -> tuple[list[str], int]:
    ws = Path(ws)
    out = []
    for root, dirs, files in os.walk(ws):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in files:
            if fn in SKIP_DIRS:
                continue
            p = Path(root) / fn
            try:
                mt = p.stat().st_mtime
            except OSError:
                continue
            if mt > since_t:
                out.append((mt, str(p.relative_to(ws))))
    out.sort(reverse=True)
    return ([f"{time.strftime('%m-%d %H:%M', time.localtime(mt))}  {rel}" for mt, rel in out[:limit]],
            len(out))


# ---------------------------------------------------------------- 3. scan
def baseline(ws) -> dict:
    """The council's last OWN action (mirrored manual events don't count) + what it last saw."""
    rd = newest_run_dir(ws)
    if not rd:
        return {"t": 0.0, "git_head": "", "pane_sizes": {}, "pane_sigs": {}, "run_id": ""}
    t = 0.0
    try:
        for ln in (rd / "journal.jsonl").read_text(errors="replace").splitlines():
            try:
                e = json.loads(ln)
            except json.JSONDecodeError:
                continue
            if e.get("mirrored"):
                continue
            t = max(t, float(e.get("t", 0)))
    except OSError:
        pass
    ck = {}
    try:
        ck = json.loads((rd / "state.json").read_text())
    except Exception:
        pass
    head = ck.get("git_head", "")
    if not head and t > 0:
        # 检查点机制之前的老 run(或死在第一个 turn、没写检查点的 run):"council 最后看到的
        # commit" 客观上就是它最后动作那一刻的 HEAD —— 从 git 历史按时间反推,不留空。
        head = git_head_at(rd.parent.parent.parent, t)
    return {"t": t, "git_head": head, "pane_sizes": ck.get("pane_log_sizes", {}),
            "pane_sigs": ck.get("pane_content_sigs", {}), "run_id": rd.name}


def scan(ws) -> dict:
    b = baseline(ws)
    since = b["t"]
    manual = read(ws, since)
    git = git_state(ws)
    commits = (git_commits_since(ws, b["git_head"])
               if (git and b["git_head"] and b["git_head"] != git["head"]) else [])
    files, nfiles = files_changed_since(ws, since) if since else ([], 0)
    grown = {}
    sizes = pane_log_sizes(ws)
    for s, sig in pane_content_sigs(ws).items():
        new_lines = sig - b["pane_sigs"].get(s, 0)
        if new_lines >= PANE_ACTIVITY_MIN_LINES:
            grown[s] = {"lines": new_lines, "bytes": sizes.get(s, 0) - b["pane_sizes"].get(s, 0)}
    return {"since_t": since,
            "since": time.strftime("%F %T", time.localtime(since)) if since else "(从未运行)",
            "baseline_run": b["run_id"], "manual": manual, "git": git, "commits": commits,
            "files": files, "n_files": nfiles, "pane_growth": grown}


def summary_cheap(ws) -> dict:
    """For the web console's frequent polling: no filesystem walk."""
    b = baseline(ws)
    grown = {s: sig - b["pane_sigs"].get(s, 0) for s, sig in pane_content_sigs(ws).items()
             if sig - b["pane_sigs"].get(s, 0) >= PANE_ACTIVITY_MIN_LINES}
    git = git_state(ws)
    return {"manual": len(read(ws, b["t"])), "panes_active": len(grown),
            "git_moved": bool(git and b["git_head"] and git["head"] != b["git_head"]),
            "since": time.strftime("%m-%d %H:%M", time.localtime(b["t"])) if b["t"] else ""}


def is_empty(sc: dict) -> bool:
    return not (sc["manual"] or sc["commits"] or sc["n_files"] or sc["pane_growth"])


def notice_line(sc: dict) -> str:
    parts = []
    if sc["manual"]:
        parts.append(f"{len(sc['manual'])} 条网页手动干预")
    if sc["commits"]:
        parts.append(f"{len(sc['commits'])} 个 git 提交")
    if sc["n_files"]:
        parts.append(f"{sc['n_files']} 个文件改动")
    if sc["pane_growth"]:
        parts.append(f"{len(sc['pane_growth'])} 个终端有活动")
    return "、".join(parts)


def render_md(sc: dict) -> str:
    L = ["## ⚠ 上次 run 之后的手动活动(council 之外发生的事)", "",
         f"基线:run `{sc['baseline_run'] or '—'}` 的最后动作 {sc['since']}", ""]
    if sc["manual"]:
        L.append(f"### 经网页控制台的手动干预({len(sc['manual'])} 条)")
        for e in sc["manual"][-20:]:
            if e.get("kind") == "manual_inject":
                tail = "" if e.get("submit") else "(未回车,人工续写)"
                L.append(f"- {e.get('ts', '')} 注入 → **{e.get('role')}**{tail}: {str(e.get('text', ''))[:140]!r}")
            else:
                L.append(f"- {e.get('ts', '')} 打键 → {e.get('session')}: key={e.get('key')} text_len={e.get('text_len', 0)}")
        L.append("")
    if sc["commits"]:
        L.append(f"### git 提交({len(sc['commits'])} 个,不是 council 做的)")
        L += [f"- {c}" for c in sc["commits"][:20]]
        L.append("")
    if sc["git"]:
        L.append(f"工作树:分支 `{sc['git']['branch']}`,HEAD `{sc['git']['head']}`,未提交改动 {sc['git']['dirty']} 个")
        L.append("")
    if sc["n_files"]:
        L.append(f"### 工作区文件改动({sc['n_files']} 个;最近 {len(sc['files'])} 个)")
        L += [f"- {f}" for f in sc["files"]]
        L.append("")
    if sc["pane_growth"]:
        L.append("### 终端活动(有人或某个 CLI 在 council 之外工作过)")
        L += [f"- `{s}` 新增 {g['lines']} 行内容(+{g['bytes']:,} B)→ 全文在 `.council/panes/{s}.log`"
              f"(`council manual --pane {s.split('_', 1)[-1]}` 可看)"
              for s, g in sc["pane_growth"].items()]
        L.append("")
    L.append("**各角色注意**:以上改动不在本 run 的报告链里。开工前先读相关文件与终端日志;不要重做、不要撤销。")
    L.append("")
    return "\n".join(L)
