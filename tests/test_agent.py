"""The model loop, with a scripted model (no network) and a scripted Warden."""

from pathlib import Path
from typing import Any

import pytest
from anthropic.types.beta import BetaMessage

from sentinel import agent
from sentinel.agent import RunStats, run_task
from sentinel.gate import Gate
from sentinel.tools import Workspace
from tests.helpers import ALLOW, DENY, FakeModel, FakeWarden, message, text, tool_use


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    (tmp_path / "notes.txt").write_text("hello notes")
    return Workspace(tmp_path)


def gate(*answers: object) -> Gate:
    return Gate(FakeWarden(*answers), notify=lambda _: None, sleep=lambda _: None)  # type: ignore[arg-type]


def results_of(model: FakeModel, request: int) -> list[dict[str, object]]:
    content = model.requests[request]["messages"][-1]["content"]
    assert isinstance(content, list)
    return content


def test_reads_a_file_then_answers(ws: Workspace) -> None:
    model = FakeModel(
        message(
            text("Reading."), tool_use("read_file", {"path": "notes.txt"}), stop_reason="tool_use"
        ),
        message(text("It says hello.")),
    )
    said: list[str] = []
    answer = run_task("read notes", create=model, gate=gate(ALLOW), workspace=ws, say=said.append)
    assert answer == "It says hello."
    [result] = results_of(model, 1)
    assert result == {
        "type": "tool_result",
        "tool_use_id": "toolu_1",
        "content": "hello notes",
        "is_error": False,
    }
    assert said == ["Reading.", "→ read_file", "  ran"]
    first = model.requests[0]
    assert first["model"] == "claude-opus-5-5"
    assert first["fallbacks"] == "default" and first["betas"] == [agent.FALLBACK_BETA]
    assert [t["name"] for t in first["tools"]] == [
        "read_file",
        "write_file",
        "list_dir",
        "run_command",
    ]


def test_denied_call_is_reported_and_nothing_is_written(ws: Workspace) -> None:
    model = FakeModel(
        message(tool_use("write_file", {"path": "x.txt", "content": "x"}), stop_reason="tool_use"),
        message(text("I was not allowed.")),
    )
    run_task("write", create=model, gate=gate(DENY), workspace=ws, say=lambda _: None)
    [result] = results_of(model, 1)
    assert result["is_error"] is True and "Not allowed" in str(result["content"])
    assert not (ws.root / "x.txt").exists()


def test_unknown_tool_is_refused_without_asking_warden(ws: Workspace) -> None:
    warden = FakeWarden(ALLOW)
    model = FakeModel(
        message(tool_use("delete_file", {"path": "notes.txt"}), stop_reason="tool_use"),
        message(text("ok")),
    )
    run_task("x", create=model, gate=Gate(warden, notify=lambda _: None), workspace=ws, say=print)
    assert warden.asked == []
    [result] = results_of(model, 1)
    assert result["is_error"] is True and (ws.root / "notes.txt").exists()


def test_several_calls_in_one_turn_return_together(ws: Workspace) -> None:
    model = FakeModel(
        message(
            tool_use("read_file", {"path": "notes.txt"}, "t1"),
            tool_use("list_dir", {}, "t2"),
            stop_reason="tool_use",
        ),
        message(text("done")),
    )
    run_task("x", create=model, gate=gate(ALLOW), workspace=ws, say=lambda _: None)
    results = results_of(model, 1)
    assert [r["tool_use_id"] for r in results] == ["t1", "t2"]
    assert results[1]["content"] == "notes.txt"


def test_assistant_content_goes_back_unchanged(ws: Workspace) -> None:
    thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
    first = message(thinking, tool_use("list_dir", {}), stop_reason="tool_use")
    model = FakeModel(first, message(text("done")))
    run_task("x", create=model, gate=gate(ALLOW), workspace=ws, say=lambda _: None)
    assert model.requests[1]["messages"][1] == {"role": "assistant", "content": first.content}


def test_refusal_stops(ws: Workspace) -> None:
    model = FakeModel(message(stop_reason="refusal"))
    assert "declined" in run_task("x", create=model, gate=gate(ALLOW), workspace=ws)


def test_cut_off_reply_never_runs_its_tool_call(ws: Workspace) -> None:
    warden = FakeWarden(ALLOW)
    model = FakeModel(
        message(text("Writing"), tool_use("write_file", {"path": "a"}), stop_reason="max_tokens")
    )
    answer = run_task("x", create=model, gate=Gate(warden), workspace=ws)
    assert answer == "Writing\n[stopped: the reply hit the length limit]"
    assert warden.asked == []
    model = FakeModel(message(stop_reason="max_tokens"))
    assert run_task("x", create=model, gate=gate(ALLOW), workspace=ws).startswith("[stopped")


def test_pause_turn_continues(ws: Workspace) -> None:
    model = FakeModel(message(text("..."), stop_reason="pause_turn"), message(text("done")))
    assert run_task("x", create=model, gate=gate(ALLOW), workspace=ws) == "done"
    assert len(model.requests) == 2


def test_stops_after_max_turns(ws: Workspace) -> None:
    replies = [message(tool_use("list_dir", {}), stop_reason="tool_use") for _ in range(3)]
    model = FakeModel(*replies)
    answer = run_task(
        "x", create=model, gate=gate(ALLOW), workspace=ws, max_turns=3, say=lambda _: None
    )
    assert answer == "[stopped: no final answer after 3 turns]"


def test_long_tool_results_are_cut(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent, "MAX_RESULT_CHARS", 5)
    model = FakeModel(
        message(tool_use("read_file", {"path": "notes.txt"}), stop_reason="tool_use"),
        message(text("done")),
    )
    run_task("x", create=model, gate=gate(ALLOW), workspace=ws, say=lambda _: None)
    [result] = results_of(model, 1)
    assert result["content"] == "hello\n[cut: the result was too long]"


def usage_message(*content: dict[str, Any], stop_reason: str, **usage: int) -> BetaMessage:
    reply = message(*content, stop_reason=stop_reason)
    return reply.model_copy(update={"usage": reply.usage.model_copy(update=usage)})


def test_requests_use_prompt_caching(ws: Workspace) -> None:
    model = FakeModel(message(text("hi")))
    run_task("x", create=model, gate=gate(ALLOW), workspace=ws)
    assert model.requests[0]["cache_control"] == {"type": "ephemeral"}


def test_stats_count_turns_tools_and_tokens(ws: Workspace) -> None:
    model = FakeModel(
        usage_message(
            tool_use("read_file", {"path": "notes.txt"}, "t1"),
            tool_use("read_file", {"path": "/etc/passwd"}, "t2"),
            tool_use("nope", {}, "t3"),
            stop_reason="tool_use",
            input_tokens=100,
            cache_creation_input_tokens=50,
            output_tokens=20,
        ),
        usage_message(
            text("done"),
            stop_reason="end_turn",
            input_tokens=10,
            cache_read_input_tokens=150,
            output_tokens=5,
        ),
    )
    stats = RunStats()
    run_task(
        "x",
        create=model,
        gate=gate(ALLOW, DENY),
        workspace=ws,
        stats=stats,
        say=lambda _: None,
    )
    assert (stats.turns, stats.ran, stats.refused) == (2, 1, 2)
    assert (stats.input_tokens, stats.cache_read_tokens, stats.output_tokens) == (310, 150, 25)
    assert stats.summary() == (
        "2 model turns, 1 tool calls ran, 2 refused; tokens: 310 in (150 from cache), 25 out"
    )


def test_token_budget_stops_before_the_next_call(ws: Workspace) -> None:
    replies = [
        usage_message(
            tool_use("list_dir", {}), stop_reason="tool_use", input_tokens=600, output_tokens=0
        )
        for _ in range(3)
    ]
    model = FakeModel(*replies)
    answer = run_task(
        "x", create=model, gate=gate(ALLOW), workspace=ws, token_budget=1000, say=lambda _: None
    )
    assert answer == "[stopped: the token budget of 1000 is used up]"
    assert len(model.requests) == 2


def test_a_session_keeps_the_conversation_for_follow_ups(ws: Workspace) -> None:
    from sentinel.agent import Session

    model = FakeModel(
        message(tool_use("read_file", {"path": "notes.txt"}), stop_reason="tool_use"),
        message(text("It says hello.")),
        message(text("Second answer.")),
    )
    session = Session(create=model, gate=gate(ALLOW), workspace=ws, say=lambda _: None)
    assert session.ask("first") == "It says hello."
    assert session.ask("second") == "Second answer."
    history = model.requests[2]["messages"]
    assert [m["role"] for m in history] == ["user", "assistant", "user", "assistant", "user"]
    assert history[-1]["content"] == [{"type": "text", "text": "second"}]


def test_a_cut_off_tool_call_is_answered_so_a_follow_up_is_valid(ws: Workspace) -> None:
    from sentinel.agent import Session

    model = FakeModel(
        message(tool_use("write_file", {"path": "a"}, "cut"), stop_reason="max_tokens"),
        message(text("ok")),
    )
    session = Session(create=model, gate=gate(ALLOW), workspace=ws)
    session.ask("first")
    session.ask("second")
    last_user = model.requests[1]["messages"][-1]
    assert last_user["role"] == "user"
    result, follow_up = last_user["content"]
    assert result["tool_use_id"] == "cut" and result["is_error"] is True
    assert follow_up == {"type": "text", "text": "second"}
    assert not (ws.root / "a").exists()


def test_a_refusal_ends_the_session(ws: Workspace) -> None:
    from sentinel.agent import Session

    model = FakeModel(message(stop_reason="refusal"))
    session = Session(create=model, gate=gate(ALLOW), workspace=ws)
    session.ask("first")
    assert session.closed and "ended" in session.ask("second")
    assert len(model.requests) == 1


def test_only_offered_tools_are_sent_and_callable(ws: Workspace) -> None:
    from sentinel.agent import Session

    warden = FakeWarden(ALLOW)
    model = FakeModel(
        message(tool_use("write_file", {"path": "x", "content": "x"}), stop_reason="tool_use"),
        message(text("ok")),
    )
    session = Session(
        create=model,
        gate=Gate(warden),
        workspace=ws,
        offer=["read_file", "list_dir"],
        say=lambda _: None,
    )
    session.ask("x")
    assert [t["name"] for t in model.requests[0]["tools"]] == ["read_file", "list_dir"]
    [result] = results_of(model, 1)
    assert result["is_error"] is True and "unknown tool" in str(result["content"])
    assert warden.asked == [] and not (ws.root / "x").exists()


def test_system_prompt_names_only_offered_tools() -> None:
    from sentinel.agent import system_prompt

    assert "the tools read_file and list_dir." in system_prompt(["read_file", "list_dir"])
    assert "the tools a, b and c." in system_prompt(["a", "b", "c"])
    assert "the tools read_file." in system_prompt(["read_file"])
    assert "the tools (none)." in system_prompt([])


def test_session_sends_the_matching_system_prompt(ws: Workspace) -> None:
    from sentinel.agent import Session

    model = FakeModel(message(text("ok")))
    Session(create=model, gate=gate(ALLOW), workspace=ws, offer=["list_dir"]).ask("x")
    system = model.requests[0]["system"]
    assert "the tools list_dir." in system and "write_file" not in system
