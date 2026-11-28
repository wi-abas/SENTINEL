"""`sentinel --doctor` with a scripted Warden; the real one is in test_integration.py."""

from pathlib import Path

import pytest
from warden.client import Answer
from warden.models import Decision

from sentinel import doctor as doctor_module
from sentinel.cli import main
from sentinel.doctor import doctor
from tests.helpers import ALLOW, DENY, UNREACHABLE, FakeWarden

ENV = {"ANTHROPIC_API_KEY": "sk-ant-test-SECRET", "WARDEN_AGENT_TOKEN": "wdn_test-SECRET"}


def run(
    monkeypatch: pytest.MonkeyPatch, answer: Answer, tmp_path: Path, env: dict[str, str] = ENV
) -> tuple[int, str]:
    monkeypatch.setattr(doctor_module, "WardenClient", lambda url, token: FakeWarden(answer))
    lines: list[str] = []
    code = doctor(env, "http://127.0.0.1:9", tmp_path, say=lines.append)
    return code, "\n".join(lines)


def test_all_good(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    code, out = run(monkeypatch, ALLOW, tmp_path)
    assert code == 0 and "✗" not in out and "proved its identity" in out
    assert "SECRET" not in out


def test_warden_down(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    code, out = run(monkeypatch, UNREACHABLE, tmp_path)
    assert code == 1 and "isn't answering" in out


def test_not_proven(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    impostor = Answer(Decision.DENY, "Warden couldn't prove its identity (no answer in time)")
    code, out = run(monkeypatch, impostor, tmp_path)
    assert code == 1 and "couldn't prove it is Warden" in out


def test_wrong_policy_is_a_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    code, out = run(monkeypatch, DENY, tmp_path)
    assert code == 0 and "! Warden" in out and "policies/sentinel.json" in out


def test_missing_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    code, out = run(monkeypatch, ALLOW, tmp_path, env={})
    assert code == 1
    assert "✗ ANTHROPIC_API_KEY is not set" in out and "no agent token" in out


def test_workspace_states(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, out = run(monkeypatch, ALLOW, tmp_path / "missing")
    assert "doesn't exist yet" in out
    (tmp_path / "file").write_text("x")
    code, out = run(monkeypatch, ALLOW, tmp_path / "file")
    assert code == 1 and "is not a folder" in out


def test_bad_url(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--doctor", "--warden-url", "http://evil.example:1"], env=ENV)
    assert code == 1 and "Warden URL" in capsys.readouterr().out


def test_task_is_required_without_doctor(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([], env=ENV)
    assert exit_info.value.code == 2 and "give a task" in capsys.readouterr().err


def test_risky_files_in_the_workspace_are_named(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "warden-agents.json").write_text("{}")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "warden-audit.db.hash-key").write_text("k")
    (tmp_path / "policies").mkdir()
    (tmp_path / "notes.txt").write_text("fine")
    code, out = run(monkeypatch, ALLOW, tmp_path)
    assert code == 0
    assert "! the workspace holds files" in out
    assert "warden-agents.json" in out and "sub/warden-audit.db.hash-key" in out
    assert "policies" in out and "notes.txt" not in out


def test_risky_scan_stops_on_huge_workspaces(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "warden-agents.json").write_text("{}")
    assert doctor_module.risky_files(tmp_path) == ["warden-agents.json"]
    monkeypatch.setattr(doctor_module, "MAX_SCANNED", 0)
    assert doctor_module.risky_files(tmp_path) == []
