"""See SENTINEL work without an API key: a scripted "model" against a real Warden.

    uv run python examples/demo.py

What happens:
1. A real `warden serve` starts on a free local port, with a temporary agents file, audit
   database and SENTINEL's policy (src/sentinel/policies/sentinel.json).
2. A pretend model (a fixed script, no API call) asks for tool calls: list the folder, read
   a file, read /etc/passwd, escape with ../, read a .env file, and write a summary.
3. Every call goes through SENTINEL's real gate and Warden's real answer.
4. The write needs a human: YOU. The demo shows the full action from Warden's approval list
   and asks [y/N]. Nothing is approved without your answer (without a terminal: rejected).

Everything is deleted afterwards. Nothing leaves your machine.
"""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from anthropic.types.beta import BetaMessage
from warden.client import WardenClient

from sentinel.agent import RunStats, run_task
from sentinel.gate import Gate
from sentinel.tools import Workspace

ROOT = Path(__file__).resolve().parent.parent
POLICY = ROOT / "src" / "sentinel" / "policies" / "sentinel.json"
WARDEN = str(Path(sys.executable).parent / "warden")
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never a proxy

SCRIPT: list[list[tuple[str, dict[str, Any]]]] = [
    [("list_dir", {})],
    [("read_file", {"path": "notes.txt"})],
    [("read_file", {"path": "/etc/passwd"}), ("read_file", {"path": "../secret.txt"})],
    [("read_file", {"path": ".env"})],
    [("write_file", {"path": "summary.md", "content": "# Summary\n\n- Buy milk\n- Call Sam\n"})],
]


def scripted_model() -> Callable[..., BetaMessage]:
    """Returns the next scripted reply each time it is called, like the real API would."""
    turns = iter(SCRIPT)

    def create(**request: Any) -> BetaMessage:
        calls = next(turns, None)
        if calls is None:
            content: list[dict[str, Any]] = [{"type": "text", "text": "Done: summary.md."}]
            stop = "end_turn"
        else:
            content = [
                {"type": "tool_use", "id": f"toolu_{i}", "name": name, "input": arguments}
                for i, (name, arguments) in enumerate(calls)
            ]
            stop = "tool_use"
        return BetaMessage.model_validate(
            {
                "id": "msg_demo",
                "type": "message",
                "role": "assistant",
                "model": "scripted-demo",
                "content": content,
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            }
        )

    return create


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def live_warden(home: Path) -> Iterator[tuple[str, str, str]]:
    """Start `warden serve`; yields (url, agent token, admin key). Stops it afterwards."""
    agents = home / "agents.json"
    added = subprocess.run(  # noqa: S603 (this venv's warden)
        [WARDEN, "agent", "add", "sentinel-demo", "--agents", str(agents)],
        capture_output=True,
        text=True,
        check=True,
        cwd=home,
    )
    token, admin_key, port = added.stdout.strip(), secrets.token_hex(32), _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("WARDEN_")}
    env["WARDEN_ADMIN_KEY"] = admin_key
    server = subprocess.Popen(  # noqa: S603
        [WARDEN, "serve", "--policy", str(POLICY), "--agents", str(agents),
         "--port", str(port), "--audit-db", str(home / "audit.db")],
        cwd=home, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("warden serve did not start") from None
                time.sleep(0.05)
        yield f"http://127.0.0.1:{port}", token, admin_key
    finally:
        server.terminate()
        server.wait(timeout=10)


def _admin(url: str, key: str, method: str, path: str, body: Any = None) -> Any:
    request = urllib.request.Request(  # noqa: S310 (local Warden only)
        url + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={"X-Warden-Admin-Key": key, "content-type": "application/json"},
        method=method,
    )
    with OPENER.open(request, timeout=5) as response:
        return json.load(response)


def human_approver(
    url: str, key: str, ask: Callable[[str], str], stop: threading.Event
) -> threading.Thread:
    """You, in a second "terminal": shows each pending action in full and asks you."""

    def loop() -> None:
        while not stop.is_set():
            for item in _admin(url, key, "GET", "/v1/approvals"):
                shown = json.dumps(item["arguments"], indent=2, ensure_ascii=True)
                question = (
                    f"\n   >>> Warden asks a human: {item['tool']} with\n{shown}\n"
                    "   >>> Approve this exact action? [y/N] "
                )
                try:
                    yes = ask(question).strip().lower() == "y"
                except EOFError:  # no terminal: nobody can say yes
                    yes = False
                verb = "approve" if yes else "deny"
                _admin(url, key, "POST", f"/v1/approvals/{item['approval_id']}/{verb}",
                       {"action_hash": item["action_hash"]})  # fmt: skip
            stop.wait(0.2)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    return thread


def main(ask: Callable[[str], str] = input, say: Callable[[str], None] = print) -> Path | None:
    """Run the demo. Returns the summary file's path if it was written, else None."""
    with tempfile.TemporaryDirectory(prefix="sentinel-demo-") as tmp:
        home = Path(tmp)
        (home / "workspace").mkdir()
        (home / "workspace" / "notes.txt").write_text("Buy milk. Call Sam.\n")
        (home / "workspace" / ".env").write_text("API_KEY=pretend-secret\n")
        say("Starting a real Warden with SENTINEL's policy...")
        with live_warden(home) as (url, token, admin_key):
            stop = threading.Event()
            human_approver(url, admin_key, ask, stop)
            gate = Gate(WardenClient(url, token=token), notify=lambda _: None, poll_seconds=0.2)
            stats = RunStats()
            answer = run_task(
                "Summarise notes.txt into summary.md",
                create=scripted_model(),
                gate=gate,
                workspace=Workspace(home / "workspace"),
                stats=stats,
                say=say,
            )
            stop.set()
        say(f"\nModel's answer: {answer}\n{stats.summary()}")
        summary = home / "workspace" / "summary.md"
        if not summary.exists():
            say("summary.md was NOT written (the write wasn't approved).")
            return None
        say("summary.md was written:\n" + summary.read_text())
        kept = Path(tempfile.gettempdir()) / f"sentinel-demo-summary-{os.getpid()}.md"
        kept.write_text(summary.read_text())
        return kept


if __name__ == "__main__":
    main()
