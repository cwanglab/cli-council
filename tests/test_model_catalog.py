"""The model catalog must come from the CLIs themselves, never from literals in our code.

Parsers are fed synthetic inputs shaped like the real sources (Claude Code's embedded
registry, codex's models_cache.json, --help text), so these tests need no CLI installed.
"""
import inspect
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from council import engine, modeldefaults, webui

LEVELS = ["low", "medium", "high", "xhigh", "max"]            # as `claude --help` lists them
REGISTRY = (
    'x={id:"claude-alpha-2-1",family:"alpha",display_name:"Alpha 2.1",knowledge_cutoff:"June 2026",'
    'capabilities:["effort","max_effort","xhigh_effort"],default_effort:"medium",advisor_rank:4},'
    '{id:"claude-beta-3",family:"beta",display_name:"Beta 3",knowledge_cutoff:"May 2026",'
    'capabilities:["effort"],default_effort:"high",advisor_rank:5},'
    '{id:"claude-alpha-2",family:"alpha",display_name:"Alpha 2",knowledge_cutoff:"May 2026",'
    'capabilities:["effort","xhigh_effort"],advisor_rank:4},'
    '{id:"claude-old-1",family:"old",display_name:"Old 1",capabilities:["context_management"]},'
    '{id:"claude-alpha-2-1",family:"alpha",display_name:"dup later copy"}'
)


class ClaudeRegistry(unittest.TestCase):
    def test_every_model_gets_only_the_efforts_its_capabilities_allow(self):
        reg = {r["id"]: r for r in webui._claude_registry(REGISTRY, LEVELS)}
        self.assertEqual(reg["claude-alpha-2-1"]["efforts"], ["max", "xhigh", "high", "medium", "low"])
        self.assertEqual(reg["claude-beta-3"]["efforts"], ["high", "medium", "low"])
        self.assertEqual(reg["claude-alpha-2"]["efforts"], ["xhigh", "high", "medium", "low"])
        self.assertEqual(reg["claude-old-1"]["efforts"], [])
        self.assertEqual(reg["claude-alpha-2-1"]["default_effort"], "medium")
        self.assertEqual(reg["claude-alpha-2-1"]["name"], "Alpha 2.1", "the first (full) record wins")

    def test_a_new_level_in_help_is_picked_up_without_code_changes(self):
        text = REGISTRY.replace('"max_effort"', '"max_effort","ultra_effort"')
        reg = {r["id"]: r for r in webui._claude_registry(text, LEVELS + ["ultra"])}
        self.assertEqual(reg["claude-alpha-2-1"]["efforts"][0], "ultra")
        self.assertNotIn("ultra", reg["claude-beta-3"]["efforts"])

    def test_order_is_rank_then_version(self):
        ids = [r["id"] for r in webui._claude_registry(REGISTRY, LEVELS)]
        self.assertEqual(ids, ["claude-beta-3", "claude-alpha-2-1", "claude-alpha-2", "claude-old-1"])


class ClaudeCatalog(unittest.TestCase):
    def catalog(self, probe):
        with mock.patch.object(webui, "_exe_text", return_value=("/x/versions/9.9.9", REGISTRY)), \
             mock.patch.object(webui, "_claude_effort_levels", return_value=LEVELS), \
             mock.patch.object(webui, "_claude_probe", return_value=probe):
            return webui._claude_catalog(resolve=bool(probe))

    def test_only_the_newest_model_of_each_family_is_listed(self):
        ids = [m["id"] for m in self.catalog({})["models"]]
        self.assertNotIn("claude-alpha-2", ids, "superseded by Alpha 2.1")
        self.assertIn("claude-alpha-2-1", ids)
        self.assertIn("claude-old-1", ids, "still the newest of its own family")

    def test_models_the_account_cannot_use_are_hidden(self):
        # 模拟 Claude Code 返回的模型不可用提示。
        cat = self.catalog({"best": "claude-alpha-2-1", "default": "claude-alpha-2-1",
                            "access": {"claude-beta-3": False, "claude-alpha-2-1": True, "claude-old-1": True},
                            "checked_at": "t", "cost_usd": 0.01,
                            "errors": {"claude-beta-3": "There's an issue with the selected model (claude-beta-3). "
                                                        "It may not exist or you may not have access to it."}})
        ids = [m["id"] for m in cat["models"]]
        self.assertNotIn("claude-beta-3", ids)
        self.assertIn("Beta 3", cat["source"])
        self.assertEqual((cat["best_model"], cat["best_effort"]), ("claude-alpha-2-1", "max"))
        labels = {m["id"]: m["label"] for m in cat["models"]}
        self.assertIn("Alpha 2.1", labels["best"])

    AUTH = "Failed to authenticate: OAuth session expired and could not be refreshed"
    IDS = ("claude-beta-3", "claude-alpha-2-1", "claude-old-1")

    def test_a_login_failure_hides_nothing_and_says_what_failed(self):
        # 2026-09-30 Mac:claude 升级到 2.1.285 后 OAuth 过期,实测 7 次调用全报这句;原判定把每个型号都
        # 当成「本账号不可用」藏掉,Claude 清单只剩 best/default。登录失败说明不了型号能不能用。
        cat = self.catalog({"best": "", "default": "", "checked_at": "t", "cost_usd": 0.0,
                            "access": {m: False for m in self.IDS},
                            "errors": {m: self.AUTH for m in ("best", "default") + self.IDS}})
        ids = [m["id"] for m in cat["models"]]
        for m in self.IDS:
            self.assertIn(m, ids)
        self.assertNotIn("已隐藏", cat["source"])
        self.assertIn("实测失败", cat["source"])
        self.assertIn("OAuth session expired", cat["source"])
        self.assertIn("未验证", {m["id"]: m["label"] for m in cat["models"]}["claude-beta-3"])
        self.assertEqual(cat["probe"].get("hidden"), [])
        self.assertIn("OAuth session expired", cat["probe"].get("env_error", ""))

    def test_only_an_error_that_names_the_model_hides_it(self):
        cat = self.catalog({"best": "claude-alpha-2-1", "default": "claude-alpha-2-1", "checked_at": "t",
                            "cost_usd": 0.01,
                            "access": {"claude-beta-3": False, "claude-alpha-2-1": True, "claude-old-1": False},
                            "errors": {"claude-beta-3": "There's an issue with the selected model (claude-beta-3). "
                                                        "It may not exist or you may not have access to it.",
                                       "claude-old-1": "TimeoutExpired: 120s 没有回应"}})
        by = {m["id"]: m for m in cat["models"]}
        self.assertNotIn("claude-beta-3", by)
        self.assertIn("claude-old-1", by, "a timeout says nothing about the account")
        self.assertIn("未验证", by["claude-old-1"]["label"])
        self.assertEqual(cat["probe"].get("hidden"), ["Beta 3"])

    def test_a_timeout_message_does_not_name_the_model(self):
        # TimeoutExpired 的默认文字带着整条命令行(含 --model 型号),会被当成「报错点名了这个型号」
        with mock.patch.object(webui.subprocess, "run",
                               side_effect=webui.subprocess.TimeoutExpired(["claude", "--model", "claude-zz-9"], 120)):
            got, err, cost = webui._claude_try("claude", "claude-zz-9")
        self.assertEqual((got, cost), ("", 0.0))
        self.assertIn("TimeoutExpired", err)
        self.assertNotIn("claude-zz-9", err)

    def test_unverified_models_say_so(self):
        cat = self.catalog({})
        by = {m["id"]: m for m in cat["models"]}
        self.assertIn("未验证", by["claude-alpha-2-1"]["label"])
        self.assertNotIn("efforts", by["best"], "unknown until Claude Code resolves it")
        self.assertEqual(by["claude-old-1"]["efforts"], [], "known to support no effort")
        self.assertEqual(cat["best_model"], "")

    def test_unreadable_binary_says_so_instead_of_inventing_models(self):
        with mock.patch.object(webui, "_exe_text", return_value=("", "")), \
             mock.patch.object(webui, "_claude_effort_levels", return_value=LEVELS):
            cat = webui._claude_catalog(resolve=False)
        self.assertEqual((cat["models"], cat["best_model"]), ([], ""))
        self.assertIn("没能", cat["source"])


class LoginShellDefinition(unittest.TestCase):
    """角色里敲的 `claude` 由用户的登录 shell 解释。Mac 的登录 shell 是 zsh,而 zsh 的 `type`
    对函数只打印一句 "is a shell function",不打印函数体——参考实现的 `bash -ic 'type claude'`
    在 Mac 上既问错了 shell,换成 zsh 也看不到函数里写死的 `--model`。"""

    def _argv_for(self, shell):
        seen = {}

        def fake_run(argv, **kw):
            seen["argv"] = argv
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        with mock.patch.dict(webui.os.environ, {"SHELL": shell}), \
             mock.patch.object(webui.subprocess, "run", side_effect=fake_run):
            webui._shell_definition("claude")
        return seen["argv"]

    def test_the_login_shell_is_asked_the_way_that_shows_function_bodies(self):
        self.assertEqual(self._argv_for("/bin/zsh"), ["/bin/zsh", "-ilc", "whence -f claude"])
        self.assertEqual(self._argv_for("/bin/bash"), ["/bin/bash", "-ilc", "type claude"])

    @unittest.skipUnless(shutil.which("zsh"), "needs zsh")
    def test_a_model_pinned_in_a_real_zsh_function_is_seen(self):
        # 真起一个 zsh;ZDOTDIR 指向临时目录,不读用户自己的 rc 文件
        zsh = shutil.which("zsh")
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".zshrc").write_text('claude() { command claude --model zz-pinned-model "$@"; }\n')
            env = {"SHELL": zsh, "ZDOTDIR": d}
            with mock.patch.dict(webui.os.environ, env):
                body = webui._shell_definition("claude")
            plain = subprocess.run([zsh, "-ilc", "type claude"], capture_output=True, text=True,
                                   env={**os.environ, **env}, stdin=subprocess.DEVNULL).stdout
        self.assertIn("--model zz-pinned-model", body)
        self.assertNotIn("--model", plain, "zsh 的 type 不打印函数体——这正是要防的坑")

    @unittest.skipUnless(shutil.which("zsh"), "needs zsh")
    def test_cli_default_sees_a_model_pinned_in_the_users_zsh(self):
        # 端到端:真 zsh 登录 shell + 隔离的 ZDOTDIR;只经过 _cli_default 这个公共入口
        zsh = shutil.which("zsh")
        with tempfile.TemporaryDirectory() as d:
            Path(d, ".zshrc").write_text('claude() { command claude --model zz-pinned-model "$@"; }\n')
            with mock.patch.dict(webui.os.environ, {"SHELL": zsh, "ZDOTDIR": d}), \
                 mock.patch.object(webui.Path, "home", return_value=Path(d)), \
                 mock.patch.object(webui, "_ALIAS_CACHE", Path(d, "no-cache.json")):
                webui._CLI_DEFAULT.pop("claude", None)
                try:
                    got = webui._cli_default("claude")
                finally:
                    webui._CLI_DEFAULT.pop("claude", None)
        self.assertTrue(got.startswith("zz-pinned-model"), repr(got))

    def test_cli_default_reports_the_model_pinned_in_the_shell(self):
        body = 'claude () {\n\tcommand claude --model zz-pinned-model "$@"\n}\n'
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(webui.Path, "home", return_value=Path(d)), \
             mock.patch.object(webui, "_shell_definition", return_value=body):
            webui._CLI_DEFAULT.pop("claude", None)
            try:
                got = webui._cli_default("claude")
            finally:
                webui._CLI_DEFAULT.pop("claude", None)
        self.assertTrue(got.startswith("zz-pinned-model"), got)


def _catalog_with(fake_run, which, extra=(), setup_home=None):
    """只让被测的那一家走真代码,其余几家打桩;不碰真 CLI、不读真配置。setup_home(临时 home) 可先放好文件。"""
    stub = {"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": "stub"}
    with tempfile.TemporaryDirectory() as d, \
         mock.patch.object(webui, "_CATALOG", {}), \
         mock.patch.object(webui, "_claude_catalog", return_value=dict(stub)), \
         mock.patch.object(webui, "_codex_catalog", return_value=dict(stub)), \
         mock.patch.object(webui, "_cli_default", return_value=""), \
         mock.patch.object(webui.modeldefaults, "load", return_value={}), \
         mock.patch.object(webui.Path, "home", return_value=Path(d)), \
         mock.patch.object(webui.shutil, "which", side_effect=lambda c: which.get(c)), \
         mock.patch.object(webui.subprocess, "run", side_effect=fake_run):
        if setup_home:
            setup_home(Path(d))
        for p in extra:
            p.start()
        try:
            return webui._catalog(refresh=False)
        finally:
            for p in extra:
                p.stop()


class ClaudeProbeCost(unittest.TestCase):
    """Probe aliases once and limit unnecessary context and tool overhead."""

    HELP_NEW = "  --safe-mode   Start with all customizations disabled\n  --no-session-persistence  x\n  --tools <tools...>  y\n"

    def _flags(self, help_text):
        with mock.patch.object(webui.subprocess, "run",
                               return_value=SimpleNamespace(stdout=help_text, stderr="", returncode=0)):
            return webui._claude_probe_flags("/fake/claude")

    def test_cost_cutting_flags_are_feature_detected(self):
        self.assertEqual(self._flags(self.HELP_NEW),
                         ["--safe-mode", "--no-session-persistence", "--tools", ""])
        self.assertEqual(self._flags("  --model <model>\n"), [], "旧版本没有这些开关就不加,免得调用直接失败")

    def test_never_uses_bare_mode_which_needs_an_api_key(self):
        self.assertNotIn("--bare", " ".join(a for f in webui._CLAUDE_PROBE_FLAGS for a in f))

    def test_models_already_proven_by_best_and_default_are_not_called_again(self):
        calls = []

        def fake_try(exe, model, extra=None):
            calls.append((model, tuple(extra or [])))
            resolved = {"best": "claude-a-2", "default": "claude-b-1[1m]"}.get(model, model)
            return (resolved, "", 0.01) if model != "claude-c-9" else ("", "no access", 0.0)
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(webui, "_ALIAS_CACHE", Path(d, "aliases.json")), \
             mock.patch.object(webui, "_claude_probe_flags", return_value=["--safe-mode"]), \
             mock.patch.object(webui, "_claude_try", side_effect=fake_try):
            got = webui._claude_probe("/fake/claude-1.0", ["claude-a-2", "claude-b-1", "claude-c-9"], resolve=True)
        called = sorted(m for m, _ in calls)
        self.assertEqual(called, ["best", "claude-c-9", "default"], "a-2、b-1 已由 best/default 证明可用")
        self.assertTrue(all(extra == ("--safe-mode",) for _, extra in calls), "每次调用都带上省钱开关")
        self.assertEqual(got["access"], {"claude-a-2": True, "claude-b-1": True, "claude-c-9": False})
        self.assertEqual((got["best"], got["default"]), ("claude-a-2", "claude-b-1"))
        self.assertEqual(got["cost_usd"], 0.02)


class CodexCache(unittest.TestCase):
    def setUp(self):
        # A temporary models file must be sufficient even when a real CLI is on PATH.
        version = mock.patch.object(webui, "_cli_version", return_value="")
        version.start()
        self.addCleanup(version.stop)

    def test_visible_models_in_priority_order_with_their_own_levels(self):
        home = Path(tempfile.mkdtemp(prefix="cc-home-"))
        (home / ".codex").mkdir()
        (home / ".codex" / "models_cache.json").write_text(json.dumps({"fetched_at": "2026-09-29T00:00", "models": [
            {"slug": "m-b", "display_name": "B", "visibility": "list", "priority": 5,
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}], "default_reasoning_level": "low"},
            {"slug": "m-hidden", "visibility": "hide", "priority": 1, "supported_reasoning_levels": []},
            {"slug": "m-a", "display_name": "A", "visibility": "list", "priority": 2,
             "supported_reasoning_levels": [{"effort": "low"}, {"effort": "max"}, {"effort": "ultra"}]}]}))
        with mock.patch.object(Path, "home", return_value=home):
            cat = webui._codex_catalog()
        self.assertEqual([m["id"] for m in cat["models"]], ["m-a", "m-b"])
        self.assertEqual(cat["models"][1]["efforts"], ["high", "low"])
        self.assertEqual((cat["best_model"], cat["best_effort"]), ("m-a", "ultra"))

    def test_missing_cache_says_so(self):
        with mock.patch.object(Path, "home", return_value=Path(tempfile.mkdtemp())):
            cat = webui._codex_catalog()
        self.assertEqual(cat["models"], [])
        self.assertIn("找不到", cat["source"])


class CodexFreshCatalog(unittest.TestCase):
    """codex 服务器按客户端版本下发目录(0.145 客户端拿到的没有 GPT-6,0.155.1 有)。
    ~/.codex/models_cache.json 会被本机不同版本的 codex 轮流改写(2026-09-29 实测 5 分钟内先后出现
    0.145.0 与 0.155.1 写入的版本);刷新时另存一份 `codex debug models` 的输出并记下版本。
    清单按"写入的客户端版本 == 本机 codex --version"选,同版本里取较新的——不按新旧,否则旧客户端
    在刷新之后再写一次缓存,GPT-6 就又消失了。"""

    def _home(self, d, cache_models, fresh_models=None, fresh_newer=True,
              cache_cv="0.155.1", fresh_cv="0.155.1"):
        home = Path(d)
        (home / ".codex").mkdir()
        cache = home / ".codex" / "models_cache.json"
        cache.write_text(json.dumps({"fetched_at": "2026-09-29T00:07:24.194772Z", "client_version": cache_cv,
                                     "models": cache_models}))
        if fresh_models is not None:
            f = home / ".cache" / "cli-council" / "codex-models.json"
            f.parent.mkdir(parents=True)
            f.write_text(json.dumps({"saved_at": "2026-09-29T09:00:00Z", "client_version": fresh_cv,
                                     "models": fresh_models}))
            old, new = (cache, f) if fresh_newer else (f, cache)
            os.utime(old, (1_000_000, 1_000_000)); os.utime(new, (2_000_000, 2_000_000))
        return home

    OLD = [{"slug": "old-model", "visibility": "list", "priority": 1}]
    NEW = [{"slug": "new-model", "visibility": "list", "priority": 1}] + OLD

    def _cat(self, home, installed="0.155.1"):
        with mock.patch.object(Path, "home", return_value=home), \
             mock.patch.object(webui, "_cli_version", return_value=installed):
            return webui._codex_catalog()

    def test_same_version_the_fresher_source_wins_and_says_which_it_is(self):
        with tempfile.TemporaryDirectory() as d:
            cat = self._cat(self._home(d, self.OLD, self.NEW, fresh_newer=True))
        self.assertEqual([m["id"] for m in cat["models"]], ["new-model", "old-model"])
        self.assertIn("codex debug models", cat["source"])
        with tempfile.TemporaryDirectory() as d:
            cat = self._cat(self._home(d, self.OLD, self.NEW, fresh_newer=False))
        self.assertEqual([m["id"] for m in cat["models"]], ["old-model"])
        self.assertIn("models_cache.json", cat["source"])

    def test_catalog_written_by_another_codex_version_loses_even_when_newer(self):
        # 刷新存下本机 0.155.1 的目录之后,一个旧版 codex 又改写了 ~/.codex 的缓存(mtime 更新)
        with tempfile.TemporaryDirectory() as d:
            cat = self._cat(self._home(d, self.OLD, self.NEW, fresh_newer=False, cache_cv="0.145.0"))
        self.assertEqual([m["id"] for m in cat["models"]], ["new-model", "old-model"],
                         "应取本机 codex 版本的目录,不能因为旧客户端写得更晚就丢型号")
        self.assertIn("0.155.1", cat["source"])
        self.assertNotIn("⚠", cat["source"])
        # 反过来:本机 codex 刚升级、缓存已由新版写入,旧的刷新副本不能盖过它
        with tempfile.TemporaryDirectory() as d:
            cat = self._cat(self._home(d, self.NEW, self.OLD, fresh_newer=True, fresh_cv="0.145.0"))
        self.assertEqual([m["id"] for m in cat["models"]], ["new-model", "old-model"])
        self.assertIn("models_cache.json", cat["source"])

    def test_no_source_from_this_codex_version_is_said_plainly(self):
        with tempfile.TemporaryDirectory() as d:
            cat = self._cat(self._home(d, self.OLD, cache_cv="0.145.0"))
        self.assertEqual([m["id"] for m in cat["models"]], ["old-model"])
        self.assertIn("⚠", cat["source"])
        self.assertIn("0.145.0", cat["source"])
        self.assertIn("0.155.1", cat["source"], "要写明本机版本与目录版本不符")

    def test_source_label_has_no_empty_fields(self):
        # 修复前的毛病:副本里没有 fetched_at,标签成了「(codex 从服务器拉取,)」
        with tempfile.TemporaryDirectory() as d:
            fresh = self._cat(self._home(d, self.OLD, self.NEW, fresh_newer=True))["source"]
        with tempfile.TemporaryDirectory() as d:
            cache = self._cat(self._home(d, self.OLD))["source"]
        for s in (fresh, cache):
            self.assertNotRegex(s, r"[,(]\)|,,|\(\s*\)", s)
        self.assertIn("2026-09-29 09:00 UTC", fresh)
        self.assertIn("2026-09-29 00:07 UTC", cache)

    def test_saving_reports_whether_codex_agrees_with_its_own_cache(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(Path, "home", return_value=self._home(d, self.OLD)):
                differ = webui._codex_save_fresh(json.dumps({"models": self.NEW}), "0.155.1")
                same = webui._codex_save_fresh(json.dumps({"models": self.OLD}), "0.155.1")
                junk = webui._codex_save_fresh("not json", "0.155.1")
                empty = webui._codex_save_fresh(json.dumps({"models": []}), "0.155.1")
                saved = json.loads((Path(d) / ".cache" / "cli-council" / "codex-models.json").read_text())
        self.assertEqual(differ, {"n": 2, "same": False, "cache_missing": False})
        self.assertEqual(same, {"n": 1, "same": True, "cache_missing": False})
        self.assertIsNone(junk, "输出读不出目录就不存、不假装成功")
        self.assertIsNone(empty)
        self.assertEqual(saved["models"], self.OLD, "副本是最后一次成功读出的输出")
        self.assertEqual(saved["client_version"], "0.155.1", "副本要记下是哪个版本的 codex 给的")
        self.assertRegex(saved["saved_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class RefreshLogFacts(unittest.TestCase):
    """刷新日志每一步都要写可核对的事实(版本号、fetched_at、花费),不许只写"退出码 0"。
    Mac 上 `claude update` 曾在下载阶段静默挂住并在 versions/ 留下 0 字节文件,要如实写出。"""

    def test_claude_facts_name_both_versions_and_a_partial_download(self):
        with tempfile.TemporaryDirectory() as d:
            v = Path(d, "versions")
            v.mkdir()
            (v / "1.0.0").write_bytes(b"x" * 2_000_000)
            (v / "1.0.1").write_bytes(b"")                 # 更新器挂住留下的 0 字节文件
            same = webui._claude_update_facts(str(v / "1.0.0"), "1.0.0", str(v / "1.0.0"), "1.0.0")
            (v / "1.0.1").write_bytes(b"y" * 2_000_000)
            moved = webui._claude_update_facts(str(v / "1.0.0"), "1.0.0", str(v / "1.0.1"), "1.0.1")
        self.assertTrue(same.startswith("版本未变,仍是 1.0.0"), same)
        self.assertIn("1.0.1(0 字节)", same)
        self.assertIn("版本 1.0.0 → 1.0.1", moved)
        self.assertIn("程序 1.0.0 → 1.0.1", moved)
        self.assertNotIn("残留", moved)

    def test_codex_facts_compare_before_and_after(self):
        self.assertEqual(
            webui._codex_refresh_facts(("2026-09-29T00:07:24", "0.145.0"), ("2026-09-29T09:00:00", "0.155.1")),
            "缓存 fetched_at 2026-09-29T00:07:24Z → 2026-09-29T09:00:00Z;写缓存的客户端 0.145.0 → 0.155.1")
        self.assertIn("未变", webui._codex_refresh_facts(("t", "v"), ("t", "v")))

    def _refresh(self, claude_update, claude_cat=None):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            (home / ".codex").mkdir()
            cache = home / ".codex" / "models_cache.json"
            cache.write_text(json.dumps({"fetched_at": "2026-09-29T00:07:24.1Z", "client_version": "0.145.0",
                                         "models": [{"slug": "old-model", "visibility": "list", "priority": 1}]}))

            versions = iter(["1.0.0 (Claude Code)", "1.0.1 (Claude Code)"])

            def fake_run(argv, **kw):
                if argv[:2] == ["claude", "--version"]:
                    return SimpleNamespace(stdout=next(versions) + "\n", stderr="", returncode=0)
                if argv[:2] == ["claude", "update"]:
                    return claude_update(argv, **kw)
                if argv[:2] == ["codex", "--version"]:
                    return SimpleNamespace(stdout="codex-cli 0.155.1\n", stderr="", returncode=0)
                if argv[:3] == ["codex", "debug", "models"]:
                    cache.write_text(json.dumps({"fetched_at": "2026-09-29T09:00:00.2Z", "client_version": "0.155.1",
                                                 "models": [{"slug": "old-model", "visibility": "list", "priority": 1}]}))
                    return SimpleNamespace(stdout=json.dumps({"models": [
                        {"slug": "new-model", "visibility": "list", "priority": 1},
                        {"slug": "old-model", "visibility": "list", "priority": 2}]}), stderr="", returncode=0)
                raise AssertionError(f"unexpected command {argv}")
            cat = {"claude": claude_cat or {"best_model": "claude-x", "probe": {"cost_usd": 0.0123, "errors": {}}},
                   "agy": {"models": []}, "kimi": {"models": []}}
            with mock.patch.object(webui.Path, "home", return_value=home), \
                 mock.patch.object(webui.shutil, "which",
                                   side_effect=lambda c: {"claude": "/fake/claude", "codex": "/fake/codex"}.get(c)), \
                 mock.patch.object(webui.subprocess, "run", side_effect=fake_run), \
                 mock.patch.object(webui, "_catalog", return_value=cat):
                code, out = webui._refresh_models()
                fresh = home / ".cache" / "cli-council" / "codex-models.json"
                self.saved = json.loads(fresh.read_text()) if fresh.exists() else {}
        self.assertEqual(code, 200)
        return {e["cli"] + ":" + e["what"][:6]: e for e in out["log"]}

    def test_log_carries_versions_and_timestamps_even_when_the_cli_prints_nothing(self):
        log = self._refresh(lambda argv, **kw: SimpleNamespace(stdout="", stderr="", returncode=0))
        claude = next(e for k, e in log.items() if k.startswith("claude:claude"))
        self.assertTrue(claude["detail"].startswith("版本 1.0.0 → 1.0.1"), claude["detail"])
        codex = next(e for k, e in log.items() if k.startswith("codex:"))
        self.assertIn("fetched_at 2026-09-29T00:07:24Z → 2026-09-29T09:00:00Z", codex["detail"])
        self.assertIn("0.145.0 → 0.155.1", codex["detail"])
        self.assertIn("本机 codex 0.155.1 的目录 2 个可见型号", codex["detail"])
        self.assertIn("不一致", codex["detail"], "codex 输出与它自己的缓存不同,要如实写出")
        self.assertEqual(self.saved.get("client_version"), "0.155.1", "副本要记下是本机哪个版本给的")
        probe = next(e for e in log.values() if "实测" in e["what"])
        self.assertIn("0.0123", probe["detail"])

    def test_a_muse_update_cut_off_by_the_timeout_still_reports_versions(self):
        # 2026-09-30 Mac:muse 1.4.0 → 1.4.1 下载 347MB 用了约 5 分钟,300s 超时被中止,日志只写了
        # "300s 超时,已中止",看不出新版本其实已经装好并启用
        vs = ["1.4.0-R4302.1", "1.4.1-R4503.1"]

        def fake_run(argv, **kw):
            if argv[:2] == ["muse", "--help"]:
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            raise FileNotFoundError(argv[0])
        cat = {"claude": {"best_model": "x", "probe": {}}, "agy": {"models": []}, "kimi": {"models": []}}
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(webui.Path, "home", return_value=Path(d)), \
             mock.patch.object(webui.shutil, "which", side_effect=lambda c: {"muse": "/fake/muse"}.get(c)), \
             mock.patch.object(webui.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(webui, "_muse_version", side_effect=lambda w: vs.pop(0) if len(vs) > 1 else vs[0]), \
             mock.patch.object(webui, "_catalog", return_value=cat):
            code, out = webui._refresh_models()
        muse = next(e for e in out["log"] if e["cli"] == "muse")
        self.assertFalse(muse["ok"])
        self.assertIn("超时", muse["detail"])
        self.assertIn("1.4.0-R4302.1 → 1.4.1-R4503.1", muse["detail"])

    def test_a_login_failure_in_the_probe_is_not_reported_as_hidden_models(self):
        auth = "Failed to authenticate: OAuth session expired and could not be refreshed"
        log = self._refresh(lambda argv, **kw: SimpleNamespace(stdout="", stderr="", returncode=0),
                            claude_cat={"best_model": "", "probe": {"cost_usd": 0.0, "calls": 7, "hidden": [],
                                                                    "env_error": auth,
                                                                    "errors": {m: auth for m in "abcdefg"}}})
        probe = next(e for e in log.values() if "实测" in e["what"])
        self.assertFalse(probe["ok"])
        self.assertIn("实测失败", probe["detail"])
        self.assertIn("OAuth session expired", probe["detail"])
        self.assertNotIn("已隐藏", probe["detail"])

    def test_a_hung_update_is_reported_with_the_unchanged_version(self):
        def hang(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        log = self._refresh(hang)
        claude = next(e for k, e in log.items() if k.startswith("claude:claude"))
        self.assertFalse(claude["ok"])
        self.assertIn("超时", claude["detail"])
        self.assertIn("版本", claude["detail"])


class HelpChoices(unittest.TestCase):
    def test_pipe_comma_and_colon_forms(self):
        self.assertEqual(webui._help_choices("  --effort    Reasoning effort (low|medium|high|max)\n", "--effort"),
                         ["low", "medium", "high", "max"])
        self.assertEqual(webui._help_choices("--effort <level>  Effort level\n  (low, medium, high, xhigh, max)",
                                             "--effort"), ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(webui._help_choices("--reasoning-effort <E>\n   Effort: none|low|ultra (default: low)",
                                             "--reasoning-effort"), ["none", "low", "ultra"])
        self.assertEqual(webui._help_choices("no such flag", "--effort"), [])


FAKE_CATALOG = {
    "claude": {"models": [{"id": "claude-alpha-2-1", "efforts": ["max", "high"]},
                          {"id": "claude-old-1", "efforts": []}], "efforts": ["max", "high"]},
    "codex": {"models": [{"id": "m-a", "efforts": ["ultra", "low"]}], "efforts": ["ultra", "low"]},
    "kimi": {"models": [{"id": "k"}], "efforts": [], "effort_locked": True},
    "echo": {"models": [], "efforts": []},
}


class SaveModelDefaults(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp(prefix="cc-mdef-")) / "model-defaults.json"
        for target, value in ((modeldefaults, "PATH"), ):
            self.addCleanup(setattr, target, value, getattr(target, value))
        modeldefaults.PATH = self.path
        patcher = mock.patch.object(webui, "_catalog", return_value=FAKE_CATALOG)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(setattr, webui, "_CATALOG", webui._CATALOG)

    def save(self, defaults):
        return webui._save_model_defaults({"defaults": defaults})

    def test_valid_choices_are_saved(self):
        code, body = self.save({"claude": {"model": "claude-alpha-2-1", "effort": "max"},
                                "codex": {"model": "", "effort": ""}})
        self.assertEqual(code, 200, body)
        self.assertEqual(modeldefaults.load()["claude"], {"model": "claude-alpha-2-1", "effort": "max"})

    def test_rejections(self):
        for bad, why in (({"claude": {"model": "claude-typo-9"}}, "not in the list"),
                         ({"claude": {"model": "claude-alpha-2-1", "effort": "ultra"}}, "effort not supported"),
                         ({"claude": {"model": "claude-old-1", "effort": "high"}}, "model supports no effort"),
                         ({"kimi": {"model": "k", "effort": "high"}}, "kimi effort is config-only"),
                         ({"nope": {"model": ""}}, "unknown cli"),
                         ({"echo": {"model": ""}}, "not a model CLI")):
            with self.subTest(why):
                code, body = self.save(bad)
                self.assertEqual(code, 400, body)
        self.assertFalse(self.path.exists(), "nothing written on rejection")


class EngineAppliesDefaults(unittest.TestCase):
    def role(self, **kw):
        return SimpleNamespace(**{"cli": "claude", "model": "", "effort": "", **kw})

    def test_empty_model_takes_the_default_model_and_effort(self):
        r = self.role()
        modeldefaults.apply(r, {"claude": {"model": "claude-alpha-2-1", "effort": "max"}})
        self.assertEqual((r.model, r.effort), ("claude-alpha-2-1", "max"))

    def test_an_explicit_model_is_left_alone_including_its_effort(self):
        r = self.role(model="claude-beta-3")
        modeldefaults.apply(r, {"claude": {"model": "claude-alpha-2-1", "effort": "max"}})
        self.assertEqual((r.model, r.effort), ("claude-beta-3", ""))

    def test_an_explicit_effort_survives(self):
        r = self.role(effort="low")
        modeldefaults.apply(r, {"claude": {"model": "claude-alpha-2-1", "effort": "max"}})
        self.assertEqual((r.model, r.effort), ("claude-alpha-2-1", "low"))

    def test_engine_load_applies_them_to_roles_and_coordinator(self):
        tmp = Path(tempfile.mkdtemp(prefix="cc-eng-"))
        tpl = tmp / "t.toml"
        tpl.write_text('task = "t"\n[council]\norder = ["a", "b"]\n'
                       '[coordinator]\nenabled = true\ncli = "claude"\n'
                       '[[roles]]\nname = "a"\ncli = "claude"\n'
                       '[[roles]]\nname = "b"\ncli = "claude"\nmodel = "opus"\n')
        with mock.patch.object(modeldefaults, "load",
                               return_value={"claude": {"model": "sonnet", "effort": "high"}}):
            council, _ = engine.load(tpl, workspace=tmp / "ws")
        self.assertEqual((council.role("a").model, council.role("a").effort), ("sonnet", "high"))
        self.assertEqual((council.role("b").model, council.role("b").effort), ("opus", ""))
        self.assertEqual((council.coordinator.model, council.coordinator.effort), ("sonnet", "high"))


class NoHardcodedModels(unittest.TestCase):
    def test_catalog_code_contains_no_model_id_literals(self):
        src = "".join(inspect.getsource(f) for f in (
            webui._catalog, webui._claude_catalog, webui._codex_catalog, webui._claude_registry,
            webui._claude_probe, webui._claude_try, webui._refresh_models, webui._save_model_defaults,
            webui._claude_effort_levels, webui._cli_default, webui._shell_definition, webui._login_shell,
            webui._cli_version, webui._claude_update_facts, webui._codex_refresh_facts,
            webui._claude_probe_flags, webui._codex_save_fresh, webui._codex_visible, webui._codex_fresh_path))
        literals = re.findall(r'["\'](?:claude-[a-z]+-\d|gpt-\d|gemini-\d|muse-spark-\d|k\d)[^"\']*["\']', src)
        self.assertEqual(literals, [], "model ids must be read from the CLIs, not written in code")

    def test_no_manually_maintained_wording_anywhere_in_webui(self):
        self.assertNotIn("人工维护", inspect.getsource(webui),
                         "出现「人工维护」字样说明有清单是手写的，请检查数据源")


if __name__ == "__main__":
    unittest.main()



# --- ported from the Mac branch (620d7ef, 2026-11-04 merge): muse account catalog
import os
import shutil
import subprocess


def _catalog_with(fake_run, which, extra=(), setup_home=None):
    """只让被测的那一家走真代码,其余几家打桩;不碰真 CLI、不读真配置。setup_home(临时 home) 可先放好文件。"""
    stub = {"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": "stub"}
    with tempfile.TemporaryDirectory() as d, \
         mock.patch.object(webui, "_CATALOG", {}), \
         mock.patch.object(webui, "_claude_catalog", return_value=dict(stub)), \
         mock.patch.object(webui, "_codex_catalog", return_value=dict(stub)), \
         mock.patch.object(webui, "_cli_default", return_value=""), \
         mock.patch.object(webui.modeldefaults, "load", return_value={}), \
         mock.patch.object(webui.Path, "home", return_value=Path(d)), \
         mock.patch.object(webui.shutil, "which", side_effect=lambda c: which.get(c)), \
         mock.patch.object(webui.subprocess, "run", side_effect=fake_run):
        if setup_home:
            setup_home(Path(d))
        for p in extra:
            p.start()
        try:
            return webui._catalog(refresh=False)
        finally:
            for p in extra:
                p.stop()


class OlderClaudeModelsInOtherCLIs(unittest.TestCase):
    """Compare synthetic family versions against the local Claude registry."""
    NEWEST = ["claude-alpha-5-5", "claude-beta-5-5", "claude-gamma-4-5"]

    def test_older_claude_models_are_dropped_newer_or_equal_kept(self):
        models = [{"id": i} for i in ("gemini-x", "claude-beta-4-6", "claude-alpha-4-6-thinking",
                                       "claude-alpha-5-5-thinking", "claude-alpha-6", "claude-gamma-4-5",
                                       "claude-delta-1")]
        keep, dropped = webui._drop_older_claude(models, self.NEWEST)
        self.assertEqual([m["id"] for m in keep],
                         ["gemini-x", "claude-alpha-5-5-thinking", "claude-alpha-6", "claude-gamma-4-5", "claude-delta-1"],
                         "same or newer than the registry stays; a family the registry does not know is not judged")
        self.assertEqual(dropped, ["claude-beta-4-6", "claude-alpha-4-6-thinking"])

    def test_agy_keeps_its_order_and_says_what_was_dropped(self):
        listing = ("gemini-3.8-flash-high\tGemini\nclaude-beta-4-6\tBeta 4.6\n"
                   "claude-alpha-4-6-thinking\tAlpha 4.6 (Thinking)\ngpt-oss-120b-medium\tGPT-OSS\n")

        def fake_run(argv, **kw):
            if argv[:2] == ["agy", "models"]:
                return SimpleNamespace(stdout=listing, stderr="", returncode=0)
            if argv[:2] == ["agy", "--help"]:
                return SimpleNamespace(stdout="", stderr="  --effort   Reasoning effort (low|medium|high)\n", returncode=0)
            raise FileNotFoundError(argv[0])
        claude = {"models": [], "efforts": [], "best_model": "", "best_effort": "", "source": "stub",
                  "newest": self.NEWEST}
        cat = _catalog_with(fake_run, {"agy": "/fake/agy"},
                            extra=(mock.patch.object(webui, "_claude_catalog", return_value=claude),))["agy"]
        self.assertEqual([m["id"] for m in cat["models"]], ["gemini-3.8-flash-high", "gpt-oss-120b-medium"])
        self.assertEqual(cat["best_model"], "gemini-3.8-flash-high")
        self.assertIn("claude-alpha-4-6-thinking", cat["source"])
        self.assertIn("claude-beta-4-6", cat["source"])

    def test_agy_best_is_the_newest_gemini_without_a_minor_version_or_pro_flash(self):
        # 2026-11-06 `agy models` 的原样顺序。Gemini 4 Argon 没有次版本号、系列也不是 pro/flash,
        # 旧规则把它排到 3.8 Flash 后面,网页的 ★ 标成了 gemini-3.8-flash-high
        listing = ("gemini-4-argon-medium\tGemini 4 Argon (Medium)\ngemini-4-argon-high\tGemini 4 Argon (High)\n"
                   "gemini-4-argon-low\tGemini 4 Argon (Low)\ngemini-3.8-flash-high\tGemini 3.8 Flash (High)\n"
                   "gemini-3.8-pro-low\tGemini 3.8 Pro (Low)\ngpt-oss-120b-medium\tGPT-OSS 120B (Medium)\n")

        def fake_run(argv, **kw):
            if argv[:2] == ["agy", "models"]:
                return SimpleNamespace(stdout=listing, stderr="", returncode=0)
            if argv[:2] == ["agy", "--help"]:
                return SimpleNamespace(stdout="", stderr="  --effort   Reasoning effort (low|medium|high|xhigh|max)\n",
                                       returncode=0)
            raise FileNotFoundError(argv[0])
        cat = _catalog_with(fake_run, {"agy": "/fake/agy"})["agy"]
        self.assertEqual([m["id"] for m in cat["models"]],
                         ["gemini-4-argon-high", "gemini-4-argon-medium", "gemini-4-argon-low",
                          "gemini-3.8-pro-low", "gemini-3.8-flash-high", "gpt-oss-120b-medium"])
        self.assertEqual(cat["best_model"], "gemini-4-argon-high")

    def test_agy_best_takes_the_xhigh_level(self):
        # 2026-11-22 `agy models` 的原样顺序(节选)。agy 1.5 给 Gemini 4 Neon / Hydrogen 加了 XHigh 档,
        # 旧规则只认 high/medium/low,把 -xhigh 排到最后,网页的 ★ 标成了 gemini-4-neon-high
        listing = ("gemini-4-neon-high\tGemini 4 Neon (High)\ngemini-4-neon-xhigh\tGemini 4 Neon (XHigh)\n"
                   "gemini-4-neon-medium\tGemini 4 Neon (Medium)\ngemini-4-argon-high\tGemini 4 Argon (High)\n"
                   "gemini-4-hydrogen-xhigh\tGemini 4 Hydrogen (XHigh)\ngemini-3.8-flash-high\tGemini 3.8 Flash (High)\n")

        def fake_run(argv, **kw):
            if argv[:2] == ["agy", "models"]:
                return SimpleNamespace(stdout=listing, stderr="", returncode=0)
            if argv[:2] == ["agy", "--help"]:
                return SimpleNamespace(stdout="", stderr="  --effort   Reasoning effort (low|medium|high|xhigh|max)\n",
                                       returncode=0)
            raise FileNotFoundError(argv[0])
        ids = [m["id"] for m in _catalog_with(fake_run, {"agy": "/fake/agy"})["agy"]["models"]]
        self.assertEqual(ids[0], "gemini-4-neon-xhigh")
        self.assertLess(ids.index("gemini-4-neon-xhigh"), ids.index("gemini-4-neon-high"))
        self.assertEqual(ids[-1], "gemini-3.8-flash-high", "an older version stays below every Gemini 4 level")
        self.assertEqual(len(ids), 6)

    def test_the_claude_catalog_names_the_newest_of_every_family_hidden_ones_too(self):
        probe = {"best": "claude-alpha-2-1", "default": "claude-alpha-2-1", "checked_at": "t", "cost_usd": 0.0,
                 "access": {"claude-beta-3": False, "claude-alpha-2-1": True, "claude-old-1": True},
                 "errors": {"claude-beta-3": "There's an issue with the selected model (claude-beta-3)."}}
        with mock.patch.object(webui, "_exe_text", return_value=("/x/versions/9.9.9", REGISTRY)), \
             mock.patch.object(webui, "_claude_effort_levels", return_value=LEVELS), \
             mock.patch.object(webui, "_claude_probe", return_value=probe):
            cat = webui._claude_catalog(resolve=True)
        self.assertNotIn("claude-beta-3", [m["id"] for m in cat["models"]])
        self.assertEqual(sorted(cat["newest"]), ["claude-alpha-2-1", "claude-beta-3", "claude-old-1"])


MUSE_BLOB = ('..."enabledDefaultByModel": {\n  "muse-spark-1.3": { "default": true, "max": false },\n'
             '  "muse-spark-1.3-internal": true,\n  "novel-family-2.0": true\n}...'
             '"enabledDefaultByModel": { "novel-family-2.0": { "default": false } }...')


def _tiers(*names):
    return [{"tier": n, "description": None} for n in names]


MUSE_ROWS = [
    {"model_id": "muse-spark-1.2", "display_label": "muse-spark-1.2", "visibility": "visible",
     "release_date": "2026-08-05", "display_order": None, "is_default": False, "description": None,
     "reasoning_effort_variants": _tiers("minimal", "low", "medium", "high", "xhigh")},
    {"model_id": "muse-spark-1.3", "display_label": "muse-spark-1.3", "visibility": "visible",
     "release_date": "2026-09-02", "display_order": None, "is_default": False, "description": None,
     "reasoning_effort_variants": _tiers("minimal", "low", "medium", "high", "xhigh", "max")},
    {"model_id": "muse-spark-1.3-contributor", "display_label": "muse-spark-1.3-contributor", "visibility": "visible",
     "release_date": "2026-09-02", "display_order": None, "is_default": True,
     "description": "Your content, including inter-session messages, may be used for product improvement.",
     "reasoning_effort_variants": _tiers("minimal", "low", "medium", "high", "xhigh", "max")},
    {"model_id": "not-for-you", "display_label": "not-for-you", "visibility": "hidden", "release_date": "2026-09-20"},
    {"model_id": "no-effort-model", "display_label": "no-effort-model", "visibility": "visible",
     "release_date": "2026-07-01", "reasoning_effort_variants": []},
    {"model_id": "unknown-effort-model", "display_label": "unknown-effort-model", "visibility": "visible",
     "release_date": "2026-06-01"},
]


class MuseAccountCatalog(unittest.TestCase):
    """muse 有自己按账号下发的模型目录(~/.local/share/muse/model-catalog/),带可见性、发布日期、
    每个型号支持的 effort,以及说明——带 -contributor 的版本写着"你的内容可能被用于产品改进"。
    程序里那张 enabledDefaultByModel 表不分账号、连 -internal 都有,而且原来的 ★ 在同版本号的
    1.3 与 1.3-contributor 之间取决于 set 的迭代顺序。"""

    def _cat(self, rows=MUSE_ROWS):
        def fake_run(argv, **kw):
            if argv[:2] == ["muse", "--help"]:
                return SimpleNamespace(stdout="  --reasoning-effort <EFFORT>\n      Meta: none|minimal|low|medium|high|xhigh|max|ultra\n",
                                       stderr="", returncode=0)
            raise FileNotFoundError(argv[0])

        def put_catalog(home):
            f = home / ".local" / "share" / "muse" / "model-catalog" / "demo-profile.json"
            f.parent.mkdir(parents=True)
            f.write_text(json.dumps({"schema_version": 1, "provider_id": "test", "profile_id": "demo",
                                     "source": "provider_catalog", "rows": rows}))
        return _catalog_with(fake_run, {"muse": "/fake/muse"}, setup_home=put_catalog, extra=(
            mock.patch.object(webui, "_muse_active_binary", return_value=None),
            mock.patch.object(webui, "_muse_version", return_value="9.9")))

    def test_models_come_from_muses_own_catalog_in_its_order(self):
        cat = self._cat()["muse"]
        ids = [m["id"] for m in cat["models"]]
        self.assertEqual(ids, ["muse-spark-1.3", "muse-spark-1.3-contributor", "muse-spark-1.2",
                               "no-effort-model", "unknown-effort-model"],
                         "newest release first, muse's own row order within a date; hidden rows left out")
        self.assertEqual(cat["best_model"], "muse-spark-1.3", "★ no longer depends on set order")
        self.assertIn("模型目录", cat["source"])

    def test_each_model_lists_only_its_own_efforts(self):
        by = {m["id"]: m for m in self._cat()["muse"]["models"]}
        self.assertEqual(by["muse-spark-1.3"]["efforts"], ["max", "xhigh", "high", "medium", "low", "minimal"])
        self.assertEqual(by["muse-spark-1.2"]["efforts"], ["xhigh", "high", "medium", "low", "minimal"])
        self.assertEqual(by["no-effort-model"]["efforts"], [], "supports none: the dropdown locks")
        self.assertNotIn("efforts", by["unknown-effort-model"], "unknown: falls back to muse --help")
        self.assertEqual(self._cat()["muse"]["best_effort"], "max")

    def test_alphabetical_tiers_are_ordered_by_muses_own_scale(self):
        # muse 1.4.14 (Linux, 2026-11-04) lists reasoning_effort_variants alphabetically, so reversing them gave
        # xhigh, minimal, medium, max, ... and a ★ effort of xhigh instead of max
        rows = [dict(MUSE_ROWS[0], reasoning_effort_variants=_tiers("high", "low", "max", "medium", "minimal", "xhigh"))]
        cat = self._cat(rows)["muse"]
        self.assertEqual(cat["models"][0]["efforts"], ["max", "xhigh", "high", "medium", "low", "minimal"])
        self.assertEqual(cat["best_effort"], "max")

    def test_the_content_use_notice_is_shown(self):
        by = {m["id"]: m for m in self._cat()["muse"]["models"]}
        self.assertIn("product improvement", by["muse-spark-1.3-contributor"]["label"])
        self.assertNotIn("product improvement", by["muse-spark-1.3"]["label"])

    def test_without_a_catalog_file_the_binary_table_is_used_and_said(self):
        with tempfile.TemporaryDirectory() as d:
            b = Path(d, "muse-bin-9.9")
            b.write_bytes(MUSE_BLOB.encode())

            def fake_run(argv, **kw):
                if argv[:2] == ["muse", "--help"]:
                    return SimpleNamespace(stdout="  --reasoning-effort <EFFORT>\n      Meta: none|low|high\n",
                                           stderr="", returncode=0)
                raise FileNotFoundError(argv[0])
            cat = _catalog_with(fake_run, {"muse": "/fake/muse"}, extra=(
                mock.patch.object(webui, "_muse_active_binary", return_value=b),
                mock.patch.object(webui, "_muse_version", return_value="9.9")))["muse"]
        # Linux keeps its muse-spark-* regex for this fallback: the Mac's enabledDefaultByModel-key parser
        # (_muse_model_ids) returned non-model keys such as "provider.muse-spark-1.3" and "demo-test-1" on
        # muse 1.4.14 (checked 2026-11-04), so it was not ported with this test.
        self.assertIn("muse-spark-1.3", [m["id"] for m in cat["models"]])
        self.assertIn("没找到", cat["source"])

    def test_the_default_when_left_empty_comes_from_muses_settings(self):
        with tempfile.TemporaryDirectory() as d:
            s = Path(d, ".config", "muse", "settings.json")
            s.parent.mkdir(parents=True)
            s.write_text(json.dumps({"schema_version": 1, "provider": "test",
                                     "model": "muse-spark-1.3-contributor", "reasoning_effort": "max"}))
            with mock.patch.object(webui.Path, "home", return_value=Path(d)), \
                 mock.patch.object(webui, "_CLI_DEFAULT", {}):
                self.assertEqual(webui._cli_default("muse"), "muse-spark-1.3-contributor · max")
