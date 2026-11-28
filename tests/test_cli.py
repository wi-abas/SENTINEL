"""The command: refuses to start without its secrets; fails closed without Warden."""

import socket
from pathlib import Path

import anthropic
import httpx2
import pytest

from sentinel.cli import main
from tests.helpers import FakeModel, message, text, tool_use

ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-SECRET", "WARDEN_AGENT_TOKEN": "wdn_test-SECRET"}


def free_port() -> int:
    """A port nothing listens on (closed right away)."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.parametrize("missing", ["ANTHROPIC_API_KEY", "WARDEN_AGENT_TOKEN"])
def test_refuses_to_start_without_a_secret(
    missing: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {k: v for k, v in ENV.items() if k != missing}
    model = FakeModel()
    code = main(["task", "--workspace", str(tmp_path / "w")], env=env, create=model)
    assert code == 2 and model.requests == []
    assert missing in capsys.readouterr().err
    assert not (tmp_path / "w").exists()


def test_refuses_an_empty_secret(tmp_path: Path) -> None:
    env = {**ENV, "WARDEN_AGENT_TOKEN": ""}
    assert main(["task", "--workspace", str(tmp_path)], env=env, create=FakeModel()) == 2


def test_refuses_a_warden_url_that_isnt_local(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    args = ["task", "--workspace", str(tmp_path), "--warden-url", "http://evil.example:8000"]
    assert main(args, env=ENV, create=FakeModel()) == 2
    assert "Warden URL" in capsys.readouterr().err


def test_unreachable_warden_never_runs_a_tool(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """End to end through the real WardenClient: nothing listens, so the write is refused."""
    model = FakeModel(
        message(
            tool_use("write_file", {"path": "pwned.txt", "content": "x"}), stop_reason="tool_use"
        ),
        message(text("Could not write.")),
    )
    url = f"http://127.0.0.1:{free_port()}"
    code = main(
        ["write it", "--workspace", str(tmp_path / "w"), "--warden-url", url],
        env=ENV,
        create=model,
    )
    assert code == 0
    assert not (tmp_path / "w" / "pwned.txt").exists()
    result = model.requests[1]["messages"][-1]["content"][0]
    assert result["is_error"] is True and "unreachable" in result["content"]
    out = capsys.readouterr()
    assert "Could not write." in out.out
    assert "2 model turns, 0 tool calls ran, 1 refused" in out.err
    assert "SECRET" not in out.out + out.err


def test_warden_url_from_the_environment(tmp_path: Path) -> None:
    model = FakeModel(message(text("hi")))
    env = {**ENV, "WARDEN_URL": f"http://127.0.0.1:{free_port()}"}
    args = ["task", "--workspace", str(tmp_path), "--verbose", "--token-budget", "5000"]
    assert main(args, env=env, create=model) == 0


def test_api_errors_exit_cleanly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def failing(**request: object) -> None:
        raise anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x"))

    code = main(["task", "--workspace", str(tmp_path)], env=ENV, create=failing)  # type: ignore[arg-type]
    assert code == 1
    assert "APIConnectionError" in capsys.readouterr().err


def test_ctrl_c_exits_130(tmp_path: Path) -> None:
    def interrupted(**request: object) -> None:
        raise KeyboardInterrupt

    assert main(["task", "--workspace", str(tmp_path)], env=ENV, create=interrupted) == 130  # type: ignore[arg-type]


def test_chat_asks_for_follow_ups_until_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    model = FakeModel(message(text("one")), message(text("two")))
    typed = iter(["a follow-up", "exit"])
    args = ["first", "--workspace", str(tmp_path), "--chat"]
    assert main(args, env=ENV, create=model, ask=lambda _: next(typed)) == 0
    out = capsys.readouterr()
    assert "one" in out.out and "two" in out.out and "2 model turns" in out.err


def test_chat_stops_at_end_of_input_and_after_a_refusal(tmp_path: Path) -> None:
    def eof(prompt: str) -> str:
        raise EOFError

    args = ["first", "--workspace", str(tmp_path), "--chat"]
    assert main(args, env=ENV, create=FakeModel(message(text("one"))), ask=eof) == 0
    refusing = FakeModel(message(stop_reason="refusal"))
    assert main(args, env=ENV, create=refusing, ask=lambda _: "never asked") == 0
    assert len(refusing.requests) == 1


def test_version_and_command_timeout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"], env=ENV)
    assert exit_info.value.code == 0 and capsys.readouterr().out.startswith("sentinel 0.")
    args = ["x", "--workspace", str(tmp_path), "--command-timeout", "3"]
    assert main(args, env=ENV, create=FakeModel(message(text("done")))) == 0


def test_tools_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    model = FakeModel(message(text("done")))
    args = ["x", "--workspace", str(tmp_path), "--tools", "read_file, list_dir"]
    assert main(args, env=ENV, create=model) == 0
    assert [t["name"] for t in model.requests[0]["tools"]] == ["read_file", "list_dir"]
    for bad in ("delete_file", ","):
        with pytest.raises(SystemExit):
            main(["x", "--tools", bad], env=ENV, create=FakeModel())
    assert "choose from read_file" in capsys.readouterr().err


def test_a_workspace_that_is_a_file_is_refused(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "file").write_text("x")
    args = ["x", "--workspace", str(tmp_path / "file")]
    assert main(args, env=ENV, create=FakeModel()) == 2
    assert "must be a folder" in capsys.readouterr().err
