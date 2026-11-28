"""A real `warden serve` for tests: started on a free 127.0.0.1 port with a temporary
agents file and audit database (the `warden` fixture is in conftest.py)."""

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


def start_warden(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveWarden]:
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
