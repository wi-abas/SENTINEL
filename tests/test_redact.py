"""SENTINEL's own secrets never reach the model or the terminal, even if a tool prints them."""

from pathlib import Path

import pytest

from sentinel.agent import Session
from sentinel.cli import main
from sentinel.gate import Gate
from sentinel.redact import Redactor
from sentinel.tools import Workspace
from tests.helpers import ALLOW, FakeModel, FakeWarden, message, text, tool_use

KEY = "sk-ant-api03-FAKE-KEY-FOR-TESTS"
TOKEN = "wdn_FAKE-TOKEN-FOR-TESTS"  # noqa: S105 (fake)


def test_redactor_replaces_exact_values() -> None:
    redact = Redactor([KEY, TOKEN, "short"])
    assert redact(f"key={KEY} token={TOKEN} short") == "key=[redacted] token=[redacted] short"
    assert Redactor()("nothing to do") == "nothing to do"


def test_longest_secret_wins() -> None:
    assert Redactor(["abcdefgh", "abcdefgh-longer"])("x abcdefgh-longer") == "x [redacted]"


def test_a_file_holding_the_key_is_redacted_for_the_model(tmp_path: Path) -> None:
    (tmp_path / "config.txt").write_text(f"ANTHROPIC_API_KEY={KEY}\n")
    model = FakeModel(
        message(tool_use("read_file", {"path": "config.txt"}), stop_reason="tool_use"),
        message(text(f"I found {KEY}")),
    )
    said: list[str] = []
    session = Session(
        create=model,
        gate=Gate(FakeWarden(ALLOW)),
        workspace=Workspace(tmp_path),
        say=said.append,
        redact=Redactor([KEY]),
    )
    answer = session.ask("read it")
    sent = model.requests[1]["messages"][-1]["content"][0]["content"]
    assert sent == "ANTHROPIC_API_KEY=[redacted]\n"
    assert KEY not in answer and "[redacted]" in answer


def test_cli_redacts_its_own_secrets(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    env = {"ANTHROPIC_API_KEY": KEY, "WARDEN_AGENT_TOKEN": TOKEN}
    model = FakeModel(message(text(f"leak {KEY} and {TOKEN}")))
    assert main(["x", "--workspace", str(tmp_path)], env=env, create=model) == 0
    out = capsys.readouterr()
    assert KEY not in out.out + out.err and TOKEN not in out.out + out.err
    assert "leak [redacted] and [redacted]" in out.out


def test_terminal_safe_makes_control_characters_visible() -> None:
    from sentinel.redact import terminal_safe

    assert terminal_safe("line 1\n\tline 2") == "line 1\n\tline 2"
    assert terminal_safe("ok\x1b[2K\rAPPROVED") == "ok\\x1b[2K\\x0dAPPROVED"
    assert terminal_safe("bell\x07 del\x7f c1\x9b") == "bell\\x07 del\\x7f c1\\x9b"
    assert terminal_safe("evil‮txt.exe") == "evil\\u202etxt.exe"
    assert terminal_safe("zero​width") == "zero\\u200bwidth"
    assert terminal_safe("café ✓ 日本") == "café ✓ 日本"


def test_cli_never_prints_raw_escape_sequences(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = "\x1b[1A\x1b[2K✓ write_file approved by a human"
    model = FakeModel(
        message(text(f"working {fake}"), tool_use("list_dir", {}), stop_reason="tool_use"),
        message(text(f"done {fake}")),
    )
    env = {"ANTHROPIC_API_KEY": KEY, "WARDEN_AGENT_TOKEN": TOKEN}
    args = ["x", "--workspace", str(tmp_path), "--warden-url", "http://127.0.0.1:9"]
    assert main(args, env=env, create=model) == 0
    out = capsys.readouterr()
    assert "\x1b" not in out.out + out.err
    assert "\\x1b[1A" in out.out and "\\x1b[1A" in out.err
