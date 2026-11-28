"""The tools refuse to leave the workspace, whatever Warden said, and commands are bounded."""

import os
import sys
import time
from pathlib import Path

import pytest

from sentinel import tools
from sentinel.tools import ToolError, Workspace


@pytest.fixture
def ws(tmp_path: Path) -> Workspace:
    root = tmp_path / "ws"
    root.mkdir()
    (root / "notes.txt").write_text("hello")
    (root / "sub").mkdir()
    (root / "sub" / "a.txt").write_text("in sub")
    (tmp_path / "outside.txt").write_text("SECRET OUTSIDE")
    return Workspace(root, command_timeout=5)


def test_workspace_must_be_a_folder(tmp_path: Path) -> None:
    (tmp_path / "f").write_text("x")
    with pytest.raises(ValueError):
        Workspace(tmp_path / "f")
    with pytest.raises(FileNotFoundError):
        Workspace(tmp_path / "missing")


# --- reading, writing, listing ----------------------------------------------------------


def test_read_write_list(ws: Workspace) -> None:
    assert ws.read_file("notes.txt") == "hello"
    assert ws.read_file("./sub/a.txt") == "in sub"
    assert ws.write_file("new/deep/out.md", "# hi") == "wrote 4 bytes"
    assert (ws.root / "new" / "deep" / "out.md").read_text() == "# hi"
    assert ws.list_dir() == "new/\nnotes.txt\nsub/"
    assert ws.list_dir("sub") == "a.txt"
    (ws.root / "empty").mkdir()
    assert ws.list_dir("empty") == "(empty folder)"


def test_write_overwrites(ws: Workspace) -> None:
    ws.write_file("notes.txt", "new")
    assert ws.read_file("notes.txt") == "new"


def test_large_reads_are_truncated(ws: Workspace) -> None:
    (ws.root / "big.txt").write_bytes(b"x" * (tools.MAX_READ_BYTES + 10))
    text = ws.read_file("big.txt")
    assert text.startswith("x" * 100) and "[truncated" in text
    assert len(text) < tools.MAX_READ_BYTES + 100


def test_large_writes_are_refused(ws: Workspace) -> None:
    with pytest.raises(ToolError):
        ws.write_file("big.txt", "x" * (tools.MAX_WRITE_BYTES + 1))
    assert not (ws.root / "big.txt").exists()


def test_long_listings_are_cut(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "MAX_DIR_ENTRIES", 1)
    assert ws.list_dir().endswith("[1 more not shown]")


@pytest.mark.parametrize(
    ("call", "message"),
    [
        (lambda w: w.read_file("missing.txt"), "no such file"),
        (lambda w: w.read_file("sub"), "not a regular file"),
        (lambda w: w.read_file("nope/a.txt"), "no such folder"),
        (lambda w: w.read_file("notes.txt/x"), "not a folder"),
        (lambda w: w.list_dir("notes.txt"), "not a folder"),
        (lambda w: w.list_dir("missing"), "no such folder"),
        (lambda w: w.write_file("sub", "x"), "folder"),
        (lambda w: w.write_file("a.txt", 5), "content must be text"),
        (lambda w: w.read_file(""), "non-empty text"),
        (lambda w: w.read_file(["a"]), "non-empty text"),
        (lambda w: w.read_file("a\x00b"), "non-empty text"),
    ],
)
def test_bad_requests_are_tool_errors(ws: Workspace, call: object, message: str) -> None:
    with pytest.raises(ToolError, match=message):
        call(ws)  # type: ignore[operator]


def test_odd_names_are_tool_errors_not_crashes(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Found by the property tests: macOS refuses some names (EILSEQ), every system refuses
    names that are too long. Simulated, so the test means the same on Linux."""
    with pytest.raises(ToolError, match="can't be used"):
        ws.read_file("a" * 300 + "/b")

    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        raise OSError(92, "Illegal byte sequence")

    monkeypatch.setattr(Path, "mkdir", refuse)
    with pytest.raises(ToolError, match="can't create that folder"):
        ws.write_file("\U00018d1f/0", "x")


def test_unreadable_and_unwritable_files_are_tool_errors(ws: Workspace) -> None:
    if os.geteuid() == 0:  # pragma: no cover
        pytest.skip("root can read anything")
    locked = ws.root / "locked.txt"
    locked.write_text("x")
    locked.chmod(0)
    try:
        with pytest.raises(ToolError, match="can't open"):
            ws.read_file("locked.txt")
        with pytest.raises(ToolError, match="can't write"):
            ws.write_file("locked.txt", "y")
    finally:
        locked.chmod(0o600)


# --- escapes ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    ["/etc/passwd", "../outside.txt", "sub/../../outside.txt", "sub/..", "..", "a\\..\\b"],
)
def test_path_escapes_are_refused(ws: Workspace, path: str) -> None:
    for call in (ws.read_file, ws.list_dir, lambda p: ws.write_file(p, "x")):
        with pytest.raises(ToolError):
            call(path)
    assert (ws.root.parent / "outside.txt").read_text() == "SECRET OUTSIDE"


def test_symlink_to_a_file_outside_is_refused(ws: Workspace) -> None:
    (ws.root / "link.txt").symlink_to(ws.root.parent / "outside.txt")
    with pytest.raises(ToolError, match="symlink"):
        ws.read_file("link.txt")
    with pytest.raises(ToolError, match="symlink"):
        ws.write_file("link.txt", "overwritten")
    assert (ws.root.parent / "outside.txt").read_text() == "SECRET OUTSIDE"


def test_symlinked_folder_is_refused_anywhere_in_the_path(ws: Workspace) -> None:
    (ws.root / "sub" / "out").symlink_to(ws.root.parent)
    with pytest.raises(ToolError, match="symlink"):
        ws.read_file("sub/out/outside.txt")
    with pytest.raises(ToolError, match="symlink"):
        ws.list_dir("sub/out")
    with pytest.raises(ToolError, match="symlink"):
        ws.write_file("sub/out/new.txt", "x")
    assert not (ws.root.parent / "new.txt").exists()


def test_symlink_even_inside_the_workspace_is_refused(ws: Workspace) -> None:
    (ws.root / "alias.txt").symlink_to(ws.root / "notes.txt")
    with pytest.raises(ToolError, match="symlink"):
        ws.read_file("alias.txt")


def test_hard_link_to_a_file_outside_is_refused(ws: Workspace) -> None:
    outside = ws.root.parent / "outside.txt"
    os.link(outside, ws.root / "hard.txt")
    with pytest.raises(ToolError, match="hard links"):
        ws.read_file("hard.txt")
    with pytest.raises(ToolError, match="hard links"):
        ws.write_file("hard.txt", "overwritten")
    assert outside.read_text() == "SECRET OUTSIDE"


def test_named_pipes_are_refused_without_hanging(ws: Workspace) -> None:
    os.mkfifo(ws.root / "pipe")
    with pytest.raises(ToolError, match="not a regular file"):
        ws.read_file("pipe")
    with pytest.raises(ToolError):
        ws.write_file("pipe", "x")


def test_listing_marks_symlinks(ws: Workspace) -> None:
    (ws.root / "sub" / "l").symlink_to(ws.root / "notes.txt")
    assert "l@" in ws.list_dir("sub").split("\n")


def test_final_open_does_not_follow_a_symlink(
    ws: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If a symlink appears after the lstat walk (a race), O_NOFOLLOW still refuses it."""
    (ws.root / "race.txt").symlink_to(ws.root.parent / "outside.txt")
    monkeypatch.setattr(Workspace, "_resolve", lambda self, path, **kw: self.root / path)
    with pytest.raises(ToolError):
        ws.read_file("race.txt")
    with pytest.raises(ToolError):
        ws.write_file("race.txt", "x")
    assert (ws.root.parent / "outside.txt").read_text() == "SECRET OUTSIDE"


# --- run_command ------------------------------------------------------------------------


PY = sys.executable


def test_command_runs_in_the_workspace_without_a_shell(ws: Workspace) -> None:
    out = ws.run_command([PY, "-c", "import os; print(os.getcwd())"])
    assert out.startswith("exit code: 0\n")
    assert os.path.realpath(out.split("\n")[1]) == str(ws.root)
    # No shell: these are literal arguments, not a pipe and a variable.
    out = ws.run_command([PY, "-c", "import sys; print(sys.argv[1:])", "|", "$HOME", "*"])
    assert "['|', '$HOME', '*']" in out


def test_command_exit_code_and_stderr(ws: Workspace) -> None:
    out = ws.run_command([PY, "-c", "import sys; sys.stderr.write('bad'); sys.exit(3)"])
    assert out.startswith("exit code: 3\n") and "bad" in out


def test_command_timeout_kills_it(tmp_path: Path) -> None:
    ws = Workspace(tmp_path, command_timeout=0.5)
    # The child starts a grandchild; the whole process group must die.
    script = (
        "import subprocess, sys, time;"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print('started', flush=True); time.sleep(60)"
    )
    out = ws.run_command([PY, "-c", script])
    assert "[killed: no result after 0.5 seconds]" in out and "started" in out
    assert "exit code: -9" in out


def test_background_children_are_killed_when_the_command_ends(tmp_path: Path) -> None:
    ws = Workspace(tmp_path, command_timeout=10)
    script = (
        "import subprocess, sys;"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
        "print(p.pid)"
    )
    started = time.monotonic()
    out = ws.run_command([PY, "-c", script])
    assert time.monotonic() - started < 5  # didn't wait for the sleeper's open pipe
    child = int(out.split("\n")[1])
    assert _gone(child), "the background child is still running"


def _gone(pid: int, wait: float = 3.0) -> bool:
    """True once `pid` no longer exists (an orphan is reaped by the system)."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False  # pragma: no cover (only when the test fails)


def test_command_output_is_capped(tmp_path: Path) -> None:
    ws = Workspace(tmp_path, max_output=1000)
    out = ws.run_command([PY, "-c", "import sys; sys.stdout.write('y' * 500000)"])
    header, _, body = out.partition("\n[output truncated: 499000 more bytes not shown]\n")
    assert header == "exit code: 0"
    assert body == "y" * 1000


def test_command_does_not_inherit_secrets(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-SECRET")
    monkeypatch.setenv("WARDEN_AGENT_TOKEN", "wdn_SECRET")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-SECRET")
    out = ws.run_command([PY, "-c", "import os; print(sorted(os.environ))"])
    assert "SECRET" not in out
    assert "ANTHROPIC_API_KEY" not in out and "WARDEN_AGENT_TOKEN" not in out


def test_command_gets_no_stdin(ws: Workspace) -> None:
    out = ws.run_command([PY, "-c", "import sys; print(repr(sys.stdin.read()))"])
    assert "''" in out


@pytest.mark.parametrize("argv", [[], "ls -la", ["ls", 5], [""], ["a\x00b"], None])
def test_bad_argv_is_refused(ws: Workspace, argv: object) -> None:
    with pytest.raises(ToolError):
        ws.run_command(argv)  # type: ignore[arg-type]


def test_missing_and_unstartable_commands(ws: Workspace) -> None:
    with pytest.raises(ToolError, match="command not found"):
        ws.run_command(["definitely-not-a-command-sentinel"])
    with pytest.raises(ToolError, match="can't start"):
        ws.run_command(["./notes.txt"])  # exists, not executable


def test_kill_of_a_finished_process_is_harmless() -> None:
    tools._kill_group(2**22 + 12345)  # no such process group


def test_binary_files_are_not_shown(ws: Workspace) -> None:
    (ws.root / "img.png").write_bytes(b"\x89PNG\x00\x00binary")
    with pytest.raises(ToolError, match="binary"):
        ws.read_file("img.png")


def test_total_writes_per_run_are_limited(ws: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tools, "MAX_TOTAL_WRITE_BYTES", 10)
    ws.write_file("a.txt", "12345")
    ws.write_file("b.txt", "12345")
    with pytest.raises(ToolError, match="limit reached"):
        ws.write_file("c.txt", "1")
    assert not (ws.root / "c.txt").exists() and ws.bytes_written == 10
