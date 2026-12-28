<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-light.svg">
    <img alt="Cli-Council — Ban-Safe, Zero-API Multi-CLI Orchestration over tmux" src="docs/assets/hero-dark.svg" width="960">
  </picture>
</p>

<p align="center">
  <strong>Orchestrate real, persistent coding CLIs inside dedicated <code>tmux</code> sessions — zero API keys, zero config mutation, full human takeover.</strong><br>
  <sub>Developed by <strong>wanglab @ Heriot-Watt</strong> (Heriot-Watt University)</sub>
</p>

<p align="center">
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/Version-0.17.2-F97316?style=flat-square&labelColor=161B22" alt="Version 0.17.2"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.1-EA580C?style=flat-square&labelColor=161B22" alt="License MITNC-1.1"></a>
  <a href="#supported-clis--platform-parity"><img src="https://img.shields.io/badge/Platform-macOS%20%C2%B7%20Linux-30363D?style=flat-square&labelColor=161B22" alt="Platform macOS and Linux"></a>
  <a href="docs/GUI-VALIDATION.md"><img src="https://img.shields.io/badge/Tests-619%20passing-22C55E?style=flat-square&labelColor=161B22" alt="619 Tests Passing"></a>
  <a href="PROVENANCE.md"><img src="https://img.shields.io/badge/Provenance-RFC%203161%20%C2%B7%20OpenTimestamps-30363D?style=flat-square&labelColor=161B22" alt="Provenance RFC 3161 and OpenTimestamps"></a>
</p>

<p align="center">
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

---

<p align="center">
  <img src="docs/assets/studio-demo.gif" alt="Cli-Council Studio interactive walkthrough showing multi-pane xterm.js streaming, role switching, artifact inspection, and the atomic human decision gate" width="960">
</p>

<p align="center">
  <sub><em>Cli-Council Studio driving a three-role <code>code-audit.toml</code> run (<code>maintainer</code>, <code>logic-reviewer</code>, <code>test-reviewer</code>) with live PTY → SSE → <code>xterm.js</code> streaming, report inspection, and an atomic <code>ASK-HUMAN</code> decision gate.</em></sub>
</p>

---

## Why Cli-Council?

Multi-agent coding frameworks usually wrap raw model APIs, forcing you to pay per-token API bills while stripping away the native tools, sandboxes, MCP integrations, and approval workflows already built into your coding CLIs. **Cli-Council** takes the opposite engineering stance: it coordinates your **real local CLIs** directly inside an isolated `tmux` socket (`tmux -L cli-council`), writing full prompts to disk, delivering a single-line pointer over tmux buffers, verifying report files and per-turn nonces, and handing control back to you whenever a human judgment call is needed.

| Dimension | **Cli-Council** | API Agent Frameworks | Manual Terminal Tabs |
| :--- | :--- | :--- | :--- |
| **Billing & Credentials** | **Zero API keys** — reuses each CLI's existing subscription & login | Separate API keys + per-token billing | Uses existing logins |
| **Ban-Safe Pacing** | **Enforced pacing floor** (`15–25s` default + random jitter, `≥ 8s` hard floor) | Unbounded burst traffic | Manual cadence |
| **Native CLI Capabilities** | **100% preserved** — native tools, MCP, skills, sandboxes, compaction | Re-implemented approximations | Preserved |
| **Human Takeover** | **Live at any second** — attach via `tmux` or type directly in Studio | Abort & restart required | Manual only |
| **Crash Recovery & Locking** | **Crash-safe** `journal.jsonl`, `state.json`, per-workspace lock, atomic `pause.json` | Varies; rarely terminal-resumable | None |
| **Config & Auth Hygiene** | **Zero mutation** — never proxies logins, copies credentials, or edits global CLI config | Requires credential storage | Clean |

---

## System Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/architecture-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/architecture-light.svg">
    <img alt="Cli-Council System Architecture: Operator Surfaces, Zero-API Council Engine, and Dedicated tmux Socket" src="docs/assets/architecture-dark.svg" width="960">
  </picture>
</p>

- **Prompt-File Dispatch & Nonce Verification**: Full prompts (principles, role instructions, step prompt, and allowed prior reports) are written to `<workspace>/.council/runs/<run_id>/`. The engine pastes a single-line pointer via `tmux` buffer, verifies the input field before sending `Enter`, and accepts completion only when the target report file, per-turn nonce, and standalone `VERDICT: APPROVE` / `VERDICT: CHANGES` line agree.
- **Process & Screen-Fingerprint Guards**: Before every dispatch, the engine verifies the bound `tmux` pane and foreground process (refusing injection if a CLI crashed back to `bash`/`zsh`), checks adapter-specific ready/busy/dialog/compaction fingerprints, and preserves uncommitted user drafts or open CLI menus.
- **Atomic `pause.json` Decision Gate**: Roles can raise `ASK-HUMAN:` checkpoints (compatible with legacy `ASK-PI:`), coordinators can emit `DECISION: ASK`, and operators can interject at any step. CLI (`council decide`) and WebUI/Studio share a single-claim lock on `pause.json` with idempotent `request_id` receipts.
- **Loopback-Only Live Terminal Streaming**: Studio (`/studio`) and the classic console (`/`) share one backend bound strictly to `127.0.0.1`, streaming panes via local PTY → SSE → vendored `xterm.js` with `ignore-size` so browser resizes never perturb CLI screen geometry.

---

## Visual Walkthrough

Both Studio (`/studio`) and the Classic Console (`/`) ship with a **native bilingual UI (`EN / 中文`)** — English by default, with an instant non-destructive top-bar toggle (`?lang=en|zh`) that switches every label live without reloading the page, interrupting terminal streams, or discarding unsaved playbook drafts.

### 1. Live Multi-Pane Studio Workspace

Monitor every role's real `tmux` session concurrently, zoom or focus individual panes, inspect live status and run identity, and pop out any session into a native system terminal without interrupting the engine.

<p align="center">
  <img src="docs/assets/studio-hero.png" alt="Cli-Council Studio live multi-pane workspace showing logic-reviewer on Kimi K3.2 and maintainer on Codex gpt-5.4" width="960">
</p>

### 2. Atomic Human-in-the-Loop Decision Gate (`pause.json`)

When a role hits an architectural trade-off (`ASK-HUMAN:`), reaches a turn ceiling, encounters a rate-limit window, or requires manual screen inspection, the engine pauses cleanly and surfaces structured evidence plus single-claim resolution controls across both Studio and `council decide`.

<p align="center">
  <img src="docs/assets/studio-decision.png" alt="Cli-Council Studio human decision gate showing an ASK-HUMAN prompt, report excerpt, feedback box, and live terminal below" width="960">
</p>

### 3. Visual Playbook, Role & Model Editor

Edit role assignments, per-CLI models and reasoning effort levels, report visibility (`full` vs. `product_only`), autonomy levels (`ask` vs. `workspace` vs. `full`), and in-session model switching (`Apply to terminal`) with optimistic revision locking shared between form and raw TOML editors.

<p align="center">
  <img src="docs/assets/webui-template.png" alt="Cli-Council visual role and model editor showing maintainer on Codex and logic-reviewer on Kimi K3.2 with visibility, effort, and revision-safe save controls" width="960">
</p>

---

## Quick Start (60 Seconds)

**Prerequisites**: Python `3.11+` (standard library only — **zero third-party Python dependencies**), `tmux 3.0+` (`tmux 3.2+` for live browser terminals), and `Git` on **macOS** or **Linux**.

```sh
# 1. Clone and add bin/council to your PATH
git clone https://github.com/cwanglab/cli-council.git
cd cli-council
mkdir -p ~/.local/bin && ln -sf "$PWD/bin/council" ~/.local/bin/council

# 2. Verify with the zero-AI offline dry-run & echo selftest
council run selftest.toml --workspace /tmp/council-demo --dry --yes

# 3. Launch Cli-Council Studio (loopback-only at http://127.0.0.1:7788/studio)
python3 -m council.studio --port 7788
```

<details>
<summary><strong>Run the isolated offline 3-role echo demo (zero AI calls, zero quota, disposable tmux socket)</strong></summary>

```sh
(
  set -e
  demo=$(mktemp -d /tmp/council-demo.XXXXXXXX)
  export TMUX_TMPDIR="$demo" COUNCIL_HEADLESS=1
  unset TMUX TMUX_PANE
  trap 'tmux -S "$demo/tmux-$(id -u)/cli-council" kill-server 2>/dev/null || true' EXIT
  council run selftest.toml --workspace "$demo/dry" --dry --yes
  council run selftest.toml --workspace "$demo/echo" --yes
)
```

A healthy run prints `outcome : converged` along with the report paths and run directory. To preview the Studio UI purely in memory without starting `tmux` or probing any CLI, run:

```sh
python3 -m tests.studio_preview --port 8780 --lang en
# Open http://127.0.0.1:8780/studio?lang=en  (or ?lang=zh for Chinese UI)
```

</details>

### Common CLI Operations

```sh
council run code-audit.toml --workspace /path/to/repo --task "Audit PR #142" --dry
council run code-audit.toml --workspace /path/to/repo --task "Audit PR #142"
council plan pair-review.toml --workspace /path/to/repo --task "Refactor cache TTL" --out draft.toml
council decide 'feedback:Keep O(1) lazy eviction with bounded sweep_expired(64)' --workspace /path/to/repo
council ls                             # List active role sessions on the cli-council socket
tmux -L cli-council attach             # Live takeover in terminal (Ctrl-b d to detach)
council manual --workspace /path/to/repo
council stop --workspace /path/to/repo
council resume --workspace /path/to/repo
```

> **One installed copy per workspace**: Per-workspace run locks live under `<install-root>/.council-running.d/`. Always manage a given workspace from the same Cli-Council installation so locks remain authoritative.

---

## Built-in Playbook Templates

All playbooks are plain TOML files under [`templates/`](templates/). Shipped real-CLI templates default explicitly to `autonomy = "ask"` so each CLI enforces its own approval prompts unless you opt into higher autonomy.

| Template | Roles / CLIs | Orchestration Pattern |
| :--- | :--- | :--- |
| [`code-audit.toml`](templates/code-audit.toml) | `maintainer`, `logic-reviewer`, `test-reviewer` (Claude & Codex) | Sequential scope summary followed by **parallel read-only audit** (`parallel = true`, `visibility = "product_only"`) |
| [`pair-review.toml`](templates/pair-review.toml) | `author`, `reviewer`, `_coordinator` (Claude & Codex) | Implement → blind review → fix → re-verify, with dynamic coordinator closing only after fresh approval |
| [`doc-review.toml`](templates/doc-review.toml) | `writer`, `editor` (Claude & Codex) | Audience checkpoint via **`ASK-HUMAN:`** before drafting, then product-only verification |
| [`selftest.toml`](templates/selftest.toml) | `alpha`, `beta`, `gamma` (`echo`) | Offline 3-role round-robin verification (no AI, no network) |
| [`selftest-flow.toml`](templates/selftest-flow.toml) | `alpha`, `beta` (`echo`) | Offline scripted `[[flow]]` verifying per-appearance prompts across repeated role turns |
| [`selftest-coordinated.toml`](templates/selftest-coordinated.toml) | `alpha`, `beta`, `_coordinator` (`echo`) | Offline dynamic coordinator routing and convergence gate check |

### Compact Playbook Example

```toml
task = "Audit cache-engine PR #142 for race conditions and missing boundary tests."
principles = "Cite file paths, line numbers, and reproducible test commands."

[council]
workspace = "./workspace"
order = ["maintainer", "logic-reviewer", "test-reviewer"]
gate_role = "logic-reviewer"
max_rounds = 2
max_turns_per_run = 12
gap_seconds = 18
jitter_seconds = 6
on_rate_limit = "ask"   # ask | wait | switch | continue | stop

[[roles]]
name = "maintainer"
cli = "codex"
autonomy = "ask"
prompt = "Summarize changed invariants and affected callers."

[[roles]]
name = "logic-reviewer"
cli = "kimi"
autonomy = "ask"
visibility = "product_only"
prompt = "Audit concurrency and failure paths; emit ASK-HUMAN for design trade-offs."

[[roles]]
name = "test-reviewer"
cli = "agy"
autonomy = "ask"
visibility = "product_only"
prompt = "Run focused tests in isolation and report uncovered boundary inputs."

[[flow]]
role = "maintainer"
prompt = "Document PR scope and acceptance criteria."

[[flow]]
role = "logic-reviewer"
prompt = "Trace lock ordering and TTL expiration edge cases."

[[flow]]
role = "test-reviewer"
parallel = true
prompt = "Run isolated tests and identify missing regression cases."
```

---

## Supported CLIs & Platform Parity

Cli-Council ships unified behavior across **macOS** and **Linux** (including headless servers via `COUNCIL_HEADLESS=1`). Each adapter models ready/busy/dialog/rate-limit states without altering your CLI's global configuration.

| CLI Adapter | `cli` Key | Capabilities & Session Handling | macOS | Linux |
| :--- | :---: | :--- | :---: | :---: |
| **Codex CLI** | `codex` | Per-session `-m` & reasoning effort (`-c`), workspace sandbox, auto-skip upgrade/rate-limit downgrade prompts | ✅ | ✅ |
| **Gemini / Antigravity** | `agy`, `gemini` | Native skills & keyring login, `--mode accept-edits`, per-session effort, background-task-aware prompt detection | ✅ | ✅ |
| **Kimi CLI (incl. K3.2)** | `kimi` | Version-sorted models, `low`/`high`/`max` effort, session-scoped `/model` & `Alt+S` switching, draft/menu protection | ✅ | ✅ |
| **Claude Code** | `claude` | `--model` / `--effort`, auto-compact & streaming-timer awareness, in-session model switching | ✅ | ✅ |
| **Muse Code** | `muse` | Per-session `-c reasoning_effort` (never mutates global settings), workspace sandbox & trust handling | ✅ | ✅ |
| **Custom Interactive CLI** | `other` | Any interactive terminal command via explicit `command = "..."`; screen-quiescence + file/nonce completion | ✅ | ✅ |
| **Offline Echo REPL** | `echo` | Zero-cost local Python REPL role for deterministic offline testing and CI | ✅ | ✅ |

- **Desktop & Headless Integration**: Uses Terminal/`open`/AppleScript on macOS and `xdg-open`/`notify-send`/`zenity`/`kdialog` on Linux. Set `COUNCIL_HEADLESS=1` on SSH/headless hosts and attach with `tmux -L cli-council attach`.
- **Local State Paths**: Run artifacts live in `<workspace>/.council/runs/<run_id>/` (`journal.jsonl`, `state.json`, `pause.json`, prompts, reports); operator feedback notes default to `~/.local/state/cli-council/feedback.md` (override via `COUNCIL_FEEDBACK_FILE`); non-sensitive model defaults and learned screen guidance live in `~/.config/cli-council/`.

---

## Security, Licensing & Anti-Misappropriation

### Local Security Boundary
- **Loopback-Only & Anti-DNS-Rebinding**: Both `python3 -m council.studio` (port `7788`) and `council web` (port `7787`) bind exclusively to `127.0.0.1` and reject non-loopback `Host` headers with HTTP `403` to block DNS-rebinding attacks. For trusted reverse proxies or custom hostnames, set an explicit allowlist:
  ```sh
  COUNCIL_ALLOWED_HOSTS=console.internal,review.internal python3 -m council.studio --port 7788
  ```
- **Single-User Trust Model**: The console has no built-in authentication and can drive local terminals and workspace files. Never expose it directly to untrusted networks; enforce authentication at your SSH tunnel or reverse proxy.

### License: MIT + No Capture License (MITNC-1.1)
- Original Cli-Council code, documentation, and assets are distributed as **source-available** software under the **MIT + No Capture License (`MITNC-1.1`)** (`SPDX-License-Identifier: LicenseRef-MITNC-1.1`). See [`LICENSE`](LICENSE) for complete grant scope, flow-down, and exclusion terms.
- **Third-Party Carveout**: Vendored browser terminal dependencies under `council/vendor/xterm/` remain under their respective upstream **MIT Licenses**:
  - [`xterm.js 5.5.0`](council/vendor/xterm/LICENSE.xterm)
  - [`@xterm/addon-fit 0.10.0`](council/vendor/xterm/LICENSE.addon-fit)

### Copyright Management Information (CMI) & Provenance
- **Attribution & CMI Notice**: Authorship, copyright notices, and provenance metadata in [`NOTICE`](NOTICE), [`LICENSE`](LICENSE), and source headers constitute protected Copyright Management Information under **17 U.S.C. § 1202(c)** and equivalent international laws and must be preserved in all copies and derivatives.
- **Cryptographic Provenance & Immutable Timestamps**: Release hashes, authorship proofs, and third-party timestamps — including **RFC 3161** timestamp receipts (`.tsr`), **OpenTimestamps** Bitcoin-anchored proofs (`.ots`), **Software Heritage (`SWHID`)** archival snapshots, and **Zenodo DOI** records — are published and verifiable via [`PROVENANCE.md`](PROVENANCE.md).

---

## Academic Attribution & Citation

Cli-Council is developed and maintained by **wanglab @ Heriot-Watt** (**Heriot-Watt University**).

If you use Cli-Council in academic research, technical reports, benchmarks, or engineering evaluations, please cite this repository using GitHub's **"Cite this repository"** button (powered by [`CITATION.cff`](CITATION.cff)) or the BibTeX entry below:

```bibtex
@software{wanglab_cli_council_2026,
  author       = {{wanglab @ Heriot-Watt}},
  title        = {{Cli-Council: Ban-Safe, Zero-API Multi-CLI Orchestration over tmux}},
  institution  = {Heriot-Watt University},
  version      = {0.17.2},
  year         = {2026},
  url          = {https://github.com/cwanglab/cli-council},
  license      = {LicenseRef-MITNC-1.1}
}
```

---

## Documentation

| Document | Purpose |
| :--- | :--- |
| [`docs/DESIGN-QA.md`](docs/DESIGN-QA.md) | Architectural invariants (`T1–T25`), dispatch safety, pause protocol, and isolation boundaries |
| [`docs/GUI-HANDOFF-2026-09-22.md`](docs/GUI-HANDOFF-2026-09-22.md) | Studio & WebUI architecture, DOM reuse contract, and operator guide |
| [`docs/GUI-VALIDATION.md`](docs/GUI-VALIDATION.md) | Reproducible Python, Node VM, private tmux, and headless Playwright QA commands |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Active engineering priorities and contribution boundaries |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history from `0.10` through `0.17.2` |
| [`PROVENANCE.md`](PROVENANCE.md) | Cryptographic release hashes, RFC 3161 `.tsr`, OpenTimestamps `.ots`, SWHID, and Zenodo DOI |
| [`NOTICE`](NOTICE) · [`CITATION.cff`](CITATION.cff) · [`LICENSE`](LICENSE) | Attribution, CMI notice, academic citation metadata, and `MITNC-1.1` license |
