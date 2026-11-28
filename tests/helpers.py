"""Test doubles: a scripted Warden client and a scripted model. No network."""

from collections.abc import Callable
from typing import Any

from anthropic.types.beta import BetaMessage
from pydantic import JsonValue
from warden.client import Answer, WardenClient
from warden.models import Decision

# Never reached: tests that use FakeWarden never let it open a connection.
UNUSED_URL = "http://127.0.0.1:9"

ALLOW = Answer(Decision.ALLOW, "allowed by rule")
DENY = Answer(Decision.DENY, "denied by rule")
PENDING = Answer(Decision.REQUIRE_APPROVAL, "needs a human", approval_id="a" * 32)
UNREACHABLE = Answer(Decision.DENY, "Warden unreachable", unreachable=True)


class FakeWarden(WardenClient):
    """Answers from a script (the last answer repeats) and records every question."""

    def __init__(
        self,
        *answers: Answer,
        on_ask: Callable[[str, dict[str, JsonValue]], None] | None = None,
    ) -> None:
        super().__init__(UNUSED_URL, token="wdn_test-token-not-real")  # noqa: S106 (fake)
        self.answers = list(answers)
        self.asked: list[tuple[str, dict[str, JsonValue], str | None]] = []
        self.on_ask = on_ask

    def evaluate(
        self, tool: str, arguments: dict[str, JsonValue], approval_id: str | None = None
    ) -> Answer:
        self.asked.append((tool, arguments, approval_id))
        if self.on_ask is not None:
            self.on_ask(tool, arguments)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Recorder:
    """A tool function that records its calls."""

    def __init__(self, result: str = "done") -> None:
        self.calls: list[dict[str, Any]] = []
        self.result = result

    def __call__(self, **kwargs: Any) -> str:
        self.calls.append(kwargs)
        return self.result


def message(*content: dict[str, Any], stop_reason: str = "end_turn") -> BetaMessage:
    return BetaMessage.model_validate(
        {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "content": list(content),
        }
    )


def text(value: str) -> dict[str, Any]:
    return {"type": "text", "text": value}


def tool_use(name: str, arguments: dict[str, Any], use_id: str = "toolu_1") -> dict[str, Any]:
    return {"type": "tool_use", "id": use_id, "name": name, "input": arguments}


class FakeModel:
    """Returns scripted replies and records each request (a deep-ish copy of messages)."""

    def __init__(self, *replies: BetaMessage) -> None:
        self.replies = list(replies)
        self.requests: list[dict[str, Any]] = []

    def __call__(self, **request: Any) -> BetaMessage:
        self.requests.append({**request, "messages": list(request["messages"])})
        return self.replies.pop(0)
