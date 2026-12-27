"""2026-12-27 — defects found by the Linux verification and adversarial review of 0.17.0.

Each class pins one defect: it fails on the code before the fix and passes after it.
No tmux, no AI CLI, no network: templates and locks live in a temporary directory.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tomllib
import tracemalloc
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from council import __main__ as cli
from council import engine, events, hostos, ledger, modeldefaults, tmuxio, webui


def _tmp(case: unittest.TestCase) -> Path:
    tmp = Path(tempfile.mkdtemp(prefix="cc-fix1227-")).resolve()
    case.addCleanup(shutil.rmtree, tmp)
    return tmp


def _root(case: unittest.TestCase, template: str) -> Path:
    """A stand-in code root with one template, t.toml; the console reads and writes only there."""
    root = _tmp(case)
    (root / "templates").mkdir()
    (root / "templates" / "t.toml").write_text(template)
    p = mock.patch.object(webui, "ROOT", root)
    p.start()
    case.addCleanup(p.stop)
    return root


class SavingFromTheFormKeepsTheTurnTimeout(unittest.TestCase):
    """A template that does not set turn_timeout runs with the engine default (one hour since 2026-10-08).
    The form showed its own default, 300, and wrote it back on save: opening such a template in the console and
    pressing save cut every later turn off after five minutes."""

    TEMPLATE = 'task = "t"\n[council]\n[[roles]]\nname = "r"\ncli = "echo"\n'

    def test_the_form_shows_the_timeout_the_engine_would_use(self):
        root = _root(self, self.TEMPLATE)
        council, _ = engine.load(root / "templates" / "t.toml", workspace=root / "ws")
        self.assertEqual(webui._template_json("t.toml")["council"]["turn_timeout"], council.turn_timeout)

    def test_saving_an_untouched_form_does_not_change_the_timeout(self):
        root = _root(self, self.TEMPLATE)
        path = root / "templates" / "t.toml"
        before, _ = engine.load(path, workspace=root / "ws")
        saved = webui._serialize_template(webui._template_json("t.toml"))
        path.write_text(saved)
        after, _ = engine.load(path, workspace=root / "ws")
        self.assertEqual(after.turn_timeout, before.turn_timeout,
                         f"saved as: {tomllib.loads(saved)['council'].get('turn_timeout')}")


class SavingFromTheFormKeepsJudgeScreens(unittest.TestCase):
    """[council] judge_screens = false tells the engine not to ask the coordinator about a screen it cannot read.
    It was the one key engine.load honours that the form neither carried nor wrote: one save from the console and
    the template was back to the default (true), with nothing said."""

    TEMPLATE = ('task = "t"\n[coordinator]\nenabled = true\ncli = "echo"\n[council]\njudge_screens = false\n'
                '[[roles]]\nname = "r"\ncli = "echo"\n')

    def test_a_saved_template_still_has_judge_screens_off(self):
        root = _root(self, self.TEMPLATE)
        path = root / "templates" / "t.toml"
        before, _ = engine.load(path, workspace=root / "ws")
        self.assertFalse(before.judge_screens)
        path.write_text(webui._serialize_template(webui._template_json("t.toml")))
        after, _ = engine.load(path, workspace=root / "ws")
        self.assertFalse(after.judge_screens, "the console's save switched judge_screens back on")

    def test_a_template_that_never_set_it_is_saved_as_before(self):
        root = _root(self, self.TEMPLATE.replace("judge_screens = false\n", ""))
        saved = webui._serialize_template(webui._template_json("t.toml"))
        self.assertNotIn("judge_screens", saved)
        (root / "templates" / "t.toml").write_text(saved)
        self.assertTrue(engine.load(root / "templates" / "t.toml", workspace=root / "ws")[0].judge_screens)


def tmux_send_keys_args(argv) -> tuple[dict, list]:
    """What tmux's option parser makes of the arguments after `send-keys` (tmux.1, send-keys
    [-FHKlMRX] [-c target-client] [-N repeat-count] [-t target-pane] key ...): arguments are flags until the
    first one that does not start with "-" (a lone "-" is not a flag), or until "--", which ends the flags and is
    itself dropped; whatever is left are the keys. An unknown flag is an error — tmux exits 1 and types nothing.
    A model, so that the rule can be checked on a machine without tmux."""
    with_value, flags, i = set("cNt"), {}, 0
    while i < len(argv):
        arg = argv[i]
        if not arg.startswith("-") or arg == "-":
            break
        i += 1
        if arg == "--":
            break
        j = 1
        while j < len(arg):
            flag = arg[j]
            j += 1
            if flag not in "cFHKlMNRtX":
                raise ValueError(f"send-keys: unknown flag -{flag}")
            if flag in with_value:
                if j < len(arg):
                    flags[flag] = arg[j:]
                else:
                    flags[flag] = argv[i]
                    i += 1
                break
            flags[flag] = True
    return flags, list(argv[i:])


class TextThatStartsWithADashIsTypedNotParsed(unittest.TestCase):
    """The console's terminal sends what you type or paste as `tmux send-keys -t <session> -l <text>`. Text that
    begins with "-" ("--resume", "-5", "- a list item") was read by tmux as flags of send-keys: an unknown flag made
    tmux fail — the handler raised, the request got no HTTP answer and nothing was typed — and a known one (-l, -R,
    -X …) was swallowed, so the request reported success while the text never reached the terminal."""

    SESSION = "ccabcdef_r"

    def setUp(self):
        self.sent = []
        for target, name, value in ((webui.tmuxio, "session_exists", lambda *a, **k: True),
                                    (webui, "_any_running", lambda *a, **k: False),
                                    (webui.tmuxio, "is_shell", lambda *a, **k: False),
                                    (webui.tmuxio, "pane_path", lambda *a, **k: ""),
                                    (webui.tmuxio, "_tmux", lambda *a, **k: self.sent.append(a))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def typed(self, text: str) -> list:
        """The literal text tmux would type for this request, by tmux's own parsing rule."""
        self.sent.clear()
        code, j = webui._send_keys({"session": self.SESSION, "text": text, "enter": False})
        self.assertEqual((code, j.get("ok")), (200, True), text)
        self.assertEqual(len(self.sent), 1, self.sent)
        self.assertEqual(self.sent[0][0], "send-keys")
        flags, keys = tmux_send_keys_args(self.sent[0][1:])
        self.assertEqual(flags, {"t": self.SESSION, "l": True}, f"{text!r} changed the flags of send-keys")
        return keys

    def test_the_model_reads_flags_the_way_tmux_does(self):
        self.assertEqual(tmux_send_keys_args(["-t", "s", "-l", "y"]), ({"t": "s", "l": True}, ["y"]))
        self.assertEqual(tmux_send_keys_args(["-lt", "s", "--", "-x"]), ({"t": "s", "l": True}, ["-x"]))
        self.assertEqual(tmux_send_keys_args(["-t", "s", "-l", "-R"]), ({"t": "s", "l": True, "R": True}, []))
        with self.assertRaises(ValueError):
            tmux_send_keys_args(["-t", "s", "-l", "--resume"])

    def test_text_that_starts_with_a_dash_reaches_the_terminal_as_typed(self):
        for text in ("--resume", "-5", "- a list item", "-l", "-R", "-X cancel", "--", "-t other", "-"):
            with self.subTest(text=text):
                self.assertEqual(self.typed(text), [text])

    def test_other_text_is_sent_exactly_as_before(self):
        self.assertEqual(self.typed("y"), ["y"])
        self.assertEqual(self.sent[0], ("send-keys", "-t", self.SESSION, "-l", "y"))


class TheHookRunsFromAnInstallPathWithASpace(unittest.TestCase):
    """claude runs a hook's "command" as a shell command line. The settings file carried the path of
    bin/council-hook unquoted, so with the code installed under a directory whose name has a space
    ("~/My Projects/cli-council") the shell split the path in two: every hook call failed, and the event channel
    (Stop, Notification, SessionStart …) stayed empty while the engine fell back to reading screens."""

    def run_hook_from(self, install_dir: str) -> tuple[subprocess.CompletedProcess, Path]:
        tmp = _tmp(self)
        hook = tmp / install_dir / "bin" / "council-hook"
        hook.parent.mkdir(parents=True)
        shutil.copy(events.HOOK, hook)                               # the hook that ships, at another path
        with mock.patch.object(events, "HOOK", hook):
            settings = events.claude_settings(tmp / "hooks" / "claude-r.json")
        command = json.loads(settings.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
        log = tmp / "events.jsonl"
        env = {**os.environ,
               "COUNCIL_EVENT_LOG": str(log), "COUNCIL_ROLE": "r", "COUNCIL_CLI": "claude"}
        done = subprocess.run(command, shell=True, input=b'{"hook_event_name": "Stop"}', env=env,
                              capture_output=True, timeout=30)
        return done, log

    def test_a_path_with_a_space(self):
        done, log = self.run_hook_from("my projects/cli council")
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertTrue(log.is_file(), "the hook did not run: no event was written")
        event = json.loads(log.read_text())
        self.assertEqual((event["role"], event["cli"], event["payload"]),
                         ("r", "claude", {"hook_event_name": "Stop"}))

    def test_quotes_and_dollar_signs_in_the_install_path_stay_literal(self):
        done, log = self.run_hook_from("team's $work & notes")
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(log.read_text())["payload"]["hook_event_name"], "Stop")

    def test_a_plain_path_is_written_as_before(self):
        done, log = self.run_hook_from("cli-council")
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(log.read_text())["role"], "r")
        tmp = _tmp(self)
        settings = events.claude_settings(tmp / "claude-r.json")
        command = json.loads(settings.read_text())["hooks"]["Stop"][0]["hooks"][0]["command"]
        if not set(str(events.HOOK)) & set(" \t\n'\"\\$`!*?[](){}<>|&;#~"):
            self.assertEqual(command, str(events.HOOK))


class TwoStartsAtOnceDoNotBothGetTheWorkspace(unittest.TestCase):
    """One run per workspace is enforced by a lock file created with O_EXCL (2026-09-22). Two windows were left in
    which a second `council run` on the same workspace also got the lock, so both ran in the same terminals:
    - the file is created empty and filled in a moment later; a starter that looked in between took the empty
      file for the leftover of a dead run, deleted it and created its own;
    - two starters that both found the lock of a dead run both cleared it, and the slower one deleted the lock the
      faster one had just taken.
    The test holds one starter at exactly those points (a thread paused inside the engine's own calls) and lets the
    other one run."""

    def setUp(self):
        self.root = _tmp(self)
        (self.root / "t.toml").write_text('task = "t"\n[[roles]]\nname = "r"\ncli = "echo"\n')
        self.ws = self.root / "ws"
        self.lock_dir = self.root / ".council-running.d"
        for name, value in (("GLOBAL_LOCK", self.root / ".council-running"), ("LOCK_DIR", self.lock_dir)):
            p = mock.patch.object(engine.Engine, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.outcome = {}

    def starter(self, run_id: str) -> threading.Thread:
        council, _ = engine.load(self.root / "t.toml", workspace=self.ws)
        eng = engine.Engine.__new__(engine.Engine)               # only the lock is exercised
        eng.c, eng.run_id = council, run_id

        def start():
            try:
                eng._acquire_global_lock()
                self.outcome[run_id] = "acquired"
            except engine.Stop:
                self.outcome[run_id] = "refused"
            except BaseException as e:                           # noqa: BLE001 — reported by the assertions below
                self.outcome[run_id] = f"error: {e!r}"
        return threading.Thread(target=start, daemon=True)

    def finish(self, paused: threading.Event, resume: threading.Event, held: threading.Thread,
               other: threading.Thread) -> None:
        held.start()
        self.assertTrue(paused.wait(10), "the first starter never reached the point the test holds it at")
        other.start()
        other.join(1.0)              # before the fix the other starter is done by now, holding the lock as well
        resume.set()
        held.join(10)
        other.join(10)
        self.assertFalse(held.is_alive() or other.is_alive(), "a starter is stuck")
        self.assertEqual(sorted(self.outcome.values()), ["acquired", "refused"], self.outcome)
        self.assertEqual(list(self.lock_dir.iterdir()), [self.lock_dir / engine.ws_key(self.ws)])
        winner = next(k for k, v in self.outcome.items() if v == "acquired")
        self.assertEqual(engine.Engine.live_run(self.ws)["run_id"], winner, "the lock on disk names the run that got it")

    def test_a_lock_that_is_still_being_written_is_not_taken_for_a_dead_one(self):
        paused, resume, real, calls = threading.Event(), threading.Event(), os.fdopen, []

        def fdopen(fd, *a, **k):         # run-1 has created its lock file and is about to write its pid into it
            calls.append(fd)
            if len(calls) == 1:
                paused.set()
                resume.wait(10)
            return real(fd, *a, **k)
        with mock.patch.object(engine.os, "fdopen", fdopen):
            self.finish(paused, resume, self.starter("run-1"), self.starter("run-2"))
        self.assertEqual(self.outcome, {"run-1": "acquired", "run-2": "refused"})

    def test_two_starters_clearing_the_same_dead_lock_do_not_both_win(self):
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        self.lock_dir.mkdir()
        lock = self.lock_dir / engine.ws_key(self.ws)
        lock.write_text(f"{dead.pid} run-0 {self.ws}\n")
        paused, resume, real, calls = threading.Event(), threading.Event(), engine._lock_holder, []

        def lock_holder(path):           # run-1 has just found the dead run's lock and is about to delete it
            holder = real(path)
            if Path(path) == lock:
                calls.append(holder)
                if len(calls) == 1:
                    self.assertIsNone(holder)
                    paused.set()
                    resume.wait(10)
            return holder
        with mock.patch.object(engine, "_lock_holder", lock_holder):
            self.finish(paused, resume, self.starter("run-1"), self.starter("run-2"))


def _peak_bytes(call) -> tuple[object, int]:
    """(what the call returned, the most memory Python held at any moment while it ran)."""
    tracemalloc.start()
    try:
        result = call()
        return result, tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def _big_file(path: Path, hole: int, tail: bytes) -> None:
    """A file of hole + len(tail) bytes that costs no disk for the hole (it is sparse) and no time to write."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.seek(hole)
        f.write(tail)


class ThePollDoesNotLoadWholeTerminalLogs(unittest.TestCase):
    """A role's terminal log (.council/panes/<session>.log) grows to 128 MB before bin/pane-log trims it. The console
    asks for the state every 2.5 s, and each answer counted the distinct lines in the last 2 MB of every log — after
    reading every log from the first byte to the last. Four roles late in a long run: some 400 MB read and allocated
    per poll, to use 8 MB of it. `council manual --pane` did the same for the last 200 KB."""

    HOLE = 96 * 1024 * 1024

    def setUp(self):
        self.ws = _tmp(self)
        lines = b"".join(b"line %06d of what the role printed\n" % (i % 500) for i in range(90_000))   # ~3 MB
        self.assertGreater(len(lines), 2_000_000)
        self.lines = lines
        _big_file(ledger.pane_log_path(self.ws, "ccabcdef_r"), self.HOLE, lines)
        p = mock.patch.object(ledger.tmuxio, "session_cli", lambda *a, **k: "echo")     # no tmux is asked
        p.start()
        self.addCleanup(p.stop)

    def test_the_signature_reads_only_the_tail_it_counts(self):
        sig, peak = _peak_bytes(lambda: ledger.pane_content_sig(self.ws, "ccabcdef_r"))
        self.assertEqual(sig, 500, "the signature itself is unchanged: the distinct lines of the last 2 MB")
        self.assertLess(peak, self.HOLE // 2, f"held {peak >> 20} MB to look at the last 2 MB of a {self.HOLE >> 20} MB log")

    def test_the_state_poll_s_summary_does_not_either(self):
        summary, peak = _peak_bytes(lambda: ledger.summary_cheap(self.ws))
        self.assertEqual(summary["panes_active"], 1)
        self.assertLess(peak, self.HOLE // 2, f"held {peak >> 20} MB")

    def test_the_tail_shown_by_council_manual_is_the_same_text(self):
        tail, peak = _peak_bytes(lambda: ledger.pane_log_tail(self.ws, "ccabcdef_r", lines=3))
        self.assertEqual(tail, "\n".join(self.lines.decode().splitlines()[-3:]))
        self.assertLess(peak, self.HOLE // 2, f"held {peak >> 20} MB")

    def test_a_log_shorter_than_the_tail_is_read_whole(self):
        _big_file(ledger.pane_log_path(self.ws, "ccabcdef_s"), 0, b"first line here\nsecond line here\n")
        self.assertEqual(ledger.pane_content_sig(self.ws, "ccabcdef_s"), 2)
        self.assertEqual(ledger.pane_log_tail(self.ws, "ccabcdef_s"), "first line here\nsecond line here")


    def test_empty_rotated_missing_and_non_regular_logs(self):
        log = self.ws / "log"
        log.touch()
        self.assertEqual(ledger._tail_bytes(log, 9), b"")
        log.write_bytes(b"before")
        self.assertEqual(ledger._tail_bytes(log, 0), b"")
        self.assertEqual(ledger._tail_bytes(log, 3), b"ore")
        log.unlink()
        self.assertEqual(ledger._tail_bytes(log, 9), b"")
        os.mkfifo(log)
        # Keep both ends open so even an accidental blocking open cannot hang CI.
        fd = os.open(log, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, fd)
        self.assertEqual(ledger._tail_bytes(log, 9), b"")

    def test_truncate_during_tail_read_retries_at_the_new_end(self):
        log = self.ws / "log"
        log.write_bytes(b"old log contents")
        real = os.fstat

        def rotate(fd):
            before = real(fd)
            log.write_bytes(b"new")
            return before

        with mock.patch.object(ledger.os, "fstat", side_effect=rotate):
            self.assertEqual(ledger._tail_bytes(log, 4), b"new")

    def test_pane_log_preserves_a_final_line_without_a_newline(self):
        path = self.ws / "stream.log"
        writer = Path(ledger.__file__).resolve().parents[1] / "bin" / "pane-log"
        subprocess.run([sys.executable, str(writer), str(path)], input=b"start\nlast line", check=True)
        self.assertEqual(path.read_bytes(), b"start\nlast line")


class ViewingABigFileReadsOnlyWhatIsShown(unittest.TestCase):
    """The file viewer shows at most 256 KB of a top-level workspace file and only the size of a binary one. It
    read the whole file first: one click on a dataset, an archive or a long log an agent left in the workspace
    loaded all of it into the console's memory."""

    HOLE = 96 * 1024 * 1024

    def setUp(self):
        self.ws = _tmp(self)

    def test_a_long_text_file_is_cut_at_the_cap_without_being_loaded(self):
        head = b"".join(b"report line %07d\n" % i for i in range(20_000))          # 380 KB of text, then 96 MB more
        self.assertGreater(len(head), webui._FILE_VIEW_CAP)
        with open(self.ws / "run.log", "wb") as f:
            f.write(head)
            f.seek(self.HOLE)
            f.write(b"\n")
        (code, j), peak = _peak_bytes(lambda: webui._file_content(self.ws, "run.log"))
        self.assertEqual((code, j["binary"], j["truncated"], j["size"]), (200, False, True, self.HOLE + 1))
        self.assertEqual(j["text"], head[:webui._FILE_VIEW_CAP].decode())
        self.assertLess(peak, self.HOLE // 2, f"held {peak >> 20} MB to show {webui._FILE_VIEW_CAP >> 10} KB")

    def test_a_big_binary_file_is_only_measured(self):
        _big_file(self.ws / "weights.bin", self.HOLE, b"\x00\x01\x02")
        (code, j), peak = _peak_bytes(lambda: webui._file_content(self.ws, "weights.bin"))
        self.assertEqual((code, j["binary"], j["size"]), (200, True, self.HOLE + 3))
        self.assertNotIn("text", j)
        self.assertLess(peak, self.HOLE // 2, f"held {peak >> 20} MB to say that the file is binary")

    def test_truncation_excludes_partial_utf8_but_keeps_actual_decode_errors(self):
        path = self.ws / "report"
        for char in ("é", "文", "🎯"):
            for inside in range(1, len(char.encode())):
                with self.subTest(char=char, inside=inside):
                    prefix = "x" * (webui._FILE_VIEW_CAP - inside)
                    path.write_text(prefix + char)
                    status, result = webui._file_content(self.ws, path.name)
                    self.assertEqual(status, 200)
                    self.assertTrue(result["truncated"])
                    self.assertEqual(len(result["text"]), len(prefix))
                    self.assertEqual(result["text"], prefix)
        path.write_bytes(b"bad \xff\xe4")
        self.assertEqual(webui._file_content(self.ws, path.name)[1]["text"], "bad \ufffd\ufffd")

    def test_a_small_file_is_shown_whole(self):
        (self.ws / "notes.md").write_text("# notes\n正文\n", encoding="utf-8")
        code, j = webui._file_content(self.ws, "notes.md")
        self.assertEqual((code, j["truncated"], j["text"]), (200, False, "# notes\n正文\n"))


class LocalState(unittest.TestCase):
    def test_generic_and_untagged_panes_count_distinct_content(self):
        ws = _tmp(self)
        path = ledger.pane_log_path(ws, "cc_demo")
        path.parent.mkdir(parents=True)
        path.write_text("first line\nsecond line\nsecond line\nthird line\n")
        for tag in ("other", ""):
            with self.subTest(tag=tag), mock.patch.object(ledger.tmuxio, "session_cli", return_value=tag):
                self.assertEqual(ledger.pane_content_sig(ws, "cc_demo"), 3)

    def test_concurrent_model_default_saves_publish_whole_files_and_clean_up(self):
        path = _tmp(self) / "defaults.json"
        original, barrier = Path.replace, threading.Barrier(2)
        drafts = [{"echo": {"model": name, "effort": ""}} for name in ("one", "two")]

        def finish(tmp, target):
            barrier.wait(timeout=5)
            return original(tmp, target)

        with mock.patch.object(modeldefaults, "PATH", path):
            with mock.patch.object(Path, "replace", finish), ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(modeldefaults.save, drafts))
            self.assertIn(modeldefaults.load(), drafts)
            old = path.read_bytes()
            with mock.patch.object(Path, "replace", side_effect=OSError("write failure")):
                with self.assertRaises(OSError):
                    modeldefaults.save({})
            self.assertEqual(path.read_bytes(), old)
            self.assertEqual(list(path.parent.iterdir()), [path])


class DesktopArguments(unittest.TestCase):
    def test_xfce_receives_one_literal_script_path(self):
        folder = _tmp(self) / "test folder's scripts"
        with mock.patch.object(hostos, "IS_MAC", False), mock.patch.object(hostos, "has_display", return_value=True), \
             mock.patch.object(hostos.shutil, "which", side_effect=lambda name: name == "xfce4-terminal"), \
             mock.patch.object(hostos.subprocess, "Popen") as launch:
            self.assertIsNone(hostos.open_terminal_attached(folder, "cc_test", 80, 24))
        self.assertEqual(launch.call_args.args[0], ["xfce4-terminal", "-x", str(folder / "cc_test.sh")])

    def test_notifications_never_parse_title_or_body_as_options(self):
        with mock.patch.object(hostos, "IS_MAC", False), mock.patch.object(hostos, "has_display", return_value=True), \
             mock.patch.object(hostos.shutil, "which", return_value="notify-send"), \
             mock.patch.object(hostos.subprocess, "run") as run:
            hostos.notify("--help", "-body")
        self.assertEqual(run.call_args.args[0], ["notify-send", "--", "--help", "-body"])


class NameValidation(unittest.TestCase):
    def test_role_names_end_at_the_last_character(self):
        path = _tmp(self) / "t.toml"
        path.write_text('task = "t"\n[[roles]]\nname = "demo\\n"\ncli = "echo"\n')
        with self.assertRaisesRegex(ValueError, "角色名"):
            engine.load(path)
        self.assertIsNotNone(webui._validate_template_data(tomllib.loads(path.read_text())))

    def test_form_role_session_and_template_names_reject_newlines(self):
        self.assertIsNotNone(webui._validate_template_data({"roles": [{"name": "demo\n", "cli": "echo"}]}))
        self.assertIsNone(webui._SESSION_RE.match("ccabcdef_demo\n"))
        self.assertIsNone(webui._TPL_RE.match("demo.toml\n"))
        self.assertIsNone(webui._validate_template_data({"roles": [{"name": "-demo_2", "cli": "echo"}]}))


class LaunchPath(unittest.TestCase):
    def test_restricted_path_survives_a_fresh_module_and_launcher(self):
        root = _tmp(self)
        for name, binary in (("bash", "/bin/bash"), ("dirname", "/usr/bin/dirname"), ("python3", sys.executable)):
            (root / name).symlink_to(binary)
        env = dict(os.environ, HOME=str(root), PATH=str(root), TMUX_TMPDIR=str(root))
        # 'ls' is non-destructive even if a future regression resolves a real tmux.
        for argv in ([sys.executable, "-B", "-m", "council", "ls"],
                     ["/bin/bash", str(Path(cli.__file__).resolve().parents[1] / "bin/council"), "ls"]):
            with self.subTest(entry=argv[0]):
                run = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(run.returncode, 1, run)
                self.assertIn("brew install tmux", run.stderr)
                self.assertNotIn("Traceback", run.stderr)

    def test_linux_system_path_only_appends_existing_directories(self):
        home = _tmp(self)
        bins = [home / p for p in (".local/bin", ".kimi-code/bin", ".npm-global/bin")]
        for folder in bins[:2]:
            folder.mkdir(parents=True)
        with mock.patch.dict(os.environ, HOME=str(home)):
            path = "/usr/local/bin:/usr/bin:/bin"
            result = tmuxio._bootstrap_path(path, "linux")
            self.assertEqual(result.split(":"), [*path.split(":"), *map(str, bins[:2])])
            self.assertEqual(tmuxio._bootstrap_path(result, "linux"), result)
            bins[2].mkdir(parents=True)
            self.assertEqual(tmuxio._bootstrap_path(path, "linux"), result + ":" + str(bins[2]))
            for explicit in ("", "/custom", "/custom:/usr/bin:/bin", "/usr/bin"):
                self.assertEqual(tmuxio._bootstrap_path(explicit, "linux"), explicit)


class WithoutTmuxTheCommandLineSaysSo(unittest.TestCase):
    """On a machine where tmux is not installed (a fresh Linux box: it is not part of a default Ubuntu install),
    `council ls`, `council kill`, `council open` and a real `council run` ended in a Python traceback whose last line
    was "FileNotFoundError: [Errno 2] No such file or directory: 'tmux'". The command line now says what is missing
    and how to get it, and exits 1.

    PATH is pointed at an empty directory for the call, so tmux is unreachable whether or not the machine has it;
    nothing outside the temporary directory is started or written."""

    def setUp(self):
        self.tmp = _tmp(self)
        (self.tmp / "no-programs").mkdir()
        (self.tmp / "t.toml").write_text('task = "t"\n[[roles]]\nname = "r"\ncli = "echo"\n')
        for target, name, value in ((engine.Engine, "GLOBAL_LOCK", self.tmp / ".council-running"),
                                    (engine.Engine, "LOCK_DIR", self.tmp / ".council-running.d"),
                                    (cli, "_ROOT", self.tmp)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"PATH": str(self.tmp / "no-programs")})
        env.start()
        self.addCleanup(env.stop)

    def council(self, *argv) -> tuple[int, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, err.getvalue()

    def test_commands_that_need_tmux_name_it_instead_of_a_traceback(self):
        ws = str(self.tmp / "ws")
        for argv in (("ls",), ("kill",), ("open", str(self.tmp / "t.toml"), "--workspace", ws),
                     ("run", str(self.tmp / "t.toml"), "--workspace", ws, "--yes")):
            with self.subTest(command=argv[0]):
                code, err = self.council(*argv)
                self.assertEqual(code, 1)
                self.assertIn("tmux", err)
                self.assertIn("apt install tmux", err)
                self.assertIn("brew install tmux", err)
                self.assertNotIn("Traceback", err)

    def test_a_refused_run_leaves_no_lock_behind(self):
        self.council("run", str(self.tmp / "t.toml"), "--workspace", str(self.tmp / "ws"), "--yes")
        self.assertIsNone(engine.Engine.live_run(self.tmp / "ws"))
        self.assertEqual(list((self.tmp / ".council-running.d").iterdir()), [])

    def test_a_rehearsal_needs_no_tmux(self):
        code, err = self.council("run", str(self.tmp / "t.toml"), "--workspace", str(self.tmp / "ws"), "--dry", "--yes")
        self.assertEqual((code, err), (0, ""))

    def test_another_missing_file_is_still_an_error(self):
        with mock.patch.object(cli, "_cmd_ls", side_effect=FileNotFoundError(2, "No such file or directory", "other")):
            with self.assertRaises(FileNotFoundError):
                cli.main(["ls"])


if __name__ == "__main__":
    unittest.main()
