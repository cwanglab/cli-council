<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-light.svg">
    <img alt="Cli-Council — Ban-Safe, Zero-API Multi-CLI Orchestration over tmux" src="docs/assets/hero-dark.svg" width="960">
  </picture>
</p>

<p align="center">
  <strong>Turn any complex task into an editable multi-LLM Playbook — written and directed by a Coordinator over real, persistent <code>tmux</code> CLIs, operable by humans or external AI agents.</strong><br>
  <sub>Zero API keys · Zero config mutation · Full native CLI skills &amp; live takeover · Developed by <a href="https://cwanglab.github.io"><strong>cwanglab</strong></a></sub>
</p>

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/stargazers"><img src="https://img.shields.io/github/stars/cwanglab/cli-council?style=flat-square&logo=github&label=Stars&color=f59e0b&labelColor=161b22" alt="GitHub Stars"></a>
  <a href="https://github.com/cwanglab/cli-council/releases"><img src="https://img.shields.io/github/downloads/cwanglab/cli-council/total?style=flat-square&logo=github&label=Downloads&color=10b981&labelColor=161b22" alt="Release Downloads"></a>
  <a href="https://github.com/cwanglab/cli-council"><img src="https://komarev.com/ghpvc/?username=cwanglab-cli-council&label=Views&color=38bdf8&style=flat-square" alt="README Views"></a>
  <a href="https://github.com/cwanglab/cli-council/releases/latest"><img src="https://img.shields.io/github/v/release/cwanglab/cli-council?style=flat-square&label=Release&color=6366f1&labelColor=161b22" alt="Latest Release"></a><br>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MITNC--1.1-EA580C?style=flat-square&labelColor=161B22" alt="License MITNC-1.1"></a>
  <a href="#supported-clis--platform-parity"><img src="https://img.shields.io/badge/Platform-macOS%20%7C%20Linux-30363D?style=flat-square&labelColor=161B22" alt="Platform macOS and Linux"></a>
  <a href="#quick-start-60-seconds"><img src="https://img.shields.io/badge/Python-3.11%2B-30363D?style=flat-square&labelColor=161B22" alt="Python 3.11+"></a>
  <a href="docs/GUI-VALIDATION.md"><img src="https://img.shields.io/badge/Tests-619%2B%20passing-10B981?style=flat-square&labelColor=161B22" alt="619+ Tests Passing"></a>
  <a href="#security-licensing--anti-misappropriation"><img src="https://img.shields.io/badge/Zero%20Telemetry-100%25%20Local-30363D?style=flat-square&labelColor=161B22" alt="Zero Telemetry 100% Local"></a>
</p>

<p align="center">
  <sub>Passive GitHub &amp; badge counters only — Cli-Council itself runs 100% locally with zero client telemetry.</sub><br>
  <strong>English</strong> · <a href="README.zh-CN.md">简体中文</a>
</p>

---

> **The Director + Playbook Model**: Hand a complex task to **Cli-Council** (from a human operator *or* another AI agent) and let the **Coordinator** act as **Writer & Director** — casting mainstream coding CLIs (`Codex`, `Gemini/Agy`, `Kimi`, `Claude`, `Muse`, or custom CLIs) into an editable TOML Playbook with live step highlighting, mid-run steering, quota auto-pause/LLM hot-swap, and full stall diagnostics.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-story-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-story-light.svg">
    <img alt="Cli-Council Playbook Lifecycle: Brief Coordinator, Execute Playbook with Live Step Highlighting, Real-Time Steering, Quota Auto-Pause, Artifacts & Stall Logs, and Post-Completion Evolution" src="docs/assets/workflow-story-dark.svg" width="960">
  </picture>
</p>

<p align="center">
  <img src="docs/assets/studio-demo.gif" alt="Cli-Council Studio 6-act walkthrough: Director & Playbook step highlighting, Multi-LLM Studio & native skills, Mid-run steering & takeover, Quota hit auto-pause & LLM swap, Live artifacts & stall-diagnostic logs, and Role isolation & playbook evolution" width="960">
</p>

<p align="center">
  <sub><em>6-Act Studio Walkthrough on <code>code-audit.toml</code> (<code>./demo-workspace/cache-engine</code> PR #142): (1) Live highlighted Playbook → (2) Multi-LLM terminals with native skills → (3) Mid-run <code>ASK-HUMAN</code> steering → (4) Quota hit auto-pause &amp; LLM hot-swap → (5) Inline deliverables &amp; stall-diagnostic <code>journal.jsonl</code> → (6) Per-role isolation &amp; playbook evolution.</em></sub>
</p>

---

## How Playbook Orchestration Works

| Stage | What Cli-Council Does | How You (or an Agent) Control It |
| :--- | :--- | :--- |
| **1. Brief the Director** | Human **or external AI agent** submits a complex task; **Coordinator** casts mainstream CLIs (`Codex`, `Gemini/Agy`, `Kimi`, `Claude`, `Muse`, custom CLIs) and drafts an editable TOML Playbook. | `council plan` or Studio **Playbook** / **Roles & Models** |
| **2. Live Step Highlighting** | Executes sequential turns, parallel fan-out groups (`parallel = true`), or dynamic Coordinator routing — **highlighting the exact active step (`▶ Running`)** inside the Playbook. | Studio `#playbook` (`aria-current="step"`) & live progress bar |
| **3. Mid-Run Steering & Takeover** | Pause and steer through the Coordinator at any turn, **or** jump straight into any role's live `tmux` / Studio terminal to interrupt and adjust work mid-flight — operable by human or agent. | `Interject`, `ASK-HUMAN`, `council decide`, or `tmux -L cli-council attach` |
| **4. Seamless Native CLI Skills** | Because real native CLIs are driven directly, almost all existing CLI **skills, tools, sandboxes, and MCP servers** work out-of-the-box on a single role **or** across all roles. | Native CLI login & skills preserved; zero wrapper lock-in |
| **5. Shared Files + Selective Isolation** | Roles collaborate cleanly through **shared workspace files & reports** (recommended, token-efficient; direct cross-role chatter is optional though discouraged as token-wasteful), while specific reviewers can be **blind-isolated**. | `visibility = "full"` vs. `visibility = "product_only"` per role |
| **6. Artifacts & Intermediate Outputs** | Inspect final and intermediate deliverables at any point during or after a run — code diffs, per-step reports, and `COUNCIL_NOTES.md`. | Studio **Artifacts & Reports** (`#artifacts`) & `.council/runs/<id>/` |
| **7. Token Quota Resilience** | When any LLM hits a rate limit or exhausts token quota, Cli-Council **auto-pauses cleanly** without losing playbook state — letting you **wait for quota reset** or **hot-swap to another LLM**. | `on_rate_limit = "ask" \| "wait" \| "switch"` + fallback chain |
| **8. Stall-Diagnostic Work Journal** | Every dispatch, pacing wait, verdict, pause, and screen check is recorded so you see **exactly where and why** a run paused or stalled. | Studio **Run Logs** (`#logs`) & structured `journal.jsonl` |
| **9. Evolve After Completion** | Not satisfied with the outcome? **Extend** from the end of the playbook, **spin up a new playbook**, or **branch from any earlier step**'s persisted artifacts. | Append steps + `resume --force`; `Save as (copy)` / `council plan`; fork from `.council/runs/<id>/rounds/<stepK>/` (`--from-step` & one-click UI branch on [`ROADMAP.md`](docs/ROADMAP.md)) |

---

## Why Cli-Council?

Multi-agent coding frameworks usually wrap raw model APIs, forcing you to pay per-token API bills while stripping away the native tools, sandboxes, MCP integrations, and approval workflows already built into your coding CLIs. **Cli-Council** takes the opposite engineering stance: it coordinates your **real local CLIs** directly inside an isolated `tmux` socket (`tmux -L cli-council`), writing full prompts to disk, delivering a single-line pointer over tmux buffers, verifying report files and per-turn nonces, and handing control back to you whenever a judgment call or quota event occurs.

| Dimension | **Cli-Council** | API Agent Frameworks | Manual Terminal Tabs |
| :--- | :--- | :--- | :--- |
| **Billing & Credentials** | **Zero API keys** — reuses each CLI's existing subscription & login | Separate API keys + per-token billing | Uses existing logins |
| **Ban-Safe Pacing** | **Enforced pacing floor** (`15–25s` default + random jitter, `≥ 8s` hard floor) | Unbounded burst traffic | Manual cadence |
| **Native CLI Capabilities** | **100% preserved** — native tools, MCP, skills, sandboxes, compaction | Re-implemented approximations | Preserved |
| **Quota Exhaustion Handling** | **Auto-pause → wait for reset OR swap LLM mid-run** | Hard failure / manual restart | Manual copy-paste |
| **Human & Agent Takeover** | **Live at any second** — Coordinator `Interject`, `council decide`, or `tmux attach` | Abort & restart required | Manual only |
| **Crash Recovery & Locking** | **Crash-safe** `journal.jsonl`, `state.json`, per-workspace lock, atomic `pause.json` | Varies; rarely terminal-resumable | None |

---

## Visual Walkthrough

Both Studio (`/studio`) and the Classic Console (`/`) ship with a **native bilingual UI (`EN / 中文`)** — English by default, with an instant non-destructive top-bar toggle (`?lang=en|zh`) that switches every label live without reloading the page, interrupting terminal streams, or discarding unsaved playbook drafts.

### 1. Playbook Execution with Live Step Highlighting

Author or let the Coordinator draft an editable TOML playbook combining sequential steps and parallel fan-out (`Run with previous`). While running, Studio highlights the exact active step (`#2 ▶ Running`) and exposes single-step terminal injection and `Save as (copy)` evolution controls.

<p align="center">
  <img src="docs/assets/studio-playbook.png" alt="Cli-Council Studio Playbook view showing code-audit.toml with Step #1 maintainer completed, Step #2 logic-reviewer highlighted amber as Running, and Step #3 test-reviewer marked parallel" width="960">
</p>

### 2. Live Multi-Pane Studio Workspace

Monitor every role's real `tmux` session concurrently, watch native CLI skills run live over shared workspace files, zoom or focus individual panes, and pop out any session into a native system terminal without interrupting the engine.

<p align="center">
  <img src="docs/assets/studio-hero.png" alt="Cli-Council Studio live multi-pane workspace showing logic-reviewer on Kimi K3.2 and maintainer on Codex gpt-5.4" width="960">
</p>

### 3. Mid-Run Steering & Atomic Decision Gate (`pause.json`)

Pause cleanly via Coordinator `Interject` or a role's `ASK-HUMAN:` checkpoint. Studio and `council decide` share a single-claim lock on `pause.json`, surfacing structured report excerpts and injecting human or external-agent guidance directly into subsequent prompts.

<p align="center">
  <img src="docs/assets/studio-decision.png" alt="Cli-Council Studio human decision gate showing an ASK-HUMAN prompt, report excerpt, feedback box, and live terminal below" width="960">
</p>

### 4. Token Quota Exhaustion Auto-Pause & LLM Hot-Swap (`on_rate_limit`)

When a role hits its usage ceiling, Cli-Council pauses automatically before the next dispatch, displays live quota snapshots across roles, and lets you **top up and continue**, **wait for quota reset**, or **switch to another CLI/model mid-run** (e.g., Codex → Kimi K3.2) without losing prior deliverables.

<p align="center">
  <img src="docs/assets/studio-ratelimit.png" alt="Cli-Council Studio rate-limit auto-pause panel showing per-role quota usage, Wait for reset, Switch CLI dropdown selecting Kimi K3.2, and the preserved maintainer terminal below" width="960">
</p>

### 5. Visual Role, Isolation & Model Editor

Configure each role's CLI, model, reasoning effort, report isolation (`All reports` vs. `Product only` blind review), autonomy (`Always ask` / `workspace` / `full`), and in-session model switching (`Apply to terminal`) with optimistic revision locking shared between form and raw TOML editors.

<p align="center">
  <img src="docs/assets/webui-template.png" alt="Cli-Council visual role and model editor showing maintainer on Codex and logic-reviewer on Kimi K3.2 with visibility, effort, and revision-safe save controls" width="960">
</p>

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
council plan pair-review.toml --workspace /path/to/repo --task "Refactor cache TTL" --out draft.toml
council run code-audit.toml --workspace /path/to/repo --task "Audit PR #142" --dry
council run code-audit.toml --workspace /path/to/repo --task "Audit PR #142"
council decide 'feedback:Keep O(1) lazy eviction with bounded sweep_expired(64)' --workspace /path/to/repo
council decide 'switch:kimi:K3.2' --workspace /path/to/repo   # Hot-swap LLM on quota pause
council ls                             # List active role sessions on the cli-council socket
tmux -L cli-council attach             # Live takeover in terminal (Ctrl-b d to detach)
council manual --workspace /path/to/repo
council stop --workspace /path/to/repo
council resume --workspace /path/to/repo          # Resume unfinished run (or --force to extend)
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
principles = "Collaborate through workspace files & reports. Cite paths, line numbers, and reproducible tests."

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

## FAQ

<details>
<summary><strong>Does Cli-Council require API keys or risk account bans?</strong></summary>

No. Cli-Council never asks for API keys, never scrapes credentials, never proxies OAuth tokens, and never modifies your global CLI configuration. It drives your official, already-authenticated local CLIs inside an isolated `tmux` socket (`tmux -L cli-council`) with an enforced ban-safe pacing floor (`15–25s` default + random jitter, `≥ 8s` hard floor) so traffic matches real human terminal cadence.

</details>

<details>
<summary><strong>How is Cli-Council different from CrewAI, AutoGPT, or LangGraph?</strong></summary>

API agent frameworks wrap raw HTTP model endpoints, charge per-token API bills, and re-implement simplified tool loops that strip away your coding CLI's native skills, sandboxes, MCP servers, and compaction logic. Cli-Council is a zero-dependency Python stdlib orchestrator that drives real interactive coding CLIs in inspectable `tmux` panes — letting humans or external AI agents pause, interject, inspect diffs, or attach directly to any live pane mid-run.

</details>

<details>
<summary><strong>Does Cli-Council collect telemetry or send usage data?</strong></summary>

Never. Cli-Council runs 100% locally on `127.0.0.1` loopback with zero analytics beacons, zero phone-home calls, and zero usage tracking. The Stars, Release Downloads, and Views counters displayed in this README are passive GitHub and badge counters only.

</details>

<details>
<summary><strong>Can I resume, extend, or branch a playbook from any step?</strong></summary>

Yes. Today you can resume interrupted runs (`council resume`), extend a finished playbook from the end (append steps + `council resume --force`), duplicate into a new playbook (`Save as (copy)` / `council plan`), or fork from any earlier step's persisted artifacts under `.council/runs/<id>/rounds/<stepK>/`. First-class `--from-step` branching and one-click Studio branch graphs are tracked in [`docs/ROADMAP.md`](docs/ROADMAP.md).

</details>

<details>
<summary><strong>Why is Cli-Council licensed under MITNC-1.1 instead of standard MIT?</strong></summary>

`MITNC-1.1` (MIT + No Capture License) keeps Cli-Council free to use, modify, and redistribute — including for individuals, academic researchers, and ordinary commercial teams — provided every copy and derivative retains `LICENSE`, [`NOTICE`](NOTICE), file-level copyright headers, and Copyright Management Information (17 U.S.C. § 1202(c)) intact. What it excludes are **Excluded Parties**: foundation-model providers (and hosting/distribution intermediaries acting for those restricted models) that train on public third-party works while imposing asymmetric research restrictions or asymmetric VIP/exclusive gating on their frontier models, as well as unauthorized stripping or alteration of attribution/CMI. All positions and rights of interpretation regarding this license choice represent solely [cwanglab](https://cwanglab.github.io). Authorship and release integrity are further backed by [`CITATION.cff`](CITATION.cff) and cryptographic timestamps in [`PROVENANCE.md`](PROVENANCE.md).

</details>

---

## Community, Star History & Contributors

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/discussions"><strong>GitHub Discussions</strong></a> ·
  <a href="CONTRIBUTING.md"><strong>Contributing Guide</strong></a> ·
  <a href="SECURITY.md"><strong>Security Policy</strong></a> ·
  <a href="docs/ROADMAP.md"><strong>Roadmap</strong></a> ·
  <a href="PROVENANCE.md"><strong>Provenance &amp; Timestamps</strong></a>
</p>

<p align="center">
  <a href="https://www.star-history.com/#cwanglab/cli-council&Date">
   <picture>
     <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date&theme=dark" />
     <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date" />
     <img alt="Star History Chart" src="https://api.star-history.com/svg?repos=cwanglab/cli-council&type=Date" width="760" />
   </picture>
  </a>
</p>

<p align="center">
  <a href="https://github.com/cwanglab/cli-council/graphs/contributors">
    <img src="https://contrib.rocks/image?repo=cwanglab/cli-council" alt="Contributors" />
  </a>
</p>

---

## Attribution, Disclaimer & Citation

Cli-Council is developed and maintained by [cwanglab](https://cwanglab.github.io). All positions, licensing statements, and rights of interpretation concerning this project represent solely **cwanglab** and do not represent or imply the official stance or endorsement of any university or other third-party institution.

If you use Cli-Council in academic research, technical reports, benchmarks, or engineering evaluations, please cite this repository using GitHub's **"Cite this repository"** button (powered by [`CITATION.cff`](CITATION.cff)) or the BibTeX entry below:

```bibtex
@software{cwanglab_cli_council_2026,
  author       = {{cwanglab}},
  title        = {{Cli-Council: Ban-Safe, Zero-API Multi-CLI Orchestration over tmux}},
  version      = {0.17.4},
  year         = {2026},
  url          = {https://github.com/cwanglab/cli-council},
  note         = {Website: https://cwanglab.github.io},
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
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Active engineering priorities (incl. `--from-step` branching & one-click continuation) |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) · [`SECURITY.md`](SECURITY.md) | Local dev workflow, attribution guard policy, and private vulnerability disclosure |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history from `0.10` through `0.17.4` |
| [`PROVENANCE.md`](PROVENANCE.md) | Cryptographic release hashes, RFC 3161 `.tsr`, OpenTimestamps `.ots`, SWHID, and Zenodo DOI |
| [`NOTICE`](NOTICE) · [`CITATION.cff`](CITATION.cff) · [`LICENSE`](LICENSE) | Attribution, CMI notice, academic citation metadata, and `MITNC-1.1` license |

---

<p align="center">
  <sub>Built by <a href="https://cwanglab.github.io"><strong>cwanglab</strong></a> · Stance &amp; interpretation represent solely cwanglab · MITNC-1.1 · Zero Client Telemetry</sub>
</p>
