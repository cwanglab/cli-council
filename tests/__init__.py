# Makes tests/ a regular package. As a namespace package it loses to any stray top-level
# `tests` package on sys.path (py_clob_client, runpod and others install one into
# site-packages), and `python3 -m unittest tests.…` then fails with ModuleNotFoundError.
import os

# Tests must never reach the desktop: 2026-10-05 a unit test that feeds the engine a claude "Notification" event
# sent a real notify-send ("cli-council: needs you — r: CLI 报告需要人处理") to the user's screen while no run was
# active. hostos.notify / open_path / open_terminal_attached / pick_dir all honour this (tests/selftest.sh sets it too).
os.environ.setdefault("COUNCIL_HEADLESS", "1")
# Tests must never read (or append to) the user's own ~/.config/cli-council/guidance.jsonl: a screen the user taught the
# engine to treat as idle would silently change what adapters.is_ready says in a test. Tests that exercise guidance
# patch council.guidance.PATH to their own temp file.
os.environ.setdefault("COUNCIL_GUIDANCE_FILE", "/nonexistent/cli-council-tests/guidance.jsonl")
