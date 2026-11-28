"""Shared fixtures."""

from collections.abc import Iterator

import pytest

from tests.live_warden import LiveWarden, start_warden


@pytest.fixture(scope="module")
def warden(tmp_path_factory: pytest.TempPathFactory) -> Iterator[LiveWarden]:
    """A real `warden serve` with SENTINEL's starter policy, one per test module."""
    yield from start_warden(tmp_path_factory)
