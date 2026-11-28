"""The real Anthropic SDK, through SENTINEL's real streaming code, against a fake API server
on 127.0.0.1 (no internet). Checks that every parameter SENTINEL sends is accepted and
serialized by the SDK, and that a streamed reply is parsed into the final message."""

import http.server
import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sentinel import agent
from sentinel.cli import main
from tests.live_warden import LiveWarden

EVENTS: list[dict[str, Any]] = [
    {
        "type": "message_start",
        "message": {
            "id": "msg_fake",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-5",
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 12, "output_tokens": 0},
        },
    },
    {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hello "}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "there."}},
    {"type": "content_block_stop", "index": 0},
    {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
        "usage": {"output_tokens": 3},
    },
    {"type": "message_stop"},
]


def tool_call_events(name: str, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    """A streamed reply that calls one tool, its input arriving in two JSON fragments."""
    raw = json.dumps(arguments)
    half = len(raw) // 2
    start = {**EVENTS[0], "message": {**EVENTS[0]["message"], "id": "msg_tool"}}
    block = {"type": "tool_use", "id": "toolu_fake", "name": name, "input": {}}
    return [
        start,
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "input_json_delta", "partial_json": raw[:half]}},
        {"type": "content_block_delta", "index": 0,
         "delta": {"type": "input_json_delta", "partial_json": raw[half:]}},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
         "usage": {"output_tokens": 5}},
        {"type": "message_stop"},
    ]  # fmt: skip


class FakeAnthropic(http.server.BaseHTTPRequestHandler):
    requests: list[tuple[dict[str, str], dict[str, Any]]] = []
    replies: list[list[dict[str, Any]]] = []  # one event list per request; default EVENTS

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FakeAnthropic.requests.append((dict(self.headers), body))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        events = FakeAnthropic.replies.pop(0) if FakeAnthropic.replies else EVENTS
        for event in events:
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def fake_api(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeAnthropic)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    FakeAnthropic.requests = []
    FakeAnthropic.replies = []
    url = f"http://127.0.0.1:{server.server_address[1]}"
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    for proxy in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY"):
        monkeypatch.delenv(proxy, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    try:
        yield url
    finally:
        server.shutdown()


def test_real_sdk_streams_and_sends_what_sentinel_asks_for(
    fake_api: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"ANTHROPIC_API_KEY": "sk-ant-fake-key-for-tests", "WARDEN_AGENT_TOKEN": "wdn_x"}
    args = ["say hello", "--workspace", str(tmp_path), "--tools", "read_file,list_dir"]
    assert main(args, env=env) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "Hello there."
    assert "1 model turns" in out.err and "12 in" in out.err and "3 out" in out.err
    [(headers, body)] = FakeAnthropic.requests
    lowered = {k.lower(): v for k, v in headers.items()}
    # The key from the environment is what's sent (header form depends on the SDK version).
    sent = lowered.get("x-api-key") or lowered.get("authorization", "").removeprefix("Bearer ")
    assert sent == "sk-ant-fake-key-for-tests"
    assert agent.FALLBACK_BETA in lowered["anthropic-beta"]
    assert body["model"] == "claude-opus-5-5" and body["stream"] is True
    assert body["max_tokens"] == agent.MAX_TOKENS
    assert body["fallbacks"] == "default"
    assert body["cache_control"] == {"type": "ephemeral"}
    assert body["output_config"] == {"effort": "high"}
    assert [t["name"] for t in body["tools"]] == ["read_file", "list_dir"]
    assert all("eager_input_streaming" not in t for t in body["tools"])
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "say hello"}]}
    ]


def test_a_streamed_tool_call_goes_through_the_gate_and_back(
    fake_api: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Turn 1 streams a list_dir call (input in JSON fragments); Warden isn't running, so it
    is refused; turn 2 must carry the SDK's own content blocks and the tool result back."""
    FakeAnthropic.replies = [tool_call_events("list_dir", {"path": "sub"}), EVENTS]
    env = {"ANTHROPIC_API_KEY": "sk-ant-fake-key-for-tests", "WARDEN_AGENT_TOKEN": "wdn_x"}
    args = ["x", "--workspace", str(tmp_path), "--warden-url", "http://127.0.0.1:9"]
    assert main(args, env=env) == 0
    assert capsys.readouterr().out.strip() == "Hello there."
    first, second = (body for _, body in FakeAnthropic.requests)
    assert len(first["messages"]) == 1
    user, assistant, results = second["messages"]
    assert assistant == {
        "role": "assistant",
        "content": [
            {"type": "tool_use", "id": "toolu_fake", "name": "list_dir", "input": {"path": "sub"}}
        ],
    }
    [result] = results["content"]
    assert result["type"] == "tool_result" and result["tool_use_id"] == "toolu_fake"
    assert result["is_error"] is True and "unreachable" in result["content"]


def test_end_to_end_real_sdk_real_warden_human_approval(
    fake_api: str, warden: LiveWarden, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Everything real except the model's replies: SDK streaming, the sentinel CLI, a real
    `warden serve`, and an approval sent to Warden by "the human" (this test). The file is
    written only after the approval, with exactly the content that was approved."""
    content = "# Summary\n\n- Buy milk\n"
    FakeAnthropic.replies = [
        tool_call_events("write_file", {"path": "summary.md", "content": content}),
        EVENTS,
    ]
    approver = warden.decide_when_pending("approve", timeout=30)
    env = {"ANTHROPIC_API_KEY": "sk-ant-fake-key-for-tests", "WARDEN_AGENT_TOKEN": warden.token}
    workspace = tmp_path / "w"
    args = ["write it", "--workspace", str(workspace), "--warden-url", warden.url]
    assert main(args, env=env) == 0
    approver.join()
    out = capsys.readouterr()
    assert (workspace / "summary.md").read_text() == content
    assert "needs a human to approve" in out.err and "warden approvals approve" in out.err
    assert "1 tool calls ran, 0 refused" in out.err
    [result] = FakeAnthropic.requests[1][1]["messages"][-1]["content"]
    assert result["is_error"] is False and result["content"] == f"wrote {len(content)} bytes"
