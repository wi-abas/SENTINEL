"""`--log-file`: one JSON line per tool call, never arguments or output."""

import json
import stat
from pathlib import Path

import pytest
from warden.client import Answer
from warden.models import Decision

from sentinel.cli import main
from sentinel.gate import Gate
from sentinel.runlog import RunLog
from tests.helpers import ALLOW, DENY, FakeModel, FakeWarden, Recorder, message, text, tool_use

HASH = "ab" * 32


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_each_call_is_logged_without_arguments_or_output(tmp_path: Path) -> None:
    log = RunLog(tmp_path / "run.jsonl")
    allow = Answer(Decision.ALLOW, "ok", action_hash=HASH)
    gate = Gate(FakeWarden(allow, DENY), record=log.write)
    gate.run("read_file", {"path": "secret-name.txt"}, Recorder("SECRET OUTPUT"))
    gate.run("write_file", {"path": "x", "content": "SECRET CONTENT"}, Recorder())
    gate.run("read_file", ["not", "an", "object"], Recorder())
    first, second, third = lines(tmp_path / "run.jsonl")
    assert first["tool"] == "read_file" and first["decision"] == "allow"
    assert first["ran"] is True and first["error"] is False and first["action_hash"] == HASH
    assert second["decision"] == "deny" and second["ran"] is False
    assert third["decision"] == "not_asked" and third["action_hash"] is None
    assert set(first) == {"time", "tool", "decision", "ran", "error", "dry_run", "action_hash"}
    raw = (tmp_path / "run.jsonl").read_text()
    assert "SECRET" not in raw and "secret-name" not in raw


def test_a_failed_check_is_logged_as_error(tmp_path: Path) -> None:
    def explode(tool: str, arguments: object) -> None:
        raise RuntimeError("boom")

    log = RunLog(tmp_path / "run.jsonl")
    Gate(FakeWarden(ALLOW, on_ask=explode), record=log.write).run("read_file", {}, Recorder())
    assert lines(tmp_path / "run.jsonl")[0]["decision"] == "error"


def test_log_file_is_private_and_appended(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    path.write_text('{"old": true}\n')
    path.chmod(0o600)
    log = RunLog(path, dry_run=True)
    Gate(FakeWarden(ALLOW), dry_run=True, record=log.write).run("list_dir", {}, Recorder())
    old, new = lines(path)
    assert old == {"old": True} and new["dry_run"] is True and new["ran"] is False
    fresh = RunLog(tmp_path / "new.jsonl")
    assert stat.S_IMODE(fresh.path.stat().st_mode) == 0o600


def test_cli_writes_the_log(tmp_path: Path) -> None:
    model = FakeModel(
        message(tool_use("list_dir", {}), stop_reason="tool_use"), message(text("done"))
    )
    env = {"ANTHROPIC_API_KEY": "k", "WARDEN_AGENT_TOKEN": "t"}
    log = tmp_path / "run.jsonl"
    args = ["x", "--workspace", str(tmp_path / "w"), "--warden-url", "http://127.0.0.1:9"]
    assert main([*args, "--log-file", str(log)], env=env, create=model) == 0
    [entry] = lines(log)
    assert entry["tool"] == "list_dir" and entry["ran"] is False  # nothing listens on :9


def test_cli_refuses_an_unwritable_log(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"ANTHROPIC_API_KEY": "k", "WARDEN_AGENT_TOKEN": "t"}
    bad = str(tmp_path / "no-such-dir" / "run.jsonl")
    args = ["x", "--workspace", str(tmp_path / "w"), "--log-file", bad]
    assert main(args, env=env, create=FakeModel()) == 2
    assert "can't write the log file" in capsys.readouterr().err
