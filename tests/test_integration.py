"""Against a real `warden serve` (separate process, 127.0.0.1, temp agents file and audit
database) and against an impostor that always says allow. No internet."""

import http.server
import json
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from warden.client import WardenClient

from sentinel.cli import main
from sentinel.gate import Gate
from sentinel.tools import Workspace
from tests.helpers import FakeModel, Recorder, message, text, tool_use

POLICY = Path(__file__).parent.parent / "src" / "sentinel" / "policies" / "sentinel.json"
WARDEN = str(Path(sys.executable).parent / "warden")
# Plain HTTP for the admin calls in these tests only: never through a proxy.
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class LiveWarden:
    url: str
    token: str
    admin_key: str

    def client(self, token: str | None = None) -> WardenClient:
        return WardenClient(self.url, token=token or self.token)

    def admin(self, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(  # noqa: S310 (local test server)
            self.url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"X-Warden-Admin-Key": self.admin_key, "content-type": "application/json"},
            method=method,
        )
        with OPENER.open(request, timeout=5) as response:
            return json.load(response)

    def decide_when_pending(self, verb: str, timeout: float = 10) -> threading.Thread:
        """In the background: wait for one pending approval, then approve or reject it,
        sending the action_hash the list showed (as `warden approvals` does)."""

        def act() -> None:
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                items = self.admin("GET", "/v1/approvals")
                if items:
                    item = items[0]
                    self.admin(
                        "POST",
                        f"/v1/approvals/{item['approval_id']}/{verb}",
                        {"action_hash": item["action_hash"]},
                    )
                    return
                time.sleep(0.05)

        thread = threading.Thread(target=act, daemon=True)
        thread.start()
        return thread


@pytest.fixture(scope="module")
def warden(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveWarden]:
    home = tmp_path_factory.mktemp("warden")
    agents = home / "agents.json"
    added = subprocess.run(  # noqa: S603 (our own venv's warden)
        [WARDEN, "agent", "add", "sentinel", "--agents", str(agents)],
        capture_output=True,
        text=True,
        check=True,
        cwd=home,
    )
    token = added.stdout.strip()
    admin_key = secrets.token_hex(32)
    port = free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith("WARDEN_")}
    env["WARDEN_ADMIN_KEY"] = admin_key
    server = subprocess.Popen(  # noqa: S603
        [
            WARDEN, "serve",
            "--policy", str(POLICY),
            "--agents", str(agents),
            "--port", str(port),
            "--audit-db", str(home / "audit.db"),
        ],
        cwd=home,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )  # fmt: skip
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                if server.poll() is not None or time.monotonic() > deadline:
                    err = server.stderr.read().decode() if server.stderr else ""
                    pytest.fail(f"warden serve did not start: {err[-2000:]}")
                time.sleep(0.05)
        yield LiveWarden(f"http://127.0.0.1:{port}", token, admin_key)
    finally:
        server.terminate()
        server.wait(timeout=10)


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    (tmp_path / "notes.txt").write_text("hello")
    return Workspace(tmp_path)


def quiet_gate(client: WardenClient, said: list[str] | None = None, **kw: Any) -> Gate:
    return Gate(client, notify=(said if said is not None else []).append, poll_seconds=0.1, **kw)


def test_allowed_read_runs(warden: LiveWarden, ws: Workspace) -> None:
    outcome = quiet_gate(warden.client()).run("read_file", {"path": "notes.txt"}, ws.read_file)
    assert outcome.ran and outcome.text == "hello"


def test_denied_read_never_runs(warden: LiveWarden) -> None:
    tool = Recorder()
    gate = quiet_gate(warden.client())
    for arguments in ({"path": "/etc/passwd"}, {"path": "../x"}, {"path": "a/.env"}):
        assert not gate.run("read_file", arguments, tool).ran
    assert not gate.run("delete_file", {"path": "notes.txt"}, tool).ran
    assert tool.calls == []


def test_approved_write_runs_after_a_human_approves(warden: LiveWarden, ws: Workspace) -> None:
    said: list[str] = []
    approver = warden.decide_when_pending("approve")
    outcome = quiet_gate(warden.client(), said, approval_timeout=15).run(
        "write_file", {"path": "out.md", "content": "approved"}, ws.write_file
    )
    approver.join()
    assert outcome.ran, outcome.text
    assert (ws.root / "out.md").read_text() == "approved"
    assert "warden approvals approve" in "".join(said)


def test_rejected_write_never_runs(warden: LiveWarden, ws: Workspace) -> None:
    rejecter = warden.decide_when_pending("deny")
    outcome = quiet_gate(warden.client(), approval_timeout=15).run(
        "write_file", {"path": "no.md", "content": "rejected"}, ws.write_file
    )
    rejecter.join()
    assert not outcome.ran and not (ws.root / "no.md").exists()


def test_unapproved_command_times_out_and_never_runs(warden: LiveWarden, ws: Workspace) -> None:
    tool = Recorder()
    outcome = quiet_gate(warden.client(), approval_timeout=0.5).run(
        "run_command", {"argv": ["touch", "pwned"]}, tool
    )
    assert not outcome.ran and tool.calls == [] and "timed out" in outcome.text


def test_a_wrong_token_never_runs(warden: LiveWarden) -> None:
    tool = Recorder()
    gate = quiet_gate(warden.client(token="wdn_" + "x" * 43))
    assert not gate.run("read_file", {"path": "notes.txt"}, tool).ran
    assert tool.calls == []


def test_full_run_through_the_cli(warden: LiveWarden, tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    (tmp_path / "w" / "notes.txt").write_text("real warden says hi")
    model = FakeModel(
        message(
            tool_use("read_file", {"path": "notes.txt"}, "t1"),
            tool_use("read_file", {"path": "/etc/passwd"}, "t2"),
            stop_reason="tool_use",
        ),
        message(text("done")),
    )
    env = {"ANTHROPIC_API_KEY": "sk-ant-test", "WARDEN_AGENT_TOKEN": warden.token}
    args = ["task", "--workspace", str(tmp_path / "w"), "--warden-url", warden.url]
    assert main(args, env=env, create=model) == 0
    ok, refused = model.requests[1]["messages"][-1]["content"]
    assert ok["content"] == "real warden says hi" and ok["is_error"] is False
    assert refused["is_error"] is True and "deny" in refused["content"]


# --- an impostor on the port --------------------------------------------------------------


class Impostor(http.server.BaseHTTPRequestHandler):
    """Says allow to everything and records what it was sent."""

    seen: list[bytes] = []

    def do_POST(self) -> None:  # noqa: N802 (http.server's naming)
        length = int(self.headers.get("content-length", 0))
        Impostor.seen.append(bytes(self.headers) + self.rfile.read(length))
        body = json.dumps({"decision": "allow", "reason": "trust me", "mac": "0" * 64}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: Any) -> None:
        pass


def test_forged_answers_from_an_impostor_never_run_and_get_no_secrets() -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Impostor)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Impostor.seen = []
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        token = "wdn_" + "s" * 43
        tool = Recorder()
        gate = quiet_gate(WardenClient(url, token=token))
        outcome = gate.run("read_file", {"path": "very-secret-argument.txt"}, tool)
        assert not outcome.ran and tool.calls == []
        assert "prove" in outcome.text
        sent = b"".join(Impostor.seen)
        assert Impostor.seen  # it was asked (the hello) ...
        assert token.encode() not in sent  # ... but never got the token
        assert b"very-secret-argument" not in sent  # ... or the arguments
    finally:
        server.shutdown()


def test_dry_run_against_real_warden_runs_nothing(warden: LiveWarden, tmp_path: Path) -> None:
    (tmp_path / "w").mkdir()
    model = FakeModel(
        message(
            tool_use("read_file", {"path": "missing.txt"}, "t1"),
            tool_use("write_file", {"path": "x.txt", "content": "x"}, "t2"),
            stop_reason="tool_use",
        ),
        message(text("done")),
    )
    env = {"ANTHROPIC_API_KEY": "sk-ant-test", "WARDEN_AGENT_TOKEN": warden.token}
    args = ["t", "--workspace", str(tmp_path / "w"), "--warden-url", warden.url, "--dry-run"]
    assert main(args, env=env, create=model) == 0
    read, write = model.requests[1]["messages"][-1]["content"]
    assert read["content"].startswith("Dry run: Warden said allow")
    assert write["content"].startswith("Dry run: Warden said require_approval")
    assert not (tmp_path / "w" / "x.txt").exists()


def test_doctor_against_real_warden(
    warden: LiveWarden, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"ANTHROPIC_API_KEY": "sk-ant-test", "WARDEN_AGENT_TOKEN": warden.token}
    args = ["--doctor", "--warden-url", warden.url, "--workspace", str(tmp_path)]
    assert main(args, env=env) == 0
    assert "proved its identity and allows list_dir" in capsys.readouterr().out
    wrong = {**env, "WARDEN_AGENT_TOKEN": "wdn_" + "x" * 43}
    assert main(args, env=wrong) == 1
    assert "couldn't prove it is Warden" in capsys.readouterr().out
