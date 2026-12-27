"""0.11.0 修复的回归测试(2026-09-22 全量代码审查发现的 9 处问题)。

跑法:python3 -m tests.test_fixes_20260922   (零额度,不启动任何 CLI)
覆盖:
  1. council stop 指向**正在跑的** run(全局锁 run id),而不是目录名最新的
  2. 网页模板往返不丢字段:fallback(角色+coordinator)、limit_retry_minutes、limit_max_waits;
     on_rate_limit 缺省与引擎一致(2026-10-03 起 "ask";之前 "wait",更早 "stop")
  3. _resume_match 按模板**文件名**比对(检查点里可能是全路径)
  4. 角色 prompt 写盘过 _guard_prompt_size(超过 256KB 记 prompt_too_large 而不是静默超时)
  5. coordinator 也接入事件通道(event_log/hooks_file 非空)
  6. 全局锁原子创建:活锁拒绝、stale 锁清掉后能拿到
  7. order 引用不存在的角色 → load 直接 ValueError(不再等到 preflight 炸 KeyError)
"""
from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
from types import SimpleNamespace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from council import engine, webui, __main__ as cli  # noqa: E402

FAILED: list[str] = []


def check(name: str, got, want=True):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: 期望 {want}, 实得 {got}")
    if not ok:
        FAILED.append(name)


def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="cc-fix-test-"))

    # ── 1. council stop 写进正在跑的 run(全局锁为准),不是目录名最新的 ──
    ws = tmp / "ws1"
    old = ws / ".council" / "runs" / "20260101-000000-aaaa"   # 正在跑的(续跑的是旧目录)
    new = ws / ".council" / "runs" / "20260922-000000-bbbb"   # 目录名更新的死 run
    old.mkdir(parents=True)
    new.mkdir(parents=True)
    lock = tmp / "lock"
    lock.write_text(f"{os.getpid()} {old.name}\n")            # 活锁:自己的 pid + 旧 run id
    orig_lock = engine.Engine.GLOBAL_LOCK
    engine.Engine.GLOBAL_LOCK = lock
    try:
        rc = cli._cmd_stop(SimpleNamespace(workspace=str(ws)))
    finally:
        engine.Engine.GLOBAL_LOCK = orig_lock
    check("stop 返回 0", rc, 0)
    check("stop 落在正在跑的旧 run", (old / "control").is_file(), True)
    check("stop 没有落在最新的死 run", (new / "control").exists(), False)
    lock.unlink()
    rc = cli._cmd_stop(SimpleNamespace(workspace=str(ws)))
    check("无活锁时退回最新目录", (new / "control").is_file(), True)

    # ── 2. 网页模板往返不丢字段 ──
    data = {
        "task": "t",
        "council": {"workspace": "./workspace", "max_rounds": 2,
                    "on_rate_limit": "wait", "limit_retry_minutes": 45, "limit_max_waits": 5},
        "coordinator": {"enabled": True, "cli": "claude", "prompt": "p",
                        "fallback": ["sonnet", "kimi:kimi-code/k3"]},
        "roles": [{"name": "author", "cli": "claude", "prompt": "p",
                   "fallback": ["opus", "codex:gpt-6-astra:xhigh"]},
                  {"name": "reviewer", "cli": "kimi", "prompt": "p", "visibility": "product_only"}],
        "flow": [],
    }
    text = webui._serialize_template(data)
    f = tmp / "roundtrip.toml"
    f.write_text(text)
    council, _ = engine.load(f, task_override="t")
    check("角色 fallback 往返保留", list(council.role("author").fallback),
          ["opus", "codex:gpt-6-astra:xhigh"])
    check("coordinator fallback 往返保留", list(council.coordinator.fallback),
          ["sonnet", "kimi:kimi-code/k3"])
    check("limit_retry_minutes 往返保留", council.limit_retry_minutes, 45.0)
    check("limit_max_waits 往返保留", council.limit_max_waits, 5)
    # 模板没写 on_rate_limit 时,网页读的缺省必须与引擎缺省一致(此前是 stop,保存一次就改行为)
    j = webui._template_json("selftest.toml")   # selftest.toml 未写 on_rate_limit
    check("on_rate_limit 缺省=ask(与引擎一致;2026-10-03 起撞限默认暂停问你)", j["council"]["on_rate_limit"], "ask")

    # ── 3. _resume_match 按文件名比对(检查点可能是全路径) ──
    rs = {"run_id": "r1", "template": "/Users/x/cli-council/templates/selftest.toml",
          "task": "Selftest: verify dispatch, completion detection, report files and convergence"
                  " — no AI involved.",   # 与 templates/selftest.toml 的 task 一致
          "turns_done": 3, "step": 2}
    orig_resumable = webui._resumable
    webui._resumable = lambda _ws: rs
    try:
        got = webui._resume_match(ws, "selftest.toml", "")
        check("全路径检查点能匹配同名模板", bool(got), True)
        got = webui._resume_match(ws, "pair-review.toml", "")
        check("不同模板名仍不匹配", got, None)
    finally:
        webui._resumable = orig_resumable

    # ── 4. 角色 prompt 超过 256KB 时记 prompt_too_large(不再静默) ──
    council2, _ = engine.load(f, workspace=str(tmp / "ws2"), task_override="t")
    eng = engine.Engine(council2, "t", dry=True)
    big = tmp / "big.md"
    eng._guard_prompt_size(big, "x" * (engine.Engine.READ_LIMIT + 1), "角色 author")
    jf = eng.journal_path.read_text()
    check("超大 prompt 记 prompt_too_large 事件", '"prompt_too_large"' in jf, True)
    # 且 run_turn 的写盘路径确实经过护栏(源码级断言,防止日后改回直接 write_text)。
    # 2026-11-23:run_turn 拆成 _begin_turn(写提示词并派发)+ _finish_turn(等收稿),写盘在前半。
    import inspect
    src = inspect.getsource(engine.Engine._begin_turn)
    check("run_turn 使用 _guard_prompt_size 写 prompt", "_guard_prompt_size(prompt_file" in src, True)

    # ── 5. coordinator 接入事件通道 ──
    cc, _ = engine.load(pathlib.Path(__file__).resolve().parent.parent
                        / "templates" / "selftest-coordinated.toml",
                        workspace=str(tmp / "ws3"), task_override="t")
    check("coordinator 有 event_log", cc.coordinator.event_log.endswith("_coordinator.jsonl"), True)
    check("coordinator 有 hooks_file", "claude-_coordinator.json" in cc.coordinator.hooks_file, True)

    # ── 6. 运行锁:原子创建,活锁拒绝、stale 可清 ──
    # 0.16.31 起一个工作区一把(LOCK_DIR/<工作区指纹>);老的全机锁 GLOBAL_LOCK 只读不写。
    bare = engine.Engine.__new__(engine.Engine)
    bare.run_id = "test-run"
    bare.c = cc                                      # 0.16.3 起锁文件第三段记工作区(self.c.workspace)
    orig_dir = engine.Engine.LOCK_DIR
    engine.Engine.GLOBAL_LOCK = tmp / "lock2"            # 不存在:没有老引擎在跑
    engine.Engine.LOCK_DIR = tmp / "locks"
    mine = tmp / "locks" / engine.ws_key(cc.workspace)
    try:
        bare._acquire_global_lock()                      # 第一次拿到(写自己的 pid)
        check("首次获取运行锁", mine.is_file(), True)
        check("老的全机锁不再写", (tmp / "lock2").exists(), False)
        try:
            bare._acquire_global_lock()                  # 活锁(自己的 pid 还活着)→ 必须拒绝
            check("活锁下第二次获取被拒绝", False)
        except engine.Stop:
            check("活锁下第二次获取被拒绝", True)
        mine.write_text("3999999 dead-run\n")            # 不存在的 pid = stale
        bare._acquire_global_lock()                      # 清掉 stale 后拿到
        check("stale 锁清掉后能获取", mine.read_text().split()[1], "test-run")
    finally:
        engine.Engine.GLOBAL_LOCK = orig_lock
        engine.Engine.LOCK_DIR = orig_dir

    # ── 7. order 引用不存在的角色 → ValueError ──
    bad = tmp / "bad.toml"
    bad.write_text('task = "t"\n[council]\norder = ["ghost"]\n'
                   '[[roles]]\nname = "real"\ncli = "echo"\n')
    try:
        engine.load(bad)
        check("order 引用不存在的角色被拒绝", False)
    except ValueError as e:
        check("order 引用不存在的角色被拒绝", "ghost" in str(e), True)

    print()
    if FAILED:
        print("FIX-TESTS FAILED:", ", ".join(FAILED))
        return 1
    print("FIX-TESTS PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
