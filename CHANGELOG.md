# Changelog

## 0.1.0 (unreleased)

First version.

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
- Tests: unit, property-based (Hypothesis) path confinement, and integration tests against
  a real `warden serve`. Coverage gate 95% (currently 100%).
