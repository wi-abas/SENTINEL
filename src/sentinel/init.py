"""`sentinel --init`: set up a project folder for SENTINEL.

Copies the starter policy and its `warden test` cases into ./policies/ and creates the
workspace folder. Never overwrites a file: if one exists, it is left alone and reported.
"""

from collections.abc import Callable
from importlib import resources
from pathlib import Path

POLICY_FILES = ("sentinel.json", "sentinel-tests.json")


def init(target: Path, workspace: Path, *, say: Callable[[str], None] = print) -> int:
    policies = target / "policies"
    policies.mkdir(parents=True, exist_ok=True)
    source = resources.files("sentinel") / "policies"
    for name in POLICY_FILES:
        destination = policies / name
        if destination.exists():
            say(f"- {destination} already exists, left as it is")
            continue
        destination.write_text(source.joinpath(name).read_text(encoding="utf-8"))
        say(f"+ {destination}")
    workspace.mkdir(parents=True, exist_ok=True)
    say(f"+ {workspace}/ (the only folder the agent may use)")
    say(
        "\nNext:\n"
        "  1. uv run warden check policies/sentinel.json --strict\n"
        "  2. uv run warden test policies/sentinel-tests.json\n"
        "  3. uv run warden agent add sentinel --agents warden-agents.json   # prints a token\n"
        "  4. WARDEN_ADMIN_KEY=$(openssl rand -hex 32) uv run warden serve "
        "--policy policies/sentinel.json --agents warden-agents.json\n"
        "  5. export ANTHROPIC_API_KEY=... WARDEN_AGENT_TOKEN=...  then: uv run sentinel --doctor"
    )
    return 0
