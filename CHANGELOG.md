# Changelog

## 0.1.0 (unreleased)

First version.

- Licensed under PolyForm Noncommercial 1.0.0 (`LICENSE.md`).
- `sentinel "task"`: a model loop (`claude-opus-5-5`) whose every tool call is checked by
  Warden through its own client (identity proven, answers signed). Only an exact `allow`
  runs a tool, with the frozen arguments Warden checked.
- Approvals: the approval id and the `warden approvals approve` command are shown; SENTINEL
  waits (default 300 s) and re-asks. It never approves anything itself.
- Tools: `read_file`, `write_file`, `list_dir`, `run_command`, confined to one workspace
  (no absolute paths, `..`, symlinks, hard links, special files); commands without a
  shell, with a timeout, output cap and a clean environment.
- `--sandbox docker`: approved commands run in a locked-down throwaway container.
- `--dry-run`, `--chat`, `--token-budget`, `--log-file`, `--doctor`, `--init`.
- Prompt caching and a run summary (turns, tool calls, tokens).
- Starter policy (default deny) with `warden test` cases, both checked in the test suite.
- `examples/demo.py`: a scripted model against a real Warden; you approve the write.
- `--tools` (offer only some tools), `--command-timeout`, `--version`.
- Model text is printed terminal-safe (control characters, bidi overrides and zero-width
  characters made visible), so a prompt injection can't fake an approval message.
- SENTINEL's own API key and token are redacted from tool results and printed text.
- Starter policy also denies common secret files (SSH/GPG keys, `.pem`, `.npmrc`, `.netrc`,
  `.pypirc`, AWS and git credentials) and Warden's own files; `--doctor` warns about them.
- Binary files aren't shown to the model; at most 50 MB written per run.
- API requests are streamed (64k reply limit).
- `examples/policies/`: read-only and drafts variants with tests.
- Tests: unit, property-based (Hypothesis) path confinement, integration tests against a
  real `warden serve`, real-SDK tests against a fake streaming API, and an end-to-end test
  with a human approval. Coverage gate 95% (currently 100%).
- `scripts/mutation_check.py`: every security rule broken on purpose must fail a test
  (24/24); CI runs it weekly, plus a weekly dependency audit (pip-audit).
- `docs/usage.md` (beginner's guide) and `docs/security-audit-2026-11-28.md`.
