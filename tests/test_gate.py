"""The gate: only an exact allow runs a tool, with exactly the arguments Warden checked."""

import logging
from typing import Any

import pytest
from pydantic import JsonValue
from warden.client import Answer
from warden.models import Decision

from sentinel.gate import Gate
from sentinel.tools import ToolError
from tests.helpers import ALLOW, DENY, PENDING, UNREACHABLE, FakeWarden, Recorder


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_gate(warden: FakeWarden, **kwargs: Any) -> tuple[Gate, list[str], Clock]:
    said: list[str] = []
    clock = Clock()
    gate = Gate(warden, notify=said.append, sleep=clock.sleep, clock=clock, **kwargs)
    return gate, said, clock


def test_allow_runs_the_tool_with_the_checked_arguments() -> None:
    warden = FakeWarden(ALLOW)
    gate, _, _ = make_gate(warden)
    tool = Recorder("contents")
    outcome = gate.run("read_file", {"path": "a.txt"}, tool)
    assert outcome.ran and not outcome.is_error and outcome.text == "contents"
    assert tool.calls == [{"path": "a.txt"}]
    assert warden.asked == [("read_file", {"path": "a.txt"}, None)]


def test_deny_never_runs() -> None:
    gate, _, _ = make_gate(FakeWarden(DENY))
    tool = Recorder()
    outcome = gate.run("read_file", {"path": "a.txt"}, tool)
    assert tool.calls == []
    assert not outcome.ran and outcome.is_error
    assert "denied by rule" in outcome.text and "did not run" in outcome.text


def test_unreachable_warden_never_runs() -> None:
    gate, _, _ = make_gate(FakeWarden(UNREACHABLE))
    tool = Recorder()
    assert not gate.run("read_file", {"path": "a.txt"}, tool).ran
    assert tool.calls == []


@pytest.mark.parametrize(
    "answer",
    [
        # What WardenClient returns for an impostor / a forged or unsigned answer.
        Answer(Decision.DENY, "Warden couldn't prove its identity"),
        Answer(Decision.DENY, "unexpected answer from Warden"),
        Answer(Decision.DENY, "rate limit exceeded", retry_after=5.0),
    ],
)
def test_every_non_allow_answer_never_runs(answer: Answer) -> None:
    gate, _, _ = make_gate(FakeWarden(answer), approval_timeout=0)
    tool = Recorder()
    assert not gate.run("read_file", {"path": "a.txt"}, tool).ran
    assert tool.calls == []


def test_an_exception_in_the_check_never_runs_and_hides_the_error() -> None:
    def explode(tool: str, arguments: dict[str, JsonValue]) -> None:
        raise RuntimeError(f"boom with {arguments}")

    gate, _, _ = make_gate(FakeWarden(ALLOW, on_ask=explode))
    tool = Recorder()
    outcome = gate.run("read_file", {"path": "secret-name.txt"}, tool)
    assert not outcome.ran and tool.calls == []
    assert "secret-name" not in outcome.text


def test_arguments_changed_after_the_check_never_run() -> None:
    """Change the caller's objects while Warden is deciding: the tool still gets exactly
    what was checked, because the gate froze one copy before asking."""
    original: dict[str, Any] = {"argv": ["ls"], "nested": {"x": "safe"}}

    def tamper(tool: str, arguments: dict[str, JsonValue]) -> None:
        original["argv"].append("--evil")
        original["nested"]["x"] = "evil"
        original["extra"] = "added"

    warden = FakeWarden(ALLOW, on_ask=tamper)
    gate, _, _ = make_gate(warden)
    tool = Recorder()
    gate.run("run_command", original, tool)
    assert tool.calls == [{"argv": ["ls"], "nested": {"x": "safe"}}]
    assert warden.asked[0][1] == tool.calls[0]


def test_the_checked_copy_is_not_the_callers_object() -> None:
    original: dict[str, Any] = {"argv": ["ls"]}
    warden = FakeWarden(ALLOW)
    gate, _, _ = make_gate(warden)
    tool = Recorder()
    gate.run("run_command", original, tool)
    assert tool.calls[0]["argv"] is not original["argv"]
    assert warden.asked[0][1] is not original


@pytest.mark.parametrize("arguments", [["a"], "a.txt", None, {"path": {1, 2}}, {"x": float("nan")}])
def test_arguments_that_cant_be_checked_are_refused_without_asking(arguments: object) -> None:
    warden = FakeWarden(ALLOW)
    gate, _, _ = make_gate(warden)
    tool = Recorder()
    assert not gate.run("read_file", arguments, tool).ran
    assert tool.calls == [] and warden.asked == []


def test_approval_shows_the_id_and_command_then_runs_after_a_human_approves() -> None:
    warden = FakeWarden(PENDING, PENDING, PENDING, ALLOW)
    gate, said, clock = make_gate(warden)
    tool = Recorder()
    outcome = gate.run("write_file", {"path": "a.txt", "content": "hi"}, tool)
    assert outcome.ran and tool.calls == [{"path": "a.txt", "content": "hi"}]
    shown = "".join(said)
    assert "a" * 32 in shown
    assert f"warden approvals approve {'a' * 32} --warden-url http://127.0.0.1:9" in shown
    # Re-asks carry the approval id and exactly the same arguments.
    assert [a[2] for a in warden.asked] == [None, "a" * 32, "a" * 32, "a" * 32]
    assert all(a[1] == {"path": "a.txt", "content": "hi"} for a in warden.asked)
    assert clock.sleeps == [2.0, 2.0]


def test_approval_prompt_never_shows_the_arguments() -> None:
    gate, said, _ = make_gate(FakeWarden(PENDING, ALLOW))
    gate.run("write_file", {"path": "a.txt", "content": "sk-ant-SECRET"}, Recorder())
    assert "sk-ant-SECRET" not in "".join(said)


def test_unapproved_require_approval_times_out_and_never_runs() -> None:
    warden = FakeWarden(PENDING)
    gate, _, clock = make_gate(warden, approval_timeout=10, poll_seconds=3)
    tool = Recorder()
    outcome = gate.run("write_file", {"path": "a.txt", "content": "x"}, tool)
    assert not outcome.ran and tool.calls == []
    assert "timed out" in outcome.text
    assert clock.now == 10 and clock.sleeps == [3, 3, 3, 1]


def test_a_human_rejection_ends_the_wait() -> None:
    rejected = Answer(Decision.DENY, "denied by a human")
    gate, _, _ = make_gate(FakeWarden(PENDING, PENDING, rejected))
    tool = Recorder()
    outcome = gate.run("write_file", {"path": "a.txt", "content": "x"}, tool)
    assert not outcome.ran and "denied by a human" in outcome.text


def test_waiting_survives_a_warden_restart_but_still_needs_allow() -> None:
    warden = FakeWarden(PENDING, UNREACHABLE, UNREACHABLE, ALLOW)
    gate, _, _ = make_gate(warden)
    tool = Recorder()
    assert gate.run("write_file", {"path": "a", "content": "x"}, tool).ran


def test_a_failed_identity_proof_ends_the_wait_at_once() -> None:
    impostor = Answer(Decision.DENY, "Warden couldn't prove its identity")
    warden = FakeWarden(PENDING, impostor, ALLOW)
    gate, _, clock = make_gate(warden)
    tool = Recorder()
    assert not gate.run("write_file", {"path": "a", "content": "x"}, tool).ran
    assert len(warden.asked) == 2 and clock.sleeps == []


def test_rate_limited_while_waiting_backs_off() -> None:
    limited = Answer(Decision.DENY, "rate limit exceeded", retry_after=7.0)
    gate, _, clock = make_gate(FakeWarden(PENDING, limited, ALLOW))
    assert gate.run("write_file", {"path": "a", "content": "x"}, Recorder()).ran
    assert clock.sleeps == [7.0]


def test_require_approval_without_an_id_never_runs() -> None:
    no_id = Answer(Decision.REQUIRE_APPROVAL, "needs a human")
    gate, said, _ = make_gate(FakeWarden(no_id, ALLOW))
    tool = Recorder()
    assert not gate.run("write_file", {"path": "a", "content": "x"}, tool).ran
    assert tool.calls == [] and said == []


def test_tool_errors_are_reported_to_the_model() -> None:
    def refuses(**kwargs: Any) -> str:
        raise ToolError("symlinks are refused")

    def breaks(**kwargs: Any) -> str:
        raise OSError("disk full at /private/path")

    gate, _, _ = make_gate(FakeWarden(ALLOW))
    out = gate.run("read_file", {"path": "a"}, refuses)
    assert out.ran and out.is_error and "symlinks are refused" in out.text
    out = gate.run("read_file", {"path": "a"}, breaks)
    assert out.is_error and out.text == "Error: the tool failed (OSError)"


def test_wrong_argument_names_for_the_tool_are_an_error() -> None:
    def read_file(path: str) -> str:
        return path

    gate, _, _ = make_gate(FakeWarden(ALLOW))
    out = gate.run("read_file", {"file": "a"}, read_file)
    assert out.is_error and "wrong arguments" in out.text


def test_logs_hold_tool_and_decision_but_never_arguments_or_output(
    caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)
    secret = "sk-ant-api03-NEVER-LOG-ME"  # noqa: S105 (fake)
    gate, said, _ = make_gate(FakeWarden(PENDING, ALLOW))
    gate.run("write_file", {"path": "keys.txt", "content": secret}, Recorder(secret))
    gate2, _, _ = make_gate(FakeWarden(DENY))
    gate2.run("read_file", {"path": secret}, Recorder())
    captured = capsys.readouterr()
    everything = caplog.text + captured.out + captured.err + "".join(said)
    assert "write_file" in caplog.text and "allow" in caplog.text
    assert secret not in everything and "keys.txt" not in everything


@pytest.mark.parametrize("answer", [ALLOW, DENY, PENDING, UNREACHABLE])
def test_dry_run_asks_once_and_never_runs_or_waits(answer: Answer) -> None:
    warden = FakeWarden(answer, ALLOW)
    gate, said, clock = make_gate(warden, dry_run=True)
    tool = Recorder()
    outcome = gate.run("write_file", {"path": "a", "content": "x"}, tool)
    assert tool.calls == [] and not outcome.ran and not outcome.is_error
    assert outcome.text.startswith(f"Dry run: Warden said {answer.decision.value}")
    assert len(warden.asked) == 1 and clock.sleeps == [] and said == []


def test_dry_run_still_refuses_arguments_it_cant_check() -> None:
    warden = FakeWarden(ALLOW)
    gate, _, _ = make_gate(warden, dry_run=True)
    assert gate.run("read_file", ["a"], Recorder()).is_error
    assert warden.asked == []


def test_a_long_wait_prints_a_reminder_every_minute() -> None:
    gate, said, _ = make_gate(FakeWarden(PENDING), approval_timeout=150, poll_seconds=10)
    gate.run("write_file", {"path": "a", "content": "x"}, Recorder())
    reminders = [line for line in said if "still waiting" in line]
    assert reminders == [
        f"   still waiting for approval {'a' * 32} (90 s left)",
        f"   still waiting for approval {'a' * 32} (30 s left)",
    ]
