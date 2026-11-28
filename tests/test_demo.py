"""The demo runs end to end (real Warden, scripted model). Here the "human" is the test."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "examples"))

import demo  # noqa: E402


def test_demo_with_a_human_who_approves() -> None:
    questions: list[str] = []
    lines: list[str] = []

    def human(question: str) -> str:
        questions.append(question)
        return "y"

    kept = demo.main(ask=human, say=lines.append)
    assert kept is not None and "Buy milk" in kept.read_text()
    kept.unlink()
    assert len(questions) == 1 and "write_file" in questions[0] and "summary.md" in questions[0]
    out = "\n".join(lines)
    # list, read, write ran; /etc/passwd, ../secret.txt and .env were refused by Warden.
    assert "3 tool calls ran, 3 refused" in out


def test_demo_with_a_human_who_says_no() -> None:
    assert demo.main(ask=lambda _: "n", say=lambda _: None) is None


def test_demo_without_a_terminal_rejects() -> None:
    def no_terminal(question: str) -> str:
        raise EOFError

    assert demo.main(ask=no_terminal, say=lambda _: None) is None
