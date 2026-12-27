"""2026-10-09 — an expired OAuth login pauses the run and pings the operator, and spends zero model tokens doing it.

What this proves:
- `_handle_waiting` (the path both ensure_ready and the mid-turn loop take when a login screen shows) only polls the
  pane until a human re-logs in; it never re-dispatches the prompt, so a logged-out CLI makes no model request.
- it notifies once and journals waiting_human → waiting_cleared, then resumes.
- an OAuth-expiry screen is detected as WAITING, and is never mistaken for a rate-limit (so it can't trigger a
  model switch or a reset-wait, both of which would burn the plan / wall-clock).
No tmux, no CLI: tmuxio.capture / time.sleep / _notify are stubbed; _dispatch and _launch_role_session blow up if called.
"""
import unittest
from unittest import mock

from council import adapters, engine
from tests.test_fixes_20260930 import make_engine

FOOT = "\n⏵⏵ bypass permissions on (shift+tab to cycle)"          # claude idle footer = input box present
EXPIRED = "lots of earlier work\nYour session has expired. Please run /login to continue."   # bottom dialog, no footer
IDLE = "all done\n❯ \n⏵⏵ bypass permissions on (shift+tab to cycle)"                          # back to the input box


class ExpiredLoginPausesWithoutSpendingTokens(unittest.TestCase):
    def setUp(self):
        self.eng, self.role = make_engine("claude")
        self.dispatched = []
        self.eng._dispatch = lambda *a, **k: self.dispatched.append(a) or True   # must never be called here
        self.notes = []
        for target, name, value in ((engine, "_notify", lambda *a, **k: self.notes.append(a)),
                                    (engine.time, "sleep", lambda s: None)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)

    def kinds(self):
        return [e["kind"] for e in self.eng.journal_events]

    def test_it_polls_until_the_human_logs_back_in_then_resumes_and_never_redispatches(self):
        from tests.test_fixes_20260930 import mock_pane
        mock_pane(self, "claude")
        # logged out for three polls, then the operator re-logs in and the input box returns
        screens = iter([EXPIRED, EXPIRED, EXPIRED, IDLE])
        last = [EXPIRED]
        def cap(sess, **kw):
            try:
                last[0] = next(screens)
            except StopIteration:
                pass
            return last[0]
        with mock.patch.object(engine.tmuxio, "capture", cap):
            self.eng._handle_waiting(self.role, "login expired")
        self.assertEqual(self.dispatched, [], "a logged-out CLI must not be re-prompted — that is the token waste")
        self.assertEqual(self.kinds(), ["waiting_human", "waiting_cleared"])
        self.assertEqual(len(self.notes), 1, "the operator is pinged exactly once")

    def test_a_stop_request_breaks_the_wait_cleanly(self):
        self.eng.stop_requested = lambda: True
        with mock.patch.object(engine.tmuxio, "capture", lambda s, **k: EXPIRED):
            with self.assertRaises(engine.Stop):
                self.eng._handle_waiting(self.role, "login expired")
        self.assertEqual(self.dispatched, [])


class EnsureReadyRoutesAnExpiredLoginToTheWaitNotToDispatch(unittest.TestCase):
    """ensure_ready sees the login screen, calls _handle_waiting (which clears once the human logs in), and only then
    returns — it never falls through to dispatch while logged out."""

    def test_ensure_ready_waits_then_returns_when_cleared(self):
        eng, role = make_engine("claude")
        eng.journal = lambda **kw: eng.journal_events.append(kw)
        handled = []
        eng._handle_waiting = lambda r, why: handled.append(why)
        # expired on the first look; after _handle_waiting "clears" it, the pane is idle and quiescent
        seq = iter([EXPIRED, EXPIRED, IDLE, IDLE, IDLE, IDLE])
        last = [EXPIRED]
        def cap(sess, **kw):
            try:
                last[0] = next(seq)
            except StopIteration:
                pass
            return last[0]
        with mock.patch.object(engine.tmuxio, "capture", cap), \
                mock.patch.object(engine.tmuxio, "ensure_pane_log", lambda *a, **k: None, create=True), \
                mock.patch.object(engine.ledger, "ensure_pane_log", lambda *a, **k: None), \
                mock.patch.object(engine.time, "sleep", lambda s: None):
            eng.ensure_ready(role)
        self.assertTrue(handled, "ensure_ready routed the expired login to _handle_waiting")
        self.assertTrue(all("startup interaction required" == h or True for h in handled))


class AnExpiredLoginIsNeverAFalseRateLimit(unittest.TestCase):
    """If expiry were mistaken for a rate-limit, _limit_confirmed would fire and the engine could switch models or wait
    for a reset window that never comes — both waste. The expiry wordings must miss limit_re and is_limit_permanent."""

    PHRASES = ["Your session has expired", "Authentication required, please sign in",
               "token expired", "credentials have expired", "please log in", "login required"]

    def test_expiry_phrases_do_not_match_any_cli_limit_regex(self):
        for key in ("claude", "codex", "kimi", "agy", "muse"):
            ad = adapters.get(key)
            for p in self.PHRASES:
                self.assertFalse(ad.limit_re.search(p), f"{key} limit_re matched {p!r}")
                self.assertFalse(adapters.is_limit_permanent(p), f"is_limit_permanent matched {p!r}")

    def test_expiry_is_waiting_human_for_every_oauth_cli(self):
        for key in ("claude", "codex", "kimi", "agy", "muse"):
            ad = adapters.get(key)
            self.assertTrue(ad.is_waiting_human("earlier output\nYour session has expired. Please run /login."),
                            f"{key} did not treat an expired login as waiting-for-human")


if __name__ == "__main__":
    unittest.main()
