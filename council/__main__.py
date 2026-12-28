# Copyright (c) 2026 cwanglab (https://cwanglab.github.io)
# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
# Original repository: https://github.com/cwanglab/cli-council

"""cli-council command entry — run as `python3 -m council` (alias it to `council`).

Zero-API, zero-credential-touch (docs/DESIGN-QA.md v0.5, T7): this launcher only reads a
TOML template and drives tmux. It never reads keys, config dirs, or calls model APIs.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

from . import __version__, engine, tmuxio
from . import hostos


_ROOT = Path(__file__).resolve().parent.parent


def _find_template(name: str) -> Path:
    """Accept a path, a templates/ filename, or a bare name without .toml."""
    for cand in (Path(name), _ROOT / "templates" / name,
                 _ROOT / "templates" / f"{name}.toml"):
        if cand.is_file():
            return cand
    raise SystemExit(f"template not found: {name} (looked in ./ and {_ROOT/'templates'})")


_KEEP_BACKOFF = (60, 120, 300, 600, 900)     # 自动续跑的退避(秒);之后固定 900


def _keep_going(outcome: str, eng, make_engine, keep: bool, max_restarts: int = 50) -> str:
    """意外中断后从检查点续跑。收敛、达到遍数上限、用户停止或需要人工复核时退出。
    连续 3 次续跑毫无进展(turns_done 不涨)就放弃,免得在一个死结上空转烧额度。"""
    if not keep:
        return outcome
    restarts = stale = 0
    best = eng.turns_done
    while outcome not in ("converged", "max_rounds") and "user stop" not in outcome and "review required:" not in outcome:
        if restarts >= max_restarts:
            print(f"⟳ 已自动续跑 {restarts} 次,到上限 — 不再重启")
            break
        delay = _KEEP_BACKOFF[min(restarts, len(_KEEP_BACKOFF) - 1)]
        print(f"⟳ run 意外结束({outcome});{delay}s 后从检查点自动续跑(第 {restarts + 1} 次)", flush=True)
        try:
            time.sleep(delay)
        except KeyboardInterrupt:
            return outcome
        try:
            eng = make_engine(eng.run_id)
        except Exception as e:                  # 模板被改坏之类:报出来再退避重试
            print(f"⟳ 无法重建引擎: {e}")
            restarts += 1
            continue
        prev_outcome = outcome
        outcome = eng.run()
        stale = 0 if eng.turns_done > best else stale + 1
        best = max(best, eng.turns_done)
        restarts += 1
        # 同一个失败原因 + 一个 turn 都没推进 = 确定性失败,重试只是原样再烧一遍。
        # 2026-09-20:coordinator 的 prompt 文件超过 CLI 读取上限,每轮必然超时,
        # 而每轮字节数完全相同;按"连续 3 次"的旧判据烧掉 4 小时 40 分才肯停。
        if outcome == prev_outcome and stale >= 1:
            print(f"⟳ 与上次同样的结局({outcome})且一个 turn 都没推进 —— "
                  f"这是确定性失败,不是偶发,停止自动续跑")
            break
        if stale >= 3:
            print("⟳ 连续 3 次续跑没有任何进展 — 停止自动续跑(去看看是不是所有角色都没额度了)")
            break
    return outcome


def _cmd_run(args) -> int:
    task_override = None
    if args.task_file:
        task_override = Path(args.task_file).read_text()
    elif args.task:
        task_override = args.task
    try:
        council, task = engine.load(_find_template(args.template), workspace=args.workspace,
                                    task_override=task_override)
    except ValueError as e:
        print(f"模板错误: {e}")
        return 2
    if not task.strip():
        print("no task given — pass --task / --task-file, or set `task = ...` in the template")
        return 2
    eng = engine.Engine(council, task, dry=args.dry, template=args.template)
    pf = eng.preflight()
    print("── preflight ─────────────────────────────────────────")
    print(f"  roles     : {pf['roles']}   order: {' → '.join(pf['order'])}")
    stopat = ("运行到收敛(仅受硬顶保护)" if pf.get("until_converge")
              else f"最多 {pf['rounds']} 遍/轮(期间收敛即提前结束)")
    if pf.get("coordinator") or pf.get("flow"):
        mode = "剧本+导演" if (pf.get("flow") and pf.get("coordinator")) else \
               ("纯剧本" if pf.get("flow") else "导演(全动态)")
        print(f"  模式      : {mode}" + (f"   剧本 {pf['flow']} 次出场/遍" if pf.get("flow") else ""))
        print(f"  停止条件  : {stopat};硬顶 {pf['est_turns']} turns(含决策 turn)")
        print(f"  时间      : 纯间隔 ≥ {pf['est_minutes']} min;另加各 turn 模型工作时间(单 turn 上限见 turn_timeout)")
    else:
        print(f"  停止条件  : {stopat}   est. turns ≤ {pf['est_turns']}   纯间隔 ≥ {pf['est_minutes']} min")
    print(f"  CLIs      : {', '.join(pf['clis'])}")
    print(f"  workspace : {pf['workspace']}")
    print(f"  pacing    : ≥ {pf['gap_floor']:.0f}s between turns (ban-safety floor)")
    if pf["vendor_contact"]:
        print("  ⚠ this run WILL drive real subscription CLIs ("
              + ("paced; flow entries marked parallel run together"
                 if any(council.flow_parallel) else "strictly serial, paced") + ").")
        if not (args.yes or args.dry):
            try:
                ok = input("  proceed? [y/N] ").strip().lower() == "y"
            except EOFError:
                ok = False
            if not ok:
                print("aborted — no CLI was touched.")
                return 1
    else:
        print("  ✓ echo-only: zero vendor contact, zero ban risk.")
    outcome = eng.run()

    def _rebuild(run_id: str):
        c2, t2 = engine.load(_find_template(args.template), workspace=args.workspace,
                             task_override=task_override)
        return engine.Engine(c2, t2, dry=args.dry, resume_run_id=run_id, template=args.template)

    outcome = _keep_going(outcome, eng, _rebuild, getattr(args, "keep_going", False) and not args.dry)
    print(f"outcome : {outcome}")
    print(f"notes   : {eng.product_notes}")
    print(f"state   : {eng.state_dir}")
    return 0 if outcome in ("converged", "max_rounds") else 1


def _cmd_open(args) -> int:
    """Launch each role's REAL CLI and pop a visible Terminal window per role.

    Nothing is dispatched and no quota is consumed — the CLIs just sit idle at
    their input box, exactly as if you had opened them by hand. A later
    `council run` drives THESE SAME sessions, visibly.
    """
    try:
        council, _ = engine.load(_find_template(args.template), workspace=args.workspace,
                                 task_override="(open)")
    except ValueError as e:
        print(f"模板错误: {e}")
        return 2
    eng = engine.Engine(council, "(open sessions only)")
    eng.start_sessions()
    att = _ROOT / ".attach"
    att.mkdir(exist_ok=True)
    members = ([council.coordinator] if council.coordinator else [])
    seen: set[str] = set()
    for name in council.order:
        if name not in seen:
            seen.add(name)
            members.append(council.role(name))
    print("已启动并弹出以下真实 CLI 窗口(空闲,不消耗额度):")
    for role in members:
        hint = hostos.open_terminal_attached(att, role.session, council.pane_width, council.pane_height,
                                             title=f"council · {role.name} ({role.cli})", stem=role.name)
        print(f"  {role.name}  =  {role.cli}   (tmux 会话 {role.session})"
              + (f"\n      → {hint}" if hint else ""))
    print("之后的 council run 会驱动这几个会话——prompt 被敲进去的过程你全程可见。")
    return 0


def _cmd_plan(args) -> int:
    import time as _t
    try:
        council, task = engine.load(_find_template(args.template), workspace=args.workspace,
                                    task_override=args.task)
    except ValueError as e:
        print(f"模板错误: {e}")
        return 2
    out = args.out or f"draft-{_t.strftime('%H%M%S')}.toml"
    draft = (_ROOT / "templates" / out).resolve()
    eng = engine.Engine(council, task)
    result = eng.plan_template(draft)
    print(result if result != "ok" else f"draft: {draft}")
    return 0 if result == "ok" else 1


def _derive_checkpoint(d: Path) -> dict:
    """检查点机制上线前的老 run:从 journal 反推可恢复状态,免迁移。"""
    jf = d / "journal.jsonl"
    if not jf.is_file():
        return {}
    ck: dict = {}
    turns = 0
    step = 0
    try:
        lines = jf.read_text(errors="replace").splitlines()
    except OSError:
        return {}
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        k = e.get("kind")
        if k == "run_start":
            if e.get("dry"):
                return {}        # dry-run 只是排练,绝不能被 resume 挑中(2026-09-01)
            ck["task"] = e.get("task", "")
            ck["order"] = e.get("order", [])
        n = e.get("round") or e.get("step")
        if isinstance(n, int):
            step = max(step, n)
        if k == "turn_done":
            turns += 1
            ck["last_role"] = e.get("role", "")
            ck["last_status"] = e.get("status", "")
        elif k in ("decision", "briefing", "coordinator"):
            turns += 1
    if not turns:
        return {}
    ck.update({"turns_done": turns, "step": step, "fi": 0, "passes": 0, "rejects": 0,
               "mode": "derived", "updated": "(由 journal 反推)"})
    return ck


def _runs_of(ws: Path) -> list[tuple[Path, dict]]:
    """该工作区的所有 run + 其检查点(按时间倒序)。"""
    out = []
    for d in sorted((ws / ".council" / "runs").glob("*"), reverse=True):
        ck = {}
        f = d / "state.json"
        if f.is_file():
            try:
                ck = json.loads(f.read_text())
            except (OSError, ValueError):
                ck = {}
        if not ck.get("turns_done"):
            ck = {**_derive_checkpoint(d), **ck}
        conv = False
        jf = d / "journal.jsonl"
        if jf.is_file():
            try:
                conv = any('"converged"' in ln for ln in jf.read_text(errors="replace").splitlines())
            except OSError:
                pass
        ck["_converged"] = conv
        out.append((d, ck))
    return out


def _cmd_runs(args) -> int:
    ws = Path(args.workspace or (_ROOT / "workspace")).expanduser().resolve()
    rows = _runs_of(ws)
    if not rows:
        print(f"该工作区没有 run: {ws}")
        return 1
    print(f"工作区 {ws} 的运行记录(新→旧):")
    for d, ck in rows[:15]:
        state = "✅已收敛" if ck.get("_converged") else (
            "⏸可恢复" if ck.get("turns_done") else "—无检查点")
        nman = 0
        try:
            nman = sum(1 for ln in (d / "journal.jsonl").read_text(errors="replace").splitlines()
                       if '"kind": "manual_' in ln or '"mirrored": true' in ln)
        except OSError:
            pass
        print(f"  {d.name}  {state}  turns={ck.get('turns_done','?')} "
              f"step={ck.get('step','?')} mode={ck.get('mode','?')} "
              f"last={ck.get('last_role','—')}/{ck.get('last_status','—')} "
              f"manual={nman} 更新于 {ck.get('updated','?')}")
        if ck.get("task"):
            print(f"      任务: {ck['task'][:70]}")
    from . import ledger
    sc = ledger.scan(ws)
    if not ledger.is_empty(sc):
        print(f"\n⚠ 自 run {sc['baseline_run']} 最后动作({sc['since']})以来,council 之外有:"
              f"{ledger.notice_line(sc)}  →  council manual --workspace {ws}")
    print(f"\n恢复最近一个可恢复的:  council resume --workspace {ws}")
    return 0


def _cmd_manual(args) -> int:
    """council 之外发生了什么:手动账本 + git + 文件 + 终端日志(ledger 第 4 层)。"""
    from . import ledger
    ws = Path(args.workspace or (_ROOT / "workspace")).expanduser().resolve()
    if args.pane:
        logs = sorted(ledger.panes_dir(ws).glob(f"*_{args.pane}.log")) if ledger.panes_dir(ws).exists() else []
        if not logs:
            print(f"没有 {args.pane} 的终端日志(该角色还没被 council 启动过,或从未 pipe)")
            return 1
        for lg in logs:
            print(f"── {lg.name}(去掉控制符,末 {args.lines} 行)──")
            print(ledger.pane_log_tail(ws, lg.name[:-4], args.lines))
        return 0
    sc = ledger.scan(ws)
    if ledger.is_empty(sc):
        print(f"自 run {sc['baseline_run'] or '—'}({sc['since']})以来,council 之外没有活动。")
        return 0
    print(ledger.render_md(sc))
    return 0


def _cmd_resume(args) -> int:
    ws = Path(args.workspace or (_ROOT / "workspace")).expanduser().resolve()
    rows = _runs_of(ws)
    target, ck = None, {}
    if args.run_id:
        for d, c in rows:
            if d.name == args.run_id:
                target, ck = d, c
                break
        if target is None:
            print(f"找不到 run {args.run_id}(用 council runs 查看)")
            return 2
    else:
        for d, c in rows:
            if c.get("turns_done") and not c.get("_converged"):
                target, ck = d, c
                break
        if target is None:
            print("没有可恢复的 run(全部已收敛或无检查点)。用 council runs 查看")
            return 1
    if ck.get("_converged") and not args.force:
        print(f"{target.name} 已收敛;要强行续跑加 --force")
        return 1
    # 绝不默认套用某个模板:模板决定用哪些真实 CLI,猜错=白烧订阅额度(2026-09-01 测试教训)
    tpl = args.template or ck.get("template")
    if not tpl:
        print(f"{target.name} 的检查点里没有模板名(检查点机制上线前的老 run)。\n"
              f"请显式指定: council resume {target.name} --template <模板> --workspace <目录>")
        return 2
    task = args.task or ck.get("task") or ""
    if not task:
        print("检查点里没有任务描述,请用 --task 提供")
        return 2
    try:
        council, task = engine.load(_find_template(tpl), workspace=str(ws), task_override=task)
    except ValueError as e:
        print(f"模板错误: {e}")
        return 2
    print(f"恢复 {target.name}(模板 {tpl}):已完成 {ck.get('turns_done')} turns,"
          f"从 step {ck.get('step','?')} 之后继续")
    eng = engine.Engine(council, task, dry=args.dry, resume_run_id=target.name,
                        template=tpl)
    outcome = eng.run()

    def _rebuild(run_id: str):
        c2, t2 = engine.load(_ROOT / "templates" / tpl, workspace=str(ws), task_override=task)
        return engine.Engine(c2, t2, dry=args.dry, resume_run_id=run_id, template=tpl)

    outcome = _keep_going(outcome, eng, _rebuild, getattr(args, "keep_going", False) and not args.dry)
    print(f"outcome : {outcome}\nnotes   : {eng.product_notes}\nstate   : {eng.state_dir}")
    return 0 if outcome in ("converged", "max_rounds") else 1


def _cmd_stop(args) -> int:
    ws = Path(args.workspace).expanduser().resolve()
    runs = sorted((ws / ".council" / "runs").glob("*"))
    if not runs:
        print(f"no runs found under {ws}/.council/runs")
        return 1
    # 停止请求必须写进**正在跑的那个 run**:`council resume` 续跑的是旧目录(不新建目录),
    # "目录名最新" ≠ "正在跑"——2026-09-20 网页端修过同款(_live_run_dir),此处是漏网的 CLI 端,
    # 此前对续跑中的 run 敲 council stop 会把 stop 写进一个早已结束的目录,引擎永远收不到。
    # 与网页端同一判据:以这个工作区的运行锁里记的 run id 为准(并确认该 pid 还活着)。
    target = runs[-1]
    live = engine.Engine.live_run(ws)
    if live and (ws / ".council" / "runs" / live["run_id"]).is_dir():
        target = ws / ".council" / "runs" / live["run_id"]      # 没有活锁(含锁文件不存在/Stale)才退回最新目录
    control = target / "control"
    control.write_text("stop\n")
    print(f"stop requested ({control}) — the engine halts at the next safe point.")
    return 0


def _cmd_decide(args) -> int:
    """Bind a CLI answer to the live question, preserving multiline feedback."""
    ws = Path(args.workspace).expanduser().resolve()
    choice = args.choice.strip()
    if choice.partition(":")[0] not in ("raise", "continue", "wait", "switch", "stop", "ready", "once", "relaunch", "feedback"):
        print("可选:raise:<新硬顶> | continue | wait | switch[:cli[:模型[:effort]]] | stop | ready[:解释] | once | relaunch | feedback:<反馈>")
        return 2
    live = engine.Engine.live_run(ws)
    if not live:
        print(f"{ws} 里没有正在跑的 run(暂停等你决定的 run 必须还在跑)")
        return 1
    run_id = live["run_id"]
    target = ws / ".council" / "runs" / run_id
    if not target.is_dir():
        print(f"正在跑的 run {run_id} 不在 {ws} 下")
        return 1
    explicit = getattr(args, "pause_id", None)
    try:
        pause = engine.read_pause(target)
        if pause is None and explicit is None:
            # Old engines do not publish pause.json and understand only choice[:value].
            (target / "decision").write_text(choice + "\n")
            print(f"已写入旧版运行 {run_id} 的决策文件")
            return 0
        key, _, value = choice.partition(":")
        reply = engine.submit_decision(target, run_id=run_id,
                                       pause_id=explicit if explicit is not None else (pause or {}).get("pause_id"),
                                       request_id=getattr(args, "request_id", None) or uuid.uuid4().hex,
                                       choice=key, value=value)
    except (OSError, ValueError) as exc:
        print(f"无法提交回答: {exc}")
        return 1
    print(json.dumps(reply, ensure_ascii=False))
    return 0


def _cmd_ls(_args) -> int:
    r = tmuxio._tmux("list-sessions", check=False)
    out = r.stdout.decode(errors="replace").strip() or r.stderr.decode(errors="replace").strip()
    print(out or "(no council sessions)")
    return 0


def _cmd_attach(_args) -> int:
    print(tmuxio.attach_hint())
    return 0


def _cmd_kill(_args) -> int:
    tmuxio.kill_server()
    print("council tmux server killed (role sessions closed; your normal tmux untouched).")
    return 0


def main(argv: list[str] | None = None) -> int:
    # argparse formats --version like the description. Keep the credit on one line.
    p = argparse.ArgumentParser(prog="council", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-V", "--version", action="version",
                   version=f"cli-council {__version__} — cwanglab (https://cwanglab.github.io) (LicenseRef-MITNC-1.1)")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run a council from a TOML template")
    r.add_argument("template", help="path to the template .toml")
    r.add_argument("--task", help="the task text (overrides template task)")
    r.add_argument("--task-file", help="read the task from a file")
    r.add_argument("--workspace", help="override the workspace directory")
    r.add_argument("--dry", action="store_true", help="dry-run: no CLI is launched or driven")
    r.add_argument("--yes", action="store_true", help="skip the real-CLI confirmation prompt")
    r.add_argument("--keep-going", "-k", action="store_true",
                   help="run 意外结束(撞限/超时/熔断/崩溃)就从检查点自动续跑,直到收敛或用户停止")
    r.set_defaults(fn=_cmd_run)

    pl = sub.add_parser("plan", help="coordinator drafts a full template for the task; you edit, THEN init")
    pl.add_argument("template", help="template providing coordinator settings/principles")
    pl.add_argument("--task", required=True)
    pl.add_argument("--workspace")
    pl.add_argument("--out", help="draft filename (default draft-<HHMMSS>.toml)")
    pl.set_defaults(fn=_cmd_plan)

    o = sub.add_parser("open", help="launch each role's REAL CLI in a visible Terminal window (no dispatch, no quota)")
    o.add_argument("template")
    o.add_argument("--workspace")
    o.set_defaults(fn=_cmd_open)

    rs = sub.add_parser("resume", help="恢复被中断的 run:接着上次的 step/剧本游标继续")
    rs.add_argument("run_id", nargs="?", help="留空=该工作区最近一个可恢复的 run")
    rs.add_argument("--workspace")
    rs.add_argument("--template", help="留空=沿用检查点里的模板")
    rs.add_argument("--keep-going", "-k", action="store_true",
                   help="run 意外结束就从检查点自动续跑,直到收敛或用户停止")
    rs.add_argument("--task", help="留空=沿用检查点里的任务")
    rs.add_argument("--dry", action="store_true")
    rs.add_argument("--force", action="store_true", help="即使已收敛也续跑")
    rs.set_defaults(fn=_cmd_resume)

    rl = sub.add_parser("runs", help="列出该工作区的 run 及可恢复状态")
    rl.add_argument("--workspace")
    rl.set_defaults(fn=_cmd_runs)

    mn = sub.add_parser("manual", help="council 之外发生了什么:手动注入/打键、git 提交、文件改动、终端日志")
    mn.add_argument("--workspace")
    mn.add_argument("--pane", help="看某个角色的终端全量日志(去控制符),如 --pane author")
    mn.add_argument("--lines", type=int, default=80)
    mn.set_defaults(fn=_cmd_manual)

    s = sub.add_parser("stop", help="request a clean stop of the newest run")
    s.add_argument("--workspace", default="./workspace")
    s.set_defaults(fn=_cmd_stop)

    dc = sub.add_parser("decide", help="回答暂停中的 run:raise:<新硬顶> | continue | wait | switch[:cli[:模型]] | stop | ready[:解释] | once | relaunch | feedback:<反馈>")
    dc.add_argument("choice")
    dc.add_argument("--workspace", default="./workspace")
    dc.add_argument("--pause-id", help="仅回答指定的问题")
    dc.add_argument("--request-id", help="重试时复用原请求编号")
    dc.set_defaults(fn=_cmd_decide)

    w = sub.add_parser("web", help="local web console at http://127.0.0.1:7787")
    w.add_argument("--port", type=int, default=7787)
    w.set_defaults(fn=lambda a: (__import__("council.webui", fromlist=["serve"]).serve(a.port), 0)[1])

    sub.add_parser("ls", help="list council role sessions").set_defaults(fn=_cmd_ls)
    sub.add_parser("attach", help="print how to watch the sessions live").set_defaults(fn=_cmd_attach)
    sub.add_parser("kill", help="kill all council sessions (dedicated socket only)").set_defaults(fn=_cmd_kill)

    args = p.parse_args(argv)
    try:
        return args.fn(args)
    except FileNotFoundError as e:
        if e.filename != "tmux":
            raise
        # 没装 tmux(新装的 Linux 默认没有):此前 ls / kill / open / 真实 run 以一屏 traceback 收场(2026-12-27)
        print("cli-council: 找不到 tmux(不在 PATH 里)——真实的 CLI 会话都开在 tmux 里,请先安装:\n"
              "  Debian/Ubuntu: sudo apt install tmux        macOS: brew install tmux\n"
              "可先用 council run <模板> --dry 进行无需 tmux 的逻辑演练。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
