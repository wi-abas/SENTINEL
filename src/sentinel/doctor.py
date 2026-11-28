"""`sentinel --doctor`: is everything set up? Never calls the Anthropic API, never runs a tool.

It asks Warden one harmless question (`list_dir` with no arguments, which the starter policy
allows) to find out three things at once: is Warden running, did it prove it is Warden (so
the token is right), and is a policy loaded that knows SENTINEL's tools. The question is
recorded in Warden's audit log like any other.
"""

from collections.abc import Callable, Mapping
from pathlib import Path

from warden.client import NOT_PROVEN, ClientConfigError, WardenClient
from warden.models import Decision

from sentinel.sandbox import DockerSandbox

OK, BAD, WARN = "✓", "✗", "!"
# Warden's own files and common secrets: none of them belong in the agent's workspace.
RISKY_NAMES = ("warden-agents.json", ".env", "id_rsa", "id_ed25519", ".npmrc", ".netrc")
RISKY_SUFFIXES = (".hash-key", ".db", ".pem")
MAX_SCANNED = 20_000  # stop looking after this many entries (a huge workspace)


def risky_files(workspace: Path) -> list[str]:
    """Relative paths of risky files in the workspace (names only, never contents)."""
    found: list[str] = []
    for scanned, path in enumerate(workspace.rglob("*")):
        if scanned >= MAX_SCANNED or len(found) >= 10:
            break
        name = path.name.lower()
        if (
            name in RISKY_NAMES
            or name.endswith(RISKY_SUFFIXES)
            or (name == "policies" and path.is_dir())
        ):
            found.append(str(path.relative_to(workspace)))
    return sorted(found)


def doctor(
    env: Mapping[str, str],
    url: str,
    workspace: Path,
    *,
    sandbox: DockerSandbox | None = None,
    say: Callable[[str], None] = print,
) -> int:
    """Print one line per check; return 0 if nothing is broken, else 1."""
    broken = False

    def report(mark: str, line: str) -> None:
        nonlocal broken
        broken = broken or mark == BAD
        say(f"{mark} {line}")

    for name in ("ANTHROPIC_API_KEY", "WARDEN_AGENT_TOKEN"):
        if env.get(name):
            report(OK, f"{name} is set")
        else:
            report(BAD, f"{name} is not set (put it in the environment, never in a file)")

    if workspace.is_dir():
        report(OK, f"workspace {workspace} exists")
        risky = risky_files(workspace)
        if risky:
            report(
                WARN,
                "the workspace holds files the agent shouldn't see (the starter policy denies "
                f"them, but better keep them elsewhere): {', '.join(risky)}",
            )
    elif workspace.exists():
        report(BAD, f"workspace {workspace} is not a folder")
    else:
        report(WARN, f"workspace {workspace} doesn't exist yet (it is created on the first run)")

    if sandbox is not None:
        if sandbox.running():
            report(OK, f"Docker is running (commands will run in {sandbox.image})")
        else:
            report(BAD, "--sandbox docker, but Docker isn't installed or isn't running")

    token = env.get("WARDEN_AGENT_TOKEN")
    if not token:
        report(BAD, "Warden not checked: no agent token")
        return 1
    try:
        client = WardenClient(url, token=token)
    except ClientConfigError as exc:
        report(BAD, f"Warden URL: {exc}")
        return 1
    answer = client.evaluate("list_dir", {})
    if answer.unreachable:
        report(BAD, f"Warden isn't answering at {url}: start it with `warden serve --agents ...`")
    elif answer.reason.startswith(NOT_PROVEN):
        report(
            BAD,
            f"something answers at {url} but couldn't prove it is Warden: wrong token, "
            "a Warden started without this agent in --agents, or another program on the port",
        )
    elif answer.decision is Decision.ALLOW:
        report(OK, f"Warden at {url} proved its identity and allows list_dir (policy loaded)")
    else:
        report(
            WARN,
            f"Warden at {url} proved its identity but said {answer.decision.value} to list_dir "
            f"({answer.reason}): is policies/sentinel.json the policy it runs?",
        )
    return 1 if broken else 0
