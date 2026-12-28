# Contributing to Cli-Council

Bring questions and playbook ideas to [Discussions](https://github.com/cwanglab/cli-council/discussions).
For a bug, start with the smallest failing workflow. An echo role or a synthetic
screen in `tests/fixtures/` lets others reproduce it without a vendor account.
Report vulnerabilities privately through [SECURITY.md](SECURITY.md).

## Local setup

Use a dedicated clone on macOS or Linux. You need Git, Python and tmux 3.0+
(3.2+ for live browser terminals). Python 3.10+ can run the attribution guard.
Use **Python 3.11+** for the CLI and test suite because the engine imports
[`tomllib`](https://docs.python.org/3/library/tomllib.html). The runtime has
zero pip dependencies. Run these commands from the repository root.

```sh
python3 --version
tmux -V
git config core.hooksPath .githooks
bin/council --version
```

Review `.githooks/` and `scripts/git_ai_guard.py` before enabling the required
hooks. For linked worktrees, check `git config --show-origin --get core.hooksPath`
first. A shared repository setting can affect every worktree.

## Verify in isolation

Use a fresh home and a short, private socket directory so tests cannot attach
to an existing `cli-council` server. The two standalone suites below run
additional checks outside unittest discovery.

```sh
(
  set -eu
  scratch=$(mktemp -d /tmp/cc-test.XXXXXX)
  trap 'rm -rf -- "$scratch"' EXIT
  unset TMUX TMUX_PANE COUNCIL_GUIDANCE_FILE COUNCIL_FEEDBACK_FILE
  export HOME="$scratch" ZDOTDIR="$scratch" TMPDIR="$scratch"
  export XDG_CONFIG_HOME="$scratch/config" XDG_STATE_HOME="$scratch/state"
  export TMUX_TMPDIR="$scratch" COUNCIL_HEADLESS=1 PYTHONDONTWRITEBYTECODE=1
  python3 -m unittest discover -s tests
  python3 -m tests.test_adapters
  python3 -m tests.test_fixes_20260922
)
```

For UI changes, run the Node VM tests and start the in-memory fixture.
Use port 8781 for automation and leave 8780 free for interactive previews.
Even a GET on the real console can trigger local model discovery.

```sh
node tests/test_webui_p0_frontend.cjs
python3 -B -m tests.studio_preview --port 8781
```

In another terminal, use Node.js with Playwright and local Chrome. Set
`PLAYWRIGHT_MODULE` to the absolute path of an existing Playwright module if
needed. Stop the fixture with Ctrl+C after the run.

```sh
node tests/studio_headless_qa.cjs --base http://127.0.0.1:8781 --browser chromium --out output/qa/chromium
```

See [GUI validation](docs/GUI-VALIDATION.md) for the browser matrix. Keep
Studio and Classic on the same controls and dispatch path. Include the
failing case, fix and test results by platform in your pull request.

## Zero AI Attribution / Co-Author Policy

Use a human or project Git identity. Never list an AI tool as author,
committer or co-author. Omit AI trailers, generator signatures and assistant
session IDs from messages and tracked files. Preserve human credits.
After committing, check the full history in a non-shallow clone.

```sh
python3 -I scripts/git_ai_guard.py check HEAD
```

## Licensing and privacy

Cli-Council uses the source-available [MITNC-1.1 license](LICENSE).
Keep [NOTICE](NOTICE), upstream licenses and copyright management information
(CMI) intact. Follow the surrounding file's comment syntax and put this header
after any shebang in original source files and shipped templates.

```text
Copyright (c) 2026 cwanglab (https://cwanglab.github.io)
SPDX-License-Identifier: LicenseRef-MITNC-1.1
Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
Original repository: https://github.com/cwanglab/cli-council
```

Keep real prompts, terminal captures, personal paths, private repository URLs
and tokens out of commits and reports. Check screenshots and diffs before
sharing them. Leave credentials and global CLI settings alone. Keep the client
free of telemetry, tracking pixels and background reporting.
