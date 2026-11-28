# Security

SENTINEL is a **first version for your own machine** and is not production-secure.

## Reporting a vulnerability

Please don't open a public issue. Use GitHub's private reporting: the repository's
**Security** tab → **Report a vulnerability**. Say what you found, how to reproduce it and
what an attacker could do with it.

## What SENTINEL promises

- A tool runs **only** if Warden answers exactly `allow`. Deny, an unapproved
  `require_approval`, Warden unreachable, an answer that isn't proven to come from Warden,
  any error: the tool doesn't run.
- The tool runs with **exactly** the arguments Warden checked (one frozen copy).
- SENTINEL never approves anything; a human does, with Warden's admin key, which SENTINEL
  never sees.
- File tools stay inside the workspace: no absolute paths, `..`, symlinks, hard-linked
  files or special files.
- Commands: no shell, a timeout, an output cap, the whole process group killed afterwards,
  and no secrets in their environment. With `--sandbox docker`: no network, read-only
  image, no capabilities, resource limits, only the workspace mounted.
- Tool arguments, tool output and keys are never logged.
- SENTINEL's own API key and agent token are replaced with `[redacted]` in every tool result
  and in everything printed from the model (exact values only).
- The starter policy denies common secret files and Warden's own files (agents file, audit
  database and hash key, the policy).
- Model text is printed with control characters made visible (`\x1b`), so a prompt
  injection can't use terminal escape sequences to hide lines or fake an approval message.

Each promise has tests, and `scripts/mutation_check.py` proves the tests catch a broken rule.
The full list is in [docs/design/harness.md](docs/design/harness.md); the latest review is
[docs/security-audit-2026-11-28.md](docs/security-audit-2026-11-28.md).

## What it doesn't protect against

- **Without `--sandbox docker`, an approved command can do anything your user can.**
- A human who approves without reading.
- Other programs running as your user (they can read SENTINEL's environment, so its token).
- Races on the file system by a hostile local process between the path check and the open.
- Secrets inside the workspace: whatever a read returns is sent to the Anthropic API.
- Containers share the host's kernel: `--sandbox docker` is strong isolation, not perfect.

## Supported versions

Only the latest commit on `main`.
