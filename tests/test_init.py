"""`sentinel --init`, and the packaged starter policy (checked by Warden's own tools)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sentinel.cli import main

PACKAGED = Path(__file__).parent.parent / "src" / "sentinel" / "policies"
WARDEN = str(Path(sys.executable).parent / "warden")


def test_init_writes_policy_and_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["--init", "--workspace", "ws"], env={}) == 0
    for name in ("sentinel.json", "sentinel-tests.json"):
        assert (tmp_path / "policies" / name).read_text() == (PACKAGED / name).read_text()
    assert (tmp_path / "ws").is_dir()
    assert "warden check policies/sentinel.json" in capsys.readouterr().out


def test_init_never_overwrites(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "policies").mkdir()
    (tmp_path / "policies" / "sentinel.json").write_text('{"mine": true}')
    lines: list[str] = []
    from sentinel.init import init

    init(tmp_path, tmp_path / "workspace", say=lines.append)
    assert json.loads((tmp_path / "policies" / "sentinel.json").read_text()) == {"mine": True}
    assert any("already exists" in line for line in lines)
    assert (tmp_path / "policies" / "sentinel-tests.json").exists()


def test_packaged_policy_passes_warden_check_strict() -> None:
    result = subprocess.run(  # noqa: S603 (this venv's warden)
        [WARDEN, "check", str(PACKAGED / "sentinel.json"), "--strict"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_packaged_policy_passes_its_warden_tests() -> None:
    result = subprocess.run(  # noqa: S603
        [WARDEN, "test", str(PACKAGED / "sentinel-tests.json")],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "0 failed" in result.stdout


EXAMPLES = Path(__file__).parent.parent / "examples" / "policies"


@pytest.mark.parametrize("name", ["read-only", "drafts"])
def test_example_policies_pass_check_and_their_tests(name: str) -> None:
    check = subprocess.run(  # noqa: S603
        [WARDEN, "check", str(EXAMPLES / f"{name}.json"), "--strict"],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr
    tested = subprocess.run(  # noqa: S603
        [WARDEN, "test", str(EXAMPLES / f"{name}-tests.json")],
        capture_output=True,
        text=True,
    )
    assert tested.returncode == 0, tested.stdout + tested.stderr
