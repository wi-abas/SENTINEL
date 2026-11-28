"""The `sentinel` command: read settings, refuse to start without the two secrets, run.

export ANTHROPIC_API_KEY=...        # never in a file
export WARDEN_AGENT_TOKEN=wdn_...   # from `warden agent add sentinel`
sentinel "summarise notes.txt into summary.md"
"""

import argparse
import logging
import os
import sys
from collections.abc import Callable, Mapping
from importlib import metadata
from pathlib import Path
from typing import Any

import anthropic
from anthropic.types.beta import BetaMessage
from warden.client import DEFAULT_URL, ClientConfigError, WardenClient

from sentinel.agent import DEFAULT_MODEL, MAX_TURNS, CreateMessage, RunStats, Session
from sentinel.doctor import doctor
from sentinel.gate import APPROVAL_TIMEOUT, Gate
from sentinel.init import init
from sentinel.redact import Redactor, terminal_safe
from sentinel.runlog import RunLog
from sentinel.sandbox import DEFAULT_IMAGE, DockerSandbox
from sentinel.tools import COMMAND_TIMEOUT, TOOL_SCHEMAS, Workspace

REQUIRED_ENV = ("ANTHROPIC_API_KEY", "WARDEN_AGENT_TOKEN")


def _version() -> str:
    try:
        return metadata.version("sentinel")
    except metadata.PackageNotFoundError:  # pragma: no cover (running from a plain checkout)
        return "unknown"


def _tool_list(value: str) -> list[str]:
    names = [n.strip() for n in value.split(",") if n.strip()]
    known = [t["name"] for t in TOOL_SCHEMAS]
    unknown = [n for n in names if n not in known]
    if unknown or not names:
        raise argparse.ArgumentTypeError(f"choose from {', '.join(known)}")
    return names


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sentinel",
        description="Run an AI agent whose every tool call is checked by Warden.",
    )
    parser.add_argument("task", nargs="?", help="what the agent should do")
    parser.add_argument(
        "--init",
        action="store_true",
        help="write the starter policy into ./policies/ and create the workspace folder",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="check the setup (secrets, workspace, Warden) without calling the model",
    )
    parser.add_argument(
        "--workspace",
        default="workspace",
        help="the only folder the agent may use (default ./workspace, created if missing)",
    )
    parser.add_argument("--warden-url", help=f"Warden's URL (default WARDEN_URL or {DEFAULT_URL})")
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"default {DEFAULT_MODEL}")
    parser.add_argument(
        "--approval-timeout",
        type=float,
        default=APPROVAL_TIMEOUT,
        help=f"seconds to wait for a human approval (default {APPROVAL_TIMEOUT:g})",
    )
    parser.add_argument("--max-turns", type=int, default=MAX_TURNS)
    parser.add_argument(
        "--command-timeout",
        type=float,
        default=COMMAND_TIMEOUT,
        help=f"seconds before run_command is killed (default {COMMAND_TIMEOUT:g})",
    )
    parser.add_argument("--version", action="version", version=f"sentinel {_version()}")
    parser.add_argument(
        "--token-budget",
        type=int,
        help="stop once this many tokens (in + out) were used (checked between model calls)",
    )
    parser.add_argument(
        "--tools",
        type=_tool_list,
        default=None,
        help="comma-separated tools to offer the model, e.g. read_file,list_dir (default: all)",
    )
    parser.add_argument(
        "--chat",
        action="store_true",
        help="after the task, keep asking for follow-up tasks in the same conversation",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="ask Warden about every tool call but run none (no approval waits)",
    )
    parser.add_argument(
        "--sandbox",
        choices=["none", "docker"],
        default="none",
        help="where approved commands run: directly (none, default) or in a docker container",
    )
    parser.add_argument(
        "--sandbox-image",
        default=DEFAULT_IMAGE,
        help=f"container image for --sandbox docker (default {DEFAULT_IMAGE})",
    )
    parser.add_argument(
        "--log-file",
        help="append one JSON line per tool call (tool, decision, ran; never arguments)",
    )
    parser.add_argument("--verbose", action="store_true", help="log each Warden decision")
    return parser


def _sandbox(args: argparse.Namespace) -> DockerSandbox | None:
    return DockerSandbox(image=args.sandbox_image) if args.sandbox == "docker" else None


def _anthropic_create(api_key: str) -> CreateMessage:
    """Streams each request (no HTTP timeout on long replies) and returns the final message.

    Not `eager_input_streaming`: with it the API stops validating tool inputs against their
    schemas, and that check is worth keeping in a security harness."""
    client = anthropic.Anthropic(api_key=api_key)

    def create(**request: Any) -> BetaMessage:
        with client.beta.messages.stream(**request) as stream:
            return stream.get_final_message()

    return create


def _next_task(ask: Callable[[str], str]) -> str | None:
    """The next follow-up task, or None to stop (empty line, `exit`, or end of input)."""
    try:
        line = ask("\nyou> ").strip()
    except EOFError:
        return None
    return None if line in {"", "exit", "quit"} else line


def main(
    argv: list[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    create: CreateMessage | None = None,
    ask: Callable[[str], str] = input,
) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    env = os.environ if env is None else env
    url = args.warden_url or env.get("WARDEN_URL") or DEFAULT_URL
    if args.init:
        return init(Path.cwd(), Path(args.workspace))
    if args.doctor:
        return doctor(env, url, Path(args.workspace), sandbox=_sandbox(args))
    if not args.task:
        parser.error('give a task, e.g. sentinel "summarise notes.txt" (or --doctor)')
    missing = [name for name in REQUIRED_ENV if not env.get(name)]
    if missing:
        print(
            f"sentinel: not starting: set {' and '.join(missing)} in the environment "
            "(never in a file). WARDEN_AGENT_TOKEN comes from `warden agent add sentinel`.",
            file=sys.stderr,
        )
        return 2
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="sentinel: %(message)s",
        stream=sys.stderr,
    )
    try:
        warden = WardenClient(url, token=env["WARDEN_AGENT_TOKEN"])
    except ClientConfigError as exc:
        print(f"sentinel: {exc}", file=sys.stderr)
        return 2
    root = Path(args.workspace)
    try:
        root.mkdir(exist_ok=True)
        workspace = Workspace(root, sandbox=_sandbox(args), command_timeout=args.command_timeout)
    except (OSError, ValueError):
        print(f"sentinel: the workspace {root} must be a folder", file=sys.stderr)
        return 2

    def say(text: str) -> None:  # everything printed may contain model text: make it inert
        print(terminal_safe(text), file=sys.stderr, flush=True)

    try:
        run_log = RunLog(Path(args.log_file), dry_run=args.dry_run) if args.log_file else None
    except OSError as exc:
        print(f"sentinel: can't write the log file ({exc.strerror})", file=sys.stderr)
        return 2
    gate = Gate(
        warden,
        approval_timeout=args.approval_timeout,
        notify=say,
        dry_run=args.dry_run,
        record=run_log.write if run_log else None,
    )
    if args.dry_run:
        say("sentinel: dry run: Warden is asked about every tool call, nothing is run")
    stats = RunStats()
    session = Session(
        create=create or _anthropic_create(env["ANTHROPIC_API_KEY"]),
        gate=gate,
        workspace=workspace,
        model=args.model,
        max_turns=args.max_turns,
        token_budget=args.token_budget,
        stats=stats,
        say=say,
        redact=Redactor(env[name] for name in REQUIRED_ENV),
        offer=args.tools,
    )
    task: str | None = args.task
    try:
        while task:
            print(terminal_safe(session.ask(task)), flush=True)
            if not args.chat or session.closed:
                break
            task = _next_task(ask)
    except KeyboardInterrupt:
        print("sentinel: stopped", file=sys.stderr)
        return 130
    except anthropic.APIError as exc:  # the class name only: no request content
        print(f"sentinel: the Anthropic API call failed ({type(exc).__name__})", file=sys.stderr)
        return 1
    say(f"sentinel: {stats.summary()}")
    return 0
