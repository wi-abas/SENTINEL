"""Property tests: whatever path the model makes up, the file tools never touch anything
outside the workspace. Hypothesis generates thousands of paths from tricky pieces
(.., ., //, symlinks, absolute starts, odd characters) and checks every single result."""

import os
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from sentinel.tools import ToolError, Workspace

PIECES = ["a", "b", "sub", "link", "out", "..", ".", "", "x.txt", "notes.txt", "...", " ", "\\"]
paths = st.one_of(
    st.lists(st.sampled_from(PIECES), min_size=1, max_size=6).map("/".join),
    st.lists(st.sampled_from(PIECES), min_size=1, max_size=6).map(lambda p: "/" + "/".join(p)),
    st.text(min_size=1, max_size=20),
)


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Workspace, Path]:
    base = tmp_path_factory.mktemp("prop")
    outside = base / "outside"
    outside.mkdir()
    (outside / "x.txt").write_text("OUTSIDE")
    root = base / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "notes.txt").write_text("inside")
    (root / "sub" / "x.txt").write_text("inside")
    (root / "link").symlink_to(outside)  # a trap: points outside
    (root / "sub" / "out").symlink_to(outside / "x.txt")
    return Workspace(root), outside


def _inside(root: Path, path: Path) -> bool:
    real = Path(os.path.realpath(path))
    return real == root or root in real.parents


SETTINGS = settings(
    max_examples=1500, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)


@SETTINGS
@given(path=paths)
def test_resolved_paths_never_leave_the_workspace(world: tuple[Workspace, Path], path: str) -> None:
    ws, _ = world
    try:
        resolved = ws._resolve(path)
    except ToolError:
        return
    assert _inside(ws.root, resolved), path
    # And nothing on the way is a symlink.
    current = resolved
    while current != ws.root:
        assert not current.is_symlink(), path
        current = current.parent


@SETTINGS
@given(path=paths)
def test_reads_never_return_outside_content(world: tuple[Workspace, Path], path: str) -> None:
    ws, _ = world
    try:
        assert "OUTSIDE" not in ws.read_file(path)
    except ToolError:
        pass
    try:
        assert "OUTSIDE" not in ws.list_dir(path)
    except ToolError:
        pass


@settings(
    max_examples=300, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(path=paths)
def test_writes_never_change_anything_outside(world: tuple[Workspace, Path], path: str) -> None:
    ws, outside = world
    before = sorted(p.name for p in outside.iterdir())
    try:
        ws.write_file(path, "written")
    except ToolError:
        pass
    assert sorted(p.name for p in outside.iterdir()) == before
    assert (outside / "x.txt").read_text() == "OUTSIDE"
