"""Mutation check: break each security rule on purpose and make sure a test notices.

    uv run python scripts/mutation_check.py          # all mutants (a few minutes)
    uv run python scripts/mutation_check.py gate     # only mutants whose name contains "gate"

A test suite can pass and still not test anything. Here every entry below is a small,
deliberate bug in a security check (e.g. "run the tool whatever Warden said"). For each one
the script edits the source, runs the tests, and puts the original back. A mutant that
survives (all tests still pass) means a security rule has no test that guards it: the
script then exits with 1.

It never edits your files: the project is copied to a temporary folder and only the copy
is broken (the copy's src/ comes first on the import path). A mutant that makes the tests
hang counts as caught (the suite didn't pass) after TIMEOUT seconds.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT = 180
SKIP = shutil.ignore_patterns(
    ".git", ".venv", "vendor", "__pycache__", ".*_cache", ".hypothesis", ".coverage"
)


@dataclass(frozen=True)
class Mutant:
    name: str
    file: str
    original: str
    broken: str


MUTANTS = [
    Mutant(
        "gate: run on any decision",
        "gate.py",
        "if answer.decision is not Decision.ALLOW:",
        "if False:",
    ),
    Mutant(
        "gate: no frozen copy (run the caller's object)",
        "gate.py",
        "            frozen = freeze(arguments)\n",
        "            frozen = arguments  # type: ignore[assignment]\n",
    ),
    Mutant(
        "gate: never wait for a human (treat pending as final)",
        "gate.py",
        "        or answer.retry_after is not None",
        "        and answer.retry_after is not None",
    ),
    Mutant(
        "gate: approval timeout ignored",
        "gate.py",
        "            if left <= 0:",
        "            if left < -1e9:",
    ),
    Mutant(
        "gate: print the arguments in the approval prompt",
        "gate.py",
        'f"\\n⏳ {tool} needs a human',
        'f"\\n⏳ {tool} {frozen} needs a human',
    ),
    Mutant(
        "gate: log the arguments",
        "gate.py",
        'log.info("tool=%s decision=%s", tool, answer.decision.value)',
        'log.info("tool=%s decision=%s %s", tool, answer.decision.value, arguments)',
    ),
    Mutant(
        "tools: follow symlinks in the path walk",
        "tools.py",
        "            if stat.S_ISLNK(mode):",
        "            if False:",
    ),
    Mutant(
        "tools: allow '..'",
        "tools.py",
        '        if ".." in parts:',
        "        if False:",
    ),
    Mutant(
        "tools: allow absolute paths",
        "tools.py",
        'if relative.is_absolute() or "\\\\" in str(relative):',
        'if "\\\\" in str(relative):',
    ),
    Mutant(
        "tools: allow hard links",
        "tools.py",
        "    if info.st_nlink != 1:",
        "    if False:",
    ),
    Mutant(
        "tools: final open follows symlinks (read)",
        "tools.py",
        "os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK",
        "os.O_RDONLY | os.O_NONBLOCK",
    ),
    Mutant(
        "tools: commands inherit the whole environment",
        "tools.py",
        "env = {k: os.environ[k] for k in keys if k in os.environ}",
        "env = dict(os.environ)",
    ),
    Mutant(
        "tools: no output cap",
        "tools.py",
        "                room = self.limit - len(self.kept)",
        "                room = len(chunk)",
    ),
    Mutant(
        "tools: background children survive",
        "tools.py",
        "        # running (or keep the output pipe open).\n        _kill_group(process.pid)\n",
        "        # running (or keep the output pipe open).\n",
    ),
    Mutant(
        "sandbox: network on",
        "sandbox.py",
        '"--network", "none",',
        '"--network", "bridge",',
    ),
    Mutant(
        "sandbox: container not killed on timeout",
        "tools.py",
        "                self.sandbox.kill(container, env)",
        "                pass",
    ),
    Mutant(
        "redact: secrets pass through",
        "redact.py",
        '            text = text.replace(secret, "[redacted]")',
        "            pass",
    ),
    Mutant(
        "tools: show binary files",
        "tools.py",
        '        if b"\\x00" in data:',
        "        if False:",
    ),
    Mutant(
        "tools: no total write limit",
        "tools.py",
        "        if self.bytes_written + len(data) > MAX_TOTAL_WRITE_BYTES:",
        "        if False:",
    ),
    Mutant(
        "agent: tools not offered can still be called",
        "agent.py",
        "if offer is None or n in offer}",
        "if True}",
    ),
    Mutant(
        "gate: dry run runs the tool",
        "gate.py",
        "        if self.dry_run:\n            return Outcome(",
        "        if False:\n            return Outcome(",
    ),
    Mutant(
        "cli: print raw escape sequences from the model",
        "cli.py",
        "            print(terminal_safe(session.ask(task)), flush=True)",
        "            print(session.ask(task), flush=True)",
    ),
    Mutant(
        "cli: start without secrets",
        "cli.py",
        "    if missing:",
        "    if False:",
    ),
    Mutant(
        "agent: run a cut-off tool call",
        "agent.py",
        '            if response.stop_reason == "max_tokens":',
        "            if False:",
    ),
]


def run_tests(copy: Path) -> str:
    """'passed', 'failed' or 'hung' for the whole suite, run in `copy`."""
    env = {**os.environ, "PYTHONPATH": str(copy / "src")}
    try:
        result = subprocess.run(  # noqa: S603 (fixed argv)
            [sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", "--no-cov"],
            cwd=copy,
            env=env,
            capture_output=True,
            check=False,
            timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return "hung"
    return "passed" if result.returncode == 0 else "failed"


def main(selected: str = "") -> int:
    mutants = [m for m in MUTANTS if selected in m.name]
    survivors: list[str] = []
    with tempfile.TemporaryDirectory(prefix="sentinel-mutants-") as tmp:
        copy = Path(tmp) / "project"
        shutil.copytree(ROOT, copy, ignore=SKIP)
        probe = subprocess.run(  # noqa: S603 (fixed argv)
            [sys.executable, "-c", "import sentinel; print(sentinel.__file__)"],
            cwd=copy,
            env={**os.environ, "PYTHONPATH": str(copy / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        if not probe.stdout.strip().startswith(str(copy)):
            print("The tests would import the real sentinel, not the copy: stopping.")
            return 2
        if run_tests(copy) != "passed":
            print("The unmodified copy doesn't pass its tests: fix that first.")
            return 2
        for number, mutant in enumerate(mutants, 1):
            path = copy / "src" / "sentinel" / mutant.file
            source = path.read_text()
            if source.count(mutant.original) != 1:
                print(f"[{number}/{len(mutants)}] ?? {mutant.name}: code not found (update me)")
                survivors.append(mutant.name)
                continue
            path.write_text(source.replace(mutant.original, mutant.broken))
            try:
                outcome = run_tests(copy)
            finally:
                path.write_text(source)
            label = {"failed": "caught  ", "hung": "caught (tests hung)"}.get(outcome, "SURVIVED")
            print(f"[{number}/{len(mutants)}] {label} {mutant.name}", flush=True)
            if outcome == "passed":
                survivors.append(mutant.name)
    print(f"\n{len(mutants) - len(survivors)}/{len(mutants)} mutants caught.")
    for name in survivors:
        print(f"  not caught: {name}")
    return 1 if survivors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
