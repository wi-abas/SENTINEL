# SENTINEL

[![CI](https://github.com/wi-abas/SENTINEL/actions/workflows/ci.yml/badge.svg)](https://github.com/wi-abas/SENTINEL/actions/workflows/ci.yml)

A small AI agent harness that asks [Warden](https://github.com/wi-abas/agent-warden)
before **every** tool call, and runs a tool only if Warden answers exactly `allow`.

```
sentinel "summarise notes.txt into summary.md"
   → read_file   allowed by policy        → runs
   → write_file  needs a human            → you approve with `warden approvals approve ...`
   → anything Warden denies, or Warden down → doesn't run
```

> **Status: first version, for your own machine.** By default `run_command` is **not a
> sandbox**: an approved command runs as your user. Use `--sandbox docker` to run commands
> in a locked-down container instead. Read [docs/design/harness.md](docs/design/harness.md)
> for what SENTINEL protects against and what it doesn't.

New to this? Start with [docs/usage.md](docs/usage.md). Want to see it work first, without
an API key? After the clone and `uv sync` below, run `uv run python examples/demo.py`: a
scripted model against a real Warden, and you approve the write.

## Tools

| Tool | What it does | Starter policy |
|---|---|---|
| `read_file` | read a text file in the workspace | allow (not `.env` files, keys or credential files such as `id_rsa`, `*.pem`, `.npmrc`, `.aws`, `.ssh`; not absolute paths) |
| `list_dir` | list a folder in the workspace | allow |
| `write_file` | create or overwrite a file in the workspace | a human must approve |
| `run_command` | run a program (argv list, no shell, 30 s timeout) in the workspace | a human must approve |

The file tools only work inside the workspace folder (default `./workspace`) and refuse
`..`, absolute paths, symlinks, hard-linked files and named pipes, whatever Warden said.
Binary files aren't shown to the model, and one run can write at most 50 MB in total.

## Quickstart

You need [uv](https://docs.astral.sh/uv/) and Python 3.12+. Warden isn't on PyPI yet, so
SENTINEL uses its own pinned clone of it in `vendor/agent-warden` (git-ignored) as a path
dependency:

```sh
git clone https://github.com/wi-abas/agent-warden vendor/agent-warden
git -C vendor/agent-warden checkout --detach 4783fe5   # the commit SENTINEL was tested with
uv sync
uv run sentinel --init      # writes policies/sentinel.json (+ its tests) and workspace/

# 1. Create an agent token for SENTINEL (printed once; warden-agents.json is git-ignored)
uv run warden agent add sentinel --agents warden-agents.json

# 2. Terminal A: start Warden with SENTINEL's policy
WARDEN_ADMIN_KEY="$(openssl rand -hex 32)"; echo "admin key: $WARDEN_ADMIN_KEY"
WARDEN_ADMIN_KEY=$WARDEN_ADMIN_KEY uv run warden serve \
  --policy policies/sentinel.json --agents warden-agents.json

# 3. Terminal B: run the agent (keys only in the environment, never in a file)
export ANTHROPIC_API_KEY=sk-ant-...
export WARDEN_AGENT_TOKEN=wdn_...        # from step 1
echo "Buy milk. Call Sam." > workspace/notes.txt
uv run sentinel --doctor          # checks secrets, workspace, Warden (no model call, free)
uv run sentinel "Summarise notes.txt into summary.md"

# 4. Terminal C: when SENTINEL prints an approval id, review the full action and decide
export WARDEN_ADMIN_KEY=<the admin key from terminal A>
uv run warden approvals approve <approval id>      # shows the action, asks [y/N]
```

Options:

| Option | Meaning |
|---|---|
| `--workspace DIR` | the only folder the agent may use (default `./workspace`) |
| `--warden-url URL` | Warden's address (or `WARDEN_URL`; default `http://127.0.0.1:8000`) |
| `--model ID` | default `claude-opus-5-5` |
| `--approval-timeout SECONDS` | how long to wait for a human (default 300) |
| `--max-turns N` | model turns per task (default 30) |
| `--command-timeout SECONDS` | how long `run_command` may take before it is killed (default 30) |
| `--token-budget N` | stop once N tokens (in + out) were used; checked between model calls |
| `--tools a,b` | offer only these tools to the model, e.g. `--tools read_file,list_dir` for a read-only run. Others are refused as unknown |
| `--chat` | after the task, keep asking `you>` for follow-up tasks in the same conversation (empty line, `exit` or Ctrl-D ends it). `--token-budget` counts the whole session |
| `--dry-run` | ask Warden about every call, run nothing, never wait. Warden still records each question, and a `require_approval` call still creates a pending approval (it expires after 15 minutes; don't approve it unless you want that exact action to be allowed once) |
| `--sandbox docker` | run each approved command in a throwaway container: no network, read-only image, no Linux capabilities, process/memory/CPU limits, your uid, only the workspace mounted. Needs Docker running |
| `--sandbox-image IMAGE` | the image for `--sandbox docker` (default `python:3.12-slim`) |
| `--log-file FILE` | append one JSON line per tool call: time, tool, decision, whether it ran, and Warden's `action_hash` (to find the row in Warden's audit log). Never arguments or output. Mode 600 |
| `--doctor` | check the setup without calling the model |
| `--verbose` | log each decision: tool name and decision only, never arguments |

At the end SENTINEL prints a one-line summary on stderr: model turns, tool calls that ran
and that were refused, and tokens used (also how many came from the prompt cache).

Check the policy does what you expect:

```sh
uv run warden check policies/sentinel.json --strict
uv run warden test policies/sentinel-tests.json
```

## How it works

| File | Purpose |
|---|---|
| `src/sentinel/cli.py` | the `sentinel` command: settings, refuses to start without both secrets |
| `src/sentinel/agent.py` | the model loop: model proposes tool calls, results go back |
| `src/sentinel/gate.py` | the checkpoint: freeze arguments, ask Warden, wait for approval, run only on allow |
| `src/sentinel/doctor.py` | `sentinel --doctor`: setup checks, one harmless question to Warden |
| `src/sentinel/redact.py` | replaces SENTINEL's own key and token in tool results and printed text |
| `src/sentinel/runlog.py` | `--log-file`: one JSON line per tool call, no arguments |
| `src/sentinel/sandbox.py` | `--sandbox docker`: the locked-down `docker run` command |
| `src/sentinel/tools.py` | the four tools, confined to the workspace; bounded commands |
| `src/sentinel/policies/sentinel.json` | starter Warden policy (default deny); `sentinel --init` copies it to `./policies/` |
| `src/sentinel/policies/sentinel-tests.json` | `warden test` cases for it |
| `src/sentinel/init.py` | `sentinel --init` |
| `examples/demo.py` | the no-API-key demo (scripted model, real Warden, you approve) |
| `examples/policies/` | ready-made variants: `read-only.json`, `drafts.json` (each with tests) |
| `scripts/mutation_check.py` | breaks each security rule on purpose and checks a test notices |
| `docs/usage.md` | beginner's guide: the ideas, a first run, changing the policy, troubleshooting |
| `docs/design/harness.md` | design, threat model, what it doesn't cover |

## Development

```sh
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest --cov
```

Tests never use the network: the model is scripted. The integration tests start a real
`warden serve` on 127.0.0.1 with a temporary agents file and database. Property tests
(Hypothesis) throw thousands of generated paths at the workspace checks. Coverage gate: 95%.

```sh
uv run python scripts/mutation_check.py   # ~10 min: every deliberately broken rule must fail a test
```

CI runs the gate on Python 3.12, 3.13 and 3.14 for every push, and the mutation check weekly.

If you ever publish this: the name `sentinel` is almost certainly taken on PyPI; use an
install name like `sentinel-agent` and keep `sentinel` as the command.

## License

[PolyForm Noncommercial 1.0.0](LICENSE.md): free to use, change and share for any
noncommercial purpose (personal projects, research, education, hobby use, charities). Commercial
use needs a separate license from the author.
