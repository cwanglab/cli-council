# Cli-Council: context for the next contributor

Cli-Council orchestrates persistent, real tmux CLI sessions. It does not replace
the CLIs or call model APIs. Follow the existing constraints in README.md and
docs/DESIGN-QA.md; never change credentials or global CLI configuration.

## Current GUI change

- Read `docs/GUI-HANDOFF-2026-09-22.md` before changing the GUI.
- `council/studio.py` adds an optional interface at `/studio`; `/` stays the
  original console. Start it with `python3 -m council.studio --port 7788`.
- `council/webui.py` owns the existing API, editing state and terminal behavior.
  Its business script is reused verbatim. The new GUI moves the same DOM nodes;
  it must not clone controls, invent session IDs, or independently dispatch work.
- No execution-engine, adapter, tmux, event, ledger or lock implementation was
  changed for this feature. Keep that boundary visible in reviews.
- Use one installed code root for real runs: the run locks (one per workspace
  since 0.16.31, in `.council-running.d/`) live under that root. Do not operate
  the same workspace from two repository copies.
- Product name: **Cli-Council**. Research/download directory names are not names
  for the application.

## Verification without AI or tmux

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest tests.test_studio_contract -v
PYTHONDONTWRITEBYTECODE=1 python3 -m tests.test_adapters
PYTHONDONTWRITEBYTECODE=1 python3 -m tests.studio_preview --port 8780
```

The preview is an in-memory API fixture, clearly labelled in the UI. It never
connects to actual sessions. Browser QA must use that preview, not a real server
with POST requests casually mocked: even the existing GET `/api/models` can run
model-discovery commands, and `/api/roles` can read local CLI defaults.

Run automated browser QA headlessly against a second fixture port (8781), not
the user's visible preview (8780). `tests/studio_headless_qa.cjs` runs all three browser
suites. Never give the user a Playwright page with a fixed emulation viewport:
use a normal browser tab or a new context with `viewport: null`. Native-window
width and document width must agree; comparing only `innerWidth` is insufficient.

`studio.js` also maintains terminal scroll-follow across pane resizes. Preserve
manual history scrolling and selections; test rescue controls in both selected
and nonselected panes. See `docs/GUI-VALIDATION.md` for reproduction commands.

`python3 -m unittest tests.test_studio_terminal -v` exercises the original terminal
API with an isolated Python echo process on a disposable explicit tmux socket.
It never touches the production socket or starts an AI CLI.

The original `tests/selftest.sh` starts echo tmux sessions on the shared
`cli-council` socket. Do not run it against somebody's active setup without
checking the isolation boundary. Passing API/fixture tests is not evidence of a
live AI-session end-to-end test.
