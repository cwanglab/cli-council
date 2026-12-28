# Security policy

The supported release series is **0.17.x**. Include the exact version from
`bin/council --version` or the affected commit in your report.

## Report a vulnerability privately

[Open a private GitHub Security Advisory](https://github.com/cwanglab/cli-council/security/advisories/new).
Do not open a public issue, discussion or pull request for a vulnerability.
If the form is unavailable, request a private reporting channel without
disclosing the vulnerability.

Describe the impact, who can trigger it and what access they need. Include
the OS, Python and tmux versions, the affected route or command and minimal
reproduction steps using a disposable workspace and synthetic data. Remove
credentials, private paths, session identifiers and real terminal output.

## What a local session can access

- **WebUI and Studio** bind only to `127.0.0.1`. Both share a backend that
  can edit templates, start commands and type into live terminals. There is
  no application login. Use a trusted single-user machine and keep the
  service off public networks.
- **DNS rebinding protection** checks the HTTP `Host` header before routing
  requests. IP literals, `localhost` and its subdomains are accepted. Other
  DNS names receive HTTP 403 unless explicitly listed in
  `COUNCIL_ALLOWED_HOSTS` (comma-separated trusted names). This opt-in
  changes the accepted hostnames only. A proxy must enforce its own access
  controls and sanitize forwarding headers.
- **tmux and files** run with the local user's permissions. A separate tmux
  socket and per-workspace run locks do not sandbox commands. Review templates,
  role permissions and custom commands before starting them. Treat pane logs,
  reports and `.council/runs/` as private.
- **Credentials and telemetry** stay outside the orchestrator. Cli-Council
  stores no API keys, calls no model APIs directly and sends no client telemetry.
  Vendor CLIs manage their own login, credentials and network traffic. Local
  discovery can read CLI defaults and run commands. Never paste secrets into
  prompts, templates or terminal logs.
