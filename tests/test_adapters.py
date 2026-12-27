"""适配器屏幕指纹的回归测试:使用合成或脱敏的屏幕样例,不需要启动任何 CLI、不花额度。

跑法:python3 -m tests.test_adapters   (或 pytest tests/test_adapters.py)
"""
from __future__ import annotations
import pathlib, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from council import adapters  # noqa: E402

FX = pathlib.Path(__file__).parent / "fixtures"
FAILED: list[str] = []


def check(name: str, got, want):
    ok = got == want
    print(f"  {'PASS' if ok else 'FAIL'}  {name}: 期望 {want}, 实得 {got}")
    if not ok:
        FAILED.append(name)


def main() -> int:
    claude = adapters.get("claude")

    # ① 真在等人:claude 首次进入目录的模拟 trust 框
    trust = (FX / "claude-trust-dialog.txt").read_text()
    check("trust 框 → 等人", claude.is_waiting_human(trust), True)
    check("trust 框 → 不就绪", claude.is_ready(trust), False)

    # ② 不是在等人:角色报告里**引用**了对话框原文
    quote = (FX / "claude-report-quoting-dialog.txt").read_text()
    check("报告引用对话框 → 不算等人", claude.is_waiting_human(quote), False)
    check("报告引用对话框 → 就绪", claude.is_ready(quote), True)
    # 这份屏幕里确实有那些短语,证明测试没有因为 fixture 里压根没有而空过
    assert claude.waiting_re.search(quote), "fixture 里应含对话框短语,否则本测试无意义"
    print("  (已确认 fixture 中确实含对话框短语,非空测)")

    # ③ 良性 /login 文案不算等人(2026-09-09/10 两次挂死的回归)
    for benign in ("Remote Control disconnected — run /login to restore Remote Control",
                   "⚠ Your login expires in 1 day · run /login to renew",
                   "❯ /login",
                   "Login successful"):
        scr = f"some output\n{benign}\n⏵⏵ bypass permissions on (shift+tab to cycle)"
        check(f"良性文案 {benign[:34]!r}", claude.is_waiting_human(scr), False)

    # ③b OAuth 跑着跑着过期:当成"等人登录"暂停(不是撞限、不是空闲),且报告里引用这些词不误判
    #     用常见登录提示测试屏幕底部位置的判断。
    idle_foot = "\n⏵⏵ bypass permissions on (shift+tab to cycle)"   # 空闲输入框还在 = 没被对话框顶掉
    for msg in ("Your session has expired. Please run /login to continue.",
                "Authentication required — please sign in again",
                "Your token expired. Re-login to continue.",
                "Credentials have expired",
                "Login required to continue",
                "Please log in"):
        bottom = f"some earlier output\n{msg}"                       # 过期提示落在屏幕最底部
        check(f"过期提示在底部 → 等人 {msg[:30]!r}", claude.is_waiting_human(bottom), True)
        check(f"过期提示 → 不是撞限 {msg[:20]!r}", bool(claude.limit_re.search(msg)), False)
        check(f"过期提示 → 不是额度耗尽 {msg[:20]!r}", adapters.is_limit_permanent(msg), False)
        # 同样的词出现在角色报告里、而空闲输入框还在 → 不算等人(否则会像 2026-09 那样挂死)
        check(f"报告引用过期文案 → 不算等人 {msg[:20]!r}",
              claude.is_waiting_human(f"CLI 打印过:{msg} 我已处理。{idle_foot}"), False)
    # validator 做联网核查时报告里会出现 HTTP 401/Unauthorized:绝不能被当成"要登录"或"撞限"
    check("报告里的 HTTP 401 → 不算等人", claude.is_waiting_human(f"GET 返回 HTTP 401 Unauthorized{idle_foot}"), False)
    check("HTTP 401 → 不是撞限", bool(claude.limit_re.search("HTTP 401 Unauthorized")), False)
    # 已认证的良性横幅仍不误判(authenticat(?:e|ion) 的词界要挡住 "Authenticated with ...")
    check("Authenticated with … 良性 → 不算等人", claude.is_waiting_human(f"Authenticated with Google{idle_foot}"), False)

    # ④ 四家 CLI 都得有 idle_re,否则①这条判据对它失效
    for k in ("claude", "codex", "kimi", "agy"):
        check(f"{k} 有 idle_re", adapters.get(k).idle_re is not None, True)

    # ⑤ coordinator 对话摘要必须守住 CLI 的读取上限(2026-09-20 的死循环回归)
    import tempfile, types
    from council import engine
    with tempfile.TemporaryDirectory() as td:
        rounds = pathlib.Path(td) / "rounds"
        # 造 20 轮 × 8 角色、每份 30KB 中文报告 = 远超 256KB 的原始体量
        for s_ in range(1, 20):
            d = rounds / str(s_); d.mkdir(parents=True)
            for r in ("alpha", "beta", "gamma", "delta", "eps", "zeta", "eta", "theta"):
                (d / f"{r}.report.md").write_text("问题清单:严重程度与修复建议。" * 1000
                                                  + f"\nVERDICT: {'APPROVE' if r == 'alpha' else 'CHANGES'}\n")
        eng = types.SimpleNamespace(rounds_dir=rounds)
        digest = engine.Engine._reports_so_far(eng, 20)
        nbytes = len(digest.encode())
        check("摘要字节数守住 Read 上限", nbytes < engine.Engine.READ_LIMIT, True)
        check("摘要字节数守住自身硬顶", nbytes <= engine._DIGEST_TOTAL_MAX, True)
        check("最近一轮保留全文", "### turn 19" in digest, True)
        check("截断后 UTF-8 未损坏", digest.encode().decode("utf-8") == digest, True)
        check("VERDICT 行被保留", sum(1 for l in digest.splitlines()
                                       if l.strip().upper().startswith("VERDICT:")) > 0, True)
        print(f"  (造 19 轮 × 8 份 × 30KB 中文报告,摘要收敛到 {nbytes:,} 字节)")

    print(f"\n{'ADAPTER-TESTS PASS' if not FAILED else 'ADAPTER-TESTS FAIL: ' + ', '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
