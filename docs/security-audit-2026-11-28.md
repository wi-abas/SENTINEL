# Security self-audit, 2026-11-28

A review of SENTINEL by the person (well, the agent) who built it, during the first night of
work. Self-audits miss things an outsider would find; treat this as a list of what was
checked, not as a guarantee.

## Scope

Everything in `src/sentinel/`, the starter policy, and how SENTINEL uses Warden (commit
`4783fe5` of `wi-abas/agent-warden`). Not in scope: Warden itself (it has its own audits), the
Anthropic API, Docker.

## How it was checked

- Reading every security check against the threat model in `docs/design/harness.md`.
- Tests for every rule, including a real `warden serve`, an impostor server, real approvals,
  and the real SDK against a fake streaming API.
- Property-based tests (Hypothesis): thousands of generated paths against the workspace
  checks.
- A mutation check (`scripts/mutation_check.py`): each security rule is broken on purpose in a
  temporary copy and the test suite must fail. 24 of 24 mutants are caught.

## Findings (all fixed tonight)

| # | Finding | Impact | Fix |
|---|---|---|---|
| 1 | A **hard link** in the workspace to a file outside it passed every path check (lstat sees an ordinary file), and `O_TRUNC` would have overwritten the outside file | write outside the workspace (needs a hard link to exist, e.g. from an approved command) | files with more than one link are refused; writes check before truncating |
| 2 | `read_file` on a **named pipe** blocked forever | the agent hangs | files are opened with `O_NONBLOCK`; anything not a regular file is refused |
| 3 | An approved command could leave **background processes** running (and holding the output pipe) | processes outlive the run | the whole process group is killed after every command |
| 4 | **Odd file names** (refused by the file system, or too long) crashed the tool instead of being refused | an unclear error; found by the property tests | a clean `ToolError` |
| 5 | The model's text was printed raw: **terminal escape sequences** from a prompt injection could hide lines or fake an "approved" message | misleading the human at the approval prompt | control characters, bidi overrides and zero-width characters are printed as visible escapes |
| 6 | SENTINEL's own **API key or token** could reach the model if a tool printed them | key sent to the API | exact values are redacted from tool results and printed text |
| 7 | With the workspace set to the project folder, the model could read **Warden's own files** (agents file keys imitate Warden; audit hash key) or ask to rewrite the policy | Warden impersonation, policy change after a careless approval | the starter policy denies them; `--doctor` warns |
| 8 | The secret-file rule matched `.ssh/` but not listing the folder `backup/.ssh` itself | listing a key folder | matches `.ssh`, `.aws`, `.gnupg` without the slash (found by a new policy test) |
| 9 | The system prompt named tools the model wasn't offered with `--tools` | confusing; calls refused as unknown | the prompt names only offered tools |

## Checked and fine

- Only an exact `allow` runs a tool (`answer.decision is Decision.ALLOW`); every exception in
  the check is a refusal; the error text (which could quote arguments) is never shown.
- The tool receives the frozen copy that Warden checked, never the model's object.
- Warden is reached only through its own client with the agent token: identity proof first,
  signed answers, no proxies, no redirects, local URLs only.
- SENTINEL never sees the admin key and never approves anything.
- Arguments and tool output never reach logs (`--verbose`, `--log-file`).
- Commands: no shell, minimal environment (no API key or token), timeout, output cap.
- `--sandbox docker`: argv after the image name can't add Docker options; tested.
- A reply cut off by the length limit never runs its tool call; with `--chat` the history
  stays valid.
- Streaming without `eager_input_streaming`, so the API still validates tool inputs.

## Still open (accepted for now)

- Without `--sandbox docker`, an approved command can do anything the user can.
- File-system races by a hostile local process between the path walk and the open.
- Secrets in the workspace other than SENTINEL's own key and token reach the model.
- Redaction only knows exact values (an encoded key gets through).
- Anyone who can read SENTINEL's environment has its token (same OS user).
- The real-Docker test and a real-model run haven't happened yet (no daemon, no key).
